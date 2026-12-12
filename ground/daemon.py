#!/usr/bin/env python3
"""Control daemon: repeats an approved mission unattended.

Approval is a file written by the lead: ground/state/approval.json
  {"mission": "mission1", "spend": true, "max_runs": 3, "gap_s": 5}
Without it (or with a different mission name) the daemon runs only no-spend missions.
Stops on the first stopped run, on ground/state/STOP, or after max_runs. Restart resumes the
run in progress (runner state) and the run counter (daemon.json).

  python3 ground/daemon.py mission.json [--status-port 8080]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import matchdb  # noqa: E402
import mission as mission_mod  # noqa: E402
import runner as runner_mod  # noqa: E402
from runner import STATE_DIR, MissionStopped, Runner, log  # noqa: E402


def load_approval(state_dir: Path, name: str) -> dict:
    p = state_dir / "approval.json"
    if not p.exists():
        return {}
    a = json.loads(p.read_text())
    return a if a.get("mission") == name else {}


def run_daemon(m, client, db, state_dir: Path = STATE_DIR, sleep=time.sleep, poll_s=0.5, on_poll=None,
               resume: bool = False) -> str:
    dpath = state_dir / "daemon.json"
    ds = json.loads(dpath.read_text()) if dpath.exists() else {"mission": m["name"], "next_run": 1, "completed": 0}
    if ds.get("mission") != m["name"]:
        ds = {"mission": m["name"], "next_run": 1, "completed": 0}
    stop = state_dir / "STOP"
    # Review fix: a failed run used to be retried silently by the next start. A loud stop now needs an explicit
    # --resume from the lead (a plain STOP file is acknowledged by deleting it).
    if ds.get("status") == "stopped" and ds.get("reason") != "stop file" and not resume:
        log("DAEMON_REFUSED", reason=ds.get("reason"), hint="read the reason, then restart with --resume")
        return "refused"
    ds.pop("reason", None)

    def save(**kw):
        ds.update(kw, updated=time.time())
        runner_mod.write_state(dpath, ds)

    save(status="running")
    while True:
        ap = load_approval(state_dir, m["name"])
        max_runs = int(ap.get("max_runs", 1))
        if ds["completed"] >= max_runs:
            save(status="finished")
            return "finished"
        if stop.exists():
            save(status="stopped", reason="stop file")
            return "stopped"
        run = ds["next_run"]
        r = Runner(m, client, db, state_dir / f"{m['name']}.run{run}.json", run=run,
                   approved=bool(ap.get("spend")), sleep=sleep, poll_s=poll_s, stop_file=stop, on_poll=on_poll)
        save(current_run=run)
        try:
            r.execute()
        except MissionStopped as e:
            save(status="stopped", reason=str(e))
            return "stopped"
        save(completed=ds["completed"] + 1, next_run=run + 1, current_run=None)
        sleep(float(ap.get("gap_s", 0)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mission")
    ap.add_argument("--status-port", type=int, default=0)
    ap.add_argument("--resume", action="store_true", help="acknowledge a stopped run and continue")
    a = ap.parse_args(argv)
    m = mission_mod.load(a.mission)
    import env
    from client import Client
    cfg = env.load()
    if a.status_port:
        import status
        srv = status.make_server(cfg["db"], "127.0.0.1", a.status_port)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    res = run_daemon(m, Client(cfg["api"], cfg["token"]), matchdb.connect(cfg["db"]), resume=a.resume)
    log("DAEMON_EXIT", result=res)
    return 0 if res == "finished" else 2


if __name__ == "__main__":
    sys.exit(main())
