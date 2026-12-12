# Getting satellites to meo_ring

## Verdict

1. The craft at leo_return cannot be saved. At tick 1727 three of the four are wrecks (health 0.05, the server already answers "cannot be field-repaired") and the beam satellite is at 0.08, falling about 0.014 a tick. Repair has failed since tick 1680 because leo_return has no avionics, and since tick 1715 because nothing up there can do robotic repair. Cash moved only +$1,245 from tick 1700 to 1727, so the fleet earns close to nothing. Scrap the wrecks so they don't break up into more debris.
2. The Starter Lifter cannot reach MEO, even empty.
3. A two stage rocket built to the stage limits cannot reach MEO either.
4. A new three stage rocket ("M3") can carry a 7.8 t beam satellite to meo_ring with margin. Its limit is 10.1 t, so the 11.9 t and 12.9 t satellites do not fit.
5. A tug costs more than a new launch for each satellite it moves, and a round trip does not fit in its own tanks.

Why MEO is expensive: the leo_return orbit and the meo_ring orbit are tilted 52.6 degrees from each other, so the transfer costs 5.2 km/s, well above the 3.4 km/s of a flat Hohmann transfer. A good departure comes up only every 16 ticks (1763, 1779, 1795, ...). Most ticks need 6 to 12 km/s.

## Options, MEO first

| Option | Delta-v needed | Delta-v available | Payload to MEO | Cost per satellite | Risk |
|---|---|---|---|---|---|
| M3 three stage, 7.8 t beam sat | 5.21 to 5.55 km/s (good ticks) | 5.87 km/s (twin, 60 seeded runs, worst 5.84) | 7.8 t (max 10.1 t) | build UNKNOWN (guess about $360k) + fuel $223k + kit $103k = about $686k | medium: two unknowns, both tested before the kit flies |
| Starter Lifter after LEO | 5.2 km/s | 1.34 km/s (13.2 t), 3.25 km/s (empty) | none | not possible | |
| Best two stage in the limits | 5.43 km/s with margin | 2.57 km/s (7.8 t) | none | not possible | |
| Hydrolox tug at leo_return | 5.2 km/s each way | tank 86 t | round trip needs 104 to 116 t, does not fit | one way 38 to 49 t of fuel lifted 13.5 t at a time = 3 to 4 tanker flights, about $0.9M to $1.2M, plus the tug | high: docking and stack transit are both UNKNOWN |
| GEO (footnote) | 4.88 km/s | 5.87 km/s | M3 max 11.8 t | as M3 | as M3 |

## The M3 rocket

| Stage | Propellant | Engines | Nozzle | Dry (floor) | Isp |
|---|---|---|---|---|---|
| 1 | methalox 650 t | 18 x 1,000 kN | 16 | 47.33 t | 356.6 s |
| 2 | hydrolox 320 t | 6 x 1,000 kN | 120 | 30.12 t | 473.2 s |
| 3 | hydrolox 90 t | 3 x 500 kN | 120 | 8.95 t | 473.2 s |

Liftoff 1,160 t. With 7.8 t on board the twin reaches a 192 x 230 km orbit with 53.3 t left in stage 3. That gives 4,640 m/s x ln((8.95 + 4.21 + 7.8 + 53.3) / (8.95 + 4.21 + 7.8)) = 5,870 m/s, against 5,433 m/s needed (5,174 plus 5 percent). Max Q 26 kPa, peak 4.3 g. Fuel at the tick 1598 prices: 858 t lox $137k, 143 t methane $49k, 59 t hydrogen $36k, total about $223k.

## Plan (actions in `design/actions_plan.py`, all validated)

1. Free: `launch_transit` on the beam satellite to meo_ring (it has no fuel). The answer tells us how the server checks fuel for an orbital transfer.
2. Free, next tick: `scrap_assembly` the three wrecks.
3. Free: `design_parametric_vehicle` meo_lifter_m3 and `upload_flight_software` ascent_m3.
4. $4,000: two ascent stand runs (nominal, then one seed) with 7.8 t. Pass if stage 3 has 49 t or more left at SECO.
5. Build the M3 (the receipt shows the real price), buy fuel, refuel, bind ascent_m3.
6. Launch to leo_return at azimuth 47.72 so it arrives one or two ticks before a good tick.
7. At the good tick: `launch_transit` to meo_ring with that tick's `tof_hours` (`design.study.good_ticks`).
8. At meo_ring: `deploy_kit`, then `scrap_assembly` the spent stage.

If step 1 does not say clearly that the server checks onboard fuel, fly the first M3 empty as the test. That puts about $583k at risk and keeps the $103k satellite on the ground.

## Unknowns and the cheapest test

| Unknown | Cheapest test |
|---|---|
| Will the server run a `launch_transit` from orbit for a launcher, and does it charge the fuel left in the last stage? | $0: the probe in step 1. For a full answer, the first M3 flight. |
| Can a launch from `earth_*` go straight to meo_ring? The docs only list LEO and SSO. | We avoid it: the plan launches to leo_return, which works. |
| What does a new blueprint cost to build? | Shown when it is built. Registering is free. |
| Does a new blueprint carry the same 4.21 t bus as the Starter? | The stand run reports the mass at liftoff ($2,000). |
| Does the server stage a three stage rocket the way the twin does? | The stand run ($2,000). The stand only covers the ascent. It cannot tell us about transfers, docking or cost. |
| Does `launch_transit` move docked children, and how does docking work on a wreck? | Not needed for this plan. |
| Can an ion thruster be built for cash on Earth? | Probably not: beam_sat_mk1 was refused for off-Earth parts. |

What we saw on the live server: arriving at leo_return from the ~195 km SECO orbit used no fuel (10.47 t at SECO, 10.44 t the next tick). Boil-off in LEO is about 0.04 t a tick.

## Files

`design/study.py` (numbers), `design/physics_ext.py` (copy of the twin), `design/ascent_m3.py` (three stage ascent), `design/actions_plan.py` (actions), `tests/test_design.py` (`PYTHONPATH=. .venv/bin/python -m tests.test_design`).
