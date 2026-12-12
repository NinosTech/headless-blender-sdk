"""Dependency-free motion sampling shared by the host and Blender's Python."""

from bisect import bisect_right
from math import cos, radians, sin
from typing import Any


def _interpolate(a: Any, b: Any, u: float) -> Any:
    if isinstance(a, (tuple, list)):
        return tuple(x + (y - x) * u for x, y in zip(a, b, strict=True))
    return a + (b - a) * u


class Motion:
    """An implicit first key samples each property from the authored scene."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.camera = spec["camera"]
        self.objects = {
            v["name"]: v for v in (*spec["nodes"], *spec["lights"], self.camera)
        }
        self.tracks: list[tuple[str, str, list[int], list[Any], str]] = []
        for track in spec["timeline"]["tracks"]:
            name, channel = track["object"], track["channel"]
            start = 0 if channel == "orbit" else self.objects[name][channel]
            times = [1, *[k["frame"] for k in track["keys"]]]
            values = [start, *[k["value"] for k in track["keys"]]]
            self.tracks.append((name, channel, times, values, track["easing"]))

    def sample(self, frame: int) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for name, channel, times, values, easing in self.tracks:
            i = bisect_right(times, frame) - 1
            current = values[i]
            if i + 1 < len(times) and easing != "hold":
                u = (frame - times[i]) / (times[i + 1] - times[i])
                if easing == "smooth":
                    u = u * u * (3 - 2 * u)
                current = _interpolate(current, values[i + 1], u)
            result.setdefault(name, {})[channel] = current
        changes = result.get(self.camera["name"], {})
        if "orbit" in changes:
            angle = radians(changes.pop("orbit"))
            tx, ty, tz = changes.get("target", self.camera["target"])
            dx, dy, dz = (
                a - b
                for a, b in zip(
                    self.camera["location"], self.camera["target"], strict=True
                )
            )
            changes["location"] = (
                tx + dx * cos(angle) - dy * sin(angle),
                ty + dx * sin(angle) + dy * cos(angle),
                tz + dz,
            )
        return result
