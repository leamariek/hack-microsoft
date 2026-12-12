import sys, random, json; sys.path.insert(0,'.')
from b2_eval import *
HEATMAX=float(sys.argv[3]) if len(sys.argv)>3 else 120000.0
S=seps(seeds=(None,5,1,2,3,4))
def score(c):
    res=landing(S,c); worst=1e9
    for sd,r in res:
        if r is None: return -1e3
        pen=0
        if r['v']>2.0: pen+= (r['v']-2.0)*2+5
        if r['peakq']>56000: pen+=(r['peakq']-56000)/1000+5
        if r['peakg']>12: pen+=10
        if r['peakheat']>HEATMAX: pen+=(r['peakheat']-HEATMAX)/5000+5
        if r['downrange_km']>600: pen+=10
        worst=min(worst, r['fuel_left']-pen)
    return worst
rng=random.Random(int(sys.argv[1]) if len(sys.argv)>1 else 1)
x=dict(VHT=800.0,QCAP=43598.0,KQ=0.005,ASTART=28.6,MARGIN=1.4)
sc={'VHT':120,'QCAP':4000,'KQ':0.002,'ASTART':4,'MARGIN':0.06}
lo={'VHT':200,'QCAP':25000,'KQ':0.0005,'ASTART':8,'MARGIN':1.0}; hi={'VHT':2400,'QCAP':55000,'KQ':0.03,'ASTART':45,'MARGIN':1.8}
best=score(x); print(best,x)
for i in range(int(sys.argv[2]) if len(sys.argv)>2 else 120):
    y=dict(x)
    for k in rng.sample(list(sc),rng.choice((1,2))):
        y[k]=min(hi[k],max(lo[k],y[k]+rng.gauss(0,sc[k])))
    v=score(y)
    if v>best: best,x=v,y; print(i,round(best,3),{k:round(v,4) for k,v in x.items()},flush=True)
