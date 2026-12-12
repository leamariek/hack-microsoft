"""End-of-life decision engine for our rockets. Pure functions, no I/O, no network.

    from reuse.policy import RocketState, decide
    d = decide(RocketState(event="in_orbit", assembly_id="asm-1", node_id="leo_return", ...))
    d.action, d.actions (validated bodies, NOT sent), d.ev_table, d.reason

Two events:
  * event="in_orbit": the rocket has delivered its payload and sits idle at a node.
    Options: scrap_now, transfer_then_scrap, keep_alive (gated, default off), leave_it (never chosen).
  * event="pre_launch": the rocket is about to be built/flown.
    Options: recover_booster (ascent_v2 + booster_landing_v1) vs expend_booster (ascent_v1).

Every number has its source in the comments. Numbers we do not know are labelled UNKNOWN and carry
a stated guess; the README lists the cheapest test for each.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from typing import Any

from client import actions as A

# ----------------------------------------------------------------------------- constants (sources)
TICK_S = 2.5
MATCH_TICKS = 10_080                       # snapshot event.default_match_ticks

# Starter Lifter Mk-I (bp_starter_lifter_mk1), receipts in data/stream.db
STARTER = dict(
    blueprint_id="bp_starter_lifter_mk1",
    build_usd=185_153.0,                   # receipts "built 'lifter_N' ... for $185153"
    dry_total_t=47.443, s1_dry_t=31.627, s2_dry_t=9.989, bus_t=4.212, fairing_t=1.615,
    engines=(9, 2), thrust_kn=(9 * 890.0, 2 * 580.0),
    # refuel receipts: LOX 414.1, LH2 15.7, LCH4 90.2 t, priced at design/study.PRICE (ask at our pad)
    fill_usd=414.1 * 160.0 + 90.2 * 341.0 + 15.7 * 622.0,
    payload_cap_t=13.5,                    # flown up to 13.2 t; twin passes 13.5 t
    # scrap receipts lifter_3/4/5: 20.7/21.0/20.9 t metals, 13.8/14.0/14.0 t parts (mean below)
    scrap_metals_t=20.867, scrap_parts_t=13.933,
    s1_reusable=True,
)
# M3 (design/README.md): S1 methalox 650 t 18x1000 kN dry 47.33 (reusable=False as designed),
# S2 hydrolox 320 t 6x1000 kN dry 30.12, S3 hydrolox 90 t 3x500 kN dry 8.95, bus 4.21.
M3 = dict(
    blueprint_id="meo_lifter_m3",
    build_usd=360_000.0,                   # UNKNOWN: design/README guess; receipt shows the real price
    dry_total_t=47.33 + 30.12 + 8.95 + 4.21 + 1.615,
    s1_dry_t=47.33, engines=(18, 6, 3), thrust_kn=(18_000.0, 6_000.0, 1_500.0),
    fill_usd=223_000.0,                    # design/README at tick-1598 prices
    payload_cap_t=10.1,
    # ASSUMPTION: scrap yield scales with blueprint dry mass like the Starter receipts (0.731 t/t)
    scrap_metals_t=20.867 / 47.443 * (47.33 + 30.12 + 8.95 + 4.21 + 1.615),
    scrap_parts_t=13.933 / 47.443 * (47.33 + 30.12 + 8.95 + 4.21 + 1.615),
    s1_reusable=False,                     # design/study.stagespecs(): reusable False
)
VEHICLES = {"starter": STARTER, "m3": M3}

# Prices at our pad (autopilot/data/live_catalog.json tick 1825, spot_prices_by_hub.earth_spaceport_america, mid)
SPOT_MID = {"metals": 1220.625, "structural_parts": 3346.68, "lox": 139.43, "lh2": 580.16, "lch4": 313.68}
BID_ASK = 1.07                             # physics.md 6: buys at 1.07x mid
SCRAP_HAIRCUT = 0.50                       # physics.md 6 / actions.md spot_trade: non-exports 0.50x
RIDESHARE_PER_T = 9_500.0                  # catalog economy.company.commercial_rideshare_per_t (availability UNVERIFIED)
# Doc example depot tariff (actions.md UtilityTariff example). No live depot tariff exists at our nodes.
DEPOT_EXAMPLE_PER_T = {"lox": 1_400.0, "lh2": 4_800.0, "lch4": 2_200.0}

RECOVERY_DISCOUNT = 0.62                   # actions.md build_assembly: -62% on Stage 1's share
PRIOR_P_LAND = (6.0, 4.0)                  # Beta prior, mean 0.6 (twin 300/300 discounted: unflown)
OTHER_TEAMS_RECOVERIES = 28                # Bluehats 16 (17 at tick 1825) + deepkang 12 (leaderboard)
OTHER_TEAMS_WEIGHT = 0.2                   # each foreign success counts as 0.2 of our own (other vehicles)
OTHER_TEAMS_ATTEMPT_RATIO = 1.25           # UNKNOWN: attempts are not published; 1.0 .. 2.0 bracketed

# Runaway (time from arrival to thermal runaway > 395 K) for spent stages left alone at leo_return.
# data/stream.db events + pulses: lifter 1 arrived 944, runaway 1100 (156 ticks); lifter_2 1088 -> 1149 (61);
# censored (scrapped first): lifter_3 22, lifter_4 5, lifter_5 2 ticks.
RUNAWAY_OBS = [(156, True), (61, True), (22, False), (5, False), (2, False)]
WEIBULL_K = (1.0, 2.0, 3.0)                # shape grid, equal prior weight
PRIOR_SCALE_TICKS = 100.0                  # Gamma(1, 100^k) prior on the Weibull rate (one pseudo-event at 100 ticks)
SHATTER_TICKS_AT_FULL_RISK = 18.0          # wrecks shattered 21 and 15 ticks after runaway at 59..100% risk
P_DAMAGE_PER_CONJ = 1.0 / 14.0             # Beta(1,13): 12 conjunction dodges, 0 damage (events)
DEBRIS_PER_WRECK_T = 13.35                 # +13.4 t and +13.3 t when lifter 1 and lifter_2 shattered
DEFAULT_RISK_PER_T = 1.8                   # % per t debris at a clean node (meo 1.3%/0.7t, geo 5.5%/3.5t)

# Ascent regression risk of an unflown ascent_v2 (identical to v1 except staging at 35 t): GUESS
P_ASCENT_REGRESSION = {"untested": 0.02, "stand_passed": 0.005}

# Twin table (reuse/booster_plan.py recomputes and tests/test_reuse.py checks it):
# payload t -> (S2 left v1, S2 left v2 with 35 t S1 reserve), sim/physics.py, shear 6 m/s, az 47.72
TWIN_S2_LEFT = {0.0: (15.76, 13.72), 7.8: (10.53, 7.34), 9.2: (9.13, 5.94), 13.2: (6.20, 2.63)}
V2_PAYLOAD_CAP_T = 15.5                    # twin: v2 keeps >= 0.5 t in S2 up to this payload (see booster_plan)
HYDROLOX_LOX_FRAC = 0.857                  # design/study.LOX_FRAC


# ----------------------------------------------------------------------------- state
@dataclass
class Craft:
    """Another craft at the same node."""
    assembly_id: str
    label: str = ""
    own: bool = True
    trusted_peer: bool = False
    company_id: str | None = None
    value_usd: float = 0.0                       # what we lose if it is destroyed (0 for other teams)
    room_t: dict = field(default_factory=dict)   # {"lox": t, "lh2": t, "lch4": t} it can take and use


@dataclass
class RocketState:
    event: str = "in_orbit"                      # in_orbit | pre_launch
    assembly_id: str | None = None
    label: str | None = None
    vehicle: str = "starter"                     # starter | m3
    node_id: str | None = None
    node_debris_t: float | None = None
    node_risk_pct: float | None = None
    node_risk_trend_pct_per_100_ticks: float | None = None
    health: float | None = None
    bus_temp_k: float | None = None
    warnings: list = field(default_factory=list)     # e.g. ["cryo_ullage", "coolant_loop", "thermal_bus"]
    propellant_t: dict = field(default_factory=dict)  # {"lox": t, "lh2": t, "lch4": t}
    s1_reusable: bool | None = None
    s1_recovered: bool | None = None
    s1_reserve_t: float | None = None
    co_located: list = field(default_factory=list)   # [Craft]
    planned_assets_usd_at_node: float = 0.0          # our future assets at this node (e.g. MEO sat)
    node_materials_t: dict = field(default_factory=dict)
    ticks_since_arrival: int | None = None
    current_tick: int | None = None
    data_tick: int | None = None                     # tick the state was read at (staleness)
    cash: float | None = None
    ticks_left: int | None = None
    next_build_planned: bool = False                 # another build of the same vehicle is coming
    payload_t: float = 0.0                           # pre_launch
    payload_value_usd: float = 103_000.0             # pre_launch: kit cost (design/README beam sat kit)
    stand_passed: bool = False                       # pre_launch: ascent_v2+landing passed the flight stand
    programs_uploaded: dict = field(default_factory=dict)  # {"ascent_v2": "gnc-...", ...}
    p2p_bids: dict = field(default_factory=dict)     # {commodity: best bid $/t at THIS node}
    p2p_asks: dict = field(default_factory=dict)     # {commodity: best competitor ask $/t anywhere}
    scrap_value_mode: str = "realizable"             # realizable | replacement
    capability_keep_alive: bool = False              # OFF until a step_site program is proven on a launcher
    keep_horizon_ticks: int = 100
    p_keep_program_works: float = 0.5                # UNKNOWN
    keep_power_usd_per_tick: float = 0.0


@dataclass
class Decision:
    action: str
    actions: list
    ev_table: list
    reason: str
    urgency: str
    notes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ----------------------------------------------------------------------------- statistics helpers
def _lgamma(x):
    return math.lgamma(x)


def beta_mean_ci(a: float, b: float, lo=0.05, hi=0.95, n=4000) -> tuple[float, float, float]:
    """Mean and equal-tail interval of Beta(a, b) by midpoint integration (deterministic)."""
    lnB = _lgamma(a) + _lgamma(b) - _lgamma(a + b)
    xs = [(i + 0.5) / n for i in range(n)]
    pdf = [math.exp((a - 1) * math.log(x) + (b - 1) * math.log(1 - x) - lnB) / n for x in xs]
    c, ql, qh = 0.0, None, None
    for x, p in zip(xs, pdf):
        c += p
        if ql is None and c >= lo:
            ql = x
        if qh is None and c >= hi:
            qh = x
    return a / (a + b), ql or 0.0, qh or 1.0


def p_land(attempt_ratio: float = OTHER_TEAMS_ATTEMPT_RATIO) -> dict:
    """Posterior landing probability. NOT our own data: other teams' recoveries, discounted."""
    s = OTHER_TEAMS_RECOVERIES * OTHER_TEAMS_WEIGHT
    f = OTHER_TEAMS_RECOVERIES * (attempt_ratio - 1.0) * OTHER_TEAMS_WEIGHT
    a, b = PRIOR_P_LAND[0] + s, PRIOR_P_LAND[1] + f
    m, lo, hi = beta_mean_ci(a, b)
    return {"mean": m, "p05": lo, "p95": hi, "alpha": a, "beta": b}


def runaway_prob(start: float, horizon: float, obs=RUNAWAY_OBS) -> dict:
    """P(thermal runaway in (start, start+horizon] | no runaway by start), Weibull-Gamma model average.

    For each shape k: rate lambda on t^k with Gamma(1, PRIOR_SCALE^k) prior, conjugate update with
    events d and exposure sum t_i^k. Predictive survival S(t) = (b / (b + t^k))^a. Shape weights by
    marginal likelihood, then by survival to `start`.
    """
    start = max(0.0, float(start or 0.0))
    horizon = max(0.0, float(horizon))
    rows, logw = [], []
    for k in WEIBULL_K:
        a0, b0 = 1.0, PRIOR_SCALE_TICKS ** k
        d = sum(1 for _, e in obs if e)
        S = sum(t ** k for t, _ in obs)
        a, b = a0 + d, b0 + S
        ll = sum(math.log(k) + (k - 1) * math.log(t) for t, e in obs if e)
        ll += a0 * math.log(b0) - _lgamma(a0) + _lgamma(a) - a * math.log(b)
        ll += a * (math.log(b) - math.log(b + start ** k))          # survived to `start`
        surv = lambda t: (b / (b + t ** k)) ** a
        p = 1.0 - surv(start + horizon) / surv(start)
        rows.append((k, p))
        logw.append(ll)
    mx = max(logw)
    w = [math.exp(x - mx) for x in logw]
    tot = sum(w)
    w = [x / tot for x in w]
    p = sum(wi * pi for wi, (_, pi) in zip(w, rows))
    return {"p": p, "p_min": min(pi for _, pi in rows), "p_max": max(pi for _, pi in rows),
            "by_k": {k: round(pi, 5) for k, pi in rows}, "weights": {k: round(wi, 3) for (k, _), wi in zip(rows, w)}}


def thermal_multiplier(bus_temp_k: float | None, warnings) -> float:
    """Hazard multiplier from live symptoms. lifter 1 warned at 355.6 K 53 ticks before runaway;
    lifter_2 was at 385 K five ticks before runaway."""
    m = 1.0
    w = set(warnings or [])
    if "coolant_loop" in w:
        m *= 1.5
    if "thermal_bus" in w:
        m *= 3.0
    if bus_temp_k is not None:
        if bus_temp_k >= 380:
            m = max(m, 50.0)
        elif bus_temp_k >= 345:
            m = max(m, 5.0)
    return m


def p_shatter_given_wreck(risk_pct: float, ticks: float) -> float:
    h = max(risk_pct, 0.05) / 100.0 / SHATTER_TICKS_AT_FULL_RISK
    return 1.0 - math.exp(-h * max(ticks, 0.0))


def delta_risk_pct(risk_pct: float, debris_t: float | None, added_t: float = DEBRIS_PER_WRECK_T) -> float:
    slope = (risk_pct / debris_t) if (debris_t and debris_t > 0.5 and risk_pct < 100) else DEFAULT_RISK_PER_T
    return min(100.0, risk_pct + slope * added_t) - risk_pct


# ----------------------------------------------------------------------------- valuation
def lift_cost_per_t(veh=STARTER) -> dict:
    own = (veh["build_usd"] + veh["fill_usd"]) / 13.2       # our usual payload
    return {"own_launch": own, "rideshare": RIDESHARE_PER_T, "used": min(own, RIDESHARE_PER_T)}


def material_price(commodity: str, st: RocketState) -> tuple[float, str]:
    mid = SPOT_MID[commodity]
    bid = (st.p2p_bids or {}).get(commodity)
    if bid:
        return float(bid), f"p2p bid at {st.node_id}"
    if st.scrap_value_mode == "replacement":
        return mid * BID_ASK + lift_cost_per_t()["used"], "replacement: pad ask + lift"
    return mid * SCRAP_HAIRCUT, "spot mid x 0.50 haircut (no bid at this node)"


def scrap_value(st: RocketState, veh: dict) -> dict:
    pm, sm = material_price("metals", st)
    pp, sp = material_price("structural_parts", st)
    v = veh["scrap_metals_t"] * pm + veh["scrap_parts_t"] * pp
    return {"usd": v, "metals_t": veh["scrap_metals_t"], "parts_t": veh["scrap_parts_t"],
            "metals_per_t": pm, "parts_per_t": pp, "basis": sm}


def wreck_scrap_value(st: RocketState, veh: dict) -> float:
    pm, _ = material_price("metals", st)
    return 0.35 * veh["dry_total_t"] * pm      # actions.md: wrecks yield 0.35 x dry mass in metals


def prop_value_per_t(kind: str) -> float:
    """Conservative value of propellant at orbit to a consumer: doc example depot tariff."""
    return DEPOT_EXAMPLE_PER_T.get(kind, 0.0)


def stage1_share(veh: dict) -> dict:
    """Stage 1's share of build cost. UNKNOWN (server does not publish it). Bracket from three proxies."""
    dry = veh["s1_dry_t"] / veh["dry_total_t"]
    eng = veh["engines"][0] / sum(veh["engines"])
    thr = veh["thrust_kn"][0] / sum(veh["thrust_kn"])
    lo, hi = min(dry, eng, thr), max(dry, eng, thr)
    return {"central": (dry + eng + thr) / 3.0, "low": lo, "high": hi,
            "dry_mass": dry, "engine_count": eng, "thrust": thr}


def recovery_saving(veh: dict) -> dict:
    sh = stage1_share(veh)
    f = RECOVERY_DISCOUNT * veh["build_usd"]
    return {"central": f * sh["central"], "low": f * sh["low"], "high": f * sh["high"], "share": sh}


# ----------------------------------------------------------------------------- decide
def _num(x, default):
    try:
        return default if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)
    except (TypeError, ValueError):
        return default


def _row(option, ev, feasible, components, note, chosen=False):
    return {"option": option, "ev_usd": round(ev, 0), "feasible": feasible,
            "components": {k: (round(v, 4) if abs(v) < 100 else round(v, 0)) if isinstance(v, (int, float)) else v
                           for k, v in components.items()},
            "note": note, "chosen": chosen}


def decide(state: RocketState | dict) -> Decision:
    st = state if isinstance(state, RocketState) else RocketState(**{
        k: v for k, v in dict(state).items() if k in RocketState.__dataclass_fields__})
    if st.event == "pre_launch":
        return _decide_launch(st)
    return _decide_in_orbit(st)


def _decide_in_orbit(st: RocketState) -> Decision:
    veh = VEHICLES.get(st.vehicle, STARTER)
    notes = []
    aid = st.assembly_id or st.label
    risk = _num(st.node_risk_pct, 100.0)
    if st.node_risk_pct is None:
        notes.append("node risk unknown: assumed 100% (worst case)")
    debris = _num(st.node_debris_t, None)
    ticks_left = _num(st.ticks_left, MATCH_TICKS - _num(st.current_tick, 1987))
    age = _num(st.ticks_since_arrival, 0.0)
    if st.ticks_since_arrival is None:
        notes.append("arrival tick unknown: age assumed 0")
    if st.data_tick is not None and st.current_tick is not None and st.current_tick - st.data_tick > 2:
        notes.append(f"state is {st.current_tick - st.data_tick} ticks old")
    health = _num(st.health, 1.0)
    prop = {k: max(0.0, _num(v, 0.0)) for k, v in (st.propellant_t or {}).items()}

    mult = thermal_multiplier(st.bus_temp_k, st.warnings)
    is_wreck = health <= 0.05

    sv = scrap_value(st, veh)
    v_scrap = wreck_scrap_value(st, veh) if is_wreck else sv["usd"]
    own_assets = sum(_num(c.value_usd, 0.0) for c in _crafts(st.co_located) if c.own)
    assets = own_assets + _num(st.planned_assets_usd_at_node, 0.0)
    d_risk = delta_risk_pct(risk, debris)
    ext_if_shatter = assets * d_risk / 100.0 * P_DAMAGE_PER_CONJ

    def loss_if_left(h):
        """Expected loss from leaving it for h ticks: runaway -> wreck -> shatter -> debris."""
        pr = 1.0 if is_wreck else min(1.0, runaway_prob(age, h)["p"] * mult)
        ps = p_shatter_given_wreck(risk, max(ticks_left - 0.0, h))
        return pr, ps, pr * ps * ext_if_shatter

    rows = []
    # (c) scrap now
    lost_prop = sum(prop.values())
    rows.append(_row("scrap_now", v_scrap, True,
                     {"scrap_proceeds": v_scrap, "propellant_lost_t": lost_prop},
                     f"{sv['metals_t']:.1f} t metals + {sv['parts_t']:.1f} t parts"
                     + (" (wreck: 0.35 x dry metals only)" if is_wreck else "")))

    # transfer then scrap
    consumers = [c for c in _crafts(st.co_located) if (c.own or c.trusted_peer) and c.room_t]
    moved, moved_val, best = {}, 0.0, None
    for c in consumers:
        mv = {k: min(prop.get(k, 0.0), _num(c.room_t.get(k), 0.0)) for k in ("lox", "lh2", "lch4")}
        val = sum(mv[k] * prop_value_per_t(k) for k in mv)
        if val > moved_val:
            best, moved, moved_val = c, mv, val
    p1 = 0.0 if is_wreck else min(1.0, runaway_prob(age, 1)["p"] * mult)
    if best is not None and moved_val > 0 and not is_wreck:
        ev_t = moved_val + (1 - p1) * v_scrap
        rows.append(_row("transfer_then_scrap", ev_t, True,
                         {"propellant_value": moved_val, "scrap_proceeds": v_scrap,
                          "p_runaway_1_tick": p1}, f"to {best.label or best.assembly_id}: "
                         + ", ".join(f"{k} {v:.2f} t" for k, v in moved.items() if v > 0)))
    else:
        rows.append(_row("transfer_then_scrap", 0.0, False, {},
                         "no co-located own/trusted craft with tank room" if not is_wreck else "wreck"))

    # keep alive with a bound site program (gated)
    h = max(1, int(st.keep_horizon_ticks))
    pw = min(1.0, max(0.0, st.p_keep_program_works))
    pr_h, ps_h, ext_h = loss_if_left(h)
    pr_h_fail = pr_h
    depot_val = sum(prop.get(k, 0.0) * prop_value_per_t(k) for k in prop) * 0.9  # boil-off ~0.04 t/tick
    ev_keep = (pw * (depot_val + v_scrap)
               + (1 - pw) * ((1 - pr_h_fail) * v_scrap + pr_h_fail * (-ps_h * ext_if_shatter))
               - h * st.keep_power_usd_per_tick)
    keep_ok = st.capability_keep_alive and not is_wreck and risk < 50.0
    rows.append(_row("keep_alive", ev_keep, keep_ok,
                     {"p_program_works": pw, "depot_value": depot_val, "p_runaway_if_fails": pr_h_fail,
                      "horizon_ticks": h},
                     "gated: capability_keep_alive is off (heat balance of a spent stage UNKNOWN)"
                     if not st.capability_keep_alive else
                     ("node too dirty (>= 50% risk)" if risk >= 50 else "bound step_site program")))

    # (d) leave it: never chosen, always shown
    pr_l, ps_l, ext_l = loss_if_left(ticks_left)
    ev_leave = -(ext_l) + 0.0      # no scrap proceeds ever realised; wreck shatters at a dirty node
    rows.append(_row("leave_it", ev_leave, False,
                     {"p_runaway_by_match_end": pr_l, "p_shatter_given_wreck": ps_l,
                      "debris_added_t": DEBRIS_PER_WRECK_T * pr_l * ps_l,
                      "risk_jump_pct_points": d_risk, "assets_at_node": assets,
                      "scrap_forgone": v_scrap},
                     "never: it becomes a wreck and then debris"))
    # (e) deorbit / dispose
    rows.append(_row("deorbit_or_dispose", 0.0, False, {},
                     "no deorbit action exists in schema.json (48 kinds); launch_transit to a graveyard "
                     "node is untested for a spent launcher and costs its propellant"))

    feas = [r for r in rows if r["feasible"] and r["option"] != "leave_it"]
    best_row = max(feas, key=lambda r: (r["ev_usd"], r["option"] == "scrap_now"))
    best_row["chosen"] = True
    acts = _actions_for(best_row["option"], aid, best, moved)

    p10 = min(1.0, runaway_prob(age, 10)["p"] * mult) if not is_wreck else 1.0
    if is_wreck or risk >= 50 or mult >= 5 or p10 >= 0.02:
        urgency = "NOW: send this tick"
    elif p10 >= 0.005:
        urgency = "SOON: within 5 ticks"
    else:
        urgency = "TODAY: within 20 ticks"
    reason = {
        "scrap_now": f"Scrap now: ${best_row['ev_usd']:,.0f} in materials; leaving it forfeits that and "
                     f"adds ~{DEBRIS_PER_WRECK_T * pr_l * ps_l:.1f} t expected debris "
                     f"(${max(0.0, -ev_leave):,.0f} expected damage to our assets here).",
        "transfer_then_scrap": f"Move the propellant to {best.label if best else '?'} first "
                               f"(${moved_val:,.0f}), then scrap (${v_scrap:,.0f}).",
        "keep_alive": "Keep it as a depot: capability flag on and the node is clean.",
    }[best_row["option"]]
    return Decision(best_row["option"], acts, rows, reason, urgency, notes)


def _crafts(xs):
    out = []
    for c in xs or []:
        out.append(c if isinstance(c, Craft) else Craft(**{k: v for k, v in dict(c).items()
                                                            if k in Craft.__dataclass_fields__}))
    return out


def _actions_for(option, aid, consumer, moved):
    if not aid:
        return []
    if option == "scrap_now":
        return [A.build("scrap_assembly", assembly_id=aid)]
    if option == "transfer_then_scrap":
        kw = {f"{k}_tonnes": round(v, 3) for k, v in moved.items() if v > 0}
        return [A.build("transfer_propellant", from_assembly_id=aid, to_assembly_id=consumer.assembly_id,
                        to_company_id=None if consumer.own else consumer.company_id, **kw),
                A.build("scrap_assembly", assembly_id=aid)]
    if option == "keep_alive":
        return [A.build("bind_site_autonomy", **_bind_site_fields(aid))]
    return []


def _bind_site_fields(aid):
    # program not written yet: spent_stage_keeper_v1 is a placeholder name (upload_site_autonomy first)
    return {"assembly_id": aid, "program_id": "spent_stage_keeper_v1"}


# ----------------------------------------------------------------------------- launch-time choice
def _decide_launch(st: RocketState) -> Decision:
    veh = VEHICLES.get(st.vehicle, STARTER)
    notes = []
    aid = st.assembly_id or st.label
    pay = max(0.0, _num(st.payload_t, 0.0))
    pl = p_land()
    sav = recovery_saving(veh)
    reusable = veh["s1_reusable"] if st.s1_reusable is None else bool(st.s1_reusable)
    mission_value = veh["build_usd"] + veh["fill_usd"] + _num(st.payload_value_usd, 0.0)
    p_reg = P_ASCENT_REGRESSION["stand_passed" if st.stand_passed else "untested"]

    feasible, why = True, "ascent_v2 + booster_landing_v1"
    if st.vehicle == "m3":
        feasible, why = False, ("M3 is designed with reusable=false; with reusable=true the twin's "
                                "booster_landing_v1 RUDs (M3 stages 1,350 to 2,270 km downrange, ASDS max 680) "
                                "and any S1 reserve eats the S3 margin MEO needs")
    elif not reusable:
        feasible, why = False, "stage 1 not reusable"
    elif pay > V2_PAYLOAD_CAP_T:
        feasible, why = False, f"payload {pay} t above ascent_v2 cap {V2_PAYLOAD_CAP_T} t"
    margin = _interp_margin(pay) if st.vehicle == "starter" else (0.0, 0.0)
    margin_lost_t = max(0.0, margin[0] - margin[1])
    # leftover upper-stage propellant has value only if a consumer will take it (else it is scrapped)
    margin_usd = margin_lost_t * (HYDROLOX_LOX_FRAC * prop_value_per_t("lox")
                                  + (1 - HYDROLOX_LOX_FRAC) * prop_value_per_t("lh2")) \
        if any(_crafts(st.co_located)) else 0.0
    saving = sav["central"] if st.next_build_planned else 0.0
    ev_rec = pl["mean"] * saving - margin_usd - p_reg * mission_value
    rows = [
        _row("recover_booster", ev_rec, feasible,
             {"p_land": pl["mean"], "p_land_p05": pl["p05"], "p_land_p95": pl["p95"],
              "saving_if_landed": saving, "saving_low": sav["low"] if st.next_build_planned else 0.0,
              "saving_high": sav["high"] if st.next_build_planned else 0.0,
              "s2_margin_lost_t": margin_lost_t, "margin_usd": margin_usd,
              "p_ascent_regression": p_reg, "regression_cost": p_reg * mission_value},
             why + ("" if st.next_build_planned else "; no next build planned, so a core saves nothing")),
        _row("expend_booster", 0.0, True, {"s2_left_t": margin[0]}, "ascent_v1, proven 6 of 6"),
    ]
    feas = [r for r in rows if r["feasible"]]
    best_row = max(feas, key=lambda r: (r["ev_usd"], r["option"] == "expend_booster"))
    best_row["chosen"] = True
    acts = []
    if aid:
        if best_row["option"] == "recover_booster":
            acts = [A.bind_flight_software(aid, "ascent", st.programs_uploaded.get("ascent_v2", "ascent_v2")),
                    A.bind_flight_software(aid, "booster_landing",
                                           st.programs_uploaded.get("booster_landing_v1", "booster_landing_v1"))]
        else:
            acts = [A.bind_flight_software(aid, "ascent", st.programs_uploaded.get("ascent_v1", "gnc-37417"))]
    if best_row["option"] == "recover_booster" and not st.programs_uploaded.get("ascent_v2"):
        notes.append("upload ascent_v2 and booster_landing_v1 first: python3 tools/payload.py "
                     "flight_sw/ascent_v2.py upload; ... booster_landing_v1.py upload --phase booster_landing")
    if best_row["option"] == "recover_booster":
        reason = (f"Recover: {pl['mean']:.2f} x ${saving:,.0f} saved on the next build beats the "
                  f"{margin_lost_t:.1f} t of upper-stage margin and the ascent risk (${p_reg * mission_value:,.0f}).")
    else:
        reason = "Expend (ascent_v1): " + (why if not feasible else
                                            "the expected saving does not cover margin and ascent risk.")
    return Decision(best_row["option"], acts, rows, reason, "at build/bind time", notes)


def _interp_margin(pay: float) -> tuple[float, float]:
    ks = sorted(TWIN_S2_LEFT)
    if pay <= ks[0]:
        return TWIN_S2_LEFT[ks[0]]
    for a, b in zip(ks, ks[1:]):
        if pay <= b:
            f = (pay - a) / (b - a)
            return tuple(TWIN_S2_LEFT[a][i] + f * (TWIN_S2_LEFT[b][i] - TWIN_S2_LEFT[a][i]) for i in (0, 1))
    a, b = ks[-2], ks[-1]
    f = (pay - a) / (b - a)
    return tuple(TWIN_S2_LEFT[a][i] + f * (TWIN_S2_LEFT[b][i] - TWIN_S2_LEFT[a][i]) for i in (0, 1))
