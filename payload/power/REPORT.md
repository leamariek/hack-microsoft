# Power report: beamed-energy satellite, Mission 2

Computed at tick 995 (9085 ticks left, 2.5 s each), market data live. Sources: `econ.py`, `thermal.py`, `localsim.py`, `reach.py` in this folder. No action was sent and no test stand was used (job rule): nothing below is stand-proven.

## Verdict

- Build: `beam_sat_mk1` = `frame_orbital` + 2 `solar_power_transmitter` + 1 `radiator`. 11.6 t (1.9 t under the 13.5 t cap), cost 166,470 USD, 840 kW generation, bus 303.5 K sunlit.
- Orbit: `leo_return`. SSO pays twice as much on paper (factor 0.818 against 0.409) but `sso_polar` carries 121 t of debris and 100 percent collision risk after the two Kessler collisions at ticks 349 and 350, and az 180 uses most of the spare delta-v.
- Revenue today: 2.97 MWh per tick at 454 USD gives 1,349 USD per tick. Cash out 450,344 (satellite 166,470, rocket 185,153, fuel 98,721). NEV break-even 210 ticks, cash payback 334 ticks, NEV gain 11,989,999 if launched now.
- Mixed against separate: separate wins today. Energy-only 2T earns 1,349 per tick against 1,181 for 1T + 1 compute cluster on one frame. Mixed wins only after world beamed supply passes about 42 MWh per tick (about 12 more satellites like ours), at today's compute saturation.
- Compute warning for Mission 1: the compute market is oversupplied now (world 115 PFLOP-tick against cap 93.7, clearing price 345 against 586 at tick 462). `astro/BREAKEVEN.md` still uses 591. A Mission 1 cluster now earns about 1,002 per tick, below the 2T energy satellite.

## What makes a `solar_power_transmitter` earn

| Item | What the docs say | Used here |
|---|---|---|
| Module | 420 kWe generation, 12 kW draw, 68 kW heat, 36 kW own rejection, 60 kWh storage, 3.8 t, 68,000 USD (catalog) | 2 per satellite |
| Output | `physics.md` section 5: continuous beaming in MWh per tick, scaled by orbital coupling times geometric eclipse flux | MWh per tick = 420 kW x 8.64 h x coupling x sunlit = 3.629 x factor, per transmitter |
| Coupling | `geo_ring` 1.00, `meo_ring` and `sso_polar` 0.88, LEO 0.62 | `leo_return` 0.62 |
| Eclipse | Sunlit duty averaged per tick: about 0.66 LEO, 0.86 MEO, 0.88 to 0.98 SSO, 0.96 to 0.995 GEO | 0.66 LEO |
| Price | `P = 480 / (1 + 0.65 x Q_world / Q_cap)`, Q_cap 119.5 MWh per tick now (115 growing to about 161) | live: world 7.4, price 454 after our supply |
| Target | `set_policy` has `power_beam_target_node` and `power_beam_target_company`; the telemetry counter is `beamed_power_revenue_usd` | `earth` (Earth demand curve). Other targets need a buyer: `subscribe_power_grid` needs a `power_beamer` with a public tariff and a subscriber at the node, `power_sla` contracts need a counterparty, and `crater_night_power_sla` closed bidding at tick 340 and sits at the Moon |
| Policy | `duty_cycle` 0 to 1.5, `enabled`, `priority` | duty 1.0: overdrive heat exponent 2.0 and wear exponent 2.6 cost more than the gain |
| Dish | A pass gate exists only for compute (`pass_bandwidth_kbps / 1200`) and for command uplink (store-and-forward). Nothing in the docs gates beaming | no gate in the base case, tested as a sensitivity |

Sensitivity of the base case (today's market):

| Assumption on top of the base formula | Our MWh per tick | Revenue per tick | NEV break-even (ticks) | Cash payback (ticks) |
|---|---|---|---|---|
| base (coupling x sunlit only) | 2.97 | 1,349 | 210 | 334 |
| beam efficiency 0.82 also applies | 2.44 | 1,109 | 256 | 406 |
| dish pass gating 0.656 also applies | 1.95 | 889 | 319 | 506 |
| both (0.82 x 0.656) | 1.6 | 730 | 389 | 617 |

Worst case still repays in 389 ticks.

## Reachable orbit from Spaceport America (az corridor 40 to 180 deg)

Direct ascent: `cos(inc) = cos(32.99) sin(az)`, so inc runs from 33 deg (az 90) through 51.66 (az 47.7) to 90 (az 180). Only LEO and SSO accept an Earth surface launch (`actions.md`). Spare delta-v comes from a rocket-equation fit to the ascent stand run (payload 13.5 t, 9.13 t left in Stage 2, delta-v 9,471 m/s): 1,493 m/s at 13.5 t, 1,834 m/s at 11.6 t.

| Orbit | Coupling | Sunlit | Factor | MWh per tick (2 transmitters) | Revenue per tick | Debris (t) | Collision risk | Reach from Spaceport America |
|---|---|---|---|---|---|---|---|---|
| `leo_return` | 0.62 | 0.66 | 0.409 | 2.97 | 1,349 | 1.8 | 20.0 percent | Direct, az 47.72, ascent proven to 195 x 217 km at 13.5 t on the stand. Risk falls with evade_conjunction (stand: 0 strikes). |
| `leo_freeflyer` | 0.62 | 0.66 | 0.409 | 2.97 | 1,349 | 16.5 | 53.2 percent | Direct only with a plane change (pad latitude 32.99 > 28.5 deg, about 0.6 km/s). Same factor as leo_return, worse debris. |
| `sso_polar` | 0.88 | 0.93 | 0.818 | 5.94 | 2,658 | 120.7 | 100.0 percent | Needs az 180 (inc 90) plus 7.6 deg plane change: about 1.53 km/s extra against 1.83 km/s spare at 11.6 t (calibrated estimate). Debris 121 t, risk 100 percent. |
| `meo_ring` | 0.88 | 0.86 | 0.757 | 5.49 | 2,463 | 1.7 | 2.9 percent | Not direct: 3.43 km/s from leo_return, needs a kick stage the 13.5 t cap cannot carry on chemistry. |
| `geo_ring` | 1.0 | 0.98 | 0.98 | 7.11 | 3,164 | 5.3 | 8.5 percent | Not direct: 4.82 km/s from leo_return. |

Ranking for 2 transmitters, then verdict: `leo_return` is the only orbit that is both reachable and survivable. MEO with ion drive would only match it (1 transmitter at factor 0.757 gives 2.75 MWh against 2.97 MWh for 2 in LEO) for an extra 58,000 USD module and unproven transfer physics.

## Mass, power, thermal

| Option | Mass (t) | Margin (t) | Cost (USD) | Heat (kW) | Reject cap (kW) | T sunlit (K) | T hot sink (K) |
|---|---|---|---|---|---|---|---|
| 1T 0R | 6.8 | 6.7 | 94,860 | 71.0 | 42.0 | 369.2 | 375.5 |
| 1T 1R | 7.8 | 5.7 | 103,230 | 71.0 | 222.0 | 285.2 | 297.3 |
| 2T 0R | 10.6 | 2.9 | 158,100 | 139.0 | 78.0 | 374.2 | 380.3 |
| 2T 1R (recommended) | 11.6 | 1.9 | 166,470 | 139.0 | 258.0 | 303.5 | 314.7 |
| 2T 2R | 12.6 | 0.9 | 174,840 | 139.0 | 438.0 | 285.2 | 297.3 |
| 3T 1R (over mass) | 15.4 | -1.9 | 229,710 | 207.0 | 294.0 | 316.2 | 326.2 |
| mixed 1T 1C 2R | 11.2 | 2.3 | 178,560 | 247.0 | 426.0 | 307.1 | 317.9 |
| mixed 1T 1C 1R | 10.2 | 3.3 | 170,190 | 247.0 | 246.0 | 336.0 | 344.4 |
| mixed 2T 1C 2R (over mass) | 15.0 | -1.5 | 241,800 | 315.0 | 462.0 | 314.8 | 324.9 |

- One transmitter alone overheats without a radiator (369 K sunlit); 2T needs the radiator (374 K without, 303.5 K with).
- A third transmitter does not fit (15.4 t).
- Eclipse housekeeping is 15.3 kWh per orbit against 170 kWh of storage.
- Heat in the mixed design (247 kW) is the reason it needs 2 radiators.

## Mixed against separate (per launch, revenue per tick, LEO)

Mixed = `frame_orbital` + 1 transmitter + 1 `compute_cluster` + 2 radiators (11.2 t, 178,560 USD). The cluster eats 180 of the transmitter's 420 kW, leaving 0.39 MWh per tick to beam. Compute revenue uses `4.5 PFLOP x 0.656 pass x price` as in `astro/BREAKEVEN.md`.

| Compute market | Energy market | Energy-only 2T (1 launch) | Compute-only (Mission 1 sat) | Mixed 1T + 1C | Best per launch |
|---|---|---|---|---|---|
| compute today | energy today | 1,349 | 1,002 | 1,181 | energy_only |
| compute today | energy 1.0x cap | 856 | 1,002 | 1,115 | mixed |
| compute today | energy 4x cap | 394 | 1,002 | 1,053 | mixed |
| compute 1.0x cap | energy today | 1,349 | 1,088 | 1,267 | energy_only |
| compute 1.0x cap | energy 1.0x cap | 856 | 1,088 | 1,201 | mixed |
| compute 1.0x cap | energy 4x cap | 394 | 1,088 | 1,140 | mixed |
| compute 2x cap | energy today | 1,349 | 785 | 964 | energy_only |
| compute 2x cap | energy 1.0x cap | 856 | 785 | 898 | mixed |
| compute 2x cap | energy 4x cap | 394 | 785 | 837 | mixed |
| compute 4x cap | energy today | 1,349 | 504 | 683 | energy_only |
| compute 4x cap | energy 1.0x cap | 856 | 504 | 617 | energy_only |
| compute 4x cap | energy 4x cap | 394 | 504 | 556 | mixed |

Crossover at today's compute saturation: mixed beats energy-only once world beamed supply exceeds about 42 MWh per tick (0.35x cap). Two separate satellites on two launches average 1,175 per launch today, below energy-only. Unproven in the mixed case: that the bus lets the compute cluster draw from transmitter generation.

## Break-even by market saturation (2 transmitters, `leo_return`)

Costs (same basis as `astro/breakeven.py`): satellite 166,470, rocket new 185,153, rocket with recovered booster 97,911, fuel 98,721. The satellite stays on the books at 1.10x NEV, so only rocket and fuel are lost (283,874 new, 196,632 reused). Each tick of delay costs about 1,349 USD.

| World beamed supply | MWh per tick | Price (USD/MWh) | Our MWh per tick | Revenue per tick | NEV break-even, new rocket (ticks) | NEV break-even, reused booster (ticks) | Cash payback (ticks) | NEV gain if launched now |
|---|---|---|---|---|---|---|---|---|
| today (0.062x cap) | 7.4 | 454 | 2.97 | 1,349 | 210 | 146 | 334 | 11,989,999 |
| 0.25x cap (0.25x cap) | 29.9 | 407 | 2.97 | 1,209 | 235 | 163 | 372 | 10,720,575 |
| half cap (0.5x cap) | 59.8 | 358 | 2.97 | 1,063 | 267 | 185 | 424 | 9,389,239 |
| at cap (1.0x cap) | 119.5 | 288 | 2.97 | 856 | 332 | 230 | 526 | 7,505,642 |
| 2x cap (2.0x cap) | 239.1 | 207 | 2.97 | 615 | 461 | 319 | 732 | 5,324,276 |
| 4x cap (4.0x cap) | 478.2 | 133 | 2.97 | 394 | 720 | 499 | 1142 | 3,314,139 |
| 10x cap (10.0x cap) | 1195.5 | 64 | 2.97 | 190 | 1497 | 1037 | 2374 | 1,455,830 |

Reading: even at 10x cap the launch repays its loss in 1497 ticks, far inside the 9085 ticks left. Saturation is not the risk; survival and the unproven beam target are.

## Local checks of `step_site_power_v1.py` (surrogate, not the stand)

Lint against the flight-vm.md grammar passes (`lint_site.py`, 2,437 bytes of 24,576). The surrogate in `localsim.py` uses the physics.md bus equations:

| Case (72 ticks, local surrogate) | MWh per tick | Max bus (K) | Min duty | Overheat ticks |
|---|---|---|---|---|
| nominal leo_return | 2.97 | 289.7 | 1.0 | 0 |
| hot sink 265 K, heat +20% | 2.97 | 291.7 | 1.0 | 0 |
| loop A fails at tick 10 | 2.97 | 289.7 | 1.0 | 0 |
| CME at tick 30 | 2.825 | 289.7 | 0.3 | 0 |
| radiator derated 50% (one loop, hot) | 2.97 | 299.9 | 1.0 | 0 |
| cold start 230 K | 2.97 | 281.7 | 1.0 | 0 |
| stress: heat x3.5, hot sink, one loop | 2.691 | 335.2 | 0.7 | 0 |

## Action sequence

`mission_power1.json` has 7 batches in the form of `payload/mission1.json` (every action checked against `schema.json`, regenerate with `python3 -I build_mission_power.py`): b01 register and upload, b02 build kit and second lifter, b03 bind flight programs and buy propellant (415 t LOX, 91 t LCH4, 16 t LH2), b04 refuel (414.07 / 90.2 / 15.73), b05 launch az 47.72 with `kits: ["beam_sat_1"]`, b06 `deploy_kit`, b07 bind autonomy and `set_policy` with `power_beam_target_node: "earth"`. Three fallbacks on stated conditions: policy without target, target `leo_return`, home dish upgrade ($250,000).

## Inputs the lead needs to launch

- Mission file `payload/power/mission_power1.json`, blueprint `blueprint.json`, program `step_site_power_v1.py` (sha256 prefix `d0b70ec5e27ca041`).
- Cash at b02: at least 500,000 (kit 166,470 + lifter 185,153 + fuel 98,721).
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
- Market saturation here uses today's Q_cap 119.5; it grows toward about 161, which only helps.
