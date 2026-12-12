# reuse: what to do with a rocket when its job is done

## Verdict

Scrap every spent upper stage the tick it is empty, unless one of our own (or a trusted) craft sits at the same node with tank room, in which case move the propellant over first and scrap in the same batch. Start recovering the Starter Lifter's first stage: it should save about $62k per flight on average, and the first stand test costs $2,000. The M3 cannot be recovered as designed. Keeping a spent stage alive as a depot stays switched off until someone proves a launcher can run a thermal program.

## The decision rule

1. When the payload is out, scrap the same tick if the node risk is 50% or more, the bus is at 345 K or above, or a coolant or thermal warning has appeared. Otherwise scrap within 5 ticks.
2. If an own or trusted craft at the node has tank room, send `transfer_propellant` and then `scrap_assembly` in one batch.
3. Never leave a stage alone. Our model puts the chance of runaway at 21% by 60 ticks, 77% by 156 ticks and close to 100% by match end, and each wreck adds about 13 t of debris.
4. Keep a stage alive only if `capability_keep_alive` is on, the node is below 50% risk, and its EV beats scrapping.
5. Before every Starter flight, use ascent_v2 plus booster_landing_v1 if another Starter build is coming and the payload is 15.5 t or less. Otherwise use ascent_v1.
6. For the M3, expend the booster. It has `reusable: false`, and our landing program fails from where it separates.

## EV tables for the cases we meet next

Scrap is valued at the spot mid price at our pad with the docs' 0.50 haircut: metals $610/t, parts $1,673/t. No one has a buy order at any node. The only p2p orders are another team's sell orders at leo_freeflyer ($4,000/t metals, $9,000/t parts), and those set a ceiling, not a price we can get.

**Safe node** (meo_ring, 1.3% risk, 0.7 t debris, with the planned $686k M3 mission there)

| Option | Starter | M3 | Note |
|---|---|---|---|
| Scrap now | **$36,050** | **$70,078** | 20.9 t metals + 13.9 t parts (M3 40.6 + 27.1, scaled from receipts) |
| Transfer then scrap | $53,918 if a consumer is there | same logic | 8.0 t lox + 1.4 t lh2 at the docs' example depot price ($17,920) |
| Keep alive (gated) | $32,472 | $54,243 | assumes 50% odds the program works; no buyer for the fuel |
| Leave it | -$12,113 | -$12,113 | adds 13.3 t, risk goes from 1.3% to about 26%, and we lose the scrap |
| Deorbit | not available | not available | no such action in the 48 kinds |

**Dirty node** (leo_return, 100% risk, 26.7 t)

| Option | Starter | M3 |
|---|---|---|
| Scrap now | **$36,050**, send this tick | **$70,078**, send this tick |
| Transfer then scrap | no consumer there | no consumer there |
| Keep alive | not allowed (node over 50%) | not allowed |
| Leave it | $0 to us (we have nothing there) but we lose $36k of scrap and add 13.3 t | same |

If we someday use the materials in orbit, the replacement value is the pad ask plus $9,500/t rideshare. That puts a Starter's scrap at about $408k.

**Booster recovery, Starter, before launch**

| Option | EV per flight | Inputs |
|---|---|---|
| Recover (ascent_v2 + booster_landing_v1) | **+$53,677** (+$59,601 once the stand passes) | p_land 0.68 (90% range 0.49 to 0.85) x $90,241 saved on the next build, minus 2% ascent risk on a $395,933 mission |
| Expend (ascent_v1) | $0 | proven 6 of 6 |

## Savings from recovery

- Starter: if the booster lands, the next build is cheaper by **$90,241** (range $76,526 to $100,273), which is 0.62 x $185,153 x Stage 1's share. We estimate that share at 0.79 (0.67 by dry mass, 0.82 by engine count, 0.87 by thrust). The expected saving per flight is $61,576 (about $37k to $85k).
- Cost: the upper stage arrives with 3.2 t less propellant at 7.8 t of payload (10.53 to 7.34 t) and 3.6 t less at 13.2 t (6.20 to 2.63 t). The twin's payload cap drops from 19.8 t to 15.5 t. None of our payloads (at most 13.2 t) are affected. The lost propellant is worth $0 today because we scrap it anyway.
- M3: the saving would be $140,300 (range $114,547 to $157,553) at the guessed $360k build price, but we cannot get it. With `reusable: true` the twin's landing program breaks up the booster: the M3 separates 1,358 to 2,266 km downrange, and the ASDS limit is 680 km. Every tonne of Stage 1 reserve also costs about 0.43 t of Stage 3 propellant (a 30 t reserve leaves 39.9 t, below the 49 t MEO pass line).
- The flights we already flew: 4 of our 5 builds came after a flight that could have recovered a core. Recovery would have saved about **$246k** (range $150k to $341k).
- Twin results: with 40 dispersion seeds at 7.8 t and 13.2 t, and wind shear of 6 and 30 m/s, the ascent passed 40 of 40 and the booster landed 40 of 40 every time. A 26 t reserve still lands 20 of 20 at 13.2 t, and 22 t lands 17 of 20. This is our twin, not the server.

## The first paid test

`PYTHONPATH=. .venv/bin/python -m reuse.booster_plan --bodies` prints two bodies for `POST /v1/company/test-stand/flight` at $2,000 each. The first is nominal. The second is the same with `dispersion_seed: 7`. Both use ascent_v2 as `script`, booster_landing_v1 as `booster_script`, `earth_spaceport_america`, azimuth 47.72 and 7.8 t of payload. They are byte-identical to `tools/payload.py ... hitl --booster ... --payload 7.8`. A single run tests the ascent and the landing together.

- Pass means ascent `success`, `booster_recovered: true`, and `propellant_remaining_t` of at least 4 t. If both runs pass, adopt recovery on every Starter flight.
- If the ascent passes but the booster does not land, read `booster_telemetry` (Q over 72 kPa, downrange outside 20 to 680 km, touchdown over 3.5 m/s), retune, and retest with the standalone `phase: booster_landing` stand.
- If the ascent fails, drop `S1_RESERVE_T` to 26 t and run once more.
- Stop after $8,000 without a landing.
- Payback: the $4,000 is about 6% of one flight's expected saving.

After a real flight, watch `flight_playback.booster_recovered`, `booster_touchdown_ms` and `events`, the receipts that mention the recovered core, and the next `build_assembly` price, which should be about $95k.

## Unknowns and the cheapest test for each

| Unknown | Cheapest test |
|---|---|
| Does our booster land on the server? | The $2,000 flight stand run above |
| Stage 1's real share of the build price (0.67 to 0.87) | The first build after a recovery shows it ($0) |
| Where the recovered core is stored, and whether `build_assembly` uses it automatically | The recovery receipt and the next build receipt ($0) |
| Does the upper stage's scrap yield drop once Stage 1 has been recovered? Today we get 34.8 t from a stage with 14.2 t of dry mass, so the server seems to use the whole blueprint | The next scrap receipt after a recovery ($0) |
| Value of a recovered booster in NEV | Free leaderboard read: all 6 teams that recover show `earth_pads_and_boosters_value` 0 |
| Does a failed landing count as an RUD or carry a penalty? | Stand outcome; the leaderboard shows `rud_count` 0 for all recovering teams |
| Will a launcher accept `bind_site_autonomy`, and can a spent stage reject its own heat? (UNKNOWN; our surrogate says it has almost no radiator) | First, $0: upload and bind on the next spent stage before scrapping, and read the receipt. Then $750 per run on the autonomy stand: `--keep-bodies` prints `cryo_boiloff` and `high_heat` with `site_sw/powersat_v2.py`. That stand takes no blueprint, so it tests the program and not the launcher. The real answer is to bind, watch `bus_temp_k` for 20 ticks at a clean node, then scrap (risk about 4% of a $36k stage) |
| Price of propellant at orbit | Free: no live depot tariff exists (the Bluehats utilities list none); watch listings and public utilities |
| p2p demand for our metals and parts | Free to watch: no bids exist. Posting a sell order costs a 0.5% fee only if it fills (the operator decides) |
| Whether `collision_risk_pct` is per tick or per window, and the chance of damage per conjunction | Free: keep reading events. So far 12 dodges with 0 damage |
| M3 build price | Free: registering is free and the build receipt shows the price |
| Deorbit or disposal | None exists in `schema.json`; flying a spent launcher to a graveyard node is untested |

## Files and commands

- `policy.py` has `decide(state) -> Decision`, which returns the action, the validated bodies, the EV table and a reason. It is pure and deterministic.
- `booster_plan.py` holds the twin tables, the stand bodies, the decision rule and the savings.
- `watch.py` is read-only. Run `python -m reuse.watch` (add `--json`, `--loop 5` or `--sample` as needed). It writes alerts to `logs/reuse_alerts.log` and never sends anything.
- Tests: `PYTHONPATH=. .venv/bin/python -m tests.test_reuse`
