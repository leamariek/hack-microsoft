"""Mining break-even model. Run: python3 model.py  (prints tables used in REPORT.md).

All prices from catalog/live macro. Every assumption is a named constant; change and rerun.
"""
import json, math

G0 = 9.80665
ISP_HYDROLOX = 450.0          # thruster module isp_s
ISP_METHALOX = 378.0 * 0.943  # parametric methalox, eps 16
LIFT_T = 13.5                 # Starter Lifter cargo cap to leo_return
FUEL_LAUNCH = 98721 * 1.10    # 415 t LOX + 91 t LCH4 + 16 t LH2 incl. AMM impact (+10%)
ROCKET_NEW, ROCKET_REUSE = 185153.0, 97911.0
LAUNCH_AVG = 0.5 * (ROCKET_NEW + ROCKET_REUSE) + FUEL_LAUNCH     # about 250k
LAUNCH_FIRST = ROCKET_NEW + FUEL_LAUNCH                          # about 294k
MFG = 0.93

PRICE = {"refined_rare": 58500.0, "thorium_isotopes": 92000.0, "pgms": 105000.0}
QCAP0, QCAP1, T_END = 135.0, 432.0, 10080


def qcap(tick):
    return QCAP0 + (QCAP1 - QCAP0) * tick / T_END


def net_price(commodity, tonnes, tick):
    """Uniform curve P0/(1+0.65 Q/Qcap) times AMM impact exp(-0.0052 Q), one sale of Q tonnes."""
    return PRICE[commodity] / (1 + 0.65 * tonnes / qcap(tick)) * math.exp(-0.0052 * tonnes)


def ratio(dv_kms, isp):
    return math.exp(dv_kms * 1000 / (isp * G0))


# ---------------- module bill of materials (catalog) ----------------
CAT = json.load(open("../../spacerace-docs/catalog.json"))
MOD = {m["kind"]: m for m in CAT["modules"]}


def bom(parts):
    mass = sum(MOD[k]["mass_t"] * n for k, n in parts.items())
    cost = sum(MOD[k]["import_cost"] * n for k, n in parts.items()) * MFG
    return mass, cost


RIG = {"frame_static": 1, "extractor": 1, "processor": 1, "solar_array": 2, "radiator": 1, "battery_bank": 1, "cargo_bay": 1}
FERRY = {"frame_orbital": 1, "thruster": 2, "propellant_tank": 1, "heatshield": 1, "cargo_bay": 1}
SCOUT = {"frame_orbital": 1, "sensor_suite": 1, "solar_array": 1, "comms_relay": 1, "thruster": 1}


def moon():
    rig_m, rig_c = bom(RIG)
    fer_m, fer_c = bom(FERRY)
    sco_m, sco_c = bom(SCOUT)
    # LEO -> LLO about 3.95 km/s (TLI 3.13 + LOI 0.82); LLO -> surface 1.9; surface -> LLO 1.9 ; TEI 0.85 ; all hydrolox 450 s
    r_leo_llo, r_desc = ratio(3.95, ISP_HYDROLOX), ratio(1.9, ISP_HYDROLOX)
    # one-time rig delivery: rig + ferry land together, descent fuel from LLO-arrival mass
    m_surface = rig_m + fer_m
    m_llo = m_surface * r_desc * 1.03             # 3% structure/boiloff margin
    m_leo = m_llo * r_leo_llo * 1.03
    n_launch_rig = math.ceil(m_leo / LIFT_T)
    scout_leo = (sco_m + 0.0) * r_leo_llo * 1.03
    n_launch_scout = math.ceil(scout_leo / LIFT_T)
    # per trip: ferry returns to Earth (chute landing, recovered), relaunched as Lifter payload with its LEO->LLO fuel
    cargo_t = 10.0
    ferry_leo = fer_m * ratio(3.95, ISP_HYDROLOX) * 1.03   # cargo-free outbound; descent/ascent/TEI on ISRU fuel
    trip_launches = math.ceil(ferry_leo / LIFT_T)
    trip_launches_f = ferry_leo / LIFT_T
    return dict(rig_m=rig_m, rig_c=rig_c, fer_m=fer_m, fer_c=fer_c, sco_m=sco_m, sco_c=sco_c,
                m_leo=m_leo, n_launch_rig=n_launch_rig, n_launch_scout=n_launch_scout,
                ferry_leo=ferry_leo, trip_launches=trip_launches, trip_launches_f=trip_launches_f, cargo_t=cargo_t)


def nea(dv_eject, dv_arr, dv_back, dur_ticks, stay_ticks, cargo_t=10.0):
    """One-shot chemical round trip LEO -> NEA -> direct Earth entry. Hydrolox 450 s, tank module structure included in FERRY dry."""
    rig_m, rig_c = bom(RIG)
    fer_m, fer_c = bom(FERRY)
    # return leg: capsule+cargo leaves the NEA; the rig stays. Arrival mass includes rig.
    m_ret_end = fer_m + cargo_t
    m_ret_start = m_ret_end * ratio(dv_back, ISP_HYDROLOX)
    m_arr_end = m_ret_start + rig_m                   # at arrival after braking, with rig attached
    m_arr_start = m_arr_end * ratio(dv_arr, ISP_HYDROLOX)
    m_leo = m_arr_start * ratio(dv_eject, ISP_HYDROLOX) * 1.05
    n_launch = math.ceil(m_leo / LIFT_T)
    return dict(rig_m=rig_m, fer_m=fer_m, m_leo=m_leo, n_launch=n_launch, hardware=rig_c + fer_c)


def trips(start, lead, cycle, margin_fn, max_end=T_END - 60):
    t, n, cash = start + lead, 0, 0.0
    flows = []
    while t + cycle <= max_end:
        t += cycle
        m = margin_fn(t)
        flows.append((t, m))
        n += 1
    return flows


if __name__ == "__main__":
    M = moon()
    print("MOON", {k: round(v, 2) if isinstance(v, float) else v for k, v in M.items()})
    capex_scout = M["sco_c"] + M["n_launch_scout"] * LAUNCH_FIRST
    capex_rig = M["rig_c"] + M["fer_c"] + M["n_launch_rig"] * LAUNCH_AVG
    print("capex scout", round(capex_scout), "capex rig+ferry", round(capex_rig))
    for name in ("refined_rare", "thorium_isotopes"):
        for cargo in (10.0, 12.0):
            rev = cargo * net_price(name, cargo, 4000)
            trip_cost = M["trip_launches_f"] * LAUNCH_AVG + 0.02 * M["fer_c"]   # ferry wear reserve 2%
            print(name, cargo, "rev/trip", round(rev), "cost/trip", round(trip_cost), "margin", round(rev - trip_cost))
    for ex in (("kamooalewa", 4.40, 1.52, 1.27, 2494, 770), ("bennu", 5.08, 1.60, 2.12, 1078, 26), ("apophis", 3.30, 2.89, 0.13, 1870, 226)):
        r = nea(*ex[1:])
        print("NEA", ex[0], {k: round(v, 1) if isinstance(v, float) else v for k, v in r.items()}, "launch cost", round(r["n_launch"] * LAUNCH_AVG), "capex", round(r["hardware"] + r["n_launch"] * LAUNCH_AVG))
