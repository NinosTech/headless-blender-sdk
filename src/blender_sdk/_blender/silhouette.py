"""Reuse one local triangle tree per moving assembly over a camera search."""

from bisect import bisect_right
from collections import Counter, defaultdict

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

from .visibility import summarize, visibility
from .vision import _extent, coordinates


def moving_roots(runtime, spec):
    """Group meshes by their nearest animated ancestor, including the mesh itself."""
    moving = {t["object"] for t in spec.get("timeline", {}).get("tracks", ())}
    roots = {}
    for name, obj in runtime.objects.items():
        if obj.type != "MESH":
            continue
        root = name
        while root and root not in moving:
            root = runtime.nodes[root]["parent"]
        roots[name] = root
    return roots


class _Layer:
    """All geometry in an assembly has constant coordinates relative to its root."""

    def __init__(self, root, objects):
        self.root = root
        vertices, triangles = [], []
        self.ends, self.names = [], []
        base = count = 0
        if root:
            inverse = np.asarray(root.matrix_world.inverted(), dtype=np.float64)
        for obj in objects:
            xyz = coordinates(obj)
            if root:
                xyz = xyz @ inverse[:3, :3].T + inverse[:3, 3]
            faces = obj.data.loop_triangles
            indices = np.empty(len(faces) * 3, dtype=np.int32)
            faces.foreach_get("vertices", indices)
            vertices.append(xyz)
            triangles.append(indices.reshape(-1, 3) + base)
            base += len(xyz)
            count += len(faces)
            self.names.append(obj.name)
            self.ends.append(count)
        self.tree = BVHTree.FromPolygons(
            np.concatenate(vertices).tolist(),
            np.concatenate(triangles).tolist(),
            all_triangles=True,
        )

    def trace(self, camera, extent, grid, depth, hits, target):
        matrix = camera.matrix_world
        if self.root:
            matrix = self.root.matrix_world.inverted() @ matrix
        origin = matrix.translation
        right, up, back = matrix.to_3x3().col
        forward = -back
        ortho = camera.data.type == "ORTHO"
        near = camera.data.clip_start
        columns = [right * (extent[0] * ((2 * i + 1) / grid - 1)) for i in range(grid)]
        ray_cast = self.tree.ray_cast
        for j in range(grid):
            row = up * (extent[1] * (1 - (2 * j + 1) / grid))
            index = j * grid - 1
            for col in columns:
                index += 1
                if not target and hits[index] is None:
                    continue
                lateral = row + col
                direction = forward if ortho else forward + lateral
                source = origin + near * direction
                if ortho:
                    source += lateral
                # Depth is in camera-space units. Nonuniform parent scales change
                # ray length when transformed to the assembly's coordinates.
                factor = direction.length
                _, _, face, distance = ray_cast(
                    source, direction / factor, depth[index] * factor
                )
                if face is not None:
                    depth[index] = distance / factor
                    hits[index] = (
                        True if target else self.names[bisect_right(self.ends, face)]
                    )


class Silhouette:
    """First-hit depth of the isolated subject, then nearer foreground surfaces."""

    def __init__(self, runtime, subjects, roots):
        self.runtime = runtime
        self.subjects = subjects
        self.layers = []
        groups = defaultdict(list)
        graph = bpy.context.evaluated_depsgraph_get()
        count = 0
        for name, root in roots.items():
            obj = runtime.objects[name].evaluated_get(graph)
            groups[name in subjects, root].append(obj)
            count += len(obj.data.loop_triangles)
        # A ray per independent tree can cost more than Blender's whole-scene
        # acceleration structure. Avoid duplicating very large meshes as well.
        if len(groups) > 6 or count > 500000:
            return
        for target in (True, False):
            for (is_subject, root), objects in groups.items():
                if is_subject == target:
                    self.layers.append(
                        (target, _Layer(runtime.objects.get(root), objects))
                    )

    def sample(self, grid):
        if not self.layers:
            return visibility(self.runtime, self.subjects, grid)
        scene = self.runtime.scene
        camera = scene.camera
        depth = [camera.data.clip_end - camera.data.clip_start] * (grid * grid)
        hits = [None] * (grid * grid)
        extent = _extent(scene).tolist()
        for target, layer in self.layers:
            layer.trace(camera, extent, grid, depth, hits, target)
        blockers = Counter(h for h in hits if isinstance(h, str))
        return summarize(hits.count(True), blockers, grid)


def sweep(runtime, spec, options):
    """Measure the authored path using the very same native actions as export."""
    from .animation import animated
    from .vision import mesh_names

    subjects = mesh_names(runtime.nodes, [options["subject"]])
    if not subjects:
        raise ValueError("visibility requires a subject with geometry")
    roots = moving_roots(runtime, spec)
    rows = []
    with animated(runtime, spec):
        sampler = Silhouette(runtime, subjects, roots)
        for frame in options["frames"]:
            runtime.scene.frame_set(frame)
            rows.append({"frame": frame, **sampler.sample(options["grid"])})
    return rows
