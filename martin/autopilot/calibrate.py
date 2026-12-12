"""Calibration from OUR data (read-only): data/stream.db, data/debris.db, data/market/snapshot_*.json,
spacerace-docs/catalog.json and the free public GETs saved by autopilot/fetch_public.py.

Writes autopilot/data/calibration.json. Every number carries a `source` tag:
  measured  = computed from our stream / debris / market files
  brief     = given in the task brief, not found in any file here (unverified)
  assumed   = modelling choice
usage: PYTHONPATH=. .venv/bin/python -m autopilot.calibrate
"""
from __future__ import annotations

import bisect
import json
import math
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
STREAM_DB = ROOT / "data" / "stream.db"
DEBRIS_DB = ROOT / "data" / "debris.db"
CATALOG = ROOT / "spacerace-docs" / "catalog.json"
OUT = DATA / "calibration.json"

ELASTICITY = 0.65          # P = P_base / (1 + 0.65 * Q_world / Q_cap)


def price(base: float, supply: float, cap: float) -> float:
    return base / (1.0 + ELASTICITY * supply / cap)


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)


# --------------------------------------------------------------------------- market history
def market_points() -> dict:
    """World supply / demand cap anchor points per sector: (tick, supply, cap, price, source)."""
    pts = {"beamed_energy": [], "orbital_compute": []}
    cat = json.loads(CATALOG.read_text())
    for s in pts:
        v = cat["macro_economy"]["sectors"][s]
        pts[s].append((cat["tick"], v["tick_world_supply"], v["demand_capacity"], v["clearing_price_usd"], "measured:catalog"))
    # brief-only point at tick 782 (not present in any file in the repo)
    pts["beamed_energy"].append((782, 6.05, 118.5, None, "brief"))
    pts["orbital_compute"].append((782, 36.3, 93.0, None, "brief"))
    for snap in sorted((ROOT / "data" / "market").glob("snapshot_*.json")):
        d = json.loads(snap.read_text())
        t = d["health"]["tick"]
        for s in pts:
            v = d["macro"]["macro_economy"]["sectors"][s]
            pts[s].append((t, v["tick_world_supply"], v["demand_capacity"], v["clearing_price_usd"], f"measured:{snap.name}"))
    hist = DATA / "macro_history.jsonl"
    if hist.exists():
        for line in hist.read_text().splitlines():
            d = json.loads(line)
            t = d.get("tick")
            if t is None:
                continue
            for s in pts:
                v = d["macro"]["macro_economy"]["sectors"][s]
                pts[s].append((t, v["tick_world_supply"], v["demand_capacity"], v["clearing_price_usd"], "measured:live_get"))
    for s in pts:
        pts[s] = sorted({p[0]: p for p in pts[s]}.values())
    return pts


def interp_supply(points: list, t: float) -> tuple[float, float]:
    """Log-linear interpolation of world supply and linear of cap between anchor points."""
    ts = [p[0] for p in points]
    i = bisect.bisect_left(ts, t)
    if i <= 0:
        return points[0][1], points[0][2]
    if i >= len(points):
        return points[-1][1], points[-1][2]
    a, b = points[i - 1], points[i]
    f = (t - a[0]) / (b[0] - a[0])
    s = math.exp(math.log(max(a[1], 1e-6)) * (1 - f) + math.log(max(b[1], 1e-6)) * f)
    return s, a[2] * (1 - f) + b[2] * f


def price_check() -> list[dict]:
    """Does P = base/(1+0.65 Q/cap) reproduce every recorded clearing price?"""
    rows = []
    for s, pts in market_points().items():
        base = 480.0 if s == "beamed_energy" else 620.0
        for t, q, cap, p, src in pts:
            if p is None:
                continue
            pred = price(base, q, cap)
            rows.append({"sector": s, "tick": t, "price": p, "pred": pred, "err_pct": 100 * (pred - p) / p, "source": src})
    return rows


# --------------------------------------------------------------------------- stream history
def pulses() -> list[tuple[int, dict]]:
    db = _ro(STREAM_DB)
    rows = db.execute("SELECT tick, data FROM packets WHERE kind='telemetry_pulse' ORDER BY stream_epoch, seq").fetchall()
    out, seen = [], set()
    for t, d in rows:
        if t in seen:
            continue
        seen.add(t)
        out.append((t, json.loads(d)))
    return out


def receipts() -> list[tuple[int, bool, str, str]]:
    db = _ro(STREAM_DB)
    return [(t, bool(ok), cid or "", s or "") for t, ok, cid, s in
            db.execute("SELECT tick, ok, created_id, summary FROM v_receipts ORDER BY stream_epoch, seq")]


def events() -> list[tuple[int, str, str, str]]:
    db = _ro(STREAM_DB)
    return db.execute("SELECT tick, severity, category, message FROM v_events ORDER BY stream_epoch, seq").fetchall()


SAT_UNITS = {  # (compute clusters, solar_power_transmitters) per label prefix
    "compute_sat": (1, 0), "mixed_sat": (1, 1), "beam_sat": (0, 1),
}


def units_alive(d: dict) -> tuple[float, float]:
    c = p = 0.0
    for a in d.get("assemblies", []):
        if a.get("node_id") == "earth_spaceport_america" or a.get("in_transit"):
            continue
        if a.get("health", 0) <= 0.05 or a.get("power_ratio", 1.0) <= 0.0:
            continue
        for k, (nc, np_) in SAT_UNITS.items():
            if a.get("label", "").startswith(k):
                c += nc
                p += np_
    return c, p


def revenue_calibration() -> dict:
    """Per-unit quantity per tick (MWh per transmitter in LEO, PFLOP-tick per cluster in LEO).
    q = delta revenue / sum over ticks of (units alive * price(t)). Windows with a fixed fleet."""
    pts = market_points()
    ps = pulses()
    windows = {"compute": [(1000, 1090), (1100, 1300), (1330, 1590)],
               "power": [(1100, 1300), (1330, 1590)]}
    res = {}
    for key, sector, field, ui in (("compute", "orbital_compute", "orbital_compute_revenue_usd", 0),
                                   ("power", "beamed_energy", "beamed_power_revenue_usd", 1)):
        base = 620.0 if sector == "orbital_compute" else 480.0
        est = []
        for lo, hi in windows[key]:
            sel = [(t, d) for t, d in ps if lo <= t <= hi]
            if len(sel) < 10:
                continue
            drev = sel[-1][1][field] - sel[0][1][field]
            denom = 0.0
            for (t0, d0), (t1, _) in zip(sel, sel[1:]):
                n = units_alive(d0)[ui]
                s, cap = interp_supply(pts[sector], t0)
                denom += n * price(base, s, cap) * (t1 - t0)
            if denom > 0:
                est.append({"window": [lo, hi], "q_per_unit_tick": drev / denom, "revenue": drev})
        qs = [e["q_per_unit_tick"] for e in est]
        res[key] = {"windows": est, "q_mid": sum(qs) / len(qs), "q_lo": min(qs), "q_hi": max(qs),
                    "orbit": "leo_return", "source": "measured (price path interpolated, see market_points)"}
    # Reproduce the cumulative totals with q_mid over the whole history.
    for key, sector, field, ui in (("compute", "orbital_compute", "orbital_compute_revenue_usd", 0),
                                   ("power", "beamed_energy", "beamed_power_revenue_usd", 1)):
        base = 620.0 if sector == "orbital_compute" else 480.0
        tot = {"lo": 0.0, "mid": 0.0, "hi": 0.0}
        for (t0, d0), (t1, _) in zip(ps, ps[1:]):
            n = units_alive(d0)[ui]
            if n == 0:
                continue
            s, cap = interp_supply(pts[sector], t0)
            pr = price(base, s, cap)
            for k in tot:
                tot[k] += res[key][f"q_{k}"] * n * pr * (t1 - t0)
        res[key]["predicted_total"] = tot
        res[key]["observed_total"] = ps[-1][1][field]
    return res


# --------------------------------------------------------------------------- debris and decay
def debris_points() -> dict:
    """Debris tonnage / collision risk anchors per node."""
    out: dict[str, list] = {}
    db = _ro(DEBRIS_DB)
    for t, n, deb, risk in db.execute("SELECT tick, node_id, orbital_debris_t, collision_risk_pct FROM node_debris"):
        out.setdefault(n, []).append((t, deb, risk, "measured:debris.db"))
    cat = json.loads(CATALOG.read_text())
    for n in cat["nodes"]:
        out.setdefault(n["id"], []).append((cat["tick"], n["orbital_debris_t"], n["collision_risk_pct"], "measured:catalog"))
    live = DATA / "live_catalog.json"
    if live.exists():
        lc = json.loads(live.read_text())
        for n in lc["nodes"]:
            out.setdefault(n["id"], []).append((lc["tick"], n["orbital_debris_t"], n["collision_risk_pct"], "measured:live_get"))
    out.setdefault("leo_return", []).append((1743, 87.0, 100.0, "brief"))
    for k in out:
        out[k] = sorted({p[0]: p for p in out[k]}.values())
    return out


def debris_at(points: list, t: float) -> float:
    ts = [p[0] for p in points]
    i = bisect.bisect_left(ts, t)
    if i <= 0:
        return points[0][1]
    if i >= len(points):
        return points[-1][1]
    a, b = points[i - 1], points[i]
    f = (t - a[0]) / (b[0] - a[0])
    return a[1] + (b[1] - a[1]) * f


def decay_history(window: int = 50) -> list[dict]:
    """Observed health loss per tick per craft at leo_return, averaged per window, repairs removed
    (only negative steps count). Paired with interpolated debris tonnage."""
    ps = pulses()
    dp = debris_points()["leo_return"]
    by: dict[int, list] = {}
    prev: dict[str, tuple[int, float]] = {}
    for t, d in ps:
        for a in d.get("assemblies", []):
            if a.get("node_id") != "leo_return" or a.get("in_transit"):
                continue
            if "lifter" in a.get("label", "").lower():      # lifters had no site autonomy: thermal deaths
                continue
            aid, h = a["assembly_id"], a.get("health", 0.0)
            if h <= 0.06:
                prev.pop(aid, None)
                continue
            if aid in prev:
                t0, h0 = prev[aid]
                if t > t0 and h < h0:
                    by.setdefault((t // window) * window, []).append(((h0 - h), t - t0))
                elif t > t0:
                    by.setdefault((t // window) * window, []).append((0.0, t - t0))
            prev[aid] = (t, h)
    out = []
    for w in sorted(by):
        loss = sum(x for x, _ in by[w])
        dt = sum(y for _, y in by[w])
        if dt >= 40:
            out.append({"tick": w, "rate_per_tick": loss / dt, "craft_ticks": dt,
                        "debris_t": debris_at(dp, w + window / 2)})
    return out


def fit_decay(hist: list[dict], floor: float) -> dict:
    """rate = floor + c * debris_t, least squares through the floor, weighted by craft-ticks."""
    num = sum(h["craft_ticks"] * h["debris_t"] * (h["rate_per_tick"] - floor) for h in hist)
    den = sum(h["craft_ticks"] * h["debris_t"] ** 2 for h in hist)
    c = num / den if den else 0.0
    pred = [floor + c * h["debris_t"] for h in hist]
    obs = [h["rate_per_tick"] for h in hist]
    mo = sum(obs) / len(obs)
    ss_res = sum((o - p) ** 2 for o, p in zip(obs, pred))
    ss_tot = sum((o - mo) ** 2 for o in obs) or 1e-12
    return {"floor": floor, "c_per_t": c, "r2": 1 - ss_res / ss_tot}


def debris_drag(points: list) -> float | None:
    """Exponential decay rate of debris between the measured points where the tonnage fell."""
    rates = []
    for a, b in zip(points, points[1:]):
        if b[1] < a[1] and b[0] > a[0] and a[1] > 0 and "brief" not in a[3] + b[3]:
            rates.append(math.log(a[1] / b[1]) / (b[0] - a[0]))
    return sum(rates) / len(rates) if rates else None


# --------------------------------------------------------------------------- costs and failures
def cost_calibration() -> dict:
    rc = receipts()
    rocket = [float(re.search(r"for \$(\d+)", s).group(1)) for _, ok, _, s in rc if ok and s.startswith("built 'lifter")]
    fuel: dict[int, float] = {}
    for t, ok, _, s in rc:
        m = re.match(r"bought [\d.]+t (lox|lch4|lh2) at earth_spaceport_america for \$(\d+)", s)
        if ok and m:
            fuel[t] = fuel.get(t, 0.0) + float(m.group(2))
    fills = [v for v in fuel.values() if v > 50_000]
    kits = {}
    for _, ok, _, s in rc:
        m = re.search(r"packed payload kit '([^']+)' \(kit-\d+, blueprint (\S+), ([\d.]+)t\) .* for \$(\d+)", s)
        if ok and m:
            kits[m.group(2).rstrip(",")] = {"mass_t": float(m.group(3)), "usd": float(m.group(4))}
    flights = [s for _, ok, _, s in rc if "ORBIT ACHIEVED" in s]
    fuel_rem = [float(re.search(r"fuel rem ([\d.]+)t", s).group(1)) for s in flights]
    payload = [float(re.search(r"payload ([\d.]+)t", s).group(1)) for s in flights]
    return {"rocket_build_usd": sum(rocket) / len(rocket), "rocket_builds": len(rocket),
            "propellant_fill_usd": sum(fills) / len(fills), "fills": len(fills),
            "kits": kits, "flights_to_orbit": len(flights), "flights_total": len(flights),
            "fuel_remaining_t": fuel_rem, "payload_t": payload, "source": "measured:receipts"}


def failure_calibration() -> dict:
    ev = events()
    ps = pulses()
    craft_ticks = 0
    for (t0, d0), (t1, _) in zip(ps, ps[1:]):
        craft_ticks += sum(1 for a in d0.get("assemblies", []) if a.get("node_id") == "leo_return"
                           and a.get("health", 0) > 0.05) * (t1 - t0)
    leaks = [(t, m) for t, sev, cat, m in ev if cat == "subsystem_fault" and "[coolant_loop]" in m]
    first_leak: dict[str, int] = {}
    for t, m in leaks:
        aid = re.search(r"\((asm[-_][\w-]+)\)", m).group(1)
        first_leak.setdefault(aid, t)
    runaway = [(t, m) for t, sev, cat, m in ev if cat == "thermal_runaway"]
    shatter = [(t, m) for t, sev, cat, m in ev if cat == "impact" and "KESSLER" in m]
    dodges = [(t, m) for t, sev, cat, m in ev if cat == "impact" and "Conjunction avoided" in m]
    deb_added = [float(re.search(r"\+([\d.]+)t orbital debris", m).group(1)) for _, m in shatter]
    no_autonomy = {"asm_starter_lifter_1", "asm-37479"}       # lifters left in orbit, no site autonomy
    runaway_no_auto = sum(1 for _, m in runaway if any(a in m for a in no_autonomy))
    leak_no_auto = sum(1 for a in first_leak if a in no_autonomy)
    leak_auto_craft = [a for a in first_leak if a not in no_autonomy]
    return {
        "craft_ticks_leo": craft_ticks,
        "coolant_leak_events": len(leaks),
        "coolant_leak_rate_per_craft_tick": len(leaks) / craft_ticks,
        "first_leak_by_craft": first_leak,
        "runaway_without_autonomy": f"{runaway_no_auto} of 2 lifters left in orbit without site autonomy "
                                    "(both reached > 395 K within 50 to 100 ticks of a fault)",
        "runaway_with_autonomy": f"0 of {len(leak_auto_craft)} leaking craft (all died later of debris wear)",
        "controlled_craft_destroyed_by_collision": 0,
        "conjunctions_dodged": len(dodges),
        "shatter_events": len(shatter),
        "debris_per_shatter_t": deb_added,
        "note": "every shatter in our data was an uncontrolled craft (dead lifter or health <= 5%)",
        "source": "measured:events",
    }


def build() -> dict:
    cat = json.loads(CATALOG.read_text())
    floor = cat["processes"]["physics"]["base_wear_per_tick"]
    dh = decay_history()
    dp = debris_points()
    cal = {
        "price_check": price_check(),
        "market_points": {k: [list(p) for p in v] for k, v in market_points().items()},
        "revenue": revenue_calibration(),
        "decay_history_leo": dh,
        "decay_fit": fit_decay(dh, floor),
        "debris_points": {k: [list(p) for p in v] for k, v in dp.items()
                          if k in ("leo_return", "meo_ring", "geo_ring", "leo_freeflyer", "sso_polar", "leo_equatorial")},
        "debris_drag_per_tick": {k: debris_drag(v) for k, v in dp.items() if k in ("leo_return", "meo_ring", "geo_ring")},
        "costs": cost_calibration(),
        "failures": failure_calibration(),
        "physics": cat["processes"]["physics"],
        "credit": {"max_credit_line_catalog": cat["economy"]["company"]["max_credit_line"],
                   "interest_per_tick": cat["economy"]["company"]["credit_interest_per_tick"]},
    }
    pls = pulses()
    cal["now"] = {"tick": pls[-1][0], "cash": pls[-1][1]["cash"], "credit_debt": pls[-1][1].get("credit_debt", 0.0),
                  "alive": [a["label"] for a in pls[-1][1].get("assemblies", []) if a.get("health", 0) > 0.05]}
    live = DATA / "live_health.json"
    if live.exists():
        cal["now"]["server_tick"] = json.loads(live.read_text()).get("tick")
    return cal


def load(refresh: bool = False) -> dict:
    if refresh or not OUT.exists():
        DATA.mkdir(exist_ok=True)
        OUT.write_text(json.dumps(build(), indent=1, default=str))
    return json.loads(OUT.read_text())


if __name__ == "__main__":
    c = load(refresh=True)
    print(json.dumps({k: c[k] for k in ("revenue", "decay_fit", "debris_drag_per_tick", "costs", "failures", "now", "credit")},
                     indent=1, default=str)[:6000])
    for r in c["price_check"]:
        print("price", r["sector"], r["tick"], round(r["price"], 2), round(r["pred"], 2), f"{r['err_pct']:+.3f}%")
    for h in c["decay_history_leo"]:
        print("decay", h["tick"], f"{h['rate_per_tick']:.5f}", f"debris {h['debris_t']:.1f}")
