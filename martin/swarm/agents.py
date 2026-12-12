"""SWARM-CORE agents: StateView (read-only view of a stream db), Strategist, Navigator, LLMAgent stub.

StateView rebuilds itself from packet 0 on every start, so a restart needs no saved view state.
Strategist and Navigator keep their state in a shared `board` dict that the executor checkpoints.
Every number used in a decision goes into the proposal evidence. No network, no LLM calls.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import deque

from client import actions as A
from swarm.contract import Proposal

HOME = "earth_spaceport_america"
ORBITAL = ("leo_return", "meo_ring", "geo_ring")
START_TICK_DEFAULT = 2820
MATCH_END_TICK = 10_080                       # snapshot event.default_match_ticks

# Defaults used only when the stream carries no per-node numbers (the real stream does not publish them).
# MEASURED in autopilot calibration (debris t, risk %); refined by KESSLER events seen in the stream.
DEFAULT_NODE = {"leo_return": (26.68, 100.0), "meo_ring": (0.74, 1.27), "geo_ring": (3.53, 5.5)}

# Prices at scale 1 (MEASURED receipts unless noted)
COST = {
    "starter": 185_153.0,                     # receipts "built 'lifter_3' ... for $185153"
    "m3": 355_600.0,                          # brief
    "kit": 103_230.0,                         # packed beam_sat_1t receipt
}
FUEL = {                                      # tonnes to buy, est $/t (lox includes AMM impact, ASSUMED margin)
    "starter": {"lox": 415.0, "lch4": 91.0, "lh2": 16.0},
    "m3": {"lox": 858.0, "lch4": 143.0, "lh2": 59.0},
}
REFUEL = {"starter": {"lox": 414.07, "lch4": 90.2, "lh2": 15.73},
          "m3": {"lox": 858.0, "lch4": 143.0, "lh2": 59.0}}
FUEL_PX = {"lox": 185.0, "lch4": 345.0, "lh2": 630.0}
EST_MARGIN = 1.05
PRICE_BASE, ELASTICITY, RIVAL_Q, CAP_Q = 480.0, 0.65, 9.74, 123.3    # autopilot/model.py
Q_TX_LEO = 0.896                              # MWh per transmitter per tick at leo_return (MEASURED)
NODE_FACTOR = {"leo_return": 1.0, "meo_ring": 1.85}                   # ASSUMED coupling x sunlit for MEO
TRANSFER_P = 0.85                             # brief
GOOD_TICK_ANCHOR, GOOD_TICK_PERIOD = 1763, 16  # design/README (twin): good MEO departure ticks
SCRAP_MID = {"metals": 1220.0, "structural_parts": 3346.0}
BLUEPRINTS_SANDBOX = {"starter": "bp_starter_lifter_mk1", "m3": "meo_lifter_m3", "kit": "beam_sat_1t"}
BLUEPRINTS_LIVE = {"starter": "bp_starter_lifter_mk1", "m3": "bp-38341", "kit": "bp-37516"}

_RE_COST = re.compile(r"for \$(\d+(?:\.\d+)?)")
_RE_SCRAP = re.compile(r"scrapped '.*?' \((\S+)\) at (\S+) -> \+([\d.]+)t metals, \+([\d.]+)t structural_parts")
_RE_POSTED = re.compile(r"posted sell order (\S+): ([\d.]+)t (\S+) @ \$([\d.]+)/t at (\S+)")
_RE_ANOM = re.compile(r"TELEMETRY ANOMALY \[(\w+)\] on .*?\((\S+?)\)")
_RE_KESSLER = re.compile(r"KESSLER ORBITAL COLLISION at (\S+?):.*?\+([\d.]+)t")
_RE_ARRIVED = re.compile(r"^(\S+) arrived at (\S+)")
_RE_AUTONOMY = re.compile(r"bound Edge Site Autonomy .* to (\S+)")
_RE_PROGRAM = re.compile(r"\((gnc-\d+|edge-\d+)\)")


def receipt_cost(summary: str) -> float:
    m = _RE_COST.search(summary or "")
    return float(m.group(1)) if m and not (summary or "").startswith("sold") else 0.0


class StateView:
    """Read-only view of a stream db. Call refresh() once per tick."""

    def __init__(self, db_path: str, budget: float = 0.0, scale: float = 1.0, target_node: str = "meo_ring",
                 governor=None):
        self.db_path = str(db_path)
        self.budget = float(budget)
        self.scale = float(scale)
        self.target_node = target_node
        self.governor = governor
        self.epoch, self.seq = None, 0
        self.epoch_changed = False
        self.tick = 0
        self.cash = None
        self.weather: dict = {}
        self.pulse_assemblies: list = []
        self.receipts: list = []          # (epoch, seq, tick, data)
        self.events: deque = deque(maxlen=500)
        self.new_receipts: list = []
        self.new_events: list = []
        self.rev_hist: deque = deque(maxlen=400)   # (tick, cumulative revenue)
        self.debris_hist: dict = {n: deque(maxlen=200) for n in ORBITAL}
        self.risk_now: dict = {}
        self.debris_extra: dict = {n: 0.0 for n in ORBITAL}
        self.stock: dict = {}             # (node, commodity) -> t
        self.orders: dict = {}            # order_id -> (node, commodity, qty, expires)
        self.autonomy: set = set()
        self.anomalies: dict = {}         # asm_id -> {kind: tick}
        self.arrived: dict = {}           # asm_id -> tick
        self.kinds: dict = {}             # asm_id -> 'rocket' | 'satellite' (registered by Navigator)
        self.spent_rockets: set = set()
        self.programs = {"gnc": "gnc-37417", "edge": "edge-37510"}
        self._has_nodes_table = None

    # ------------------------------------------------------------------ reading
    def _con(self):
        return sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5)

    def refresh(self) -> "StateView":
        self.new_receipts, self.new_events = [], []
        self.epoch_changed = False
        try:
            con = self._con()
        except sqlite3.Error:
            return self
        try:
            top = con.execute("SELECT MAX(stream_epoch) FROM packets").fetchone()[0]
            if top is None:
                return self
            if self.epoch is None:
                self.epoch = top
            elif top != self.epoch:
                # rollback guard: the stream restarted. Read the new epoch from its start.
                self.epoch_changed = True
                self.epoch, self.seq = top, 0
            rows = con.execute("SELECT seq, tick, kind, data FROM packets WHERE stream_epoch=? AND seq>? ORDER BY seq",
                               (self.epoch, self.seq)).fetchall()
            for seq, tick, kind, data in rows:
                self.seq = seq
                try:
                    d = json.loads(data)
                except ValueError:
                    continue
                self._ingest(seq, tick, kind, d)
            self._read_nodes(con)
        finally:
            con.close()
        return self

    def _read_nodes(self, con):
        if self._has_nodes_table is None:
            self._has_nodes_table = bool(con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sandbox_nodes'").fetchone())
        if not self._has_nodes_table:
            for n in ORBITAL:
                d0, r0 = DEFAULT_NODE[n]
                d = d0 + self.debris_extra[n]
                self.risk_now[n] = min(100.0, r0 * d / d0)
                self._push_debris(n, d)
            return
        rows = con.execute("SELECT node_id, debris_t, risk_pct FROM sandbox_nodes WHERE tick="
                           "(SELECT MAX(tick) FROM sandbox_nodes)").fetchall()
        for n, d, r in rows:
            self.risk_now[n] = float(r)
            self._push_debris(n, float(d))

    def _push_debris(self, n, d):
        h = self.debris_hist.setdefault(n, deque(maxlen=200))
        if h and h[-1][0] == self.tick:
            h[-1] = (self.tick, d)
        else:
            h.append((self.tick, d))

    def _ingest(self, seq, tick, kind, d):
        if kind == "telemetry_pulse":
            self.tick = int(d.get("tick", tick or self.tick))
            self.cash = d.get("cash", self.cash)
            self.weather = dict(d.get("home_weather") or {})
            self.pulse_assemblies = list(d.get("assemblies") or [])
            rev = float(d.get("beamed_power_revenue_usd") or 0.0) + float(d.get("orbital_compute_revenue_usd") or 0.0)
            self.rev_hist.append((self.tick, rev))
            for o, (_n, _c, _q, exp) in list(self.orders.items()):
                if self.tick > exp:            # expired unfilled: the stock comes back
                    n, c, q, _ = self.orders.pop(o)
                    self.stock[(n, c)] = self.stock.get((n, c), 0.0) + q
        elif kind == "action_receipt":
            rec = {"seq": seq, "tick": tick, **d}
            self.receipts.append(rec)
            self.receipts = self.receipts[-500:]
            self.new_receipts.append(rec)
            s = d.get("summary", "")
            if d.get("ok"):
                m = _RE_SCRAP.search(s)
                if m:
                    _, node, mt, pt = m.groups()
                    self.stock[(node, "metals")] = self.stock.get((node, "metals"), 0.0) + float(mt)
                    self.stock[(node, "structural_parts")] = self.stock.get((node, "structural_parts"), 0.0) + float(pt)
                m = _RE_POSTED.search(s)
                if m:
                    oid, q, c, _px, node = m.groups()
                    self.stock[(node, c)] = max(0.0, self.stock.get((node, c), 0.0) - float(q))
                    self.orders[oid] = (node, c, float(q), (tick or self.tick) + 240)
                m = _RE_AUTONOMY.search(s)
                if m:
                    self.autonomy.add(m.group(1))
                if s.startswith("compiled & uploaded"):
                    m = _RE_PROGRAM.search(s)
                    if m:
                        self.programs["gnc" if m.group(1).startswith("gnc") else "edge"] = m.group(1)
        elif kind == "order_fill":
            self.orders.pop(d.get("order_id"), None)
        elif kind == "event":
            ev = {"seq": seq, "tick": tick, **d}
            self.events.append(ev)
            self.new_events.append(ev)
            msg = d.get("message", "")
            m = _RE_ANOM.search(msg)
            if m:
                self.anomalies.setdefault(m.group(2), {})[m.group(1)] = tick or self.tick
            if "thermal_runaway" == d.get("category"):
                m = re.search(r"\((\S+?)\)", msg)
                if m:
                    self.anomalies.setdefault(m.group(1), {})["thermal_runaway"] = tick or self.tick
            m = _RE_KESSLER.search(msg)
            if m and m.group(1) in self.debris_extra:
                self.debris_extra[m.group(1)] += float(m.group(2))
            m = _RE_ARRIVED.search(msg)
            if m:
                self.arrived[m.group(1)] = tick or self.tick

    # ------------------------------------------------------------------ API in INTERFACE.md
    @property
    def assemblies(self) -> list:
        out = []
        for a in self.pulse_assemblies:
            aid = a.get("assembly_id")
            kind = self.kinds.get(aid) or ("rocket" if (a.get("fuel_t") or 0) > 0 else "satellite")
            out.append({"id": aid, "assembly_id": aid, "label": a.get("label"), "node_id": a.get("node_id"),
                        "health": a.get("health"), "kind": kind, "in_transit": a.get("in_transit"),
                        "bus_temp_k": a.get("bus_temp_k"), "has_fault": a.get("has_fault"),
                        "fuel_t": a.get("fuel_t"), "warnings": self.warnings(aid)})
        return out

    def assembly(self, aid):
        return next((a for a in self.assemblies if a["id"] == aid), None)

    @property
    def rockets_in_orbit(self) -> list:
        """Our spent rockets sitting at an orbital node (payload delivered, or a rocket we do not track)."""
        out = []
        for a in self.assemblies:
            if a["kind"] != "rocket" or a["in_transit"] or a["node_id"] in (None, HOME):
                continue
            if a["id"] in self.kinds and a["id"] not in self.spent_rockets:
                continue                   # ours and still carrying its payload
            since = self.arrived.get(a["id"])
            out.append({**a, "ticks_since_arrival": None if since is None else self.tick - since, "scrapped": False})
        return out

    def node_risk(self, node) -> float | None:
        return self.risk_now.get(node)

    def node_debris(self, node) -> float | None:
        h = self.debris_hist.get(node)
        return h[-1][1] if h else None

    def debris_trend(self, node) -> float | None:
        """Tonnes added per 10 ticks (positive = rising), from the last 10 ticks of history."""
        h = self.debris_hist.get(node)
        if not h:
            return None
        now_t, now_d = h[-1]
        past = next((d for t, d in reversed(h) if now_t - t >= 10), h[0][1])
        return round(now_d - past, 4)

    def last_receipts(self, n=20) -> list:
        return self.receipts[-n:]

    def recent_events(self, n=20) -> list:
        return list(self.events)[-n:]

    @property
    def revenue_per_tick(self) -> float:
        return self.revenue_window(20)

    def revenue_window(self, w=20) -> float:
        if len(self.rev_hist) < 2:
            return 0.0
        t1, r1 = self.rev_hist[-1]
        t0, r0 = next(((t, r) for t, r in self.rev_hist if t1 - t <= w), self.rev_hist[0])
        return (r1 - r0) / (t1 - t0) if t1 > t0 else 0.0

    @property
    def spent(self) -> float:
        return float(self.governor.spent) if self.governor is not None else 0.0

    def inventory(self, node) -> dict:
        return {c: q for (n, c), q in self.stock.items() if n == node and q > 1e-9}

    def warnings(self, asm_id) -> list:
        a = next((x for x in self.pulse_assemblies if x.get("assembly_id") == asm_id), None)
        out = []
        for k, t in (self.anomalies.get(asm_id) or {}).items():
            if k == "thermal_runaway" or (a and a.get("has_fault")) or self.tick - (t or 0) <= 6:
                out.append(k)
        if a and a.get("has_fault") and not out:
            out.append("fault")
        return out

    def has_autonomy(self, asm_id) -> bool:
        return asm_id in self.autonomy

    def p2p_bid(self, commodity) -> float | None:
        """ASSUMED: a buyer pays about 60 percent of the pad mid (sandbox buyers bid 40 to 90 percent)."""
        mid = SCRAP_MID.get(commodity)
        return None if mid is None else round(mid * 0.6 * self.scale, 2)


# ============================================================================ economics helpers
def model_price(scale: float) -> float:
    return PRICE_BASE / (1 + ELASTICITY * RIVAL_Q / CAP_Q) * scale


def mission_cost(vehicle: str, scale: float) -> float:
    fuel = sum(t * FUEL_PX[c] for c, t in FUEL[vehicle].items())
    return (COST[vehicle] + COST["kit"] + fuel) * EST_MARGIN * scale


def spend_actions(vehicle: str, k: int, bp: dict) -> list:
    acts = [A.build_assembly(bp[vehicle], HOME, label=f"sat{k}_{vehicle}"),
            A.build_assembly(bp["kit"], HOME, label=f"beam_sat_{k}", packed=True)]
    for c, t in FUEL[vehicle].items():
        acts += A.split_spot_buys(HOME, c, t)
    return acts


# ============================================================================ Strategist
class Strategist:
    """Staged buying: one satellite at a time, then measure before buying the next."""
    name = "strategist"

    def __init__(self, board: dict, scale: float, budget: float, cash_floor: float, horizon_tick: int = MATCH_END_TICK,
                 hurdle: float = 1.5, min_wait: int = 40, max_wait: int = 80, max_sats: int = 10,
                 blueprints: dict | None = None, max_risk_pct: float = 20.0):
        self.board, self.scale, self.budget, self.cash_floor = board, scale, budget, cash_floor
        self.horizon_tick, self.hurdle = horizon_tick, hurdle
        self.min_wait, self.max_wait, self.max_sats = min_wait, max_wait, max_sats
        self.bp = blueprints or BLUEPRINTS_SANDBOX
        self.max_risk_pct = max_risk_pct
        board.setdefault("missions", [])
        board.setdefault("stopped", None)

    def _note(self, reason, ev, intent):
        return [Proposal(self.name, "note", reason, evidence=ev, intent=intent)]

    def options(self, view) -> list:
        out = []
        price = model_price(self.scale)
        for veh, node in (("starter", "leo_return"), ("m3", "meo_ring")):
            cost = mission_cost(veh, self.scale)
            p_ok = TRANSFER_P if veh == "m3" else 1.0
            rev = Q_TX_LEO * NODE_FACTOR[node] * price * p_ok
            risk, trend = view.node_risk(node), view.debris_trend(node)
            ok = risk is not None and risk <= self.max_risk_pct and (trend is None or trend <= 0)
            out.append({"vehicle": veh, "node": node, "cost": round(cost, 2), "rev_per_tick": round(rev, 3),
                        "risk_pct": None if risk is None else round(risk, 2), "trend": trend, "orbit_ok": ok})
        return out

    def wake(self, view) -> list:
        b = self.board
        if b["stopped"]:
            return self._note(f"Buying is stopped: {b['stopped']}", {}, "stopped")
        ms = b["missions"]
        if any(m["status"] == "active" for m in ms):
            return []
        if len(ms) >= self.max_sats:
            b["stopped"] = f"reached the cap of {self.max_sats} satellites"
            return self._note(b["stopped"], {}, "stopped")
        fails = 0
        for m in reversed(ms):
            if m["status"] == "failed":
                fails += 1
            else:
                break
        if fails >= 2:
            b["stopped"] = "two missions in a row failed, so the swarm stops buying until a person looks"
            return self._note(b["stopped"], {"consecutive_fails": fails}, "stopped")

        now = view.tick
        opts = self.options(view)
        good = [o for o in opts if o["orbit_ok"]]
        if not good:
            return self._note("No orbit is safe enough to buy for: " + "; ".join(
                f"{o['node']} risk {o['risk_pct']} percent, trend {o['trend']} t per 10 ticks" for o in opts),
                {"options": opts}, "wait_orbit")
        lead = 40
        usable = max(0, self.horizon_tick - now - lead)
        # pick the orbit with the best projected return per dollar
        for o in good:
            o["roi"] = round(o["rev_per_tick"] * usable / o["cost"], 3)
        pick = max(good, key=lambda o: o["roi"])
        ev = {"options": opts, "pick": pick["vehicle"], "usable_ticks": usable, "hurdle": self.hurdle,
              "budget_left": round(self.budget - view.spent, 2), "cash": view.cash}
        done = [m for m in ms if m["status"] == "done"]
        basis = "model"
        roi = pick["roi"]
        if done:
            last = done[-1]
            waited = now - last["activated_tick"]
            ev.update(waited_ticks=waited, min_wait=self.min_wait)
            if waited < self.min_wait:
                return []
            marginal = view.revenue_window(min(waited, self.max_wait) // 2 or 1) - last.get("rev_before", 0.0)
            sat = view.assembly(last.get("sat_id"))
            health = sat["health"] if sat else 0.0
            wear = max(1e-6, (1.0 - health) / max(1, waited)) if sat else None
            life = (health - 0.12) / wear if sat and wear else 0.0
            usable_m = max(0.0, min(usable, life))
            cost = mission_cost(last["vehicle"], self.scale)
            roi = marginal * usable_m / cost
            basis = "measured"
            ev.update(marginal_rev_per_tick=round(marginal, 3), last_sat_health=health,
                      wear_per_tick=None if wear is None else round(wear, 7), usable_ticks_measured=round(usable_m),
                      measured_roi=round(roi, 3))
            if sat is None:
                ev["note"] = "last satellite is gone, so its measured return is zero"
            pick = next((o for o in good if o["vehicle"] == last["vehicle"]), pick)
        if roi < self.hurdle:
            b["stopped"] = (f"{basis} return {roi:.2f}x on ${pick['cost']:,.0f} is below the {self.hurdle}x hurdle")
            return self._note(f"Stop buying: {b['stopped']}.", ev, "stopped")
        cost = pick["cost"]
        if view.spent + cost > self.budget:
            b["stopped"] = (f"the next satellite costs about ${cost:,.0f} and only "
                            f"${self.budget - view.spent:,.0f} of the ${self.budget:,.0f} budget is left")
            return self._note(f"Stop buying: {b['stopped']}.", ev, "stopped")
        if view.cash is not None and view.cash - cost < self.cash_floor:
            return self._note(f"Waiting: cash ${view.cash:,.0f} minus ${cost:,.0f} would fall under the "
                              f"${self.cash_floor:,.0f} floor.", ev, "wait_cash")
        k = len(ms) + 1
        other = [o for o in opts if o is not pick]
        why_other = "; ".join(f"{o['node']} ({o['vehicle']}) risk {o['risk_pct']} percent, projected {o['rev_per_tick']}"
                              f" per tick for ${o['cost']:,.0f}" + ("" if o["orbit_ok"] else ", unsafe") for o in other)
        reason = (f"Buy satellite {k} for {pick['node']} on the {pick['vehicle']} rocket: about ${cost:,.0f}, "
                  f"{basis} return {roi:.2f}x over {usable} ticks beats the {self.hurdle}x hurdle; "
                  f"risk there {pick['risk_pct']} percent. Other option: {why_other}.")
        ev.update(k=k, vehicle=pick["vehicle"], dest=pick["node"], basis=basis, roi=round(roi, 3))
        return [Proposal(self.name, "actions", reason, actions=spend_actions(pick["vehicle"], k, self.bp),
                         est_cost_usd=round(cost, 2), evidence=ev, intent=f"build_sat{k}")]

    def on_result(self, prop: dict, ok: bool, receipts: list, view) -> None:
        ev = prop.get("evidence") or {}
        k = ev.get("k")
        if k is None:
            return
        rocket = receipts[0].get("created_id") if receipts and receipts[0].get("ok") else None
        kit = receipts[1].get("created_id") if len(receipts) > 1 and receipts[1].get("ok") else None
        m = {"k": k, "vehicle": ev["vehicle"], "dest": ev["dest"], "rocket_id": rocket, "kit_id": kit,
             "stage": "prep", "status": "active" if ok else "failed", "built_tick": view.tick,
             "cost": sum(receipt_cost(r.get("summary", "")) for r in receipts if r.get("ok"))}
        self.board["missions"].append(m)
        if not ok:
            self.board["stopped"] = f"the purchase batch for satellite {k} had a failed receipt"


# ============================================================================ Navigator
class Navigator:
    """Turns an active mission into ordered batches, one batch per tick, each waiting for its receipts."""
    name = "navigator"

    def __init__(self, board: dict, azimuth: float = 47.72, tof_hours: float = 4.2, max_risk_pct: float = 20.0):
        self.board, self.azimuth, self.tof_hours, self.max_risk_pct = board, azimuth, tof_hours, max_risk_pct
        board.setdefault("missions", [])

    @staticmethod
    def good_tick(t: int) -> bool:
        return (t - GOOD_TICK_ANCHOR) % GOOD_TICK_PERIOD == 0

    def register(self, view):
        for m in self.board["missions"]:
            if m.get("rocket_id"):
                view.kinds[m["rocket_id"]] = "rocket"
                if m["stage"] in ("activate", "done") or m.get("spent"):
                    view.spent_rockets.add(m["rocket_id"])
            if m.get("sat_id"):
                view.kinds[m["sat_id"]] = "satellite"

    def wake(self, view) -> list:
        self.register(view)
        m = next((x for x in self.board["missions"] if x["status"] == "active"), None)
        if m is None:
            return []
        k, rid, kid = m["k"], m["rocket_id"], m["kit_id"]
        ev = {"k": k, "stage": m["stage"], "rocket": rid, "kit": kid, "tick": view.tick}
        P = lambda reason, acts, intent: [Proposal(self.name, "actions", reason, actions=acts, evidence=ev,
                                                   intent=intent)]
        st = m["stage"]
        rocket = view.assembly(rid) if rid else None
        if st == "prep":
            f = REFUEL[m["vehicle"]]
            return P(f"Bind ascent software {view.programs['gnc']} and load {sum(f.values()):.0f} t of propellant "
                     f"into {rid} for satellite {k}.",
                     [A.bind_flight_software(rid, "ascent", view.programs["gnc"]),
                      A.refuel_assembly(rid, lox_tonnes=f["lox"], lch4_tonnes=f["lch4"], lh2_tonnes=f["lh2"])],
                     f"prep_sat{k}")
        if st == "launch":
            w = view.weather or {}
            ev.update(clearance=w.get("clearance"), shear=w.get("wind_shear_ms"))
            # The Navigator proposes on every tick of this stage; Risk vetoes bad weather and the Governor
            # blocks the batch, so every blocked launch leaves a veto row in the log.
            return P(f"Launch {rid} with kit {kid} to leo_return at azimuth {self.azimuth}: weather "
                     f"{w.get('clearance')}, shear {w.get('wind_shear_ms')} m/s.",
                     [A.launch_transit(rid, "leo_return", launch_azimuth_deg=self.azimuth, kits=[kid],
                                       weather_override=False)], f"launch_sat{k}")
        if st in ("ascending", "transferring"):
            target = "leo_return" if st == "ascending" else m["dest"]
            if rocket is None and view.tick - m.get("stage_tick", view.tick) > 1:
                m["status"], m["lost_tick"] = "failed", view.tick
                return [Proposal(self.name, "note", f"Rocket {rid} for satellite {k} is gone during the "
                                 f"{st} step; mission {k} counted as lost.", evidence=ev, intent=f"lost_sat{k}")]
            if rocket and not rocket["in_transit"] and rocket["node_id"] == target:
                if st == "ascending" and m["dest"] != "leo_return":
                    m["stage"], m["stage_tick"] = "transfer", view.tick
                else:
                    m["stage"], m["stage_tick"] = "deploy", view.tick
                return self.wake(view)
            return []
        if st == "transfer":
            nxt = view.tick + 1           # actions apply at the next tick boundary
            risk = view.node_risk(m["dest"])
            ev.update(apply_tick=nxt, dest_risk=risk)
            if not self.good_tick(nxt):
                return []
            if risk is None or risk > self.max_risk_pct:
                return [Proposal(self.name, "note", f"Holding {rid} in leo_return: {m['dest']} risk {risk} percent.",
                                 evidence=ev, intent=f"hold_xfer_sat{k}")]
            return P(f"Send {rid} from leo_return to {m['dest']} on good departure tick {nxt} "
                     f"(every {GOOD_TICK_PERIOD} ticks from {GOOD_TICK_ANCHOR}); {m['dest']} risk {risk:.2f} percent.",
                     [A.launch_transit(rid, m["dest"], tof_hours=self.tof_hours)], f"xfer_sat{k}")
        if st == "deploy":
            return P(f"Deploy kit {kid} from {rid} at {m['dest']} as beam_sat_{k}.",
                     [A.build("deploy_kit", kit_id=kid, label=f"beam_sat_{k}")], f"deploy_sat{k}")
        if st == "activate":
            sid = m["sat_id"]
            return P(f"Bind site autonomy {view.programs['edge']} and switch on {sid} at full duty, so it earns "
                     f"and protects itself from coolant faults.",
                     [A.build("bind_site_autonomy", assembly_id=sid, program_id=view.programs["edge"]),
                      A.set_policy(sid, enabled=True, duty_cycle=1.0)], f"activate_sat{k}")
        return []

    def on_result(self, prop: dict, ok: bool, receipts: list, view) -> None:
        intent = prop.get("intent", "")
        k = (prop.get("evidence") or {}).get("k")
        m = next((x for x in self.board["missions"] if x["k"] == k), None)
        if m is None:
            return
        if not ok:
            m["status"], m["fail_reason"] = "failed", "; ".join(r.get("summary", "") for r in receipts if not r.get("ok"))
            return
        if intent.startswith("prep_"):
            m["stage"] = "launch"
        elif intent.startswith("launch_"):
            m["stage"], m["stage_tick"] = "ascending", view.tick
        elif intent.startswith("xfer_"):
            m["stage"], m["stage_tick"] = "transferring", view.tick
        elif intent.startswith("deploy_"):
            m["sat_id"] = receipts[0].get("created_id") if receipts else None
            m["stage"], m["spent"], m["spent_tick"] = "activate", True, view.tick
            view.spent_rockets.add(m["rocket_id"])
        elif intent.startswith("activate_"):
            m["stage"], m["status"], m["activated_tick"] = "done", "done", view.tick
            # revenue before this satellite contributed, for the marginal measurement
            m["rev_before"] = view.revenue_window(20)


# ============================================================================ LLM stub
class LLMAgent:
    """How a Claude-backed agent would plug in. NOT instantiated anywhere and makes no calls.

    A real version would: build a prompt from view (tick, cash, assemblies, risk, recent receipts), ask the model
    for a JSON list of {reason, actions, est_cost_usd, intent}, validate every action with client.actions.validate,
    drop anything that fails, and return Proposals. The Governor and Risk vetoes still gate everything it proposes,
    so a model can only suggest; it can never spend on its own.
    """
    name = "llm"

    def __init__(self, *a, **kw):
        raise RuntimeError("LLMAgent is a documented stub; the swarm makes no LLM calls")

    def wake(self, view) -> list:  # pragma: no cover
        return []
