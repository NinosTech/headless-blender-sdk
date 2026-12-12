"""Bounded search for an unobstructed view of an opaque mesh assembly."""

from collections import Counter
from math import cos, radians, sin

import bpy
from mathutils import Vector

from .scene import aim, configure_camera
from .vision import _raycaster, coordinates, fit, mesh_names


def visibility(runtime, subjects, grid=128):
    """Count first hits against the silhouette that would be visible in isolation.

    Rays missing every object or hitting the subject first need no second cast.
    Only test rays through foreground objects again, with those objects hidden.
    """
    cast = _raycaster(runtime.scene)
    visible = 0
    candidates = []
    for j in range(grid):
        for i in range(grid):
            x, y = (i + 0.5) / grid, (j + 0.5) / grid
            hit, _, _, _, obj, _ = cast(x, y)
            if hit:
                if obj.name in subjects:
                    visible += 1
                else:
                    candidates.append((x, y, obj.name))

    blockers = Counter()
    if candidates:
        hidden = [
            o
            for name, o in runtime.objects.items()
            if name not in subjects and o.type == "MESH" and not o.hide_viewport
        ]
        try:
            for obj in hidden:
                obj.hide_viewport = True
            bpy.context.view_layer.update()
            isolated = _raycaster(runtime.scene)
            for x, y, name in candidates:
                if isolated(x, y)[0]:
                    blockers[name] += 1
        finally:
            for obj in hidden:
                obj.hide_viewport = False
            bpy.context.view_layer.update()
    return summarize(visible, blockers, grid)


def summarize(visible, blockers, grid):
    total = visible + sum(blockers.values())
    return {
        "fraction": visible / total if total else 0.0,
        "visible": visible,
        "samples": total,
        "sufficient": total >= 16,
        "grid": grid,
        "blockers": dict(blockers.most_common(8)),
    }


def _rings(limit):
    """Increasing angular budgets, including the exact user-specified endpoint."""
    yield 0.0
    if limit > 0:
        for angle in (
            5,
            10,
            15,
            20,
            25,
            30,
            37.5,
            45,
            55,
            67.5,
            80,
            95,
            110,
            125,
            145,
            165,
            180,
        ):
            yield min(angle, limit)
            if angle >= limit:
                break


def _apply(scene, camera):
    scene.camera.location = camera["location"]
    configure_camera(scene.camera.data, camera)
    aim(scene.camera, camera)
    bpy.context.view_layer.update()


def tilted(axis, basis, angle, phase):
    """Apply an angular offset in the camera's local tangent plane."""
    tilt, az = radians(angle), radians(phase)
    tangent = basis @ Vector((cos(az), sin(az), 0))
    return axis * cos(tilt) + tangent * sin(tilt)


def find_view(runtime, spec):
    """Rank a ring of poses cheaply, then verify and refine promising angles."""
    frame = next(r for r in spec["constraints"] if r["kind"] == "frame")
    subjects = mesh_names(runtime.nodes, [frame["subject"]])
    graph = bpy.context.evaluated_depsgraph_get()
    points = [
        coordinates(runtime.objects[name].evaluated_get(graph))
        for name in sorted(subjects)
    ]
    source, scene = spec["camera"], runtime.scene
    axis = (Vector(source["location"]) - Vector(source["target"])).normalized()
    basis = (-axis).to_track_quat("-Z", "Y")
    minimum = frame["min_visible"]
    result = {"camera": None, "tried": 0, "verified": 0}

    def candidate(angle, phase):
        # Only orientation is needed for the projection basis. Fit then sets
        # location and target together, keeping the lens and projection type.
        direction = tilted(axis, basis, angle, phase)
        # Fit must always start with the authored clipping planes and
        # orthographic stand-off, independent of the last candidate.
        configure_camera(scene.camera.data, source)
        scene.camera.location = source["location"]
        scene.camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
        bpy.context.view_layer.update()
        camera = fit(scene, points, source, frame["margin"])
        _apply(scene, camera)
        result["tried"] += 1
        return camera

    def verify(camera, angle, threshold):
        _apply(scene, camera)
        observed = visibility(runtime, subjects)
        result["verified"] += 1
        if observed["sufficient"] and observed["fraction"] >= threshold:
            result.update(camera=camera, visibility=observed, degrees=angle)
            return True
        if result["camera"] is None and (
            "visibility" not in result
            or observed["fraction"] > result["visibility"]["fraction"]
        ):
            result.update(visibility=observed, degrees=angle)
        return False

    try:
        lower = 0.0
        for angle in _rings(frame.get("max_orbit", 0)):
            promising = []
            phases = (0,) if angle in (0, 180) else (0, 180, 90, 45, 135, 270, 315, 225)
            for phase in phases:
                camera = candidate(angle, phase)
                if not angle:
                    promising.append((1.0, phase, camera))
                    break
                coarse = visibility(runtime, subjects, grid=24)
                if coarse["fraction"] >= minimum - 0.06 or not coarse["samples"]:
                    promising.append((coarse["fraction"], phase, camera))
            # Try the strongest directions first. Reserve fine probes for
            # wider rings rather than exhausting them on one near miss.
            for _, phase, camera in sorted(promising, key=lambda item: -item[0])[:2]:
                if not verify(camera, angle, minimum):
                    continue
                # Keep the verified result unless a closer view also passes.
                # Slight headroom mitigates aliasing at the occluder's edge.
                upper = angle
                for _ in range(4):
                    if upper - lower <= 1.0 or angle == 180:
                        break
                    mid = (lower + upper) / 2
                    if verify(candidate(mid, phase), mid, min(1, minimum + 0.015)):
                        upper = mid
                    else:
                        lower = mid
                return result
            lower = angle
        return result
    finally:
        _apply(scene, source)
