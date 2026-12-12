"""Exercise a trusted import through the path-free agent interface."""

import os
import shutil
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest

from blender_sdk import (
    AssetLibrary,
    AssetMesh,
    Blender,
    Material,
    Node,
    Placement,
    Project,
    Scene,
    Toolbox,
    apply_edits,
)
from blender_sdk.cli import main


def test_repaint_only_selected_slots_in_one_copy():
    shape = AssetMesh(asset="1" * 64, part=0, slots=("Paint", "Chrome", "Paint"))
    source = Scene(
        nodes=(Node(name="A", geometry=shape), Node(name="B", geometry=shape)),
        materials=(Material(name="Red"),),
    )
    edit = {"op": "repaint", "root": "A", "source": "Paint", "material": "Red"}
    changed = apply_edits(source, [edit])
    assert changed.nodes[0].slot_overrides == ("Red", None, "Red")
    assert changed.nodes[1] == source.nodes[1]
    assert apply_edits(changed, [{**edit, "source": "Red", "material": None}]) == source
    with pytest.raises(ValueError, match="no material"):
        apply_edits(source, [{**edit, "source": "Unknown"}])


@pytest.mark.blender
@pytest.mark.skipif(
    not shutil.which(os.getenv("BLENDER_BIN", "blender")), reason="requires Blender"
)
def test_asset_roundtrip_and_agent_edits(tmp_path):
    project = Project(tmp_path / "project")
    source = tmp_path / "input.glb"
    shutil.copyfile(Path(__file__).parents[1] / "docs/camera.glb", source)
    asset = project.assets.import_file(source, name="Camera")
    source.unlink()
    assert len(asset.parts) > 1 and str(tmp_path) not in asset.model_dump_json()
    assert all(
        len(n.name.encode()) <= 63 for n in asset.nodes(Placement(name="B" * 60))
    )
    with Toolbox(project, blender=Blender(threads=2)) as tools:
        found = tools.call("asset_list", {"asset": asset.id, "search": "Paint"})
        assert found.ok and found.data["total"] > 0
        new = tools.call(
            "scene_place",
            {"base": 0, "asset": asset.id, "placement": {"name": "Product", "size": 2}},
        )
        assert new.ok, new.data
        painted = tools.call(
            "scene_edit",
            {
                "base": 1,
                "message": "Repaint",
                "commit": False,
                "edits": [
                    {
                        "op": "add",
                        "collection": "materials",
                        "value": {"name": "Blue", "color": "#274aad"},
                    },
                    {
                        "op": "repaint",
                        "root": "Product",
                        "source": "Paint",
                        "material": "Blue",
                    },
                ],
            },
        )
        assert painted.ok, painted.data
        draft = project.get(painted.data["revision"])
        assert any(n.slot_overrides for n in draft.scene.nodes)
        assert not any(n.slot_overrides for n in project.read().scene.nodes)
        tools.session.measure(project.read().scene)
        out = tools.session.build(draft.scene, tmp_path / "export", formats=("blend",))
        assert out.manifest["sync"]["meshes_built"] == 0
    (out.directory / "unrelated.log").write_text("local debugging")
    with ZipFile(out.pack()) as bundle:
        assert set(bundle.namelist()) == {
            "scene.json",
            "manifest.json",
            "scene.blend",
            f"assets/{asset.id}/asset.json",
            f"assets/{asset.id}/meshes.blend",
        }
        assert Scene.model_validate_json(bundle.read("scene.json")) == draft.scene
    with pytest.raises(FileExistsError):
        out.pack()
    # Reopen the native file to inspect saved UI state and append provenance.
    check = """
import bpy
for screen in bpy.data.screens:
    for area in screen.areas:
        for space in area.spaces:
            if space.type == "FILE_BROWSER" and space.params:
                assert space.params.directory == b"//", space.params.directory
for item in bpy.data.materials:
    ref = item.library_weak_reference
    if ref:
        assert ref.filepath.startswith("//assets/"), ref.filepath
"""
    process = subprocess.run(
        [
            os.getenv("BLENDER_BIN", "blender"),
            "-b",
            "--factory-startup",
            "--disable-autoexec",
            str(out.artifacts["blend"]),
            "--python-exit-code",
            "1",
            "--python-expr",
            check,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    copied = tmp_path / "restored"
    assert (
        main(["init", str(out.directory / "scene.json"), "--project", str(copied)]) == 0
    )
    assert Project(copied).assets.get(asset.id, verify=True) == asset
    assert Project(copied).read().scene == draft.scene
    library = AssetLibrary(out.directory / "assets")
    (library.directory / asset.id / "meshes.blend").write_bytes(b"changed")
    with pytest.raises(ValueError, match="content check"):
        library.get(asset.id, verify=True)
    bad_zip = tmp_path / "changed.zip"
    with pytest.raises(ValueError, match="changed since"):
        out.pack(bad_zip)
    assert not bad_zip.exists()
