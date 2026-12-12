"""Daemon ledger: data/control.db (separate from the ingestor's stream.db, which we only read).

Tables
  intents       one row per action we decided to send (state planned/sent/queued/confirmed/failed/ambiguous)
  receipts_seen every action_receipt / command_queued packet the daemon processed, and what it matched
  market_ticks  slow-loop pulls of the free public endpoints
  missions      resumable mission state (step, status, JSON data)
  daemon_cursor the daemon's own (stream_epoch, last_seq) read position in stream.db
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS intents (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    payload         TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    state           TEXT NOT NULL CHECK (state IN ('planned','sent','queued','confirmed','failed','ambiguous')),
    mission         TEXT,
    step            TEXT,
    tick_sent       INTEGER,
    seq_at_send     INTEGER,          -- last stream seq the daemon had seen when it sent
    epoch_at_send   INTEGER,
    send_order      INTEGER,
    receipt_seq     INTEGER,
    receipt_tick    INTEGER,
    created_id      TEXT,
    summary         TEXT,
    match_note      TEXT,             -- uncertainty of the receipt match, if any
    command_id      TEXT,
    est_cost_usd    REAL NOT NULL DEFAULT 0,
    attempts        INTEGER NOT NULL DEFAULT 0,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS intents_state ON intents(state);

CREATE TABLE IF NOT EXISTS receipts_seen (
    stream_epoch INTEGER NOT NULL,
    seq          INTEGER NOT NULL,
    tick         INTEGER,
    kind         TEXT NOT NULL,
    ok           INTEGER,
    summary      TEXT,
    created_id   TEXT,
    intent_id    TEXT,
    note         TEXT,
    PRIMARY KEY (stream_epoch, seq)
);

CREATE TABLE IF NOT EXISTS market_ticks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tick       INTEGER,
    endpoint   TEXT NOT NULL,
    status     TEXT NOT NULL,
    body       TEXT,
    fetched_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS market_ticks_ep ON market_ticks(endpoint, tick);

CREATE TABLE IF NOT EXISTS missions (
    mission_id TEXT PRIMARY KEY,
    step       TEXT NOT NULL,
    status     TEXT NOT NULL,       -- running | halted | done
    data       TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS daemon_cursor (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    stream_epoch INTEGER NOT NULL,
    last_seq     INTEGER NOT NULL
);
"""

# words that must appear in a receipt summary for it to plausibly belong to an action kind
KIND_HINTS: dict[str, tuple[str, ...]] = {
    "spot_trade": ("spot", "bought", "sold", "buy", "sell", "trade", "purchas"),
    "refuel_assembly": ("refuel", "fuel", "loaded", "propellant", "tank"),
    "upload_flight_software": ("compil", "upload", "flight software", "program", "gnc-"),
    "bind_flight_software": ("bound", "bind"),
    "launch_transit": ("launch", "transit", "liftoff", "scrub", "azimuth"),
    "draw_credit": ("credit", "drew", "draw", "loan"),
    "repay_credit": ("repay", "credit"),
    "post_market_order": ("order", "posted", "resting"),
    "cancel_market_order": ("cancel", "order"),
    "submit_rfp_bid": ("rfp", "bid"),
    "set_policy": ("policy",),
    "build_assembly": ("built", "build", "assembly", "kit"),
    "design_parametric_vehicle": ("design", "blueprint", "vehicle", "bp-"),
    "send_comms": ("comms", "message", "broadcast", "sent"),
}


def summary_score(kind: str, payload: dict, summary: str) -> int:
    """0 = no evidence this receipt belongs to this intent; higher = more specific evidence."""
    s = (summary or "").lower()
    hints = KIND_HINTS.get(kind, (kind.split("_")[0],))
    score = 2 if any(h in s for h in hints) else 0
    if score:
        for f in ("commodity", "assembly_id", "program_id", "destination_node", "rfp_id", "order_id", "name"):
            v = payload.get(f)
            if isinstance(v, str) and v and re.search(re.escape(v.lower()), s):
                score += 1
    return score


class Ledger:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # cursor -----------------------------------------------------------------------------
    def cursor(self) -> tuple[int, int]:
        r = self.db.execute("SELECT stream_epoch, last_seq FROM daemon_cursor WHERE id=1").fetchone()
        return (r[0], r[1]) if r else (-1, 0)

    def set_cursor(self, epoch: int, seq: int) -> None:
        self.db.execute("INSERT INTO daemon_cursor(id, stream_epoch, last_seq) VALUES (1, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET stream_epoch=excluded.stream_epoch, last_seq=excluded.last_seq",
                        (epoch, seq))

    # intents ----------------------------------------------------------------------------
    def get(self, intent_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM intents WHERE id=?", (intent_id,)).fetchone()

    def plan(self, intent_id: str, action: dict, key: str, *, mission=None, step=None,
             est_cost_usd: float = 0.0) -> sqlite3.Row:
        """Idempotent: an existing intent with this id is returned untouched."""
        now = time.time()
        self.db.execute(
            "INSERT OR IGNORE INTO intents(id, kind, payload, idempotency_key, state, mission, step, "
            "est_cost_usd, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (intent_id, action["kind"], json.dumps(action, sort_keys=True), key, "planned", mission, step,
             est_cost_usd, now, now))
        return self.get(intent_id)

    def mark_attempt(self, intent_id: str, tick: int, epoch: int, seq: int) -> None:
        """Written BEFORE the POST, so a crash mid-send still knows where to look for the receipt."""
        nxt = self.db.execute("SELECT COALESCE(MAX(send_order), 0) + 1 FROM intents").fetchone()[0]
        self.db.execute(
            "UPDATE intents SET attempts = attempts + 1, tick_sent = COALESCE(tick_sent, ?), "
            "seq_at_send = COALESCE(seq_at_send, ?), epoch_at_send = COALESCE(epoch_at_send, ?), "
            "send_order = COALESCE(send_order, ?), updated_at=? WHERE id=?",
            (tick, seq, epoch, nxt, time.time(), intent_id))

    def set_state(self, intent_id: str, state: str, **cols) -> None:
        sets = ", ".join(f"{k}=?" for k in cols)
        self.db.execute(f"UPDATE intents SET state=?, {sets + ', ' if sets else ''}updated_at=? WHERE id=?",
                        (state, *cols.values(), time.time(), intent_id))

    def awaiting(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM intents WHERE state IN ('sent','queued','ambiguous') "
                               "ORDER BY send_order").fetchall()

    def spent_estimate(self, since: float) -> float:
        r = self.db.execute("SELECT COALESCE(SUM(est_cost_usd),0) FROM intents WHERE state != 'planned' "
                            "AND updated_at >= ?", (since,)).fetchone()
        return float(r[0])

    # receipt reconciliation -------------------------------------------------------------
    def reconcile_packet(self, epoch: int, pkt: dict) -> dict | None:
        """Match one action_receipt / command_queued packet to a sent intent.

        Receipts do not echo the idempotency key, so we match on (a) the receipt arriving after
        the intent was sent (seq > seq_at_send in the same epoch), (b) the action kind's words
        in the summary, and (c) FIFO send order among equal candidates. Returns
        {"intent": id|None, "ok": bool, "note": str} and records it in receipts_seen.
        """
        kind, seq, data = pkt["kind"], int(pkt["seq"]), pkt.get("data") or {}
        if self.db.execute("SELECT 1 FROM receipts_seen WHERE stream_epoch=? AND seq=?", (epoch, seq)).fetchone():
            return None
        cands = [r for r in self.awaiting()
                 if r["epoch_at_send"] == epoch and r["seq_at_send"] is not None and seq > r["seq_at_send"]]
        note, match = "", None
        if kind == "command_queued" or (kind == "action_receipt" and data.get("command_id") and
                                        not data.get("created_id") and "queued" in (data.get("summary") or "").lower()):
            pool = [r for r in cands if r["state"] in ("sent", "ambiguous")]
            if pool:
                match = pool[0]
                note = "command_queued matched FIFO" + (f" among {len(pool)}" if len(pool) > 1 else "")
                self.set_state(match["id"], "queued", command_id=data.get("command_id"), match_note=note)
            self._seen(epoch, pkt, match["id"] if match else None, note or "no candidate")
            return {"intent": match["id"] if match else None, "ok": True, "queued": True, "note": note}

        summary = data.get("summary") or ""
        scored = [(summary_score(r["kind"], json.loads(r["payload"]), summary), r) for r in cands]
        best = max((s for s, _ in scored), default=0)
        if best > 0:
            top = [r for s, r in scored if s == best]
            match = top[0]
            if len(top) > 1:
                note = f"ambiguous: {len(top)} {match['kind']} intents scored equal; took earliest sent"
        elif len(cands) == 1:
            match = cands[0]
            note = "weak: summary has no kind keywords; only one intent awaiting"
        elif cands:
            note = f"unmatched: {len(cands)} intents awaiting, summary gave no evidence"
        if match is not None:
            ok = bool(data.get("ok"))
            self.set_state(match["id"], "confirmed" if ok else "failed", receipt_seq=seq,
                           receipt_tick=pkt.get("tick"), created_id=data.get("created_id"),
                           summary=summary, match_note=note or None)
        self._seen(epoch, pkt, match["id"] if match else None, note or ("matched" if match else "foreign/unmatched"))
        return {"intent": match["id"] if match else None, "ok": bool(data.get("ok")), "note": note,
                "summary": summary}

    def _seen(self, epoch: int, pkt: dict, intent_id: str | None, note: str) -> None:
        d = pkt.get("data") or {}
        self.db.execute("INSERT OR IGNORE INTO receipts_seen VALUES (?,?,?,?,?,?,?,?,?)",
                        (epoch, pkt["seq"], pkt.get("tick"), pkt["kind"],
                         None if d.get("ok") is None else int(bool(d.get("ok"))), d.get("summary"),
                         d.get("created_id"), intent_id, note))

    # missions ---------------------------------------------------------------------------
    def mission(self, mission_id: str) -> dict | None:
        r = self.db.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
        return None if r is None else {"step": r["step"], "status": r["status"], "data": json.loads(r["data"])}

    def save_mission(self, mission_id: str, step: str, status: str, data: dict) -> None:
        self.db.execute("INSERT INTO missions VALUES (?,?,?,?,?) ON CONFLICT(mission_id) DO UPDATE SET "
                        "step=excluded.step, status=excluded.status, data=excluded.data, updated_at=excluded.updated_at",
                        (mission_id, step, status, json.dumps(data), time.time()))

    # market -----------------------------------------------------------------------------
    def market_tick(self, tick: int | None, endpoint: str, status: str, body) -> None:
        self.db.execute("INSERT INTO market_ticks(tick, endpoint, status, body, fetched_at) VALUES (?,?,?,?,?)",
                        (tick, endpoint, status, None if body is None else json.dumps(body), time.time()))
