"""Order to cycle configuration: turns a mission order the guard accepted into what ground/cycle.py flies.

  python3 ground/cycle.py --dry-run --order agents/swarm/orders/order-3200.json

Inputs, all read only:
  order        agents/swarm/orders/order-<tick>.json: {"tick", "order": {decision, destination, vehicle, payload,
               count, est_cost_usd, ...}, "guard": reason}
  qualified    agents/swarm/qualified.json: the vehicle must be qualified for the destination, its ascent program
               listed for it, the satellite's autonomy program must have passed every required scenario
  policy       agents/swarm/policy.json: forbidden nodes, collision-risk limit, spend cap, cash floor
  profile      ground/profiles/<vehicle>.json: the flight recipe the order does not carry (blueprint, programs,
               propellant, costs, staging node and transfer dv limit per destination, payload blueprints)
  approval     ground/state/cycle_approval.json: {"approved": true, "order": "<file name>", "order_sha256": "<hex>"}
               plus optional spend_cap, cash_floor, max_waves, wave_max, which may only tighten

The static guard checks run again here with the swarm's own guard.py (the live gates in cycle.py re-check risk and
cash before every spend). Anything the adapter cannot back with a file is a refusal, never a default.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SWARM = ROOT / "agents" / "swarm"
PROFILES = HERE / "profiles"
sys.path.insert(0, str(HERE))
import cycle as C  # noqa: E402

TIGHTEN = {"spend_cap": min, "cash_floor": max, "max_waves": min, "wave_max": min}


class OrderRefused(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


def _guard():
    sys.path.insert(0, str(SWARM))
    import guard  # noqa: E402
    return guard


def kits_per_rocket(count: int, max_kits: int) -> int:
    """Largest kit count per rocket that divides the order exactly: never fly more satellites than ordered."""
    return max(d for d in range(1, max(1, min(count, max_kits)) + 1) if count % d == 0)


def order_overrides(doc: dict, qualified: dict, policy: dict, profiles_dir: Path = PROFILES) -> tuple[dict, dict]:
    """(cycle overrides, report). Raises OrderRefused with every reason at once."""
    errs, notes = [], []
    o = doc.get("order", doc)
    dest, vehicle = o.get("destination"), o.get("vehicle")
    verdict, why = _guard().check_mission(o, {"cash": float("inf"), "spent": 0.0, "node_risk": {dest: 0.0}},
                                          policy, qualified)
    if verdict != "accepted":
        errs.append(f"guard ({verdict}): {why}")
    prof_path = profiles_dir / f"{vehicle}.json"
    if not vehicle or not prof_path.exists():
        raise OrderRefused(errs + [f"no flight profile {prof_path.relative_to(ROOT) if vehicle else 'for empty vehicle'}"])
    prof = json.loads(prof_path.read_text())
    bp = prof["rocket_blueprint"]
    if bp != vehicle:
        errs.append(f"profile {prof_path.name} is for blueprint {bp}, order names {vehicle}")
    dprof = (prof.get("destinations") or {}).get(dest)
    if dprof is None:
        errs.append(f"profile {prof_path.name} has no route to {dest}")
        dprof = {}
    if dest in policy.get("forbidden_nodes", []):
        errs.append(f"{dest} is forbidden by policy")
    stg = dprof.get("staging_node")
    if stg and not (dprof.get("transfer_max_dv_kms") or dprof.get("transfer_windows")):
        errs.append(f"route to {dest} has no transfer_max_dv_kms or transfer_windows: tof_hours would be a guess")
    # payload: the order's free text must name exactly one payload of the profile
    text = str(o.get("payload", "")).lower()
    hits = [k for k, p in (prof.get("payloads") or {}).items() if any(m in text for m in p.get("match", [k]))]
    if len(hits) != 1:
        errs.append(f"payload {o.get('payload')!r} matches {hits or 'no'} profile payloads "
                    f"{sorted(prof.get('payloads') or {})}: exactly one required")
    pay = prof["payloads"][hits[0]] if len(hits) == 1 else {}
    progs = qualified.get("programs", {})
    asc = prof.get("ascent_program")
    if not (asc in progs and progs[asc].get("vehicle") == bp and progs[asc].get("phase", "ascent") == "ascent"):
        errs.append(f"ascent program {asc!r} is not qualified for {bp} in qualified.json")
    need = set(policy.get("required_autonomy_scenarios", []))
    auto = qualified.get("autonomy", {})
    for role, prog in (("satellite", pay.get("autonomy_program")), ("stage", prof.get("stage_autonomy_program"))):
        if role == "stage" and not prog:
            continue
        sc = auto.get(prog)
        sc = set(sc.get("scenarios", []) if isinstance(sc, dict) else (sc or []))
        if prog not in auto or not need <= sc:
            errs.append(f"{role} autonomy program {prog!r} has not passed the autonomy stand in {sorted(need)}")
    if not prof.get("stage_autonomy_program"):
        notes.append("no stage autonomy program: the spent stage is unmanaged at the staging node and in transit "
                     "until it is scrapped at the destination")
    try:
        count = int(o.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    if count < 1:
        errs.append(f"order count {o.get('count')!r} is not a positive number of satellites")
    max_kits = int(prof.get("max_kits_per_rocket", 1))
    kt_mass, cap_t = float(pay.get("kit_t", 0)), float(prof.get("cargo_capacity_t", 0))
    if kt_mass and cap_t:
        max_kits = min(max_kits, int(cap_t // kt_mass))
    if pay and max_kits < 1:
        errs.append(f"one kit of {kt_mass} t exceeds the cargo capacity {cap_t} t")
    est = float(o.get("est_cost_usd") or 0)
    if errs:
        raise OrderRefused(errs)
    k = kits_per_rocket(count, max_kits)
    rockets = count // k
    est_cost = {"rocket": float(prof["est_cost"]["rocket"]), "kit": float(pay["kit_usd"]),
                "fuel": float(prof["est_cost"]["fuel"])}
    ov = {
        "order": None, "rocket_blueprint": bp, "sat_blueprint": pay["sat_blueprint"],
        "node": prof.get("pad", C.DEFAULTS["node"]), "destination": dest, "staging_node": stg,
        "azimuth_deg": float(prof["azimuth_deg"]), "ascent_program": asc, "booster_program": None,
        "autonomy_program": pay["autonomy_program"], "stage_autonomy_program": prof.get("stage_autonomy_program"),
        "per_rocket_t": prof["per_rocket_t"], "refuel_t": prof["refuel_t"], "fuel_full_t": float(prof["fuel_full_t"]),
        "est_cost": est_cost, "kits_per_rocket": k, "wave_max": 1, "max_waves": rockets,
        "spend_cap": min(est + 1.0, float(policy["spend_cap_usd"]) if policy.get("spend_cap_usd") is not None else float("inf")),  # +1: the order carries the estimate rounded to a dollar
        "cash_floor": max(float(policy["cash_floor_usd"]), C.DEFAULTS["cash_floor"]),
        "max_collision_risk_pct": float(policy["max_collision_risk_pct"]),
        "transfer_max_dv_kms": dprof.get("transfer_max_dv_kms"), "transfer_windows": dprof.get("transfer_windows"),
        "transfer_mode": dprof.get("transfer_mode"),
    }
    for key in ("staging_wait_ticks", "max_staging_wait_ticks", "window_wait_ticks", "max_staging_risk_pct"):
        if key in dprof:
            ov[key] = dprof[key]
    per = C.unit_cost({**C.DEFAULTS, **ov}, None) * C.DEFAULTS["cost_margin"]
    if per * rockets > ov["spend_cap"]:
        notes.append(f"our estimate {per * rockets:,.0f} USD (incl. margin) is above the order's cap "
                     f"{ov['spend_cap']:,.0f}: the daemon will stop at 'spend cap reached' before building")
    report = {"order_tick": doc.get("tick"), "destination": dest, "vehicle": bp, "payload": hits[0], "count": count,
              "kits_per_rocket": k, "rockets": rockets, "est_per_rocket_incl_margin": round(per),
              "spend_cap": ov["spend_cap"], "profile": str(prof_path.relative_to(ROOT)),
              "profile_status": prof.get("_status", ""), "notes": notes}
    return ov, report


def approval_check(approval: dict | None, name: str, sha: str) -> tuple[bool, list[str], dict]:
    """(approved, errors, tightening overrides). The approval names the exact order file and its hash."""
    if not approval:
        return False, ["no approval file: --live would refuse"], {}
    errs, tight = [], {}
    for k, v in approval.items():
        if k.startswith("_") or k in ("approved", "order", "order_sha256"):
            continue
        if k in TIGHTEN:
            tight[k] = v
        else:
            errs.append(f"approval key {k!r} cannot change an order (allowed: {sorted(TIGHTEN)})")
    if approval.get("order") != name:
        errs.append(f"approval names order {approval.get('order')!r}, not {name!r}")
    if approval.get("order_sha256") != sha:
        errs.append("approval order_sha256 does not match the order file (changed since Lea approved, or missing)")
    if approval.get("approved") is not True:
        errs.append("approval file says approved != true")
    return not errs, errs, tight


def build(order_path: Path, approval_path: Path | None = None, tighten: dict | None = None,
          qualified_path: Path | None = None, policy_path: Path | None = None,
          profiles_dir: Path = PROFILES) -> tuple[dict, dict]:
    raw = order_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    doc = json.loads(raw)
    qualified = json.loads((qualified_path or SWARM / "qualified.json").read_text())
    policy = json.loads((policy_path or SWARM / "policy.json").read_text())
    ov, report = order_overrides(doc, qualified, policy, profiles_dir)
    approval = json.loads(approval_path.read_text()) if approval_path and approval_path.exists() else None
    ok, aerrs, tight = approval_check(approval, order_path.name, sha)
    for k, v in {**tight, **(tighten or {})}.items():
        ov[k] = TIGHTEN[k](ov[k], v) if k in TIGHTEN else ov[k]
    ov["approved"] = ok
    ov["order"] = {"file": order_path.name, "sha256": sha}
    cfg = C.load_config(None, ov)
    report.update(sha256=sha, approval_errors=aerrs, qualified_file=str(qualified_path or SWARM / "qualified.json"),
                  approval_template={"approved": True, "order": order_path.name, "order_sha256": sha})
    return cfg, report
