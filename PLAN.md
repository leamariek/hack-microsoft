# Plan: Star Fleet in Space Race

Event: Systems of Intelligence, Microsoft Mountain View, 2026-12-12. Site: https://mntnview-hack.durableintel.com/

## Goal

| Gate | When | Proof |
|---|---|---|
| Floor judging | 3:00 PM at the table | Agents with distinct jobs deciding without input, the guard refusing what breaks policy, a restart that repeats no order |
| Finals | 4:30 PM | Net economic value: cash plus hardware in orbit (active off-Earth hardware counts 1.10 times) minus debt. The stack runs unattended |

## Path

| Step | Done when |
|---|---|
| Qualify the 3-stage vehicle for `meo_ring` or `geo_ring` | 50 local dispersion seeds pass, then one flight-stand pass, entry in `agents/swarm/qualified.json` |
| Qualify the satellite's onboard program | autonomy-stand pass in `kessler_debris` and `orbital_conjunction` |
| Executor takes orders | `ground/cycle.py` flies an order from `agents/swarm/orders/`, confirmed by receipts |
| First earning satellite | income per tick above 0 in `python3 finance/track.py` |
| Azure and Durable | one replica holds the single ingestor, journal rows mirrored to Durable |

## Roles

| | Owns |
|---|---|
| Lea | Policy envelope, keys, Azure login, ground segment and agent swarm |
| Martin | Flight software, local twin, debris monitor |

State, services and rules: `README.md`.
