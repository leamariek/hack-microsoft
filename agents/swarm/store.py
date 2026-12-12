"""Decision log of the swarm: one SQLite file, append only. Judges read this through /status."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

DB = Path(__file__).resolve().parent / "swarm.db"


def connect(path: Path = DB) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), isolation_level=None, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS decisions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, tick INTEGER, agent TEXT, trigger TEXT,
            key TEXT UNIQUE, model TEXT, source TEXT, output TEXT, guard TEXT, guard_reason TEXT,
            latency_ms INTEGER, tokens_in INTEGER, tokens_out INTEGER);
        CREATE TABLE IF NOT EXISTS samples(tick INTEGER, node TEXT, debris_t REAL, risk_pct REAL, PRIMARY KEY(tick, node));
        CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
        """
    )
    return db


def record(db, tick, agent, trigger, key, output, guard="n/a", guard_reason="", model="", source="", latency_ms=0, usage=(0, 0)) -> bool:
    """Returns False when this key was already decided: a restart never decides the same thing twice."""
    cur = db.execute(
        "INSERT OR IGNORE INTO decisions(ts,tick,agent,trigger,key,model,source,output,guard,guard_reason,latency_ms,tokens_in,tokens_out)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (time.strftime("%H:%M:%S"), tick, agent, trigger, key, model, source, json.dumps(output, default=str), guard, guard_reason,
         latency_ms, usage[0], usage[1]))
    return cur.rowcount == 1


def seen(db, key) -> bool:
    return db.execute("SELECT 1 FROM decisions WHERE key=?", (key,)).fetchone() is not None


def last(db, agent, n=1) -> list[dict]:
    rows = db.execute("SELECT id,ts,tick,agent,trigger,source,output,guard,guard_reason,model,latency_ms FROM decisions"
                      " WHERE agent=? ORDER BY id DESC LIMIT ?", (agent, n)).fetchall()
    return [_row(r) for r in rows]


def recent(db, n=30) -> list[dict]:
    rows = db.execute("SELECT id,ts,tick,agent,trigger,source,output,guard,guard_reason,model,latency_ms FROM decisions"
                      " ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    return [_row(r) for r in rows]


def _row(r) -> dict:
    return {"id": r[0], "ts": r[1], "tick": r[2], "agent": r[3], "trigger": r[4], "source": r[5], "output": json.loads(r[6]),
            "guard": r[7], "guard_reason": r[8], "model": r[9], "latency_ms": r[10]}


def kv_get(db, k, default=None):
    row = db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def kv_set(db, k, v):
    db.execute("INSERT INTO kv(k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, default=str)))
