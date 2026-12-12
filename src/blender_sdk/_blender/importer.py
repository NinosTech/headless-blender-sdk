"""Bake evaluated local meshes in a disposable process, never in a live project."""

import json
import math
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector

from .vision import coordinates


def _open(options):
    path, kind = options["source"], options["kind"]
    if kind == "blend":
        result = bpy.ops.wm.open_mainfile(
            filepath=path, use_scripts=False, load_ui=False
        )
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        if kind == "glb":
            result = bpy.ops.import_scene.gltf(filepath=path, import_pack_images=True)
        elif kind == "obj":
            result = bpy.ops.wm.obj_import(filepath=path)
        elif kind == "stl":
            result = bpy.ops.wm.stl_import(filepath=path)
        elif kind == "ply":
            result = bpy.ops.wm.ply_import(filepath=path)
        else:
            raise ValueError("unsupported import type")
    if "FINISHED" not in result:
        raise ValueError("Blender could not import the asset")
    scene = bpy.context.scene
    if options["frame"] is not None:
        scene.frame_set(options["frame"])
    bpy.context.view_layer.update()
    objects = scene.objects
    if options["collection"] is not None:
        collection = bpy.data.collections.get(options["collection"])
        if collection is None:
            raise ValueError(f"missing collection {options['collection']!r}")
        objects = collection.all_objects
    return [
        obj
        for obj in objects
        if not obj.hide_render and obj.name in bpy.context.view_layer.objects
    ]


def _label(name, index):
    cleaned = "".join(c if c.isprintable() else " " for c in name).strip()
    return cleaned.encode()[:63].decode(errors="ignore").strip() or f"Part {index}"


def _freeze_images(warnings):
    for image in bpy.data.images:
        if image.source not in {"FILE", "GENERATED"}:
            if image.users and image.type not in {"RENDER_RESULT", "COMPOSITING"}:
                warnings.add("Non-static images may require external resources")
            continue
        if not image.users:
            continue
        if not image.packed_file:
            try:
                image.pack()
            except RuntimeError:
                warnings.add("A source image could not be packed")
                continue
        if image.packed_file:
            suffix = Path(image.filepath).suffix
            image.filepath_raw = (
                "//textures/" + bpy.path.clean_name(image.name) + suffix
            )
            for packed in image.packed_files:
                packed.filepath = image.filepath_raw


def snapshot(folder):
    options = json.loads((folder / "input.json").read_bytes())
    objects = _open(options)
    graph = bpy.context.evaluated_depsgraph_get()
    warnings = set()
    if any(o.animation_data or o.type == "ARMATURE" for o in objects):
        warnings.add("Animation and rigs are frozen at the sampled frame")
    if any(o.instance_type != "NONE" for o in objects):
        warnings.add(
            "Unrealized instances are omitted. Realize them in Blender to include them"
        )
    eligible = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
    meshes = {}
    relevant = set()
    for obj in objects:
        if obj.type not in eligible:
            continue
        evaluated = obj.evaluated_get(graph)
        mesh = bpy.data.meshes.new_from_object(
            evaluated, preserve_all_data_layers=True, depsgraph=graph
        )
        if not mesh or not len(mesh.polygons):
            warnings.add("Objects without polygon faces are omitted")
            continue
        for i, slot in enumerate(evaluated.material_slots):
            if i < len(mesh.materials) and slot.link == "OBJECT":
                mesh.materials[i] = slot.material
        mesh.animation_data_clear()
        for key in list(mesh.keys()):
            del mesh[key]
        meshes[obj] = mesh
        current = obj
        while current and current not in relevant:
            relevant.add(current)
            current = current.parent
    if not meshes:
        raise ValueError("no visible polygon meshes in this selection")
    # Stable parent-first order. Preserve positive local TRS and bake any
    # residual mirror or shear into vertices instead of dropping it.
    children = {}
    for obj in sorted(relevant, key=lambda o: o.name):
        children.setdefault(obj.parent, []).append(obj)
    queue = list(children[None])
    parts = []
    frames = {}
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    for index, obj in enumerate(queue):
        queue.extend(children.get(obj, ()))
        world = obj.evaluated_get(graph).matrix_world.copy()
        parent, parent_world = frames.get(obj.parent, (None, Matrix.Identity(4)))
        local = parent_world.inverted() @ world
        location, q, scale = local.decompose()
        scale = Vector(abs(v) if abs(v) > 1e-7 else 1.0 for v in scale)
        baked = parent_world @ Matrix.LocRotScale(location, q, scale)
        frames[obj] = index, baked
        mesh = meshes.get(obj)
        part = {
            "name": _label(obj.name, index),
            "parent": parent,
            "location": list(location),
            "rotation": [math.degrees(v) for v in q.to_euler("XYZ")],
            "scale": list(scale),
            "vertices": 0,
            "triangles": 0,
            "materials": [],
        }
        if mesh:
            transform = baked.inverted() @ world
            if (
                max(
                    abs(value - float(i == j))
                    for i, row in enumerate(transform)
                    for j, value in enumerate(row)
                )
                > 1e-6
            ):
                mesh.transform(transform)
                if transform.to_3x3().determinant() < 0:
                    mesh.flip_normals()
                mesh.update()
            xyz = coordinates_in_frame(mesh, baked)
            lo = np.minimum(lo, xyz.min(axis=0))
            hi = np.maximum(hi, xyz.max(axis=0))
            mesh.rename(f"SDKPart_{index}", mode="ALWAYS")
            part.update(
                vertices=len(mesh.vertices),
                triangles=len(mesh.loop_triangles),
                materials=[m.name if m else None for m in mesh.materials],
            )
        parts.append(part)
    _freeze_images(warnings)
    stage = folder / "asset"
    stage.mkdir()
    bpy.data.libraries.write(
        str(stage / "meshes.blend"), set(meshes.values()), compress=True
    )
    (stage / "asset.json").write_text(
        json.dumps(
            {
                "parts": parts,
                "bounds": [lo.tolist(), hi.tolist()],
                "warnings": sorted(warnings),
            },
            allow_nan=False,
        ),
        encoding="utf-8",
    )


def coordinates_in_frame(mesh, frame):
    from types import SimpleNamespace

    return coordinates(SimpleNamespace(data=mesh, matrix_world=frame))


def load_parts(folder, key, indices):
    """Append only the referenced mesh datablocks, leaving scene objects untouched."""
    path = folder / "assets" / key / "meshes.blend"
    names = [f"SDKPart_{index}" for index in indices]
    with bpy.data.libraries.load(str(path), link=False) as (source, dest):
        if not set(names) <= set(source.meshes):
            raise ValueError("asset library lacks the requested mesh")
        dest.meshes = names
    return dict(zip(indices, dest.meshes, strict=True))
