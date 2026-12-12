# Space Race ground segment

Two pieces so far: a stream ingestor and a local ascent simulator for the Starter Lifter Mk-I.
Python 3.11+; `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.

Credentials live in `.env` (gitignored): `SPACERACE_API_TOKEN` and `SPACERACE_API_URL`
(the match server URL posted in Discord).

## Ascent simulator (no server needed)

| File | What it is |
|---|---|
| `sim/physics.py` | 0.5 s polar RK4 twin, checked line by line against /docs/physics v18.4 section 4: elevation-shifted atmosphere with tau taper, jet stream and live shear, air-relative Q/AoA, fairing drag (unfaired f = 2.8, 16 m^2), nozzle backpressure, 0.32 throttle floor, Max-Q / aero-load / heating / 13 g limits, explicit-SECO orbit test. Also `fly_booster_landing` (1.15 Cd recovery drag, 72 kPa, 14.5 g, 3.5 m/s touchdown, RTLS/ASDS zones). `starter_lifter()` and `spaceport_america()` carry the live blueprint and pad values. |
| `flight_sw/ascent_v1.py` | VM-subset ascent: pitch kick at 80 m/s, ground-relative gravity turn, Max-Q throttle bucket, 6 g cap, upper-stage guidance to a 230 km apoapsis, vis-viva SECO at periapsis >= 170 km. Burns Stage 1 dry (no recovery). |
| `flight_sw/ascent_v2.py` | Same as v1 but keeps 35 t in Stage 1 at separation so `booster_landing_v1` can recover it. |
| `flight_sw/booster_landing_v1.py` | Stage 1 ASDS recovery: explicit retrograde pitch, Q-limiting entry burn (earlier for heavy boosters and steep returns), suicide burn that holds 2 m/s for the last 5 m, smooth drift nulling when slow. |
| `tools/lint_vm.py` | grammar check before anything goes to the server |
| `tools/sweep.py` | flies seeds across the published dispersions; defaults to our pad and real vehicle; `--matrix` prints the az x payload x shear table |
| `tools/payload.py` | prints the upload action or the HITL body as JSON (pad, az 47.72, payload, optional `booster_script`); sends nothing |

```bash
.venv/bin/python -m tests.test_twin                                     # PASS lines, ~10 s
.venv/bin/python tools/lint_vm.py flight_sw/ascent_v1.py step
.venv/bin/python tools/sweep.py flight_sw/ascent_v1.py                  # 200 seeds, Spaceport America -> leo_return
.venv/bin/python tools/sweep.py flight_sw/ascent_v1.py --matrix         # 24 cases x 200 seeds, ~35 s
.venv/bin/python tools/sweep.py flight_sw/ascent_v1.py --az 90 --payload 13.5 --shear 52
```

Vehicle and pad (live values, 2026-12-12): bp_starter_lifter_mk1 dry 47.443 t = S1 31.627 t +
S2 9.989 t (both equal the spec dry-mass floor) + fairing 1.615 t + 4.212 t bus/frame remainder,
which the twin carries to orbit with Stage 2 (`extra_mass_t`, sweepable). Max-Q limit 54 kPa.
Pad earth_spaceport_america: lat 32.99, 1,401 m, corridor 40..180 deg, live shear about 6 m/s.
leo_return (51.64 deg) azimuths: 47.72 (NE) or 132.28 (SE); due east 90 gives about 33 deg.

Sweep results on 2026-12-12, 200 seeds per case, az 47.7 / 132.3 / 90 x payload 0 / 13.5 t x
shear 0 / 6 / 30 / 52 m/s: ascent_v1 24/24 cases at 200/200. Lowest S2 propellant left 14.8 t
(empty) and 4.6 t (13.5 t payload, 52 m/s); Max-Q at most 24.1 kPa; load at most 5.3 g.
ascent_v2 is also 24/24 at 200/200 but leaves only 1.5 t at 13.5 t payload, so use it for light
payloads. Booster: v2 separation states land 300/300 locally (470..606 km downrange, Q <= 49 kPa,
<= 7.4 g); standalone stand start lands 50/50 with >= 20 t of fuel, fewer below that.

Assumptions still to confirm against the first HITL run (marked `ASSUMPTION` in the code):
axial load = (thrust - axial drag) / m (booster: |thrust + drag| / m); the separation step is an
unpowered 0.5 s coast; the bus remainder rides with Stage 2; `rot_vel_ms` is the azimuth-projected
v_rot; `heat_flux_wm2` and `aoa_deg` definitions; the standalone booster stand's start fuel;
touchdown judged at the first step with alt <= 0.

## Stream ingestor

```bash
.venv/bin/python -m ingestor.ingest          # runs until Ctrl-C, writes data/stream.db
.venv/bin/python -m ingestor.query status    # or receipts | flights | events | weather | fills | log
.venv/bin/python -m tests.test_ingestor      # offline test against a mock server
```

Stores every packet keyed by `(stream_epoch, seq)` with the cursor advanced in the same
transaction, backfills over HTTP on seq gaps and `stream_lagged`, resumes with `after_seq` on
reconnect (0.5/1/2/5 s backoff, fresh ticket each time), and on an epoch reset keeps the old
epoch's rows, takes one compact cold-recovery snapshot (rate-limited to stay in the free quota)
and replays the new epoch from 0. Views: `v_pulses`, `v_receipts`, `v_flights`, `v_events`,
`v_fills`, `v_geoscan_cells`.

## Client, daemon and first-orbit mission

| File | What it is |
|---|---|
| `client/api.py` | HTTP client: Bearer + gzip + `X-Spacerace-Source: daemon`; retries 0.35/0.8/1.6 s on 429/502/503/504/reset only for GETs, ws-ticket and keyed action batches; never retries keyless actions or test-stand posts (raises `AmbiguousSubmit` on a transport error); honours `Retry-After`; refuses metered `/v1/company/telemetry` and `/state`; read-only unless built with `allow_writes=True` |
| `client/actions.py` | builders validated against `spacerace-docs/schema.json` (unknown field, kind or enum raises `SchemaError`); `idem_key(intent, stable_id)` |
| `daemon/ledger.py` | `data/control.db`: `intents`, `receipts_seen`, `market_ticks`, `missions`, `daemon_cursor` |
| `daemon/missions.py` | first-orbit state machine + propellant cost estimate (catalog mid x 1.07 x AMM integral) |
| `daemon/run.py` | 1-tick loop over `data/stream.db` (opened read-only) |
| `daemon/market_watch.py` | every 8 ticks: macro, orderbook, rfps, listings, leaderboard into `market_ticks` |
| `missions/first_orbit.json` | mission config (propellant split, flight software path, shear limit, destination, azimuth) |

```bash
.venv/bin/python -m daemon.run                                   # DRY-RUN: prints plan + cost, sends nothing
.venv/bin/python -m daemon.run --live --max-spend-usd 120000     # sends; holds any step that would exceed the ceiling
.venv/bin/python -m daemon.run --live --max-spend-usd 125000 --allow-test-stand   # also lets the mission pay for HITL runs
.venv/bin/python -m tests.test_client && .venv/bin/python -m tests.test_daemon
```

Flags: `--live` enables POSTs (refused without `--max-spend-usd`). `--max-spend-usd` caps the summed
estimated cost of intents first sent by this process; a step that would cross it is held whole, and
a kill switch stops sending if stream cash falls by more than 1.5x the ceiling during the run.
`--allow-test-stand` is needed (with `--live`) before the optional `qualify` step can post a $2,000
flight stand run. `--cash-floor-usd` (default 500k) holds sends that would cross it and alerts.
`--no-market` turns the slow loop off. Alerts go to stderr and `logs/alerts.log`.

Restart is safe: intents and mission step live in `control.db`; keys are `<mission>-<step>-a<attempt>`,
so a resend after a crash is deduplicated by the server. To fly the mission again after a halt,
bump `attempt` in the config (new keys) or delete the mission row.
Receipts carry no key, so matching uses: receipt seq after the send, the action kind's words (and
commodity / assembly / node) in the summary, then FIFO; equal-score ties are recorded in
`intents.match_note`, and receipts from actions sent by anyone else are logged in `receipts_seen`.

## Debris monitor, advisor and onboard guard

See `debris/README_FOR_LEA.md`. `python -m debris.monitor` (free GET /v1/catalog every 4 ticks into
`data/debris.db`, alerts in `logs/debris_alerts.log`), `python -m debris.advisor --assembly <id>`
(safer nodes + `launch_transit` JSON, sends nothing), `site_sw/debris_guard.py` (generic evade +
repair step_site), `site_sw/powersat_v2.py` (powersat_v1 + guard), `python -m debris.site_actions`
(prints upload/bind/test-stand bodies), `python -m tests.test_debris` (offline).

## Ops portal (`portal/`)

Read-only monitoring page for Martin and Lea: fleet health, wear between repairs, repair parts,
replace-vs-repair, coolant leaks, component and launch risk, weather, debris, money. It reads only
`data/stream.db` and `data/debris.db` (mode=ro) plus the static docs; it never calls the game server.

```bash
.venv/bin/python -m tests.test_portal                                    # PASS lines
PYTHONPATH=. .venv/bin/python -m portal.analysis                         # verdicts in the terminal
PYTHONPATH=. .venv/bin/python -m portal.publish --once --out portal/public/state.json
tmux new-session -d -s sr-portal 'PYTHONPATH=. .venv/bin/python -m portal.publish --out portal/public/state.json'
tmux new-session -d -s portal-web 'cd portal/public && python3 -m http.server 8790 --bind 127.0.0.1'
open http://127.0.0.1:8790/
.venv/bin/python portal/shoot.py http://127.0.0.1:8790/ portal/shots    # headless screenshots, 1280x900 and 390x844
```

Vercel: `portal/deploy.sh` (needs `npx vercel login` first; creates project spacerace-ops, sets
SITE_PASSWORD and PUBLISH_SECRET, Blob store, deploys). Then publish with
`PYTHONPATH=. .venv/bin/python -m portal.publish --vercel https://<deployment-url>`.
The twin Monte Carlo result is cached in `portal/cache/` and reruns only when the twin, the flight
script, analysis.py or the coarse wind distribution changes.
