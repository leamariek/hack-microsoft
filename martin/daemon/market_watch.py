"""Slow loop: every N ticks pull the free public market endpoints into control.db (market_ticks).

Only free GETs: /v1/market/macro, /v1/market/orderbook, /v1/rfps, /v1/p2p/listings,
/v1/leaderboard. The client already retries 429/5xx per the ICD (and honours Retry-After);
if an endpoint still answers 429 we record it and skip that endpoint for the next cycle.
Runs in a background thread so a slow server never stalls the 1-tick loop.
"""
from __future__ import annotations

import threading

from client.api import ApiError, SpaceRaceClient

ENDPOINTS = {
    "macro": lambda c: c.macro(),
    "orderbook": lambda c: c.orderbook(),
    "rfps": lambda c: c.rfps(),
    "listings": lambda c: c.listings(),
    "leaderboard": lambda c: c.leaderboard(),
}


class MarketWatch:
    def __init__(self, client: SpaceRaceClient, ledger, every_ticks: int = 8, log=print):
        self.client, self.ledger, self.every, self.log = client, ledger, max(1, every_ticks), log
        self.last_tick: int | None = None
        self.skip: set[str] = set()
        self.busy = threading.Lock()
        self.thread: threading.Thread | None = None
        self.results: list[tuple[int | None, str, str]] = []

    def maybe_run(self, tick: int | None, background: bool = True) -> bool:
        if tick is None or (self.last_tick is not None and tick - self.last_tick < self.every):
            return False
        if not self.busy.acquire(blocking=False):
            return False
        self.last_tick = tick
        if background:
            self.thread = threading.Thread(target=self._run, args=(tick,), daemon=True)
            self.thread.start()
        else:
            self._run(tick)
        return True

    def _run(self, tick: int) -> None:
        try:
            skip_now, self.skip = self.skip, set()
            for name, fn in ENDPOINTS.items():
                if name in skip_now:
                    self.ledger.market_tick(tick, name, "skipped_after_429", None)
                    continue
                try:
                    body = fn(self.client)
                    status = "ok"
                except ApiError as exc:
                    body, status = exc.body, f"http_{exc.status}"
                    if exc.status == 429:
                        self.skip.add(name)
                except Exception as exc:  # noqa: BLE001 - network trouble must not kill the daemon
                    body, status = str(exc), "error"
                self.ledger.market_tick(tick, name, status, body)
                self.results.append((tick, name, status))
            self.log(f"market watch T{tick}: " + ", ".join(f"{n}={s}" for t, n, s in self.results[-len(ENDPOINTS):]))
        finally:
            self.busy.release()
