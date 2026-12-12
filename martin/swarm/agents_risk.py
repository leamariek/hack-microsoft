"""RISK agent: vetoes unsafe launches/builds and proposes scraps and repairs. No I/O, no network, no LLM.

    from swarm.agents_risk import Risk
    proposals = Risk().wake(view)      # view follows the StateView API in swarm/INTERFACE.md (ADDENDUM v2)

Rules (all thresholds are constructor arguments):
  * VETO 'launch' when weather clearance is not 'clear' or wind shear is above 25 m/s.
  * VETO 'launch' when the target node risk is above 20 percent or its debris trend is rising.
  * VETO '*' when any value the safety checks need is unknown (missing view field, None, error).
  * ACTIONS scrap_assembly for every rocket in orbit within 5 ticks of arrival; same tick when node risk
    is at or above 50 percent, bus temp at or above 345 K, or a coolant/thermal warning is present.
    reuse.policy.decide is asked first; if it returns scrap actions we use them, otherwise a plain scrap.
  * ACTIONS scrap_assembly for any craft below 0.12 health.
  * ACTIONS repair_assembly (or a note when parts are not on hand) for crafts missing avionics or parts.
  * NOTE for every other warning seen on our crafts.
"""
from __future__ import annotations

from swarm.contract import Proposal

try:
    from client import actions as A
except Exception:  # pragma: no cover
    A = None

try:
    from reuse.policy import decide as _policy_decide
except Exception:  # pragma: no cover
    _policy_decide = None

AGENT = "risk"
URGENT_WARN = ("coolant", "thermal")
PART_WARN = ("avionics", "missing", "parts")


def _scrap_action(aid):
    if A is not None:
        return A.build("scrap_assembly", assembly_id=aid)
    return {"kind": "scrap_assembly", "assembly_id": aid}


def _repair_action(aid):
    if A is not None:
        return A.build("repair_assembly", assembly_id=aid)
    return {"kind": "repair_assembly", "assembly_id": aid}


def _get(view, name, *args):
    """Read an attribute or call a method on the view; any failure means unknown (None)."""
    try:
        v = getattr(view, name)
        if args or callable(v):
            v = v(*args)
        return v
    except Exception:
        return None


def _num(x):
    try:
        if x is None:
            return None
        return float(x)
    except Exception:
        return None


def _aid(c):
    return c.get("id") or c.get("assembly_id") or c.get("label")


class Risk:
    name = AGENT

    def __init__(self, target_node: str = "meo_ring", max_wind_ms: float = 25.0, max_risk_pct: float = 20.0,
                 trend_rising_t: float = 0.0, scrap_within_ticks: int = 5, urgent_risk_pct: float = 50.0,
                 urgent_temp_k: float = 345.0, min_health: float = 0.12, use_policy: bool = True):
        self.target_node = target_node
        self.max_wind_ms = max_wind_ms
        self.max_risk_pct = max_risk_pct
        self.trend_rising_t = trend_rising_t
        self.scrap_within_ticks = scrap_within_ticks
        self.urgent_risk_pct = urgent_risk_pct
        self.urgent_temp_k = urgent_temp_k
        self.min_health = min_health
        self.use_policy = use_policy

    # ------------------------------------------------------------------ entry point
    def wake(self, view) -> list[Proposal]:
        out: list[Proposal] = []
        try:
            out += self._vetoes(view)
        except Exception as e:  # never crash the swarm; fail closed
            out.append(Proposal(AGENT, "veto", f"Risk checks failed ({e}), so everything is blocked until they work.",
                                evidence={"error": str(e)}, intent="*"))
        scrapped: set = set()
        try:
            out += self._rocket_scraps(view, scrapped)
        except Exception as e:
            out.append(Proposal(AGENT, "note", f"Rocket scrap check failed ({e}).", evidence={"error": str(e)},
                                intent="note_scrap_check_error"))
        try:
            out += self._craft_health(view, scrapped)
        except Exception as e:
            out.append(Proposal(AGENT, "note", f"Craft health check failed ({e}).", evidence={"error": str(e)},
                                intent="note_health_check_error"))
        return out

    # ------------------------------------------------------------------ vetoes
    def _vetoes(self, view) -> list[Proposal]:
        out = []
        tick = _get(view, "tick")
        node = getattr(view, "target_node", None) or self.target_node
        w = _get(view, "weather")
        w = w if isinstance(w, dict) else {}
        clearance = w.get("clearance")
        wind = _num(w.get("wind_shear_ms"))
        risk = _num(_get(view, "node_risk", node))
        debris = _num(_get(view, "node_debris", node))
        trend = _num(_get(view, "debris_trend", node))
        cash = _num(_get(view, "cash"))
        ev = {"tick": tick, "node": node, "clearance": clearance, "wind_shear_ms": wind,
              "max_wind_ms": self.max_wind_ms, "node_risk_pct": risk, "max_risk_pct": self.max_risk_pct,
              "node_debris_t": debris, "debris_trend_t_per_10": trend, "cash": cash}

        unknown = [k for k, v in (("clearance", clearance), ("wind_shear_ms", wind), ("node_risk_pct", risk),
                                  ("debris_trend_t_per_10", trend), ("cash", cash)) if v is None]
        if unknown:
            out.append(Proposal(AGENT, "veto", f"Blocking everything because these values are unknown: "
                                f"{', '.join(unknown)}.", evidence={**ev, "unknown": unknown}, intent="*"))
        if clearance is not None and clearance != "clear":
            out.append(Proposal(AGENT, "veto", f"Launch blocked because weather clearance is '{clearance}', not clear.",
                                evidence={**ev, "next_clear_eta_ticks": w.get("next_clear_eta_ticks")},
                                intent="launch"))
        if wind is not None and wind > self.max_wind_ms:
            out.append(Proposal(AGENT, "veto", f"Launch blocked because wind shear is {wind:.1f} m/s, above the "
                                f"{self.max_wind_ms:.0f} m/s limit.", evidence=ev, intent="launch"))
        if risk is not None and risk > self.max_risk_pct:
            out.append(Proposal(AGENT, "veto", f"Launch blocked because collision risk at {node} is {risk:.1f} percent, "
                                f"above the {self.max_risk_pct:.0f} percent limit.", evidence=ev, intent="launch"))
        if trend is not None and trend > self.trend_rising_t:
            out.append(Proposal(AGENT, "veto", f"Launch blocked because debris at {node} is rising by {trend:.2f} t "
                                f"per 10 ticks.", evidence=ev, intent="launch"))
        return out

    # ------------------------------------------------------------------ rockets in orbit
    def _rocket_scraps(self, view, scrapped: set) -> list[Proposal]:
        out = []
        tick = _get(view, "tick")
        rockets = _get(view, "rockets_in_orbit") or []
        for r in rockets:
            if not isinstance(r, dict) or r.get("scrapped"):
                continue
            aid = _aid(r)
            if not aid:
                continue
            node = r.get("node_id")
            risk = _num(_get(view, "node_risk", node)) if node else None
            debris = _num(_get(view, "node_debris", node)) if node else None
            temp = _num(r.get("bus_temp_k"))
            health = _num(r.get("health"))
            age = _num(r.get("ticks_since_arrival"))
            warns = list(_get(view, "warnings", aid) or []) + list(r.get("warnings") or [])
            hot_warns = [x for x in warns if any(k in str(x).lower() for k in URGENT_WARN)]
            urgent_why = []
            if risk is None:
                urgent_why.append("node risk unknown")
            elif risk >= self.urgent_risk_pct:
                urgent_why.append(f"node risk {risk:.1f} percent")
            if temp is not None and temp >= self.urgent_temp_k:
                urgent_why.append(f"bus temp {temp:.0f} K")
            if hot_warns:
                urgent_why.append("warning " + ", ".join(map(str, hot_warns)))
            ev = {"tick": tick, "assembly_id": aid, "node": node, "node_risk_pct": risk, "node_debris_t": debris,
                  "bus_temp_k": temp, "health": health, "ticks_since_arrival": age, "warnings": warns,
                  "deadline_ticks": self.scrap_within_ticks}

            actions, policy_reason = None, None
            if self.use_policy and _policy_decide is not None:
                try:
                    d = _policy_decide(dict(event="in_orbit", assembly_id=aid, label=r.get("label"), node_id=node,
                                            node_debris_t=debris, node_risk_pct=risk, health=health,
                                            bus_temp_k=temp, warnings=[str(x) for x in warns],
                                            ticks_since_arrival=None if age is None else int(age),
                                            current_tick=tick, cash=_num(_get(view, "cash"))))
                    ev["policy_action"] = d.action
                    ev["policy_urgency"] = d.urgency
                    if any(a.get("kind") == "scrap_assembly" for a in d.actions):
                        actions, policy_reason = d.actions, d.action
                except Exception as e:
                    ev["policy_error"] = str(e)
            if actions is None:
                actions = [_scrap_action(aid)]
            if urgent_why:
                reason = f"Scrap {aid} this tick because of {', '.join(urgent_why)}."
            else:
                left = None if age is None else max(0, self.scrap_within_ticks - int(age))
                reason = (f"Scrap {aid} before it sits {self.scrap_within_ticks} ticks in orbit "
                          f"({'unknown' if left is None else left} ticks left), so it cannot run away and add debris.")
            if policy_reason:
                reason = reason[:-1] + f" (policy picked {policy_reason})."
            ev["urgent"] = bool(urgent_why)
            out.append(Proposal(AGENT, "actions", reason, actions=actions, est_cost_usd=0.0, evidence=ev,
                                intent=f"scrap_{aid}"))
            scrapped.add(aid)
        return out

    # ------------------------------------------------------------------ all crafts: health, parts, warnings
    def _craft_health(self, view, scrapped: set) -> list[Proposal]:
        out = []
        tick = _get(view, "tick")
        for c in _get(view, "assemblies") or []:
            if not isinstance(c, dict) or c.get("scrapped"):
                continue
            aid = _aid(c)
            if not aid or aid in scrapped:
                continue
            health = _num(c.get("health"))
            node = c.get("node_id")
            warns = list(_get(view, "warnings", aid) or []) + list(c.get("warnings") or [])
            ev = {"tick": tick, "assembly_id": aid, "kind": c.get("kind"), "node": node, "health": health,
                  "min_health": self.min_health, "warnings": warns}
            if health is not None and health < self.min_health:
                out.append(Proposal(AGENT, "actions", f"Scrap {aid} because its health is {health:.2f}, below "
                                    f"{self.min_health:.2f}, and a dying craft becomes debris.",
                                    actions=[_scrap_action(aid)], evidence=ev, intent=f"scrap_{aid}"))
                continue
            missing = list(c.get("missing_parts") or [])
            missing += [str(x) for x in warns if any(k in str(x).lower() for k in PART_WARN)]
            if missing:
                inv = _get(view, "inventory", node) if node else None
                inv = inv if isinstance(inv, dict) else {}
                have_av = _num(inv.get("avionics")) or 0.0
                have_parts = _num(inv.get("structural_parts")) or 0.0
                ev2 = {**ev, "missing": missing, "avionics_t_on_hand": have_av, "parts_t_on_hand": have_parts}
                if have_av > 0 and have_parts > 0:
                    out.append(Proposal(AGENT, "actions", f"Repair {aid} because it reports {', '.join(missing)} and "
                                        f"avionics and parts are on hand at {node}.",
                                        actions=[_repair_action(aid)], evidence=ev2, intent=f"repair_{aid}"))
                else:
                    out.append(Proposal(AGENT, "note", f"{aid} needs repair for {', '.join(missing)} but "
                                        f"avionics or parts are missing at {node}.", evidence=ev2,
                                        intent=f"note_repair_{aid}"))
            other = [x for x in warns if str(x) not in missing]
            if other:
                out.append(Proposal(AGENT, "note", f"{aid} reports warnings: {', '.join(map(str, other))}.",
                                    evidence=ev, intent=f"note_warn_{aid}"))
        return out


# ---------------------------------------------------------------------- self-test
if __name__ == "__main__":
    class FakeView:
        def __init__(self, **kw):
            self.tick = kw.get("tick", 100)
            self.cash = kw.get("cash", 50_000.0)
            self.weather = kw.get("weather", {"clearance": "clear", "wind_shear_ms": 10.0,
                                              "next_clear_eta_ticks": 0})
            self._risk = kw.get("risk", {"leo_return": 22.0, "meo_ring": 0.8, "geo_ring": 5.7})
            self._debris = kw.get("debris", {"leo_return": 1.6, "meo_ring": 0.5, "geo_ring": 2.9})
            self._trend = kw.get("trend", {"leo_return": -0.1, "meo_ring": 0.0, "geo_ring": 0.0})
            self.assemblies = kw.get("assemblies", [])
            self.rockets_in_orbit = kw.get("rockets", [])
            self._warn = kw.get("warn", {})
            self._inv = kw.get("inv", {})

        def node_risk(self, n): return self._risk.get(n)
        def node_debris(self, n): return self._debris.get(n)
        def debris_trend(self, n): return self._trend.get(n)
        def warnings(self, a): return self._warn.get(a, [])
        def inventory(self, n): return self._inv.get(n, {})
        def has_autonomy(self, a): return False

    R = Risk()
    fails = 0

    def check(name, cond, props):
        global fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
            for p in props:
                print("   ", p.kind, p.intent, p.reason)
        for p in props:
            assert p.reason and p.reason.count(".") >= 1 and isinstance(p.evidence, dict) and p.evidence, p
            assert "—" not in p.reason and "–" not in p.reason

    def vetoes(ps, intent=None): return [p for p in ps if p.kind == "veto" and (intent is None or p.intent == intent)]
    def acts(ps, kind): return [p for p in ps if p.kind == "actions" and any(a["kind"] == kind for a in p.actions)]

    ps = R.wake(FakeView())
    check("nominal: no veto, no actions", not vetoes(ps) and not acts(ps, "scrap_assembly"), ps)
    ps = R.wake(FakeView(weather={"clearance": "scrub", "wind_shear_ms": 10.0}))
    check("weather scrub vetoes launch", vetoes(ps, "launch") and "scrub" in vetoes(ps)[0].reason, ps)
    ps = R.wake(FakeView(weather={"clearance": "clear", "wind_shear_ms": 31.0}))
    check("wind shear 31 m/s vetoes launch", vetoes(ps, "launch") and vetoes(ps)[0].evidence["wind_shear_ms"] == 31.0, ps)
    ps = R.wake(FakeView(risk={"meo_ring": 24.0}))
    check("target node risk 24 percent vetoes launch", vetoes(ps, "launch"), ps)
    ps = R.wake(FakeView(trend={"meo_ring": 0.8}))
    check("rising debris trend vetoes launch", vetoes(ps, "launch") and "rising" in vetoes(ps)[0].reason, ps)
    ps = R.wake(FakeView(weather={}))
    check("unknown weather vetoes everything", vetoes(ps, "*"), ps)
    ps = R.wake(FakeView(risk={}))
    check("unknown node risk vetoes everything", vetoes(ps, "*"), ps)

    class Broken(FakeView):
        def debris_trend(self, n): raise RuntimeError("db closed")
    ps = R.wake(Broken())
    check("view method error is unknown and vetoes everything", vetoes(ps, "*"), ps)

    rk = {"id": "asm_r1", "label": "lifter_1", "kind": "rocket", "node_id": "leo_return", "health": 0.95,
          "bus_temp_k": 300.0, "ticks_since_arrival": 1}
    ps = R.wake(FakeView(rockets=[rk]))
    sc = acts(ps, "scrap_assembly")
    check("rocket in orbit gets a scrap proposal within 5 ticks", sc and sc[0].intent == "scrap_asm_r1"
          and not sc[0].evidence["urgent"] and "policy_action" in sc[0].evidence, ps)
    ps = R.wake(FakeView(rockets=[dict(rk, node_id="geo_ring")], risk={"geo_ring": 55.0, "meo_ring": 0.8}))
    sc = acts(ps, "scrap_assembly")
    check("node risk 55 percent makes the scrap same tick", sc and sc[0].evidence["urgent"], ps)
    ps = R.wake(FakeView(rockets=[dict(rk, bus_temp_k=350.0)]))
    sc = acts(ps, "scrap_assembly")
    check("bus temp 350 K makes the scrap same tick", sc and sc[0].evidence["urgent"] and "350 K" in sc[0].reason, ps)
    ps = R.wake(FakeView(rockets=[rk], warn={"asm_r1": ["coolant_loop"]}))
    sc = acts(ps, "scrap_assembly")
    check("coolant warning makes the scrap same tick", sc and sc[0].evidence["urgent"], ps)

    sat = {"id": "asm_s1", "label": "beam_1", "kind": "satellite", "node_id": "meo_ring", "health": 0.08}
    ps = R.wake(FakeView(assemblies=[sat]))
    sc = acts(ps, "scrap_assembly")
    check("craft at 0.08 health is scrapped", sc and sc[0].evidence["health"] == 0.08, ps)
    ps = R.wake(FakeView(assemblies=[dict(sat, health=0.7)], warn={"asm_s1": ["avionics_seu"]},
                         inv={"meo_ring": {"avionics": 0.2, "structural_parts": 1.0}}))
    check("avionics fault with parts on hand proposes repair", acts(ps, "repair_assembly"), ps)
    ps = R.wake(FakeView(assemblies=[dict(sat, health=0.7, missing_parts=["avionics"])]))
    nt = [p for p in ps if p.kind == "note" and p.intent == "note_repair_asm_s1"]
    check("missing avionics without stock is flagged in a note", nt and not acts(ps, "repair_assembly"), ps)
    ps = R.wake(FakeView(assemblies=[dict(sat, health=0.7)], warn={"asm_s1": ["cryo_ullage"]}))
    check("other warnings become notes", [p for p in ps if p.kind == "note" and "cryo_ullage" in p.reason], ps)
    ps = R.wake(FakeView(assemblies=[dict(rk)], rockets=[rk]))
    check("rocket listed in both lists is scrapped once", len(acts(ps, "scrap_assembly")) == 1, ps)

    print("ALL PASS" if not fails else f"{fails} FAILED")
    raise SystemExit(1 if fails else 0)
