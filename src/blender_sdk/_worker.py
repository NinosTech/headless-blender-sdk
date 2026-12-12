"""Background worker. Uses only Blender's bundled Python modules."""

import json
import sys
import traceback
from pathlib import Path

import bpy

# Blender runs --python as a file rather than importing the installed SDK.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _blender.animation import animated, video
from _blender.paths import clean_png, localize_append_paths, reset_browser_paths
from _blender.scene import Runtime
from _blender.silhouette import sweep
from _blender.support import measure_supports
from _blender.tracking import follow
from _blender.visibility import find_view, visibility
from _blender.vision import measure, surface_pairs, vision


def require_finished(status):
    if "FINISHED" not in status:
        raise RuntimeError(f"Blender operation failed: {status}")


def export(folder, formats, source, timeline):
    if "blend" in formats:
        reset_browser_paths()
        localize_append_paths()
        snapshot = bpy.data.texts.new("scene.json")
        snapshot.write(source)
        snapshot.use_fake_user = True
        try:
            require_finished(
                bpy.ops.wm.save_as_mainfile(
                    filepath=str(folder / "scene.blend"),
                    check_existing=False,
                    copy=True,
                    relative_remap=False,
                )
            )
        finally:
            bpy.data.texts.remove(snapshot)
    if "glb" in formats:
        require_finished(
            bpy.ops.export_scene.gltf(
                filepath=str(folder / "scene.glb"),
                export_format="GLB",
                export_apply=True,
                export_animations=bool(timeline),
                **(
                    {
                        "export_animation_mode": "SCENE",
                        "export_frame_range": True,
                        "export_anim_scene_split_object": False,
                        "export_anim_slide_to_zero": True,
                    }
                    if timeline
                    else {}
                ),
                export_cameras=True,
                export_lights=False,
            )
        )
    if "mp4" in formats:
        video(bpy.context.scene, folder)
        bpy.context.scene.frame_set(1)
    if "png" in formats:
        bpy.context.scene.render.filepath = str(folder / "scene.png")
        require_finished(bpy.ops.render.render(write_still=True))
        clean_png(folder / "scene.png")


def execute(runtime, folder, action, formats=(), options=None):
    source = (folder / "scene.json").read_text(encoding="utf-8")
    spec = json.loads(source)
    stats = runtime.sync(spec, folder)
    report = {"blender_version": bpy.app.version_string, "sync": stats}
    if action == "vision":
        report.update(vision(runtime, spec, options, folder))
    elif action == "visibility":
        report["frames"] = sweep(runtime, spec, options)
    elif action == "follow":
        report["tracking"] = follow(runtime, spec, options)
    elif action == "find_view":
        report["search"] = find_view(runtime, spec)
    elif action in ("build", "measure"):
        report.update(measure(runtime, spec, quality=action == "measure"))
        supports = [r for r in spec.get("constraints", []) if r["kind"] == "support"]
        if supports:
            report["supports"] = measure_supports(runtime, supports, report["nodes"])
        if "frame" in report and any(r.get("min_visible") for r in spec["constraints"]):
            frame = report["frame"]
            frame["visibility"] = visibility(runtime, set(frame["subjects"]))
        if options and options.get("pairs"):
            report["pairs"] = surface_pairs(runtime, report, options["pairs"])
        if action == "build":
            if timeline := spec.get("timeline"):
                report["animation"] = {
                    "frames": timeline["end"],
                    "fps": timeline["fps"],
                    "tracks": len(timeline["tracks"]),
                }
            with animated(runtime, spec):
                export(folder, formats, source, timeline)
    else:
        raise ValueError("unknown action")
    (folder / "manifest.json").write_text(
        json.dumps(report, allow_nan=False), encoding="utf-8"
    )


def serve(token):
    runtime = Runtime()
    for line in sys.stdin:
        try:
            request = json.loads(line)
            execute(
                runtime,
                Path(request["folder"]),
                request["action"],
                request["formats"],
                json.loads((Path(request["folder"]) / "options.json").read_bytes())
                if request["options"]
                else None,
            )
        except Exception:  # noqa: BLE001 - report any Blender error across the process boundary
            traceback.print_exc(file=sys.stdout)
            print(f"\n{token} error", flush=True)
            return
        print(f"\n{token} ok", flush=True)


if __name__ == "__main__":
    if not bpy.app.background:
        raise RuntimeError("expected background mode")
    args = sys.argv[sys.argv.index("--") + 1 :]
    if args[0] == "--asset":
        from _blender.importer import snapshot

        snapshot(Path(args[1]))
    elif args[0] == "--session":
        serve(args[1])
    else:
        execute(Runtime(), Path(args[0]), "build", args[1:])
