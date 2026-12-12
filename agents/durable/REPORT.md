# durable REPORT

## Lead: do this next

1. Ask Lea to fetch from Discord (founder-only, Discord login): the Durable endpoint URL, the Durable token, the starter repo link or any Durable docs with it, the token's scopes, and the exact model id for "Claude Fable 5.2" plus our Anthropic API key (or whether Claude calls route through the Durable endpoint).
2. Put them in `.env` (gitignored) as `DURABLE_API_URL`, `DURABLE_API_TOKEN`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`. Never paste them into chat or git.
3. Run `python3 agents/durable/run.py probe`. Send me or the next job its output: it shows the real routes. Then set `DURABLE_EVENTS_PATH` (and `DURABLE_AUTH_HEADER` if not `Authorization`) to match.
4. Start the workflows: `run.py watch asm-37471`, `run.py watch asm-37548`, `run.py start-cycle cycle-2` (add `--no-lifter` only if a lifter exists), then `run.py loop 2` on the Azure replica. Call `run.py sent ID` right after each batch the lead or the approved daemon POSTs. Nothing here sends a game action.

## Status: design and code done, Durable wire format unproven

Passed (local, no network to Durable):
- `python3 -m unittest test_durable` in `agents/durable/`: 11 tests (receipt-only advance, failed receipt, deadline, foreign late receipt ignored, epoch HELD, weather gate, pad lease, idempotent start, watch states, outbox drain after outage, analysis once per failure and without key).
- `python3 run.py replay` on the real `ground/match.db`: cycle 1 holds at the rollback (epoch 6 to 7), resumes, then fails at scrap_stage (no receipt, stage later shattered at tick 1121); watch marks compute_sat_1_leo DEGRADED (health 0.74) and the starter lifter LOST.
- Client against a local HTTP stub: sends `Authorization: Bearer`, `Idempotency-Key`; a dead endpoint returns False without raising; `probe` and `status` without env print a clear "not set" and exit 0.
- `python3 run.py capacity`: cash 3.27M, about 494k per cycle, 6 cycles by cash, payback 401 to 470 ticks.

Unproven:
- Everything about the real Durable API: URL, auth header, routes, schemas, trigger support. Public pages describe it only as a layer that holds rules and state and records runs, with scopes for reading and writing runs. The public starter repo has no Durable content. `DESIGN.md` has the sources.
- Live Claude call (no key here), scrap_stage receipt text, attribution when the lead sends manual actions inside a step window.
- Interpretation: "we lost something" is read as the expended lifter, the shattered stage and the cycle state across the rollback; "#1" as cycle 1 (receipt patterns and `payload/mission1.json` steps are copied from it). If you meant the top team, `intel/` owns that and no code of theirs is public.

## Files (`/home/lea/hack_microsoft/agents/durable/`)

`DESIGN.md`, `workflows.py` (journal, engine, both workflows), `durable_client.py` (env only, optional), `analyze.py` (bundle plus Claude), `run.py` (CLI), `test_durable.py`, `.gitignore` (journal and failures).
