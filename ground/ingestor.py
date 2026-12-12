#!/usr/bin/env python3
"""Space Race stream ingestor: persists every CompanyStreamPacket to SQLite WAL.

The match server keeps only the last 16 ticks, so this process must run from
tick 0 and never miss a packet. Packets are keyed by (stream_epoch, seq).

Run:  set -a; . ./.env; set +a; uv run --with websockets --with httpx ground/ingestor.py
Env:  SPACERACE_API_URL, SPACERACE_API_TOKEN, optional SPACERACE_DB (default ground/match.db)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys

import httpx
import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env as _env  # noqa: E402

_cfg = _env.load()
API, TOKEN, DB_PATH = _cfg["api"], _cfg["token"], _cfg["db"]
HEADERS = {"Authorization": f"Bearer {TOKEN}", "X-Spacerace-Source": "daemon", "Accept-Encoding": "gzip"}
BACKOFF = [0.5, 1, 2, 5]

logging.basicConfig(level=logging.INFO, format='{"t":"%(asctime)s","lvl":"%(levelname)s","msg":"%(message)s"}')
log = logging.getLogger("ingestor")


def open_db(path: str = DB_PATH) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS packets(
            stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER NOT NULL,
            kind TEXT NOT NULL, data TEXT NOT NULL,
            PRIMARY KEY (stream_epoch, seq)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS packets_kind_tick ON packets(kind, tick);
        CREATE INDEX IF NOT EXISTS packets_tick ON packets(tick);
        CREATE TABLE IF NOT EXISTS cursor(id INTEGER PRIMARY KEY CHECK (id=1), stream_epoch INTEGER, last_seq INTEGER);
        CREATE TABLE IF NOT EXISTS gaps(id INTEGER PRIMARY KEY AUTOINCREMENT, stream_epoch INTEGER, from_seq INTEGER, to_seq INTEGER, note TEXT);
        """
    )
    return db


def get_cursor(db: sqlite3.Connection) -> tuple[int | None, int]:
    row = db.execute("SELECT stream_epoch, last_seq FROM cursor WHERE id=1").fetchone()
    return (row[0], row[1]) if row else (None, 0)


def save_packet(db: sqlite3.Connection, epoch: int, p: dict) -> None:
    """Insert packet and advance the cursor in one transaction."""
    db.execute("BEGIN")
    try:
        db.execute(
            "INSERT OR IGNORE INTO packets VALUES (?,?,?,?,?)",
            (epoch, p["seq"], p.get("tick", 0), p["kind"], json.dumps(p.get("data", {}), separators=(",", ":"))),
        )
        db.execute(
            "INSERT INTO cursor(id, stream_epoch, last_seq) VALUES (1,?,?) "
            "ON CONFLICT(id) DO UPDATE SET stream_epoch=excluded.stream_epoch, "
            "last_seq=CASE WHEN cursor.stream_epoch=excluded.stream_epoch "
            "THEN MAX(cursor.last_seq, excluded.last_seq) ELSE excluded.last_seq END",
            (epoch, p["seq"]),
        )
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise


def set_cursor(db: sqlite3.Connection, epoch: int, last_seq: int) -> None:
    db.execute(
        "INSERT INTO cursor(id, stream_epoch, last_seq) VALUES (1,?,?) "
        "ON CONFLICT(id) DO UPDATE SET stream_epoch=excluded.stream_epoch, last_seq=excluded.last_seq",
        (epoch, last_seq),
    )


async def backfill(client: httpx.AsyncClient, db: sqlite3.Connection, epoch: int | None, after_seq: int) -> tuple[int | None, int]:
    """HTTP gap recovery over the 16-tick ring buffer. Returns (epoch, last_seq)."""
    while True:
        r = await client.get("/v1/company/stream", params={"after_seq": after_seq, "limit": 1000})
        r.raise_for_status()
        body = r.json()
        # The HTTP cursor stopped sending stream_epoch (seen 12:22 PST): keep the
        # epoch we already hold (from the cursor or the WS hello) instead of 0.
        srv_epoch = body.get("stream_epoch", epoch if epoch is not None else 0)
        if epoch is not None and srv_epoch != epoch:
            log.warning("epoch reset %s -> %s during backfill", epoch, srv_epoch)
            after_seq = 0
        epoch = srv_epoch
        if body.get("min_available_seq") and body["min_available_seq"] > after_seq + 1 and after_seq > 0:
            db.execute(
                "INSERT INTO gaps(stream_epoch, from_seq, to_seq, note) VALUES (?,?,?,?)",
                (epoch, after_seq + 1, body["min_available_seq"] - 1, "evicted before backfill"),
            )
            log.error("DATA LOSS: seq %s..%s evicted", after_seq + 1, body["min_available_seq"] - 1)
        for p in body.get("packets", []):
            save_packet(db, epoch, p)
            after_seq = max(after_seq, p["seq"])
        set_cursor(db, epoch, after_seq)
        if not body.get("has_more"):
            return epoch, after_seq


async def run_once(db: sqlite3.Connection) -> None:
    async with httpx.AsyncClient(base_url=API, headers=HEADERS, timeout=15) as client:
        epoch, last_seq = get_cursor(db)
        epoch, last_seq = await backfill(client, db, epoch, last_seq)
        t = await client.post("/v1/company/ws-ticket")
        t.raise_for_status()
        ticket = t.json()["ticket"]
    ws_url = API.replace("https://", "wss://").replace("http://", "ws://")
    url = f"{ws_url}/ws/company/stream?ticket={ticket}&after_seq={last_seq}"
    async with websockets.connect(url, max_size=None, ping_interval=20) as ws:
        async for raw in ws:
            p = json.loads(raw)
            if p.get("kind") == "hello":
                if epoch is not None and p.get("stream_epoch") != epoch:
                    log.warning("hello epoch %s != stored %s: resetting cursor", p.get("stream_epoch"), epoch)
                    epoch, last_seq = p["stream_epoch"], 0
                    set_cursor(db, epoch, 0)
                    return  # reconnect with after_seq=0
                epoch = p.get("stream_epoch", epoch or 0)
                log.info("hello tick=%s latest_seq=%s min_avail=%s", p.get("current_tick"), p.get("latest_seq"), p.get("min_available_seq"))
                continue
            if p.get("kind") == "stream_lagged":
                log.warning("stream_lagged: backfilling over HTTP")
                async with httpx.AsyncClient(base_url=API, headers=HEADERS, timeout=15) as c3:
                    epoch, last_seq = await backfill(c3, db, epoch, last_seq)
                continue
            if "seq" not in p:
                continue
            if p["seq"] > last_seq + 1 and last_seq > 0:
                log.warning("seq jump %s -> %s: backfilling over HTTP", last_seq, p["seq"])
                async with httpx.AsyncClient(base_url=API, headers=HEADERS, timeout=15) as c2:
                    epoch, last_seq = await backfill(c2, db, epoch, last_seq)
            save_packet(db, epoch or 0, p)
            last_seq = max(last_seq, p["seq"])


async def main() -> None:
    db = open_db()
    attempt = 0
    while True:
        try:
            await run_once(db)
            attempt = 0
        except (httpx.HTTPError, websockets.WebSocketException, OSError) as e:
            delay = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            log.warning("disconnected (%s): retry in %ss", type(e).__name__, delay)
            attempt += 1
            await asyncio.sleep(delay)


# ---- query helpers (import these from agents and the control loop) ----

def latest(db: sqlite3.Connection, kind: str, n: int = 1) -> list[dict]:
    rows = db.execute(
        "SELECT tick, seq, data FROM packets WHERE kind=? ORDER BY stream_epoch DESC, seq DESC LIMIT ?", (kind, n)
    ).fetchall()
    return [{"tick": t, "seq": s, "data": json.loads(d)} for t, s, d in rows]


def since(db: sqlite3.Connection, tick: int, kinds: tuple[str, ...] | None = None) -> list[dict]:
    q = "SELECT tick, seq, kind, data FROM packets WHERE tick>=?"
    args: list = [tick]
    if kinds:
        q += " AND kind IN (%s)" % ",".join("?" * len(kinds))
        args += list(kinds)
    q += " ORDER BY stream_epoch, seq"
    return [{"tick": t, "seq": s, "kind": k, "data": json.loads(d)} for t, s, k, d in db.execute(q, args)]


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
