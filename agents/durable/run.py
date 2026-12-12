#!/usr/bin/env python3
"""Operator CLI for the durable workflows. Reads ground/match.db read-only; sends no game action.

  python3 run.py probe [--post]              learn the Durable API shape (GETs only; --post sends one test row)
  python3 run.py capacity                    how many launch cycles cash and the pad allow (from match.db)
  python3 run.py start-cycle ID [--no-lifter]   create a launch-cycle instance
  python3 run.py watch ASSEMBLY              create a satellite-watch instance
  python3 run.py intent ID                   what to dispatch next (and what blocks it)
  python3 run.py sent ID                     lead/daemon calls this right after POSTing the step
  python3 run.py tick                        advance every instance once, analyse failures, mirror outbox
  python3 run.py loop [SECONDS]              tick forever (default 2 s), for the Azure replica
  python3 run.py resume ID [--step NAME]     lead re-anchors after a HELD or FAILED
  python3 run.py status
  python3 run.py replay                      prove the engine on the recorded stream (temp journal)
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import make_analyzer  # noqa: E402
from durable_client import DurableClient, load_env  # noqa: E402
from workflows import LAUNCH_CYCLE, Engine, Journal, Stream  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CYCLE_COST = {"lifter": 185_153, "kit": 206_460, "fuel": 102_000}  # from receipts at ticks 936, 1004, 1082


def open_db() -> sqlite3.Connection:
    load_env()
    p = os.environ.get("SPACERACE_DB", str(ROOT / "ground" / "match.db"))
    db = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)
    db.execute("PRAGMA query_only=1")
    return db


def build(journal_path=None, max_tick=None, auto_sent=False):
    j = Journal(journal_path) if journal_path else Journal()
    s = Stream(open_db(), max_tick)
    return j, s, Engine(j, s, DurableClient(), make_analyzer(s, j), auto_sent)


def capacity(s: Stream) -> dict:
    p = (s.pulses(s.epoch(), 1) or [{"data": {}}])[-1]["data"]
    cash = p.get("cash", 0.0)
    per = sum(CYCLE_COST.values())
    return {"cash": cash, "cost_per_cycle_usd": per, "cycles_by_cash": int(cash // per),
            "pad_rule": "one cycle holds the pad lease from buy_fuel to launch receipt; build_lifter, pack_kit and bind_ascent "
                        "of the next cycle run in parallel, so launches are paced by pad turnaround, not by the whole cycle",
            "note": "cost per cycle is from real receipts; one more satellite adds about 1,050 to 1,230 USD per tick "
                    f"(README Phase 3), so payback is about {per / 1230:.0f} to {per / 1050:.0f} ticks"}


def tick_all(e: Engine):
    out = []
    for st in e.j.all():
        st = e.advance(st["id"])
        out.append((st["id"], st["wf"], st["status"], st["phase"], LAUNCH_CYCLE[st["step_index"]].name
                    if st["wf"] == "launch_cycle" and st["step_index"] < len(LAUNCH_CYCLE) else "-", st["reason"]))
    sent, pending = e.j.flush(e.client)
    return out, sent, pending


def replay() -> int:
    """Cycle 1 from the recorded stream: it spans a server rollback (epoch 6 to 7) and ends without a scrap receipt."""
    with tempfile.TemporaryDirectory() as td:
        j = Journal(Path(td) / "j.db")
        s = Stream(open_db(), 943, 6)
        e = Engine(j, s, None, make_analyzer(s, j, Path(td) / "f", ask=lambda b: None), auto_sent=True)
        iid = "replay-cycle-1"
        st = e.start_cycle(iid, build_lifter=False)
        first = s.db.execute("SELECT MIN(seq) FROM packets WHERE stream_epoch=6 AND kind='action_receipt' AND tick>=925").fetchone()[0]
        st["cursor_seq"] = first - 1; j.save(st)
        for _ in range(12):
            e.advance(iid)
        r = j.get(iid); step = LAUNCH_CYCLE[r["step_index"]].name
        print(f"epoch 6, tick 943: {r['status']} at step {step} ({r['phase']})")
        s.max_tick, s.max_epoch = 946, 7
        e.advance(iid); r = j.get(iid)
        print(f"epoch 7 arrives:   {r['status']} | {r['reason']}")
        first7 = s.db.execute("SELECT MIN(seq) FROM packets WHERE stream_epoch=7 AND kind='action_receipt' AND tick>=943").fetchone()[0]
        e.resume(iid, "deploy_kit"); st = j.get(iid); st["cursor_seq"] = first7 - 1; j.save(st)  # lead verified, re-anchor
        for _ in range(6):
            e.advance(iid)
        r = j.get(iid); print(f"after resume, tick 946: {r['status']} at step {LAUNCH_CYCLE[r['step_index']].name} ({r['phase']})")
        s.max_tick = 1100
        e.advance(iid); r = j.get(iid)
        print(f"tick 1100:         {r['status']} | {r['reason']}")
        print("history:", [h["type"] + (":" + h["data"]["step"] if h["data"].get("step") else "") for h in j.history(iid, 40)])
        s.max_tick = 1237
        for aid in ("asm-37471", "asm_starter_lifter_1"):
            w = e.advance(e.start_watch(aid)["id"]); print(f"watch {aid}: {w['phase']} {w['reason'] or ''}")
        print("analysis bundles written:", len(list((Path(td) / "f").glob("*.json"))))
    return 0


def main(argv):
    if not argv:
        print(__doc__); return 1
    c, a = argv[0], argv[1:]
    if c == "replay":
        return replay()
    if c == "probe":
        r = DurableClient().probe(post="--post" in a)
        (Path(__file__).resolve().parent / "probe.json").write_text(json.dumps(r, indent=1))  # key is scrubbed
        print(json.dumps(r, indent=1)); return 0 if "error" not in r else 2
    j, s, e = build()
    if c == "capacity":
        print(json.dumps(capacity(s), indent=1))
    elif c == "start-cycle":
        print(json.dumps(e.start_cycle(a[0], "--no-lifter" not in a)))
    elif c == "watch":
        print(json.dumps(e.start_watch(a[0])))
    elif c == "intent":
        print(json.dumps(e.intent(a[0]), indent=1))
    elif c == "sent":
        print(json.dumps(e.mark_sent(a[0])))
    elif c == "resume":
        print(json.dumps(e.resume(a[0], a[a.index("--step") + 1] if "--step" in a else None)))
    elif c in ("tick", "status", "loop"):
        while True:
            out, sent, pending = tick_all(e)
            for row in out:
                print(json.dumps(row))
            print(json.dumps({"durable_enabled": e.client.enabled, "mirrored_now": sent, "outbox_pending": pending}))
            if c != "loop":
                break
            time.sleep(float(a[0]) if a else 2.0)
    else:
        print(__doc__); return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
