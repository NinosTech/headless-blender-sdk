"""Surface contact must work under evaluation, parent transforms and edits."""

import os
import shutil

import pytest
from pydantic import ValidationError

from blender_sdk import (
    Align,
    Blender,
    Box,
    Camera,
    Frame,
    Mesh,
    Node,
    Scene,
    Sphere,
    Support,
    apply_edits,
)


@pytest.fixture(scope="module")
def worker():
    if not shutil.which(os.environ.get("BLENDER_BIN", "blender")):
        pytest.skip("requires Blender")
    with Blender(threads=4).session() as session:
        yield session


def cross(gap=0):
    # z=y/4 on a narrow strip. Neither mesh has a vertex above/below
    # the other. Their sloping edge contact occurs at y=0.2.
    support = Mesh(
        vertices=((-0.1, -2, -0.5), (0.1, -2, -0.5), (0.1, 2, 0.5), (-0.1, 2, 0.5)),
        faces=((3, 2, 1, 0),),
    )
    return Scene(
        nodes=(
            Node(name="Rail", geometry=support),
            Node(name="Bar", geometry=Box(size=(2, 0.4, 0.2)), location=(0, 0, 3)),
        ),
        constraints=(Support(name="Rest", subject="Bar", target="Rail", gap=gap),),
    )


def test_support_schema_and_edits():
    scene = cross(0.05)
    renamed = apply_edits(scene, [{"op": "rename", "name": "Rail", "to": "Ramp"}])
    assert renamed.constraints[0].target == "Ramp"
    assert Scene.model_validate_json(renamed.to_json()) == renamed
    with pytest.raises(ValidationError):
        scene.constraints[0].updated(gap=-1)
    with pytest.raises(ValidationError):
        scene.updated(constraints=(scene.constraints[0].updated(target="Missing"),))


@pytest.mark.blender
@pytest.mark.parametrize("gap", [0, 0.125])
def test_edge_contact_reports_evidence_and_replays(worker, gap):
    scene = cross(gap)
    result = worker.repair(scene)
    assert result.ok, result.reason
    assert result.scene.nodes[1].location == pytest.approx((0, 0, 0.15 + gap))
    assert apply_edits(scene, result.edits) == result.scene
    check = worker.check(result.scene)["checks"][0]
    assert check["satisfied"] and check["contact"]["xy"][1] == pytest.approx(0.2)
    assert check["contact"]["gap"] == pytest.approx(gap, abs=1e-6)
    assert check["contact"]["target_z"] == pytest.approx(0.05)
    assert not worker.repair(result.scene).edits


@pytest.mark.blender
def test_disjoint_footprints_and_conflicts_are_atomic(worker):
    scene = cross()
    for x in (1.25, 3.0):
        failed = scene.updated(
            nodes=(scene.nodes[0], scene.nodes[1].updated(location=(x, 0, 2)))
        )
        result = worker.repair(failed)
        assert not result.ok and result.scene == failed and not result.edits
        assert "no shared XY" in result.reason
    conflict = scene.updated(
        constraints=(*scene.constraints, Align(name="Fixed", subject="Bar", axis="z"))
    )
    result = worker.repair(conflict)
    assert not result.ok and result.scene == conflict and "conflicting" in result.reason


@pytest.mark.blender
def test_contact_after_horizontal_solve_under_parent(worker):
    scene = Scene(
        nodes=(
            Node(name="Table", geometry=Box(size=(4, 4, 1))),
            Node(name="Mount", rotation=(12, 23, -28), scale=(1, 2, 0.5)),
            Node(name="Group", parent="Mount", location=(10, 2, 3)),
            Node(name="Peg", geometry=Box(), parent="Group", bevel=0.05),
        ),
        constraints=(
            Support(name="Rest", subject="Group", target="Table"),
            Align(name="X", subject="Group", axis="x"),
            Align(name="Y", subject="Group", axis="y"),
            Frame(
                name="Compose",
                subject="Group",
                margin=0.1,
                min_fill=0.75,
                min_visible=0.95,
                max_orbit=45,
            ),
        ),
        camera=Camera(location=(0, -9, 5)),
    )
    result = worker.repair(scene)
    assert result.ok, result.reason
    assert result.trace[0]["checks"][0]["error"] == "no shared XY support area"
    assert result.trace[-1]["checks"][0]["contact"]["subject_mesh"] == "Peg"
    assert apply_edits(scene, result.edits) == result.scene
    data = worker.measure(result.scene)
    assert data["nodes"]["Peg"]["bounds"][0][2] == pytest.approx(0.5, abs=1e-5)
    assert worker.check(result.scene)["satisfied"]


@pytest.mark.blender
def test_no_contact_at_hole_or_on_same_subtree(worker):
    scene = Scene(
        nodes=(
            Node(name="Stand"),
            Node(name="Left", geometry=Box(), location=(-1.5, 0, 0), parent="Stand"),
            Node(name="Right", geometry=Box(), location=(1.5, 0, 1), parent="Stand"),
            Node(name="Ball", geometry=Sphere(), location=(0, 0, 4)),
        ),
        constraints=(Support(name="Place", subject="Ball", target="Stand"),),
    )
    assert "no shared XY" in worker.repair(scene).reason
    cyclic = scene.updated(constraints=(scene.constraints[0].updated(subject="Left"),))
    assert "disjoint" in worker.repair(cyclic).reason
    moved = apply_edits(
        scene, [{"op": "update", "name": "Ball", "changes": {"location": [1.5, 0, -1]}}]
    )
    out = worker.repair(moved)
    assert out.ok and out.scene.nodes[-1].location[2] == pytest.approx(2.0)


@pytest.mark.blender
def test_support_limits_fail_closed(worker):
    # Two large contact surfaces exceed the pair budget.
    scene = Scene(
        nodes=tuple(
            Node(name=n, geometry=Sphere(segments=96, rings=50)) for n in ("A", "B")
        ),
        constraints=(Support(name="Rest", subject="B", target="A"),),
    )
    result = worker.repair(scene)
    assert "budget exceeded" in result.reason
    assert result.scene == scene and not result.edits
