import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from blender_sdk import Box, Camera, Light, Material, Mesh, Node, Render, Scene, Torus

ROOT = Path(__file__).resolve().parents[1]


def test_roundtrip(tmp_path):
    scene = Scene.load(ROOT / "examples/minimal.json")
    assert scene.nodes[0].geometry == Box(size=(2, 2, 2))
    path = tmp_path / "example.json"
    scene.save(path)
    assert Scene.load(path) == scene
    assert Scene.load(path).digest == scene.digest
    changed = scene.updated(render=scene.render.updated(samples=3))
    assert changed.digest != scene.digest
    assert scene.render.samples == 32
    with pytest.raises(ValidationError):
        scene.nodes[0].name = "changed"
    with pytest.raises(ValidationError):
        scene.updated(materials=())


def test_schema():
    schema = Scene.model_json_schema()
    Draft202012Validator.check_schema(schema)
    schema_validator = Draft202012Validator(schema)
    schema_validator.validate(json.loads((ROOT / "examples/minimal.json").read_bytes()))
    schema_validator.validate(
        Scene(
            nodes=(
                Node(
                    name="x",
                    geometry=Mesh(
                        vertices=((0, 0, 0), (1, 0, 0), (0, 1, 0)), faces=((0, 1, 2),)
                    ),
                ),
            )
        ).model_dump(mode="json")
    )
    assert not schema_validator.is_valid(
        {"nodes": [{"name": "x", "geometry": {"radius": 1}}]}
    )


@pytest.mark.parametrize(
    "spec,problem",
    [
        (
            {"nodes": [{"name": "x", "geometry": {"kind": "box", "size": [1, 0, 1]}}]},
            "greater than",
        ),
        ({"nodes": [{"name": "x", "geometry": {"kind": "shell"}}]}, "tag"),
        ({"nodes": [{"name": "x", "material": "m"}]}, "group"),
        (
            {"nodes": [{"name": "x", "geometry": {"kind": "box"}, "material": "m"}]},
            "unknown material",
        ),
        ({"nodes": [{"name": "x", "parent": "b"}]}, "unknown ancestor"),
        (
            {"nodes": [{"name": "x", "parent": "b"}, {"name": "b", "parent": "x"}]},
            "cycle",
        ),
        ({"nodes": [{"name": "Camera"}]}, "duplicate object"),
        ({"nodes": [{"name": "x"}, {"name": "x"}]}, "duplicate object"),
        (
            {"nodes": [{"name": "x"}], "materials": [{"name": "m"}, {"name": "m"}]},
            "duplicate material",
        ),
        ({"nodes": [{"name": "x", "script": "eval()"}]}, "Extra inputs"),
        ({"nodes": [{"name": "猫" * 22}]}, "63 UTF-8 bytes"),
        ({"nodes": [{"name": "x"}], "version": "2"}, "Input should be"),
        ({"nodes": [{"name": "x", "location": [0, float("inf"), 0]}]}, "finite"),
        ({"nodes": [{"name": "x", "scale": [1, True, 1]}]}, "number"),
    ],
)
def test_invalid_models(spec, problem):
    with pytest.raises(ValidationError, match=problem):
        Scene.model_validate(spec)


def test_forward_references_and_long_hierarchy():
    nodes = tuple(Node(name=f"N{i}", parent=f"N{i + 1}") for i in range(1500))
    assert len(Scene(nodes=(*nodes, Node(name="N1500"))).nodes) == 1501


@pytest.mark.parametrize(
    "faces",
    [((0, 1, 3),), ((0, 1, -1),), ((0, 1, 1),), ((0, 1, 2), (2, 1, 0)), ((0, 1),)],
)
def test_bad_faces(faces):
    with pytest.raises(ValidationError):
        Mesh(vertices=((0, 0, 0), (1, 0, 0), (0, 1, 0)), faces=faces)


def test_settings():
    with pytest.raises(ValidationError):
        Material(name="x", color="#xyz")
    with pytest.raises(ValidationError):
        Camera(location=(0, 0, 0))
    assert Light(name="p", kind="point", location=(0, 0, 0))
    with pytest.raises(ValidationError):
        Render(samples=0)
    with pytest.raises(ValidationError):
        Torus(major_radius=1, minor_radius=1)


def test_visibility_goal_is_opt_in_and_serializes():
    from blender_sdk import Frame

    frame = Frame(name="Compose", subject="Root")
    assert "min_visible" not in frame.model_dump()
    assert "max_orbit" not in frame.model_dump()
    opted_in = frame.updated(min_visible=0.95, max_orbit=180)
    assert Frame.model_validate_json(opted_in.model_dump_json()) == opted_in
    for invalid in (
        {"min_visible": True},
        {"min_visible": -0.1},
        {"min_visible": 1.01},
        {"max_orbit": -1},
        {"max_orbit": 181},
        {"max_orbit": True},
        {"max_orbit": 30, "min_visible": 0},
    ):
        with pytest.raises(ValidationError):
            opted_in.updated(**invalid)
