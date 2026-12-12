import sys, json, time
import vehicle, run_cfg
spec = vehicle.make_spec(650, 33, 26000/33, 30, 320, 6, 1500, 120)
tw = vehicle.configure(spec)
print([round(s["dry"],2) for s in tw.STAGES], round(tw.BP_DRY,2))
TP=[8,16,28,42,56,70,84,98,112,130]
PV=[90,88.0,84,76,66,55,45,36,28,20]
f = run_cfg.make('ascent_template.py', TP=TP, PV=PV, SEPFUEL=0.5, QT=0.7, G1MAX=6.0, G2MAX=4.0, HT=195000.0, PERI_CUT=185000.0, APO_MAX=800000.0, AB=2.0, VRMAX=589.0)
t=time.time()
for pl in (40,80):
    r = tw.simulate(f, payload=pl, live_shear=6.04)
    print(pl, {k:(round(v,1) if isinstance(v,float) else v) for k,v in r.items() if k not in('sep',)}, time.time()-t)
