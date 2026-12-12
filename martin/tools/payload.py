"""Print a flight script as the JSON pieces the API wants (after linting it).

  python3 tools/payload.py flight_sw/ascent_v1.py upload            -> upload_flight_software action
  python3 tools/payload.py flight_sw/ascent_v1.py hitl --az 47.72   -> test-stand body ($2,000 when POSTed)
  python3 tools/payload.py flight_sw/ascent_v2.py hitl --booster flight_sw/booster_landing_v1.py
  python3 tools/payload.py flight_sw/booster_landing_v1.py upload --phase booster_landing
  python3 tools/payload.py flight_sw/booster_landing_v1.py hitl --phase booster_landing
Defaults: our pad earth_spaceport_america, az 47.72 (leo_return, 51.64 deg), payload 0.
Nothing is sent; pipe it to curl yourself once you mean to.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("script")
ap.add_argument("mode", choices=["upload", "hitl"])
ap.add_argument("--name", default=None)
ap.add_argument("--phase", default="ascent", choices=["ascent", "booster_landing"])
ap.add_argument("--az", type=float, default=47.72)
ap.add_argument("--spaceport", default="earth_spaceport_america")
ap.add_argument("--payload", type=float, default=0.0)
ap.add_argument("--booster", default=None, help="booster_script for an ascent HITL run")
ap.add_argument("--seed", type=int, default=None)
a = ap.parse_args()


def linted(path):
    lint = subprocess.run([sys.executable, str(Path(__file__).with_name("lint_vm.py")), path, "step"],
                          capture_output=True, text=True)
    if lint.returncode:
        sys.exit(lint.stdout)
    return Path(path).read_text()


src = linted(a.script)
name = a.name or Path(a.script).stem
if a.mode == "upload":
    print(json.dumps({"kind": "upload_flight_software", "name": name, "phase": a.phase, "source": src}))
else:
    body = {"blueprint_id": "bp_starter_lifter_mk1", "phase": a.phase, "spaceport_id": a.spaceport,
            "launch_azimuth_deg": a.az, "payload_mass_t": a.payload, "script": src}
    if a.booster:
        body["booster_script"] = linted(a.booster)
    if a.seed is not None:
        body["dispersion_seed"] = a.seed
    print(json.dumps(body))
