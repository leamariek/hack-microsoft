"""Governor: the only gate between agent proposals and the transport.

Rules (checked on every review, in this order):
  1. STOP file present or governor halted: nothing is approved.
  2. weather_override true anywhere in a batch: always blocked.
  3. A veto proposal whose intent matches ('*' matches all, prefix match otherwise) blocks the whole batch.
  4. Identical pending intents are deduped (same intent twice in one review, or already in flight).
  5. Per-batch limit, cash floor, hard budget cap (spent + in-flight reserve + this review).
  6. A single spend above hold_fraction of the budget is held until approvals.json lists its key or intent.
Idempotency keys are <run_id>-<agent>-<intent>-<n>, stored in a sqlite ledger so a restart re-uses the
key of an intent that was approved or sent but never confirmed, and spend is counted once per ok receipt.
A failed receipt halts the governor (persisted) and nothing is retried blindly.
"""
from __future__ import annotations
import json
import os
import sqlite3
import threading
from dataclasses import dataclass, field

from swarm.contract import Proposal


@dataclass
class GovResult:
    approved: list = field(default_factory=list)   # (Proposal, key)
    blocked: list = field(default_factory=list)    # (Proposal, reason)
    held: list = field(default_factory=list)       # (Proposal, reason)


def _has_weather_override(obj) -> bool:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "weather_override" and v is True:
                return True
            if _has_weather_override(v):
                return True
    elif isinstance(obj, (list, tuple)):
        return any(_has_weather_override(x) for x in obj)
    return False


def _veto_matches(veto_intent: str, intent: str) -> bool:
    v = (veto_intent or "").strip()
    if not v:
        return False
    if v == "*":
        return True
    return intent == v or intent.startswith(v + "_") or intent.startswith(v)


class Governor:
    def __init__(self, budget: float, cash_floor: float, run_id: str, state_db: str,
                 per_batch_limit: float | None = None, hold_fraction: float = 0.4,
                 stop_file: str = "swarm/STOP", approvals_file: str = "swarm/approvals.json"):
        self.budget = float(budget)
        self.cash_floor = float(cash_floor)
        self.run_id = run_id
        self.state_db = state_db
        self.per_batch_limit = per_batch_limit
        self.hold_fraction = hold_fraction
        self.stop_file = stop_file
        self.approvals_file = approvals_file
        self._lock = threading.Lock()
        d = os.path.dirname(state_db)
        if d:
            os.makedirs(d, exist_ok=True)
        self._db = sqlite3.connect(state_db, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("""CREATE TABLE IF NOT EXISTS gov_keys (
            key TEXT PRIMARY KEY, run_id TEXT, agent TEXT, intent TEXT, n INTEGER,
            status TEXT, est_cost REAL, actual_cost REAL)""")
        self._db.execute("CREATE TABLE IF NOT EXISTS gov_meta (run_id TEXT, k TEXT, v TEXT, PRIMARY KEY(run_id, k))")

    # ---------- ledger helpers ----------
    def _meta(self, k, default=None):
        r = self._db.execute("SELECT v FROM gov_meta WHERE run_id=? AND k=?", (self.run_id, k)).fetchone()
        return r[0] if r else default

    def _set_meta(self, k, v):
        self._db.execute("INSERT OR REPLACE INTO gov_meta(run_id,k,v) VALUES(?,?,?)", (self.run_id, k, str(v)))

    @property
    def halted(self) -> bool:
        return self._meta("halted", "0") == "1"

    @property
    def halt_reason(self) -> str:
        return self._meta("halt_reason", "") or ""

    def _halt(self, reason: str):
        self._set_meta("halted", "1")
        self._set_meta("halt_reason", reason)

    @property
    def spent(self) -> float:
        r = self._db.execute("SELECT COALESCE(SUM(COALESCE(actual_cost, est_cost)),0) FROM gov_keys "
                             "WHERE run_id=? AND status='ok'", (self.run_id,)).fetchone()
        return float(r[0])

    @property
    def reserved(self) -> float:
        r = self._db.execute("SELECT COALESCE(SUM(est_cost),0) FROM gov_keys WHERE run_id=? AND status='sent'",
                             (self.run_id,)).fetchone()
        return float(r[0])

    def _key_for(self, agent: str, intent: str, est: float) -> str:
        """Re-use the key of an unconfirmed approval for this intent; otherwise mint the next n."""
        r = self._db.execute("SELECT key FROM gov_keys WHERE run_id=? AND agent=? AND intent=? AND status='approved' "
                             "ORDER BY n DESC LIMIT 1", (self.run_id, agent, intent)).fetchone()
        if r:
            self._db.execute("UPDATE gov_keys SET est_cost=? WHERE key=?", (est, r[0]))
            return r[0]
        r = self._db.execute("SELECT COALESCE(MAX(n),0) FROM gov_keys WHERE run_id=? AND agent=? AND intent=?",
                             (self.run_id, agent, intent)).fetchone()
        n = int(r[0]) + 1
        key = f"{self.run_id}-{agent}-{intent}-{n}"
        self._db.execute("INSERT INTO gov_keys(key,run_id,agent,intent,n,status,est_cost,actual_cost) "
                         "VALUES(?,?,?,?,?,'approved',?,NULL)", (key, self.run_id, agent, intent, n, est))
        return key

    def _in_flight(self, agent: str, intent: str) -> bool:
        r = self._db.execute("SELECT 1 FROM gov_keys WHERE run_id=? AND agent=? AND intent=? AND status='sent'",
                             (self.run_id, agent, intent)).fetchone()
        return r is not None

    def _approvals(self) -> set:
        try:
            with open(self.approvals_file) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return set()
        if isinstance(data, dict):
            items = []
            for k in ("approve", "approved", "keys", "intents"):
                v = data.get(k)
                if isinstance(v, list):
                    items += v
            items += [k for k, v in data.items() if v is True]
            return {str(x) for x in items}
        if isinstance(data, list):
            return {str(x) for x in data}
        return set()

    # ---------- public API ----------
    def review(self, proposals: list, view=None) -> GovResult:
        with self._lock:
            return self._review(proposals, view)

    def _review(self, proposals, view) -> GovResult:
        res = GovResult()
        batches = [p for p in proposals if p.kind == "actions"]
        vetoes = [p for p in proposals if p.kind == "veto"]
        if os.path.exists(self.stop_file):
            for p in batches:
                res.blocked.append((p, f"STOP file {self.stop_file} present, all sending halted"))
            return res
        if self.halted:
            for p in batches:
                res.blocked.append((p, f"governor halted: {self.halt_reason}"))
            return res

        cash = getattr(view, "cash", None) if view is not None else None
        approvals = None
        committed = self.spent + self.reserved
        pending_cash = 0.0
        seen = set()
        for p in batches:
            intent = p.intent or "unnamed"
            est = max(0.0, float(p.est_cost_usd or 0.0))
            if _has_weather_override(p.actions):
                res.blocked.append((p, "weather_override is never allowed"))
                continue
            veto = next((v for v in vetoes if _veto_matches(v.intent, intent)), None)
            if veto is not None:
                res.blocked.append((p, f"vetoed by {veto.agent}: {veto.reason}"))
                continue
            sig = (p.agent, intent)
            if sig in seen:
                res.blocked.append((p, f"duplicate of pending intent {intent} in this review"))
                continue
            if self._in_flight(p.agent, intent):
                res.blocked.append((p, f"intent {intent} already sent, waiting for its receipt"))
                continue
            if self.per_batch_limit is not None and est > self.per_batch_limit:
                res.blocked.append((p, f"batch cost {est:.0f} exceeds per-batch limit {self.per_batch_limit:.0f}"))
                continue
            if committed + est > self.budget:
                res.blocked.append((p, f"budget cap: spent+reserved {committed:.0f} + {est:.0f} > {self.budget:.0f}"))
                continue
            if cash is not None and est > 0 and float(cash) - pending_cash - est < self.cash_floor:
                res.blocked.append((p, f"cash floor: cash {float(cash) - pending_cash:.0f} minus {est:.0f} "
                                       f"falls under {self.cash_floor:.0f}"))
                continue
            if est > self.hold_fraction * self.budget:
                if approvals is None:
                    approvals = self._approvals()
                prospective = self._peek_key(p.agent, intent)
                if intent not in approvals and prospective not in approvals:
                    res.held.append((p, f"spend {est:.0f} is above {self.hold_fraction:.0%} of budget, "
                                        f"needs approval of {prospective} or {intent} in {self.approvals_file}"))
                    seen.add(sig)
                    continue
            key = self._key_for(p.agent, intent, est)
            seen.add(sig)
            committed += est
            pending_cash += est
            res.approved.append((p, key))
        return res

    def _peek_key(self, agent, intent) -> str:
        r = self._db.execute("SELECT key FROM gov_keys WHERE run_id=? AND agent=? AND intent=? AND status='approved' "
                             "ORDER BY n DESC LIMIT 1", (self.run_id, agent, intent)).fetchone()
        if r:
            return r[0]
        r = self._db.execute("SELECT COALESCE(MAX(n),0) FROM gov_keys WHERE run_id=? AND agent=? AND intent=?",
                             (self.run_id, agent, intent)).fetchone()
        return f"{self.run_id}-{agent}-{intent}-{int(r[0]) + 1}"

    def record_send(self, key: str, est_cost: float):
        with self._lock:
            r = self._db.execute("SELECT status FROM gov_keys WHERE key=?", (key,)).fetchone()
            if r is None:
                parts = key.rsplit("-", 1)
                self._db.execute("INSERT INTO gov_keys(key,run_id,agent,intent,n,status,est_cost,actual_cost) "
                                 "VALUES(?,?,?,?,?,'sent',?,NULL)", (key, self.run_id, "", parts[0], 0, est_cost))
            elif r[0] == "approved":
                self._db.execute("UPDATE gov_keys SET status='sent', est_cost=? WHERE key=?", (est_cost, key))

    def record_receipt(self, key: str, ok: bool, actual_cost: float | None = None):
        with self._lock:
            r = self._db.execute("SELECT status FROM gov_keys WHERE key=?", (key,)).fetchone()
            if r is not None and r[0] in ("ok", "fail"):
                return  # already settled: never double count
            if r is None:
                self._db.execute("INSERT INTO gov_keys(key,run_id,agent,intent,n,status,est_cost,actual_cost) "
                                 "VALUES(?,?,?,?,?,'sent',0,NULL)", (key, self.run_id, "", key, 0))
            if ok:
                self._db.execute("UPDATE gov_keys SET status='ok', actual_cost=? WHERE key=?", (actual_cost, key))
            else:
                self._db.execute("UPDATE gov_keys SET status='fail', actual_cost=? WHERE key=?",
                                 (actual_cost if actual_cost is not None else 0.0, key))
                self._halt(f"receipt failed for {key}, no retry until a person reviews it")
