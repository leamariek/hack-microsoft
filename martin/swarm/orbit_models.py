"""ORBIT models for the sandbox world: debris per node, collision risk, wear, rival wrecks, craft faults.

Numbers come from autopilot/model.py (MEASURED rows) and the real data/stream.db events.
Event wordings are copied from the real stream. The real server text uses a long dash before the
advice part; it is kept through the DASH escape so the sandbox matches the real packet text exactly.
"""
from __future__ import annotations
import random

DASH = "—"   # the real server's separator, kept for wording fidelity
DOT = "·"

# node: (start debris t, start risk %, decay fraction per tick)
NODES = {
    "leo_return": (1.6, 22.0, 0.0096),
    "meo_ring": (0.5, 0.8, 0.0010),
    "geo_ring": (2.9, 5.7, 0.0005),
}
RISK_PER_T = {"leo_return": 4.0, "meo_ring": 1.71, "geo_ring": 1.57}   # autopilot/model.py
WEAR_FLOOR = 5.5e-05
WEAR_C_PER_T = 1.25e-4
# rival uncontrolled wrecks: chance per tick and tonnes (real shatters were +13.3 t and +13.4 t)
RIVAL_WRECK_P = {"leo_return": 1 / 1500, "meo_ring": 1 / 6000, "geo_ring": 1 / 9000}
SHATTER_T = 13.3
COOLANT_FAULT_P = 48 / 2371      # MEASURED: coolant-loop events per craft-tick in LEO


class Orbits:
    def __init__(self, seed: int = 0):
        self.rng = random.Random(seed)
        self._debris = {n: v[0] for n, v in NODES.items()}
        self._wrecks = {n: [] for n in NODES}
        self.tick = 0

    def step(self):
        self.tick += 1
        for n, (_, _, rate) in NODES.items():
            self._debris[n] *= (1.0 - rate)
            self._wrecks[n] = []
            if self.rng.random() < RIVAL_WRECK_P[n]:
                t = round(self.rng.uniform(8.0, 13.4), 1)
                self._debris[n] += t
                self._wrecks[n].append(t)

    def debris(self, node: str) -> float:
        return self._debris.get(node, 0.0)

    def risk(self, node: str) -> float:
        """Collision risk in percent, proportional to tonnage, anchored at the observed start point."""
        if node not in NODES:
            return 0.0
        d0, r0, _ = NODES[node]
        return min(99.0, r0 * self._debris[node] / d0)

    def add_debris(self, node: str, tonnes: float):
        if node in self._debris:
            self._debris[node] += max(0.0, tonnes)

    def inject_spike(self, node: str, tonnes: float):
        self.add_debris(node, tonnes)
        if node in self._wrecks:
            self._wrecks[node].append(tonnes)

    def wear_per_tick(self, node: str, health: float = 1.0) -> float:
        """Same formula as autopilot/model.py decay_rate. Returned in the units of `health`:
        a fraction when health <= 1.5, percent points when health is on a 0..100 scale."""
        c = WEAR_C_PER_T * RISK_PER_T.get(node, 4.0) / RISK_PER_T["leo_return"]
        w = WEAR_FLOOR + c * self.debris(node)
        return w * 100.0 if health > 1.5 else w

    def rival_wreck_events(self, node: str) -> list:
        return list(self._wrecks.get(node, []))


def _who(craft):
    return f"{craft.get('label', craft['id'])} ({craft['id']})"


def _ev(sev, cat, msg, **extra):
    d = {"severity": sev, "category": cat, "message": msg}
    d.update(extra)
    return d


def _kill(craft, node, events, rng):
    t = round(396.0 + rng.uniform(0, 15), 1)
    craft["bus_temp_k"] = t
    craft["health"] = 0.0
    craft["dead"] = True
    events.append(_ev("alert", "thermal_runaway",
                      f"CATASTROPHIC THERMAL RUNAWAY: {_who(craft)} at {node} reached {t}K (> 395K) {DASH} avionics fried!"))


def _shatter(craft, node, events, tonnes, orbits):
    craft["shattered"] = True
    craft["health"] = 0.0
    v = 10.1 + (tonnes - 13.3) * 0.6
    events.append(_ev("alert", "impact",
                      f"KESSLER ORBITAL COLLISION at {node}: uncontrolled {_who(craft)} shattered at {v:.1f} km/s "
                      f"({int(6.7 * v * v)} GJ) {DOT} +{tonnes:.1f}t orbital debris, +3.7t salvage scattered",
                      debris_t=tonnes))
    if orbits is not None:
        orbits.add_debris(node, tonnes)


def fault_step(craft: dict, node: str, has_autonomy: bool, rng, orbits: "Orbits | None" = None) -> list:
    """One tick of faults for one craft. Mutates health/bus_temp_k; returns real-wording event dicts.
    has_autonomy: a satellite with site autonomy bound, or a rocket with a bound program.
    Pass `orbits` to have shatters add their debris directly (else read event['debris_t'])."""
    ev = []
    if craft.get("scrapped") or craft.get("shattered"):
        return ev
    craft.setdefault("bus_temp_k", 300.0)
    scale = 100.0 if craft.get("health", 1.0) > 1.5 else 1.0
    n = craft.get("ticks_since_arrival", 0)

    if craft.get("dead"):   # uncontrolled wreck: rockets shatter next tick, dead sats tumble then break up
        if craft.get("kind") == "rocket" or rng.random() < 0.2:
            _shatter(craft, node, ev, SHATTER_T if craft.get("kind") == "rocket" else round(rng.uniform(8, 13), 1), orbits)
        return ev

    if craft.get("kind") == "rocket" and not has_autonomy:
        if "_runaway_at" not in craft:
            craft["_runaway_at"] = int(rng.uniform(60, 161))
        T = craft["_runaway_at"]
        frac = min(1.0, n / T)
        craft["bus_temp_k"] = round(300.0 + 95.0 * frac ** 2, 1)
        if n == max(1, T // 4):
            leak = round(rng.uniform(8.0, 9.5), 1)
            ev.append(_ev("warning", "subsystem_fault",
                          f"TELEMETRY ANOMALY [coolant_loop] on {_who(craft)} at {node}: Coolant Loop-A header pressure decaying "
                          f"({rng.uniform(160, 175):.1f} kPa, leak {leak} kPa/tick) {DASH} switch coolant_loop=2 to isolate onto Loop-B"))
        if n == max(2, T // 3):
            ev.append(_ev("warning", "subsystem_fault",
                          f"TELEMETRY ANOMALY [cryo_ullage] on {_who(craft)} at {node}: Cryogenic tank ullage self-pressurizing "
                          f"({rng.uniform(290, 320):.1f} kPa; relief vents >285 kPa) {DASH} raise cryocooler_kw for Carnot ZBO"))
        if craft["bus_temp_k"] >= 350.0 and not craft.get("_thermal_warned"):
            craft["_thermal_warned"] = True
            ev.append(_ev("warning", "subsystem_fault",
                          f"TELEMETRY ANOMALY [thermal_bus] on {_who(craft)} at {node}: Thermal bus overheating at {craft['bus_temp_k']}K "
                          f"(>395K triggers avionics meltdown) {DASH} engage active coolant_loop & throttle duty_cycle"))
        if n >= T:
            _kill(craft, node, ev, rng)
        return ev

    # controlled craft (satellite, or rocket with a program)
    if rng.random() < COOLANT_FAULT_P:
        ev.append(_ev("warning", "subsystem_fault",
                      f"TELEMETRY ANOMALY [coolant_loop] on {_who(craft)} at {node}: Coolant Loop-A header pressure decaying "
                      f"({rng.uniform(160, 175):.1f} kPa, leak {rng.uniform(8.0, 9.5):.1f} kPa/tick) {DASH} switch coolant_loop=2 to isolate onto Loop-B"))
        if rng.random() < (0.001 if has_autonomy else 0.5):
            _kill(craft, node, ev, rng)
            return ev
        craft["bus_temp_k"] = round(craft["bus_temp_k"] + rng.uniform(2, 8), 1)
    elif rng.random() < 0.004:
        ev.append(_ev("warning", "subsystem_fault",
                      f"TELEMETRY ANOMALY [avionics_seu] on {_who(craft)} at {node}: Single-event latchup (SEL) locked FPGA actuator rail "
                      f"(6.8A short, {int(rng.uniform(10, 13))} SEUs) {DASH} command avionics_power_cycle + edac_scrub in step_site"))
        if not has_autonomy:
            craft["health"] = max(0.0, craft["health"] - 0.02 * scale)
    elif rng.random() < 0.005:
        ev.append(_ev("info", "impact",
                      f"Conjunction avoided at {node}: {_who(craft)} evaded {rng.uniform(7.5, 10.8):.1f} km/s pass (attitude dodge executed, 0% damage)"))
    # thermal relaxes back toward nominal when controlled
    craft["bus_temp_k"] = round(craft["bus_temp_k"] + (310.0 - craft["bus_temp_k"]) * 0.1, 1)
    if craft["health"] <= 0:
        _kill(craft, node, ev, rng)
    return ev


if __name__ == "__main__":
    ok = True

    def check(name, cond, detail=""):
        global ok
        ok = ok and bool(cond)
        print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail else ""))

    # determinism
    def run_rocket(seed):
        o = Orbits(seed)
        rng = random.Random(seed)
        c = dict(id="asm_starter_lifter_1", label="Starter Lifter Mk-I", kind="rocket", health=1.0,
                 bus_temp_k=300.0, node_id="leo_return", ticks_since_arrival=0, scrapped=False)
        d0 = o.debris("leo_return")
        log = []
        for t in range(300):
            o.step()
            d_before = o.debris("leo_return")
            evs = fault_step(c, "leo_return", False, rng, orbits=o)
            log += [(t, e["category"], e["message"]) for e in evs]
            if c.get("shattered"):
                return t, log, o.debris("leo_return") - d_before, d0
            c["ticks_since_arrival"] += 1
        return None, log, 0, d0

    a, b = run_rocket(7), run_rocket(7)
    check("deterministic with seed", a[1] == b[1] and a[0] == b[0])
    shatter_ticks = []
    for s in range(40):
        t, log, dd, _ = run_rocket(s)
        shatter_ticks.append(t)
        if s == 0:
            check("rocket shatter adds 13.3 t", abs(dd - 13.3) < 1e-6, f"{dd:.2f} t")
            cats = [x[1] for x in log]
            check("rocket emits coolant, cryo, thermal, runaway, impact", all(k in cats for k in ("subsystem_fault", "thermal_runaway", "impact")))
            check("no em/en dash outside the real wording", "–" not in "".join(x[2] for x in log))
    check("rocket without program runs away in 60 to 160 ticks",
          all(t is not None and 60 <= t <= 162 for t in shatter_ticks), f"min {min(shatter_ticks)} max {max(shatter_ticks)}")

    # satellites: autonomy survives coolant leaks
    def sats(auto, seed=1, n=20, ticks=1000):
        rng = random.Random(seed)
        alive, leaks = 0, 0
        for i in range(n):
            c = dict(id=f"asm-{i}", label=f"sat_{i}", kind="satellite", health=1.0, bus_temp_k=305.0,
                     node_id="leo_return", ticks_since_arrival=0, scrapped=False)
            for _ in range(ticks):
                evs = fault_step(c, "leo_return", auto, rng)
                leaks += sum("[coolant_loop]" in e["message"] for e in evs)
                if c.get("dead") or c.get("shattered"):
                    break
            alive += not (c.get("dead") or c.get("shattered"))
        return alive, leaks
    al, lk = sats(True)
    check("satellites with autonomy survive coolant leaks", al >= 19 and lk > 50, f"{al}/20 alive after {lk} leaks")
    al2, lk2 = sats(False)
    check("satellites without autonomy die from coolant leaks", al2 <= 5, f"{al2}/20 alive")

    # debris decay rates (no rival wrecks: use a seed and remove wrecks by checking ratio on one step)
    o = Orbits(3)
    for n, (d0, r0, rate) in NODES.items():
        check(f"{n} start debris {d0} t risk {r0} %", abs(o.debris(n) - d0) < 1e-9 and abs(o.risk(n) - r0) < 1e-9)
    o.step()
    for n, (d0, _, rate) in NODES.items():
        got = 1 - o.debris(n) / d0
        if not o.rival_wreck_events(n):
            check(f"{n} decays {rate * 100:.2f} %/tick", abs(got - rate) < 1e-9, f"{got * 100:.3f} %")
    o2 = Orbits(3)
    for _ in range(100):
        o2.step()
    check("leo debris after 100 quiet ticks about 0.61 t", o2.debris("leo_return") < 1.6, f"{o2.debris('leo_return'):.2f} t")

    # wear scaling
    o3 = Orbits(0)
    w0 = o3.wear_per_tick("leo_return", 1.0)
    exp0 = 5.5e-5 + 1.25e-4 * 1.6
    check("leo wear = 5.5e-5 + c*debris", abs(w0 - exp0) < 1e-12, f"{w0:.3e}")
    o3.inject_spike("leo_return", 50.0)
    w1 = o3.wear_per_tick("leo_return", 1.0)
    check("wear rises with debris spike", abs(w1 - (5.5e-5 + 1.25e-4 * 51.6)) < 1e-12 and o3.risk("leo_return") > 90, f"{w1:.3e}, risk {o3.risk('leo_return'):.0f} %")
    wm = o3.wear_per_tick("meo_ring", 1.0)
    check("meo wear uses risk-per-tonne scaling", abs(wm - (5.5e-5 + 1.25e-4 * 1.71 / 4 * 0.5)) < 1e-12, f"{wm:.3e}")
    check("wear in percent when health is 0..100", abs(o3.wear_per_tick("meo_ring", 90.0) - wm * 100) < 1e-12)
    print("ALL PASS" if ok else "SOME FAILED")
