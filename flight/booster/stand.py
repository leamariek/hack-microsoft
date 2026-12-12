"""Run one booster_landing stand run. Usage: stand.py <tag> <fuel_fraction> [seed]. Saves response beside this file."""
import sys, json, os, urllib.request, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "ground"))
import env
cfg = env.load()
tag, frac = sys.argv[1], float(sys.argv[2])
seed = int(sys.argv[3]) if len(sys.argv) > 3 else None
here = os.path.dirname(os.path.abspath(__file__))
body = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "booster_landing",
        "script": open(os.path.join(here, sys.argv[4] if len(sys.argv) > 4 else "booster_v1.py")).read(),
        "fuel_fraction": frac}
if seed is not None: body["dispersion_seed"] = seed
req = urllib.request.Request(cfg["api"] + "/v1/company/test-stand/flight", data=json.dumps(body).encode(),
    headers={"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json", "Accept-Encoding": "identity"}, method="POST")
try:
    with urllib.request.urlopen(req, timeout=180) as r:
        code, txt = r.status, r.read().decode()
except urllib.error.HTTPError as e:
    code, txt = e.code, e.read().decode()
out = os.path.join(here, f"stand_{tag}.json")
open(out, "w").write(txt)
print("HTTP", code, "saved", out, len(txt))
try:
    j = json.loads(txt)
    print({k: (v if not isinstance(v, (list, dict)) else f"<{type(v).__name__} {len(v)}>") for k, v in j.items()})
except Exception as e:
    print(txt[:500])
