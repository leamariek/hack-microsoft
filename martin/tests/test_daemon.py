"""Daemon + first-orbit mission against tests/mock_server.py (Company) and a temp stream.db.

The mock's ring is copied into a real ingestor Store, standing in for the running ingestor.
Run: .venv/bin/python -m tests.test_daemon
"""
import json
import sqlite3
import tempfile
from pathlib import Path

from client.api import SpaceRaceClient
from daemon.missions import propellant_split, spot_cost
from daemon.run import Daemon
from ingestor.store import Store
from tests.mock_server import Company, World, start_company_http

PORT = 18761
ROOT = Path(__file__).resolve().parents[1]


class Harness:
    def __init__(self, tmp: Path, name: str):
        self.tmp = tmp / name
        self.tmp.mkdir()
        self.world = World()
        self.co = Company(self.world)
        self.store = Store(self.tmp / "stream.db")
        self.out: list[str] = []
        self.src = self.tmp / "ascent.py"
        self.src.write_text("def step(telem, mem):\n    return {'throttle': 1.0}\n")
        self.co.run_tick()
        self.sync()

    def sync(self):
        cur = self.store.cursor()
        last = cur[1] if cur else 0
        for p in list(self.world.ring):
            if p["seq"] > last:
                self.store.insert_packet(self.world.epoch, p, "ws")

    def cfg(self, mission_id="first_orbit_t"):
        cfg = json.loads((ROOT / "missions" / "first_orbit.json").read_text())
        cfg["mission_id"] = mission_id
        cfg["flight_software"]["source_path"] = str(self.src)
        return cfg

    def daemon(self, client, *, live=True, max_spend=200_000.0, cfg=None, allow_test_stand=False):
        return Daemon(stream_db=self.tmp / "stream.db", control_db=self.tmp / "control.db",
                      mission_cfg=cfg or self.cfg(), client=client, live=live, max_spend_usd=max_spend,
                      allow_test_stand=allow_test_stand, alerts_log=self.tmp / "alerts.log", out=self.out.append)

    def cycle(self, d, n=1):
        for _ in range(n):
            d.poll()
            self.co.run_tick()
            self.sync()
        d.poll()

    def alerts(self):
        p = self.tmp / "alerts.log"
        return p.read_text() if p.exists() else ""


def intents(h):
    db = sqlite3.connect(h.tmp / "control.db")
    return db.execute("SELECT id, state, created_id, match_note FROM intents ORDER BY send_order").fetchall()


def main():
    tmp = Path(tempfile.mkdtemp())
    checks = []

    # ---- 1. full mission in mock mode, weather hold included ---------------------------------
    h = Harness(tmp, "full")
    ports = iter(range(PORT, PORT + 20))
    state = {}

    def serve(hh):
        if "srv" in state:
            state["srv"].shutdown()
            state["srv"].server_close()
        port = next(ports)
        state["srv"], state["url"] = start_company_http(hh.world, hh.co, port), f"http://127.0.0.1:{port}"
        return state["srv"]

    def client():
        return SpaceRaceClient(state["url"], "sr-test", allow_writes=True, sleep=lambda s: None, timeout=3)

    srv = serve(h)

    h.co.weather.update(clearance="scrub", wind_shear_ms=40.0)
    d = h.daemon(client())
    for _ in range(8):
        h.cycle(d)
    st = d.mission.state()
    assert st["step"] == "weather" and st["status"] == "running", st
    kinds = [a["kind"] for a in h.co.executed]
    assert kinds == ["spot_trade"] * 3 + ["refuel_assembly", "upload_flight_software", "bind_flight_software"], kinds
    assert st["data"]["program_id"] == "gnc-0001"
    assert h.co.executed[5]["program_id"] == "gnc-0001"
    checks.append("purchase -> refuel -> upload (gnc-0001 captured from created_id) -> bind, then holds on scrub")
    h.co.weather.update(clearance="clear", wind_shear_ms=10.0)
    for _ in range(4):
        h.cycle(d)
    st = d.mission.state()
    assert st["status"] == "done", st
    assert st["data"]["flight"]["outcome"] == "success" and st["data"]["transit_id"] == "tr-0001"
    launch = h.co.executed[-1]
    assert launch == {"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "leo_return",
                      "launch_azimuth_deg": 47.72, "weather_override": False}, launch
    need = propellant_split(h.cfg())
    bought = {a["commodity"]: a["delta_tonnes"] for a in h.co.executed if a["kind"] == "spot_trade"}
    assert bought == need == {"lox": 414.07, "lch4": 90.2, "lh2": 15.73}, (bought, need)
    assert h.co.posts["/v1/company/actions"] == 7 and len(h.co.executed) == 7
    assert all(s == "confirmed" for _, s, _, _ in intents(h))
    checks.append("full first-orbit mission: 7 actions posted once each, launch on clear weather, "
                  "flight_playback outcome success recorded, mission done")

    # ---- 2. failed receipt halts the mission ---------------------------------------------------
    h2 = Harness(tmp, "fail")
    srv = serve(h2)
    h2.co.fail_kinds = {"refuel_assembly"}
    d2 = h2.daemon(client())
    for _ in range(6):
        h2.cycle(d2)
    st = d2.mission.state()
    assert st["status"] == "halted" and st["step"] == "refuel", st
    assert [a["kind"] for a in h2.co.executed] == ["spot_trade"] * 3 + ["refuel_assembly"]
    assert h2.co.posts["/v1/company/actions"] == 4
    assert "failed receipt" in h2.alerts() and "HALTED at refuel" in h2.alerts()
    checks.append("failed refuel receipt halts the mission at refuel, alerts, nothing further sent or retried")

    # ---- 3. restart mid-mission (and a crash between POST and ledger write) ---------------------
    h3 = Harness(tmp, "restart")
    srv = serve(h3)
    d3 = h3.daemon(client())
    d3.poll()                                   # sends the three buys
    assert h3.co.posts["/v1/company/actions"] == 3
    del d3                                      # "crash" before any receipt
    d3b = h3.daemon(client())
    d3b.poll()
    assert h3.co.posts["/v1/company/actions"] == 3, "restart re-sent intents that were already sent"
    h3.co.run_tick(); h3.sync()
    d3b.poll()                                  # receipts confirm buys, refuel sent
    h3.co.run_tick(); h3.sync()
    d3b.poll()                                  # refuel confirmed, upload sent
    # simulate a crash after the upload POST but before the ledger recorded 'sent'
    db = sqlite3.connect(h3.tmp / "control.db")
    db.execute("UPDATE intents SET state='planned' WHERE id LIKE '%/upload'")
    db.commit()
    del d3b
    d3c = h3.daemon(client())
    d3c.poll()                                  # resends upload with the same key
    assert any("dedup=True" in line for line in h3.out), h3.out[-5:]
    for _ in range(4):
        h3.cycle(d3c)
    kinds = [a["kind"] for a in h3.co.executed]
    assert kinds.count("upload_flight_software") == 1 and kinds.count("spot_trade") == 3, kinds
    assert d3c.mission.state()["status"] == "done"
    checks.append("restart mid-mission: no re-send of sent intents; crash-before-ledger-write resend was "
                  "deduplicated by key; each action executed once; mission completes")

    # ---- 4. ambiguous transport on a keyed send -> same-key resend -------------------------------
    h4 = Harness(tmp, "ambiguous")
    srv = serve(h4)
    h4.co.post_script[:] = ["reset_after_accept", "reset", "reset", "reset"]
    d4 = h4.daemon(client())
    d4.poll()
    rows = intents(h4)
    assert rows[0][1] == "ambiguous", rows
    for _ in range(4):
        h4.cycle(d4)
    assert [a["kind"] for a in h4.co.executed].count("spot_trade") == 3
    assert "ambiguous submit" in h4.alerts()
    checks.append("ambiguous submit marked 'ambiguous', resent with same key, executed exactly once")

    # ---- 5. dry-run sends nothing; spend ceiling holds a step; alerts --------------------------
    h5 = Harness(tmp, "dry")
    srv = serve(h5)
    d5 = h5.daemon(None, live=False, max_spend=None)
    for _ in range(3):
        h5.cycle(d5)
    assert not h5.co.posts and any("DRY-RUN would send [buy]" in l for l in h5.out)
    assert sum("DRY-RUN would send" in l for l in h5.out) == 3       # logged once per key
    assert not intents(h5)
    d6 = Harness(tmp, "ceiling")
    d6d = d6.daemon(client(), max_spend=50_000.0)
    srv = serve(d6)
    d6d.poll()
    assert not d6.co.posts and "spend ceiling" in d6.alerts()
    d6.co.emit("event", {"tick": d6.world.tick, "severity": "warning", "category": "thermal_runaway", "message": "hot"})
    d6.sync()
    d6d.poll(now=d6d.last_pulse_wall + 4 * d6d.tick_s + 1)
    a = d6.alerts()
    assert "thermal_runaway" in a and "ingestor stale" in a
    est = sum(spot_cost("earth_spaceport_america", c, t)["cost_usd"] for c, t in propellant_split(h.cfg()).items())
    checks.append(f"dry-run: 0 POSTs, 3 'would send' lines, no intents written; ceiling $50k holds the "
                  f"${est:,.0f} buy step; warning event + stale-ingestor alerts fire")

    srv.shutdown()
    for c in checks:
        print("PASS", c)


if __name__ == "__main__":
    main()
