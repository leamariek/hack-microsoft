"""CLI: run the swarm in the sandbox (default) or, gated, against the real game.

  PYTHONPATH=. .venv/bin/python -m swarm.run --scenario nominal --budget 100000 --scale auto --ticks 3000 [--seed N]

Real game (never in tests):
  --live                       read the real stream (data/stream.db) and log what the swarm WOULD send; sends nothing
  --live --max-spend-usd N     the only way writes are enabled: allow_writes=True and the governor budget is N
"""
from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

from swarm.agents import (StateView, Strategist, Navigator, BLUEPRINTS_SANDBOX, BLUEPRINTS_LIVE, MATCH_END_TICK)
from swarm.executor import Swarm, LiveTransport

LOGS = Path(__file__).resolve().parent / "logs"


def build_swarm(transport, run_id: str, *, budget: float, scale: float, match_end_tick: int = MATCH_END_TICK,
                live: bool = False, dry_run: bool = True, cash_floor_frac: float = 0.10, hurdle: float = 1.5,
                max_sats: int = 10, stop_file: str = "swarm/STOP", approvals_file: str = "swarm/approvals.json",
                logs_dir: Path = LOGS, per_batch_limit: float | None = None, crash_after_send: int | None = None,
                fresh: bool = True, **kw):
    logs_dir = Path(logs_dir)
    logs_dir.mkdir(parents=True, exist_ok=True)
    state_db = str(logs_dir / f"{run_id}.gov.db")
    state_json = str(logs_dir / f"{run_id}.state.json")
    jsonl = str(logs_dir / f"{run_id}.jsonl")
    if fresh:
        for p in (state_db, state_db + "-wal", state_db + "-shm", state_json, jsonl):
            if os.path.exists(p):
                os.remove(p)
    sw = Swarm(transport, run_id, budget=budget, scale=scale, log_path=jsonl, state_db=state_db,
               state_path=state_json, stop_file=stop_file, approvals_file=approvals_file,
               cash_floor=cash_floor_frac * budget, per_batch_limit=per_batch_limit, match_end_tick=match_end_tick,
               hurdle=hurdle, max_sats=max_sats, live=live, dry_run=dry_run, crash_after_send=crash_after_send, **kw)
    return sw, sw.gov, sw.scribe, jsonl


def report(sw, gov, world=None, budget=None) -> dict:
    v = sw.view
    snap = world.snapshot() if world is not None else {}
    out = {"spent": round(gov.spent, 2), "budget": budget, "cash": v.cash,
           "sats_alive": snap.get("alive_sats", sum(1 for a in v.assemblies if a["kind"] == "satellite")),
           "end_value": snap.get("nev"), "doing_nothing": budget,
           "missions": [(m["k"], m["vehicle"], m["status"], m.get("stage")) for m in sw.board.get("missions", [])],
           "stopped_reason": sw.board.get("stopped"), **sw.counts,
           "governor_halted": gov.halted, "halt_reason": gov.halt_reason}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="nominal")
    ap.add_argument("--budget", type=float, default=100_000.0)
    ap.add_argument("--scale", default="auto")
    ap.add_argument("--ticks", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--run", default=None)
    ap.add_argument("--hurdle", type=float, default=1.5)
    ap.add_argument("--match-end", type=int, default=MATCH_END_TICK, help="tick the match ends (payback horizon)")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--max-spend-usd", type=float, default=None)
    a = ap.parse_args(argv)
    run_id = a.run or f"{'live' if a.live else a.scenario}-s{a.seed}-{int(time.time())}"
    world = None
    if a.live:
        writes = a.max_spend_usd is not None
        transport = LiveTransport(allow_writes=writes)
        budget = a.max_spend_usd if writes else 0.0
        scale = 1.0
        horizon = a.match_end
        dry = not writes
        print(f"LIVE {'WRITES ENABLED, cap $%.0f' % budget if writes else 'DRY RUN (no --max-spend-usd): nothing is sent'}")
    else:
        from swarm.world import World, SandboxTransport, auto_scale
        scale = auto_scale(a.budget) if a.scale == "auto" else float(a.scale)
        world = World(a.scenario, budget=a.budget, scale=scale, seed=a.seed,
                      db_path=str(LOGS.parent / "sandbox" / f"{run_id}.db"))
        transport = SandboxTransport(world)
        budget, horizon, dry = a.budget, int(getattr(world, 'match_end_tick', 0) or a.match_end), False
    sw, gov, scribe, jsonl = build_swarm(transport, run_id, budget=max(budget, 1.0), scale=scale, match_end_tick=horizon,
                                         live=a.live, dry_run=dry, hurdle=a.hurdle)
    # one line per decision batch
    orig = scribe.log

    def echo(tick, agent, event, reason, **kw):
        if event in ("send", "veto", "held", "halt", "stop") or (event == "note" and agent == "strategist"):
            print(f"t{tick} {agent:10s} {event:6s} {reason[:150]}")
        return orig(tick, agent, event, reason, **kw)
    scribe.log = echo
    sw.run(a.ticks)
    r = report(sw, gov, world, budget)
    print("\nFINAL REPORT")
    for k, v in r.items():
        print(f"  {k}: {v}")
    if world is not None:
        print(f"  end value ${r['end_value']:,.0f} vs doing nothing ${budget:,.0f} "
              f"({r['end_value'] - budget:+,.0f})")
    print(f"  log: {jsonl}")
    try:
        from swarm import logpage
        out = str(Path(jsonl).with_suffix(".html"))
        logpage.render(jsonl, out)
        print(f"  page: {out}")
    except Exception as e:
        print(f"  log page not rendered: {e}")
    return r


if __name__ == "__main__":
    main()
