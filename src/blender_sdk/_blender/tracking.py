"""Derive camera tracks directly from evaluated geometry in one Blender request."""

import bpy
import numpy as np

from .animation import animated
from .vision import _extent, coordinates, fit, mesh_names


def _steady(scene, xyz, target, margin):
    """Minimum distance or orthographic scale about a fixed point of interest."""
    basis = np.asarray(scene.camera.matrix_world.to_3x3(), dtype=np.float64)
    local = (xyz - target) @ basis
    half = _extent(scene) * (1 - 2 * margin)
    lateral = np.abs(local[:, :2]) / half
    near_z, far_z = float(local[:, 2].max()), float(local[:, 2].min())
    data = scene.camera.data
    if data.type == "ORTHO":
        distance = near_z + 1
        scale = float(lateral.max()) * data.ortho_scale
    else:
        distance = max(float((lateral + local[:, 2:]).max()), near_z + 1e-4)
        scale = None
    return target, basis[:, 2], distance, scale, near_z, far_z


def follow(runtime, spec, options):
    scene = runtime.scene
    subject = options["subject"]
    subjects = sorted(mesh_names(runtime.nodes, [subject]))
    if not subjects:
        raise ValueError("camera tracking needs a subject containing geometry")
    camera = spec["camera"]
    margin = options["margin"]
    # Leave a narrow buffer for the round trip through Blender's float transforms.
    margin += (0.5 - margin) * 0.0001
    steady = options["mode"] == "steady"
    near, far = scene.camera.data.clip_start, scene.camera.data.clip_end
    poses = []
    requirements = []
    with animated(runtime, spec):
        for frame in options["frames"]:
            scene.frame_set(frame)
            graph = bpy.context.evaluated_depsgraph_get()
            xyz = np.concatenate(
                [
                    coordinates(runtime.objects[name].evaluated_get(graph))
                    for name in subjects
                ]
            )
            if steady:
                pivot = np.asarray(
                    runtime.objects[subject]
                    .evaluated_get(graph)
                    .matrix_world.translation,
                    dtype=np.float64,
                )
                if not requirements:
                    offset = (xyz.min(axis=0) + xyz.max(axis=0)) / 2 - pivot
                requirements.append(_steady(scene, xyz, pivot + offset, margin))
            else:
                pose = fit(scene, [xyz], camera, margin)
                near = min(near, pose.get("clip_start", near))
                far = max(far, pose.get("clip_end", far))
                poses.append(
                    {key: pose[key] for key in ("location", "target", "ortho_scale")}
                )
    if steady:
        # Share one distance across the shot so rotation and scale changes
        # cannot cause unwanted zooming. Preserve the sampled view directions.
        distance = max(1e-4, max(row[2] for row in requirements))
        scale = None
        if camera["ortho_scale"] is not None:
            scale = max(1e-5, max(row[3] for row in requirements))
        for target, direction, _, _, near_z, far_z in requirements:
            near = min(near, max(1e-6, (distance - near_z) / 2))
            far = max(far, (distance - far_z) * 1.1)
            poses.append(
                {
                    "location": (target + direction * distance).tolist(),
                    "target": target.tolist(),
                    "ortho_scale": scale,
                }
            )
    return {"poses": poses, "clip_start": near, "clip_end": far}
