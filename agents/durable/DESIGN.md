# Durable integration design

## What the Durable API is (public sources only)

| Source | What it says | Confidence |
|---|---|---|
| durableintel.com/api.html | The API sits under agents: model calls go through it with one key (GPT, Claude, Gemini on your keys, under 30 ms added). It holds rules, commitments and the state of the work for the whole job, holds or stops steps that break rules, and a console records usage, interventions and catches. | page text |
| platform.durableintel.com (console JS) | Keys belong to a project and carry scopes. Scope wording: read runs (sessions, outcomes, proofs), write runs (start, steer, stop), read usage. Keys are shown once and have a prefix. Console API is cookie-session, so it is not our client surface. | inferred from UI strings |
| mntnview-hack.durableintel.com/resources | "Durable Swarm API": $500 per team. Model multi-step missions as durable state machines, advance state only on verified stream packets (`action_receipt`, `flight_playback`, `assay_discovery`, `event`) so restarts never duplicate orders, trigger Claude agents on a failed flight, a geoscan flush or a high-margin RFP. Token, endpoint URL and starter repo arrive in Discord at 9:30. | page text |
| mntnview-hack.durableintel.com/cookbooks/hybrid-swarm-architecture | Two-speed design: deterministic 1 s daemon below (idempotency key from mission, step, target tick), Durable workflows and Claude above. Example states PLANNED, FUELED, AWAITING_WEATHER, LAUNCHED, IN_TRANSIT, ARRIVED, DEPLOYED. Judges inspect this boundary at 3:00 PM. | page text |
| mntnview-hack.durableintel.com/cookbooks/azure-deployment-runbook | The key travels as `DURABLE_API_KEY` (Container App secret `durable-key`). Judges look at "Durable workflow traces". | page text |
| platform.durableintel.com console code | Key creation sends scopes `runs:read` and `runs:write`. Console copy today: "The Nenya API doesn't accept calls from any key", so the event endpoint is a separate service. | code and UI strings |
| github.com/rjygraham/Systems-of-Intelligence | Azure trial, Entra and service setup only. No Durable code, no endpoint, no schema. | read in full |

Not public anywhere: endpoint URL, auth header, route names, request and response schemas of workflows or triggers. So the route, auth header and body are labelled guesses in `durable_client.WIRE`, each overridable by env (`DURABLE_EVENTS_PATH`, `DURABLE_AUTH_HEADER`). `run.py probe` (GETs only, stops on 429) reads an OpenAPI document if one exists and lists run, workflow, event and trace routes; `run.py probe --post` sends one marked test row and reports the exact refusal. Output also lands in `probe.json`, key scrubbed.

## Smallest useful integration

Principle: our SQLite stream stays the source of truth; Durable is the durable record and trigger plane on top. Nothing depends on Durable being reachable.

```
match.db (ingestor, read-only)
   |  verified packets: action_receipt, event, telemetry_pulse
   v
Engine (workflows.py)  --- journal.db (every transition, unique key, outbox flag)
   |  FAILED / ALERT / LOST          |  flush()
   v                                 v
analyze.py: bundle + Claude      DurableClient (optional): POST each journal row,
(once per failure key)           Idempotency-Key = journal key, outbox retried later
```

| Piece | Behaviour |
|---|---|
| Launch cycle workflow | 9 steps: build_lifter, pack_kit, bind_ascent, buy_fuel, refuel, launch, deploy_kit, bind_autonomy, scrap_stage. A step completes only on its receipt patterns (copied from real cycle 1 receipts) arriving after the lead or daemon calls `sent`. The engine sends nothing. |
| Guards | Weather gate on launch, cash gate on fuel, pad lease (one cycle between buy_fuel and the launch receipt), per-step deadline, stream epoch change gives HELD (rollback), failed receipt gives FAILED. Never an automatic resend. |
| Satellite watch workflow | One instance per assembly, driven by telemetry pulses: HEALTHY, DEGRADED (health under 0.85 or down 0.05), ALERT (fault, bus above 360 K, power ratio under 0.8), LOST (absent from 3 pulses). |
| Claude analysis | On FAILED, ALERT, LOST: evidence bundle (history, last 25 packets, latest pulse) to the Messages API when `ANTHROPIC_API_KEY` is set. JSON verdict stored in `failures/`. Advisory only. |
| Degrade | No Durable URL or token: client disabled, journal still complete, `status` shows `outbox_pending`. No Anthropic key: bundle written, verdict null. Durable down: send fails quietly, rows stay in the outbox. |

Where Durable adds value beyond the local journal: a hosted, inspectable trace of every verified transition (the 3:00 PM judges ask for Durable traces), survival across a lost Azure replica disk, and, if its trigger API exists, firing the Claude analysis from the Durable side. Those parts are unproven until the API is probed.

## Launch many more

| Lever | Finding |
|---|---|
| Cost per cycle | About 494,000 USD from real receipts (lifter 185,153, kit 206,460 mixed sat, fuel about 102,000). Cash 3.27M gives 6 cycles. |
| Payback | One more satellite adds 1,050 to 1,230 USD per tick (README), so 401 to 470 ticks of 10,080. |
| Pipeline | Only buy_fuel to launch needs the pad. build_lifter, pack_kit, bind_ascent of cycle N+1 run while N flies; the lease enforces it. |
| Lifter is consumed | Booster landing fails from the real separation state, so every launch costs a lifter. Cycle 1 used the starter lifter, later ones must include build_lifter. |
| Stage disposal | scrap_stage is a hard step with a 30 tick deadline: the spent stage left at leo_return overheated at tick 1100 and shattered at 1121. The replay shows the engine failing that cycle at that step. |

## Findings from replaying the recorded cycle 1 (`python3 run.py replay`)

- Cycle 1 spans a server rollback: receipts up to the launch are epoch 6, deploy and autonomy bind are epoch 7. The engine holds at the epoch change and needs the lead's `resume`.
- Cycle 1 has no scrap receipt: the engine fails it at scrap_stage and writes an analysis bundle.
- Live watch on the recorded stream: asm-37471 (compute_sat_1_leo) is DEGRADED (health 0.74); asm_starter_lifter_1 is LOST.

## Limits

- Receipts carry no idempotency key, so attribution is by pattern and by tick window after `sent` (receipts later than the step deadline are ignored). A manual action inside that window can be mistaken for the step's receipt.
- The scrap receipt text is UNVERIFIED; the pattern is `scrap|disassembl`.
- The Durable wire format, the trigger API and whether Claude calls can be routed through its gateway are unproven.
