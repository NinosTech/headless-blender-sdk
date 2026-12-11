import json
import subprocess
import sys

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from blender_sdk import (
    Blender,
    Extrusion,
    Lathe,
    Limits,
    Project,
    Scene,
    Toolbox,
    Tube,
    View,
    catalog,
)

MODEL = {
    "nodes": [
        {"name": "Frame"},
        {
            "name": "Sample",
            "parent": "Frame",
            "geometry": {"kind": "box"},
            "tags": ["front"],
        },
    ]
}
BATCH = {
    "base": 1,
    "commit": False,
    "message": "offset",
    "edits": [{"op": "update", "name": "Sample", "changes": {"location": [0.2, 0, 0]}}],
}


def test_catalog_and_no_blender_workflow(tmp_path):
    no_blender = Blender(executable=tmp_path / "missing")
    with Toolbox(tmp_path, blender=no_blender) as tools:
        guide = tools.call("scene_guide").data["guide"]
        schemas = {t["name"]: t["inputSchema"] for t in catalog()}
        assert len(schemas) == len(catalog(functions=True))
        for schema in schemas.values():
            Draft202012Validator.check_schema(schema)
        for function in catalog(functions=True):
            assert function["parameters"] == schemas[function["name"]]
        for topic in ("scene", "geometry", "constraints", "edits", "view"):
            reply = tools.call("scene_guide", {"topic": topic})
            Draft202012Validator.check_schema(reply.data["guide"])
        for operation in ("create", "edit"):
            Draft202012Validator(schemas[f"scene_{operation}"]).validate(
                guide[operation]
            )
        assert tools.call("scene_inspect").data["head"] == 0
        assert tools.call("scene_validate", {"scene": MODEL}).ok
        assert tools.call("scene_create", {"scene": MODEL}).data["revision"] == 1
        assert tools.call("scene_create", {"scene": MODEL}).data["error"] == "conflict"
        assert tools.call("scene_inspect").data["roots"] == ["Frame"]
        assert (
            tools.call(
                "scene_inspect", {"collection": "nodes", "root": "Frame", "limit": 1}
            ).data["next_offset"]
            == 1
        )
        sample = tools.call(
            "scene_inspect",
            {"collection": "nodes", "tag": "front", "search": "AMP", "detail": True},
        )
        assert sample.data["nodes"][0]["geometry"]["kind"] == "box"
        assert not tools.call("scene_preview").ok
        assert not tools.call("scene_edit", {**BATCH, "commit": True, "view": {}}).ok
        assert tools.project.head == 1
        draft = tools.call("scene_edit", BATCH)
        assert draft.ok and not draft.data["committed"]
        key = draft.data["revision"]
        assert tools.call("scene_compare", {"start": 1, "end": key}).data["diff"][
            "nodes"
        ]["changed"] == {"Sample": ["location"]}
    with Toolbox(tmp_path, blender=no_blender) as tools:
        assert tools.call("scene_history").data["drafts"][0]["id"] == key
        assert (
            tools.call("scene_inspect", {"revision": key}).data["model_sha256"]
            == draft.data["model_sha256"]
        )
        change = tools.call(
            "scene_edit",
            {
                **BATCH,
                "draft": key,
                "edits": [
                    {"op": "transform", "name": "Sample", "translate": [1, 0, 0]}
                ],
            },
        )
        assert tools.project.get(change.data["revision"]).scene.nodes[1].location[
            0
        ] == pytest.approx(1.2)
        assert (
            tools.call("scene_accept", {"base": 1, "draft": key}).data["model_sha256"]
            == draft.data["model_sha256"]
        )
        stale = tools.call(
            "scene_accept", {"base": 1, "draft": change.data["revision"]}
        )
        assert (
            not stale.ok
            and stale.data["error"] == "conflict"
            and stale.data["head"] == 2
        )
        assert not tools.call("scene_accept", {"base": 2, "draft": key}).ok
        assert (
            tools.call("scene_restore", {"base": 2, "revision": 1}).data["revision"]
            == 3
        )
        assert tools.project.read().scene == Scene.model_validate(MODEL)


@pytest.mark.parametrize(
    "name,args",
    [
        ("scene_create", {"scene": {"nodes": []}}),
        ("scene_create", {"scene": MODEL, "path": "elsewhere"}),
        ("scene_create", {"scene": {**MODEL, "script": "import sys"}}),
        ("scene_edit", {"edits": []}),
        ("scene_edit", {**BATCH, "base": True}),
        ("scene_edit", {**BATCH, "edits": [{"op": "python", "code": "..."}]}),
        ("scene_export", {"formats": ["../path"]}),
        ("scene_export", {"executable": "blender"}),
        ("scene_restore", {"base": 1, "revision": -1}),
        ("scene_inspect", {"revision": "../foo"}),
        ("scene_preview", {"view": {"isolate": True}}),
        ("scene_preview", {"view": {"size": 99999}}),
        ("scene_pick", {"x": False, "y": 1}),
    ],
)
def test_bad_call(tmp_path, name, args):
    with Toolbox(tmp_path) as tools:
        result = tools.call(name, args)
        assert not result.ok
        assert result.data["error"] == "validation"
        assert result.data["issues"][0]["loc"]
        assert tools.project.head == 0


def test_limits(tmp_path):
    with Toolbox(
        tmp_path,
        limits=Limits(max_nodes=2, max_vertices=15, max_sample_pixels=12_000_000),
    ) as tools:
        assert not tools.call(
            "scene_validate",
            {"scene": {"nodes": [{"name": "object", "geometry": {"kind": "sphere"}}]}},
        ).ok
        assert tools.call("scene_create", {"scene": MODEL}).ok
        assert not tools.call(
            "scene_edit",
            {**BATCH, "edits": [{"op": "duplicate", "name": "Frame", "to": "copy"}]},
        ).ok
        assert not tools.call(
            "scene_edit",
            {
                **BATCH,
                "edits": [
                    {"op": "set", "field": "render", "changes": {"samples": 1024}}
                ],
            },
        ).ok
        assert not tools.call(
            "scene_preview", {"view": {"size": 1536, "samples": 64}}
        ).ok
        assert not tools.call("unknown").ok
        assert tools.project.head == 1 and not tools.project.drafts()


def test_cli_and_server_jsonl(tmp_path):
    args = [sys.executable, "-m", "blender_sdk"]
    path = ["--project", str(tmp_path / "directory with spaces")]
    cli = subprocess.run(
        [*args, "init", "-", *path],
        input=json.dumps(MODEL),
        check=True,
        text=True,
        capture_output=True,
    )
    assert json.loads(cli.stdout)["revision"] == 1
    call = subprocess.run(
        [*args, "call", "scene_edit", "--json", json.dumps(BATCH), *path],
        check=True,
        text=True,
        capture_output=True,
    )
    assert json.loads(call.stdout)["revision"].startswith("d_")
    data = 'bad input\n{"id":10,"name":"scene_inspect"}\n{"id":"a","name":"scene_history"}\n'
    response = subprocess.run(
        [*args, "serve", "--transport", "jsonl", *path],
        input=data,
        check=True,
        text=True,
        capture_output=True,
    )
    failure, summary, history = map(json.loads, response.stdout.splitlines())
    assert not failure["ok"] and summary["id"] == 10 and history["id"] == "a"
    assert history["drafts"][0]["id"] == json.loads(call.stdout)["revision"]
    assert len(Project(tmp_path / "directory with spaces").history()) == 1


@pytest.mark.parametrize(
    "create",
    [
        lambda: Extrusion(outline=((0, 0), (1, 1), (1, 0), (0, 1)), depth=1),
        lambda: Extrusion(outline=((0, 0), (2, 0), (1, 0), (0, 1)), depth=1),
        lambda: Lathe(profile=((-1, 0), (1, 1))),
        lambda: Lathe(profile=((1, 0), (0, 1), (1, 2))),
        lambda: Tube(points=((1, 2, 3), (1, 2, 3)), radius=1),
        lambda: View(view="iso", fit=False),
    ],
)
def test_invalid_geometry_and_view(create):
    with pytest.raises(ValidationError):
        create()


def test_splice_is_local_and_transactional(tmp_path):
    geom = {
        "kind": "mesh",
        "vertices": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
        "faces": [[0, 1, 2]],
    }
    with Toolbox(tmp_path) as tools:
        scene = {"nodes": [{"name": "Piece", "geometry": geom}]}
        assert tools.call("scene_create", {"scene": scene}).ok
        edits = [
            {"op": "duplicate", "name": "Piece", "to": "Clone"},
            {
                "op": "splice",
                "name": "Clone",
                "field": "vertices",
                "index": 1,
                "delete": 1,
                "items": [[2, 0, 0]],
            },
        ]
        assert tools.call(
            "scene_edit", {"base": 1, "message": "stretch clone", "edits": edits}
        ).ok
        for name, x in (("Piece", 1), ("Clone", 2)):
            detail = tools.call(
                "scene_inspect",
                {
                    "collection": "nodes",
                    "names": [name],
                    "sequence": "vertices",
                    "offset": 1,
                    "limit": 1,
                },
            )
            assert detail.data["next_offset"] == 2 and detail.data["items"][0][0] == x
        for op in ({"index": 1, "delete": 2}, {"index": 3, "delete": 1}):
            invalid = {**edits[-1], **op, "items": []}
            assert not tools.call(
                "scene_edit", {"base": 2, "message": "invalid", "edits": [invalid]}
            ).ok
        assert tools.project.head == 2
