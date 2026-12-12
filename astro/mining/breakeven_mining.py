"""Break-even tables for the mining study. Run: python3 breakeven_mining.py > breakeven_out.txt"""
import math
import model as m

# ---- Moon pilot v2: rig with local fabrication, lander = ferry, return vehicles built on site ----
RIG2 = {"frame_static": 1, "extractor": 2, "processor": 2, "fabricator": 1, "solar_array": 3, "radiator": 2, "battery_bank": 1, "cargo_bay": 1}
FERRY = {"frame_orbital": 1, "thruster": 2, "propellant_tank": 1, "heatshield": 1, "cargo_bay": 1, "sensor_suite": 1}
rig_m, rig_c = m.bom(RIG2)
fer_m, fer_c = m.bom(FERRY)
slots = sum(n for k, n in RIG2.items() if k != "frame_static")
r_leo_llo, r_desc = m.ratio(3.95, m.ISP_HYDROLOX), m.ratio(1.9, m.ISP_HYDROLOX)
m_surface = rig_m + fer_m
m_leo = m_surface * r_desc * 1.03 * r_leo_llo * 1.03
n_launch = math.ceil(m_leo / m.LIFT_T)
launch_cost = m.LAUNCH_FIRST + (n_launch - 1) * m.LAUNCH_AVG
capex = rig_c + fer_c + launch_cost
print(f"Moon pilot: rig {rig_m:.1f} t ({slots}/12 slots), ferry {fer_m:.1f} t, surface mass {m_surface:.1f} t, LEO mass {m_leo:.0f} t, "
      f"launches {n_launch}, launch cost ${launch_cost:,.0f}, hardware ${rig_c+fer_c:,.0f}, capex ${capex:,.0f}")

# per processor-tick value (nominal: process_rate = 1.0 t input per tick, no grade penalty)
# Trip: vehicle built locally, cargo 6 t (14 t chute limit minus 7.8 t vehicle), TEI propellant from ice.
VEH_M, CARGO = 7.8, 6.0
PROP_TEI = (VEH_M + CARGO) * (math.exp(2.7 * 1000 / (m.ISP_HYDROLOX * m.G0)) - 1)
ICE = PROP_TEI * 1.8 / 1.8   # electrolysis 1.8 t ice -> 1.8 t (1.6 lox + 0.2 lh2): about 1 t ice per t propellant
SMELT = 18.0                 # regolith t smelted for vehicle parts (about 6.4 t metals)
print(f"per trip: vehicle {VEH_M} t, cargo {CARGO} t, TEI propellant {PROP_TEI:.1f} t, ice {ICE:.1f} t, regolith {SMELT} t")
for com, rin, rout in (("refined_rare", 1.6, 0.48), ("thorium_isotopes", 3.5, 0.35)):
    pt_cargo = CARGO / rout * rin           # processor ticks (1 t input per tick)
    pt = pt_cargo + ICE + SMELT
    rev = CARGO * m.net_price(com, CARGO, 5000)
    print(f"{com}: processor-ticks per trip {pt:.0f} (cargo {pt_cargo:.0f}, fuel {ICE:.0f}, smelt {SMELT:.0f}); revenue/trip ${rev:,.0f}; "
          f"per processor-tick ${rev/pt:,.0f}; trips per tick with 2 processors {2/pt:.3f}")

def sim(start, rate_per_tick, lead=140, first_sale_delay=55, capex=capex, end=m.T_END):
    """Cash run-rate model: capex spent over the launch campaign, income = rate/tick after lead+first sale delay."""
    t0 = start + lead + first_sale_delay
    run = max(0, end - t0)
    income = rate_per_tick * run
    net = income - capex
    pay = t0 + capex / rate_per_tick if rate_per_tick > 0 else None
    return net, pay

# Moon scenarios: fraction of nominal throughput actually delivered (grade, warm-up, duty, thermal)
RATE_NOM = 2 * 6500.0     # USD per tick with 2 processors at nominal (about $6.5k per processor-tick)
SC = [("100% of nominal", 1.0), ("50%", 0.5), ("25%", 0.25), ("10%", 0.10)]
print("\nMoon pilot break-even (cash basis, lead 140 ticks to first production, 55 to first sale)")
print("| Start tick | Ticks left | " + " | ".join(f"{n}: payback tick / net at 10,080" for n, _ in SC) + " |")
for s in (1000, 1500, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 8500, 9000):
    row = []
    for n, f in SC:
        net, pay = sim(s, RATE_NOM * f)
        row.append(f"{pay:,.0f} / {net/1e6:+.1f}M" if pay < m.T_END else f"none / {net/1e6:+.1f}M")
    print(f"| {s} | {m.T_END-s} | " + " | ".join(row) + " |")
print("\nLatest start tick (net cash >= 0 at tick 10,080) and with a 2x safety margin on payback")
for n, f in SC:
    rate = RATE_NOM * f
    latest = m.T_END - 140 - 55 - capex / rate
    safe = m.T_END - 140 - 55 - 2 * capex / rate
    print(f"{n}: latest {latest:,.0f}; with 2x margin {safe:,.0f}; payback after first sale {capex/rate:,.0f} ticks")

# NEA one shot
print("\nNEA one-shot round trip (hydrolox 450 s, direct entry, rig 15.6 t + 9.2 t return vehicle, cargo 6 t on chutes)")
EX = [("Kamo'oalewa", 4.40, 1.52, 1.27, 2494, 770), ("Apophis", 3.30, 2.89, 0.13, 1870, 226), ("Bennu", 5.08, 1.60, 2.12, 1078, 26),
      ("Ryugu", 3.43, 3.28, 2.11, 1438, 34), ("Didymos", 4.81, 0.82, 0.84, 2126, 578)]
for nm, e, a, b, dur, stay in EX:
    r = m.nea(e, a, b, dur, stay, cargo_t=6.0)
    cap = r["hardware"] + m.LAUNCH_FIRST + (r["n_launch"] - 1) * m.LAUNCH_AVG
    for com in ("refined_rare", "thorium_isotopes", "pgms"):
        rev = 6.0 * m.net_price(com, 6.0, 6000)
        print(f"{nm}: dv {e+a+b:.1f} km/s, LEO mass {r['m_leo']:.0f} t, launches {r['n_launch']}, capex ${cap:,.0f}, duration {dur} ticks; {com} revenue ${rev:,.0f}, net ${rev-cap:,.0f}")
