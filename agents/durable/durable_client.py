"""Optional mirror of our workflow journal to the Durable Intelligence partner API.

Settings come from the environment only (or DURABLE_* keys in the repo .env, loaded without printing):
  DURABLE_API_URL    endpoint from the Discord drop
  DURABLE_API_TOKEN  token from the Discord drop (never printed or logged)
Optional wire overrides, because the partner API is not publicly documented (see DESIGN.md):
  DURABLE_EVENTS_PATH  default /v1/workflows/{instance}/events   (POST, JSON body)
  DURABLE_AUTH_HEADER  default Authorization, value "Bearer <token>"

Without URL and token the client is disabled and every call is a no-op: the local journal is the
source of truth either way. A Durable outage never blocks or fails a workflow step.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREFIXES = ("DURABLE_", "ANTHROPIC_")


def load_env() -> None:
    """Fill DURABLE_* and ANTHROPIC_* from the repo .env without overriding the process env."""
    f = ROOT / ".env"
    if not f.exists():
        return
    for line in f.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.strip().startswith(PREFIXES):
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class DurableClient:
    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 8.0):
        load_env()
        self.url = (url or os.environ.get("DURABLE_API_URL") or "").rstrip("/")
        self._token = token or os.environ.get("DURABLE_API_KEY") or os.environ.get("DURABLE_API_TOKEN") or ""
        self.timeout = timeout
        self.events_path = os.environ.get("DURABLE_EVENTS_PATH", "/v1/workflows/{instance}/events")
        self.auth_header = os.environ.get("DURABLE_AUTH_HEADER", "Authorization")

    @property
    def enabled(self) -> bool:
        return bool(self.url and self._token)

    def __repr__(self) -> str:  # never leak the token
        return f"DurableClient(url={self.url or None!r}, enabled={self.enabled})"

    def _req(self, method: str, path: str, body: dict | None = None, idem: str | None = None):
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        headers[self.auth_header] = f"Bearer {self._token}" if self.auth_header == "Authorization" else self._token
        if idem:
            headers["Idempotency-Key"] = idem
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(4096).decode("utf-8", "replace")

    def send_event(self, instance: str, ev: dict) -> bool:
        """POST one journal row. True only on a 2xx. Never raises, never retries inline (outbox retries)."""
        if not self.enabled:
            return False
        try:
            st, _, _ = self._req("POST", self.events_path.format(instance=instance), ev, idem=ev.get("key"))
            return 200 <= st < 300
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def probe(self) -> list[dict]:
        """Learn the real API shape in seconds: GET common discovery paths, report status and a body head."""
        if not self.enabled:
            return [{"error": "DURABLE_API_URL and DURABLE_API_KEY not set; nothing probed"}]
        out = []
        for p in ("/", "/openapi.json", "/v1/openapi.json", "/docs", "/v1/health", "/health", "/v1/workflows", "/v1/me"):
            try:
                st, ct, body = self._req("GET", p)
                out.append({"path": p, "status": st, "type": ct, "head": body[:300]})
            except urllib.error.HTTPError as e:
                out.append({"path": p, "status": e.code, "head": e.read(200).decode("utf-8", "replace")})
            except (urllib.error.URLError, OSError) as e:
                out.append({"path": p, "error": type(e).__name__})
                break
        return out
