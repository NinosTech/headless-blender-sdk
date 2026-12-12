"""Turn camera fits into ordinary, editable timeline tracks."""

from typing import Any, Literal

from pydantic import Field

from .model import Frame, Keyframe, Model, Name, Scene, Track

TrackingMode = Literal["steady", "tight"]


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

    def options(self, scene: Scene) -> dict[str, Any]:
        if not scene.timeline:
            raise ValueError("camera tracking needs a timeline")
        if self.subject not in {node.name for node in scene.nodes}:
            raise ValueError(f"unknown subject {self.subject!r}")
        frames = [*range(1, scene.timeline.end, self.step), scene.timeline.end]
        if len(frames) > 4097:
            raise ValueError("more than 4097 tracking samples, increase step")
        margin = self.margin
        if margin is None:
            margin = next(
                (
                    r.margin
                    for r in scene.constraints
                    if isinstance(r, Frame) and r.subject == self.subject
                ),
                0.08,
            )
        return {
            "subject": self.subject,
            "mode": self.mode,
            "margin": margin,
            "frames": frames,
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
