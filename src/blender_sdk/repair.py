"""Bounded, measured automatic corrections with replayable changes."""

from dataclasses import dataclass
from math import log2
from typing import TYPE_CHECKING

from pydantic import Field

from .editing import Record, apply_edits
from .layout import Layout
from .model import Frame, Model, Name, Scene
from .preview import Preview, View

if TYPE_CHECKING:
    from .session import Session


class ExposureGoal(Model):
    """Opt in to matching the subject's median display luminance, in 8-bit units."""

    subject: Name
    median: int = Field(default=125, ge=10, le=245, strict=True)
    tolerance: int = Field(default=12, ge=1, le=50, strict=True)


@dataclass(frozen=True)
class Repair:
    """Failure always returns the original input scene with no applicable edits."""

    ok: bool
    scene: Scene
    edits: tuple[Record, ...]
    trace: tuple[Record, ...]
    reason: str | None
    preview: Preview | None


def _next_ev(current: float, measured: int, goal: int, bracket: list[float]) -> float:
    """Use a bounded exposure step until bracketed, then bisect across the tone curve."""
    if measured < goal:
        bracket[0] = current
    else:
        bracket[1] = current
    lo, hi = bracket
    if lo > -16 and hi < 16:
        return (lo + hi) / 2
    step = 2.2 * log2(goal / max(measured, 1))
    if measured >= 248:
        step = -4
    return min(hi, max(lo, current + max(-4, min(4, step))))


def repair(
    session: "Session",
    scene: Scene,
    *,
    exposure: ExposureGoal | None = None,
    max_steps: int = 8,
) -> Repair:
    """Solve, remeasure and verify. Neither the caller's scene nor its history is mutated."""
    if type(max_steps) is not int or not 1 <= max_steps <= 20:
        raise ValueError("max_steps must be 1..20")
    current = scene
    if exposure and exposure.subject not in {n.name for n in scene.nodes}:
        raise ValueError(f"unknown exposure subject {exposure.subject!r}")
    frame = next((r for r in scene.constraints if isinstance(r, Frame)), None)
    changes: list[Record] = []
    trace: list[Record] = []
    seen: set[str] = set()
    bracket = [-16.0, 16.0]
    searched = False
    preview: Preview | None = None

    def failed(message: str) -> Repair:
        return Repair(False, scene, (), tuple(trace), message, None)

    for attempt in range(max_steps + 1):
        if current.digest in seen:
            return failed("correction cycle detected")
        seen.add(current.digest)
        report = session.measure(current)
        layout = Layout(current, report)
        step: Record = {
            "step": attempt,
            "model_sha256": current.digest,
            "checks": layout.checks,
        }
        trace.append(step)
        try:
            edits = layout.propose()
        except ValueError as exc:
            return failed(str(exc))
        if frame and frame.min_visible and edits and edits[0].get("field") == "camera":
            # Search once, after placement settles. Repeated iterations must never
            # accumulate rotations beyond the caller's original angular budget.
            if searched:
                return failed("camera candidate failed remeasurement")
            if attempt == max_steps:
                return failed(f"correction did not converge in {max_steps} steps")
            search = session._find_view(current)
            searched = True
            step["search"] = search
            if search["camera"] is None:
                return failed(
                    f"No sampled view of {frame.subject!r} reached {frame.min_visible:.1%} "
                    f"visibility within {frame.max_orbit:g} degrees"
                )
            edits[0]["changes"] = search["camera"]
        if not edits and any(not c["satisfied"] for c in layout.checks):
            return failed("solver made no progress")
        if not edits:
            # A projected box can look valid even when another object hides the entire subject.
            for subject in dict.fromkeys(
                rule.subject for rule in (frame, exposure) if rule
            ):
                preview = session.preview(
                    current, View(focus=(subject,), fit=False, size=320, samples=4)
                )
                data = preview.report
                step.setdefault("observations", {})[subject] = {
                    "coverage": data["focus_coverage"],
                    "luminance": data["luminance"],
                    "warnings": data["warnings"],
                }
                if not data["luminance"]["samples"]:
                    return failed(
                        f"no visible samples of {subject!r}; check occlusion, size and view"
                    )
                if exposure and subject == exposure.subject:
                    median = data["luminance"]["median"]
                    step["exposure"] = {
                        "ev": current.render.exposure,
                        "median": median,
                        "target": exposure.median,
                        "tolerance": exposure.tolerance,
                    }
                    if abs(median - exposure.median) > exposure.tolerance:
                        ev = _next_ev(
                            current.render.exposure, median, exposure.median, bracket
                        )
                        if abs(ev - current.render.exposure) < 1e-5:
                            return failed(
                                "exposure limit reached, inspect lighting and material"
                            )
                        edits = [
                            {
                                "op": "set",
                                "field": "render",
                                "changes": {"exposure": ev},
                            }
                        ]
            if not edits:
                return Repair(
                    True, current, tuple(changes), tuple(trace), None, preview
                )
        if attempt == max_steps:
            return failed(f"correction did not converge in {max_steps} steps")
        if len(changes) + len(edits) > 512:
            return failed("correction exceeds the 512-operation batch limit")
        try:
            current = apply_edits(current, edits)
        except ValueError as exc:
            return failed(f"invalid correction: {exc}")
        changes.extend(edits)
        step["edits"] = edits
    raise AssertionError("unreachable")
