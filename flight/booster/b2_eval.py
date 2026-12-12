import sys, math; sys.path.insert(0,'.')
import asc_run as ar, asc_twin as a, b2_twin as t, b2_run as br
def seps(asc_path='../ascent/ascent_v1.py', pay=12.9, seeds=(None,5,1,2,3,4,6,7,8,9,10), shear=6.04, **consts):
    f=ar.make(asc_path, **consts); out=[]
    for sd in seeds:
        r=a.simulate(f,payload=pay,seed=sd,live_shear=shear)
        if r['outcome']!='success': out.append((sd,None,r)); continue
        s=r['sep']; out.append((sd,dict(alt=s['alt'],dr=s['dr'],vr=s['vr'],vt=s['vt'],fuel=s['fuel']),r))
    return out
def landing(sepl, consts, tpl='b2_prog_template.py'):
    res=[]
    for sd,s,r in sepl:
        if s is None: res.append((sd,None)); continue
        c=dict(br.D); c.update(consts)
        res.append((sd, t.run(None,seed=sd,fuel_abs=s['fuel'],init=s,step_fn=br.make(c,tpl))))
    return res
def show(res, sepl):
    for (sd,r),(_,s,ar_) in zip(res,sepl):
        if r is None: print(sd,'ASCENT FAIL',ar_['outcome']); continue
        print(sd, r['ok'], 'v=%.2f'%r['v'],'left=%.2f'%r['fuel_left'],'Q=%.0f'%r['peakq'],'g=%.1f'%r['peakg'],'dr=%.0f'%r['downrange_km'],'s2=%.1f'%ar_['s2_fuel'],'sepfuel=%.1f'%s['fuel'])
