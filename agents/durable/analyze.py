"""Failure analysis: build an evidence bundle from our own database, ask Claude once per failure.

- Always writes failures/<key>.json (bundle plus verdict or the reason there is none). Idempotent:
  an existing file means this failure was already analysed and no second call is paid.
- Calls the Anthropic Messages API only when ANTHROPIC_API_KEY is set. Model from ANTHROPIC_MODEL
  (default claude-sonnet-5-5). Without a key the bundle is still written and verdict is null.
- Advisory only: the verdict is stored and shown to the lead. This code never sends a game action.
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from durable_client import load_env

OUT = Path(__file__).resolve().parent / "failures"
SYSTEM = ("You are the flight-operations analyst for a Space Race company. Given a failed workflow step, the stream packets around "
          "it and the workflow history, decide the most likely cause and what the lead should do. Reply with one JSON object: "
          '{"cause": str, "class": "transient"|"state_mismatch"|"design_bug"|"physical_loss"|"unknown", '
          '"safe_to_resend": bool, "next_action": str, "evidence": [str]}. Never recommend retrying a test-stand call after an '
          "ambiguous transport error. Be brief.")


def bundle(stream, journal, st: dict, reason: str, evidence: dict) -> dict:
    ep = st["epoch"]
    since = max(0, st["cursor_seq"] - 40)
    pk = stream.after(ep, since, ("action_receipt", "event", "flight_playback"))[-25:]
    for p in pk:  # keep it small: drop bulky telemetry arrays
        for k in ("telemetry", "booster_telemetry"):
            p["data"].pop(k, None)
    pulse = (stream.pulses(ep, 1) or [{}])[-1]
    d = pulse.get("data", {})
    return {"instance": st["id"], "workflow": st["wf"], "status": st["status"], "step_index": st["step_index"],
            "reason": reason, "evidence": evidence, "epoch": ep, "tick": stream.now(),
            "history": journal.history(st["id"], 15), "packets": pk,
            "latest_pulse": {"tick": pulse.get("tick"), "cash": d.get("cash"), "weather": d.get("home_weather"),
                             "assemblies": d.get("assemblies")}}


def ask_claude(b: dict, timeout: float = 60.0) -> dict | None:
    load_env()
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    body = {"model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), "max_tokens": 700, "system": SYSTEM,
            "messages": [{"role": "user", "content": json.dumps(b, default=str)[:60000]}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), method="POST",
                                 headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = "".join(c.get("text", "") for c in json.load(r).get("content", []))
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"error": f"claude call failed: {type(e).__name__}"}  # no retry: one attempt per failure key
    try:
        return json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        return {"raw": text[:1500]}


def make_analyzer(stream, journal, out: Path = OUT, ask=ask_claude):
    def analyzer(st: dict, reason: str, evidence: dict) -> Path:
        out.mkdir(parents=True, exist_ok=True)
        fid = hashlib.sha1(f"{st['id']}|{st['epoch']}|{st['step_index']}|{st['status']}|{reason[:80]}".encode()).hexdigest()[:12]
        path = out / f"{st['id'].replace(':', '_')}-{fid}.json"
        if path.exists():
            return path
        b = bundle(stream, journal, st, reason, evidence)
        verdict = ask(b)
        path.write_text(json.dumps({"bundle": b, "verdict": verdict,
                                    "verdict_note": None if verdict else "no ANTHROPIC_API_KEY: bundle only"}, indent=1, default=str))
        journal.log(st["id"], b["tick"], "analysis", {"file": path.name, "verdict": verdict and verdict.get("cause")}, f"{st['id']}:analysis:{fid}")
        return path
    return analyzer
