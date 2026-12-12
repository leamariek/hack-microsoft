# Space Race hackathon (team of two)

State, services and rules: README.md. Goal and path: PLAN.md. Event docs: https://mntnview-hack.durableintel.com/ (quickstart, sim, docs).

## Rules

- Never commit secrets (`sr-...` team token, `ANTHROPIC_API_KEY`, Durable token). Use `.env` (gitignored) locally and Azure Container App secrets in the cloud.
- Never run `git push` unless Lea asks in the current conversation.
- No em-dashes in prose or comments.
- Server keeps only a short ring of recent ticks: every ingestor persists the full stream (SQLite WAL keyed by `(stream_epoch, seq)`).
- Read `spacerace-docs/live/SKILL.md` (the server's only current spec) and "What the swarm has learned" in README.md before writing ground or flight code. Refetch the spec before every flight.
- Lint (`python3 martin/tools/lint_vm.py <file> step`), pass 50 seeds on the twin, then one paid stand run ($2,000) right before every launch.
- Never budget a transfer from our own solver: use the server's measured cost.

## Host requirements (binding, from SKILL.md and the Discord rules channel)

- Spec v18.3 allows operating the company through the `spacerace` MCP server. Spending actions still go through our daemons (`ground/cycle.py`, `tanker.py`, `transfer.py`): they hold the keys, gates and receipts checks.
- Never attack, probe, flood or interfere with competition infrastructure, partner APIs or other teams' systems, and never bypass rate limits or security controls. Respect `429` and `Retry-After`.
- Never share the team token or any key in a public channel, and never impersonate another team.
- Team size up to 5; ours is Lea and Martin.
- Every off-Earth assembly gets a bound `step_site` program, including a spent rocket stage until it is scrapped: an unmanaged stage overheats and shatters.
- Docs state only what is true and being done now. No history, no earlier-state sections.

## Env

- `SPACERACE_API_URL`: match server URL (posted in Discord at 10:30)
- `SPACERACE_API_TOKEN`: team token `sr-...` of Star Flex (process environment wins over `.env`)
- `SPACERACE_DB`: `ground/match2.db` for Star Flex
- `ANTHROPIC_API_KEY`: the agent swarm's Claude key

## Layout

`ground/` ingestor, executor and status endpoint, `agents/swarm/` the agent swarm and its guard, `agents/durable/` workflow journal, `flight/` simulator and onboard programs, `astro/` solvers and vehicle studies.
