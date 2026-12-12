import json,time,urllib.request
B="https://space-race.durableintel.com"
def g(p):
    return json.load(urllib.request.urlopen(urllib.request.Request(B+p),timeout=30))
seen=set();out=open("data/poll.jsonl","a")
last={}
for i in range(40):
    try:
        t=g("/v1/health")["tick"]
        ob=g("/v1/market/orderbook")
        for tr in ob.get("recent_trades",[]):
            k=json.dumps(tr,sort_keys=True)
            if k not in seen: seen.add(k);out.write(json.dumps({"type":"trade","tick":t,"d":tr})+"\n")
        for o in ob.get("orders",[]):
            k="o"+json.dumps(o,sort_keys=True)
            if k not in seen: seen.add(k);out.write(json.dumps({"type":"order","tick":t,"d":o})+"\n")
        for m in g("/v1/comms?since_tick=0").get("messages",[]):
            k="m"+m["id"]
            if k not in seen: seen.add(k);out.write(json.dumps({"type":"comm","tick":t,"d":m})+"\n")
        for l in g("/v1/p2p/listings").get("listings",[]):
            k="l"+l["id"]+str(l.get("updated_tick"))
            if k not in seen: seen.add(k);out.write(json.dumps({"type":"listing","tick":t,"d":l})+"\n")
        r=g("/v1/rfps")
        for x in r["rfps"]:
            k="r"+x["id"]+str(x["bid_count"])+json.dumps(x["awarded_bidders"])
            if k not in seen: seen.add(k);out.write(json.dumps({"type":"rfp","tick":t,"d":{kk:x[kk] for kk in("id","bid_count","awarded_bidders","payout")}})+"\n")
        out.flush()
    except Exception as e: out.write(json.dumps({"err":str(e)})+"\n")
    time.sleep(15)
