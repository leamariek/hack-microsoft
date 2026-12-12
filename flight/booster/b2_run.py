import sys, math; sys.path.insert(0,'.')
import b2_twin as t
def make(consts, tpl='b2_prog_template.py'):
    ns={"clamp":lambda x,a,b:max(a,min(b,x)),"hypot":math.hypot,"atan2":math.atan2,"degrees":math.degrees,"sqrt":math.sqrt}
    ns.update(consts); exec(open(tpl).read(),ns); return ns['step']
D=dict(VHT=-9999.0,VRCUT=-9999.0,AB=40.0,HOFF=3.0,VF=1.5,ASTART=20.0,MARGIN=1.15,ADRAGA=24.95,DRAGK=1.0,LOWALT=40.0,KQ=0.002,QCAP=1e9)
