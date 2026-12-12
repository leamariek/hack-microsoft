"""Per-option delivered mass, cost and revenue gain against staying in low orbit. Prints markdown tables for REPORT.md.
Inputs are live public data saved in data/ (market macro at tick 1255), the validated vehicle model in sizing.py and the solver windows.
Run: python3 -I economics.py"""
import json, math, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from sizing import *
from design_search import search, build, KICK, SAT_T, SAT_COST

macro = json.load(open(os.path.join(HERE, "data", "v1_market_macro.json")))["sectors"]["beamed_energy"]
P0, QCAP, QW = 480.0, macro["demand_capacity"], macro["tick_world_supply"]
PRICE = P0 / (1 + 0.65 * QW / QCAP)
LEO_REV = 350.0                     # USD per tick, one transmitter at leo_return (README Phase 3, measured; recomputed from the stream: about 355)
LEO_MWH = LEO_REV / PRICE           # MWh per tick behind that
COUPLE = {"leo_return": 0.62 * 0.66, "meo_ring": 0.88 * 0.86, "geo_ring": 1.00 * 0.9775}
RATIO = {k: v / COUPLE["leo_return"] for k, v in COUPLE.items()}
NOW, END = 1420, 10080
TICKS = END - NOW - 12                # fly now-ish, 12 ticks to deploy
SAT_LEO_COST = 185153.0 + 98721.0 + SAT_COST    # stock lifter + fuel + satellite kit (what the README and receipts show)


def price_at(extra_mwh):
    return P0 / (1 + 0.65 * (QW + extra_mwh) / QCAP)


def rev_per_sat(orbit, extra_mwh_total=0.0):
    mwh = LEO_MWH * RATIO[orbit]
    return mwh * price_at(extra_mwh_total)


rows = []
def row(name, vehicle, launches, nsat, orbit, cash_total, delivered_t, note=""):
    r_now = rev_per_sat(orbit) * nsat
    r_leo = LEO_REV * nsat
    rows.append(dict(option=name, vehicle=vehicle, launches=launches, sats=nsat, orbit=orbit, delivered_t=round(delivered_t, 1),
                     cash_usd=round(cash_total), per_sat_usd=round(cash_total / nsat), rev_per_tick=round(r_now), leo_same_sats_rev=round(r_leo),
                     gain_per_tick=round(r_now - r_leo), rev_per_1k_usd=round(1000 * r_now / cash_total, 2), note=note))


if __name__ == "__main__":
    print("price today %.1f USD/MWh (world %.1f of cap %.1f); LEO sat %.3f MWh/tick; ratio geo %.3f meo %.3f" % (PRICE, QW, QCAP, LEO_MWH, RATIO["geo_ring"], RATIO["meo_ring"]))
    st = stock()
    # 0: LEO baselines
    row("L0 stay in LEO, stock lifter", "Starter Lifter Mk-I", 1, 1, "leo_return", SAT_LEO_COST, 7.8, "baseline, ascent_v1 proven")
    heavy = [Stage(650, "hydrolox", 30.0, 22000.0), Stage(320, "hydrolox", 120.0, 9000.0)]
    hv = vehicle_cost(heavy) + prop_cost(heavy)[0]
    for cap, ns in ((40.0, 5), (74.0, 9)):
        row("L1 stay in LEO, heavy 2-stage (%d t cap)" % cap, "heavy job vehicle (650/320 hydrolox)", 1, ns, "leo_return", hv + ns * SAT_COST, ns * SAT_T, "payload cap %.0f t: %d sats" % (cap, ns))
    # 1: stock lifter kick
    r = evaluate(st, SAT_T, sep_left=35.0); kd = r["isp"] * G0 * math.log(r["m_orbit"] / (r["m_orbit"] - r["leftover"]))
    r1 = evaluate(st, SAT_T, sep_left=1.0); kd1 = r1["isp"] * G0 * math.log(r1["m_orbit"] / (r1["m_orbit"] - r1["leftover"]))
    print("stock lifter kick dv with 7.8 t: %.0f m/s (S1 sep 35 t), %.0f (S1 burned out); need %.0f" % (kd, kd1, KICK["geo_ring"]))
    row("O1 stock lifter upper-stage kick", "Starter Lifter Mk-I", 1, 0, "geo_ring", SAT_LEO_COST, 0.0, "kick dv %.0f/%.0f m/s vs %.0f needed: cannot" % (kd, kd1, KICK["geo_ring"])) if False else None
    # refuel: lifter A (sat 7.8 + 5.7 t propellant cargo) + donors
    def refuel(sep_left):
        a = evaluate(st, 13.5, sep_left=sep_left)
        resA = a["leftover"] + (13.5 - SAT_T)
        donor = evaluate(st, 13.5, sep_left=sep_left)["leftover"] + 13.5
        dry = 4.212 + 9.989
        need = (dry + SAT_T) * (math.exp(KICK["geo_ring"] / (ISP2 * G0)) - 1.0) if False else (dry + SAT_T) * (math.exp(KICK["geo_ring"] / (463.79 * G0)) - 1.0)
        nd = math.ceil(max(0.0, need - resA) / donor)
        return need, resA, donor, nd
    for sl in (35.0, 1.0):
        need, resA, donor, nd = refuel(sl)
        print("refuel S1 sep %.0f t: need %.1f t in lifter A, A has %.1f, each donor gives %.1f, donors %d" % (sl, need, resA, donor, nd))
        row("R%d refuel: stock lifters, S1 sep %d t" % (1 if sl > 10 else 2, sl), "Starter Lifter Mk-I x%d" % (1 + nd), 1 + nd, 1, "geo_ring",
            (1 + nd) * (185153.0 + 98721.0) + SAT_COST, SAT_T, "needs %.1f t in A, donors %d" % (need, nd))
    # tug via heavy vehicle
    # custom designs
    for tgt in ("geo_ring", "meo_ring"):
        for n in (1, 2):
            for s3 in (True, False):
                b = search(tgt, n, allow_s3=s3)
                if b:
                    row("%s %d-stage custom, %d sat%s" % ("D" if not s3 else "K", len(b["stages"]), n, "s" if n > 1 else ""), "S1 %s %d / S2 %d / S3 %d t" % (b["s1"], b["p1"], b["p2"], b["p3"]),
                        1, n, tgt, b["total"], b["payload_t"], "kick %d m/s, liftoff %.0f t" % (b["kick_dv_ms"], b["liftoff_t"]))
    # fix: row() sats for refuel rows is number of sats delivered = 1, launches = nd+1
    for rw in rows:
        pass
    json.dump(rows, open(os.path.join(HERE, "options_table.json"), "w"), indent=1)
    print()
    print("| option | vehicle | launches | sats | orbit | delivered t | cash USD | per sat | rev/tick | gain/tick vs LEO same sats | rev per 1k USD |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for rw in rows:
        print("| %(option)s | %(vehicle)s | %(launches)s | %(sats)s | %(orbit)s | %(delivered_t)s | %(cash_usd)s | %(per_sat_usd)s | %(rev_per_tick)s | %(gain_per_tick)s | %(rev_per_1k_usd)s |" % rw)
