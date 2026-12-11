"""Independently check contact math using barycentric linear programming."""

import argparse
import json
import random
import struct

import kiwisolver as kiwi

from blender_sdk import Blender, Mesh, Node, Scene, Support


def reference(a, b):
    # Any projected point of a triangle is a convex combination of its
    # vertices. Match X and Y, then minimize the difference in Z. No edge
    # clipping or mesh acceleration structures are involved in this oracle.
    solver = kiwi.Solver()

    def point(triangle):
        weights = [kiwi.Variable() for _ in triangle]
        for w in weights:
            solver.addConstraint(w >= 0)
        solver.addConstraint(sum(weights) == 1)
        return [
            sum(w * v[axis] for w, v in zip(weights, triangle, strict=True))
            for axis in range(3)
        ]

    p, q = point(a), point(b)
    try:
        solver.addConstraint(p[0] == q[0])
        solver.addConstraint(p[1] == q[1])
    except kiwi.UnsatisfiableConstraint:
        return None
    gap = p[2] - q[2]
    # All coordinates are in [-2,2] so the objective is strictly monotone.
    solver.addConstraint((gap == -10) | "weak")
    solver.updateVariables()
    return gap.value()


def crosscheck(worker, seed, count):
    rng = random.Random(seed)

    def triangle():
        # Use the same input precision as Blender mesh storage.
        coords = struct.pack("9f", *(rng.uniform(-2, 2) for _ in range(9)))
        return tuple(struct.iter_unpack("3f", coords))

    errors = []
    for start in range(0, count, 64):
        nodes, rules, expected = [], [], {}
        for i in range(start, min(start + 64, count)):
            a, b = triangle(), triangle()
            rule = Support(name=f"S{i}", subject=f"A{i}", target=f"B{i}")
            for name, vertices in ((rule.subject, a), (rule.target, b)):
                nodes.append(
                    Node(
                        name=name, geometry=Mesh(vertices=vertices, faces=((0, 1, 2),))
                    )
                )
            rules.append(rule)
            expected[rule.name] = reference(a, b)
        results = worker.measure(Scene(nodes=tuple(nodes), constraints=tuple(rules)))[
            "supports"
        ]
        for name, gap in expected.items():
            observed = results[name]
            if gap is None:
                assert observed.get("error") == "no shared XY support area", (
                    name,
                    observed,
                )
            else:
                assert "gap" in observed, (name, gap, observed)
                errors.append(abs(observed["gap"] - gap))
                assert errors[-1] < 1e-5, (name, gap, observed)
    return {
        "seed": seed,
        "pairs": count,
        "overlap": len(errors),
        "disjoint": count - len(errors),
        "max_error": max(errors, default=0),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261212)
    parser.add_argument("--count", type=int, default=1024)
    args = parser.parse_args()
    with Blender(threads=4).session() as worker:
        print(json.dumps(crosscheck(worker, args.seed, args.count), indent=2))
