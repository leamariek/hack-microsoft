# Space Race hackathon (team of two)

Plan and split: see PLAN.md. Event docs: https://mntnview-hack.durableintel.com/ (quickstart, sim, docs).

## Rules

- Never commit secrets (`sr-...` team token, `ANTHROPIC_API_KEY`, Durable token). Use `.env` (gitignored) locally and Azure Container App secrets in the cloud.
- Never run `git push` unless Lea asks in the current conversation.
- No em-dashes in prose or comments.
- Server keeps only the last 16 ticks: every ingestor persists the full stream (SQLite WAL keyed by `(stream_epoch, seq)`).
- Read `./spacerace-docs/` (PROTOCOL_ICD, PHYSICS_SPEC, FLIGHT_VM_SPEC) before writing ground or flight code.
- Run `python3 tools/lint_vm.py flight_sw/<file>.py step` before paying for a HITL stand run ($2,000).

## Env

- `SPACERACE_API_URL`: match server URL (posted in Discord at 10:30)
- `SPACERACE_API_TOKEN`: team token `sr-...`

## Layout

`ground/` ingestor and control loop, `flight/` simulator and onboard programs, `agents/` Claude and Durable agents.
