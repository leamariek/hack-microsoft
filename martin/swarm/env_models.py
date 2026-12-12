"""Environment models for the sandbox world: launch weather, sector market, Earth spot cost.

Weather: a 3-state Markov chain (clear, caution, scrub) fit from the real home_weather history in
data/stream.db (opened read-only). If the db is missing or has too few rows, FALLBACK_MATRIX is used.
Market: price = base / (1 + 0.65 * Q / cap), rival supply grows linearly and crashes at random,
all constants from autopilot/model.py Params.
spot_cost: Earth spot price with a linear AMM impact (k = 0.00026 per tonne) for chemicals.
"""
from __future__ import annotations

import json
import os
import random
import sqlite3

STATES = ("clear", "caution", "scrub")
DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "stream.db")

# Documented fallback: mostly clear, short caution spells, rare scrubs that clear within a few ticks.
FALLBACK_MATRIX = {
    "clear":   {"clear": 0.92, "caution": 0.06, "scrub": 0.02},
    "caution": {"clear": 0.30, "caution": 0.60, "scrub": 0.10},
    "scrub":   {"clear": 0.10, "caution": 0.30, "scrub": 0.60},
}
# Fallback per-state ranges for the numeric fields (wind m/s, cloud 0..1, lightning 0..1).
FALLBACK_RANGES = {
    "clear":   {"wind_shear_ms": (5.0, 22.0), "cloud_cover": (0.0, 0.4), "lightning_risk": (0.0, 0.2)},
    "caution": {"wind_shear_ms": (18.0, 30.0), "cloud_cover": (0.3, 0.7), "lightning_risk": (0.15, 0.4)},
    "scrub":   {"wind_shear_ms": (25.0, 45.0), "cloud_cover": (0.6, 1.0), "lightning_risk": (0.35, 0.9)},
}
MIN_ROWS = 50


def _load_weather_history(db_path: str = DB_PATH) -> list[dict]:
    if not os.path.exists(db_path):
        return []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT tick, data FROM packets WHERE kind='telemetry_pulse' ORDER BY tick, seq").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out, seen = [], set()
    for tick, data in rows:
        try:
            w = json.loads(data).get("home_weather") or {}
        except (ValueError, TypeError, AttributeError):
            continue
        if w.get("clearance") in STATES and tick not in seen:
            seen.add(tick)
            out.append({"tick": tick, **w})
    return out


def fit_weather(db_path: str = DB_PATH) -> tuple[dict, dict, str]:
    """Returns (transition matrix, per-state numeric ranges, source label)."""
    hist = _load_weather_history(db_path)
    if len(hist) < MIN_ROWS:
        return FALLBACK_MATRIX, FALLBACK_RANGES, "fallback"
    counts = {a: {b: 1.0 for b in STATES} for a in STATES}   # Laplace smoothing keeps every move possible
    for prev, cur in zip(hist, hist[1:]):
        if cur["tick"] - prev["tick"] == 1:
            counts[prev["clearance"]][cur["clearance"]] += 1
    matrix = {a: {b: counts[a][b] / sum(counts[a].values()) for b in STATES} for a in STATES}
    ranges = {}
    for s in STATES:
        rows = [h for h in hist if h["clearance"] == s]
        if len(rows) < 3:
            ranges[s] = FALLBACK_RANGES[s]
            continue
        ranges[s] = {}
        for k in ("wind_shear_ms", "cloud_cover", "lightning_risk"):
            vals = sorted(float(r[k]) for r in rows if isinstance(r.get(k), (int, float)))
            if len(vals) < 3:
                ranges[s][k] = FALLBACK_RANGES[s][k]
            else:
                ranges[s][k] = (vals[int(0.05 * (len(vals) - 1))], vals[int(0.95 * (len(vals) - 1))])
    return matrix, ranges, f"fit:{len(hist)}"


class Weather:
    def __init__(self, seed: int = 0, db_path: str = DB_PATH):
        self.rng = random.Random(seed)
        self.matrix, self.ranges, self.source = fit_weather(db_path)
        self.state = "clear"
        self._forced: list = []   # [clearance, ticks_left]

    def force(self, clearance: str, ticks: int) -> None:
        if clearance not in STATES:
            raise ValueError(f"unknown clearance {clearance!r}")
        self._forced = [clearance, int(ticks)]

    def _eta_clear(self) -> int:
        if self._forced and self._forced[1] > 0 and self._forced[0] != "clear":
            return self._forced[1]
        if self.state == "clear":
            return 0
        p = self.matrix[self.state]["clear"]
        return max(1, round(1.0 / max(p, 1e-6)))

    def step(self) -> dict:
        if self._forced and self._forced[1] > 0:
            self.state = self._forced[0]
            self._forced[1] -= 1
            if self._forced[1] <= 0:
                self._forced = []
        else:
            r, acc = self.rng.random(), 0.0
            for b in STATES:
                acc += self.matrix[self.state][b]
                if r <= acc:
                    self.state = b
                    break
        rg = self.ranges[self.state]
        return {
            "clearance": self.state,
            "wind_shear_ms": self.rng.uniform(*rg["wind_shear_ms"]),
            "cloud_cover": self.rng.uniform(*rg["cloud_cover"]),
            "lightning_risk": self.rng.uniform(*rg["lightning_risk"]),
            "next_clear_eta_ticks": self._eta_clear(),
        }


# Market constants, mirrored from autopilot/model.py (imported when available).
SECTOR_BASE = {"beamed_energy": 480.0, "orbital_compute": 620.0}
ELASTICITY = 0.65
try:
    from autopilot.model import Params as _Params, SECTOR_BASE as _SB, ELASTICITY as _EL
    _P = _Params()
    SECTOR_BASE, ELASTICITY = dict(_SB), float(_EL)
except Exception:   # model import is optional; constants above are the same values
    _P = None


def _p(name, default):
    return getattr(_P, name, default) if _P is not None else default


class Market:
    SECTORS = ("beamed_energy", "orbital_compute")
    P2P_P = 0.05                     # chance per tick that a scrap buyer shows up
    P2P_PRICE = {"scrap_metals": (400.0, 900.0), "structural_parts": (1800.0, 3200.0)}  # USD per tonne at scale 1

    def __init__(self, seed: int = 0, scale: float = 1.0):
        self.rng = random.Random(seed + 7919)
        self.scale = float(scale)
        self.rival = {"beamed_energy": _p("rival_supply_be", 9.74), "orbital_compute": _p("rival_supply_oc", 187.8)}
        self.growth = {"beamed_energy": _p("rival_growth_be", 0.036), "orbital_compute": _p("rival_growth_oc", 0.10)}
        self._cap = {"beamed_energy": _p("cap_be", 123.3), "orbital_compute": _p("cap_oc", 96.8)}
        self.cap_growth = _p("cap_growth", 0.0045)
        self.crash_rate = _p("crash_rate", 1 / 1500)
        self.crash_keep = _p("crash_keep", (0.2, 0.7))
        self.rival_cap_mult = _p("rival_cap_mult", 3.0)
        self.ours = {s: 0.0 for s in self.SECTORS}
        self.crashes = 0

    def step(self, our_supply: dict | None = None) -> None:
        our_supply = our_supply or {}
        crash = self.rng.random() < self.crash_rate
        if crash:
            self.inject_crash(self.rng.uniform(*self.crash_keep))
        for s in self.SECTORS:
            self._cap[s] += self.cap_growth
            self.rival[s] = min(self.rival[s] + self.growth[s], self.rival_cap_mult * self._cap[s])
            self.ours[s] = max(0.0, float(our_supply.get(s, 0.0) or 0.0))

    def inject_crash(self, rival_keep: float) -> None:
        for s in self.SECTORS:
            self.rival[s] *= max(0.0, float(rival_keep))
        self.crashes += 1

    def supply(self, sector: str) -> float:
        return self.rival[sector] + self.ours[sector]

    def cap(self, sector: str) -> float:
        return self._cap[sector]

    def price(self, sector: str) -> float:
        return self.scale * SECTOR_BASE[sector] / (1.0 + ELASTICITY * self.supply(sector) / self._cap[sector])

    def p2p_bid(self, commodity: str) -> float | None:
        """A buyer at leo_return or meo_ring, price per tonne, or None if nobody bids this tick."""
        rng = self.P2P_PRICE.get(commodity)
        if rng is None or self.rng.random() >= self.P2P_P:
            return None
        return self.scale * self.rng.uniform(*rng)


SPOT_BASE = {"lox": 157.0, "lch4": 339.0, "lh2": 622.0, "structural_parts": 3600.0, "avionics": 30000.0}
CHEMICALS = ("lox", "lch4", "lh2")
AMM_K = 0.00026   # fractional price rise per tonne bought (chemicals)


def spot_cost(commodity: str, qty_t: float, scale: float = 1.0) -> float:
    """Total USD for qty_t tonnes. Marginal price rises linearly p0*(1 + k*q) for chemicals,
    so the total is p0*q*(1 + k*q/2). Other goods are flat."""
    if commodity not in SPOT_BASE:
        raise KeyError(f"unknown commodity {commodity!r}")
    q = max(0.0, float(qty_t))
    p0 = SPOT_BASE[commodity] * scale
    if commodity in CHEMICALS:
        return p0 * q * (1.0 + AMM_K * q / 2.0)
    return p0 * q


if __name__ == "__main__":
    w = Weather(1)
    print("weather source:", w.source)
    for a in STATES:
        assert abs(sum(w.matrix[a].values()) - 1) < 1e-9
    seen = {w.step()["clearance"] for _ in range(3000)}
    keys = {"clearance", "wind_shear_ms", "cloud_cover", "lightning_risk", "next_clear_eta_ticks"}
    assert set(w.step().keys()) == keys
    print("PASS weather keys and matrix rows; states seen:", sorted(seen))
    w.force("scrub", 5)
    got = [w.step() for _ in range(5)]
    assert all(g["clearance"] == "scrub" for g in got) and got[0]["next_clear_eta_ticks"] >= 1
    print("PASS weather force scrub 5 ticks")
    fb, _, src = fit_weather("/nonexistent.db")
    assert src == "fallback"
    print("PASS weather fallback on missing db")

    m = Market(0, scale=1.0)
    p0 = m.price("beamed_energy")
    m.step({"beamed_energy": 50.0, "orbital_compute": 0.0})
    p1 = m.price("beamed_energy")
    assert p1 < p0, (p0, p1)
    m.inject_crash(0.3)
    assert m.price("beamed_energy") > p1
    assert abs(Market(0, scale=0.1).price("orbital_compute") - 0.1 * Market(0).price("orbital_compute")) < 1e-9
    print(f"PASS market price falls with supply ({p0:.2f} -> {p1:.2f}), crash lifts it, scale applies")
    bids = [m.p2p_bid("scrap_metals") for _ in range(2000)]
    assert any(b is None for b in bids) and any(b for b in bids) and m.p2p_bid("gold") is None
    print("PASS p2p bids appear sometimes")

    assert abs(spot_cost("lox", 1) - 157.0 * (1 + AMM_K / 2)) < 1e-6
    assert spot_cost("lox", 100) / 100 > spot_cost("lox", 1)
    assert spot_cost("avionics", 2) == 60000.0 and spot_cost("lh2", 10, 0.5) < spot_cost("lh2", 10)
    print("PASS spot_cost impact and scale")
    print("ALL PASS")
