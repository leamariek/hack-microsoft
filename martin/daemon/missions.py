"""Mission state machines. First mission: "first orbit" for asm_starter_lifter_1.

Steps (each advances only on its confirming receipt; a failed receipt halts the mission):
  buy        spot_trade lox / lch4 / lh2 at home (split at 500 t per trade)
  refuel     refuel_assembly with lox_tonnes / lch4_tonnes / lh2_tonnes
  qualify    optional HITL flight stand run ($2,000; needs --allow-test-stand)
  upload     upload_flight_software (phase ascent); captures gnc-* from created_id
  bind       bind_flight_software
  weather    wait for home clearance == "clear" and wind shear < limit (no action)
  launch     launch_transit to destination_node with launch_azimuth_deg
  flight     wait for the flight_playback packet; record outcome
  done

Mission state lives in control.db (missions + intents), so the daemon can be restarted at any
point; intents are keyed deterministically so a resend after a crash is deduplicated server-side.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from client import actions as A

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "spacerace-docs" / "catalog.json"
CHEMICAL = {"lox", "lh2", "lch4", "rp1"}
K_CHEM, K_OTHER = 0.00026, 0.0052          # physics.md section 6 AMM impact constants
ASK_MULT = 1.07                             # 1 + bid_ask_spread / 2


@dataclass
class Due:
    intent_id: str
    kind: str                     # action kind, or "test_stand_flight"
    payload: dict
    key: str
    step: str
    est_cost_usd: float = 0.0
    resend: bool = False          # ambiguous earlier attempt, same key


@dataclass
class Snapshot:
    """What the runner knows from the stream, passed to missions each tick."""
    tick: int | None = None
    cash: float | None = None
    debt: float | None = None
    home_spaceport_id: str | None = None
    clearance: str | None = None
    wind_shear_ms: float | None = None
    next_clear_eta_ticks: int | None = None
    in_transit: int | None = None
    assemblies: dict = field(default_factory=dict)
    epoch: int = 0
    last_seq: int = 0


# ---------------------------------------------------------------------------------------------
def spot_cost(hub: str, commodity: str, tonnes: float, catalog: dict | None = None) -> dict:
    """Estimated $ for buying `tonnes` at an Earth hub: mid (catalog spot_prices_by_hub, which
    already carries the spaceport's regional propellant multiplier) x 1.07 ask x the integral of
    the exponential AMM impact exp(k q) over 0..Q, i.e. ask * (exp(kQ) - 1) / k."""
    catalog = catalog or json.loads(CATALOG.read_text())
    prices = catalog["spot_prices_by_hub"]
    mid = prices.get(hub, prices["earth"])[commodity]
    k = K_CHEM if commodity in CHEMICAL else K_OTHER
    ask = mid * ASK_MULT
    cost = ask * (math.exp(k * tonnes) - 1.0) / k
    return {"commodity": commodity, "tonnes": tonnes, "mid": mid, "ask": ask,
            "last_unit_price": ask * math.exp(k * tonnes), "cost_usd": cost,
            "catalog_tick": catalog.get("tick")}


def propellant_split(cfg: dict) -> dict[str, float]:
    need: dict[str, float] = {}
    for st in cfg["propellant"]["stages"]:
        t, lf = float(st["tonnes"]), float(st["lox_fraction"])
        need["lox"] = need.get("lox", 0.0) + t * lf
        need[st["fuel"]] = need.get(st["fuel"], 0.0) + t * (1 - lf)
    return {k: round(v, 3) for k, v in need.items()}


class FirstOrbit:
    STEPS = ["buy", "refuel", "qualify", "upload", "bind", "weather", "launch", "flight", "done"]

    def __init__(self, cfg: dict, ledger, *, dry_run: bool, alert: Callable[[str], None],
                 flights: Callable[[int, int, str], list[dict]], root: Path = ROOT):
        self.cfg, self.ledger, self.dry, self.alert, self.flights, self.root = cfg, ledger, dry_run, alert, flights, root
        self.mid = cfg["mission_id"]
        self.attempt = int(cfg.get("attempt", 1))
        self.asm = cfg["assembly_id"]
        self._mem: dict | None = None           # dry-run state is in memory only

    # persistence -------------------------------------------------------------------------
    def state(self) -> dict:
        if self.dry:
            if self._mem is None:
                saved = self.ledger.mission(self.mid)
                self._mem = saved or {"step": "buy", "status": "running", "data": {}}
            return self._mem
        return self.ledger.mission(self.mid) or {"step": "buy", "status": "running", "data": {}}

    def save(self, st: dict) -> None:
        if self.dry:
            self._mem = st
        else:
            self.ledger.save_mission(self.mid, st["step"], st["status"], st["data"])

    def key(self, name: str) -> str:
        return A.idem_key(f"{self.mid}-{name}", f"a{self.attempt}")

    def iid(self, name: str) -> str:
        return f"{self.mid}/a{self.attempt}/{name}"

    # step contents -----------------------------------------------------------------------
    def hub(self, snap: Snapshot) -> str:
        return self.cfg.get("hub") or snap.home_spaceport_id or "earth"

    def step_actions(self, step: str, snap: Snapshot, data: dict) -> list[tuple[str, str, dict, float]]:
        """(name, kind, payload, est_cost) for an action step."""
        c = self.cfg
        if step == "buy":
            out = []
            hub = self.hub(snap)
            node = c.get("spot_node_id") or hub
            for com, t in propellant_split(c).items():
                est = spot_cost(hub, com, t)["cost_usd"]
                trades = A.split_spot_buys(node, com, t)
                for i, a in enumerate(trades):
                    out.append((f"buy-{com}-{i + 1}", a["kind"], a, est * a["delta_tonnes"] / t))
            return out
        if step == "refuel":
            need = propellant_split(c)
            a = A.refuel_assembly(self.asm, lox_tonnes=need.get("lox"), lch4_tonnes=need.get("lch4"),
                                  lh2_tonnes=need.get("lh2"), rp1_tonnes=need.get("rp1"))
            return [("refuel", a["kind"], a, 0.0)]
        if step == "qualify":
            h = c.get("hitl") or {}
            src = self.source()
            body = {"blueprint_id": h.get("blueprint_id", "bp_starter_lifter_mk1"), "phase": "ascent",
                    "script": src, "launch_azimuth_deg": c["launch"]["launch_azimuth_deg"],
                    "payload_mass_t": h.get("payload_mass_t", 0.0)}
            if h.get("dispersion_seed") is not None:
                body["dispersion_seed"] = h["dispersion_seed"]
            return [("qualify", "test_stand_flight", body, 2000.0)]
        if step == "upload":
            fs = c["flight_software"]
            a = A.upload_flight_software(fs["name"], fs.get("phase", "ascent"), self.source())
            return [("upload", a["kind"], a, 0.0)]
        if step == "bind":
            fs = c["flight_software"]
            pid = data.get("program_id") or "<gnc-* from upload receipt>"
            a = A.bind_flight_software(self.asm, fs.get("phase", "ascent"), pid)
            return [("bind", a["kind"], a, 0.0)]
        if step == "launch":
            L = c["launch"]
            a = A.launch_transit(self.asm, L["destination_node"], launch_azimuth_deg=float(L["launch_azimuth_deg"]),
                                 cargo=L.get("cargo") or None, weather_override=L.get("weather_override"))
            return [("launch", a["kind"], a, 0.0)]
        return []

    def source(self) -> str:
        p = Path(self.cfg["flight_software"]["source_path"])
        return (p if p.is_absolute() else self.root / p).read_text()

    def weather_ok(self, snap: Snapshot) -> tuple[bool, str]:
        lim = float(self.cfg["weather"]["max_wind_shear_ms"])
        ok = snap.clearance == "clear" and snap.wind_shear_ms is not None and snap.wind_shear_ms < lim
        return ok, f"clearance={snap.clearance} shear={snap.wind_shear_ms} (< {lim})"

    def enabled(self, step: str) -> bool:
        if step == "qualify":
            return bool((self.cfg.get("hitl") or {}).get("enabled"))
        if step == "buy":
            return not self.cfg.get("skip_purchase", False)
        return True

    # main --------------------------------------------------------------------------------
    def tick(self, snap: Snapshot) -> list[Due]:
        st = self.state()
        if st["status"] != "running":
            return []
        for _ in range(len(self.STEPS)):
            step = st["step"]
            if step == "done":
                st["status"] = "done"
                self.save(st)
                return []
            if not self.enabled(step):
                st["step"] = self.next(step)
                self.save(st)
                continue
            if step == "weather":
                ok, why = self.weather_ok(snap)
                st["data"]["weather_note"] = why
                if not ok:
                    self.save(st)
                    return []
                st["step"] = "launch"
                self.save(st)
                continue
            if step == "flight":
                d = st["data"]
                fl = self.flights(d.get("launch_epoch", snap.epoch), d.get("launch_seq", 0), self.asm)
                if not fl:
                    return []
                f = fl[0]
                d["flight"] = {k: f.get(k) for k in ("id", "outcome", "diagnostic", "to_node", "achieved_apoapsis_m",
                                                     "achieved_periapsis_m", "propellant_remaining_t", "tick")}
                if f.get("outcome") != "success":
                    self.alert(f"[{self.mid}] flight {f.get('id')} outcome {f.get('outcome')}: {f.get('diagnostic')}")
                st["step"] = "done"
                st["status"] = "done"
                self.save(st)
                return []
            # action step
            items = self.step_actions(step, snap, st["data"])
            if self.dry:
                return [Due(self.iid(n), k, p, self.key(n), step, est) for n, k, p, est in items]
            rows = []
            for n, k, p, est in items:
                rows.append(self.ledger.plan(self.iid(n), p, self.key(n), mission=self.mid, step=step,
                                             est_cost_usd=est) if k != "test_stand_flight" else
                            self.ledger.plan(self.iid(n), dict(p, kind="test_stand_flight"), self.key(n),
                                             mission=self.mid, step=step, est_cost_usd=est))
            failed = [r for r in rows if r["state"] == "failed"]
            if failed:
                r = failed[0]
                st["status"] = "halted"
                st["data"]["halt"] = f"{step}: {r['id']} failed: {r['summary']}"
                self.save(st)
                self.alert(f"[{self.mid}] HALTED at {step}: {r['id']} failed receipt: {r['summary']}")
                return []
            if all(r["state"] == "confirmed" for r in rows):
                self.on_complete(step, rows, st["data"])
                if st["status"] != "running":
                    self.save(st)
                    return []
                st["step"] = self.next(step)
                self.save(st)
                continue
            self.save(st)
            self.check_overdue(rows, snap, st)
            due = []
            for r in rows:
                if r["state"] in ("planned", "ambiguous"):
                    if r["state"] == "ambiguous" and r["kind"] == "test_stand_flight":
                        continue          # never resend a metered stand run; human reconciles
                    due.append(Due(r["id"], r["kind"], json.loads(r["payload"]), r["idempotency_key"], step,
                                   r["est_cost_usd"], resend=r["state"] == "ambiguous"))
            return due
        return []

    def next(self, step: str) -> str:
        return self.STEPS[self.STEPS.index(step) + 1]

    def on_complete(self, step: str, rows, data: dict) -> None:
        if step == "upload":
            r = rows[0]
            pid = r["created_id"]
            if not pid:
                import re
                m = re.search(r"gnc-[A-Za-z0-9_-]+", r["summary"] or "")
                pid = m.group(0) if m else self.cfg["flight_software"]["name"]  # bind accepts the name
            data["program_id"] = pid
        if step == "launch":
            r = rows[0]
            data["transit_id"] = r["created_id"]
            data["launch_seq"] = r["receipt_seq"]
            data["launch_epoch"] = r["epoch_at_send"]
        if step == "qualify":
            data["qualify"] = rows[0]["summary"]

    def check_overdue(self, rows, snap: Snapshot, st: dict) -> None:
        lim = int(self.cfg.get("max_receipt_wait_ticks", 8))
        for r in rows:
            if r["state"] == "sent" and r["tick_sent"] is not None and snap.tick is not None \
                    and snap.tick - r["tick_sent"] > lim and not st["data"].get(f"overdue:{r['id']}"):
                st["data"][f"overdue:{r['id']}"] = True
                self.save(st)
                self.alert(f"[{self.mid}] no receipt for {r['id']} after {snap.tick - r['tick_sent']} ticks "
                           f"(sent T{r['tick_sent']}); not resending blindly")

    # dry-run plan -----------------------------------------------------------------------
    def plan_lines(self, snap: Snapshot) -> list[str]:
        c = self.cfg
        hub = self.hub(snap)
        lines = [f"first-orbit plan '{self.mid}' attempt a{self.attempt} for {self.asm} at {hub}"]
        need = propellant_split(c)
        total = 0.0
        lines.append("  propellant need: " + ", ".join(f"{k} {v:.2f} t" for k, v in need.items()))
        for com, t in need.items():
            e = spot_cost(hub, com, t)
            total += e["cost_usd"]
            lines.append(f"    {com:5s} {t:8.2f} t  mid ${e['mid']:.2f}/t  ask ${e['ask']:.2f}/t  "
                         f"last unit ${e['last_unit_price']:.2f}/t  est ${e['cost_usd']:,.0f}")
        lines.append(f"  ESTIMATED PROPELLANT COST: ${total:,.0f} (catalog tick {spot_cost(hub, 'lox', 1)['catalog_tick']}, "
                     f"live mid may have drifted)")
        src = self.source()
        lines.append(f"  flight software: {c['flight_software']['source_path']} {len(src.encode())} B "
                     f"sha256 {hashlib.sha256(src.encode()).hexdigest()[:12]}")
        for step in self.STEPS[:-1]:
            if not self.enabled(step):
                lines.append(f"  [{step}] skipped by config")
                continue
            if step == "weather":
                lines.append(f"  [weather] wait for clear and shear < {c['weather']['max_wind_shear_ms']} m/s "
                             f"(now {snap.clearance}, {snap.wind_shear_ms} m/s)")
                continue
            if step == "flight":
                lines.append("  [flight] wait for flight_playback for the assembly; record outcome")
                continue
            for n, k, p, est in self.step_actions(step, snap, {}):
                show = dict(p)
                if "source" in show:
                    show["source"] = f"<{len(show['source'])} chars>"
                if "script" in show:
                    show["script"] = f"<{len(show['script'])} chars>"
                lines.append(f"  [{step}] key={self.key(n)} est=${est:,.0f} {json.dumps(show, separators=(',', ':'))}")
        return lines
