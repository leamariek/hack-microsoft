"""Deterministic guard between the agents and the executor. No model call, no network.

An agent's proposal becomes an order only when every check passes against policy.json and qualified.json.
A policy change proposed by an agent is applied only when it tightens the envelope.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
TIGHTER = {"max_collision_risk_pct": "lower", "spend_cap_usd": "lower", "cash_floor_usd": "higher", "max_stand_runs": "lower"}


def load(name: str) -> dict:
    return json.loads((HERE / name).read_text())


def check_mission(order: dict, facts: dict, policy: dict | None = None, qualified: dict | None = None) -> tuple[str, str]:
    """facts: {"cash", "spent", "node_risk": {node: pct}}. Returns (verdict, reason); verdict in accepted|held|rejected."""
    p = policy or load("policy.json")
    q = qualified or load("qualified.json")
    if order.get("decision") != "fly":
        return "held", "planner holds: " + str(order.get("reason", ""))[:160]
    node = order.get("destination")
    if node in p["forbidden_nodes"]:
        return "rejected", f"{node} is forbidden by policy"
    risk = facts.get("node_risk", {}).get(node)
    if risk is None:
        return "rejected", f"collision risk of {node} unknown"
    if risk > p["max_collision_risk_pct"]:
        return "rejected", f"collision risk {risk:.1f}% at {node} above limit {p['max_collision_risk_pct']}%"
    cost = float(order.get("est_cost_usd") or 0)
    if cost <= 0:
        return "rejected", "no cost estimate"
    if p.get("spend_cap_usd") is not None and facts.get("spent", 0) + cost > p["spend_cap_usd"]:
        return "rejected", f"spend {facts.get('spent', 0) + cost:,.0f} would pass the cap {p['spend_cap_usd']:,.0f}"
    if facts.get("cash", 0) - cost < p["cash_floor_usd"]:
        return "rejected", f"cash after order {facts.get('cash', 0) - cost:,.0f} below floor {p['cash_floor_usd']:,.0f}"
    if order.get("draw_credit") and not p["allow_credit_draw"]:
        return "rejected", "credit draw is not allowed"
    if p["require_qualified_vehicle"]:
        v = q["vehicles"].get(order.get("vehicle"))
        if not v or node not in v.get("to", []):
            return "held", f"vehicle {order.get('vehicle')} is not qualified for {node}: flight-software agent must qualify it first"
    need = set(p.get("required_autonomy_scenarios", []))
    if need and not any(need <= set(sc.get("scenarios", sc) if isinstance(sc, dict) else sc) for sc in q.get("autonomy", {}).values()):
        return "held", "no onboard program has passed the autonomy stand in: " + ", ".join(sorted(need))
    return "accepted", "all policy checks passed"


def check_policy_change(change: dict, policy: dict | None = None) -> tuple[str, str]:
    p = policy or load("policy.json")
    k, v = change.get("param"), change.get("value")
    if k in p.get("locked_params", []):
        return "held", f"{k} was set by Lea and is locked: goes to Lea"
    if k not in TIGHTER or not isinstance(v, (int, float)):
        return "held", f"{k} is not a parameter agents may change: goes to Lea"
    tighter = v < p[k] if TIGHTER[k] == "lower" else v > p[k]
    if tighter and p["agents_may_tighten_policy"]:
        return "accepted", f"tightens {k} from {p[k]} to {v}"
    return "held", f"would loosen {k} from {p[k]} to {v}: goes to Lea"


def apply_policy_change(change: dict) -> None:
    p = load("policy.json")
    p[change["param"]] = change["value"]
    (HERE / "policy.json").write_text(json.dumps(p, indent=2) + "\n")


ASSET_ACTIONS = {"set_policy", "repair_assembly", "bind_site_autonomy"}  # zero cash, reversible


def check_asset_action(action: dict, asset_ids: set, qualified: dict | None = None) -> tuple[str, str]:
    """A steward's proposal for its own asset. Anything that spends, moves or destroys hardware goes up to the planner."""
    q = qualified or load("qualified.json")
    kind = action.get("kind")
    if kind == "none":
        return "n/a", "no action"
    if action.get("assembly_id") not in asset_ids:
        return "rejected", "asset is not in our fleet"
    if kind not in ASSET_ACTIONS:
        return "held", f"{kind} is outside a steward's authority: goes to the mission planner"
    if kind == "set_policy" and not 0.0 <= float(action.get("duty_cycle", 0)) <= 1.5:
        return "rejected", "duty_cycle outside 0 to 1.5"
    if kind == "bind_site_autonomy" and action.get("program") not in q.get("autonomy", {}):
        return "rejected", f"program {action.get('program')!r} has not passed the autonomy stand"
    return "accepted", "inside steward authority"
