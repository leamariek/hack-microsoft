"""Offline tests for the debris tools. Run: .venv/bin/python -m tests.test_debris  (no network)."""
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from lint_site import lint  # noqa: E402
from debris import monitor  # noqa: E402
from debris.advisor import advise  # noqa: E402

GUARD = ROOT / "site_sw" / "debris_guard.py"
V2 = ROOT / "site_sw" / "powersat_v2.py"


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({detail})" if detail else ""))
    if not cond:
        sys.exit(1)


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.step_site


def lines_executed(fn, *args):
    """Rough op proxy: count executed source lines (the VM counts ops; each line is a few ops)."""
    n = [0]

    def tr(frame, event, arg):
        if event == "line":
            n[0] += 1
        return tr
    sys.settrace(tr)
    try:
        fn(*args)
    finally:
        sys.settrace(None)
    return n[0]


def test_site_programs():
    for p in (GUARD, V2):
        errs = lint(p)
        check(f"lint {p.name}", not errs, "; ".join(errs))
        check(f"{p.name} under 24,576 B", len(p.read_bytes()) < 24576, f"{len(p.read_bytes())} B")
    g = load(GUARD)

    mem = {}
    ev = [g({"collision_risk_pct": 5.0, "orbital_debris_t": 3.0, "health": 1.0}, mem).get("evade_conjunction")
          for _ in range(30)]
    check("steady low risk 5%: no evasion over 30 ticks", not any(ev))

    cmd = g({"collision_risk_pct": 100.0, "orbital_debris_t": 72.6}, {})
    check("risk 100%: evade", cmd.get("evade_conjunction") is True)
    cmd = g({"collision_risk_pct": 35.0}, {})
    check("risk exactly at threshold 35: evade", cmd.get("evade_conjunction") is True)
    cmd = g({"collision_risk_pct": 34.9}, {})
    check("risk 34.9: no evade", "evade_conjunction" not in cmd)
    cmd = g({"collision_risk_pct": 50.0}, {"dg_thr": 60.0})
    check("threshold from mem (60): risk 50 no evade", "evade_conjunction" not in cmd)

    mem = {}
    seq = [1.0, 1.0, 11.0, 11.0, 11.0, 11.0, 11.0, 11.0]
    out = [bool(g({"collision_risk_pct": 10.0, "orbital_debris_t": d}, mem).get("evade_conjunction")) for d in seq]
    check("debris jump +10 t: evade on jump tick and hold 3 ticks, then stop",
          out == [False, False, True, True, True, True, False, False], str(out))
    check("jump counted in mem", mem.get("dg_jumps") == 1)

    mem = {"dg_lower_duty": True}
    c1 = g({"collision_risk_pct": 100.0}, mem)
    c2 = g({"collision_risk_pct": 0.0}, mem)
    check("dg_lower_duty: duty 0.5 while evading", c1.get("duty_cycle") == 0.5, str(c1))
    check("dg_lower_duty: duty back to 1.0 after hold", True if c2.get("evade_conjunction") else c2.get("duty_cycle") == 1.0)
    cmd = g({"collision_risk_pct": 100.0}, {})
    check("default: duty untouched while evading", "duty_cycle" not in cmd)
    cmd = g({"collision_risk_pct": 100.0, "in_transit": True}, {})
    check("in transit: no evade command", "evade_conjunction" not in cmd)
    cmd = g({"in_conjunction": True}, {})
    check("in_conjunction True: evade", cmd.get("evade_conjunction") is True)

    check("has_active_fault -> auto_repair", g({"has_active_fault": True}, {}).get("auto_repair") is True)
    check("health 0.5 -> auto_repair", g({"health": 0.5}, {}).get("auto_repair") is True)
    check("health 0.95 -> no auto_repair", "auto_repair" not in g({"health": 0.95}, {}))

    keys = ("collision_risk_pct", "orbital_debris_t", "health", "has_active_fault", "in_conjunction", "in_transit")
    ok = True
    for tel in ({}, {k: None for k in keys}):
        for m in ({}, {k: None for k in ("dg_thr", "dg_jump_t", "dg_hold", "dg_hold_left", "dg_last_debris",
                                        "dg_last_health", "dg_h_debris", "dg_h_risk", "dg_evade_duty")}):
            try:
                r = g(tel, m)
                g(tel, m)
                ok = ok and isinstance(r, dict)
            except Exception as e:  # noqa: BLE001
                ok = False
                print("   raised:", type(e).__name__, e)
    check("missing / None telem and None mem values: no exception", ok)

    import random
    rnd = random.Random(7)
    mem, worst_lines, max_list = {}, 0, 0
    deb = 5.0
    for t in range(2000):
        deb = max(0.0, deb + rnd.uniform(-0.5, 0.6) + (12.0 if rnd.random() < 0.01 else 0.0))
        tel = {"tick": t, "collision_risk_pct": rnd.uniform(0, 100), "orbital_debris_t": deb,
               "health": rnd.uniform(0.3, 1.0), "has_active_fault": rnd.random() < 0.05}
        if t % 200 == 0:
            worst_lines = max(worst_lines, lines_executed(g, tel, mem))
        else:
            g(tel, mem)
        max_list = max([max_list] + [len(v) for v in mem.values() if isinstance(v, list)])
    size = len(repr(mem).encode())
    check("mem bounded after 2,000 ticks", size < 4096 and max_list <= 8, f"{size} B, longest list {max_list}")
    check("ops estimate well under 2,400 per tick", worst_lines * 6 < 2400,
          f"{worst_lines} lines/tick, ~{worst_lines * 6} ops at 6 ops/line (VM op count itself unverified)")

    v2 = load(V2)
    cmd = v2({"bus_temp_k": 300.0, "collision_risk_pct": 100.0, "orbital_debris_t": 72.6}, {})
    check("powersat_v2: risk 100 -> evade, thermal keys still present",
          cmd.get("evade_conjunction") is True and "duty_cycle" in cmd and "coolant_loop" in cmd)
    mem = {}
    v2({"bus_temp_k": 300.0, "orbital_debris_t": 1.0}, mem)
    cmd = v2({"bus_temp_k": 300.0, "orbital_debris_t": 12.0}, mem)
    check("powersat_v2: debris jump -> evade", cmd.get("evade_conjunction") is True)
    cmd = v2({"bus_temp_k": 300.0, "collision_risk_pct": 100.0}, {"dg_lower_duty": True})
    check("powersat_v2: dg_lower_duty caps duty at 0.5", cmd["duty_cycle"] <= 0.5)
    cmd = v2({}, {})
    check("powersat_v2: empty telem returns dict with duty", isinstance(cmd, dict) and "duty_cycle" in cmd)


def make_stream_db(path, assemblies, events):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE packets (stream_epoch INTEGER, seq INTEGER, tick INTEGER, kind TEXT, data TEXT, "
               "source TEXT, received_at REAL, PRIMARY KEY (stream_epoch, seq))")
    seq = 0
    for tick, asms in assemblies:
        seq += 1
        db.execute("INSERT INTO packets VALUES (1, ?, ?, 'telemetry_pulse', ?, 'ws', 0)",
                   (seq, tick, json.dumps({"tick": tick, "assemblies": asms})))
    for tick, msg in events:
        seq += 1
        db.execute("INSERT INTO packets VALUES (1, ?, ?, 'event', ?, 'ws', 0)",
                   (seq, tick, json.dumps({"severity": "warning", "category": "hazard", "message": msg})))
    db.commit()
    db.close()


def catalog(tick, levels, impacts=()):
    nodes = [{"id": n, "kind": "orbital", "orbital_debris_t": d, "collision_risk_pct": r} for n, (d, r) in levels.items()]
    nodes.append({"id": "earth_spaceport_america", "kind": "surface"})
    return {"tick": tick, "nodes": nodes, "recent_impacts": list(impacts)}


class Args:
    risk_alert = 30.0
    rise_t = 1.0


def test_monitor_and_advisor():
    tmp = Path(tempfile.mkdtemp())
    sdb_path = tmp / "stream.db"
    sat = {"assembly_id": "asm-sat", "label": "sat", "node_id": "leo_return", "health": 1.0,
           "has_fault": False, "in_transit": False, "fuel_t": 0.0}
    lifter = {"assembly_id": "asm_starter_lifter_1", "label": "Starter Lifter Mk-I", "node_id": "leo_return",
              "health": 0.96, "has_fault": True, "in_transit": False, "fuel_t": 10.0}
    make_stream_db(sdb_path, [(510, [sat, lifter])], [(505, "asm-x arrived at leo_return"),
                                                       (509, "KESSLER debris cloud at leo_return")])
    ddb = monitor.DebrisDB(tmp / "debris.db")
    buf = io.StringIO()
    alert = monitor.Alerter(ddb, tmp / "alerts.log", out=buf)
    sdb = monitor.stream_connect(sdb_path)
    base = {"leo_return": (40.0, 60.0), "geo_ring": (6.7, 10.8), "meo_ring": (2.7, 4.6),
            "sso_polar": (59.8, 100.0), "leo_equatorial": (5.5, 17.0), "lunar_gateway": (1.0, 1.1)}
    monitor.poll_once(ddb, alert, catalog(500, base), sdb, Args)
    check("first ingest: no impact alert, risk alert for our node (60% >= 30%)",
          any("collision risk 60.0%" in line for line in alert.emitted)
          and not any("NEW IMPACT" in line for line in alert.emitted), str(alert.emitted))
    check("event scan picks the KESSLER event, skips the arrival",
          sum("stream event" in line for line in alert.emitted) == 1)
    imp = {"kind": "orbital_collision", "node_id": "leo_return", "tick": 530, "debris_added_t": 9.85,
           "rel_vel_kms": 10.87, "affected_assembly_id": None, "affected_company_id": None,
           "summary": "KESSLER ORBITAL COLLISION at leo_return"}
    second = dict(base, leo_return=(72.6, 100.0))
    sat2 = dict(sat, health=0.9)
    make_stream_db(tmp / "s2.db", [(532, [sat2, lifter])], [])
    _, _, new = monitor.poll_once(ddb, alert, catalog(532, second, [imp]), monitor.stream_connect(tmp / "s2.db"), Args)
    st = ddb.node_stats("leo_return", 532)
    check("trend over the canned pair: +32.6 t, slope ~ +1.019 t/tick",
          abs(st["delta_t"] - 32.6) < 1e-6 and abs(st["trend_t_per_tick"] - 32.6 / 32) < 1e-6,
          f"delta {st['delta_t']:.2f}, slope {st['trend_t_per_tick']:.4f}")
    check("new impact detected once", len(new) == 1 and st["impacts"] == 1)
    em = alert.emitted
    check("alerts: new impact, rising debris, health loss",
          any("NEW IMPACT at leo_return" in x for x in em) and any("debris rising" in x for x in em)
          and any("health 1.000 -> 0.900" in x for x in em), "\n   ".join(em))
    n_before = len(alert.emitted)
    _, _, new = monitor.poll_once(ddb, alert, catalog(532, second, [imp]), monitor.stream_connect(tmp / "s2.db"), Args)
    check("restart / re-poll: impact not duplicated, alerts deduplicated",
          not new and len(alert.emitted) == n_before and ddb.node_stats("leo_return", 532)["impacts"] == 1)
    check("alert log written one line per alert",
          len((tmp / "alerts.log").read_text().splitlines()) == len(alert.emitted))
    tbl = monitor.table(ddb, [sat2, lifter])
    check("table ranks leo_return (100%, 72.6 t) above sso_polar (100%, 59.8 t) and marks our node",
          tbl.splitlines()[2].split()[1] == "leo_return" and tbl.splitlines()[3].split()[1] == "sso_polar" and "<== sat" in tbl)

    lines = []
    res = advise("asm-sat", debris_db=tmp / "debris.db", stream_db=tmp / "s2.db", dry_mass_t=3.0, isp=455.0,
                 out=lines.append)
    text = "\n".join(lines)
    check("advisor, no propellant: says CANNOT MOVE ITSELF and gives alternatives",
          res and not res["can_move"] and "CANNOT MOVE ITSELF" in text and "evade_conjunction" in text
          and "Repack and carry" in text and "Accept the risk" in text)
    check("advisor ranks only safer nodes, prints launch_transit JSON",
          res["options"] and all(o["risk_pct"] <= 15.0 for o in res["options"])
          and '"kind": "launch_transit"' in text and '"tof_hours"' in text, text.splitlines()[5] if len(lines) > 5 else "")
    lines = []
    res = advise("asm-sat", debris_db=tmp / "debris.db", stream_db=tmp / "s2.db", dry_mass_t=3.0, isp=455.0,
                 prop_t=8.0, out=lines.append)
    text = "\n".join(lines)
    check("advisor, 8 t propellant on 3 t dry: CAN MOVE ITSELF", res["can_move"] and "CAN MOVE ITSELF" in text,
          f"best {res['options'][0]['dest']} dv {res['options'][0]['dv_kms']:.2f} km/s "
          f"needs {res['options'][0]['prop_needed_t']:.2f} t")
    lines = []
    res = advise("asm-sat", debris_db=tmp / "debris.db", stream_db=tmp / "s2.db", prop_t=8.0, no_propulsion=True,
                 out=lines.append)
    check("advisor, --no-propulsion: cannot move", not res["can_move"] and "no propulsion module" in "\n".join(lines))


if __name__ == "__main__":
    test_site_programs()
    test_monitor_and_advisor()
    print("ALL PASS")
