# Debris tools: quick guide

Everything here runs from the repo folder with `.venv/bin/python`. Nothing in this folder sends
actions or pays for anything. The monitor only makes free GETs (`/v1/catalog`, `/v1/health`).
Credentials come from `.env` (`SPACERACE_API_URL`, `SPACERACE_API_TOKEN`).

## What each file does

| File | What it does |
|---|---|
| `debris/monitor.py` | Pulls the public catalog every 4 ticks (10 s at 2.5 s per tick) and stores debris tonnage, collision risk and every impact in `data/debris.db`. Reads where our assemblies are from `data/stream.db` (read-only, filled by the ingestor). Alerts go to the terminal and `logs/debris_alerts.log`, one line each, never repeated. |
| `debris/advisor.py` | For one assembly: lists safer nodes, the delta-v, the tick to send at, `tof_hours`, and the exact `launch_transit` JSON. Says plainly when the assembly cannot move itself and what else to do. |
| `site_sw/debris_guard.py` | Onboard program for any satellite. Evades when collision risk is 35 % or more, or when debris jumps by more than 2 t between ticks (a new collision nearby), keeps evading 3 more ticks, and asks for `auto_repair` on a fault or health below 0.8. |
| `site_sw/powersat_v2.py` | The power-satellite program (v1 thermal, coolant, SEL, storm logic) with the debris guard merged in. Use this one for power satellites. |
| `debris/site_actions.py` | Prints the upload, bind and test-stand JSON bodies for a site program file. Prints only. |
| `tests/test_debris.py` | Offline tests (no network). |

## Commands

```bash
.venv/bin/python -m ingestor.ingest                    # must be running for "our assemblies" (separate terminal)
.venv/bin/python -m debris.monitor                     # runs until Ctrl-C; safe to stop and restart
.venv/bin/python -m debris.monitor --once              # one pull + ranked table of orbital nodes
.venv/bin/python -m debris.monitor --risk-alert 40 --rise-t 2 --every-ticks 8
.venv/bin/python -m debris.advisor --assembly asm-37471 --dry-mass-t 6 --isp 455
.venv/bin/python -m debris.advisor --assembly asm-37471 --prop-t 3 --dry-mass-t 6 --isp 455 --max-risk 10
.venv/bin/python -m debris.site_actions --file site_sw/powersat_v2.py --name powersat_v2 --assembly asm-37548
.venv/bin/python -m tests.test_debris                  # expect ALL PASS
```

Advisor notes: send the printed `launch_transit` at the printed depart tick, because the server
computes the transfer at the tick the action runs. The dry mass and Isp of each assembly are not
in the stream, so give them with `--dry-mass-t` and `--isp`; without them the advisor cannot say
whether the propellant is enough. Propellant on board defaults to `fuel_t` from the stream.

## Binding a program to a satellite

Two actions, in this order (POST `/v1/company/actions`). `source` is the whole text of the file.
`debris/site_actions.py` prints both bodies ready to paste.

```json
{"actions": [{"kind": "upload_site_autonomy", "name": "debris_guard_v1", "source": "<contents of site_sw/debris_guard.py>"}],
 "idempotency_key": "upload-debris_guard_v1"}
```

```json
{"actions": [{"kind": "bind_site_autonomy", "assembly_id": "asm-37471", "program_id": "<edge-* id from the upload receipt, or debris_guard_v1>"}],
 "idempotency_key": "bind-debris_guard_v1-asm-37471"}
```

Which file to bind:
- Power satellites: `site_sw/powersat_v2.py`.
- Anything else: `site_sw/debris_guard.py` only handles debris and repair. It does **not** manage
  temperature, coolant loops or latch-ups. An assembly that needs thermal control should get a
  program that does both. Our Starter Lifter was lost this way on 12 Dec: thermal runaway at tick
  1100, then it drifted uncontrolled and shattered in a collision at leo_return at tick 1121.

Settings (threshold 35 %, jump 2 t, hold 3 ticks, `dg_lower_duty` off) are defaults in the code.
The docs give no action that writes a program's memory from the ground, so to change one, edit
the default in the file and upload it again under a new name.

## What we do not know

- **What an evasion costs** (propellant, power, health, lost production). Not in the docs.
- **The real chance of being hit per tick** at a given `collision_risk_pct`. Not in the docs.
- The monitor learns what it can: impacts per 100 ticks per node, and a hit rate for our own
  assemblies (from impacts and from stream events that name one of ours). The samples are tiny,
  so treat those numbers as rough. The guard also keeps counters in memory comparing health loss
  while evading and while not evading, but we do not know if the ground can read a program's memory.
- Whether the server treats a missing `duty_cycle` as "keep the last value". The guard leaves duty
  alone unless `dg_lower_duty` is on.
- The op count per tick is estimated offline (about 930 ops against the 2,400 limit), not measured on the server.

## Before relying on it: one test-stand run

Recommended: one $750 autonomy stand run with the `kessler_debris` scenario. It shows what the
server does with `evade_conjunction`. Compile errors cost nothing. The request body is
POST `/v1/company/test-stand/autonomy`:

```json
{"code": "<contents of site_sw/debris_guard.py or powersat_v2.py>", "scenario": "kessler_debris", "ticks": 72, "seed": 42}
```

`.venv/bin/python -m debris.site_actions --file site_sw/powersat_v2.py --stand` prints this body.
Nobody has run it yet.
