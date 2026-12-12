"""SQLite WAL store for the company stream, keyed by (stream_epoch, seq).

The cursor row is updated in the same transaction as each packet insert, so a
crash can never leave the cursor ahead of what is on disk.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS packets (
    stream_epoch INTEGER NOT NULL,
    seq          INTEGER NOT NULL,
    tick         INTEGER,
    kind         TEXT NOT NULL,
    data         TEXT NOT NULL,
    source       TEXT NOT NULL,          -- ws | backfill
    received_at  REAL NOT NULL,
    PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS packets_kind_tick ON packets(kind, tick);
CREATE INDEX IF NOT EXISTS packets_tick ON packets(tick);

CREATE TABLE IF NOT EXISTS cursor (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    stream_epoch INTEGER NOT NULL,
    last_seq     INTEGER NOT NULL,
    updated_at   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS stream_log (      -- hello frames, epoch resets, gaps, lag notices
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL NOT NULL,
    event       TEXT NOT NULL,
    detail      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (       -- cold-recovery pulls of /v1/company/telemetry
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL NOT NULL,
    stream_epoch INTEGER,
    tick        INTEGER,
    reason      TEXT NOT NULL,
    body        TEXT NOT NULL
);

-- Convenience views over the nine packet kinds.
CREATE VIEW IF NOT EXISTS v_receipts AS
  SELECT stream_epoch, seq, tick, json_extract(data,'$.ok') AS ok,
         json_extract(data,'$.summary') AS summary, json_extract(data,'$.created_id') AS created_id,
         json_extract(data,'$.command_id') AS command_id
  FROM packets WHERE kind = 'action_receipt';
CREATE VIEW IF NOT EXISTS v_pulses AS
  SELECT stream_epoch, seq, tick, json_extract(data,'$.cash') AS cash,
         json_extract(data,'$.credit_debt') AS credit_debt,
         json_extract(data,'$.home_weather.clearance') AS clearance,
         json_extract(data,'$.home_weather.wind_shear_ms') AS wind_shear_ms,
         json_extract(data,'$.home_weather.next_clear_eta_ticks') AS next_clear_eta_ticks,
         json_extract(data,'$.in_transit_count') AS in_transit, data
  FROM packets WHERE kind = 'telemetry_pulse';
CREATE VIEW IF NOT EXISTS v_flights AS
  SELECT stream_epoch, seq, tick, json_extract(data,'$.id') AS flight_id,
         json_extract(data,'$.assembly_id') AS assembly_id, json_extract(data,'$.phase') AS phase,
         json_extract(data,'$.outcome') AS outcome, json_extract(data,'$.diagnostic') AS diagnostic,
         json_extract(data,'$.peak_q_pa') AS peak_q_pa, json_extract(data,'$.achieved_apoapsis_m') AS apo_m,
         json_extract(data,'$.achieved_periapsis_m') AS peri_m, data
  FROM packets WHERE kind = 'flight_playback';
CREATE VIEW IF NOT EXISTS v_events AS
  SELECT stream_epoch, seq, tick, json_extract(data,'$.severity') AS severity,
         json_extract(data,'$.category') AS category, json_extract(data,'$.message') AS message
  FROM packets WHERE kind = 'event';
CREATE VIEW IF NOT EXISTS v_fills AS
  SELECT stream_epoch, seq, tick, json_extract(data,'$.node_id') AS node_id,
         json_extract(data,'$.commodity') AS commodity, json_extract(data,'$.price') AS price,
         json_extract(data,'$.quantity') AS quantity, json_extract(data,'$.buyer_id') AS buyer_id,
         json_extract(data,'$.seller_id') AS seller_id
  FROM packets WHERE kind = 'order_fill';
CREATE VIEW IF NOT EXISTS v_geoscan_cells AS
  SELECT p.stream_epoch, p.seq, p.tick, json_extract(c.value,'$.body_id') AS body_id,
         json_extract(c.value,'$.lat_deg') AS lat_deg, json_extract(c.value,'$.lon_deg') AS lon_deg,
         json_extract(c.value,'$.grades') AS grades, json_extract(c.value,'$.terrain_slope_deg') AS slope_deg,
         json_extract(c.value,'$.boulder_hazard') AS boulder_hazard
  FROM packets p, json_each(p.data, '$.cells') c WHERE p.kind = 'recon_geoscan';
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    # cursor -------------------------------------------------------------
    def cursor(self) -> tuple[int, int] | None:
        row = self.db.execute("SELECT stream_epoch, last_seq FROM cursor WHERE id = 1").fetchone()
        return (row[0], row[1]) if row else None

    def set_cursor(self, epoch: int, last_seq: int) -> None:
        self.db.execute(
            "INSERT INTO cursor(id, stream_epoch, last_seq, updated_at) VALUES (1, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET stream_epoch=excluded.stream_epoch, "
            "last_seq=excluded.last_seq, updated_at=excluded.updated_at",
            (epoch, last_seq, time.time()))

    # packets ------------------------------------------------------------
    def insert_packet(self, epoch: int, pkt: dict, source: str) -> bool:
        """Insert one packet and advance the cursor atomically. Returns True if new."""
        seq = int(pkt["seq"])
        self.db.execute("BEGIN IMMEDIATE")
        try:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO packets(stream_epoch, seq, tick, kind, data, source, received_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (epoch, seq, pkt.get("tick"), pkt.get("kind", "unknown"),
                 json.dumps(pkt.get("data", {}), separators=(",", ":")), source, time.time()))
            c = self.cursor()
            if c is None or c[0] != epoch or seq > c[1]:
                self.set_cursor(epoch, seq if c is None or c[0] != epoch else max(seq, c[1]))
            self.db.execute("COMMIT")
            return cur.rowcount == 1
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def log(self, event: str, detail) -> None:
        self.db.execute("INSERT INTO stream_log(at, event, detail) VALUES (?, ?, ?)",
                        (time.time(), event, json.dumps(detail, default=str)))

    def save_snapshot(self, epoch: int | None, tick: int | None, reason: str, body: dict) -> None:
        self.db.execute("INSERT INTO snapshots(at, stream_epoch, tick, reason, body) VALUES (?, ?, ?, ?, ?)",
                        (time.time(), epoch, tick, reason, json.dumps(body)))

    def last_snapshot_tick(self) -> int | None:
        row = self.db.execute("SELECT tick FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else None
