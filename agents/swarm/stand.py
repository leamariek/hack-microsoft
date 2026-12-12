#!/usr/bin/env python3
"""The only door to the paid flight stand for agents. One call, never a retry.

  python3 agents/swarm/stand.py flight --blueprint BP --program FILE --azimuth DEG --payload-t T
                                       --evidence SEEDS.json --qualifies NODE [--seed N]

Refuses (exit 2, nothing sent) unless: the stand budget in policy.json has runs left, the program lints OK, and the
evidence file shows 50 of 50 local seeds for exactly this program. On HTTP 200 the run is counted and the response
saved under evidence/. On success the vehicle and program are written to qualified.json for the node.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "ground"))
import env as _env  # noqa: E402

OK_OUTCOMES = ("orbit_achieved", "success")


def refuse(msg: str) -> int:
    print(json.dumps({"sent": False, "refused": msg}))
    return 2


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["flight"])
    ap.add_argument("--blueprint", required=True)
    ap.add_argument("--program", required=True)
    ap.add_argument("--azimuth", type=float, required=True)
    ap.add_argument("--payload-t", type=float, required=True)
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--qualifies", required=True)
    ap.add_argument("--seed", type=int)
    a = ap.parse_args(argv)
    policy = json.loads((HERE / "policy.json").read_text())
    qpath = HERE / "qualified.json"
    q = json.loads(qpath.read_text())
    if q.get("stand_runs_used", 0) >= policy["max_stand_runs"]:
        return refuse(f"stand budget used up: {q['stand_runs_used']} of {policy['max_stand_runs']}")
    prog = Path(a.program)
    if not prog.exists():
        return refuse("program file not found")
    src = prog.read_text()
    sha = hashlib.sha256(src.encode()).hexdigest()
    # martin/tools/lint_vm.py follows the VM spec (it accepts `import math`, which the server compiles)
    lint = subprocess.run([sys.executable, str(ROOT / "martin" / "tools" / "lint_vm.py"), str(prog.resolve()), "step"],
                          capture_output=True, text=True, timeout=60, cwd=str(ROOT / "martin"))
    if "OK" not in lint.stdout:
        return refuse("lint failed: " + (lint.stdout + lint.stderr)[-300:])
    try:
        ev = json.loads(Path(a.evidence).read_text())
    except (OSError, ValueError):
        return refuse("evidence file missing or not JSON")
    if ev.get("program_sha256") != sha:
        return refuse("evidence was produced for a different program version")
    if ev.get("seeds", 0) < 50 or ev.get("passed") != ev.get("seeds"):
        return refuse(f"local dispersion not clean: {ev.get('passed')} of {ev.get('seeds')} seeds")
    cfg = _env.load()
    body = {"blueprint_id": a.blueprint, "phase": "ascent", "launch_azimuth_deg": a.azimuth,
            "payload_mass_t": a.payload_t, "script": src}
    if a.seed is not None:
        body["dispersion_seed"] = a.seed
    req = urllib.request.Request(cfg["api"] + "/v1/company/test-stand/flight", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json",
                                          "X-Spacerace-Source": "daemon"})
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            status, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode()
    except (urllib.error.URLError, OSError) as e:
        print(json.dumps({"sent": True, "ambiguous": f"{type(e).__name__}", "note": "not retried: the run may have been billed"}))
        return 3
    try:
        data = json.loads(text)
    except ValueError:
        data = {"raw": text[:2000]}
    out = HERE / "evidence" / f"stand-{a.blueprint}-{int(time.time())}.json"
    slim = {k: v for k, v in data.items() if k not in ("telemetry", "booster_telemetry")} if isinstance(data, dict) else data
    out.write_text(json.dumps({"http": status, "request": {k: v for k, v in body.items() if k != "script"},
                               "program": str(prog), "program_sha256": sha, "response": data}, indent=1))
    if status != 200:
        print(json.dumps({"sent": True, "http": status, "charged": False, "response": slim, "evidence": str(out)})[:3000])
        return 1
    q["stand_runs_used"] = q.get("stand_runs_used", 0) + 1
    passed = isinstance(data, dict) and data.get("outcome") in OK_OUTCOMES
    if passed:
        v = q["vehicles"].setdefault(a.blueprint, {"to": [], "evidence": ""})
        if a.qualifies not in v["to"]:
            v["to"].append(a.qualifies)
        v["evidence"] = str(out.relative_to(ROOT))
        q["programs"][prog.stem] = {"phase": "ascent", "vehicle": a.blueprint, "file": str(prog), "sha256": sha,
                                    "evidence": str(out.relative_to(ROOT))}
    qpath.write_text(json.dumps(q, indent=2) + "\n")
    print(json.dumps({"sent": True, "http": 200, "charged": True, "qualified": passed, "runs_used": q["stand_runs_used"],
                      "response": slim, "evidence": str(out)})[:3000])
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
