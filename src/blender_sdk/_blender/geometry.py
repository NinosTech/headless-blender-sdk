"""Generate geometry in object space. Runs only in Blender."""

import itertools
import math

import bmesh
import bpy
from mathutils import Vector


def _area(loop):
    return sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(loop, loop[1:] + loop[:1]))


def extrusion(mesh, geo):
    points = geo["outline"]
    if _area(points) < 0:
        points = points[::-1]
    n = len(points)
    h = geo["depth"] / 2
    vertices = [(x, y, z) for z in (-h, h) for x, y in points]
    faces = [tuple(reversed(range(n))), tuple(range(n, n * 2))]
    for i in range(n):
        j = (i + 1) % n
        faces.append((i, j, n + j, n + i))
    mesh.from_pydata(vertices, [], faces)


def _stitch(mesh, rings):
    vertices, indices, faces = [], [], []
    for ring in rings:
        start = len(vertices)
        vertices.extend(ring)
        indices.append(list(range(start, len(vertices))))
    if len(indices[0]) > 1:
        faces.append(indices[0][::-1])
    for lower, upper in itertools.pairwise(indices):
        for j in range(max(len(lower), len(upper))):
            face = (
                lower[j % len(lower)],
                lower[(j + 1) % len(lower)],
                upper[(j + 1) % len(upper)],
                upper[j % len(upper)],
            )
            # A lathe pole is one shared vertex. Collapse the repeated corner.
            faces.append(tuple(dict.fromkeys(face)))
    if len(indices[-1]) > 1:
        faces.append(indices[-1])
    mesh.from_pydata(vertices, [], faces)


def lathe(mesh, geo):
    n = geo["segments"]
    path = geo["profile"]
    if _area([(0, path[0][1]), *path, (0, path[-1][1])]) < 0:
        path = path[::-1]
    circle = [
        (math.cos(math.tau * i / n), math.sin(math.tau * i / n)) for i in range(n)
    ]
    _stitch(
        mesh,
        [[(r * x, r * y, z) for x, y in circle] if r else [(0, 0, z)] for r, z in path],
    )


def tube(mesh, geo):
    points = [Vector(p) for p in geo["points"]]
    directions = [(b - a).normalized() for a, b in itertools.pairwise(points)]
    if any(not v.length for v in directions):
        raise ValueError(f"{mesh.name}: tube points coincide at Blender precision")
    tangents = [
        directions[0],
        *((a + b).normalized() for a, b in itertools.pairwise(directions)),
        directions[-1],
    ]
    n = geo["sides"]
    rings = []
    previous = tangents[0]
    u = previous.orthogonal().normalized()
    for p, axis in zip(points, tangents):
        if not axis.length:
            raise ValueError(f"{mesh.name}: tube has a reversing segment")
        # Transport the section frame across bends without twisting its seam.
        u = previous.rotation_difference(axis) @ u
        v = axis.cross(u).normalized()
        u = v.cross(axis).normalized()
        rings.append(
            [
                p
                + geo["radius"]
                * (math.cos(math.tau * i / n) * u + math.sin(math.tau * i / n) * v)
                for i in range(n)
            ]
        )
        previous = axis
    _stitch(mesh, rings)


def torus(mesh, geo):
    n, m = geo["segments"], geo["sides"]
    vertices, faces = [], []
    for i in range(n):
        u = math.tau * i / n
        for j in range(m):
            v = math.tau * j / m
            r = geo["major_radius"] + geo["minor_radius"] * math.cos(v)
            vertices.append(
                (r * math.cos(u), r * math.sin(u), geo["minor_radius"] * math.sin(v))
            )
            a, b = i * m, (i + 1) % n * m
            k = (j + 1) % m
            faces.append((a + j, b + j, b + k, a + k))
    mesh.from_pydata(vertices, [], faces)


def _csg(name, geo):
    # Keep operands out of the final scene, GLB and all visual feedback passes.
    temporary = []

    def operand(spec):
        obj = bpy.data.objects.new(".sdk-operand", geometry(".sdk-operand", spec))
        bpy.context.scene.collection.objects.link(obj)
        temporary.append(obj)
        return obj

    try:
        base = operand(geo["base"])
        for step in geo["steps"]:
            other = operand(step["geometry"])
            other.location = step["location"]
            other.rotation_euler = tuple(map(math.radians, step["rotation"]))
            other.scale = step["scale"]
            mod = base.modifiers.new("Solid", "BOOLEAN")
            mod.solver = "EXACT"
            mod.operation = step["operation"].upper()
            mod.object = other
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        evaluated = base.evaluated_get(graph)
        if not len(evaluated.data.polygons):
            raise ValueError(
                f"{name!r} has an empty CSG result, check operand placement"
            )
        result = bpy.data.meshes.new_from_object(evaluated, depsgraph=graph)
        result.name = name
        if result.validate():
            raise ValueError(f"invalid CSG topology in {name!r}")
        return result
    finally:
        for obj in temporary:
            data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.meshes.remove(data)


def geometry(name, geo):
    if geo["kind"] == "csg":
        return _csg(name, geo)
    mesh = bpy.data.meshes.new(name)
    kind = geo["kind"]
    if kind == "mesh":
        mesh.from_pydata(geo["vertices"], [], geo["faces"])
        if mesh.validate():
            raise ValueError(f"Blender found invalid topology in {name!r}")
    elif kind == "extrusion":
        extrusion(mesh, geo)
    elif kind == "lathe":
        lathe(mesh, geo)
    elif kind == "tube":
        tube(mesh, geo)
    elif kind == "torus":
        torus(mesh, geo)
    else:
        bm = bmesh.new()
        try:
            if kind == "box":
                verts = bmesh.ops.create_cube(bm, size=1)["verts"]
                bmesh.ops.scale(bm, vec=geo["size"], verts=verts)
            elif kind == "sphere":
                bmesh.ops.create_uvsphere(
                    bm,
                    u_segments=geo["segments"],
                    v_segments=geo["rings"],
                    radius=geo["radius"],
                )
            elif kind == "cylinder":
                bmesh.ops.create_cone(
                    bm,
                    cap_ends=True,
                    segments=geo["segments"],
                    radius1=geo["radius"],
                    radius2=geo["radius"],
                    depth=geo["depth"],
                )
            else:
                raise ValueError(f"unknown geometry {kind}")
            bm.to_mesh(mesh)
        finally:
            bm.free()
    mesh.update()
    return mesh
