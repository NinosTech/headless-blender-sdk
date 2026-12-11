"""Generate common fixtures and ask the SDK for camera-only repairs."""

import argparse
import json
import math
import random
from pathlib import Path

from blender_sdk import (
    Blender,
    Box,
    Camera,
    Cylinder,
    Extrusion,
    Frame,
    Lathe,
    Node,
    Render,
    Scene,
    Sphere,
    Torus,
    apply_edits,
)


def fixtures(seed):
    rng = random.Random(seed)
    shapes = (
        Box(size=(1.35, 0.6, 0.8)),
        Sphere(radius=0.63),
        Cylinder(radius=0.47, depth=1.5),
        Torus(major_radius=0.58, minor_radius=0.13),
        Extrusion(
            outline=(
                (-0.7, -0.55),
                (0.7, -0.55),
                (0.7, -0.32),
                (-0.39, -0.32),
                (-0.39, 0.55),
                (-0.7, 0.55),
            ),
            depth=0.45,
        ),
        Lathe(profile=((0.42, -0.8), (0.46, 0.1), (0.19, 0.42), (0.19, 0.8))),
    )
    for i in range(18):
        w, h = ((640, 360), (480, 480), (360, 640))[i // 6]
        angle = rng.uniform(-math.pi, math.pi)
        height = rng.uniform(-0.45, 0.85)
        direction = math.sin(angle), -math.cos(angle), height
        root = Node(
            name="Subject", rotation=tuple(rng.uniform(-55, 55) for _ in range(3))
        )
        body = Node(name="Body", parent=root.name, geometry=shapes[i % 6])
        parts = [root, body]
        if i % 3 == 2:
            parts.append(
                Node(
                    name="Detail",
                    parent=root.name,
                    location=(0.72, 0.35, 0.45),
                    geometry=Box(size=(0.3, 0.25, 0.33)),
                    bevel=0.03,
                )
            )
        cam = Camera(
            location=tuple(12 * value for value in direction),
            lens_mm=(35, 50, 75)[i % 3],
        )
        yield Scene(
            name=f"clear-{i:02}",
            nodes=tuple(parts),
            camera=cam,
            render=Render(width=w, height=h, samples=4),
        )

    # A frontal view with full, partial, off-centre and rear obstacles.
    for i in range(18):
        w, h = ((640, 360), (480, 480), (360, 640))[i // 6]
        target = Node(
            name="Subject",
            geometry=shapes[i % 6],
            rotation=(rng.uniform(-35, 35), rng.uniform(-25, 25), rng.uniform(-50, 50)),
        )
        x = rng.uniform(-0.12, 0.12)
        y = -rng.uniform(1.25, 1.65)
        barriers = (
            ((x, y, 0), (1.6, 0.10, 1.8)),
            ((0.38 + x, y, 0), (0.68, 0.12, 1.5)),
            ((x, y, -0.56), (3.6, 0.14, 1.1)),
            ((x, y, 0), (0.16, 0.22, 3.0)),
            ((x, y, 0), (1.9, 0.1, 0.62)),
            ((x, -y, 0), (1.5, 0.1, 1.9)),
        )
        location, size = barriers[i % len(barriers)]
        wall = Node(name="Screen", geometry=Box(size=size), location=location)
        cam = Camera(location=(0, -12, 0))
        render = Render(width=w, height=h, samples=4)
        yield Scene(
            name=f"clutter-{i:02}", nodes=(target, wall), camera=cam, render=render
        )
        if i % 6 == 0:
            # A closed box around the object. Every viable framing pose is outside.
            shell = Node(name="Shell", geometry=Box(size=(2, 2, 2)))
            yield Scene(
                name=f"sealed-{i:02}", nodes=(target, shell), camera=cam, render=render
            )


def stress(seed):
    """Multi-part targets and several independent obstacles of varying thickness."""
    rng = random.Random(seed)
    for i in range(24):
        w, h = ((768, 320), (504, 384), (480, 480), (288, 512))[i % 4]
        parts = [
            Node(
                name="Subject", rotation=tuple(rng.uniform(-32, 32) for _ in range(3))
            ),
            Node(
                name="Subject.001",
                parent="Subject",
                geometry=Box(size=(1.4, 0.6, 0.85)),
                bevel=0.04,
            ),
            Node(
                name="Subject.002",
                parent="Subject",
                geometry=Cylinder(radius=0.33, depth=0.48),
                location=(0.17, -0.48, 0.0),
                rotation=(90, 0, 0),
            ),
            Node(
                name="Subject.003",
                parent="Subject",
                geometry=Box(size=(0.32, 0.4, 0.16)),
                location=(-0.31, 0, 0.5),
            ),
        ]
        for index in range(2 + i % 3):
            size = (rng.uniform(0.13, 1.35), 0.13, rng.uniform(0.25, 2.1))
            parts.append(
                Node(
                    name=f"Panel{index}",
                    geometry=Box(size=size),
                    location=(
                        rng.uniform(-0.87, 0.87),
                        -1.2 - 0.26 * index,
                        rng.uniform(-0.6, 0.6),
                    ),
                    rotation=(0, rng.uniform(-36, 36), rng.uniform(-16, 16)),
                )
            )
        yield Scene(
            name=f"assembly-{i:02}",
            nodes=tuple(parts),
            camera=Camera(location=(0, -12, 0), lens_mm=rng.uniform(46, 85)),
            render=Render(width=w, height=h, samples=4),
        )


def proposal(worker, scene, search):
    rule = Frame(name="Shot", subject="Subject", margin=0.1, min_fill=0.8)
    if search and not scene.name.startswith("clear"):
        rule = rule.updated(min_visible=0.90, max_orbit=180)
    initial = scene.updated(constraints=(rule,))
    result = worker.repair(initial)
    if not result.ok:
        assert result.scene == initial and not result.edits and result.reason
        if scene.name.startswith("sealed"):
            assert ("visibility" if search else "no visible samples") in result.reason
        return {"refusal": result.reason}
    assert apply_edits(initial, result.edits) == result.scene
    assert result.scene == initial.updated(camera=result.scene.camera)
    camera = result.scene.camera
    assert camera.lens_mm == initial.camera.lens_mm and not camera.ortho_scale
    return {"camera": camera.model_dump(mode="json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--stress", action="store_true")
    parser.add_argument("--search", action="store_true")
    args = parser.parse_args()
    args.folder.mkdir(parents=True)
    data = {"seed": args.seed, "cases": []}
    with Blender(threads=4).session() as worker:
        for scene in (stress if args.stress else fixtures)(args.seed):
            worker.build(scene, args.folder / scene.name, formats=("blend",))
            entry = {"name": scene.name, "fixed": proposal(worker, scene, False)}
            if args.search and not scene.name.startswith("clear"):
                entry["search"] = proposal(worker, scene, True)
            data["cases"].append(entry)
            print(scene.name, flush=True)
    (args.folder / "cases.json").write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
