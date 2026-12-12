"""More simulations: proven designs only (one transmitter), today's real debris, several rival/debris futures.
usage: PYTHONPATH=. .venv/bin/python -m autopilot.scenarios"""
from __future__ import annotations
import dataclasses, json, sys
from . import model as M
from .sim import Plan, simulate

RUNS = 600

def set_leo(debris_t, risk, inflow):
    o = M.orbits()
    base = o["leo_return"]
    shat = (inflow / 0.30) * (1 / 150) if inflow > 0 else 0.0
    o["leo_return"] = dataclasses.replace(base, debris_t=debris_t, risk_pct=risk, debris_inflow_t=inflow, rival_shatter_rate=shat)

def go(plan, delivery=None, params=None, seed=11):
    return simulate(plan, runs=RUNS, seed=seed, params=params, delivery=delivery)

def row(label, r):
    return dict(label=label, nev=r["nev_mean"], p05=r["nev_p05"], p95=r["nev_p95"], loss=r["p_loss"], risk=r["capital_at_risk_mean"],
                spent=r["spent_mean"], revenue=r["revenue_mean"], bought=r["sats_bought_mean"], alive=r["sats_alive_end_mean"],
                price_end=r["price_end_mean"], payback=r["payback_ticks_median"], lost=r["lost_in_delivery_mean"])

def main():
    st = M.sim_start(); out = {"start": st, "futures": {}, "keys": None}
    leo_dl = dataclasses.replace(M.DELIVERY_PRESETS["leo_lifter"], success_p=0.95)
    futures = {"LEO stays clean (no new wrecks)": 0.0, "LEO sees a few wrecks (0.03 t/tick)": 0.03,
               "LEO sees many wrecks (0.1 t/tick)": 0.10, "LEO cascade returns (0.3 t/tick, the old model)": 0.30}
    for fname, inflow in futures.items():
        set_leo(1.57, 22.2, inflow)
        rows = []
        for n in (1, 3, 5, 10):
            r = go(Plan(orbit="leo_return", sat="beam1", n_sats=n, delivery="leo_lifter", tenders=0, tender_first=False), delivery=leo_dl)
            rows.append(row(f"LEO x{n}", r))
        for n in (1, 3, 5, 10, 15):
            r = go(Plan(orbit="meo_ring", sat="beam1", n_sats=n, delivery="meo_m3", tenders=0, tender_first=False))
            rows.append(row(f"MEO x{n}", r))
        out["futures"][fname] = rows
        if out["keys"] is None: out["keys"] = sorted(r.keys())[:60]
    # MEO with the transfer proven (0.95) and with it failing more (0.7), 3 vs 10
    set_leo(1.57, 22.2, 0.03)
    for lab, pre in (("M3 success 0.95", "meo_m3_p95"), ("M3 success 0.70", "meo_m3_p70")):
        rows = []
        for n in (3, 10):
            rows.append(row(f"MEO x{n}", go(Plan(orbit="meo_ring", sat="beam1", n_sats=n, delivery=pre, tenders=0, tender_first=False))))
        out["futures"]["MEO only, " + lab] = rows
    # rival supply and wear stress for MEO 3 vs 10
    for lab, over in (("rivals regrow 3x faster", dict(rival_growth_be=0.108)), ("rivals never regrow", dict(rival_growth_be=0.0)),
                      ("MEO wear x5", dict(wear_scale=5.0)), ("both bad: rivals 3x and wear x5", dict(rival_growth_be=0.108, wear_scale=5.0))):
        rows = []
        for n in (3, 10):
            p = M.Params.calibrated(**over)
            rows.append(row(f"MEO x{n}", go(Plan(orbit="meo_ring", sat="beam1", n_sats=n, delivery="meo_m3", tenders=0, tender_first=False), params=p)))
        out["futures"]["MEO, " + lab] = rows
    json.dump(out, open("autopilot/data/scenarios.json", "w"), indent=1, default=float)
    return out

if __name__ == "__main__":
    o = main()
    print("start", o["start"])
    for f, rows in o["futures"].items():
        print("\n==", f)
        for r in rows:
            print(f"  {r['label']:8s} NEV ${r['nev']/1e6:6.2f}M  p5 ${r['p05']/1e6:5.2f}M  loss {r['loss']*100:3.0f}%  atrisk ${r['risk']/1e6:4.2f}M  spent ${r['spent']/1e6:5.2f}M  revenue ${r['revenue']/1e6:5.2f}M  bought {r['bought']:4.1f} alive_end {r['alive']:4.1f}  price_end ${r['price_end']:.0f}")
