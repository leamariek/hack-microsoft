"""Offline checks for design/. Run: PYTHONPATH=. .venv/bin/python -m tests.test_design"""
import math

from client import actions as A
from design import physics_ext as px
from design import study as S
from design.actions_plan import all_actions

FAILS = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    if not ok:
        FAILS.append(name)


def main():
    # Isp and dry floor against the live starter blueprint
    check("S2 Isp eps 78 = 463.8 s", abs(S.isp_vac("hydrolox", 78) - 463.8) < 0.1, f"{S.isp_vac('hydrolox', 78):.2f}")
    check("S1 Isp eps 16 = 356.6 s", abs(S.isp_vac("methalox", 16) - 356.6) < 0.1)
    check("eps 120 Isp = 1.04 x base", abs(S.isp_vac("hydrolox", 120) - 455 * 1.04) < 1e-9)
    check("S2 dry floor = live 9.989 t", abs(S.dry_floor("hydrolox", 110, 2, 580, 78, False) - px.STARTER_S2_DRY_T) < 1e-6)
    check("S1 dry floor (reusable) = live 31.627 t",
          abs(S.dry_floor("methalox", 410, 9, 890, 16, True) - px.STARTER_S1_DRY_T) < 1e-6)
    check("starter build = 199,089 x 0.93", abs(S.STARTER_BUILD_USD - 185_152.77) < 0.01)

    # Mass budget: liftoff 580.64 t with 13.2 t payload (flt-38020 telemetry)
    liftoff = px.STARTER_TOTAL_DRY_T + 520.0 + 13.2
    check("liftoff mass 580.64 t", abs(liftoff - 580.643) < 0.01, f"{liftoff:.3f}")
    # Remaining 9.38 t + used 476.69 t + S1 left 33.9 t = 520 t (flt-38020)
    check("propellant ledger closes to 520 t", abs(9.3845 + 476.6884 + 33.9 - 520.0) < 0.1)

    # Delta-v expended on flt-38020 was 9,477 m/s: rebuild from burned propellant (vacuum Isp)
    m0 = liftoff
    m_sep = m0 - (410 - 33.9)
    dv1 = S.dv(S.isp_vac("methalox", 16), m0, m_sep)
    m2_0 = m_sep - px.STARTER_S1_DRY_T - 33.9
    m2_f = m2_0 - (110 - 9.3845) - px.STARTER_FAIRING_T
    dv2 = S.dv(S.isp_vac("hydrolox", 78), m2_0 - px.STARTER_FAIRING_T, m2_f)
    check("rebuilt ascent dv within 2% of 9,477 m/s", abs(dv1 + dv2 - 9477) / 9477 < 0.02, f"{dv1 + dv2:.0f} m/s")

    # A1: starter after SECO
    a1 = S.starter_post_orbit(13.2, 9.4)
    check("A1 starter 13.2 t / 9.4 t left -> 1,341 m/s", abs(a1 - 1341) < 5, f"{a1:.0f}")
    a1e = S.starter_post_orbit(0.0, 14.8)
    check("A1 starter empty best case < MEO need", a1e < S.DV_LEO_MEO_KMS * 1000, f"{a1e:.0f} < {S.DV_LEO_MEO_KMS*1000:.0f}")
    mp = S.max_payload(S.DV_LEO_MEO_KMS * 1000, S.isp_vac("hydrolox", 78), px.STARTER_S2_DRY_T + px.STARTER_BUS_T, 14.8)
    check("A1 max MEO payload is negative", mp < 0, f"{mp:.1f} t")

    # Plane geometry explains why MEO costs 5.2 km/s and not the 3.4 km/s coplanar Hohmann
    ang = S.plane_angle_deg(51.64, 112, 55.0, 45)
    check("leo_return / meo_ring plane angle ~52.6 deg", abs(ang - 52.6) < 0.2, f"{ang:.2f}")
    from astro.transfer import transfer_cost
    r = transfer_cost("leo_return", "meo_ring", 1795, 2.8)
    check("astro Lambert leo_return->meo_ring tick 1795 tof 2.8 h ~5.21 km/s", abs(r["dv_total"] - 5.206) < 0.01,
          f"{r['dv_total']:.3f}")

    # A2: recommended M3 delivers 7.8 t with margin; best 2-stage cannot
    v = S.rec_vehicle(7.8)
    e = S.evaluate(v)
    check("M3 7.8 t reaches orbit and keeps >= 5,433 m/s", e["ok"] and e["meets"], f"{e.get('post_dv', 0):.0f} m/s, {e.get('left_t', 0):.1f} t")
    e2 = S.evaluate(S.two_stage_vehicle(7.8))
    check("best 2-stage in caps falls short for MEO", e2["ok"] and not e2["meets"], f"{e2.get('post_dv', 0):.0f} m/s")
    e3 = S.evaluate(S.rec_vehicle(13.2))
    check("M3 cannot take 13.2 t to MEO (stated limit)", not e3.get("meets", False), f"{e3.get('post_dv', 0):.0f} m/s")
    caps = all(s["propellant_mass_t"] <= (650 if i == 0 else 320) and
               s["engine_count"] * s["thrust_per_engine_kn"] <= (26000 if i == 0 else 12000) and
               8 <= s["nozzle_expansion_ratio"] <= 120 for i, s in enumerate(S.stagespecs()))
    check("M3 StageSpecs inside documented caps", caps)

    # A3: tug round trip does not fit its own tanks
    t = S.tug_numbers(11.6)
    check("tug dry 9.25 t, capacity 86 t", abs(t["dry"] - 9.25) < 1e-9 and t["cap"] == 86.0)
    check("tug round trip with 11.6 t sat exceeds capacity", not t["fits"], f"{t['prop_total']:.1f} t")

    # Every proposed action validates
    n = 0
    try:
        for acts in all_actions().values():
            for a in acts:
                A.validate(a)
                n += 1
        check("all proposed action JSON validates", True, f"{n} actions")
    except A.SchemaError as exc:
        check("all proposed action JSON validates", False, str(exc))

    print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    raise SystemExit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
