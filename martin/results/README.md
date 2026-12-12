# Simulation results (all sandbox or model output; nothing here was earned in the real game)

Real game: the swarm has made $0 because it has never run live. Our manual fleet earned $1.22M and spent about $2.05M.

## Swarm ablation (swarm/analysis.py): end value minus doing nothing, $100,000 sandbox, 1,500 ticks, 12 seeds

| Scenario | Full swarm | No Risk agent | No Market agent | No stop rule |
|---|---|---|---|---|
| Normal run | +$20,740 (lost money 2/12) | -$28,480 (12/12) | +$18,774 | +$20,740 |
| Debris spike | -$1,217 (7/12) | -$32,096 (12/12) | -$2,120 | +$115 |
| Weather streak | +$16,627 | -$32,279 | +$16,814 | +$17,226 |
| Thermal warning | +$30,082 (0/12) | -$23,619 | +$29,131 | +$28,261 |
| Stage not scrapped | +$20,740 | -$6,989 | +$18,774 | +$20,740 |

Reading it: the Risk agent (scrap every spent stage within a tick, veto launches in bad conditions) is what makes the money. The Market agent adds about $2,000. The buying stop rule adds nothing in these runs. Best single seed +$53,593, worst -$28,224 (two failed transfers in a row).

## Files

- `swarm_ablation.json`: every run (scenario, variant, seed, result).
- `swarm_sandbox_results.md`: the 85-check scenario table and sample decision log lines.
- `swarm_nominal_log.html`: the decision log page from one nominal run (open in a browser).
- `autopilot_plan_results.md`, `autopilot_results.json`, `autopilot_scenarios.json`: the satellite portfolio Monte Carlo (MEO versus low orbit, 3 versus 10 satellites, sensitivity to debris and rivals).

## What is measured and what is assumed

Measured from our real data: the market price formula, one-transmitter output in low orbit, launch and fuel costs, wear against debris, the debris that destroyed our first fleet. Assumed: the M3 transfer success (0.85), MEO output at 1.85 times low orbit, MEO wear, rival supply growth, the scrap buyer price. The sandbox's disaster model comes from our own losses, so the Risk agent's value shows the design lesson, not a profit forecast.
