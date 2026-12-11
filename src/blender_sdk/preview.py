"""Render observations and a color-coded first-hit object mask."""

import colorsys
import hashlib
import io
import json
import struct
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Self

from PIL import Image
from pydantic import Field, model_validator

from .model import Model, Name

ViewName = Literal["camera", "front", "back", "left", "right", "top", "bottom", "iso"]


class View(Model):
    """Camera or an orthographic preset. Image coordinates run from (0,0) at top left to (1,1) at bottom right."""

    view: ViewName = "camera"
    focus: tuple[Name, ...] = Field(default=(), max_length=128)
    fit: bool = Field(default=True, strict=True)
    isolate: bool = Field(default=False, strict=True)
    margin: float = Field(default=0.08, ge=0, lt=0.5, strict=True)
    size: int = Field(default=512, ge=64, le=1536, strict=True)
    samples: int = Field(default=6, ge=1, le=64, strict=True)
    grid: int = Field(default=128, ge=16, le=384, strict=True)

    @model_validator(mode="after")
    def check_focus(self) -> Self:
        if self.isolate and not self.focus:
            raise ValueError("isolation requires focus nodes")
        if not self.fit and self.view != "camera":
            raise ValueError("preset views always fit their subject")
        return self


def _color(name: str) -> tuple[int, int, int]:
    value = hashlib.sha256(name.encode()).digest()
    rgb = colorsys.hsv_to_rgb(
        int.from_bytes(value[:2], "big") / 65536,
        0.55 + 0.4 * value[2] / 255,
        0.8 + 0.2 * value[3] / 255,
    )
    return round(255 * rgb[0]), round(255 * rgb[1]), round(255 * rgb[2])


def _palette(names: list[str]) -> list[tuple[int, int, int]]:
    colors = [(13, 17, 24)]
    used = set(colors)
    for name in names:
        color = _color(name)
        suffix = 0
        while color in used:
            suffix += 1
            color = _color(f"{name}\x00{suffix}")
        used.add(color)
        colors.append(color)
    return colors


def _stats(values: list[int]) -> dict[str, Any]:
    if not values:
        return {"samples": 0}
    values.sort()
    n = len(values)
    return {
        "samples": n,
        "mean": round(sum(values) / n, 2),
        "p10": values[int(0.1 * n)],
        "median": values[n // 2],
        "p90": values[int(0.9 * n)],
        "near_black": round(sum(v <= 5 for v in values) / n, 5),
        "near_white": round(sum(v >= 250 for v in values) / n, 5),
    }


@dataclass(frozen=True)
class Preview:
    image: bytes
    mask: bytes
    report: dict[str, Any]

    @classmethod
    def load(cls, directory: Path, report: dict[str, Any], view: View) -> Self:
        png = (directory / "preview.png").read_bytes()
        w, h = report["grid"]
        ids = struct.unpack(f"<{w * h}I", (directory / "mask.bin").read_bytes())
        names = ["", *report.pop("names")]
        selected = set(report["focus"])
        colors = _palette(names[1:])
        counts = Counter(ids)
        visible = {}
        for index, count in counts.most_common():
            if index:
                visible[names[index]] = {
                    "color": "#{:02x}{:02x}{:02x}".format(*colors[index]),
                    "samples": count,
                    "coverage": round(count / (w * h), 6),
                }
        mask = Image.new("RGB", (w, h))
        mask.putdata([colors[i] for i in ids])
        buffer = io.BytesIO()
        mask.resize(tuple(report["size"]), Image.Resampling.NEAREST).save(
            buffer, format="PNG"
        )
        with Image.open(io.BytesIO(png)) as image:
            if list(image.size) != report["size"]:
                raise ValueError("unexpected preview dimensions")
            luma = image.convert("L").resize((w, h), Image.Resampling.BOX).tobytes()
        indices = [pos for pos, idx in enumerate(ids) if idx and names[idx] in selected]
        bounds = None
        if indices:
            cols = [p % w for p in indices]
            bounds = [
                min(cols) / w,
                (indices[0] // w) / h,
                (max(cols) + 1) / w,
                (indices[-1] // w + 1) / h,
            ]
        warnings = []
        if not indices:
            warnings.append("no_focus_hits")
        elif bounds and (0 in bounds[:2] or 1 in bounds[2:]):
            warnings.append("focus_touches_border")
        luminance = _stats([luma[i] for i in indices])
        if indices and luminance["p90"] < 30:
            warnings.append("very_dark")
        if indices and luminance["p10"] > 245:
            warnings.append("very_bright")
        report.update(
            view=view.model_dump(mode="json"),
            visible=visible,
            focus_coverage=round(len(indices) / (w * h), 6),
            visible_box=bounds,
            luminance=luminance,
            warnings=warnings,
            no_hits=sorted(selected - visible.keys()),
        )
        return cls(png, buffer.getvalue(), report)

    def save(self, directory: str | Path) -> Path:
        destination = Path(directory)
        destination.mkdir(parents=True, exist_ok=False)
        (destination / "preview.png").write_bytes(self.image)
        (destination / "mask.png").write_bytes(self.mask)
        (destination / "report.json").write_text(
            json.dumps(self.report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        return destination


def compare_images(before: Preview, after: Preview, directory: Path) -> dict[str, Any]:
    """Report the size and location of visible changes. Small path-tracing differences are expected."""
    from PIL import ImageChops, ImageStat

    directory.mkdir(parents=True, exist_ok=False)
    (directory / "before.png").write_bytes(before.image)
    (directory / "after.png").write_bytes(after.image)
    data: dict[str, Any] = {
        "directory": str(directory),
        "images": ["before.png", "after.png"],
    }
    with (
        Image.open(io.BytesIO(before.image)) as a,
        Image.open(io.BytesIO(after.image)) as b,
    ):
        if a.size != b.size:
            data["warning"] = "different aspect ratios, skipped pixel comparison"
        else:
            delta = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA"))
            r, g, blue, alpha = delta.split()
            peak = ImageChops.lighter(
                ImageChops.lighter(r, g), ImageChops.lighter(blue, alpha)
            )
            mask = peak.point(lambda level: 255 if level > 16 else 0)
            bounds = mask.getbbox()
            data.update(
                size=list(a.size),
                threshold=16,
                mean_absolute_rgba=ImageStat.Stat(delta).mean,
                changed_fraction=round(mask.histogram()[255] / (a.width * a.height), 6),
                changed_box=[
                    bounds[0] / a.width,
                    bounds[1] / a.height,
                    bounds[2] / a.width,
                    bounds[3] / a.height,
                ]
                if bounds
                else None,
            )
            peak.point(lambda level: level * 3).save(directory / "difference.png")
            data["images"].append("difference.png")
    (directory / "report.json").write_text(
        json.dumps(data, indent=2) + "\n", encoding="utf-8"
    )
    return data
