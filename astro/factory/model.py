"""Orbital shipyard model. Run: python3 -I model.py > model_out.txt
Reads spacerace-docs/catalog.json (modules, recipes, prices) and, if reachable, the live public endpoints (health, macro).
Every assumption is a named constant. No action is sent."""
import json, math, sys, urllib.request
sys.path.insert(0, '/home/lea/hack_microsoft/payload/power')
from thermal import option, M, MFG          # same bus model as the power job

ROOT = '/home/lea/hack_microsoft/'
cat = json.load(open(ROOT + 'spacerace-docs/catalog.json'))
def get(p):
    return json.loads(urllib.request.urlopen('https://space-race.durableintel.com' + p, timeout=15).read())
try:
    TICK = get('/v1/health')['tick']; SEC = get('/v1/market/macro')['sectors']; SRC = 'live'
except Exception:
    TICK = cat['tick']; SEC = cat['macro_economy']['sectors']; SRC = 'catalog snapshot'
LEFT = 10080 - TICK
QCAP_E = SEC['beamed_energy']['demand_capacity']; Q_OTHER_NOW = SEC['beamed_energy']['tick_world_supply']

# ---------------- constants ----------------
LIFTER = 185153.0                    # build_assembly lifter, receipts ticks 1004 and 1280
FUEL = 106500.0                      # receipts: 65.5k lox + 31.0k lch4 + 10.0k lh2 at tick 1055 (price already 6 percent above rest)
LAUNCH = LIFTER + FUEL               # about 291.7k per Starter Lifter launch, no booster recovery (landing still fails)
CARGO_T = 13.5
ASK = 1.07; K_AMM = 0.0052           # physics.md section 6: ask 1.07x, impact exp(k Q); k for parts/metals class, applied to all BOM goods (conservative)
PRICE = {'structural_parts': 3320.0, 'avionics': 31373.0, 'refined_rare': 58500.0, 'zero_g_semiconductors': 137700.0,
         'silicon': 1674.0, 'rare_earths': 4620.0, 'metals': 1221.0, 'xenon': 7975.0}   # spaceport_america mid, catalog tick 1226
E_T = 420.0 * 8.64 / 1000.0          # MWh per tick per transmitter at coupling x sunlit = 1
F_LEO = 0.62 * 0.66
F_GEO = 1.00 * 0.98
MWH_T = E_T * F_LEO                  # 1.485 MWh per tick per transmitter at leo_return
DELIVERY_TICKS = 8                   # receipts: launch to deploy_kit at leo_return took 7 ticks
BUILD_TICKS = 10                     # ASSUMPTION: local build_assembly duration, unknown (sensitivity run)

FIELD = {'parts': 'fab_parts_t', 'avionics': 'fab_avionics_t', 'rare': 'fab_rare_t', 'semis': 'fab_semiconductors_t', 'pgms': 'fab_pgms_t', 'thorium': 'fab_thorium_t'}
def bom(frame, mods):
    parts = [frame] + mods
    return {k: round(sum(M[p][f] for p in parts), 3) for k, f in FIELD.items()}
def mass(frame, mods): return sum(M[p]['mass_t'] for p in [frame] + mods)
def cashcost(frame, mods): return sum(M[p]['import_cost'] for p in [frame] + mods) * MFG
def buy(com, t):
    return PRICE[com] * ASK * math.exp(K_AMM * t / 2.0) * t

def pe(q, tick=None):
    qcap = QCAP_E if tick is None else 115.0 + (161.0 - 115.0) * tick / 10080.0
    return 480.0 / (1 + 0.65 * q / qcap)

T = 'solar_power_transmitter'
out = []
def P(*a): print(*a)

P(f'# Shipyard model, tick {TICK} ({LEFT} ticks left), data {SRC}')
P(f'launch cost {LAUNCH:,.0f}; MWh per tick per transmitter at leo_return {MWH_T:.3f}; energy Qcap {QCAP_E:.1f}; other supply now {Q_OTHER_NOW:.1f} MWh')
P()
P('## 1. Bill of materials per module (tonnes, catalog fab_* fields)')
P('| Module | parts | avionics | refined_rare | zero_g_semis | mass t | import USD |')
P('|---|---|---|---|---|---|---|')
for k in ['frame_orbital', 'frame_shipyard', 'shipyard_core', 'fabricator', 'processor', T, 'radiator', 'solar_array', 'compute_cluster', 'ion_thruster', 'ntp_thruster', 'nuclear_core']:
    m = M[k]; P(f"| {k} | {m['fab_parts_t']} | {m['fab_avionics_t']} | {m['fab_rare_t']} | {m['fab_semiconductors_t']} | {m['mass_t']} | {m['import_cost']:,.0f} |")
P()
P('Check against the server refusal at tick 1055: beam_sat_mk1 (frame_orbital + 2 T + 1 radiator) BOM:', bom('frame_orbital', [T, T, 'radiator']), '(server: 0.80 t refined_rare, 0.90 t zero_g_semiconductors)')
P()

# ---------------- yard options ----------------
P('## 2. Smallest shipyard (deployed `shipyard_core` on a frame, built on Earth for cash, flown as a kit)')
yards = {
    'yard_mk1 (core + 2 solar + 1 radiator)': ('frame_orbital', ['shipyard_core', 'solar_array', 'solar_array', 'radiator']),
    'yard_mk1b (core + 1 solar + 1 radiator)': ('frame_orbital', ['shipyard_core', 'solar_array', 'radiator']),
    'yard_mk2 (core + fabricator + 2 solar + 1 radiator)': ('frame_orbital', ['shipyard_core', 'fabricator', 'solar_array', 'solar_array', 'radiator']),
}
P('| Yard | mass t | cargo margin t | cash USD | draw kW | heat kW | reject kW | avg solar kW (x0.66) | T sunlit K |')
P('|---|---|---|---|---|---|---|---|---|')
for n, (f, mods) in yards.items():
    o = option(n, mods, frame=f)
    avg = o['gen_kw'] * 0.66
    P(f"| {n} | {o['mass_t']} | {o['margin_t']} | {o['cost_usd']:,} | {o['draw_kw']} | {o['heat_kw']} | {o['reject_cap_kw']} | {avg:.0f} | {o['T_eq_sunlit_k']} |")
YARD_MODS = yards['yard_mk1 (core + 2 solar + 1 radiator)']
YARD_COST = cashcost(*YARD_MODS); YARD_MASS = mass(*YARD_MODS)
P(f'\nyard_mk1: {YARD_MASS:.2f} t, {YARD_COST:,.0f} USD, leaves {CARGO_T - YARD_MASS:.2f} t of the 13.5 t launch for BOM cargo. Recipe draw at 1.35x on the 24 kW core stays well inside the 158 kW average.')
P()

# ---------------- satellite designs ----------------
P('## 3. Satellite designs buildable only at a yard (LEO, frame_orbital, 8 slots, max payload 32 t)')
designs = {
    '2T+1R (beam_sat_mk1)': [T, T, 'radiator'],
    '4T+2R': [T] * 4 + ['radiator'] * 2,
    '6T+2R': [T] * 6 + ['radiator'] * 2,
}
P('| Design | nT | mass t | parts | avionics | rare | semis | BOM total t | cash value USD | T sunlit K | MWh/tick LEO | MWh/tick GEO |')
P('|---|---|---|---|---|---|---|---|---|---|---|---|')
D = {}
for n, mods in designs.items():
    b = bom('frame_orbital', mods); nT = mods.count(T); o = option(n, mods)
    tot = sum(b.values()); D[n] = (b, nT, mods)
    P(f"| {n} | {nT} | {o['mass_t']} | {b['parts']} | {b['avionics']} | {b['rare']} | {b['semis']} | {tot:.2f} | {cashcost('frame_orbital', mods):,.0f} | {o['T_eq_sunlit_k']} | {nT*MWH_T:.2f} | {nT*E_T*F_GEO:.2f} |")
P()

# ---------------- cost per transmitter ----------------
def route_cost_per_sat(b, scrap_parts_per_launch, make_semis, n_sats=8, own_yard=True, fee_per_t=0.0, mass_t=0.0):
    """Cash per satellite for n_sats built in a row, BOM bought on Earth and flown as cargo (13.5 t per launch).
    scrap_parts_per_launch: structural_parts recovered by scrapping the spent Stage 2 left by each launch (tonnes, 0 = none)."""
    parts = b['parts'] * n_sats; av = b['avionics'] * n_sats; rare = b['rare'] * n_sats; semis = b['semis'] * n_sats
    si = 0.0
    if make_semis:
        rare += semis * 0.35 / 0.55; si = semis * 0.90 / 0.55; semis = 0.0
    ship = lambda parts_t: parts_t + av + rare + semis + si
    # iterate: launches reduce parts need through scrap
    L = 1
    for _ in range(50):
        need_parts = max(0.0, parts - scrap_parts_per_launch * L)
        L2 = max(1, math.ceil(ship(need_parts) / CARGO_T - 1e-9))
        if L2 == L: break
        L = L2
    need_parts = max(0.0, parts - scrap_parts_per_launch * L)
    mat = buy('structural_parts', need_parts) + buy('avionics', av) + buy('refined_rare', rare) + (buy('zero_g_semiconductors', semis) if semis else 0) + (buy('silicon', si) if si else 0)
    ship_t = ship(need_parts)
    fee = fee_per_t * mass_t * n_sats
    total = mat + L * LAUNCH + fee
    return total / n_sats, L, ship_t, mat / n_sats

P('## 4. Cash per satellite and per transmitter (8 satellites in a row; BOM purchased at the pad and flown as cargo)')
P('Baseline: Earth route, 1 transmitter per Starter Lifter (7.8 t kit, 103,230 USD per receipt tick 1068) plus one launch.')
base_T = 103230.0 + LAUNCH
P(f'Earth route: {base_T:,.0f} USD per transmitter, one launch per transmitter.')
P()
P('| Route | Design | scrap parts t per launch | semis | cash per sat | per transmitter | launches per 8 sats | vs Earth route |')
P('|---|---|---|---|---|---|---|---|')
rows = []
for dn, (b, nT, mods) in D.items():
    ms = mass('frame_orbital', mods)
    for label, own, fee, scrap, mk in [('Bluehats berth', False, 5500.0, 0.0, False), ('own yard, parts bought', True, 0.0, 0.0, True), ('own yard, scrap 5 t', True, 0.0, 5.0, True), ('own yard, scrap 10 t', True, 0.0, 10.0, True), ('own yard, semis bought, scrap 5 t', True, 0.0, 5.0, False)]:
        c, L, st, mat = route_cost_per_sat(b, scrap, mk, 8, own, fee, ms)
        rows.append((dn, label, c / nT))
        P(f"| {label} | {dn} | {scrap:g} | {'made' if mk else 'bought'} | {c:,.0f} | {c/nT:,.0f} | {L} | {c/nT/base_T:.2f}x |")
P()

# ---------------- revenue and programme break-even ----------------
P('## 5. Revenue per transmitter at leo_return (price falls as world supply grows: P = 480 / (1 + 0.65 Q / Qcap))')
P('| Other companies MWh/tick | our T | MWh/tick ours | price | revenue per tick | per transmitter | marginal per transmitter |')
P('|---|---|---|---|---|---|---|')
for qo in (Q_OTHER_NOW, 40.0, 80.0):
    for n in (4, 16, 32):
        q = n * MWH_T; p = pe(qo + q); r = q * p
        mq = (n + 1) * MWH_T; mr = mq * pe(qo + mq) - r
        P(f"| {qo:.0f} | {n} | {q:.1f} | {p:.0f} | {r:,.0f} | {r/n:,.0f} | {mr:,.0f} |")
P()

def programme(t0, route, n_T_total, qo=40.0, derate=1.0, build=BUILD_TICKS, cadence=12):
    """Cash-basis cumulative net at tick 10080 for a fixed number of transmitters flown from start tick t0.
    route 'earth': 1 T per launch; 'yard': yard launch first, then 4T sats at the own-yard per-T cost; launches every `cadence` ticks."""
    n_sat = math.ceil(n_T_total / (1 if route == 'earth' else 4))
    if route == 'earth':
        cost_total = n_T_total * base_T; first_online = t0 + DELIVERY_TICKS
        online = [t0 + i * cadence + DELIVERY_TICKS for i in range(n_T_total)]
        tpl = [1] * n_T_total
    else:
        b, nT, mods = D['4T+2R']
        c, L, st, mat = route_cost_per_sat(b, 5.0, True, n_sat, True, 0.0, mass('frame_orbital', mods))
        cost_total = YARD_COST + LAUNCH + c * n_sat
        launches = 1 + L
        # yard lands at t0+8; BOM launches follow every `cadence`; sats complete per BOM launch share
        online = []
        for i in range(n_sat):
            lj = 1 + math.ceil((i + 1) * L / n_sat)       # BOM launch index that completes this sat
            online.append(t0 + lj * cadence + DELIVERY_TICKS + build)
        tpl = [4] * n_sat
    # revenue integral with price depending on T online (approximate: evaluate at the end of each interval)
    ev = sorted(zip(online, tpl)); net = -cost_total; t = ev[0][0]; nT = 0; i = 0
    cum = 0.0; pay = None
    times = [e[0] for e in ev] + [10080]
    for j, (ta, k) in enumerate(ev):
        nT += k; tb = min(times[j + 1], 10080)
        if tb <= ta: continue
        q = nT * MWH_T * derate; rate = q * pe(qo + q, ta)
        if pay is None and cum + rate * (tb - ta) >= cost_total:
            pay = ta + (cost_total - cum) / rate
        cum += rate * (tb - ta)
    return cum - cost_total, pay, cost_total, online[-1]

P('## 6. Programme break-even, fixed fleet of 16 transmitters, other supply 40 MWh/tick, build 10 ticks, one launch per 12 ticks')
P('| Start tick | Earth route: cost / payback tick / net at 10,080 | Yard route (4T sats): cost / payback tick / net at 10,080 |')
P('|---|---|---|')
for t0 in (1300, 2000, 3000, 5000, 7000, 8000, 8500, 9000):
    e = programme(t0, 'earth', 16); y = programme(t0, 'yard', 16)
    f = lambda r: f"{r[2]/1e6:.2f}M / {('%d' % r[1]) if r[1] else 'none'} / {r[0]/1e6:+.2f}M"
    P(f'| {t0} | {f(e)} | {f(y)} |')
P()
def latest(route, n, derate, qo=40.0, margin=1.0, build=BUILD_TICKS):
    lo, hi = 1000, 10080
    for _ in range(40):
        mid = (lo + hi) / 2
        net, pay, c, last = programme(mid, route, n, qo, derate, build)
        ok = pay is not None and pay <= 10080 - (10080 - pay) * 0 and (pay - mid) * margin + mid <= 10080
        if ok: lo = mid
        else: hi = mid
    return lo
P('## 7. Latest start tick (cash back by tick 10,080; margin 2x means payback duration doubled)')
P('| Revenue case | derate | Earth route latest | Yard route latest | Yard route latest, 2x margin |')
P('|---|---|---|---|---|')
for name, d in (('base formula', 1.0), ('beam efficiency 0.82', 0.82), ('0.82 and dish gate 0.656', 0.82 * 0.656)):
    P(f"| {name} | {d:.2f} | {latest('earth',16,d):,.0f} | {latest('yard',16,d):,.0f} | {latest('yard',16,d,margin=2.0):,.0f} |")
P()
P('Sensitivity of the yard route latest start (base revenue) to build time: ' + ', '.join(f'{b} ticks: {latest("yard",16,1.0,build=b):,.0f}' for b in (5, 10, 30, 60)))
P()

# ---------------- fixed-spend crossover ----------------
P('## 8. Crossover: total spend at which the yard route out-produces the Earth route')
b, nT, mods = D['4T+2R']
for scrap, mk in ((0.0, True), (5.0, True), (10.0, True)):
    c, L, st, mat = route_cost_per_sat(b, scrap, mk, 8, True, 0.0, mass('frame_orbital', mods))
    perT = c / nT; fixed = YARD_COST + LAUNCH
    cross = fixed / (1 / perT * 0 + 1) / (1 - perT / base_T)
    P(f'scrap {scrap:g} t per launch: own-yard {perT:,.0f} per transmitter, yard fixed {fixed:,.0f}; yard route cheaper per transmitter from a total spend of {cross:,.0f} USD ({cross/base_T:.1f} Earth-route transmitters)')
P()

# ---------------- fuel escalation ----------------
P('## 9. Launch cadence: fuel price impact (chemical k = 0.00026 per tonne, reversion 0.55 percent per tick; checked against receipts 936 and 1055)')
r = 0.0055; a_lox, a_ch4, a_h2 = 0.00026 * 415, 0.00026 * 91, 0.00026 * 16
base_fuel = {'lox': 415 * 141 * 0.94 * ASK, 'lch4': 91 * 315 * ASK, 'lh2': 16 * 580 * ASK}
P('| Launch every N ticks (same spaceport) | steady fuel price multiplier before buying | fuel cost per launch | launch cost total |')
P('|---|---|---|---|')
for N in (5, 10, 20, 40, 80, 160, 400):
    d = (1 - r) ** N; tot = 0.0
    for a, key in ((a_lox, 'lox'), (a_ch4, 'lch4'), (a_h2, 'lh2')):
        x = a * d / (1 - d); avg = math.exp(x) * (math.exp(a) - 1) / a
        tot += base_fuel[key] * avg
    P(f'| {N} | {math.exp(a_lox*d/(1-d)):.2f} | {tot:,.0f} | {LIFTER + tot:,.0f} |')
P()

# ---------------- zero-g export ----------------
P('## 10. Zero-g semiconductor export (needs physical return to Earth; feedstock shipped from Earth)')
semis_per_t_rare = 0.35 / 0.55; semis_si = 0.90 / 0.55
feed = buy('refined_rare', semis_per_t_rare) + buy('silicon', semis_si)
ship_t = semis_per_t_rare + semis_si
P(f'Feedstock per tonne of zero_g_semiconductors: {semis_per_t_rare:.3f} t refined_rare + {semis_si:.3f} t silicon = {feed:,.0f} USD, {ship_t:.2f} t to launch ({ship_t*LAUNCH/CARGO_T:,.0f} USD) -> {feed + ship_t*LAUNCH/CARGO_T:,.0f} USD per tonne')
for q in (6.0, 20.0, 40.0):
    qcap = 62 + (223 - 62) * TICK / 10080
    net = 137700.0 * 0.82 / (1 + 0.65 * q / qcap) * math.exp(-0.0052 * q)
    P(f'Sell {q:g} t: net price {net:,.0f} per tonne (0.82 return discount assumed, Qcap {qcap:.0f}) -> margin {net - feed - ship_t*LAUNCH/CARGO_T:,.0f} per tonne before the return capsule and its launch')
P()

# ---------------- fleet size table ----------------
P('## 11. Break-even by fleet size at start tick 1,400 (other supply 40 MWh/tick, build 10 ticks, 4T sats, scrap 5 t per launch)')
P('| Transmitters | Earth route cost | Earth payback tick (ticks after start) | Yard route cost | Yard payback tick (ticks after start) | Yard net at 10,080 | Earth net at 10,080 |')
P('|---|---|---|---|---|---|---|')
for n in (4, 8, 16, 32):
    e = programme(1400, 'earth', n); y = programme(1400, 'yard', n)
    P(f"| {n} | {e[2]/1e6:.2f}M | {e[1]:,.0f} ({e[1]-1400:,.0f}) | {y[2]/1e6:.2f}M | {y[1]:,.0f} ({y[1]-1400:,.0f}) | {y[0]/1e6:+.1f}M | {e[0]/1e6:+.1f}M |")
P()

# ---------------- GEO upside ----------------
P('## 12. Upside (unproven): self-propelled GEO satellite, 4T+2R plus 2 ion thrusters and xenon')
mods = [T] * 4 + ['radiator'] * 2 + ['ion_thruster'] * 2
b = bom('frame_orbital', mods); ms = mass('frame_orbital', mods)
xe = (ms + 0) * (1 - math.exp(-4820.0 / (2800.0 * 9.80665)))
extra_b = {k: b[k] - D['4T+2R'][0][k] for k in b}
c_extra = buy('structural_parts', extra_b['parts']) + buy('avionics', extra_b['avionics']) + buy('refined_rare', extra_b['rare'] + extra_b['semis'] * 0.35 / 0.55) + buy('silicon', extra_b['semis'] * 0.9 / 0.55) + buy('xenon', xe)
ship_extra = extra_b['parts'] + extra_b['avionics'] + extra_b['rare'] + extra_b['semis'] * 0.35 / 0.55 + extra_b['semis'] * 0.9 / 0.55 + xe
c_extra += ship_extra / CARGO_T * LAUNCH
q_leo = 4 * MWH_T; q_geo = 4 * E_T * F_GEO
for qo in (40.0,):
    gain = q_geo * pe(qo + q_geo) - q_leo * pe(qo + q_leo)
    P(f'dry {ms:.1f} t, xenon {xe:.2f} t for 4.82 km/s at 2,800 s, extra BOM+xenon+launch {c_extra:,.0f} USD; revenue LEO {q_leo*pe(qo+q_leo):,.0f} vs GEO {q_geo*pe(qo+q_geo):,.0f} per tick (+{gain:,.0f}); payback of the upgrade {c_extra/gain:,.0f} ticks')
P('Assumes the module thrust of 0.5 kN per ion thruster (catalog) and that beaming from GEO couples at 1.00 x 0.98 as in physics.md; both unproven. The highorbit job owns the transfer.')
