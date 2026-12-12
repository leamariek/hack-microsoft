"""Free public leaderboard history: one row per team per poll into data/competitors.db (read-only game GET)."""
import json, sqlite3, time
from client.api import SpaceRaceClient
db = sqlite3.connect("data/competitors.db")
db.execute("create table if not exists lb(tick int, company_id text, name text, rank int, nev real, offearth real, assets int, orbit int, boosters int, contracts int, rel real, score text, primary key(tick, company_id))")
c = SpaceRaceClient.from_env(timeout=30)
while True:
    try:
        d = c.leaderboard()
        for r in d["leaderboard"]:
            s = r["score"]
            db.execute("insert or ignore into lb values(?,?,?,?,?,?,?,?,?,?,?,?)", (d["tick"], s["company_id"], s["name"], r["rank"], s["net_economic_value"],
                       s.get("physical_off_earth_assets_value") or 0, s.get("assembly_count") or 0, int(bool(s.get("earth_orbit_achieved"))),
                       s.get("booster_recovered_count") or 0, s.get("contracts_completed") or 0, s.get("reliability_score") or 0, json.dumps(s)))
        db.commit()
    except Exception as e:
        print("err", str(e)[:120], flush=True)
    time.sleep(30)
