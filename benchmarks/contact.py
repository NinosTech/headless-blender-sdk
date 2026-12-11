"""Contact tasks with an analytic ground truth independent of mesh evaluation."""

import argparse
import json
import random
from pathlib import Path

from blender_sdk import Align, Blender, Box, Mesh, Node, Scene, apply_edits


def ramp(width, length, dx, dy):
    corners = [
        (x * width / 2, y * length / 2) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    ]
    return Mesh(
        vertices=tuple((x, y, -1) for x, y in corners)
        + tuple((x, y, dx * x + dy * y) for x, y in corners),
        faces=(
            (3, 2, 1, 0),
            (4, 5, 6, 7),
            (0, 1, 5, 4),
            (1, 2, 6, 5),
            (2, 3, 7, 6),
            (3, 0, 4, 7),
        ),
    )


def tasks(seed):
    rng = random.Random(seed)
    for i in range(6):
        h = rng.uniform(0.2, 0.7)
        offset = rng.uniform(-0.3, 0.3)
        slope = rng.choice((-1, 1)) * rng.uniform(0.1, 0.3)
        for group in ("flat", "ramp", "cross", "miss"):
            # Object is a horizontal bar. Contact is at the highest point
            # of the plane within the shared footprint of the two rectangles.
            width = 0.4 if group == "cross" else 4
            length = 4
            dx = slope if group == "ramp" else 0
            dy = slope if group == "cross" else 0
            x = 4 if group == "miss" else offset
            y = offset
            target = Node(name="Base", geometry=ramp(width, length, dx, dy))
            item = Node(name="Item", geometry=Box(size=(2, 0.4, h)), location=(x, y, 3))
            expected = (
                None
                if group == "miss"
                else dx * x + dy * y + abs(dx) + 0.2 * abs(dy) + h / 2
            )
            yield Scene(name=f"{group}-{i}", nodes=(item, target)), expected


def propose(worker, scene, rule):
    initial = scene.updated(constraints=(rule,))
    out = worker.repair(initial)
    if not out.ok:
        assert out.scene == initial and not out.edits
        if scene.name.startswith("miss"):
            assert "no shared XY support area" in out.reason
        return {"refusal": out.reason}
    assert apply_edits(initial, out.edits) == out.scene
    item, base = out.scene.nodes
    assert item.location[:2] == initial.nodes[0].location[:2]
    assert (
        item == initial.nodes[0].updated(location=item.location)
        and base == initial.nodes[1]
    )
    return {"z": item.location[2]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--support", action="store_true")
    args = parser.parse_args()
    args.folder.mkdir(parents=True)
    cases = []
    with Blender(threads=4).session() as worker:
        for scene, expected in tasks(args.seed):
            worker.build(scene, args.folder / scene.name)
            rule = Align(
                name="Seat",
                subject="Item",
                target="Base",
                axis="z",
                edge="min",
                target_edge="max",
            )
            entry = {
                "name": scene.name,
                "expected": expected,
                "align": propose(worker, scene, rule),
            }
            if args.support:
                from blender_sdk import Support

                entry["support"] = propose(
                    worker, scene, Support(name="Seat", subject="Item", target="Base")
                )
            cases.append(entry)
    (args.folder / "cases.json").write_text(
        json.dumps({"seed": args.seed, "cases": cases}, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
