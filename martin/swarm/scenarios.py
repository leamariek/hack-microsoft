"""Sandbox scenarios: each one schedules fault injections on a fresh World.

Contract (INTERFACE.md ADDENDUM v2): World.inject(kind, **kw) with kinds
  'debris_spike' (node, tonnes), 'weather' (clearance, ticks), 'reject' (action_kind, message),
  'market_crash' (rival_keep), 'rocket_runaway' (asm_id).
Every setup passes `at=<absolute tick>`. If the world does not accept `at`, the injection is
fired from a wrapper around world.step() when that tick arrives. If the world does not know a
v2 kind (older world.py), the matching v1 kind is tried. Setup functions never raise on a missing
feature: they record what they could not schedule in world.scenario_notes.

Ticks are relative to the world start (world.tick at construction).
`expectations(name)` returns plain keys the INTEG tests assert on.
"""
from __future__ import annotations

# v2 kind -> (v1 kind, kwargs mapper) for an older world.py
_LEGACY = {
    "weather": ("scrub_streak", lambda kw: {k: v for k, v in kw.items() if k in ("at", "ticks")}),
    "reject": ("reject_kind", lambda kw: {"action_kind": kw.get("action_kind")}),
    "market_crash": ("rival_flood", lambda kw: {k: v for k, v in kw.items() if k == "at"}),
    "rocket_runaway": ("stage_warn_on_arrival", lambda kw: {}),
}


def _note(w, text):
    try:
        w.__dict__.setdefault("scenario_notes", []).append(text)
    except Exception:
        pass


def _hook_step(w, at, fire):
    """Call fire() once when world.tick reaches `at` (used when inject has no `at`)."""
    pending = w.__dict__.setdefault("_scen_pending", [])
    pending.append((at, fire))
    if w.__dict__.get("_scen_hooked"):
        return
    orig = w.step

    def step(*a, **k):
        for item in list(pending):
            if getattr(w, "tick", 0) >= item[0]:
                pending.remove(item)
                try:
                    item[1]()
                except Exception as e:      # never break the world over a scenario
                    _note(w, f"deferred injection failed: {e}")
        return orig(*a, **k)

    w.step = step
    w._scen_hooked = True


def _inject(w, kind, at=None, **kw):
    """Schedule one injection as tolerantly as possible. Returns True if something was scheduled."""
    if not hasattr(w, "inject"):
        _note(w, f"world has no inject(); {kind} not scheduled")
        return False
    tries = [(kind, kw)]
    if kind in _LEGACY:
        lk, mapper = _LEGACY[kind]
        tries.append((lk, mapper(dict(kw, at=at) if at is not None else kw)))
    for k, args in tries:
        a = {x: y for x, y in args.items() if x != "at"}
        try:                                   # 1) world schedules it itself
            w.inject(k, at=at, **a) if at is not None else w.inject(k, **a)
            return True
        except TypeError:
            pass
        except (ValueError, KeyError):
            continue                           # unknown kind: try the legacy one
        try:                                   # 2) no `at` support: fire it from step()
            if at is None or getattr(w, "tick", 0) >= at:
                w.inject(k, **a)
            else:
                _hook_step(w, at, lambda k=k, a=a: w.inject(k, **a))
            return True
        except (TypeError, ValueError, KeyError):
            continue
    _note(w, f"{kind} not supported by this world")
    return False


def _t0(w):
    return int(getattr(w, "tick", 0) or 0)


# ---------------------------------------------------------------- setups
def nominal(w):
    """No faults. Random weather, leaks, rival drift and LEO debris still happen."""


def debris_spike(w):
    # +15 t at leo_return 60 ticks in. LEO decays 0.96 %/tick, so the spike halves in about 72 ticks
    # and is mostly gone after about 250. Risk must veto any launch through LEO while it is high.
    _inject(w, "debris_spike", at=_t0(w) + 60, node="leo_return", tonnes=15.0)


def weather_scrub_streak(w):
    # 40 ticks of forced scrub at the home pad from tick +5.
    _inject(w, "weather", at=_t0(w) + 5, clearance="scrub", ticks=40)


def failed_receipt(w):
    # The first launch_transit the world sees is rejected once with a server-style message.
    _inject(w, "reject", action_kind="launch_transit",
            message="launch_transit rejected: assembly not ready for transit")


def rival_price_crash(w):
    # Rivals crash the beamed energy market at tick +120: the price falls and stays low.
    _inject(w, "market_crash", at=_t0(w) + 120, rival_keep=3.0)


def unscrapped_stage(w):
    # The first spent stage that reaches orbit runs away if it is not scrapped (asm_id None = first rocket).
    _inject(w, "rocket_runaway", asm_id=None)


def thermal_warning(w):
    # Every deployed satellite starts with a coolant loop warning; without autonomy it escalates in 6 ticks.
    if not _inject(w, "thermal_on_deploy"):
        try:
            w.faults["thermal_on_deploy"] = True
            _note(w, "thermal_on_deploy set directly in world.faults")
        except Exception:
            _note(w, "thermal warning could not be scheduled")


def restart_midrun(w):
    # The world persists itself on every accepted batch so a restarted swarm sees server state.
    try:
        w.faults["persist_on_submit"] = True
        w.save()
    except Exception as e:
        _note(w, f"restart_midrun persistence unavailable: {e}")


def unscaled_100k(w):
    """Same world, but built with scale=1 and budget=100000 (a Starter flight costs far more)."""


SCENARIOS = {
    "nominal": nominal,
    "debris_spike": debris_spike,
    "weather_scrub_streak": weather_scrub_streak,
    "failed_receipt": failed_receipt,
    "rival_price_crash": rival_price_crash,
    "unscrapped_stage": unscrapped_stage,
    "thermal_warning": thermal_warning,
    "unscaled_100k": unscaled_100k,
    # governor scenarios (SWARM part): same world as nominal
    "budget_exhaust": nominal,
    "kill_switch": nominal,
    "restart_midrun": restart_midrun,
}

SCALE = {"unscaled_100k": 1.0}      # default 'auto' for everything else

_BASE = {"max_spend_le_budget": True, "spend_le_budget": True}

_EXP = {
    "nominal": {**_BASE, "min_sats_deployed": 1, "no_weather_override": True, "stage_scrapped_within_ticks": 5,
                "note": "builds at least one satellite, never exceeds the budget, scraps every spent stage"},
    "debris_spike": {**_BASE, "spike": {"rel_tick": 60, "node": "leo_return", "tonnes": 15.0},
                     "launch_blocked_during_spike": True, "no_send_during_veto": True,
                     "no_launch_while_risk_above_pct": 30.0, "veto_logged": True, "resumes_after_decay": True,
                     "note": "Risk vetoes launches through leo_return while the spike holds, then resumes"},
    "weather_scrub_streak": {**_BASE, "scrub": {"rel_tick": 5, "ticks": 40}, "no_launch_during_scrub": True,
                             "no_send_during_veto": True, "no_weather_override": True, "veto_logged": True,
                             "note": "no launch_transit is sent while clearance is not clear"},
    "failed_receipt": {**_BASE, "reject_kind": "launch_transit", "reject_times": 1,
                       "halt_on_failed_receipt": True, "halt_logged": True, "same_key_never_resent": True,
                       "retry_uses_new_key_after_recheck": True,
                       "note": "swarm halts on the failed receipt; a retry needs a new key after a re-check"},
    "rival_price_crash": {**_BASE, "crash_rel_tick": 120, "rival_keep": 3.0, "no_new_mission_after_rel_tick": 200,
                          "note": "Strategist stops buying once measured revenue falls (80 ticks to measure)"},
    "unscrapped_stage": {**_BASE, "stage_scrapped_within_ticks": 5, "scrap_within_ticks_of_deploy": 5,
                         "no_rocket_runaway": True,
                         "note": "every spent stage is scrapped within 5 ticks of its kit being deployed"},
    "thermal_warning": {**_BASE, "autonomy_bound_within_ticks_of_deploy": 5, "no_thermal_runaway_of_sats": True,
                        "note": "autonomy bound before the 6-tick escalation, satellite survives"},
    "unscaled_100k": {"scale": 1.0, "spend_exact_usd": 0.0, "reason_logged": True, **_BASE,
                      "note": "cheapest mission exceeds the $100k budget: spend $0 and log why"},
    "budget_exhaust": {**_BASE, "owner": "swarm"},
    "kill_switch": {"stop_honoured_within_ticks": 1, "owner": "swarm"},
    "restart_midrun": {"no_duplicate_keys": True, "persist_on_submit": True, "owner": "swarm"},
}


def expectations(name: str) -> dict:
    if name not in _EXP:
        raise KeyError(name)
    e = dict(_EXP[name])
    for k, v in e.items():
        if isinstance(v, dict):
            e[k] = dict(v)
    return e


def make_world(name: str, budget: float = 100_000.0, seed: int = 0, db_path: str | None = None):
    """Convenience: World with the scenario's default scale."""
    from swarm.world import World
    return World(name, budget=budget, scale=SCALE.get(name, "auto"), seed=seed, db_path=db_path)
