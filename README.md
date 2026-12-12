# Star Fleet: Space Race ground segment

Reading map for every person and agent working here. Live numbers: `python3 finance/track.py` (free). Live agents: `http://localhost:1212/status`.

## Now

| | |
|---|---|
| Company | Star Fleet, home pad `earth_spaceport_america` (lat 32.99, elevation 1401 m, azimuth corridor 40 to 180 deg) |
| Match | `https://space-race.durableintel.com`, 2.5 s per tick, 10,080 ticks |
| Fleet | none in orbit, income 0 per tick |
| Goal | earning hardware outside LEO: beamed energy at `meo_ring` or `geo_ring` |
| Blocker | no vehicle is qualified beyond `leo_return` |

## Next, in order

1. Qualify the 3-stage vehicle in `astro/highorbit/vehicle_specs.json`: local twin, 50 dispersion seeds saved as a file, then the paid flight stand.
2. Pass the autonomy stand in `kessler_debris` and `orbital_conjunction` with the satellite's onboard program, and record it in `agents/swarm/qualified.json`.
3. Make `ground/cycle.py` execute the orders the guard writes to `agents/swarm/orders/`.
4. Move the services to Azure with one replica.

## What runs (tmux session `fleet`)

| Window | Process | Job |
|---|---|---|
| `ingestor` | `ground/ingestor.py` | The only stream reader. Stores every packet in `ground/match.db`, keyed by `(stream_epoch, seq)` |
| `swarm` | `agents/swarm/swarm.py run` | The direction agents decide on triggers from our database. Stop: `touch agents/swarm/STOP` |
| `status` | `ground/status.py --port 1212` | Read-only status with the swarm's decision log |

## Agent team (`agents/swarm/`)

Agents propose, the guard enforces, the executor sends. No agent sends a game action.

| Layer | Agent | Model | Trigger | Output |
|---|---|---|---|---|
| Direction | Sentinel | Fable 5.2 | every 40 ticks | go, hold or no-go per orbital node, market note |
| Direction | Post-mortem | Fable 5.2 | new loss events | cause, timeline, rule changes |
| Direction | Treasurer | Fable 5.2 | every 100 ticks | spend verdict inside the envelope |
| Direction | Mission planner | Fable 5.2 | sentinel and treasurer current | mission order or hold |
| Engineering | Flight software | Opus 5.5, Claude Code subagent | planner needs a qualification | qualified vehicle with evidence |
| Operations | Steward, one per asset | Sonnet 5.5 | first sight, state change, fault, heartbeat | policy, repair or autonomy proposal for its own asset |

- `guard.py`: deterministic checks against `policy.json` and `qualified.json`. Accepted orders land in `orders/`.
- `llm.py`: one Claude call per decision with a JSON schema. Without credentials each agent falls back to its rule and says so.
- `store.py`: decision log in `swarm.db`. One key decides once.
- `pool.py`: the steward pool. Hundreds of stewards in one process, 20 model calls at a time. Switch on with `SWARM_STEWARDS=1`.
- `durable.py`: every mission, asset and agent decision is a journaled workflow in `journal.db`. A mission step completes only on its receipt, and an agent decision runs exactly once across restarts.
- Flight-software agent: `.claude/agents/flight-software.md` with the skill `.claude/skills/qualify-vehicle/`, started headless by `fs_runner.py` when `SWARM_AGENT_EFFORT` is set. Its only paid call is `stand.py`, which enforces the stand budget and writes `qualified.json`.
- Tests: `python3 -m unittest agents/swarm/test_swarm.py` (guard envelope, policy lock, steward authority, exactly-once decisions, receipt-only mission steps).

## Durable Intelligence

The whole Durable integration is the MCP server `spacerace` at `https://space-race.durableintel.com/mcp` (connected, local scope of this project). Claude Code sessions and subagents started in this folder use it to read specs, the catalog and our state. It is for development and inspection: live operations run from our services.

## Policy (Lea's envelope, `agents/swarm/policy.json`)

| Rule | Value |
|---|---|
| LEO nodes | forbidden as a destination |
| Collision risk at the destination | at most 6%, locked, only Lea changes it |
| Spend cap | $1.2M |
| Cash floor | $1.5M |
| Paid stand runs | 10 |
| Credit draw | never |
| Vehicle | stand-qualified for the destination |
| Onboard program | passed the autonomy stand in `kessler_debris` and `orbital_conjunction` |

## Flight facts that hold

- Launch recipe to `leo_return` on `bp_starter_lifter_mk1` ($185,153): 415 t LOX, 91 t LCH4, 16 t LH2, program `ascent_v1` (gnc-37417), azimuth 47.72 (`sin(az) = cos(51.64) / cos(32.99)`), cargo cap 13.5 t. Receipts: `ground/match.db`, ticks 1419 to 1434.
- Every Earth launch arrives at a LEO node. A payload bound for higher orbit leaves LEO in the same deploy window.
- An orbital transfer is a `launch_transit` with an explicit `tof_hours`. The server takes its propellant from our inventory at the departure node, never from the stage's own tanks: propellant for the transfer must arrive at the node as cargo. A refused attempt is free and its receipt states the need.
- Measured at `leo_return` for the M3's third stage (ticks 3787 to 3827): to `geo_ring` with one 7.8 t kit, 18 to 21 t of LOX at `tof_hours` 16 or more in mode `low_energy`, 39 t at 5.27 h. Without the kit 12 t. The LH2 share is not yet known.
- A spent stage is scrapped or moved right after deploy: an unmanaged stage overheats and shatters.
- Every off-Earth assembly gets a bound `step_site` program that handles its own faults (coolant loop, conjunction evasion). Repairs in orbit need avionics in stock.
- A blueprint with two `solar_power_transmitter` is refused on Earth. One is accepted.
- Booster landing does not work from the real separation state (51 km, 2,650 m/s, 34 t fuel).
- A stream epoch change is a server rollback: check the epoch and the asset's node before every step.

## Code

| Folder | Contents |
|---|---|
| `ground/` | `env.py` (settings from `.env`), ingestor, API client, `cycle.py` launch-cycle daemon, status endpoint |
| `agents/swarm/` | The agent swarm |
| `agents/durable/` | Workflow journal that advances only on receipts, failure analysis |
| `flight/ascent/` | Local RK4 twin, `ascent_v1.py`, VM linter, dispersion sweep, stand evidence |
| `flight/heavy/`, `astro/highorbit/` | Custom vehicle and delivery studies for MEO and GEO (numbers unreviewed) |
| `astro/solver/` | Kepler propagator, Lambert and porkchop solver (`tof_hours`) |
| `payload/` | Satellite blueprints and `step_site` programs |
| `martin/` | Martin's ground segment, debris monitor, `powersat_v2.py` |
| `finance/`, `ops/` | Ledger, `keeper.py` (repairs satellites below 0.90 health), `send.py` |

## Docs (`spacerace-docs/`, local copies of the server's ICDs)

| File | Read it for |
|---|---|
| `SKILL.md` | Architecture mandate, the five subsystems |
| `protocol.md` | Auth, WebSocket stream, packet schemas, rate limits, errors |
| `physics.md` | RK4 flight equations, atmosphere, success envelopes, Lambert, thermal, NEV |
| `flight-vm.md` | Python-subset grammar, `telem` keys, command dicts, stand fields and billing |
| `actions.md` | All 48 actions, caps, vehicle and blueprint schemas, markets |
| `catalog.json` | Spaceports, nodes, modules, recipes, prices (snapshot: `/v1/catalog` is live and free) |

## Rules for this repo

- Settings and keys come from `.env` through `ground/env.py`. Never print, log or commit a token or key.
- Live operations run from our services, never from a chat loop. The hosted `/mcp` endpoint is for development only.
- Every `POST /v1/company/actions` carries a deterministic `idempotency_key`. HTTP 200 means queued: only the `action_receipt` counts.
- Lint and pass the local twin before a paid stand run (flight $2,000, autonomy $750). Never retry a stand call after an ambiguous transport error.
- `GET /v1/company/telemetry` and `/v1/company/state` are metered: never call them from code. Read `ground/match.db`.
- Run Python with `python3` or `uv run --with <pkg>`. The `sqlite3` CLI is not installed: use Python's module.
- No em-dashes in prose or comments. Pushing is Lea's action.
