"""Independent Blender-side scorer. No SDK imports. Run in background mode."""

import argparse
import json
import math
import runpy
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector


def center(points):
    return Vector(
        [(min(p[i] for p in points) + max(p[i] for p in points)) / 2 for i in range(3)]
    )


def blender_fit(scene, points, direction):
    # Use a narrower field of view for the fit, then restore the requested lens.
    camera = scene.camera
    camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    lens = camera.data.lens
    camera.data.lens = lens / 0.8
    bpy.context.view_layer.update()
    pos, _ = camera.camera_fit_coords(
        bpy.context.evaluated_depsgraph_get(), [v for p in points for v in p]
    )
    camera.data.lens = lens
    return pos, pos - direction


def copilot_fit(module, scene, points, direction):
    # Same aim point, conventions and pose functions as the static shot mutator.
    origin = center(points)
    angle = math.degrees(math.atan2(direction.x, direction.y))
    elevation = math.degrees(math.asin(direction.z))
    aspect = scene.render.resolution_y / scene.render.resolution_x
    lens = scene.camera.data.lens
    distance = module["fit_distance"](
        points, origin, angle, elevation, lens, aspect, 0.8
    )
    return Vector(
        module["camera_position"](origin, max(distance, 0.5), angle, elevation)
    ), origin


def sketch_direction(checkout, scene):
    # Use Blender's loaded objects instead of an OBJ round trip. The coverage
    # algorithm, sampling and choice of one view run in the unmodified script.
    from core.blender import bl_scene

    objects = [o for o in scene.objects if o.type == "MESH"]
    load, argv = bl_scene.load_scene, sys.argv
    script = checkout / "components/camera/bl_cover.py"
    try:
        bl_scene.load_scene = lambda _: (scene, objects, [], objects, {}, None)
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            sys.argv = [str(script), "--", folder, "obj=Subject", "add=1", "write=1"]
            runpy.run_path(str(script))
            output = Path(folder) / "cameras.json"
            if not output.exists():
                return None
            sample = json.loads(output.read_text())[0]
            return Matrix(sample["matrix_world"]).to_3x3().col[2].normalized()
    finally:
        bl_scene.load_scene, sys.argv = load, argv


def visible_ratio(scene, obstacles, resolution):
    """Full-scene vs subject-only first-hit masks on a fresh pixel lattice."""
    if not obstacles:
        return 1.0
    render, cam = scene.render, scene.camera
    width, height = render.resolution_x, render.resolution_y
    scale = resolution / max(width, height)
    nx, ny = max(1, round(width * scale)), max(1, round(height * scale))
    frustum = cam.data.view_frame(scene=scene)
    right, top, z = max(p.x for p in frustum), max(p.y for p in frustum), frustum[0].z
    basis = cam.matrix_world.to_3x3()
    near, far = cam.data.clip_start, cam.data.clip_end
    rays = []
    obstacle_names = {o.name for o in obstacles}
    for ob in obstacles:
        ob.hide_viewport = True
    try:
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        for j in range(ny):
            y = top * ((2 * j + 1) / ny - 1)
            for i in range(nx):
                x = right * ((2 * i + 1) / nx - 1)
                ray = basis @ Vector((x, y, z)) / -z
                source = cam.location + near * ray
                distance = (far - near) * ray.length
                ray.normalize()
                if scene.ray_cast(graph, source, ray, distance=distance)[0]:
                    rays.append((source, ray, distance))
    finally:
        for ob in obstacles:
            ob.hide_viewport = False
        bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    seen = 0
    for source, ray, distance in rays:
        hit, _, _, _, ob, _ = scene.ray_cast(graph, source, ray, distance=distance)
        seen += hit and ob.name not in obstacle_names
    return seen / max(len(rays), 1)


def score(scene, points, obstacles, direction, pose, group, resolution):
    if pose is None:
        return {"status": "declined" if group == "sealed" else "missed"}
    cam = scene.camera
    pos, aim = pose
    cam.location = pos
    cam.rotation_euler = (aim - pos).to_track_quat("-Z", "Y").to_euler()
    bpy.context.view_layer.update()
    delta = math.degrees(direction.angle((pos - aim).normalized()))
    coords = [world_to_camera_view(scene, cam, p) for p in points]
    depth = all(cam.data.clip_start <= p.z <= cam.data.clip_end for p in coords)
    left, right = min(p.x for p in coords), max(p.x for p in coords)
    bottom, top = min(p.y for p in coords), max(p.y for p in coords)
    fill = max(right - left, top - bottom)
    pad = min(left, bottom, 1 - right, 1 - top)
    ratio = visible_ratio(scene, obstacles, resolution)
    framed = depth and pad >= 0.075 - 1e-5 and 0.75 - 1e-5 <= fill <= 0.85 + 1e-5
    passes = framed and ratio >= 0.9 and (group != "clear" or delta <= 0.1)
    if group == "sealed":
        assert ratio == 0, "fixture invalid: subject visible through enclosure"
    return {
        "status": "pass" if passes else "invalid",
        "framed": framed,
        "fill": round(fill, 5),
        "padding": round(pad, 5),
        "visible": round(ratio, 5),
        "degrees": round(delta, 2),
    }


def native_orbit(scene, points, obstacles, direction):
    """A hand-written bpy control with the same brief and its own search grid."""
    views = []
    base = math.atan2(direction.y, direction.x)
    for pitch in (0, 15, -15, 30, -30, 45, -45, 60, -60, 75, -75):
        el = math.radians(pitch)
        for yaw in range(-165, 181, 15):
            az = base + math.radians(yaw)
            views.append(
                Vector(
                    (
                        math.cos(az) * math.cos(el),
                        math.sin(az) * math.cos(el),
                        math.sin(el),
                    )
                )
            )
    for view in sorted(views, key=direction.angle)[:130]:
        pos, aim = blender_fit(scene, points, view)
        scene.camera.location = pos
        bpy.context.view_layer.update()
        if (
            visible_ratio(scene, obstacles, 32) >= 0.85
            and visible_ratio(scene, obstacles, 96) >= 0.90
        ):
            return pos, aim
    return None


def poses(case, scene, points, boxes, direction, obstacles, rivals):
    for method in ("fixed", "search"):
        if method in case:
            cam = case[method].get("camera")
            yield (
                method,
                (Vector(cam["location"]), Vector(cam["target"])) if cam else None,
            )
    yield "blender", blender_fit(scene, points, direction)
    if not case["name"].startswith("clear"):
        yield "blender_orbit", native_orbit(scene, points, obstacles, direction)
    if rivals:
        module = runpy.run_path(str(rivals / "halilogia/core/camera_paths.py"))
        yield "copilot", copilot_fit(module, scene, boxes, direction)
        yield "copilot_vertices", copilot_fit(module, scene, points, direction)
        if not case["name"].startswith("clear"):
            view = sketch_direction(rivals / "alexderbin", scene)
            yield "coverage_blender", blender_fit(scene, points, view) if view else None


def judge(folder, case, rivals):
    name = case["name"]
    group = name.split("-")[0]
    bpy.ops.wm.open_mainfile(
        filepath=str(folder / name / "scene.blend"), use_scripts=False
    )
    scene = bpy.context.scene
    camera = scene.camera
    direction = camera.matrix_world.to_3x3().col[2].normalized()
    root = scene.objects["Subject"]
    targets = [ob for ob in [root, *root.children_recursive] if ob.type == "MESH"]
    obstacles = [ob for ob in scene.objects if ob.type == "MESH" and ob not in targets]
    graph = bpy.context.evaluated_depsgraph_get()
    meshes = [ob.evaluated_get(graph) for ob in targets]
    points = [ob.matrix_world @ v.co for ob in meshes for v in ob.data.vertices]
    boxes = [ob.matrix_world @ Vector(c) for ob in meshes for c in ob.bound_box]
    results = {}
    for method, pose in poses(case, scene, points, boxes, direction, obstacles, rivals):
        results[method] = score(scene, points, obstacles, direction, pose, group, 192)
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--rivals", type=Path, help="Opt in to running pinned third-party code"
    )
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])
    if args.rivals:
        args.rivals = args.rivals.resolve()
        sys.path.insert(0, str(args.rivals / "alexderbin"))
    folder = args.folder.resolve()
    data = json.loads((folder / "cases.json").read_text())
    results = {}
    for case in data["cases"]:
        results[case["name"]] = judge(folder, case, args.rivals)
        print(
            case["name"],
            {k: v["status"] for k, v in results[case["name"]].items()},
            flush=True,
        )
    report = {
        "seed": data["seed"],
        "blender": bpy.app.version_string,
        "results": results,
    }
    (folder / "scores.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
