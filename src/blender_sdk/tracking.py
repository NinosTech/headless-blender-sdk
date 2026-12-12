"""Turn camera fits into ordinary, editable timeline tracks."""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from .model import Frame, Keyframe, Model, Name, Scene, Track, Unit

TrackingMode = Literal["steady", "tight"]


@dataclass(frozen=True)
class ShotPlan:
    """A camera-only proposal. An unsuccessful search keeps the input scene."""

    ok: bool
    scene: Scene
    report: dict[str, Any]
    reason: str | None = None


class VisibilitySweep(Model):
    subject: Name = Field(
        description="Node or assembly whose silhouette to sample over time."
    )
    step: int = Field(
        default=1,
        ge=1,
        le=10000,
        strict=True,
        description="Stride between samples. Always includes the last frame.",
    )
    grid: int = Field(
        default=128,
        ge=16,
        le=128,
        strict=True,
        description="Rays per side of the grid.",
    )
    min_visible: Unit | None = Field(
        default=None,
        description="Flag frames below this visibility fraction. Defaults to the subject's positive frame goal or 0.95.",
    )

    def options(self, scene: Scene) -> dict[str, Any]:
        end = scene.timeline.end if scene.timeline else 1
        frames = [*range(1, end, self.step), end]
        rule = _rule(scene, self.subject)
        minimum = self.min_visible
        if minimum is None:
            minimum = rule.min_visible if rule and rule.min_visible else 0.95
        return {
            "subject": self.subject,
            "grid": self.grid,
            "min_visible": minimum,
            "frames": frames,
        }

    def summarize(
        self, options: dict[str, Any], rows: list[dict[str, Any]]
    ) -> dict[str, Any]:
        spans: list[dict[str, Any]] = []
        current = None
        for row in rows:
            if row["sufficient"] and row["fraction"] >= options["min_visible"]:
                current = None
                continue
            if current is None:
                current = {"start": row["frame"], "worst": row}
                spans.append(current)
            current["end"] = row["frame"]
            if row["fraction"] < current["worst"]["fraction"]:
                current["worst"] = row
        return {
            "subject": self.subject,
            "grid": self.grid,
            "step": self.step,
            "min_visible": options["min_visible"],
            "samples": len(rows),
            "satisfied": not spans,
            "worst": min(rows, key=lambda row: row["fraction"]),
            "intervals": spans,
            "frames": rows,
        }


def _rule(scene: Scene, subject: str) -> Frame | None:
    if subject not in {node.name for node in scene.nodes}:
        raise ValueError(f"unknown subject {subject!r}")
    return next(
        (r for r in scene.constraints if isinstance(r, Frame) and r.subject == subject),
        None,
    )


class Tracking(Model):
    subject: Name = Field(
        description="Node or group to keep in frame, including its descendants."
    )
    margin: float | None = Field(
        default=None,
        ge=0,
        lt=0.5,
        strict=True,
        description="Minimum border per side. Defaults to the subject's frame rule or 0.08.",
    )
    mode: TrackingMode = Field(
        default="steady",
        description="Steady follows the root's translation at a fixed distance. Tight refits to the visible extent of all subject geometry at each sample.",
    )
    step: int = Field(
        default=1,
        ge=1,
        le=10000,
        strict=True,
        description="Frames between samples. Larger steps interpolate between fits. The first and last frame are always included.",
    )

    min_visible: Unit | None = Field(
        default=None,
        description="Minimum visible silhouette fraction at each sampled frame. Defaults to the subject's frame rule. Set zero to skip visibility.",
    )
    max_orbit: float | None = Field(
        default=None,
        strict=True,
        ge=0,
        le=180,
        description="Up to this many degrees of camera correction across the shot. A single offset is shared by all frames. Defaults to the subject's frame rule.",
    )

    def options(self, scene: Scene) -> dict[str, Any]:
        if not scene.timeline:
            raise ValueError("camera tracking needs a timeline")
        rule = _rule(scene, self.subject)
        frames = [*range(1, scene.timeline.end, self.step), scene.timeline.end]
        if len(frames) > 4097:
            raise ValueError("more than 4097 tracking samples, increase step")
        margin = (
            self.margin if self.margin is not None else (rule.margin if rule else 0.08)
        )
        minimum = (
            self.min_visible
            if self.min_visible is not None
            else (rule.min_visible if rule else 0)
        )
        limit = (
            self.max_orbit
            if self.max_orbit is not None
            else (rule.max_orbit if rule and minimum else 0)
        )
        if limit and not minimum:
            raise ValueError("max_orbit requires a positive min_visible")
        return {
            "subject": self.subject,
            "mode": self.mode,
            "margin": margin,
            "frames": frames,
            "min_visible": minimum,
            "max_orbit": limit,
        }


def apply_tracking(scene: Scene, frames: list[int], report: dict[str, Any]) -> Scene:
    assert scene.timeline is not None
    poses = report["poses"]
    camera = scene.camera.updated(
        **poses[0], clip_start=report["clip_start"], clip_end=report["clip_end"]
    )
    tracks = [
        t
        for t in scene.timeline.tracks
        if t.object != camera.name or t.channel == "lens_mm"
    ]
    channels: tuple[Literal["location", "target", "ortho_scale"], ...] = (
        ("location", "target", "ortho_scale")
        if camera.ortho_scale
        else ("location", "target")
    )
    for channel in channels:
        if all(p[channel] == poses[0][channel] for p in poses[1:]) and (
            tracks or channel != "location"
        ):
            continue
        keys = tuple(
            Keyframe(frame=f, value=p[channel])
            for f, p in zip(frames[1:], poses[1:], strict=True)
        )
        tracks.append(Track(object=camera.name, channel=channel, keys=keys))
    return scene.updated(
        camera=camera, timeline=scene.timeline.updated(tracks=tuple(tracks))
    )
