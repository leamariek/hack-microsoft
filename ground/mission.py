"""Mission file loading and validation (no network).

Mission JSON:
{"name": "mission1", "steps": [{"id": "build", "actions": [{...}], "hold_on_scrub": false,
   "timeout_ticks": 60, "expect_summary": ["Built"]}, ...]}
`expect_summary` (optional) is a list with one regex per action, matched against the receipt summary.
"""
from __future__ import annotations

import json
from pathlib import Path

SCHEMA = Path(__file__).resolve().parent.parent / "spacerace-docs" / "schema.json"

# Kinds that move money or the vehicle: sent live only with approval (see runner.require_approval).
SPEND_KINDS = {
    "build_earth_pad", "build_assembly", "refuel_assembly", "launch_transit", "spot_trade",
    "draw_credit", "post_market_order", "buy_depot_fuel", "commission_shipyard_build",
    "propose_p2p_contract", "submit_rfp_bid", "earth_surface_transfer", "repair_assembly",
    "subscribe_power_grid", "fire_mass_driver", "transfer_power", "propose_consortium",
}


class MissionError(ValueError):
    pass


def _schema_kinds() -> dict:
    if not SCHEMA.exists():
        return {}
    return {a["kind"]: a for a in json.loads(SCHEMA.read_text())["actions"]}


def validate_action(a: dict, kinds: dict) -> list[str]:
    errs = []
    kind = a.get("kind")
    if not kinds:
        return errs if kind else ["action without kind"]
    spec = kinds.get(kind)
    if spec is None:
        return [f"unknown kind {kind!r}"]
    allowed = set(spec["fields"]) | {"kind"}
    for k in a:
        if k not in allowed:
            errs.append(f"{kind}: unknown field {k!r} (server denies unknown fields)")
    for r in spec.get("required", []):
        nullable = "null" in str(spec["fields"].get(r, ""))  # docs call these optional
        if r not in a and not nullable:
            errs.append(f"{kind}: missing required field {r!r}")
    if kind == "launch_transit" and a.get("weather_override"):
        errs.append("launch_transit: weather_override=true is forbidden (launches through lightning risk)")
    return errs


def validate(m: dict) -> list[str]:
    errs = []
    if not m.get("name"):
        errs.append("mission needs a name")
    steps = m.get("steps")
    if not isinstance(steps, list) or not steps:
        return errs + ["mission needs a non-empty steps list"]
    kinds, seen = _schema_kinds(), set()
    for i, s in enumerate(steps):
        sid = s.get("id")
        if not sid or sid in seen:
            errs.append(f"step {i}: id missing or duplicate")
        seen.add(sid)
        acts = s.get("actions")
        if not isinstance(acts, list) or not 1 <= len(acts) <= 64:
            errs.append(f"step {sid}: 1..64 actions required")
            continue
        exp = s.get("expect_summary")
        if exp is not None and len(exp) != len(acts):
            errs.append(f"step {sid}: expect_summary must have one entry per action")
        for a in acts:
            errs += [f"step {sid}: {e}" for e in validate_action(a, kinds)]
    return errs


def load(path) -> dict:
    m = json.loads(Path(path).read_text())
    errs = validate(m)
    if errs:
        raise MissionError("; ".join(errs))
    return m


def spend_kinds_in(m: dict) -> set:
    return {a["kind"] for s in m["steps"] for a in s["actions"] if a["kind"] in SPEND_KINDS}
