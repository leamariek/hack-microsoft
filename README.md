# Star Fleet: Space Race ground segment

Reading map for every person and agent working here. Read the part for your job, then the docs it names.

## State (2026-12-12, 12:55 PST, tick about 2700): read this first

- Fleet: zero. All six assemblies at `leo_return` were lost between ticks 1680 and 1743 (debris plus failed upkeep). Income is 0 per tick, cash about $3.14M, rank about 48 of 63. The bullets under "Earlier state" describe the time before the loss.
- Agent swarm: `agents/swarm/` runs in tmux session `fleet`, window `swarm` (sentinel, post-mortem, treasurer, mission planner, flight software). Agents call Claude Fable 5.2, write typed decisions to `agents/swarm/swarm.db`, and never send a game action. `agents/swarm/guard.py` enforces `policy.json` and `qualified.json`. Tests: `python3 -m unittest agents/swarm/test_swarm.py`. Stop it with `touch agents/swarm/STOP`.
- Policy (Lea): no LEO node, collision risk at most 6%, spend cap $1.2M, cash floor $1.5M, 10 stand runs, no credit. A mission needs a stand-qualified vehicle and an onboard program that passed the autonomy stand in `kessler_debris` and `orbital_conjunction`.
- Status page: `python3 ground/status.py --port 1212`, then `http://localhost:1212/status` (section `swarm` holds the decision log). Window `status` in tmux serves it.
- Next: qualify the 3-stage vehicle from `astro/highorbit/vehicle_specs.json` for `meo_ring` or `geo_ring` (beamed energy, the market is nearly empty), teach `ground/cycle.py` to execute orders from `agents/swarm/orders/`, then Azure.
- Keys: `ANTHROPIC_API_KEY` belongs in `.env` (gitignored). The swarm also reads it from the tmux session environment.
- Ingestor fix 12:31 PST: the HTTP stream stopped sending `stream_epoch`, the ingestor now keeps the epoch from the WebSocket hello. Rows stored under epoch 0 between ticks 1951 and 2191 belong to epoch 8.

## Earlier state (before the loss)

- Company: Star Fleet, home pad `earth_spaceport_america` (lat 32.99, elevation 1401 m, azimuth corridor 40 to 180 deg).
- At tick 1530: cash $3.26M, score $3.77M (rank 38 of 52), leader $21.96M. Income about $2,175 per tick, no running cost. Live numbers: `python3 finance/track.py` (free).
- In orbit at `leo_return`: `compute_sat_1_leo` (asm-37471), `mixed_sat_1_leo` (asm-37548), `beam_sat_1_leo` (asm-37728), `repair_tender_1_leo` (asm-37837, fabricator), about 30 t structural parts. No rocket on the pad: each launch builds a Starter Lifter (`bp_starter_lifter_mk1`, $185,153) and scraps the stage at deploy.
- Proven launch recipe (five flights): receipts in `ground/match.db`, ticks 1419 to 1434; fuel 415 t LOX, 91 t LCH4, 16 t LH2; `ascent_v1` (gnc-37417); azimuth 47.72; cargo cap 13.5 t.
- Running in tmux session `fleet` (outside any Claude session): window `ingestor` (`ground/ingestor.py`), window `keeper` (`ops/keeper.py`, repairs any satellite below 0.90 health; `touch ops/STOP` halts it). Check with `tmux attach -t fleet`.
- The gap: launches were sent by hand with `ops/send.py`. The hosts require a daemon. `ground/cycle.py` (launch-cycle daemon, unreviewed) and the reviewed-no-go `ground/runner.py` are the starting points; findings in `ground/REPORT.md`.
- Unreviewed agent output from the interrupted workflow 3: `flight/heavy/`, `flight/booster/booster_v2.py`, `astro/highorbit/`, `astro/factory/`, `intel/`, `agents/durable/` (has a REPORT.md). Martin's code: `martin/` (debris monitor, `powersat_v2.py`).
- Not done: Azure deploy (`az login` is Lea's), `/status` endpoint for the 3 PM judging, Durable token in `.env`.
- Match server: `https://space-race.durableintel.com`, 2.5 s per tick, 10,080 ticks total.
- Azimuth to `leo_return` (51.64 deg): `sin(az) = cos(51.64) / cos(32.99)`, about 47.7 deg.

## Docs (`spacerace-docs/`, local copies of the server's ICDs)

| File | Read it for |
|---|---|
| `SKILL.md` | Architecture mandate, the five subsystems |
| `protocol.md` | Auth, WebSocket stream, packet schemas, rate limits, errors |
| `physics.md` | Exact RK4 flight equations, atmosphere, success envelopes, Lambert, thermal, NEV |
| `flight-vm.md` | Python-subset grammar, `telem` keys, command dicts, HITL stand fields and billing |
| `actions.md` | All 48 actions, caps, vehicle and blueprint schemas, markets |
| `catalog.json` | Spaceports, nodes and orbital elements, modules, recipes, prices (snapshot; refetch `/v1/catalog` for live prices) |

## Code

| Folder | Owner | Contents |
|---|---|---|
| `ground/` | Lea | `env.py` (settings from `.env`), `ingestor.py` (stream to SQLite `ground/match.db`), client, control daemon, status endpoint |
| `flight/` | Martin | Local RK4 twin, onboard `step` and `step_site` programs, VM linter, dispersion tests |
| `astro/` | shared | Kepler propagator, Lambert and porkchop solver, mission economics |
| `agents/` | shared | Strategic layer on top of our own database |

## Rules for this repo

- Settings and the team token come from `ground/env.py`; never print, log or commit the token.
- Spending rules for the simulation: HITL stand runs are allowed after a local pass (flight $2,000, autonomy $750). Fuel purchases, builds, launches, credit draws and market orders are sent only by the lead session or the control daemon it approved.
- Every `POST /v1/company/actions` carries a deterministic `idempotency_key`. Never retry a test-stand call after an ambiguous transport error.
- The ingestor is the only stream reader; everything else reads `ground/match.db`.
- No em-dashes in prose or comments. No `git push`.

- `GET /v1/company/telemetry` and `/v1/company/state` are metered (about $220 per extra pull): never call them from code. Read `ground/match.db` or the docs snapshot.
- Tools: run Python with `python3` or `uv run --with <pkg>`; the `sqlite3` CLI is not installed (use Python's module); do not read or print `.env`; do not commit.
- Stay inside your own folder (see Jobs). Parallel agents share this checkout.

## Mission 1 (decided by the lead)

Put one compute satellite into `leo_return` on the Starter Lifter as early as possible, then repeat. Economics: `astro/BREAKEVEN.md` (each tick of delay costs about $1,700, a test-stand run costs $2,000, so qualify on the stand early instead of polishing locally).

- Rocket: `spacerace-docs/starter_lifter.json` (cargo cap 13.5 t, fairing 4.8 m by 12.5 m, max Q 54 kPa, Stage 1 reusable).
- Satellite baseline: `frame_orbital`, 1 `compute_cluster` (180 kW draw, 176 kW heat), 3 `solar_array` (120 kW each, LEO is sunlit about 66%), 2 `radiator`, 1 `battery_bank`: 11.9 t. Open questions: power and heat balance in LEO, whether 13.5 t allows a better mix, what makes the cluster earn (no recipe exists for compute).
- Exact action and field schemas: `spacerace-docs/schema.json` and `actions.md`.

## Jobs

| Job | Folder | Owns |
|---|---|---|
| ascent | `flight/ascent/` | Local RK4 twin, `ascent_v1.py` onboard program, test-stand evidence |
| booster | `flight/booster/` | `booster_v1.py` landing program, own minimal twin, test-stand evidence |
| payload | `payload/` | Satellite blueprint, `step_site` program, `mission1.json` action sequence, autonomy-stand evidence |
| ground | `ground/` (not `env.py`, `ingestor.py`) | API client, mission runner, control daemon, `/status` endpoint |

Phase 2 jobs (design and code only, no test-stand runs, no actions sent):

| Job | Folder | Owns |
|---|---|---|
| power | `payload/power/` | Beamed-energy satellite (`solar_power_transmitter`): blueprint, `step_site` program, action sequence, break-even |
| astro | `astro/solver/` | Kepler propagator from catalog orbital elements, Lambert and porkchop solver returning departure tick and `tof_hours` |
| mining | `astro/mining/` | Mining mission study: best target and commodity, vehicle and payload design, full action chain to Earth sale, break-even against ticks left |

Phase 2 facts: beamed energy and rare metals have zero world supply so far (`/v1/market/macro` is live and free). Rare metals and the 680,000 USD refined-rare RFP (`spacerace-docs/rfps.json`) need physical return to Earth. `astro/breakeven.py` shows the break-even style to follow.

## Phase 3 (tick 1185): scale up

Flown so far, by hand with `ops/send.py` (one batch per call, prints receipts): `compute_sat_1_leo` (asm-37471) and `mixed_sat_1_leo` (asm-37548, blueprint `mixed_sat_mk1`: 1 transmitter, 1 cluster, 2 radiators, 2 solar arrays, 12.9 t) at `leo_return`, both on `ascent_v1` (proven, `flight/ascent/`) with autonomy `compute_sat_autonomy_v4` (`payload/step_site_v4.py`). Income about 2,460 USD per tick. Live facts learned:

- The server rolled the world back once (stream epoch 6 to 7, ticks replayed from 937). Anything sent around a rollback can land in the wrong state: check the epoch and the asset's node before every step.
- A blueprint with two `solar_power_transmitter` is refused on Earth (needs an orbital shipyard plus refined_rare and zero_g_semiconductors); one transmitter is accepted. One transmitter in LEO measured about 350 USD per tick, one cluster about 1,050.
- Both spent upper stages left at `leo_return` overheated, went uncontrolled and shattered (ticks 1121 and 1164), adding 27 t of debris. Satellite health fell from 0.98 to 0.82 in 75 ticks. Attitude dodges do work without a thruster. A spent stage must be scrapped or moved right after deploy.
- Booster landing (`flight/booster/booster_v1.py`) fails from the real separation state: 51 km, 2,650 m/s, 34 t fuel (`flight/ascent/stand_runs/combined_nominal.json`).
- Review findings on the ground runner: `ground/REVIEW.md` if present, else the list in `ground/REPORT.md`; the runner must not fly until they are fixed.
- Leader Banjo Aeronautics shows 5.3M USD of off-Earth asset value with no revenue; Bluehats has 8 recovered boosters and a vacuum shipyard.
- An unused kit `beam_sat_1` (kit-37517, 7.8 t, 1 transmitter and 1 radiator) sits at the home pad. Cash about 3.3M USD.

| Job | Folder | Owns | Stand budget |
|---|---|---|---|
| heavy | `flight/heavy/` | Bigger launch vehicle via `design_parametric_vehicle` and its qualified ascent program | 12 flight runs |
| booster2 | `flight/booster/` | Landing that works from the real separation state, proven on a combined ascent run (may retune `SEPFUEL` in a copy of the ascent program) | 12 flight runs |
| auto | `ground/` | Fix the review findings; rollback guard; launch-cycle daemon that repeats build, fuel, launch, deploy, bind, scrap stage | none |
| survive | `payload/survive/` | Why satellite health is falling and the cheapest way to stop and repair it; autonomy v5; stage disposal rule | 6 autonomy runs |
| highorbit | `astro/highorbit/` | Delivery of satellites to `meo_ring` or `geo_ring` (direct, tug or refuel), with tof from `astro/solver/` | none |
| factory | `astro/factory/` | Orbital shipyard plan: what unlocks multi-transmitter satellites, bill of materials, cost, break-even | none |
| intel | `intel/` | What the top teams are doing, from public endpoints only (leaderboard, listings, orderbook, comms, rfps, catalog), and what we should copy | none |
| durable | `agents/durable/` | How to use the Durable Intelligence partner API for our long-running jobs: read the public starter repo `github.com/rjygraham/Systems-of-Intelligence` and durableintel.com, propose the smallest useful integration; the token is not available yet | none |

Phase 3 jobs send no actions except stand runs within budget; the lead flies.

Test-stand budget per job: ascent 15 flight runs, booster 12 flight runs, payload 8 autonomy runs. The stand allows 2 concurrent runs per team; on `429` wait and retry, on any other ambiguous error do not retry.

Each job ends with a `REPORT.md` in its folder: what passed (with the stand's response saved as JSON beside it), what is unproven, and the exact inputs the lead needs to launch.

## Strategy

See `PLAN.md`.
