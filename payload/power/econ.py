"""Orbit ranking, mixed-vs-separate comparison and break-even for the beamed-energy satellite. Run: python3 -I econ.py
Reads catalog.json, live /v1/market/macro, /v1/health and /v1/catalog node risk (all public, free). Writes econ.json."""
import json, math, urllib.request, sys
sys.path.insert(0, '/home/lea/hack_microsoft/payload/power')
from thermal import OPTS, M, MFG
cat = json.load(open('/home/lea/hack_microsoft/spacerace-docs/catalog.json'))
lifter = json.load(open('/home/lea/hack_microsoft/spacerace-docs/starter_lifter.json'))
def get(p):
    return json.loads(urllib.request.urlopen('https://space-race.durableintel.com' + p, timeout=15).read())
try:
    tick = get('/v1/health')['tick']; live = get('/v1/market/macro'); sec = live['sectors']; nodes = {n['id']: n for n in get('/v1/catalog')['nodes']}
    src = 'live'
except Exception as e:
    tick = cat['tick']; sec = cat['macro_economy']['sectors']; nodes = {n['id']: n for n in cat['nodes']}; src = 'catalog snapshot'
LEFT = 10080 - tick
EN, CO = sec['beamed_energy'], sec['orbital_compute']
QCAP_E, WORLD_E = EN['demand_capacity'], EN['tick_world_supply']
QCAP_C, WORLD_C = CO['demand_capacity'], CO['tick_world_supply']
def pe(q): return 480.0 / (1 + 0.65 * q / QCAP_E)
def pc(q): return 620.0 / (1 + 0.65 * q / QCAP_C)
E_T = 420.0 * 8.64 / 1000            # MWh per tick per transmitter at factor 1.0
PASS = 236 / 360                      # dish visibility, applies to compute only (physics.md section 5)
# costs (same basis as astro/breakeven.py)
base, mult = cat['economy']['market']['base_prices'], cat['economy']['market']['earth_price_multipliers']
ask = 1 + cat['economy']['market']['bid_ask_spread'] / 2
FUEL = sum(t * base[c] * mult[c] for c, t in {'lox': 415, 'lch4': 91, 'lh2': 16}.items()) * ask * 0.94
ROCKET = lifter['import_cost'] * MFG
s1 = lifter['stages'][0]['dry_mass_t'] / sum(s['dry_mass_t'] for s in lifter['stages'])
ROCKET_RE = ROCKET * (1 - 0.62 * s1)
opt = {o['name']: o for o in OPTS}
SAT = opt['2T 1R (recommended)']['cost_usd']
# ---- orbit table
ORB = [  # node, coupling, sunlit, note
    ('leo_return', 0.62, 0.66), ('leo_freeflyer', 0.62, 0.66), ('sso_polar', 0.88, 0.93), ('meo_ring', 0.88, 0.86), ('geo_ring', 1.00, 0.98)]
orbit_rows = []
for n, cpl, sun in ORB:
    f = cpl * sun
    q = 2 * E_T * f
    nd = nodes[n]
    orbit_rows.append(dict(node=n, coupling=cpl, sunlit=sun, factor=round(f, 3), mwh_per_tick_2T=round(q, 2),
                           rev_per_tick_2T=round(q * pe(WORLD_E + q)), debris_t=round(nd['orbital_debris_t'], 1), collision_risk_pct=round(nd['collision_risk_pct'], 1)))
# ---- break-even by energy saturation (2T 1R at leo_return)
F_LEO = 0.62 * 0.66
Q_LEO = 2 * E_T * F_LEO
lost_new, lost_re, cash_out = ROCKET + FUEL, ROCKET_RE + FUEL, SAT + ROCKET + FUEL
def be_rows(q_ours, factor_rev=1.0):
    rows = []
    for label, s in [('today', WORLD_E / QCAP_E), ('0.25x cap', 0.25), ('half cap', 0.5), ('at cap', 1.0), ('2x cap', 2.0), ('4x cap', 4.0), ('10x cap', 10.0)]:
        qw = s * QCAP_E
        rev = q_ours * factor_rev * pe(qw + q_ours * factor_rev)
        rows.append(dict(label=label, sat=round(s, 3), world_mwh=round(qw, 1), price=round(pe(qw + q_ours * factor_rev)), ours_mwh=round(q_ours * factor_rev, 2), rev=round(rev),
                         be_new=round(lost_new / rev), be_reuse=round(lost_re / rev), payback=round(cash_out / rev),
                         nev_gain=round(rev * LEFT - lost_new + 0.10 * SAT)))
    return rows
BE = be_rows(Q_LEO)
SENS = {'base (coupling x sunlit only)': be_rows(Q_LEO)[0], 'beam efficiency 0.82 also applies': be_rows(Q_LEO, 0.82)[0],
        'dish pass gating 0.656 also applies': be_rows(Q_LEO, PASS)[0], 'both (0.82 x 0.656)': be_rows(Q_LEO, 0.82 * PASS)[0]}
# ---- mixed vs separate, per launch, per tick
def compute_rev(world_c): return 4.5 * PASS * pc(world_c + 4.5)
mixed_surplus_kwh = (420 * 0.66 * 8.64) - (199 * 8.64 * (1 + 0.08 * 0.34))    # generation minus bus load incl. battery loss, LEO
MIXED_Q = max(0.0, mixed_surplus_kwh) * 0.62 / 1000                           # MWh beamed after coupling
grid = []
for sc_lbl, sc in [('compute today', WORLD_C / QCAP_C), ('compute 1.0x cap', 1.0), ('compute 2x cap', 2.0), ('compute 4x cap', 4.0)]:
    for se_lbl, se in [('energy today', WORLD_E / QCAP_E), ('energy 1.0x cap', 1.0), ('energy 4x cap', 4.0)]:
        wc, we = sc * QCAP_C, se * QCAP_E
        d1 = Q_LEO * pe(we + Q_LEO)                       # 2T 1R, energy only
        d2 = compute_rev(wc)                              # Mission 1 compute sat
        d3 = compute_rev(wc) + MIXED_Q * pe(we + MIXED_Q) # 1T 1C 2R
        grid.append(dict(compute=sc_lbl, energy=se_lbl, energy_only=round(d1), compute_only=round(d2), mixed=round(d3),
                         two_sats_two_launches_per_launch=round((d1 + d2) / 2), best=max([('energy_only', d1), ('compute_only', d2), ('mixed', d3)], key=lambda x: x[1])[0]))
# crossover: compute price where mixed == energy only (today's energy)
d1_now = Q_LEO * pe(WORLD_E + Q_LEO); mixed_beam_now = MIXED_Q * pe(WORLD_E + MIXED_Q)
c_cross = d1_now - mixed_beam_now                          # compute revenue/tick at crossover
p_cross = c_cross / (4.5 * PASS)
s_cross = (620.0 / p_cross - 1) / 0.65 if p_cross > 0 else float('inf')
out = dict(src=src, tick=tick, left=LEFT, qcap_e=QCAP_E, world_e=WORLD_E, qcap_c=QCAP_C, world_c=WORLD_C, price_e=EN['clearing_price_usd'], price_c=CO['clearing_price_usd'],
           costs=dict(sat=SAT, rocket=round(ROCKET), rocket_reuse=round(ROCKET_RE), fuel=round(FUEL), cash_out=round(cash_out), lost_new=round(lost_new), lost_reuse=round(lost_re)),
           E_T=E_T, Q_LEO=round(Q_LEO, 3), mixed_q=round(MIXED_Q, 3), orbits=orbit_rows, be=BE, sens=SENS, grid=grid,
           crossover=dict(compute_rev=round(c_cross), compute_price=round(p_cross), compute_sat_ratio=round(s_cross, 2)))
json.dump(out, open('/home/lea/hack_microsoft/payload/power/econ.json', 'w'), indent=1)
if __name__ == '__main__':
    print(json.dumps({k: out[k] for k in ('src', 'tick', 'left', 'qcap_e', 'world_e', 'qcap_c', 'world_c', 'costs', 'Q_LEO', 'mixed_q', 'crossover')}, indent=1))
    for r in orbit_rows: print(r)
    for r in BE: print(r)
    for k, v in SENS.items(): print(k, v)
    for g in grid: print(g)
