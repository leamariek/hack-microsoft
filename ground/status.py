#!/usr/bin/env python3
"""Read-only /status endpoint for the judges. Reads match.db and ground/state/*.json only.

  python3 ground/status.py [--port 8080] [--host 127.0.0.1]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import matchdb  # noqa: E402

STATE_DIR = Path(__file__).resolve().parent / "state"


def build_status(db_path: str, state_dir: Path = STATE_DIR) -> dict:
    out: dict = {"ts": time.time()}
    try:
        db = matchdb.connect(db_path)
    except Exception as e:
        return {**out, "ok": False, "error": f"db unavailable: {type(e).__name__}"}
    try:
        pulse = matchdb.latest(db, "telemetry_pulse")
        out["ok"] = pulse is not None
        out["db_head"] = list(matchdb.head(db))
        out["latest_tick"] = matchdb.latest_tick(db)
        if pulse:
            d = pulse["data"]
            out["company"] = {k: d.get(k) for k in ("tick", "cash", "credit_debt", "beamed_power_revenue_usd",
                                                    "orbital_compute_revenue_usd", "in_transit_count",
                                                    "command_queue_len", "home_spaceport_id")}
            out["home_weather"] = d.get("home_weather")
            out["assemblies"] = [{k: a.get(k) for k in ("assembly_id", "label", "node_id", "in_transit", "health",
                                                       "fuel_t", "power_ratio", "bus_temp_k", "has_fault")}
                                 for a in d.get("assemblies", [])]
        out["recent_receipts"] = [{"tick": r["tick"], "ok": r["data"].get("ok"), "summary": r["data"].get("summary")}
                                  for r in matchdb.recent(db, "action_receipt", 8)]
        out["recent_events"] = [{"tick": r["tick"], "severity": r["data"].get("severity"),
                                 "message": r["data"].get("message")} for r in matchdb.recent(db, "event", 5)]
        gaps = db.execute("SELECT COUNT(*) FROM gaps").fetchone()[0] if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gaps'").fetchone() else 0
        out["stream_gaps"] = gaps
    finally:
        db.close()
    runs = []
    for p in sorted(state_dir.glob("*.run*.json")) if state_dir.exists() else []:
        try:
            s = json.loads(p.read_text())
            runs.append({k: s.get(k) for k in ("mission", "run", "status", "reason", "step_index", "done_steps",
                                               "attempt", "updated")})
        except ValueError:
            pass
    out["missions"] = runs
    dp = state_dir / "daemon.json"
    out["daemon"] = json.loads(dp.read_text()) if dp.exists() else None
    out["stop_file"] = (state_dir / "STOP").exists()
    sw = Path(__file__).resolve().parent.parent / "agents" / "swarm" / "status.json"
    try:  # the agent swarm writes its own snapshot every pass: agents, policy, guard verdicts, decision log
        out["swarm"] = json.loads(sw.read_text()) if sw.exists() else None
    except ValueError:
        out["swarm"] = None
    return out


def make_server(db_path: str, host="127.0.0.1", port=8080, state_dir: Path = STATE_DIR) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def _send(self, code, body: bytes, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/status", "/"):
                self._send(200, json.dumps(build_status(db_path, state_dir), indent=1).encode())
            elif path == "/health":
                self._send(200, b'{"status":"ok"}')
            else:
                self._send(404, b'{"error":"not_found"}')

        def _no(self):
            self._send(405, b'{"error":"read_only"}')

        do_POST = do_PUT = do_DELETE = do_PATCH = _no

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer((host, port), H)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--db", default=os.environ.get("SPACERACE_DB") or str(Path(__file__).resolve().parent / "match.db"))
    a = ap.parse_args()
    srv = make_server(a.db, a.host, a.port)
    print(f"status on http://{a.host}:{a.port}/status", flush=True)
    srv.serve_forever()
