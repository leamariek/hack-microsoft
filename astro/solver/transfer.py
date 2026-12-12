"""Patched-conic transfer model and departure window search.

Transfer between two catalog nodes D (depart) and A (arrive):

1. Common frame F: the lowest body frame that contains both nodes (sun, earth, moon, mars,
   jupiter). Examples: leo -> geo: earth. leo -> llo_depot: earth. leo -> mars: sun.
2. Endpoint of each node in F: the node itself when it is a direct child of F (a point,
   impulsive burn against the node's own velocity), else the body center of the child frame that
   holds it (Moon center for llo_depot in the earth frame, Earth center for leo in the sun frame),
   with an Oberth burn from the parking orbit.
3. One zero-revolution Lambert arc in F between the endpoint positions at depart_sim_hours =
   tick * 8.64 and depart + tof_hours (both senses tried, the cheaper one kept).
4. Burns:
   point endpoint:  dv = |v_arc - v_node|
   body endpoint:   v_inf = |v_arc - v_body|, dv = sqrt(v_inf^2 + v_esc^2) - v_circ  (physics.md)
                    with r_p = node `a` for orbital nodes, body radius for surface nodes
                    (descent not included), radius + 400 km if the node is not a direct satellite
                    of the endpoint body (marked approx).
   body without mu in the spec table (asteroids, comets): dv = v_inf (rendezvous).
The server publishes no burn formula beyond the Oberth line, so the point-endpoint rule and the
parking radius choices are our assumptions (see REPORT.md, unproven).
"""
import math

from ephemeris import Ephemeris, MU, RADIUS, FRAME_PARENT, PLANET_NODES, TICK_HOURS, AU_KM
from lambert import lambert
from vec import sub, norm

Z = (0.0, 0.0, 1.0)
MATCH_TICKS = 10080
PLANET_OF = {"mercury": "mercury", "venus": "venus", "venus_orbit": "venus", "mars": "mars"}


def frame_chain(frame):
    out = [frame]
    while out[-1] in FRAME_PARENT:
        out.append(FRAME_PARENT[out[-1]])
    return out


def node_frame(eph, node_id):
    """Frame the node is a direct child of."""
    parent = eph.parent_of(node_id)
    if parent in ("earth_moon_l1", "earth_moon_l2", "earth_moon_l4", "earth_moon_l5"):
        return "earth"
    if parent in ("sun_earth_l1", "sun_earth_l2"):
        return "sun"
    return parent


def oberth_dv(vinf, mu, rp):
    vc = math.sqrt(mu / rp)
    return math.sqrt(vinf * vinf + 2.0 * vc * vc) - vc


class End:
    """One end of a transfer, resolved against the common frame."""

    def __init__(self, eph, node_id, lca, park_radius=None):
        n = eph.nodes[node_id]
        self.node = node_id
        self.approx = False
        self.park_radius = None
        chain = frame_chain(node_frame(eph, node_id))
        if node_id in PLANET_NODES:
            # planet center node: a point in the sun frame, Oberth about the planet
            self.kind, self.body = "body", PLANET_OF[node_id]
            self.ref = ("node", node_id)
            surface = n.get("kind") == "surface"
            self.park_radius = park_radius or (RADIUS[self.body] if surface else RADIUS[self.body] + 400.0)
            self.note = "surface" if surface else "parking radius = radius + 400 km (assumed)"
            self.approx = not surface
            return
        if chain[0] == lca:
            self.kind, self.body, self.ref, self.note = "point", None, ("node", node_id), ""
            if n.get("kind") == "surface":
                self.kind, self.body = "body", chain[0]
                self.ref = ("body", chain[0])
                self.park_radius = park_radius or RADIUS[chain[0]]
                self.note = "surface node, descent/ascent not included"
            return
        i = chain.index(lca)
        body = chain[i - 1]
        self.kind, self.body, self.ref = "body", body, ("body", body)
        if chain[0] == body:
            if n.get("kind") == "surface":
                self.park_radius = park_radius or RADIUS[body]
                self.note = "surface node, descent/ascent not included"
            else:
                self.park_radius = park_radius or n["orbital_elements"]["a"]
                self.note = ""
        else:
            self.park_radius = park_radius or RADIUS[body] + 400.0
            self.approx = True
            self.note = "node is not a direct satellite of %s: parking radius = radius + 400 km (assumed)" % body

    def state(self, eph, tick, lca):
        """(pos, vel) of the endpoint in frame lca."""
        if self.ref[0] == "node":
            p, v = eph.helio(self.ref[1], tick)
        else:
            p, v = eph.body_helio(self.ref[1], tick)
        pf, vf = eph.body_helio(lca, tick)
        return sub(p, pf), sub(v, vf)


class Transfer:
    def __init__(self, eph, from_node, to_node, park_from=None, park_to=None):
        if from_node == to_node:
            raise ValueError("from and to are the same node")
        for nid in (from_node, to_node):
            if nid not in eph.nodes:
                raise KeyError("unknown node %r" % nid)
        self.eph = eph
        self.from_node, self.to_node = from_node, to_node
        ca = frame_chain(node_frame(eph, from_node))
        cb = frame_chain(node_frame(eph, to_node))
        lca = next(f for f in ca if f in cb)
        # planet-center nodes are points in the sun frame even when a deeper chain is shared
        self.frame = lca
        self.mu = MU[lca]
        self.dep = End(eph, from_node, lca, park_from)
        self.arr = End(eph, to_node, lca, park_to)
        self._dep_cache = {}

    def _dep_state(self, tick):
        s = self._dep_cache.get(tick)
        if s is None:
            if len(self._dep_cache) > 4096:
                self._dep_cache.clear()
            s = self._dep_cache[tick] = self.dep.state(self.eph, tick, self.frame)
        return s

    def _burn(self, end, v_arc, vend, vnode):
        if end.kind == "point":
            return norm(sub(v_arc, vnode)), norm(sub(v_arc, vnode))
        vinf = norm(sub(v_arc, vend))
        mu = MU.get(end.body)
        if not mu:
            return vinf, vinf
        return oberth_dv(vinf, mu, end.park_radius), vinf

    def evaluate(self, tick, tof_hours, prograde=None):
        """Best Lambert arc at depart tick (float ok) and tof_hours. Returns dict or None."""
        tarr = tick + tof_hours / TICK_HOURS
        r1, v1n = self._dep_state(tick)
        r2, v2n = self.arr.state(self.eph, tarr, self.frame)
        best = None
        for pro in ((True, False) if prograde is None else (prograde,)):
            try:
                va, vb = lambert(self.mu, r1, r2, tof_hours * 3600.0, Z, pro)
            except (ValueError, ZeroDivisionError, OverflowError):
                continue
            d1, vi1 = self._burn(self.dep, va, v1n, v1n)
            d2, vi2 = self._burn(self.arr, vb, v2n, v2n)
            tot = d1 + d2
            if best is None or tot < best["dv_total"]:
                best = dict(dv_eject=d1, dv_capture=d2, dv_total=tot, vinf_depart=vi1,
                            vinf_arrive=vi2, prograde=pro)
        if best is not None:
            best["tick"], best["tof_hours"], best["arrive_tick"] = tick, tof_hours, tarr
        return best

    def cost(self, tick, tof_hours):
        r = self.evaluate(tick, tof_hours)
        return r["dv_total"] if r else math.inf

    # ---- search -------------------------------------------------------------------------
    def hohmann_hours(self, tick):
        r1, _ = self._dep_state(tick)
        r2, _ = self.arr.state(self.eph, tick, self.frame)
        a = 0.5 * (norm(r1) + norm(r2))
        return math.pi * math.sqrt(a ** 3 / self.mu) / 3600.0

    def default_tof_range(self, tick):
        th = self.hohmann_hours(tick)
        return max(1.0, 0.25 * th), min(200000.0, 2.0 * th)

    def synodic_ticks(self):
        pd = _period_ticks(self.eph, self.dep, self.frame)
        pa = _period_ticks(self.eph, self.arr, self.frame)
        if pd and pa and abs(1 / pd - 1 / pa) > 1e-9:
            return 1.0 / abs(1 / pd - 1 / pa)
        return None

    def default_window(self):
        if self.frame == "sun":
            s = self.synodic_ticks()
            return int(min(max((s or 1000) * 1.3, 200), 3500))
        return 80

    def windows(self, start, window=None, tof_range=None, n=5, min_sep=None,
                max_dep_samples=400, tof_samples=70):
        """Best departure windows. start, window in integer ticks. Returns list of dicts sorted
        by total dv (ascending), each a refined local optimum of (depart tick, tof_hours)."""
        start = int(start)
        window = int(window or self.default_window())
        end = min(start + window, MATCH_TICKS - 1)
        if tof_range is None:
            tof_range = self.default_tof_range(start)
        lo, hi = max(1.0, tof_range[0]), min(200000.0, tof_range[1])
        step = max(1, int(math.ceil((end - start + 1) / float(max_dep_samples))))
        if min_sep is None:
            syn = self.synodic_ticks() if self.frame == "sun" else None
            min_sep = max(2, int(0.5 * syn)) if syn else 2
        tofs = [lo + (hi - lo) * k / (tof_samples - 1) for k in range(tof_samples)]
        dtof = (hi - lo) / (tof_samples - 1)
        # coarse: best tof per departure tick
        curve = []
        for tk in range(start, end + 1, step):
            best = (math.inf, None)
            for tf in tofs:
                if tk + tf / TICK_HOURS > MATCH_TICKS:
                    break
                c = self.cost(tk, tf)
                if c < best[0]:
                    best = (c, tf)
            if best[1] is not None:
                curve.append((best[0], tk, best[1]))
        # local minima of the per-tick curve, then greedy pick with separation
        cands = []
        for i, (c, tk, tf) in enumerate(curve):
            left = curve[i - 1][0] if i > 0 else math.inf
            right = curve[i + 1][0] if i + 1 < len(curve) else math.inf
            if c <= left and c <= right:
                cands.append((c, tk, tf))
        cands.sort()
        picked = []
        for c, tk, tf in cands:
            if all(abs(tk - p[1]) >= min_sep for p in picked):
                picked.append((c, tk, tf))
            if len(picked) >= n:
                break
        out = []
        for c, tk, tf in picked:
            out.append(self._refine(tk, tf, step, dtof, lo, hi, start, end))
        out = [o for o in out if o]
        out.sort(key=lambda r: r["dv_total"])
        return out

    def _refine(self, tk, tf, step, dtof, lo, hi, start, end):
        best = None
        for t in range(max(start, tk - step + 1), min(end, tk + step - 1) + 1):
            f, x = self._tof_min(t, tf, dtof, lo, hi)
            if best is None or f < best[0]:
                best = (f, t, x)
        return self.evaluate(best[1], best[2]) if best and best[0] < math.inf else None

    def _tof_min(self, tick, tof0, dtof, lo, hi):
        a, b = max(lo, tof0 - dtof), min(hi, tof0 + dtof)
        xs = [a + (b - a) * k / 20.0 for k in range(21)]
        fs = [self.cost(tick, x) for x in xs]
        j = min(range(21), key=lambda k: fs[k])
        a, b = xs[max(j - 1, 0)], xs[min(j + 1, 20)]
        g = 0.6180339887498949
        c, d = b - g * (b - a), a + g * (b - a)
        fc, fd = self.cost(tick, c), self.cost(tick, d)
        for _ in range(50):
            if fc < fd:
                b, d, fd = d, c, fc
                c = b - g * (b - a)
                fc = self.cost(tick, c)
            else:
                a, c, fc = c, d, fd
                d = a + g * (b - a)
                fd = self.cost(tick, d)
        x = 0.5 * (a + b)
        fx = self.cost(tick, x)
        return (fx, x) if fx <= fs[j] else (fs[j], xs[j])


def _period_ticks(eph, end, frame):
    if end.ref[0] == "body":
        body = end.ref[1]
        if body == "earth":
            return 8766.0 / TICK_HOURS if frame == "sun" else None
        if body in eph._center_el and frame == "sun":
            return eph._center_el[body]["period_hours"] / TICK_HOURS
        if body == "moon":
            return 655.728 / TICK_HOURS
        return None
    o = eph.nodes[end.ref[1]]["orbital_elements"]
    return o["period_hours"] / TICK_HOURS if o.get("period_hours", 0) > 0 else None
