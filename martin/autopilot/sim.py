"""Tick-level Monte Carlo of a satellite plan (vectorised over runs, step = `dt` ticks).

    from autopilot.sim import Plan, simulate
    res = simulate(Plan(orbit="meo_ring", sat="beam2", n_sats=10, delivery="meo_tug_2x"), runs=500, seed=1)
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np

from . import model as M

# risk % per tonne of debris (MEASURED from debris.db + catalog anchors; LEO saturates at 100)
RISK_PER_T = {"leo_return": 4.0, "meo_ring": 1.71, "geo_ring": 1.57}


@dataclass
class Plan:
    orbit: str = "meo_ring"
    sat: str = "beam2"
    n_sats: int = 10
    delivery: str = M.DEFAULT_PRESET
    tenders: int = 1
    tender_first: bool = True       # False: tender flies after the satellites
    start_tick: int = 0             # 0 = model.sim_start()
    launch_gap: int = 15            # ticks between launches (one pad, weather)
    cash_floor: float = 500_000.0
    credit_max: float = 0.0
    stop_rule: bool = False         # stop buying when projected marginal ROI < hurdle
    hurdle: float = 1.0
    name: str = ""

    def label(self) -> str:
        return self.name or f"{self.n_sats}x{self.sat}@{self.orbit}/{self.delivery}/t{self.tenders}"


def _delivery(plan: Plan) -> M.Delivery:
    if plan.delivery == "design_readme":
        d = M.design_preset()
        if d is not None:
            return d
    if plan.orbit == "leo_return":
        return M.DELIVERY_PRESETS["leo_lifter"]
    if plan.orbit == "geo_ring" and plan.delivery.startswith("meo_m3"):
        return M.DELIVERY_PRESETS["geo_m3"]
    return M.DELIVERY_PRESETS[plan.delivery]


def simulate(plan: Plan, runs: int = 500, seed: int = 0, params: M.Params | None = None,
             dt: int = 4, cash0: float | None = None, delivery: M.Delivery | None = None) -> dict:
    p = params or M.Params.calibrated()
    rng = np.random.default_rng(seed)
    orbit = M.orbits()[plan.orbit]
    sat = M.sat_types()[plan.sat]
    dl = delivery or _delivery(plan)
    cal = M.cal()
    st_tick, st_cash = M.sim_start()
    cash_start = float(st_cash if cash0 is None else cash0)
    T0, T1 = plan.start_tick or st_tick, M.MATCH_END_TICK
    if sat.mass_t > dl.payload_t + 1e-9:
        raise ValueError(f"{sat.name} is {sat.mass_t} t, over the {dl.payload_t} t payload of {dl.name}")
    gap = max(plan.launch_gap, dl.min_gap_ticks)
    steps = max(1, (T1 - T0) // dt)
    R = runs

    n_t = plan.tenders if dl.available else 0
    n_s = plan.n_sats if dl.available else 0
    N = n_t + n_s
    order = ([True] * n_t + [False] * n_s) if plan.tender_first else ([False] * n_s + [True] * n_t)
    is_tender = np.array(order, dtype=bool)
    kit = np.array([M.TENDER_KIT_USD if x else sat.kit_usd for x in order])
    spare_t = max(0.0, dl.payload_t - sat.mass_t)
    spares_add = np.array([p.tender_spares_pts if x else spare_t * p.spares_pts_per_t for x in order])
    flight = dl.flight_usd()
    unit_cost = kit + flight
    mwh, pf = M.q_per_tick(sat, orbit, p)
    q_be = np.where(is_tender, 0.0, mwh)
    q_oc = np.where(is_tender, 0.0, pf)

    # per-run random draws
    q_scale = rng.uniform(p.q_tx_band[0], p.q_tx_band[1], R) / max(p.q_tx_leo, 1e-9) if p.q_tx_band[1] > 0 else np.ones(R)
    wear_mult = rng.lognormal(0.0, p.wear_sigma, R) * np.where(rng.random(R) < p.wear_tail_p, p.wear_tail_mult, 1.0)
    growth = p.rival_growth_be * rng.lognormal(0.0, 0.35, R)
    growth_oc = p.rival_growth_oc * rng.lognormal(0.0, 0.35, R)

    cash = np.full(R, cash_start)
    debt = np.zeros(R)
    S_be = np.full(R, p.rival_supply_be)
    S_oc = np.full(R, p.rival_supply_oc)
    cap_be, cap_oc = p.cap_be, p.cap_oc
    D = np.full(R, orbit.debris_t)
    health = np.zeros((R, N))
    alive = np.zeros((R, N), dtype=bool)
    wreck = np.zeros((R, N), dtype=bool)
    lost = np.zeros((R, N), dtype=bool)        # failed delivery
    retired = np.zeros((R, N), dtype=bool)     # scrapped on purpose
    bought = np.zeros((R, N), dtype=bool)
    deploy_at = np.full((R, N), -1)
    next_idx = np.zeros(R, dtype=int)
    last_launch = np.full(R, -10**9)
    spent = np.zeros(R)
    revenue = np.zeros(R)
    sat_rev = np.zeros((R, N))
    payback = np.full((R, N), -1.0)
    repair_cost = np.zeros(R)
    min_nev = np.full(R, cash_start)
    capital_at_risk = np.zeros(R)
    credit_fees = np.zeros(R)
    stopped = np.zeros(R, dtype=bool)
    rev_trace = np.zeros(steps)
    price_trace = np.zeros(steps)
    alive_trace = np.zeros(steps)
    risk_a = RISK_PER_T[plan.orbit]
    spares = np.zeros(R)
    tender_first_live = np.full(R, -1.0)

    for s in range(steps):
        t = T0 + s * dt
        # ---- buying: one launch per run per `launch_gap`, cash floor, optional credit, stop rule
        can = (next_idx < N) & (t - last_launch >= gap) & ~stopped
        if can.any():
            idx = np.minimum(next_idx, N - 1)
            cost = unit_cost[idx]
            if plan.stop_rule:
                # projected marginal value of the next unit vs its cost (only for earning units)
                our = (alive * q_be).sum(1) * q_scale
                pr0 = M.SECTOR_BASE["beamed_energy"] / (1 + M.ELASTICITY * (S_be + our) / cap_be)
                pr1 = M.SECTOR_BASE["beamed_energy"] / (1 + M.ELASTICITY * (S_be + our + q_be[idx] * q_scale) / cap_be)
                left = T1 - t - dl.lead_ticks
                life = np.where(n_t > 0, left, np.minimum(left, (1 - p.retire_health) / np.maximum(M.decay_rate(D, p, plan.orbit), 1e-9)))
                marg = ((our + q_be[idx] * q_scale) * pr1 - our * pr0) * life * dl.success_p * 0.8
                marg += M.ACTIVE_NEV_MULT * kit[idx] * 0.5 * dl.success_p
                earning = ~is_tender[idx]
                stop_now = can & earning & (marg < cost * plan.hurdle)
                stopped |= stop_now
                can &= ~stop_now
            afford = can & (cash - cost >= plan.cash_floor)
            need = can & ~afford & (plan.credit_max > 0)
            if need.any():
                draw = np.where(need, np.minimum(plan.credit_max - debt, plan.cash_floor - (cash - cost) + 1), 0.0)
                ok = need & (draw > 0) & (cash + draw * (1 - p.credit_fee) - cost >= plan.cash_floor)
                debt = np.where(ok, debt + draw, debt)
                cash = np.where(ok, cash + draw * (1 - p.credit_fee), cash)
                credit_fees += np.where(ok, draw * p.credit_fee, 0.0)
                afford |= ok
            if afford.any():
                r = np.nonzero(afford)[0]
                i = idx[r]
                cash[r] -= cost[r]
                spent[r] += cost[r]
                bought[r, i] = True
                success = rng.random(len(r)) < dl.success_p
                deploy_at[r, i] = np.where(success, t + dl.lead_ticks, -2)
                lost[r[~success], i[~success]] = True
                # a failed transfer leaves a wreck in the target orbit half the time (ASSUMED)
                bad = r[~success]
                if len(bad):
                    hit = rng.random(len(bad)) < p.delivery_fail_debris_p
                    D[bad[hit]] += rng.uniform(*p.shatter_t, hit.sum())
                spares[r[success]] += spares_add[i[success]]
                next_idx[r] += 1
                last_launch[r] = t
        # ---- deployments
        dep = (deploy_at >= 0) & (deploy_at <= t) & ~alive & ~wreck & bought & ~lost & ~retired
        if dep.any():
            health[dep] = 1.0
            alive[dep] = True

        # ---- market
        S_be = np.minimum(S_be + growth * dt, p.rival_cap_mult * cap_be)
        S_oc = np.minimum(S_oc + growth_oc * dt, p.rival_cap_mult * cap_oc)
        crash = rng.random(R) < (1 - math.exp(-p.crash_rate * dt))
        if crash.any():
            keep = rng.uniform(*p.crash_keep, crash.sum())
            S_be[crash] *= keep
            S_oc[crash] *= keep
        cap_be += p.cap_growth * dt
        cap_oc += p.cap_growth * dt * 0.8
        duty = np.where(health >= p.health_duty_knee, 1.0, 0.7) * alive
        our_be = (duty * q_be).sum(1) * q_scale
        our_oc = (duty * q_oc).sum(1)
        pr_be = M.SECTOR_BASE["beamed_energy"] / (1 + M.ELASTICITY * (S_be + our_be) / cap_be)
        pr_oc = M.SECTOR_BASE["orbital_compute"] / (1 + M.ELASTICITY * (S_oc + our_oc) / cap_oc)
        unit_rev = (duty * q_be) * (q_scale * pr_be)[:, None] + (duty * q_oc) * pr_oc[:, None]
        step_rev = unit_rev.sum(1) * dt
        cash += step_rev
        revenue += step_rev
        sat_rev += unit_rev * dt
        newly = (payback < 0) & bought & (sat_rev >= unit_cost[None, :])
        payback[newly] = (t - deploy_at[newly]).astype(float)

        # ---- debris and wear
        D = D * math.exp(-orbit.debris_drag * dt) + orbit.debris_inflow_t * dt
        rs = rng.random(R) < (1 - math.exp(-orbit.rival_shatter_rate * p.rival_shatter_mult * dt))
        if rs.any():
            D[rs] += rng.uniform(*p.shatter_t, rs.sum())
        rate = M.decay_rate(D, p, plan.orbit) * wear_mult
        health = np.where(alive, health - rate[:, None] * dt, health)
        # repair by a live tender in the same orbit (tenders repair themselves and the fleet)
        if n_t:
            tender_ok = (alive & is_tender[None, :]).any(1)
            need_rep = alive & (health < p.repair_threshold) & tender_ok[:, None]
            if need_rep.any():
                pts = np.where(need_rep, (1.0 - health) * 100, 0.0)
                want = pts.sum(1)
                frac = np.where(want > 0, np.minimum(1.0, spares / np.maximum(want, 1e-9)), 0.0)
                used = want * frac
                spares -= used
                c = used * p.repair_usd_per_pct
                cash -= c
                repair_cost += c
                health = np.where(need_rep, health + (1.0 - health) * frac[:, None], health)
        # sudden losses: coolant fault -> runaway, collision; both leave a wreck (+debris)
        pk = p.p_kill_leak_auto if p.autonomy else p.p_kill_leak_noauto
        haz = p.leak_rate * pk + p.collision_k * np.minimum(100.0, risk_a * D)[:, None]
        kill = alive & (rng.random((R, N)) < (1 - np.exp(-haz * dt)))
        if kill.any():
            alive[kill] = False
            scr = kill & (rng.random((R, N)) < p.wreck_scrapped_p)
            retired[scr] = True
            wreck[kill & ~scr] = True
            D += (kill & ~scr).sum(1) * rng.uniform(*p.shatter_t, R)
        # planned retirement: scrap before health 5 % (no debris)
        ret = alive & (health <= p.retire_health)
        alive[ret] = False
        retired[ret] = True
        health[ret] = 0.0
        # wrecks by decay if retirement is disabled
        dead = alive & (health <= 0.05)
        if dead.any():
            alive[dead] = False
            wreck[dead] = True
            D += dead.sum(1) * rng.uniform(*p.shatter_t, R)
        # ---- money
        if plan.credit_max > 0:
            interest = debt * p.credit_interest * dt
            cash -= interest
            credit_fees += interest
        nev_t = cash - debt + (M.ACTIVE_NEV_MULT * kit[None, :] * health * alive).sum(1)
        min_nev = np.minimum(min_nev, nev_t)
        capital_at_risk = np.maximum(capital_at_risk, spent - revenue)
        rev_trace[s] = step_rev.mean() / dt
        price_trace[s] = pr_be.mean()
        alive_trace[s] = (alive & ~is_tender[None, :]).sum(1).mean()

    # repay debt from cash at the end is NEV-neutral; NEV subtracts debt
    nev = cash - debt + (M.ACTIVE_NEV_MULT * kit[None, :] * health * alive).sum(1) + (M.WRECK_NEV_MULT * kit[None, :] * wreck).sum(1)
    base = cash_start
    profit = nev - base
    sats_bought = (bought & ~is_tender[None, :]).sum(1)
    pb = payback[:, n_t:] if n_s else np.zeros((R, 0))
    pb_valid = pb[pb >= 0]
    return {
        "plan": asdict(plan), "label": plan.label(), "runs": R, "seed": seed,
        "delivery": asdict(dl), "unit_cost_sat": float(sat.kit_usd + flight), "flight_usd": flight,
        "nev_mean": float(nev.mean()), "nev_p05": float(np.percentile(nev, 5)), "nev_p50": float(np.median(nev)),
        "nev_p95": float(np.percentile(nev, 95)),
        "baseline_nev": base, "profit_mean": float(profit.mean()), "profit_p05": float(np.percentile(profit, 5)),
        "profit_p95": float(np.percentile(profit, 95)),
        "p_loss": float((profit < 0).mean()),
        "max_drawdown_mean": float((base - min_nev).mean()), "max_drawdown_p95": float(np.percentile(base - min_nev, 95)),
        "capital_at_risk_mean": float(capital_at_risk.mean()), "capital_at_risk_p95": float(np.percentile(capital_at_risk, 95)),
        "spent_mean": float(spent.mean()), "revenue_mean": float(revenue.mean()), "repair_mean": float(repair_cost.mean()),
        "credit_cost_mean": float(credit_fees.mean()),
        "sats_bought_mean": float(sats_bought.mean()), "sats_alive_end_mean": float((alive & ~is_tender[None, :]).sum(1).mean()),
        "wrecks_mean": float(wreck.sum(1).mean()), "retired_mean": float(retired.sum(1).mean()), "lost_in_delivery_mean": float(lost.sum(1).mean()),
        "payback_ticks_median": float(np.median(pb_valid)) if len(pb_valid) else None,
        "share_sats_paid_back": float((pb >= 0).sum() / max(1, (bought[:, n_t:]).sum())) if n_s else None,
        "debris_end_mean": float(D.mean()), "spares_left_mean": float(spares.mean()),
        "start_tick": T0, "start_cash": cash_start,
        "price_end_mean": float(price_trace[-1]), "rev_per_tick_peak": float(rev_trace.max()),
        "trace": {"rev_per_tick": rev_trace[:: max(1, steps // 40)].round(1).tolist(),
                  "price": price_trace[:: max(1, steps // 40)].round(1).tolist(),
                  "alive": alive_trace[:: max(1, steps // 40)].round(2).tolist()},
    }


if __name__ == "__main__":
    import json
    import time
    t = time.time()
    r = simulate(Plan(sat="beam1"), runs=1000, seed=1)
    r.pop("trace")
    print(json.dumps(r, indent=1, default=str))
    print(f"{time.time() - t:.1f} s for 1000 runs")
