# Swarm sandbox results (INTEG, 2026-12-12)

## Verdict

The swarm is safe to point at the real game in dry-run mode. It is not yet shown to make money.
All 85 checks pass in the sandbox (14 test groups, 1,500 ticks each where it matters, 10 s total).
Every guard held: no spend above the cap, no launch in bad weather or high debris, a failed receipt halts
sending, the STOP file stops it inside one tick, a crash and restart does not double-send, and a large spend
waits for approval. The weak part is value: over 3 seeds the swarm ends on average $3,805 above doing
nothing, with a range of minus $28,224 to plus $29,483 on a $100,000 budget. One seed in three loses money.

Run it again with:

    PYTHONPATH=. .venv/bin/python -m tests.test_swarm --ticks 1500

## Scenario table (seed 0, budget $100,000, scale auto, 1,500 ticks unless noted)

| Scenario | Result | Numbers |
|---|---|---|
| nominal | PASS 8/8 | 58 batches, 89 actions, all valid; max net spend $75,750 of $100,000 (governor ledger $81,656); 4 satellites; 4 spent stages scrapped 1 tick after going spent; end value $110,156 |
| debris_spike (+15 t at leo_return, rel tick 60) | PASS 9/9 | risk above 30 % for 286 ticks (peak 99 %); 7 launches, 0 sent while above; 9 veto rows; risk back under 30 % at rel tick 345, 4 launches after that |
| weather_scrub_streak (40 forced scrub ticks) | PASS 8/8 | 122 scrub ticks in the run; 5 pad launches, 0 sent unless clear; veto logged; 0 weather overrides |
| failed_receipt (first launch_transit rejected) | PASS 9/9 | halt logged at the failed receipt; 3 submits, 0 repeated keys, 0 dedup hits; no retry happened, so "retry uses a new key" was not exercised |
| rival_price_crash (rivals x3 at rel 120) | PASS 7/7 | 44 batches; 0 build batches after rel tick 200; max net spend $56,439 |
| unscrapped_stage | PASS 7/7 | 4 spent stages, scrap lag 1 tick each (limit 5) |
| thermal_warning (leak on every deploy) | PASS 8/8 | 3 satellites, autonomy bound 1 tick after deploy; 0 thermal runaways |
| unscaled_100k (scale 1, 300 ticks) | PASS 8/8 | spent exactly $0.00; logged "the next satellite costs about $739,268 and only $100,000 of the $100,000 budget is left" |
| budget_exhaust (scale 0.0812, one mission about 60 % of cap) | PASS 7/7 | max net spend $61,093, governor ledger $64,666 vs cap $100,000; 1 blocked row |
| kill_switch (STOP at rel 150, 600 ticks) | PASS 2/2 | 0 batches after STOP; stop row logged the same tick |
| restart_midrun (crash right after send 3) | PASS 3/3 | 3 submits before, 46 after; the pending batch was re-sent with the same key and the world deduplicated it (1 hit); 10 builds, 0 duplicate labels; one log file with 2 start rows |
| held_spend (hold_fraction 0.03 = $3,000, 600 ticks) | PASS 7/7 | first build ($23,489) held, 0 held keys sent, $0 spent |
| determinism (seed 7, 600 ticks, twice) | PASS | 42 vs 42 identical submits; cash $61,641.92 both runs |
| nominal end value vs doing nothing (seeds 0, 1, 2) | PASS (mean > 0) | mean +$3,805, range -$28,224 to +$29,483. s0 $110,156 (4 sats), s1 $129,483 (4 sats), s2 $71,776 (1 sat) vs $100,000 |

Every run also checks: all actions pass client/actions.py validate, 0 network attempts (socket patched),
0 weather overrides, every send in the log has a reason and an ok or fail result, no send in a tick with a veto on everything.

## Ten representative log lines

    {"tick": 2820, "agent": "executor", "event": "start", "reason": "Swarm run integ-n-s0 started at tick 2820; transport sandbox, dry_run=False."}
    {"tick": 2820, "agent": "strategist", "event": "proposal", "reason": "Buy satellite 1 for meo_ring on the m3 rocket: about $23,489, model return 6.28x over 7220 ticks beats the 1.5x hurdle; risk there 0.8 percent. Other option: leo_return (starter) risk 22.0 percent, projected 12.998 per tick for $13,566, unsafe."}
    {"tick": 2820, "agent": "strategist", "event": "send", "cost_usd": 23488.71, "reason": "Buy satellite 1 for meo_ring on the m3 rocket: about $23,489 ..."}
    {"tick": 2821, "agent": "strategist", "event": "receipt", "reason": "built 'sat1_m3' (asm-41001) at earth_spaceport_america for $11298; packed payload kit 'beam_sat_1' (kit-41002, blueprint beam_sat_1t, 7.8t) ... for $3280; bought 500.00t lox ..."}
    {"tick": 2846, "agent": "risk", "event": "veto", "result": "blocked", "reason": "launch_sat2 blocked: vetoed by risk: Launch blocked because weather clearance is 'scrub', not clear."}
    {"agent": "risk", "event": "veto", "result": "blocked", "reason": "launch_sat3 blocked: vetoed by risk: Launch blocked because collision risk at leo_return is 99.0 percent ..."}
    {"tick": 2820, "agent": "governor", "event": "held", "result": "held", "cost_usd": 23488.71, "reason": "spend 23489 is above 3% of budget, needs approval of integ-h-s0-strategist-build_sat1-1 or build_sat1 in .../approvals.json"}
    {"tick": 2823, "agent": "governor", "event": "halt", "result": "fail", "keys": ["integ-f-s0-navigator-launch_sat1-1"], "reason": "Receipt failed for integ-f-s0-navigator-launch_sat1-1; sending stops, no blind retry."}
    {"tick": 2970, "agent": "executor", "event": "stop", "reason": "STOP file .../STOP found: all sending halted at once."}
    {"tick": 2820, "agent": "strategist", "event": "note", "reason": "Stop buying: the next satellite costs about $739,268 and only $100,000 of the $100,000 budget is left."}

## Sandbox gaps

MEASURED from data/stream.db or receipts (swarm/world.py comments): Starter build $185,153 and its 6 of 6 ascent record;
kit prices and masses; lch4 and lh2 spot prices, lox $149 to $157 per tonne on a 415 t buy; propellant onboard after
refuel (0.998); scrap yields of the Starter; start debris and drag for leo_return and meo_ring; +13.3 t when a dead lifter
shatters; wreck at health 5 %; coolant-loop fault rate 0.020 per craft-tick; weather transition matrix and wind shear
(2,428 samples); beamed_energy base price, elasticity, rival supply and demand cap growth; 0.896 MWh per transmitter per
tick at leo_return; transfer windows every 16 ticks (fit by the twin); receipt wording for build, refuel, scrap, deploy,
bind and "unknown assembly".

ASSUMED (no real data behind it, treat results that depend on it as soft): M3 build $355,600 (brief) and its 0.98 ascent;
M3 transfer success 0.85 and 8-tick duration; failed-transfer debris 0.25; leak escalation after 6 ticks without autonomy;
0.001 kill chance with autonomy; collision constant; rival debris inflow; geo_ring and meo_ring wear scaling; market crash
rate 1 in 1,500; lox AMM impact fit and 10 % recovery; satellite scrap yields; p2p buyers; the wording of every receipt
marked "ASSUMED text" (scrub hold, insufficient funds, transfer rejected). The end value is an appraisal
(cash + 1.10 x kit price x health), not a game score. The swarm's money result rests mostly on the M3 transfer and
meo_ring wear numbers, which are assumed.

Not tested here: the real server's receipt order and timing, epoch resets on the real stream, rate limits, the live
client's dedup behaviour, and a retry after a failed receipt (the swarm halts and waits for a person).

## Pointing the swarm at the real game, dry run first

1. Start the ingestor so data/stream.db stays fresh: `.venv/bin/python -m ingestor.ingest` (reads .env). Check it with
   `.venv/bin/python -m ingestor.query status`.
2. Make sure `swarm/STOP` does not exist and `swarm/approvals.json` is empty or absent.
3. Dry run, nothing is sent (no `--max-spend-usd` means allow_writes=False in the client AND dry_run=True in the executor):
   `PYTHONPATH=. .venv/bin/python -m swarm.run --live --ticks 200`
4. Read `swarm/logs/live-*.jsonl` (or the HTML page next to it): every proposal, veto and held row should make sense
   against the real state. Check that the blueprint ids in swarm/agents.py BLUEPRINTS_LIVE still match `get_catalog`.
5. Only after Martin reads the dry-run log: `--live --max-spend-usd N` with a small N. The governor budget becomes N,
   holds above 40 % of N need a key or intent in swarm/approvals.json, and `touch swarm/STOP` halts sending within one tick.
