"""Self-contained, read-only review artifact for a pair of equal-sized previews."""

import base64
import json
from pathlib import Path

from .editing import Record
from .preview import Preview
from .project import Draft, Revision


def _url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _layer(version: Revision | Draft, preview: Preview) -> Record:
    scene = version.scene
    materials = {m.name: m.color for m in scene.materials}
    visible = preview.report["visible"]
    return {
        "revision": version.number,
        "name": scene.name,
        "image": _url(preview.image),
        "mask": _url(preview.mask),
        "nodes": [
            {
                "name": n.name,
                "kind": n.geometry.kind,
                "parent": n.parent,
                "material": n.material,
                "paint": materials.get(n.material) if n.material else None,
                "location": n.location,
                "rotation": n.rotation,
                "scale": n.scale,
                **visible[n.name],
            }
            for n in scene.nodes
            if n.name in visible and n.geometry
        ],
    }


def write_review(
    directory: Path,
    before: Preview,
    after: Preview,
    start: Revision | Draft,
    end: Revision | Draft,
    metrics: Record,
) -> Path:
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    data = {
        "layers": [_layer(start, before), _layer(end, after)],
        "difference": _url((directory / "difference.png").read_bytes()),
        "changed": metrics["changed_fraction"],
        "size": metrics["size"],
        "view": after.report["view"],
    }
    # User-controlled names are sent as inert JSON, never as HTML or executable source.
    payload = json.dumps(
        data, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    path = directory / "review.html"
    path.write_text(template.replace("/*PAYLOAD*/", payload), encoding="utf-8")
    return path
