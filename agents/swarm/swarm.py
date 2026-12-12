#!/usr/bin/env python3
"""Star Fleet agent swarm: a persistent service that decides on its own, on triggers from our database.

  uv run --with anthropic agents/swarm/swarm.py run       # the service (tmux window `swarm`)
  uv run --with anthropic agents/swarm/swarm.py once      # one pass of every due agent, then exit
  python3 agents/swarm/swarm.py status                    # JSON for /status and the judges
  touch agents/swarm/STOP                                 # the service idles until the file is removed

Triggers: sentinel every 40 ticks, treasurer every 100, post-mortem on new loss events, planner when sentinel and
treasurer are current, flight software when the planner needs a qualification. With SWARM_STEWARDS=1 the steward pool
(one Sonnet agent per asset) and the durable layer run every 2 ticks. Nothing here sends a game action.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agents  # noqa: E402
import context as cx  # noqa: E402
import fs_runner  # noqa: E402
import orchestrator  # noqa: E402
import guard  # noqa: E402
import llm  # noqa: E402
import store  # noqa: E402



def stewards_pass(db, mdb, client, tick):
    """Steward pool and durable layer. Off until Lea switches it on with SWARM_STEWARDS=1."""
    if os.environ.get("SWARM_STEWARDS") != "1":
        return None
    import durable
    import pool
    d = durable.Durable(mdb)
    pulse = cx.pulse(mdb)
    p = pool.Pool(db, d)
    done = p.run(p.due(pulse, mdb), {a["assembly_id"] for a in pulse.get("assemblies") or []})
    d.advance_all()
    mirror = d.flush()
    store.kv_set(db, "durable_status", d.status())
    return {"summary": f"{len(done)} stewards decided, {mirror['pending']} journal rows waiting for Durable"} if done else None


ORDER = [("orchestrator", orchestrator.orchestrate, 1), ("sentinel", agents.sentinel, 40), ("post_mortem", agents.post_mortem, 5), ("treasurer", agents.treasurer, 100),
         ("planner", agents.planner, 50), ("flight_software", agents.flight_software, 25),
         ("flight_software_run", fs_runner.flight_software_run, 4), ("stewards", stewards_pass, 2)]


def log(event, **kw):
    print(json.dumps({"t": time.strftime("%H:%M:%S"), "event": event, **kw}, default=str), flush=True)


def one_pass(db, mdb, client, force=False) -> int:
    tick = cx.pulse(mdb).get("tick") or 0
    ran = 0
    for name, fn, every in ORDER:
        last = store.kv_get(db, f"ran:{name}", -10**9)
        if not force and tick - last < every:
            continue
        try:
            out = fn(db, mdb, client, tick)
            store.kv_set(db, f"ran:{name}", tick)
            if out is not None:
                ran += 1
                d = store.last(db, {"flight_software_run": "flight_software", "stewards": "steward"}.get(name, name), 1)
                log("decision", agent=name, tick=tick, source=d[0]["source"] if d else "", guard=d[0]["guard"] if d else "",
                    summary=str(out.get("summary") or out.get("reason") or out.get("cause") or out.get("verdict") or "")[:200])
        except Exception as e:  # one agent failing never stops the others
            log("agent_error", agent=name, tick=tick, error=f"{type(e).__name__}: {e}"[:300], trace=traceback.format_exc()[-400:])
    write_status(db, tick)
    return ran


def status(db, tick=None) -> dict:
    ok, why = llm.available()
    return {"tick": tick, "claude": "ready" if ok else why, "policy": guard.load("policy.json"),
            "qualified": guard.load("qualified.json"),
            "agents": {name: {"every_ticks": every, "last_run_tick": store.kv_get(db, f"ran:{name}"),
                              "last": (store.last(db, name, 1) or [None])[0]} for name, _, every in ORDER},
            "durable": store.kv_get(db, "durable_status"),
            "orders": sorted(f.name for f in (HERE / "orders").glob("*.json")),
            "decisions_total": db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0],
            "decisions": store.recent(db, 25)}


def write_status(db, tick):
    (HERE / "status.json").write_text(json.dumps(status(db, tick), indent=1, default=str))


def main(argv) -> int:
    cmd = argv[1] if len(argv) > 1 else "status"
    db = store.connect()
    if cmd == "status":
        print(json.dumps(status(db), indent=1, default=str))
        return 0
    mdb, client = cx.open_all()
    if cmd == "once":
        print("decisions:", one_pass(db, mdb, client, force=True))
        return 0
    ok, why = llm.available()
    log("swarm_started", claude="ready" if ok else why)
    while True:
        if (HERE / "STOP").exists():
            log("held", reason="STOP file")
            time.sleep(15)
            continue
        try:
            one_pass(db, mdb, client)
        except Exception as e:
            log("pass_error", error=f"{type(e).__name__}: {e}"[:300])
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
