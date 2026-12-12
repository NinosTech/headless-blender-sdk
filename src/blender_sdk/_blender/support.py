"""Vertical separation of evaluated triangle surfaces over shared XY area."""

from itertools import pairwise

import bpy
import numpy as np

from .vision import coordinates, mesh_names


def _area(a, b, p):
    """Twice the signed area of a triangle projected on the XY plane."""
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _contact(subject, target):
    """Clip the subject triangle against the three vertical walls of the target.

    Both heights are affine over the resulting convex polygon, so the smallest
    difference occurs at a vertex. This includes edge crossings that vertex
    rays miss. Interpolate subject Z during clipping and target Z afterwards.
    """
    a, b, c = target
    determinant = _area(a, b, c)
    polygon = subject
    for u, v in ((a, b), (b, c), (c, a)):
        clipped = []
        prev = polygon[-1]
        d0 = _area(u, v, prev)
        for point in polygon:
            d1 = _area(u, v, point)
            if (d1 < 0) != (d0 < 0):
                t = d0 / (d0 - d1)
                clipped.append(tuple(x + t * (y - x) for x, y in zip(prev, point)))
            if d1 >= 0:
                clipped.append(point)
            prev, d0 = point, d1
        if len(clipped) < 3:
            return None
        polygon = clipped
    area = sum(abs(_area(polygon[0], p, q)) for p, q in pairwise(polygon[1:]))
    if area <= 1e-12 * min(determinant, _area(*subject)):
        return None
    best = None
    for p in polygon:
        height = (
            a[2]
            + (_area(c, a, p) * (b[2] - a[2]) + _area(a, b, p) * (c[2] - a[2]))
            / determinant
        )
        candidate = (p[2] - height, p, height)
        if best is None or candidate[0] < best[0]:
            best = candidate
    return best


class _Budget:
    """Aggregate bounds for one worker request, including all rules."""

    def __init__(self):
        self.triangles = 500_000
        self.pairs = 20_000_000
        self.clips = 100_000

    def charge(self, field, count):
        left = getattr(self, field) - count
        if left < 0:
            raise ValueError(
                f"support {field} budget exceeded; use simpler contact meshes"
            )
        setattr(self, field, left)


class _Surface:
    def __init__(self, obj, budget):
        mesh = obj.data
        budget.charge("triangles", len(mesh.loop_triangles))
        indices = np.empty(3 * len(mesh.loop_triangles), dtype=np.int32)
        mesh.loop_triangles.foreach_get("vertices", indices)
        tri = coordinates(obj)[indices].reshape((-1, 3, 3))
        u, v = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
        area = u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]
        # Normalize projected winding. Vertical triangles have no support area.
        reverse = area < 0
        tri[reverse] = tri[reverse, ::-1]
        self.tri = tri[area != 0]
        self.lo = self.tri.min(axis=1)
        self.hi = self.tri.max(axis=1)


def _closest(above, below, budget):
    budget.charge("pairs", len(above.tri) * len(below.tri))
    # Keep the Python loop on the smaller side. Reject disjoint footprints in
    # vectorized batches before clipping, including edge-only contact.
    swap = len(above.tri) > len(below.tri)
    outer, inner = (below, above) if swap else (above, below)
    best = None
    for tri, lo, hi in zip(outer.tri, outer.lo, outer.hi):
        mask = (
            (inner.hi[:, 0] > lo[0])
            & (inner.lo[:, 0] < hi[0])
            & (inner.hi[:, 1] > lo[1])
            & (inner.lo[:, 1] < hi[1])
        )
        if best:
            bound = inner.lo[:, 2] - hi[2] if swap else lo[2] - inner.hi[:, 2]
            mask &= bound < best[0]
        candidates = np.flatnonzero(mask)
        budget.charge("clips", len(candidates))
        first = tri.tolist()
        for j in candidates:
            second = inner.tri[j].tolist()
            contact = _contact(second, first) if swap else _contact(first, second)
            if contact and (best is None or contact[0] < best[0]):
                best = contact
    return best


def measure_supports(runtime, rules, measured):
    graph = bpy.context.evaluated_depsgraph_get()
    cache = {}
    budget = _Budget()

    def surface(name):
        if name not in cache:
            cache[name] = _Surface(runtime.objects[name].evaluated_get(graph), budget)
        return cache[name]

    def measure(rule):
        subjects = mesh_names(runtime.nodes, [rule["subject"]])
        targets = mesh_names(runtime.nodes, [rule["target"]])
        if subjects & targets:
            raise ValueError("support subtrees must be disjoint")
        if not subjects or not targets:
            raise ValueError("support needs geometry on both sides")
        if len(subjects) * len(targets) > 4096:
            raise ValueError("support mesh pair limit exceeded")
        # A pair cannot be closer vertically than the gap between its world
        # bounds. Check the most promising pair first, then skip entire meshes.
        pairs = []
        for a in subjects:
            al, ah = measured[a]["bounds"]
            for b in targets:
                bl, bh = measured[b]["bounds"]
                if all(ah[i] > bl[i] and bh[i] > al[i] for i in range(2)):
                    pairs.append((al[2] - bh[2], a, b))
        result = None
        for bound, a, b in sorted(pairs):
            if result is not None and bound >= result["gap"]:
                break
            contact = _closest(surface(a), surface(b), budget)
            if contact and (result is None or contact[0] < result["gap"]):
                gap, (x, y, z), height = contact
                result = {
                    "gap": gap,
                    "subject_mesh": a,
                    "target_mesh": b,
                    "xy": [x, y],
                    "subject_z": z,
                    "target_z": height,
                }
        if result is None:
            raise ValueError("no shared XY support area")
        return result

    results = {}
    for rule in rules:
        try:
            results[rule["name"]] = measure(rule)
        except ValueError as exc:
            results[rule["name"]] = {"error": str(exc)}
    return results
