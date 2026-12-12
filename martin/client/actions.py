"""Action builders validated against spacerace-docs/schema.json.

Every builder returns a plain dict ready for POST /v1/company/actions. Validation fails loudly
(SchemaError) on any field the schema does not list for that kind, on missing required fields,
and on enum values the schema does not know. The server uses deny_unknown_fields, so a typo
here would reject the whole batch.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "spacerace-docs" / "schema.json"
SPOT_TRADE_MAX_T = 500.0


class SchemaError(ValueError):
    pass


@lru_cache(maxsize=1)
def schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text())


@lru_cache(maxsize=1)
def action_specs() -> dict[str, dict]:
    out = {}
    for a in schema()["actions"]:
        out[a["kind"]] = {"fields": set(a["fields"]), "required": set(a["required"]) - {"kind"},
                          "types": a["fields"]}
    return out


def _enums() -> dict[str, set]:
    e = schema()["enums"]
    return {"commodity": set(e["commodities"]), "phase": set(e["flight_phases"]),
            "side": set(e["order_sides"]), "transfer_mode": set(e["transfer_modes"]),
            "propellant": set(e["propellants"]), "service_kind": set(e["service_kinds"]),
            "module": set(e["modules"])}


# field name -> enum it must belong to (scalar fields only)
_ENUM_FIELDS = {"commodity": "commodity", "phase": "phase", "side": "side",
                "transfer_mode": "transfer_mode", "service_kind": "service_kind",
                "extract_target": "commodity", "frame": "module"}
# fields that are {commodity: tonnes} maps
_COMMODITY_MAPS = {"cargo", "propellant"}
# required fields that may legitimately be null (schema says "CompanyId | null")
_NULLABLE_REQUIRED = {("send_comms", "recipient_id")}


def validate(action: dict) -> dict:
    kind = action.get("kind")
    specs = action_specs()
    if kind not in specs:
        raise SchemaError(f"unknown action kind {kind!r}")
    spec = specs[kind]
    unknown = set(action) - spec["fields"] - {"kind"}
    if unknown:
        raise SchemaError(f"{kind}: field(s) not in schema: {sorted(unknown)}")
    for f in spec["required"]:
        if f not in action:
            raise SchemaError(f"{kind}: missing required field {f!r}")
        if action[f] is None and (kind, f) not in _NULLABLE_REQUIRED:
            raise SchemaError(f"{kind}: required field {f!r} is null")
    enums = _enums()
    for f, v in action.items():
        if f in _ENUM_FIELDS and v is not None and v not in enums[_ENUM_FIELDS[f]]:
            raise SchemaError(f"{kind}.{f}: {v!r} not in enum {_ENUM_FIELDS[f]}")
        if f in _COMMODITY_MAPS and v is not None:
            bad = set(v) - enums["commodity"]
            if bad:
                raise SchemaError(f"{kind}.{f}: unknown commodities {sorted(bad)}")
    if kind == "design_parametric_vehicle":
        for st in action.get("stages") or []:
            sbad = set(st) - set(schema()["types"]["StageSpec"])
            if sbad:
                raise SchemaError(f"StageSpec: unknown fields {sorted(sbad)}")
            if st.get("propellant") not in enums["propellant"]:
                raise SchemaError(f"StageSpec.propellant {st.get('propellant')!r}")
        for f, t in (("fairing", "FairingSpec"), ("heatshield", "HeatshieldSpec")):
            if action.get(f) is not None:
                sbad = set(action[f]) - set(schema()["types"][t])
                if sbad:
                    raise SchemaError(f"{t}: unknown fields {sorted(sbad)}")
        for m in action.get("modules") or []:
            if m not in enums["module"]:
                raise SchemaError(f"unknown module {m!r}")
    return action


def build(kind: str, **fields: Any) -> dict:
    """Generic validated builder for any of the 48 kinds. None-valued optionals are dropped
    (except nullable required fields)."""
    spec = action_specs().get(kind)
    if spec is None:
        raise SchemaError(f"unknown action kind {kind!r}")
    a = {"kind": kind}
    for k, v in fields.items():
        if v is None and k not in spec["required"]:
            continue
        a[k] = v
    return validate(a)


def idem_key(intent: str, stable_id: str | int) -> str:
    """Deterministic key `<intent>-<stable id>`: the same intent re-sent after a restart carries
    the same key, so the server deduplicates it."""
    raw = f"{intent}-{stable_id}"
    key = re.sub(r"[^A-Za-z0-9_.:-]", "_", raw)
    if len(key) > 120:
        raise ValueError(f"idempotency key too long: {key}")
    return key


# --- builders for the actions we need first ------------------------------------------------

def spot_trade(node_id: str, commodity: str, delta_tonnes: float) -> dict:
    if abs(delta_tonnes) > SPOT_TRADE_MAX_T:
        raise SchemaError(f"spot_trade |delta_tonnes| {delta_tonnes} > {SPOT_TRADE_MAX_T}")
    if delta_tonnes == 0:
        raise SchemaError("spot_trade delta_tonnes is 0")
    return build("spot_trade", node_id=node_id, commodity=commodity, delta_tonnes=float(delta_tonnes))


def split_spot_buys(node_id: str, commodity: str, tonnes: float) -> list[dict]:
    out, left = [], round(float(tonnes), 3)
    while left > 1e-9:
        q = min(left, SPOT_TRADE_MAX_T)
        out.append(spot_trade(node_id, commodity, round(q, 3)))
        left = round(left - q, 3)
    return out


def refuel_assembly(assembly_id: str, *, lox_tonnes=None, lch4_tonnes=None, lh2_tonnes=None,
                    rp1_tonnes=None, xenon_tonnes=None, from_assembly_id=None) -> dict:
    return build("refuel_assembly", assembly_id=assembly_id, from_assembly_id=from_assembly_id,
                 lox_tonnes=lox_tonnes, lch4_tonnes=lch4_tonnes, lh2_tonnes=lh2_tonnes,
                 rp1_tonnes=rp1_tonnes, xenon_tonnes=xenon_tonnes)


def upload_flight_software(name: str, phase: str, source: str) -> dict:
    if len(source.encode()) > 24576:
        raise SchemaError(f"flight software source {len(source.encode())} B > 24576 B")
    if "def step(" not in source:
        raise SchemaError("flight software source has no `def step(`")
    return build("upload_flight_software", name=name, phase=phase, source=source)


def bind_flight_software(assembly_id: str, phase: str, program_id: str) -> dict:
    return build("bind_flight_software", assembly_id=assembly_id, phase=phase, program_id=program_id)


def launch_transit(assembly_id: str, destination_node: str | None = None, *,
                   launch_azimuth_deg: float | None = None, tof_hours: float | None = None,
                   cargo: dict | None = None, kits: list | None = None, transfer_mode: str | None = None,
                   entry_fpa_deg: float | None = None, weather_override: bool | None = None,
                   target_body: str | None = None, target_lat_deg: float | None = None,
                   target_lon_deg: float | None = None) -> dict:
    """Earth surface launch: pass launch_azimuth_deg. Orbital/inter-body: pass tof_hours."""
    land_anywhere = target_body is not None
    if land_anywhere and (target_lat_deg is None or target_lon_deg is None):
        raise SchemaError("land-anywhere needs target_body + target_lat_deg + target_lon_deg")
    if destination_node is None and not land_anywhere:
        raise SchemaError("launch_transit needs destination_node or target_body/lat/lon")
    if (launch_azimuth_deg is None) == (tof_hours is None):
        raise SchemaError("launch_transit: give exactly one of launch_azimuth_deg (Earth launch) "
                          "or tof_hours (orbital transfer)")
    if entry_fpa_deg is not None and not -89 <= entry_fpa_deg <= -0.1:
        raise SchemaError("entry_fpa_deg out of -89..-0.1")
    return build("launch_transit", assembly_id=assembly_id, destination_node=destination_node,
                 launch_azimuth_deg=launch_azimuth_deg, tof_hours=tof_hours, cargo=cargo or None,
                 kits=kits or None, transfer_mode=transfer_mode, entry_fpa_deg=entry_fpa_deg,
                 weather_override=weather_override, target_body=target_body,
                 target_lat_deg=target_lat_deg, target_lon_deg=target_lon_deg)


def draw_credit(amount: float) -> dict:
    if amount <= 0:
        raise SchemaError("draw_credit amount must be > 0")
    return build("draw_credit", amount=float(amount))


def repay_credit(amount: float) -> dict:
    if amount <= 0:
        raise SchemaError("repay_credit amount must be > 0")
    return build("repay_credit", amount=float(amount))


def post_market_order(node_id: str, commodity: str, side: str, limit_price: float, quantity: float,
                      ttl_ticks: int | None = None) -> dict:
    if not 0 < quantity <= 500:
        raise SchemaError("post_market_order quantity must be in (0, 500]")
    if ttl_ticks is not None and not 1 <= ttl_ticks <= 1000:
        raise SchemaError("ttl_ticks out of 1..1000")
    return build("post_market_order", node_id=node_id, commodity=commodity, side=side,
                 limit_price=float(limit_price), quantity=float(quantity), ttl_ticks=ttl_ticks)


def cancel_market_order(order_id: str) -> dict:
    return build("cancel_market_order", order_id=order_id)


def submit_rfp_bid(rfp_id: str, ask_payout: float) -> dict:
    return build("submit_rfp_bid", rfp_id=rfp_id, ask_payout=float(ask_payout))


def set_policy(assembly_id: str, **opts) -> dict:
    if "priority" in opts and opts["priority"] is not None and not 1 <= opts["priority"] <= 5:
        raise SchemaError("priority out of 1..5")
    if "duty_cycle" in opts and opts["duty_cycle"] is not None and not 0 <= opts["duty_cycle"] <= 1.5:
        raise SchemaError("duty_cycle out of 0..1.5")
    return build("set_policy", assembly_id=assembly_id, **opts)


def build_assembly(blueprint_id: str, node_id: str, *, label=None, packed=None, insured=None,
                   use_local_fabrication=None) -> dict:
    if label is not None and len(label) > 64:
        raise SchemaError("label > 64 chars")
    return build("build_assembly", blueprint_id=blueprint_id, node_id=node_id, label=label,
                 packed=packed, insured=insured, use_local_fabrication=use_local_fabrication)


def design_parametric_vehicle(name: str, stages: list[dict], **opts) -> dict:
    return build("design_parametric_vehicle", name=name, stages=stages, **opts)


def send_comms(topic: str, body: str, recipient_id: str | None = None) -> dict:
    # schema.json lists recipient_id as REQUIRED (nullable); actions.md says optional.
    # Always sending it (null = public broadcast) satisfies both readings.
    a = {"kind": "send_comms", "recipient_id": recipient_id, "topic": topic, "body": body}
    return validate(a)
