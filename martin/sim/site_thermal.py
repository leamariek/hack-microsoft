"""Local surrogate of the site thermal bus from /docs/physics section 5 (v18.4).

Implemented as written in the spec:
  Q_rad = P_rad_cap * louver(T) * (T^4 - T_sink^4) / 9.190e9
  louver = clamp((T - 268) / 18, 0.045, 1.0)
  Q_mli = (0.011 + 0.00075 * m_proxy) * (T - T_env)
  8 substeps per 8.64 h tick; ContinuousOrbital nodes average the sunlit duty.
Everything the spec leaves open is marked ASSUMPTION.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "spacerace-docs" / "catalog.json"
TICK_H = 8.64
SUBSTEPS = 8
SB_NORM = 9.190e9

# ASSUMPTION: specific heat ~0.25 kWh/K per tonne of dry mass (aluminium-like, 0.9 kJ/kg K).
HEAT_CAP_KWH_PER_K_PER_T = 0.25
# ASSUMPTION: m_proxy in the MLI term is the assembly's total dry mass in tonnes.
# ASSUMPTION: P_rad_cap is the sum of heat_reject_kw over frame + modules.
# ASSUMPTION: the coolant loop setting only scales the radiator module's share:
#   dual 1.0, single loop 0.6, stowed 0.0; a loop under 120 kPa contributes nothing.
LOOP_SHARE = {"dual": 1.0, "loop_a": 0.6, "loop_b": 0.6, "stowed": 0.0}
LOOP_MIN_KPA = 120.0
# ASSUMPTION: nominal loop pressure 300 kPa.
LOOP_NOMINAL_KPA = 300.0
# ASSUMPTION: module heat scales linearly with duty up to 1.0 and as duty^2 above
# (catalog processes.physics.overdrive_heat_exponent = 2.0). Frame heat is constant.
# ASSUMPTION: by default solar_power_transmitter heat does NOT drop in eclipse
# (conservative); set heat_follows_sun=True to scale it by the sunlit fraction.
# ASSUMPTION: heater_kw is pure heat into the bus; 1.15 x cryocooler_kw per spec.
LOOP_CODES = {0: "stowed", 1: "loop_a", 2: "loop_b", 3: "dual"}


def load_modules() -> dict:
    cat = json.loads(CATALOG.read_text())
    return {m["kind"]: m for m in cat["modules"]}


@dataclass
class Node:
    node_id: str = "leo_return"
    sunlit_frac: float = 0.66
    sink_sun_k: float = 255.0      # midpoint of 245..265 K
    sink_umbra_k: float = 195.0
    env_k: float = 210.0           # catalog ambient_temp_k for leo_return
    solar_flux: float = 0.89
    collision_risk_pct: float = 100.0
    orbital_debris_t: float = 72.6


@dataclass
class SiteThermal:
    frame: str
    modules: list
    node: Node = field(default_factory=Node)
    t_bus: float = 290.0
    heat_follows_sun: bool = False
    loop_a_kpa: float = LOOP_NOMINAL_KPA
    loop_b_kpa: float = LOOP_NOMINAL_KPA
    tick: int = 0

    def __post_init__(self):
        cat = load_modules()
        self.parts = [cat[self.frame]] + [cat[k] for k in self.modules]
        self.mass_t = sum(p["mass_t"] for p in self.parts)
        self.cap_kwh_k = HEAT_CAP_KWH_PER_K_PER_T * self.mass_t
        self.cmd = {"duty_cycle": 1.0, "enabled": True, "heater_kw": 0.0, "coolant_loop": "dual"}
        self.t_min = self.t_bus
        self.t_max = self.t_bus

    # --- model pieces -----------------------------------------------------
    def _loop(self) -> str:
        loop = self.cmd.get("coolant_loop", "dual")
        if isinstance(loop, int):
            loop = LOOP_CODES.get(loop, "dual")
        return loop

    def rad_cap_kw(self) -> float:
        loop = self._loop()
        a_ok = self.loop_a_kpa >= LOOP_MIN_KPA
        b_ok = self.loop_b_kpa >= LOOP_MIN_KPA
        if loop == "dual":
            share = 1.0 if (a_ok and b_ok) else (0.6 if (a_ok or b_ok) else 0.0)
        elif loop == "loop_a":
            share = 0.6 if a_ok else 0.0
        elif loop == "loop_b":
            share = 0.6 if b_ok else 0.0
        else:
            share = 0.0
        total = 0.0
        for p in self.parts:
            total += p["heat_reject_kw"] * (share if p["kind"] == "radiator" else 1.0)
        return total

    def heat_kw(self) -> float:
        duty = float(self.cmd.get("duty_cycle", 1.0)) if self.cmd.get("enabled", True) else 0.0
        scale = duty if duty <= 1.0 else duty ** 2
        q = 0.0
        for p in self.parts:
            if p.get("is_frame"):
                q += p["heat_gen_kw"]
            elif p["kind"] == "solar_power_transmitter":
                sun = self.node.sunlit_frac if self.heat_follows_sun else 1.0
                q += p["heat_gen_kw"] * scale * sun
            else:
                q += p["heat_gen_kw"]
        q += float(self.cmd.get("heater_kw", 0.0))
        q += 1.15 * float(self.cmd.get("cryocooler_kw", 0.0))
        return q

    def sink4(self) -> float:
        f = self.node.sunlit_frac
        return f * self.node.sink_sun_k ** 4 + (1 - f) * self.node.sink_umbra_k ** 4

    def q_rad(self, t: float) -> float:
        louver = min(1.0, max(0.045, (t - 268.0) / 18.0))
        return self.rad_cap_kw() * louver * (t ** 4 - self.sink4()) / SB_NORM

    def q_mli(self, t: float) -> float:
        return (0.011 + 0.00075 * self.mass_t) * (t - self.node.env_k)

    def power(self) -> tuple[float, float]:
        duty = float(self.cmd.get("duty_cycle", 1.0)) if self.cmd.get("enabled", True) else 0.0
        gen = sum(p["power_gen_kw"] for p in self.parts) * self.node.sunlit_frac * self.node.solar_flux
        draw = sum(p["power_draw_kw"] * (duty if p["kind"] == "solar_power_transmitter" else 1.0)
                   for p in self.parts)
        return gen, draw

    # --- interface ----------------------------------------------------------
    def telem(self, overrides: dict | None = None) -> dict:
        gen, draw = self.power()
        t = {
            "tick": self.tick, "node_id": self.node.node_id, "in_transit": False,
            "solar_flux": self.node.solar_flux, "ticks_to_lighting_change": 2,
            "env_temp_k": self.node.env_k, "ambient_temp_k": self.node.env_k,
            "bus_temp_k": self.t_bus, "solar_gen_kw": gen, "nuclear_gen_kw": 0.0,
            "base_draw_kw": draw, "heat_gen_kw": self.heat_kw(),
            "heat_reject_kw": self.q_rad(self.t_bus), "loop_a_kpa": self.loop_a_kpa,
            "loop_b_kpa": self.loop_b_kpa, "coolant_loop_cmd": self._loop(),
            "heater_kw_cmd": self.cmd.get("heater_kw", 0.0), "edac_seu_count": 0,
            "sel_latched": False, "health": 1.0, "flare_active": False, "cme_eta_ticks": -1,
            "in_conjunction": False, "has_active_fault": False,
            "orbital_debris_t": self.node.orbital_debris_t,
            "collision_risk_pct": self.node.collision_risk_pct,
        }
        if overrides:
            t.update(overrides)
        return t

    def advance(self, cmd: dict) -> None:
        """Latch new commands (missing keys keep previous values) and integrate one tick."""
        self.cmd.update({k: v for k, v in cmd.items() if v is not None})
        # ASSUMPTION: each spec substep is split into MICRO explicit-Euler steps for stability
        # (with the assumed thermal mass one 1.08 h Euler step is near the stability limit).
        micro = 12
        dt_h = TICK_H / SUBSTEPS / micro
        for _ in range(SUBSTEPS):
            for _ in range(micro):
                q_net = self.heat_kw() - self.q_rad(self.t_bus) - self.q_mli(self.t_bus)
                self.t_bus += q_net * dt_h / self.cap_kwh_k
            self.t_min = min(self.t_min, self.t_bus)
            self.t_max = max(self.t_max, self.t_bus)
        self.tick += 1

    def equilibrium_k(self, duty: float) -> float:
        """Steady-state bus temperature at a fixed duty (bisection), or inf if none below 600 K."""
        saved = dict(self.cmd)
        self.cmd.update({"duty_cycle": duty, "enabled": duty > 0, "heater_kw": 0.0})
        lo, hi = 150.0, 600.0
        f = lambda t: self.heat_kw() - self.q_rad(t) - self.q_mli(t)
        if f(hi) > 0:
            self.cmd = saved
            return float("inf")
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            if f(mid) > 0:
                lo = mid
            else:
                hi = mid
        self.cmd = saved
        return 0.5 * (lo + hi)


def run_program(step_site, sim: SiteThermal, ticks: int, overrides_fn=None, mem=None):
    """Drive step_site against the surrogate. overrides_fn(tick) -> dict of telem overrides."""
    mem = {} if mem is None else mem
    history = []
    for _ in range(ticks):
        ov = overrides_fn(sim.tick) if overrides_fn else None
        tel = sim.telem(ov)
        cmd = step_site(tel, mem)
        sim.advance(cmd)
        history.append((sim.tick, sim.t_bus, dict(cmd)))
    return history, mem
