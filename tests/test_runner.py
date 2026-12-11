import json
import subprocess
import sys
from pathlib import Path

import pytest

from blender_sdk import Blender, Box, BuildError, Node, Scene

SCENE = Scene(nodes=(Node(name="part", geometry=Box()),))


def test_executable_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("BLENDER_BIN", str(tmp_path / "missing"))
    with pytest.raises(BuildError, match="not found"):
        Blender().build(SCENE, tmp_path / "result")
    assert not list(tmp_path.iterdir())


def test_destination_guard(tmp_path):
    (tmp_path / "sentinel").write_text("keep")
    with pytest.raises(FileExistsError):
        Blender().build(SCENE, tmp_path)
    assert (tmp_path / "sentinel").read_text() == "keep"


@pytest.mark.parametrize("formats", [(), ("exe",), "png", ("../escape",)])
def test_unsupported_formats(tmp_path, formats):
    with pytest.raises(ValueError):
        Blender().build(SCENE, tmp_path / "result", formats=formats)


@pytest.mark.parametrize("mode", ["timeout", "failure", "incomplete"])
def test_staging_cleanup(tmp_path, monkeypatch, mode):
    def fake(command, **opts):
        stage = Path(command[command.index("--") + 1])
        assert Scene.load(stage / "scene.json") == SCENE
        assert "--background" in command and "--disable-autoexec" in command
        (stage / "scene.blend").write_bytes(b"partial")
        if mode == "timeout":
            raise subprocess.TimeoutExpired(command, opts["timeout"])
        if mode == "failure":
            opts["stdout"].write(b"error in worker")
            return subprocess.CompletedProcess(command, 1)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(BuildError) as exc:
        Blender(sys.executable).build(SCENE, tmp_path / "result")
    if mode == "failure":
        assert "error in worker" in str(exc.value)
    assert not list(tmp_path.iterdir())


def cli(*args, stdin=""):
    return subprocess.run(
        [sys.executable, "-m", "blender_sdk", *args],
        input=stdin,
        check=False,
        capture_output=True,
        text=True,
    )


def test_cli():
    result = cli("validate", "-", stdin=SCENE.to_json())
    assert result.returncode == 0
    assert json.loads(result.stdout)["model_sha256"] == SCENE.digest
    assert json.loads(cli("schema").stdout) == Scene.model_json_schema()
    error = cli("validate", "-", stdin='{"nodes":[]}')
    assert error.returncode == 2
    assert not error.stdout
    assert json.loads(error.stderr)["issues"][0]["loc"] == ["nodes"]
    missing = cli(
        "build",
        "-",
        "--out",
        "missing-output",
        "--blender",
        "definitely-missing-blender",
        stdin=SCENE.to_json(),
    )
    assert missing.returncode == 1
    assert json.loads(missing.stderr)["error"] == "BuildError"
