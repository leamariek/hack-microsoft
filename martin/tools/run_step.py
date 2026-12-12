"""Send one batch of actions, then wait for the matching receipts in data/stream.db.
usage: run_step.py <idempotency_key> '<json list of actions>' [n_receipts]"""
import json, sqlite3, sys, time
from client.api import SpaceRaceClient
key, acts = sys.argv[1], json.loads(sys.argv[2]); n = int(sys.argv[3]) if len(sys.argv) > 3 else len(acts)
db = lambda: sqlite3.connect('file:data/stream.db?mode=ro', uri=True)
last = db().execute("select max(seq) from packets").fetchone()[0] or 0
c = SpaceRaceClient.from_env(allow_writes=True, timeout=30, source="custom")
r = c.post_actions(acts, key)
print("sent:", r.ok, "queued", r.queued, "dedup", r.deduplicated)
seen = 0; end = time.time() + 40
while time.time() < end and seen < n:
    time.sleep(1.5)
    for seq, tick, kind, data in db().execute("select seq,tick,kind,data from packets where seq>? and kind in ('action_receipt','event') order by seq", (last,)):
        last = seq; d = json.loads(data)
        print(tick, kind, d.get('ok', ''), d.get('created_id') or '', (d.get('summary') or d.get('message') or '')[:230])
        if kind == 'action_receipt': seen += 1
print("receipts seen:", seen, "of", n)
