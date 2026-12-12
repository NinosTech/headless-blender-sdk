"""Host-controlled tool dispatcher. Model inputs cannot choose files, scripts or executables."""

import json
import math
import sqlite3
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from pydantic import ValidationError

from . import commands as cmd
from .assets import Asset, AssetLibrary, resolve_assets
from .editing import COLLECTIONS, Record, apply_edits, diff, subtree
from .layout import analyze
from .model import (
    CSG,
    AssetMesh,
    Box,
    Cylinder,
    Extrusion,
    Lathe,
    Mesh,
    Model,
    Node,
    Primitive,
    Scene,
    Sphere,
    Torus,
    Tube,
)
from .preview import Preview, compare_images
from .project import Conflict, Draft, Project, Revision
from .review import write_review
from .runner import Blender, BuildError
from .storyboard import render_board


@dataclass(frozen=True)
class Limits:
    """Host admission limits for tool calls. Direct Python calls are independent."""

    max_nodes: int = 4096
    max_vertices: int = 2_000_000
    max_constraints: int = 512
    max_pixels: int = 16_777_216
    max_sample_pixels: int = 512_000_000
    max_visibility_frames: int = 240
    max_tracking_vertices: int = 80_000_000
    max_motion_samples: int = 120_000
    max_video_sample_pixels: int = 4_000_000_000
    max_input_bytes: int = 8_388_608
    max_scene_bytes: int = 33_554_432

    def validate(self, scene: Scene, library: AssetLibrary | None = None) -> None:
        if len(scene.nodes) > self.max_nodes:
            raise ValueError(f"node limit exceeded ({self.max_nodes})")
        if len(scene.constraints) > self.max_constraints:
            raise ValueError(f"constraint limit exceeded ({self.max_constraints})")
        if (
            scene.timeline
            and scene.timeline.end * len(scene.timeline.tracks)
            > self.max_motion_samples
        ):
            raise ValueError("motion budget exceeded, reduce the frame or track count")
        assets = resolve_assets(scene, library)
        if sum(_vertices(n, assets) for n in scene.nodes) > self.max_vertices:
            raise ValueError(
                f"estimated geometry exceeds vertex budget ({self.max_vertices})"
            )
        if len(scene.model_dump_json().encode()) > self.max_scene_bytes:
            raise ValueError("expanded scene exceeds the host's byte limit")
        pixels = scene.render.width * scene.render.height
        if (
            pixels > self.max_pixels
            or pixels * scene.render.samples > self.max_sample_pixels
        ):
            raise ValueError("render budget exceeded, reduce resolution or samples")


def _vertices(node: Node, assets: dict[str, Asset]) -> int:
    shape = node.geometry
    if shape is None:
        return 0
    if isinstance(shape, AssetMesh):
        part = assets[shape.asset].parts[shape.part]
        count = max(part.vertices, part.triangles)
    elif isinstance(shape, CSG):
        count = 2 * (
            _count(shape.base) + sum(_count(step.geometry) for step in shape.steps)
        )
    else:
        count = _count(shape)
    return count * (27 if node.bevel else 1)


def _count(shape: Primitive) -> int:
    if isinstance(shape, Box):
        count = 8
    elif isinstance(shape, Sphere):
        count = shape.segments * (shape.rings - 1) + 2
    elif isinstance(shape, Cylinder):
        count = 2 * shape.segments
    elif isinstance(shape, Torus):
        count = shape.segments * shape.sides
    elif isinstance(shape, Lathe):
        count = shape.segments * len(shape.profile)
    elif isinstance(shape, Extrusion):
        count = 2 * len(shape.outline)
    elif isinstance(shape, Tube):
        count = len(shape.points) * shape.sides
    else:
        count = max(len(shape.vertices), sum(map(len, shape.faces)) // 3)
    return count


@dataclass(frozen=True)
class Reply:
    data: Record
    images: tuple[Path, ...] = ()

    @property
    def ok(self) -> bool:
        return bool(self.data["ok"])


def _info(version: Revision | Draft) -> Record:
    return {
        "revision": version.number,
        "model_sha256": version.scene.digest,
        **({"base": version.base} if isinstance(version, Draft) else {}),
    }


def _summary(scene: Scene) -> Record:
    return {
        "name": scene.name,
        "brief": scene.brief,
        "counts": {key: len(getattr(scene, key)) for key in COLLECTIONS},
        "roots": [n.name for n in scene.nodes if n.parent is None][:100],
        "tags": dict(
            Counter(tag for node in scene.nodes for tag in node.tags).most_common(100)
        ),
        "camera": scene.camera.model_dump(mode="json"),
        "render": scene.render.model_dump(mode="json"),
        **(
            {
                "timeline": {
                    "end": scene.timeline.end,
                    "fps": scene.timeline.fps,
                    "tracks": len(scene.timeline.tracks),
                }
            }
            if scene.timeline
            else {}
        ),
    }


def _node(node: Node, detail: bool = False) -> Record:
    if detail:
        if (
            isinstance(node.geometry, Mesh)
            and len(node.geometry.vertices) + len(node.geometry.faces) > 256
        ):
            return {
                **node.model_dump(mode="json", exclude={"geometry"}),
                "geometry": {
                    "kind": "mesh",
                    "vertex_count": len(node.geometry.vertices),
                    "face_count": len(node.geometry.faces),
                    "truncated": True,
                },
            }
        return node.model_dump(mode="json")
    extra: Record = {}
    if isinstance(node.geometry, AssetMesh):
        extra["slots"] = [
            node.slot_overrides[i] or slot if node.slot_overrides else slot
            for i, slot in enumerate(node.geometry.slots)
        ]
    return {
        **extra,
        "name": node.name,
        "kind": node.geometry.kind if node.geometry else "group",
        "parent": node.parent,
        "material": node.material,
        "tags": list(node.tags),
    }


def _inspect(scene: Scene, q: cmd.Inspect) -> Record:
    if q.collection == "summary":
        return _summary(scene)
    if q.collection in ("camera", "render"):
        return {q.collection: getattr(scene, q.collection).model_dump(mode="json")}
    if q.collection == "timeline":
        if not scene.timeline:
            return {"timeline": None}
        tracks = [
            t
            for t in scene.timeline.tracks
            if (not q.names or t.object in q.names)
            and q.search.casefold() in f"{t.object} {t.channel}".casefold()
        ]
        end = q.offset + q.limit
        if q.channel:
            selected = next((t for t in tracks if t.channel == q.channel), None)
            if selected is None:
                raise ValueError(f"no {q.channel} track on {q.names[0]!r}")
            return {
                "object": selected.object,
                "channel": selected.channel,
                "easing": selected.easing,
                "offset": q.offset,
                "total": len(selected.keys),
                "next_offset": end if end < len(selected.keys) else None,
                "items": [
                    k.model_dump(mode="json") for k in selected.keys[q.offset : end]
                ],
            }
        return {
            "timeline": {
                "end": scene.timeline.end,
                "fps": scene.timeline.fps,
                "total": len(tracks),
                "offset": q.offset,
                "next_offset": end if end < len(tracks) else None,
                "tracks": [
                    t.model_dump(mode="json")
                    if q.detail and len(t.keys) <= 64
                    else {
                        **({"page_keys": True} if q.detail else {}),
                        "object": t.object,
                        "channel": t.channel,
                        "easing": t.easing,
                        "keys": len(t.keys),
                        "last_frame": t.keys[-1].frame,
                    }
                    for t in tracks[q.offset : q.offset + q.limit]
                ],
            }
        }
    items = list(getattr(scene, q.collection))
    if q.root:
        roots = set(
            subtree({n.name: {"parent": n.parent} for n in scene.nodes}, q.root)
        )
        items = [i for i in items if i.name in roots]
    if q.names:
        missing = set(q.names) - {i.name for i in items}
        if missing:
            raise ValueError(f"unmatched names: {sorted(missing)}")
        items = [i for i in items if i.name in q.names]
    items = [
        i
        for i in items
        if q.search.casefold() in i.name.casefold() and (not q.tag or q.tag in i.tags)
    ]
    end = q.offset + q.limit
    if q.sequence:
        values = getattr(items[0].geometry, q.sequence, None) if items else None
        if not isinstance(values, tuple):
            raise ValueError(f"no {q.sequence} sequence on the selected node")
        return {
            "name": q.names[0],
            "field": q.sequence,
            "total": len(values),
            "offset": q.offset,
            "next_offset": end if end < len(values) else None,
            "items": [
                v.model_dump(mode="json") if isinstance(v, Model) else v
                for v in values[q.offset : end]
            ],
        }
    return {
        "total": len(items),
        "next_offset": end if end < len(items) else None,
        q.collection: [
            _node(i, q.detail) if isinstance(i, Node) else i.model_dump(mode="json")
            for i in items[q.offset : end]
        ],
    }


def _measure(scene: Scene, report: Record, q: cmd.Measure) -> Record:
    result = analyze(scene, report)
    nodes = report["nodes"]
    tree = {n.name: {"parent": n.parent} for n in scene.nodes}

    def measured(name: str) -> Record:
        if name not in nodes:
            raise ValueError(f"unknown node {name!r}")
        info: Record = nodes[name]
        if "bounds" not in info:
            boxes = [
                nodes[k]["bounds"] for k in subtree(tree, name) if "bounds" in nodes[k]
            ]
            if boxes:
                info["bounds"] = [
                    [fn(b[i][j] for b in boxes) for j in range(3)]
                    for i, fn in enumerate((min, max))
                ]
        return info

    result["nodes"] = {name: measured(name) for name in q.names}
    pairs = []
    for i, (a, b) in enumerate(q.pairs):
        first, second = measured(a).get("bounds"), measured(b).get("bounds")
        if first is None or second is None:
            raise ValueError("pair measurement requires geometry or nonempty groups")
        gaps = [
            max(first[0][i] - second[1][i], second[0][i] - first[1][i])
            for i in range(3)
        ]
        pairs.append(
            {
                **report["pairs"][i],
                "axis_gaps": gaps,
                "bounds_distance": math.hypot(*(max(0, g) for g in gaps)),
                "bounds_overlap": all(g < -1e-5 for g in gaps),
            }
        )
    result["pairs"] = pairs
    return result


class Toolbox:
    """A session and one project shared by model tool calls. Close after the last turn."""

    def __init__(
        self,
        project: Project | str | Path,
        *,
        blender: Blender | None = None,
        limits: Limits | None = None,
    ) -> None:
        self.project = project if isinstance(project, Project) else Project(project)
        engine = blender or Blender()
        self.assets = engine.assets or self.project.assets
        self.session = replace(engine, assets=self.assets).session()
        self.limits = limits or Limits()

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _output(self, category: str) -> Path:
        return self.project.directory / "runs" / f"{category}-{uuid.uuid4().hex[:16]}"

    def _preview(self, preview: Preview, mask: bool) -> tuple[Record, tuple[Path, ...]]:
        folder = preview.save(self._output("preview"))
        paths: tuple[Path, ...] = (folder / "preview.png",)
        if mask:
            paths += (folder / "mask.png",)
        report = preview.report
        brief = {
            k: report[k]
            for k in (
                "model_sha256",
                "view",
                "size",
                "grid",
                "focus_coverage",
                "visible_box",
                "luminance",
                "warnings",
                "sync",
            )
        }
        brief.update(
            directory=str(folder),
            visible_count=len(report["visible"]),
            visible=dict(list(report["visible"].items())[:24]),
            no_hits=report["no_hits"][:24],
        )
        return brief, paths

    def call(self, name: str, arguments: Record | None = None) -> Reply:
        """Execute one tool and return JSON plus optional local images. All expected failures are structured."""
        try:
            if name not in cmd.TOOLS:
                raise ValueError(f"unknown tool {name!r}")
            args = {} if arguments is None else arguments
            if (
                len(json.dumps(args, allow_nan=False).encode())
                > self.limits.max_input_bytes
            ):
                raise ValueError("tool input exceeds the host's byte limit")
            q = cmd.TOOLS[name].model_validate(args)
            data, images = self._dispatch(q)
            return Reply({"ok": True, "head": self.project.head, **data}, images)
        except Conflict as e:
            return Reply(
                {
                    "ok": False,
                    "error": "conflict",
                    "message": str(e),
                    "head": e.actual,
                    "expected": e.expected,
                }
            )
        except ValidationError as e:
            issues = e.errors(
                include_context=False, include_input=False, include_url=False
            )
            return Reply(
                {
                    "ok": False,
                    "error": "validation",
                    "issues": issues[:32],
                    "total": len(issues),
                }
            )
        except (
            ValueError,
            TypeError,
            OverflowError,
            OSError,
            BuildError,
            sqlite3.Error,
        ) as e:
            return Reply(
                {"ok": False, "error": type(e).__name__, "message": str(e)[:4096]}
            )

    def _dispatch(self, q: Model) -> tuple[Record, tuple[Path, ...]]:
        project = self.project
        if isinstance(q, cmd.Assets):
            match = q.search.casefold()
            rows = []
            summary: Record = {}
            if q.asset:
                asset = self.assets.get(q.asset)
                summary = asset.summary()
                for index, part in enumerate(asset.parts):
                    if match in part.name.casefold() or any(
                        match in (m or "").casefold() for m in part.materials
                    ):
                        rows.append({"index": index, **part.model_dump(mode="json")})
            else:
                rows = [
                    item.summary()
                    for item in self.assets
                    if match in item.name.casefold()
                ]
            page_end = q.offset + q.limit
            return {
                **summary,
                "total": len(rows),
                "next_offset": page_end if page_end < len(rows) else None,
                "items": rows[q.offset : page_end],
            }, ()
        if isinstance(q, cmd.Guide):
            return {"topic": q.topic, "guide": cmd.guide(q.topic)}, ()
        if isinstance(q, (cmd.Create, cmd.Validate)):
            model = Scene.model_validate(q.scene)
            self.limits.validate(model, self.assets)
            if isinstance(q, cmd.Create):
                return _info(project.commit(model, base=0, message=q.message)), ()
            return {"model_sha256": model.digest, **_summary(model)}, ()
        if isinstance(q, cmd.History):
            return {
                "commits": project.history(limit=q.limit, before=q.before),
                "drafts": project.drafts(q.draft_base, limit=q.limit),
            }, ()
        if isinstance(q, cmd.Compare):
            start, end = project.get(q.start), project.get(q.end)
            first, last = start.scene, end.scene
            if q.frame is not None:
                if first.timeline:
                    first = first.at(q.frame)
                if last.timeline:
                    last = last.at(q.frame)
            comparison: Record = {
                "start": start.number,
                "end": end.number,
                "diff": diff(first, last),
                **({"frame": q.frame} if q.frame is not None else {}),
            }
            if not q.view:
                return comparison, ()
            self.limits.validate(start.scene, self.assets)
            self.limits.validate(end.scene, self.assets)
            directory = self._output("comparison")
            before = self.session.preview(first, q.view)
            after = self.session.preview(last, q.view)
            pixel = compare_images(before, after, directory)
            if "changed_fraction" in pixel:
                pixel["review"] = str(
                    write_review(
                        directory, before, after, start, end, pixel, frame=q.frame
                    )
                )
            comparison["visual"] = pixel
            return comparison, tuple(directory / n for n in pixel["images"])
        if isinstance(q, cmd.Accept):
            self.limits.validate(project.get(q.draft).scene, self.assets)
            return _info(project.accept(q.draft, base=q.base, message=q.message)), ()
        if isinstance(q, cmd.Restore):
            self.limits.validate(project.read(q.revision).scene, self.assets)
            return _info(
                project.restore(q.revision, base=q.base, message=q.message)
            ), ()
        if isinstance(q, (cmd.Edit, cmd.RepairCommand, cmd.Place, cmd.Follow)):
            return self._candidate(q)
        if isinstance(q, cmd.Inspect) and q.revision is None and project.head == 0:
            return {"empty": True, "next": "scene_create"}, ()
        if not isinstance(q, cmd.Read):
            raise TypeError("unsupported tool request")
        ref = project.get(q.revision)
        scene = ref.scene
        info = _info(ref)
        if isinstance(q, cmd.Inspect):
            if q.frame is not None:
                scene = scene.at(q.frame)
                info.update(frame=q.frame, pose_sha256=scene.digest)
            return {**info, **_inspect(scene, q)}, ()
        self.limits.validate(scene, self.assets)
        if isinstance(q, cmd.FrameRead) and (scene.timeline or q.frame != 1):
            info["revision_sha256"] = scene.digest
            scene = scene.at(q.frame)
            info.update(frame=q.frame, model_sha256=scene.digest)
        if isinstance(q, cmd.VisibilityCommand):
            if len(q.options(scene)["frames"]) > self.limits.max_visibility_frames:
                raise ValueError("visibility frame limit exceeded, increase step")
            trace = self.session.visibility(
                scene, q.subject, step=q.step, grid=q.grid, min_visible=q.min_visible
            )
            if not q.detail:
                trace.pop("frames")
            return {**info, **trace}, ()
        if isinstance(q, cmd.StoryboardCommand):
            count = len(q.selected(scene))
            if count * q.size**2 * q.samples > self.limits.max_sample_pixels:
                raise ValueError(
                    "storyboard budget exceeded, reduce size, frames or samples"
                )
            board = render_board(self.session, scene, q)
            folder = board.save(self._output("storyboard"))
            return {**info, **board.report, "directory": str(folder)}, (
                folder / "storyboard.png",
            )
        if isinstance(q, cmd.Measure):
            return {
                **info,
                **_measure(scene, self.session.measure(scene, pairs=q.pairs), q),
            }, ()
        if isinstance(q, cmd.Pick):
            hit = self.session.pick(scene, q.x, q.y, q.view)
            if hit:
                hit["node"] = _node(
                    next(n for n in scene.nodes if n.name == hit["name"])
                )
            return {**info, "hit": hit}, ()
        if isinstance(q, cmd.PreviewCommand):
            views = [
                q.view,
                *(q.view.updated(view=v, fit=True) for v in q.additional_views),
            ]
            if (
                sum(v.size**2 * v.samples for v in views)
                > self.limits.max_sample_pixels
            ):
                raise ValueError(
                    "preview budget exceeded, use fewer views, smaller size or fewer samples"
                )
            previews: list[Record] = []
            images: list[Path] = []
            for view in views:
                data, paths = self._preview(self.session.preview(scene, view), q.mask)
                previews.append(data)
                images.extend(paths)
            return {**info, "views": previews}, tuple(images)
        if isinstance(q, cmd.Export):
            if "mp4" in q.formats and scene.timeline:
                r = scene.render
                if (
                    r.width * r.height * r.samples * scene.timeline.end
                    > self.limits.max_video_sample_pixels
                ):
                    raise ValueError(
                        "video budget exceeded, reduce resolution, samples or duration"
                    )
            if q.require_constraints and scene.constraints:
                checks = self.session.check(scene)["checks"]
                unmet = [c for c in checks if not c["satisfied"]]
                if unmet:
                    return {
                        **info,
                        "ok": False,
                        "error": "unsatisfied_constraints",
                        "unmet": unmet,
                    }, ()
            result = self.session.build(
                scene, self._output("export"), formats=q.formats
            )
            return {
                **info,
                "directory": str(result.directory),
                "artifacts": {k: str(v) for k, v in result.artifacts.items()},
                "sync": result.manifest["sync"],
                **({"archive": str(result.pack())} if q.archive else {}),
                **(
                    {"animation": result.manifest["animation"]}
                    if scene.timeline
                    else {}
                ),
            }, ()
        raise ValueError("unsupported read request")

    def _candidate(
        self, q: cmd.Edit | cmd.RepairCommand | cmd.Place | cmd.Follow
    ) -> tuple[Record, tuple[Path, ...]]:
        head = self.project.head
        if head != q.base:
            raise Conflict(q.base, head)
        source = self.project.get(q.draft or q.base) if q.base else None
        if isinstance(source, Draft) and source.base != q.base:
            raise ValueError("draft is from a different base revision")
        data: Record = {}
        if isinstance(q, cmd.Place):
            asset = self.assets.get(q.asset)
            if (
                len(asset.parts) + 1 + (len(source.scene.nodes) if source else 0)
                > self.limits.max_nodes
            ):
                raise ValueError("asset exceeds the project node limit")
            nodes = asset.nodes(q.placement)
            scene = (
                source.scene.updated(nodes=(*source.scene.nodes, *nodes))
                if source
                else Scene(name=q.placement.name, nodes=nodes)
            )
            data["placed"] = {
                "asset": asset.id,
                "root": q.placement.name,
                "parts": len(nodes) - 1,
            }
        else:
            assert source is not None
            scene = source.scene
        if isinstance(q, (cmd.Edit, cmd.Place)) and q.edits:
            scene = apply_edits(
                scene,
                q.edits,
                max_nodes=self.limits.max_nodes,
                max_constraints=self.limits.max_constraints,
                max_bytes=self.limits.max_scene_bytes,
            )
        self.limits.validate(scene, self.assets)
        if isinstance(q, cmd.Follow):
            options = q.options(scene)
            names = set(
                subtree({n.name: {"parent": n.parent} for n in scene.nodes}, q.subject)
            )
            assets = resolve_assets(scene, self.assets)
            count = sum(_vertices(n, assets) for n in scene.nodes if n.name in names)
            samples = len(options["frames"])
            if not count:
                raise ValueError("camera tracking needs a subject containing geometry")
            if samples * count > self.limits.max_tracking_vertices:
                raise ValueError(
                    "tracking budget exceeded, increase step or use a smaller subject"
                )
            if options["min_visible"] and samples > self.limits.max_visibility_frames:
                raise ValueError("visibility frame limit exceeded, increase step")
            plan = self.session.plan_shot(
                scene,
                q.subject,
                margin=q.margin,
                mode=q.mode,
                step=q.step,
                min_visible=q.min_visible,
                max_orbit=q.max_orbit,
            )
            data["tracking"] = plan.report
            if not plan.ok:
                return {
                    **data,
                    "ok": False,
                    "committed": False,
                    "error": "unresolved",
                    "message": plan.reason,
                }, ()
            scene = plan.scene
            self.limits.validate(scene, self.assets)
        elif isinstance(q, cmd.RepairCommand) or q.repair or q.exposure:
            result = self.session.repair(
                scene, exposure=q.exposure, max_steps=q.max_steps
            )
            data["repair"] = {
                "steps": len(result.trace) - 1,
                "edits": list(result.edits),
                "observations": result.trace[-1].get("observations", {}),
                "checks": result.trace[-1]["checks"],
                "exposure": [t["exposure"] for t in result.trace if "exposure" in t],
            }
            for step in result.trace:
                if "search" in step:
                    data["repair"]["search"] = step["search"]
            if not result.ok:
                return {
                    **data,
                    "ok": False,
                    "error": "unresolved",
                    "message": result.reason,
                    "committed": False,
                }, ()
            scene = result.scene
        images: tuple[Path, ...] = ()
        if q.view:
            data["preview"], images = self._preview(
                self.session.preview(scene, q.view), False
            )
        if not q.base:
            initial = self.project.commit(scene, base=0, message=q.message)
            return {**data, **_info(initial), "committed": True}, images
        assert source is not None
        original = self.project.read(q.base)
        data["diff"] = diff(original.scene, scene)
        version: Draft | Revision
        if scene == original.scene:
            version = original
        elif q.commit:
            version = self.project.commit(scene, base=q.base, message=q.message)
        elif scene == source.scene:
            version = source
        else:
            version = self.project.stage(scene, base=q.base, message=q.message)
        data["committed"] = isinstance(version, Revision) and version.number != q.base
        return {**data, **_info(version)}, images
