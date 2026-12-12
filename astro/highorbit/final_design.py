"""Recommended vehicle (K2: Stage 1 hydrolox 600 t, Stage 2 hydrolox 200 t, Stage 3 kick hydrolox 50 t) and its action JSON.
Run: python3 -I final_design.py"""
import json, math, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from sizing import *
from design_search import build, KICK, SAT_T, SAT_COST, fairing_for

def spec(name, s1t, p1, p2, p3, nsat, target, twr1=1.6):
    payload = nsat * SAT_T
    stack, tot, fair = build(s1t, p1, p2, p3, payload, twr1=twr1)
    r = evaluate(stack, payload, fair=fair)
    m0 = r["m_orbit"]; mf = m0 - r["leftover"]
    kick = r["isp"] * G0 * math.log(m0 / mf)
    stages = []
    names = ["Stage1", "Stage2", "Stage3"]
    for i, s in enumerate(stack):
        n = max(1, math.ceil(s.F / 900.0)) if i == 0 else max(1, math.ceil(s.F / 800.0))
        stages.append(dict(name=names[i], propellant=s.ptype, propellant_mass_t=float(s.prop), engine_count=n, thrust_per_engine_kn=round(s.F / n, 1),
                           nozzle_expansion_ratio=float(s.eps), reusable=False, dry_mass_t=0.0))
    lox = sum(s.prop * (0.857 if s.ptype == "hydrolox" else 0.78) for s in stack)
    lh2 = sum(s.prop * 0.143 for s in stack if s.ptype == "hydrolox")
    lch4 = sum(s.prop * 0.22 for s in stack if s.ptype == "methalox")
    act = dict(kind="design_parametric_vehicle", name=name, frame="frame_launcher", stages=stages,
               fairing=dict(diameter_m=fair[0], length_m=fair[1], max_q_pa=54000.0), cargo_capacity_t=round(payload + 0.5, 1))
    return dict(action=act, payload_t=payload, liftoff_t=round(tot, 1), twr=round(stack[0].F / (tot * G0), 2), ascent_leftover_t=round(r["leftover"], 1),
                kick_dv_ms=round(kick), need_ms=round(KICK[target]), vehicle_usd=round(vehicle_cost(stack)), prop_usd=round(prop_cost(stack)[0]),
                buy=dict(lox=round(lox, 1), lh2=round(lh2, 1), lch4=round(lch4, 1)), dry=[round(s.dry, 2) for s in stack], isp=[round(s.isp, 1) for s in stack])

if __name__ == "__main__":
    out = {
        "K2_geo": spec("heavy_kick_g2", "hydrolox30", 600, 200, 60, 2, "geo_ring"),
        "K1_geo": spec("heavy_kick_g1", "hydrolox30", 350, 160, 40, 1, "geo_ring"),
        "K2_meo": spec("heavy_kick_m2", "hydrolox30", 650, 220, 80, 2, "meo_ring"),
    }
    json.dump(out, open(os.path.join(HERE, "vehicle_specs.json"), "w"), indent=1)
    for k, v in out.items():
        print(k, {x: v[x] for x in v if x != "action"})
        print("   stages", [(s["propellant_mass_t"], s["engine_count"], s["thrust_per_engine_kn"], s["nozzle_expansion_ratio"]) for s in v["action"]["stages"]])
