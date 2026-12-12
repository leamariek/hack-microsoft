"""Parametric vehicle model (physics.md dry-mass floor) and twin configuration for the heavy lifter.

configure(spec) patches the module globals of ../ascent/twin.py so twin.simulate flies the new vehicle.
Unknown extras are marked ASSUMED and are re-calibrated against the first stand telemetry (mass_t at t=0).
"""
import math, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ascent"))
import twin

ISP_BASE = {"kerolox": 342.0, "methalox": 378.0, "hydrolox": 455.0}
TANK = {"kerolox": 0.042, "methalox": 0.048, "hydrolox": 0.075}
LOX = {"kerolox": 0.72, "methalox": 0.78, "hydrolox": 0.857}
FRAME_EXTRA_T = 4.212          # ASSUMED: starter dry 47.4433 minus stages minus fairing, constant
FAIRING_REF = (4.8, 12.5, 1.6153846153846154)
COST_PER_DRY_T = 4196.354599251943   # ASSUMED: starter import_cost / starter dry mass; real value comes from the blueprint
MFG_MULT = 0.93


def stage_dry(prop, mprop, n, thrust_kn, eps, reusable):
    f_total = n * thrust_kn
    m_eng = max(f_total / 1150.0, 0.08 * n)
    m_reuse = min(4.5, 0.6 + 0.012 * mprop) if reusable else 0.0
    return max(0.6, mprop * TANK[prop] + m_eng + 0.004 * (eps - 8.0) + m_reuse + 0.45)


def fairing_mass(d, l):
    return FAIRING_REF[2] * (d * l) / (FAIRING_REF[0] * FAIRING_REF[1])


def make_spec(s1p, s1n, s1f, s1e, s2p, s2n, s2f, s2e, s1prop="hydrolox", s2prop="hydrolox",
              fd=6.0, fl=16.0, maxq=54000.0, reusable1=False):
    return dict(s1=dict(prop=s1prop, mprop=s1p, n=s1n, f=s1f, eps=s1e, reusable=reusable1),
                s2=dict(prop=s2prop, mprop=s2p, n=s2n, f=s2f, eps=s2e, reusable=False),
                fd=fd, fl=fl, maxq=maxq)


def stages_of(spec):
    out = []
    for k in ("s1", "s2"):
        s = spec[k]
        out.append(dict(name="S" + k[1], prop=s["prop"], fuel=s["mprop"], dry=stage_dry(s["prop"], s["mprop"], s["n"], s["f"], s["eps"], s["reusable"]),
                        n=s["n"], f=s["f"], eps=s["eps"]))
    return out


def dry_total(spec):
    st = stages_of(spec)
    return st[0]["dry"] + st[1]["dry"] + fairing_mass(spec["fd"], spec["fl"]) + FRAME_EXTRA_T


def cost_proxy(spec):
    return COST_PER_DRY_T * dry_total(spec) * MFG_MULT


def configure(spec):
    twin.ISP_BASE.update(ISP_BASE)
    twin.STAGES[:] = stages_of(spec)
    twin.BP_DRY = dry_total(spec)
    twin.FAIRING_T = fairing_mass(spec["fd"], spec["fl"])
    twin.FAIRING_D, twin.FAIRING_L, twin.MAXQ = spec["fd"], spec["fl"], spec["maxq"]
    return twin


STARTER = dict(s1=dict(prop="methalox", mprop=410.0, n=9, f=890.0, eps=16.0, reusable=True),
               s2=dict(prop="hydrolox", mprop=110.0, n=2, f=580.0, eps=78.0, reusable=False), fd=4.8, fl=12.5, maxq=54000.0)

if __name__ == "__main__":
    st = stages_of(STARTER)
    print([round(s["dry"], 6) for s in st], round(dry_total(STARTER), 6), "target 47.443298")
    print(cost_proxy(STARTER), "target 185152.68")
