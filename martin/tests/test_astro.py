"""Astro package tests. Run: .venv/bin/python -m tests.test_astro"""
import math
import sys

from astro.catalog import MU_EARTH, load
from astro.kepler import validate
from astro.lambert import lambert, self_test
from astro.launch import plan_launch
from astro.transfer import hohmann, transfer_cost

POS_TOL_KM = 1e-3       # 1 m
VEL_TOL_KMS = 1e-6      # 1 mm/s
# Jupiter's heliocentric elements are not in the catalog; fitted set leaves ~1.4e3 km at 5.2 AU.
KNOWN_UNMATCHED = {"jupiter_orbit", "jupiter_io", "jupiter_europa", "jupiter_ganymede",
                   "jupiter_callisto"}
JUPITER_TOL_KM = 2000.0

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def test_state_vectors():
    cat = load()
    rows = validate(cat)
    print(f"-- state-vector reproduction at sim_hours {cat.sim_hours} ({len(rows)} nodes)")
    print(f"   {'node':<24}{'pos_err_km':>14}{'vel_err_kms':>14}{'nu_err_deg':>12}")
    strict_ok = 0
    for nid, pe, ve, nue in sorted(rows, key=lambda r: -r[1]):
        print(f"   {nid:<24}{pe:>14.6g}{ve:>14.3g}{(nue if nue is not None else float('nan')):>12.3g}")
        if pe <= POS_TOL_KM and ve <= VEL_TOL_KMS:
            strict_ok += 1
    worst = max(rows, key=lambda r: r[1] if r[0] not in KNOWN_UNMATCHED else -1)
    check("state vectors (non-Jupiter) within 1 m / 1 mm/s",
          all(pe <= POS_TOL_KM and ve <= VEL_TOL_KMS for nid, pe, ve, _ in rows
              if nid not in KNOWN_UNMATCHED),
          f"{strict_ok}/{len(rows)} strict; worst non-Jupiter {worst[0]} {worst[1]:.3g} km")
    jw = max(pe for nid, pe, _, _ in rows if nid in KNOWN_UNMATCHED)
    check("Jupiter-system nodes within 2000 km (inferred Jupiter ephemeris)", jw <= JUPITER_TOL_KM,
          f"worst {jw:.1f} km")


def test_lambert():
    err, v1, v2 = self_test()
    check("Lambert Curtis Ex 5.2", err < 1e-3, f"max component err {err:.2e} km/s")
    # retrograde branch must give a different (long-way) solution
    sol = lambert((5000.0, 10000.0, 2100.0), (-14600.0, 2500.0, 7000.0), 3600.0, 398600.0,
                  prograde=False, normal=(0.0, 0.0, 1.0))
    check("Lambert retrograde branch solves", sol is not None and abs(sol[0][0] - v1[0]) > 0.1)


def test_azimuth():
    r = plan_launch("earth_spaceport_america", "leo_return")
    azs = sorted(o["az"] for o in r["exact_solutions"])
    ok = len(azs) == 2 and abs(azs[0] - 47.7) < 0.1 and abs(azs[1] - 132.3) < 0.1
    check("azimuth Spaceport America -> leo_return", ok,
          f"solutions {[round(a, 2) for a in azs]}, chosen {r['launch_azimuth_deg']}, "
          f"v_rot {r['v_rot_ms']:.1f} m/s")


def test_hohmann():
    d1, d2, th = hohmann(6778.0, 42164.0, MU_EARTH)
    check("Hohmann LEO400->GEO analytic ~3.9 km/s", abs(d1 + d2 - 3.85) < 0.1,
          f"{d1:.3f}+{d2:.3f}={d1 + d2:.3f} km/s, tof {th:.2f} h")
    # same thing through the Lambert solver at a 179.9 deg coplanar transfer
    a = math.radians(179.9)
    v1, v2 = lambert((6778.0, 0, 0), (42164.0 * math.cos(a), 0, -42164.0 * math.sin(a)),
                     th * 3600.0, MU_EARTH)
    dv = abs(math.hypot(*v1) - math.sqrt(MU_EARTH / 6778.0)) + \
        abs(math.sqrt(MU_EARTH / 42164.0) - math.hypot(*v2))
    check("Hohmann via Lambert (179.9 deg)", abs(dv - (d1 + d2)) < 0.02, f"{dv:.3f} km/s")


def test_transfer_smoke():
    r = transfer_cost("leo_return", "llo_depot", 912, 126.9)
    ok = r is not None and 3.0 < r["dv_depart"] < 3.5 and 0.6 < r["dv_arrive"] < 1.2
    check("LEO -> LLO transfer plausible (TLI ~3.1-3.3, LOI ~0.8)", ok,
          f"{r and round(r['dv_depart'], 3)} / {r and round(r['dv_arrive'], 3)}")


if __name__ == "__main__":
    test_state_vectors()
    test_lambert()
    test_azimuth()
    test_hohmann()
    test_transfer_smoke()
    n_ok = sum(results)
    print(f"\n{n_ok}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
