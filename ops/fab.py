#!/usr/bin/env python3
"""Free fabrication at our orbital shipyard from the materials at its node. Usage: fab.py STEP_NAME (register|build|bind ASM)."""
import sys
sys.path.insert(0, "ground")
import env
from client import Client, idempotency_key

BP = {"kind": "register_blueprint", "name": "solar_farm_f2", "frame": "frame_orbital",
      "modules": ["solar_array"] * 7 + ["radiator"]}   # 8 module slots: 8.3 t parts, 1.67 t avionics
c = env.load(); cl = Client(c["api"], c["token"])
step = sys.argv[1]
if step == "register":
    acts = [BP]
elif step == "build":
    acts = [{"kind": "build_assembly", "blueprint_id": "solar_farm_f2", "node_id": "leo_return", "use_local_fabrication": True, "label": "farm_1"}]
else:
    acts = [{"kind": "bind_site_autonomy", "assembly_id": sys.argv[2], "program_id": "yard_autonomy_v5"},
            {"kind": "set_policy", "assembly_id": sys.argv[2], "enabled": True, "duty_cycle": 1.0}]
print(cl.send_actions(acts, idempotency_key("fab", BP["name"], step, *sys.argv[2:])))
