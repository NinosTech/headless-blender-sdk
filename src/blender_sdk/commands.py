"""One public command contract for Python, JSON lines, the CLI and MCP."""

from typing import Annotated, Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from .assets import Placement
from .editing import EDITS, Batch, Record, SequenceName
from .model import (
    AssetId,
    Channel,
    Constraint,
    Geometry,
    Model,
    Name,
    Scene,
    Timeline,
    Unit,
)
from .preview import View, ViewName
from .repair import ExposureGoal
from .runner import Format
from .storyboard import BoardOptions
from .tracking import Tracking, VisibilitySweep

Number = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
DraftId = Annotated[str, Field(pattern=r"^d_[0-9a-f]{24}$")]
Reference = Number | DraftId
Message = Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]
Flag = Annotated[bool, Field(strict=True)]


class Guide(Model):
    """Get a short workflow with examples, or the exact JSON Schema for one topic. No project or Blender state changes."""

    topic: Literal[
        "workflow", "scene", "geometry", "constraints", "edits", "view", "timeline"
    ] = "workflow"


class Create(Model):
    """Initialize an empty project. Pass a scene object containing nodes. Use scene_guide for the schema."""

    scene: Record
    message: Message = "Initial scene"


class Validate(Model):
    """Validate a standalone scene, including references and rule syntax, without saving it or running Blender."""

    scene: Record


class Read(Model):
    revision: Reference | None = Field(
        default=None,
        description="Commit number or draft ID. Omit for the current commit.",
    )


class Inspect(Read):
    """Start here. Read the brief, current revision and counts, or page through a collection. Set detail to see editable fields."""

    frame: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        le=10000,
        description="Sample node, light or camera properties at this frame without rendering.",
    )

    collection: Literal[
        "summary",
        "nodes",
        "materials",
        "lights",
        "constraints",
        "camera",
        "render",
        "timeline",
    ] = "summary"
    names: tuple[Name, ...] = Field(default=(), max_length=64)
    search: str = Field(
        default="", max_length=128, description="Case-insensitive name substring."
    )
    tag: Name | None = None
    root: Name | None = Field(
        default=None, description="Include this node and all descendants."
    )
    detail: Flag = False
    channel: Channel | None = Field(
        default=None,
        description="With collection=timeline and one name, page through the keys of this channel.",
    )
    sequence: SequenceName | None = Field(
        default=None,
        description="Page through one node's geometry array with offset and limit. Supply collection=nodes and one name.",
    )
    offset: int = Field(default=0, ge=0, le=10000000, strict=True)
    limit: int = Field(default=32, ge=1, le=100, strict=True)

    @model_validator(mode="after")
    def filters(self) -> Self:
        if self.frame is not None and self.collection not in (
            "nodes",
            "lights",
            "camera",
        ):
            raise ValueError("frame inspection requires nodes, lights or camera")
        if self.channel and (self.collection != "timeline" or len(self.names) != 1):
            raise ValueError(
                "a channel query needs collection=timeline and exactly one name"
            )
        if self.sequence and (self.collection != "nodes" or len(self.names) != 1):
            raise ValueError(
                "a sequence query needs collection=nodes and exactly one name"
            )
        if (self.tag or self.root) and self.collection != "nodes":
            raise ValueError("root and tag filters require collection=nodes")
        if self.collection in ("summary", "camera", "render") and (
            self.names or self.search
        ):
            raise ValueError("names and search require a named collection")
        return self


class History(Model):
    """List commits, their intent and stored draft alternatives. Pass before to page older history."""

    before: Number | None = None
    draft_base: Number | None = None
    limit: int = Field(default=12, ge=1, le=100, strict=True)


class Compare(Model):
    """Compare two commits or drafts by element name and changed field paths. Omit end to compare against the current head."""

    start: Reference
    end: Reference | None = None
    frame: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        le=10000,
        description="Compare the evaluated poses at this frame. A still scene holds its only pose. Omit to compare the complete models.",
    )
    view: View | None = Field(
        default=None,
        description="Render both revisions. Equal dimensions also produce a 3x difference image and an interactive review HTML file.",
    )


class Write(Model):
    base: Number = Field(
        description="Current numeric head from scene_inspect. Prevents stale writes."
    )


class Proposal(Write):
    draft: DraftId | None = Field(
        default=None, description="Start from an existing draft of this base."
    )
    commit: Flag = Field(
        default=True,
        description="False saves a reviewable draft without advancing head.",
    )
    view: View | None = Field(
        default=None,
        description="Preview the candidate before publishing. Use {} for the authored camera.",
    )


class Follow(Proposal, Tracking):
    """Follow an animated subtree. Bake the camera path while preserving lens changes. Set min_visible and max_orbit to find a single angle correction across the shot. Use commit=false for a draft."""

    message: Message = "Follow the subject"


class Candidate(Proposal):
    exposure: ExposureGoal | None = Field(
        default=None,
        description="Optional median luminance goal. Enables automatic repair.",
    )
    max_steps: int = Field(default=8, ge=1, le=20, strict=True)


class Edit(Candidate):
    """Atomically apply named operations in order. Use commit=false to try a variant and repair=true to solve constraints before saving."""

    message: Message
    edits: Batch
    repair: Flag = False


class Assets(Model):
    """List host-imported assets. Supply an asset ID to browse named parts, source material slots and bounds. No files are opened by path."""

    asset: AssetId | None = None
    search: str = Field(default="", max_length=128)
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=32, ge=1, le=100, strict=True)


class Place(Candidate):
    """Insert a registered asset as a named subtree. Set base=0 to initialize an empty project. Apply optional edits and repair in the same transaction."""

    base: int = Field(ge=0, le=2**63 - 1, strict=True)
    asset: AssetId
    placement: Placement
    message: Message = "Place asset"
    edits: Batch | None = None
    repair: Flag = False

    @model_validator(mode="after")
    def first_commit(self) -> Self:
        if self.base == 0 and (self.draft or not self.commit):
            raise ValueError("an empty project needs a first commit")
        return self


class RepairCommand(Candidate):
    """Solve placement and framing. Frame min_visible checks occlusion and max_orbit allows a bounded change of angle. Recheck in Blender and optionally match median brightness. Unresolved corrections leave history unchanged."""

    message: Message = "Repair constraints"


class Accept(Write):
    """Promote an existing reviewed draft to the next commit without regenerating it. Its base must still be current."""

    draft: DraftId
    message: Message | None = None


class Restore(Write):
    """Restore a previous commit as a new revision, keeping the entire undo and redo history."""

    revision: Number
    message: Message | None = None


class FrameRead(Read):
    frame: int = Field(
        default=1,
        ge=1,
        le=10000,
        strict=True,
        description="Sample this frame of the timeline. Frame 1 is the authored pose.",
    )


class Measure(FrameRead):
    """Evaluate Blender geometry, projection, topology and constraints. Request measurements for specific names and pairwise bounds gaps and triangle surface intersections."""

    names: tuple[Name, ...] = Field(default=(), max_length=32)
    pairs: tuple[tuple[Name, Name], ...] = Field(default=(), max_length=32)


class PreviewCommand(FrameRead):
    """Render the authored camera or a focused preset. Returns PNGs, brightness, visible objects and optional first-hit masks. This leaves the scene unchanged."""

    view: View = View()
    additional_views: tuple[ViewName, ...] = Field(default=(), max_length=5)
    mask: Flag = False


class Pick(FrameRead):
    """Ray cast at normalized x,y with the preview's view settings, from top left (0,0) to bottom right (1,1). Return the first surface hit."""

    view: View = View()
    x: Unit
    y: Unit


class VisibilityCommand(Read, VisibilitySweep):
    """Find blocked intervals and their worst frames along the existing camera path. Returns first-hit blockers without rendering images."""

    detail: Flag = Field(
        default=False, description="Include the per-frame sample counts and occluders."
    )


class StoryboardCommand(Read, BoardOptions):
    """Review up to twelve frames in one PNG, with time, visible area, brightness and warnings for each. Uses the authored camera path."""


class Export(Read):
    """Export the chosen commit or draft to a new project directory. Every build includes JSON and a manifest. Checks frame 1 constraints by default. Request mp4 for a movie."""

    formats: tuple[Format, ...] = Field(
        default=("blend", "png"), min_length=1, max_length=4
    )
    require_constraints: Flag = True
    archive: Flag = Field(
        default=False,
        description="Also create a ZIP with this model, full referenced mesh bundles, selected outputs and manifest. Excludes project history.",
    )


TOOLS: dict[str, type[Model]] = {
    "asset_list": Assets,
    "scene_place": Place,
    "scene_inspect": Inspect,
    "scene_guide": Guide,
    "scene_validate": Validate,
    "scene_create": Create,
    "scene_edit": Edit,
    "scene_measure": Measure,
    "scene_preview": PreviewCommand,
    "scene_pick": Pick,
    "scene_storyboard": StoryboardCommand,
    "scene_visibility": VisibilityCommand,
    "scene_follow": Follow,
    "scene_repair": RepairCommand,
    "scene_history": History,
    "scene_compare": Compare,
    "scene_accept": Accept,
    "scene_restore": Restore,
    "scene_export": Export,
}

READ_ONLY = {
    "asset_list",
    "scene_inspect",
    "scene_guide",
    "scene_validate",
    "scene_measure",
    "scene_visibility",
    "scene_pick",
    "scene_history",
}


def catalog(*, functions: bool = False) -> list[Record]:
    """Return JSON tool definitions. Use functions=True for a flat function-calling catalog."""
    result = []
    for name, model in TOOLS.items():
        schema = model.model_json_schema()
        description = schema.pop("description")
        schema.pop("title", None)
        item = {"name": name, "description": description}
        if functions:
            result.append(
                {**item, "type": "function", "parameters": schema, "strict": False}
            )
        else:
            result.append({**item, "inputSchema": schema})
    return result


def guide(topic: str) -> Record:
    if topic == "workflow":
        return {
            "steps": [
                "Call scene_inspect and asset_list. For an empty project, use scene_create or scene_place with base=0, asset ID and placement={name, size}.",
                "scene_place creates a group under placement.name. Its anchor is floor, center or origin. Size is longest dimension in meters. Inspect the subtree for part names. Use repaint with root, source and material to replace matching material slots across the subtree. Use null to restore them.",
                "Page through nodes with collection=nodes. Set detail=true to read exact local parameters. A node without geometry groups children.",
                "Send scene_edit with the current numeric base, a message and edits. Use commit=false and view={} to review a draft. A draft ID works as a read revision.",
                "Call scene_measure for evaluated bounds. Use scene_preview and scene_pick with the same view. A missed sample is not proof of occlusion.",
                "Use scene_repair or edit with repair=true. Inspect conflicts before retrying. Use scene_accept on the chosen draft with its unchanged numeric base.",
                "For motion, add an animate edit with timeline={end, fps, tracks}. Frame 1 uses the starting pose. Each track has object, channel, easing and keys=[{frame, value}]. Use a track edit to replace one channel or key with object, channel, frame and value to adjust one key. Orbit values are degrees around the camera target.",
                "Use scene_follow with the current base and a subject to keep moving geometry in frame. Steady follows its root at a fixed distance. Tight adjusts to the subtree each frame. Use min_visible=0.95 and max_orbit=40 to avoid blockers throughout the shot. Stage a draft to retain the original camera tracks.",
                "Call scene_visibility to find blocked intervals. Use scene_storyboard for a shot overview. Preview, measure, pick and compare can share a frame number. MP4 needs an animated scene with even width and height.",
                "Call scene_export. On a stale base, inspect the latest head, compare and reapply only the intended changes.",
            ],
            "conventions": [
                "Meters, Z up, XYZ Euler degrees, sRGB #RRGGBB. Object names are unique. Parent transforms are local.",
                "Box size is full XYZ dimensions. Lathe uses radius and z pairs. Extrusion uses an XY outline. Tube sweeps a 3D polyline. CSG combines solid shapes using ordered difference, union and intersect steps.",
                "Align, inside and clearance use world bounds. For uneven surfaces, use support with subject, target and optional vertical gap. It needs shared XY area. Align min Z to world 0 for a flat floor.",
                "Frame covers the whole subtree. Set min_visible=0.9 and max_orbit=45 to allow up to 45 degrees of camera rotation around obstructions. Focused previews refit unless fit=false. View and pick coordinates are normalized from top left.",
            ],
            "create": {
                "scene": {
                    "brief": "A terracotta sample",
                    "nodes": [
                        {
                            "name": "Piece",
                            "geometry": {"kind": "box"},
                            "material": "Clay",
                            "bevel": 0.08,
                        }
                    ],
                    "materials": [{"name": "Clay", "color": "#da733c"}],
                }
            },
            "edit": {
                "base": 1,
                "message": "Ground and frame the sample",
                "edits": [
                    {
                        "op": "update",
                        "name": "Piece",
                        "changes": {"geometry": {"size": [1, 2, 1]}},
                    },
                    {
                        "op": "add",
                        "collection": "constraints",
                        "value": {
                            "name": "Ground",
                            "kind": "align",
                            "axis": "z",
                            "edge": "min",
                            "subject": "Piece",
                        },
                    },
                    {
                        "op": "add",
                        "collection": "constraints",
                        "value": {
                            "name": "Show",
                            "kind": "frame",
                            "subject": "Piece",
                            "min_fill": 0.7,
                        },
                    },
                ],
                "commit": False,
                "repair": True,
                "view": {},
            },
        }
    if topic == "geometry":
        return TypeAdapter(Geometry).json_schema()
    if topic == "constraints":
        return TypeAdapter(Constraint).json_schema()
    if topic == "edits":
        return EDITS.json_schema()
    if topic == "timeline":
        return Timeline.model_json_schema()
    if topic == "view":
        return View.model_json_schema()
    return Scene.model_json_schema()
