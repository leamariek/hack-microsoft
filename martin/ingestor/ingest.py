"""Persistent company-stream ingestor (Wire Protocol ICD section 4).

Run:   .venv/bin/python -m ingestor.ingest            (reads ../.env or the environment)
Needs: SPACERACE_API_URL, SPACERACE_API_TOKEN. Optional: SPACERACE_DB (default data/stream.db),
       SPACERACE_WS_URL (override, for the local mock server).

What it does, in protocol order:
  1. Mints a 60 s single-use ticket from POST /v1/company/ws-ticket (fresh one per connect).
  2. Connects WS /ws/company/stream?ticket=...&after_seq=<last persisted seq> (0 on first boot).
  3. Reads the hello frame. If the epoch changed or latest_seq went backwards, the server reset:
     log it, pull one cold-recovery snapshot, reset the cursor to 0 and reconnect.
     If buffer_evicted_before_seq shows packets were lost, log the gap and snapshot once.
  4. Stores every frame keyed by (stream_epoch, seq) with the cursor advanced in the same
     transaction. A jump in seq or a stream_lagged frame triggers HTTP backfill from
     GET /v1/company/stream, looping while has_more.
  5. On disconnect, reconnects with 0.5 s, 1 s, 2 s, 5 s capped backoff.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import requests
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .store import Store

ROOT = Path(__file__).resolve().parents[1]
RETRY_DELAYS = (0.35, 0.8, 1.6)
RECONNECT_DELAYS = (0.5, 1.0, 2.0, 5.0)
SNAPSHOT_MIN_TICKS = 8          # compact telemetry is free twice per 16 ticks


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip() and k.strip() not in os.environ:
                os.environ[k.strip()] = v.strip()


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


class EpochReset(Exception):
    pass


class Api:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip",
                               "X-Spacerace-Source": "daemon"})

    def _call(self, method: str, path: str, **kw) -> dict:
        """Retries are only used on calls the ICD marks safe (GETs and ws-ticket)."""
        last = None
        for delay in (*RETRY_DELAYS, None):
            try:
                r = self.s.request(method, self.base + path, timeout=15, **kw)
                if r.status_code in (429, 502, 503, 504) and delay is not None:
                    time.sleep(float(r.headers.get("Retry-After", delay)) if r.status_code == 429 else delay)
                    continue
                r.raise_for_status()
                return r.json()
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = exc
                if delay is None:
                    raise
                time.sleep(delay)
        raise RuntimeError(f"{method} {path} failed: {last}")

    def ws_ticket(self) -> str:
        return self._call("POST", "/v1/company/ws-ticket")["ticket"]

    def stream_page(self, after_seq: int, limit: int = 1000) -> dict:
        return self._call("GET", f"/v1/company/stream?after_seq={after_seq}&limit={limit}")

    def telemetry_compact(self) -> dict:
        return self._call("GET", "/v1/company/telemetry")

    def whoami(self) -> dict:
        return self._call("GET", "/v1/company/whoami")


class Ingestor:
    def __init__(self, api: Api, store: Store, ws_base: str, on_packet=None):
        self.api, self.store, self.ws_base = api, store, ws_base.rstrip("/")
        self.on_packet = on_packet
        self.epoch: int | None = None
        self.tick: int | None = None
        self.stop = asyncio.Event()
        self.stats = {"ws": 0, "backfill": 0, "dupes": 0, "gaps": 0, "resets": 0, "connects": 0}

    # helpers --------------------------------------------------------------
    def last_seq(self) -> int:
        c = self.store.cursor()
        return c[1] if c and c[0] == self.epoch else 0

    def _store(self, pkt: dict, source: str) -> None:
        if pkt.get("tick") is not None:
            self.tick = pkt["tick"]
        if self.store.insert_packet(self.epoch, pkt, source):
            self.stats[source] += 1
            if self.on_packet:
                self.on_packet(self.epoch, pkt)
        else:
            self.stats["dupes"] += 1

    async def snapshot(self, reason: str) -> None:
        last = self.store.last_snapshot_tick()
        if last is not None and self.tick is not None and self.tick - last < SNAPSHOT_MIN_TICKS:
            self.store.log("snapshot_skipped", {"reason": reason, "tick": self.tick, "last": last})
            return
        try:
            body = await asyncio.to_thread(self.api.telemetry_compact)
            self.store.save_snapshot(self.epoch, self.tick, reason, body)
            log(f"cold-recovery snapshot saved ({reason})")
        except Exception as exc:  # a failed snapshot must not stop ingestion
            self.store.log("snapshot_failed", {"reason": reason, "error": str(exc)})
            log(f"snapshot failed ({reason}): {exc}")

    async def backfill(self, why: str) -> None:
        after = self.last_seq()
        pages = 0
        while True:
            page = await asyncio.to_thread(self.api.stream_page, after)
            pages += 1
            if page.get("stream_epoch") is not None and page["stream_epoch"] != self.epoch:
                raise EpochReset(f"backfill saw epoch {page['stream_epoch']} (had {self.epoch})")
            min_avail = page.get("min_available_seq")
            if pages == 1 and min_avail is not None and min_avail > after + 1:
                self.stats["gaps"] += 1
                self.store.log("gap_evicted", {"after": after, "min_available_seq": min_avail, "why": why})
                log(f"GAP: seq {after + 1}..{min_avail - 1} already evicted by the server")
                await self.snapshot("evicted_gap")
            for pkt in page.get("packets", []):
                self._store(pkt, "backfill")
                after = max(after, int(pkt["seq"]))
            if page.get("current_tick") is not None:
                self.tick = page["current_tick"]
            if not page.get("has_more"):
                break
        self.store.log("backfill", {"why": why, "pages": pages, "to_seq": after})
        log(f"backfill ({why}) done through seq {after}")

    # one connection -------------------------------------------------------
    async def run_once(self) -> None:
        cur = self.store.cursor()
        after = cur[1] if cur else 0
        ticket = await asyncio.to_thread(self.api.ws_ticket)
        url = f"{self.ws_base}/ws/company/stream?{urlencode({'ticket': ticket, 'after_seq': after})}"
        async with connect(url, max_size=64 * 1024 * 1024, ping_interval=20, ping_timeout=30) as ws:
            self.stats["connects"] += 1
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            if hello.get("kind") != "hello":
                raise RuntimeError(f"expected hello, got {hello.get('kind')}")
            self.store.log("hello", hello)
            epoch, latest = hello["stream_epoch"], hello["latest_seq"]
            self.tick = hello.get("current_tick")
            if cur is not None and (epoch != cur[0] or latest < cur[1]):
                self.stats["resets"] += 1
                self.epoch = epoch
                self.store.log("epoch_reset", {"from": cur, "to_epoch": epoch, "latest_seq": latest})
                log(f"EPOCH RESET {cur[0]}->{epoch} (latest_seq {latest} vs stored {cur[1]}); re-bootstrapping")
                self.store.set_cursor(epoch, 0)
                await self.snapshot("epoch_reset")
                if after > 0:
                    return                      # reconnect at once with after_seq=0
            self.epoch = epoch
            if cur is None:
                self.store.set_cursor(epoch, 0)
            evicted = hello.get("buffer_evicted_before_seq")
            if evicted is not None and after > 0 and evicted > after + 1:
                self.stats["gaps"] += 1
                self.store.log("gap_evicted", {"stored_seq": after, "evicted_before": evicted})
                log(f"GAP: packets {after + 1}..{evicted - 1} were evicted before reconnect")
                await self.snapshot("evicted_on_reconnect")
            log(f"connected: epoch {epoch}, tick {self.tick}, server latest {latest}, resuming after {after}")
            self._backoff_i = 0

            while not self.stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                frame = json.loads(raw)
                kind = frame.get("kind")
                if kind == "stream_lagged":
                    self.store.log("stream_lagged", frame)
                    log(f"stream_lagged (skipped {frame.get('skipped')}); backfilling")
                    await self.backfill("stream_lagged")
                    continue
                if kind == "hello":              # should not repeat mid-connection; treat as reconnect
                    return
                if "seq" not in frame:
                    self.store.log("control_frame", frame)
                    continue
                seq = int(frame["seq"])
                last = self.last_seq()
                if seq > last + 1:
                    await self.backfill(f"seq jump {last}->{seq}")
                self._store(frame, "ws")

    async def run(self) -> None:
        self._backoff_i = 0
        while not self.stop.is_set():
            try:
                await self.run_once()
                if self.stop.is_set():
                    break
                delay = 0.0 if self._backoff_i == 0 else RECONNECT_DELAYS[min(self._backoff_i, 3)]
            except EpochReset as exc:
                self.store.log("epoch_reset", {"detail": str(exc)})
                log(f"EPOCH RESET seen during backfill: {exc}")
                self.store.set_cursor(self.epoch if self.epoch is not None else 0, 0)
                delay = 0.0
            except (ConnectionClosed, OSError, RuntimeError, requests.RequestException, asyncio.TimeoutError) as exc:
                delay = RECONNECT_DELAYS[min(self._backoff_i, 3)]
                self._backoff_i += 1
                log(f"disconnected ({type(exc).__name__}: {exc}); reconnecting in {delay}s")
            if delay:
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass


def main() -> None:
    load_env()
    base = os.environ.get("SPACERACE_API_URL", "").strip()
    token = os.environ.get("SPACERACE_API_TOKEN", "").strip()
    if not base or not token:
        sys.exit("Set SPACERACE_API_URL (match server from Discord) and SPACERACE_API_TOKEN in spacerace/.env")
    ws_base = os.environ.get("SPACERACE_WS_URL") or base.replace("https://", "wss://").replace("http://", "ws://")
    db_path = Path(os.environ.get("SPACERACE_DB", ROOT / "data" / "stream.db"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    ing = Ingestor(Api(base, token), Store(db_path), ws_base)
    log(f"ingesting into {db_path}")

    async def runner():
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, ing.stop.set)
        await ing.run()
        log(f"stopped: {ing.stats}")

    asyncio.run(runner())


if __name__ == "__main__":
    main()
