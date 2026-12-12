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
| `asset` | The SHA-256 ID of a registered mesh bundle, a zero-based `part` number and source material `slots`. Generate these through `asset.nodes(...)` or `scene_place`. |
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

## Asset libraries

The host imports trusted files in a separate Blender process with script auto-execution disabled. A project stores bundles in `assets/<id>/`. Each ID covers the part inventory, label, source type, bounds and digest of the mesh library. Save the bundle to preserve that exact ID across machines. A fresh import can produce different binary bytes.

```python
from blender_sdk import Blender, Placement, Project, Scene

project = Project("build/library")
asset = project.assets.import_file("docs/camera.glb", name="Pocket")
scene = Scene(nodes=asset.nodes(Placement(name="Product", size=2.5)))
project.commit(scene, base=0, message="Place the imported camera")
with Blender(assets=project.assets).session() as session:
    print(session.measure(scene)["nodes"]["Product"]["world_matrix"])
```

- Supported sources are `.glb`, `.blend`, `.obj`, `.stl` and `.ply`. Use `collection="Props"` for one Blender collection and `frame=25` to capture an animated source at a particular frame. The CLI accepts `--collection` and `--frame` on `blender-sdk import`.
- The snapshot takes renderable polygon geometry from the active view layer, evaluated with modifiers. It preserves parent transforms, mesh attributes, UVs and source material slots. Rigs and shape animation are frozen. Lights, source cameras and unrealized instances are omitted. Static images are packed when possible. Check `asset.warnings` for unsupported inputs. External shader dependencies, animated materials and non-static images may still require their original resources.
- `Placement` creates a group and a named subtree for each copy. `size` is the pre-rotation longest dimension in meters. The default `floor` anchor centers the lowest surface bounds at the group origin. Choose `center` for the bounds center or `origin` to retain the source coordinate origin. Placement transforms are local to the optional parent.
- A node's `material` overrides its entire mesh. `slot_overrides` instead assigns one SDK material or `null` per imported slot. `repaint` matches the currently assigned name within the specified subtree. Replacing an override with `null` restores the original slot. Changes to one placement leave the others alone.
- A build includes `scene.json` and full copies of the referenced libraries. Keep them together. `blender-sdk build` reads adjacent assets and `blender-sdk init` registers missing bundles in the new project. Use `--assets` for another trusted source directory. In Python use `project.assets.include(scene, AssetLibrary(path))`. The bundles may contain unused parts, texture data and material names. Review their contents before sharing.

## Editing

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
| `repaint` | Replace matching `source` material names under `root` with `material` or restore them with `null`. |
| `animate` | Set the complete `timeline`. Use `null` to remove animation. |
| `track` | Add or replace one `track` by object and channel on an existing timeline. |
| `key` | Insert or replace a single `frame` and `value` for an object and channel. A new channel starts linear. Use `null` to remove a key. |
| `untrack` | Remove the given `object` and `channel`. Removing the last track returns to a still scene. |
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

## Animation and shot planning

```python
from blender_sdk import Blender, Box, Keyframe, Node, Render, Scene, Timeline, Track

scene = Scene(
    nodes=(Node(name="Product", geometry=Box(), bevel=0.08),),
    render=Render(width=480, height=320, samples=4),
    timeline=Timeline(end=48, fps=24, tracks=(
        Track(object="Product", channel="location", easing="smooth",
              keys=(Keyframe(frame=48, value=(2, 0, 0)),)),
        Track(object="Camera", channel="orbit",
              keys=(Keyframe(frame=48, value=120),)),
    )),
)
with Blender(timeout=900).session() as worker:
    shot = worker.follow(scene, "Product", margin=0.12)
    worker.storyboard(shot, frames=(1, 12, 24, 36, 48)).save("build/board")
    worker.build(shot, "build/shot", formats=("blend", "mp4"))
```

A timeline covers integer frames 1 through `end` inclusive, at `fps` frames per second. The first pose comes from the scene. Keys start at frame 2, increase strictly and contain absolute values. Interpolation is `linear`, `smooth` (cubic smoothstep per interval) or `hold` (step at the next key). Values hold after the last key. `scene.at(frame)` returns a static, independently editable pose without launching Blender. Renaming a tracked object retargets the track. Cascading a node removal also removes tracks on its descendants.

| Target | Channels |
| --- | --- |
| Node or group | Local `location`, `rotation` in XYZ Euler degrees, positive `scale` |
| Camera | World `location`, `target`, `orbit` in degrees about world Z, perspective `lens_mm` or orthographic `ortho_scale` |
| Light | World `location`, `power` and a `target` for area or sun lights |

`orbit` rotates the initial camera-to-target offset around the current target. Its angle starts at zero. It cannot coexist with a camera `location` track. Keep aimed objects away from their targets during the motion.

`worker.follow` uses Blender's evaluated meshes to replace the camera's position, aim and orthographic scale with ordinary timeline data. It preserves perspective lens animation and starts with the sampled view directions. It uses the subject's frame margin when available and otherwise defaults to 8%. The original scene remains unchanged.

- `mode="steady"` follows the translation of the subject root, aiming at the initial bounds center plus that translation. A single distance or orthographic scale accommodates every sample. This avoids zoom changes as the subject rotates.
- `mode="tight"` fits the full subtree separately at each sample. It works well when the subject changes size or moves within a stationary group.
- `step=1` samples every frame. Larger steps reduce work and linearly interpolate between samples, including the final frame. Unsampled frames can stray outside the requested border. Tracking fits geometry, including hidden surfaces. A fixed distance can leave a small subject below its minimum fill. Recompute the shot when the subject motion changes.

`worker.storyboard` defaults to six evenly spaced frames, or one per frame on shorter clips. Request up to twelve in increasing order. The focus controls measurements while the authored camera path stays intact. Each row includes the frame, time in seconds, first-hit image coverage, visible box, brightness and warnings. Pass `checks=True` to include unmet constraints on the selected frames. Normal measure, repair and guarded tool export operate on frame 1. Call `worker.check(scene.at(frame))` to inspect a particular pose.

### Visibility across a shot

`worker.visibility(scene, "Product", min_visible=0.95)` samples the existing path without rendering. The report includes `frames`, `worst` and contiguous failing `intervals` with the worst sample in each interval. The visibility fraction counts first hits on the subject relative to the silhouette it would have in isolation. This measures occlusion within the image. A cropped subject can still score 100%. Check framing separately.

```python
plan = worker.plan_shot(scene, "Product", min_visible=0.95, max_orbit=35)
if plan.ok:
    shot = plan.scene
else:
    print(plan.reason, plan.report["search"]["initial"])
```

`worker.plan_shot` and `worker.follow` inherit a matching `Frame` rule's visibility target and angular budget. Use `min_visible=0` to skip visibility. With a positive target, a zero angular budget checks the fitted path at its authored angles. A positive budget permits one correction in the camera's local view directions over the entire path. The solver tries increasing angular offsets. It probes blocked frames at low resolution and tests candidate paths on a 128 × 128 grid at each selected frame. It tries at most 24 full paths. A bounded search can miss a feasible path, especially when different frames require different corrections.

On failure, `plan_shot` returns the original scene and a diagnostic report, while `follow` raises `ValueError`. On success, `plan.report["search"]["worst"]` records the lowest visible fraction across the sampled path when visibility was requested. Samples treat surfaces as opaque and require at least 16 rays on the isolated subject. Both visibility and tracking include the final frame. Only sampled frames are covered.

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
| `scene.blend` | Editable scene, a snapshot of the model in a text block, and native actions for motion |
| `scene.glb` | Binary glTF with applied modifiers, camera and a shared transform clip when animated. Studio lights and animated lens properties are omitted. |
| `scene.png` | RGBA still of frame 1 from the authored camera, rendered with Cycles |
| `scene.mp4` | Silent H.264 video rendered by Blender. Requires a timeline, even image dimensions and FFmpeg support in Blender. |
| `assets/<id>/` | A referenced `meshes.blend` and `asset.json` for rebuilding the model |

### Transfer a build

Pass `--archive` to `blender-sdk build`, request `archive=true` with `scene_export` or call `output.pack()` on a Python `BuildResult`. The default destination is `scene.zip` inside the build. `output.pack("delivery.zip")` writes a new file at a host-selected path. Packing checks each artifact and mesh file against its digest and excludes unrelated files, drafts, the history database and logs. Unzip the archive and run `blender-sdk init scene.json --project build/copy` to resume editing.

Blender's default file-browser folder is reset before saving. Appended mesh-library references use project-relative paths. PNGs omit text and EXIF stamps. These measures do not remove the scene brief, artist-supplied names, texture contents or other metadata embedded in source assets. Check that you can share the full referenced bundles.

A build stages files beside its destination and publishes the directory after success. Existing destinations are refused. Catch `pydantic.ValidationError` for model errors, `BuildError` for worker errors, `Conflict` for stale writes and `OSError` for filesystem failures. See the [agent guide](agents.md) for tool-level errors and operating limits.

## Development

Run the checks in the [README](../README.md#development). The integration suite launches Blender with display variables removed, verifies rendered artifacts, reopens a saved project and compares warm and fresh builds. It also exercises the constraint solver, isolation, timeout recovery and MCP over stdio.

Regenerate the checked-in contracts after editing the models or tools. Run from a synced virtual environment.

```sh
blender-sdk schema > scene.schema.json
blender-sdk tools > tools.json
blender-sdk tools --format functions > functions.json
```

Include a small reproducing scene and a test when contributing a change.
