# Swarm plan: an agent system that runs Star Fleet on its own

Status: for decision. Written 2026-12-12, 12:25 PST, tick about 1,850 of 10,080. Decides: Lea. Paper: `papers/swarm-plan.html` (choices and notes live in the browser, export as Markdown).

## 1. Where we stand

| Fact | Value | Source |
|---|---|---|
| Fleet | 0 assemblies. All 6 were lost between ticks 1680 and 1743 | `ground/match.db`, events "KESSLER ORBITAL COLLISION" |
| Cause | Debris at `leo_return` rose from 7.5 t to 76 t; collision risk 37% to 100%. Health fell 2% per tick, one repair restores 25% at most, and below about 0.6 health a repair needs avionics that cannot be bought in orbit | catalog tick 1670, repair receipts ticks 1639 to 1715 |
| Income | 0 USD per tick (was about 2,175) | pulse tick 1805 |
| Cash, NEV, rank | 3.15M, 3.20M, rank 40 of 53 | leaderboard tick 1810 |
| Idle teams | 31 teams that never flew hold 4.16M each (ranks 2 to 32) | leaderboard |
| Leader | Banjo Aeronautics, 24.7M, 1 contract completed | leaderboard |
| Ticks left | about 8,200 (5.7 hours) | 2.5 s per tick |

Node risk (catalog tick 1670):

| Node | Debris (t) | Collision risk |
|---|---|---|
| `leo_return` | 76.2 | 100% |
| `leo_freeflyer` | 68.2 | 100% |
| `sso_polar` | 73.4 | 100% |
| `leo_equatorial` | 35.7 | 100% |
| `geo_ring` | 3.8 | 6.0% |
| `meo_ring` | 0.9 | 1.5% |

Markets (live, tick 1812): beamed energy 456 USD per MWh, world supply 9.8 of 123 demand (8% saturated). Orbital compute 268 USD per PFLOP-tick, supply 196 of 97 (still falling as LEO fleets die; base 620). Rare metals and zero-g manufacturing: zero supply. All RFP bid deadlines have passed.

What was not done this session: no launch, no build, no purchase. The launch-cycle daemon was never started. Sent: repair attempts through the keeper (all free), one refused avionics purchase (0 USD).

## 2. Goal

| Gate | When | Proof |
|---|---|---|
| 1: the swarm | 3:00 PM at the table | Agents with distinct jobs, Durable traces of state machines that survive a restart without duplicate orders, a decision log of actions taken while nobody typed |
| 2: NEV | 4:30 PM finals: "the swarm that gets the furthest wins" | NEV rank: cash plus escrow plus active off-Earth infrastructure (counts 1.10 times) plus fleet and stock, minus credit debt. The stack must keep running unattended past 4:30 PM, so on Azure, not on the laptop |

Rule for both: a small fleet run by a visibly autonomous system beats a larger fleet steered by hand. The Kessler loss is our best material: the swarm's first job is to explain it and to prove it cannot happen again.

## 3. Architecture: three layers, one direction of authority

```
Layer 2  AGENTS (Claude Fable 5.2, event-triggered, one job each)
         propose typed JSON  ->  decision log
                |
            GUARD (deterministic): Lea's policy envelope, schema, spend cap, cash floor, risk limit
                |
Layer 1  WORKFLOWS (durable state machines, journal, mirrored to Durable)
         advance only on verified stream packets
                |
Layer 0  SERVICES (tmux `fleet`, later Azure): ingestor -> match.db, executor daemon, keeper
         the only senders; idempotency key per step; debris, weather, cash, epoch gates
```

- Agents never send actions. They write proposals. The guard accepts or rejects against the policy file. The executor sends.
- This keeps the host rule: live operations run from our persistent ground segment, never from a chat loop.
- Every layer restarts alone: state is in SQLite (`match.db`, journal, decision log).
- Two loops: the executor acts every second and decides nothing; the agents read only our own database every 15 to 60 seconds and on events, and steer strategy.
- Read-only `/status`, JSON logs and the agents' decision log are the judges' view.

## 4. Agents

| Agent | Trigger | Job | Output | Exists today |
|---|---|---|---|---|
| Sentinel | every 10 ticks; risk or price jump | Node risk, weather, market: go or no-go per node | `risk_assessment` | Debris gate in `ground/cycle.py` (patched today, tests open), Martin's `debris/monitor.py` |
| Post-mortem | LOST, FAILED, failed flight | Cause from the evidence bundle, one rule change | `incident_report`, policy proposal | `agents/durable/analyze.py` (bundle plus Claude call, no key yet) |
| Mission planner | no active mission; sentinel go; cash above floor | Destination, payload mix, count, vehicle from risk, price, payback | `mission_order` | none (inputs: `astro/highorbit/`, `payload/power/econ.py`) |
| Flight software | failed stand run or flight trace; new vehicle | Rewrite `step` or `step_site`, lint, local twin, request a stand run | program version plus evidence | twin, linter, `ascent_v1`, stand tooling |
| Treasurer | every 50 ticks; before each spend | Cash floor, spend pacing, NEV effect of each order | `budget_verdict` | `finance/track.py`, `run.py capacity` |

First live trace for the judges: Post-mortem on today's loss (ticks 1440 to 1743), then Sentinel refusing every LEO node, then the planner choosing a node outside LEO.

## 5. Durability

- Engine: `agents/durable/workflows.py` (journal, launch-cycle and satellite-watch workflows, 11 tests, replay of cycle 1 works). It sends nothing and advances only on receipts.
- Executor: `ground/cycle.py`, generalised from "repeat the LEO recipe" to "execute the mission order the guard accepted". Its state file is written before every send; a restart repeats the same key.
- Durable API: every journal row is posted with its key as `Idempotency-Key`. Wire format unproven until the token exists (`run.py probe` learns it).
- Demo: kill the executor mid-step, restart, show one receipt and one order.

## 6. What the swarm should fly (its decision, our envelope)

| Option | Proven | Cash | Exposure | Verdict |
|---|---|---|---|---|
| A: LEO again | ascent, cycle | 465k per satellite | dead in about 50 ticks | refuse |
| B: two Starter Lifters, refuel in LEO, transfer to MEO or GEO | ascent only; refuel, transfer and `tof_hours` unproven | about 670k per satellite (study, unreviewed) | 1 to 3 ticks in LEO for the stage | candidate |
| C: custom 3-stage vehicle with kick stage | nothing; needs stand qualification | about 455k to 480k per satellite (study, unreviewed) | same short LEO pass | candidate, best agent demo |
| D: nothing until gates pass | holds are autonomy evidence too | 0 | none | default until B or C qualifies |

Revenue outside LEO (estimates from the docs' formulas, not measured): one transmitter 350 USD per tick in LEO becomes about 830 in GEO (coupling 1.00 against 0.62, sunlit 0.97 against 0.66). One compute cluster earns 4.5 PFLOP times the clearing price: 1,200 at today's 268, up to 2,790 at the base price. At 1,500 USD per tick a satellite returns about 11M over the remaining ticks if it survives.

NEV honesty: we are 0.96M behind the teams that never flew. Only earning hardware closes that; cash alone cannot.

One economic angle, not five: earning infrastructure outside LEO. It counts 1.10 times in NEV while active, so a satellite that survives costs NEV only the rocket and the fuel (about 290k per launch); a wreck counts 0.05 times.

Standing rules the guard enforces (from the hosts' list of mistakes and from today):

| Rule | Reason |
|---|---|
| No node above the risk limit, ever | today's loss |
| Every assembly bound to `step_site`; spent stage scrapped in the deploy window | stages shattered at ticks 1121 and 1164 |
| Deterministic idempotency keys; HTTP 200 means queued, only the receipt counts | duplicate purchases after restarts |
| No automatic retry of a stand run; lint and local twin first | each completed run is billed |
| No metered state pulls | 2,500 to 25,000 USD above the free quota |
| No credit draw without Lea | 2% fee plus interest, debt is subtracted from NEV |
| Insure a build only when the treasurer shows it pays (8% premium, 45% payout) | open question for the first flight of a new vehicle |
| Booster recovery later, not before 3:00 PM | saves 62% on Stage 1, but landing fails from the real separation state |

## 7. Path to 3:00 PM

| Time | Step | Done when |
|---|---|---|
| 12:30 to 13:15 | Executor takes mission orders; guard and policy file; decision log; finish the cycle tests | tests green, dry run prints a guarded order |
| 13:15 to 14:00 | Five agents with triggers on our database; post-mortem of the loss as first trace | decision log shows 3 agents acting without input |
| 14:00 to 14:30 | Durable mirror (needs token); `/status` page: agents, workflows, decisions, holds; container image and Azure Container App with secrets (needs `az login`) | traces visible; kill and restart test passes; one replica runs in Azure |
| 14:30 to 15:00 | Hands-off run and judge view | 20 minutes of log with no keystroke |
| 15:00 to 16:30 | Swarm flies what it qualified; laptop services stopped once Azure holds the single ingestor | income per tick above 0, no local process needed |
| in parallel | Flight-software agent qualifies option B or C on the stand | stand evidence JSON, or an honest hold |

## 8. Yours

| Item | Why |
|---|---|
| Durable endpoint and token from Discord into `.env` | founder-only login |
| `ANTHROPIC_API_KEY` and model id in `.env` | the agents call Claude from our service |
| `az login`, as early as possible | gate 2 needs the stack on Azure past 4:30 PM; only one ingestor may read the stream, so the move is a cutover |
| Ask an organizer how floor judging weighs agent quality against progress | no rubric is published |

## Decisions

| Id | Question | Recommended |
|---|---|---|
| Q1 | What may fly before 3:00 PM? | Nothing into LEO. The swarm qualifies a mission to MEO or GEO and flies it only when every gate passes |
| Q2 | How much may the swarm spend without asking? | Envelope: spend cap 1.2M, cash floor 1.5M, 10 stand runs, no credit draw |
| Q8 | Insure the first flight of a new vehicle? | Yes for the first flight only (8% premium, 45% back on a loss), no once the vehicle has flown |
| Q3 | Which agents by 3:00 PM? | All five, post-mortem and sentinel first |
| Q4 | Keys for Durable and Claude? | You put both into `.env` now; until then the local journal and bundles stand in |
| Q5 | Where does it run? | Build in tmux `fleet`, cut over to Azure before 3:00 PM if `az login` is done by 1:45 PM, else right after the judges |
| Q6 | How do I build it? | One Workflow with parallel builders; you name model and effort |
| Q7 | Which delivery option does the swarm qualify first? | B and C in parallel on the local twin, the cheaper stand pass wins |
