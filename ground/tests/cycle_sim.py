"""Simulated match server with a small world model, for the launch-cycle daemon tests.

It executes actions one tick after they are posted (like the real server), writes receipts, events and
telemetry pulses into a SQLite file shaped like the ingestor's, dedupes idempotency keys, and can inject:
a rollback (new stream epoch, world restored from a snapshot, optional ghost execution of queued actions),
a crash at the transport, scrubs, failures and foreign receipts.
"""
import copy
import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import matchdb  # noqa: E402
from sim import DDL  # noqa: E402

PAD, DEST = "earth_spaceport_america", "leo_return"


class Crash(BaseException):
    """Simulates the daemon process dying (not caught by `except Exception`)."""


class CycleSim:
    def __init__(self, cash=3.4e6, weather=lambda t: "clear", shear=6.0, income=0.0):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "match.db")
        self.w = sqlite3.connect(self.path, isolation_level=None)
        self.w.executescript(DDL)
        self.epoch, self.seq, self.tick = 1, 1000, 100
        self.weather, self.shear, self.income = weather, shear, income
        self.world = {"cash": cash, "inv": {}, "assets": {}, "kits": {}, "n": 37000, "arrivals": []}
        self.pending, self.keys, self.posts, self.log, self.snap = [], {}, [], [], {}
        self.freeze = False
        self.risk = 2.0              # collision_risk_pct of DEST in the catalog; None: catalog has no reading
        self.catalog_pulls = 0
        self.scrub_exec = 0          # first N launch executions abort on the pad (receipt-level scrub)
        self.fail = {}               # kind -> summary: executions of that kind fail
        self.crash_before_deliver = None   # kind of the first action of a batch: crash before the server sees it
        self.crash_after_deliver = None
        self.queued_kinds = set()    # kinds answered with a command_queued style receipt
        self.risks = {}              # node -> collision_risk_pct (or callable of tick) for nodes other than DEST
        self.windows = {}            # depart tick -> tof_hours: an orbital transfer executes only on one of these
        self.crash_hook = None       # callable(request) -> True: crash before the server sees this post
        self.snap[self.tick] = copy.deepcopy(self.world)
        self._pulse()
        self.db = matchdb.connect(self.path)

    # ---- stream writers
    def _put(self, kind, data):
        self.seq += 1
        self.w.execute("INSERT INTO packets VALUES (?,?,?,?,?)", (self.epoch, self.seq, self.tick, kind, json.dumps(data)))

    def _pulse(self):
        W = self.world
        self._put("telemetry_pulse", {
            "tick": self.tick, "cash": W["cash"], "credit_debt": 0, "home_spaceport_id": PAD,
            "home_weather": {"clearance": self.weather(self.tick), "wind_shear_ms": self.shear},
            "assemblies": [{"assembly_id": i, "label": a["label"], "node_id": a["node"], "in_transit": a["in_transit"],
                            "fuel_t": a["fuel"], "health": 1.0} for i, a in W["assets"].items()]})

    def receipt(self, ok, summary, created=None, **extra):
        self._put("action_receipt", {"ok": ok, "summary": summary, "created_id": created, "tick": self.tick, **extra})

    def event(self, category, message):
        self._put("event", {"category": category, "message": message, "severity": "info", "tick": self.tick})

    # ---- time
    def advance(self):
        self.tick += 1
        W = self.world
        W["cash"] += self.income
        due = [p for p in self.pending if p[0] <= self.tick]
        self.pending = [p for p in self.pending if p[0] > self.tick]
        for _, a, key in due:
            self.execute(a)
        for arr in [x for x in W["arrivals"] if x[0] <= self.tick]:
            W["arrivals"].remove(arr)
            _, asm, kits, to, frm = arr
            if asm in W["assets"]:
                W["assets"][asm].update(node=to, in_transit=False)
                for k in kits:
                    if k in W["kits"]:
                        W["kits"][k]["node"] = to
                self.event("logistics", f"{asm} arrived at {to} from {frm} (0.0t cargo, {len(kits)} kits)")
                self.log.append((self.tick, "arrived", asm))
        self.snap[self.tick] = copy.deepcopy(W)
        self._pulse()

    def sleep(self, _s):
        if not self.freeze:
            self.advance()

    # ---- server behaviour
    def execute(self, a):
        W, k = self.world, a["kind"]
        self.log.append((self.tick, k, a.get("label") or a.get("assembly_id") or a.get("kit_id") or a.get("commodity")))
        if k in self.queued_kinds:
            self.receipt(True, "queued for next high-gain pass", None, command_id="cmd-1", queued_for_pass_tick=self.tick + 3)
            return
        if k in self.fail:
            self.receipt(False, self.fail[k])
            return
        if k == "build_assembly":
            cost = 185153 if a["blueprint_id"].startswith("bp_starter") else 172050
            if W["cash"] < cost:
                return self.receipt(False, "insufficient cash")
            W["cash"] -= cost
            W["n"] += 1
            if a.get("packed"):
                i = f"kit-{W['n']}"
                W["kits"][i] = {"label": a["label"], "node": a["node_id"]}
                return self.receipt(True, f"packed payload kit '{a['label']}' ({i}, blueprint {a['blueprint_id']}, 11.9t) "
                                          f"at {a['node_id']} for ${cost}", i)
            i = f"asm-{W['n']}"
            W["assets"][i] = {"label": a["label"], "node": a["node_id"], "fuel": 0.0, "in_transit": False}
            return self.receipt(True, f"built '{a['label']}' ({i}) at {a['node_id']} for ${cost}", i)
        if k == "bind_flight_software":
            if a["assembly_id"] not in W["assets"]:
                return self.receipt(False, f"unknown assembly '{a['assembly_id']}'")
            return self.receipt(True, f"bound Ascent GNC '{a['program_id']}' (gnc-1) to {a['assembly_id']}")
        if k == "spot_trade":
            c, t = a["commodity"], a["delta_tonnes"]
            price = {"lox": 158, "lch4": 340, "lh2": 622}[c]
            W["cash"] -= price * t
            W["inv"][c] = W["inv"].get(c, 0) + t
            return self.receipt(True, f"bought {t:.2f}t {c} at {a['node_id']} for ${int(price * t)} (${price}/t)")
        if k == "refuel_assembly":
            asm = W["assets"].get(a["assembly_id"])
            if not asm:
                return self.receipt(False, f"unknown assembly '{a['assembly_id']}'")
            need = {"lox": a["lox_tonnes"], "lch4": a["lch4_tonnes"], "lh2": a["lh2_tonnes"]}
            if any(W["inv"].get(c, 0) + 1e-9 < t for c, t in need.items()):
                return self.receipt(False, "insufficient propellant in pad inventory")
            for c, t in need.items():
                W["inv"][c] -= t
            asm["fuel"] = sum(need.values())
            return self.receipt(True, f"refueled {a['assembly_id']} at {PAD}: onboard now {asm['fuel']:.2f}t total / 520.0t cap")
        if k == "launch_transit":
            asm = W["assets"].get(a["assembly_id"])
            if not asm:
                return self.receipt(False, f"unknown assembly '{a['assembly_id']}'")
            if asm["node"] != PAD:  # orbital transfer: Lambert at this tick with the caller's tof_hours
                tof = a.get("tof_hours")
                if asm["in_transit"] or tof is None or "launch_azimuth_deg" in a:
                    return self.receipt(False, "orbital transfer requires explicit tof_hours")
                if abs(self.windows.get(self.tick, -1.0) - tof) > 1e-6:
                    return self.receipt(False, f"transfer infeasible: dv for tof {tof} h at tick {self.tick} exceeds "
                                               "onboard propellant")
                if any(k not in W["kits"] or W["kits"][k]["node"] != asm["node"] for k in a.get("kits", [])):
                    return self.receipt(False, "kit not at the departure node")
                frm = asm["node"]
                asm.update(in_transit=True, fuel=1.0)
                W["arrivals"].append((self.tick + max(1, -(-int(tof * 100) // 864)), a["assembly_id"],
                                      list(a.get("kits", [])), a["destination_node"], frm))
                return self.receipt(True, f"departed {frm} for {a['destination_node']}: transfer burn 4.9 km/s, "
                                          f"tof {tof:.2f} h", "trn-2")
            if self.scrub_exec > 0 or self.weather(self.tick) == "scrub":
                self.scrub_exec = max(0, self.scrub_exec - 1)
                return self.receipt(False, "launch aborted safely on pad: weather scrub")
            if asm["fuel"] < 515:
                return self.receipt(False, "insufficient propellant for ascent")
            asm.update(in_transit=True, fuel=11.0)
            W["arrivals"].append((self.tick + 1, a["assembly_id"], list(a.get("kits", [])), a["destination_node"], PAD))
            return self.receipt(True, "ORBIT ACHIEVED (flt-1): Orbit achieved at T+547.5s: 194.7 x 203.9 km", "trn-1")
        if k == "deploy_kit":
            kit = next((v for i, v in W["kits"].items() if i == a["kit_id"] or v["label"] == a["kit_id"]), None)
            kid = next((i for i, v in W["kits"].items() if v is kit), None)
            if not kit:
                return self.receipt(False, f"unknown kit '{a['kit_id']}'")
            W["n"] += 1
            i = f"asm-{W['n']}"
            W["assets"][i] = {"label": a["label"], "node": kit["node"], "fuel": 0.0, "in_transit": False, "sat": True}
            del W["kits"][kid]
            return self.receipt(True, f"deployed kit {kid} as '{a['label']}' ({i}) at {kit['node']}", i)
        if k == "bind_site_autonomy":
            return self.receipt(True, f"bound Edge Site Autonomy '{a['program_id']}' (edge-1) to {a['assembly_id']} (0-lag)")
        if k == "set_policy":
            return self.receipt(True, f"updated policy on {a['assembly_id']}")
        if k == "scrap_assembly":
            asm = W["assets"].get(a["assembly_id"])
            if not asm or asm["in_transit"]:
                return self.receipt(False, f"unknown assembly '{a['assembly_id']}'")
            del W["assets"][a["assembly_id"]]
            return self.receipt(True, f"scrapped '{asm['label']}' ({a['assembly_id']}) at {asm['node']} -> +20.7t metals, "
                                      "+13.8t structural_parts")
        return self.receipt(False, f"unsupported {k}")

    def transport(self, method, url, headers, body):
        if method == "GET" and url.endswith("/v1/catalog"):
            self.catalog_pulls += 1
            val = lambda r: r(self.tick) if callable(r) else r  # noqa: E731
            risks = {DEST: val(self.risk), **{n: val(r) for n, r in self.risks.items()}}
            return 200, {"tick": self.tick, "nodes": [{"id": n, "collision_risk_pct": r, "orbital_debris_t": 1.0}
                                                      for n, r in risks.items() if r is not None]}
        if method == "GET":
            return 200, {"company_id": "co-test", "tick": self.tick}
        req = json.loads(body)
        key, first = req["idempotency_key"], req["actions"][0]["kind"]
        if self.crash_hook and self.crash_hook(req):
            self.crash_hook = None
            raise Crash("before deliver (hook)")
        if self.crash_before_deliver == first:
            self.crash_before_deliver = None
            raise Crash("before deliver")
        self.posts.append(req)
        if key in self.keys:
            res = (200, {"ok": True, "queued": 0, "deduplicated": True})
        else:
            self.keys[key] = len(self.keys)
            for a in req["actions"]:
                self.pending.append((self.tick + 1, a, key))
            res = (200, {"ok": True, "queued": len(req["actions"]), "deduplicated": False})
        if self.crash_after_deliver == first:
            self.crash_after_deliver = None
            raise Crash("after deliver")
        return res

    # ---- fault injection
    def rollback(self, to_tick, ghosts=False, reset_keys=False):
        """Server rolls back to the world before `to_tick` and replays up to the old tick in a new epoch."""
        old_tick, pend = self.tick, list(self.pending)
        self.world = copy.deepcopy(self.snap[to_tick - 1])
        self.epoch += 1
        self.seq += 40
        self.tick = to_tick - 1
        self.pending = [(to_tick + 1, a, k) for _, a, k in pend] if ghosts else []
        if reset_keys:
            self.keys = {}
        self.log.append((self.tick, "ROLLBACK", f"to {to_tick}"))
        while self.tick < old_tick:
            self.advance()

    def count(self, kind):
        return sum(1 for _, k, _ in self.log if k == kind)

    def posted_kinds(self):
        return [p["actions"][0]["kind"] for p in self.posts]
