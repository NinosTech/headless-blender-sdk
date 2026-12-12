"""Synchronize the desired state with a private Blender scene."""

import math

import bpy
from mathutils import Vector

from .geometry import geometry


def linear(hex_color):
    def channel(i):
        c = int(hex_color[i : i + 2], 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return tuple(channel(i) for i in (1, 3, 5))


def configure_material(mat, spec):
    if mat.node_tree is None:
        mat.use_nodes = True
    color = (*linear(spec["color"]), 1)
    mat.diffuse_color = color
    mat.metallic = spec["metallic"]
    mat.roughness = spec["roughness"]
    shader = next(
        node for node in mat.node_tree.nodes if node.type == "BSDF_PRINCIPLED"
    )
    shader.inputs["Base Color"].default_value = color
    shader.inputs["Roughness"].default_value = mat.roughness
    shader.inputs["Metallic"].default_value = mat.metallic
    shader.inputs["Emission Color"].default_value = color
    shader.inputs["Emission Strength"].default_value = spec.get("emission", 0)
    shader.inputs["Coat Weight"].default_value = spec.get("coat", 0)
    shader.inputs["Transmission Weight"].default_value = spec.get("transmission", 0)


def link(scene, spec, data):
    obj = bpy.data.objects.new(spec["name"], data)
    scene.collection.objects.link(obj)
    obj.location = spec["location"]
    return obj


def aim(obj, spec):
    direction = Vector(spec["target"]) - obj.location
    if direction.length == 0:
        raise ValueError(f"cannot aim {obj.name!r} at its own location")
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def configure(scene, options):
    scene.render.engine = "CYCLES"
    # Keep the temporary staging directory out of PNG metadata.
    scene.render.use_stamp_filename = False
    scene.cycles.device = "CPU"
    scene.cycles.samples = options["samples"]
    scene.cycles.seed = options["seed"]
    scene.cycles.use_denoising = True
    scene.render.resolution_x = options["width"]
    scene.render.resolution_y = options["height"]
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.film_transparent = options["transparent"]
    scene.render.filepath = "//scene.png"
    scene.view_settings.exposure = options.get("exposure", 0)
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")
    if scene.world.node_tree is None:
        scene.world.use_nodes = True
    bg = next(node for node in scene.world.node_tree.nodes if node.type == "BACKGROUND")
    bg.inputs["Color"].default_value = (*linear(options["background"]), 1)
    bg.inputs["Strength"].default_value = options["strength"]


def configure_camera(data, cam):
    data.lens = cam["lens_mm"]
    data.type = "ORTHO" if cam["ortho_scale"] is not None else "PERSP"
    if data.type == "ORTHO":
        data.ortho_scale = cam["ortho_scale"]
    data.clip_start = cam.get("clip_start", 0.1)
    data.clip_end = cam.get("clip_end", 100)


def _modifiers(obj, node):
    obj.modifiers.clear()
    if node["bevel"]:
        mod = obj.modifiers.new("Bevel", "BEVEL")
        mod.width = node["bevel"]
        mod.segments = 5
        mod.limit_method = "ANGLE"
        mod.harden_normals = True
        obj.modifiers.new("Weighted normals", "WEIGHTED_NORMAL")


def _delete(obj):
    kind, data = obj.type, obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if data is not None and data.users == 0:
        {"MESH": bpy.data.meshes, "CAMERA": bpy.data.cameras, "LIGHT": bpy.data.lights}[
            kind
        ].remove(data)


class Runtime:
    """One graph per worker. Only object-local data is cached across transactions."""

    def __init__(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        self.scene = bpy.context.scene
        self.objects = {}
        self.materials = {}
        self.lights = {}
        self.nodes = {}
        self.previous_materials = {}
        self.previous_lights = {}
        self.previous_camera = None

        self.parts = {}

    def _assets(self, nodes, folder):
        requested = {}
        for node in nodes.values():
            geo = node["geometry"]
            if geo and geo["kind"] == "asset":
                requested.setdefault(geo["asset"], set()).add(geo["part"])
        for key, parts in list(self.parts.items()):
            for index in list(parts):
                if index not in requested.get(key, ()):
                    bpy.data.meshes.remove(parts.pop(index))
            if not parts:
                del self.parts[key]
        if requested:
            from .importer import load_parts

            for key, ids in requested.items():
                existing = self.parts.setdefault(key, {})
                fresh = sorted(ids - existing.keys())
                if fresh:
                    existing.update(load_parts(folder, key, fresh))

    def sync(self, spec, folder):
        scene = self.scene
        scene.name = spec["name"]
        configure(scene, spec["render"])
        nodes = {n["name"]: n for n in spec["nodes"]}
        self._assets(nodes, folder)
        materials = {m["name"]: m for m in spec["materials"]}
        lights = {light["name"]: light for light in spec["lights"]}
        cam = spec["camera"]
        stats = {
            "added": 0,
            "removed": 0,
            "updated": 0,
            "reused": 0,
            "meshes_built": 0,
            "materials_updated": 0,
        }
        # Clear old names first, including cross-type changes and swaps.
        replaced = set()
        for name, old in self.nodes.items():
            if name not in nodes or bool(old["geometry"]) != bool(
                nodes[name]["geometry"]
            ):
                _delete(self.objects.pop(name))
                replaced.add(name)
                stats["removed"] += 1
        for name in self.previous_lights.keys() - lights.keys():
            _delete(self.lights.pop(name))
        if self.previous_camera and cam["name"] != self.previous_camera["name"]:
            _delete(scene.camera)
        for name, m in materials.items():
            if self.previous_materials.get(name) != m:
                if name not in self.materials:
                    self.materials[name] = bpy.data.materials.new(name)
                    self.materials[name].use_fake_user = True
                configure_material(self.materials[name], m)
                stats["materials_updated"] += 1
        for name, node in nodes.items():
            old = self.nodes.get(name) if name not in replaced else None
            if old == node:
                stats["reused"] += 1
                continue
            stats["added" if old is None else "updated"] += 1
            rebuild = node["geometry"] and (
                not old or node["geometry"] != old["geometry"]
            )
            geo = node["geometry"]
            asset = geo and geo["kind"] == "asset"
            if rebuild:
                if asset:
                    data = self.parts[geo["asset"]][geo["part"]].copy()
                    data.name = name
                else:
                    data = geometry(name, geo)
                stats["meshes_built"] += 1
            if not old:
                obj = link(scene, node, data if rebuild else None)
                self.objects[name] = obj
            else:
                obj = self.objects[name]
                if rebuild:
                    previous = obj.data
                    obj.data = data
                    bpy.data.meshes.remove(previous)
                    data.name = name
            obj.location = node["location"]
            obj.rotation_euler = tuple(math.radians(x) for x in node["rotation"])
            obj.scale = node["scale"]
            obj["sdk_tags"] = node.get("tags", []) if node.get("tags") else ""
            if node["geometry"]:
                if (
                    rebuild
                    or old["material"] != node["material"]
                    or old.get("slot_overrides") != node.get("slot_overrides")
                ):
                    if asset:
                        original = self.parts[geo["asset"]][geo["part"]]
                        if node["material"]:
                            override = self.materials[node["material"]]
                            if not obj.data.materials:
                                obj.data.materials.append(override)
                            for i in range(len(obj.data.materials)):
                                obj.data.materials[i] = override
                        elif not original.materials:
                            obj.data.materials.clear()
                        elif node.get("slot_overrides") or not rebuild:
                            overrides = node.get("slot_overrides")
                            for i, slot in enumerate(original.materials):
                                obj.data.materials[i] = (
                                    self.materials[overrides[i]]
                                    if overrides and overrides[i]
                                    else slot
                                )
                    else:
                        obj.data.materials.clear()
                        if node["material"]:
                            obj.data.materials.append(self.materials[node["material"]])
                if rebuild or old["smooth"] != node["smooth"]:
                    if asset and not node["smooth"]:
                        if not rebuild:
                            original = self.parts[geo["asset"]][geo["part"]]
                            for face, base in zip(
                                obj.data.polygons, original.polygons, strict=True
                            ):
                                face.use_smooth = base.use_smooth
                    else:
                        for face in obj.data.polygons:
                            face.use_smooth = node["smooth"]
                if rebuild or old["bevel"] != node["bevel"]:
                    _modifiers(obj, node)
        # Break obsolete links before attaching any new ones. A valid reparent can
        # otherwise form a transient cycle which Blender silently rejects.
        reconnect = []
        for name, node in nodes.items():
            obj = self.objects[name]
            parent = self.objects.get(node["parent"])
            if obj.parent != parent:
                obj.parent = None
                if parent is not None:
                    reconnect.append((obj, parent))
        for obj, parent in reconnect:
            obj.parent = parent
            if obj.parent != parent:
                raise ValueError(f"could not parent {obj.name!r} to {parent.name!r}")
        for name in self.previous_materials.keys() - materials.keys():
            bpy.data.materials.remove(self.materials.pop(name), do_unlink=True)
        for name, light in lights.items():
            if self.previous_lights.get(name) == light:
                continue
            if name not in self.lights:
                self.lights[name] = link(
                    scene, light, bpy.data.lights.new(name, light["kind"].upper())
                )
            obj = self.lights[name]
            obj.location = light["location"]
            obj.data.type = light["kind"].upper()
            data = obj.data
            data.energy = light["power"]
            data.color = linear(light["color"])
            if data.type == "AREA":
                data.size = light["size"]
            elif data.type == "POINT":
                data.shadow_soft_size = light["size"]
            if data.type != "POINT":
                aim(obj, light)
        if scene.camera is None:
            scene.camera = link(scene, cam, bpy.data.cameras.new(cam["name"]))
        scene.camera.location = cam["location"]
        configure_camera(scene.camera.data, cam)
        aim(scene.camera, cam)
        bpy.context.view_layer.update()
        (
            self.nodes,
            self.previous_materials,
            self.previous_lights,
            self.previous_camera,
        ) = nodes, materials, lights, cam
        return stats
