"""Space Race API client (stdlib only).

Rules enforced here, not left to callers:
- metered endpoints (telemetry, state, test-stand) are refused;
- POST /v1/company/actions must carry a deterministic idempotency_key and is the only
  POST that is retried (429/502/503/504/connection reset, backoff 0.35, 0.8, 1.6 s);
- the token is never logged and never appears in repr().
"""
from __future__ import annotations

import gzip
import hashlib
import json
import time
import urllib.error
import urllib.request

RETRY_STATUS = {429, 502, 503, 504}
BACKOFF = (0.35, 0.8, 1.6)
BLOCKED = ("/v1/company/telemetry", "/v1/company/state", "/v1/company/test-stand")


class ApiError(Exception):
    def __init__(self, status: int, body):
        super().__init__(f"HTTP {status}: {str(body)[:300]}")
        self.status, self.body = status, body


class BlockedCall(Exception):
    pass


def idempotency_key(*parts) -> str:
    """Deterministic key: readable prefix plus a short hash of the full parts, <= 120 chars."""
    raw = ":".join(str(p) for p in parts)
    h = hashlib.sha256(raw.encode()).hexdigest()[:10]
    return f"{raw[:100]}-{h}"


def _decode(raw: bytes):
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw) if raw else {}


def _urllib_transport(method, url, headers, body, timeout=15):
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, _decode(raw)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, _decode(raw)
        except ValueError:
            return e.code, {"raw": raw[:300].decode("utf-8", "replace")}


class Client:
    def __init__(self, api: str, token: str, transport=None, sleep=time.sleep):
        self.api = api.rstrip("/")
        self._token = token
        self._transport = transport or _urllib_transport
        self._sleep = sleep

    def __repr__(self):
        return f"Client({self.api})"

    def _request(self, method, path, payload=None, retry=False):
        if any(path.startswith(b) for b in BLOCKED):
            raise BlockedCall(f"{path} is metered or spends money: not callable from code")
        headers = {"Authorization": f"Bearer {self._token}", "X-Spacerace-Source": "daemon",
                   "Accept-Encoding": "gzip", "Content-Type": "application/json"}
        body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
        attempts = len(BACKOFF) + 1 if retry else 1
        for i in range(attempts):
            try:
                status, data = self._transport(method, self.api + path, headers, body)
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                if retry and i < attempts - 1:
                    self._sleep(BACKOFF[i])
                    continue
                raise
            if status == 200:
                return data
            if retry and status in RETRY_STATUS and i < attempts - 1:
                self._sleep(max(BACKOFF[i], float(data.get("retry_after_seconds", 0)) if isinstance(data, dict) else 0))
                continue
            raise ApiError(status, data)

    def whoami(self) -> dict:
        return self._request("GET", "/v1/company/whoami", retry=True)

    def catalog(self) -> dict:
        """Free public catalog: node debris and collision risk, prices. Not metered."""
        return self._request("GET", "/v1/catalog", retry=True)

    def send_actions(self, actions: list[dict], key: str) -> dict:
        if not key:
            raise ValueError("idempotency_key is mandatory")
        if not 1 <= len(actions) <= 64:
            raise ValueError("1..64 actions per batch")
        return self._request("POST", "/v1/company/actions",
                             {"actions": actions, "idempotency_key": key}, retry=True)
