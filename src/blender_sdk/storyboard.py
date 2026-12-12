"""One compact contact sheet and a small set of measurements for a shot."""

import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from PIL import Image, ImageDraw, ImageFont
from pydantic import Field

from .model import Frame, Model, Name, Scene
from .preview import View

if TYPE_CHECKING:
    from .session import Session


class BoardOptions(Model):
    frames: tuple[Annotated[int, Field(strict=True, ge=1, le=10000)], ...] = Field(
        default=(),
        max_length=12,
        description="Increasing frame numbers, or omit for six evenly spaced samples.",
    )
    focus: tuple[Name, ...] = Field(
        default=(),
        max_length=128,
        description="Measure these subtrees without moving the camera. Defaults to the framing subject, then all meshes.",
    )
    size: int = Field(default=320, strict=True, ge=128, le=768)
    samples: int = Field(default=3, strict=True, ge=1, le=16)
    columns: int = Field(default=3, strict=True, ge=1, le=4)
    checks: bool = Field(
        default=False,
        strict=True,
        description="Also evaluate the scene constraints at each sampled frame.",
    )

    def selected(self, scene: Scene) -> tuple[int, ...]:
        if scene.timeline is None:
            raise ValueError("a storyboard needs a timeline")
        end = scene.timeline.end
        if self.frames:
            if self.frames[-1] > end or sorted(set(self.frames)) != list(self.frames):
                raise ValueError(f"frames must increase strictly within 1..{end}")
            return self.frames
        n = min(end, 6)
        return tuple(1 + round(i * (end - 1) / (n - 1)) for i in range(n))


@dataclass(frozen=True)
class Storyboard:
    image: bytes
    report: dict[str, Any]

    def save(self, directory: str | Path) -> Path:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "storyboard.png").write_bytes(self.image)
        (folder / "report.json").write_text(
            json.dumps(self.report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        return folder


def _sheet(panels: list[bytes], rows: list[dict[str, Any]], columns: int) -> bytes:
    with Image.open(io.BytesIO(panels[0])) as source:
        width, height = source.size
    pad, footer = 10, 32
    cols = min(len(panels), columns)
    lines = (len(panels) + cols - 1) // cols
    cell_w, cell_h = max(width, 128) + pad, height + footer + pad
    sheet = Image.new("RGB", (cols * cell_w + pad, lines * cell_h + pad), "#101318")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=14)
    for i, (png, row) in enumerate(zip(panels, rows, strict=True)):
        x, y = pad + (i % cols) * cell_w, pad + (i // cols) * cell_h
        with Image.open(io.BytesIO(png)) as panel:
            sheet.paste(panel.convert("RGB"), (x + (cell_w - pad - width) // 2, y))
        y += height
        right = x + cell_w - pad
        draw.rectangle((x, y, right - 1, y + footer - 1), fill="#202630")
        failed = row["warnings"] or row.get("unmet")
        draw.rectangle(
            (x, y, x + 3, y + footer - 1), fill="#ff9854" if failed else "#55cbbc"
        )
        draw.text(
            (x + 10, y + 16),
            f"F{row['frame']:03d}",
            font=font,
            anchor="lm",
            fill="#f1f4f8",
        )
        draw.text(
            (right - 8, y + 16),
            f"{row['seconds']:.2f}s",
            font=font,
            anchor="rm",
            fill="#c4cedb",
        )
    data = io.BytesIO()
    sheet.save(data, format="PNG")
    return data.getvalue()


def render_board(session: "Session", scene: Scene, options: BoardOptions) -> Storyboard:
    frames = options.selected(scene)
    assert scene.timeline is not None
    focus = options.focus or tuple(
        rule.subject for rule in scene.constraints if isinstance(rule, Frame)
    )
    view = View(fit=False, focus=focus, size=options.size, samples=options.samples)
    panels = []
    rows: list[dict[str, Any]] = []
    for frame in frames:
        pose = scene.at(frame)
        preview = session.preview(pose, view)
        panels.append(preview.image)
        row = {
            key: preview.report[key]
            for key in ("focus_coverage", "visible_box", "luminance", "warnings")
        }
        row.update(frame=frame, seconds=round((frame - 1) / scene.timeline.fps, 5))
        if options.checks:
            checks = session.check(pose)["checks"] if pose.constraints else []
            row["unmet"] = [c["name"] for c in checks if not c["satisfied"]]
            for check in checks:
                if check["kind"] == "frame":
                    row["fill"] = check.get("fill")
                    if "visibility" in check:
                        row["visibility"] = check["visibility"].get("fraction")
        rows.append(row)
    return Storyboard(
        _sheet(panels, rows, options.columns),
        {
            "model_sha256": scene.digest,
            "fps": scene.timeline.fps,
            "end": scene.timeline.end,
            "focus": list(focus),
            "frames": rows,
        },
    )
