"""Starts the flight-software agent (Claude Code subagent `.claude/agents/flight-software.md`) headless, once per
qualification request, and records its start and its result in the decision log. Never blocks the swarm loop.

Effort comes from SWARM_AGENT_EFFORT and is never stored in a file: Lea names it per launch.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import store

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODEL = "claude-opus-5-5"  # engineering layer runs on Opus (Lea, 2026-12-12)
ALLOWED = ["Read", "Edit", "Write", "Glob", "Grep", "Skill", "Bash(python3 *)", "Bash(uv run *)", "Bash(ls *)",
           "Bash(grep *)", "Bash(head *)", "Bash(tail *)", "Bash(wc *)", "Bash(mkdir *)", "Bash(cd *)", "Bash(cat *)"]
DENIED = ["Bash(git push*)", "Bash(rm -rf*)", "Bash(curl*)", "Bash(wget*)", "Read(.env)", "Edit(.env)"]

TASK = """<task>
Qualify what the mission planner asked for in agents/swarm/orders/qualification-request.json, so the guard can accept its mission: beamed-energy satellites to a node outside LEO. It matters because the company has no hardware in orbit and earns nothing until a vehicle is qualified beyond leo_return, and each idle tick costs income. Success: agents/swarm/qualified.json lists the vehicle for the destination, written by agents/swarm/stand.py after a passing paid run, with the 50-seed evidence file beside it. The whole task is owed: work through ordinary errors and report a deliberate blocker. End with the report the qualify-vehicle skill describes.
</task>"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def flight_software_run(db, mdb, client, tick):
    req = HERE / "orders" / "qualification-request.json"
    run = store.kv_get(db, "fs_run")
    if run:
        if _alive(run["pid"]):
            return None
        out = Path(run["out"])
        try:
            res = json.loads(out.read_text())
            result = {"summary": str(res.get("result", ""))[:1500], "is_error": res.get("is_error"), "turns": res.get("num_turns"),
                      "cost_usd": res.get("total_cost_usd"), "seconds": int((res.get("duration_ms") or 0) / 1000), "log": str(out)}
        except (OSError, ValueError):
            result = {"summary": "agent ended without a readable result", "is_error": True, "log": str(out)}
        q = json.loads((HERE / "qualified.json").read_text())
        result["qualified_vehicles"] = {k: v.get("to") for k, v in q["vehicles"].items()}
        store.record(db, tick, "flight_software", "agent run finished", run["key"] + ":done", result, source="claude code agent", model=MODEL)
        store.kv_set(db, "fs_run", None)
        return result
    if not req.exists():
        return None
    key = "fsrun:" + hashlib.sha1(req.read_bytes()).hexdigest()[:12]
    if store.seen(db, key + ":start") or store.kv_get(db, "fs_run_requests", 0) >= 3:
        return None  # one run per request, at most three per service lifetime
    effort = os.environ.get("SWARM_AGENT_EFFORT")
    if not effort:
        if store.record(db, tick, "flight_software", "qualification request", key + ":held",
                        {"summary": "held: SWARM_AGENT_EFFORT is not set, Lea names the effort per launch"}, guard="held"):
            return {"summary": "held: effort not set"}
        return None
    out = HERE / "runs" / f"fs-{int(time.time())}.json"
    cmd = ["claude", "-p", TASK, "--agent", "flight-software", "--model", MODEL, "--effort", effort,
           "--setting-sources", "project", "--permission-mode", "dontAsk", "--output-format", "json",
           "--max-budget-usd", "80", "--allowedTools", *ALLOWED, "--disallowedTools", *DENIED]
    with open(out, "w") as fh, open(out.with_suffix(".err"), "w") as eh:
        p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=fh, stderr=eh, stdin=subprocess.DEVNULL, start_new_session=True)
    store.kv_set(db, "fs_run", {"pid": p.pid, "key": key, "out": str(out), "tick": tick})
    store.kv_set(db, "fs_run_requests", store.kv_get(db, "fs_run_requests", 0) + 1)
    result = {"summary": f"flight-software agent started (pid {p.pid}, effort {effort}), working alone on the qualification", "log": str(out)}
    store.record(db, tick, "flight_software", "qualification request", key + ":start", result, source="claude code agent", model=MODEL)
    return result
