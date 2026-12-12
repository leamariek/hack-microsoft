# Star Fleet: Space Race ground segment

Reading map for every person and agent working here. Read the part for your job, then the docs it names.

## State (2026-12-12)

- Company: Star Fleet, home pad `earth_spaceport_america` (lat 32.99, elevation 1401 m, azimuth corridor 40 to 180 deg).
- Assets: $4.0M cash, one dry `asm_starter_lifter_1` (blueprint `bp_starter_lifter_mk1`: Stage 1 methalox 410 t, Stage 2 hydrolox 110 t).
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

Test-stand budget per job: ascent 15 flight runs, booster 12 flight runs, payload 8 autonomy runs. The stand allows 2 concurrent runs per team; on `429` wait and retry, on any other ambiguous error do not retry.

Each job ends with a `REPORT.md` in its folder: what passed (with the stand's response saved as JSON beside it), what is unproven, and the exact inputs the lead needs to launch.

## Strategy

See `PLAN.md`.
