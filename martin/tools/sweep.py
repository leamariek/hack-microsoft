"""Fly a flight script through the local RK4 twin across dispersion seeds.

Defaults: our real pad (earth_spaceport_america, lat 32.99, 1,401 m, corridor 40..180,
live shear 6 m/s) and the real bp_starter_lifter_mk1 (live blueprint masses).

Usage:
  python3 tools/sweep.py flight_sw/ascent_v2.py                       # 200 seeds, az for leo_return
  python3 tools/sweep.py flight_sw/ascent_v2.py --az 90 --payload 13.5 --shear 52
  python3 tools/sweep.py flight_sw/ascent_v2.py --nominal --trace trace.csv
  python3 tools/sweep.py flight_sw/ascent_v2.py --matrix              # az x payload x shear table
Exit code 0 only when every seed reaches orbit.
"""
import argparse
import csv
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sim.physics import (STARTER_BUS_T, STARTER_FAIRING_T, Spaceport,  # noqa: E402
                         azimuth_for_inclination, fly_ascent, load_step, plane_change_dv,
                         spaceport_america, starter_lifter)

TARGETS = {"leo_return": (400_000.0, 51.64), "leo_equatorial": (400_000.0, 2.5),
           "leo_freeflyer": (560_000.0, 28.5), "sso_polar": (620_000.0, 97.6)}
HOME = spaceport_america()


def run_case(step, port, veh, az, target_alt, seeds, shear, keep_trace=False):
    """Returns (passed, total, fails, min_prop, worst_q, worst_g, results)."""
    fails, results = [], []
    for s in seeds:
        res = fly_ascent(step, veh, port, az, target_alt_m=target_alt, seed=s,
                         live_wind_shear_ms=shear, keep_trace=keep_trace)
        results.append((s, res))
        if res.outcome != "success":
            fails.append((s, res))
    ok = [r for _, r in results if r.outcome == "success"]
    min_prop = min((r.prop_remaining_t for r in ok), default=float("nan"))
    worst_q = max(r.peak_q_pa for _, r in results)
    worst_g = max(r.peak_g for _, r in results)
    return len(seeds) - len(fails), len(seeds), fails, min_prop, worst_q, worst_g, results


def matrix(step, a, port):
    target_alt = TARGETS[a.dest][0]
    seeds = list(range(1, a.seeds + 1))
    azs = [47.7, 132.3, 90.0]
    any_fail = False
    print(f"{'az':>6} {'payload':>7} {'shear':>5} {'passed':>9} {'min prop t':>10} {'max Q kPa':>9} {'max g':>6}")
    for az in azs:
        for pl in (0.0, 13.5):
            veh = starter_lifter(fairing_mass_t=a.fairing_mass, extra_mass_t=a.extra_mass, payload_t=pl)
            for sh in (0.0, 6.0, 30.0, 52.0):
                p, n, fails, mp, wq, wg, _ = run_case(step, port, veh, az, target_alt, seeds, sh)
                any_fail |= bool(fails)
                print(f"{az:6.1f} {pl:7.1f} {sh:5.0f} {p:4d}/{n:<4d} {mp:10.2f} {wq/1000:9.1f} {wg:6.2f}"
                      + (f"   first fail seed {fails[0][0]}: {fails[0][1].diagnostic}" if fails else ""),
                      flush=True)
    return any_fail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("script")
    ap.add_argument("--seeds", type=int, default=200)
    ap.add_argument("--nominal", action="store_true", help="single run, no dispersion")
    ap.add_argument("--matrix", action="store_true", help="az 47.7/132.3/90 x payload 0/13.5 x shear 0/6/30/52")
    ap.add_argument("--dest", default="leo_return", choices=sorted(TARGETS))
    ap.add_argument("--lat", type=float, default=HOME.lat_deg)
    ap.add_argument("--elev", type=float, default=HOME.elevation_m)
    ap.add_argument("--az", type=float, default=None, help="default: azimuth that hits the target inclination")
    ap.add_argument("--min-az", type=float, default=HOME.min_azimuth_deg)
    ap.add_argument("--max-az", type=float, default=HOME.max_azimuth_deg)
    ap.add_argument("--shear", type=float, default=HOME.live_wind_shear_ms, help="live wind_shear_ms")
    ap.add_argument("--fairing-mass", type=float, default=STARTER_FAIRING_T)
    ap.add_argument("--extra-mass", type=float, default=STARTER_BUS_T, help="bus/frame mass riding with S2, t")
    ap.add_argument("--payload", type=float, default=0.0)
    ap.add_argument("--trace", default=None)
    a = ap.parse_args()

    step = load_step(Path(a.script).read_text())
    port = Spaceport("custom" if (a.lat, a.elev) != (HOME.lat_deg, HOME.elevation_m) else HOME.id,
                     a.lat, a.elev, a.min_az, a.max_az, a.shear)
    if a.matrix:
        sys.exit(1 if matrix(step, a, port) else 0)

    target_alt, target_inc = TARGETS[a.dest]
    az = a.az
    if az is None:
        az = azimuth_for_inclination(a.lat, target_inc)
        if az is None or not (a.min_az <= az <= a.max_az):
            az = 90.0 if a.min_az <= 90.0 <= a.max_az else (a.min_az + a.max_az) / 2
    if not (a.min_az <= az <= a.max_az):
        sys.exit(f"azimuth {az:.2f} is outside the corridor [{a.min_az}, {a.max_az}]")

    veh = starter_lifter(fairing_mass_t=a.fairing_mass, extra_mass_t=a.extra_mass, payload_t=a.payload)
    print(f"{port.id}: azimuth {az:.2f} deg, lat {a.lat}, elev {a.elev} m, shear {a.shear} m/s, dest {a.dest}; "
          f"S1 dry {veh.stages[0].dry_mass_t():.2f} t, S2 dry {veh.stages[1].dry_mass_t():.2f} t, "
          f"fairing {a.fairing_mass:.3f} t, bus {a.extra_mass:.3f} t, payload {a.payload} t")

    seeds = [None] if a.nominal else list(range(1, a.seeds + 1))
    p, n, fails, mp, wq, wg, results = run_case(step, port, veh, az, target_alt, seeds, a.shear, bool(a.trace))
    for s, res in results:
        if a.nominal or res.outcome != "success":
            print(f"seed {s}: {res.outcome}: {res.diagnostic} | maxQ {res.peak_q_pa/1000:.1f} kPa, "
                  f"peak {res.peak_g:.1f} g, S2 left {res.prop_remaining_t:.2f} t")
            for ev in res.events:
                print("   ", ev)
        if a.trace and res.trace:
            with open(a.trace, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(res.trace[0]))
                w.writeheader()
                w.writerows(res.trace)

    inc = results[0][1].inclination_deg
    v_orb = math.sqrt(3.986004418e14 / (6_371_000.0 + target_alt))
    dv = plane_change_dv(v_orb, inc, target_inc)
    print(f"\n{p}/{n} reached orbit. Lowest S2 propellant left: {mp:.2f} t, worst Max-Q {wq/1000:.1f} kPa, "
          f"worst load {wg:.2f} g. Achieved inclination {inc:.2f} deg, plane change to {a.dest} "
          f"({target_inc} deg): {dv:.0f} m/s")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
