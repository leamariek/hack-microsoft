# ground REPORT

## Delivered (all in `ground/`)

| File | Role |
|---|---|
| `client.py` | stdlib API client: deterministic `idempotency_key`, retries only keyed action posts and GETs (429/502/503/504, 0.35/0.8/1.6 s), refuses telemetry, state and test-stand paths, token never in repr or logs |
| `mission.py` | mission JSON validation against `spacerace-docs/schema.json` (unknown fields, required fields, `weather_override: true` forbidden), `SPEND_KINDS` list |
| `runner.py` | one step at a time, advances only when N ok `action_receipt` packets appear in `match.db` after the send cursor; holds on `clearance == "scrub"`; stops loudly (exit 2) on a failed receipt or timeout; `--dry-run`; restart-safe state in `ground/state/` |
| `daemon.py` | repeats an approved mission (`approval.json`), run counter persisted, stops on first stop, `STOP` file, or `max_runs`; optional `--status-port` |
| `status.py` | read-only `/status` and `/health` (GET only, POST gives 405), from `match.db` and `state/` |
| `smoke.py` | live zero-cost check: whoami plus db read |
| `tests/` | `python3 -m unittest discover -s ground/tests` (24 tests, simulated stream) |

## Passed

- 24 tests: step ordering (step N sent only after step N-1 receipts), failed receipt stops and sends nothing more, weather hold sends nothing until clear, scrub receipt re-sends under a new attempt key, restart mid-step with exactly-once server execution, crash before send re-sends the same key, timeout never re-sends, ambiguous transport error stops, epoch reset, summary expectations, STOP file, spend approval gate, daemon repeats 3 runs with distinct keys and resumes without resending, status read-only.
- Live smoke (`python3 ground/smoke.py`): whoami OK (company co-36951, tick 717, cash about $3.97M), db head matches `stream_latest_seq` (lag 0), weather `clear`. No action sent, no metered call.

## Unproven

- A real `action_receipt` carries no idempotency key. Matching is by order: the first N receipts after the send cursor. Safe while the runner is the only sender; a manual action during a run would be mistaken for a receipt.
- The server's exact scrub receipt text is unknown. The runner holds on the pulse `clearance == "scrub"` before sending and treats receipts matching `scrub|weather hold|held on pad|aborted safely` as holds. If a scrub returns another text with `ok: false`, the run stops loudly (safe, not silent).
- Off-Earth actions answered first by `command_queued` (store-and-forward) are not specially handled; Mission 1 has none.
- No live action was sent (no spend), so the live POST path is covered by simulation only. `payload/mission1.json` did not exist yet.

## Inputs the lead needs to launch

1. Mission file at `payload/mission1.json` in the format of `ground/examples/dryrun_example.json` (steps with `actions`, optional `timeout_ticks`, `expect_summary`, `hold_on_scrub`).
2. `python3 ground/runner.py payload/mission1.json --dry-run`, check keys and spend list.
3. Live, lead only: `python3 ground/runner.py payload/mission1.json --live --approve-spend` (ingestor must be running).
4. Unattended repeat: write `ground/state/approval.json` as `{"mission":"mission1","spend":true,"max_runs":3,"gap_s":5}`, then `python3 ground/daemon.py payload/mission1.json --status-port 8080`. Halt with `touch ground/state/STOP`.
5. A stopped run needs the lead to read `reason` in `/status` or the state file, then use a new `--run` number (or delete the state file) to continue.
