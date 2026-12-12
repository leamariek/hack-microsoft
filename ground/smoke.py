#!/usr/bin/env python3
"""Live zero-cost smoke check: whoami ($0) and a read of match.db. Sends no action, calls no metered endpoint."""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env  # noqa: E402
import matchdb  # noqa: E402
import status  # noqa: E402
from client import Client  # noqa: E402


def main() -> int:
    cfg = env.load()
    who = Client(cfg["api"], cfg["token"]).whoami()
    keep = ("company_id", "name", "tick", "cash_usd", "home_spaceport_id", "stream_latest_seq", "connected")
    print("whoami:", json.dumps({k: who.get(k) for k in keep}))
    db = matchdb.connect(cfg["db"])
    head = matchdb.head(db)
    lt = matchdb.latest_tick(db)
    print("db head (epoch, seq):", head, "latest tick:", lt)
    st = status.build_status(cfg["db"])
    print("status ok:", st.get("ok"), "weather:", (st.get("home_weather") or {}).get("clearance"))
    lag_seq = (who.get("stream_latest_seq") or 0) - head[1]
    lag_tick = (who.get("tick") or 0) - lt
    print(f"ingestor lag: {lag_seq} seq, {lag_tick} ticks")
    ok = st.get("ok") and lag_tick < 16
    print("SMOKE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
