# Satellite autopilot: simulation results (2026-12-12, from tick 1987, cash $3,147,334, nothing in orbit)

## Verdict

1. Building is worth it only if the M3 three-stage rocket from design/ works. Without it the answer is build nothing: LEO is at 100 % collision risk and every LEO satellite type loses money in 99 to 100 % of runs.
2. With the M3 at about $583k per flight and 85 % success, ten 7.8 t beam satellites (beam_sat_1t, one transmitter) in meo_ring give an expected end NEV of $21.4M against $3.15M for doing nothing, a mean profit of $18.2M.
3. The chance of ending below $3.15M is about 9 %. The bad 5 % of runs end near $1.1M: early flights fail and cash runs down to the floor.
4. Capital needed: the plan spends cash down to the $500k floor at the start, so about $2.6M is at risk before revenue pays it back. Total spend over the match is about $7.3M, most of it paid from satellite revenue.
5. Each satellite pays back in about 1,070 ticks (median) after it starts earning.
6. Ten is not a ceiling. On the base case the marginal satellite still adds value up to 15 (diminishing). Fifteen gives $26.2M with a 10 % loss chance; a stop rule that buys only while the next unit is projected to earn its cost stops at about 14.
7. The tender: fly it after the first satellites, not first. Satellites first, tender last: $22.1M. Tender first: $20.5M. No tender: $19.5M. Differences of $1M to $2.6M are about 2 to 4 standard errors at 400 runs.
8. A stronger option the design study only footnoted: GEO with the 11.6 t two-transmitter satellite (M3 GEO limit 11.8 t) gives $36.4M with a 5 % loss chance. It is not verified; see "What must be true".
9. What must be true: the M3 flies (build price unknown, staging and orbital transfer untested), MEO output really is about 1.85x LEO output, site autonomy keeps coolant faults harmless, and rivals do not crowd MEO with wrecks.
10. Nothing is spent until Martin says go. The autopilot is in dry-run and its first live step would be one M3 build plus one kit ($463k estimated).

## What happened to us (measured from data/stream.db, debris.db, market snapshots)

| Item | Brief said | Data says |
|---|---|---|
| Rockets | 5 rockets built at $185,153 | 4 builds at $185,153 plus the free Starter Lifter, which flew twice; 6 flights, 6 reached orbit |
| First deploy | | The first kit was deployed on the Earth pad (tick 943), repacked (975) and flown again |
| Propellant fill | about $108k | $106,030 average of 5 fills |
| Revenue | compute $841,936, power $376,240 | same (telemetry counters, final) |
| Coolant leaks | ticks 1601 to 1613 | 48 events from tick 1124 to 1666 on every craft; none killed a craft with site autonomy bound |
| Where the debris came from | Kessler cascade | leo_return had 0.55 t at tick 1044. Our two lifters were left in orbit without site autonomy, ran away thermally (1100, 1149) and shattered at 1121 and 1164 (+13.4 t, +13.3 t). Our craft added 70 t in total |
| Collisions | 1675, 1676, 1680, 1685 | Shatters of our uncontrolled craft at 1680, 1731, 1737, 1743, 1798; 1676 was a thermal_bus warning. No controlled craft was ever destroyed; 12 conjunctions were dodged |
| Credit line | $2.5M | catalog says max_credit_line $1,000,000 |
| Market now | beamed supply 45.3 at 1743 | at tick 1825 beamed supply fell to 9.74 (price $456.57) and compute to 187.8 ($274.25): rival LEO fleets are dying too |
| Debris at leo_return | 87 t at 1743 | not in any file; the live catalog shows 26.7 t at tick 1825 (drag removes about 1 % per tick). All four LEO nodes are at 100 % risk |
| MEO, GEO now | 1.4 %, 5.9 % | meo_ring 0.74 t, 1.26 %; geo_ring 3.53 t, 5.54 % (both falling since tick 536) |
| RFPs | | every bid deadline (latest 1400) has passed; none is in the model |

## Ranked ROI per satellite type (one satellite alone, no tender, 400 runs)

ROI = mean profit over the rest of the match divided by the cost of that one satellite (kit plus flight).

| Rank | Orbit | Type | Mass | Cost | Revenue per tick now | Payback ticks | ROI | P(loss) | Fits the rocket |
|---|---|---|---|---|---|---|---|---|---|
| 1 | geo_ring | beam2 (2 transmitters) | 11.6 t | $749,470 | $1,909 | 404 | 6.35 | 19 % | M3 GEO limit 11.8 t (unverified) |
| 2 | meo_ring | beam1 (1 transmitter) | 7.8 t | $686,230 | $750 | 980 | 3.33 | 19 % | yes, M3 10.1 t |
| 3 | geo_ring | beam1 | 7.8 t | $686,230 | $964 | 748 | 3.05 | 22 % | yes |
| 4 to 8 | leo_return | mixed, beam2, beam2r, compute1, beam1 | | $394k to $498k | $407 to $915 | never | -0.65 to -0.81 | 99 to 100 % | yes, but risk 100 % |
| none | meo_ring | beam2, beam2r, mixed, compute1, beam3 | 11.6 to 16.4 t | | $661 to $2,215 | | | | no: over 10.1 t |

A single satellite carries a 19 % loss chance because one in seven flights fails. Several satellites spread that risk. Compute is the weakest earner: its market is 194 % saturated ($274). Thermal check (sim/site_thermal.py, MEO, duty 1, one coolant loop dead): every type stays under the 345 K throttle (beam1 283 K, margin 62 K; mixed 312 K, margin 34 K). With both loops dead only the beam types stay under 395 K; compute and mixed would run away.

## Marginal value of each satellite (meo_ring, beam1, no tender, 400 runs)

| n | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| End NEV ($M) | 5.43 | 7.38 | 9.69 | 11.14 | 12.69 | 14.47 | 16.47 | 16.97 | 17.70 | 19.52 | 20.53 | 21.13 | 21.47 | 22.66 | 22.76 |
| Marginal ROI | 3.33 | 2.84 | 3.36 | 2.12 | 2.26 | 2.59 | 2.92 | 0.72 | 1.07 | 2.65 | 1.46 | 0.88 | 0.50 | 1.74 | 0.14 |
| P(loss) | 19 % | 10 % | 7 % | 9 % | 8 % | 7 % | 9 % | 8 % | 12 % | 8 % | 10 % | 12 % | 8 % | 11 % | 13 % |

The trend falls from about 3 to under 1 after 12 or so; single steps are noisy (about $0.6M standard error). Each satellite adds 1.66 MWh a tick against a demand cap of 123, so it cuts the price about 1.3 %.

## Plan to 10 satellites (autopilot/plan.json)

meo_ring, 10 x beam_sat_1t on M3 rockets, one per flight, then one repair tender (9.2 t kit plus 0.9 t spares). No credit (the $1M line changed the mean by under 1 %). Cash floor $500k.

| Step | Ticks from go | Cost | Running cash (no revenue yet) |
|---|---|---|---|
| Sat 1: M3 build + kit | 0 | $463k (M3 build unknown, guessed $360k) | $2.68M |
| Sat 1: fuel | about 2 | about $230k | $2.45M |
| Sat 1: launch, wait for a good MEO tick (every 16), transfer, deploy, scrap stage | 6 to 25 | 0 | |
| Sats 2, 3: same, one per 16-tick window | 16, 32 | $686k each | about $1.1M, then blocked by the floor |
| Sats 4 to 10 | as revenue refills cash (about $750 per satellite per tick) | $686k each | |
| Tender | last | $686k | |

Expected end NEV $21.4M (5th to 95th percentile $1.1M to $38.1M), P(loss) 8.6 %, about 1.6 of the 10 flights fail, 0.3 craft end as wrecks, median payback 1,072 ticks.

## Tender: first, last, or never (10 x beam1, meo_ring, 400 runs)

| MEO wear per tick | Same as debris of | Tender first | Satellites first | No tender |
|---|---|---|---|---|
| 9.5e-5 (today) | 0.7 t | $20.5M | $22.1M | $19.5M |
| 2.8e-4 | 4.3 t | $9.6M | $11.2M | $7.8M |
| 4.7e-4 | 7.8 t | $6.4M | $6.3M | $4.4M |
| 9.5e-4 | 16.7 t | $2.4M | $2.7M | $1.9M |
| 1.9e-3 | 34 t | $1.1M | $1.2M | $1.0M |

Honest reading: at today's MEO wear a satellite loses about 0.75 health over the whole match, so a tender is not needed early. It still adds about $2.6M on average (when flown last) because a tenth of runs get 3x wear and the spread is wide. Flying the tender first costs a whole flight before any revenue, and it only ties with satellites-first at about 4.7e-4 wear (debris near 8 t at meo_ring, ten times today). Above about 17 t no option makes money. Rule for the autopilot: fly the tender first only if meo_ring debris passes about 8 t before we start.

## Break-even delivery cost (meo_ring, beam1)

* One satellite alone: a flight may cost up to $2.54M (4.4x the M3 estimate) before the expected profit reaches zero.
* Ten satellites plus tender: up to $1.22M per flight (2.1x). The fleet tolerates less because cash limits how fast it can buy.

## Sensitivity (10 x beam1 + tender last; base $22.1M, P(loss) 7 %)

| Unknown | Value | End NEV | P(loss) |
|---|---|---|---|
| MEO wear | x5 / x20 | $6.3M / $1.2M | 49 % / 95 % |
| Rival breakups in meo_ring | x10 / x40 | $11.5M / $3.3M | 24 % / 65 % |
| Thermal kill per coolant fault | 0 / 0.005 / 0.02 | $24.5M / $14.2M / $5.1M | 7 % / 12 % / 37 % |
| No site autonomy bound | | $0.8M | 100 % |
| MEO output equals LEO output | x1.0 instead of x1.85 | $9.5M | 23 % |
| Rival beamed supply growth | 0 / 0.10 / 0.25 MWh per tick per tick | $29.7M / $15.4M / $10.5M | 4 % / 12 % / 17 % |
| Delivery success | 0.70 / 0.95 | $15.2M / $27.4M | 19 % / 3 % |
| Delivery cost per flight | $750k / $1.0M | $18.8M / $13.5M | 13 % / 21 % |
| Rival saturation ceiling | 1x / 6x demand cap | $22.1M / $22.1M | 7 % |

The three unknowns that matter most: MEO wear (it decides whether satellites live to the end), thermal fault kills (we saw 0 kills in 41 autonomous fault events, and 3/41 is still possible), and whether MEO output really scales by coupling times sunlight. Cheapest tests:
* MEO output and wear: fly one satellite and read 20 to 30 ticks of its revenue counter and health. That is the first unit of the plan, so it costs nothing extra. If revenue per tick is under $500 or health falls faster than 3e-4 a tick, stop after unit 1 (the watchdog does this automatically).
* Thermal kill: free. Count coolant fault events and outcomes on that first satellite; also the HITL autonomy stand ($750) can replay a loop-A leak against the bound program.
* Delivery: the free orbital-transfer probe and the $4,000 ascent stand runs in design/README.md, before any M3 is built.

## What the autopilot does in its first hour (dry-run today)

`PYTHONPATH=. .venv/bin/python -m autopilot.run` prints the whole action list for unit 0 and what it would send now. In live mode, in order, each step waiting for its receipts:
1. Gates: no STOP file, meo_ring risk 1.3 % (limit 20 %), debris not rising, cash after the step above $500k, total spend under --max-spend-usd.
2. `build_assembly meo_lifter_m3` (label ap1_lifter_0) and `build_assembly beam_sat_1t packed` (label ap1_kit_0), key ap-ap1-u0-build.
3. `bind_flight_software ascent` + spot buys 859.4 t lox, 144 t lch4, 59.6 t lh2.
4. `refuel_assembly` 858.4 / 143.0 / 58.6 t.
5. `launch_transit` to leo_return at azimuth 47.72 with the kit, only in clear weather and shear under 25 m/s, never with weather_override.
6. At the next good tick from design.study.good_ticks: `launch_transit` to meo_ring with that tick's tof_hours.
7. `deploy_kit`, then `scrap_assembly` of the spent stage, `bind_site_autonomy` (edge-37510, the beam program) and `set_policy` enabled, duty 1.0.
Any failed receipt halts the unit and writes autopilot/data/alerts.log; nothing is retried. The watchdog prints fleet health, revenue per tick and rolling ROI each cycle and alerts on rising debris, health falling faster than 3x the plan, thermal warnings, repair failures for missing avionics, and craft under 15 % health (scrap before they become wrecks). It stops buying satellites when realised revenue per satellite falls below half the plan.

Before go, three things the autopilot does not do: register the M3 with design_parametric_vehicle, upload ascent_m3, and run the design/ probe and stand tests (design/actions_plan.py phase 0 to 1). The M3 build price and propellant numbers in autopilot/controller.py (M3 dict) are from design/README.md and must be checked against the first receipt.

## Assumptions (MEASURED, BRIEF, ASSUMED, DESIGN)

See `model.ASSUMPTIONS` (printed into autopilot/data/results.json). The main ones:
* MEASURED: price formula; kit price = module import cost x 0.93; LEO flight $291k; one transmitter in leo_return sold 0.90 MWh a tick (model total within +5 % of observed power revenue, +6 % compute); LEO wear 5.5e-5 + 1.25e-4 per tonne of debris (R2 0.58); debris drag 1 %, 0.1 % and 0.05 % a tick at LEO, MEO, GEO.
* ASSUMED: MEO output = LEO x 1.85 (coupling 0.88 x sunlit 0.86 against 0.62 x 0.66); MEO wear scales from the LEO fit by risk per tonne; heavy tail (10 % of runs 3x); thermal kill 0.001 per coolant fault with autonomy; rivals regrow beamed supply at 0.036 MWh per tick per tick with a crash about once per 1,500 ticks; rival breakups in meo_ring once per 20,000 ticks; active craft appraised at kit price x health x 1.10 at the end; a dead craft is scrapped before it shatters 80 % of the time; repairs cost about $450 per health point, limited by spares flown up.
* DESIGN: M3 $583k a flight (build price is a guess), 10.1 t to MEO, a good departure every 16 ticks; success 0.85 is our assumption.
* BRIEF (unverified): supply at tick 782 and 87 t of LEO debris at tick 1743.

## What did not work or is not verified

* The decay fit is weak (R2 0.58) because leo_return debris between ticks 1132 and 1825 is interpolated; the real tonnage history is not in our files.
* The repair tender's module list is unknown; only its kit price and mass come from receipts.
* The MEO transfer step in the controller has been tested only against the mock server with a stub departure planner; the real server's handling of an orbital transfer by a launcher is untested (design/ probe).
* GEO delivery is only a footnote in design/README.md (4.88 km/s, 11.8 t); the GEO result is a pointer, not a plan.
* numpy was added to .venv to run the Monte Carlo.
