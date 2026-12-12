"""Turn model tracks into editable Blender actions for the duration of an export."""

from collections import defaultdict
from contextlib import contextmanager
from math import radians

import bpy
from _motion import Motion
from mathutils import Vector


def _curves(runtime, spec):
    motion = Motion(spec)
    objects = {
        **runtime.objects,
        **runtime.lights,
        spec["camera"]["name"]: runtime.scene.camera,
    }
    tracks = {(t["object"], t["channel"]): t for t in spec["timeline"]["tracks"]}
    keyed = {key: {k["frame"] for k in item["keys"]} for key, item in tracks.items()}
    curves = defaultdict(list)
    previous = {}
    for frame in range(1, spec["timeline"]["end"] + 1):
        for name, changes in motion.sample(frame).items():
            obj = objects[name]
            original = motion.objects[name]
            aimed = obj.type == "CAMERA" or (
                obj.type == "LIGHT" and obj.data.type != "POINT"
            )
            if aimed and ("target" in changes or "location" in changes):
                direction = Vector(changes.get("target", original["target"])) - Vector(
                    changes.get("location", original["location"])
                )
                if direction.length < 1e-8:
                    raise ValueError(f"{name} is at its own target on frame {frame}")
                q = direction.to_track_quat("-Z", "Y")
                angles = q.to_euler("XYZ", previous.get(name, obj.rotation_euler))
                previous[name] = angles
                curves[obj, "rotation_euler", "LINEAR"].append((frame, tuple(angles)))
            for channel, value in changes.items():
                if channel == "target":
                    continue
                # Keep artist-authored keys sparse. Smooth easing, circular motion
                # and changing aim need exact per-frame samples.
                track = tracks.get((name, channel))
                interpolation = "LINEAR"
                if track and track["easing"] != "smooth":
                    if frame != 1 and frame not in keyed[name, channel]:
                        continue
                    if track["easing"] == "hold":
                        interpolation = "CONSTANT"
                owner, path = obj, channel
                if channel == "rotation":
                    path = "rotation_euler"
                    value = tuple(radians(x) for x in value)
                elif channel in ("power", "lens_mm", "ortho_scale"):
                    owner = obj.data
                    path = {
                        "power": "energy",
                        "lens_mm": "lens",
                        "ortho_scale": "ortho_scale",
                    }[channel]
                    value = (value,)
                curves[owner, path, interpolation].append((frame, value))
    return curves


def _write(action, owner, path, interpolation, values):
    for index in range(len(values[0][1])):
        if hasattr(action, "fcurve_ensure_for_datablock"):
            curve = action.fcurve_ensure_for_datablock(owner, path, index=index)
        else:
            curve = action.fcurves.new(path, index=index)
        points = curve.keyframe_points
        points.add(len(values))
        points.foreach_set(
            "co", [v for frame, sample in values for v in (frame, sample[index])]
        )
        for point in points:
            point.interpolation = interpolation
        curve.update()


@contextmanager
def animated(runtime, spec):
    timeline = spec.get("timeline")
    if not timeline:
        yield
        return
    scene = runtime.scene
    before = (
        scene.frame_start,
        scene.frame_end,
        scene.frame_current,
        scene.render.fps,
        scene.render.fps_base,
    )
    actions = {}
    saved = {}
    try:
        scene.frame_start = 1
        scene.frame_end = timeline["end"]
        scene.render.fps = timeline["fps"]
        scene.render.fps_base = 1
        for (owner, path, interpolation), values in _curves(runtime, spec).items():
            saved[owner, path] = (
                getattr(owner, path)[:]
                if path in {"rotation_euler", "location", "scale"}
                else getattr(owner, path)
            )
            if owner not in actions:
                action = bpy.data.actions.new(owner.name + " motion")
                actions[owner] = action
                owner.animation_data_create().action = action
            _write(actions[owner], owner, path, interpolation, values)
        scene.frame_set(1)
        yield
    finally:
        for owner, action in actions.items():
            owner.animation_data_clear()
            bpy.data.actions.remove(action)
        for (owner, path), value in saved.items():
            setattr(owner, path, value)
        (
            scene.frame_start,
            scene.frame_end,
            frame,
            scene.render.fps,
            scene.render.fps_base,
        ) = before
        scene.frame_set(frame)


def video(scene, folder):
    render = scene.render
    settings = render.image_settings
    previous = (
        render.filepath,
        render.use_file_extension,
        settings.file_format,
        settings.color_mode,
    )
    try:
        if hasattr(settings, "media_type"):
            settings.media_type = "VIDEO"
        settings.file_format = "FFMPEG"
        settings.color_mode = "RGB"
        render.ffmpeg.format = "MPEG4"
        render.ffmpeg.codec = "H264"
        render.ffmpeg.constant_rate_factor = "HIGH"
        render.ffmpeg.audio_codec = "NONE"
        render.filepath = str(folder / "scene.mp4")
        render.use_file_extension = False
        if "FINISHED" not in bpy.ops.render.render(animation=True):
            raise RuntimeError("video render failed")
    finally:
        if hasattr(settings, "media_type"):
            settings.media_type = "IMAGE"
        (
            render.filepath,
            render.use_file_extension,
            settings.file_format,
            settings.color_mode,
        ) = previous
