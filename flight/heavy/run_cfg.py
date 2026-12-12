import math, twin_h
def make(path, **consts):
    src = open(path).read()
    ns = {"clamp": lambda x, lo, hi: max(lo, min(hi, x)), "sqrt": math.sqrt, "degrees": math.degrees,
          "atan2": math.atan2, "asin": math.asin, "radians": math.radians}
    ns.update(consts)
    exec(src, ns)
    return ns["step"]
