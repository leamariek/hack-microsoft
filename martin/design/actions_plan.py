"""MEO plan as action bodies, each passed through client/actions.validate. Sends nothing.

Run: PYTHONPATH=. .venv/bin/python -m design.actions_plan
Placeholders in <angle brackets> are receipt ids not known until the action runs (bp-*, asm-*, kit-*);
labels are used instead wherever the docs say a label is accepted.
"""
from __future__ import annotations

import json
from pathlib import Path

from client import actions as A
from design.study import stagespecs

ROOT = Path(__file__).resolve().parents[1]
PAD = "earth_spaceport_america"
AZ = 47.72                     # gives 51.64 deg = leo_return plane, 0 m/s plane change
BP = "meo_lifter_m3"           # blueprint name (accepted as blueprint_id)
LIFTER = "meo_m3_1"            # assembly label
KIT = "beam_sat_meo_1"         # payload kit label (accepted as kit_id)

WRECKS = ["asm-37471", "asm-37548", "asm-38024"]     # compute, mixed, tender_2 (health 0.05)
BEAM = "asm-37728"                                   # beam_sat_1_leo (health 0.08)

# Propellant for the M3: S1 650 t methalox, S2+S3 410 t hydrolox
LOX = 650 * 0.78 + 410 * 0.857        # 858.4 t
LCH4 = 650 * 0.22                      # 143.0 t
LH2 = 410 * 0.143                      # 58.6 t


def phase0_free(probe_tof_hours: float):
    """$0 cash. Probe first, scrap one tick later (separate batch)."""
    probe = [A.launch_transit(BEAM, "meo_ring", tof_hours=probe_tof_hours)]
    scrap = [A.build("scrap_assembly", assembly_id=a) for a in WRECKS]
    register = [
        A.design_parametric_vehicle(BP, stagespecs(),
                                    fairing={"diameter_m": 4.8, "length_m": 12.5}),
        A.upload_flight_software("ascent_m3", "ascent", (ROOT / "design" / "ascent_m3.py").read_text()),
    ]
    return probe, scrap, register


def hitl_body(payload_t=7.8, seed=None):
    """Body for POST /v1/company/test-stand/flight ($2,000). Not an action; shown for completeness."""
    b = {"blueprint_id": BP, "phase": "ascent", "spaceport_id": PAD, "launch_azimuth_deg": AZ,
         "payload_mass_t": payload_t, "program_id": "ascent_m3"}
    if seed is not None:
        b["dispersion_seed"] = seed
    return b


def phase2_build_and_fuel():
    acts = [A.build_assembly(BP, PAD, label=LIFTER),
            A.build_assembly("bp-37516", PAD, label=KIT, packed=True)]     # beam_sat_1t, 7.8 t, $103,230
    acts += A.split_spot_buys(PAD, "lox", round(LOX + 1, 1))
    acts += A.split_spot_buys(PAD, "lch4", round(LCH4 + 1, 1))
    acts += A.split_spot_buys(PAD, "lh2", round(LH2 + 1, 1))
    acts.append(A.refuel_assembly(LIFTER, lox_tonnes=round(LOX, 1), lch4_tonnes=round(LCH4, 1),
                                  lh2_tonnes=round(LH2, 1)))
    acts.append(A.bind_flight_software(LIFTER, "ascent", "ascent_m3"))
    return acts


def phase3_launch():
    """Send so it executes 2 ticks before a good departure tick (design.study.good_ticks)."""
    return [A.launch_transit(LIFTER, "leo_return", launch_azimuth_deg=AZ, kits=[KIT])]


def phase4_transfer(tof_hours: float):
    """At the good tick: leo_return -> meo_ring on the M3's own leftover hydrolox."""
    return [A.launch_transit(LIFTER, "meo_ring", tof_hours=tof_hours)]


def phase5_at_meo():
    return [A.build("deploy_kit", kit_id=KIT, label="beam_sat_meo_1"),
            A.build("scrap_assembly", assembly_id=LIFTER)]   # spent M3 stage: scrap before it fries into debris


def all_actions():
    probe, scrap, register = phase0_free(probe_tof_hours=3.4)
    out = {"phase0_probe": probe, "phase0_scrap": scrap, "phase0_register": register,
           "phase2_build_fuel": phase2_build_and_fuel(), "phase3_launch": phase3_launch(),
           "phase4_transfer": phase4_transfer(3.4), "phase5_meo": phase5_at_meo()}
    for acts in out.values():
        for a in acts:
            A.validate(a)
    return out


if __name__ == "__main__":
    out = all_actions()
    for k, v in out.items():
        print(f"--- {k}")
        for a in v:
            s = dict(a)
            if "source" in s:
                s["source"] = f"<{len(s['source'])} B design/ascent_m3.py>"
            print(json.dumps(s))
    print("--- HITL body ($2,000):", json.dumps(hitl_body()))
