# Payload report: compute satellite, Mission 1

## Launch inputs for the lead

- Mission file: `payload/mission1.json` (7 batches, every action checked against `spacerace-docs/schema.json`, regenerate with `python3 payload/build_mission.py`).
- Satellite: blueprint `compute_sat_mk1` = `frame_orbital` + 1 `compute_cluster`, 3 `solar_array`, 2 `radiator`, 1 `battery_bank`. Mass 11.95 t (not 11.9), 1.55 t under the 13.5 t cap, 7 of 8 slots, cost $172,050.
- Autonomy program: `payload/step_site_v4.py` (uploaded under the name `compute_sat_autonomy_v4`).
- Launch azimuth: 47.72 deg (`asin(cos 51.64 / cos 32.99)`), no `tof_hours` needed for an Earth launch. Ascent job: use `payload_mass_t` 11.95.
- Propellant to fill both stages: LOX 414.07 t, LCH4 90.2 t, LH2 15.73 t (buy 415 / 91 / 16 in batch b03).
- Order: b01 register and upload, b02 build kit and bind flight programs, b03 buy propellant, b04 refuel, b05 launch with `kits: ["compute_sat_1"]`, b06 `deploy_kit` in orbit, b07 bind autonomy and `set_policy`. Each batch carries its idempotency key (`m1-<id>`), gate and expected receipts. Send the next batch only after all receipts of the previous one are in `ground/match.db`.

## What passed (autonomy stand, real server, 7 of 8 runs used, $5,250)

| Run | Scenario | Program | Result | File |
|---|---|---|---|---|
| 1 | high_heat | v1 | survived, but duty 0 (stuck at 350 K, loop A leaking) | `evidence/run1_high_heat_v1.json` |
| 2 | high_heat | v2 | survived, duty stuck 0 | `evidence/run2_high_heat_v2.json` |
| 3 | high_heat | v3 | survived, 13.2 t mined, max 344.8 K (bug: CME guard capped duty at 0.3) | `evidence/run3_high_heat_v3.json` |
| 4 | orbital_conjunction | v3 | survived, one debris strike (-14% health) | `evidence/run4_orbital_conjunction_v3.json` |
| 5 | high_heat | v4 | **pass**: survived, 0 overheat ticks, 0 brownout ticks, max 338 K, duty 0.97, 56.1 t mined, health 1.0 | `evidence/run5_high_heat_v4.json` |
| 6 | orbital_conjunction | v4 | **pass**: 0 strikes, health 1.0, 0 overheat, 0 brownout, collision risk fell 38% to 25% | `evidence/run6_orbital_conjunction_v4.json` |
| 7 | cme_storm | v4 | **pass**: health 0.994, 0 overheat, 0 brownout, duty shed to 0.5 in storm, back to 1.0 after | `evidence/run7_cme_storm_v4.json` |

Three bugs found and fixed on the stand: loop A pressure decays in high_heat (the program now fails over to the healthy loop by pressure), thermal governor deadlock at 338 K (now proportional), and `cme_eta_ticks` reads 0 when no CME is coming (the guard now needs `0 < eta < 3`).

## Open questions from the README

- Power and heat balance in LEO (catalog and physics.md numbers, `payload/budget.py`, `payload/budget.json`): average generation 237.6 kW against 187 kW draw (duty 1.0 power-wise), eclipse energy about 94 kWh per orbit against 940 kWh storage, heat 193 kW against 390 kW rejection capacity, equilibrium bus about 300 K sunlit (derate begins 335 K). Margin is real on all three.
- Better mix in 13.5 t: no for launch 1. Two clusters (2C, 4 solar, 2 radiators, no battery, 13.2 t) gives 7.8 PFLOPs but only 130 kWh storage against 184 kWh eclipse demand and a 330 K equilibrium, which is on the derate edge. A third radiator (12.95 t) or fourth solar array (12.8 t) buys margin the baseline does not need. Revisit the 2C mix for satellite 2 once revenue is measured.
- What makes the cluster earn: no recipe exists. physics.md section 5: continuous 180 kWe draw times 4.5 PFLOPs, times thermal junction factor (1.0 in 218 to 335 K, derate to 385 K), capped by `high_gain_pass` bandwidth (`pass_bandwidth_kbps / 1200`, at least 20.8 PFLOP). So earning needs a bound `step_site`, power ratio 1.0 and bus under 335 K. Revenue shows in `orbital_compute_revenue_usd`.

## Unproven (gaps to watch)

- The stand has no LEO compute scenario: its rig is mining-themed (`total_mined_t` is its score). Passing proves the thermal, power, fault and hazard logic, not the real eclipse cycle or compute revenue.
- Whether a ground dish is needed for revenue. The home pad shows `high_gain_pass` without a dish, so I assumed not. If `orbital_compute_revenue_usd` stays 0 while the satellite is healthy and in pass, upgrade the pad with a dish ($250,000).
- `refuel_assembly` fills both stages from three amounts: unverified (stage 2 hydrolox vs stage 1 methalox split). Check `fuel_t` is about 520 before launch.
- `bind_site_autonomy` and `set_policy` with a label as `assembly_id` (docs say label works for flight binding only). Fallback in b07 gate: resend with the `asm-*` from the b06 receipt.
- Kit fit in the 4.8 m by 12.5 m fairing is not modelled by the docs; the server will say at build or launch.
- `ascent_v1` and `booster_v1` are embedded as found on disk (sha256 prefixes in `mission1.json`). Rebuild the mission file after Martin's jobs finalise them, and do not send b01 before their reports say they qualified.
- Dust, SEL and other scenarios (kessler_debris, lunar_night, cryo_boiloff, silica_glaze) not run: lunar_night, cryo_boiloff and silica_glaze do not apply to a LEO compute satellite; kessler_debris would be the next run (1 run left of 8).
