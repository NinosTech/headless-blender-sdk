"""Publish complete builds, either from a fresh or a reusable background process."""

import hashlib
import json
import math
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal

from .assets import AssetLibrary, stage_assets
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
