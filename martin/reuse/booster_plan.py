"""Booster recovery plan, end to end, from the local twin. Nothing is sent.

    PYTHONPATH=. .venv/bin/python -m reuse.booster_plan            # tables + plan
    PYTHONPATH=. .venv/bin/python -m reuse.booster_plan --bodies   # only the two stand request bodies (JSON lines)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from reuse import policy as P
from sim.physics import fly_ascent, fly_booster_landing, load_step, spaceport_america, starter_lifter

ROOT = Path(__file__).resolve().parents[1]
AZ = 47.72
SHEAR = 6.0
PAYLOADS = (0.0, 7.8, 9.2, 13.2)
STAND_FEE = 2_000.0


def _src(rel):
    return (ROOT / rel).read_text()


def _v2(reserve: float | None = None):
    s = _src("flight_sw/ascent_v2.py")
    if reserve is not None:
        s = s.replace("S1_RESERVE_T = 35.0", f"S1_RESERVE_T = {float(reserve)}")
    return load_step(s)


def fly_pair(payload, reserve=None, seed=None, shear=SHEAR):
    port = spaceport_america()
    veh = starter_lifter(payload_t=payload)
    a = fly_ascent(_v2(reserve), veh, port, AZ, seed=seed, live_wind_shear_ms=shear)
    b = None
    if a.outcome == "success" and a.s1_sep_state:
        b = fly_booster_landing(load_step(_src("flight_sw/booster_landing_v1.py")), veh, port, AZ,
                                fuel_t=a.s1_fuel_at_sep_t, state=a.s1_sep_state, seed=seed)
    return a, b


def payload_table():
    port = spaceport_america()
    v1 = load_step(_src("flight_sw/ascent_v1.py"))
    rows = []
    for p in PAYLOADS:
        a1 = fly_ascent(v1, starter_lifter(payload_t=p), port, AZ, live_wind_shear_ms=SHEAR)
        a2, b = fly_pair(p)
        rows.append({"payload_t": p, "v1_s2_left_t": round(a1.prop_remaining_t, 2),
                     "v2_s2_left_t": round(a2.prop_remaining_t, 2),
                     "margin_cost_t": round(a1.prop_remaining_t - a2.prop_remaining_t, 2),
                     "s1_fuel_at_sep_t": round(a2.s1_fuel_at_sep_t or 0, 2),
                     "landing": b.outcome if b else "n/a",
                     "downrange_km": round(b.downrange_m / 1000) if b else None,
                     "touchdown_ms": round(b.td_speed_ms, 2) if b else None,
                     "s1_fuel_left_t": round(b.fuel_left_t, 2) if b else None})
    return rows


def payload_cap(script="v2", floor_t=0.5):
    """Largest payload (0.1 t steps) the script carries with >= floor_t left in stage 2."""
    port = spaceport_america()
    step = _v2() if script == "v2" else load_step(_src("flight_sw/ascent_v1.py"))
    best = 0.0
    p = 10.0
    while p < 30.0:
        a = fly_ascent(step, starter_lifter(payload_t=p), port, AZ, live_wind_shear_ms=SHEAR)
        if a.outcome != "success" or a.prop_remaining_t < floor_t:
            break
        best = p
        p = round(p + 0.1, 1)
    return best


def seeded_pass(payload, seeds=range(1, 41), shear=SHEAR, reserve=None):
    ok_a = ok_b = 0
    for s in seeds:
        a, b = fly_pair(payload, reserve=reserve, seed=s, shear=shear)
        ok_a += a.outcome == "success"
        ok_b += bool(b and b.landed)
    return ok_a, ok_b, len(list(seeds))


def min_reserve(payload=13.2, seeds=range(1, 21)):
    out = {}
    for r in (22.0, 24.0, 26.0, 28.0, 30.0, 35.0):
        out[r] = seeded_pass(payload, seeds=seeds, reserve=r)[1]
    return out


def _lint(path):
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "lint_vm.py"), str(ROOT / path), "step"],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(r.stdout)


def stand_bodies():
    """Exactly tools/payload.py hitl semantics (script = ascent_v2, booster_script = booster_landing_v1)."""
    _lint("flight_sw/ascent_v2.py")
    _lint("flight_sw/booster_landing_v1.py")
    base = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent",
            "spaceport_id": "earth_spaceport_america", "launch_azimuth_deg": AZ, "payload_mass_t": 7.8,
            "script": _src("flight_sw/ascent_v2.py"),
            "booster_script": _src("flight_sw/booster_landing_v1.py")}
    seeded = dict(base, dispersion_seed=7)
    return base, seeded


def keep_alive_stand_bodies():
    """$750 each: POST /v1/company/test-stand/autonomy. The stand takes no blueprint, so it tests the
    step_site program's logic in the scenario, NOT a spent launcher's own radiator capacity."""
    code = _src("site_sw/powersat_v2.py")
    return [{"code": code, "scenario": sc, "ticks": 72, "seed": 42} for sc in ("cryo_boiloff", "high_heat")]


OUTCOME_FIELDS = {
    "outcome": "ascent result: success means orbit inserted with SECO commanded",
    "diagnostic": "one line: orbit, Max-Q, peak g; read for the booster part too",
    "propellant_remaining_t": "upper stage left at SECO (twin says 7.34 t at 7.8 t payload; pass >= 4 t)",
    "booster_recovered": "true = Stage 1 landed inside the envelope (the thing we pay to learn)",
    "booster_touchdown_ms": "touchdown speed, limit 3.5 m/s (twin 1.8 to 2.0)",
    "booster_pad_error_m": "RTLS only (<= 1,500 m); we target ASDS so downrange matters instead",
    "events": "look for 'Stage 1 separation' with ~35 t fuel and any booster RUD / crash line",
    "booster_telemetry": "Stage 1 trace: check peak Q <= 72 kPa, load <= 14.5 g, downrange 20 to 680 km",
}

DECISION_RULE = [
    "Run 1 (nominal) and run 2 (seed 7), $4,000 total.",
    "Both: ascent success AND booster_recovered true -> adopt ascent_v2 + booster_landing_v1 on every Starter flight.",
    "Ascent success, booster not recovered -> keep ascent_v1 for real flights; read booster_telemetry: "
    "Q > 72 kPa = raise the entry burn (ENTRY_* in booster_landing_v1), downrange outside 20..680 km = "
    "retune the boostback, touchdown > 3.5 m/s = start the landing burn earlier. Retest with the "
    "standalone phase=booster_landing stand (same $2,000) before another ascent run.",
    "Ascent fails with v2 but v1 never failed -> the 35 t reserve is too much on the server: drop "
    "S1_RESERVE_T to 26 t (twin still lands 20/20 at 13.2 t) and rerun once.",
    "Stop after $8,000 of stand runs without a landing; the saving does not justify more.",
]

STREAM_WATCH = [
    "flight_playback (phase ascent): booster_recovered, booster_touchdown_ms, booster_pad_error_m, "
    "events, booster_telemetry. Persist it: not stored in telemetry.",
    "action_receipt after the flight: any 'recovered' / 'RecoveredBoosterCore' line and its node.",
    "event packets in category launch/logistics naming the booster or 'ASDS'.",
    "next build_assembly receipt: price must be below $185,153 (expect about $95k central, $85k to $109k).",
    "the next scrap receipt of the upper stage: does the yield drop when Stage 1 came home? (UNKNOWN)",
]


def savings():
    st = P.recovery_saving(P.STARTER)
    m3 = P.recovery_saving(P.M3)
    pl = P.p_land()
    pl_lo = P.p_land(2.0)
    pl_hi = P.p_land(1.0)
    return st, m3, pl, pl_lo, pl_hi


def history_saving():
    """What recovery would have saved on the 5 rockets we built (lifter 1..5): 4 follow-on builds
    could have used a recovered core (the first build had none to use)."""
    st, *_ = savings()
    pl = P.p_land()
    n = 4
    return {"builds_that_could_use_a_core": n, "central": n * pl["mean"] * st["central"],
            "low": n * pl["p05"] * st["low"], "high": n * pl["p95"] * st["high"]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--bodies", action="store_true")
    ap.add_argument("--keep-bodies", action="store_true", help="the two $750 autonomy stand bodies")
    a = ap.parse_args(argv)
    if a.keep_bodies:
        for b in keep_alive_stand_bodies():
            print(json.dumps(b))
        return
    base, seeded = stand_bodies()
    if a.bodies:
        print(json.dumps(base))
        print(json.dumps(seeded))
        return
    print("== Payload vs Stage 1 reserve (twin sim/physics.py, az 47.72, shear 6 m/s) ==")
    for r in payload_table():
        print(r)
    print(f"payload cap with >= 0.5 t left in S2: ascent_v1 {payload_cap('v1')} t, ascent_v2 {payload_cap('v2')} t")
    for p in (7.8, 13.2):
        print(f"seeded 1..40 at {p} t, shear 6: ascent/landing pass", seeded_pass(p))
        print(f"seeded 1..40 at {p} t, shear 30: ascent/landing pass", seeded_pass(p, shear=30.0))
    print("landings out of 20 seeds at 13.2 t by S1 reserve:", min_reserve())
    st, m3, pl, pl_lo, pl_hi = savings()
    print("== Savings ==")
    print(f"p_land (NOT our data) mean {pl['mean']:.3f} [90% {pl['p05']:.3f}..{pl['p95']:.3f}]; "
          f"attempt ratio 2.0 -> {pl_lo['mean']:.3f}, 1.0 -> {pl_hi['mean']:.3f}")
    for name, s in (("Starter", st), ("M3", m3)):
        sh = s["share"]
        print(f"{name}: stage-1 share central {sh['central']:.3f} (dry {sh['dry_mass']:.3f}, engines "
              f"{sh['engine_count']:.3f}, thrust {sh['thrust']:.3f}); saving if landed ${s['central']:,.0f} "
              f"[{s['low']:,.0f}..{s['high']:,.0f}]; expected per flight ${pl['mean'] * s['central']:,.0f}")
    print("M3: not recoverable as designed (reusable=false; booster_landing_v1 RUDs from M3 staging)")
    exp = pl["mean"] * st["central"]
    print(f"payback of $4,000 stand test: {4000 / exp:.2f} Starter flights (central)")
    print("history (4 follow-on builds):", {k: round(v) for k, v in history_saving().items()})
    print("== Stand body (nominal), first 200 chars ==")
    print(json.dumps(base)[:200], "...")
    print("== Decision rule ==")
    for r in DECISION_RULE:
        print(" -", r)
    print("== Watch in the stream after a real flight ==")
    for r in STREAM_WATCH:
        print(" -", r)


if __name__ == "__main__":
    main()
