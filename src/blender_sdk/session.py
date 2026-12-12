"""An optional persistent worker for interactive, incremental authoring."""

import json
import math
import queue
import secrets
import subprocess
import threading
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Self, TextIO

from .assets import stage_assets
from .layout import analyze
from .model import Scene
from .preview import Preview, View
from .repair import ExposureGoal, Repair, repair
from .runner import Blender, BuildError, BuildResult, Format, publish
from .storyboard import BoardOptions, Storyboard, render_board
from .tracking import ShotPlan, Tracking, TrackingMode, VisibilitySweep, apply_tracking


def _read(
    stream: TextIO, token: str, results: queue.Queue[str], log: deque[str]
) -> None:
    """Drain Blender's noisy stdout continuously, accepting only our random delimiter."""
    try:
        for line in stream:
            if line.startswith(token + " "):
                results.put(line[len(token) + 1 :].strip())
            else:
                log.append(line[-1024:])
    finally:
        results.put("eof")


DEFAULT_VIEW = View()
DEFAULT_BLENDER = Blender()


class Session:
    """Serialize requests to one worker. A failed process is discarded and rebuilt on demand."""

    def __init__(self, blender: Blender = DEFAULT_BLENDER) -> None:
        self.blender = blender
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _start(self) -> subprocess.Popen[str]:
        command = self.blender.command()
        token = secrets.token_hex(24)
        self._tmp = TemporaryDirectory(prefix="blender-session-")
        try:
            proc = subprocess.Popen(
                [*command, "--session", token],
                cwd=self._tmp.name,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            self._tmp.cleanup()
            raise BuildError(f"Cannot launch Blender: {exc}") from exc
        assert proc.stdout
        self._results: queue.Queue[str] = queue.Queue()
        self._log: deque[str] = deque(maxlen=60)
        self._reader = threading.Thread(
            target=_read,
            args=(proc.stdout, token, self._results, self._log),
            daemon=True,
        )
        self._reader.start()
        self._process = proc
        return proc

    def _stop(self, *, force: bool = False) -> None:
        proc, self._process = self._process, None
        if proc is None:
            return
        assert proc.stdin and proc.stdout
        if force:
            proc.kill()
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        self._reader.join(timeout=5)
        proc.stdout.close()
        self._tmp.cleanup()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop()

    def _execute(
        self,
        folder: Path,
        formats: tuple[Format, ...] = (),
        *,
        action: str = "build",
        options: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            if self._closed:
                raise BuildError("session is closed")
            if self._process and self._process.poll() is not None:
                self._stop()
            proc = self._process or self._start()
            assert proc.stdin
            self._log.clear()
            if options is not None:
                (folder / "options.json").write_text(
                    json.dumps(options, allow_nan=False), encoding="utf-8"
                )
            message = {
                "folder": str(folder),
                "formats": formats,
                "action": action,
                "options": options is not None,
            }
            try:
                proc.stdin.write(json.dumps(message, allow_nan=False) + "\n")
                proc.stdin.flush()
                status = self._results.get(timeout=self.blender.timeout)
            except queue.Empty as exc:
                self._stop(force=True)
                raise BuildError(f"Blender exceeded {self.blender.timeout:g}s") from exc
            except OSError as exc:
                self._stop(force=True)
                raise BuildError(f"Blender communication failed: {exc}") from exc
            if status != "ok":
                self._stop(force=True)
                raise BuildError(
                    "Blender worker failed\n" + "".join(self._log)[-4096:].strip()
                )

    def build(
        self,
        scene: Scene,
        output: str | Path,
        *,
        formats: Sequence[Format] = ("blend",),
    ) -> BuildResult:
        return publish(scene, output, formats, self._execute, self.blender.assets)

    def _observe(
        self,
        folder: Path,
        scene: Scene,
        options: dict[str, Any] | None = None,
        *,
        action: str = "vision",
    ) -> dict[str, Any]:
        scene = Scene.model_validate(scene)
        scene.save(folder / "scene.json")
        stage_assets(scene, self.blender.assets, folder, bundle=False)
        self._execute(folder, action=action, options=options)
        try:
            data: dict[str, Any] = json.loads((folder / "manifest.json").read_bytes())
            data["model_sha256"] = scene.digest
            return data
        except (OSError, ValueError, TypeError) as exc:
            raise BuildError(f"Invalid response from Blender: {exc}") from exc

    def measure(
        self, scene: Scene, *, pairs: Sequence[tuple[str, str]] = ()
    ) -> dict[str, Any]:
        names = {n.name for n in scene.nodes}
        if len(pairs) > 32 or any(
            isinstance(pair, str) or len(pair) != 2 or not set(pair) <= names
            for pair in pairs
        ):
            raise ValueError("supply at most 32 pairs of existing node names")
        with TemporaryDirectory() as tmp:
            return self._observe(
                Path(tmp), scene, {"pairs": pairs} if pairs else None, action="measure"
            )

    def preview(self, scene: Scene, view: View = DEFAULT_VIEW) -> Preview:
        options = View.model_validate(view).model_dump(mode="json")
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            return Preview.load(folder, self._observe(folder, scene, options), view)

    def visibility(
        self,
        scene: Scene,
        subject: str,
        *,
        step: int = 1,
        grid: int = 128,
        min_visible: float | None = None,
    ) -> dict[str, Any]:
        """Locate occluded intervals of an authored shot using first-hit rays."""
        sweep = VisibilitySweep(
            subject=subject, step=step, grid=grid, min_visible=min_visible
        )
        options = sweep.options(scene)
        with TemporaryDirectory() as tmp:
            rows = self._observe(Path(tmp), scene, options, action="visibility")[
                "frames"
            ]
        return sweep.summarize(options, rows)

    def plan_shot(
        self,
        scene: Scene,
        subject: str,
        *,
        margin: float | None = None,
        mode: TrackingMode = "steady",
        step: int = 1,
        min_visible: float | None = None,
        max_orbit: float | None = None,
    ) -> ShotPlan:
        """Try a continuous camera correction while keeping the scene unchanged on failure."""
        options = Tracking(
            subject=subject,
            margin=margin,
            mode=mode,
            step=step,
            min_visible=min_visible,
            max_orbit=max_orbit,
        ).options(scene)
        with TemporaryDirectory() as tmp:
            report = self._observe(Path(tmp), scene, options, action="follow")[
                "tracking"
            ]
        details = {
            **{k: v for k, v in options.items() if k != "frames"},
            "samples": len(options["frames"]),
            "step": step,
        }
        if "search" in report:
            details["search"] = report["search"]
        if "poses" not in report:
            return ShotPlan(
                False,
                scene,
                details,
                "no shared camera offset met the visibility goal within the search budget",
            )
        result = apply_tracking(scene, options["frames"], report)
        return ShotPlan(True, result, details)

    def follow(
        self,
        scene: Scene,
        subject: str,
        *,
        margin: float | None = None,
        mode: TrackingMode = "steady",
        step: int = 1,
        min_visible: float | None = None,
        max_orbit: float | None = None,
    ) -> Scene:
        """Return a shot with baked camera motion. Use plan_shot for diagnostics."""
        plan = self.plan_shot(
            scene,
            subject,
            margin=margin,
            mode=mode,
            step=step,
            min_visible=min_visible,
            max_orbit=max_orbit,
        )
        if not plan.ok:
            raise ValueError(plan.reason)
        return plan.scene

    def storyboard(
        self,
        scene: Scene,
        frames: Sequence[int] = (),
        *,
        focus: Sequence[str] = (),
        size: int = 320,
        samples: int = 3,
        columns: int = 3,
        checks: bool = False,
    ) -> Storyboard:
        """Sample a shot without refitting the camera or changing its timeline."""
        options = BoardOptions(
            frames=tuple(frames),
            focus=tuple(focus),
            size=size,
            samples=samples,
            columns=columns,
            checks=checks,
        )
        return render_board(self, scene, options)

    def pick(
        self, scene: Scene, x: float, y: float, view: View = DEFAULT_VIEW
    ) -> dict[str, Any] | None:
        """Ray cast a normalized point in exactly the same view as preview."""
        if not all(math.isfinite(v) and 0 <= v <= 1 for v in (x, y)):
            raise ValueError("x and y must be in [0,1]")
        options = View.model_validate(view).model_dump(mode="json")
        with TemporaryDirectory() as tmp:
            report = self._observe(Path(tmp), scene, {**options, "point": [x, y]})
            hit: dict[str, Any] | None = report["hit"]
            return hit

    def _find_view(self, scene: Scene) -> dict[str, Any]:
        with TemporaryDirectory() as tmp:
            report = self._observe(Path(tmp), scene, action="find_view")
            result: dict[str, Any] = report["search"]
            return result

    def check(self, scene: Scene) -> dict[str, Any]:
        return analyze(scene, self.measure(scene))

    def repair(
        self, scene: Scene, *, exposure: ExposureGoal | None = None, max_steps: int = 8
    ) -> Repair:
        return repair(self, scene, exposure=exposure, max_steps=max_steps)
