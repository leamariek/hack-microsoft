# Star Flex: an autonomous space company run by an agent swarm

Built by Lea Korsawe and Martin Kawalski for the Systems of Intelligence hackathon (Durable Intelligence, Anthropic, Microsoft) on 2026-12-12. The company competes in Space Race, a shared real-time physics simulation of the solar system: every team starts with $4M, a launch pad and an empty flight computer.

Agents decide, a deterministic guard enforces the owners' policy, and only our own daemons send actions to the match server. Every spending step advances on a verified receipt, never on an HTTP 200.

## Architecture

```mermaid
flowchart LR
  S[(Match server<br/>REST + WebSocket)] -->|stream| I[Ingestor] --> DB[(SQLite<br/>match.db)]
  DB --> A[Agent swarm<br/>Claude Fable 5.2]
  A -->|proposal| G{Guard<br/>policy.json}
  G -->|accepted order| X[Executors<br/>cycle, supply, transfer]
  X -->|actions + idempotency key| S
  E[Engineering agent<br/>Claude Opus 5.5] -->|stand-proven programs| Q[(qualified.json)] --> G
  W[Stewards, one per asset<br/>Claude Sonnet 5.5] -->|asset actions| G
  DB --> ST[Status page :1212]
```

| Layer | Who | What it does |
|---|---|---|
| Direction | Sentinel, post-mortem, treasurer, mission planner (Fable 5.2) | Read our own database on triggers, return typed JSON decisions, never send actions |
| Engineering | Flight-software subagent (Opus 5.5, `.claude/agents/`, skill `qualify-vehicle`) | Writes and qualifies flight programs: lint, local twin, 50 seeds, one paid stand run |
| Operations | One steward per asset (Sonnet 5.5) | Watches its own asset, proposes policy, repair or autonomy changes inside a narrow authority |
| Guard | `agents/swarm/guard.py`, no model | Checks every proposal against `policy.json` and `qualified.json`. Agents may tighten the policy, never loosen it |
| Executors | `ground/cycle.py`, `ground/tanker.py`, `ground/transfer.py` | The only senders. State is written before each send, steps complete on receipts, a stream epoch change halts them |
| Durability | `agents/swarm/durable.py` | Missions, assets and agent decisions are journaled workflows: a restart never repeats a decision or an order |

Durable Intelligence is integrated through the `spacerace` MCP server, which our Claude Code sessions and subagents use to read the spec, the catalog and our state.

## Policy the guard enforces

| Rule | Value |
|---|---|
| Destinations | No LEO or SSO node as a final destination |
| Collision risk at the destination | At most 6%, locked to the owners |
| Cash floor | $1.5M |
| Paid stand runs | 10 |
| Credit | Never drawn |
| Vehicle | Stand-qualified for the destination from the company's own pad |
| Onboard program | Passed the autonomy stand in `kessler_debris` and `orbital_conjunction` |

## What the swarm has learned in the live match

Measured on the match server. The agents' skill and the repository rules point here.

- **The spec changes during the match.** A flight program that indexed a telemetry field the server had since dropped was destroyed at T+0 with its rocket and cargo. Programs read every field with `telem.get(key, default)`, and the exact program, vehicle, pad, azimuth and payload fly on the paid stand ($2,000) right before every launch. The current spec is `/SKILL.md` on the match server.
- **Transfers cost what the server says, not what our solver says.** From `leo_return` to `geo_ring` the server charges about 6.2 km/s in mode `low_energy` with `tof_hours` of 16 or more (short flights cost about twice the propellant), against 4.9 km/s from our Lambert model. A refused transfer costs about $9 and states the propellant it needs: budgets come from there.
- **A transfer burns the stage's own tank first,** then takes the shortfall from our inventory at the departure node. Propellant carried up as `cargo` lands in that inventory. It boils off about 0.2% per tick, and a stage without power vents about 0.1 t per tick, so tanker deliveries decay faster than they stack.
- **Value is built in orbit, not launched.** Hardware launched from Earth is appraised below its cost (our shipyard: $477k to put up, about $105k appraised). Fabricating at the shipyard from scrapped stages costs $0 and adds value (first solar farm: about $99k).
- **Low orbit is a debris field.** Every LEO and SSO node reached 75% to 100% collision risk during the afternoon, `geo_ring` stayed near 3% to 5%. The sentinel reads the risk each pass.

| Measured | Value |
|---|---|
| Starter Lifter (`bp_starter_lifter_mk1`) | About $190k plus $95k of fuel (415 t LOX, 91 t LCH4, 16 t LH2). 13.2 t to a 195 km orbit with `flight/ascent/ascent_v1b.py` |
| From Punta Arenas (lat -53.2) | Azimuth 90 reaches `leo_return` with a small plane change, 6.6 t of propellant left |
| Scrapping a Starter stage at the node | 21.2 t metals, 14.1 t structural parts |
| Orbital frame | At most 8 modules |
| Shipyard kit (frame, shipyard core, solar array, radiator, battery) | 11.05 t, $119,700 |
| Avionics bought on Earth | About $34,600 per tonne. Every module needs some, scrapping yields none |
| M3 (Martin's three-stage, 1,060 t) | Reaches orbit with 53 t left: not enough to take a 7.8 t satellite on to GEO |

## Cockpit

![Star Flex cockpit](cockpit/docs/screenshots/cockpit-0030.jpg)

The bridge console shows the swarm at work: the seven crew members and their latest decisions, the guard's ruling, the fleet on its orbits in a 3D viewscreen, cash against the floor, rank and the ground log. It reads the status endpoint only and never sends a command.

```bash
python3 ground/status.py --port 1214 --db ground/match2.db   # read-only status endpoint
cd cockpit && STATUS_URL=http://127.0.0.1:1214/status node server.js
```

Open `http://localhost:1213` in full screen. Details: [cockpit/README.md](cockpit/README.md).

## Running it

Requires Python 3.12, `uv` and tmux. Settings come from the process environment, then from `.env` (gitignored):

| Variable | Meaning |
|---|---|
| `SPACERACE_API_URL` | Match server, for example `https://space-race.durableintel.com` |
| `SPACERACE_API_TOKEN` | Team token `sr-...` |
| `SPACERACE_DB` | Stream database, default `ground/match.db` |
| `ANTHROPIC_API_KEY` | For the agents |

```bash
tmux new-session -d -s fleet -n ingestor 'uv run --with websockets --with httpx ground/ingestor.py'
tmux new-window -t fleet -n swarm 'uv run --with anthropic agents/swarm/swarm.py run'
tmux new-window -t fleet -n status 'python3 ground/status.py --port 1212'
python3 ground/cycle.py --dry-run --order agents/swarm/orders/order-<tick>.json    # what an order would send
```

Live flight needs an approval file that names the exact order and its hash (`ground/state/cycle_approval.json`). `touch agents/swarm/STOP` pauses the agents. Azure Container Apps with one replica and a single-reader lease: `deploy/README.md`.

## Repository

| Path | Contents |
|---|---|
| `agents/swarm/` | Agents, guard, policy, qualification evidence, decision log, steward pool, durable layer |
| `agents/durable/` | Workflow engine: receipt-only advance, journal, rollback hold |
| `ground/` | Ingestor, API client, executors, order adapter, vehicle profiles, status page |
| `flight/` | Local RK4 twins, ascent programs, dispersion sweeps, stand evidence |
| `astro/` | Kepler and Lambert solvers, vehicle and delivery studies |
| `payload/` | Satellite blueprints and onboard `step_site` programs with their stand results |
| `ops/` | Operator tools: shipyard fabrication, transfer scan, satellite keeper |
| `martin/` | Martin's ground segment: sandbox world, swarm, governor, ops portal |
| `cockpit/` | Bridge console: live stage dashboard of the swarm, its decisions, the guard and the fleet in 3D |
| `deploy/` | Dockerfile, supervisor and deploy script for Azure Container Apps |
| `.claude/` | The engineering subagent and its qualification skill |

## Tests

They cover what costs money or hardware: the guard's envelope, the policy lock, steward authority, exactly-once decisions, receipt-only mission steps, the executor's crash, rollback and debris gates, and the solver against reference transfers.

```bash
python3 -m unittest agents/swarm/test_swarm.py
(cd ground && python3 -m unittest discover -s tests)
(cd agents/durable && python3 -m unittest test_durable)
```
