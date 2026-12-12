"""Derive camera tracks directly from evaluated geometry in one Blender request."""

import bpy
import numpy as np
from _motion import Motion
from mathutils import Vector

from .animation import animated
from .silhouette import Silhouette, moving_roots
from .visibility import _apply, _rings, tilted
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


class _Shot:
    """An angular correction is shared across the trajectory, never chosen per frame."""

    def __init__(self, runtime, spec, options):
        self.runtime = runtime
        self.scene = runtime.scene
        self.subject = options["subject"]
        self.subjects = mesh_names(runtime.nodes, [self.subject])
        if not self.subjects:
            raise ValueError("camera tracking needs a subject containing geometry")
        self.frames = options["frames"]
        self.steady = options["mode"] == "steady"
        self.offset = None
        margin = options["margin"]
        self.margin = margin + (0.5 - margin) * 0.0001
        self.minimum = options["min_visible"]
        self.limit = options["max_orbit"]
        roots = moving_roots(runtime, spec)
        self.silhouette = (
            Silhouette(runtime, self.subjects, roots) if self.minimum else None
        )
        self.static_subject = all(roots[n] is None for n in self.subjects)
        self.cached_xyz = None
        motion = Motion(spec)
        camera = spec["camera"]
        self.views = {}
        for frame in self.frames:
            changes = motion.sample(frame).get(camera["name"], {})
            self.views[frame] = {**camera, **changes}

    def _orient(self, frame, angle, phase):
        camera = self.views[frame]
        self.scene.frame_set(frame)
        if angle:
            axis = Vector(camera["location"]) - Vector(camera["target"])
            if axis.length < 1e-8:
                raise ValueError(f"camera is at its own target on frame {frame}")
            basis = (-axis).to_track_quat("-Z", "Y")
            direction = tilted(axis.normalized(), basis, angle, phase)
            camera = {
                **camera,
                "location": Vector(camera["target"]) + direction * axis.length,
            }
        _apply(self.scene, camera)
        return camera

    def fit_path(self, frames, angle, phase):
        poses, requirements = {}, []
        source = self.views[self.frames[0]]
        near, far = source.get("clip_start", 0.1), source.get("clip_end", 100)
        for frame in frames:
            camera = self._orient(frame, angle, phase)
            graph = bpy.context.evaluated_depsgraph_get()
            xyz = self.cached_xyz
            if xyz is None:
                xyz = np.concatenate(
                    [
                        coordinates(self.runtime.objects[name].evaluated_get(graph))
                        for name in sorted(self.subjects)
                    ]
                )
                if self.static_subject:
                    self.cached_xyz = xyz
            if self.steady:
                root = self.runtime.objects[self.subject].evaluated_get(graph)
                pivot = np.asarray(root.matrix_world.translation, dtype=np.float64)
                if self.offset is None:
                    self.offset = (xyz.min(axis=0) + xyz.max(axis=0)) / 2 - pivot
                requirements.append(
                    _steady(self.scene, xyz, pivot + self.offset, self.margin)
                )
            else:
                pose = fit(self.scene, [xyz], camera, self.margin)
                near = min(near, pose.get("clip_start", near))
                far = max(far, pose.get("clip_end", far))
                poses[frame] = {
                    k: pose[k] for k in ("location", "target", "ortho_scale")
                }
        if self.steady:
            distance = max(1e-4, max(row[2] for row in requirements))
            scale = None
            if source["ortho_scale"] is not None:
                scale = max(1e-5, max(row[3] for row in requirements))
            for frame, (target, direction, _, _, near_z, far_z) in zip(
                frames, requirements, strict=True
            ):
                near = min(near, max(1e-6, (distance - near_z) / 2))
                far = max(far, (distance - far_z) * 1.1)
                poses[frame] = {
                    "location": (target + direction * distance).tolist(),
                    "target": target.tolist(),
                    "ortho_scale": scale,
                }
        return {"poses": poses, "clip_start": near, "clip_end": far}

    def observe(self, path, frame, grid):
        self.scene.frame_set(frame)
        _apply(
            self.scene,
            {
                **self.views[frame],
                **path["poses"][frame],
                "clip_start": path["clip_start"],
                "clip_end": path["clip_end"],
            },
        )
        return {"frame": frame, **self.silhouette.sample(grid)}

    def _check(self, path, order):
        """The most difficult frames run first, so a bad path is cheap to reject."""
        worst = None
        for frame in order:
            seen = self.observe(path, frame, 128)
            if not seen["sufficient"] or seen["fraction"] < self.minimum:
                return False, seen
            if worst is None or seen["fraction"] < worst["fraction"]:
                worst = seen
        return True, worst

    def solve(self):
        initial = self.fit_path(self.frames, 0, 0)
        if not self.minimum:
            return initial
        coarse = [self.observe(initial, f, 24) for f in self.frames]
        order = [s["frame"] for s in sorted(coarse, key=lambda s: s["fraction"])]
        ok, seen = self._check(initial, order)
        search = {
            "degrees": 0,
            "phase": 0,
            "tried": 1,
            "paths": 1,
            "initial": seen,
            "minimum": self.minimum,
            "limit": self.limit,
        }
        if ok:
            search["worst"] = seen
            return {**initial, "search": search}

        # A failed frame becomes a witness against similar paths. Test just those
        # frames at low resolution before fitting the rest of the trajectory.
        witnesses = [seen["frame"]]
        for angle in _rings(self.limit):
            if not angle:
                continue
            phases = (90,) if angle == 180 else (90, 0, 180, 45, 135, 270, 315, 225)
            for phase in phases:
                search["tried"] += 1
                probe = self.fit_path(witnesses, angle, phase)
                if any(
                    sample["samples"] and sample["fraction"] < self.minimum - 0.06
                    for sample in (self.observe(probe, f, 24) for f in witnesses)
                ):
                    continue
                path = self.fit_path(self.frames, angle, phase)
                search["paths"] += 1
                priorities = witnesses + [f for f in order if f not in witnesses]
                ok, seen = self._check(path, priorities)
                if ok:
                    search.pop("last_failure", None)
                    search.update(degrees=angle, phase=phase, worst=seen)
                    return {**path, "search": search}
                search["last_failure"] = seen
                if seen["frame"] not in witnesses:
                    witnesses = [*witnesses[:1], seen["frame"], *witnesses[1:4]]
                if search["paths"] >= 24:
                    return {"search": search}
        return {"search": search}


def follow(runtime, spec, options):
    # The worker needs native node transforms for evaluated geometry. Sample the
    # camera separately to try multiple orientations without fighting an action.
    names = runtime.objects.keys()
    timeline = spec["timeline"]
    geometry = {
        **timeline,
        "tracks": [t for t in timeline["tracks"] if t["object"] in names],
    }
    try:
        with animated(runtime, {**spec, "timeline": geometry}):
            shot = _Shot(runtime, spec, options)
            result = shot.solve()
            if "poses" in result:
                result["poses"] = [result["poses"][f] for f in shot.frames]
            return result
    finally:
        _apply(runtime.scene, spec["camera"])
