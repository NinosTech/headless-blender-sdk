# Headless Blender SDK

Build a scene from Python or JSON, bring in a real model, and give an AI agent named parts it can **edit, position, animate and render**. Blender runs in the background. Each change can be reviewed as a draft before it becomes a revision.

The SDK includes 19 tools for MCP and function-calling clients. You can also use it from Python or the command line with no AI service, account or API key.

[![An orbit past a vase, before and after a camera path adjustment](docs/clear-path.png)](docs/clear-path.mp4)

[Watch the three-second comparison](https://github.com/NinosTech/headless-blender-sdk/raw/refs/heads/main/docs/clear-path.mp4) · [Run the shot planner example](examples/clear_path.py)

In this 72-frame orbit, the vase blocked the product on frames 14–59 at a 98% visibility goal. The planner raised the view by 30° for the whole shot. The minimum visible fraction of the sampled product silhouette went from **56.7% to 99.6%**. The props, lens and timing stayed the same.

[Download the source ZIP](https://github.com/NinosTech/headless-blender-sdk/archive/refs/heads/main.zip) · [Example GLB](docs/camera.glb) · [Scene JSON](examples/forest.json) · [AI client guide](docs/agents.md)

## Get started

You'll need Python 3.11 or later. Rendering requires a Blender executable with Cycles and the glTF exporter. Tested with Blender 5.2.2 LTS. If Blender is outside your PATH, set `BLENDER_BIN` to its executable. The worker uses Blender's bundled Python. No add-on installation is needed.

From a terminal with [uv](https://docs.astral.sh/uv/), run

```sh
git clone https://github.com/NinosTech/headless-blender-sdk.git
cd headless-blender-sdk
uv run --locked blender-sdk validate examples/minimal.json
uv run --locked blender-sdk build examples/forest.json --out build/camera --formats blend png glb
```

Every build writes to a **new directory**. It includes a normalized `scene.json` and a `manifest.json` with evaluated mesh counts, bounds, projections, hashes and worker statistics. The Blender project embeds a snapshot of the source JSON. Add `--archive` to create `scene.zip` in the output directory, or use `archive=true` with `scene_export`. Only the model, manifest, requested outputs and referenced mesh bundles go into the ZIP.

With pip, install from the checkout using `python -m pip install '.[mcp]'` in a virtual environment. Omit `uv run --locked` when using the installed command. Use `python -m pip install .` for the SDK without the MCP server.

## Plan a camera path

```sh
uv run --locked python examples/clear_path.py build/orbit
```

This example saves the original path and a corrected draft. It writes two storyboards, measurements for every frame and an interactive comparison at the most obstructed frame. Add `--video` to render both movies. In an agent session, use `scene_visibility` to locate blocked intervals and `scene_follow` to try one angle adjustment across the shot. See [how the search works](docs/reference.md#visibility-across-a-shot).

## Try a complete editing session

| Initial shot | After position, framing and exposure repair | Reviewed material and lens edits |
| --- | --- | --- |
| ![Underexposed camera cropped by the frame](docs/before.png) | ![Orange pocket camera on the tabletop](docs/repaired.png) | ![Forest green enamel and brass camera](docs/forest.png) |

Open `docs/review.html` from the downloaded project to compare the two finished designs offline. Drag the divider, select a part in the render and see its local transform and the corresponding tool request.

```sh
uv run --locked python examples/studio.py build/studio
```

This [scripted demonstration](examples/studio.py) starts with a poorly framed camera above a table. It grounds the model, fits the camera, measures the brightness of the product, then changes exposure and checks the rendered image again. It stages a green design, inspects the lens, promotes the exact reviewed draft, and exports a standalone GLB without the tabletop.

Open `build/studio/review.html` for the comparison. The project also contains the call log, revisions, renders and exports. Use a new directory to rerun the demonstration.

## Import a model and direct a shot

[![Six frames of the two camera finishes on studio turntables](docs/storyboard.png)](docs/twin-editions.mp4)

[Watch the four-second loop](https://github.com/NinosTech/headless-blender-sdk/raw/refs/heads/main/docs/twin-editions.mp4) · [Read the example](examples/showcase.py) · [See the agent requests](docs/agents.md#direct-a-shot)

```sh
uv run --locked python examples/showcase.py build/editions --motion
```

The example imports the camera GLB once, places two copies, changes selected material slots and seats each product on a different surface. It animates the products, camera and rim light. One call to `session.follow(scene, "Cameras")` fits the camera path to both products across all 96 frames.

Open `build/editions/review/storyboard.png` to see six moments from the shot. The `export/` directory contains an editable Blender project, a GLB with transform animation, an MP4, a still and the model with its asset library. Use `export/scene.zip` to transfer the project. Omit `--motion` for a still scene. For video, use a Blender build with FFmpeg and H.264 support.

## Repair contact and blocked views

| Foreground vase | After a camera-only repair |
| --- | --- |
| ![A vase covers the lens of a green camera](docs/unblock-before.png) | ![A higher angle reveals the whole camera](docs/unblock-after.png) |

In this [example](examples/unblock.py), the vase hides 21% of the subject's sampled silhouette. The solver finds a view 23° from the original direction with all sampled points visible. It changes only the shooting camera and leaves the result as a draft.

```sh
uv run --locked python examples/unblock.py build/unblock
```

Use `Frame(min_visible=0.95, max_orbit=35, name="Shot", subject="Product")` to allow a change of up to 35° when fitting the shot. Use `Support(name="Rest", subject="Product", target="Shelf")` to set a vertical contact height from the actual overlapping surfaces, including on a slope. Both rules work with the existing repair, review and export tools.

See the [measurement limits](docs/reference.md#measure-and-repair) and [reproducible comparisons](benchmarks/README.md) for the tested cases and tradeoffs.

## Connect an agent

Start a local MCP server over stdio using

```sh
uv run --locked --extra mcp blender-sdk serve --project build/my-project
```

The host chooses a project directory and imports trusted files. An agent can search the asset library by name, place a copy by ID, try alternative finishes, pick a surface at a particular frame and review a complete shot as one image. Tool arguments cannot run Python scripts or set arbitrary file paths.

See the [client setup and example requests](docs/agents.md), [MCP tool schemas](tools.json) and [function definitions](functions.json). The server does not call a model itself.

## Python example

```python
from blender_sdk import Align, Blender, Box, Frame, Node, Scene

scene = Scene(
    nodes=(Node(name="Block", geometry=Box(size=(2, 1, 1)), bevel=0.08),),
    constraints=(
        Align(name="Ground", subject="Block", axis="z", edge="min"),
        Frame(name="Crop", subject="Block", margin=0.10, min_fill=0.70),
    ),
)

with Blender(threads=4).session() as worker:
    result = worker.repair(scene)
    if not result.ok:
        raise RuntimeError(result.reason)
    output = worker.build(result.scene, "build/block", formats=("blend", "png"))
    print(output.artifacts["png"])
```

Model validation and revision history work without Blender. A session keeps one background process alive and reuses unchanged meshes. `Blender().build(...)` starts a fresh process for each build. Call `repair` explicitly when you want changes to the authored model.

## Scope

Build geometry from primitives, indexed meshes, extrusions, lathe profiles, tube paths and Boolean solids. Import GLB, Blender, OBJ, PLY or STL files as evaluated mesh snapshots. Source rigs and animation are frozen at the selected frame. New SDK tracks drive transforms, camera aim, orbit, lens, orthographic scale and light power. Manual edits in Blender do not sync back into the JSON.

Use trusted inputs and review exports before sharing. The build directory includes the complete mesh bundles referenced by the scene, including parts you may have removed from a particular placement.

See the [model and execution reference](docs/reference.md) and [JSON Schema](scene.schema.json).

## Development

```sh
uv sync --locked --extra mcp
uv run --locked --extra mcp pytest -q
uv run --locked --extra mcp ruff check src tests examples benchmarks
uv run --locked --extra mcp mypy src
uv build
```

Without Blender the integration tests skip. The MCP test also needs the optional MCP dependency. See [development notes](docs/reference.md#development) for the test coverage and areas open for contributions.

## License

[MIT](LICENSE) © 2026 NinosTech. Blender is installed separately.
