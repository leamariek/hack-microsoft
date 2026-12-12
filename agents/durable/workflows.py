"""Durable launch-cycle and satellite-watch workflows.

Rules the engine enforces:
- A step completes only on verified `action_receipt` packets read from ground/match.db (read-only).
  The engine never sends a game action: it only records that a step is awaiting dispatch, and the
  lead or approved daemon calls mark_sent() after sending.
- Every transition is a journal row with a unique key (idempotent mirror to Durable, safe replay).
- A failed receipt, a stream epoch change (rollback) or a deadline miss stops the instance
  (FAILED or HELD). Nothing is retried or re-sent by the engine.
- A hard fail triggers analyze.analyze() once per failure key.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_JOURNAL = HERE / "journal.db"
NON_PULSE = ("action_receipt", "event", "flight_playback", "command_queued")


@dataclass
class Step:
    name: str
    expects: list            # [(regex on receipt summary, count)]
    spend: bool = False      # needs lead approval to dispatch (money leaves the account)
    gate: str | None = None  # "clear_weather" | "cash:<usd>"
    deadline_ticks: int = 40 # ticks after mark_sent before the step counts as overdue
    param: str | None = None # step is skipped when params[param] is False
    lease: str | None = None # "acquire:pad" / "release:pad": one launch pad is used by one cycle at a time
    note: str = ""


# Receipt patterns are copied from real receipts in match.db (ticks 925 to 1093). Patterns marked
# UNVERIFIED have not been seen yet.
LAUNCH_CYCLE = [
    Step("build_lifter", [(r"^built '.+' \(asm-\d+\)", 1)], spend=True, param="build_lifter", deadline_ticks=20,
         note="expendable lifter: about $185k each"),
    Step("pack_kit", [(r"^packed payload kit '.+' \(kit-\d+", 1)], spend=True, deadline_ticks=20),
    Step("bind_ascent", [(r"^bound Ascent GNC '.+' \(gnc-\d+\) to ", 1)], deadline_ticks=20),
    Step("buy_fuel", [(r"^bought [\d.]+t (lox|lch4|lh2) at ", 3)], spend=True, gate="cash:250000", lease="acquire:pad",
         deadline_ticks=20),
    Step("refuel", [(r"^refueled .+ onboard now", 1)], deadline_ticks=20),
    Step("launch", [(r"^ORBIT ACHIEVED", 1)], spend=True, gate="clear_weather", deadline_ticks=30, lease="release:pad"),
    Step("deploy_kit", [(r"^deployed kit .+ at \w+", 1)], deadline_ticks=40,
         note="may arrive as command_queued first when off-Earth outside a high_gain_pass"),
    Step("bind_autonomy", [(r"^bound Edge Site Autonomy ", 1), (r"^updated policy on ", 1)], deadline_ticks=40),
    Step("scrap_stage", [(r"scrap|disassembl", 1)], deadline_ticks=30,
         note="UNVERIFIED receipt text. A spent stage left at leo_return overheated and shattered at ticks 1121 and 1164."),
]

# Step workflows by name. Other modules register theirs here (agents/swarm/durable.py adds the mission workflow).
STEPS = {"launch_cycle": LAUNCH_CYCLE}

# Satellite-watch thresholds (README Phase 3 facts: health fell 0.98 to 0.82 in 75 ticks; 395 K meltdown).
WATCH = {"temp_alert_k": 360.0, "health_drop": 0.05, "health_window_pulses": 20, "missing_pulses": 3, "min_power_ratio": 0.8, "min_health": 0.85}


class Journal:
    def __init__(self, path=DEFAULT_JOURNAL):
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS instances(id TEXT PRIMARY KEY, wf TEXT, params TEXT, step_index INTEGER, phase TEXT,
          status TEXT, reason TEXT, epoch INTEGER, cursor_seq INTEGER, sent_tick INTEGER, last_tick INTEGER);
        CREATE TABLE IF NOT EXISTS history(n INTEGER PRIMARY KEY AUTOINCREMENT, instance TEXT, tick INTEGER, type TEXT,
          data TEXT, key TEXT UNIQUE, mirrored INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS leases(resource TEXT PRIMARY KEY, holder TEXT);
        """)

    def get(self, iid):
        r = self.db.execute("SELECT id,wf,params,step_index,phase,status,reason,epoch,cursor_seq,sent_tick,last_tick "
                            "FROM instances WHERE id=?", (iid,)).fetchone()
        if not r:
            return None
        k = ("id", "wf", "params", "step_index", "phase", "status", "reason", "epoch", "cursor_seq", "sent_tick", "last_tick")
        d = dict(zip(k, r)); d["params"] = json.loads(d["params"]); return d

    def all(self):
        return [self.get(r[0]) for r in self.db.execute("SELECT id FROM instances ORDER BY id")]

    def save(self, st):
        self.db.execute("INSERT OR REPLACE INTO instances VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (st["id"], st["wf"], json.dumps(st["params"]), st["step_index"], st["phase"], st["status"],
                         st["reason"], st["epoch"], st["cursor_seq"], st["sent_tick"], st["last_tick"]))
        self.db.commit()

    def log(self, iid, tick, typ, data, key) -> bool:
        """Append a history row. False if the key already exists (replay is a no-op)."""
        cur = self.db.execute("INSERT OR IGNORE INTO history(instance,tick,type,data,key) VALUES(?,?,?,?,?)",
                              (iid, tick, typ, json.dumps(data, separators=(",", ":")), key))
        self.db.commit()
        return cur.rowcount == 1

    def history(self, iid, n=50):
        rows = self.db.execute("SELECT tick,type,data FROM history WHERE instance=? ORDER BY n DESC LIMIT ?", (iid, n)).fetchall()
        return [{"tick": t, "type": ty, "data": json.loads(d)} for t, ty, d in reversed(rows)]

    def flush(self, client, limit=200) -> tuple[int, int]:
        """Outbox: mirror unmirrored rows to Durable in order. Stops at the first failure. Returns (sent, pending)."""
        sent = 0
        if client is not None and client.enabled:
            for n, inst, tick, typ, data, key in self.db.execute(
                    "SELECT n,instance,tick,type,data,key FROM history WHERE mirrored=0 ORDER BY n LIMIT ?", (limit,)).fetchall():
                if not client.send_event(inst, {"key": key, "tick": tick, "type": typ, "data": json.loads(data)}):
                    break
                self.db.execute("UPDATE history SET mirrored=1 WHERE n=?", (n,)); sent += 1
            self.db.commit()
        pending = self.db.execute("SELECT COUNT(*) FROM history WHERE mirrored=0").fetchone()[0]
        return sent, pending

    def lease(self, resource, holder, acquire) -> str | None:
        """Acquire or release; returns the current holder when an acquire is refused."""
        cur = self.db.execute("SELECT holder FROM leases WHERE resource=?", (resource,)).fetchone()
        if acquire:
            if cur and cur[0] != holder:
                return cur[0]
            self.db.execute("INSERT OR REPLACE INTO leases VALUES(?,?)", (resource, holder))
        elif cur and cur[0] == holder:
            self.db.execute("DELETE FROM leases WHERE resource=?", (resource,))
        self.db.commit(); return None


class Stream:
    """Read-only view of match.db, optionally cut at max_tick (replay and tests)."""
    def __init__(self, db: sqlite3.Connection, max_tick: int | None = None, max_epoch: int | None = None):
        self.db, self.max_tick, self.max_epoch = db, max_tick, max_epoch

    def _t(self):
        return ("AND tick<=?", (self.max_tick,)) if self.max_tick is not None else ("", ())

    def epoch(self) -> int:
        w, a = self._t()
        if self.max_epoch is not None:
            w, a = w + " AND stream_epoch<=?", (*a, self.max_epoch)
        r = self.db.execute(f"SELECT MAX(stream_epoch) FROM packets WHERE 1=1 {w}", a).fetchone()[0]
        return r or 0

    def head_seq(self, epoch) -> int:
        w, a = self._t()
        return self.db.execute(f"SELECT COALESCE(MAX(seq),0) FROM packets WHERE stream_epoch=? {w}", (epoch, *a)).fetchone()[0]

    def now(self) -> int:
        w, a = self._t()
        return self.db.execute(f"SELECT COALESCE(MAX(tick),0) FROM packets WHERE 1=1 {w}", a).fetchone()[0]

    def after(self, epoch, seq, kinds=NON_PULSE):
        w, a = self._t()
        q = ",".join("?" * len(kinds))
        rows = self.db.execute(f"SELECT seq,tick,kind,data FROM packets WHERE stream_epoch=? AND seq>? AND kind IN ({q}) {w} ORDER BY seq",
                               (epoch, seq, *kinds, *a)).fetchall()
        return [{"seq": s, "tick": t, "kind": k, "data": json.loads(d)} for s, t, k, d in rows]

    def pulses(self, epoch, n):
        w, a = self._t()
        rows = self.db.execute(f"SELECT seq,tick,data FROM packets WHERE stream_epoch=? AND kind='telemetry_pulse' {w} "
                               "ORDER BY seq DESC LIMIT ?", (epoch, *a, n)).fetchall()
        return [{"seq": s, "tick": t, "data": json.loads(d)} for s, t, d in reversed(rows)]


class Engine:
    def __init__(self, journal: Journal, stream: Stream, client=None, analyzer=None, auto_sent=False):
        self.j, self.s, self.client, self.analyzer, self.auto_sent = journal, stream, client, analyzer, auto_sent

    # ---------- launch cycle ----------
    def start_cycle(self, iid: str, build_lifter=True) -> dict:
        if self.j.get(iid):
            return self.j.get(iid)  # idempotent start
        ep = self.s.epoch()
        st = {"id": iid, "wf": "launch_cycle", "params": {"build_lifter": build_lifter}, "step_index": 0, "phase": "pending",
              "status": "running", "reason": None, "epoch": ep, "cursor_seq": self.s.head_seq(ep), "sent_tick": None,
              "last_tick": self.s.now()}
        self.j.log(iid, st["last_tick"], "started", {"params": st["params"], "epoch": ep}, f"{iid}:started")
        self._skip(st); self.j.save(st); return st

    def start(self, iid: str, wf: str, params: dict | None = None) -> dict:
        """Start any registered step workflow (see STEPS). Idempotent: an existing instance is returned as it is."""
        if self.j.get(iid):
            return self.j.get(iid)
        ep = self.s.epoch()
        st = {"id": iid, "wf": wf, "params": params or {}, "step_index": 0, "phase": "pending", "status": "running",
              "reason": None, "epoch": ep, "cursor_seq": self.s.head_seq(ep), "sent_tick": None, "last_tick": self.s.now()}
        self.j.log(iid, st["last_tick"], "started", {"wf": wf, "params": st["params"], "epoch": ep}, f"{iid}:started")
        self._skip(st); self.j.save(st); return st

    def _step(self, st):
        steps = STEPS.get(st["wf"], LAUNCH_CYCLE)
        return steps[st["step_index"]] if st["step_index"] < len(steps) else None

    def _skip(self, st):
        while (s := self._step(st)) and s.param and not st["params"].get(s.param, True):
            self.j.log(st["id"], st["last_tick"], "skipped", {"step": s.name}, f"{st['id']}:skip:{s.name}")
            st["step_index"] += 1
        if self._step(st) is None and st["status"] == "running":
            st["status"], st["phase"] = "done", "done"
            self.j.log(st["id"], st["last_tick"], "done", {}, f"{st['id']}:done")

    def _gate(self, step: Step) -> str | None:
        if not step.gate:
            return None
        pulses = self.s.pulses(self.s.epoch(), 1)
        if not pulses:
            return "no telemetry yet"
        d = pulses[-1]["data"]
        if step.gate == "clear_weather":
            c = (d.get("home_weather") or {}).get("clearance")
            return None if c == "clear" else f"weather clearance is {c!r}, launch needs 'clear'"
        if step.gate.startswith("cash:"):
            need = float(step.gate[5:])
            return None if d.get("cash", 0) >= need else f"cash {d.get('cash', 0):,.0f} below gate {need:,.0f}"
        return None

    def intent(self, iid) -> dict | None:
        """What the lead or daemon should dispatch next, or None. Pure read, sends nothing."""
        st = self.j.get(iid)
        if not st or st["status"] != "running" or st["phase"] != "pending":
            return None
        step = self._step(st)
        reason = self._gate(step)
        holder = None
        if step.lease and step.lease.startswith("acquire:"):
            holder = self.j.db.execute("SELECT holder FROM leases WHERE resource=?", (step.lease[8:],)).fetchone()
            holder = holder[0] if holder and holder[0] != iid else None
        return {"instance": iid, "step": step.name, "spend": step.spend, "needs_lead_approval": step.spend,
                "blocked_by": reason or (f"pad leased by {holder}" if holder else None), "note": step.note}

    def mark_sent(self, iid, tick: int | None = None) -> dict:
        """Called by the lead or approved daemon right after the step's actions were POSTed."""
        st = self.j.get(iid)
        if st["status"] != "running" or st["phase"] != "pending":
            raise RuntimeError(f"{iid}: not awaiting dispatch ({st['status']}/{st['phase']})")
        step = self._step(st)
        if blocked := (self._gate(step) if not self.auto_sent else None):
            raise RuntimeError(f"{iid}: gate closed: {blocked}")
        if step.lease and step.lease.startswith("acquire:"):
            if (h := self.j.lease(step.lease[8:], iid, True)):
                raise RuntimeError(f"{iid}: pad leased by {h}")
        ep = self.s.epoch()
        st["phase"], st["epoch"] = "sent", ep
        st["sent_tick"] = tick if tick is not None else self.s.now()
        if not self.auto_sent:  # live: only packets after the send count (the cursor jumps to the head)
            st["cursor_seq"] = self.s.head_seq(ep)
        self.j.log(iid, st["sent_tick"], "sent", {"step": step.name, "epoch": ep, "cursor": st["cursor_seq"]},
                   f"{iid}:sent:{step.name}:{ep}:{st['cursor_seq']}")
        self.j.save(st); return st

    def advance(self, iid) -> dict:
        st = self.j.get(iid)
        if st["wf"] == "satellite_watch":
            return self._advance_watch(st)
        if st["status"] != "running":
            return st
        now = self.s.now(); st["last_tick"] = now
        ep = self.s.epoch()
        if ep != st["epoch"]:
            self._stop(st, "HELD", f"stream epoch changed {st['epoch']} to {ep}: world may have rolled back; "
                       "lead re-checks state, then `run.py resume`", now, hard=False)
            return st
        if st["phase"] == "pending" and self.auto_sent and (self._gate(self._step(st)) is None):
            self.mark_sent(iid, tick=None); st = self.j.get(iid)
        if st["phase"] != "sent":
            self.j.save(st); return st
        step = self._step(st)
        counts = [0] * len(step.expects)
        # re-count from the step's cursor each pass: restart safe, no counter state to lose
        done_cursor = st["cursor_seq"]
        pkts = self.s.after(ep, st["cursor_seq"], ("action_receipt",))
        window_end = (st["sent_tick"] or now) + step.deadline_ticks  # later receipts belong to someone else's action
        for p in pkts:
            d = p["data"]
            if p["tick"] > window_end:
                break
            if not d.get("ok", False):
                st["cursor_seq"] = p["seq"]
                self._stop(st, "FAILED", f"failed receipt at tick {p['tick']}: {d.get('summary', '')[:300]}", p["tick"], hard=True,
                           evidence=d)
                return st
            for i, (rx, need) in enumerate(step.expects):
                if re.search(rx, d.get("summary", ""), re.I) and counts[i] < need:
                    counts[i] += 1
                    break
            else:
                continue
            done_cursor = p["seq"]
            if all(c >= n for c, (_, n) in zip(counts, step.expects)):
                break
        if all(c >= n for c, (_, n) in zip(counts, step.expects)):
            self.j.log(iid, now, "step_done", {"step": step.name, "receipts": counts, "seq": done_cursor},
                       f"{iid}:done:{step.name}:{ep}:{done_cursor}")
            if step.lease and step.lease.startswith("release:"):
                self.j.lease(step.lease[8:], iid, False)
            st.update(step_index=st["step_index"] + 1, phase="pending", cursor_seq=done_cursor, sent_tick=None)
            self._skip(st)
            if self.auto_sent and st["status"] == "running":  # replay only: live steps wait for the lead's mark_sent
                self.j.save(st); return self.advance(iid)
        elif now - (st["sent_tick"] or now) > step.deadline_ticks:
            self._stop(st, "FAILED", f"step {step.name} overdue: no matching receipts {now - st['sent_tick']} ticks after send "
                       f"(deadline {step.deadline_ticks}); never re-sent automatically", now, hard=True,
                       evidence={"counts": counts, "expects": [e[0] for e in step.expects]})
            return st
        self.j.save(st); return st

    def _stop(self, st, status, reason, tick, hard, evidence=None):
        st["status"], st["reason"] = status, reason
        self.j.log(st["id"], tick, status.lower(), {"step": (self._step(st).name if self._step(st) else None), "reason": reason},
                   f"{st['id']}:{status.lower()}:{st['epoch']}:{st['cursor_seq']}:{st['step_index']}")
        self.j.save(st)
        if hard and self.analyzer:
            self.analyzer(st, reason, evidence or {})

    def resume(self, iid, step_name: str | None = None) -> dict:
        """Lead only, after reading the reason: re-anchor to the current epoch head, optionally at a named step."""
        st = self.j.get(iid)
        if step_name:
            st["step_index"] = [s.name for s in LAUNCH_CYCLE].index(step_name)
        ep = self.s.epoch()
        st.update(status="running", reason=None, phase="pending", epoch=ep, cursor_seq=self.s.head_seq(ep), sent_tick=None)
        self.j.log(iid, self.s.now(), "resumed", {"epoch": ep, "step": step_name}, f"{iid}:resumed:{ep}:{st['cursor_seq']}:{st['step_index']}")
        self.j.save(st); return st

    # ---------- satellite watch ----------
    def start_watch(self, assembly_id: str) -> dict:
        iid = f"watch:{assembly_id}"
        if self.j.get(iid):
            return self.j.get(iid)
        ep = self.s.epoch()
        st = {"id": iid, "wf": "satellite_watch", "params": {"assembly_id": assembly_id}, "step_index": 0, "phase": "HEALTHY",
              "status": "running", "reason": None, "epoch": ep, "cursor_seq": 0, "sent_tick": None, "last_tick": self.s.now()}
        self.j.log(iid, st["last_tick"], "started", {"assembly": assembly_id}, f"{iid}:started")
        self.j.save(st); return st

    def _advance_watch(self, st):
        aid, ep = st["params"]["assembly_id"], self.s.epoch()
        if ep != st["epoch"]:
            st["epoch"], st["cursor_seq"] = ep, 0  # watch is observational: re-anchor, record, keep watching
            self.j.log(st["id"], self.s.now(), "epoch_change", {"epoch": ep}, f"{st['id']}:epoch:{ep}")
        pulses = self.s.pulses(ep, max(WATCH["health_window_pulses"], WATCH["missing_pulses"]))
        if not pulses or pulses[-1]["seq"] <= st["cursor_seq"]:
            return st
        last = pulses[-1]; st["cursor_seq"], st["last_tick"] = last["seq"], last["tick"]

        def find(p):
            return next((a for a in p["data"].get("assemblies", []) if aid in (a.get("assembly_id"), a.get("label"))), None)
        cur = find(last)
        new, why = "HEALTHY", ""
        recent = pulses[-WATCH["missing_pulses"]:]
        if len(recent) >= WATCH["missing_pulses"] and not any(find(p) for p in recent):
            new, why = "LOST", f"absent from the last {WATCH['missing_pulses']} pulses (destroyed, scrapped or rolled back)"
        elif cur:
            hs = [a["health"] for p in pulses if (a := find(p)) and "health" in a]
            drop = (max(hs) - hs[-1]) if hs else 0.0
            if cur.get("has_fault") or cur.get("bus_temp_k", 0) > WATCH["temp_alert_k"] or cur.get("power_ratio", 1.0) < WATCH["min_power_ratio"]:
                new, why = "ALERT", (f"fault={cur.get('has_fault')} bus_temp_k={cur.get('bus_temp_k')} power_ratio={cur.get('power_ratio')}")
            elif hs and (drop >= WATCH["health_drop"] or hs[-1] < WATCH["min_health"]):
                new, why = "DEGRADED", f"health {hs[-1]:.2f} (fell {drop:.2f} within {len(hs)} pulses)"
        if new != st["phase"]:
            old, st["phase"] = st["phase"], new
            self.j.log(st["id"], last["tick"], "state", {"from": old, "to": new, "why": why},
                       f"{st['id']}:state:{ep}:{last['seq']}")
            if new in ("ALERT", "LOST") and self.analyzer:
                st["reason"] = why
                self.analyzer(st, f"{aid} {new}: {why}", {"pulse": cur})
        self.j.save(st); return st
