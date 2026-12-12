"""One Claude call per decision, JSON guaranteed by a schema (structured outputs).

Model: ANTHROPIC_MODEL, default claude-fable-5-2. Effort: SWARM_EFFORT, default medium (decisions every 15 to 60 s).
Credentials: the SDK's own chain (ANTHROPIC_API_KEY from .env or the process env, or an `ant auth login` profile).
Without credentials ask() returns None and the agent falls back to its deterministic rule, marked source=rule.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL_DEFAULT = "claude-fable-5-2"
_client = None
_disabled_reason = None


def _load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def available() -> tuple[bool, str]:
    global _client, _disabled_reason
    _load_env()
    if _client is not None:
        return True, ""
    try:
        import anthropic
    except ImportError:
        return False, "anthropic SDK not installed (run with: uv run --with anthropic)"
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
            or (Path.home() / ".config" / "anthropic").exists()):
        return False, "no Anthropic credentials (ANTHROPIC_API_KEY missing in .env)"
    try:
        _client = anthropic.Anthropic(timeout=120.0)
    except Exception as e:  # credential resolution error
        return False, f"client init failed: {type(e).__name__}"
    return True, ""


def ask(system: str, payload: dict, schema: dict, max_tokens: int = 4000, model: str | None = None,
        effort: str | None = "env") -> dict | None:
    """Returns {"data", "model", "latency_ms", "usage"} or {"error"} or None when no credentials exist."""
    ok, why = available()
    if not ok:
        return None
    import anthropic
    model = model or os.environ.get("ANTHROPIC_MODEL", MODEL_DEFAULT)
    oc = {"format": {"type": "json_schema", "schema": schema}}
    if effort == "env":
        effort = os.environ.get("SWARM_EFFORT", "medium")
    if effort:  # None leaves the model's own default
        oc["effort"] = effort
    kwargs = dict(model=model, max_tokens=max_tokens, system=system,
                  messages=[{"role": "user", "content": json.dumps(payload, default=str)}], output_config=oc)
    t0 = time.time()
    try:
        try:  # refusal fallback: the API reruns a declined request on a fallback model inside the same call
            r = _client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except (anthropic.BadRequestError, TypeError):
            r = _client.messages.create(**kwargs)
    except anthropic.AuthenticationError:
        return {"error": "authentication failed: check ANTHROPIC_API_KEY"}
    except anthropic.RateLimitError:
        return {"error": "rate limited"}
    except anthropic.APIStatusError as e:
        return {"error": f"api status {e.status_code}: {str(e)[:200]}"}
    except anthropic.APIConnectionError:
        return {"error": "connection error"}
    ms = int((time.time() - t0) * 1000)
    if r.stop_reason == "refusal":
        return {"error": "model declined the request"}
    if r.stop_reason == "max_tokens":
        return {"error": "output hit max_tokens"}
    text = next((b.text for b in r.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        return {"error": "model returned no valid JSON"}
    return {"data": data, "model": r.model, "latency_ms": ms, "usage": (r.usage.input_tokens, r.usage.output_tokens)}
