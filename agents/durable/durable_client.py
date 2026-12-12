"""Optional mirror of our workflow journal to the Durable Intelligence partner API.

What the sources document (checked 2026-12-12) and what is ours to choose. Every wire setting is marked:

  DOCUMENTED  DURABLE_API_KEY is the variable name (Azure runbook cookbook: Container App secret `durable-key`,
              env `DURABLE_API_KEY=secretref:durable-key`).
  DOCUMENTED  Token, endpoint URL and starter repo are handed out in the event Discord (resources page). The URL is
              in no public source, so DURABLE_API_URL is our name for it.
  DOCUMENTED  Durable keys belong to a project and carry scopes `runs:read` and `runs:write` (console code, key
              creation). Its vocabulary is runs with sessions, outcomes and proofs. The public console also says
              "The Nenya API doesn't accept calls from any key": the hackathon endpoint is a separate event service.
  INFERRED    Auth `Authorization: Bearer <key>`: every other API at this event (game API, /mcp) uses it.
  INFERRED    Route DURABLE_EVENTS_PATH, default /v1/workflows/{instance}/events, POST JSON. No source names a route.
  INFERRED    Body {instance, key, tick, type, data} and header Idempotency-Key = journal key. No source names a schema.

`python3 run.py probe` replaces the inferred lines with facts the moment the key and URL exist: a few GETs only,
it reads an OpenAPI document if the service publishes one and lists the routes that look like runs, workflows,
events or traces. `probe --post` then sends one marked test row to the configured route.

Without URL and key the client is disabled and every call is a no-op: the local journal is the source of truth.
A Durable outage never blocks or fails a workflow step. The key is never printed, logged or echoed back.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREFIXES = ("DURABLE_", "ANTHROPIC_")

# Each wire setting with its provenance, printed by probe so nobody mistakes a guess for a fact.
WIRE = {
    "key_env": ("DURABLE_API_KEY", "documented: Azure runbook cookbook"),
    "url_env": ("DURABLE_API_URL", "ours: the URL comes from Discord, no public name"),
    "scopes": ("runs:read, runs:write", "documented: platform.durableintel.com console, key creation"),
    "auth": ("Authorization: Bearer <key>", "inferred: same scheme as the game API and /mcp"),
    "events_path": ("/v1/workflows/{instance}/events", "inferred: no public route"),
    "body": ("{instance, key, tick, type, data}", "inferred: no public schema"),
    "idempotency": ("Idempotency-Key: <journal key>", "inferred: no public header"),
}

# GET only, one request each, sequential, stops on 429 or a transport error. Partner rules: no flooding.
PROBE_PATHS = ("/", "/openapi.json", "/v1/openapi.json", "/docs", "/health", "/v1/health", "/v1/me",
               "/v1/runs", "/v1/workflows")
ROUTE_WORDS = ("run", "workflow", "event", "trace", "session", "outcome", "proof", "trigger")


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


def openapi_routes(doc: dict) -> list[str]:
    """`METHOD /path` for every operation in an OpenAPI document whose path names a run, workflow, event or trace."""
    out = []
    for path, ops in (doc.get("paths") or {}).items():
        if any(w in path.lower() for w in ROUTE_WORDS) and isinstance(ops, dict):
            out += [f"{m.upper()} {path}" for m in ops if m.lower() in ("get", "post", "put", "patch", "delete")]
    return out


class DurableClient:
    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 8.0):
        load_env()
        self.url = (url if url is not None else os.environ.get("DURABLE_API_URL") or "").rstrip("/")
        self._token = token if token is not None else (os.environ.get("DURABLE_API_KEY") or os.environ.get("DURABLE_API_TOKEN") or "")
        self.timeout = timeout
        self.events_path = os.environ.get("DURABLE_EVENTS_PATH", WIRE["events_path"][0])
        self.auth_header = os.environ.get("DURABLE_AUTH_HEADER", "Authorization")
        self.last_error: dict | None = None  # last failed send: status and a scrubbed body head, for status pages

    @property
    def enabled(self) -> bool:
        return bool(self.url and self._token)

    def __repr__(self) -> str:  # never leak the token
        return f"DurableClient(url={self.url or None!r}, enabled={self.enabled})"

    def _scrub(self, s: str) -> str:
        return s.replace(self._token, "<key>") if self._token else s

    def _req(self, method: str, path: str, body: dict | None = None, idem: str | None = None):
        headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "durable-mirror/1"}
        headers[self.auth_header] = f"Bearer {self._token}" if self.auth_header == "Authorization" else self._token
        if idem:
            headers["Idempotency-Key"] = idem
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(1 << 20).decode("utf-8", "replace")

    def send_event(self, instance: str, ev: dict) -> bool:
        """POST one journal row. True only on a 2xx. Never raises, never retries inline (the outbox retries)."""
        if not self.enabled:
            return False
        body = {"instance": instance, **ev}
        try:
            st, _, head = self._req("POST", self.events_path.format(instance=instance), body, idem=ev.get("key"))
        except urllib.error.HTTPError as e:
            self.last_error = {"status": e.code, "path": self.events_path, "head": self._scrub(e.read(300).decode("utf-8", "replace"))}
            return False
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.last_error = {"error": type(e).__name__, "path": self.events_path}
            return False
        if 200 <= st < 300:
            self.last_error = None
            return True
        self.last_error = {"status": st, "path": self.events_path, "head": self._scrub(head[:300])}
        return False

    def probe(self, post: bool = False) -> dict:
        """Learn the real API shape: a few GETs, routes from an OpenAPI document if one exists, optionally one test row."""
        report = {"wire": {k: {"value": v, "source": s} for k, (v, s) in WIRE.items()},
                  "configured": {"url_set": bool(self.url), "key_set": bool(self._token), "events_path": self.events_path,
                                 "auth_header": self.auth_header}}
        if not self.enabled:
            report["error"] = "DURABLE_API_URL and DURABLE_API_KEY not set in .env; nothing probed"
            return report
        gets, routes = [], []
        for p in PROBE_PATHS:
            try:
                st, ct, body = self._req("GET", p)
                gets.append({"path": p, "status": st, "type": ct, "head": self._scrub(body[:300])})
                if "json" in ct and "openapi" in p:
                    try:
                        routes += openapi_routes(json.loads(body))
                    except ValueError:
                        pass
            except urllib.error.HTTPError as e:
                gets.append({"path": p, "status": e.code, "head": self._scrub(e.read(300).decode("utf-8", "replace"))})
                if e.code == 429:
                    gets.append({"stopped": "429, Retry-After " + str(e.headers.get("Retry-After"))})
                    break
            except (urllib.error.URLError, OSError) as e:
                gets.append({"path": p, "error": type(e).__name__})
                break
        report["gets"], report["openapi_routes"] = gets, sorted(set(routes))
        report["auth_accepted"] = any(g.get("status") in (200, 204, 404, 405) for g in gets)
        report["auth_refused"] = any(g.get("status") in (401, 403) for g in gets)
        if post:
            key = f"probe:{int(time.time())}"
            ok = self.send_event("probe", {"key": key, "tick": 0, "type": "probe", "data": {"note": "wire check, ignore"}})
            report["test_post"] = {"path": self.events_path.format(instance="probe"), "ok": ok, "error": self.last_error}
        return report
