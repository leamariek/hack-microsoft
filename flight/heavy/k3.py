"""Three-stage hydrolox MEO lifter heavy_kick_m2 (astro/highorbit/vehicle_specs.json K2_meo) on the N-stage twin.

configure() loads the stage list into twin_n. Dry masses use the physics.md floor; frame extra and fairing mass are the
Starter-calibrated assumptions from vehicle.py and are re-checked against the first stand response (mass_t at t=0).
"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import twin_n as twin
from vehicle import ISP_BASE, stage_dry, fairing_mass, FRAME_EXTRA_T

SPEC_FILE = os.path.join(HERE, "..", "..", "astro", "highorbit", "vehicle_specs.json")
KEY = "K2_meo"
PAYLOAD_T = 15.6   # two beam_sat_1t kits, one transmitter each
AZIMUTH = 47.72    # leo_return plane, 51.64 deg


def action():
    return json.load(open(SPEC_FILE))[KEY]["action"]


def stages(act=None):
    act = act or action()
    out = []
    for s in act["stages"]:
        d = stage_dry(s["propellant"], s["propellant_mass_t"], s["engine_count"], s["thrust_per_engine_kn"], s["nozzle_expansion_ratio"], s["reusable"])
        out.append(dict(name=s["name"], prop=s["propellant"], fuel=s["propellant_mass_t"], dry=d, n=s["engine_count"],
                        f=s["thrust_per_engine_kn"], eps=s["nozzle_expansion_ratio"]))
    return out


def configure(act=None):
    act = act or action()
    st = stages(act)
    fd, fl = act["fairing"]["diameter_m"], act["fairing"]["length_m"]
    twin.ISP_BASE.update(ISP_BASE)
    twin.STAGES[:] = st
    twin.FAIRING_T = fairing_mass(fd, fl)
    twin.BP_DRY = sum(s["dry"] for s in st) + twin.FAIRING_T + FRAME_EXTRA_T
    twin.FAIRING_D, twin.FAIRING_L, twin.MAXQ = fd, fl, act["fairing"].get("max_q_pa", 52000.0)
    return twin


if __name__ == "__main__":
    tw = configure()
    print([(s["name"], round(s["dry"], 3), s["fuel"], round(tw.isp_vac(s), 1), round(s["n"] * s["f"])) for s in tw.STAGES])
    m0 = tw.BP_DRY + sum(s["fuel"] for s in tw.STAGES) + PAYLOAD_T
    print("dry", round(tw.BP_DRY, 3), "liftoff", round(m0, 1), "TWR", round(tw.STAGES[0]["n"] * tw.STAGES[0]["f"] / (m0 * 9.80665), 3))
