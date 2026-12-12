"""Publish complete builds, either from a fresh or a reusable background process."""

import hashlib
import json
import math
import os
import shutil
import subprocess
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal

from .assets import AssetLibrary, resolve_assets, stage_assets
from .model import Scene

if TYPE_CHECKING:
    from .session import Session

Format = Literal["blend", "glb", "png", "mp4"]
FORMATS: tuple[Format, ...] = ("blend", "glb", "png", "mp4")


class BuildError(RuntimeError):
    """A worker failed, timed out or did not produce its promised files."""


@dataclass(frozen=True)
class BuildResult:
    directory: Path
    manifest: dict[str, Any]

    @property
    def artifacts(self) -> dict[str, Path]:
        return {
            key: self.directory / meta["file"]
            for key, meta in self.manifest["artifacts"].items()
        }

    def pack(self, destination: str | Path | None = None) -> Path:
        """Archive this build and its referenced assets, excluding all other files."""
        path = (
            Path(destination)
            if destination is not None
            else self.directory / "scene.zip"
        )
        scene = Scene.load(self.directory / "scene.json")
        if scene.digest != self.manifest["model_sha256"]:
            raise ValueError("scene.json has changed since this build")
        files: dict[str, str] = {}
        for fmt, meta in self.manifest["artifacts"].items():
            if fmt not in FORMATS or meta["file"] != f"scene.{fmt}":
                raise ValueError("unexpected artifact in manifest")
            files[meta["file"]] = meta["sha256"]
        assets = resolve_assets(scene, AssetLibrary(self.directory / "assets"))
        for key, asset in assets.items():
            files[f"assets/{key}/meshes.blend"] = asset.mesh_sha256
        path.parent.mkdir(parents=True, exist_ok=True)
        dest = path.open("xb")
        try:
            with dest, zipfile.ZipFile(dest, mode="w") as archive:
                # Supply normalized records directly, without source timestamps
                # or filesystem permissions from the host.
                archive.writestr(_entry("scene.json"), scene.to_json())
                archive.writestr(
                    _entry("manifest.json"),
                    json.dumps(self.manifest, sort_keys=True, indent=2, allow_nan=False)
                    + "\n",
                )
                for key, asset in sorted(assets.items()):
                    archive.writestr(
                        _entry(f"assets/{key}/asset.json"),
                        asset.model_dump_json(indent=2) + "\n",
                    )
                for name, digest in sorted(files.items()):
                    source = self.directory / name
                    info = _entry(name)
                    info.file_size = source.stat().st_size
                    actual = hashlib.sha256()
                    with source.open("rb") as stream, archive.open(info, "w") as out:
                        while block := stream.read(1024 * 1024):
                            actual.update(block)
                            out.write(block)
                    if actual.hexdigest() != digest:
                        raise ValueError(f"{name} has changed since this build")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path


def _entry(name: str) -> zipfile.ZipInfo:
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    if name.endswith((".json", ".glb")):
        entry.compress_type = zipfile.ZIP_DEFLATED
    return entry


@dataclass(frozen=True)
class Blender:
    executable: str | Path | None = None
    timeout: float = 300
    threads: int = 0
    assets: AssetLibrary | None = None

    def session(self) -> "Session":
        """Start lazily. Use with a context manager to close the subprocess."""
        from .session import Session

        return Session(self)

    def command(self) -> list[str]:
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        if type(self.threads) is not int or not 0 <= self.threads <= 1024:
            raise ValueError("threads must be an integer from 0 to 1024")
        binary = self.executable or os.getenv("BLENDER_BIN") or "blender"
        executable = shutil.which(str(binary))
        if executable is None:
            raise BuildError(
                f"Blender executable {str(binary)!r} not found. Set BLENDER_BIN or pass executable."
            )
        return [
            str(Path(executable).absolute()),
            "--background",
            "--factory-startup",
            "--threads",
            str(self.threads),
            "--disable-autoexec",
            "--python-exit-code",
            "1",
            "--python",
            str(Path(__file__).with_name("_worker.py").absolute()),
            "--",
        ]

    def build(
        self,
        scene: Scene,
        output: str | Path,
        *,
        formats: Sequence[Format] = ("blend",),
    ) -> BuildResult:
        """Use a fresh, isolated Blender process."""
        return publish(scene, output, formats, self._execute, self.assets)

    def _execute(self, stage: Path, formats: tuple[Format, ...]) -> None:
        self._run([str(stage), *formats], stage.parent)

    def _run(self, arguments: list[str], workdir: Path) -> None:
        command = [*self.command(), *arguments]
        log = workdir / "blender.log"
        try:
            with log.open("wb") as stream:
                process = subprocess.run(
                    command,
                    check=False,
                    cwd=workdir,
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    timeout=self.timeout,
                )
        except subprocess.TimeoutExpired as exc:
            raise BuildError(
                f"Blender exceeded {self.timeout:g}s\n{_tail(log)}"
            ) from exc
        except OSError as exc:
            raise BuildError(f"Cannot launch Blender: {exc}") from exc
        if process.returncode:
            raise BuildError(
                f"Blender exited with code {process.returncode}\n{_tail(log)}"
            )


def publish(
    scene: Scene,
    output: str | Path,
    formats: Sequence[Format],
    execute: Callable[[Path, tuple[Format, ...]], None],
    assets: AssetLibrary | None = None,
) -> BuildResult:
    scene = Scene.model_validate(scene)
    if not formats or isinstance(formats, str) or not set(formats) <= set(FORMATS):
        raise ValueError(f"formats must be a nonempty sequence drawn from {FORMATS}")
    if "mp4" in formats:
        if not scene.timeline:
            raise ValueError("mp4 export requires an animated timeline")
        if scene.render.width % 2 or scene.render.height % 2:
            raise ValueError("mp4 export requires even width and height")
    destination = Path(output).expanduser().absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Output already exists: {destination}")
    requested = tuple(dict.fromkeys(formats))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".blender-") as tmp:
        stage = Path(tmp) / "artifacts"
        stage.mkdir()
        scene.save(stage / "scene.json")
        stage_assets(scene, assets, stage, bundle=True)
        execute(stage, requested)
        try:
            manifest = _manifest(stage, scene, requested)
            (stage / "manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n",
                encoding="utf-8",
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise BuildError(f"Incomplete Blender output: {exc}") from exc
        stage.rename(destination)
    return BuildResult(destination, manifest)


def _tail(path: Path) -> str:
    with path.open("rb") as log:
        log.seek(max(0, path.stat().st_size - 4096))
        return log.read().decode(errors="replace").strip()


def _manifest(folder: Path, scene: Scene, formats: Sequence[Format]) -> dict[str, Any]:
    report = json.loads((folder / "manifest.json").read_bytes())
    if set(report["nodes"]) != {n.name for n in scene.nodes}:
        raise ValueError("worker node names do not match the model")
    artifacts = {}
    for fmt in formats:
        path = folder / f"scene.{fmt}"
        if not path.stat().st_size:
            raise ValueError(f"empty artifact {path.name}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        artifacts[fmt] = {
            "file": path.name,
            "bytes": path.stat().st_size,
            "sha256": digest,
        }
    return {**report, "model_sha256": scene.digest, "artifacts": artifacts}
