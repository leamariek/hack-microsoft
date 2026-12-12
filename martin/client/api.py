"""Small typed HTTP client for the Space Race company and public planes.

Retry policy is exactly protocol.md section 2:
  * backoff 0.35 s, 0.8 s, 1.6 s on 429 / 502 / 503 / 504 / connection reset,
  * only for GETs, POST /v1/company/ws-ticket and POST /v1/company/actions carrying an
    idempotency_key,
  * never for actions without a key and never for /v1/company/test-stand/* posts. When one of
    those hits a transport error (or a gateway 502/504, which may hide a received request) we
    raise AmbiguousSubmit so the caller can reconcile against the stream (cash, receipts).
  * Retry-After is honoured when the server sends it (it wins over the backoff step).

Safety rails, on by default:
  * metered GETs (/v1/company/telemetry, /v1/company/state) are refused unless allow_metered=True;
  * every POST except ws-ticket is refused unless the client was built with allow_writes=True.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

ROOT = Path(__file__).resolve().parents[1]
RETRY_DELAYS = (0.35, 0.8, 1.6)
RETRY_STATUSES = frozenset({429, 502, 503, 504})
AMBIGUOUS_STATUSES = frozenset({502, 504})       # a proxy may have forwarded the request
METERED_PATHS = ("/v1/company/telemetry", "/v1/company/state")


class ApiError(Exception):
    """Definite answer from the server (4xx/5xx). Nothing to reconcile."""

    def __init__(self, status: int, body: Any, path: str):
        super().__init__(f"HTTP {status} on {path}: {body}")
        self.status, self.body, self.path = status, body, path


class AmbiguousSubmit(Exception):
    """A non-retryable POST may or may not have reached the server. Reconcile, do not resend
    blindly (keyed action batches can be re-sent with the SAME key; dedup makes that safe)."""

    def __init__(self, path: str, cause: BaseException | str):
        super().__init__(f"ambiguous submit to {path}: {cause}")
        self.path, self.cause = path, cause


class WritesDisabled(Exception):
    pass


class MeteredRefused(Exception):
    pass


@dataclass
class ActionsResult:
    ok: bool
    queued: int
    deduplicated: bool
    raw: dict


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip() and k.strip() not in os.environ:
                os.environ[k.strip()] = v.strip().strip('"').strip("'")


class SpaceRaceClient:
    def __init__(self, base_url: str, token: str, *, allow_writes: bool = False,
                 allow_metered: bool = False, timeout: float = 15.0,
                 sleep: Callable[[float], None] = time.sleep, source: str = "daemon"):
        self.base = base_url.rstrip("/")
        self.allow_writes = allow_writes
        self.allow_metered = allow_metered
        self.timeout = timeout
        self.sleep = sleep
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip",
                               "X-Spacerace-Source": source, "Accept": "application/json"})
        self.calls: list[tuple[str, str, int | str]] = []     # (method, path, status|exc) for tests

    @classmethod
    def from_env(cls, **kw) -> "SpaceRaceClient":
        load_env()
        url, tok = os.environ.get("SPACERACE_API_URL"), os.environ.get("SPACERACE_API_TOKEN")
        if not url or not tok:
            raise SystemExit("SPACERACE_API_URL / SPACERACE_API_TOKEN missing (.env)")
        return cls(url, tok, **kw)

    # core ------------------------------------------------------------------
    def _request(self, method: str, path: str, *, retry: bool, ambiguous_on_transport: bool,
                 params: dict | None = None, body: Any = None) -> Any:
        if any(path.startswith(m) for m in METERED_PATHS) and not self.allow_metered:
            raise MeteredRefused(f"{path} is metered; owned by the ingestor")
        if method != "GET" and path != "/v1/company/ws-ticket" and not self.allow_writes:
            raise WritesDisabled(f"{method} {path} refused: client is read-only")
        delays = list(RETRY_DELAYS) if retry else []
        while True:
            try:
                r = self.s.request(method, self.base + path, params=params, json=body,
                                   timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                self.calls.append((method, path, type(exc).__name__))
                if delays:
                    self.sleep(delays.pop(0))
                    continue
                if ambiguous_on_transport:
                    raise AmbiguousSubmit(path, exc) from exc
                raise
            self.calls.append((method, path, r.status_code))
            if r.status_code in RETRY_STATUSES and delays:
                step = delays.pop(0)
                ra = r.headers.get("Retry-After")
                try:
                    wait = max(step, float(ra)) if ra is not None else step
                except ValueError:
                    wait = step
                self.sleep(wait)
                continue
            try:
                data = r.json()
            except ValueError:
                data = r.text
            if r.status_code >= 400:
                if ambiguous_on_transport and r.status_code in AMBIGUOUS_STATUSES:
                    raise AmbiguousSubmit(path, f"HTTP {r.status_code}")
                raise ApiError(r.status_code, data, path)
            return data

    def get(self, path: str, **params) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        return self._request("GET", path, retry=True, ambiguous_on_transport=False, params=params or None)

    # free reads ------------------------------------------------------------
    def health(self): return self.get("/v1/health")
    def whoami(self): return self.get("/v1/company/whoami")
    def macro(self): return self.get("/v1/market/macro")
    def orderbook(self, node_id=None, commodity=None): return self.get("/v1/market/orderbook", node_id=node_id, commodity=commodity)
    def rfps(self): return self.get("/v1/rfps")
    def listings(self): return self.get("/v1/p2p/listings")
    def leaderboard(self): return self.get("/v1/leaderboard")
    def comms(self, since_tick=None): return self.get("/v1/comms", since_tick=since_tick)
    def events(self, since_tick=None): return self.get("/v1/company/events", since_tick=since_tick)
    def contracts(self): return self.get("/v1/p2p/contracts")

    def ws_ticket(self) -> dict:
        return self._request("POST", "/v1/company/ws-ticket", retry=True, ambiguous_on_transport=False)

    # writes ----------------------------------------------------------------
    def post_actions(self, actions: list[dict], idempotency_key: str) -> ActionsResult:
        """Enqueue a keyed batch. Retries are safe because the key makes a resend a no-op."""
        if not idempotency_key or not str(idempotency_key).strip():
            raise ValueError("post_actions refuses to send without an idempotency_key")
        return self._post_actions(actions, idempotency_key)

    def post_actions_unkeyed(self, actions: list[dict]) -> ActionsResult:
        """Escape hatch: no key, so exactly one attempt; transport errors raise AmbiguousSubmit."""
        return self._post_actions(actions, None)

    def _post_actions(self, actions: list[dict], key: str | None) -> ActionsResult:
        if not 1 <= len(actions) <= 64:
            raise ValueError("1..=64 actions per batch")
        body: dict = {"actions": actions}
        if key is not None:
            body["idempotency_key"] = key
        # keyed: retry, and if all retries die on transport the outcome is still ambiguous
        data = self._request("POST", "/v1/company/actions", retry=key is not None,
                             ambiguous_on_transport=True, body=body)
        return ActionsResult(bool(data.get("ok")), int(data.get("queued", 0)),
                             bool(data.get("deduplicated", False)), data)

    def test_stand_flight(self, body: dict) -> dict:
        return self._request("POST", "/v1/company/test-stand/flight", retry=False,
                             ambiguous_on_transport=True, body=body)

    def test_stand_autonomy(self, body: dict) -> dict:
        return self._request("POST", "/v1/company/test-stand/autonomy", retry=False,
                             ambiguous_on_transport=True, body=body)
