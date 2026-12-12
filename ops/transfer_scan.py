#!/usr/bin/env python3
"""One batch of launch_transit attempts over transfer modes and times of flight. The server refuses each one it cannot
fuel (free, and the receipt states what it needs) and flies the first it can. Usage: transfer_scan.py ASM DEST KIT TICKTAG"""
import sys
sys.path.insert(0, "ground")
import env
from client import Client, idempotency_key

asm, dest, kit, tag = sys.argv[1:5]
tries = [("low_energy", t) for t in (5.27, 6.0, 8.0, 10.5, 12.0, 16.0, 24.0, 48.0)] + \
        [("hohmann", t) for t in (5.27, 5.0, 5.5, 6.0, 7.0, 8.0, 10.5, 12.0, 16.0, 24.0)]
acts = [{"kind": "launch_transit", "assembly_id": asm, "destination_node": dest, "tof_hours": t, "transfer_mode": m, "kits": [kit]}
        for m, t in tries]
c = env.load()
print(Client(c["api"], c["token"]).send_actions(acts, idempotency_key("transfer-scan", asm, dest, tag)))
print([f"{m}:{t}" for m, t in tries])
