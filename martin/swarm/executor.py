"""Swarm loop: wake agents, let the Governor approve, send through a Transport, read receipts, log everything.

Restart safety: before a batch is sent it is written to an outbox (json, atomic replace) with its key. On restart,
batches still marked 'pending' are re-sent under the SAME key (the server deduplicates), batches marked 'sent' wait
for their receipts. The shared agent board is checkpointed with the outbox, and the StateView rebuilds from packet 0.

Receipts are matched to batches in send order: a batch of n actions sent at tick T owns the next n receipts with
tick > T (asynchronous receipts such as 'suffered catastrophic' and 'robotic repair' are skipped).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from swarm.contract import Proposal, Transport
from swarm.agents import (StateView, Strategist, Navigator, receipt_cost, MATCH_END_TICK, BLUEPRINTS_LIVE,
                          BLUEPRINTS_SANDBOX)

ASYNC_PREFIXES = ("robotic repair", "suffered catastrophic")


class Swarm:
    def __init__(self, transport, run_id: str, *, agents: list | None = None, governor=None, scribe=None,
                 view: StateView | None = None, board: dict | None = None, state_path: str | None = None,
                 dry_run: bool = True, wake_every: int = 1, state_every: int = 25, crash_after_send: int | None = None,
                 budget: float | None = None, scale: float | None = None, log_path: str | None = None,
                 stop_file: str = "swarm/STOP", approvals_file: str = "swarm/approvals.json",
                 state_db: str | None = None, cash_floor: float | None = None, hold_fraction: float = 0.4,
                 per_batch_limit: float | None = None, match_end_tick: int | None = None, hurdle: float = 1.5,
                 max_sats: int = 10, live: bool = False, world=None, **_ignored):
        """Either pass agents/governor/scribe, or let the Swarm build the default team from budget and scale."""
        self.t = transport
        self.run_id = run_id
        logs = Path(log_path).parent if log_path else Path("swarm/logs")
        logs.mkdir(parents=True, exist_ok=True)
        if budget is None:
            budget = float(getattr(world, "budget", None) or getattr(governor, "budget", 100_000.0))
        if scale is None:
            scale = float(getattr(world, "scale", 1.0))
        if match_end_tick is None:
            match_end_tick = int(getattr(world, "match_end_tick", None) or MATCH_END_TICK)
        self.budget, self.scale, self.match_end_tick = float(budget), float(scale), match_end_tick
        if cash_floor is None:
            cash_floor = 0.10 * self.budget
        if governor is None:
            from swarm.governor import Governor
            governor = Governor(self.budget, cash_floor, run_id, state_db or str(logs / f"{run_id}.gov.db"),
                                per_batch_limit=per_batch_limit if per_batch_limit is not None else 0.6 * self.budget,
                                hold_fraction=hold_fraction, stop_file=stop_file, approvals_file=approvals_file)
        if scribe is None:
            from swarm.scribe import Scribe
            scribe = Scribe(log_path or str(logs / f"{run_id}.jsonl"), run_id)
        self.gov = self.governor = governor
        self.scribe = scribe
        self.log_path = getattr(scribe, "path", log_path)
        # target_node is the node Risk guards for launches: every launch passes through leo_return
        self.view = view or StateView(transport.db_path(), budget=self.budget, scale=self.scale, governor=governor,
                                      target_node="leo_return")
        if self.view.governor is None:
            self.view.governor = governor
        self.state_path = Path(state_path or str(logs / f"{run_id}.state.json"))
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.dry_run = dry_run
        self.wake_every, self.state_every = wake_every, state_every
        self.crash_after_send = crash_after_send     # tests only: raise right after the n-th send
        self.sends = 0
        self.outbox: list = []
        self.board = board if board is not None else {}
        saved = self._load()
        if saved:
            self.board.clear()
            self.board.update(saved.get("board", {}))
            self.outbox = saved.get("outbox", [])
        if agents is None:
            from swarm.agents_risk import Risk
            from swarm.agents_market import Market
            bp = BLUEPRINTS_LIVE if live else BLUEPRINTS_SANDBOX
            agents = [Strategist(self.board, self.scale, self.budget, cash_floor, horizon_tick=match_end_tick,
                                 hurdle=hurdle, max_sats=max_sats, blueprints=bp),
                      Navigator(self.board),
                      # launches pass through leo_return; the 30 percent pass-through limit is the scenario rule,
                      # the 20 percent home-orbit limit is enforced by the Strategist and Navigator
                      Risk(target_node="leo_return", max_risk_pct=30.0),
                      Market()]
        self.agents = agents
        self.by_name = {getattr(a, "name", type(a).__name__.lower()): a for a in self.agents}
        self.counts = {"vetoes": 0, "held": 0, "halts": 0, "sends": 0, "blocked": 0, "receipts_ok": 0,
                       "receipts_fail": 0, "epoch_changes": 0, "stopped": False}
        self._held_logged: dict = {}
        self._veto_logged: dict = {}
        self._note_logged: dict = {}
        self.restarted = bool(saved)

    # ------------------------------------------------------------------ persistence
    def _load(self):
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return None

    def _save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"board": self.board, "outbox": self.outbox}, default=str))
        os.replace(tmp, self.state_path)

    def log(self, agent, event, reason, **kw):
        if self.scribe is not None:
            self.scribe.log(self.view.tick, agent, event, reason, **kw)

    def _state(self):
        v = self.view
        alive = sum(1 for a in v.assemblies if a["kind"] == "satellite" and (a["health"] or 0) > 0.05)
        spent = float(self.gov.spent) if self.gov else 0.0
        return {"cash": v.cash or 0.0, "budget_left": (self.gov.budget - spent) if self.gov else 0.0,
                "spent": spent, "alive": alive, "revenue_per_tick": round(v.revenue_per_tick, 4)}

    # ------------------------------------------------------------------ receipts
    def _match_receipts(self):
        changed = False
        new = [r for r in self.view.new_receipts if not str(r.get("summary", "")).startswith(ASYNC_PREFIXES)]
        for r in self.view.new_receipts:
            if str(r.get("summary", "")).startswith("suffered") or "catastrophic" in str(r.get("summary", "")):
                self.log("navigator", "note", f"Asynchronous loss reported: {r.get('summary')}", evidence={"receipt": r})
        i = 0
        for b in self.outbox:
            if b["status"] not in ("sent", "pending") or i >= len(new):
                continue
            mine = [r for r in new[i:] if (r.get("tick") or 0) > b["sent_tick"]][: b["n"]]
            if len(mine) < b["n"]:
                break
            i = new.index(mine[-1]) + 1
            ok = all(r.get("ok") for r in mine)
            cost = sum(receipt_cost(r.get("summary", "")) for r in mine if r.get("ok"))
            b["status"] = "ok" if ok else "fail"
            if self.gov is not None:
                self.gov.record_receipt(b["key"], ok, cost)
            self.counts["receipts_ok" if ok else "receipts_fail"] += 1
            self.log(b["agent"], "receipt", "; ".join(r.get("summary", "") for r in mine)[:600],
                     evidence={"receipts": mine, "intent": b["intent"]}, cost_usd=cost, result="ok" if ok else "fail",
                     keys=[b["key"]])
            a = self.by_name.get(b["agent"])
            if a is not None and hasattr(a, "on_result"):
                a.on_result(b["prop"], ok, mine, self.view)
            if not ok:
                self.counts["halts"] += 1
                self.log("governor", "halt", f"Receipt failed for {b['key']}; sending stops, no blind retry. "
                         f"{(self.gov.halt_reason if self.gov else '')}", evidence={"intent": b["intent"]},
                         result="fail", keys=[b["key"]])
            changed = True
        if changed:
            self.outbox = [b for b in self.outbox if b["status"] in ("sent", "pending")][-50:] + \
                          [b for b in self.outbox if b["status"] not in ("sent", "pending")][-50:]

    # ------------------------------------------------------------------ send
    def _send(self, p: Proposal, key: str, resend: bool = False):
        if self.t.live and self.dry_run:
            self.log(p.agent, "note", f"Dry run: would send {p.intent} ({len(p.actions)} actions).",
                     evidence={"actions": p.actions}, cost_usd=p.est_cost_usd, keys=[key])
            return
        if not resend:
            self.outbox.append({"key": key, "agent": p.agent, "intent": p.intent, "n": len(p.actions),
                                "sent_tick": self.view.tick, "status": "pending", "est": p.est_cost_usd,
                                "actions": p.actions, "prop": p.to_dict()})
            self._save()
        b = next(x for x in self.outbox if x["key"] == key)
        res = self.t.send(b["actions"], key)
        self.sends += 1
        self.counts["sends"] += 1
        if self.crash_after_send is not None and self.sends >= self.crash_after_send:
            raise SystemExit("simulated crash right after send")
        b["status"] = "sent" if res.get("ok") else "fail"
        if self.gov is not None:
            self.gov.record_send(key, p.est_cost_usd)
        self._save()
        self.log(p.agent, "send", p.reason, evidence={"actions": b["actions"], "transport": res,
                                                      "resend": resend, "intent": p.intent},
                 cost_usd=p.est_cost_usd, result="" if res.get("ok") else "fail", keys=[key])

    # ------------------------------------------------------------------ main loop
    def run(self, max_ticks: int, stop_file: str | None = None) -> dict:
        stop_file = stop_file or (getattr(self.gov, "stop_file", None) or "swarm/STOP")
        self.view.refresh()
        self.log("executor", "start", f"Swarm run {self.run_id} {'restarted' if self.restarted else 'started'} at "
                 f"tick {self.view.tick}; transport {'LIVE' if self.t.live else 'sandbox'}, dry_run={self.dry_run}.",
                 evidence={"restart": self.restarted})
        # restart: re-send pending batches with the same key (server deduplicates)
        for b in list(self.outbox):
            if b["status"] == "pending":
                self._send(Proposal(**b["prop"]), b["key"], resend=True)
        start = self.t.tick()
        for i in range(max_ticks):
            self.view.refresh()
            nav = self.by_name.get("navigator")
            if nav is not None and hasattr(nav, "register"):
                nav.register(self.view)
            if self.view.epoch_changed:
                self.counts["epoch_changes"] += 1
                self.log("executor", "halt", "The stream epoch changed (server rollback). No sends this tick; "
                         "state re-read from the new epoch.", evidence={"epoch": self.view.epoch})
                self._save()
                self.t.advance(1)
                continue
            self._match_receipts()
            self._save()
            if os.path.exists(stop_file):
                self.counts["stopped"] = True
                self.log("executor", "stop", f"STOP file {stop_file} found: all sending halted at once.",
                         state=self._state())
                break
            if i % self.wake_every == 0 or self.view.new_receipts or self.view.new_events:
                self._step()
            if i % self.state_every == 0:
                self.log("scribe", "state", "periodic state", state=self._state())
            self.t.advance(1)
        self.view.refresh()
        self._match_receipts()
        self._save()
        self.log("executor", "state", f"Run ended after {self.t.tick() - start} ticks.", state=self._state())
        return dict(self.counts)

    def _step(self):
        props: list = []
        for a in self.agents:
            try:
                props += a.wake(self.view) or []
            except Exception as e:      # an agent bug must not crash the loop; Risk fails closed on its own
                self.log(getattr(a, "name", "agent"), "note", f"Agent error: {e}", evidence={"error": repr(e)})
        for p in props:
            if p.kind == "note":
                last = self._note_logged.get((p.agent, p.intent))
                if last != p.reason:
                    self._note_logged[(p.agent, p.intent)] = p.reason
                    self.log(p.agent, "note", p.reason, evidence=p.evidence)
        acts = [p for p in props if p.kind == "actions"]
        if not acts:
            return
        res = self.gov.review(props, self.view)
        for p, reason in res.blocked:
            if "already sent" in reason:
                continue
            is_veto = reason.startswith("vetoed by")
            k = (p.agent, p.intent, reason[:60])
            if is_veto:
                self.counts["vetoes"] += 1
            else:
                self.counts["blocked"] += 1
            if self._veto_logged.get(k, -999) + 50 <= self.view.tick:   # log a repeat at most every 50 ticks
                self._veto_logged[k] = self.view.tick
                self.log("risk" if is_veto else "governor", "veto", f"{p.intent} blocked: {reason}",
                         evidence={"proposal_reason": p.reason, "proposal_agent": p.agent, "intent": p.intent},
                         cost_usd=p.est_cost_usd, result="blocked")
        for p, reason in res.held:
            self.counts["held"] += 1
            if p.intent not in self._held_logged:
                self._held_logged[p.intent] = self.view.tick
                self.log("governor", "held", reason, evidence={"proposal_reason": p.reason, "intent": p.intent},
                         cost_usd=p.est_cost_usd, result="held")
        for p, key in res.approved:
            self.log(p.agent, "proposal", p.reason, evidence=p.evidence, cost_usd=p.est_cost_usd, keys=[key])
            self._send(p, key)


class LiveTransport(Transport):
    """Real game through client/api.py. Writes are enabled only when run.py got --live AND --max-spend-usd.
    Never used in tests. Reads the stream db kept fresh by the ingestor (data/stream.db)."""
    live = True

    def __init__(self, allow_writes: bool = False, db: str = "data/stream.db", tick_seconds: float = 2.5):
        from client.api import SpaceRaceClient
        self.client = SpaceRaceClient.from_env(allow_writes=allow_writes, source="swarm")
        self._db = db
        self.tick_seconds = tick_seconds

    def send(self, actions: list, key: str) -> dict:
        r = self.client.post_actions(actions, key)
        return {"ok": r.ok, "queued": r.queued, "deduplicated": r.deduplicated}

    def db_path(self) -> str:
        return self._db

    def tick(self) -> int:
        import sqlite3
        con = sqlite3.connect(f"file:{self._db}?mode=ro", uri=True)
        try:
            return int(con.execute("SELECT MAX(tick) FROM packets").fetchone()[0] or 0)
        finally:
            con.close()

    def advance(self, n: int = 1) -> None:
        target = self.tick() + n
        deadline = time.time() + n * self.tick_seconds * 6
        while self.tick() < target and time.time() < deadline:
            time.sleep(0.5)
