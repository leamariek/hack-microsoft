"""Read-only access to ground/match.db (written only by ingestor.py)."""
from __future__ import annotations

import json
import sqlite3


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    db.execute("PRAGMA query_only=1")
    return db


def head(db) -> tuple[int, int]:
    """(stream_epoch, seq) of the newest packet, (0, 0) if empty."""
    r = db.execute("SELECT stream_epoch, seq FROM packets ORDER BY stream_epoch DESC, seq DESC LIMIT 1").fetchone()
    return (r[0], r[1]) if r else (0, 0)


def latest(db, kind: str):
    r = db.execute("SELECT tick, seq, data FROM packets WHERE kind=? ORDER BY stream_epoch DESC, seq DESC LIMIT 1",
                   (kind,)).fetchone()
    return {"tick": r[0], "seq": r[1], "data": json.loads(r[2])} if r else None


def latest_tick(db) -> int:
    r = db.execute("SELECT MAX(tick) FROM packets").fetchone()
    return r[0] or 0


def receipts_after(db, cursor: tuple[int, int]) -> list[dict]:
    rows = db.execute(
        "SELECT stream_epoch, seq, tick, data FROM packets WHERE kind='action_receipt' "
        "AND (stream_epoch>? OR (stream_epoch=? AND seq>?)) ORDER BY stream_epoch, seq",
        (cursor[0], cursor[0], cursor[1])).fetchall()
    return [{"epoch": e, "seq": s, "tick": t, "data": json.loads(d)} for e, s, t, d in rows]


def clearance(db) -> str | None:
    p = latest(db, "telemetry_pulse")
    return (p["data"].get("home_weather") or {}).get("clearance") if p else None


def recent(db, kind: str, n: int) -> list[dict]:
    rows = db.execute("SELECT tick, seq, data FROM packets WHERE kind=? ORDER BY stream_epoch DESC, seq DESC LIMIT ?",
                      (kind, n)).fetchall()
    return [{"tick": t, "seq": s, "data": json.loads(d)} for t, s, d in rows]
