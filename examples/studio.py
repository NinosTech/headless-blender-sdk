"""End-to-end agent workflow using the same JSON calls an MCP client can send."""

import argparse
import json
import shutil
from pathlib import Path

from camera import camera_scene

from blender_sdk import Blender, Toolbox, apply_edits


def run(project: Path, threads: int = 4) -> None:
    # Seed an intentionally challenging shot for the solver. No model credentials needed.
    initial = apply_edits(
        camera_scene(),
        [
            {
                "op": "set",
                "field": "scene",
                "changes": {
                    "brief": "Create a forest-green catalog variant with a brass shutter and a larger lens. Preserve the orange version for comparison."
                },
            },
            {"op": "transform", "name": "Body", "translate": [0, 0, 0.28]},
            {"op": "set", "field": "camera", "changes": {"location": [2.9, -6.7, 3.5]}},
            {
                "op": "set",
                "field": "render",
                "changes": {"exposure": -4, "samples": 24},
            },
            {
                "op": "add",
                "collection": "constraints",
                "value": {
                    "kind": "align",
                    "name": "Rest on tabletop",
                    "subject": "Body",
                    "target": "Table",
                    "axis": "z",
                    "edge": "min",
                    "target_edge": "max",
                },
            },
            {
                "op": "add",
                "collection": "constraints",
                "value": {
                    "kind": "frame",
                    "name": "Hero framing",
                    "subject": "Body",
                    "margin": 0.10,
                    "min_fill": 0.73,
                },
            },
        ],
    )
    with Toolbox(project, blender=Blender(threads=threads)) as tools:
        if tools.project.head:
            raise ValueError("use a new project directory")
        trace = []

        def call(name, **args):
            reply = tools.call(name, args)
            if not reply.ok:
                raise RuntimeError(reply.data)
            trace.append({"name": name, "arguments": args, "result": reply.data})
            print(f"{name}   head {reply.data['head']}", flush=True)
            return reply.data

        call(
            "scene_create",
            scene=initial.model_dump(mode="json"),
            message="Pocket camera study",
        )
        call("scene_measure", names=["Body", "Table"])
        original = call(
            "scene_repair",
            base=1,
            message="Set on table, frame the camera and recover exposure",
            exposure={"subject": "Body", "median": 130},
        )
        call(
            "scene_compare",
            start=1,
            end=original["revision"],
            view={"size": 640, "samples": 6},
        )
        candidate = call(
            "scene_edit",
            base=original["revision"],
            commit=False,
            repair=True,
            message="Forest enamel, satin brass and a larger lens",
            edits=[
                {
                    "op": "add",
                    "collection": "materials",
                    "value": {
                        "name": "Brass",
                        "color": "#edae5c",
                        "metallic": 0.77,
                        "roughness": 0.24,
                    },
                },
                {
                    "op": "update",
                    "collection": "materials",
                    "name": "Paint",
                    "changes": {"color": "#0c5849", "coat": 0.35},
                },
                {
                    "op": "update",
                    "collection": "materials",
                    "name": "Backdrop",
                    "changes": {"color": "#cfbfaa"},
                },
                {
                    "op": "update",
                    "name": "Dial cap 0",
                    "changes": {"material": "Brass"},
                },
                {
                    "op": "update",
                    "name": "Orange index band",
                    "changes": {"material": "Brass"},
                },
                {"op": "rename", "name": "Orange index band", "to": "Brass index band"},
                {
                    "op": "update",
                    "name": "Front trim",
                    "changes": {"material": "Brass"},
                },
                {"op": "transform", "name": "Lens", "scale": [1.085, 1.085, 1]},
            ],
        )
        draft = candidate["revision"]
        call(
            "scene_preview",
            revision=draft,
            mask=True,
            view={
                "view": "front",
                "focus": ["Body"],
                "isolate": True,
                "size": 512,
                "grid": 256,
                "samples": 6,
            },
            additional_views=["iso", "top"],
        )
        hit = call(
            "scene_pick",
            revision=draft,
            view={"view": "front", "focus": ["Lens"], "isolate": True},
            x=0.5,
            y=0.5,
        )
        if hit["hit"] is None:
            raise RuntimeError("lens is missing from the frontal view")
        call(
            "scene_measure",
            revision=draft,
            pairs=[["Dial cap 0", "Dial 0"]],
            names=["Lens"],
        )
        selected = call("scene_accept", base=original["revision"], draft=draft)
        if selected["model_sha256"] != candidate["model_sha256"]:
            raise RuntimeError("accepted scene differs from draft")
        comparison = call(
            "scene_compare",
            start=original["revision"],
            end=selected["revision"],
            view={"size": 960, "samples": 12, "grid": 320},
        )
        delivery = call(
            "scene_export", revision=selected["revision"], formats=["blend", "png"]
        )
        # Keep the studio in the editable project but remove the large floor for web viewers.
        isolated = call(
            "scene_edit",
            base=selected["revision"],
            message="Standalone web asset",
            commit=False,
            edits=[{"op": "remove", "name": "Table", "cascade": True}],
        )
        glb = call("scene_export", revision=isolated["revision"], formats=["glb"])
        shutil.copyfile(comparison["visual"]["review"], project / "review.html")
        # Store paths relative to this folder so the demonstration can be moved.
        text = json.dumps(trace, indent=2, ensure_ascii=False, allow_nan=False)
        (project / "workflow.json").write_text(
            text.replace(str(project.resolve()) + "/", "") + "\n", encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "review": str(project / "review.html"),
                    **delivery["artifacts"],
                    **glb["artifacts"],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    run(args.project, args.threads)
