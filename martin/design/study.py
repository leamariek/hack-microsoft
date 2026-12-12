"""MEO delivery study (no network). Run: PYTHONPATH=. .venv/bin/python -m design.study

Numbers used:
  * Isp from physics.md section 4.2 nozzle formula, dry mass from the section 3 floor.
  * Ascent from design/physics_ext.py (a copy of sim/physics.py) flown with flight_sw/ascent_v1.py.
  * Transfer delta-v from astro (patched-conic Lambert on the catalog J2000 elements).
  * Observed on the live server (data/stream.db): Starter Lifter SECO at ~195 km with 9.4..14.5 t
    left, and arrival at leo_return (400 km) costs no propellant (10.47 t at SECO, 10.44 t next tick).
"""
from __future__ import annotations

import math
from pathlib import Path

from design import physics_ext as px

G0 = 9.80665
ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------- formulas
PROP = {"kerolox": (342.0, 0.042), "methalox": (378.0, 0.048), "hydrolox": (455.0, 0.075)}


def isp_vac(propellant: str, eps: float) -> float:
    base = PROP[propellant][0]
    n = min(1.0, max(0.0, math.log(eps / 8.0) / math.log(15.0)))
    return base * (0.91 + 0.13 * n)


def dry_floor(propellant: str, prop_t: float, engines: int, f_eng_kn: float, eps: float,
              reusable: bool, vacuum_built: bool = False) -> float:
    tank = PROP[propellant][1]
    f = engines * f_eng_kn
    m_eng = max(f / 1150.0, 0.08 * engines)
    m_re = min(4.5, 0.6 + 0.012 * prop_t) if reusable else 0.0
    return max(0.6, prop_t * tank * (0.82 if vacuum_built else 1.0) + m_eng + 0.004 * (eps - 8) + m_re + 0.45)


def dv(isp: float, m0: float, mf: float) -> float:
    """m/s"""
    return isp * G0 * math.log(m0 / mf)


def prop_for(dv_ms: float, isp: float, m_final: float) -> float:
    return m_final * (math.exp(dv_ms / (isp * G0)) - 1.0)


# ---------------------------------------------------------------- live anchors
STARTER_S2_DRY = px.STARTER_S2_DRY_T          # 9.989 t
STARTER_BUS = px.STARTER_BUS_T                # 4.212 t (ASSUMPTION: rides with the upper stage)
STARTER_IMPORT_USD = 199_089.0
PAD_MULT = 0.93
STARTER_BUILD_USD = STARTER_IMPORT_USD * PAD_MULT      # 185,153
# Tick 1598 fills at our pad (receipts): lox $160/t, lch4 $341/t, lh2 $622/t (ask x AMM x 0.94)
PRICE = {"lox": 160.0, "lch4": 341.0, "lh2": 622.0}
LOX_FRAC = {"methalox": 0.78, "hydrolox": 0.857}
FUEL = {"methalox": "lch4", "hydrolox": "lh2"}


def fill_cost(stages) -> float:
    c = 0.0
    for s in stages:
        lf = LOX_FRAC[s.propellant]
        c += s.prop_t * lf * PRICE["lox"] + s.prop_t * (1 - lf) * PRICE[FUEL[s.propellant]]
    return c


# Transfer delta-v from astro (computed in transfer_table(); hard copies for tests/README)
DV_LEO_MEO_KMS = 5.174       # best leo_return->meo_ring, depart tick 1842, tof 3.551 h (300-tick window)
DV_LEO_GEO_KMS = 4.883       # best leo_return->geo_ring, depart tick 1950, tof 4.667 h
MARGIN = 1.05                # 5 % for the server's frame choice and boil-off


def transfer_table(tick=1740, window=300):
    from astro.porkchop import search
    out = {}
    for d in ("meo_ring", "geo_ring"):
        r = search("leo_return", d, tick, window_ticks=window, tick_step=3, n_tof=20, top=3)
        out[d] = r["best"]
    return out


def plane_angle_deg(i1, raan1, i2, raan2):
    def n(i, o):
        i, o = math.radians(i), math.radians(o)
        return (math.sin(i) * math.sin(o), -math.sin(i) * math.cos(o), math.cos(i))
    a, b = n(i1, raan1), n(i2, raan2)
    return math.degrees(math.acos(sum(x * y for x, y in zip(a, b))))


# ---------------------------------------------------------------- A1 starter lifter
def starter_post_orbit(payload_t: float, s2_left_t: float, isp: float | None = None) -> float:
    """delta-v (m/s) left after SECO: S2 dry + bus + payload + leftover; fairing gone."""
    isp = isp or isp_vac("hydrolox", 78.0)
    mf = STARTER_S2_DRY + STARTER_BUS + payload_t
    return dv(isp, mf + s2_left_t, mf)


def max_payload(dv_ms, isp, dry_t, prop_t):
    """Largest payload for which prop_t gives dv_ms (negative = impossible)."""
    r = math.exp(dv_ms / (isp * G0))
    return (dry_t + prop_t) / r - dry_t


# ---------------------------------------------------------------- A2 new vehicle
def make_vehicle(s1_prop, s1_n, s1_f, s1_eps, s2_prop, s2_n, s2_f, s2_eps, payload, reusable=False):
    v = px.Vehicle(stages=[
        px.Stage("S1", "methalox", s1_prop, s1_n, s1_f, s1_eps, reusable=reusable),
        px.Stage("S2", "hydrolox", s2_prop, s2_n, s2_f, s2_eps),
    ], payload_t=payload)
    v.max_q_pa = 52_000.0          # spec default for a new fairing
    return v


def fly(vehicle, seed=None, shear=6.0, az=47.72):
    name = "design/ascent_m3.py" if len(vehicle.stages) == 3 else "flight_sw/ascent_v1.py"
    src = (ROOT / name).read_text()
    step = px.load_step(src)
    return px.fly_ascent(step, vehicle, px.spaceport_america(), az, target_alt_m=400_000.0,
                         seed=seed, live_wind_shear_ms=shear)


def evaluate(vehicle, seeds=(None,), shear=6.0, need_kms=DV_LEO_MEO_KMS * MARGIN):
    s2 = vehicle.stages[-1]
    isp2 = s2.isp_vac()
    worst = None
    for sd in seeds:
        r = fly(vehicle, seed=sd, shear=shear)
        if r.outcome != "success":
            return dict(ok=False, outcome=r.outcome, diag=r.diagnostic)
        left = r.prop_remaining_t
        mf = s2.dry_mass_t() + vehicle.extra_mass_t + vehicle.payload_t
        post = dv(isp2, mf + left, mf)
        if worst is None or post < worst["post_dv"]:
            worst = dict(ok=True, left_t=left, post_dv=post, peak_q=r.peak_q_pa, peak_g=r.peak_g,
                         mf=mf, need=need_kms * 1000.0, prop_need=prop_for(need_kms * 1000.0, isp2, mf))
    worst["meets"] = worst["post_dv"] >= worst["need"]
    return worst


# Recommended design (sized by size_sweep(); see README)
# Best 2-stage inside the caps (A2 two-stage, fails MEO): kept for the comparison table.
TWO_STAGE = dict(s1_prop=650.0, s1_n=20, s1_f=1000.0, s1_eps=16.0,
                 s2_prop=320.0, s2_n=4, s2_f=1000.0, s2_eps=120.0)

# Recommended 3-stage "M3" (sweep in README): S3 keeps ~53 t for the LEO->MEO transfer.
REC = dict(s1_prop=650.0, s1_n=18, s1_f=1000.0, s1_eps=16.0,
           s2_prop=320.0, s2_n=6, s2_f=1000.0, s2_eps=120.0,
           s3_prop=90.0, s3_n=3, s3_f=500.0, s3_eps=120.0)


def two_stage_vehicle(payload):
    return make_vehicle(payload=payload, **TWO_STAGE)


def rec_vehicle(payload):
    r = REC
    v = px.Vehicle(stages=[
        px.Stage("M1", "methalox", r["s1_prop"], r["s1_n"], r["s1_f"], r["s1_eps"]),
        px.Stage("M2", "hydrolox", r["s2_prop"], r["s2_n"], r["s2_f"], r["s2_eps"]),
        px.Stage("M3", "hydrolox", r["s3_prop"], r["s3_n"], r["s3_f"], r["s3_eps"]),
    ], payload_t=payload)
    v.max_q_pa = 52_000.0
    return v


def good_ticks(start, window=64, cap_kms=5.87):
    """Departure ticks from leo_return whose best single-rev Lambert to meo_ring fits cap_kms."""
    from astro.transfer import transfer_cost
    tofs = [1.0 + 0.05 * i for i in range(400)]
    out = []
    for t in range(start, start + window):
        rs = [r for r in (transfer_cost("leo_return", "meo_ring", t, x) for x in tofs) if r]
        b = min(rs, key=lambda r: r["dv_total"])
        if b["dv_total"] <= cap_kms:
            out.append((t, round(b["tof_hours"], 2), round(b["dv_total"], 3)))
    return out


def size_sweep(payload):
    rows = []
    for s1n, s1f in ((18, 1000.0), (20, 1000.0), (22, 1000.0), (24, 1000.0)):
        for s2n, s2f in ((3, 1000.0), (4, 1000.0), (5, 1000.0), (6, 1000.0)):
            v = make_vehicle(650.0, s1n, s1f, 16.0, 320.0, s2n, s2f, 120.0, payload)
            e = evaluate(v)
            rows.append(((s1n, s1f, s2n, s2f), e))
    return rows


def stagespecs():
    out = []
    for i, (nm, pr) in enumerate((("M1-Booster", "methalox"), ("M2-Upper", "hydrolox"), ("M3-Transfer", "hydrolox")), 1):
        out.append({"name": nm, "propellant": pr, "propellant_mass_t": REC[f"s{i}_prop"],
                    "engine_count": REC[f"s{i}_n"], "thrust_per_engine_kn": REC[f"s{i}_f"],
                    "nozzle_expansion_ratio": REC[f"s{i}_eps"], "reusable": False, "dry_mass_t": 0.0})
    return out


# ---------------------------------------------------------------- A3 tug (catalog modules)
CAT = {   # kind: (mass_t, import_cost, isp_s, thrust_kn, prop_cap_t)  from spacerace-docs/catalog.json
    "frame_orbital": (3.0, 34000.0, 0.0, 0.0, 18.0),
    "thruster": (1.4, 21000.0, 450.0, 480.0, 14.0),
    "propellant_tank": (1.0, 7500.0, 0.0, 0.0, 54.0),
    "ion_thruster": (1.9, 58000.0, 2800.0, 0.5, 14.0),
    "solar_array": (0.85, 15000.0, 0.0, 0.0, 0.0),
    "radiator": (1.0, 9000.0, 0.0, 0.0, 0.0),
    "battery_bank": (2.0, 16000.0, 0.0, 0.0, 0.0),
}
TUG = ["frame_orbital", "thruster", "propellant_tank", "solar_array", "radiator", "battery_bank"]


def tug_numbers(sat_t, dv_kms=DV_LEO_MEO_KMS, isp=450.0, round_trip=True):
    dry = sum(CAT[k][0] for k in TUG)
    cap = sum(CAT[k][4] for k in TUG)
    cost = sum(CAT[k][1] for k in TUG)
    d = dv_kms * 1000.0
    back = prop_for(d, isp, dry) if round_trip else 0.0
    out = prop_for(d, isp, dry + back + sat_t)
    return dict(dry=dry, cap=cap, import_cost=cost, prop_out=out, prop_back=back, prop_total=out + back,
                fits=(out + back) <= cap)


def main():
    print("=== Isp and dry floor")
    print(f"starter S1 methalox eps16 Isp {isp_vac('methalox', 16):.1f} s, S2 hydrolox eps78 Isp {isp_vac('hydrolox', 78):.1f} s,"
          f" eps120 {isp_vac('hydrolox', 120):.1f} s")
    print(f"starter S2 floor {dry_floor('hydrolox', 110, 2, 580, 78, False):.3f} t (live {STARTER_S2_DRY:.3f})")
    print(f"plane angle leo_return vs meo_ring {plane_angle_deg(51.64, 112, 55.0, 45):.1f} deg,"
          f" vs geo_ring {plane_angle_deg(51.64, 112, 0.2, 0):.1f} deg")
    print("=== A1 starter lifter after SECO")
    for p, left in ((13.2, 9.4), (0.0, 14.8), (7.8, 11.5)):
        print(f"payload {p:5.1f} t, S2 left {left:4.1f} t -> {starter_post_orbit(p, left):6.0f} m/s"
              f" (MEO needs {DV_LEO_MEO_KMS*1000*MARGIN:.0f})")
    print("=== A2 best two-stage (fails MEO)")
    for p in (7.8, 13.2):
        print(p, evaluate(two_stage_vehicle(p)))
    print("=== A2 recommended 3-stage M3")
    for p in (7.8, 10.15, 13.2):
        v = rec_vehicle(p)
        e = evaluate(v, seeds=(None, 1, 2, 3, 4))
        s1, s2 = v.stages
        print(f"payload {p}: S1 dry {s1.dry_mass_t():.2f} S2 dry {s2.dry_mass_t():.2f} liftoff "
              f"{sum(s.prop_t + s.dry_mass_t() for s in v.stages) + v.extra_mass_t + v.fairing_mass_t + p:.1f} t; {e}")
    print(f"fill cost ${fill_cost(rec_vehicle(0).stages):,.0f}; starter fill ${fill_cost(px.starter_lifter().stages):,.0f}")
    print("=== A3 tug (round trip / one way)")
    for s in (11.6, 12.9, 9.2, 7.8):
        print(s, {k: round(v, 2) if isinstance(v, float) else v for k, v in tug_numbers(s).items()},
              "one-way", round(tug_numbers(s, round_trip=False)["prop_out"], 1))
    print("=== good departure ticks leo_return->meo_ring (<= 5.87 km/s)", good_ticks(1740, 64))


if __name__ == "__main__":
    main()
