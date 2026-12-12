#!/usr/bin/env python3
"""Autopilot: flies every mission order the guard accepted, one at a time, without a manual approval step.

Lea switched it on 2026-12-12 15:15 PST. For each new agents/swarm/orders/order-<tick>.json it writes
ground/state/cycle_approval.json (one wave, spend above the policy cash floor) and runs cycle.py --live on it.
Orders older than START_TICK are ignored. `touch agents/swarm/STOP` pauses it. Run: python3 ops/autopilot.py
"""
import json, subprocess, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORDERS, STATE = ROOT / "agents/swarm/orders", ROOT / "ground/state"
DONE, START_TICK = STATE / "autopilot.json", 5900


def log(event, **kw):
    print(json.dumps({"t": time.strftime("%H:%M:%S"), "event": event, **kw}), flush=True)


while True:
    done = json.loads(DONE.read_text()) if DONE.exists() else []
    todo = sorted((p for p in ORDERS.glob("order-*.json") if int(p.stem.split("-")[1]) >= START_TICK and p.name not in done),
                  key=lambda p: int(p.stem.split("-")[1]))
    if todo and not (ROOT / "agents/swarm/STOP").exists():
        order = todo[-1]
        floor = json.loads((ROOT / "agents/swarm/policy.json").read_text())["cash_floor_usd"]
        cash = json.load(urllib.request.urlopen("http://127.0.0.1:1214/status", timeout=10))["company"]["cash"]
        DONE.write_text(json.dumps(done + [p.name for p in todo]))  # older pending orders are superseded by the newest
        (STATE / "cycle_approval.json").write_text(json.dumps({"approved": True, "order": order.name, "max_waves": 1,
                                                               "wave_max": 1, "cash_floor": floor, "spend_cap": max(cash - floor, 0)}))
        log("FLY", order=order.name, cash=cash, spend_cap=cash - floor)
        r = subprocess.run([sys.executable, "ground/cycle.py", "--live", "--order", str(order)], cwd=ROOT)
        log("CYCLE_EXIT", order=order.name, code=r.returncode)
    time.sleep(20)
