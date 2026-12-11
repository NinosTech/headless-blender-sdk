"""Exercise the real incremental process, geometric solver and feedback loop."""

import io
import os
import shutil
import subprocess

import pytest
from PIL import Image

from blender_sdk import (
    Align,
    Blender,
    Box,
    BuildError,
    Camera,
    Clearance,
    ExposureGoal,
    Extrusion,
    Frame,
    Inside,
    Lathe,
    Light,
    Material,
    Mesh,
    Node,
    Render,
    Scene,
    Sphere,
    Toolbox,
    Tube,
    View,
    apply_edits,
)

BINARY = shutil.which(os.environ.get("BLENDER_BIN", "blender"))
pytestmark = [
    pytest.mark.blender,
    pytest.mark.skipif(not BINARY, reason="requires Blender"),
]


@pytest.fixture(scope="module")
def worker():
    with Blender(timeout=30).session() as session:
        yield session


def prototype():
    return Scene(
        name="Assembly",
        nodes=(
            Node(name="Root", rotation=(0, 0, 29), scale=(0.8, 1.2, 1.1)),
            Node(
                name="Housing",
                geometry=Box(size=(2, 1, 2)),
                bevel=0.05,
                material="Enamel",
                parent="Root",
                tags=("shell",),
            ),
            Node(
                name="Dial",
                geometry=Sphere(radius=0.6),
                parent="Root",
                location=(0, -0.75, 0.2),
            ),
        ),
        materials=(Material(name="Enamel", color="#f06030", coat=0.1),),
        lights=(Light(name="Key", location=(2, -4, 6), power=400),),
        camera=Camera(location=(0, -8, 0)),
        render=Render(width=240, height=180, samples=2),
    )


def test_reuse_sync_and_clean_build(worker, tmp_path):
    s = prototype()
    before = worker.measure(s)
    repeated = worker.measure(s)
    assert repeated["sync"]["reused"] == 3
    assert repeated["sync"]["meshes_built"] == 0
    changed = apply_edits(
        s,
        [
            {
                "op": "update",
                "collection": "materials",
                "name": "Enamel",
                "changes": {"color": "#339944"},
            },
            {"op": "transform", "name": "Root", "translate": [0.1, 0, 0]},
        ],
    )
    data = worker.measure(changed)
    assert data["sync"]["reused"] == 2 and data["sync"]["materials_updated"] == 1
    assert data["sync"]["meshes_built"] == 0
    assert data["nodes"]["Housing"]["bounds"][0][0] == pytest.approx(
        before["nodes"]["Housing"]["bounds"][0][0] + 0.1
    )
    s2 = apply_edits(
        changed,
        [
            {"op": "update", "name": "Dial", "changes": {"geometry": {"radius": 0.41}}},
            {"op": "rename", "name": "Root", "to": "Body"},
            {"op": "rename", "name": "Key", "collection": "lights", "to": "New key"},
            {"op": "set", "field": "camera", "changes": {"name": "New camera"}},
        ],
    )
    assert worker.measure(s2)["sync"]["meshes_built"] == 1
    worker.preview(
        s2, View(view="top", isolate=True, focus=("Dial",), size=96, samples=1)
    )
    warm = worker.build(s2, tmp_path / "warm", formats=("blend", "glb", "png"))
    cold = Blender().build(s2, tmp_path / "cold", formats=("blend", "glb", "png"))
    assert warm.manifest["nodes"] == cold.manifest["nodes"]
    assert warm.manifest["sync"]["reused"] == 3
    with Image.open(warm.artifacts["png"]) as a, Image.open(cold.artifacts["png"]) as b:
        assert a.size == b.size == (240, 180)
        assert (
            sum(abs(i - j) for i, j in zip(a.tobytes(), b.tobytes(), strict=True))
            / len(a.tobytes())
            < 2
        )
    code = """
import bpy,json
from pathlib import Path
project=json.loads(bpy.data.texts["scene.json"].as_string())
assert project==json.loads(Path(bpy.data.filepath).with_suffix(".json").read_bytes())
assert set(bpy.data.objects.keys())=={"Housing","Dial","Body","New camera","New key"}
assert bpy.data.objects["Dial"].parent.name=="Body"
assert bpy.data.objects["Housing"].hide_render is False
assert bpy.context.scene.camera.name=="New camera"
assert list(bpy.data.objects["Housing"]["sdk_tags"])==["shell"]
assert bpy.context.scene.render.filepath=="//scene.png"
"""
    subprocess.run(
        [
            BINARY,
            "-b",
            "--factory-startup",
            "--disable-autoexec",
            str(warm.artifacts["blend"]),
            "--python-exit-code",
            "1",
            "--python-expr",
            code,
        ],
        check=True,
        timeout=20,
    )


def test_procedural_shapes_and_topology(worker):
    scene = Scene(
        nodes=(
            Node(
                name="Prism",
                geometry=Extrusion(
                    outline=((0, 0), (0, 2), (1, 2), (1, 1), (2, 1), (2, 0)), depth=1
                ),
            ),
            Node(
                name="Bowl",
                geometry=Lathe(
                    profile=((0, 0), (1, 0), (1, 1), (0.9, 1), (0.9, 0.1), (0, 0.1)),
                    segments=16,
                ),
            ),
            Node(
                name="Pipe",
                geometry=Tube(
                    points=((0, 0, 0), (0, 0, 1), (1, 0, 1)), radius=0.2, sides=12
                ),
            ),
            Node(
                name="Open",
                geometry=Mesh(
                    vertices=((0, 0, 0), (1, 0, 0), (0, 1, 0)), faces=((0, 1, 2),)
                ),
            ),
        )
    )
    info = worker.measure(scene)["nodes"]
    assert info["Prism"]["vertices"] == 12
    assert info["Bowl"]["vertices"] == 66
    assert info["Pipe"]["vertices"] == 36
    assert info["Open"]["boundary_edges"] == 3
    for key in ("Prism", "Bowl", "Pipe"):
        assert not any(
            info[key][p]
            for p in ("boundary_edges", "nonmanifold_edges", "degenerate_triangles")
        )


def test_mask_pick_and_isolation(worker):
    scene = prototype()
    view = View(
        view="front", focus=("Housing",), isolate=True, size=160, grid=80, samples=2
    )
    before = worker.measure(scene)
    preview = worker.preview(scene, view)
    assert preview.report["size"] == [160, 120]
    assert set(preview.report["visible"]) == {"Housing"}
    assert preview.report["focus_coverage"] > 0.3
    assert Image.open(io.BytesIO(preview.mask)).size == (160, 120)
    assert worker.pick(scene, 0.5, 0.5, view)["name"] == "Housing"
    assert worker.pick(scene, 0, 0, view) is None
    assert worker.pick(scene, 0.5, 0.5)["name"] == "Dial"
    assert worker.measure(scene)["nodes"] == before["nodes"]
    with pytest.raises(ValueError):
        worker.pick(scene, 1.25, 0)


@pytest.mark.parametrize(
    "view", ["front", "back", "left", "right", "top", "bottom", "iso"]
)
def test_presets(worker, view):
    scene = Scene(nodes=(Node(name="Sphere", location=(2, 2, 2), geometry=Sphere()),))
    hit = worker.pick(scene, 0.5, 0.5, View(view=view))
    assert hit["name"] == "Sphere"


@pytest.mark.parametrize("portrait", [False, True])
@pytest.mark.parametrize("orthographic", [False, True])
def test_repair_under_transformed_parent(worker, portrait, orthographic):
    s = prototype()
    s = s.updated(
        camera=Camera(
            location=(0, -1, 0.4),
            target=(0, 0, 0.4),
            ortho_scale=1 if orthographic else None,
        ),
        render=s.render.updated(width=180, height=240) if portrait else s.render,
        constraints=(
            Align(name="floor", subject="Root", axis="z", edge="min"),
            Clearance(
                name="apart",
                subject="Dial",
                axis="x",
                target="Housing",
                gap=0.12,
                side="negative",
            ),
            Align(
                name="line", subject="Dial", axis="z", edge="center", target="Housing"
            ),
            Frame(name="hero", subject="Root", margin=0.12, min_fill=0.6),
        ),
    )
    original = worker.check(s)
    assert not original["satisfied"]
    result = worker.repair(s)
    assert result.ok, result.reason
    assert result.scene == apply_edits(s, result.edits)
    assert worker.check(result.scene)["satisfied"]
    checks = result.trace[-1]["checks"]
    assert checks[0]["measurements"][0]["actual"] == pytest.approx(0, abs=1e-5)
    assert checks[-1]["fill"] == pytest.approx(0.76, abs=1e-5)
    assert result.preview.report["focus_coverage"] > 0
    assert not worker.repair(result.scene).edits


def test_inside_and_clearance(worker):
    s = Scene(
        nodes=(
            Node(name="Container", geometry=Box(size=(8, 8, 8))),
            Node(name="Obstacle", geometry=Box()),
            Node(name="Part", geometry=Box(), location=(7, 9, 0)),
        ),
        constraints=(
            Inside(name="bounds", subject="Part", target="Container", margin=0.4),
            Clearance(
                name="gap", subject="Part", target="Obstacle", axis="z", gap=0.25
            ),
        ),
    )
    r = worker.repair(s)
    assert r.ok
    assert r.scene.nodes[-1].location == pytest.approx((3.1, 3.1, 1.25), abs=1e-5)
    conflict = s.updated(
        constraints=(*s.constraints, Align(name="pin", subject="Part", axis="z"))
    )
    bad = worker.repair(conflict)
    assert not bad.ok and bad.scene == conflict and not bad.edits
    assert "conflicting" in bad.reason


def test_exposure_and_failure(worker):
    s = prototype().updated(render=Render(exposure=-6))
    goal = ExposureGoal(subject="Root", median=115, tolerance=12)
    result = worker.repair(s, exposure=goal)
    assert result.ok, result.reason
    assert result.trace[0]["exposure"]["median"] < 50
    assert abs(result.preview.report["luminance"]["median"] - 115) <= 12
    assert result.scene.render.exposure > s.render.exposure
    dark = s.updated(lights=(), render=s.render.updated(strength=0))
    failed = worker.repair(dark, exposure=goal, max_steps=1)
    assert not failed.ok and failed.scene == dark and not failed.edits
    assert "converge" in failed.reason


def test_occlusion_prevents_false_success(worker):
    s = Scene(
        nodes=(
            Node(name="Panel", geometry=Box(size=(5, 0.1, 5)), location=(0, -1.5, 0)),
            Node(name="Hidden", geometry=Box()),
        ),
        camera=Camera(location=(0, -6, 0)),
        constraints=(Frame(name="subject", subject="Hidden"),),
    )
    assert worker.check(s)["satisfied"]
    result = worker.repair(s)
    assert not result.ok and "no visible samples" in result.reason


def test_worker_failure_restarts_and_close(tmp_path):
    with Blender(timeout=15).session() as session:
        s = prototype()
        with pytest.raises(BuildError, match="unknown focus"):
            session.preview(s, View(focus=("Missing",)))
        assert session.measure(s)["sync"]["added"] == 3
    with pytest.raises(BuildError, match="closed"):
        session.measure(s)
    with (
        Blender(timeout=0.0001).session() as short,
        pytest.raises(BuildError, match="exceeded"),
    ):
        short.build(s, tmp_path / "partial")
    assert not (tmp_path / "partial").exists()


def test_tool_roundtrip_and_guards(tmp_path):
    with Toolbox(tmp_path) as tools:
        guide = tools.call("scene_guide").data["guide"]
        assert tools.call("scene_create", guide["create"]).ok
        edit = guide["edit"]
        draft = tools.call("scene_edit", {**edit, "repair": False, "view": None}).data[
            "revision"
        ]
        assert not tools.call("scene_export", {"revision": draft}).ok
        repair = tools.call(
            "scene_repair", {"base": 1, "draft": draft, "commit": False}
        )
        key = repair.data["revision"]
        assert key != draft and tools.project.head == 1
        measured = tools.call("scene_measure", {"revision": key, "names": ["Piece"]})
        assert measured.data["satisfied"]
        assert measured.data["nodes"]["Piece"]["bounds"][0][-1] == pytest.approx(
            0, abs=1e-5
        )
        views = tools.call(
            "scene_preview",
            {
                "revision": key,
                "view": {"size": 96, "samples": 1},
                "additional_views": ["top"],
                "mask": True,
            },
        )
        assert len(views.images) == 4
        assert tools.call("scene_accept", {"base": 1, "draft": key}).ok
        exported = tools.call("scene_export", {"formats": ["blend", "png", "glb"]})
        assert exported.ok
        assert set(exported.data["artifacts"]) == {"blend", "png", "glb"}
        failed = tools.call(
            "scene_edit",
            {
                "base": 2,
                "message": "impossible",
                "repair": True,
                "edits": [
                    {
                        "op": "add",
                        "collection": "constraints",
                        "value": {
                            "name": "bad",
                            "kind": "align",
                            "axis": "z",
                            "subject": "Piece",
                            "edge": "min",
                            "offset": 9,
                        },
                    }
                ],
            },
        )
        assert not failed.ok and failed.data["error"] == "unresolved"
        assert tools.project.head == 2


def test_reverse_hierarchy_in_one_transaction(worker):
    scene = Scene(
        nodes=(
            Node(name="A"),
            Node(name="B", parent="A"),
            Node(name="C", parent="B", geometry=Box(), location=(1, 0, 0)),
        )
    )
    swapped = apply_edits(
        scene,
        [
            {
                "op": "update",
                "name": "A",
                "changes": {"parent": "B", "location": [10, 0, 0]},
            },
            {
                "op": "update",
                "name": "B",
                "changes": {"parent": None, "location": [5, 0, 0]},
            },
            {"op": "update", "name": "C", "changes": {"parent": "A"}},
        ],
    )
    worker.measure(scene)
    now = worker.measure(swapped)
    assert now["sync"]["meshes_built"] == 0
    assert now["nodes"]["C"]["bounds"][0][0] == pytest.approx(15.5)
    with Blender().session() as cold:
        assert now["nodes"] == cold.measure(swapped)["nodes"]


def test_csg_cutout_intersections_and_no_leftover_operands(worker, tmp_path):
    import json
    import struct

    from blender_sdk import CSG, Boolean, Cylinder

    panel = Node(
        name="Panel",
        geometry=CSG(
            base=Box(size=(3, 2, 0.3)),
            steps=(Boolean(operation="difference", geometry=Cylinder(radius=0.66)),),
        ),
    )
    scene = Scene(nodes=(panel,))
    assert worker.pick(scene, 0.5, 0.5, View(view="top")) is None
    assert worker.pick(scene, 0.8, 0.5, View(view="top"))["name"] == "Panel"
    result = worker.build(scene, tmp_path / "panel", formats=("glb",))
    content = result.artifacts["glb"].read_bytes()
    n = struct.unpack("<I", content[12:16])[0]
    assert {n["name"] for n in json.loads(content[20 : 20 + n])["nodes"]} == {
        "Camera",
        "Panel",
    }
    scene = scene.updated(
        nodes=(panel, Node(name="Pin", geometry=Cylinder(radius=0.2)))
    )
    pairs = [("Panel", "Pin")]
    assert (
        worker.measure(scene, pairs=pairs)["pairs"][0]["intersecting_surfaces"] is False
    )
    intersect = apply_edits(
        scene, [{"op": "transform", "name": "Pin", "translate": [0.68, 0, 0]}]
    )
    assert worker.measure(intersect, pairs=pairs)["pairs"][0]["intersecting_surfaces"]
    moved = apply_edits(
        scene,
        [
            {
                "op": "splice",
                "name": "Panel",
                "field": "steps",
                "index": 0,
                "delete": 1,
                "items": [
                    {
                        "operation": "intersect",
                        "geometry": {"kind": "box", "size": [1, 3, 1]},
                    }
                ],
            }
        ],
    )
    data = worker.measure(moved)
    assert data["sync"]["meshes_built"] == 1
    assert data["nodes"]["Panel"]["bounds"][1][0] == pytest.approx(0.5)
    with Toolbox(tmp_path / "measure") as toolbox:
        toolbox.project.commit(scene, base=0, message="clear")
        report = toolbox.call("scene_measure", {"pairs": pairs})
        pair = report.data["pairs"][0]
        assert pair["bounds_overlap"] and not pair["intersecting_surfaces"]


def test_visual_compare(tmp_path):
    with Toolbox(tmp_path) as tools:
        tools.project.commit(prototype(), base=0, message="original")
        tools.project.edit(
            [
                {
                    "op": "update",
                    "collection": "materials",
                    "name": "Enamel",
                    "changes": {"color": "#332aee"},
                }
            ],
            base=1,
            message="blue",
        )
        answer = tools.call(
            "scene_compare", {"start": 1, "end": 2, "view": {"size": 160, "samples": 3}}
        )
        assert answer.ok and len(answer.images) == 3
        assert 0.01 < answer.data["visual"]["changed_fraction"] < 0.5
        assert answer.data["visual"]["changed_box"]
        for path in answer.images:
            with Image.open(path) as img:
                assert img.size == (160, 120)


def blocked_shot(orbit=0, ortho=None):
    return Scene(
        nodes=(
            Node(name="Root"),
            Node(name="Part", parent="Root", geometry=Box()),
            Node(
                name="Screen",
                geometry=Box(size=(0.45, 0.1, 1.8)),
                location=(0.26, -1.5, 0),
            ),
            Node(name="Behind", geometry=Box(size=(2, 0.1, 2)), location=(0, 1.5, 0)),
        ),
        camera=Camera(location=(0, -6, 0), ortho_scale=ortho),
        constraints=(
            Frame(
                name="Show",
                subject="Root",
                margin=0.1,
                min_fill=0.75,
                min_visible=0.97,
                max_orbit=orbit,
            ),
        ),
    )


@pytest.mark.parametrize("ortho", [None, 4])
def test_visible_silhouette_and_bounded_search(worker, ortho):
    from math import acos, degrees, dist

    initial = blocked_shot(50, ortho)
    observation = worker.check(initial)["checks"][0]
    assert not observation["satisfied"]
    before = observation["visibility"]
    assert 0.3 < before["fraction"] < 0.8
    assert before["blockers"] == {"Screen": before["samples"] - before["visible"]}
    result = worker.repair(initial, max_steps=1)
    assert result.ok, result.reason
    final = result.scene
    assert initial.updated(camera=final.camera) == final
    assert apply_edits(initial, result.edits) == final
    search = result.trace[0]["search"]
    assert search["tried"] >= search["verified"] > 0
    assert 0 < search["degrees"] <= 50
    camera = final.camera
    angle = degrees(
        acos(
            (camera.target[1] - camera.location[1])
            / dist(camera.target, camera.location)
        )
    )
    assert angle == pytest.approx(search["degrees"], abs=0.002)
    assert (camera.ortho_scale is None) == (ortho is None)
    assert camera.lens_mm == initial.camera.lens_mm
    check = worker.check(final)["checks"][0]
    assert check["satisfied"] and check["visibility"]["fraction"] >= 0.97
    assert check["visibility"] == search["visibility"]
    assert not worker.repair(final).edits
    assert worker.check(initial)["checks"][0] == observation


@pytest.mark.parametrize("orbit", [0, 2])
def test_visibility_budget_failure_does_not_mutate_scene(worker, orbit):
    scene = blocked_shot(orbit)
    result = worker.repair(scene)
    assert not result.ok and result.scene == scene and not result.edits
    assert "visibility" in result.reason
    search = result.trace[-1]["search"]
    assert not search["camera"] and search["degrees"] <= orbit
    assert search["tried"] == (9 if orbit else 1)
    assert search["visibility"]["blockers"].get("Screen")
    assert worker.pick(scene, 0.55, 0.5)["name"] == "Screen"


def test_visibility_checks_guard_export_and_support_review(tmp_path):
    with Toolbox(tmp_path) as tools:
        tools.project.commit(blocked_shot(), base=0, message="Blocked shot")
        refused = tools.call("scene_repair", {"base": 1})
        assert not refused.ok and not refused.data["committed"]
        assert refused.data["repair"]["search"]["camera"] is None
        assert tools.project.head == 1
        failed = tools.call("scene_export", {"formats": ["blend"]})
        assert failed.data["error"] == "unsatisfied_constraints"
        assert failed.data["unmet"][0]["visibility"]["blockers"].get("Screen")
        draft = tools.call(
            "scene_edit",
            {
                "base": 1,
                "message": "Find a view",
                "repair": True,
                "commit": False,
                "edits": [
                    {
                        "op": "update",
                        "collection": "constraints",
                        "name": "Show",
                        "changes": {"max_orbit": 45},
                    }
                ],
            },
        )
        assert draft.ok, draft.data
        key = draft.data["revision"]
        assert tools.project.head == 1 and key.startswith("d_")
        measured = tools.call("scene_measure", {"revision": key}).data
        assert (
            measured["satisfied"] and measured["checks"][0]["visibility"]["sufficient"]
        )
        assert tools.call("scene_export", {"revision": key, "formats": ["blend"]}).ok
        assert tools.project.head == 1
