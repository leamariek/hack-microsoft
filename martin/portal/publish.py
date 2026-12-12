"""Publish the portal state every 30 s.

Local mode (default when --out is given): writes portal/public/state.json for a local static server.
Vercel mode (--vercel URL): POSTs the JSON to URL/api/ingest with header x-publish-secret, read from
portal/.publish_secret (never printed). Reads only the local SQLite files; never talks to the game server.

    PYTHONPATH=. .venv/bin/python -m portal.publish --once --out portal/public/state.json
    PYTHONPATH=. .venv/bin/python -m portal.publish --out portal/public/state.json          # loop
    PYTHONPATH=. .venv/bin/python -m portal.publish --vercel https://spacerace-ops.vercel.app
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
import urllib.request
from pathlib import Path

from portal.analysis import build_state_json

HERE = Path(__file__).resolve().parent
SECRET_FILE = HERE / ".publish_secret"
TOKEN_RE = re.compile(r"sr-[0-9a-fA-F][0-9a-fA-F-]{5,}")
SECRETISH = re.compile(r"(TOKEN|KEY|SECRET|PASSWORD|PASSWD|AUTH|CREDENTIAL)", re.I)
MAX_BYTES = 500_000


class SecretLeak(RuntimeError):
    pass


def secret_values(extra=()):
    vals = [v for k, v in os.environ.items() if SECRETISH.search(k) and v and len(v) >= 8]
    vals += [v for v in extra if v]
    return vals


def scrub_check(text: str, extra_secrets=()) -> None:
    """Raise if the payload contains anything that looks like a team token or an env secret value."""
    if TOKEN_RE.search(text):
        raise SecretLeak("payload contains an sr- token-like string")
    for v in secret_values(extra_secrets):
        if v in text:
            raise SecretLeak("payload contains an environment secret value")


def render() -> str:
    state = build_state_json()
    state["meta"]["published_at"] = time.time()
    text = json.dumps(state, separators=(",", ":"))
    extra = [SECRET_FILE.read_text().strip()] if SECRET_FILE.exists() else []
    scrub_check(text, extra)
    if len(text.encode()) > MAX_BYTES:
        raise RuntimeError(f"state.json is {len(text.encode())} bytes, over {MAX_BYTES}")
    return text


def write_local(text: str, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(out)


def post_vercel(text: str, base_url: str) -> int:
    if not SECRET_FILE.exists():
        raise RuntimeError("portal/.publish_secret missing; run portal/deploy.sh first")
    secret = SECRET_FILE.read_text().strip()
    req = urllib.request.Request(base_url.rstrip("/") + "/api/ingest", data=text.encode(), method="POST",
                                 headers={"content-type": "application/json", "x-publish-secret": secret})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--out", default=None, help="write state.json here (local mode)")
    ap.add_argument("--vercel", default=os.environ.get("PORTAL_URL"), help="base URL of the deployed portal")
    ap.add_argument("--every", type=float, default=30.0)
    a = ap.parse_args(argv)
    if not a.out and not a.vercel:
        a.out = str(HERE / "public" / "state.json")
    while True:
        t0 = time.time()
        try:
            text = render()
            msg = []
            if a.out:
                write_local(text, Path(a.out))
                msg.append(f"wrote {a.out}")
            if a.vercel:
                msg.append(f"vercel {post_vercel(text, a.vercel)}")
            tick = json.loads(text)["meta"]["now_tick"]
            print(f"{time.strftime('%H:%M:%S')} tick {tick} {len(text) // 1024} KB {' | '.join(msg)} "
                  f"({time.time() - t0:.1f}s)", flush=True)
        except SecretLeak as exc:
            print(f"REFUSED TO PUBLISH: {exc}", flush=True)
            if a.once:
                return 2
        except Exception:
            traceback.print_exc()
            if a.once:
                return 1
        if a.once:
            return 0
        time.sleep(max(1.0, a.every - (time.time() - t0)))


if __name__ == "__main__":
    sys.exit(main())
