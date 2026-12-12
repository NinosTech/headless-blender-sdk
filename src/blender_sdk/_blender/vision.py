"""Measurements use evaluated mesh vertices and Blender's own camera and ray casting."""

import bpy
import numpy as np
from mathutils import Vector

from .paths import clean_png
from .scene import aim, configure_camera

DIRECTIONS = {
    "front": (0, -1, 0),
    "back": (0, 1, 0),
    "left": (-1, 0, 0),
    "right": (1, 0, 0),
    "top": (0, 0, 1),
    "bottom": (0, 0, -1),
    "iso": (1, -1, 0.82),
}


def mesh_names(nodes, focus):
    """Include all descendants when a user picks a focus, even for a mesh parent."""
    if not focus:
        return {name for name, n in nodes.items() if n["geometry"]}
    missing = set(focus) - nodes.keys()
    if missing:
        raise ValueError(f"unknown focus nodes {sorted(missing)}")
    children = {}
    for name, node in nodes.items():
        children.setdefault(node["parent"], []).append(name)
    queue = list(focus)
    selected = set(focus)
    for key in queue:
        for child in children.get(key, ()):
            if child not in selected:
                queue.append(child)
                selected.add(child)
    return {name for name in selected if nodes[name]["geometry"]}


def coordinates(obj):
    """Copy the evaluated vertices once, then use vectorized world-space transforms."""
    xyz = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
    obj.data.vertices.foreach_get("co", xyz)
    matrix = np.asarray(obj.matrix_world, dtype=np.float64)
    return xyz.reshape((-1, 3)) @ matrix[:3, :3].T + matrix[:3, 3]


def _extent(scene):
    data = scene.camera.data
    corner = data.view_frame(scene=scene)[0]
    scale = 1 if data.type == "ORTHO" else abs(corner.z)
    return np.abs(np.array([corner.x, corner.y])) / scale


def _projection(scene, xyz):
    cam = scene.camera
    # Blender looks along -Z. Normalized image coordinates start in the top left.
    local = (xyz - np.array(cam.location)) @ np.asarray(cam.matrix_world.to_3x3())
    depth = -local[:, 2]
    lo, hi = float(depth.min()), float(depth.max())
    uv = local[:, :2] / _extent(scene)
    box = None
    if cam.data.type == "ORTHO" or lo > 0:
        if cam.data.type == "PERSP":
            uv = uv / depth[:, None]
        uv = uv * np.array([0.5, -0.5]) + 0.5
        box = [*uv.min(axis=0).tolist(), *uv.max(axis=0).tolist()]
    return {
        "box": box,
        "depth": [lo, hi],
        "depth_clipped": bool(lo < cam.data.clip_start or hi > cam.data.clip_end),
    }


def fit(scene, points, source, margin):
    """Find the tightest parallel camera move meeting the margin on both axes."""
    if not points:
        raise ValueError("framing requires a subject containing a mesh")
    cam = scene.camera
    basis = np.asarray(cam.matrix_world.to_3x3(), dtype=np.float64)
    half = _extent(scene) * (1 - 2 * margin)
    minimum, maximum = np.full(3, np.inf), np.full(3, -np.inf)
    plus, minus = np.full(2, -np.inf), np.full(2, np.inf)
    for xyz in points:
        p = xyz @ basis
        minimum = np.minimum(minimum, p.min(axis=0))
        maximum = np.maximum(maximum, p.max(axis=0))
        # Each vertex imposes two inequalities per lateral axis. Intersect them.
        plus = np.maximum(plus, (p[:, :2] + p[:, 2:] * half).max(axis=0))
        minus = np.minimum(minus, (p[:, :2] - p[:, 2:] * half).min(axis=0))
    center = (maximum + minimum) / 2
    result = dict(source)
    if cam.data.type == "ORTHO":
        scale = cam.data.ortho_scale * float(
            np.max((maximum[:2] - minimum[:2]) / (2 * half))
        )
        result["ortho_scale"] = max(scale, 1e-5)
        z = max(
            maximum[2] + 1, center[2] + (cam.location - Vector(source["target"])).length
        )
    else:
        center[:2] = (plus + minus) / 2
        z = max(float(np.max((plus - minus) / (2 * half))), maximum[2] + 1e-4)
    location = center.copy()
    location[2] = z
    result.update(
        location=(location @ basis.T).tolist(), target=(center @ basis.T).tolist()
    )
    near, far = float(z - maximum[2]), float(z - minimum[2])
    if near <= cam.data.clip_start:
        result["clip_start"] = max(1e-6, near * 0.5)
    if far >= cam.data.clip_end:
        result["clip_end"] = far * 1.1
    return result


def measure(runtime, spec, *, quality=False):
    scene = runtime.scene
    graph = bpy.context.evaluated_depsgraph_get()
    frame = next((r for r in spec.get("constraints", []) if r["kind"] == "frame"), None)
    subjects = mesh_names(runtime.nodes, [frame["subject"]]) if frame else set()
    report = {}
    points = []
    for name, original in runtime.objects.items():
        obj = original.evaluated_get(graph)
        info = {
            "type": obj.type,
            "world_matrix": [list(row) for row in obj.matrix_world],
        }
        if obj.type == "MESH":
            mesh = obj.data
            xyz = coordinates(obj)
            info.update(
                vertices=len(xyz),
                triangles=len(mesh.loop_triangles),
                bounds=[xyz.min(axis=0).tolist(), xyz.max(axis=0).tolist()],
                projection=_projection(scene, xyz),
            )
            if name in subjects:
                points.append(xyz)
            if quality:
                areas = np.empty(len(mesh.loop_triangles), dtype=np.float32)
                mesh.loop_triangles.foreach_get("area", areas)
                info["degenerate_triangles"] = int(np.count_nonzero(areas <= 0))
                edges = np.empty(len(mesh.loops), dtype=np.int32)
                mesh.loops.foreach_get("edge_index", edges)
                counts = np.bincount(edges, minlength=len(mesh.edges))
                info["boundary_edges"] = int(np.count_nonzero(counts == 1))
                info["nonmanifold_edges"] = int(
                    np.count_nonzero((counts > 2) | (counts == 0))
                )
        report[name] = info
    result = {"nodes": report}
    if frame and points:
        result["frame"] = {
            "subjects": sorted(subjects),
            "camera": fit(scene, points, spec["camera"], frame["margin"]),
        }
    return result


def _view(runtime, spec, options):
    scene = runtime.scene
    data = scene.camera.data
    camera = spec["camera"]
    view = options["view"]
    size = options["size"]
    w, h = scene.render.resolution_x, scene.render.resolution_y
    scene.render.resolution_x = max(4, round(w * size / max(w, h)))
    scene.render.resolution_y = max(4, round(h * size / max(w, h)))
    scene.cycles.samples = options["samples"]
    selected = mesh_names(runtime.nodes, options["focus"])
    if not selected:
        raise ValueError("preview needs at least one mesh in focus")
    if view != "camera":
        camera = {
            **camera,
            "location": DIRECTIONS[view],
            "target": (0, 0, 0),
            "ortho_scale": 1,
        }
        scene.camera.location = camera["location"]
        configure_camera(data, camera)
        aim(scene.camera, camera)
        bpy.context.view_layer.update()
    if view != "camera" or (options["focus"] and options["fit"]):
        graph = bpy.context.evaluated_depsgraph_get()
        points = [
            coordinates(runtime.objects[name].evaluated_get(graph))
            for name in sorted(selected)
        ]
        camera = fit(scene, points, camera, options["margin"])
        scene.camera.location = camera["location"]
        configure_camera(data, camera)
        aim(scene.camera, camera)
    if options["isolate"]:
        for name, obj in runtime.objects.items():
            if obj.type == "MESH" and name not in selected:
                obj.hide_render = True
                obj.hide_viewport = True
    bpy.context.view_layer.update()
    return camera, selected


def _raycaster(scene):
    graph = bpy.context.evaluated_depsgraph_get()
    cam = scene.camera
    matrix = cam.matrix_world.to_3x3()
    width, height = _extent(scene).tolist()
    ortho = cam.data.type == "ORTHO"
    near, far = cam.data.clip_start, cam.data.clip_end

    def cast(x, y):
        u, v = (2 * x - 1) * width, (1 - 2 * y) * height
        slope = Vector((0, 0, -1) if ortho else (u, v, -1))
        direction = matrix @ slope
        source = cam.location + near * direction
        if ortho:
            source += matrix @ Vector((u, v, 0))
        return scene.ray_cast(
            graph,
            source,
            direction.normalized(),
            distance=(far - near) * direction.length,
        )

    return cast


def vision(runtime, spec, options, folder):
    """Preview changes are transient. A failed call discards this worker's state."""
    scene = runtime.scene
    camera, selection = _view(runtime, spec, options)
    cast = _raycaster(scene)
    response = {"camera": camera, "focus": sorted(selection)}
    if "point" in options:
        hit, location, normal, face, obj, _ = cast(*options["point"])
        response["hit"] = (
            {
                "name": obj.name,
                "location": list(location),
                "normal": list(normal),
                "face": face,
            }
            if hit
            else None
        )
    else:
        width, height = scene.render.resolution_x, scene.render.resolution_y
        # Sample at pixel centers. Index 0 is the background. Names are stable across views.
        longest = min(options["grid"], max(width, height))
        w, h = (
            max(1, round(width * longest / max(width, height))),
            max(1, round(height * longest / max(width, height))),
        )
        names = sorted(name for name, n in runtime.nodes.items() if n["geometry"])
        ids = {name: i + 1 for i, name in enumerate(names)}
        mask = np.zeros((h, w), dtype="<u4")
        for j in range(h):
            for i in range(w):
                hit, _, _, _, obj, _ = cast((i + 0.5) / w, (j + 0.5) / h)
                if hit:
                    mask[j, i] = ids[obj.name]
        mask.tofile(folder / "mask.bin")
        response.update(size=[width, height], grid=[w, h], names=names)
        scene.render.filepath = str(folder / "preview.png")
        if "FINISHED" not in bpy.ops.render.render(write_still=True):
            raise RuntimeError("preview render failed")
        clean_png(folder / "preview.png")
    if options["isolate"]:
        for obj in runtime.objects.values():
            obj.hide_viewport = False
            obj.hide_render = False
    # sync() always restores authored camera and render settings before the next request.
    return response


def surface_pairs(runtime, report, pairs):
    """Additional triangle surface evidence for bounded, explicit mesh pairs."""
    from mathutils.bvhtree import BVHTree

    trees = {}

    def tree(name):
        if name not in trees:
            obj = runtime.objects[name].evaluated_get(
                bpy.context.evaluated_depsgraph_get()
            )
            vertices = coordinates(obj)
            triangles = [tuple(tri.vertices) for tri in obj.data.loop_triangles]
            trees[name] = BVHTree.FromPolygons(
                vertices.tolist(), triangles, all_triangles=True
            )
        return trees[name]

    results = []
    for a, b in pairs:
        x, y = report["nodes"][a], report["nodes"][b]
        info = {"nodes": [a, b], "intersecting_surfaces": None}
        if a == b:
            info["skipped"] = "same object"
        elif x["type"] != "MESH" or y["type"] != "MESH":
            info["skipped"] = "choose two meshes for triangle intersection"
        elif any(
            x["bounds"][0][i] > y["bounds"][1][i]
            or y["bounds"][0][i] > x["bounds"][1][i]
            for i in range(3)
        ):
            info["intersecting_surfaces"] = False
        elif x["triangles"] + y["triangles"] > 100000:
            info["skipped"] = "pair exceeds the triangle inspection limit"
        else:
            overlap = tree(a).overlap(tree(b))
            info["intersecting_surfaces"] = bool(overlap)
            info["triangle_pairs"] = len(overlap)
        results.append(info)
    return results
