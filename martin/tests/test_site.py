"""Offline checks of the powersat step_site program. Run: .venv/bin/python -m tests.test_site"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from lint_site import lint  # noqa: E402
from sim.site_thermal import SiteThermal, run_program  # noqa: E402

SRC = ROOT / "site_sw" / "powersat_v1.py"
MODS = ["solar_power_transmitter", "solar_power_transmitter", "radiator"]


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({detail})" if detail else ""))
    if not cond:
        sys.exit(1)


def load():
    spec = importlib.util.spec_from_file_location("powersat_v1", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.step_site


def main():
    errs = lint(SRC)
    check("lint step_site grammar", not errs, "; ".join(errs))
    size = len(SRC.read_bytes())
    check("source size under 24,576 B", size < 24576, f"{size} B")
    step = load()

    # 300 ticks nominal at leo_return, both heat-vs-sunlight assumptions
    for follows in (False, True):
        sim = SiteThermal("frame_orbital", MODS, heat_follows_sun=follows)
        hist, mem = run_program(step, sim, 300)
        duties = [c["duty_cycle"] for _, _, c in hist[50:]]
        temps = [t for _, t, _ in hist]
        inside = 238.0 <= sim.t_min and sim.t_max <= 345.0
        check(f"300 ticks nominal (heat_follows_sun={follows}) inside 238..345 K", inside,
              f"T {sim.t_min:.1f}..{sim.t_max:.1f} K, settled T {temps[-1]:.1f} K")
        check(f"sustained duty >= 1.0 (heat_follows_sun={follows})", min(duties) >= 1.0,
              f"duty settled {duties[-1]:.2f}, min after tick 50 {min(duties):.2f}")
        mem_bytes = len(repr(mem).encode())
        check("mem footprint small", mem_bytes < 16384, f"~{mem_bytes} B")

    # Hot start: controller must pull temperature back without passing 395 K
    sim = SiteThermal("frame_orbital", MODS, t_bus=370.0)
    run_program(step, sim, 40)
    check("hot start 370 K recovers below 345 K, never >= 395 K", sim.t_bus < 345.0 and sim.t_max < 395.0,
          f"end {sim.t_bus:.1f} K, max {sim.t_max:.1f} K")

    # Cold start: heater engages and bus never freezes
    sim = SiteThermal("frame_orbital", MODS, t_bus=215.0)
    hist, _ = run_program(step, sim, 20)
    check("cold start 215 K: heater on and loop stowed at first tick",
          hist[0][2].get("heater_kw", 0) > 0 and hist[0][2].get("coolant_loop") == "stowed",
          f"heater {hist[0][2].get('heater_kw'):.0f} kW")
    check("cold start ends inside nominal band", 238.0 <= sim.t_bus <= 345.0, f"{sim.t_bus:.1f} K")

    # SEL latch
    cmd = step({"bus_temp_k": 300.0, "sel_latched": True}, {})
    check("SEL latch -> avionics_power_cycle", cmd.get("avionics_power_cycle") is True)

    # Loop A pressure loss in the surrogate
    sim = SiteThermal("frame_orbital", MODS)
    sim.loop_a_kpa = 20.0
    hist, _ = run_program(step, sim, 100)
    loops = {c["coolant_loop"] for _, _, c in hist}
    check("loop A pressure loss -> loop_b", loops == {"loop_b"}, str(loops))
    check("loop A loss: bus still inside 238..345 K", 238.0 <= sim.t_min and sim.t_max <= 345.0,
          f"T {sim.t_min:.1f}..{sim.t_max:.1f} K, duty {hist[-1][2]['duty_cycle']:.2f}")

    # Collision risk (leo_return default: 100 %, 72.6 t debris)
    cmd = step({"bus_temp_k": 300.0, "collision_risk_pct": 100.0, "orbital_debris_t": 72.6}, {})
    check("collision risk 100 % -> evade_conjunction", cmd.get("evade_conjunction") is True)
    cmd = step({"bus_temp_k": 300.0, "collision_risk_pct": 5.0, "orbital_debris_t": 0.0}, {})
    check("collision risk 5 % -> no evade", "evade_conjunction" not in cmd)

    # SEU counter rising
    mem = {}
    step({"bus_temp_k": 300.0, "edac_seu_count": 3}, mem)
    cmd = step({"bus_temp_k": 300.0, "edac_seu_count": 5}, mem)
    check("SEU count rising -> edac_scrub", cmd.get("edac_scrub") is True)

    # Flare / CME -> safe posture
    cmd = step({"bus_temp_k": 300.0, "flare_active": True}, {})
    check("flare -> duty <= 0.3 + scrub", cmd["duty_cycle"] <= 0.3 and cmd.get("edac_scrub") is True)
    cmd = step({"bus_temp_k": 300.0, "cme_eta_ticks": 1}, {})
    check("CME in 1 tick -> duty <= 0.3", cmd["duty_cycle"] <= 0.3)

    # Fault / low health
    cmd = step({"bus_temp_k": 300.0, "has_active_fault": True}, {})
    check("active fault -> auto_repair", cmd.get("auto_repair") is True)
    cmd = step({"bus_temp_k": 300.0, "health": 0.3}, {})
    check("health 0.3 -> auto_repair + duty <= 0.5", cmd.get("auto_repair") is True and cmd["duty_cycle"] <= 0.5)

    # Missing / None telemetry must not raise
    for tel in ({}, {k: None for k in ("bus_temp_k", "health", "loop_a_kpa", "loop_b_kpa", "edac_seu_count",
                                       "collision_risk_pct", "orbital_debris_t", "cme_eta_ticks",
                                       "flare_active", "sel_latched")}):
        cmd = step(tel, {})
        check(f"telem with {len(tel)} keys (missing/None) returns a dict", isinstance(cmd, dict) and "duty_cycle" in cmd)
    cmd = step({"bus_temp_k": 300.0}, {"duty": None, "last_seu": None})
    check("corrupt mem values do not raise", isinstance(cmd, dict))

    # Runaway guard
    cmd = step({"bus_temp_k": 385.0}, {"duty": 1.2})
    check("385 K -> disabled, duty 0", cmd["enabled"] is False and cmd["duty_cycle"] == 0.0)
    print("ALL PASS")


if __name__ == "__main__":
    main()
