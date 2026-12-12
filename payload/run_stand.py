import sys, json, os, urllib.request, urllib.error
sys.path.insert(0, '/home/lea/hack_microsoft/ground')
import env
cfg = env.load()
src_path, scenario, out = sys.argv[1], sys.argv[2], sys.argv[3]
ticks = int(sys.argv[4]) if len(sys.argv) > 4 else 72
seed = int(sys.argv[5]) if len(sys.argv) > 5 else 42
body = json.dumps({"code": open(src_path).read(), "scenario": scenario, "ticks": ticks, "seed": seed}).encode()
req = urllib.request.Request(cfg["api"] + "/v1/company/test-stand/autonomy", data=body, method="POST",
    headers={"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json", "Accept-Encoding": "identity"})
try:
    r = urllib.request.urlopen(req, timeout=120); data = r.read(); code = r.status
except urllib.error.HTTPError as e:
    data = e.read(); code = e.code
open(out, "wb").write(data)
print(code, len(data))
