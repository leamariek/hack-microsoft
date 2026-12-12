"""Container entrypoint: runs status, ingestor and swarm in one container on Azure Container Apps.

Storage: the live SQLite files stay on the container's local disk (SQLite WAL is unsafe on an SMB share).
Every SNAPSHOT_SECONDS the supervisor copies consistent snapshots (SQLite backup API) and the swarm's state
files to the Azure Files share at DATA_DIR. On start it restores from there, on SIGTERM it writes a final one.

Single reader: a lease file on the share. A new revision serves /status at once (so it turns ready), but starts
the ingestor and swarm only after the old revision has written its final snapshot and released the lease, or
after the lease went stale. Without DATA_DIR/SEEDED it never starts the ingestor (cutover not done yet).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

APP = Path(os.environ.get("APP_DIR", "/app"))
DATA = Path(os.environ.get("DATA_DIR", "/data"))
SNAPSHOT_SECONDS = int(os.environ.get("SNAPSHOT_SECONDS", "30"))
LEASE_STALE = int(os.environ.get("LEASE_STALE_SECONDS", "90"))
PORT = os.environ.get("STATUS_PORT", "1212")
COCKPIT_PORT = os.environ.get("COCKPIT_PORT", "8080")  # public ingress: console at /, /status passed through
ME = f"{socket.gethostname()}:{os.getpid()}:{int(time.time())}"

SQLITE = ["ground/match.db", "agents/swarm/swarm.db", "agents/swarm/journal.db"]
STATE = ["ground/state", "agents/swarm/orders", "agents/swarm/runs", "agents/swarm/evidence",
         "agents/swarm/qualified.json", "agents/swarm/status.json"]


def log(event: str, **kw) -> None:
    print(json.dumps({"t": time.strftime("%H:%M:%S"), "svc": "supervisor", "event": event, **kw}), flush=True)


# ---- snapshot and restore ----

def snapshot_db(src: Path, dst: Path) -> bool:
    """Consistent copy of a live WAL database: backup to local temp, then copy and rename onto the share."""
    if not src.exists():
        return False
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / src.name
        s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
        d = sqlite3.connect(tmp)
        try:
            s.backup(d)
        finally:
            d.close()
            s.close()
        dst.parent.mkdir(parents=True, exist_ok=True)
        part = dst.with_name(dst.name + ".part")
        shutil.copyfile(tmp, part)
        os.replace(part, dst)
    return True


def copy_path(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    elif src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        part = dst.with_name(dst.name + ".part")
        shutil.copyfile(src, part)
        os.replace(part, dst)


def snapshot(app: Path = APP, data: Path = DATA) -> list[str]:
    done = []
    for rel in SQLITE:
        if snapshot_db(app / rel, data / "snap" / rel):
            done.append(rel)
    for rel in STATE:
        if (app / rel).exists():
            copy_path(app / rel, data / "snap" / rel)
            done.append(rel)
    return done


def restore(app: Path = APP, data: Path = DATA) -> list[str]:
    done = []
    for rel in SQLITE:
        src = data / "snap" / rel
        if src.exists():
            for suffix in ("", "-wal", "-shm"):
                (app / (rel + suffix)).unlink(missing_ok=True)
            copy_path(src, app / rel)
            done.append(rel)
    for rel in STATE:
        src = data / "snap" / rel
        if src.exists():
            copy_path(src, app / rel)
            done.append(rel)
    return done


# ---- lease ----

def lease_read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def lease_try(path: Path, me: str, now: float | None = None, stale: int = LEASE_STALE) -> bool:
    """Take or renew the lease if it is free, ours, or stale. Returns True when we hold it."""
    now = time.time() if now is None else now
    cur = lease_read(path)
    if cur and cur.get("holder") != me and now - float(cur.get("ts", 0)) < stale:
        return False
    part = path.with_name(path.name + "." + str(os.getpid()) + ".part")
    part.write_text(json.dumps({"holder": me, "ts": now}))
    os.replace(part, path)
    cur = lease_read(path)
    return bool(cur and cur.get("holder") == me)


def lease_release(path: Path, me: str) -> None:
    cur = lease_read(path)
    if cur and cur.get("holder") == me:
        path.unlink(missing_ok=True)


# ---- process supervision ----

class Child:
    def __init__(self, name: str, argv: list[str]):
        self.name, self.argv, self.proc, self.backoff, self.started = name, argv, None, 2, 0.0
        self.next_start = 0.0

    def ensure(self) -> None:
        """Start or restart without blocking: the main loop must keep renewing the lease and hear SIGTERM."""
        if self.proc and self.proc.poll() is None:
            return
        if self.proc:
            code = self.proc.returncode
            self.backoff = 2 if time.time() - self.started > 120 else min(self.backoff * 2, 60)
            self.next_start = time.time() + self.backoff
            log("child_exit", child=self.name, code=code, restart_in=self.backoff)
            self.proc = None
        if time.time() < self.next_start:
            return
        self.started = time.time()
        self.proc = subprocess.Popen(self.argv, cwd=str(APP))
        log("child_start", child=self.name, pid=self.proc.pid)

    def stop(self, wait: float = 8) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(wait)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def main() -> int:
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    py = sys.executable
    status = Child("status", [py, "ground/status.py", "--host", "127.0.0.1", "--port", PORT])
    cockpit = Child("cockpit", ["env", f"PORT={COCKPIT_PORT}", "HOST=0.0.0.0", f"STATUS_URL=http://127.0.0.1:{PORT}/status",
                                f"COCKPIT_HISTORY={DATA}/cockpit-history.json", "node", "cockpit/server.js"])
    workers = [Child("ingestor", [py, "ground/ingestor.py"]), Child("swarm", [py, "agents/swarm/swarm.py", "run"])]
    status.ensure()
    cockpit.ensure()
    lease = DATA / "lease.json"
    leader = False
    while not stopping.is_set() and not leader:
        if not (DATA / "SEEDED").exists():
            log("waiting", reason=f"{DATA}/SEEDED missing: run deploy.sh seed (cutover)")
        elif lease_try(lease, ME):
            leader = True
            break
        else:
            log("waiting", reason="lease held by another instance", lease=lease_read(lease))
        status.ensure()
        cockpit.ensure()
        stopping.wait(10)
    if leader:
        log("leader", me=ME, restored=restore())
        last_snap = time.time()
        while not stopping.is_set():
            for c in [status, cockpit, *workers]:
                c.ensure()
            if not lease_try(lease, ME):
                log("lease_lost", lease=lease_read(lease))  # another holder took over: stop reading the stream
                leader = False
                break
            if time.time() - last_snap >= SNAPSHOT_SECONDS:
                try:
                    snapshot()
                except Exception as e:  # keep running, the next pass retries
                    log("snapshot_error", error=f"{type(e).__name__}: {e}"[:300])
                last_snap = time.time()
            stopping.wait(5)
        for c in workers:
            c.stop()
        if leader:  # never overwrite the new holder's snapshots after losing the lease
            try:
                log("final_snapshot", saved=snapshot())
            finally:
                lease_release(lease, ME)
    status.stop(3)
    cockpit.stop(3)
    log("exit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
