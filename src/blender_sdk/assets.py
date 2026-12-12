"""Host-owned static asset library. Models only carry content IDs and part indices."""

import hashlib
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from .model import (
    AssetId,
    AssetMesh,
    Index,
    Model,
    Name,
    Node,
    Positive,
    Scene,
    Size,
    Vec3,
)

if TYPE_CHECKING:
    from .runner import Blender

AssetAnchor = Literal["floor", "center", "origin"]
_ID = TypeAdapter(AssetId)


def _hash(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class AssetPart(Model):
    """Local transform and lightweight mesh inventory. Parents precede children."""

    name: Name
    parent: Index | None
    location: Vec3
    rotation: Vec3
    scale: Size
    vertices: Index
    triangles: Index
    materials: tuple[str | None, ...]


class Placement(Model):
    """Create an editable subtree. Size sets the longest dimension before rotation."""

    name: Name
    parent: Name | None = None
    location: Vec3 = (0, 0, 0)
    rotation: Vec3 = (0, 0, 0)
    size: Positive | None = None
    anchor: AssetAnchor = "floor"
    tags: tuple[Name, ...] = Field(default=(), max_length=32)


class Asset(Model):
    name: Name
    source: Literal["glb", "blend", "obj", "ply", "stl"]
    mesh_sha256: AssetId
    bounds: tuple[Vec3, Vec3]
    parts: tuple[AssetPart, ...] = Field(min_length=1)
    warnings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def hierarchy(self) -> Self:
        if any(
            p.parent is not None and p.parent >= i for i, p in enumerate(self.parts)
        ):
            raise ValueError("asset part parents must precede their children")
        if not any(p.vertices for p in self.parts):
            raise ValueError("asset contains no polygon meshes")
        return self

    @property
    def id(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    @property
    def dimensions(self) -> Vec3:
        lo, hi = self.bounds
        return hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]

    def summary(self) -> dict[str, Any]:
        return {
            "asset": self.id,
            "name": self.name,
            "source": self.source,
            "dimensions": self.dimensions,
            "parts": len(self.parts),
            "meshes": sum(bool(p.vertices) for p in self.parts),
            "vertices": sum(p.vertices for p in self.parts),
            "triangles": sum(p.triangles for p in self.parts),
            "warnings": list(self.warnings),
        }

    def nodes(self, placement: Placement) -> tuple[Node, ...]:
        """Generate independent editable nodes while keeping geometry out of the JSON."""
        placement = Placement.model_validate(placement)
        lo, hi = self.bounds
        pivot = [(x + y) / 2 for x, y in zip(lo, hi, strict=True)]
        if placement.anchor == "floor":
            pivot[2] = lo[2]
        if placement.anchor == "origin":
            pivot = [0.0, 0.0, 0.0]
        factor = 1.0
        if placement.size is not None:
            if max(self.dimensions) <= 0:
                raise ValueError("cannot resize an asset with zero extent")
            factor = placement.size / max(self.dimensions)
        root = Node(
            name=placement.name,
            parent=placement.parent,
            location=placement.location,
            rotation=placement.rotation,
            scale=(factor, factor, factor),
            tags=placement.tags,
        )
        nodes = [root]
        used = {root.name}
        key = self.id
        for index, part in enumerate(self.parts):
            name = f"{root.name}/{part.name}"
            if len(name.encode()) > 63 or name in used:
                # Reserve the index and a hash even if two long prefixes are identical.
                suffix = (
                    f"~{hashlib.sha256(root.name.encode()).hexdigest()[:8]}/{index}"
                )
                name = (
                    name.encode()[: 63 - len(suffix)].decode(errors="ignore").rstrip()
                    + suffix
                )
            if name in used:
                raise ValueError(
                    "asset part name collision, choose a shorter instance name"
                )
            used.add(name)
            location = part.location
            if part.parent is None:
                location = (
                    location[0] - pivot[0],
                    location[1] - pivot[1],
                    location[2] - pivot[2],
                )
            nodes.append(
                Node(
                    name=name,
                    location=location,
                    rotation=part.rotation,
                    scale=part.scale,
                    parent=root.name
                    if part.parent is None
                    else nodes[1 + part.parent].name,
                    geometry=AssetMesh(asset=key, part=index, slots=part.materials)
                    if part.vertices
                    else None,
                )
            )
        return tuple(nodes)


class AssetLibrary:
    """Immutable, relocatable mesh bundles. Only the host chooses the folder and source files."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory).expanduser().resolve()

    def import_file(
        self,
        path: str | Path,
        *,
        name: str | None = None,
        blender: "Blender | None" = None,
        collection: str | None = None,
        frame: int | None = None,
    ) -> Asset:
        """Snapshot evaluated meshes from a trusted file using a separate Blender process."""
        from .runner import Blender, BuildError

        source = Path(path).expanduser().resolve(strict=True)
        kind = source.suffix.lower().lstrip(".")
        if not source.is_file() or kind not in {"blend", "glb", "obj", "stl", "ply"}:
            raise ValueError("choose a local .blend, .glb, .obj, .stl or .ply file")
        if collection is not None and kind != "blend":
            raise ValueError("collection selection requires a Blender file")
        if frame is not None and type(frame) is not int:
            raise ValueError("frame must be an integer")
        label = TypeAdapter(Name).validate_python(source.stem if name is None else name)
        self.directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self.directory, prefix=".import-") as tmp:
            folder = Path(tmp)
            options = {
                "source": str(source),
                "kind": kind,
                "collection": collection,
                "frame": frame,
            }
            (folder / "input.json").write_text(json.dumps(options), encoding="utf-8")
            (blender or Blender())._run(["--asset", str(folder)], folder)
            stage = folder / "asset"
            try:
                metadata = json.loads((stage / "asset.json").read_bytes())
                asset = Asset.model_validate(
                    {
                        **metadata,
                        "name": label,
                        "source": kind,
                        "mesh_sha256": _hash(stage / "meshes.blend"),
                    }
                )
            except (ValueError, OSError) as exc:
                raise BuildError(f"Cannot read imported asset: {exc}") from exc
            (stage / "asset.json").write_text(
                asset.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
            destination = self.directory / asset.id
            if destination.exists():
                return self.get(asset.id, verify=True)
            stage.rename(destination)
            return asset

    def include(self, scene: Scene, source: "AssetLibrary") -> None:
        """Register missing bundles from a trusted build without changing their IDs."""
        keys = {
            n.geometry.asset for n in scene.nodes if isinstance(n.geometry, AssetMesh)
        }
        for key in sorted(keys):
            dest = self.directory / key
            if dest.exists():
                self.get(key, verify=True)
                continue
            asset = source.get(key)
            self.directory.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.directory, prefix=".include-") as tmp:
                stage = Path(tmp) / "asset"
                stage.mkdir()
                _stage_bundle(asset, source.directory / key, stage)
                stage.rename(dest)
        resolve_assets(scene, self)

    def __iter__(self) -> Iterator[Asset]:
        for path in sorted(self.directory.glob("[0-9a-f]" * 64)):
            if path.is_dir():
                yield self.get(path.name)

    def get(self, asset_id: str, *, verify: bool = False) -> Asset:
        key = _ID.validate_python(asset_id)
        folder = self.directory / key
        if not (folder / "asset.json").is_file():
            raise ValueError(f"asset {key} is not registered with this library")
        asset = Asset.model_validate_json((folder / "asset.json").read_bytes())
        if asset.id != key or (
            verify and _hash(folder / "meshes.blend") != asset.mesh_sha256
        ):
            raise ValueError(f"asset {key} failed its content check")
        return asset


def resolve_assets(scene: Scene, library: AssetLibrary | None) -> dict[str, Asset]:
    assets: dict[str, Asset] = {}
    for node in scene.nodes:
        shape = node.geometry
        if isinstance(shape, AssetMesh):
            if library is None:
                raise ValueError(
                    "scene references assets, supply Blender(assets=library)"
                )
            if shape.asset not in assets:
                assets[shape.asset] = library.get(shape.asset)
            parts = assets[shape.asset].parts
            if shape.part >= len(parts) or not parts[shape.part].vertices:
                raise ValueError(f"{node.name!r} references a missing asset mesh")
            if shape.slots and shape.slots != parts[shape.part].materials:
                raise ValueError(
                    f"{node.name!r} has incorrect source material slot names"
                )
    return assets


def _stage_bundle(asset: Asset, source: Path, dest: Path) -> None:
    mesh = dest / "meshes.blend"
    shutil.copyfile(source / "meshes.blend", mesh)
    if _hash(mesh) != asset.mesh_sha256:
        raise ValueError(f"asset {asset.id} failed its content check")
    (dest / "asset.json").write_text(
        asset.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )


def stage_assets(
    scene: Scene, library: AssetLibrary | None, folder: Path, *, bundle: bool
) -> None:
    """Attach only referenced bundles. Temporary observations never duplicate mesh files."""
    for key, asset in resolve_assets(scene, library).items():
        assert library is not None
        source = library.directory / key
        dest = folder / "assets" / key
        dest.mkdir(parents=True)
        mesh = dest / "meshes.blend"
        if bundle:
            _stage_bundle(asset, source, dest)
            continue
        try:
            mesh.hardlink_to(source / "meshes.blend")
        except OSError:
            shutil.copyfile(source / "meshes.blend", mesh)
        if _hash(mesh) != asset.mesh_sha256:
            raise ValueError(f"asset {key} failed its content check")
