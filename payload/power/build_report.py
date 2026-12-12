"""Writes REPORT.md from econ.json, localsim.json, budget.json so every number is traceable. Run after econ.py, localsim.py, thermal.py."""
import json
P = '/home/lea/hack_microsoft/payload/power/'
e = json.load(open(P + 'econ.json')); sim = json.load(open(P + 'localsim.json')); bud = {o['name']: o for o in json.load(open(P + 'budget.json'))}
c = e['costs']
def usd(x): return f'{x:,.0f}'
orb_note = {
 'leo_return': 'Direct, az 47.72, ascent proven to 195 x 217 km at 13.5 t on the stand. Risk falls with evade_conjunction (stand: 0 strikes).',
 'leo_freeflyer': 'Direct only with a plane change (pad latitude 32.99 > 28.5 deg, about 0.6 km/s). Same factor as leo_return, worse debris.',
 'sso_polar': 'Needs az 180 (inc 90) plus 7.6 deg plane change: about 1.53 km/s extra against 1.83 km/s spare at 11.6 t (calibrated estimate). Debris 121 t, risk 100 percent.',
 'meo_ring': 'Not direct: 3.43 km/s from leo_return, needs a kick stage the 13.5 t cap cannot carry on chemistry.',
 'geo_ring': 'Not direct: 4.82 km/s from leo_return.'}
orb = ['| Orbit | Coupling | Sunlit | Factor | MWh per tick (2 transmitters) | Revenue per tick | Debris (t) | Collision risk | Reach from Spaceport America |', '|---|---|---|---|---|---|---|---|---|']
for o in e['orbits']:
    orb.append(f"| `{o['node']}` | {o['coupling']} | {o['sunlit']} | {o['factor']} | {o['mwh_per_tick_2T']} | {usd(o['rev_per_tick_2T'])} | {o['debris_t']} | {o['collision_risk_pct']} percent | {orb_note[o['node']]} |")
be = ['| World beamed supply | MWh per tick | Price (USD/MWh) | Our MWh per tick | Revenue per tick | NEV break-even, new rocket (ticks) | NEV break-even, reused booster (ticks) | Cash payback (ticks) | NEV gain if launched now |', '|---|---|---|---|---|---|---|---|---|']
for r in e['be']:
    be.append(f"| {r['label']} ({r['sat']}x cap) | {r['world_mwh']} | {r['price']} | {r['ours_mwh']} | {usd(r['rev'])} | {r['be_new']} | {r['be_reuse']} | {r['payback']} | {usd(r['nev_gain'])} |")
sens = ['| Assumption on top of the base formula | Our MWh per tick | Revenue per tick | NEV break-even (ticks) | Cash payback (ticks) |', '|---|---|---|---|---|']
for k, r in e['sens'].items():
    sens.append(f"| {k} | {r['ours_mwh']} | {usd(r['rev'])} | {r['be_new']} | {r['payback']} |")
mix = ['| Compute market | Energy market | Energy-only 2T (1 launch) | Compute-only (Mission 1 sat) | Mixed 1T + 1C | Best per launch |', '|---|---|---|---|---|---|']
for g in e['grid']:
    mix.append(f"| {g['compute']} | {g['energy']} | {usd(g['energy_only'])} | {usd(g['compute_only'])} | {usd(g['mixed'])} | {g['best']} |")
simt = ['| Case (72 ticks, local surrogate) | MWh per tick | Max bus (K) | Min duty | Overheat ticks |', '|---|---|---|---|---|']
for s in sim:
    simt.append(f"| {s['case']} | {s['mwh_per_tick']} | {s['max_bus_k']} | {s['min_duty']} | {s['overheat_ticks']} |")
bt = ['| Option | Mass (t) | Margin (t) | Cost (USD) | Heat (kW) | Reject cap (kW) | T sunlit (K) | T hot sink (K) |', '|---|---|---|---|---|---|---|---|']
for n in ['1T 0R', '1T 1R', '2T 0R', '2T 1R (recommended)', '2T 2R', '3T 1R (over mass)', 'mixed 1T 1C 2R', 'mixed 1T 1C 1R', 'mixed 2T 1C 2R (over mass)']:
    o = bud[n]; bt.append(f"| {n} | {o['mass_t']} | {o['margin_t']} | {usd(o['cost_usd'])} | {o['heat_kw']} | {o['reject_cap_kw']} | {o['T_eq_sunlit_k']} | {o['T_eq_hot_sink_k']} |")
today = e['be'][0]
txt = f'''# Power report: beamed-energy satellite, Mission 2

Computed at tick {e['tick']} ({e['left']} ticks left, 2.5 s each), market data {e['src']}. Sources: `econ.py`, `thermal.py`, `localsim.py`, `reach.py` in this folder. No action was sent and no test stand was used (job rule): nothing below is stand-proven.

## Verdict

- Build: `beam_sat_mk1` = `frame_orbital` + 2 `solar_power_transmitter` + 1 `radiator`. 11.6 t (1.9 t under the 13.5 t cap), cost {usd(c['sat'])} USD, 840 kW generation, bus {bud['2T 1R (recommended)']['T_eq_sunlit_k']} K sunlit.
- Orbit: `leo_return`. SSO pays twice as much on paper (factor 0.818 against 0.409) but `sso_polar` carries 121 t of debris and 100 percent collision risk after the two Kessler collisions at ticks 349 and 350, and az 180 uses most of the spare delta-v.
- Revenue today: {e['Q_LEO']} MWh per tick at {today['price']} USD gives {usd(today['rev'])} USD per tick. Cash out {usd(c['cash_out'])} (satellite {usd(c['sat'])}, rocket {usd(c['rocket'])}, fuel {usd(c['fuel'])}). NEV break-even {today['be_new']} ticks, cash payback {today['payback']} ticks, NEV gain {usd(today['nev_gain'])} if launched now.
- Mixed against separate: separate wins today. Energy-only 2T earns {usd(e['grid'][0]['energy_only'])} per tick against {usd(e['grid'][0]['mixed'])} for 1T + 1 compute cluster on one frame. Mixed wins only after world beamed supply passes about 42 MWh per tick (about 12 more satellites like ours), at today's compute saturation.
- Compute warning for Mission 1: the compute market is oversupplied now (world {e['world_c']:.0f} PFLOP-tick against cap {e['qcap_c']:.1f}, clearing price {e['price_c']:.0f} against 586 at tick 462). `astro/BREAKEVEN.md` still uses 591. A Mission 1 cluster now earns about {usd(e['grid'][0]['compute_only'])} per tick, below the 2T energy satellite.

## What makes a `solar_power_transmitter` earn

| Item | What the docs say | Used here |
|---|---|---|
| Module | 420 kWe generation, 12 kW draw, 68 kW heat, 36 kW own rejection, 60 kWh storage, 3.8 t, 68,000 USD (catalog) | 2 per satellite |
| Output | `physics.md` section 5: continuous beaming in MWh per tick, scaled by orbital coupling times geometric eclipse flux | MWh per tick = 420 kW x 8.64 h x coupling x sunlit = {e['E_T']:.3f} x factor, per transmitter |
| Coupling | `geo_ring` 1.00, `meo_ring` and `sso_polar` 0.88, LEO 0.62 | `leo_return` 0.62 |
| Eclipse | Sunlit duty averaged per tick: about 0.66 LEO, 0.86 MEO, 0.88 to 0.98 SSO, 0.96 to 0.995 GEO | 0.66 LEO |
| Price | `P = 480 / (1 + 0.65 x Q_world / Q_cap)`, Q_cap {e['qcap_e']:.1f} MWh per tick now (115 growing to about 161) | live: world {e['world_e']:.1f}, price {today['price']} after our supply |
| Target | `set_policy` has `power_beam_target_node` and `power_beam_target_company`; the telemetry counter is `beamed_power_revenue_usd` | `earth` (Earth demand curve). Other targets need a buyer: `subscribe_power_grid` needs a `power_beamer` with a public tariff and a subscriber at the node, `power_sla` contracts need a counterparty, and `crater_night_power_sla` closed bidding at tick 340 and sits at the Moon |
| Policy | `duty_cycle` 0 to 1.5, `enabled`, `priority` | duty 1.0: overdrive heat exponent 2.0 and wear exponent 2.6 cost more than the gain |
| Dish | A pass gate exists only for compute (`pass_bandwidth_kbps / 1200`) and for command uplink (store-and-forward). Nothing in the docs gates beaming | no gate in the base case, tested as a sensitivity |

Sensitivity of the base case (today's market):

{chr(10).join(sens)}

Worst case still repays in {e['sens']['both (0.82 x 0.656)']['be_new']} ticks.

## Reachable orbit from Spaceport America (az corridor 40 to 180 deg)

Direct ascent: `cos(inc) = cos(32.99) sin(az)`, so inc runs from 33 deg (az 90) through 51.66 (az 47.7) to 90 (az 180). Only LEO and SSO accept an Earth surface launch (`actions.md`). Spare delta-v comes from a rocket-equation fit to the ascent stand run (payload 13.5 t, 9.13 t left in Stage 2, delta-v 9,471 m/s): 1,493 m/s at 13.5 t, 1,834 m/s at 11.6 t.

{chr(10).join(orb)}

Ranking for 2 transmitters, then verdict: `leo_return` is the only orbit that is both reachable and survivable. MEO with ion drive would only match it (1 transmitter at factor 0.757 gives 2.75 MWh against 2.97 MWh for 2 in LEO) for an extra 58,000 USD module and unproven transfer physics.

## Mass, power, thermal

{chr(10).join(bt)}

- One transmitter alone overheats without a radiator (369 K sunlit); 2T needs the radiator (374 K without, 303.5 K with).
- A third transmitter does not fit (15.4 t).
- Eclipse housekeeping is 15.3 kWh per orbit against 170 kWh of storage.
- Heat in the mixed design (247 kW) is the reason it needs 2 radiators.

## Mixed against separate (per launch, revenue per tick, LEO)

Mixed = `frame_orbital` + 1 transmitter + 1 `compute_cluster` + 2 radiators (11.2 t, {usd(bud['mixed 1T 1C 2R']['cost_usd'])} USD). The cluster eats 180 of the transmitter's 420 kW, leaving {e['mixed_q']} MWh per tick to beam. Compute revenue uses `4.5 PFLOP x 0.656 pass x price` as in `astro/BREAKEVEN.md`.

{chr(10).join(mix)}

Crossover at today's compute saturation: mixed beats energy-only once world beamed supply exceeds about 42 MWh per tick (0.35x cap). Two separate satellites on two launches average {usd(e['grid'][0]['two_sats_two_launches_per_launch'])} per launch today, below energy-only. Unproven in the mixed case: that the bus lets the compute cluster draw from transmitter generation.

## Break-even by market saturation (2 transmitters, `leo_return`)

Costs (same basis as `astro/breakeven.py`): satellite {usd(c['sat'])}, rocket new {usd(c['rocket'])}, rocket with recovered booster {usd(c['rocket_reuse'])}, fuel {usd(c['fuel'])}. The satellite stays on the books at 1.10x NEV, so only rocket and fuel are lost ({usd(c['lost_new'])} new, {usd(c['lost_reuse'])} reused). Each tick of delay costs about {usd(today['rev'])} USD.

{chr(10).join(be)}

Reading: even at 10x cap the launch repays its loss in {e['be'][-1]['be_new']} ticks, far inside the {e['left']} ticks left. Saturation is not the risk; survival and the unproven beam target are.

## Local checks of `step_site_power_v1.py` (surrogate, not the stand)

Lint against the flight-vm.md grammar passes (`lint_site.py`, 2,437 bytes of 24,576). The surrogate in `localsim.py` uses the physics.md bus equations:

{chr(10).join(simt)}

## Action sequence

`mission_power1.json` has 7 batches in the form of `payload/mission1.json` (every action checked against `schema.json`, regenerate with `python3 -I build_mission_power.py`): b01 register and upload, b02 build kit and second lifter, b03 bind flight programs and buy propellant (415 t LOX, 91 t LCH4, 16 t LH2), b04 refuel (414.07 / 90.2 / 15.73), b05 launch az 47.72 with `kits: ["beam_sat_1"]`, b06 `deploy_kit`, b07 bind autonomy and `set_policy` with `power_beam_target_node: "earth"`. Three fallbacks on stated conditions: policy without target, target `leo_return`, home dish upgrade ($250,000).

## Inputs the lead needs to launch

- Mission file `payload/power/mission_power1.json`, blueprint `blueprint.json`, program `step_site_power_v1.py` (sha256 prefix `{json.load(open(P + 'mission_power1.json'))['program_sha256']['step_site_power_v1']}`).
- Cash at b02: at least 500,000 (kit {usd(c['sat'])} + lifter {usd(c['rocket'])} + fuel {usd(c['fuel'])}).
- A flight stand run of `ascent_v1` at `payload_mass_t` 11.6 (only 13.5 t is on file): $2,000, the ascent job's budget.
- Mission 1 b01 executed first (names `ascent_v1` and `booster_v1` must exist).
- Optional: carry 1 t of `structural_parts` as cargo for `repair_assembly`; base wear is 5.5e-5 per tick, about 0.5 health over the match without repair.

## What passed

Nothing on the stand (none allowed). Passed locally: schema validation of all actions, VM lint, mass and thermal budget, surrogate runs above.

## Unproven

- The exact MWh formula: only "coupling x eclipse flux" is documented. Whether the 0.82 `power_beam_efficiency` also applies is open (cost: 18 percent of revenue, see sensitivity).
- Whether `power_beam_target_node: "earth"` is a valid target and routes to the Earth demand curve; fallbacks f1 and f2 cover it. Revenue will show in `beamed_power_revenue_usd`.
- Dish gating of beam revenue (assumed none; fallback f3 costs $250,000).
- `evade_conjunction` cost: the stand showed none, but real use may spend propellant, and the frame carries none.
- Collision survival at `leo_return` (20 percent risk now, 24 to 37 percent earlier); the stand showed 0 strikes with evade.
- Fairing fit of the kit in 4.8 m x 12.5 m, and whether onboard propellant mass counts against 13.5 t.
- The spare-delta-v figures (reach.py) are a calibrated rocket-equation estimate, not a stand run. SSO and MEO were not stand-tested.
- Bus sharing between a transmitter and a compute cluster (mixed case).
- Orbit factors for `leo_return` assume 0.66 sunlit as documented; the catalog snapshot shows `solar_flux` 0.0 at one tick, so verify the live sunlit fraction from telemetry (`ticks_to_lighting_change`).
- Market saturation here uses today's Q_cap {e['qcap_e']:.1f}; it grows toward about 161, which only helps.
'''
open(P + 'REPORT.md', 'w').write(txt)
print(len(txt))
