# Star Fleet: Space Race ground segment

Reading map for every person and agent working here. Live numbers: `python3 finance/track.py` (free). Live agents: `http://localhost:1212/status`.

## Now

| | |
|---|---|
| Company | Star Flex (`co-41923`), home pad `earth_punta_arenas` (lat -53.16, elevation 38 m, azimuth corridor 80 to 200 deg), $4.0M cash, no hardware |
| Retired | Star Fleet (`co-36951`): stage, satellite kit, metals and parts stranded at `leo_return`. Its token is no longer used |
| Match | `https://space-race.durableintel.com`, 2.5 s per tick, 10,080 ticks. The only spec is `/SKILL.md` (v18.3), copied to `spacerace-docs/live/SKILL.md` |
| Submission | Public GitHub repository and a demo video of at most 60 s, before the organizers lock submissions (`#/submit`) |
| Blocker | Nothing is stand-qualified from the new pad |

## Next, in order

1. Submit the repository and the video.
2. Decide the first mission for Star Flex from measured costs (see Flight facts): from this pad `sso_polar` is in reach at azimuth 192.7, `leo_return` only with a plane change.
3. Stand-test the exact program, vehicle, pad, azimuth and payload on the current server right before any launch.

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

## Flight facts that hold (measured on the live server)

- The spec changes during the match. Fetch `/SKILL.md` before every flight and diff it against `spacerace-docs/live/SKILL.md`. The `/docs/*` pages are gone.
- A flight program reads every telemetry field with `telem.get(key, default)`. The server dropped `body_mu_m3_s2`, and a program that indexed it was destroyed at T+0 with its rocket and cargo ($295k).
- One paid stand run ($2,000) of the exact program, vehicle, pad, azimuth and payload comes right before every launch. A pass from earlier in the day proves nothing after a server change.
- The stand tests the ascent only. The cost of an orbital transfer is known only from the server: a refused `launch_transit` states the propellant it needs (about $9 per attempt).
- A transfer burns the stage's own tank first and takes the shortfall from our inventory at the departure node. The receipt reports the shortfall in LOX.
- The server charges about 6.2 km/s from `leo_return` (51.6 deg) to `geo_ring` in mode `low_energy` with `tof_hours` of 16 or more, and far more for short flights (5.3 h: about twice the propellant). Our Lambert solver says 4.9 km/s and is not to be trusted for budgets.
- Measured need for that transfer: about 66 t of hydrolox for 23.3 t of stage, bus and one 7.8 t satellite kit. The M3 (three stages, 1,060 t) arrives with 53 t: it cannot reach GEO with a satellite.
- Propellant as cargo works: `launch_transit` with `cargo: {"lox": t, "lh2": t}` lands in our node inventory. It boils off about 0.2% per tick, and a stage without power vents about 0.1 t per tick. Propellant delivered by several tankers decays faster than it accumulates.
- Starter Lifter (`bp_starter_lifter_mk1`, $185,153 plus about $110k of fuel): 13.2 t of cargo to a 195 km orbit with `flight/ascent/ascent_v1b.py`, proven on the stand and in two flights from Spaceport America (azimuth 47.72). Fuel: 415 t LOX, 91 t LCH4, 16 t LH2.
- Every LEO and SSO node and `meo_ring` sat at 90% to 100% collision risk in the afternoon. `geo_ring` was near 3%.
- A spent stage is scrapped right after arrival: it yields metals and structural parts at the node and cannot shatter.
- A blueprint with two `solar_power_transmitter` is refused on Earth. One is accepted.
- A stream epoch change is a server rollback: check the epoch and the asset's node before every step.
- Martin's sandbox (`martin/swarm`) assumes the cheap transfer: its results do not hold.

## Code

| Folder | Contents |
|---|---|
| `ground/` | `env.py` (settings from the process environment, then `.env`), ingestor, API client, `cycle.py` mission executor, `tanker.py`, `transfer.py`, status endpoint |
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
