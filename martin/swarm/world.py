"""Sandbox world: a deterministic, seeded miniature of the Space Race economy.

It writes packets into its OWN sqlite file with the same `packets` table layout and the same
packet kinds as data/stream.db (telemetry_pulse, action_receipt, event, flight_playback,
order_fill), and copies the real receipt summary texts, so any reader of the real stream works
on the sandbox unchanged. Two extra tables (sandbox_nodes, sandbox_market) carry per-node debris
and market prices that the real stream does not publish (the real swarm reads those from the
catalog / calibration instead).

Every rule is tagged MEASURED (with its source) or ASSUMED.

SCALE multiplies every dollar amount (costs and prices), never physics. scale = budget / 3,147,334
gives a miniature economy with the same ratios as our real company.
"""
from __future__ import annotations

import json
import math
import pickle
import random
import sqlite3
import time
from pathlib import Path

REAL_CASH = 3_147_334.0          # MEASURED: our cash after the fleet was gone (data/stream.db tick 1963)
HOME = "earth_spaceport_america"  # MEASURED: home pad in every receipt
START_TICK = 2820                 # MEASURED: last pulse in data/stream.db is tick 2819

# ---- costs at scale 1 -------------------------------------------------------------------
STARTER_BUILD = 185_153.0         # MEASURED: receipts "built 'lifter_3' ... for $185153"
M3_BUILD = 355_600.0              # BRIEF (Martin, 2026-12-12); the design receipt said $382,392 for the parametric design
KITS = {                          # MEASURED: packed payload kit receipts (price, tonnes)
    "beam_sat_1t": (103_230.0, 7.8, 1),
    "compute_sat_mk1": (172_050.0, 11.9, 0),
    "repair_tender_mk1": (101_370.0, 9.2, 0),
}
REFUSED_ON_EARTH = {              # MEASURED: receipt at tick 1055 (two-transmitter beam sat)
    "beam_sat_mk1": "0.00t thorium, 0.80t refined_rare, 0.00t pgms, 0.90t zero_g_semiconductors",
    "powersat_mk1": "0.00t thorium, 0.80t refined_rare, 0.00t pgms, 0.90t zero_g_semiconductors",
}
ROCKETS = {
    # blueprint: (build $, propellant cap {commodity: t}, ascent success p, fuel left in LEO t, scrap metals t, scrap parts t)
    "bp_starter_lifter_mk1": (STARTER_BUILD, {"lox": 415.0, "lch4": 91.0, "lh2": 16.0}, 1.0, 9.4, 20.7, 13.8),
    # MEASURED for the Starter: 6 of 6 to orbit, fills and scrap yields from receipts.
    "meo_lifter_m3": (M3_BUILD, {"lox": 858.0, "lch4": 143.0, "lh2": 59.0}, 0.98, 53.3, 40.6, 27.1),
    # M3 fill: design/README.md (858 t lox, 143 t methane, 59 t hydrogen, ~$223k). Ascent p 0.98 ASSUMED.
    # Scrap yields from reuse/README.md (scaled from receipts).
}
SPOT_BASE = {"lox": 140.0, "lch4": 336.0, "lh2": 621.0,      # MEASURED lch4/lh2 receipts; lox base fit below
             "structural_parts": 3590.0, "avionics": 30000.0, "metals": 1220.0}
LOX_IMPACT_PER_T = 5.85e-4        # ASSUMED fit: 415 t at $140 base clears at $157/t average (MEASURED $149..$157)
IMPACT_RECOVERY = 0.10            # ASSUMED: AMM impact decays 10 % per tick
SCRAP_MID = {"metals": 1220.0, "structural_parts": 3346.0}   # reuse/README.md pad mid (0.5 haircut gives $610 / $1,673)

# ---- orbits ------------------------------------------------------------------------------
NODES = {
    # node: (start debris t, drag per tick, rival inflow t/tick, rival shatter rate/tick, risk % per t, coupling x sunlit factor)
    "leo_return": (26.68, 0.009623, 0.30, 1 / 150, 4.0, 1.0),      # MEASURED debris/drag (autopilot calibrate), inflow ASSUMED
    "meo_ring": (0.74, 0.0010005, 0.0005, 1 / 20000, 1.71, 1.85),  # MEASURED debris/drag; factor ASSUMED coupling x sunlit
    "geo_ring": (3.53, 0.0005, 0.0005, 1 / 20000, 1.57, 2.38),
}
WEAR_FLOOR = 5.5e-5               # MEASURED (autopilot/model.py fit)
WEAR_C_PER_T = 1.2488e-4          # MEASURED LEO fit, scaled to other nodes by risk per tonne (ASSUMED)
LEAK_RATE = 0.020                 # MEASURED coolant-loop fault events per craft-tick (LEO)
LEAK_ESCALATE_TICKS = 6           # ASSUMED: without autonomy a leak becomes thermal runaway after 6 ticks
P_KILL_LEAK_AUTO = 0.001          # ASSUMED (0 of 41 events killed an autonomous craft)
STAGE_RUNAWAY_PER_TICK = 0.0039   # reuse/README.md: 21 % runaway by 60 ticks for an unscrapped stage
STAGE_SHATTER_T = 13.3            # MEASURED: +13.3 t when the dead lifter shattered
COLLISION_K = 5e-6                # ASSUMED: per tick per risk-% (0 of 2,371 controlled craft-ticks destroyed)
WRECK_HEALTH = 0.05               # MEASURED: "catastrophic structural failure (health <= 5%)"

# ---- markets -----------------------------------------------------------------------------
SECTOR_BASE = 480.0               # MEASURED beamed_energy base (autopilot/model.py)
ELASTICITY = 0.65                 # MEASURED
RIVAL_SUPPLY0, RIVAL_GROWTH, CAP0, CAP_GROWTH = 9.74, 0.036, 123.3, 0.0045   # MEASURED fit 536..1825
CRASH_RATE = 1 / 1500             # ASSUMED (one observed crash)
Q_TX_LEO = 0.896                  # MEASURED MWh per transmitter per tick at leo_return

# ---- transfer ----------------------------------------------------------------------------
GOOD_TICK_ANCHOR, GOOD_TICK_PERIOD = 1763, 16   # MEASURED-by-twin: design/README.md (1763, 1779, 1795, ...)
TRANSFER_P = 0.85                 # BRIEF/ASSUMED: M3 orbital transfer success
TRANSFER_TICKS = 8                # ASSUMED: transfer duration in ticks
FAIL_DEBRIS_P = 0.25              # ASSUMED (autopilot/model.py): failed transfer leaves debris

# ---- weather (MEASURED: fitted from 2,428 home_weather samples in data/stream.db, ticks 525..2819)
WX_STATES = ("clear", "caution", "scrub")
WX_P = {"clear": (0.984, 0.016, 0.0), "caution": (0.166, 0.699, 0.135), "scrub": (0.0, 0.143, 0.857)}
WX_SHEAR = {"clear": (7.2, 3.1, 6.0, 22.0), "caution": (27.8, 3.6, 22.0, 34.0), "scrub": (42.4, 6.0, 34.0, 59.3)}

ASYNC_PREFIXES = ("robotic repair", "suffered catastrophic")   # receipts not tied to a batch (MEASURED)


def auto_scale(budget: float) -> float:
    return budget / REAL_CASH


class World:
    def __init__(self, scenario: str = "nominal", budget: float = 100_000.0, scale: float | str = "auto",
                 seed: int = 0, db_path: str | None = None):
        self.scenario = scenario
        self.budget = float(budget)
        if scale == "auto":
            scale = auto_scale(budget)
        self.db_path = Path(db_path or (Path(__file__).resolve().parent / "sandbox" / f"{scenario}_s{seed}.db"))
        self.seed, self.scale, self.faults = seed, float(scale), {}
        self.injections: list = []
        self.schedule: list = []          # (tick, kind, kw) injections applied at the start of that tick
        self.spent = 0.0
        self.rev_hist: list = []          # revenue per tick, rolling
        self.reject_msgs: dict = {}
        self.rng = random.Random(seed)
        self.tick = START_TICK
        self.epoch, self.seq = 1, 0
        self.cash = float(budget)
        self.asm: dict[str, dict] = {}
        self.kits: dict[str, dict] = {}
        self.inv: dict[tuple, float] = {}           # (node, commodity) -> t
        self.nodes = {n: {"debris": v[0]} for n, v in NODES.items()}
        self.wx, self.shear = "clear", 7.0
        self.rival, self.cap = RIVAL_SUPPLY0, CAP0
        self.price_now = SECTOR_BASE / (1 + ELASTICITY * self.rival / self.cap) * (budget / REAL_CASH if scale == "auto" else float(scale))
        self.lox_impact = 0.0
        self.queue: list = []
        self.server_keys: set = set()
        self.executed_keys: list = []
        self.dedup_hits = 0
        self.rev_cum = 0.0
        self.next_id = 41000
        self.orders: list = []
        self.buyers: dict = {}
        self.fault_used: set = set()
        self.programs = {"ascent_v1": "gnc-37417", "beam_sat_autonomy_v1": "edge-37510"}
        self.blueprints = {"beam_sat_1t": "bp-37516", "meo_lifter_m3": "bp-38341",
                           "bp_starter_lifter_mk1": "bp_starter_lifter_mk1",
                           "repair_tender_mk1": "bp-37824", "compute_sat_mk1": "bp-37415",
                           "beam_sat_mk1": "bp-37509"}
        self._ext_init(seed)
        self._init_db()
        # setup receipts that mirror the real history (programs and blueprints already registered)
        for name, pid in self.programs.items():
            label = "Ascent flight software" if pid.startswith("gnc") else "Edge Site Autonomy"
            self._receipt(True, f"compiled & uploaded {label} '{name}' ({pid})", pid)
        for name, bid in self.blueprints.items():
            if bid.startswith("bp-"):
                self._receipt(True, f"registered blueprint '{name}' ({bid})", bid)
        self._pulse()
        self._con().commit()
        from swarm import scenarios
        if scenario not in scenarios.SCENARIOS:
            raise ValueError(f"unknown scenario {scenario!r}; known: {sorted(scenarios.SCENARIOS)}")
        scenarios.SCENARIOS[scenario](self)

    def inject(self, kind: str, **kw):
        """Schedule a fault. Kinds: debris_spike(at, node, tonnes), scrub_streak(at, ticks),
        reject_kind(kind_name), rival_flood(at), stage_warn_on_arrival(), thermal_on_deploy(),
        epoch_bump(at)."""
        self.injections.append({"kind": kind, **kw})
        at = kw.get("at")
        known = ("debris_spike", "weather", "market_crash", "rocket_runaway", "reject", "scrub_streak", "reject_kind",
                 "rival_flood", "stage_warn_on_arrival", "thermal_on_deploy", "epoch_bump")
        if kind not in known:
            raise ValueError(f"World.inject: unknown fault kind {kind!r}; known kinds: {', '.join(known)}")
        if kind in ("debris_spike", "weather", "market_crash", "rocket_runaway") and (at is None or at <= self.tick):
            return self._inject_now(kind, kw)
        if kind in ("debris_spike", "weather", "market_crash", "rocket_runaway"):
            self.schedule.append((at, kind, kw))
            return
        if kind == "reject":
            self.reject_msgs[kw["action_kind"]] = kw.get("message")
        elif kind == "debris_spike":
            self.faults.setdefault("debris_spikes", []).append((kw["at"], kw["node"], float(kw["tonnes"])))
        elif kind == "scrub_streak":
            self.faults["scrub_streak"] = (kw["at"], kw["ticks"])
        elif kind == "reject_kind":
            self.faults["reject_kind"] = kw["action_kind"]
        elif kind == "rival_flood":
            self.faults["rival_flood_at"] = kw["at"]
        elif kind == "stage_warn_on_arrival":
            self.faults["stage_warn_on_arrival"] = True
        elif kind == "thermal_on_deploy":
            self.faults["thermal_on_deploy"] = True
        elif kind == "epoch_bump":
            self.faults["epoch_bump_at"] = kw["at"]
        else:
            raise ValueError(f"unknown injection {kind!r}")

    def _inject_now(self, kind, kw):
        if kind == "debris_spike":
            self._add_debris(kw["node"], float(kw["tonnes"]), spike=True)
            self._event("alert", "impact", f"KESSLER ORBITAL COLLISION at {kw['node']}: rival craft shattered \u00b7 +{float(kw['tonnes']):.1f}t orbital debris")
        elif kind == "weather":
            if self.ext_wx is not None:
                self.ext_wx.force(kw["clearance"], int(kw["ticks"]))
            self.faults["wx_force"] = (kw["clearance"], self.tick, int(kw["ticks"]))
        elif kind == "market_crash":
            keep = float(kw.get("rival_keep", 3.0))
            if self.ext_mkt is not None:
                self.ext_mkt.inject_crash(keep)
            else:
                self.rival *= keep
            self._event("info", "market", f"beamed_energy: rival supply x{keep:.2f} (sandbox fault)")
        elif kind == "rocket_runaway":
            if kw.get("asm_id") is None:
                self.faults["runaway_first_orbit"] = True     # applied 3 ticks after the first rocket in orbit is spent
                return
            x = self.asm.get(kw["asm_id"])
            if x and not x["gone"] and not x["dead"]:
                x["dead"] = True
                self._event("alert", "thermal_runaway", f"CATASTROPHIC THERMAL RUNAWAY: {x['label']} ({x['id']}) at {x['node']} reached 407.1K (> 395K) \u2014 avionics fried!")

    # ------------------------------------------------------------------ external models (env_models / orbit_models)
    def _ext_init(self, seed):
        """Use swarm/env_models.py and swarm/orbit_models.py when present; the local constants in this file
        are the fallback (same MEASURED sources)."""
        self.ext_wx = self.ext_mkt = self.ext_orb = None
        self.ext_spot = None
        try:
            from swarm import env_models as em
            self.ext_wx = em.Weather(seed)
            self.ext_mkt = em.Market(seed, scale=self.scale)
            self.ext_spot = em.spot_cost
        except Exception as e:      # missing or broken: fallback
            self.ext_err = f"env_models: {e!r}"
        try:
            from swarm import orbit_models as om
            self.ext_orb = om.Orbits(seed)
            for n in NODES:
                self.nodes[n]["debris"] = self.ext_orb.debris(n)
        except Exception as e:
            self.ext_err = getattr(self, "ext_err", "") + f" orbit_models: {e!r}"

    def _risk(self, node) -> float:
        if self.ext_orb is not None:
            return float(self.ext_orb.risk(node))
        return min(100.0, self.nodes[node]["debris"] * NODES[node][4])

    def _add_debris(self, node, t, spike=False):
        if self.ext_orb is not None:
            (self.ext_orb.inject_spike if spike else self.ext_orb.add_debris)(node, t)
            self.nodes[node]["debris"] = self.ext_orb.debris(node)
        else:
            self.nodes[node]["debris"] += t

    def _pay(self, cost):
        self.cash -= cost
        self.spent += cost

    def snapshot(self) -> dict:
        h = self.rev_hist[-20:]
        return {"tick": self.tick, "cash": round(self.cash, 2), "budget": self.budget, "scale": self.scale,
                "spent": round(self.spent, 2),
                "alive_sats": sum(1 for x in self.asm.values() if x["kind"] == "sat" and not x["dead"] and not x["gone"]),
                "revenue_per_tick": round(sum(h) / len(h), 4) if h else 0.0, "nev": round(self.nev(), 2)}

    # ------------------------------------------------------------------ persistence
    def _init_db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self.db_path.exists():
            self.db_path.unlink()
        for suf in ("-wal", "-shm"):
            Path(str(self.db_path) + suf).unlink(missing_ok=True)
        con = sqlite3.connect(self.db_path)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE packets (stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER,
            kind TEXT NOT NULL, data TEXT NOT NULL, source TEXT NOT NULL, received_at REAL NOT NULL,
            PRIMARY KEY (stream_epoch, seq));
        CREATE INDEX packets_kind_tick ON packets(kind, tick);
        CREATE INDEX packets_tick ON packets(tick);
        CREATE TABLE cursor (id INTEGER PRIMARY KEY CHECK (id = 1), stream_epoch INTEGER NOT NULL,
            last_seq INTEGER NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE stream_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE sandbox_nodes (tick INTEGER, node_id TEXT, debris_t REAL, risk_pct REAL);
        CREATE TABLE sandbox_market (tick INTEGER, sector TEXT, price REAL, rival_supply REAL, our_supply REAL, cap REAL);
        """)
        con.commit()
        con.close()

    def _con(self):
        if not hasattr(self, "_c") or self._c is None:
            self._c = sqlite3.connect(self.db_path)
            self._c.execute("PRAGMA synchronous=OFF")
        return self._c

    def save(self):
        c = self.__dict__.pop("_c", None)
        if c is not None:
            c.commit()
        tmp = self.db_path.with_suffix(".state.tmp")
        tmp.write_bytes(pickle.dumps(self.__dict__))
        tmp.replace(self.db_path.with_suffix(".state.pkl"))
        if c is not None:
            self._c = c

    @classmethod
    def load(cls, db_path: str | Path) -> "World":
        w = cls.__new__(cls)
        w.__dict__.update(pickle.loads(Path(db_path).with_suffix(".state.pkl").read_bytes()))
        w._c = None
        return w

    def close(self):
        if getattr(self, "_c", None) is not None:
            self._c.commit()
            self._c.close()
            self._c = None

    def _packet(self, kind: str, data: dict):
        self.seq += 1
        self._con().execute("INSERT INTO packets VALUES (?,?,?,?,?,?,?)",
                            (self.epoch, self.seq, self.tick, kind, json.dumps(data), "ws", time.time()))

    def _receipt(self, ok: bool, summary: str, created_id: str | None = None):
        d = {"ok": ok, "summary": summary, "tick": self.tick}
        if created_id:
            d["created_id"] = created_id
        self._packet("action_receipt", d)

    def _event(self, severity, category, message):
        self._packet("event", {"category": category, "company_id": "co-sandbox", "message": message,
                               "severity": severity, "tick": self.tick})

    def _id(self, prefix):
        self.next_id += 1
        return f"{prefix}-{self.next_id}"

    def usd(self, x: float) -> float:
        return x * self.scale

    # ------------------------------------------------------------------ server API
    def submit(self, actions: list[dict], key: str) -> dict:
        """POST /v1/company/actions. Keyed batches are deduplicated like the real server."""
        if key in self.server_keys:
            self.dedup_hits += 1
            return {"ok": True, "queued": 0, "deduplicated": True}
        self.server_keys.add(key)
        self.executed_keys.append(key)
        self.queue.append((key, [dict(a) for a in actions]))
        if self.faults.get("persist_on_submit"):
            self.save()                  # restart tests: the server has durably accepted the batch
        return {"ok": True, "queued": len(actions), "deduplicated": False}

    def nev(self) -> float:
        """ASSUMED appraisal: active craft at kit price x health x 1.10 (autopilot/model.py)."""
        v = self.cash
        for a in self.asm.values():
            if a["kind"] == "sat" and not a["dead"]:
                v += self.usd(KITS[a["blueprint"]][0]) * a["health"] * 1.10
        for (node, c), t in self.inv.items():       # inventory at 0.5 of pad mid (reuse/README.md haircut)
            if node != HOME and t > 0:
                v += t * self.usd(SCRAP_MID.get(c, 0.0)) * 0.5
        for o in self.orders:
            v += o["qty"] * self.usd(SCRAP_MID.get(o["c"], 0.0)) * 0.5
        return v

    # ------------------------------------------------------------------ tick
    def step(self):
        self.tick += 1
        f = self.faults
        if f.get("epoch_bump_at") == self.tick:
            self.epoch += 1
            self.seq = 0
            self._con().execute("INSERT INTO stream_log (at, event, detail) VALUES (?,?,?)",
                                (time.time(), "epoch_reset", json.dumps({"epoch": self.epoch})))
        for item in [x for x in self.schedule if x[0] <= self.tick]:
            self.schedule.remove(item)
            self._inject_now(item[1], item[2])
        self._weather()
        q, self.queue = self.queue, []
        for key, actions in q:
            for a in actions:
                self._apply(a)
        self._physics()
        self._market()
        self._pulse()
        self._con().commit()

    def _weather(self):
        f = self.faults
        s = f.get("scrub_streak")
        fw = f.get("wx_force")
        if self.ext_wx is not None and not (s and s[0] <= self.tick < s[0] + s[1]):
            d = self.ext_wx.step()
            self.wx, self.shear = d["clearance"], float(d["wind_shear_ms"])
            self.wx_full = d
            return
        self.wx_full = None
        if s and s[0] <= self.tick < s[0] + s[1]:
            self.wx = "scrub"
        elif fw and fw[1] <= self.tick < fw[1] + fw[2]:
            self.wx = fw[0]
        else:
            p = WX_P[self.wx]
            r, acc = self.rng.random(), 0.0
            for st, pi in zip(WX_STATES, p):
                acc += pi
                if r < acc:
                    self.wx = st
                    break
        m, sd, lo, hi = WX_SHEAR[self.wx]
        self.shear = min(hi, max(lo, self.rng.gauss(m, sd)))

    def _fault_reject(self, kind) -> bool:
        k = self.faults.get("reject_kind")
        if k == kind and k not in self.fault_used:
            self.fault_used.add(k)
            return True
        return False

    def _get(self, aid):
        a = self.asm.get(aid)
        if a is None:
            for x in self.asm.values():
                if x["label"] == aid and not x["gone"]:
                    return x
        return a if a and not a["gone"] else None

    def _apply(self, a: dict):
        k = a["kind"]
        if k in self.reject_msgs:
            msg = self.reject_msgs.pop(k) or f"unknown assembly '{a.get('assembly_id', '?')}'"
            return self._receipt(False, msg)
        try:
            getattr(self, "_a_" + k)(a)
        except AttributeError:
            self._receipt(False, f"action kind '{k}' is not modelled by the sandbox (ASSUMED text)")

    def _a_build_assembly(self, a):
        bp, node, label = a["blueprint_id"], a["node_id"], a.get("label")
        if bp in REFUSED_ON_EARTH:
            return self._receipt(False, f"blueprint '{bp}' requires Vacuum Orbital Shipyard assembly (use_local_fabrication=true at an orbital node with a deployed shipyard_core and required off-Earth BOM: {REFUSED_ON_EARTH[bp]})")
        if node != HOME:
            return self._receipt(False, f"unknown spaceport '{node}' (ASSUMED text)")
        if a.get("packed"):
            if bp not in KITS:
                return self._receipt(False, f"unknown blueprint '{bp}' (ASSUMED text)")
            usd, mass, _ = KITS[bp]
            cost = round(self.usd(usd))
            if cost > self.cash:
                return self._receipt(False, f"insufficient funds: need ${cost}, have ${int(self.cash)} (ASSUMED text)")
            kid = self._id("kit")
            label = label or bp
            self.kits[kid] = {"id": kid, "label": label, "blueprint": bp, "mass": mass, "at": HOME, "aboard": None}
            self._pay(cost)
            return self._receipt(True, f"packed payload kit '{label}' ({kid}, blueprint {bp}, {mass}t) at {HOME} for ${cost}", kid)
        if bp not in ROCKETS:
            return self._receipt(False, f"unknown blueprint '{bp}' (ASSUMED text)")
        cost = round(self.usd(ROCKETS[bp][0]))
        if cost > self.cash:
            return self._receipt(False, f"insufficient funds: need ${cost}, have ${int(self.cash)} (ASSUMED text)")
        aid = self._id("asm")
        self.asm[aid] = dict(id=aid, label=label or bp, kind="rocket", blueprint=bp, node=HOME, health=1.0,
                             fuel={}, gnc=None, autonomy=False, policy=False, fault_tick=None, dead=False,
                             gone=False, in_transit=False, arrive_tick=None, arrived_tick=None, wear_mult=1.0,
                             kits=[], spent=False, warn=[])
        self._pay(cost)
        self._receipt(True, f"built '{label or bp}' ({aid}) at {HOME} for ${cost}", aid)

    def _a_bind_flight_software(self, a):
        x = self._get(a["assembly_id"])
        if not x:
            return self._receipt(False, f"unknown assembly '{a['assembly_id']}'")
        x["gnc"] = a["program_id"]
        name = next((n for n, p in self.programs.items() if p == a["program_id"]), a["program_id"])
        self._receipt(True, f"bound Ascent GNC '{name}' ({self.programs.get(name, a['program_id'])}) to {x['id']}")

    def _a_spot_trade(self, a):
        c, q, node = a["commodity"], float(a["delta_tonnes"]), a["node_id"]
        if node not in (HOME, "earth"):
            return self._receipt(False, f"NPC spot market operates strictly on Earth surface spaceports — at off-Earth node '{node}', trade peer-to-peer via post_market_order, buy_depot_fuel, or propose_p2p_contract!")
        base = SPOT_BASE.get(c, 1000.0)
        if self.ext_spot is not None:
            v = float(self.ext_spot(c, abs(q), 1.0))
            unit = v / abs(q) if v / abs(q) > 20 else v       # accept either total $ or $/t from env_models
        elif c == "lox":
            unit = base * (1 + self.lox_impact + LOX_IMPACT_PER_T * abs(q) / 2)
            self.lox_impact += LOX_IMPACT_PER_T * abs(q)
        elif c != "lox":
            unit = base
        unit = self.usd(unit)
        cost = round(unit * abs(q))
        if q > 0:
            if cost > self.cash:
                return self._receipt(False, f"insufficient funds: need ${cost}, have ${int(self.cash)} (ASSUMED text)")
            self._pay(cost)
            self.inv[(HOME, c)] = self.inv.get((HOME, c), 0.0) + q
            return self._receipt(True, f"bought {q:.2f}t {c} at {HOME} for ${cost} (${round(unit)}/t)")
        self.cash += cost
        self._receipt(True, f"sold {abs(q):.2f}t {c} at {HOME} for ${cost} (${round(unit)}/t) (ASSUMED text)")

    def _a_refuel_assembly(self, a):
        x = self._get(a["assembly_id"])
        if self._fault_reject("refuel_assembly") or not x:
            return self._receipt(False, f"unknown assembly '{a['assembly_id']}'")
        for c in ("lox", "lch4", "lh2"):
            want = a.get(f"{c}_tonnes") or 0.0
            have = self.inv.get((x["node"], c), 0.0)
            take = min(want, have)
            self.inv[(x["node"], c)] = have - take
            x["fuel"][c] = x["fuel"].get(c, 0.0) + take * 0.998     # MEASURED: 415 t bought, LOX 414.1 onboard
        f = x["fuel"]
        cap = sum(ROCKETS[x["blueprint"]][1].values())
        tot = sum(f.values())
        self._receipt(True, f"refueled {x['id']} at {x['node']}: onboard now {cap if tot > 0.99 * cap else tot:.2f}t total (LOX {f.get('lox', 0):.1f}, LH2 {f.get('lh2', 0):.1f}, LCH4 {f.get('lch4', 0):.1f}, RP1 0.0, Xe 0.0) / {cap:.1f}t cap")

    def _a_launch_transit(self, a):
        x = self._get(a["assembly_id"])
        if self._fault_reject("launch_transit") or not x:
            return self._receipt(False, f"unknown assembly '{a['assembly_id']}'")
        dest = a.get("destination_node")
        if x["node"] == HOME:
            if self.wx == "scrub" and not a.get("weather_override"):
                # ASSUMED text: physics.md says scrub "aborts safely on the pad"; the real receipt wording is unknown
                return self._receipt(False, f"launch held on pad: home weather scrub at {HOME} (shear {self.shear:.1f} m/s, weather_override=false) (ASSUMED text)")
            cap = sum(ROCKETS[x["blueprint"]][1].values())
            if sum(x["fuel"].values()) < 0.95 * cap or not x["gnc"]:
                return self._receipt(False, f"launch rejected: {x['id']} not fuelled or no Ascent GNC bound (ASSUMED text)")
            kits = [self.kits[k] for k in (a.get("kits") or []) if k in self.kits]
            pay = sum(k["mass"] for k in kits)
            _, _, p_ok, rem, _, _ = ROCKETS[x["blueprint"]]
            fid = self._id("flt")
            ok = self.rng.random() < p_ok
            self._packet("flight_playback", {"id": fid, "assembly_id": x["id"], "assembly_label": x["label"],
                                             "phase": "ascent", "outcome": "success" if ok else "rud",
                                             "from_node": HOME, "propellant_remaining_t": rem if ok else 0.0,
                                             "diagnostic": "sandbox ascent", "booster_recovered": False})
            if not ok:
                x["gone"] = x["dead"] = True
                for k in kits:
                    k["at"] = "lost"
                return self._receipt(False, f"RUD during ascent (flt {fid}) (ASSUMED text)")
            tid = self._id("trn")
            x["fuel"] = {"lox": rem * 0.86, "lh2": rem * 0.14}
            x["node"], x["in_transit"], x["arrive_tick"] = "leo_return", True, self.tick + 1
            for k in kits:
                k["at"], k["aboard"] = "aboard", x["id"]
                x["kits"].append(k["id"])
            self._receipt(True, f"ORBIT ACHIEVED ({fid}): Orbit achieved at T+555.5s: 192.1 x 198.3 km (Max-Q 27.5 kPa, peak 4.0g, Δv 9374 m/s) | az={a.get('launch_azimuth_deg', 47.72):.1f}°, inc=51.6° (plane-change Δv=0 m/s) | payload {pay:.1f}t, fuel rem {rem:.1f}t", tid)
            self._event("milestone", "launch", f"{x['label']} reached leo_return (192x198 km, Max-Q 27.5 kPa)!")
            return
        # orbital transfer
        if x["in_transit"] or x["node"] == dest:
            return self._receipt(False, f"transfer rejected: {x['id']} is in transit or already at {dest} (ASSUMED text)")
        good = (self.tick - GOOD_TICK_ANCHOR) % GOOD_TICK_PERIOD == 0
        if not good:
            return self._receipt(False, f"transfer {x['node']} -> {dest} at tick {self.tick} needs 9.8 km/s, stage has 5.87 km/s (ASSUMED text)")
        x["in_transit"], x["arrive_tick"], x["dest"] = True, self.tick + TRANSFER_TICKS, dest
        x["transfer_ok"] = self.rng.random() < TRANSFER_P
        self._receipt(True, f"transfer burn: {x['id']} {x['node']} -> {dest} departed (tof {a.get('tof_hours', 4.2):.2f}h, dv 5.40 km/s) (ASSUMED text)", self._id("trn"))

    def _a_deploy_kit(self, a):
        kid = a["kit_id"]
        k = self.kits.get(kid) or next((v for v in self.kits.values() if v["label"] == kid), None)
        if not k or k["at"] not in ("aboard", HOME):
            return self._receipt(False, f"unknown kit '{kid}' (ASSUMED text)")
        host = self.asm.get(k["aboard"]) if k["aboard"] else None
        node = host["node"] if host else HOME
        if host and host["in_transit"]:
            return self._receipt(False, f"kit '{kid}' is aboard {host['id']} in transit (ASSUMED text)")
        sid = self._id("asm")
        label = a.get("label") or k["label"]
        self.asm[sid] = dict(id=sid, label=label, kind="sat", blueprint=k["blueprint"], node=node, health=1.0,
                             fuel={}, gnc=None, autonomy=False, policy=False, fault_tick=None, dead=False, gone=False,
                             in_transit=False, arrive_tick=None, arrived_tick=self.tick,
                             wear_mult=math.exp(self.rng.gauss(0, 0.5)) * (3.0 if self.rng.random() < 0.10 else 1.0),
                             kits=[], spent=False, warn=[])
        k["at"] = "deployed"
        if host:
            host["kits"].remove(k["id"])
            host["spent"] = not host["kits"]
            if host["spent"] and self.faults.pop("runaway_first_orbit", False):
                # ASSUMED: the injected runaway starts 3 ticks after the stage is spent (scheduled, so a
                # scrap inside that window still saves it)
                self.schedule.append((self.tick + 3, "rocket_runaway", {"asm_id": host["id"]}))
        if self.faults.get("thermal_on_deploy"):
            self._leak(self.asm[sid])
        self._receipt(True, f"deployed kit {k['id']} as '{label}' ({sid}) at {node}", sid)

    def _a_bind_site_autonomy(self, a):
        x = self._get(a["assembly_id"])
        if not x or x["dead"]:
            return self._receipt(False, f"unknown assembly '{a['assembly_id']}'")
        x["autonomy"] = True
        name = next((n for n, p in self.programs.items() if p == a["program_id"]), a["program_id"])
        self._receipt(True, f"bound Edge Site Autonomy '{name}' ({self.programs.get(name, a['program_id'])}) to {x['id']} (0-lag local control active)")

    def _a_set_policy(self, a):
        x = self._get(a["assembly_id"])
        if not x:
            return self._receipt(False, f"unknown assembly '{a['assembly_id']}'")
        x["policy"] = a.get("enabled", True) is not False
        self._receipt(True, f"updated policy on {x['id']}")

    def _a_scrap_assembly(self, a):
        x = self._get(a["assembly_id"])
        if self._fault_reject("scrap_assembly") or not x:
            return self._receipt(False, f"unknown assembly '{a['assembly_id']}'")
        if x["in_transit"]:
            return self._receipt(False, f"cannot scrap {x['id']} in transit (ASSUMED text)")
        if x["kind"] == "rocket":
            m, p = ROCKETS[x["blueprint"]][4], ROCKETS[x["blueprint"]][5]
        else:
            mass = KITS[x["blueprint"]][1]
            m, p = round(mass * 0.5, 1), round(mass * 0.3, 1)      # ASSUMED satellite scrap yield
        self.inv[(x["node"], "metals")] = self.inv.get((x["node"], "metals"), 0) + m
        self.inv[(x["node"], "structural_parts")] = self.inv.get((x["node"], "structural_parts"), 0) + p
        x["gone"] = True
        self._receipt(True, f"scrapped '{x['label']}' ({x['id']}) at {x['node']} -> +{m}t metals, +{p}t structural_parts")

    def _a_repair_assembly(self, a):
        x = self._get(a["assembly_id"])
        if not x:
            return self._receipt(False, f"unknown assembly '{a['assembly_id']}'")
        self._receipt(False, f"off-Earth repair at '{x['node']}' requires co-located robotic capability (Fabricator, ShipyardCore, or FrameMobile rover)")

    def _a_post_market_order(self, a):
        node, c, qty = a["node_id"], a["commodity"], float(a["quantity"])
        have = self.inv.get((node, c), 0.0)
        if a["side"] == "sell" and have + 1e-9 < qty:
            return self._receipt(False, f"insufficient {c} at {node}: have {have:.2f}t (ASSUMED text)")
        oid = self._id("ord")
        if a["side"] == "sell":
            self.inv[(node, c)] = have - qty
        self.orders.append(dict(id=oid, node=node, c=c, side=a["side"], px=float(a["limit_price"]), qty=qty,
                                until=self.tick + int(a.get("ttl_ticks") or 240)))
        self._receipt(True, f"posted {a['side']} order {oid}: {qty:.2f}t {c} @ ${float(a['limit_price']):.2f}/t at {node} (ASSUMED text)", oid)

    # ------------------------------------------------------------------ physics
    def _leak(self, x):
        if x["fault_tick"] is None:
            x["fault_tick"] = self.tick
            self._event("warning", "subsystem_fault",
                        f"TELEMETRY ANOMALY [coolant_loop] on {x['label']} ({x['id']}) at {x['node']}: Coolant loop A pressure drop, bus temperature rising — switch to loop_b or bind site autonomy")

    def _physics(self):
        f, rng = self.faults, self.rng
        for nid, (_, drag, inflow, shat, rpt, _) in NODES.items():
            n = self.nodes[nid]
            if self.ext_orb is None:
                n["debris"] = n["debris"] * (1 - drag) + inflow
                if rng.random() < shat:
                    n["debris"] += rng.uniform(8.2, 13.4)
            for sp in f.get("debris_spikes", ()):
                if sp[0] == self.tick and sp[1] == nid:
                    n["debris"] += sp[2]
                    self._event("alert", "impact", f"KESSLER ORBITAL COLLISION at {nid}: rival craft shattered · +{sp[2]:.1f}t orbital debris")
        if self.ext_orb is not None:
            self.ext_orb.step()
            for nid in NODES:
                for t in self.ext_orb.rival_wreck_events(nid) or ():
                    self._event("alert", "impact", f"KESSLER ORBITAL COLLISION at {nid}: uncontrolled rival craft shattered \u00b7 +{t:.1f}t orbital debris")
                self.nodes[nid]["debris"] = self.ext_orb.debris(nid)
        for x in list(self.asm.values()):
            if x["gone"]:
                continue
            if x["in_transit"] and x["arrive_tick"] is not None and self.tick >= x["arrive_tick"]:
                x["in_transit"] = False
                if x.get("dest"):
                    dest = x.pop("dest")
                    if not x.pop("transfer_ok", True):
                        x["gone"] = x["dead"] = True
                        for kid in x["kits"]:
                            self.kits[kid]["at"] = "lost"
                        if rng.random() < FAIL_DEBRIS_P:
                            self._add_debris(dest, STAGE_SHATTER_T)
                        self._event("alert", "logistics", f"TRANSFER FAILED: {x['label']} ({x['id']}) lost during {x['node']} -> {dest} transfer (ASSUMED text)")
                        continue
                    x["node"] = dest
                x["arrived_tick"] = self.tick
                self._event("info", "logistics", f"{x['id']} arrived at {x['node']} from {'leo_return' if x['node'] != 'leo_return' else HOME} (0.0t cargo, {len(x['kits'])} kits)")
                if x["kind"] == "rocket" and f.get("stage_warn_on_arrival"):
                    x["warn"].append("cryo_ullage")
                    self._event("warning", "subsystem_fault", f"TELEMETRY ANOMALY [cryo_ullage] on {x['label']} ({x['id']}) at {x['node']}: Cryogenic tank ullage self-pressurizing (315.0 kPa; relief vents >285 kPa) — raise cryocooler_kw for Carnot ZBO")
                continue
            if x["node"] == HOME or x["in_transit"]:
                continue
            node = self.nodes[x["node"]]
            rpt = NODES[x["node"]][4]
            risk = self._risk(x["node"])
            if x["kind"] == "rocket":
                if not x["dead"] and x["arrived_tick"] is not None and x["spent"] and rng.random() < STAGE_RUNAWAY_PER_TICK * (3 if x["warn"] else 1):
                    x["dead"] = True
                    self._event("alert", "thermal_runaway", f"CATASTROPHIC THERMAL RUNAWAY: {x['label']} ({x['id']}) at {x['node']} reached 407.1K (> 395K) — avionics fried!")
                elif x["dead"] and rng.random() < 0.05:
                    x["gone"] = True
                    self._add_debris(x["node"], STAGE_SHATTER_T)
                    self._event("alert", "impact", f"KESSLER ORBITAL COLLISION at {x['node']}: uncontrolled {x['label']} ({x['id']}) shattered · +{STAGE_SHATTER_T}t orbital debris")
                continue
            if x["dead"]:
                if rng.random() < 0.04:
                    x["gone"] = True
                    t = rng.uniform(8.2, 13.4)
                    self._add_debris(x["node"], t)
                    self._event("alert", "impact", f"KESSLER ORBITAL COLLISION at {x['node']}: uncontrolled {x['label']} ({x['id']}) shattered · +{t:.1f}t orbital debris")
                continue
            if self.ext_orb is not None:
                x["health"] -= self.ext_orb.wear_per_tick(x["node"], x["health"]) * x["wear_mult"]
            else:
                c = WEAR_C_PER_T * rpt / 4.0
                x["health"] -= (WEAR_FLOOR + c * node["debris"]) * x["wear_mult"]
            if rng.random() < LEAK_RATE:
                self._leak(x)
            if x["fault_tick"] is not None:
                if x["autonomy"]:
                    if rng.random() < P_KILL_LEAK_AUTO:
                        x["health"] = 0.04
                    elif self.tick - x["fault_tick"] >= 3:
                        x["fault_tick"] = None
                elif self.tick - x["fault_tick"] >= LEAK_ESCALATE_TICKS:
                    x["health"] = 0.04
                    self._event("alert", "thermal_runaway", f"CATASTROPHIC THERMAL RUNAWAY: {x['label']} ({x['id']}) at {x['node']} reached 407.1K (> 395K) — avionics fried!")
            if rng.random() < COLLISION_K * risk * (1 if x["autonomy"] else 10):
                x["health"] = 0.04
                self._event("alert", "impact", f"conjunction at {x['node']}: {x['id']} struck by debris")
            if x["health"] <= WRECK_HEALTH:
                x["dead"] = True
                self._receipt(False, f"{x['id']} suffered catastrophic structural failure (health <= 5%) and cannot be field-repaired")
            elif x["health"] < 0.40 and "deg40" not in x["warn"]:
                x["warn"].append("deg40")
                self._event("warning", "maintenance", f"Assembly {x['label']} at {x['node']} degraded below 40% health (duty=0.80, bus=310.0K)")

    def our_supply(self) -> float:
        q = 0.0
        for x in self.asm.values():
            if x["kind"] == "sat" and x["policy"] and not x["dead"] and not x["gone"] and x["node"] in NODES:
                tx = KITS[x["blueprint"]][2]
                duty = 1.0 if x["health"] >= 0.40 else 0.75          # MEASURED duty knee at 40 %
                q += tx * Q_TX_LEO * NODES[x["node"]][5] * duty
        return q

    def _market(self):
        f, rng = self.faults, self.rng
        self.rival = min(3 * self.cap, self.rival + RIVAL_GROWTH)
        self.cap += CAP_GROWTH
        if rng.random() < CRASH_RATE:
            self.rival *= rng.uniform(0.2, 0.7)
        cr = f.get("rival_flood_at")
        if cr and cr == self.tick:
            self.rival = 3 * self.cap
            self._event("info", "market", "beamed_energy: rival supply surged, clearing price collapsed (sandbox fault)")
        if cr and self.tick > cr:
            self.rival = 3 * self.cap
        ours = self.our_supply()
        if self.ext_mkt is not None:
            self.ext_mkt.step({"beamed_energy": ours, "orbital_compute": 0.0})
            self.price_now = float(self.ext_mkt.price("beamed_energy"))
            self.rival, self.cap = float(self.ext_mkt.supply("beamed_energy")), float(self.ext_mkt.cap("beamed_energy"))
        else:
            self.price_now = self.usd(SECTOR_BASE / (1 + ELASTICITY * (self.rival + ours) / self.cap))
        rev = ours * self.price_now
        self.cash += rev
        self.rev_cum += rev
        self.rev_hist.append(rev)
        if len(self.rev_hist) > 200:
            del self.rev_hist[:100]
        self.lox_impact *= (1 - IMPACT_RECOVERY)
        # orbital p2p buyers (ASSUMED: one appears at a node with 1 % chance per tick, bids 40..90 % of pad mid)
        for nid in NODES:
            b = self.buyers.get(nid)
            if b and b["until"] < self.tick:
                self.buyers.pop(nid)
            if nid not in self.buyers and rng.random() < 0.01:
                self.buyers[nid] = {"metals": self.usd(SCRAP_MID["metals"]) * rng.uniform(0.4, 0.9),
                                    "structural_parts": self.usd(SCRAP_MID["structural_parts"]) * rng.uniform(0.4, 0.9),
                                    "until": self.tick + 20}
        for o in list(self.orders):
            b = self.buyers.get(o["node"])
            if o["until"] < self.tick:
                self.orders.remove(o)
                self.inv[(o["node"], o["c"])] = self.inv.get((o["node"], o["c"]), 0) + o["qty"]
                continue
            if self.ext_mkt is not None:
                bid = self.ext_mkt.p2p_bid(o["c"])
                b = {o["c"]: bid} if bid else None
            if o["side"] == "sell" and b and b.get(o["c"], 0) >= o["px"]:
                usd = o["px"] * o["qty"] * 0.995
                self.cash += usd
                self.orders.remove(o)
                self._packet("order_fill", {"node_id": o["node"], "commodity": o["c"], "price": o["px"],
                                            "quantity": o["qty"], "buyer_id": "co-buyer", "seller_id": "co-sandbox",
                                            "order_id": o["id"], "tick": self.tick})

    def _pulse(self):
        con = self._con()
        al = []
        for x in self.asm.values():
            if x["gone"]:
                continue
            al.append({"assembly_id": x["id"], "battery_kwh": 60.0, "bus_temp_k": 330.0 if x["fault_tick"] else 296.0,
                       "fuel_t": round(sum(x["fuel"].values()), 2), "has_fault": x["fault_tick"] is not None,
                       "health": round(max(0.0, x["health"]) if not x["dead"] else min(x["health"], 0.04), 4),
                       "in_transit": x["in_transit"], "label": x["label"], "link_tier": "high_gain_pass",
                       "node_id": x["node"], "power_ratio": 1.0})
        eta = 0 if self.wx == "clear" else (3 if self.wx == "caution" else 7)
        self._packet("telemetry_pulse", {
            "assemblies": al, "beamed_power_revenue_usd": round(self.rev_cum, 2), "cash": round(self.cash, 2),
            "command_queue_len": len(self.queue), "credit_debt": 0.0, "home_spaceport_id": HOME,
            "home_weather": dict(getattr(self, "wx_full", None) or {}, spaceport_id=HOME) if getattr(self, "wx_full", None) else {"clearance": self.wx, "cloud_cover": 0.1, "lightning_risk": 0.01,
                             "next_clear_eta_ticks": eta, "spaceport_id": HOME, "wind_shear_ms": round(self.shear, 2)},
            "in_transit_count": sum(1 for x in self.asm.values() if x["in_transit"] and not x["gone"]),
            "orbital_compute_revenue_usd": 0.0, "tick": self.tick})
        for nid, (_, _, _, _, rpt, _) in NODES.items():
            d = self.nodes[nid]["debris"]
            con.execute("INSERT INTO sandbox_nodes VALUES (?,?,?,?)", (self.tick, nid, d, self._risk(nid)))
        con.execute("INSERT INTO sandbox_market VALUES (?,?,?,?,?,?)",
                    (self.tick, "beamed_energy", self.price_now, self.rival, self.our_supply(), self.cap))
        con.execute("INSERT OR REPLACE INTO cursor VALUES (1, ?, ?, ?)", (self.epoch, self.seq, time.time()))


class SandboxTransport:
    """swarm.contract.Transport for the in-process sandbox. Never touches the network."""
    live = False

    def __init__(self, world: World):
        self.world = world

    def send(self, actions: list, key: str) -> dict:
        return self.world.submit(actions, key)

    def db_path(self) -> str:
        return str(self.world.db_path)

    def tick(self) -> int:
        return self.world.tick

    def advance(self, n: int = 1) -> None:
        for _ in range(n):
            self.world.step()


try:   # register as a virtual subclass so isinstance(t, Transport) holds without changing the ABC
    from swarm.contract import Transport as _T
    _T.register(SandboxTransport)
except Exception:  # pragma: no cover
    pass


if __name__ == "__main__":   # python -m swarm.world : quick self-check, no network
    import sys
    w = World(sys.argv[1] if len(sys.argv) > 1 else "nominal", seed=0, db_path="/tmp/swarm_world_selfcheck.db")
    SandboxTransport(w).advance(1000)
    print(w.snapshot())
