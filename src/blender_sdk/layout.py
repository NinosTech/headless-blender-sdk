"""Linear constraints over translations, measured in Blender world space."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

import kiwisolver as kiwi

from .editing import Record
from .model import Align, Clearance, Frame, Inside, Scene, Support

TOLERANCE = 1e-5


def _parent_local(matrix: list[list[float]], delta: list[float]) -> list[float]:
    """Solve the parent basis for a world displacement, including nonuniform scale and shear."""
    (a, b, c), (d, e, f), (g, h, i) = [row[:3] for row in matrix[:3]]
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if not determinant:
        raise ValueError("singular parent transform")
    x, y, z = delta
    return [
        ((e * i - f * h) * x + (c * h - b * i) * y + (b * f - c * e) * z) / determinant,
        ((f * g - d * i) * x + (a * i - c * g) * y + (c * d - a * f) * z) / determinant,
        ((d * h - e * g) * x + (b * g - a * h) * y + (a * e - b * d) * z) / determinant,
    ]


@dataclass(frozen=True)
class _Row:
    axis: str
    edge: str
    actual: kiwi.Expression
    relation: Literal["==", ">=", "<="]
    goal: kiwi.Expression

    def measurement(self) -> Record:
        a, b = self.actual.value(), self.goal.value()
        error = (
            abs(a - b)
            if self.relation == "=="
            else max(0, b - a if self.relation == ">=" else a - b)
        )
        return {
            "axis": self.axis,
            "edge": self.edge,
            "actual": a,
            "relation": self.relation,
            "goal": b,
            "error": error,
        }

    def require(self, solver: kiwi.Solver) -> None:
        # Give single-precision Blender measurements a small tolerance, then prefer exact contact.
        offset = self.actual - self.goal
        if self.relation != ">=":
            solver.addConstraint(offset <= TOLERANCE / 2)
        if self.relation != "<=":
            solver.addConstraint(offset >= -TOLERANCE / 2)
        solver.addConstraint(kiwi.Constraint(offset, self.relation, "strong"))


def _frame_status(rule: Frame, report: Record) -> Record:
    selected = report.get("frame", {}).get("subjects", [])
    if not selected:
        raise ValueError("frame subject has no geometry")
    projections = [report["nodes"][name]["projection"] for name in selected]
    boxes = [p["box"] for p in projections if p["box"] is not None]
    clipped = any(p["depth_clipped"] for p in projections)
    box, fill = None, 0.0
    if len(boxes) == len(projections):
        box = [
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        ]
        fill = max(box[2] - box[0], box[3] - box[1])
    ok = bool(
        not clipped
        and box
        and min(*box[:2], 1 - box[2], 1 - box[3]) >= rule.margin - TOLERANCE
        and fill >= rule.min_fill - TOLERANCE
    )
    status: Record = {
        "satisfied": ok,
        "box": box,
        "fill": fill,
        "depth_clipped": clipped,
    }
    if rule.min_visible:
        visibility = report["frame"].get("visibility")
        if visibility is None:
            raise ValueError("missing visibility measurement")
        status.update(
            visibility=visibility,
            min_visible=rule.min_visible,
            satisfied=ok
            and visibility["sufficient"]
            and visibility["fraction"] >= rule.min_visible,
        )
    return status


class Layout:
    """Compile required relations over the current measured extents of each subject."""

    def __init__(self, scene: Scene, report: Record) -> None:
        if scene.digest != report["model_sha256"]:
            raise ValueError("measurement belongs to another scene")
        self.scene = scene
        self.report = report
        self.nodes = {n.name: n for n in scene.nodes}
        self.data = report["nodes"]
        self.children: dict[str, list[str]] = defaultdict(list)
        for node in scene.nodes:
            if node.parent:
                self.children[node.parent].append(node.name)
        self.members: dict[str, list[str]] = {}
        self.variables: dict[tuple[str, str], kiwi.Variable] = {}
        self.rows: dict[str, list[_Row]] = {}
        self.checks: list[Record] = []
        for rule in scene.constraints:
            if isinstance(rule, Frame):
                continue
            for axis in rule.axes if isinstance(rule, Inside) else (rule.axis,):
                self.variables[rule.subject, axis] = kiwi.Variable(
                    f"{rule.subject}.{axis}"
                )
        for rule in scene.constraints:
            info: Record = {
                "name": rule.name,
                "kind": rule.kind,
                "subject": rule.subject,
            }
            try:
                if isinstance(rule, Frame):
                    info.update(_frame_status(rule, report))
                else:
                    if isinstance(rule, Support):
                        contact = report.get("supports", {}).get(rule.name)
                        if not contact:
                            raise ValueError("missing support measurement")
                        if "error" in contact:
                            raise ValueError(contact["error"])
                        info["contact"] = contact
                        rows = [
                            _Row(
                                "z",
                                "surface",
                                self._move(
                                    contact["subject_mesh"], "z", contact["subject_z"]
                                ),
                                "==",
                                self._move(
                                    contact["target_mesh"], "z", contact["target_z"]
                                )
                                + rule.gap,
                            )
                        ]
                    else:
                        rows = self._compile(rule)
                    self.rows[rule.name] = rows
                    measurements = [row.measurement() for row in rows]
                    info.update(
                        measurements=measurements,
                        satisfied=all(m["error"] <= TOLERANCE for m in measurements),
                    )
            except ValueError as exc:
                info.update(satisfied=False, error=str(exc))
            self.checks.append(info)

    def _meshes(self, name: str) -> list[str]:
        if name not in self.members:
            if self.nodes[name].geometry:
                return [name]
            keys = [name]
            for key in keys:
                keys.extend(self.children[key])
            self.members[name] = [key for key in keys if self.nodes[key].geometry]
        if not self.members[name]:
            raise ValueError(f"{name!r} has no mesh bounds, use an origin anchor")
        return self.members[name]

    def _move(self, owner: str, axis: str, position: float) -> kiwi.Expression:
        # Each moving ancestor contributes exactly one translation to its children.
        terms = []
        key: str | None = owner
        while key is not None:
            var = self.variables.get((key, axis))
            if var is not None:
                terms.append(kiwi.Term(var, 1.0))
            key = self.nodes[key].parent
        return kiwi.Expression(terms, position)

    def _edge(self, name: str | None, axis: str, edge: str) -> kiwi.Expression:
        if name is None:
            return kiwi.Expression([], 0)
        coord = "xyz".index(axis)
        if edge == "origin":
            return self._move(name, axis, self.data[name]["world_matrix"][coord][3])
        if edge == "center":
            return (self._edge(name, axis, "min") + self._edge(name, axis, "max")) * 0.5
        side = 0 if edge == "min" else 1
        support = min if side == 0 else max
        # A moving child can change which mesh supports the edge. Remeasure after a solve.
        value, owner = support(
            (self.data[key]["bounds"][side][coord], key) for key in self._meshes(name)
        )
        return self._move(owner, axis, value)

    def _compile(self, rule: Align | Inside | Clearance) -> list[_Row]:
        if isinstance(rule, Align):
            return [
                _Row(
                    rule.axis,
                    rule.edge,
                    self._edge(rule.subject, rule.axis, rule.edge),
                    "==",
                    self._edge(rule.target, rule.axis, rule.target_edge) + rule.offset,
                )
            ]
        if isinstance(rule, Clearance):
            if rule.side == "positive":
                return [
                    _Row(
                        rule.axis,
                        "min",
                        self._edge(rule.subject, rule.axis, "min"),
                        ">=",
                        self._edge(rule.target, rule.axis, "max") + rule.gap,
                    )
                ]
            return [
                _Row(
                    rule.axis,
                    "max",
                    self._edge(rule.subject, rule.axis, "max"),
                    "<=",
                    self._edge(rule.target, rule.axis, "min") - rule.gap,
                )
            ]
        rows = []
        for axis in rule.axes:
            rows.extend(
                [
                    _Row(
                        axis,
                        "min",
                        self._edge(rule.subject, axis, "min"),
                        ">=",
                        self._edge(rule.target, axis, "min") + rule.margin,
                    ),
                    _Row(
                        axis,
                        "max",
                        self._edge(rule.subject, axis, "max"),
                        "<=",
                        self._edge(rule.target, axis, "max") - rule.margin,
                    ),
                ]
            )
        return rows

    def propose(self) -> list[Record]:
        """Return minimal local translation edits, or a camera fit once geometry settles."""
        # Horizontal moves change the surface under the subject. Resolve them
        # first, then remeasure the footprint before imposing vertical contact.
        horizontal = any(c["kind"] == "support" for c in self.checks) and any(
            m["axis"] != "z" and m["error"] > TOLERANCE
            for c in self.checks
            for m in c.get("measurements", [])
        )
        for status in self.checks:
            if horizontal and status["kind"] == "support":
                continue
            if "error" in status:
                raise ValueError(f"{status['name']}: {status['error']}")
        if all(c["satisfied"] for c in self.checks if c["kind"] != "frame"):
            if any(not c["satisfied"] for c in self.checks):
                return [
                    {
                        "op": "set",
                        "field": "camera",
                        "changes": self.report["frame"]["camera"],
                    }
                ]
            return []
        solver = kiwi.Solver()
        for variable in self.variables.values():
            solver.addConstraint((variable == 0) | "weak")
        for name, rows in self.rows.items():
            try:
                for row in rows:
                    if not horizontal or row.axis != "z":
                        row.require(solver)
            except kiwi.UnsatisfiableConstraint as exc:
                raise ValueError(
                    f"conflicting layout requirements at {name!r} on {row.axis}"
                ) from exc
        solver.updateVariables()
        deltas: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
        for (key, axis), variable in self.variables.items():
            deltas[key]["xyz".index(axis)] = variable.value()
        edits = []
        for key, delta in deltas.items():
            if max(map(abs, delta)) < 1e-9:
                continue
            node = self.nodes[key]
            if node.parent:
                delta = _parent_local(self.data[node.parent]["world_matrix"], delta)
            location = [a + b for a, b in zip(node.location, delta, strict=True)]
            edits.append(
                {"op": "update", "name": key, "changes": {"location": location}}
            )
        return edits


def analyze(scene: Scene, report: Record) -> Record:
    """Summarize layout failures, projection and topology without modifying the model."""
    checks = Layout(scene, report).checks
    counts = {"meshes": 0, "vertices": 0, "triangles": 0}
    warnings: dict[str, list[str]] = defaultdict(list)
    for name, info in report["nodes"].items():
        if info["type"] != "MESH":
            continue
        counts["meshes"] += 1
        counts["vertices"] += info["vertices"]
        counts["triangles"] += info["triangles"]
        for issue in ("degenerate_triangles", "boundary_edges", "nonmanifold_edges"):
            if info.get(issue):
                warnings[issue].append(name)
        projection = info["projection"]
        box = projection["box"]
        if projection["depth_clipped"]:
            warnings["depth_clipped"].append(name)
        if box:
            if box[0] >= 1 or box[1] >= 1 or box[2] <= 0 or box[3] <= 0:
                warnings["outside_image"].append(name)
            elif min(box[:2]) < 0 or max(box[2:]) > 1:
                warnings["crosses_image_edge"].append(name)
    return {
        "satisfied": all(c["satisfied"] for c in checks),
        "checks": checks,
        "counts": counts,
        "warnings": dict(warnings),
        "model_sha256": report["model_sha256"],
        "sync": report["sync"],
    }
