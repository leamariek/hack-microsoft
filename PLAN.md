# Plan: Systems of Intelligence (Space Race), team of two

Event: Durable Intelligence hackathon, Microsoft Mountain View, 2026-12-12. Site: https://mntnview-hack.durableintel.com/

## Goal

An agent swarm runs a space company in the shared live sim: launch, reach orbit, return safely, then build an autonomous industry. Furthest swarm wins.

## Clock

| Time | Event |
|---|---|
| 9:30 | Check-in, Discord drop (credits, Durable token and starter repo) |
| 10:30 | Match server URL, passcode, team tokens; register the company |
| 3:00 PM | Judges walk the tables: logs, local test runs, flight code ready |
| 4:30 PM | Finals, livestream; swarm must stay online (Azure, 1 replica) |

## Rules that shape the build

- Server keeps the last 16 ticks only: save the full stream locally from tick 0.
- 1 tick per real second (8.64 simulated hours). Fast daemon for 1 s ticks, Claude Fable 5.2 every 15 to 60 s or on crash and RFP events.
- Never commit tokens: `.mcp.json`, `.env` are gitignored.

## Split

| | Lea | Martin |
|---|---|---|
| 10:30 to 11:30 | Register, WebSocket ingestor with SQLite WAL, deploy on Azure Container Apps | Local 0.5 s RK4 ascent simulator, VM linter, `ascent_v1` to LEO |
| 11:30 to 2:00 | 1 s control loop, Claude Fable 5.2 triggers, Durable workflows | Lambert solver, FDIR, booster landing, safe return |
| 2:00 to 3:00 | `/status` endpoint, JSON logs, decision log for judges | Off-Earth or reentry scripts, stage tuning |
| After first orbit | Economy: tariffs, RFPs, first supply chain | Same |

Critical path: ingestor first, then local sim passes 50 dispersion seeds, then HITL stand ($2,000), then fuel and launch.

## Repo layout

- `ground/`: ingestor, control loop, status endpoint (Lea)
- `flight/`: simulator, onboard `step(telem, mem)` programs (Martin)
- `agents/`: Claude and Durable agent code
- `spacerace-docs/`: downloaded ICDs (gitignored, fetched by the SDK quickstart script)

## Setup checklist

- [x] Repo `leamariek/hack-microsoft` (private), Martin invited
- [x] `.gitignore` for secrets and match data
- [ ] Martin accepts the invite
- [ ] Both in the event Discord
- [ ] Credit codes at 9:30 check-in
- [ ] Azure CLI installed and logged in (Lea)
- [ ] 10:30: register, token into `.env` and `.mcp.json`, `claude mcp add spacerace`
- [ ] Run `$SPACERACE_API_URL/sdk/quickstart.sh` to fetch `spacerace-docs/`
