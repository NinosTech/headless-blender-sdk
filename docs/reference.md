# Model and execution reference

## Scene contract

The [scene schema](../scene.schema.json) describes version 1 of the JSON format. Python constructors infer their shape or constraint type. JSON objects use an explicit `kind`. The schema covers structure. Run `blender-sdk validate` for graph and topology checks such as parent cycles, unknown materials, duplicate names and missing vertex indices.

- Construct a `Scene`, load one with `Scene.load(path)` or pass a dictionary to `Scene.model_validate(data)`.
- Models are immutable. Use `scene.updated(render=scene.render.updated(samples=8))` to validate a new copy.
- `scene.save(path)` emits normalized JSON with sorted keys and preserved array order. `scene.digest` hashes the serialized input. Different Blender versions can produce different artifact bytes from the same model.
- Give nodes, lights and the camera unique names. Materials and constraints have their own namespaces. Names are case sensitive, trimmed and limited to 63 UTF-8 bytes.
- A node without geometry is a group. A parent's local transform affects all descendants. Forward references are allowed.

### Coordinates and shapes

Local positions and dimensions use meters, rotations are XYZ Euler degrees, and scale is a positive multiplier on each axis. Blender uses Z up. A node can have one material, a bevel width in local units and smooth shading.

| Geometry | Parameters |
| --- | --- |
| `box` | Full XYZ dimensions in `size` |
| `sphere` | Radius, segments and rings |
| `cylinder` | Radius, depth along Z and segments |
| `torus` | Major and minor radii, segments and sides, around Z |
| `mesh` | Local vertices and polygon faces with zero-based indices and counterclockwise winding as seen from outside |
| `extrusion` | Simple XY outline, without repeating the start point, and depth centered on Z |
| `lathe` | Ordered radius and Z pairs revolved around Z. Ends close at the axis. |
| `tube` | A round cross-section swept along an open 3D path, with flat caps |
| `csg` | A base shape and ordered local Boolean steps. The worker bakes the result as one mesh before applying node modifiers. |

Use closed solids for Boolean operands. Structural validation cannot guarantee a watertight mesh, well-behaved bends or a nonempty Boolean result. Check the evaluated output with `scene_measure` and inspect a render.

```python
from blender_sdk import Boolean, Box, CSG, Cylinder, Node

panel = Node(
    name="Panel",
    geometry=CSG(
        base=Box(size=(3, 2, 0.3)),
        steps=(Boolean(operation="difference", geometry=Cylinder(radius=0.6)),),
    ),
)
```

Materials support sRGB `#RRGGBB`, roughness, metallic, emission strength, transmission and coat. The camera looks from a world location at a world target. Set `lens_mm` for perspective or `ortho_scale` for orthographic projection. Area, point and sun lights use Blender energy values. A light's size controls area width or point radius.

### Editing

`apply_edits(scene, edits)` returns a new scene. Each ordered batch validates its final graph. This lets you add a child and its parent in either order or repair multiple references in one transaction.

| Operation | Behavior |
| --- | --- |
| `add` | Add a named value to nodes, materials, lights or constraints. The default collection is nodes. |
| `update` | Merge fields into a named item. A geometry kind change replaces its parameters. |
| `rename` | Rename the item and update references. |
| `remove` | Remove an item. On a node, `cascade=true` also removes its descendants and rules referring to the deleted nodes. |
| `set` | Update camera, render or scene settings. Scene settings are name and brief. |
| `tagged` | Update all nodes with a matching tag. |
| `transform` | Add translation and Euler rotation, multiply scale. |
| `duplicate` | Copy a subtree once or in an array. Each copy takes another offset and another Z rotation around the parent-space pivot. |
| `splice` | Replace part of a vertices, faces, outline, profile, points or Boolean steps array. Update affected face indices in the same batch. |

```python
from blender_sdk import Project, Scene, apply_edits, diff

project = Project("build/history")
initial = project.commit(Scene.load("examples/minimal.json"), base=0, message="Base model")
variant = apply_edits(initial.scene, [
    {"op": "update", "name": "Block", "changes": {"bevel": 0.05}},
    {"op": "duplicate", "name": "Block", "to": "Second", "offset": [2.5, 0, 0]},
])
draft = project.stage(variant, base=initial.number, message="Compare two blocks")
print(diff(initial.scene, draft.scene))
saved = project.accept(draft.number, base=initial.number)
project.restore(initial.number, base=saved.number)
```

## Measure and repair

`worker.measure(scene)` reports evaluated world matrices, mesh counts and bounds, projection and topology. `worker.check(scene)` summarizes constraint failures and warnings. For explicit mesh pairs, pass `pairs=[("A","B")]` to check surface intersections. Bounds can overlap when surfaces do not. Surface intersection alone cannot detect an object enclosed entirely within another. Large mesh pairs may skip triangle checks.

`worker.repair(scene)` solves world-space translations, converts movement back into the parent's local basis and remeasures. A mesh uses its own evaluated bounds. An empty group uses the union of its descendant meshes. Placement rules adjust positions without resizing the parts.

| Constraint | Behavior |
| --- | --- |
| `align` | Match a subject edge to a target edge plus an offset along one axis. Omit the target for world zero. Edges include min, center, max and origin. |
| `inside` | Keep the subject's bounds within target bounds on selected axes with an optional margin. |
| `clearance` | Maintain a minimum gap on one side of a target along a chosen axis. |
| `frame` | Keep one subject and descendants in frame with a margin per side and optional minimum fill. Group multiple parts under a common parent. |

A declared frame also triggers a visibility sample during repair. Pass `exposure=ExposureGoal(subject="Body", median=130)` for an optional render-and-adjust loop. This targets median display luminance from 0 to 255. It cannot create missing light or move an occluder. If checks conflict or fail to converge, the result contains the input scene, a reason and a diagnostic trace. On success, `result.edits` replays the corrections.

### Visual feedback

```python
from blender_sdk import Blender, Scene, View

scene = Scene.load("examples/forest.json")
view = View(view="front", focus=("Lens",), isolate=True)
with Blender().session() as worker:
    preview = worker.preview(scene, view)
    preview.save("build/lens")
    print(worker.pick(scene, 0.5, 0.5, view))
```

A view can use the authored camera or the front, back, left, right, top, bottom or isometric preset. A focused camera preview reframes by default. Use `fit=False` to keep the original shot. Preset views always fit the selection.

Object masks sample the nearest surface on a grid. Thin, hidden and transparent parts may be ambiguous. Picking casts a separate ray through the specified coordinate. Coordinates start at the top left and range from 0 to 1 on both axes. Pixel differences can include rendering noise.

## Outputs and failures

`Blender.build` uses a fresh process. A `Blender.session()` context reuses unchanged data and closes the worker on exit. The executable lookup order is an explicit path, then `BLENDER_BIN`, then PATH. The default timeout is 300 seconds per worker call.

| File | Contents |
| --- | --- |
| `scene.json` | Normalized model |
| `manifest.json` | Input digest, artifact hashes and sizes, node metrics and reuse counts |
| `scene.blend` | Editable scene, including a snapshot of the model in a text block |
| `scene.glb` | Binary glTF with applied modifiers and camera, omitting studio lights |
| `scene.png` | RGBA still from the authored camera, rendered with Cycles |

A build stages files beside its destination and publishes the directory after success. Existing destinations are refused. Catch `pydantic.ValidationError` for model errors, `BuildError` for worker errors, `Conflict` for stale writes and `OSError` for filesystem failures. See the [agent guide](agents.md) for tool-level errors and operating limits.

## Development

Run the checks in the [README](../README.md#development). The integration suite launches Blender with display variables removed, verifies rendered artifacts, reopens a saved project and compares warm and fresh builds. It also exercises the constraint solver, isolation, timeout recovery and MCP over stdio.

Regenerate the checked-in contracts after editing the models or tools. Run from a synced virtual environment.

```sh
blender-sdk schema > scene.schema.json
blender-sdk tools > tools.json
blender-sdk tools --format functions > functions.json
```

Useful next projects include animation tracks, reusable asset libraries and geometry-aware camera placement around occluders. Include a small reproducing scene and a test when contributing a change.
