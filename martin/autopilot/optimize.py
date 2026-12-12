"""Plan search over the Monte Carlo. Writes autopilot/data/results.json and autopilot/plan.json.
usage: PYTHONPATH=. .venv/bin/python -m autopilot.optimize [--runs 400]"""
from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, replace
from pathlib import Path

from . import model as M
from .sim import Plan, simulate

HERE = Path(__file__).resolve().parent
KEEP = ("label", "nev_mean", "nev_p05", "nev_p95", "profit_mean", "profit_p05", "p_loss", "capital_at_risk_mean",
        "max_drawdown_p95", "spent_mean", "revenue_mean", "repair_mean", "sats_bought_mean", "sats_alive_end_mean",
        "wrecks_mean", "retired_mean", "lost_in_delivery_mean", "payback_ticks_median", "debris_end_mean", "price_end_mean",
        "unit_cost_sat", "flight_usd", "credit_cost_mean", "start_tick", "start_cash")


def slim(r: dict) -> dict:
    return {k: r.get(k) for k in KEEP}


def run(plan: Plan, runs: int, seed: int = 7, **pover) -> dict:
    p = M.Params.calibrated(**pover) if pover else None
    return slim(simulate(plan, runs=runs, seed=seed, params=p))


def roi_table(runs: int) -> list[dict]:
    """One satellite alone (no tender), per type and orbit: profit per dollar and payback."""
    rows = []
    p = M.Params.calibrated()
    for orbit, preset in (("meo_ring", "meo_m3"), ("geo_ring", "geo_m3"), ("leo_return", "leo_lifter")):
        dl = M.DELIVERY_PRESETS[preset]
        o = M.orbits()[orbit]
        for t in M.sat_types().values():
            if not t.earns:
                continue
            fits = t.mass_t <= dl.payload_t
            mwh, pf = M.q_per_tick(t, o, p)
            pr_be = M.price("beamed_energy", p.rival_supply_be + mwh, p.cap_be)
            pr_oc = M.price("orbital_compute", p.rival_supply_oc + pf, p.cap_oc)
            rev_now = mwh * pr_be + pf * pr_oc
            cost = t.kit_usd + dl.flight_usd()
            row = {"orbit": orbit, "type": t.name, "mass_t": t.mass_t, "kit_usd": round(t.kit_usd), "fits": fits,
                   "cost_usd": round(cost), "rev_per_tick_now": round(rev_now), "risk_pct_now": round(o.risk_pct, 1),
                   "thermal_margin_k": round(t.thermal_margin_k, 1), "survives_radiator_loss": t.survives_radiator_loss,
                   "payback_ticks_now": round(cost / rev_now) if rev_now > 0 else None}
            if fits:
                r = run(Plan(orbit=orbit, sat=t.name, n_sats=1, tenders=0, delivery=preset), runs)
                row.update(profit_mean=round(r["profit_mean"]), roi=round(r["profit_mean"] / cost, 2),
                           p_loss=r["p_loss"], payback_ticks_sim=r["payback_ticks_median"])
            rows.append(row)
    rows.sort(key=lambda x: -(x.get("roi") if x.get("roi") is not None else -99))
    return rows


def marginal_curve(base: Plan, runs: int, nmax: int = 15) -> list[dict]:
    out, prev = [], None
    for n in range(0, nmax + 1):
        r = run(replace(base, n_sats=n), runs)
        row = {"n": n, "nev_mean": round(r["nev_mean"]), "profit_mean": round(r["profit_mean"]), "p_loss": r["p_loss"],
               "capital_at_risk": round(r["capital_at_risk_mean"]), "sats_bought": r["sats_bought_mean"]}
        if prev is not None:
            row["marginal_nev"] = round(r["nev_mean"] - prev["nev_mean"])
            row["marginal_roi"] = round(row["marginal_nev"] / r["unit_cost_sat"], 2)
        out.append(row)
        prev = r
    return out


def break_even_flight(base: Plan, runs: int) -> dict:
    """Flight cost per satellite at which E[profit] = 0 (bisection on the absolute flight cost)."""
    lo, hi = 0.0, 20_000_000.0
    preset = M.DELIVERY_PRESETS[base.delivery]
    for _ in range(18):
        mid = 0.5 * (lo + hi)
        dl = replace(preset, flight_abs_usd=mid)
        r = simulate(base, runs=runs, seed=11, delivery=dl)
        if r["profit_mean"] > 0:
            lo = mid
        else:
            hi = mid
    return {"plan": base.label(), "break_even_flight_usd": round(lo), "m3_flight_usd": preset.flight_usd(),
            "headroom_x": round(lo / preset.flight_usd(), 2)}


def tender_compare(runs: int, n: int) -> list[dict]:
    rows = []
    for ws in (1, 3, 5, 10, 20, 50):
        for name, plan in (("tender first", Plan(sat="beam1", n_sats=n, tenders=1, tender_first=True)),
                           ("satellites first", Plan(sat="beam1", n_sats=n, tenders=1, tender_first=False)),
                           ("no tender", Plan(sat="beam1", n_sats=n, tenders=0))):
            r = run(plan, runs, wear_scale=ws)
            meo = M.orbits()["meo_ring"]
            pp = M.Params.calibrated()
            rate = M.decay_rate(meo.debris_t, pp, "meo_ring") * ws
            c_meo = M.decay_rate(1.0, pp, "meo_ring") - pp.wear_floor
            rows.append({"wear_scale": ws, "wear_per_tick_now": rate, "equiv_debris_t": round((rate - pp.wear_floor) / c_meo, 1),
                         "order": name, "nev_mean": round(r["nev_mean"]), "p_loss": r["p_loss"],
                         "sats_alive_end": r["sats_alive_end_mean"], "wrecks": r["wrecks_mean"], "retired": r["retired_mean"], "repair_usd": round(r["repair_mean"])})
    return rows


def sensitivity(base: Plan, runs: int) -> list[dict]:
    ref = run(base, runs)
    rows = [{"factor": "base", "value": "", "nev_mean": round(ref["nev_mean"]), "p_loss": ref["p_loss"], "delta": 0}]
    cases = [
        ("delivery cost per flight", [("$750k", {"delivery": "meo_m3_750k"}), ("$1.0M", {"delivery": "meo_m3_1m"})], "plan"),
        ("delivery success", [("0.70", {"delivery": "meo_m3_p70"}), ("0.95", {"delivery": "meo_m3_p95"})], "plan"),
        ("MEO wear x", [("x5", {"wear_scale": 5}), ("x20", {"wear_scale": 20})], "param"),
        ("rival supply growth MWh/tick/tick", [("0", {"rival_growth_be": 0.0}), ("0.10", {"rival_growth_be": 0.10}),
                                               ("0.25", {"rival_growth_be": 0.25})], "param"),
        ("thermal kill per fault event", [("0", {"p_kill_leak_auto": 0.0}), ("0.005", {"p_kill_leak_auto": 0.005}),
                                          ("0.02", {"p_kill_leak_auto": 0.02})], "param"),
        ("rival breakups in our orbit (x base 1 per 20,000 ticks)", [("x10", {"rival_shatter_mult": 10}), ("x40", {"rival_shatter_mult": 40})], "param"),
        ("no site autonomy", [("off", {"autonomy": False})], "param"),
        ("MEO output = LEO output (coupling scaling wrong)", [("x1.0", {"q_tx_leo": None})], "param"),
        ("rival saturation ceiling (x demand cap)", [("1.0", {"rival_cap_mult": 1.0}), ("6.0", {"rival_cap_mult": 6.0})], "param"),
    ]
    for factor, vals, kind in cases:
        for label, ov in vals:
            if kind == "plan":
                r = run(replace(base, **ov), runs)
            elif "q_tx_leo" in ov:
                p = M.Params.calibrated()
                f = M.orbit_factor(M.orbits()["meo_ring"])
                r = slim(simulate(base, runs=runs, seed=7, params=M.Params.calibrated(
                    q_tx_leo=p.q_tx_leo / f, q_tx_band=(p.q_tx_band[0] / f, p.q_tx_band[1] / f))))
            else:
                r = run(base, runs, **ov)
            rows.append({"factor": factor, "value": label, "nev_mean": round(r["nev_mean"]), "p_loss": r["p_loss"],
                         "delta": round(r["nev_mean"] - ref["nev_mean"])})
    return rows


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=400)
    a = ap.parse_args(argv)
    t0 = time.time()
    R = a.runs
    res: dict = {"start": M.sim_start(), "assumptions": M.ASSUMPTIONS, "types": M.table_types("meo_ring")}
    res["roi_table"] = roi_table(R)
    base = Plan(orbit="meo_ring", sat="beam1", n_sats=10, tenders=1, tender_first=True, delivery="meo_m3")
    res["marginal_curve"] = marginal_curve(replace(base, tenders=0), R)
    # candidate plans
    cands = []
    for n in (3, 5, 8, 10, 12, 15):
        for tenders, tf in ((0, True), (1, True), (1, False)):
            for credit in (0.0, 1_000_000.0):
                pl = replace(base, n_sats=n, tenders=tenders, tender_first=tf, credit_max=credit)
                cands.append((pl, run(pl, R)))
    for pl, r in cands:
        r["plan"] = asdict(pl)
    res["candidates"] = [r for _, r in cands]
    ten = [r for pl, r in cands if pl.n_sats == 10]
    top = max(r["nev_mean"] for r in ten)
    # within 3 % of the top, prefer no credit (it barely changes the outcome and adds debt)
    best10 = max(ten, key=lambda r: (r["nev_mean"] >= 0.97 * top and r["plan"]["credit_max"] == 0, r["nev_mean"]))
    best = max(res["candidates"], key=lambda r: r["nev_mean"] - 0.0 * r["p_loss"])
    stop_plan = replace(base, n_sats=15, stop_rule=True)
    res["stop_rule_plan"] = run(stop_plan, R)
    res["best_to_10"] = run(Plan(**best10["plan"]), 1000)
    res["best_to_10"]["plan"] = best10["plan"]
    res["best_overall"] = run(Plan(**best["plan"]), 1000)
    res["best_overall"]["plan"] = best["plan"]
    res["do_nothing_nev"] = M.sim_start()[1]
    res["geo_10"] = run(replace(base, orbit="geo_ring"), R)
    res["leo_10"] = run(replace(base, orbit="leo_return", tenders=0), R)
    res["break_even_one_sat"] = break_even_flight(replace(base, n_sats=1, tenders=0), 300)
    res["break_even_ten_sats"] = break_even_flight(replace(base, n_sats=10, tenders=1), 300)
    res["tender_compare"] = tender_compare(R, 10)
    res["sensitivity"] = sensitivity(Plan(**best10["plan"]), R)
    res["seconds"] = round(time.time() - t0, 1)
    (M.ROOT / "autopilot" / "data").mkdir(exist_ok=True)
    (HERE / "data" / "results.json").write_text(json.dumps(res, indent=1, default=str))
    plan_out = dict(best10["plan"], plan_id="ap1", kit_usd=M.sat_types()[best10["plan"]["sat"]].kit_usd, blueprint=M.sat_types()[best10["plan"]["sat"]].blueprint,
                    tender_blueprint="repair_tender_mk1", delivery_detail=asdict(M.DELIVERY_PRESETS[best10["plan"]["delivery"]]),
                    expected={k: res["best_to_10"][k] for k in ("nev_mean", "p_loss", "profit_mean", "payback_ticks_median")},
                    assumed_rev_per_sat_tick=next(r["rev_per_tick_now"] for r in res["roi_table"]
                                                  if r["orbit"] == best10["plan"]["orbit"] and r["type"] == best10["plan"]["sat"]),
                    assumed_wear_per_tick=M.decay_rate(M.orbits()[best10["plan"]["orbit"]].debris_t, M.Params.calibrated(), best10["plan"]["orbit"]))
    (HERE / "plan.json").write_text(json.dumps(plan_out, indent=1))
    return res


if __name__ == "__main__":
    r = main()
    print(json.dumps({k: r[k] for k in ("best_to_10", "best_overall", "do_nothing_nev", "break_even_one_sat",
                                         "break_even_ten_sats", "stop_rule_plan", "seconds")}, indent=1, default=str))
    for row in r["roi_table"]:
        print("roi", row)
    for row in r["marginal_curve"]:
        print("marg", row)
    for row in r["tender_compare"]:
        print("tender", row)
    for row in r["sensitivity"]:
        print("sens", row)
    print("geo", r["geo_10"]["nev_mean"], r["geo_10"]["p_loss"], "leo", r["leo_10"]["nev_mean"], r["leo_10"]["p_loss"])
