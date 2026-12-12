"""Autopilot tests. `PYTHONPATH=. .venv/bin/python -m tests.test_autopilot` prints PASS lines.
Live-mode tests run only against tests/mock_server.py (a local HTTP server); nothing reaches the game."""
from __future__ import annotations

import json
import math
import socket
import sqlite3
import tempfile
import time
from pathlib import Path

from autopilot import calibrate, model as M
from autopilot.controller import Controller, Limits, StreamView
from autopilot.sim import Plan, simulate
from client.api import SpaceRaceClient
from tests.mock_server import Company, World, start_company_http

RESULTS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    line = f"{'PASS' if cond else 'FAIL'} {name}" + (f"  ({detail})" if detail else "")
    print(line)
    RESULTS.append(line)


# ----------------------------------------------------------------------------- model
def test_price_formula():
    rows = calibrate.price_check()
    live = Path(calibrate.DATA / "live_macro.json")
    if live.exists():
        for s, v in json.loads(live.read_text())["macro_economy"]["sectors"].items():
            if s in M.SECTOR_BASE:
                pred = M.price(s, v["tick_world_supply"], v["demand_capacity"])
                rows.append({"err_pct": 100 * (pred - v["clearing_price_usd"]) / v["clearing_price_usd"]})
    worst = max(abs(r["err_pct"]) for r in rows)
    ok("price formula reproduces recorded clearing prices to 0.5 %", worst < 0.5, f"{len(rows)} prices, worst {worst:.4f} %")


def test_revenue_reproduction():
    c = calibrate.load()
    for k in ("power", "compute"):
        r = c["revenue"][k]
        mid, obs = r["predicted_total"]["mid"], r["observed_total"]
        err = (mid - obs) / obs
        ok(f"model reproduces observed {k} revenue within the stated +-10 %", abs(err) < 0.10,
           f"observed ${obs:,.0f}, model ${mid:,.0f} ({100 * err:+.1f} %)")


def test_decay_fit():
    c = calibrate.load()
    fit = c["decay_fit"]
    hist = c["decay_history_leo"]
    obs = sum(h["rate_per_tick"] * h["craft_ticks"] for h in hist)
    pred = sum((fit["floor"] + fit["c_per_t"] * h["debris_t"]) * h["craft_ticks"] for h in hist)
    ok("decay fit reproduces our total LEO health loss within 15 %", abs(pred - obs) / obs < 0.15,
       f"observed {obs:.2f} health, fit {pred:.2f}, R2 {fit['r2']:.2f}")
    late = [h for h in hist if h["tick"] >= 1550]
    early = [h for h in hist if 1100 <= h["tick"] < 1450]
    ok("decay fit orders the history (late cascade faster than early)",
       min(fit["floor"] + fit["c_per_t"] * h["debris_t"] for h in late) > max(fit["floor"] + fit["c_per_t"] * h["debris_t"] for h in early) * 0.9
       and sum(h["rate_per_tick"] for h in late) / len(late) > 3 * sum(h["rate_per_tick"] for h in early) / len(early))


def test_mc_deterministic_and_fast():
    pl = Plan(sat="beam1", n_sats=10, tenders=1)
    a = simulate(pl, runs=300, seed=5)
    b = simulate(pl, runs=300, seed=5)
    d = simulate(pl, runs=300, seed=6)
    ok("Monte Carlo is deterministic given a seed", a["nev_mean"] == b["nev_mean"] and a["p_loss"] == b["p_loss"]
       and d["nev_mean"] != a["nev_mean"])
    t = time.time()
    simulate(pl, runs=1000, seed=1)
    dt = time.time() - t
    ok("1000 runs x ~8,000 ticks under a minute", dt < 60, f"{dt:.1f} s")


def test_payload_limit():
    try:
        simulate(Plan(sat="compute1", n_sats=1, delivery="meo_m3"), runs=10)
        raised = False
    except ValueError:
        raised = True
    ok("simulator refuses kits over the M3 10.1 t MEO payload", raised)


# ----------------------------------------------------------------------------- canned stream helpers
SCHEMA = ("CREATE TABLE packets (stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER, kind TEXT NOT NULL,"
          " data TEXT NOT NULL, source TEXT NOT NULL, received_at REAL NOT NULL, PRIMARY KEY (stream_epoch, seq))")


def make_stream(tmp: Path) -> Path:
    p = tmp / "stream.db"
    db = sqlite3.connect(p)
    db.execute(SCHEMA)
    db.commit()
    db.close()
    return p


def put(p: Path, pkts: list[dict]) -> None:
    db = sqlite3.connect(p)
    for k in pkts:
        db.execute("INSERT OR IGNORE INTO packets VALUES (0,?,?,?,?,?,?)",
                   (k["seq"], k["tick"], k["kind"], json.dumps(k["data"]), "ws", time.time()))
    db.commit()
    db.close()


def make_debris(tmp: Path, rows: list[tuple], name: str = "debris.db") -> Path:
    p = tmp / name
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE node_debris (tick INTEGER, node_id TEXT, orbital_debris_t REAL, collision_risk_pct REAL)")
    db.executemany("INSERT INTO node_debris VALUES (?,?,?,?)", rows)
    db.commit()
    db.close()
    return p


def pulse(seq, tick, cash=3_148_144.0, clearance="clear", shear=7.0):
    return {"seq": seq, "tick": tick, "kind": "telemetry_pulse",
            "data": {"tick": tick, "cash": cash, "credit_debt": 0.0, "assemblies": [],
                     "home_weather": {"clearance": clearance, "wind_shear_ms": shear},
                     "beamed_power_revenue_usd": 0.0, "orbital_compute_revenue_usd": 0.0}}


PLAN_MEO = {"plan_id": "t1", "orbit": "meo_ring", "sat": "beam1", "n_sats": 1, "tenders": 0, "blueprint": "beam_sat_1t",
            "kit_usd": 103_230.0, "assumed_rev_per_sat_tick": 750, "assumed_wear_per_tick": 1e-4}


def test_dry_run(tmp: Path):
    s = make_stream(tmp)
    put(s, [pulse(1, 2000)])
    d = make_debris(tmp, [(1990, "meo_ring", 0.8, 1.3), (2000, "meo_ring", 0.75, 1.3)])
    sent_http = []

    class Boom:
        def post_actions(self, *a, **k):
            sent_http.append(a)
            raise AssertionError("dry-run must not send")

    c = Controller(dict(PLAN_MEO), StreamView(s), client=Boom(), live=False, state_path=tmp / "st_dry.json",
                   debris_db=d, live_catalog=None, stop_file=tmp / "STOP", log=lambda m: None)
    st = c.step()
    prev = c.preview()
    kinds = [[a["kind"] for a in acts] for _, acts in prev]
    want = [["build_assembly", "build_assembly"], ["bind_flight_software", "spot_trade", "spot_trade", "spot_trade", "spot_trade"],
            ["refuel_assembly"], ["launch_transit"], ["launch_transit"], ["deploy_kit"],
            ["scrap_assembly", "bind_site_autonomy", "set_policy"]]
    ok("dry-run on a canned stream produces the right action list", st == "dry-run" and kinds == want,
       " / ".join("+".join(k) for k in kinds))
    launch = prev[3][1][0]
    ok("dry-run launch uses azimuth 47.72, kit, no weather override",
       launch["launch_azimuth_deg"] == 47.72 and launch["weather_override"] is False and launch["kits"] == ["t1_kit_0"])
    ok("dry-run sends nothing", not sent_http and c.sent and c.state["pending"] is None)


# ----------------------------------------------------------------------------- mock live server
class Co(Company):
    def __init__(self, world):
        super().__init__(world)
        self.n = 0

    def _exec(self, a):
        k, t = a["kind"], self.world.tick
        if k in self.fail_kinds:
            return super()._exec(a)
        if k == "build_assembly":
            self.n += 1
            if a.get("packed"):
                self.cash -= 103_230.0
                return {"ok": True, "created_id": f"kit-{self.n}", "tick": t,
                        "summary": f"packed payload kit '{a.get('label')}' (kit-{self.n}, blueprint {a['blueprint_id']}, 7.8t) for $103230"}
            self.cash -= 360_000.0
            return {"ok": True, "created_id": f"asm-{self.n}", "tick": t, "summary": f"built '{a.get('label')}' (asm-{self.n})"}
        if k == "deploy_kit":
            self.n += 1
            return {"ok": True, "created_id": f"asm-{self.n}", "tick": t, "summary": f"deployed kit {a['kit_id']} as asm-{self.n}"}
        return super()._exec(a)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def live_rig(tmp: Path, name: str, fail=(), stop_after_step=None, max_spend=900_000.0):
    world = World()
    world.tick = 2000
    co = Co(world)
    co.fail_kinds = set(fail)
    port = free_port()
    srv = start_company_http(world, co, port)
    cli = SpaceRaceClient(f"http://127.0.0.1:{port}", "test-token", allow_writes=True, sleep=lambda s: None)
    sdb = make_stream(tmp / name) if (tmp / name).mkdir() is None else None
    deb = make_debris(tmp / name, [(1990, "meo_ring", 0.8, 1.3), (2000, "meo_ring", 0.75, 1.3)])
    stop = tmp / name / "STOP"
    c = Controller(dict(PLAN_MEO), StreamView(sdb), client=cli, live=True, limits=Limits(max_spend_usd=max_spend),
                   state_path=tmp / name / "state.json", debris_db=deb, live_catalog=None, stop_file=stop,
                   log=lambda m: None, good_ticks_fn=lambda t, w: [(t, 3.4, 5.3)])
    last = [0]

    def pump():
        with world.lock:
            new = [p for p in world.ring if p["seq"] > last[0]]
        if new:
            put(sdb, new)
            last[0] = new[-1]["seq"]

    co.run_tick()
    pump()
    statuses = []
    for i in range(80):
        st = c.step()
        statuses.append(st)
        if stop_after_step and c.state["step"] == stop_after_step and not stop.exists():
            stop.write_text("halt")
        if st in ("complete", "halted", "stopped"):
            break
        co.run_tick()
        pump()
    srv.shutdown()
    return c, co, statuses


def test_live_full_build(tmp: Path):
    c, co, st = live_rig(tmp, "full")
    kinds = [a["kind"] for a in co.executed]
    want = ["build_assembly", "build_assembly", "bind_flight_software", "spot_trade", "spot_trade", "spot_trade", "spot_trade",
            "refuel_assembly", "launch_transit", "launch_transit", "deploy_kit", "scrap_assembly", "bind_site_autonomy", "set_policy"]
    ok("live mode vs mock server executes a full satellite build", st[-1] == "complete" and kinds == want,
       f"{len(kinds)} actions, final status {st[-1]}")
    keys = [k for k, _ in c.sent]
    ok("every batch carries a deterministic idempotency key", keys == [f"ap-t1-u0-{s}" for s in
       ("build", "fuel", "refuel", "launch", "transfer", "deploy", "commission")])
    ids = c.state["ids"]["0"]
    ok("receipt ids flow into later steps", co.executed[-3]["assembly_id"] == ids["rocket"] and co.executed[-1]["assembly_id"] == ids["sat"])


def test_live_failed_receipt(tmp: Path):
    c, co, st = live_rig(tmp, "fail", fail=("refuel_assembly",))
    kinds = [a["kind"] for a in co.executed]
    ok("stops on a failed receipt and never launches", st[-1] == "halted" and "launch_transit" not in kinds
       and c.state["halted"] and "refuel" in c.state["halted"], c.state["halted"][:70] if c.state["halted"] else "")
    n_posts = co.posts.get("/v1/company/actions", 0)
    ok("no retry after the failure", n_posts == 3, f"{n_posts} POSTs")


def test_live_stop_file(tmp: Path):
    c, co, st = live_rig(tmp, "stop", stop_after_step="fuel")
    kinds = [a["kind"] for a in co.executed]
    ok("STOP file halts sending at once", st[-1] == "stopped" and "refuel_assembly" not in kinds, f"executed {len(kinds)} actions")


def test_safety(tmp: Path):
    s = make_stream(tmp / "safety") if (tmp / "safety").mkdir() is None else None
    put(s, [pulse(1, 2000)])
    hi = make_debris(tmp / "safety", [(2000, "meo_ring", 30.0, 45.0)])
    c = Controller(dict(PLAN_MEO), StreamView(s), live=False, state_path=tmp / "safety" / "a.json", debris_db=hi,
                   live_catalog=None, stop_file=tmp / "safety" / "STOP", log=lambda m: None)
    ok("never builds or launches into an orbit above the risk limit", c.step() == "blocked"
       and "collision risk" in (c.gate("launch", 0, c.latest()) or ""))
    lo = make_debris(tmp / "safety", [(2001, "meo_ring", 0.7, 1.2)], "debris_lo.db")
    put(s, [pulse(2, 2001, cash=900_000.0)])
    c2 = Controller(dict(PLAN_MEO), StreamView(s), live=False, state_path=tmp / "safety" / "b.json", debris_db=lo,
                    live_catalog=None, stop_file=tmp / "safety" / "STOP", log=lambda m: None)
    ok("never spends below the cash floor", "cash floor" in (c2.gate("build", 463_230.0, c2.latest()) or ""))
    put(s, [pulse(3, 2002, cash=3_000_000.0)])
    c3 = Controller(dict(PLAN_MEO), StreamView(s), client=object(), live=True, limits=Limits(max_spend_usd=100_000.0),
                    state_path=tmp / "safety" / "c.json", debris_db=lo, live_catalog=None, stop_file=tmp / "safety" / "STOP",
                    log=lambda m: None)
    ok("spend ceiling holds", "spend ceiling" in (c3.gate("build", 463_230.0, c3.latest()) or ""))
    put(s, [pulse(4, 2003, clearance="scrub", shear=30.0)])
    ok("no launch in bad weather", "weather" in (c3.gate("launch", 0, c3.latest()) or ""))
    try:
        Controller(dict(PLAN_MEO), StreamView(s), client=object(), live=True, limits=Limits(max_spend_usd=0),
                   state_path=tmp / "safety" / "d.json")
        refused = False
    except SystemExit:
        refused = True
    from autopilot import run as R
    try:
        R.main(["--live", "--stream", str(s)])
        cli_refused = False
    except SystemExit:
        cli_refused = True
    ok("--live refuses to start without --max-spend-usd and --plan", refused and cli_refused)


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        test_price_formula()
        test_revenue_reproduction()
        test_decay_fit()
        test_mc_deterministic_and_fast()
        test_payload_limit()
        test_dry_run(tmp)
        test_live_full_build(tmp)
        test_live_failed_receipt(tmp)
        test_live_stop_file(tmp)
        test_safety(tmp)
    bad = [r for r in RESULTS if r.startswith("FAIL")]
    print(f"{len(RESULTS) - len(bad)} passed, {len(bad)} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
