"""Small, atomic operations on named scene elements. No Blender dependency."""

import json
from collections.abc import Sequence
from copy import deepcopy
from math import cos, radians, sin
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import Field, TypeAdapter

from .model import Model, Name, Number, Scene, Size, Vec3

Record: TypeAlias = dict[str, Any]
Collection = Literal["nodes", "materials", "lights", "constraints"]
COLLECTIONS = ("nodes", "materials", "lights", "constraints")
Changes = Annotated[Record, Field(min_length=1)]


class Add(Model):
    op: Literal["add"]
    collection: Collection = "nodes"
    value: Changes


class Named(Model):
    collection: Collection = "nodes"
    name: Name


class Update(Named):
    """Merge fields by name. Nested geometry keeps its other parameters unless its kind changes."""

    op: Literal["update"]
    changes: Changes


class Remove(Named):
    """Cascade applies only to nodes. It includes descendants and associated rules."""

    op: Literal["remove"]
    cascade: bool = Field(default=False, strict=True)


class Rename(Named):
    """Rename an element and all of its references."""

    op: Literal["rename"]
    to: Name


class Configure(Model):
    op: Literal["set"]
    field: Literal["scene", "camera", "render"]
    changes: Changes


class Tagged(Model):
    """Apply the same field changes to all nodes with an exact tag."""

    op: Literal["tagged"]
    tag: Name
    changes: Changes


class Transform(Model):
    """Parent-space translation, additive XYZ Euler angles in degrees, multiplicative scale."""

    op: Literal["transform"]
    name: Name
    translate: Vec3 = (0, 0, 0)
    rotate: Vec3 = (0, 0, 0)
    scale: Size = (1, 1, 1)


class Duplicate(Model):
    """Copy a subtree, optionally in a linear, circular or helical array about parent Z."""

    op: Literal["duplicate"]
    name: Name
    to: Name
    count: int = Field(default=1, ge=1, le=512, strict=True)
    offset: Vec3 = (0, 0, 0)
    angle: Number = 0
    pivot: Vec3 = (0, 0, 0)
    copy_constraints: bool = Field(default=False, strict=True)


SequenceName = Literal["vertices", "faces", "outline", "profile", "points", "steps"]


class Splice(Model):
    """Replace a range in a geometry array at a zero-based index. Face indices are not renumbered."""

    op: Literal["splice"]
    name: Name
    field: SequenceName
    index: int = Field(ge=0, strict=True)
    delete: int = Field(default=0, ge=0, strict=True)
    items: tuple[Any, ...] = Field(default=(), max_length=16384)


Operation = Annotated[
    Add
    | Update
    | Remove
    | Rename
    | Configure
    | Transform
    | Duplicate
    | Tagged
    | Splice,
    Field(discriminator="op"),
]
Batch = Annotated[tuple[Operation, ...], Field(min_length=1, max_length=512)]
EDITS: TypeAdapter[Batch] = TypeAdapter(Batch)


def subtree(nodes: dict[str, Record], name: str) -> list[str]:
    """Breadth-first traversal that also tolerates intermediate parent cycles."""
    if name not in nodes:
        raise ValueError(f"unknown node {name!r}")
    children: dict[str, list[str]] = {}
    for key, node in nodes.items():
        if node.get("parent") is not None:
            children.setdefault(node["parent"], []).append(key)
    result = [name]
    seen = {name}
    for key in result:
        for child in children.get(key, []):
            if child not in seen:
                seen.add(child)
                result.append(child)
    return result


def _merge(item: Record, changes: Record) -> None:
    if "name" in changes:
        raise ValueError("use rename to change a collection element's name")
    for key, value in changes.items():
        old = item.get(key)
        if (
            key == "geometry"
            and isinstance(old, dict)
            and isinstance(value, dict)
            and value.get("kind", old.get("kind")) == old.get("kind")
        ):
            item[key] = {**old, **value}
        else:
            item[key] = value


class _Draft:
    def __init__(
        self, scene: Scene, max_nodes: int | None, max_constraints: int | None
    ) -> None:
        self.model = scene.model_dump(mode="json")
        self.tables = {
            key: {item["name"]: item for item in self.model.pop(key, [])}
            for key in COLLECTIONS
        }
        self.nodes = self.tables["nodes"]
        self.rules = self.tables["constraints"]
        self.max_nodes = max_nodes
        self.max_constraints = max_constraints

    def _insert(self, collection: str, value: Record) -> None:
        name = value.get("name")
        if not name or not isinstance(name, str):
            raise ValueError("add requires a named value")
        table = self.tables[collection]
        if name in table:
            raise ValueError(f"{collection} already contains {name!r}")
        if (
            collection == "nodes"
            and self.max_nodes is not None
            and len(table) >= self.max_nodes
        ):
            raise ValueError(f"node limit exceeded ({self.max_nodes})")
        if (
            collection == "constraints"
            and self.max_constraints is not None
            and len(table) >= self.max_constraints
        ):
            raise ValueError("constraint limit exceeded")
        table[name] = value

    def _duplicate(self, op: Duplicate) -> None:
        keys = subtree(self.nodes, op.name)
        if (
            self.max_nodes is not None
            and len(self.nodes) + len(keys) * op.count > self.max_nodes
        ):
            raise ValueError(f"node limit exceeded ({self.max_nodes})")
        rules = (
            [
                r
                for r in self.rules.values()
                if r.get("subject") in keys and r.get("kind") != "frame"
            ]
            if op.copy_constraints
            else []
        )
        for i in range(1, op.count + 1):
            root = op.to if op.count == 1 else f"{op.to} {i}"
            mapping = {k: root if k == op.name else f"{root}/{k}" for k in keys}
            for key in keys:
                # Nested geometry and tags are never mutated in place.
                node = {**self.nodes[key], "name": mapping[key]}
                if key == op.name:
                    x, y, z = node.get("location", (0, 0, 0))
                    px, py, _ = op.pivot
                    a = radians(i * op.angle)
                    loc = (
                        px + (x - px) * cos(a) - (y - py) * sin(a),
                        py + (x - px) * sin(a) + (y - py) * cos(a),
                        z,
                    )
                    node["location"] = [
                        v + i * d for v, d in zip(loc, op.offset, strict=True)
                    ]
                    rx, ry, rz = node.get("rotation", (0, 0, 0))
                    node["rotation"] = [rx, ry, rz + op.angle * i]
                else:
                    node["parent"] = mapping[node["parent"]]
                self._insert("nodes", node)
            for original in rules:
                rule = {
                    **original,
                    "name": f"{root}/{original['name']}",
                    "subject": mapping[original["subject"]],
                }
                if rule.get("target") in mapping:
                    rule["target"] = mapping[rule["target"]]
                self._insert("constraints", rule)

    def _named(self, op: Update | Rename | Remove) -> None:
        table = self.tables[op.collection]
        if op.name not in table:
            raise ValueError(f"unknown {op.collection} entry {op.name!r}")
        if isinstance(op, Update):
            _merge(table[op.name], op.changes)
        elif isinstance(op, Rename):
            if op.to in table:
                raise ValueError(f"{op.collection} already contains {op.to!r}")
            table[op.name]["name"] = op.to
            ordered = list(table.values())
            table.clear()
            table.update((v["name"], v) for v in ordered)
            if op.collection in ("nodes", "materials"):
                field = "parent" if op.collection == "nodes" else "material"
                for node in self.nodes.values():
                    if node.get(field) == op.name:
                        node[field] = op.to
            if op.collection == "nodes":
                for rule in self.rules.values():
                    for ref in ("subject", "target"):
                        if rule.get(ref) == op.name:
                            rule[ref] = op.to
        elif op.cascade:
            if op.collection != "nodes":
                raise ValueError("cascade is available only for nodes")
            deleted = set(subtree(self.nodes, op.name))
            for key in deleted:
                del self.nodes[key]
            for key, rule in list(self.rules.items()):
                if rule.get("subject") in deleted or rule.get("target") in deleted:
                    del self.rules[key]
        else:
            del table[op.name]

    def apply(self, op: Operation) -> None:
        if isinstance(op, Add):
            self._insert(op.collection, deepcopy(op.value))
        elif isinstance(op, (Update, Rename, Remove)):
            self._named(op)
        elif isinstance(op, Configure):
            if op.field == "scene":
                if set(op.changes) - {"name", "brief"}:
                    raise ValueError("set scene accepts only name and brief")
                self.model.update(op.changes)
            else:
                self.model[op.field].update(op.changes)
        elif isinstance(op, Tagged):
            matched = [n for n in self.nodes.values() if op.tag in n.get("tags", ())]
            if not matched:
                raise ValueError(f"no nodes tagged {op.tag!r}")
            for item in matched:
                _merge(item, op.changes)
        elif isinstance(op, Splice):
            node = self.nodes[op.name]
            geo = node.get("geometry")
            if not isinstance(geo, dict) or not isinstance(
                geo.get(op.field), (list, tuple)
            ):
                raise TypeError(f"{op.name!r} has no {op.field} sequence")
            items = list(geo[op.field])
            if op.index + op.delete > len(items):
                raise ValueError(f"splice exceeds {op.field} length {len(items)}")
            items[op.index : op.index + op.delete] = op.items
            node["geometry"] = {**geo, op.field: items}
        elif isinstance(op, Transform):
            node = self.nodes[op.name]
            for key, delta in (
                ("location", op.translate),
                ("rotation", op.rotate),
                ("scale", op.scale),
            ):
                values = node.get(key, (1, 1, 1) if key == "scale" else (0, 0, 0))
                node[key] = [
                    a * b if key == "scale" else a + b
                    for a, b in zip(values, delta, strict=True)
                ]
        else:
            self._duplicate(op)

    def finish(self, max_bytes: int | None) -> Scene:
        if max_bytes is not None:
            # Check the expanded records before Pydantic materializes a large duplicated mesh.
            remaining = max_bytes
            for table in self.tables.values():
                for entry in table.values():
                    remaining -= len(json.dumps(entry, ensure_ascii=False).encode())
                    if remaining < 0:
                        raise ValueError("expanded scene exceeds the host's byte limit")
        return Scene.model_validate(
            {
                **self.model,
                **{key: tuple(table.values()) for key, table in self.tables.items()},
            }
        )


def apply_edits(
    scene: Scene,
    edits: Sequence[Operation | Record],
    *,
    max_nodes: int | None = None,
    max_constraints: int | None = None,
    max_bytes: int | None = None,
) -> Scene:
    """Validate the batch, apply it in order, then validate every cross-reference once."""
    operations = EDITS.validate_python(edits)
    draft = _Draft(scene, max_nodes, max_constraints)
    for i, operation in enumerate(operations):
        try:
            draft.apply(operation)
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError(f"operation {i} ({operation.op}): {exc}") from exc
    return draft.finish(max_bytes)


def diff(before: Scene, after: Scene) -> Record:
    """Return changed names and field paths without copying large meshes to the caller."""
    result: Record = {}
    a, b = before.model_dump(mode="json"), after.model_dump(mode="json")
    for key in COLLECTIONS:
        old = {v["name"]: v for v in a.pop(key, [])}
        new = {v["name"]: v for v in b.pop(key, [])}
        added = sorted(new.keys() - old.keys())
        removed = sorted(old.keys() - new.keys())
        changed = {
            k: _fields(old[k], new[k])
            for k in sorted(old.keys() & new.keys())
            if old[k] != new[k]
        }
        if added or removed or changed:
            result[key] = {"added": added, "removed": removed, "changed": changed}
        elif list(old) != list(new):
            result[key] = {"reordered": True}
    if a != b:
        result["settings"] = _fields(a, b)
    return result


def _fields(old: Record, new: Record, prefix: str = "") -> list[str]:
    paths = []
    for key in sorted(old.keys() | new.keys()):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        if isinstance(a, dict) and isinstance(b, dict):
            paths.extend(_fields(a, b, prefix + key + "."))
        else:
            paths.append(prefix + key)
    return paths
