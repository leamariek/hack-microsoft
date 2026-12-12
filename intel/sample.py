import json,sys,time,urllib.request
B="https://space-race.durableintel.com"
def g(p):
    r=urllib.request.Request(B+p,headers={"Accept-Encoding":"identity"})
    return json.load(urllib.request.urlopen(r,timeout=30))
out="data/lb_%s.json"
for i in range(int(sys.argv[1])):
    d=g("/v1/leaderboard"); t=d["tick"]
    json.dump(d,open(out%t,"w"))
    print("sampled",t,flush=True)
    if i<int(sys.argv[1])-1: time.sleep(float(sys.argv[2]))
