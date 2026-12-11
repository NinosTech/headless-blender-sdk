import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from pydantic import ValidationError

from blender_sdk import (
    Align,
    Box,
    Conflict,
    Frame,
    Material,
    Node,
    Project,
    Scene,
    apply_edits,
    diff,
)


def assembly():
    return Scene(
        name="Assembly",
        nodes=(
            Node(name="Base", geometry=Box(), tags=("part",)),
            Node(name="Mount", location=(2, 0, 0)),
            Node(
                name="Tooth",
                parent="Mount",
                geometry=Box(size=(1, 2, 3)),
                tags=("part",),
                material="Steel",
            ),
        ),
        materials=(Material(name="Steel"),),
        constraints=(
            Align(
                name="Stack",
                subject="Tooth",
                target="Base",
                axis="z",
                edge="min",
                target_edge="max",
            ),
            Frame(name="Focus", subject="Mount"),
        ),
    )


def test_rename_and_partial_edits():
    scene = assembly()
    updated = apply_edits(
        scene,
        [
            {
                "op": "update",
                "name": "Tooth",
                "changes": {"geometry": {"size": [3, 3, 3]}},
            },
            {"op": "rename", "name": "Mount", "to": "Holder"},
            {"op": "rename", "name": "Base", "to": "Floor"},
            {"op": "rename", "name": "Tooth", "to": "Crossbar"},
            {"op": "rename", "collection": "materials", "name": "Steel", "to": "Iron"},
            {
                "op": "set",
                "field": "scene",
                "changes": {"brief": "polished industrial prototype"},
            },
            {"op": "set", "field": "camera", "changes": {"lens_mm": 80}},
            {"op": "set", "field": "render", "changes": {"width": 480}},
            {"op": "tagged", "tag": "part", "changes": {"bevel": 0.05}},
        ],
    )
    part = updated.nodes[2]
    assert part.parent == "Holder" and part.material == "Iron"
    assert part.geometry == Box(size=(3, 3, 3))
    assert updated.nodes[0].bevel == part.bevel == 0.05
    assert updated.constraints[0].target == "Floor"
    assert updated.constraints[0].subject == "Crossbar"
    assert updated.constraints[1].subject == "Holder"
    assert updated.brief.startswith("polished")
    assert scene == assembly()
    assert diff(scene, updated)["settings"] == [
        "brief",
        "camera.lens_mm",
        "render.width",
    ]


def test_geometry_replacement():
    scene = assembly()
    updated = apply_edits(
        scene,
        [
            {
                "op": "update",
                "name": "Tooth",
                "changes": {"geometry": {"kind": "sphere", "radius": 3}},
            }
        ],
    )
    assert updated.nodes[2].geometry.radius == 3
    assert diff(scene, updated)["nodes"]["changed"] == {
        "Tooth": [
            "geometry.kind",
            "geometry.radius",
            "geometry.rings",
            "geometry.segments",
            "geometry.size",
        ]
    }


def test_radial_and_linear_copy():
    original = assembly()
    clone = apply_edits(
        original,
        [
            {
                "op": "duplicate",
                "name": "Mount",
                "to": "Bolt",
                "count": 3,
                "angle": 90,
                "offset": [0, 0, 1],
                "copy_constraints": True,
            },
            {
                "op": "transform",
                "name": "Bolt 1/Tooth",
                "rotate": [15, 0, 90],
                "scale": [2, 1, 2],
                "translate": [1, 0, 0],
            },
        ],
    )
    assert len(clone.nodes) == 9
    assert len(clone.constraints) == 5
    assert clone.constraints[-1].target == "Base"
    assert clone.constraints[-1].subject == "Bolt 3/Tooth"
    assert clone.nodes[3].location == pytest.approx((0, 2, 1))
    assert clone.nodes[4].parent == "Bolt 1"
    assert clone.nodes[4].scale == (2, 1, 2)
    assert clone.nodes[4].rotation == (15, 0, 90)
    assert clone.nodes[5].location == pytest.approx((-2, 0, 2))
    assert clone.nodes[-2].location == pytest.approx((0, -2, 3))
    assert clone.nodes[-2].rotation == (0, 0, 270)
    with pytest.raises(ValueError, match="node limit"):
        apply_edits(
            original,
            [{"op": "duplicate", "name": "Mount", "to": "X", "count": 4}],
            max_nodes=8,
        )


def test_delete_integrity_and_deferred_validation():
    scene = assembly()
    with pytest.raises(ValidationError):
        apply_edits(scene, [{"op": "remove", "name": "Mount"}])
    reduced = apply_edits(scene, [{"op": "remove", "name": "Mount", "cascade": True}])
    assert reduced.nodes == (scene.nodes[0],)
    assert not reduced.constraints
    newer = apply_edits(
        reduced,
        [
            {"op": "add", "value": {"name": "A", "parent": "B"}},
            {"op": "add", "value": {"name": "B"}},
        ],
    )
    assert newer.nodes[-2].parent == "B"
    with pytest.raises(ValueError, match="no nodes tagged"):
        apply_edits(
            reduced, [{"op": "tagged", "tag": "missing", "changes": {"bevel": 1}}]
        )


def test_revision_history_and_recovery(tmp_path):
    p = Project(tmp_path)
    assert p.head == 0
    v1 = p.commit(assembly(), base=0, message="Begin assembly")
    v2 = p.edit(
        [{"op": "transform", "name": "Mount", "translate": [1, 0, 0]}],
        base=1,
        message="Increase distance",
    )
    q = Project(tmp_path)
    assert q.read() == v2
    assert q.diff(1, 2) == {
        "nodes": {"added": [], "removed": [], "changed": {"Mount": ["location"]}}
    }
    with pytest.raises(Conflict):
        p.edit(
            [{"op": "remove", "name": "Mount", "cascade": True}],
            base=1,
            message="stale",
        )
    with pytest.raises(ValueError):
        p.edit(
            [
                {"op": "rename", "name": "Mount", "to": "New"},
                {"op": "remove", "name": "Bad"},
            ],
            base=2,
            message="fail",
        )
    assert p.head == 2
    v3 = q.restore(1, base=2)
    assert v3.scene == v1.scene
    assert p.head == 3 and p.read(2) == v2
    assert p.history(limit=1)[0]["restored_from"] == 1
    assert p.history(before=2)[0]["message"] == v1.message
    with pytest.raises(ValueError, match="no changes"):
        q.restore(1, base=3)
    assert p.restore(2, base=3).scene == v2.scene
    with sqlite3.connect(p.database) as db:
        db.execute("UPDATE revisions SET digest='invalid' WHERE revision=1")
    with pytest.raises(ValueError, match="checksum"):
        p.read(1)


def test_concurrent_edit(tmp_path):
    project = Project(tmp_path)
    project.commit(assembly(), base=0, message="initial")
    gate = Barrier(4)

    def attempt(i):
        copy = Project(tmp_path)
        gate.wait(timeout=5)
        try:
            copy.commit(assembly().updated(name=f"Scene {i}"), base=1, message=str(i))
            return "committed"
        except Conflict as e:
            return e.actual

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(attempt, range(4)))
    assert results.count("committed") == 1
    assert results.count(2) == 3
    assert len(project.history()) == 2
