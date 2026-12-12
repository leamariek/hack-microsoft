"""Power, thermal and mass budget for the compute satellite options (catalog numbers, physics.md section 5)."""
import json, math
cat = json.load(open('/home/lea/hack_microsoft/spacerace-docs/catalog.json'))
M = {m['kind']: m for m in cat['modules']}
SUN = 0.66
CARGO_T = 13.5

def budget(name, frame, mods):
    parts = [frame] + mods
    mass = sum(M[k]['mass_t'] for k in parts)
    slots = len(mods)
    gen = sum(M[k]['power_gen_kw'] for k in parts)
    draw = sum(M[k]['power_draw_kw'] for k in parts)
    heat = sum(M[k]['heat_gen_kw'] for k in parts)
    cap = sum(M[k]['heat_reject_kw'] for k in parts)
    store = sum(M[k]['storage_kwh'] for k in parts)
    cost = sum(M[k]['import_cost'] for k in parts) * 0.93
    nclu = mods.count('compute_cluster')
    # sunlit duty: draw can only be served by gen*SUN average; eclipse served by storage
    duty = min(1.0, (gen * SUN) / draw) if draw else 0
    # radiative equilibrium: Q = cap*louver*(T^4 - Ts^4)/9.19e9 + mli leak
    def rej(T, Ts, Tenv=210.0):
        louver = min(1.0, max(0.045, (T - 268) / 18))
        return cap * louver * (T**4 - Ts**4) / 9.190e9 + (0.011 + 0.00075 * mass) * (T - Tenv)
    def eq(Ts, h):
        lo, hi = 200.0, 500.0
        for _ in range(60):
            mid = (lo + hi) / 2
            if rej(mid, Ts) > h: hi = mid
            else: lo = mid
        return mid
    h_full = heat * duty if nclu else heat
    Ts = SUN * 245 + (1 - SUN) * 195
    row = dict(name=name, mass_t=round(mass, 2), margin_t=round(CARGO_T - mass, 2), slots=f"{slots}/8",
               gen_kw=gen, gen_avg_kw=round(gen * SUN, 1), draw_kw=draw, duty_power=round(duty, 2),
               eclipse_kwh_per_orbit=round(draw * 0.5, 1), storage_kwh=store,
               heat_kw=heat, reject_cap_kw=cap, T_eq_sunlit_k=round(eq(245, heat), 1),
               T_eq_orbit_avg_k=round(eq(Ts, heat), 1), pflops=round(4.5 * nclu * duty, 2), cost_usd=round(cost))
    return row

opts = [
    budget('baseline 1C 3S 2R 1B', 'frame_orbital', ['compute_cluster'] + ['solar_array'] * 3 + ['radiator'] * 2 + ['battery_bank']),
    budget('1C 3S 3R 1B', 'frame_orbital', ['compute_cluster'] + ['solar_array'] * 3 + ['radiator'] * 3 + ['battery_bank']),
    budget('1C 4S 2R 1B', 'frame_orbital', ['compute_cluster'] + ['solar_array'] * 4 + ['radiator'] * 2 + ['battery_bank']),
    budget('2C 4S 2R 0B', 'frame_orbital', ['compute_cluster'] * 2 + ['solar_array'] * 4 + ['radiator'] * 2),
    budget('2C 5S 3R 0B (over mass)', 'frame_orbital', ['compute_cluster'] * 2 + ['solar_array'] * 5 + ['radiator'] * 3),
]
if __name__ == '__main__':
    json.dump(opts, open('/home/lea/hack_microsoft/payload/budget.json', 'w'), indent=1)
    for o in opts: print(o)
