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
| `support` | Place the subject above the target at the specified vertical `gap` (default zero) over their shared XY footprint. Both include all descendants. |
| `frame` | Keep one subject and descendants in frame with a margin per side and optional minimum fill. Group multiple parts under a common parent. |

A declared frame also triggers a visibility sample during repair. Pass `exposure=ExposureGoal(subject="Body", median=130)` for an optional render-and-adjust loop. This targets median display luminance from 0 to 255. It cannot create missing light or move an occluder. If checks conflict or fail to converge, the result contains the input scene, a reason and a diagnostic trace. On success, `result.edits` replays the corrections.

### Contact on uneven surfaces

`Support(name="Seat", subject="Part", target="Rail", gap=0.002)` asks for 2 mm of vertical clearance. The worker clips pairs of evaluated triangles in XY and compares interpolated heights at the vertices of the shared polygon. The report gives the limiting mesh pair, XY point, heights and signed gap. Negative means the subject must move up to clear the target. Horizontal constraints settle before solving contact. The worker checks the result again after movement.

This models first contact from above. It does not simulate stability, tilt a part, test the path of motion or prevent collisions with unrelated objects. Disjoint footprints, edge-only support, overlapping subtrees and missing geometry fail the check. Vertical faces have no support area. Slivers and very large coordinates can be sensitive to precision. Each measurement budgets 500,000 evaluated triangles, 20 million projected triangle pairs and 100,000 polygon clips across the rules. A rule can use up to 4,096 mesh pairs. Exceeding a limit produces an unmet constraint.

### Visibility and angle limits

Set `Frame.min_visible` from 0 to 1. The default zero keeps the original projection check. A positive value also compares the visible first-hit count with the count that would hit the subject in isolation, at the same pose. The report includes the sampled fraction, counts and up to eight main blockers. A 128 × 128 grid requires at least 16 subject hits in isolation. This measures the whole subtree. A small detail may still be hidden. Transparent surfaces count as opaque and very thin features may be missed.

With positive `min_visible`, `max_orbit` permits a view direction change of up to 180 degrees per repair. Zero keeps the angle fixed while still allowing fitting. The search tries the authored direction first, then samples wider angles on a 24 × 24 grid. It rechecks promising views at full grid resolution and tries smaller turns before returning a candidate. It preserves the lens and projection type. It can change distance, aim point, orthographic scale and clipping planes. The search is bounded and can miss feasible angles. Failure leaves the source untouched. `session.check` and guarded tool exports test the current view without searching.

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

Useful next projects include animation tracks and reusable asset libraries. Include a small reproducing scene and a test when contributing a change.
