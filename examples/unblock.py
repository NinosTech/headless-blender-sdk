"""Reframe a tabletop camera without moving the foreground prop or the subject."""

import argparse
import json
from pathlib import Path

from blender_sdk import Blender, Frame, Lathe, Material, Node, Scene, Toolbox


def tabletop():
    original = Scene.load(Path(__file__).with_name("forest.json"))
    clay = Material(name="Baked clay", color="#c16636", roughness=0.5)
    vase = Node(
        name="Vase",
        material=clay.name,
        location=(1.5, -3.55, 0.0),
        geometry=Lathe(
            profile=(
                (0.74, 0.0),
                (0.79, 0.04),
                (0.86, 0.36),
                (0.89, 0.61),
                (0.89, 1.37),
                (0.86, 1.52),
                (0.77, 1.66),
                (0.57, 1.82),
                (0.50, 1.93),
                (0.49, 2.25),
                (0.5, 2.29),
                (0.50, 2.33),
                (0.47, 2.36),
                (0.42, 2.36),
                (0.40, 2.32),
                (0.40, 1.88),
                (0.51, 1.70),
                (0.73, 1.52),
                (0.78, 1.34),
                (0.78, 0.42),
                (0.68, 0.14),
            )
        ),
        smooth=True,
        bevel=0.012,
    )
    shot = Frame(
        name="Show camera",
        subject="Body",
        margin=0.1,
        min_fill=0.73,
        min_visible=1.0,
        max_orbit=45,
    )
    return original.updated(
        brief="Keep the vase and the camera on the table. Show the whole camera.",
        nodes=(*original.nodes, vase),
        materials=(*original.materials, clay),
        constraints=(original.constraints[0], shot),
        render=original.render.updated(width=800, height=600, samples=12),
    )


def run(folder):
    folder.mkdir(parents=True)
    scene = tabletop()
    with Toolbox(folder, blender=Blender(threads=4)) as tools:
        tools.project.commit(scene, base=0, message="Foreground vase")
        before = tools.call("scene_measure").data["checks"][-1]["visibility"]
        draft = tools.call("scene_repair", {"base": 1, "commit": False})
        if not draft.ok:
            raise RuntimeError(draft.data)
        ref = draft.data["revision"]
        final = tools.project.get(ref).scene
        assert final == scene.updated(camera=final.camera)
        review = tools.call(
            "scene_compare",
            {"start": 1, "end": ref, "view": {"size": 800, "samples": 12}},
        )
        if not review.ok:
            raise RuntimeError(review.data)
        print(
            json.dumps(
                {
                    "before": before,
                    "search": draft.data["repair"]["search"],
                    "after": draft.data["repair"]["checks"][-1]["visibility"],
                    "review": review.data["visual"]["review"],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    run(parser.parse_args().folder)
