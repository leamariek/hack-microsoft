"""Calibrated business model of a Star Fleet satellite (see autopilot/calibrate.py for the data).

Tags in comments and in `ASSUMPTIONS`: MEASURED (our stream / market / debris files),
BRIEF (given to us, not in any file), ASSUMED (modelling choice; tested in the sensitivity table).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from . import calibrate

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "spacerace-docs" / "catalog.json"

MATCH_END_TICK = 10_080
PAD_MULT = 0.93                     # MEASURED: kit price = sum(import_cost) * 0.93 at our pad
ELASTICITY = 0.65                   # MEASURED: reproduces every recorded clearing price to < 0.01 %
ACTIVE_NEV_MULT = 1.10              # physics.md s6
WRECK_NEV_MULT = 0.05
ROCKET_BLUEPRINT = "bp_starter_lifter_mk1"
PAYLOAD_LIMIT_T = 13.5              # BRIEF/MEASURED: 13.2 t flown twice, fuel 9.4 t left
SECTOR_BASE = {"beamed_energy": 480.0, "orbital_compute": 620.0}


@dataclass(frozen=True)
class Orbit:
    node_id: str
    coupling: float          # physics.md s5 power coupling
    sunlit: float            # physics.md s5 sunlit duty
    debris_t: float          # MEASURED now (live catalog GET)
    risk_pct: float          # MEASURED now
    debris_drag: float       # MEASURED: exponential decay of debris tonnage per tick
    debris_inflow_t: float   # ASSUMED: rival debris added per tick (t)
    rival_shatter_rate: float  # ASSUMED: rival wreck events per tick in this orbit (each +8..13 t)
    reachable_now: bool      # our Starter Lifter reaches leo_return only


@dataclass(frozen=True)
class SatType:
    name: str
    blueprint: str
    modules: tuple
    transmitters: int
    clusters: int
    mass_t: float
    import_usd: float
    single_loop_bus_k: float      # sim/site_thermal.py equilibrium at MEO, duty 1, loop A dead
    no_radiator_bus_k: float      # both loops dead
    earns: bool = True

    @property
    def kit_usd(self) -> float:
        return self.import_usd * PAD_MULT

    @property
    def thermal_margin_k(self) -> float:
        return 345.0 - self.single_loop_bus_k          # 345 K = start of thermal throttle

    @property
    def survives_radiator_loss(self) -> bool:
        return self.no_radiator_bus_k < 395.0          # 395 K = runaway (health -28 %/tick)


@lru_cache(maxsize=1)
def modules() -> dict:
    return {m["kind"]: m for m in json.loads(CATALOG.read_text())["modules"]}


def _sat(name, blueprint, mods, tx, cl, earns=True) -> SatType:
    from sim.site_thermal import Node, SiteThermal
    m = modules()
    parts = ["frame_orbital"] + list(mods)
    mass = sum(m[k]["mass_t"] for k in parts)
    usd = sum(m[k]["import_cost"] for k in parts)
    meo = Node("meo_ring", 0.86, 188.0, 165.0, 196.0, 0.97, 1.3, 0.74)
    s = SiteThermal("frame_orbital", list(mods), node=meo)
    s.cmd["coolant_loop"] = "loop_b"
    one = s.equilibrium_k(1.0)
    s.cmd["coolant_loop"] = "stowed"
    none = s.equilibrium_k(1.0)
    return SatType(name, blueprint, tuple(mods), tx, cl, round(mass, 2), usd, round(one, 1), round(none, 1), earns)


@lru_cache(maxsize=1)
def sat_types() -> dict[str, SatType]:
    T, R, A, C, B = "solar_power_transmitter", "radiator", "solar_array", "compute_cluster", "battery_bank"
    types = [
        _sat("beam1", "beam_sat_1t", (T, R), 1, 0),                       # MEASURED kit $103,230 / 7.8 t
        _sat("beam2", "powersat_mk1", (T, T, R), 2, 0),                   # missions/powersat_blueprint.json
        _sat("beam2r", "powersat_mk1r", (T, T, R, R), 2, 0),
        _sat("beam3", "powersat_mk3", (T, T, T, R, R), 3, 0),             # 16.4 t: needs a bigger stage
        _sat("compute1", "compute_sat_mk1", (C, A, A, A, R, R, B), 0, 1),  # reverse-engineered: $172,050 / 11.95 t
        _sat("mixed", "mixed_sat_mk1", (C, T, A, A, R, R), 1, 1),         # reverse-engineered: $206,460 / 12.9 t
        _sat("tender", "repair_tender_mk1", ("fabricator", A, B), 0, 0, earns=False),  # kit $101,370 MEASURED
    ]
    return {t.name: t for t in types}


TENDER_KIT_USD = 101_370.0          # MEASURED (the module list above is a guess; price is from the receipt)
TENDER_MASS_T = 9.2


@lru_cache(maxsize=1)
def cal() -> dict:
    return calibrate.load()


def _live_node(node_id: str) -> tuple[float, float]:
    pts = cal()["debris_points"].get(node_id, [])
    if not pts:
        return 0.0, 0.0
    last = [p for p in pts if p[3] != "brief"][-1]
    return float(last[1]), float(last[2])


@lru_cache(maxsize=1)
def orbits() -> dict[str, Orbit]:
    drag = cal()["debris_drag_per_tick"]
    out = {}
    for nid, coup, sun, inflow, shat, reach in (
            ("leo_return", 0.62, 0.66, 0.30, 1 / 150, True),     # LEO: ~0.3 t/tick rival inflow (1132..1680 rise net of drag)
            ("meo_ring", 0.88, 0.86, 0.0005, 1 / 20000, False),   # MEO/GEO debris has FALLEN since 536: no rival
            ("geo_ring", 1.00, 0.975, 0.0005, 1 / 20000, False)):  # breakups seen there yet
        d, r = _live_node(nid)
        out[nid] = Orbit(nid, coup, sun, d, r, float(drag.get(nid) or 0.001), inflow, shat, reach)
    return out


@dataclass
class Delivery:
    """Pluggable delivery to the target orbit (design/ will set the real numbers)."""
    name: str = "lifter_leo"
    available: bool = True
    cost_mult: float = 1.0          # x the measured LEO flight cost (rocket + propellant)
    success_p: float = 1.0          # MEASURED 6 of 6 to LEO; transfer stage ASSUMED
    payload_t: float = PAYLOAD_LIMIT_T
    lead_ticks: int = 20            # MEASURED: build to orbit 6..25 ticks, plus deploy
    flight_abs_usd: float | None = None   # absolute cost per flight (overrides cost_mult)
    min_gap_ticks: int = 15         # M3: good MEO departure only every 16 ticks (design/README.md)
    spare_cargo_t: float = 0.0      # payload left for repair spares on each satellite flight

    def flight_usd(self) -> float:
        if self.flight_abs_usd is not None:
            return float(self.flight_abs_usd)
        c = cal()["costs"]
        return (c["rocket_build_usd"] + c["propellant_fill_usd"]) * self.cost_mult


DELIVERY_PRESETS = {
    "leo_lifter": Delivery("leo_lifter", True, 1.0, 1.0),
    "meo_none": Delivery("meo_none", False, 1.0, 0.0),
    "meo_tug_1.5x": Delivery("meo_tug_1.5x", True, 1.5, 0.90),
    "meo_tug_2x": Delivery("meo_tug_2x", True, 2.0, 0.90),
    "meo_tug_3x": Delivery("meo_tug_3x", True, 3.0, 0.90),
    "meo_tug_2x_p85": Delivery("meo_tug_2x_p85", True, 2.0, 0.85),
    "meo_tug_2x_p95": Delivery("meo_tug_2x_p95", True, 2.0, 0.95),
}
# design/README.md (2026-12-12): M3 three-stage rocket, build UNKNOWN (guess ~$360k) + fuel $223k
# = ~$583k per flight, max 10.1 t to meo_ring, one satellite per flight, success ASSUMED 0.85
# (two untested steps: orbital transfer of a launcher, 3-stage staging).
for _n, _c, _p in (("meo_m3", 583_000, 0.85), ("meo_m3_p95", 583_000, 0.95), ("meo_m3_p70", 583_000, 0.70),
                   ("meo_m3_750k", 750_000, 0.85), ("meo_m3_1m", 1_000_000, 0.85)):
    DELIVERY_PRESETS[_n] = Delivery(_n, True, 0.0, _p, 10.1, 20, _c, 16)
DELIVERY_PRESETS["geo_m3"] = Delivery("geo_m3", True, 0.0, 0.85, 11.8, 20, 583_000, 16)   # README footnote: GEO 4.88 km/s, 11.8 t
DEFAULT_PRESET = "meo_m3"
M3_TEST_FLIGHT_USD = 583_000.0      # empty first flight if the free probe is inconclusive

# Start state (coordinator, 2026-12-12): fleet gone, cash $3,148,144 at tick 1917. Our stream.db
# shows $3,147,333.56 at tick 1963 and 0 assemblies; sim_start() uses the newest of the two.
START_TICK, START_CASH = 1917, 3_148_144.0


def sim_start() -> tuple[int, float]:
    n = cal()["now"]
    if n.get("tick", 0) > START_TICK and not n.get("alive"):
        return int(n["tick"]), float(n["cash"])
    return START_TICK, START_CASH


def design_preset() -> Delivery | None:
    """If design/README.md publishes `delivery_cost_mult` / `delivery_success_p` / `delivery_payload_t`
    lines, build a preset from them. Returns None when the file or the numbers are missing."""
    import re
    p = ROOT / "design" / "README.md"
    if not p.exists():
        return None
    txt = p.read_text()
    def num(key):
        m = re.search(rf"{key}\s*[:=]\s*([\d.]+)", txt)
        return float(m.group(1)) if m else None
    cm, sp, pl = num("delivery_cost_mult"), num("delivery_success_p"), num("delivery_payload_t")
    if cm is None or sp is None:
        return None
    return Delivery("design_readme", True, cm, sp, pl or PAYLOAD_LIMIT_T)


@dataclass
class Params:
    """Everything the Monte Carlo draws from. Defaults = base case."""
    # revenue: MEASURED in LEO, scaled to other orbits by coupling x sunlit (ASSUMED scaling)
    q_tx_leo: float = 0.0           # MWh per transmitter per tick at leo_return
    q_tx_band: tuple = (0.0, 0.0)
    q_cl_leo: float = 0.0           # PFLOP-tick per cluster per tick at leo_return
    # rivals (beamed_energy): supply MWh/tick now and linear growth per tick (fit 536..1743)
    rival_supply_be: float = 9.74
    rival_growth_be: float = 0.036
    rival_supply_oc: float = 187.8
    rival_growth_oc: float = 0.10
    cap_be: float = 123.3
    cap_oc: float = 96.8
    cap_growth: float = 0.0045       # MEASURED demand cap drift per tick
    crash_rate: float = 1 / 1500     # ASSUMED from one observed Kessler crash of rival supply (45.3 -> 9.7)
    crash_keep: tuple = (0.2, 0.7)
    rival_cap_mult: float = 3.0      # rival supply saturates at 3 x demand cap
    # decay: MEASURED LEO fit rate = floor + c * debris_t ; heavy tail per run (ASSUMED)
    wear_floor: float = 5.5e-05
    wear_c_per_t: float = 1.25e-4
    wear_sigma: float = 0.5
    wear_tail_p: float = 0.10
    wear_tail_mult: float = 3.0
    wear_scale: float = 1.0          # sensitivity knob
    # failures
    leak_rate: float = 0.020         # MEASURED coolant-loop fault events per craft-tick (LEO)
    p_kill_leak_auto: float = 0.001  # ASSUMED (0 of 41 events killed an autonomous craft; 3/41 is the 95 % bound)
    p_kill_leak_noauto: float = 0.5  # MEASURED-ish: both lifters without autonomy died
    collision_k: float = 5e-6        # ASSUMED per tick per risk-% (0 of 2371 controlled craft-ticks destroyed)
    shatter_t: tuple = (8.2, 13.4)   # MEASURED debris per shatter
    rival_shatter_mult: float = 1.0  # sensitivity: rivals crowd into our orbit
    wreck_scrapped_p: float = 0.8    # ASSUMED: autopilot scraps a dead craft before it shatters (design/README says scrap wrecks)
    delivery_fail_debris_p: float = 0.25  # ASSUMED: a failed M3 leaves debris in the target orbit
    health_duty_knee: float = 0.40   # MEASURED: duty fell to 0.67..0.80 below 40 % health
    # operations
    retire_health: float = 0.12      # scrap before the craft becomes an uncontrolled wreck (lesson)
    repair_usd_per_pct: float = 450.0  # MEASURED-ish: ~0.05 t parts ($3.6k/t) + ~0.009 t avionics ($30k/t) per point
    tender_spares_pts: float = 100.0   # ASSUMED: 0.9 t spare avionics/parts on the tender flight (9.2 + 0.9 <= 10.1 t)
    spares_pts_per_t: float = 17.0     # ASSUMED: health points per t of mixed spares (0.059 t per point)
    repair_threshold: float = 0.85
    autonomy: bool = True
    tender_needs_avionics: bool = True
    # money
    credit_fee: float = 0.02
    credit_interest: float = 0.00015
    nev_kit_value: bool = True       # ASSUMED: active craft appraised at kit price x health

    @classmethod
    def calibrated(cls, **over) -> "Params":
        c = cal()
        r = c["revenue"]
        p = cls()
        p.q_tx_leo = r["power"]["q_mid"]
        p.q_tx_band = (r["power"]["q_lo"] * 0.9, r["power"]["q_hi"] * 1.1)
        p.q_cl_leo = r["compute"]["q_mid"]
        p.wear_floor = c["physics"]["base_wear_per_tick"]
        p.wear_c_per_t = c["decay_fit"]["c_per_t"]
        p.leak_rate = c["failures"]["coolant_leak_rate_per_craft_tick"]
        mp = c["market_points"]
        be, oc = mp["beamed_energy"][-1], mp["orbital_compute"][-1]
        p.rival_supply_be, p.cap_be = be[1], be[2]
        p.rival_supply_oc, p.cap_oc = oc[1], oc[2]
        for k, v in over.items():
            setattr(p, k, v)
        return p


def orbit_factor(orbit: Orbit) -> float:
    lo = orbits()["leo_return"]
    return (orbit.coupling * orbit.sunlit) / (lo.coupling * lo.sunlit)


def q_per_tick(sat: SatType, orbit: Orbit, p: Params) -> tuple[float, float]:
    """(MWh beamed, PFLOP-tick) per tick at full health in this orbit."""
    f = orbit_factor(orbit)
    cl_f = orbit.sunlit / orbits()["leo_return"].sunlit       # compute scales with sunlight only (ASSUMED)
    return sat.transmitters * p.q_tx_leo * f, sat.clusters * p.q_cl_leo * cl_f


def price(sector: str, supply: float, cap: float) -> float:
    return SECTOR_BASE[sector] / (1.0 + ELASTICITY * supply / cap)


# collision risk % per tonne of debris (MEASURED anchors: leo_return ~4, meo_ring ~1.71, geo_ring ~1.57)
RISK_PER_T = {"leo_return": 4.0, "meo_ring": 1.71, "geo_ring": 1.57}


def decay_rate(debris_t, p: Params, orbit_id: str = "leo_return"):
    """Wear per tick. The LEO fit (per tonne) is scaled to other orbits by their risk per tonne
    (a bigger shell spreads the same tonnage thinner). ASSUMED scaling, MEASURED inputs."""
    c = p.wear_c_per_t * RISK_PER_T.get(orbit_id, 4.0) / RISK_PER_T["leo_return"]
    return (p.wear_floor + c * debris_t) * p.wear_scale


ASSUMPTIONS = [
    ("MEASURED", "Price P = base / (1 + 0.65 Q_world / Q_cap) reproduces all 6 recorded clearing prices (ticks 536, 1743, 1825) to < 0.01 %."),
    ("MEASURED", "Kit price = sum of module import costs x 0.93 (beam_sat_1t: $111,000 x 0.93 = $103,230)."),
    ("MEASURED", "LEO flight = rocket $185,153 + propellant fill ~$106,030 (5 fills) = ~$291,183; 6 of 6 flights reached orbit."),
    ("MEASURED", "One transmitter in leo_return sold ~0.90 MWh per tick (windows 1100..1300 and 1330..1590); one compute cluster ~1.86 PFLOP-tick per tick (1.64..2.24)."),
    ("MEASURED", "LEO wear = 5.5e-5 + c x debris tonnes, c fit from our health history against interpolated leo_return debris (R2 ~0.58)."),
    ("MEASURED", "Debris tonnage falls by itself: ~0.96 %/tick at leo_return, ~0.10 %/tick at meo_ring, ~0.05 %/tick at geo_ring (anchor points 536, 1044, 1132, 1825)."),
    ("MEASURED", "Coolant-loop fault events: 48 in 2,371 craft-ticks in LEO; none killed a craft with site autonomy bound; both lifters left without autonomy reached thermal runaway and shattered (+13.4 t, +13.3 t)."),
    ("MEASURED", "No controlled craft was destroyed by a collision (12 conjunctions dodged). Every shatter was an uncontrolled craft at health <= 5 % or a dead lifter."),
    ("BRIEF", "World supply at tick 782 (beamed 6.05, compute 36.3) and leo_return debris 87 t at tick 1743 are not in any file here."),
    ("ASSUMED", "Output scales from LEO to MEO/GEO by coupling x sunlit duty: MEO x1.85, GEO x2.38 (power); compute by sunlit only."),
    ("ASSUMED", "MEO/GEO wear uses the LEO debris fit scaled by risk per tonne (MEO x0.43, GEO x0.39) at their own tonnage (MEO 0.74 t, GEO 3.5 t now): MEO ~9.4e-5 per tick today; lognormal spread sigma 0.5 and a 10 % chance per run of 3x wear."),
    ("ASSUMED", "A craft killed by a fault is scrapped by the autopilot before it shatters 80 % of the time; otherwise it adds 8 to 13 t of debris to the orbit. A failed M3 flight leaves debris in the target orbit 25 % of the time."),
    ("ASSUMED", "Rival beamed supply regrows linearly at 0.036 MWh/tick per tick (the 536..1743 average) from today's 9.74, saturating at 3x demand cap, with Kessler crashes about once per 1,500 ticks that keep 20..70 % of it."),
    ("ASSUMED", "Active craft are appraised at kit price x health for NEV (x1.10); wrecks at 0.05x. The server's appraisal rule is not published."),
    ("ASSUMED", "A repair tender in the same orbit restores satellites below 85 % at ~$450 per health point, limited by spares flown up (0.9 t with the tender, the payload margin of each later flight)."),
    ("DESIGN", "MEO delivery = M3 three-stage rocket from design/README.md: ~$583k per flight (build cost unknown, guessed), 10.1 t max, one satellite per flight, a good departure every 16 ticks; success 0.85 ASSUMED."),
    ("ASSUMED", "Craft are scrapped at 12 % health so they never become uncontrolled wrecks (the cascade we caused in LEO)."),
    ("ASSUMED", "Delivery beyond LEO is a parameter set (cost multiple of the LEO flight, success probability, payload). No such vehicle exists yet."),
]


def table_types(orbit_id: str = "meo_ring") -> list[dict]:
    p = Params.calibrated()
    o = orbits()[orbit_id]
    out = []
    for t in sat_types().values():
        mwh, pf = q_per_tick(t, o, p)
        out.append(dict(asdict(t), kit_usd=t.kit_usd, mwh_per_tick=mwh, pflop_per_tick=pf,
                        thermal_margin_k=t.thermal_margin_k, survives_radiator_loss=t.survives_radiator_loss))
    return out
