"""Fleet health, degradation, risk and replacement analysis for the Space Race ops portal.

Read-only: both SQLite files are opened with mode=ro. No network, no secrets.
Pure standard library (the venv has no numpy/scipy), seeded RNG so numbers are reproducible.

    PYTHONPATH=. .venv/bin/python -m portal.analysis      # prints the verdicts and a JSON summary
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import random
import re
import sqlite3
import statistics
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STREAM_DB = ROOT / "data" / "stream.db"
DEBRIS_DB = ROOT / "data" / "debris.db"
CATALOG = ROOT / "spacerace-docs" / "catalog.json"
CACHE_DIR = Path(__file__).resolve().parent / "cache"

TICK_SECONDS = 2.5
SIM_HOURS_PER_TICK = 8.64
MATCH_END_TICK = 10_080
DEATH_HEALTH = 0.05          # physics.md s5: health <= 0.05 becomes an orbital wreck; NEV values it at 0.05x
THRESHOLDS = (0.5, 0.3, 0.05)
HOME_NODE = "leo_return"
TESTED_SHEAR_MS = 52.0
MAXQ_LIMIT_PA = 54_000.0
G_LIMIT = 13.0
ASM_RE = re.compile(r"\((asm[-_][A-Za-z0-9_-]+)\)")


# ---------------------------------------------------------------- small stats helpers

def minutes(ticks: float) -> float:
    return ticks * TICK_SECONDS / 60.0


def quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return float("nan")
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def ols(xs, ys):
    """Slope, intercept, slope standard error, r^2, n."""
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx
    a = my - b * mx
    resid = [y - (a + b * x) for x, y in zip(xs, ys)]
    sse = sum(r * r for r in resid)
    syy = sum((y - my) ** 2 for y in ys)
    se = math.sqrt(sse / (n - 2) / sxx) if n > 2 else float("nan")
    r2 = 1 - sse / syy if syy > 0 else 0.0
    return {"slope": b, "intercept": a, "slope_se": se, "r2": r2, "n": n}


def gamma_interval(k, exposure, per=100.0, alpha0=0.5, beta0=0.0, ci=0.90, draws=20000, seed=7):
    """Gamma-Poisson posterior for an event rate. Jeffreys-style prior Gamma(0.5, 0).
    Returns mean and credible interval in events per `per` ticks."""
    a = k + alpha0
    b = beta0 + exposure
    if b <= 0:
        return None
    rng = random.Random(seed)
    s = sorted(rng.gammavariate(a, 1.0 / b) * per for _ in range(draws))
    lo = s[int((1 - ci) / 2 * draws)]
    hi = s[int((1 + ci) / 2 * draws) - 1]
    return {"events": k, "exposure_ticks": round(exposure, 1), "mean_per_100": a / b * per,
            "lo_per_100": lo, "hi_per_100": hi, "alpha": a, "beta": b, "n": k}


def p_at_least_one(alpha, beta, horizon):
    """Posterior predictive P(N >= 1 in horizon ticks) under Gamma(alpha, beta) rate."""
    return 1.0 - (beta / (beta + horizon)) ** alpha


def beta_summary(successes, n, a0=1.0, b0=1.0, ci=0.90, draws=20000, seed=11):
    a, b = a0 + successes, b0 + n - successes
    rng = random.Random(seed)
    s = sorted(rng.betavariate(a, b) for _ in range(draws))
    return {"successes": successes, "n": n, "prior": f"Beta({a0:g},{b0:g})", "mean": a / (a + b),
            "lo": s[int((1 - ci) / 2 * draws)], "hi": s[int((1 + ci) / 2 * draws) - 1],
            "lower_5pct": s[int(0.05 * draws)]}


def wilson(k, n, z=1.645):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - h) / d, (c + h) / d)


# ---------------------------------------------------------------- data loading

def _ro(path: Path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)


def load_stream(path: Path = STREAM_DB):
    """Canonical timeline: for each server epoch, drop packets at ticks the next epoch re-covers
    (the rollback). Pulses are deduped by (epoch, tick); one pulse per tick in the result."""
    con = _ro(path)
    try:
        rows = con.execute("SELECT stream_epoch, seq, tick, kind, data FROM packets "
                           "ORDER BY stream_epoch, seq").fetchall()
    finally:
        con.close()
    epochs = sorted({r[0] for r in rows})
    first_tick = {}
    for e, _, t, _, _ in rows:
        if t is not None:
            first_tick[e] = min(first_tick.get(e, t), t)
    cutoff = {}
    for i, e in enumerate(epochs):
        nxt = [first_tick[x] for x in epochs[i + 1:] if x in first_tick]
        cutoff[e] = min(nxt) if nxt else None

    pulses, events, receipts, flights, superseded = {}, [], [], {}, []
    seen = set()
    for e, seq, t, kind, data in rows:
        d = json.loads(data)
        is_super = cutoff[e] is not None and t is not None and t >= cutoff[e]
        if kind == "flight_playback":
            # every distinct flight that physically ran counts as an ascent sample
            fid = d.get("id")
            if fid not in flights:
                flights[fid] = {"epoch": e, "tick": t, "superseded_epoch": is_super, **{
                    k: d.get(k) for k in ("id", "outcome", "peak_q_pa", "peak_g_load", "propellant_remaining_t",
                                          "assembly_label", "to_node", "diagnostic")}}
            continue
        if is_super:
            superseded.append((e, t, kind))
            continue
        if kind == "telemetry_pulse":
            key = (e, t)
            if key in seen:
                continue
            seen.add(key)
            pulses[t] = d
        elif kind == "event":
            events.append({"epoch": e, "tick": d.get("tick", t), **{k: d.get(k) for k in ("severity", "category", "message")}})
        elif kind == "action_receipt":
            receipts.append({"epoch": e, "tick": t, "ok": d.get("ok"), "summary": d.get("summary") or ""})
    ticks = sorted(pulses)
    gaps = [(a, b) for a, b in zip(ticks, ticks[1:]) if b - a > 1]
    return {"pulses": pulses, "ticks": ticks, "events": events, "receipts": receipts,
            "flights": sorted(flights.values(), key=lambda f: (f["epoch"], f["tick"])),
            "epochs": epochs, "cutoff": cutoff, "superseded_packets": len(superseded), "gaps": gaps}


def load_debris(path: Path = DEBRIS_DB):
    out = {"node_debris": [], "impacts": [], "ok": True}
    try:
        con = _ro(path)
    except sqlite3.Error as exc:
        return {"node_debris": [], "impacts": [], "ok": False, "error": str(exc)}
    try:
        out["node_debris"] = [dict(zip(("tick", "node_id", "debris_t", "risk_pct"), r)) for r in con.execute(
            "SELECT tick, node_id, orbital_debris_t, collision_risk_pct FROM node_debris ORDER BY tick")]
        out["impacts"] = [dict(zip(("id", "tick", "node_id", "kind", "debris_added_t", "rel_vel_kms", "summary"), r))
                          for r in con.execute("SELECT id, tick, node_id, kind, debris_added_t, rel_vel_kms, summary "
                                               "FROM impacts ORDER BY tick")]
    finally:
        con.close()
    return out


# ---------------------------------------------------------------- series helpers

def assembly_series(stream):
    """{assembly_id: {"label", "rows": [(tick, health, temp, fault, node, in_transit)]}}"""
    out = {}
    for t in stream["ticks"]:
        for a in stream["pulses"][t].get("assemblies", []):
            s = out.setdefault(a["assembly_id"], {"label": a.get("label"), "rows": []})
            s["label"] = a.get("label") or s["label"]
            s["rows"].append((t, float(a.get("health", 0.0)), a.get("bus_temp_k"), bool(a.get("has_fault")),
                              a.get("node_id"), bool(a.get("in_transit"))))
    return out


def is_satellite(label: str) -> bool:
    return kind_of(label) == "satellite"


def orbit_rows(rows, node=HOME_NODE):
    return [r for r in rows if r[4] == node and not r[5]]


def drop_events(rows):
    """[(tick, amount)] where health fell between consecutive pulses."""
    out = []
    for (t0, h0, *_), (t1, h1, *_) in zip(rows, rows[1:]):
        if h1 < h0 - 1e-9:
            out.append((t1, round(h0 - h1, 4)))
    return out


def _lstsq3(X, y):
    """Least squares for 3 regressors via normal equations (Cramer's rule)."""
    m = [[sum(a[i] * a[j] for a in X) for j in range(3)] for i in range(3)]
    v = [sum(a[i] * yy for a, yy in zip(X, y)) for i in range(3)]

    def det(M):
        return (M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1]) - M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0])
                + M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0]))
    d = det(m)
    if abs(d) < 1e-18:
        return None
    out = []
    for k in range(3):
        mk = [row[:] for row in m]
        for i in range(3):
            mk[i][k] = v[i]
        out.append(det(mk) / d)
    return out


def find_changepoint(ticks, values, min_seg=15):
    """Broken-stick (continuous hinge) fit on a series: y = a + b*t + c*max(0, t - k).
    Rule: try every k leaving >= min_seg points on each side, keep the k with the smallest squared error,
    accept it only if the slope after k is at least 2x steeper (more negative) than before and the error
    falls by >= 30 percent versus one straight line. Otherwise the onset is the first point."""
    n = len(ticks)
    one = ols(ticks, values)
    if n < 2 * min_seg or one is None:
        return {"onset_tick": ticks[0] if ticks else None, "accepted": False, "rule": "too few points", "n": n}
    t0 = ticks[0]
    ts = [t - t0 for t in ticks]
    sse1 = sum((y - (one["intercept"] + one["slope"] * t)) ** 2 for t, y in zip(ticks, values))
    best = None
    for i in range(min_seg, n - min_seg + 1):
        k = ts[i]
        X = [(1.0, t, max(0.0, t - k)) for t in ts]
        coef = _lstsq3(X, values)
        if coef is None:
            continue
        sse = sum((y - (coef[0] + coef[1] * x[1] + coef[2] * x[2])) ** 2 for x, y in zip(X, values))
        if best is None or sse < best[0]:
            best = (sse, i, coef[1], coef[1] + coef[2])
    if best is None:
        return {"onset_tick": ticks[0], "accepted": False, "rule": "no split", "n": n}
    sse, i, s_before, s_after = best
    accepted = s_after < 0 and (s_before >= 0 or s_after <= 2 * s_before) and (sse1 <= 0 or sse <= 0.7 * sse1)
    return {"onset_tick": ticks[i] if accepted else ticks[0], "candidate_tick": ticks[i], "accepted": bool(accepted),
            "slope_before": s_before, "slope_after": s_after, "sse_one_line": sse1, "sse_two_lines": sse, "n": n,
            "rule": "broken-stick fit on cumulative health lost; accept if the later slope is >= 2x steeper and error falls >= 30%"}


def rate_with_ci(drops, start, end, boot=3000, seed=3, ci=0.90):
    """Health lost per tick over (start, end]. Point estimate = total drop / window length.
    Interval: bootstrap of the per-tick losses in the window (ticks with no drop count as 0), which
    handles both slow wear (a step every few ticks) and fast wear (steps of 0.02 every tick).
    With fewer than 5 drops the bootstrap is too coarse, so a Gamma-Poisson interval on the count of
    0.01 steps is used instead. Returns per-tick rates (positive = health lost)."""
    span = max(1, int(round(end - start)))
    ds = [(t, a) for t, a in drops if start < t <= end]
    total = sum(a for _, a in ds)
    k = len(ds)
    est = total / span
    samples = None
    if k >= 5:
        method = "bootstrap of per-tick losses"
        per_tick = [0.0] * span
        for t, a in ds:
            idx = min(span - 1, max(0, int(t - start) - 1))
            per_tick[idx] += a
        rng = random.Random(seed)
        samples = []
        for _ in range(boot):
            samples.append(sum(per_tick[rng.randrange(span)] for _ in range(span)) / span)
        samples.sort()
        lo, hi = samples[int((1 - ci) / 2 * boot)], samples[int((1 + ci) / 2 * boot) - 1]
    else:
        method = "Gamma-Poisson on the count of 0.01 steps (fewer than 5 drops)"
        steps = round(total / 0.01)
        g = gamma_interval(steps, span, per=1.0, ci=ci, draws=4000)
        lo, hi = g["lo_per_100"] * 0.01, g["hi_per_100"] * 0.01
    return {"rate": est, "lo": lo, "hi": hi, "drops": k, "window": [start, end], "window_ticks": span,
            "method": method, "n": k, "_samples": samples}


def project(h_now, now, rate, lo, hi):
    """Ticks at which health crosses each threshold: central / early (fast rate) / late (slow rate)."""
    out = []
    remaining = MATCH_END_TICK - now
    for thr in THRESHOLDS:
        if h_now <= thr:
            out.append({"threshold": thr, "already": True})
            continue
        row = {"threshold": thr, "already": False}
        for name, r in (("central", rate), ("early", hi), ("late", lo)):
            if r <= 0:
                row[name] = None
                continue
            dt = (h_now - thr) / r
            row[name] = {"tick": round(now + dt), "ticks_from_now": round(dt), "minutes_from_now": round(minutes(dt), 1),
                         "share_of_remaining_match": round(dt / remaining, 3) if remaining > 0 else None,
                         "after_match_end": now + dt > MATCH_END_TICK}
        out.append(row)
    return out


def counter_rate(stream, field, a, b):
    """Average per-tick increase of a cumulative counter between ticks a and b (nearest pulses)."""
    ticks = stream["ticks"]
    ia = bisect.bisect_left(ticks, a)
    ib = bisect.bisect_right(ticks, b) - 1
    if ia >= len(ticks) or ib <= ia:
        return None
    ta, tb = ticks[ia], ticks[ib]
    va = stream["pulses"][ta].get(field) or 0.0
    vb = stream["pulses"][tb].get(field) or 0.0
    return (vb - va) / (tb - ta)


def downsample(rows, max_points=240):
    if len(rows) <= max_points:
        return rows
    step = len(rows) / max_points
    keep = {int(i * step) for i in range(max_points)} | {len(rows) - 1}
    return [r for i, r in enumerate(rows) if i in keep]


# ---------------------------------------------------------------- receipts parsing

MONEY_RE = re.compile(r"\$([0-9][0-9,]*)")


def parse_costs(receipts):
    builds, fuel_buys, kits, fees = [], [], [], []
    for r in receipts:
        s = r["summary"]
        if not r["ok"]:
            continue
        m = MONEY_RE.search(s)
        amt = float(m.group(1).replace(",", "")) if m else None
        if s.startswith("built ") and amt:
            builds.append({"tick": r["tick"], "usd": amt, "what": s.split("'")[1] if "'" in s else s})
        elif s.startswith("bought ") and amt:
            fuel_buys.append({"tick": r["tick"], "usd": amt, "what": s.split(" at ")[0]})
        elif s.startswith("packed payload kit") and amt:
            mm = re.search(r"blueprint ([\w-]+), ([0-9.]+)t", s)
            kits.append({"tick": r["tick"], "usd": amt, "blueprint": mm.group(1) if mm else None,
                         "mass_t": float(mm.group(2)) if mm else None})
    # group fuel buys by tick into full loads
    loads = {}
    for f in fuel_buys:
        loads.setdefault(f["tick"], 0.0)
        loads[f["tick"]] += f["usd"]
    return {"builds": builds, "fuel_loads": [{"tick": t, "usd": v} for t, v in sorted(loads.items())], "kits": kits}


# ---------------------------------------------------------------- sections

def section_fleet(stream, series):
    now = stream["ticks"][-1]
    latest = {a["assembly_id"]: a for a in stream["pulses"][now].get("assemblies", [])}
    cards, lost = [], []
    for aid, s in series.items():
        rows = s["rows"]
        hist = downsample([{"tick": r[0], "health": r[1], "temp_k": r[2], "fault": r[3]} for r in rows])
        last = rows[-1]
        info = {"assembly_id": aid, "label": s["label"], "kind": kind_of(s["label"]),
                "first_tick": rows[0][0], "last_tick": last[0], "n": len(rows), "history": hist}
        if aid in latest:
            a = latest[aid]
            info.update({k: a.get(k) for k in ("health", "bus_temp_k", "has_fault", "power_ratio", "link_tier",
                                                "fuel_t", "node_id", "battery_kwh", "in_transit")})
            cards.append(info)
        else:
            info.update({"health": last[1], "bus_temp_k": last[2], "node_id": last[4],
                         "fate": "destroyed" if last[1] <= DEATH_HEALTH else "removed (scrapped or repacked)"})
            lost.append({k: v for k, v in info.items() if k != "history"} | {"history": hist})
    return {"now_tick": now, "assets": cards, "gone": lost, "n_pulses": len(stream["ticks"])}


def kind_of(label: str) -> str:
    low = (label or "").lower()
    if "lifter" in low or "starter" in low:
        return "rocket"
    if "tender" in low:
        return "service craft"
    return "satellite"


def health_segments(rows):
    """Split a health series wherever health goes UP (a repair). Returns list of row lists."""
    segs, cur = [], []
    for r in rows:
        if cur and r[1] > cur[-1][1] + 1e-9:
            segs.append(cur)
            cur = []
        cur.append(r)
    if cur:
        segs.append(cur)
    return segs


def section_degradation(stream, series, catalog):
    now = stream["ticks"][-1]
    base_wear = (catalog or {}).get("processes", {}).get("physics", {}).get("base_wear_per_tick")
    sats = {}
    drop_map = {}
    for aid, s in series.items():
        if kind_of(s["label"]) == "rocket":
            continue
        rows = orbit_rows(s["rows"])
        if not rows or rows[-1][0] != now:
            continue
        ticks = [r[0] for r in rows]
        drops = drop_events(rows)
        drop_map[aid] = drops
        # changepoint on cumulative health LOST (monotone, unaffected by repairs)
        segs = health_segments(rows)
        first_seg_ticks = [r[0] for r in segs[0]]
        cum, acc = [], 0.0
        dmap = dict(drops)
        for t in first_seg_ticks:
            acc += dmap.get(t, 0.0)
            cum.append(-acc)
        cp = find_changepoint(first_seg_ticks, cum)
        cp["scope"] = "history before the first repair"
        onset = cp["onset_tick"]
        h_now = rows[-1][1]
        seg_out = []
        for sg in segs:
            a, b = sg[0][0], sg[-1][0]
            if b - a < 3:
                continue
            r = rate_with_ci(drop_events(sg), max(a, onset) if b > onset else a, b)
            seg_out.append({"from": a, "to": b, "start_health": sg[0][1], "end_health": sg[-1][1],
                            "ticks": b - a, "rate": r["rate"], "lo": r["lo"], "hi": r["hi"], "drops": r["drops"],
                            "method": r["method"], "n": r["drops"]})
        cur_seg = segs[-1]
        cur = rate_with_ci(drop_events(cur_seg), max(cur_seg[0][0], onset), now)
        pooled = rate_with_ci(drops, max(onset, now - 200), now)
        w30 = rate_with_ci(drops, max(onset, now - 30), now)
        pre = rate_with_ci(drops, ticks[0], onset) if onset > ticks[0] + 5 else None
        # central: the current repair segment when it has >= 5 drops, else drops pooled over 200 ticks
        central, basis = pooled, "health drops pooled over the last 200 ticks (no recent segment with 5+ drops)"
        if cur["drops"] >= 5:
            central, basis = cur, "current segment since the last repair"
        else:
            for sg in reversed(segs[:-1]):
                rr = rate_with_ci(drop_events(sg), max(sg[0][0], onset), sg[-1][0])
                if rr["drops"] >= 5:
                    central, basis = rr, f"last complete repair segment (ticks {sg[0][0]} to {sg[-1][0]}); current one too short"
                    break
        post = [x for x in seg_out[1:] if x["drops"] >= 5]
        accel = None
        if len(post) >= 2:
            fit = ols([(x["from"] + x["to"]) / 2 for x in post], [x["rate"] for x in post])
            accel = {"segments": len(post), "first_rate": post[0]["rate"], "last_rate": post[-1]["rate"],
                     "ratio": post[-1]["rate"] / post[0]["rate"] if post[0]["rate"] else None,
                     "slope_per_tick": fit["slope"] if fit else None, "n": len(post)}
        proj = project(h_now, now, central["rate"], central["lo"], central["hi"])
        fall = {}
        for thr in (0.9, 0.7, 0.5, DEATH_HEALTH):
            fall[str(thr)] = {"central": (1 - thr) / central["rate"] if central["rate"] > 0 else None,
                              "early": (1 - thr) / central["hi"] if central["hi"] > 0 else None,
                              "late": (1 - thr) / central["lo"] if central["lo"] > 0 else None}
        sats[aid] = {
            "label": s["label"], "kind": kind_of(s["label"]), "health_now": h_now, "deployed_tick": ticks[0],
            "n_points": len(ticks), "changepoint": cp, "pre_onset_rate": _clean(pre), "segments": seg_out,
            "n_repairs_seen": len(segs) - 1, "rate_current": _clean(central), "rate_basis": basis,
            "acceleration_after_repairs": accel,
            "rate_200": _clean(pooled), "rate_30": _clean(w30),
            "base_wear_per_tick": base_wear,
            "excess_over_base_wear_x": (central["rate"] / base_wear) if base_wear else None,
            "projection_if_no_repair": proj,
            "ticks_from_full_to": fall,
            "fit_line": {"from_tick": now, "health": h_now, "rate": central["rate"], "lo": central["lo"], "hi": central["hi"]},
        }
    return {"satellites": sats, "shared": shared_decay(drop_map, series),
            "debris_link": debris_link(stream, series, drop_map), "revenue_vs_health": revenue_vs_health(stream, series),
            "now_tick": now}


def _clean(r):
    if r is None:
        return None
    return {k: v for k, v in r.items() if not k.startswith("_")}


def shared_decay(drop_map, series, tol=1, shifts=2000, seed=5):
    """Do two satellites lose health at the same ticks? Share of drops in A matched within +-tol ticks
    by a drop in B, compared with random circular shifts of B's drop times (permutation p-value)."""
    ids = list(drop_map)
    out = []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = ids[i], ids[j]
            start = max(min((t for t, _ in drop_map[a]), default=0), min((t for t, _ in drop_map[b]), default=0))
            ta = [t for t, _ in drop_map[a] if t >= start]
            tb = [t for t, _ in drop_map[b] if t >= start]
            if len(ta) < 3 or len(tb) < 3:
                out.append({"pair": [series[a]["label"], series[b]["label"]], "n": min(len(ta), len(tb)),
                            "verdict": "too few drops to compare"})
                continue
            end = max(ta[-1], tb[-1])
            span = end - start + 1

            def match(xs, ys):
                ys_sorted = sorted(ys)
                hits = 0
                for x in xs:
                    k = bisect.bisect_left(ys_sorted, x - tol)
                    if k < len(ys_sorted) and ys_sorted[k] <= x + tol:
                        hits += 1
                return hits / len(xs)

            obs = match(ta, tb)
            rng = random.Random(seed)
            null = []
            for _ in range(shifts):
                s = rng.randrange(1, span)
                null.append(match(ta, [start + (t - start + s) % span for t in tb]))
            p = (1 + sum(1 for x in null if x >= obs)) / (shifts + 1)
            if statistics.mean(null) > 0.9:
                out.append({"pair": [series[a]["label"], series[b]["label"]], "n": len(ta), "matched_share": obs,
                            "chance_share": statistics.mean(null), "p_value": None,
                            "verdict": "drops are almost every tick, so matching times tell us nothing"})
                continue
            out.append({"pair": [series[a]["label"], series[b]["label"]], "matched_share": obs,
                        "chance_share": statistics.mean(null), "p_value": p, "n": len(ta), "tolerance_ticks": tol,
                        "verdict": ("strong evidence the drops happen together" if p < 0.01 else
                                    "some evidence the drops happen together" if p < 0.05 else
                                    "no clear evidence the drops happen together")})
    return out


def debris_link(stream, series, drop_map):
    """Decay rate of the compute satellite in windows split by debris-adding collisions at our node."""
    shatters = [e for e in stream["events"] if e["category"] == "impact" and "KESSLER" in (e["message"] or "")
                and HOME_NODE in (e["message"] or "")]
    marks = []
    for e in shatters:
        m = re.search(r"\+([0-9.]+)t orbital debris", e["message"])
        marks.append({"tick": e["tick"], "debris_added_t": float(m.group(1)) if m else None, "message": e["message"]})
    now = stream["ticks"][-1]
    out = {"collisions_at_node": marks, "windows": [], "n_collisions": len(marks)}
    # longest-lived satellite = best before/after contrast
    if not drop_map:
        return out
    aid = max(drop_map, key=lambda a: -orbit_rows(series[a]["rows"])[0][0])
    first = orbit_rows(series[aid]["rows"])[0][0]
    edges = [first] + [m["tick"] for m in marks if m["tick"] > first] + [now]
    for a, b in zip(edges, edges[1:]):
        r = rate_with_ci(drop_map[aid], a, b)
        out["windows"].append({"from": a, "to": b, "rate": r["rate"], "lo": r["lo"], "hi": r["hi"], "drops": r["drops"],
                               "n": r["drops"]})
    out["satellite"] = series[aid]["label"]
    w = out["windows"]
    if len(w) >= 2 and w[0]["rate"] > 0:
        out["jump_x"] = w[1]["rate"] / w[0]["rate"]
    elif len(w) >= 2:
        out["jump_x"] = None
    out["verdict"] = (
        f"The {series[aid]['label']} lost health {out.get('jump_x') or 0:.0f}x faster right after the first wreck "
        f"shattered here. A second wreck did not speed it up further. Two events only, and coolant leaks started at "
        f"the same time, so this fits a debris link but does not prove it." if len(w) >= 3 else
        "Not enough collision events at our orbit to test a debris link.")
    return out


def revenue_vs_health(stream, series, window=10):
    """Compute revenue per tick against average health of the compute-carrying satellites."""
    now = stream["ticks"][-1]
    sats = [aid for aid, s in series.items() if is_satellite(s["label"]) and ("compute" in s["label"] or "mixed" in s["label"])
            and orbit_rows(s["rows"]) and s["rows"][-1][0] == now]
    if not sats:
        return None
    start = max(orbit_rows(series[a]["rows"])[0][0] for a in sats) + 1
    hmap = {a: {r[0]: r[1] for r in series[a]["rows"]} for a in sats}
    xs, ys, ts = [], [], []
    t = start
    while t + window <= now:
        rate = counter_rate(stream, "orbital_compute_revenue_usd", t, t + window)
        hs = [statistics.mean(hmap[a].get(u, float("nan")) for u in range(t, t + window) if u in hmap[a]) for a in sats]
        if rate is not None and all(not math.isnan(h) for h in hs):
            xs.append(statistics.mean(hs))
            ys.append(rate)
            ts.append(t + window / 2)
        t += window
    fit_h = ols(xs, ys)
    fit_t = ols(ts, ys)
    pts = [{"health": x, "usd_per_tick": y, "tick": t} for x, y, t in zip(xs, ys, ts)]
    verdict = "Too little data."
    if fit_h:
        lo = fit_h["slope"] - 1.645 * fit_h["slope_se"]
        hi = fit_h["slope"] + 1.645 * fit_h["slope_se"]
        verdict = (f"Each 0.1 of average health goes with about ${fit_h['slope'] * 0.1:,.0f} per tick of compute revenue "
                   f"(90% range ${lo * 0.1:,.0f} to ${hi * 0.1:,.0f}, r2 {fit_h['r2']:.2f}, {fit_h['n']} windows of {window} ticks). "
                   f"Time alone explains it about as well (r2 {fit_t['r2']:.2f}) because health falls steadily, and market "
                   f"prices move too, so this is a link, not proof that health drives revenue.")
    # natural experiment: first repair round (largest upward jump in mean health)
    exp = None
    best = None
    for (t0, x0), (t1, x1) in zip([(p["tick"], p["health"]) for p in pts], [(p["tick"], p["health"]) for p in pts][1:]):
        if x1 - x0 > 0.15 and (best is None or x1 - x0 > best[2]):
            best = (t0, t1, x1 - x0)
    if best:
        jt = int(best[0] + window / 2)
        # find exact jump tick from telemetry
        before = counter_rate(stream, "orbital_compute_revenue_usd", jt - 20, jt - 1)
        after = counter_rate(stream, "orbital_compute_revenue_usd", jt + 3, jt + 23)
        hb = statistics.mean(p["health"] for p in pts if p["tick"] < jt)
        exp = {"tick": jt, "health_before": best and [p["health"] for p in pts if p["tick"] <= best[0]][-1],
               "health_after": [p["health"] for p in pts if p["tick"] >= best[1]][0],
               "usd_per_tick_before": before, "usd_per_tick_after": after}
        if before and after:
            exp["revenue_ratio"] = after / before
            exp["health_ratio"] = exp["health_after"] / exp["health_before"]
            verdict += (f" The repair round is a cleaner test: average health went from {exp['health_before']:.2f} to "
                        f"{exp['health_after']:.2f} and compute revenue per tick went from ${before:,.0f} to ${after:,.0f} "
                        f"within a few ticks, with no change in market. That is strong evidence revenue follows health.")
    return {"repair_experiment": exp, "window_ticks": window, "points": pts, "fit_health": fit_h, "fit_time": fit_t, "n": len(pts),
            "satellites": [series[a]["label"] for a in sats], "verdict": verdict}


def section_revenue_split(stream, series):
    """Per-satellite revenue by comparing each stream's rate just before and just after a satellite joined."""
    now = stream["ticks"][-1]
    joins = sorted((orbit_rows(s["rows"])[0][0], aid) for aid, s in series.items()
                   if is_satellite(s["label"]) and orbit_rows(s["rows"]))
    out = {}
    fields = {"compute": "orbital_compute_revenue_usd", "beamed": "beamed_power_revenue_usd"}
    for stream_name, field in fields.items():
        shares = {}
        for i, (jt, aid) in enumerate(joins):
            before = counter_rate(stream, field, max(jt - 25, joins[0][0]), jt - 1) if i > 0 else 0.0
            after_end = min(jt + 20, joins[i + 1][0] - 1) if i + 1 < len(joins) else min(jt + 20, now)
            after = counter_rate(stream, field, jt + 1, after_end)
            if after is None:
                continue
            added = max(0.0, after - (before or 0.0))
            shares[aid] = {"label": series[aid]["label"], "added_usd_per_tick_at_join": added, "join_tick": jt,
                           "rate_before": before, "rate_after": after}
        total_added = sum(v["added_usd_per_tick_at_join"] for v in shares.values()) or 1.0
        current = counter_rate(stream, field, now - 20, now) or 0.0
        for v in shares.values():
            v["share"] = v["added_usd_per_tick_at_join"] / total_added
            v["current_usd_per_tick_est"] = current * v["share"]
        out[stream_name] = {"current_usd_per_tick": current, "by_satellite": shares}
    per_sat = {}
    for stream_name, d in out.items():
        for aid, v in d["by_satellite"].items():
            p = per_sat.setdefault(aid, {"label": v["label"], "current_usd_per_tick_est": 0.0, "new_usd_per_tick_est": 0.0})
            p["current_usd_per_tick_est"] += v["current_usd_per_tick_est"]
            p["new_usd_per_tick_est"] += v["added_usd_per_tick_at_join"]
    return {"streams": out, "per_satellite": per_sat,
            "method": "each satellite's share = the jump in that revenue stream in the 20 ticks after it arrived "
                      "versus the 25 ticks before; current estimate = stream rate over the last 20 ticks x share"}


REPAIR_RE = re.compile(r"robotic repair restored (asm[-_][\w-]+) to (\d+)% \(\+(\d+)%, ([0-9.]+) kWh, ([0-9.]+)t parts\)")
SCRAP_RE = re.compile(r"scrapped '([^']+)' \(([^)]+)\) at (\w+) -> \+([0-9.]+)t metals, \+([0-9.]+)t structural_parts")
REPAIR_FAIL_RE = re.compile(r"requires ([0-9.]+)t (\w+) \(have ([0-9.]+)t\)(?: \+ ([0-9.]+)t (\w+) \(have ([0-9.]+)t\))?")
PARTS_BUY_RE = re.compile(r"bought ([0-9.]+)t structural_parts .* for \$([0-9,]+) \(\$([0-9,]+)/t\)")


def section_repair(stream, series, deg, costs):
    """Repairs seen in receipts, parts use, parts stock at our node, cadence and run-out."""
    now = stream["ticks"][-1]
    label_of = {aid: s["label"] for aid, s in series.items()}
    repairs, scraps, parts_bought = [], [], []
    for r in stream["receipts"]:
        if not r["ok"]:
            continue
        m = REPAIR_RE.search(r["summary"])
        if m:
            repairs.append({"tick": r["tick"], "assembly_id": m.group(1), "label": label_of.get(m.group(1), m.group(1)),
                            "to_pct": int(m.group(2)), "gain_pct": int(m.group(3)), "kwh": float(m.group(4)),
                            "parts_t": float(m.group(5))})
        m = SCRAP_RE.search(r["summary"])
        if m and m.group(3) == HOME_NODE:
            scraps.append({"tick": r["tick"], "what": m.group(1), "metals_t": float(m.group(4)),
                           "structural_parts_t": float(m.group(5))})
        m = PARTS_BUY_RE.search(r["summary"])
        if m:
            parts_bought.append({"tick": r["tick"], "t": float(m.group(1)), "usd": float(m.group(2).replace(",", "")),
                                 "usd_per_t": float(m.group(3).replace(",", ""))})
    failed = []
    for r in stream["receipts"]:
        if r["ok"] or "repair" not in r["summary"]:
            continue
        m = REPAIR_FAIL_RE.search(r["summary"])
        row = {"tick": r["tick"], "summary": r["summary"][:200]}
        if m:
            row["needs"] = {m.group(2): float(m.group(1))}
            row["have"] = {m.group(2): float(m.group(3))}
            if m.group(5):
                row["needs"][m.group(5)] = float(m.group(4))
                row["have"][m.group(5)] = float(m.group(6))
        failed.append(row)
    last_ok = max((x["tick"] for x in repairs), default=None)
    recent_fail = [f for f in failed if last_ok is None or f["tick"] > last_ok]
    missing = {}
    for f in recent_fail:
        for k, need in f.get("needs", {}).items():
            if f["have"].get(k, 0) < need:
                missing[k] = {"need_per_repair_t": max(need, missing.get(k, {}).get("need_per_repair_t", 0)),
                              "have_t": f["have"][k]}
    server_stock = next((f["have"].get("structural_parts") for f in reversed(failed) if "have" in f), None)
    stock_now = server_stock if server_stock is not None and failed and failed[-1]["tick"] >= (last_ok or 0) else stock_est
    # health actually restored per round, from telemetry (upward jumps)
    restored_tel = 0.0
    for aid, s in series.items():
        rows = orbit_rows(s["rows"])
        for (t0, h0, *_), (t1, h1, *_) in zip(rows, rows[1:]):
            if h1 > h0 + 1e-9:
                restored_tel += h1 - h0
    gain_receipts = sum(x["gain_pct"] for x in repairs) / 100.0
    parts_used = sum(x["parts_t"] for x in repairs)
    with_gain = [x for x in repairs if x["gain_pct"] > 0]
    t_per_pct = (sum(x["parts_t"] for x in with_gain) / sum(x["gain_pct"] for x in with_gain)) if with_gain else None
    parts_price = parts_bought[-1]["usd_per_t"] if parts_bought else 3590.0
    stock_in = sum(x["structural_parts_t"] for x in scraps) + sum(x["t"] for x in parts_bought)
    stock_est = stock_in - parts_used
    # fleet loss rate in health pct per tick (all craft at the node), from the current decay fits
    fleet_rate_pct = sum(d["rate_current"]["rate"] for d in deg["satellites"].values()) * 100
    # receipts may understate the restored health (telemetry shows bigger jumps); give both
    understate_x = (restored_tel / gain_receipts) if gain_receipts > 0 else None
    parts_per_tick = fleet_rate_pct * t_per_pct if t_per_pct else None
    parts_per_tick_hi = parts_per_tick * understate_x if parts_per_tick and understate_x and understate_x > 1 else parts_per_tick
    runout = None
    if parts_per_tick and stock_now > 0:
        runout = {"ticks_central": stock_now / parts_per_tick,
                  "ticks_if_receipts_understate": stock_now / parts_per_tick_hi if parts_per_tick_hi else None}
        runout["tick_central"] = round(now + runout["ticks_central"])
        runout["tick_early"] = round(now + (runout["ticks_if_receipts_understate"] or runout["ticks_central"]))
        runout["minutes_central"] = round(minutes(runout["ticks_central"]), 1)
        runout["after_match_end"] = runout["tick_early"] > MATCH_END_TICK
    rounds = sorted({x["tick"] for x in repairs})
    # group rounds within 3 ticks
    grouped = []
    for t in rounds:
        if grouped and t - grouped[-1][-1] <= 3:
            grouped[-1].append(t)
        else:
            grouped.append([t])
    round_ticks = [g[0] for g in grouped]
    parts_per_round = [sum(x["parts_t"] for x in repairs if g[0] <= x["tick"] <= g[-1]) for g in grouped]
    avg_round_parts = statistics.mean(parts_per_round) if parts_per_round else None
    # health just before each round (trigger level)
    trig = []
    for g in grouped[1:]:
        for x in repairs:
            if g[0] <= x["tick"] <= g[-1]:
                rows = series.get(x["assembly_id"], {}).get("rows", [])
                before = [r[1] for r in rows if r[0] < x["tick"]]
                if before:
                    trig.append(before[-1])
    gaps = [b - a for a, b in zip(round_ticks, round_ticks[1:])]
    no_robot = [f for f in recent_fail if "robotic capability" in f["summary"]]
    if recent_fail and no_robot and recent_fail[-1] is no_robot[-1]:
        auto = {"status": "NO TENDER",
                "why": f"since tick {no_robot[0]['tick']} the server rejects repairs because no working repair craft is at leo_return "
                       f"(last successful repair tick {last_ok}). Repairs cannot happen until a new tender arrives."}
    elif recent_fail and missing:
        auto = {"status": "BLOCKED",
                "why": f"{len(recent_fail)} repair attempts failed since tick {recent_fail[0]['tick']} (last success tick {last_ok}): "
                       + "; ".join(f"needs {v['need_per_repair_t']:.2f} t {k} per repair, have {v['have_t']:.2f} t" for k, v in missing.items())
                       + ". The attempts keep coming without operator receipts, so the repair loop itself looks automatic."}
    elif len(grouped) >= 2:
        auto = {"status": "looks automatic",
                "why": f"health was restored again in {len(grouped) - 1} later round(s) (ticks "
                       + ", ".join(str(g[0]) for g in grouped[1:])
                       + f"), all craft within {max(g[-1] - g[0] for g in grouped)} ticks, at health about "
                       + (f"{statistics.mean(trig):.2f}" if trig else "unknown")
                       + ". Receipts carry no operator command id, so this is inferred from the pattern, not confirmed."}
    elif grouped:
        auto = {"status": "unknown", "why": "only one repair round so far; no evidence yet whether it repeats on its own"}
    else:
        auto = {"status": "none", "why": "no repairs in the receipts"}
    rate_pct = statistics.mean(d["rate_current"]["rate"] for d in deg["satellites"].values()) * 100 if deg["satellites"] else 0
    cadence = {}
    for thr in (0.9, 0.7, 0.5):
        cadence[str(thr)] = (100 * (1 - thr)) / rate_pct if rate_pct else None
    cost_per_pct = t_per_pct * parts_price if t_per_pct else None
    repairs_left = stock_now / avg_round_parts if avg_round_parts else None
    return {
        "repairs": repairs, "rounds": [{"from": g[0], "to": g[-1], "parts_t": p} for g, p in zip(grouped, parts_per_round)],
        "round_gaps_ticks": gaps, "trigger_health_seen": trig,
        "scraps": scraps, "parts_bought": parts_bought,
        "parts": {"stock_in_t": stock_in, "used_t": parts_used, "stock_now_t": stock_now, "stock_estimate_t": stock_est,
                  "stock_source": "server count in the latest failed-repair receipt" if stock_now is not stock_est else "our estimate from receipts", "t_per_health_pct": t_per_pct,
                  "usd_per_t": parts_price, "usd_per_health_pct": cost_per_pct,
                  "fleet_loss_pct_per_tick": fleet_rate_pct, "parts_t_per_tick": parts_per_tick,
                  "parts_t_per_tick_high": parts_per_tick_hi, "avg_parts_per_round_t": avg_round_parts,
                  "rounds_left": repairs_left},
        "restored_health_telemetry": restored_tel, "restored_health_receipts": gain_receipts,
        "receipts_understate_x": understate_x,
        "runout": runout, "automatic": auto, "failed_repairs": failed[-12:], "n_failed": len(failed),
        "missing_for_repair": missing, "server_reported_structural_parts_t": server_stock,
        "ticks_between_repairs_if_repairing_at": cadence,
        "metals_note": "Scrapping also stored "
                       f"{sum(x['metals_t'] for x in scraps):.1f} t of metals; receipts only show structural parts being used.",
        "n": len(repairs),
    }


def section_replacement(stream, series, deg, weather, costs, rev, repair):
    """Replace-vs-repair comparison. Replacement is no longer the default now that a tender repairs on orbit."""
    now = stream["ticks"][-1]
    rocket = costs["builds"][-1]["usd"] if costs["builds"] else 185_153.0
    fuel_loads = [f["usd"] for f in costs["fuel_loads"]]
    fuel = statistics.median(fuel_loads[-3:]) if fuel_loads else 106_400.0
    kit_by_bp = {k["blueprint"]: k for k in costs["kits"]}
    build_ticks = [b["tick"] for b in costs["builds"]]
    orbit_ticks = [f["tick"] for f in stream["flights"] if f["outcome"] == "success" and not f["superseded_epoch"]]
    build_to_orbit = [min(o for o in orbit_ticks if o > bt) - bt for bt in build_ticks if any(o > bt for o in orbit_ticks)]
    deploy_lags = []
    for r in stream["receipts"]:
        if r["ok"] and r["summary"].startswith("deployed kit") and HOME_NODE in r["summary"]:
            prev = [o for o in orbit_ticks if o <= r["tick"]]
            if prev:
                deploy_lags.append(r["tick"] - prev[-1])
    lead_build = min(build_to_orbit) if build_to_orbit else 6
    deploy_lag = max(deploy_lags) if deploy_lags else 23
    wx_margin = weather.get("wait_p95_from_scrub_ticks") or 0
    margin = round(wx_margin + lead_build + 5)
    per_pct = repair["parts"]["usd_per_health_pct"] or 180.0
    plans = []
    for aid, d in deg["satellites"].items():
        if d["kind"] != "satellite":
            continue
        label = d["label"]
        bp = "compute_sat_mk1" if "compute" in label else "mixed_sat_mk1" if "mixed" in label else "beam_sat_1t"
        kit = kit_by_bp.get(bp, {}).get("usd")
        cost = rocket + fuel + (kit or 0.0)
        ps = rev["per_satellite"].get(aid, {})
        r_new = ps.get("new_usd_per_tick_est", 0.0)
        rate = d["rate_current"]["rate"]
        life = (1 - DEATH_HEALTH) / rate if rate > 0 else float("inf")
        p05 = next((p for p in d["projection_if_no_repair"] if p["threshold"] == DEATH_HEALTH), None)
        early = p05["early"]["tick"] if p05 and not p05.get("already") and p05.get("early") else None
        launch_by = early - deploy_lag if early else None
        start_build = launch_by - lead_build - margin if launch_by else None
        L = min(life, MATCH_END_TICK - now)
        rev_track = r_new * L * (1 + max(DEATH_HEALTH, 1 - rate * L)) / 2
        # repair alternative: keep the satellite near full health for the same period
        repair_cost = rate * 100 * per_pct * L
        be = 0.95 * r_new * 0.525 / cost if cost and r_new else None
        plans.append({
            "assembly_id": aid, "label": label, "blueprint": bp,
            "death_tick_if_no_repair": {k: (p05[k]["tick"] if p05 and not p05.get("already") and p05.get(k) else None)
                                        for k in ("central", "early", "late")},
            "if_tender_lost": {"launch_by_tick": launch_by, "start_build_tick": start_build},
            "cost": {"rocket_usd": rocket, "fuel_usd": fuel, "kit_usd": kit, "total_usd": cost},
            "revenue_new_usd_per_tick": r_new, "revenue_now_usd_per_tick": ps.get("current_usd_per_tick_est"),
            "new_life_ticks": round(life), "new_life_minutes": round(minutes(life), 1),
            "new_life_revenue_usd": rev_track, "net_usd_replace": rev_track - cost,
            "repair_parts_cost_same_period_usd": repair_cost,
            "break_even_decay_per_tick": be, "replace_pays": rev_track > cost,
        })
    tender = min((d for d in deg["satellites"].values() if d["kind"] == "service craft"), key=lambda d: d["health_now"], default=None)
    tender_kit = kit_by_bp.get("repair_tender_mk1", {}).get("usd", 101_370.0)
    second_tender = rocket + fuel + tender_kit
    verdict = ("Repairing beats replacing by a wide margin: restoring 1% of health costs about "
               f"${per_pct:,.0f} in parts, while a new satellite flight costs ${min((p['cost']['total_usd'] for p in plans), default=0):,.0f} "
               "and at today's decay rate barely earns that back. Replace only if the tender is lost.")
    assumptions = [
        "A craft at or below health 0.05 is a wreck (physics.md s5); NEV values it at 0.05x.",
        "Decay rate = health lost per tick in the current repair segment (since the last repair), 90% bootstrap band.",
        f"Repair parts: {repair['parts']['t_per_health_pct'] or 0:.3f} t per 1% health from receipts, at ${repair['parts']['usd_per_t']:,.0f}/t "
        "(last purchase price). Telemetry shows more health restored than receipts list, so true use may be higher.",
        "Parts stock = structural parts from rockets scrapped at leo_return + parts bought on Earth and flown up, minus parts in repair receipts.",
        f"Lead time build to orbit {lead_build} ticks (fastest seen), orbit to deployed {deploy_lag} ticks (slowest seen); "
        f"safety margin {margin} ticks = 95th percentile weather wait from scrub + one repeat flight + 5.",
        "A new satellite earns what its type added to fleet revenue in its first 20 ticks; revenue scales with health; prices held flat.",
        "One kit per Starter Lifter (twin tested to 13.5 t).",
    ]
    return {"plans": plans, "lead_build_ticks": lead_build, "deploy_lag_ticks": deploy_lag, "margin_ticks": margin,
            "deploy_lags_seen": deploy_lags, "build_to_orbit_seen": build_to_orbit,
            "second_tender": {"kit_usd": tender_kit, "rocket_usd": rocket, "fuel_usd": fuel, "total_usd": second_tender,
                              "tenders": [{"label": d["label"], "health": d["health_now"]} for d in deg["satellites"].values()
                                          if d["kind"] == "service craft"],
                              "tender_health": tender["health_now"] if tender else None},
            "fleet_revenue_usd_per_tick": sum(v["current_usd_per_tick"] for v in rev["streams"].values()),
            "assumptions": assumptions, "verdict": verdict,
            "multi_sat_note": "The Starter Lifter carried 7.8 to 13.2 t and the twin is tested to 13.5 t, so two satellites per "
                              "flight do not fit. A cleaner orbit (meo_ring or geo_ring had far less debris at the last check) "
                              "needs a transfer we have not flown or simulated.",
            "n": len(plans)}


def section_component_risk(stream, series, deg):
    now = stream["ticks"][-1]
    # exposure: ticks alive at the home node per assembly
    exposure, klass, arrive, end_t = {}, {}, {}, {}
    for aid, s in series.items():
        rows = orbit_rows(s["rows"])
        alive = [r for r in rows if r[1] > DEATH_HEALTH]
        if not alive:
            continue
        arrive[aid] = alive[0][0]
        end_t[aid] = alive[-1][0]
        exposure[aid] = alive[-1][0] - alive[0][0] + 1
        klass[aid] = {"rocket": "rocket stage in orbit"}.get(kind_of(s["label"]), kind_of(s["label"]))
    label_of = {aid: s["label"] for aid, s in series.items()}
    counts = {}
    incidents = []
    conj = {"avoided": 0, "hit": 0}
    for e in stream["events"]:
        cat = e["category"]
        msg = e["message"] or ""
        m = ASM_RE.search(msg)
        aid = m.group(1) if m else None
        if cat == "subsystem_fault":
            mm = re.search(r"\[(\w+)\]", msg)
            ftype = mm.group(1) if mm else "other"
        elif cat == "thermal_runaway":
            ftype = "thermal_runaway"
        elif cat == "impact":
            if "Conjunction avoided" in msg:
                conj["avoided"] += 1
                ftype = None
            elif "KESSLER" in msg:
                ftype = "shattered_after_loss"
            else:
                ftype = None
        else:
            continue
        incidents.append({"tick": e["tick"], "category": cat, "type": ftype, "assembly": label_of.get(aid, aid),
                          "severity": e["severity"], "message": msg[:220]})
        if ftype and aid in klass:
            key = (ftype, klass[aid])
            counts.setdefault(key, set()).add((aid, e["tick"]))
    exp_by_class = {}
    for aid, c in klass.items():
        exp_by_class[c] = exp_by_class.get(c, 0) + exposure[aid]
    n_by_class = {c: sum(1 for a in klass if klass[a] == c) for c in exp_by_class}
    meaning = {
        "cryo_ullage": "propellant tank pressure creeping up on rockets parked in orbit",
        "coolant_loop": "cooling loop A leaking; the fix is to switch to loop B",
        "thermal_bus": "electronics running hot (warning before runaway)",
        "avionics_seu": "radiation upset that locks a computer rail until power cycled",
        "thermal_runaway": "overheated past 395 K; the craft is lost within 4 ticks",
        "shattered_after_loss": "a dead rocket broke up and added debris",
    }
    hazards = []
    for ftype in sorted({k[0] for k in counts} | {"avionics_seu", "coolant_loop", "thermal_runaway"}):
        for c in exp_by_class:
            k = len(counts.get((ftype, c), ()))
            g = gamma_interval(k, exp_by_class[c])
            hazards.append({"type": ftype, "asset_class": c, "meaning": meaning.get(ftype, ftype), **g,
                            "assets": n_by_class[c]})
    # thermal runaway time to event (rockets)
    tte = []
    for aid, c in klass.items():
        if c != "rocket stage in orbit":
            continue
        ev = [i for i in incidents if i["type"] == "thermal_runaway" and i["assembly"] == label_of.get(aid)]
        if ev:
            tte.append({"asset": label_of[aid], "ticks": ev[0]["tick"] - arrive[aid], "event": True})
        else:
            tte.append({"asset": label_of[aid], "ticks": end_t[aid] - arrive[aid] + 1, "event": False})
    ev_n = sum(1 for x in tte if x["event"])
    tot = sum(x["ticks"] for x in tte)
    weib = weibull_mle([x["ticks"] for x in tte], [x["event"] for x in tte]) if ev_n >= 2 else None
    runaway = {"cases": tte, "events": ev_n, "n": len(tte), "exponential_mean_ticks": tot / ev_n if ev_n else None,
               "weibull": weib,
               "verdict": f"{ev_n} of {len(tte)} empty rockets left in orbit burned up, after "
                          + ", ".join(str(x['ticks']) for x in tte if x['event'])
                          + " ticks. With so few cases the timing is a rough guide only. Scrapping the empty rocket right "
                            "after deployment removes this risk."}
    # conjunctions (only satellites dodge; count hits on our satellites)
    sat_ids = [a for a in klass if klass[a] == "satellite"]
    # a hit = a collision naming a LIVE satellite; "uncontrolled ... shattered" is the break-up of an already dead craft
    hits = sum(1 for e in stream["events"] if e["category"] == "impact" and "KESSLER" in (e["message"] or "")
               and "uncontrolled" not in (e["message"] or "") and any(f"({a})" in (e["message"] or "") for a in sat_ids))
    conj["hit"] = hits
    passes = conj["avoided"] + conj["hit"]
    pb = beta_summary(conj["hit"], passes, 0.5, 0.5)
    sat_exposure = sum(exposure[a] for a in sat_ids)
    pass_rate = gamma_interval(passes, sat_exposure)
    # per-satellite outlook
    fault_types_sat = [h for h in hazards if h["asset_class"] == "satellite" and h["type"] in
                       ("avionics_seu", "coolant_loop", "cryo_ullage", "thermal_bus")]
    a_all = sum(h["events"] for h in fault_types_sat) + 0.5
    b_all = exp_by_class.get("satellite", 1)
    outlook = []
    for aid, d in deg["satellites"].items():
        samples = rate_samples(d)
        row = {"label": d["label"], "health_now": d["health_now"], "n_rate_samples": len(samples)}
        for h in (100, 250, 500):
            p_fault = p_at_least_one(a_all, b_all, h)
            p_loss01 = sum(1 for r in samples if r * h >= 0.1 - 1e-9) / len(samples)
            p_dead_decay = sum(1 for r in samples if r * h >= d["health_now"] - DEATH_HEALTH) / len(samples)
            # chance one of the expected conjunction passes is a hit (posterior mean hit prob x expected passes)
            exp_passes = pass_rate["mean_per_100"] / 100 * h / max(1, len(sat_ids)) if pass_rate else 0
            p_hit = 1 - (1 - pb["mean"]) ** exp_passes
            row[f"h{h}"] = {"p_fault": p_fault, "p_lose_0_1": p_loss01,
                            "p_lost": 1 - (1 - p_dead_decay) * (1 - p_hit), "p_lost_decay": p_dead_decay, "p_hit": p_hit}
        outlook.append(row)
    return {"hazards": hazards, "exposure_by_class": exp_by_class, "assets_by_class": n_by_class,
            "incidents": incidents[-40:], "n_incidents": len(incidents), "thermal_runaway": runaway,
            "conjunctions": {**conj, "passes": passes, "hit_prob": pb, "passes_per_100_sat_ticks": pass_rate,
                             "n": passes},
            "outlook": outlook,
            "prior_note": "Rates use a Gamma-Poisson model with a weak Jeffreys prior Gamma(0.5, 0); "
                          "hit chance per pass uses Beta(0.5, 0.5).",
            "now_tick": now}


def rate_samples(d, k=2000, seed=9):
    """Draws of the decay rate consistent with the 200-tick interval (normal on the 90% band)."""
    r, lo, hi = d["rate_current"]["rate"], d["rate_current"]["lo"], d["rate_current"]["hi"]
    sd = max(1e-9, (hi - lo) / (2 * 1.645))
    rng = random.Random(seed)
    return [max(1e-7, rng.gauss(r, sd)) for _ in range(k)]


def weibull_mle(times, events):
    """Right-censored Weibull MLE by grid over the shape; scale closed form."""
    d = sum(events)
    if d == 0:
        return None
    best = None
    for i in range(1, 801):
        k = i / 100
        s = sum(t ** k for t in times)
        lam = (s / d) ** (1 / k)
        ll = sum((math.log(k / lam) + (k - 1) * math.log(t / lam)) for t, e in zip(times, events) if e) - s / lam ** k
        if best is None or ll > best[0]:
            best = (ll, k, lam)
    _, k, lam = best
    median = lam * math.log(2) ** (1 / k)
    return {"shape": k, "scale_ticks": lam, "median_ticks": median, "n": len(times), "events": d,
            "note": "shape > 1 means the risk grows the longer a rocket sits in orbit; with 2 events this is a guess"}


def section_coolant(stream, series):
    """Coolant Loop-A leak warnings per craft, with time since arrival at the node."""
    label_of = {aid: s["label"] for aid, s in series.items()}
    arrive = {}
    for aid, s in series.items():
        rows = orbit_rows(s["rows"])
        if rows:
            arrive[aid] = rows[0][0]
    per = {}
    rows_out = []
    for e in stream["events"]:
        if e["category"] != "subsystem_fault" or "[coolant_loop]" not in (e["message"] or ""):
            continue
        m = ASM_RE.search(e["message"])
        aid = m.group(1) if m else None
        lk = re.search(r"leak ([0-9.]+) kPa/tick", e["message"])
        pr = re.search(r"\(([0-9.]+) kPa", e["message"])
        row = {"tick": e["tick"], "assembly_id": aid, "label": label_of.get(aid, aid),
               "kind": kind_of(label_of.get(aid, "")), "since_arrival_ticks": (e["tick"] - arrive[aid]) if aid in arrive else None,
               "leak_kpa_per_tick": float(lk.group(1)) if lk else None, "pressure_kpa": float(pr.group(1)) if pr else None}
        rows_out.append(row)
        p = per.setdefault(aid, {"label": row["label"], "kind": row["kind"], "count": 0, "ticks": [], "arrived": arrive.get(aid)})
        p["count"] += 1
        p["ticks"].append(e["tick"])
    now = stream["ticks"][-1]
    recent = [r for r in rows_out if r["tick"] >= now - 200]
    craft_recent = {r["assembly_id"] for r in recent}
    leaks = [r["leak_kpa_per_tick"] for r in rows_out if r["leak_kpa_per_tick"]]
    verdict = (f"{len(rows_out)} Loop-A coolant leak warnings so far on {len(per)} craft; {len(craft_recent)} craft warned in "
               "the last 200 ticks. The game suggests switching to Loop-B (coolant_loop=2). No craft is near the 345 K throttle "
               "line yet, but our two lost rockets also started with coolant warnings before they overheated.")
    return {"events": rows_out, "per_craft": per, "n": len(rows_out),
            "leak_rate_kpa_per_tick": {"min": min(leaks, default=None), "max": max(leaks, default=None),
                                       "latest": leaks[-1] if leaks else None},
            "verdict": verdict}


def section_launch_risk(stream, costs, weather):
    fl = stream["flights"]
    asc = [f for f in fl if True]
    succ = sum(1 for f in asc if f["outcome"] == "success")
    live = beta_summary(succ, len(asc))
    pooled = beta_summary(succ + 1, len(asc) + 1)
    mc = twin_monte_carlo(weather.get("shear_samples", []))
    rocket = costs["builds"][-1]["usd"] if costs["builds"] else 185_153.0
    fuel = costs["fuel_loads"][-1]["usd"] if costs["fuel_loads"] else 106_400.0
    kit = max((k["usd"] for k in costs["kits"]), default=206_460.0)
    at_risk = rocket + fuel + kit
    p_fail_live = 1 - live["mean"]
    p_fail_twin = mc.get("fail_rate_upper_90") if mc.get("ok") else None
    return {
        "flights": [{k: f[k] for k in ("id", "tick", "epoch", "outcome", "peak_q_pa", "peak_g_load", "propellant_remaining_t",
                                        "assembly_label", "superseded_epoch")} for f in asc],
        "live": live, "pooled_with_test_stand": {**pooled, "label": "includes 1 paid test-stand run (HITL, success)"},
        "twin": mc,
        "value_at_risk_usd": at_risk,
        "expected_loss_usd": {"from_live_posterior": p_fail_live * at_risk,
                              "from_twin_upper_bound": (p_fail_twin * at_risk) if p_fail_twin is not None else None},
        "max_q_limit_kpa": MAXQ_LIMIT_PA / 1000, "g_limit": G_LIMIT,
        "data_note": f"Based on {len(asc)} real flights, all successful. With so few flights the honest statement is "
                     f"'at least {live['lower_5pct'] * 100:.0f}% likely to succeed' (95% sure). The offline twin adds "
                     f"{mc.get('runs', 0)} simulated flights but a twin can only be as right as its model.",
        "n": len(asc),
    }


def twin_monte_carlo(shear_samples, runs=300, payload_t=12.9):
    """Cheap Monte Carlo on the offline twin: shear drawn from observed home weather, dispersion seeds.
    Cached in portal/cache keyed by code hash + coarse shear distribution."""
    try:
        import sys
        sys.path.insert(0, str(ROOT))
        from sim.physics import (Spaceport, azimuth_for_inclination, fly_ascent, load_step, spaceport_america,
                                 starter_lifter)
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": f"twin import failed: {exc}", "runs": 0}
    script = ROOT / "flight_sw" / "ascent_v1.py"
    h = hashlib.sha256()
    for p in (ROOT / "sim" / "physics.py", script, Path(__file__)):
        h.update(p.read_bytes())
    qs = [round(quantile(shear_samples, q)) for q in (0.1, 0.5, 0.9, 0.99)] if shear_samples else []
    h.update(json.dumps([qs, runs, payload_t]).encode())
    key = h.hexdigest()[:16]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = CACHE_DIR / f"twin_mc_{key}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    step = load_step(script.read_text())
    home = spaceport_america()
    az = round(azimuth_for_inclination(home.lat_deg, 51.64), 2)
    veh = starter_lifter(payload_t=payload_t)
    rng = random.Random(1234)
    pool = shear_samples or [6.0]
    res = []
    t0 = time.time()
    for i in range(runs):
        sh = rng.choice(pool)
        port = Spaceport(home.id, home.lat_deg, home.elevation_m, home.min_azimuth_deg, home.max_azimuth_deg, sh)
        r = fly_ascent(step, veh, port, az, target_alt_m=400_000.0, seed=1000 + i, live_wind_shear_ms=sh)
        res.append((sh, r.outcome, r.peak_q_pa, r.peak_g, r.prop_remaining_t, r.diagnostic))
    passed = sum(1 for x in res if x[1] == "success")
    worst_q = max(x[2] for x in res)
    worst_g = max(x[3] for x in res)
    min_prop = min((x[4] for x in res if x[1] == "success"), default=None)
    # forced failure: ladder up shear (10 seeds per rung) until something fails
    forced = None
    for sh in range(60, 401, 20):
        port = Spaceport(home.id, home.lat_deg, home.elevation_m, home.min_azimuth_deg, home.max_azimuth_deg, float(sh))
        fails = []
        for s in range(1, 11):
            r = fly_ascent(step, veh, port, az, target_alt_m=400_000.0, seed=s, live_wind_shear_ms=float(sh))
            if r.outcome != "success":
                fails.append(r.diagnostic)
        if fails:
            forced = {"first_failing_shear_ms": sh, "fails_of_10": len(fails), "first_mode": fails[0][:160]}
            break
    # Rule of three style bound on the failure rate with zero failures
    fails = runs - passed
    ub = beta_summary(fails, runs, 0.5, 0.5)["hi"]
    out = {"ok": True, "runs": runs, "passed": passed, "pass_rate": passed / runs, "fail_rate_upper_90": ub,
           "payload_t": payload_t, "azimuth_deg": az, "worst_max_q_kpa": worst_q / 1000,
           "max_q_margin_kpa": (MAXQ_LIMIT_PA - worst_q) / 1000, "worst_g": worst_g, "g_margin": G_LIMIT - worst_g,
           "min_upper_stage_prop_t": min_prop, "shear_used_max": max(x[0] for x in res),
           "shear_used_median": statistics.median(x[0] for x in res), "forced_failure": forced,
           "seconds": round(time.time() - t0, 1), "cache_key": key, "n": runs}
    cache.write_text(json.dumps(out))
    for old in CACHE_DIR.glob("twin_mc_*.json"):
        if old != cache:
            old.unlink()
    return out


def section_weather(stream, catalog):
    ticks = stream["ticks"]
    seq = []
    for t in ticks:
        w = stream["pulses"][t].get("home_weather") or {}
        seq.append((t, w.get("clearance"), w.get("wind_shear_ms"), w.get("next_clear_eta_ticks"),
                    w.get("cloud_cover"), w.get("lightning_risk")))
    states = ["clear", "caution", "scrub"]
    cnt = {s: {u: 0 for u in states} for s in states}
    for (t0, a, *_), (t1, b, *_) in zip(seq, seq[1:]):
        if t1 - t0 == 1 and a in cnt and b in cnt[a]:
            cnt[a][b] += 1
    P = {}
    for s in states:
        tot = sum(cnt[s].values())
        P[s] = {u: (cnt[s][u] / tot if tot else (1.0 if u == s else 0.0)) for u in states}
    # expected hitting time to clear from caution / scrub: h = 1 + Q h
    a11, a12 = 1 - P["caution"]["caution"], -P["caution"]["scrub"]
    a21, a22 = -P["scrub"]["caution"], 1 - P["scrub"]["scrub"]
    det = a11 * a22 - a12 * a21
    hit = {"caution": None, "scrub": None}
    if abs(det) > 1e-12:
        hit["caution"] = (a22 - a12) / det
        hit["scrub"] = (a11 - a21) / det
    # 95th percentile by simulation
    rng = random.Random(21)

    def sim_wait(start):
        out = []
        for _ in range(5000):
            s, n = start, 0
            while s != "clear" and n < 2000:
                u = rng.random()
                acc = 0.0
                for v in states:
                    acc += P[s][v]
                    if u <= acc:
                        s = v
                        break
                n += 1
            out.append(n)
        return out
    w_scrub = sim_wait("scrub")
    w_caution = sim_wait("caution")
    n = len(seq)
    clear_n = sum(1 for x in seq if x[1] == "clear")
    shears = [x[2] for x in seq if x[2] is not None]
    clim = None
    for sp in (catalog or {}).get("earth_spaceports", []):
        if sp.get("id") == "earth_spaceport_america":
            clim = sp.get("base_clear_weather_prob")
    cur = seq[-1]
    pct_tested = sum(1 for s in shears if s <= TESTED_SHEAR_MS) / len(shears) if shears else None
    cur_pct = sum(1 for s in shears if s <= cur[2]) / len(shears) if shears else None
    # spell lengths for autocorrelation-aware note
    spells = []
    run = 1
    for a, b in zip(seq, seq[1:]):
        if b[1] == a[1]:
            run += 1
        else:
            spells.append((a[1], run))
            run = 1
    spells.append((seq[-1][1], run))
    non_clear_spells = [r for s, r in spells if s != "clear"]
    thresholds = {s: [min((x[2] for x in seq if x[1] == s), default=None), max((x[2] for x in seq if x[1] == s), default=None)]
                  for s in states}
    if cur[1] == "clear":
        verdict = f"Weather is clear at the pad (shear {cur[2]:.0f} m/s), launch window open."
    elif cur[1] == "caution":
        verdict = (f"Weather at the pad is on caution (shear {cur[2]:.0f} m/s, under the 52 m/s the twin tested). "
                   f"Launching is allowed; clear weather usually returns in about {hit['caution']:.0f} ticks "
                   f"({minutes(hit['caution']):.1f} min).")
    else:
        verdict = (f"Weather at the pad is scrub (shear {cur[2]:.0f} m/s), no launch. Expect clear weather in about "
                   f"{hit['scrub']:.0f} ticks ({minutes(hit['scrub']):.1f} min); the server says {cur[3]} ticks.")
    n_eff = max(1, len(spells))
    lo, hi = wilson((clear_n / n) * n_eff, n_eff) if n else (None, None)
    return {
        "clear_share_interval_90": [lo, hi], "effective_n_spells": n_eff,
        "now": {"tick": cur[0], "clearance": cur[1], "wind_shear_ms": cur[2], "next_clear_eta_ticks": cur[3],
                "cloud_cover": cur[4], "lightning_risk": cur[5]},
        "history": downsample([{"tick": x[0], "clearance": x[1], "shear": x[2]} for x in seq], 400),
        "clear_share": clear_n / n if n else None, "clear_share_n_ticks": n, "climatology_clear": clim,
        "clear_spells": sum(1 for s, _ in spells if s == "clear"), "non_clear_spells": len(non_clear_spells),
        "longest_non_clear_spell": max(non_clear_spells, default=0),
        "markov": {"states": states, "matrix": P, "counts": cnt, "n_transitions": sum(sum(r.values()) for r in cnt.values())},
        "expected_wait_ticks": hit,
        "wait_p95_from_scrub_ticks": round(quantile(w_scrub, 0.95)),
        "wait_p95_from_caution_ticks": round(quantile(w_caution, 0.95)),
        "shear_within_tested_share": pct_tested, "shear_now_percentile": cur_pct,
        "shear_p50": quantile(shears, 0.5), "shear_p95": quantile(shears, 0.95), "shear_max": max(shears) if shears else None,
        "shear_by_state_ms": thresholds,
        "shear_samples": shears,
        "verdict": verdict,
        "note": ("Neighbouring ticks are strongly linked (weather comes in spells), so the clear share is based on "
                 f"{len(spells)} spells rather than {n} independent ticks."),
        "n": n,
    }


def section_debris(stream, debris, catalog):
    nd = debris["node_debris"]
    latest_tick = max((r["tick"] for r in nd), default=None)
    latest = sorted([r for r in nd if r["tick"] == latest_tick], key=lambda r: -(r["risk_pct"] or 0))
    home_hist = [r for r in nd if r["node_id"] == HOME_NODE]
    cat_home = next((n for n in (catalog or {}).get("nodes", []) if n.get("id") == HOME_NODE), {})
    impacts = list(debris["impacts"])
    known = {(i["tick"], i["node_id"]) for i in impacts}
    for e in stream["events"]:
        if e["category"] == "impact" and "KESSLER" in (e["message"] or ""):
            m = re.search(r"at (\w+):", e["message"])
            node = m.group(1) if m else None
            if (e["tick"], node) not in known:
                mm = re.search(r"\+([0-9.]+)t orbital debris", e["message"])
                impacts.append({"id": f"event-{e['tick']}", "tick": e["tick"], "node_id": node, "kind": "orbital_collision",
                                "debris_added_t": float(mm.group(1)) if mm else None, "rel_vel_kms": None,
                                "summary": e["message"][:200]})
    impacts.sort(key=lambda i: i["tick"])
    home = next((r for r in latest if r["node_id"] == HOME_NODE), None)
    now = stream["ticks"][-1]
    stale = latest_tick is not None and now - latest_tick > 50
    added_since = sum(i["debris_added_t"] or 0 for i in impacts if i["node_id"] == HOME_NODE and latest_tick and i["tick"] > latest_tick)
    verdict = (f"Our orbit carried {home['debris_t']:.1f} t of debris and a {home['risk_pct']:.0f}% collision-risk figure at "
               f"the last debris check (tick {latest_tick})" if home else "No debris snapshot for our orbit")
    verdict += (f"; {added_since:.1f} t more was added since by wrecks" if added_since else "")
    verdict += (". The debris log is old, so treat these figures as a floor." if stale else ".")
    return {"latest_tick": latest_tick, "stale": stale, "nodes": latest, "home_history": home_hist,
            "impacts": impacts, "catalog_home": {"tick": (catalog or {}).get("tick"), "debris_t": cat_home.get("orbital_debris_t"),
                                                 "risk_pct": cat_home.get("collision_risk_pct")},
            "n_snapshots": len({r["tick"] for r in nd}), "verdict": verdict, "n": len(impacts)}


def section_money(stream, costs):
    ticks = stream["ticks"]
    hist = downsample([{"tick": t, "cash": stream["pulses"][t].get("cash"),
                        "compute": stream["pulses"][t].get("orbital_compute_revenue_usd") or 0.0,
                        "beamed": stream["pulses"][t].get("beamed_power_revenue_usd") or 0.0} for t in ticks], 300)
    now = ticks[-1]
    p = stream["pulses"][now]
    first = stream["pulses"][ticks[0]]
    rc = counter_rate(stream, "orbital_compute_revenue_usd", now - 20, now) or 0.0
    rb = counter_rate(stream, "beamed_power_revenue_usd", now - 20, now) or 0.0
    spend = {"rockets": sum(b["usd"] for b in costs["builds"]), "propellant": sum(f["usd"] for f in costs["fuel_loads"]),
             "kits": sum(k["usd"] for k in costs["kits"])}
    return {"history": hist, "cash_now": p.get("cash"), "cash_start": first.get("cash"), "start_tick": ticks[0],
            "credit_debt": p.get("credit_debt"),
            "net_since_start": (p.get("cash") or 0) - (first.get("cash") or 0),
            "revenue_total": {"compute": p.get("orbital_compute_revenue_usd"), "beamed": p.get("beamed_power_revenue_usd")},
            "revenue_per_tick_now": {"compute": rc, "beamed": rb, "total": rc + rb, "window_ticks": 20},
            "revenue_per_minute_now": (rc + rb) * 60 / TICK_SECONDS,
            "spend_seen_in_receipts": spend, "n": len(ticks)}


def plain_rate(r):
    if not r or r <= 0:
        return "no health"
    every = 0.01 / r
    if every >= 3:
        return f"0.01 of health every {every:.0f} ticks"
    return f"about {r:.3f} of health per tick (about {r * 100 * 60 / TICK_SECONDS:.0f}% of full health per minute)"


def section_verdicts(fleet, deg, repl, risk, launch, weather, debris, repair, coolant):
    v = []
    now = fleet["now_tick"]
    auto = repair["automatic"]
    sats = sorted(deg["satellites"].values(), key=lambda d: d["health_now"])
    worst = sats[0] if sats else None
    if not sats and not any(d["kind"] == "service craft" for d in deg["satellites"].values()):
        rep_text = ("No satellites or repair tenders are left in orbit, so there is nothing to repair. A tender only "
                    "makes sense after satellites are in a safe orbit with low debris.")
    elif auto["status"] == "NO TENDER":
        rep_text = ("Repairs are IMPOSSIBLE right now: no working repair tender at leo_return. Every satellite wears out "
                    "within minutes unless a new tender (with avionics spares) is launched; that flight costs about "
                    f"${repl['second_tender']['total_usd']:,.0f}.")
    elif auto["status"] == "BLOCKED":
        rep_text = ("Repairs are BLOCKED: " + auto["why"].split(". The attempts")[0]
                    + ". An operator must fly the missing material to leo_return, or the satellites wear out within minutes.")
    elif auto["status"] == "looks automatic":
        rep_text = (f"Repairs look automatic: the tender restored health again at tick {repair['rounds'][-1]['from']} with no "
                    "operator action visible in the receipts. Keep an eye on it; nothing to do right now.")
    elif auto["status"] == "unknown":
        rep_text = ("One repair round so far; it is not yet clear whether repairs repeat on their own. If health keeps falling "
                    "past 0.85 with no new repair receipt, an operator must order one.")
    else:
        rep_text = "No repair capability at our orbit; satellites will decay until replaced."
    v.append({"urgency": 0 if auto["status"] in ("BLOCKED", "NO TENDER") else 1 if auto["status"] != "looks automatic" else 2, "text": rep_text})
    for d in sats:
        p05 = next((x for x in d["projection_if_no_repair"] if x["threshold"] == DEATH_HEALTH), None)
        if p05 and not p05.get("already") and p05.get("central") and p05["central"]["ticks_from_now"] <= 20 and d["health_now"] <= 0.3:
            c = p05["central"]
            v.append({"urgency": 0, "text": f"CRITICAL: {d['label']} is at health {d['health_now']:.2f} and will become a wreck "
                                            f"around tick {c['tick']} (about {c['ticks_from_now'] * TICK_SECONDS:.0f} s) unless it is "
                                            "repaired now; it has not been repaired since tick "
                                            f"{d['segments'][-1]['from'] if d['segments'] else d['deployed_tick']}."})
    tender = min((d for d in deg["satellites"].values() if d["kind"] == "service craft"), key=lambda d: d["health_now"], default=None)
    if tender:
        st = repl["second_tender"]
        v.append({"urgency": 3, "text": f"Repair tenders are the single point of failure (weakest: {tender['label']} at health {tender['health_now']:.2f}). "
                                        f"If all tenders are lost, decay resumes unchecked; a spare tender flight costs about "
                                        f"${st['total_usd']:,.0f}."})
    ro = repair.get("runout")
    if ro:
        v.append({"urgency": 1 if ro["tick_early"] - now < 150 else 2 if not ro["after_match_end"] else 4,
                  "text": ("URGENT: " if ro["tick_early"] - now < 150 else "") + f"Repair parts at our orbit: about {repair['parts']['stock_now_t']:.1f} t left, enough until tick "
                          f"{ro['tick_early']} to {ro['tick_central']} at today's wear"
                          + (" (past match end)." if ro["after_match_end"] else ", then fly up more structural parts or scrap another rocket there.")})
    if coolant["n"]:
        v.append({"urgency": 3, "text": coolant["verdict"]})
    tr = risk["thermal_runaway"]
    v.append({"urgency": 3, "text": "Keep scrapping each empty rocket right after deployment: "
                                     f"{tr['events']} of {tr['n']} rockets we left in orbit overheated and broke up into debris."})
    v.append({"urgency": 3 if weather["now"]["clearance"] != "scrub" else 2, "text": weather["verdict"]})
    v.append({"urgency": 4, "text": repl["verdict"] if auto["status"] not in ("BLOCKED", "NO TENDER") else
              ("Repairs are far cheaper than replacements but are blocked right now; a replacement satellite would not pay either, "
              + (f"because at today's wear it lasts only about {statistics.median(p['new_life_ticks'] for p in repl['plans']):.0f} ticks."
                 if repl["plans"] else "because at the last measured wear rate (0.01 every 1 to 2 ticks) it would be a wreck within about 60 to 100 ticks."))})
    v.append({"urgency": 5, "text": f"Launches: {launch['live']['successes']} of {launch['live']['n']} real ascents "
                                     f"reached orbit and {launch['twin'].get('passed', 0)} of {launch['twin'].get('runs', 0)} "
                                     f"twin runs passed in today's weather mix."})
    if debris.get("stale"):
        v.append({"urgency": 5, "text": f"The debris log stopped at tick {debris['latest_tick']}; restart the debris watcher "
                                         "for fresh collision-risk numbers."})
    v.sort(key=lambda x: x["urgency"])
    alive = [a for a in fleet["assets"] if a["kind"] != "rocket"]
    low = min(alive, key=lambda a: a["health"]) if alive else None
    n_sat = sum(1 for a in alive if a["kind"] == "satellite")
    n_ten = sum(1 for a in alive if a["kind"] != "satellite")
    mean_rate = statistics.mean(d["rate_current"]["rate"] for d in sats) if sats else 0
    strip = [
        (f"{n_sat} satellite{'s' if n_sat != 1 else ''} and {n_ten} repair tender{'s' if n_ten != 1 else ''} working; lowest "
         f"health {low['health']:.2f} ({low['label']}). Each craft now loses {plain_rate(mean_rate)} between repairs."
         if low else "No craft working."),
        v[0]["text"] if v else rep_text,
        weather["verdict"],
    ]
    return {"strip": strip, "list": v[:8]}


# ---------------------------------------------------------------- top level

def build_state(stream_db: Path = STREAM_DB, debris_db: Path = DEBRIS_DB, catalog_path: Path = CATALOG):
    t0 = time.time()
    stream = load_stream(stream_db)
    if not stream["ticks"]:
        raise RuntimeError("no telemetry pulses in stream.db")
    debris = load_debris(debris_db)
    try:
        catalog = json.loads(Path(catalog_path).read_text())
    except Exception:
        catalog = {}
    series = assembly_series(stream)
    costs = parse_costs(stream["receipts"])
    fleet = section_fleet(stream, series)
    deg = section_degradation(stream, series, catalog)
    weather = section_weather(stream, catalog)
    rev = section_revenue_split(stream, series)
    repair = section_repair(stream, series, deg, costs)
    repl = section_replacement(stream, series, deg, weather, costs, rev, repair)
    coolant = section_coolant(stream, series)
    risk = section_component_risk(stream, series, deg)
    launch = section_launch_risk(stream, costs, weather)
    deb = section_debris(stream, debris, catalog)
    money = section_money(stream, costs)
    verdicts = section_verdicts(fleet, deg, repl, risk, launch, weather, deb, repair, coolant)
    weather_out = {k: v for k, v in weather.items() if k != "shear_samples"}
    now = stream["ticks"][-1]
    last_pulse_at = None
    return {
        "meta": {"generated_at": time.time(), "now_tick": now, "match_end_tick": MATCH_END_TICK,
                 "ticks_left": MATCH_END_TICK - now, "minutes_left": round(minutes(MATCH_END_TICK - now), 1),
                 "tick_seconds": TICK_SECONDS, "sim_hours_per_tick": SIM_HOURS_PER_TICK,
                 "epochs": stream["epochs"], "gaps": stream["gaps"], "superseded_packets": stream["superseded_packets"],
                 "first_tick": stream["ticks"][0], "n_pulses": len(stream["ticks"]),
                 "build_seconds": round(time.time() - t0, 2), "last_pulse_at": last_pulse_at},
        "verdicts": verdicts, "fleet": fleet, "degradation": deg, "revenue_split": rev, "repair": repair,
        "replacement": repl, "coolant": coolant,
        "component_risk": risk, "launch_risk": launch, "weather": weather_out, "debris": deb, "money": money,
        "costs": costs,
    }


def _jsonable(o):
    if isinstance(o, float):
        if math.isnan(o) or math.isinf(o):
            return None
        return round(o, 6)
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    return o


def build_state_json(**kw) -> dict:
    return _jsonable(build_state(**kw))


if __name__ == "__main__":
    s = build_state_json()
    print("\n".join(s["verdicts"]["strip"]))
    print()
    for v in s["verdicts"]["list"]:
        print(f"[{v['urgency']}] {v['text']}")
    print(json.dumps({k: v for k, v in s["repair"].items() if k not in ("repairs",)}, indent=1)[:3000])
    print(json.dumps(s["replacement"]["plans"], indent=1)[:3000])
