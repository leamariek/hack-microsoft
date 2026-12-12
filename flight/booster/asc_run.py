import sys, math; sys.path.insert(0,'.')
import asc_twin as a
def make(path, **consts):
    ns={"clamp":lambda x,lo,hi:max(lo,min(hi,x)),"sqrt":math.sqrt,"degrees":math.degrees,"asin":math.asin,"atan2":math.atan2,"radians":math.radians}
    ns.update(consts); exec(open(path).read(),ns); return ns['step']
