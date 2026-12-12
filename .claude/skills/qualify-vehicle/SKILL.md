---
name: qualify-vehicle
description: Procedure and pass signals for qualifying a launch vehicle, its ascent program and its transfer to a destination node, from local twin to the paid flight stand. Use when a mission needs a vehicle or program that agents/swarm/qualified.json does not list.
---

# Qualify a vehicle for a destination

The goal is one entry in `agents/swarm/qualified.json` that the guard can trust: the vehicle reaches its LEO parking orbit with enough propellant left to transfer to the destination. A paid stand run costs 2,000 USD of company cash and the budget is small, so the local twin carries the iteration and the stand confirms.

## Sources

| Need | Where |
|---|---|
| Flight equations, success envelope, dry-mass floor | `spacerace-docs/physics.md` section 4 |
| VM grammar, `telem` keys, stand fields and billing | `spacerace-docs/flight-vm.md` |
| Vehicle and stage limits, `launch_transit`, `tof_hours` | `spacerace-docs/actions.md` |
| Proven ascent program and twin for the Starter Lifter | `flight/ascent/` |
| Custom vehicle twin, ascent template, tuning | `flight/heavy/` |
| Vehicle studies and transfer windows for MEO and GEO | `astro/highorbit/` (numbers unreviewed) |
| Transfer solver | `astro/solver/` |
| Blueprints already registered on the server | receipts in `ground/match.db` (Python `sqlite3`, table `packets`, kind `action_receipt`) |

## Steps and pass signals

1. **Choose the vehicle.** Prefer a blueprint that is already registered (it has a `bp-` id in the receipts). If none fits, write the `design_parametric_vehicle` action as JSON to `agents/swarm/orders/blueprint-request.json` and stop with that as your result: the executor sends it.
2. **Ascent program.** Python-subset `step(telem, mem)` with staging for every stage that burns during ascent and an explicit `throttle: 0.0` cutoff inside the orbit envelope. Pass: `python3 flight/ascent/lint_vm.py <program> step` prints `OK`.
3. **Local twin, nominal.** Pass: orbit achieved with periapsis at or above 145 km, eccentricity below 0.22, max Q and g-load inside the limits.
4. **Dispersion.** 50 seeds on the twin. Pass: 50 of 50 reach orbit. Save the result as JSON to `agents/swarm/evidence/<blueprint>-seeds.json` with the keys `program_sha256`, `seeds`, `passed`, `min_leftover_t`.
5. **Transfer budget.** The transfer to the destination is a `launch_transit` with an explicit `tof_hours`: it needs propellant, not a flight program. Pass: the propellant left after the worst seed covers the transfer delta-v from `astro/solver/` for a departure window in the next 300 ticks, with margin. Record the window and `tof_hours`.
6. **Paid stand, once.** `python3 agents/swarm/stand.py flight --blueprint <bp-id> --program <file> --azimuth <deg> --payload-t <t> --evidence agents/swarm/evidence/<blueprint>-seeds.json --qualifies <node>`. The wrapper refuses without a lint pass and a 50 of 50 evidence file whose hash matches the program, counts the run against the budget, saves the response, and writes the qualification on success. After an ambiguous error it reports and you stop: a second attempt could be billed twice.
7. **Calibrate.** If the stand disagrees with the twin, fix the twin from the stand telemetry before any further run.

## Result

End with a short report: what is qualified (with the evidence file paths), what is unproven, the launch inputs the executor needs (blueprint id, program file, azimuth, propellant per stage, payload mass, departure window and `tof_hours`), and stand runs used.
