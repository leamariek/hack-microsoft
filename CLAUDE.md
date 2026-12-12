# Space Race hackathon (team of two)

Plan and split: see PLAN.md. Event docs: https://mntnview-hack.durableintel.com/ (quickstart, sim, docs).

## Rules

- Never commit secrets (`sr-...` team token, `ANTHROPIC_API_KEY`, Durable token). Use `.env` (gitignored) locally and Azure Container App secrets in the cloud.
- Never run `git push` unless Lea asks in the current conversation.
- No em-dashes in prose or comments.
- Server keeps only the last 16 ticks: every ingestor persists the full stream (SQLite WAL keyed by `(stream_epoch, seq)`).
- Read `./spacerace-docs/` (PROTOCOL_ICD, PHYSICS_SPEC, FLIGHT_VM_SPEC) before writing ground or flight code.
- Run `python3 tools/lint_vm.py flight_sw/<file>.py step` before paying for a HITL stand run ($2,000).

## Host requirements (binding, from SKILL.md and the Discord rules channel)

- Do not play the simulation through an interactive chat or tool-call loop. Live operations run from our own persistent ground segment (ingestor, database, control daemon). A person or session may approve a mission; the daemon sends it.
- The hosted `/mcp` endpoint is for development and inspection only, never for live operations.
- Never attack, probe, flood or interfere with competition infrastructure, partner APIs or other teams' systems, and never bypass rate limits or security controls. Respect `429` and `Retry-After`.
- Never share the team token or any key in a public channel, and never impersonate another team.
- Team size up to 5; ours is Lea and Martin.
- Every off-Earth assembly gets a bound `step_site` program, including a spent rocket stage until it is scrapped: an unmanaged stage latched up, overheated and shattered twice (ticks 1121, 1164).

## Env

- `SPACERACE_API_URL`: match server URL (posted in Discord at 10:30)
- `SPACERACE_API_TOKEN`: team token `sr-...`

## Layout

`ground/` ingestor and control loop, `flight/` simulator and onboard programs, `agents/` Claude and Durable agents.
