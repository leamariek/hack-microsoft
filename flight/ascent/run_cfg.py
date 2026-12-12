import sys, re, json
import twin
def make(path, **consts):
    src = open(path).read()
    ns = {"clamp": lambda x, lo, hi: max(lo, min(hi, x)), "sqrt": twin.math.sqrt, "degrees": twin.math.degrees,
          "atan2": twin.math.atan2, "asin": twin.math.asin, "radians": twin.math.radians}
    ns.update(consts)
    exec(src, ns)
    return ns["step"]
