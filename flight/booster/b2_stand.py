"""Combined ascent stand run with booster_script. Usage: b2_stand.py <tag> <booster.py> [seed] [payload] [ascent.py]. Retries only on 429."""
import sys, json, time, os, urllib.request, urllib.error
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "..", "ground"))
import env
cfg = env.load()
tag, booster = sys.argv[1], sys.argv[2]
seed = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] != "none" else None
pay = float(sys.argv[4]) if len(sys.argv) > 4 else 12.9
asc = sys.argv[5] if len(sys.argv) > 5 else "ascent_v1_b2.py"
body = dict(blueprint_id="bp_starter_lifter_mk1", phase="ascent", spaceport_id="earth_spaceport_america",
            launch_azimuth_deg=47.7, payload_mass_t=pay, script=open(os.path.join(here, asc)).read(),
            booster_script=open(os.path.join(here, booster)).read())
if seed is not None: body["dispersion_seed"] = seed
h = {"Authorization": "Bearer " + cfg["token"], "X-Spacerace-Source": "custom", "Content-Type": "application/json"}
for attempt in range(8):
    req = urllib.request.Request(cfg["api"] + "/v1/company/test-stand/flight", data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=240); status = resp.status; txt = resp.read().decode()
    except urllib.error.HTTPError as e:
        status = e.code; txt = e.read().decode()
    if status == 429: time.sleep(8); continue
    break
try: data = json.loads(txt)
except Exception: data = {"raw": txt[:2000]}
out = os.path.join(here, "stand_b2_%s.json" % tag)
json.dump({"http": status, "request": {k: v for k, v in body.items() if k not in ("script", "booster_script")},
           "script_file": asc, "booster_script_file": booster, "response": data}, open(out, "w"), indent=1)
print(status, out)
if isinstance(data, dict):
    print({k: v for k, v in data.items() if k not in ("telemetry", "booster_telemetry")})
