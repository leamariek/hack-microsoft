#!/usr/bin/env python3
"""Mission runner: sends one step (action batch) at a time and advances only on matching receipts.

  python3 ground/runner.py mission.json --dry-run           # validate and print the plan, no network
  python3 ground/runner.py mission.json --live [--approve-spend]

Behaviour:
- A step is done when len(actions) action_receipt packets, all ok, appear in match.db after the
  send cursor. Any failed receipt stops the run loudly (exit 2) and writes status=stopped.
- Before a step that holds on weather, home_weather.clearance == "scrub" holds (nothing sent).
  A receipt that reports a scrub also holds and re-sends under a new attempt key.
- Restart safe: state is a JSON file; the idempotency key is deterministic per
  (mission, run, step, attempt), so a repeated send after a crash is deduplicated by the server.
- No timeout ever re-sends. A step that gets no receipt within timeout_ticks stops the run.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import matchdb  # noqa: E402
import mission as mission_mod  # noqa: E402
from client import ApiError, idempotency_key  # noqa: E402

STATE_DIR = Path(__file__).resolve().parent / "state"
SCRUB_RE = re.compile(r"scrub|weather hold|held on pad|aborted safely", re.I)


class MissionStopped(Exception):
    """A failed receipt, timeout or refused send. The run is stopped, nothing is retried."""


def log(event: str, **kw):
    print(json.dumps({"t": round(time.time(), 3), "event": event, **kw}, separators=(",", ":")), flush=True)


def write_state(path: Path, st: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    os.replace(tmp, path)


def read_state(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def require_approval(m: dict, approved: bool):
    spend = mission_mod.spend_kinds_in(m)
    if spend and not approved:
        raise MissionStopped(f"mission contains money-spending actions {sorted(spend)}: needs approval "
                             "(--approve-spend by the lead, or the daemon approvals file)")


def dry_run(m: dict, run: int = 1) -> list[dict]:
    plan = []
    for i, s in enumerate(m["steps"]):
        plan.append({"step": s["id"], "n_actions": len(s["actions"]),
                     "kinds": [a["kind"] for a in s["actions"]],
                     "spends": [a["kind"] for a in s["actions"] if a["kind"] in mission_mod.SPEND_KINDS],
                     "holds_on_weather": _holds(s),
                     "key": idempotency_key(m["name"], run, s["id"], "a0")})
    return plan


def _holds(step: dict) -> bool:
    return step.get("hold_on_scrub", any(a["kind"] == "launch_transit" for a in step["actions"]))


class Runner:
    def __init__(self, m, client, db, state_path: Path, run: int = 1, approved: bool = False,
                 sleep=time.sleep, poll_s: float = 0.5, stop_file: Path | None = None, on_poll=None):
        self.m, self.client, self.db = m, client, db
        self.path, self.run, self.approved = state_path, run, approved
        self.sleep, self.poll_s, self.stop_file, self.on_poll = sleep, poll_s, stop_file, on_poll
        st = read_state(state_path)
        if st and st.get("mission") == m["name"] and st.get("run") == run:
            self.st = st
        else:
            self.st = {"mission": m["name"], "run": run, "step_index": 0, "attempt": 0, "phase": "pending",
                       "cursor": None, "sent_tick": None, "epoch": None, "key": None, "status": "running", "reason": None,
                       "receipts": [], "done_steps": []}
        if self.st["status"] == "stopped":
            self.st["status"] = "running"  # explicit restart by the operator after reading the reason
            self.st["reason"] = None
        self.save()

    def save(self):
        self.st["updated"] = time.time()
        write_state(self.path, self.st)

    def _stop_requested(self) -> bool:
        return bool(self.stop_file and self.stop_file.exists())

    def _tick(self):
        if self.on_poll:
            self.on_poll()
        self.sleep(self.poll_s)

    def _fail(self, reason: str):
        self.st.update(status="stopped", reason=reason)
        self.save()
        log("MISSION_STOPPED", mission=self.m["name"], run=self.run, step=self.cur_id, reason=reason)
        raise MissionStopped(reason)

    @property
    def cur_id(self):
        i = self.st["step_index"]
        return self.m["steps"][i]["id"] if i < len(self.m["steps"]) else None

    def execute(self) -> dict:
        require_approval(self.m, self.approved)
        while self.st["step_index"] < len(self.m["steps"]):
            self.run_step(self.m["steps"][self.st["step_index"]])
        self.st["status"] = "done"
        self.save()
        log("MISSION_DONE", mission=self.m["name"], run=self.run)
        return self.st

    def hold_for_weather(self, step):
        while matchdb.clearance(self.db) in ("scrub", None):  # review fix: no pulse means unknown weather, hold
            if self._stop_requested():
                self._fail("stop file present while holding on weather")
            if self.st["status"] != "holding":
                self.st["status"] = "holding"
                self.save()
                log("HOLD_WEATHER", step=step["id"])
            self._tick()
        if self.st["status"] == "holding":
            self.st["status"] = "running"
            self.save()
            log("WEATHER_CLEAR", step=step["id"])

    def _epoch_guard(self, sending: bool):
        """Review fix (rollback guard): a stream epoch change means the server rolled the world back.
        Receipts of the new epoch may belong to replayed ticks, so nothing is counted and nothing is sent."""
        e = matchdb.head(self.db)[0]
        seen = self.st.get("epoch")
        if seen is None:
            self.st["epoch"] = e
            self.save()
        elif seen != e:
            self._fail(f"stream epoch changed {seen} -> {e}: the world rolled back; state of step "
                       f"{self.cur_id} is unknown, reconcile by hand and restart with a new --run")

    def run_step(self, step):
        n = len(step["actions"])
        timeout = step.get("timeout_ticks", 60)
        while True:
            if self._stop_requested():
                self._fail("stop file present")
            self._epoch_guard(sending=self.st["phase"] == "pending")
            if self.st["phase"] == "pending":
                if _holds(step):
                    self.hold_for_weather(step)
                key = idempotency_key(self.m["name"], self.run, step["id"], f"a{self.st['attempt']}")
                self.st.update(phase="sending", key=key, cursor=list(matchdb.head(self.db)),
                               sent_tick=matchdb.latest_tick(self.db))
                self.save()  # persisted before the send: a crash re-sends the same key
            if self.st["phase"] in ("sending", "sent"):
                try:
                    r = self.client.send_actions(step["actions"], self.st["key"])
                except ApiError as e:
                    self._fail(f"send rejected: {e}")
                except Exception as e:  # ambiguous transport state: same key is safe, but stop and tell the lead
                    self._fail(f"send uncertain ({type(e).__name__}): key {self.st['key']} is safe to repeat")
                self.st["phase"] = "sent"
                self.save()
                log("SENT", step=step["id"], key=self.st["key"], queued=r.get("queued"), dedup=r.get("deduplicated"))
            res = self.wait_receipts(step, n, timeout)
            if res == "scrub":
                self.st.update(attempt=self.st["attempt"] + 1, phase="pending")
                self.save()
                continue
            self._epoch_guard(sending=False)
            self.st["done_steps"].append(step["id"])
            self.st.update(step_index=self.st["step_index"] + 1, attempt=0, phase="pending", cursor=None, key=None)
            self.save()
            log("STEP_DONE", step=step["id"])
            return

    def wait_receipts(self, step, n, timeout):
        cursor = tuple(self.st["cursor"])
        patterns = step.get("expect_summary")
        while True:
            self._epoch_guard(sending=False)
            got = matchdb.receipts_in_epoch(self.db, cursor[0], cursor[1])
            if len(got) >= n:
                got = got[:n]
                self.st["receipts"] = [{"seq": g["seq"], "tick": g["tick"], "ok": g["data"].get("ok"),
                                        "summary": g["data"].get("summary")} for g in got]
                bad = [g for g in got if not g["data"].get("ok")]
                if bad:
                    summ = " | ".join(str(b["data"].get("summary")) for b in bad)
                    if _holds(step) and SCRUB_RE.search(summ):
                        log("RECEIPT_SCRUB", step=step["id"], summary=summ)
                        return "scrub"
                    self._fail(f"failed receipt at tick {bad[0]['tick']}: {summ}")
                if any(g["data"].get("ok") and SCRUB_RE.search(str(g["data"].get("summary"))) for g in got) and _holds(step):
                    log("RECEIPT_SCRUB", step=step["id"])
                    return "scrub"
                if patterns:
                    for g, p in zip(got, patterns):
                        if p and not re.search(p, str(g["data"].get("summary"))):
                            self._fail(f"receipt summary {g['data'].get('summary')!r} does not match {p!r}")
                return "ok"
            if matchdb.latest_tick(self.db, cursor[0]) - (self.st["sent_tick"] or 0) > timeout:
                self._fail(f"no receipts for step {step['id']} within {timeout} ticks "
                           f"({len(got)}/{n}); NOT re-sending, check the stream")
            if self._stop_requested():
                self._fail("stop file present")
            self._tick()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mission")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--live", action="store_true")
    ap.add_argument("--approve-spend", action="store_true", help="lead only: allow money-spending actions")
    ap.add_argument("--run", type=int, default=1)
    a = ap.parse_args(argv)
    try:
        m = mission_mod.load(a.mission)
    except Exception as e:
        print(f"INVALID MISSION: {e}", file=sys.stderr)
        return 1
    if a.dry_run:
        print(json.dumps({"mission": m["name"], "dry_run": True, "plan": dry_run(m, a.run)}, indent=1))
        return 0
    import env
    from client import Client
    cfg = env.load()
    r = Runner(m, Client(cfg["api"], cfg["token"]), matchdb.connect(cfg["db"]),
               STATE_DIR / f"{m['name']}.run{a.run}.json", run=a.run, approved=a.approve_spend,
               stop_file=STATE_DIR / "STOP")
    try:
        r.execute()
    except MissionStopped as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
