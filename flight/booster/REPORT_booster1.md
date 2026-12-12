# Booster job report (booster_landing)

Program: `flight/booster/booster_v1.py` (2.1 KB, lint clean). Twin: `twin.py` (matches the stand within 0.2 t fuel, 0.1 m/s). Stand runner: `stand.py`.

## Passed on the real stand (standalone booster_landing, all `outcome: success`, ASDS landing)

| Run | fuel_fraction | Stage 1 fuel | Seed | Touchdown m/s | Fuel left t | Peak Q kPa | Response |
|---|---|---|---|---|---|---|---|
| nominal | 0.10 | 41.0 t | none | 1.03 | 6.69 | 32.2 | `stand_nominal_f010.json` |
| seed | 0.10 | 41.0 t | 7 | 0.99 | 6.70 | 32.0 | `stand_seed7_f010.json` |
| seed | 0.10 | 41.0 t | 1234 | 1.45 | 6.86 | 32.2 | `stand_seed1234_f010.json` |
| nominal | 0.08 | 32.8 t | none | 0.74 | 2.96 | 30.1 | `stand_nominal_f008.json` |
| seed | 0.08 | 32.8 t | 7 | 1.45 | 3.22 | 32.4 | `stand_seed7_f008.json` |

Limits: touchdown <= 3.5 m/s, Q <= 72 kPa, load <= 14.5 g (peak 6.1 g), landing downrange 114.9 km (ASDS window 20 to 680 km). 5 stand runs used ($10,000); 7 of 12 left.

## Fuel the ascent job must reserve

Stage 1 fuel at separation: **at least 33 t** (stand-proven at 32.8 t with about 3 t left over). Local twin, 41 dispersion seeds: pass down to 27 t, but the margin is under 0.4 t there. Recommended reserve: **35 t** (twin worst-seed leftover 4 t). Landing burns about 30 t: roughly 24 t horizontal braking and 6 t landing burn. Below about 25 t the burn runs dry.

## Unproven

- The standalone phase starts at 62 km, 95 km downrange, v_r +380 m/s, surface speed 1550 m/s, Stage 1 only. The stand ran this with no upper stage attached. In a real ascent, `booster_script` flies from the actual separation state after SECO. Altitude, speed and flight-path angle there will differ, so the 33 t figure is proven only for the standalone state. A separation state with more horizontal speed or lower altitude needs more fuel and may exceed the Q limit.
- No wind or weather variation tested beyond the stand's own seeds (the booster model has no synoptic wind term).
- ASDS drone ship: the stand reports it as landed, but the ground side must confirm a drone ship is available or the recovered-booster credit is not verified here.

## Launch inputs for the lead

- Pass `booster_script` = `flight/booster/booster_v1.py` on the ascent run and in the launch action's program binding.
- Keep Stage 1 fuel at separation at or above 35 t (hard floor 33 t).
- Re-test on the ascent stand with `booster_script` set before the real launch: the ascent job's separation state is the real check.
