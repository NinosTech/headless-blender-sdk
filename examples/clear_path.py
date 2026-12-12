"""Keep a camera visible through an orbit past a foreground vase."""

import argparse
import json
from pathlib import Path

from unblock import tabletop

from blender_sdk import (
    Blender,
    Frame,
    Keyframe,
    Project,
    Scene,
    Timeline,
    Toolbox,
    Track,
)


def orbit() -> Scene:
    scene = tabletop()
    scene = scene.updated(
        brief="Orbit the green camera. Leave the vase and all other props in place.",
        nodes=tuple(
            n.updated(location=(0, -4.3, 0), scale=(1.06, 1.06, 1.11))
            if n.name == "Vase"
            else n
            for n in scene.nodes
        ),
        constraints=tuple(
            r.updated(min_fill=0.54, min_visible=0.98, max_orbit=40)
            if isinstance(r, Frame)
            else r
            for r in scene.constraints
        ),
        camera=scene.camera.updated(location=(-8.9, -11, 3.2), target=(0, 0, 1.28)),
        render=scene.render.updated(width=768, height=512, samples=10),
        timeline=Timeline(
            end=72,
            tracks=(
                Track(
                    object=scene.camera.name,
                    channel="orbit",
                    easing="smooth",
                    keys=(Keyframe(frame=72, value=78),),
                ),
            ),
        ),
    )
    return scene


def run(folder: Path, video: bool) -> None:
    folder.mkdir(parents=True)
    project = Project(folder)
    with Blender(threads=8, timeout=900).session() as worker:
        source = orbit()
        # The two variants share the same fit, lens, scene and authored sweep.
        before = worker.follow(source, "Body", min_visible=0)
        project.commit(before, base=0, message="Orbit past the foreground vase")
        plan = worker.plan_shot(source, "Body")
        print(json.dumps(plan.report, indent=2), flush=True)
        if not plan.ok:
            raise RuntimeError(plan.reason)
        draft = project.stage(
            plan.scene, base=1, message="One correction across the orbit"
        )
        traces = {}
        for name, scene in [("before", before), ("after", plan.scene)]:
            trace = worker.visibility(scene, "Body")
            traces[name] = trace
            (folder / f"{name}-visibility.json").write_text(
                json.dumps(trace, indent=2) + "\n", encoding="utf-8"
            )
            board = worker.storyboard(
                scene,
                frames=(1, 17, 29, 40, 53, 72),
                columns=3,
                size=360,
                samples=5,
                checks=True,
            )
            print(board.save(folder / name) / "storyboard.png", flush=True)
        if video:
            for name, scene in [("before", before), ("after", plan.scene)]:
                result = worker.build(
                    scene, folder / f"{name}-video", formats=("mp4", "blend")
                )
                print(result.artifacts["mp4"], flush=True)

    with Toolbox(project) as tools:
        comparison = tools.call(
            "scene_compare",
            {
                "start": 1,
                "end": draft.number,
                "frame": traces["before"]["worst"]["frame"],
                "view": {"size": 768, "samples": 8},
            },
        )
        if not comparison.ok:
            raise RuntimeError(comparison.data)
        print(comparison.data["visual"]["review"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--video", action="store_true", help="Render both movies")
    args = parser.parse_args()
    run(args.folder, args.video)
