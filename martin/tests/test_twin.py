"""Offline checks of the ascent twin and flight software. Run: .venv/bin/python -m tests.test_twin"""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from lint_vm import lint  # noqa: E402
from sim.physics import (STARTER_BUS_T, Stage, fly_ascent, fly_booster_landing, load_step,  # noqa: E402
                         spaceport_america, starter_lifter)

SPEC_TELEM_KEYS = """phase body_id t alt_m r_m body_radius_m body_mu_m3_s2 body_g_ms2 gravity_ms2 local_g_ms2
rot_vel_ms escape_vel_ms target_alt_m downrange_m pad_error_m v_radial_ms v_tangential_ms v_rel_tangential_ms
v_surface_ms v_air_ms wind_shear_ms orbital_speed_ms speed_ms mach dyn_pressure_pa max_q_limit_pa aoa_deg
atm_pressure_pa heat_flux_wm2 convective_heat_wm2 radiative_heat_wm2 ablator_remaining_t g_load mass_t stage_idx
stage_fuel_t engine_count single_engine_thrust_kn min_throttle max_thrust_kn isp_eff_s nozzle_eps fairing_attached
max_touchdown_speed_ms chutes_deployed chute_max_mass_t terrain_slope_deg boulder_hazard anchor_required_above_ms
anchor_grapple_armed rel_x_m rel_y_m rel_vx_ms rel_vy_ms range_m closing_speed_ms cone_angle_deg mean_motion_rad_s
max_rcs_accel_ms2 rcs_fuel_t""".split()
FORBIDDEN_TELEM = ("apoapsis_m", "periapsis_m", "target_orb_vel_ms", "max_accel_ms2", "twr_local",
                   "stopping_dist_m", "mars_retro_required")


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({detail})" if detail else ""))
    if not cond:
        sys.exit(1)


def main():
    port = spaceport_america()
    veh = starter_lifter()

    s1 = Stage("Booster-S1", "methalox", 410.0, 9, 890.0, 16.0, reusable=True)
    s2 = Stage("Upper-S2", "hydrolox", 110.0, 2, 580.0, 78.0)
    check("stage dry masses equal the spec dry-mass floor",
          abs(s1.dry_mass_t() - veh.stages[0].dry_mass_t()) < 1e-9
          and abs(s2.dry_mass_t() - veh.stages[1].dry_mass_t()) < 1e-9)
    check("bus/frame remainder is ~4.21 t", abs(STARTER_BUS_T - 4.212) < 0.01, f"{STARTER_BUS_T:.4f} t")

    for f in ("ascent_v1.py", "ascent_v2.py", "booster_landing_v1.py"):
        errs = lint(ROOT / "flight_sw" / f, "step")
        check(f"{f} passes VM lint", not errs, "; ".join(errs))

    seen = {}

    def spy(telem, mem):
        if not seen:
            seen.update(telem)
        return v1(telem, mem)

    v1 = load_step((ROOT / "flight_sw" / "ascent_v1.py").read_text())
    res = fly_ascent(spy, veh, port, 47.7, live_wind_shear_ms=port.live_wind_shear_ms)
    missing = [k for k in SPEC_TELEM_KEYS if k not in seen]
    check("telem carries every spec key", not missing, ", ".join(missing))
    check("telem omits the spec's forbidden helpers", not any(k in seen for k in FORBIDDEN_TELEM))
    check("nominal v1 reaches orbit from Spaceport America at az 47.7", res.outcome == "success",
          f"{res.diagnostic}; {res.prop_remaining_t:.2f} t left")
    check("nominal inclination is leo_return's 51.64 deg", abs(res.inclination_deg - 51.64) < 0.1,
          f"{res.inclination_deg:.2f}")
    check("nominal orbit meets the spec envelope",
          res.peri_m >= 145_000 and res.ecc < 0.22 and res.apo_m < 1_600_000,
          f"{res.peri_m/1000:.0f} x {res.apo_m/1000:.0f} km, e {res.ecc:.3f}")

    heavy = starter_lifter(payload_t=13.5)
    for az in (47.7, 132.3, 90.0):
        bad = [s for s in range(1, 11)
               if fly_ascent(v1, heavy, port, az, seed=s, live_wind_shear_ms=52.0).outcome != "success"]
        check(f"v1, 13.5 t payload, 52 m/s shear, az {az}: 10/10 seeds", not bad, f"failed seeds {bad}")

    bl = load_step((ROOT / "flight_sw" / "booster_landing_v1.py").read_text())
    r = fly_booster_landing(bl, veh, port, 47.7, fuel_t=30.0)
    check("booster_landing_v1 standalone (30 t) lands on ASDS", r.outcome == "landed_asds", r.diagnostic)

    v2 = load_step((ROOT / "flight_sw" / "ascent_v2.py").read_text())
    a = fly_ascent(v2, veh, port, 47.7, live_wind_shear_ms=6.0)
    b = fly_booster_landing(bl, veh, port, 47.7, fuel_t=a.s1_fuel_at_sep_t, state=a.s1_sep_state)
    check("ascent_v2 reaches orbit and its booster lands", a.outcome == "success" and b.landed,
          f"{a.diagnostic}; booster {b.diagnostic}")
    print("ALL PASS")


if __name__ == "__main__":
    main()
