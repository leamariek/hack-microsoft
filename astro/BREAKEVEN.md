# Break-even: one compute satellite on the Starter Lifter

Computed at tick 615 (9465 ticks left, 2.5 s each). Source: `astro/breakeven.py`.

## Costs

| Item | USD |
|---|---|
| Satellite (11.9 t: frame, 1 cluster, 3 solar, 2 radiators, battery) | 172,050 |
| Rocket, new | 185,153 |
| Rocket, with recovered booster | 97,911 |
| Fuel (415 t LOX, 91 t LCH4, 16 t LH2) | 98,721 |
| **Cash out, first launch** | **455,924** |

The satellite is not a loss: NEV counts active off-Earth infrastructure at 1.10x. Only rocket and fuel are spent.

## Break-even by market saturation

| World compute supply | PFLOP per tick | Price | Revenue per tick | NEV break-even, first launch (ticks) | NEV break-even, reused booster (ticks) | Cash payback (ticks) | NEV gain if launched now |
|---|---|---|---|---|---|---|---|
| today | 7 | 591 | 1,744 | 163 | 113 | 261 | 16,243,334 |
| half cap | 46 | 468 | 1,380 | 206 | 142 | 330 | 12,798,603 |
| at cap (about 20 clusters) | 92 | 376 | 1,108 | 256 | 177 | 411 | 10,225,140 |
| 2x cap | 185 | 270 | 795 | 357 | 247 | 573 | 7,260,064 |
| 4x cap | 369 | 172 | 508 | 559 | 387 | 897 | 4,542,077 |
| 10x cap | 923 | 83 | 244 | 1164 | 806 | 1870 | 2,041,529 |

## Reading

- 100 ticks is about 4 minutes. At today's price a satellite repays its launch in 163 ticks.
- Even at 10x saturation the launch repays in 1164 ticks, so a launch stays worth it until about tick 8210 on cash terms.
- Every tick of delay costs about 1,744 USD per satellite at today's price.

## Assumptions to verify

- Build cost equals catalog `import_cost` times the spaceport multiplier (true for the starter rocket's cost basis).
- Revenue only accrues while a ground dish sees the satellite (66% of ticks) and power and cooling hold at full duty.
- Three solar arrays and two radiators are enough in LEO; the payload agent confirms this on the autonomy stand.
- The upper stage is treated as fully spent; any salvage value improves the result.
