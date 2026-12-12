"""`python -m autopilot.run` : run the satellite autopilot. DRY-RUN unless all live flags are given.

  PYTHONPATH=. .venv/bin/python -m autopilot.run                       # dry-run, one cycle, prints the plan's actions
  PYTHONPATH=. .venv/bin/python -m autopilot.run --loop                # dry-run every tick (Ctrl-C to stop)
  PYTHONPATH=. .venv/bin/python -m autopilot.run --live --max-spend-usd 700000 --plan autopilot/plan.json --loop

Flags: --live sends for real (needs --max-spend-usd and --plan too); --max-spend-usd caps the autopilot's total
spend; --cash-floor (default 500000) blocks any spending step that would leave less cash; --risk-limit (default 20)
blocks build/launch when the target orbit's collision risk is higher; `touch autopilot/STOP` halts sending at once.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .controller import HERE, ROOT, Controller, Limits, StreamView


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", type=Path, default=None)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--max-spend-usd", type=float, default=None)
    ap.add_argument("--cash-floor", type=float, default=500_000.0)
    ap.add_argument("--risk-limit", type=float, default=20.0)
    ap.add_argument("--stream", type=Path, default=ROOT / "data" / "stream.db")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--period", type=float, default=2.5)
    a = ap.parse_args(argv)
    if a.live and (a.max_spend_usd is None or a.max_spend_usd <= 0 or a.plan is None):
        raise SystemExit("--live requires --max-spend-usd N (> 0) AND --plan PATH")
    plan_path = a.plan or HERE / "plan.json"
    plan = json.loads(plan_path.read_text())
    client = None
    if a.live:
        from client.api import SpaceRaceClient
        client = SpaceRaceClient.from_env(allow_writes=True, timeout=30, source="custom")
    c = Controller(plan, StreamView(a.stream), client=client, live=a.live,
                   limits=Limits(max_spend_usd=a.max_spend_usd or 0.0, cash_floor=a.cash_floor, risk_limit_pct=a.risk_limit),
                   state_path=HERE / "data" / (f"state_{plan.get('plan_id', 'ap1')}" + ("" if a.live else "_dryrun") + ".json"))
    print(f"autopilot plan {plan.get('plan_id')} {plan.get('n_sats')} x {plan.get('sat')} -> {plan.get('orbit')} "
          f"({'LIVE' if a.live else 'DRY-RUN'}, cap ${a.max_spend_usd or 0:,.0f}, floor ${a.cash_floor:,.0f}, risk <= {a.risk_limit} %)")
    if not a.live:
        print("full action list for the next unit (placeholders = ids known only after receipts):")
        for key, acts in c.preview():
            print(f"  {key}: {json.dumps(acts)}")
    while True:
        st = c.step()
        w = c.watchdog()
        print(f"tick {w.get('tick')} status {st} cash {w.get('cash')} rev/tick {w.get('rev_per_tick')} "
              f"roi {w.get('rolling_roi')} fleet {w.get('fleet')}")
        if not a.loop or st in ("halted", "complete", "stopped"):
            return 0
        time.sleep(a.period)


if __name__ == "__main__":
    raise SystemExit(main())
