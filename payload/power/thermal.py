"""Mass, power and thermal budget of the beamed-energy satellite options (catalog numbers, physics.md section 5).
Same bus model as payload/budget.py: Q_rad = cap * louver * (T^4 - Ts^4) / 9.19e9, MLI leak (0.011 + 0.00075 m)(T - Tenv)."""
import json
cat = json.load(open('/home/lea/hack_microsoft/spacerace-docs/catalog.json'))
M = {m['kind']: m for m in cat['modules']}
MFG = 0.93
def rej(cap, mass, T, Ts, Tenv):
    louver = min(1.0, max(0.045, (T - 268) / 18))
    return cap * louver * (T**4 - Ts**4) / 9.190e9 + (0.011 + 0.00075 * mass) * (T - Tenv)
def eq(cap, mass, heat, Ts, Tenv=210.0):
    lo, hi = 150.0, 600.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if rej(cap, mass, mid, Ts, Tenv) > heat: hi = mid
        else: lo = mid
    return mid
def option(name, mods, sun=0.66, frame='frame_orbital'):
    parts = [frame] + mods
    mass = sum(M[k]['mass_t'] for k in parts)
    gen = sum(M[k]['power_gen_kw'] for k in parts)
    draw = sum(M[k]['power_draw_kw'] for k in parts)
    heat = sum(M[k]['heat_gen_kw'] for k in parts) + 0.0
    cap = sum(M[k]['heat_reject_kw'] for k in parts)
    store = sum(M[k]['storage_kwh'] for k in parts)
    cost = sum(M[k]['import_cost'] for k in parts) * MFG
    nT = mods.count('solar_power_transmitter')
    Ts_sun = 245.0
    Ts_avg = sun * 245 + (1 - sun) * 195
    # heat while sunlit (full beam) is the design case; in eclipse the transmitters make no power and little heat
    return dict(name=name, mass_t=round(mass, 2), margin_t=round(13.5 - mass, 2), slots=f'{len(mods)}/8', gen_kw=gen, draw_kw=round(draw, 1),
                heat_kw=heat, reject_cap_kw=cap, storage_kwh=store, cost_usd=round(cost),
                T_eq_sunlit_k=round(eq(cap, mass, heat, Ts_sun), 1), T_eq_hot_sink_k=round(eq(cap, mass, heat, 265.0), 1),
                T_eq_orbit_avg_k=round(eq(cap, mass, heat * sun + 3 * (1 - sun), Ts_avg), 1),
                eclipse_housekeeping_kwh_per_orbit=round(draw * 0.52, 1), nT=nT)
T = 'solar_power_transmitter'
OPTS = [
    option('1T 0R', [T]),
    option('1T 1R', [T, 'radiator']),
    option('2T 0R', [T, T]),
    option('2T 1R (recommended)', [T, T, 'radiator']),
    option('2T 2R', [T, T, 'radiator', 'radiator']),
    option('3T 1R (over mass)', [T, T, T, 'radiator']),
    option('mixed 1T 1C 2R', [T, 'compute_cluster', 'radiator', 'radiator']),
    option('mixed 1T 1C 1R', [T, 'compute_cluster', 'radiator']),
    option('mixed 2T 1C 2R (over mass)', [T, T, 'compute_cluster', 'radiator', 'radiator']),
]
if __name__ == '__main__':
    json.dump(OPTS, open('/home/lea/hack_microsoft/payload/power/budget.json', 'w'), indent=1)
    for o in OPTS: print(o)
