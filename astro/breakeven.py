#!/usr/bin/env python3
"""Break-even analysis for one compute satellite launched on the Starter Lifter.

Reads spacerace-docs/catalog.json for module and fuel prices, fetches the live
compute price curve, and writes astro/BREAKEVEN.md. Run: python3 astro/breakeven.py
"""
import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
cat = json.loads((ROOT / "spacerace-docs" / "catalog.json").read_text())
lifter = json.loads((ROOT / "spacerace-docs" / "starter_lifter.json").read_text())
try:
    live = json.loads(urllib.request.urlopen("https://space-race.durableintel.com/v1/market/macro", timeout=10).read())
    sec = (live.get("sectors") or live["macro_economy"]["sectors"])["orbital_compute"]
    health = json.loads(urllib.request.urlopen("https://space-race.durableintel.com/v1/health", timeout=10).read())
    tick = health["tick"]
except Exception:
    sec = cat["macro_economy"]["sectors"]["orbital_compute"]
    tick = cat["tick"]

MATCH_TICKS = 10080
left = MATCH_TICKS - tick
mod = {m["kind"]: m for m in cat["modules"]}
MFG, FUEL = 0.93, 0.94  # Spaceport America multipliers

# Satellite bill of materials (one cluster, sized for LEO's 66% sunlight)
bom = {"frame_orbital": 1, "compute_cluster": 1, "solar_array": 3, "radiator": 2, "battery_bank": 1}
sat_cost = sum(mod[k]["import_cost"] * n for k, n in bom.items()) * MFG
sat_mass = sum(mod[k]["mass_t"] * n for k, n in bom.items())

# Launch cost
base = cat["economy"]["market"]["base_prices"]
mult = cat["economy"]["market"]["earth_price_multipliers"]
ask = 1 + cat["economy"]["market"]["bid_ask_spread"] / 2
fuel = sum(t * base[c] * mult[c] for c, t in {"lox": 415, "lch4": 91, "lh2": 16}.items()) * ask * FUEL
rocket = lifter["import_cost"] * MFG
s1 = lifter["stages"][0]["dry_mass_t"] / sum(s["dry_mass_t"] for s in lifter["stages"])
rocket_reuse = rocket * (1 - 0.62 * s1)

PFLOPS, PASS = 4.5, 236 / 360  # dish sees the satellite about 66% of ticks
qcap, world = sec["demand_capacity"], sec["tick_world_supply"]


def price(q):
    return sec["base_price_usd"] / (1 + 0.65 * q / qcap)


rows = []
for label, q in [("today", world), ("half cap", qcap / 2), ("at cap (about 20 clusters)", qcap),
                 ("2x cap", 2 * qcap), ("4x cap", 4 * qcap), ("10x cap", 10 * qcap)]:
    rev = PFLOPS * PASS * price(q)
    lost_first = rocket + fuel            # satellite stays on the books at 1.10x, rocket and fuel are spent
    lost_reuse = rocket_reuse + fuel
    cash_out = sat_cost + rocket + fuel
    rows.append((label, q, price(q), rev, lost_first / rev, lost_reuse / rev, cash_out / rev, rev * left - lost_first + 0.10 * sat_cost))

out = [
    "# Break-even: one compute satellite on the Starter Lifter",
    "",
    f"Computed at tick {tick} ({left} ticks left, 2.5 s each). Source: `astro/breakeven.py`.",
    "",
    "## Costs",
    "",
    "| Item | USD |",
    "|---|---|",
    f"| Satellite ({sat_mass:.1f} t: frame, 1 cluster, 3 solar, 2 radiators, battery) | {sat_cost:,.0f} |",
    f"| Rocket, new | {rocket:,.0f} |",
    f"| Rocket, with recovered booster | {rocket_reuse:,.0f} |",
    f"| Fuel (415 t LOX, 91 t LCH4, 16 t LH2) | {fuel:,.0f} |",
    f"| **Cash out, first launch** | **{sat_cost + rocket + fuel:,.0f}** |",
    "",
    "The satellite is not a loss: NEV counts active off-Earth infrastructure at 1.10x. Only rocket and fuel are spent.",
    "",
    "## Break-even by market saturation",
    "",
    "| World compute supply | PFLOP per tick | Price | Revenue per tick | NEV break-even, first launch (ticks) | NEV break-even, reused booster (ticks) | Cash payback (ticks) | NEV gain if launched now |",
    "|---|---|---|---|---|---|---|---|",
]
for label, q, p, rev, be1, be2, pay, gain in rows:
    out.append(f"| {label} | {q:.0f} | {p:,.0f} | {rev:,.0f} | {be1:.0f} | {be2:.0f} | {pay:.0f} | {gain:,.0f} |")
worst = rows[-1]
out += [
    "",
    "## Reading",
    "",
    f"- 100 ticks is about 4 minutes. At today's price a satellite repays its launch in {rows[0][4]:.0f} ticks.",
    f"- Even at 10x saturation the launch repays in {worst[4]:.0f} ticks, so a launch stays worth it until about tick {MATCH_TICKS - worst[6]:.0f} on cash terms.",
    f"- Every tick of delay costs about {rows[0][3]:,.0f} USD per satellite at today's price.",
    "",
    "## Assumptions to verify",
    "",
    "- Build cost equals catalog `import_cost` times the spaceport multiplier (true for the starter rocket's cost basis).",
    "- Revenue only accrues while a ground dish sees the satellite (66% of ticks) and power and cooling hold at full duty.",
    "- Three solar arrays and two radiators are enough in LEO; the payload agent confirms this on the autonomy stand.",
    "- The upper stage is treated as fully spent; any salvage value improves the result.",
]
(ROOT / "astro" / "BREAKEVEN.md").write_text("\n".join(out) + "\n")
print("\n".join(out))
