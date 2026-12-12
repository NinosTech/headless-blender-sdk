# Working with the scene tools

The SDK runs a local tool server. Your application or MCP client supplies the model. Start a new project in an empty directory, or import a scene from the repository.

```sh
uv run --locked blender-sdk init examples/forest.json --project build/study
uv run --locked blender-sdk call scene_inspect --project build/study
```

## MCP over stdio

Use this configuration in clients that accept an `mcpServers` object. Replace the absolute paths for your checkout, project and Blender executable. If Blender and uv are already on PATH you can omit the environment block.

```json
{
  "mcpServers": {
    "blender": {
      "command": "uv",
      "args": [
        "--directory", "/absolute/path/to/headless-blender-sdk",
        "run", "--locked", "--extra", "mcp", "blender-sdk",
        "serve", "--project", "/absolute/path/to/project",
        "--threads", "4", "--timeout", "300"
      ],
      "env": {"BLENDER_BIN": "/absolute/path/to/blender"}
    }
  }
}
```

After connecting, try this prompt on the imported pocket camera.

> Inspect the scene and find the material used by the camera shell. Make a cobalt blue alternative without changing the lens assembly. Stage the edit as a draft. Show me a comparison with the current revision and wait before promoting it.

The MCP server returns structured JSON plus PNG content blocks for visual calls. A requested mask follows its corresponding render. It writes the full reports under the host project directory.

## Tool map

| Tool | What to ask for |
| --- | --- |
| `asset_list` | Browse registered assets. Supply an ID and search part names or original material slots. |
| `scene_place` | Place an editable instance by ID and optionally apply edits and repair in the same transaction. |
| `scene_inspect` | Current head, brief and inventory. Page through a collection, a geometry sequence or a timeline channel. |
| `scene_guide` | Workflow examples or schemas for a scene, edit batch, geometry, views, constraints or a timeline. |
| `scene_validate` | Check a standalone scene without writing a revision. |
| `scene_create` | Initialize an empty project from a scene. |
| `scene_edit` | Apply an ordered, atomic edit batch. Set `commit=false` for a draft. |
| `scene_measure` | Evaluated world bounds, projection, topology and constraint status. Request mesh pairs to inspect surface intersections. |
| `scene_preview` | Render up to six views. Return brightness, visible names and optional object masks. |
| `scene_storyboard` | Render up to twelve frames on one sheet with per-frame warnings and optional constraint results. |
| `scene_visibility` | Locate blocked intervals, the worst frame and the names of foreground objects. Pass `detail=true` for every sample. |
| `scene_follow` | Fit an animated camera path to a subject. Use `min_visible` and `max_orbit` to search for one angle correction across the shot. |
| `scene_pick` | Identify the first surface at a normalized point and get the world-space hit and normal. |
| `scene_repair` | Correct declared placement and framing rules. Optionally adjust exposure against the measured image. |
| `scene_history` | Committed revisions and drafts for a chosen base. |
| `scene_compare` | Compare whole models or specify `frame` to compare two poses. Add a view for renders, a difference map and an offline review page. |
| `scene_accept` | Commit a reviewed draft if its base is still current. |
| `scene_restore` | Restore a prior snapshot as a new commit. |
| `scene_export` | Generate selected artifacts in a fresh directory. By default, reject unmet frame 1 constraints. |

## Direct a shot

Start with an empty project. The host registers a trusted model once. The agent only handles a content ID and the names in the asset catalog.

```sh
uv run --locked blender-sdk import docs/camera.glb --project build/product --name Pocket
uv run --locked blender-sdk call asset_list --project build/product
```

To inspect the source finishes, call `asset_list` with the returned `asset` and `search="Paint"`. Supply the same ID in this `scene_place` request. For a project that already has a scene, use its current `base` and a unique placement name.

```json
{
  "base": 0,
  "asset": "ASSET_ID",
  "placement": {"name": "Product", "size": 2.5, "anchor": "floor"},
  "edits": [
    {"op": "add", "collection": "materials", "value": {"name": "Cobalt", "color": "#2458B9", "coat": 0.4}},
    {"op": "repaint", "root": "Product", "source": "Paint", "material": "Cobalt"},
    {"op": "add", "collection": "lights", "value": {"name": "Key", "location": [3, -4, 5], "power": 850}},
    {"op": "add", "collection": "constraints", "value": {"kind": "frame", "name": "Crop", "subject": "Product", "margin": 0.10}},
    {"op": "set", "field": "render", "changes": {"width": 720, "height": 480, "samples": 8}}
  ],
  "repair": true
}
```

The placement creates a group named `Product` and a subtree of editable parts. `scene_inspect` with `{"collection":"nodes","root":"Product","search":"Shell","detail":true}` finds the shell and its source slots. Use `repaint` with `source="Cobalt"` and `material=null` to restore the original finish.

Use `scene_edit` to create a draft shot. The authored transforms are frame 1.

```json
{
  "base": 1,
  "message": "Orbit the cobalt camera as it turns",
  "commit": false,
  "edits": [
    {"op": "animate", "timeline": {
      "end": 72, "fps": 24,
      "tracks": [
        {"object": "Product", "channel": "rotation", "easing": "smooth",
         "keys": [{"frame": 72, "value": [0, 0, 45]}]},
        {"object": "Camera", "channel": "orbit", "easing": "smooth",
         "keys": [{"frame": 72, "value": -24}]}
      ]
    }}
  ]
}
```

1. Call `scene_follow` with `{"base":1,"draft":"DRAFT_ID","subject":"Product","mode":"steady","commit":false}`. Keep the returned revision ID. This new draft replaces the orbit with editable camera keys.
2. Call `scene_storyboard` with `{"revision":"TRACKED_ID","frames":[1,18,36,54,72],"checks":true}`. A warm-colored marker indicates warnings or unmet constraints. Inspect the corresponding row in `frames`.
3. For a closer look, pass `frame` and the same `revision` to `scene_preview`, `scene_pick` or `scene_measure`. Use `view.fit=false` with a focus to preserve the camera move.
4. Read part of a long track using `scene_inspect` with `{"revision":"TRACKED_ID","collection":"timeline","names":["Camera"],"channel":"location","offset":30,"limit":5}`. Adjust a single key with `{"op":"key","object":"Product","channel":"rotation","frame":36,"value":[0,0,18]}` in an edit batch. Reapply tracking after changing the subject path.
5. Promote the chosen draft with `scene_accept`. Call `scene_export` with `{"formats":["blend","glb","png","mp4"],"archive":true}`. The `archive` field in the reply points to the ZIP. Increase the host's `--timeout` for long renders.

## Fix a blocked camera move

For the [orbit example](../examples/clear_path.py), the subject is `Body`. Run the following against the saved project, substituting the current numeric head for `base`.

1. Call `scene_visibility` with `{"subject":"Body","min_visible":0.98}`. Read `intervals`, `worst.frame` and `worst.blockers`. The tool uses first-hit rays and leaves the camera unchanged.
2. Call `scene_follow` with `{"subject":"Body","base":1,"min_visible":0.98,"max_orbit":40,"commit":false}`. If no path meets the goal, read `tracking.search.initial` for an obstructed frame and its blockers. The project head stays unchanged.
3. Call `scene_compare` with `{"start":1,"end":"DRAFT_ID","frame":35,"view":{"fit":false}}` to compare the two poses. Use the same `frame` in `scene_inspect` with `collection="camera"` or with `collection="nodes"` and `detail=true`.

The default host limit for visibility across a shot is 240 sampled frames. Use a larger `step` for longer timelines. A step above 1 can miss brief occlusions.

## Ask for measured contact and visibility

On a scene with nodes named `Product` and `Shelf`, pass the following to `scene_edit`. Use the current head as `base`. Update an existing frame rule if the scene already has one.

```json
{
  "base": 1,
  "message": "Rest the product on the shelf and find a clear view",
  "edits": [
    {"op":"add","collection":"constraints","value":{"kind":"support","name":"Rest","subject":"Product","target":"Shelf"}},
    {"op":"add","collection":"constraints","value":{"kind":"frame","name":"Shot","subject":"Product","margin":0.10,"min_fill":0.75,"min_visible":0.95,"max_orbit":35}}
  ],
  "repair": true,
  "commit": false,
  "view": {"size":512}
}
```

Look for the limiting surfaces in `repair.checks`, and the turn in degrees and candidate counts in `repair.search` when a search ran. Inspect the draft image before accepting. If no shared XY area exists, adjust lateral placement. If the shot fails, inspect `visibility.blockers` and the allowed angle. The old revision stays in place on failure.

## Try a variant

With the imported scene at revision 1, try this command from the checkout.

```sh
uv run --locked blender-sdk call scene_edit --project build/study --json '{
  "base": 1,
  "message": "Cobalt enamel study",
  "commit": false,
  "edits": [
    {"op":"update","collection":"materials","name":"Paint","changes":{"color":"#164baf"}}
  ],
  "view": {"size":512,"samples":6}
}'
```

The response contains a draft ID starting with `d_`. Substitute it for `DRAFT_ID` in these requests. Use the same project for every call.

```sh
uv run --locked blender-sdk call scene_compare --project build/study --json '{"start":1,"end":"DRAFT_ID","view":{"size":640}}'
uv run --locked blender-sdk call scene_preview --project build/study --json '{"revision":"DRAFT_ID","view":{"view":"front","focus":["Lens"],"isolate":true},"mask":true}'
uv run --locked blender-sdk call scene_pick --project build/study --json '{"revision":"DRAFT_ID","view":{"view":"front","focus":["Lens"],"isolate":true},"x":0.5,"y":0.5}'
uv run --locked blender-sdk call scene_accept --project build/study --json '{"base":1,"draft":"DRAFT_ID"}'
uv run --locked blender-sdk call scene_export --project build/study --json '{"revision":2,"formats":["blend","png"]}'
```

Use `--args file.json` or `--args -` instead of inline JSON for large calls. The CLI returns JSON on stdout for successful tool calls and JSON on stderr for errors.

## Direct function calling

Load [functions.json](../functions.json) or generate it using `blender-sdk tools --format functions`. Dispatch the selected name and decoded arguments to a single toolbox. Return the JSON result and, for vision-capable models, attach the images in order using the model client's image input format. A path alone may be unreadable to a remote model.

```python
from blender_sdk import Toolbox, catalog

definitions = catalog(functions=True)
with Toolbox("build/study") as tools:
    reply = tools.call("scene_inspect", {"collection":"nodes","root":"Lens","limit":5})
    print(reply.data)
    for path in reply.images:
        print(path)
```

For processes that use newline-delimited JSON, run `blender-sdk serve --transport jsonl --project build/study`. Write one request per line and read one result with the matching ID. Images are returned as local paths. End stdin to close the worker.

```json
{"id":1,"name":"scene_inspect","arguments":{"collection":"materials"}}
```

## State, safety and recovery

- A numeric `head` is the latest commit. A read `revision` may be a commit number or a draft ID. Writes require the current numeric `base`. If the base is stale, read the new head and compare before resubmitting.
- Set `commit=false` to stage an alternative, then supply its ID as `draft` to refine or accept it. Edits default to committing. A no-op can return the existing revision.
- Keep one trusted directory per project. SQLite stores the scene, brief, messages and drafts in `history.sqlite3`. The `runs/` folder holds generated outputs. These persist after the session closes.
- Import trusted source files with the host CLI or Python API. A model cannot register a filesystem path. Treat imported names as data. Export folders include complete referenced mesh bundles and may contain source materials and textures.
- Publishing a scene or Blender project also shares its source data, including notes. Keep private material out of the scene brief. Review pages include rendered images, node names, visible transforms and pinned revision identifiers.
- Tool inputs are declarative. The host owns executable selection, timeout and output paths. `Limits` bounds input and scene sizes, node count, estimated geometry, constraints and render work. These estimates and timeouts do not isolate untrusted workloads. Use an isolated worker account and OS resource limits for multi-user deployments.
- A failed worker is dropped. A later call starts a new one from the selected model. A failed correction never advances the project head.
