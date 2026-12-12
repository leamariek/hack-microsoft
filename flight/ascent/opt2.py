import sys, random, json; sys.path.insert(0,'.')
import twin, run_cfg
SHEAR=32.0
TP=[8,20,35,50,70,90,110,130,150,170]
def evalp(x, sepf, seed=None, ret=False):
    if seed is None and not ret:
        return min(evalp1(x,sepf,sd) for sd in (None,11,12,13,14,15))
    return evalp1(x,sepf,seed,ret)

def evalp1(x, sepf, seed=None, ret=False):
    pv=[90.0]+list(x[:9])
    ht,ab,vr=x[9],x[10],x[11]
    f=run_cfg.make('ascent_template.py',TP=TP,PV=pv,SEPFUEL=sepf,HT=ht*1e3,PERI_CUT=185000.0,APO_MAX=800000.0,QT=0.7,AB=ab,VRMAX=vr)
    r=twin.simulate(f,seed=seed,live_shear=SHEAR)
    if ret: return r
    if r['outcome']!='success':
        if 'peri' in r: return -100 + max(-6000,min(r['peri']/1000,190))/10 - min(max(0,r['apo']/1000-800),20000)/500
        return -200
    pen=0
    if r['peak_q']>42000: pen=(r['peak_q']-42000)/1000
    return r['s2_fuel']-pen
x0=[88.79, 85.99, 74.44, 49.03, 41.32, 32.58, 27.95, 27.52, 22.13, 195, 2.0, 589]
def opt(sepf,x0,iters=900,seed=1):
    rng=random.Random(seed); x=list(x0); best=evalp(x,sepf)
    scale=[1,1,2,2,2,2,2,2,2,10,0.3,30]
    for i in range(iters):
        y=list(x)
        for _ in range(rng.choice((1,2,3))):
            j=rng.randrange(len(y)); y[j]+=rng.gauss(0,scale[j])
        for j in range(9): y[j]=min(90,max(-10,y[j]))
        y[9]=min(300,max(170,y[9])); y[10]=max(0.3,y[10]); y[11]=min(600,max(100,y[11]))
        v=evalp(y,sepf)
        if v>best: x,best=y,v
    return x,best
if __name__=="__main__":
    sepf=float(sys.argv[1])
    x,b=opt(sepf,x0)
    print(sepf,b,json.dumps([round(v,2) for v in x]))
    print(evalp(x,sepf,ret=True))
