"""Search custom launch vehicles (design_parametric_vehicle) for the cheapest way to put N beam satellites on geo_ring / meo_ring.
Run: python3 -I design_search.py   (prints the tables used in REPORT.md and writes design_results.json)
Search space: Stage 1 (methalox eps 16 as flown, or hydrolox eps 30 as the heavy job proposes), Stage 2 hydrolox, optional Stage 3 hydrolox eps 120.
The kick (eject + capture) must come from the stage that is active at orbit, nothing may be left unused above it."""
import json, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sizing import *

SAT_T, SAT_COST = 7.8, 103230.0      # beam_sat_1t kit: frame_orbital + 1 solar_power_transmitter + 1 radiator
KICK = {"geo_ring": 4.90 * 1000 * 1.03, "meo_ring": 5.20 * 1000 * 1.03}   # dv of the windows we wait for (geo <= 4.90, meo <= 5.20 km/s) x 3 percent finite-burn margin
MAX_PAYLOAD = 40.0                    # frame_launcher max_payload_mass_t (catalog)
S1TYPES = {"methalox16": ("methalox", 16.0), "hydrolox30": ("hydrolox", 30.0)}


def fairing_for(payload):
    return (4.8, 12.5) if payload <= 14.0 else ((6.0, 16.0) if payload <= 32.0 else (7.5, 20.0))


def build(s1t, p1, p2, p3, payload, twr1=1.45, twr2=0.85, twr3=0.45):
    pt1, e1 = S1TYPES[s1t]
    fair = fairing_for(payload)
    s1, s2, s3 = Stage(p1, pt1, e1, 1000.0), Stage(p2, "hydrolox", 120.0, 200.0), (Stage(p3, "hydrolox", 120.0, 50.0) if p3 > 0 else None)
    for _ in range(6):
        stack = [s for s in (s1, s2, s3) if s]
        tot = X_HW + payload + fairing_mass(*fair) + sum(s.dry + s.prop for s in stack)
        F1 = min(26000.0, twr1 * tot * G0)
        m2 = X_HW + payload + sum(s.dry + s.prop for s in stack[1:])
        F2 = min(12000.0, twr2 * m2 * G0)
        s1 = Stage(p1, pt1, e1, F1)
        s2 = Stage(p2, "hydrolox", 120.0 if p3 == 0 else 78.0, F2)
        if p3 > 0:
            m3 = X_HW + payload + s3.dry + s3.prop
            s3 = Stage(p3, "hydrolox", 120.0, min(12000.0, twr3 * m3 * G0))
    stack = [s for s in (s1, s2, s3) if s]
    return stack, tot, fair


def search(target, n_sats, allow_s3=True, s1types=("methalox16", "hydrolox30")):
    payload = n_sats * SAT_T
    if payload > MAX_PAYLOAD:
        return None
    best = None
    kd = KICK[target]
    for s1t in s1types:
        for p1 in range(300, 651, 50):
            for p2 in range(40, 321, 20):
                for p3 in ([0] + list(range(10, 321, 10)) if allow_s3 else [0]):
                    stack, tot, fair = build(s1t, p1, p2, p3, payload)
                    if stack[0].F > 26000.0 + 1e-6 or tot > 1500:
                        continue
                    r = evaluate(stack, payload, fair=fair)
                    if r is None or not r["ok_asc"] or r["stage_idx"] != len(stack) - 1:
                        continue
                    m0 = r["m_orbit"]; mf = m0 - r["leftover"]
                    kick = r["isp"] * G0 * math.log(m0 / mf)
                    if kick < kd:
                        continue
                    vc = vehicle_cost(stack)
                    pc, tonnes = prop_cost(stack)
                    total = vc + pc + n_sats * SAT_COST
                    if best is None or total < best["total"]:
                        best = dict(target=target, n_sats=n_sats, payload_t=payload, s1=s1t, p1=p1, p2=p2, p3=p3, fairing=fair,
                                    stages=[dict(prop=s.prop, ptype=s.ptype, eps=s.eps, thrust_kn=round(s.F, 1), dry_t=round(s.dry, 3), n=s.n) for s in stack],
                                    liftoff_t=round(tot, 1), kick_dv_ms=round(kick), vehicle_usd=round(vc), propellant_usd=round(pc),
                                    sats_usd=round(n_sats * SAT_COST), total=round(total), per_sat=round(total / n_sats),
                                    leftover_t=round(r["leftover"], 2), twr_liftoff=round(stack[0].F / (tot * G0), 2), tonnes=tonnes)
    return best


if __name__ == "__main__":
    out = []
    for tgt in ("geo_ring", "meo_ring"):
        for n in (1, 2, 3, 4, 5):
            for s3 in (True, False):
                b = search(tgt, n, allow_s3=s3)
                if b:
                    b["stages_count"] = len(b["stages"])
                out.append(dict(target=tgt, n_sats=n, s3_allowed=s3, design=b))
                if b:
                    print(tgt, n, "S3 allowed" if s3 else "2-stage only", b["s1"], "S1/S2/S3", b["p1"], b["p2"], b["p3"], "liftoff", b["liftoff_t"], "TWR", b["twr_liftoff"],
                          "kick", b["kick_dv_ms"], "vehicle", b["vehicle_usd"], "prop", b["propellant_usd"], "total", b["total"], "per sat", b["per_sat"], "F1", b["stages"][0]["thrust_kn"])
                else:
                    print(tgt, n, "S3 allowed" if s3 else "2-stage only", "no design in grid")
    json.dump(out, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "design_results.json"), "w"), indent=1)
