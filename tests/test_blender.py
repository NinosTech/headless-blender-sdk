"""Integration tests exercise the installed program with no window system."""

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from blender_sdk import (
    Box,
    Camera,
    Cylinder,
    Light,
    Material,
    Mesh,
    Node,
    Render,
    Scene,
    Sphere,
    Torus,
)

pytestmark = pytest.mark.blender
BINARY = shutil.which(os.environ.get("BLENDER_BIN", "blender"))


@pytest.mark.skipif(not BINARY, reason="set BLENDER_BIN or put Blender on PATH")
def test_compile_and_reopen(tmp_path, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    scene = Scene(
        nodes=(
            Node(
                name="Box",
                geometry=Box(size=(2, 1, 1)),
                location=(1, 0, 0),
                parent="Root",
                material="Blue",
                bevel=0.1,
            ),
            Node(name="Root", location=(2, 0, 0), rotation=(0, 0, 90)),
            Node(name="Ball", geometry=Sphere(), smooth=True),
            Node(name="Button", geometry=Cylinder(), location=(-1, 0, 0)),
            Node(name="Ring", geometry=Torus(), location=(0, 0, 1)),
            Node(
                name="Triangle",
                geometry=Mesh(
                    vertices=((0, 0, 0), (1, 0, 0), (0, 1, 0)), faces=((0, 1, 2),)
                ),
                location=(0, 0, -1),
            ),
        ),
        materials=(Material(name="Blue", color="#496db3"),),
        lights=(
            Light(name="Key", location=(2, -2, 4)),
            Light(name="Point", kind="point", location=(-2, 0, 3), power=50),
            Light(name="Sun", kind="sun", location=(1, 1, 1), power=1),
        ),
        camera=Camera(ortho_scale=7),
        render=Render(width=112, height=80, samples=2, transparent=True),
    )
    folder = tmp_path / "path with spaces"
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "blender_sdk",
            "build",
            "-",
            "--out",
            str(folder),
            "--formats",
            "blend",
            "png",
            "glb",
        ],
        input=scene.to_json(),
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert process.returncode == 0, process.stderr
    assert Path(json.loads(process.stdout)["directory"]) == folder
    assert Scene.load(folder / "scene.json") == scene
    manifest = json.loads((folder / "manifest.json").read_bytes())
    assert manifest["model_sha256"] == scene.digest
    assert set(manifest["artifacts"]) == {"blend", "png", "glb"}
    for meta in manifest["artifacts"].values():
        data = (folder / meta["file"]).read_bytes()
        assert len(data) == meta["bytes"] > 0
        assert hashlib.sha256(data).hexdigest() == meta["sha256"]
    box = manifest["nodes"]["Box"]
    assert box["bounds"][0] == pytest.approx([1.5, 0, -0.5], abs=1e-5)
    assert box["bounds"][1] == pytest.approx([2.5, 2, 0.5], abs=1e-5)
    assert box["triangles"] > 12
    assert manifest["nodes"]["Triangle"]["triangles"] == 1
    png = (folder / "scene.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert b".blender-" not in png
    assert b"tEXtDate" not in png and b"tEXtRenderTime" not in png
    assert struct.unpack(">II", png[16:24]) == (112, 80)
    glb = (folder / "scene.glb").read_bytes()
    magic, version, size, n, kind = struct.unpack("<4sIII4s", glb[:20])
    assert (magic, version, size, kind) == (b"glTF", 2, len(glb), b"JSON")
    doc = json.loads(glb[20 : 20 + n])
    assert {node.name for node in scene.nodes} <= {
        node["name"] for node in doc["nodes"]
    }
    check = """
import bpy
from pathlib import Path
assert bpy.data.texts['scene.json'].as_string() == Path(bpy.data.filepath).with_suffix('.json').read_text(encoding='utf-8')
assert bpy.app.background
assert bpy.context.scene.camera.data.type == 'ORTHO'
box = bpy.data.objects['Box']
assert box.parent.name == 'Root'
assert box.data.materials[0].name == 'Blue'
assert box.modifiers[0].type == 'BEVEL'
assert len(bpy.context.scene.objects) == 10
assert bpy.context.scene.render.filepath == '//scene.png'
"""
    result = subprocess.run(
        [
            BINARY,
            "-b",
            "--factory-startup",
            "--disable-autoexec",
            str(folder / "scene.blend"),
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
    assert result.returncode == 0, result.stdout + result.stderr
