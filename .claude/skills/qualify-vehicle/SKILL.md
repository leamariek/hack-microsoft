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

1. **Current spec.** Fetch `/SKILL.md` from the match server and diff it against `spacerace-docs/live/SKILL.md`. Pass: every telemetry key the program reads exists, and it reads each with `telem.get(key, default)`.
2. **Vehicle.** Prefer a blueprint already registered for this company. Otherwise write the `design_parametric_vehicle` action to `agents/swarm/orders/blueprint-request.json` and stop: the executor sends it.
3. **Ascent program.** Staging for every stage that burns during ascent and an explicit `throttle: 0.0` cutoff. Pass: `python3 martin/tools/lint_vm.py <program> step` prints `OK`.
4. **Local twin.** Nominal plus 50 seeds from the company's own pad (latitude, elevation, azimuth). Pass: 50 of 50 reach orbit. Save `agents/swarm/evidence/<blueprint>-seeds.json` with `program_sha256`, `seeds`, `passed`, `min_leftover_t`.
5. **Transfer budget.** Use the server's measured cost (`README.md`, What the swarm has learned), never our solver alone. Pass: tank propellant at arrival covers the transfer with margin, or the mission states where the shortfall comes from.
6. **Paid stand, right before the launch.** `python3 agents/swarm/stand.py flight --blueprint <bp> --program <file> --azimuth <deg> --payload-t <t> --evidence <seeds.json> --qualifies <node>`. A pass from before a server change does not count. After an ambiguous error, stop: a retry could be billed twice.
7. **Calibrate.** If the stand disagrees with the twin, fix the twin before any further run.

## Result

End with a short report: what is qualified (with the evidence file paths), what is unproven, the launch inputs the executor needs (blueprint id, program file, azimuth, propellant per stage, payload mass, departure window and `tof_hours`), and stand runs used.
