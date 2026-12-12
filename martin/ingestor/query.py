"""Read-side helpers over the ingestor's SQLite store. Safe to use while the ingestor runs (WAL).

CLI:  .venv/bin/python -m ingestor.query status|receipts|flights|events|weather|fills|log [N]
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    p = Path(path or os.environ.get("SPACERACE_DB", ROOT / "data" / "stream.db"))
    db = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def status(db) -> dict:
    cur = db.execute("SELECT * FROM cursor WHERE id = 1").fetchone()
    counts = {r["kind"]: r["n"] for r in db.execute("SELECT kind, COUNT(*) n FROM packets GROUP BY kind")}
    pulse = db.execute("SELECT tick, cash, credit_debt, clearance, wind_shear_ms FROM v_pulses "
                       "ORDER BY stream_epoch DESC, seq DESC LIMIT 1").fetchone()
    return {"cursor": dict(cur) if cur else None, "packets_by_kind": counts,
            "latest_pulse": dict(pulse) if pulse else None}


def latest_pulse(db) -> dict | None:
    row = db.execute("SELECT data FROM v_pulses ORDER BY stream_epoch DESC, seq DESC LIMIT 1").fetchone()
    return json.loads(row["data"]) if row else None


def receipts(db, n: int = 20):
    return [dict(r) for r in db.execute("SELECT * FROM v_receipts ORDER BY stream_epoch DESC, seq DESC LIMIT ?", (n,))]


def flights(db, n: int = 10):
    return [{k: r[k] for k in r.keys() if k != "data"}
            for r in db.execute("SELECT * FROM v_flights ORDER BY stream_epoch DESC, seq DESC LIMIT ?", (n,))]


def flight_trace(db, flight_id: str) -> dict | None:
    row = db.execute("SELECT data FROM v_flights WHERE flight_id = ? ORDER BY seq DESC LIMIT 1", (flight_id,)).fetchone()
    return json.loads(row["data"]) if row else None


def events(db, n: int = 20):
    return [dict(r) for r in db.execute("SELECT * FROM v_events ORDER BY stream_epoch DESC, seq DESC LIMIT ?", (n,))]


def weather(db, n: int = 16):
    return [dict(r) for r in db.execute(
        "SELECT tick, clearance, wind_shear_ms, next_clear_eta_ticks FROM v_pulses "
        "ORDER BY stream_epoch DESC, seq DESC LIMIT ?", (n,))]


def fills(db, n: int = 20):
    return [dict(r) for r in db.execute("SELECT * FROM v_fills ORDER BY stream_epoch DESC, seq DESC LIMIT ?", (n,))]


def stream_log(db, n: int = 20):
    return [dict(r) for r in db.execute("SELECT * FROM stream_log ORDER BY id DESC LIMIT ?", (n,))]


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    db = connect()
    fn = {"status": lambda: status(db), "receipts": lambda: receipts(db, n), "flights": lambda: flights(db, n),
          "events": lambda: events(db, n), "weather": lambda: weather(db, n), "fills": lambda: fills(db, n),
          "log": lambda: stream_log(db, n)}[cmd]
    print(json.dumps(fn(), indent=2, default=str))
