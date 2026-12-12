# SPDX-License-Identifier: GPL-3.0-or-later
"""Proportional editing for G / R / S of anchors: the anchors around the selection follow
the transform by a falloff of their distance to it, as Blender's own proportional editing.

Blender's rules (editors/transform/transform_generics.cc, calculatePropRatio):
  - the distance of an anchor is to the NEAREST selected anchor (rdist), or, Connected, the shortest path to one along
    the curves' segments (dist); Projected (Blender's "Projected from View") measures on the view plane;
  - beyond the radius the anchor stays where it started; inside, d = (radius - dist) / radius and the factor is the
    falloff's curve of d (falloff() below, the same formulas);
  - Move offsets an anchor by factor x the move, Scale by 1 + factor x (s - 1) (both linear: a lerp from the start to
    the fully transformed position), Rotate turns it by factor x the angle about the same pivot.

The anchors that may follow are those of the curves in the same groups as the transformed ones, as the viewport shows
them (workCurves). The anchors that never follow: those of the transform itself, the anchors attached to a curve
(a.att: their curve holds them), the anchors shared with a curve of another group (a weld, a crown), and the anchors
of hidden curves and of the rings of a NURBS disc. Frozen handles (c.ovr) of a following
anchor turn / stretch by its share of the transform. Everything is set from where the drag started (absolute, not by
increments), so changing the radius mid-drag recomputes from the start."""
import heapq
import math
import random

from .curves import markAnchorsDirty
from .groups import shownCurves
from .mat4 import Quat, applyQuaternion, applyMatrix3, applyMatrix4, mat3_from_mat4
from .vec3 import Vec3

FALLOFFS = ('SMOOTH', 'SPHERE', 'ROOT', 'INVERSE_SQUARE', 'SHARP', 'LINEAR', 'CONSTANT', 'RANDOM')


def falloff(kind, d, rnd=None):
    """the factor of falloff `kind` (Blender's proportional_edit_falloff) at d = (radius - dist) / radius in [0, 1]"""
    d = max(0.0, min(1.0, d))
    if kind == 'SHARP':
        return d * d
    if kind == 'SMOOTH':
        return min(1.0, 3.0 * d * d - 2.0 * d * d * d)
    if kind == 'ROOT':
        return math.sqrt(d)
    if kind == 'LINEAR':
        return d
    if kind == 'CONSTANT':
        return 1.0
    if kind == 'SPHERE':
        return math.sqrt(max(0.0, 2 * d - d * d))
    if kind == 'RANDOM':
        return (rnd.random() if rnd is not None else random.random()) * d
    if kind == 'INVERSE_SQUARE':
        return d * (2.0 - d)
    raise ValueError(f'proportional falloff {kind!r}')


def workCurves(P, moved):
    """the curves whose anchors may follow a transform of the anchors `moved`: of the curves the viewport shows with
    them selected (groups.shownCurves: visible, shown by their group's mode, not a disc's ring), those in the groups of
    the curves holding them (the root level counts as one) — never a curve of another group, shown or not"""
    ids = [a.id for a in moved]
    idset = set(ids)
    home = {c.parent for c in P.curves() if any(a.id in idset for a in c.anchors)}
    return [c for c in shownCurves(P, (), ids)[0] if c.parent in home]


def _kept(P, curves):
    """the anchors that also lie on a curve outside `curves` (a weld to another group, a crown's anchor): they stay, so
    nothing outside the working groups moves"""
    inside = {c.id for c in curves}
    return {a for c in P.curves() if c.id not in inside for a in c.anchors}


def _flat(v, n):
    """v without its component along the unit n (the view plane): Blender's Projected from View"""
    if n is None:
        return v
    k = v.dot(n)
    return v.clone().addScaledVector(n, -k)


def distances(P, moved, radius, connected=False, view_n=None, starts=None):
    """{anchor: distance} of the anchors within `radius` of the anchors `moved`, moved excluded; the moved anchors
    measured where `starts` puts them (where the drag started; default: where they are). Connected: along the curves'
    segments (Dijkstra from every moved anchor); else straight, to the nearest moved anchor. `view_n`: the unit view
    direction (model space) for Projected."""
    moved = list(moved)
    if not moved or radius <= 0:
        return {}
    at = {a: (s if s is not None else a.pos) for a, s in zip(moved, starts if starts is not None else [None] * len(moved))}
    moved_set = set(moved)
    curves = workCurves(P, moved)
    kept = _kept(P, curves)

    def pos(a):
        return at.get(a, a.pos)
    if connected:
        nbr = {}
        for c in curves:
            A = c.anchors; n = len(A)
            for i in range(n - 1 + (1 if c.closed and n > 2 else 0)):
                a = A[i]; b = A[(i + 1) % n]
                if a is b:
                    continue
                w = _flat(pos(b).clone().sub(pos(a)), view_n).length()
                nbr.setdefault(a, []).append((b, w)); nbr.setdefault(b, []).append((a, w))
        best = {a: 0.0 for a in moved}
        heap = [(0.0, i, a) for i, a in enumerate(moved)]
        heapq.heapify(heap); k = len(heap)
        while heap:
            d, _i, a = heapq.heappop(heap)
            if d > best.get(a, math.inf):
                continue
            for b, w in nbr.get(a, ()):
                nd = d + w
                if nd <= radius and nd < best.get(b, math.inf):
                    best[b] = nd; k += 1
                    heapq.heappush(heap, (nd, k, b))
        return {a: d for a, d in best.items() if a not in moved_set and a not in kept}
    # straight: a box around the moved anchors first (most of the hair is far)
    mp = [at[m] for m in moved]
    lo = [min(getattr(p, k) for p in mp) - radius for k in 'xyz']
    hi = [max(getattr(p, k) for p in mp) + radius for k in 'xyz']
    out = {}; seen = set()
    r2 = radius * radius
    for c in curves:
        for a in c.anchors:
            if a in moved_set or a in kept or id(a) in seen:
                continue
            seen.add(id(a))
            p = a.pos
            if view_n is None and not (lo[0] <= p.x <= hi[0] and lo[1] <= p.y <= hi[1] and lo[2] <= p.z <= hi[2]):
                continue
            best = math.inf
            for m in mp:
                v = _flat(p.clone().sub(m), view_n)
                d2 = v.lengthSq()
                if d2 < best:
                    best = d2
            if best <= r2:
                out[a] = math.sqrt(best)
    return out


class Proportional:
    """the anchors that follow a G / R / S (`st`: edit.GizmoDrag) and their factors, built at the start of a drag; step(), restore()"""

    def __init__(self, P, st, radius, kind='SMOOTH', connected=False, view_n=None, seed=0):
        self.P = P
        self.follow = []                                            # [(anchor, start pos, factor)]
        self.handles = []                                           # [(override, in start, out start, factor)]
        self.radius = radius
        d = distances(P, st.list, radius, connected, view_n, starts=st.starts)   # (from where the drag started: a radius changed mid-drag)
        rnd = random.Random(seed)
        for a in sorted(d, key=lambda x: x.id):                     # (Random: the same factors for the same anchors)
            if a.att is not None:
                continue
            f = falloff(kind, (radius - d[a]) / radius, rnd) if radius > 0 else 0.0
            if f > 0.0:
                self.follow.append((a, a.pos.clone(), f))
        fac = {a.id: f for a, _s, f in self.follow}
        for c in P.curves():
            for aid, o in c.ovr.items():
                if aid in fac:
                    self.handles.append((o, o.in_.clone() if o.in_ is not None else None,
                                         o.out.clone() if o.out is not None else None, fac[aid]))

    @property
    def anchors(self):
        return [a for a, _s, _f in self.follow]

    def restore(self):
        """every following anchor and frozen handle back where the drag started"""
        for a, s, _f in self.follow:
            a.pos.copy(s)
        for o, i, u, _f in self.handles:
            if i is not None:
                o.in_.copy(i)
            if u is not None:
                o.out.copy(u)

    def step(self, st, M, result):
        """the following anchors after the whole transform `M` (edit.gizmoMatrix of `result` = (pos, quat, scale) about
        st.pos), each by its share. Marks their curves dirty."""
        if not self.follow:
            return
        rot = None
        if st.mode == 'rotate':
            D = result[1].clone().multiply(st.quat.clone().invert()).normalize()   # the turn of the whole drag
            w = max(-1.0, min(1.0, D.w)); s_ = math.sqrt(max(0.0, 1 - w * w))
            ang = 2 * math.acos(w)
            if s_ > 1e-12:
                rot = (Vec3(D.x / s_, D.y / s_, D.z / s_), ang, result[0].clone().sub(st.pos))
        M3 = mat3_from_mat4(M)
        for a, s, f in self.follow:
            if rot is not None:
                axis, ang, dpos = rot
                q = Quat().setFromAxisAngle(axis, ang * f)
                v = applyQuaternion(s.clone().sub(st.pos), q)
                a.pos.copy(st.pos).add(v).addScaledVector(dpos, f)
            elif st.mode == 'rotate':                               # (no turn yet)
                a.pos.copy(s)
            else:
                full = applyMatrix4(s.clone(), M)
                a.pos.copy(s).lerp(full, f)
        for o, i, u, f in self.handles:
            for cur, h0 in ((o.in_, i), (o.out, u)):
                if h0 is None or cur is None:
                    continue
                if rot is not None:
                    cur.copy(applyQuaternion(h0.clone(), Quat().setFromAxisAngle(rot[0], rot[1] * f)))
                elif st.mode == 'rotate':
                    cur.copy(h0)
                else:
                    cur.copy(h0).lerp(applyMatrix3(h0.clone(), M3), f)
        markAnchorsDirty(self.P, self.anchors)
        self.P.rev += 1
