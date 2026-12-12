"""Free public GETs only (read-only client): macro, rfps, health, leaderboard, catalog.
Writes autopilot/data/live_<name>.json and appends the macro to autopilot/data/macro_history.jsonl.
usage: PYTHONPATH=. .venv/bin/python -m autopilot.fetch_public"""
from __future__ import annotations

import json
import time
from pathlib import Path

from client.api import SpaceRaceClient

OUT = Path(__file__).resolve().parent / "data"


def main() -> None:
    OUT.mkdir(exist_ok=True)
    c = SpaceRaceClient.from_env(allow_writes=False, allow_metered=False, source="custom")
    got = {}
    for name, fn in (("health", c.health), ("macro", c.macro), ("rfps", c.rfps),
                     ("leaderboard", c.leaderboard), ("catalog", lambda: c.get("/v1/catalog"))):
        try:
            got[name] = fn()
            (OUT / f"live_{name}.json").write_text(json.dumps(got[name]))
            print("ok", name)
        except Exception as exc:  # noqa: BLE001
            print("fail", name, type(exc).__name__, str(exc)[:120])
    if "macro" in got:
        with open(OUT / "macro_history.jsonl", "a") as f:
            f.write(json.dumps({"at": time.time(), "tick": got.get("health", {}).get("tick"),
                                "macro": got["macro"]}) + "\n")


if __name__ == "__main__":
    main()
