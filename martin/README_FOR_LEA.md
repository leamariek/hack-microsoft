# For Lea: debris warning and power satellite files

From Martin's session (watch-only; you are the operator, nothing here sends anything).

## Debris warning

The compute satellite is headed for `leo_return`, and that orbit is the most dangerous one in the catalog.

- Three craft were destroyed there by collisions at ticks 520, 522 and 530. Each one added 10 to 12 t of new debris.
- At tick 536 the catalog showed 72.6 t of debris and a collision risk of 100% at `leo_return`. `sso_polar` also read 100%.
- Safer orbits at the same time: `meo_ring` 4.6%, `geo_ring` 10.8%, `leo_equatorial` 17%.
- The docs do not say what 100% means per tick or what an evasion costs, so treat the numbers as a ranking, not as odds.

What you can do right away: make sure the satellite's `step_site` program returns `"evade_conjunction": True` when `collision_risk_pct` is high. The telem gives `collision_risk_pct` and `orbital_debris_t` every tick. `site_sw/powersat_v1.py` in this bundle shows one way to do it.

A debris monitor and a generic avoidance program are being built now and will follow in a second bundle.

## Power satellite files in this bundle

| File | What it is |
|---|---|
| `missions/powersat_blueprint.json` | The `register_blueprint` action for `powersat_mk1`: orbital bus, two solar power transmitters, one radiator. 11.6 t, $179,000 at catalog prices. |
| `site_sw/powersat_v1.py` | The `step_site` program for it: holds bus temperature, switches coolant loops, evades debris, power-cycles on a latch, repairs on faults. 4.3 KB. |
| `sim/site_thermal.py` | Our local thermal model used to test it. |
| `tools/lint_site.py`, `tests/test_site.py` | Grammar check and tests. Run `python -m tests.test_site` from the repo root. |

## What is not proven

- The program has only run on our own thermal model. One $750 autonomy test-stand run (scenario `kessler_debris` or `high_heat`) would check it against the real game.
- We do not know how beamed-energy revenue is switched on. Suggested: deploy, set no beam target, watch `beamed_power_revenue_usd`. If it stays at zero, try `power_beam_target_node` = `earth` (a guess).
- Revenue estimate in low orbit: about $1,160 to $1,410 per tick for the two transmitters. Unverified.

## One flight result you may want

Our paid flight test of `ascent_v1.py` from Spaceport America at azimuth 47.72 with 11.6 t of payload: orbit 170 x 230 km, Max-Q 21.0 kPa, peak 4.8 g, 7.2 t of propellant left.

## Update at tick 1191: both spent rockets were lost in orbit

What the stream shows:

- `asm_starter_lifter_1` and `lifter_2` each got a latch-up warning (ticks 1092 and 1094), overheated past 395 K (ticks 1100 and 1149), went uncontrolled, and were shattered by debris at `leo_return` (ticks 1121 and 1164). Each added about 13 t of debris to the orbit our satellites sit in.
- Neither rocket seems to have had a `step_site` program bound. The warning text itself asks for `avionics_power_cycle` and `edac_scrub` from `step_site`.
- `compute_sat_1_leo` and `mixed_sat_1_leo` are alive (health 0.81 and 0.83) and have dodged four passes with "0% damage", so `evade_conjunction` works.
- Both satellites got a coolant Loop-A leak warning (ticks 1124 and 1128). The game asks for `coolant_loop=2` to move onto Loop-B.

Suggestions for the next rocket that reaches orbit: either bind a `step_site` program to it straight away (`site_sw/powersat_v2.py` handles latch-ups, cooling and debris, and is not power-specific in those parts), or scrap it with `scrap_assembly` once the satellite is deployed so it cannot become debris next to our own satellites.

## Debris monitoring and avoidance

See `debris/README_FOR_LEA.md`. Short version:

- `python -m debris.monitor` watches every orbit's debris and collision risk from the free catalog and raises alerts for orbits holding our craft. `--once` prints a ranked table.
- `python -m debris.advisor --assembly <id>` ranks safer orbits and prints the `launch_transit` action for you to send by hand. It sends nothing.
- `site_sw/debris_guard.py` is a generic `step_site` that evades on high risk or a sudden debris jump. It does not handle heat, coolant or latch-ups, so do not bind it alone to something that needs those. `site_sw/powersat_v2.py` has both.
- `python -m debris.site_actions` prints the upload, bind and test-stand request bodies.

## Run the swarm (sandbox first, nothing real is sent)

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt numpy
PYTHONPATH=. .venv/bin/python -m tests.test_swarm                    # 85 checks, about 11 seconds
PYTHONPATH=. .venv/bin/python -m swarm.run --scenario nominal --budget 100000 --scale auto --ticks 1500 --seed 1
open handoff/swarm_log_demo.html                                      # decision log page (swarm/logs/*.html after each run)
PYTHONPATH=. .venv/bin/python -m swarm.analysis --seeds 12            # ablation study: what each agent contributes
```

Read `swarm/RESULTS.md` first. The swarm sends nothing to the real game unless you pass `--live --max-spend-usd N`, and even then the governor enforces the cap, a cash floor, vetoes and a `swarm/STOP` kill switch. `--live` alone is a dry run that only logs.
Always start programs from the repo root (never from inside `swarm/`).
