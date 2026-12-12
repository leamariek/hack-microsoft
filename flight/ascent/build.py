"""Embed tuned constants into ascent_v1.py template -> ascent_v1.py (self-contained VM source)."""
import sys, json, re
def build(params, out="ascent_v1.py", template="ascent_template.py"):
    src = open(template).read()
    head = "# constants (tuned in the local twin)\n"
    for k, v in params.items():
        head += "%s = %r\n" % (k, v)
    # builtin clamp, sqrt etc. exist in the VM
    open(out, "w").write(head + "\n" + src)
    return out
