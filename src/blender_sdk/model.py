"""The public, immutable scene model. No Blender installation required."""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from ._profiles import check_polygon


def _check_name(value: str) -> str:
    if value != value.strip() or len(value.encode()) > 63:
        raise ValueError("names must be trimmed and fit in 63 UTF-8 bytes")
    return value


Name = Annotated[
    str,
    Field(min_length=1, max_length=63, pattern=r"^[^\x00-\x1F\x7F]+$"),
    AfterValidator(_check_name),
]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Number = Annotated[float, Field(strict=True, ge=-1e6, le=1e6)]
Positive = Annotated[float, Field(strict=True, gt=0, le=1e6)]
Unit = Annotated[float, Field(strict=True, ge=0, le=1)]
Segments = Annotated[int, Field(strict=True, ge=3, le=512)]
Index = Annotated[int, Field(strict=True, ge=0)]
Vec3 = tuple[Number, Number, Number]
Size = tuple[Positive, Positive, Positive]
Face = Annotated[tuple[Index, ...], Field(min_length=3)]


class Model(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        allow_inf_nan=False,
        validate_default=True,
        revalidate_instances="always",
    )

    def updated(self, **changes: Any) -> Self:
        """Copy with full validation, including cross-field constraints."""
        return type(self).model_validate({**self.model_dump(), **changes})


def _require_kind(schema: dict[str, Any]) -> None:
    # Python constructors know their own type. JSON unions need an explicit tag.
    schema.setdefault("required", []).append("kind")


class Shape(Model):
    model_config = ConfigDict(json_schema_extra=_require_kind)


class Box(Shape):
    kind: Literal["box"] = "box"
    size: Size = (1, 1, 1)


class Sphere(Shape):
    kind: Literal["sphere"] = "sphere"
    radius: Positive = 0.5
    segments: Segments = 48
    rings: Segments = 24


class Cylinder(Shape):
    kind: Literal["cylinder"] = "cylinder"
    radius: Positive = 0.5
    depth: Positive = 1
    segments: Segments = 64


class Torus(Shape):
    kind: Literal["torus"] = "torus"
    major_radius: Positive = 0.5
    minor_radius: Positive = 0.1
    segments: Segments = 64
    sides: Segments = 16

    @model_validator(mode="after")
    def check_radii(self) -> Self:
        if self.minor_radius >= self.major_radius:
            raise ValueError("minor_radius must be smaller than major_radius")
        return self


class Extrusion(Shape):
    """Extrude a simple XY outline along local Z, centered at z=0. Omit the closing point."""

    kind: Literal["extrusion"] = "extrusion"
    outline: tuple[tuple[Number, Number], ...] = Field(min_length=3, max_length=512)
    depth: Positive

    @model_validator(mode="after")
    def check_outline(self) -> Self:
        check_polygon(self.outline)
        return self


class Lathe(Shape):
    """Revolve an open (radius, z) profile around Z and close both ends at the axis."""

    kind: Literal["lathe"] = "lathe"
    profile: tuple[tuple[Annotated[Number, Field(ge=0)], Number], ...] = Field(
        min_length=2, max_length=512
    )
    segments: Segments = 64

    @model_validator(mode="after")
    def check_profile(self) -> Self:
        if any(r == 0 for r, z in self.profile[1:-1]):
            raise ValueError("only the ends of a lathe profile may lie on the axis")
        points = list(self.profile)
        if points[0][0]:
            points.insert(0, (0.0, points[0][1]))
        if points[-1][0]:
            points.append((0.0, points[-1][1]))
        check_polygon(points)
        return self


class Tube(Shape):
    """Sweep a round section along an open 3D path, with flat end caps."""

    kind: Literal["tube"] = "tube"
    points: tuple[Vec3, ...] = Field(min_length=2, max_length=2048)
    radius: Positive
    sides: Annotated[int, Field(strict=True, ge=3, le=128)] = 16

    @model_validator(mode="after")
    def check_path(self) -> Self:
        last: list[float] | None = None
        for i, (a, b) in enumerate(zip(self.points, self.points[1:])):
            if a == b:
                raise ValueError(f"tube segment {i} has zero length")
            d = [y - x for x, y in zip(a, b, strict=True)]
            if (
                last
                and sum(x * y for x, y in zip(last, d, strict=True)) < 0
                and all(last[j] * d[j - 1] == d[j] * last[j - 1] for j in range(3))
            ):
                raise ValueError(f"tube reverses direction at point {i}")
            last = d
        return self


class Mesh(Shape):
    """Indexed polygons with counterclockwise winding when seen from outside."""

    kind: Literal["mesh"] = "mesh"
    vertices: tuple[Vec3, ...] = Field(min_length=3)
    faces: tuple[Face, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_faces(self) -> Self:
        seen = set()
        for i, face in enumerate(self.faces):
            if max(face) >= len(self.vertices):
                raise ValueError(f"face {i} references a missing vertex")
            key = frozenset(face)
            if len(key) != len(face) or key in seen:
                raise ValueError(
                    f"face {i} repeats a vertex or duplicates another face"
                )
            seen.add(key)
        return self


Primitive = Annotated[
    Box | Sphere | Cylinder | Torus | Mesh | Lathe | Extrusion | Tube,
    Field(discriminator="kind"),
]


class Boolean(Model):
    """A solid operand positioned relative to the base before node transforms."""

    operation: Literal["difference", "union", "intersect"]
    geometry: Primitive
    location: Vec3 = (0, 0, 0)
    rotation: Vec3 = (0, 0, 0)
    scale: Size = (1, 1, 1)


class CSG(Shape):
    """Apply ordered solid operations in local space, then bake the result as one mesh."""

    kind: Literal["csg"] = "csg"
    base: Primitive
    steps: tuple[Boolean, ...] = Field(min_length=1, max_length=64)


AssetId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class AssetMesh(Shape):
    """Reference one evaluated mesh in a host-registered asset by immutable ID."""

    kind: Literal["asset"] = "asset"
    asset: AssetId
    part: Index
    slots: tuple[str | None, ...] = Field(default=(), exclude_if=lambda x: not x)


Geometry = Annotated[
    Box | Sphere | Cylinder | Torus | Mesh | Lathe | Extrusion | Tube | CSG | AssetMesh,
    Field(discriminator="kind"),
]


class Material(Model):
    name: Name
    color: Color = "#bfc5d0"
    roughness: Unit = 0.4
    metallic: Unit = 0
    emission: Annotated[float, Field(strict=True, ge=0, le=10000)] = Field(
        default=0, exclude_if=lambda x: x == 0
    )
    transmission: Unit = Field(default=0, exclude_if=lambda x: x == 0)
    coat: Unit = Field(default=0, exclude_if=lambda x: x == 0)


class Node(Model):
    """Local transform in meters, XYZ Euler degrees and unitless scale. Omit geometry for a group."""

    name: Name
    geometry: Geometry | None = None
    tags: tuple[Name, ...] = Field(
        default=(), max_length=32, exclude_if=lambda x: not x
    )
    parent: Name | None = None
    location: Vec3 = (0, 0, 0)
    rotation: Vec3 = (0, 0, 0)
    scale: Size = (1, 1, 1)
    material: Name | None = None
    slot_overrides: tuple[Name | None, ...] = Field(
        default=(), exclude_if=lambda x: not x
    )
    bevel: Annotated[float, Field(strict=True, ge=0, le=1e6)] = 0
    smooth: Annotated[bool, Field(strict=True)] = False

    @model_validator(mode="after")
    def check_group(self) -> Self:
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("duplicate tag on node")
        if self.slot_overrides:
            if not isinstance(self.geometry, AssetMesh) or len(
                self.slot_overrides
            ) != len(self.geometry.slots):
                raise ValueError(
                    "slot_overrides must correspond to the asset mesh's source slots"
                )
            if self.material:
                raise ValueError("use either material or slot_overrides")
        if self.geometry is None and (self.material or self.bevel or self.smooth):
            raise ValueError(
                f"group {self.name!r} cannot have material, smooth or bevel"
            )
        return self


class Aimed(Model):
    location: Vec3
    target: Vec3 = (0, 0, 0)

    @model_validator(mode="after")
    def check_aim(self) -> Self:
        if self.location == self.target and getattr(self, "kind", None) != "point":
            raise ValueError("location and target must differ")
        return self


class Camera(Aimed):
    name: Name = "Camera"
    location: Vec3 = (4, -6, 4)
    lens_mm: Annotated[float, Field(strict=True, ge=1, le=5000)] = 50
    ortho_scale: Positive | None = None
    clip_start: Annotated[float, Field(strict=True, ge=0.000001, le=1e6)] = Field(
        default=0.1, exclude_if=lambda x: x == 0.1
    )
    clip_end: Positive = Field(default=100, exclude_if=lambda x: x == 100)

    @model_validator(mode="after")
    def check_clipping(self) -> Self:
        if self.clip_end <= self.clip_start:
            raise ValueError("clip_end must exceed clip_start")
        return self


class Light(Aimed):
    name: Name
    kind: Literal["area", "point", "sun"] = "area"
    power: Annotated[float, Field(strict=True, ge=0, le=1e9)] = 500
    color: Color = "#ffffff"
    size: Positive = 3


class Render(Model):
    exposure: Annotated[float, Field(strict=True, ge=-16, le=16)] = Field(
        default=0, exclude_if=lambda x: x == 0
    )
    width: Annotated[int, Field(strict=True, ge=4, le=16384)] = 640
    height: Annotated[int, Field(strict=True, ge=4, le=16384)] = 480
    samples: Annotated[int, Field(strict=True, ge=1, le=4096)] = 32
    seed: Annotated[int, Field(strict=True, ge=0, le=2147483647)] = 0
    transparent: Annotated[bool, Field(strict=True)] = False
    background: Color = "#ffffff"
    strength: Annotated[float, Field(strict=True, ge=0, le=1000)] = 0.35


Axis = Literal["x", "y", "z"]
Edge = Literal["min", "center", "max", "origin"]


class Rule(Model):
    model_config = ConfigDict(json_schema_extra=_require_kind)
    name: Name
    subject: Name


class Align(Rule):
    """Put subject.edge at target.target_edge + offset along a world axis. Omit target to use world zero."""

    kind: Literal["align"] = "align"
    axis: Axis
    edge: Edge = "center"
    target: Name | None = None
    target_edge: Edge = "center"
    offset: Number = 0


class Inside(Rule):
    """Keep the subject inside the target's world bounds on selected axes."""

    kind: Literal["inside"] = "inside"
    target: Name
    axes: tuple[Axis, ...] = Field(default=("x", "y", "z"), min_length=1, max_length=3)
    margin: Annotated[Number, Field(ge=0)] = 0

    @model_validator(mode="after")
    def unique_axes(self) -> Self:
        if len(set(self.axes)) != len(self.axes):
            raise ValueError("axes must be unique")
        return self


class Clearance(Rule):
    """Keep the subject at least gap away on the designated side of the target."""

    kind: Literal["clearance"] = "clearance"
    target: Name
    axis: Axis
    side: Literal["positive", "negative"] = "positive"
    gap: Annotated[Number, Field(ge=0)] = 0


class Support(Rule):
    """Set the vertical gap above a target using the shared XY footprint of both subtrees."""

    kind: Literal["support"] = "support"
    target: Name
    gap: Annotated[Number, Field(ge=0)] = 0

    @property
    def axis(self) -> Literal["z"]:
        return "z"


class Frame(Rule):
    """Keep a subject and its descendants in view. Margin is a fraction per side."""

    kind: Literal["frame"] = "frame"
    margin: Annotated[float, Field(strict=True, ge=0, lt=0.5)] = 0.08
    min_fill: Unit = 0
    min_visible: Unit = Field(
        default=0,
        exclude_if=lambda v: v == 0,
        description="Minimum sampled fraction of the isolated silhouette visible in the scene. Zero disables this check.",
    )
    max_orbit: float = Field(
        default=0,
        strict=True,
        ge=0,
        le=180,
        exclude_if=lambda v: v == 0,
        description="Maximum view direction change in degrees per repair. Requires min_visible. Zero keeps the angle fixed.",
    )

    @model_validator(mode="after")
    def room_for_subject(self) -> Self:
        if self.max_orbit and not self.min_visible:
            raise ValueError("max_orbit requires a positive min_visible")
        if self.min_fill > 1 - 2 * self.margin + 1e-9:
            raise ValueError("min_fill exceeds the space left by the margin")
        return self


Constraint = Annotated[
    Align | Inside | Clearance | Support | Frame, Field(discriminator="kind")
]


class Keyframe(Model):
    """Absolute value at an integer frame. Frame 1 always uses the authored pose."""

    frame: int = Field(strict=True, ge=2, le=10000)
    value: Vec3 | Number


Channel = Literal[
    "location",
    "rotation",
    "scale",
    "target",
    "orbit",
    "lens_mm",
    "ortho_scale",
    "power",
]


class Track(Model):
    """Animate one channel. Orbit rotates the camera around its target about world Z."""

    object: Name
    channel: Channel
    keys: tuple[Keyframe, ...] = Field(min_length=1, max_length=4096)
    easing: Literal["linear", "smooth", "hold"] = "linear"

    @model_validator(mode="after")
    def check_keys(self) -> Self:
        previous = 1
        for key in self.keys:
            if key.frame <= previous:
                raise ValueError("keyframe numbers must increase strictly")
            previous = key.frame
            if self.channel in {"location", "rotation", "scale", "target"}:
                if not isinstance(key.value, tuple):
                    raise ValueError(f"{self.channel} requires XYZ values")
                if self.channel == "scale" and min(key.value) <= 0:
                    raise ValueError("animated scale must stay positive")
            elif isinstance(key.value, tuple):
                raise ValueError(f"{self.channel} requires a scalar")
            elif self.channel == "lens_mm" and not 1 <= key.value <= 5000:
                raise ValueError("animated lens must be 1..5000 mm")
            elif self.channel == "ortho_scale" and key.value <= 0:
                raise ValueError("animated ortho_scale must be positive")
            elif self.channel == "power" and not 0 <= key.value <= 1e9:
                raise ValueError("animated light power must be between zero and 1e9")
        return self


class Timeline(Model):
    """Frame 1 through end inclusive. Values hold after the final key."""

    end: int = Field(strict=True, ge=2, le=10000)
    fps: int = Field(default=24, strict=True, ge=1, le=120)
    tracks: tuple[Track, ...] = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def check_tracks(self) -> Self:
        channels = set()
        for track in self.tracks:
            key = (track.object, track.channel)
            if key in channels:
                raise ValueError(
                    f"duplicate track for {track.object!r}.{track.channel}"
                )
            channels.add(key)
            if track.keys[-1].frame > self.end:
                raise ValueError("keyframe exceeds timeline end")
        if any(
            ch == "orbit" and (name, "location") in channels for name, ch in channels
        ):
            raise ValueError("orbit and location cannot drive the same camera")
        return self

    def check_targets(self, objects: dict[str, Node | Light | Camera]) -> None:
        for track in self.tracks:
            obj = objects.get(track.object)
            if obj is None:
                raise ValueError(f"missing track target {track.object!r}")
            fields = {"location"}
            if isinstance(obj, Node):
                fields.update(("rotation", "scale"))
            elif isinstance(obj, Camera):
                fields.update(
                    ("target", "orbit", "ortho_scale" if obj.ortho_scale else "lens_mm")
                )
            else:
                fields.add("power")
                if obj.kind != "point":
                    fields.add("target")
            if track.channel not in fields:
                raise ValueError(
                    f"unsupported channel {track.channel!r} for {track.object!r}"
                )


class Scene(Model):
    version: Literal["1"] = "1"
    name: Name = "Scene"
    brief: str = Field(default="", max_length=8192, exclude_if=lambda x: not x)
    constraints: tuple[Constraint, ...] = Field(default=(), exclude_if=lambda x: not x)
    nodes: tuple[Node, ...] = Field(min_length=1)
    materials: tuple[Material, ...] = ()
    lights: tuple[Light, ...] = ()
    camera: Camera = Camera()
    render: Render = Render()
    timeline: Timeline | None = Field(default=None, exclude_if=lambda x: x is None)

    @model_validator(mode="after")
    def check_graph(self) -> Self:
        materials = {m.name for m in self.materials}
        if len(materials) != len(self.materials):
            raise ValueError("duplicate material name")
        names = set()
        objects: tuple[Node | Light | Camera, ...] = (
            *self.nodes,
            *self.lights,
            self.camera,
        )
        for obj in objects:
            if obj.name in names:
                raise ValueError(f"duplicate object name {obj.name!r}")
            names.add(obj.name)
        if self.timeline:
            self.timeline.check_targets({obj.name: obj for obj in objects})
        parents = {node.name: node.parent for node in self.nodes}
        if len({rule.name for rule in self.constraints}) != len(self.constraints):
            raise ValueError("duplicate constraint name")
        if sum(isinstance(rule, Frame) for rule in self.constraints) > 1:
            raise ValueError("use a single frame rule with a common parent")
        for rule in self.constraints:
            target = None if isinstance(rule, Frame) else rule.target
            if rule.subject not in parents or (target and target not in parents):
                raise ValueError(f"constraint {rule.name!r} references a missing node")
            if target == rule.subject:
                raise ValueError(f"constraint {rule.name!r} targets itself")
        done: set[str] = set()
        for node in self.nodes:
            if any(name and name not in materials for name in node.slot_overrides):
                raise ValueError(f"{node.name!r} has an unknown material override")
            if node.material and node.material not in materials:
                raise ValueError(
                    f"{node.name!r} references unknown material {node.material!r}"
                )
            path: set[str] = set()
            current: str | None = node.name
            while current is not None and current not in done:
                if current not in parents:
                    raise ValueError(f"{node.name!r} has unknown ancestor {current!r}")
                if current in path:
                    raise ValueError(f"parent cycle at {current!r}")
                path.add(current)
                current = parents[current]
            done.update(path)
        return self

    def at(self, frame: int) -> Self:
        """Freeze the evaluated pose as a static, independently editable scene."""
        from ._motion import Motion

        end = self.timeline.end if self.timeline else 1
        if type(frame) is not int or not 1 <= frame <= end:
            raise ValueError(f"frame must be an integer from 1 to {end}")
        if self.timeline is None:
            return self
        if frame == 1:
            return self.updated(timeline=None)
        data = self.model_dump(mode="json")
        changes = Motion(data).sample(frame)
        for obj in (*data["nodes"], *data["lights"], data["camera"]):
            obj.update(changes.get(obj["name"], {}))
        del data["timeline"]
        return type(self).model_validate(data)

    @classmethod
    def load(cls, path: str | Path) -> Self:
        return cls.model_validate_json(Path(path).read_bytes())

    def to_json(self) -> str:
        return (
            json.dumps(
                self.model_dump(mode="json"),
                sort_keys=True,
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        )

    def save(self, path: str | Path) -> None:
        Path(path).write_bytes(self.to_json().encode())

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()
