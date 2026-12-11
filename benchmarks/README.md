# Contact and camera benchmarks

These are scripted Blender tests on generated scenes. They compare individual operations. They do not measure an AI model, aesthetic quality, execution speed or the overall capabilities of a repository. See the [per-case scores](scores.csv), [shot protocol](PLAN.md) and [independent geometry check](geometry.json).

## Vertical placement

Keep the object upright and its XY position fixed. Bring its lowest overlapping surface into contact with the base. Each of two seeds supplies six variants per family. The expected center height comes from the slope, the dimensions and the shared footprint. A placement must be within 0.00001 m. A miss requires an explicit refusal.

| Method | Flat | Ramp | Crossing bars on slope | Correct refusals |
| --- | ---: | ---: | ---: | ---: |
| SDK support | 12/12 | 12/12 | 12/12 | 12/12 |
| SDK align | 12/12 | 0/12 | 0/12 | 0/12 |
| [Blender MCP bounds](https://github.com/tamerkarakan/blender-mcp/blob/22ab69900ec2afff874e46d9e5a4572a47a07758/blender_mcp/geometry_tools.py) | 12/12 | 0/12 | 0/12 | 0/12 |
| [bl-mcp place_on](https://github.com/asedias/bl-mcp/blob/de3c773ec2ab83d2b859f928b75a8e6f351ef128/addon/bl_bridge/level.py) | 12/12 | 0/12 | 0/12 | 12/12 |
| [bl-mcp move_to_contact](https://github.com/asedias/bl-mcp/blob/de3c773ec2ab83d2b859f928b75a8e6f351ef128/addon/bl_bridge/core.py) | 12/12 | 12/12 | 0/12 | 12/12 |

These cases deliberately distinguish bounds, center rays, vertex rays and overlapping surfaces. Bounds alignment fulfills a different contract and remains useful for flat supports. Crossed bars have a shared footprint without a corner of either rectangle inside the other. The external handlers run on freshly reopened copies of the same fixture. A further 4,096 random triangle pairs compare the SDK's clipping calculation with an independent linear program over barycentric coordinates.

## Camera placement

The fixed-angle task asks for a tight crop at the authored orientation. The free-angle task allows movement to reveal at least 90% of the projected subject. The sealed task requires refusal. The judge uses Blender's vertex projection and a separate first-hit grid with 192 samples along the longer dimension. Means cover successful free-angle shots. Smaller turns retain the authored direction better. Higher visibility shows more of the silhouette.

| Method | Fixed-angle clear | Free-angle sets | Correct refusals | Mean turn | Mean visible |
| --- | ---: | ---: | ---: | ---: | ---: |
| SDK fixed direction | 36/36 | 7/60 | 6/6 | 0° | 100% |
| Blender native fit | 36/36 | 7/60 | 0/6 | 0° | 100% |
| SDK visibility search | — | 60/60 | 6/6 | 21.3° | 93.0% |
| Hand-written Blender orbit | — | 60/60 | 6/6 | 24.6° | 96.2% |
| Sketch3D coverage + Blender fit | — | 57/60 | 6/6 | 101.8° | 99.7% |

- The fixed-direction results measure the cost of omitting search. The SDK's original check accepts partial visibility. The new rule adds a minimum fraction and optional angle budget.
- The hand-written control pairs Blender's native fit with a 15° orbit grid and silhouette checks at 32 and 96 pixels. The SDK used a smaller turn in 44 of 60 cases, tied within 0.1° in 13 and used a larger turn in three. Its mean visibility was lower.
- [Sketch3D coverage](https://github.com/alexderbin/sketch3d-blender-camera/blob/e20eba4374e428ee58322d648cb8f7f96fcfebfd/components/camera/bl_cover.py) seeks surface coverage. We supply the already loaded scene, request one view and refit that direction to the requested lens and margin. This is an adaptation. Its separate character framing solver requires an unavailable dependency. Sampled directions can vary between builds.
- The CSV includes [Blender Copilot](https://github.com/halilogia/Blender-Copilot/blob/e906c0ce4fd4cbaaabfec3da033796931d353c0f/core/camera_paths.py) static fit controls with its usual object box corners and with evaluated vertices. We set its fill parameter to 0.8. It does not search for alternate angles.
- The cases reuse families of related geometry. A correct refusal on these fixtures does not prove impossibility in arbitrary scenes. Use this suite to catch regressions on the tested cases.

## Reproduce

From the repository root, with Blender on PATH or supplied by BLENDER_BIN, run the SDK and native Blender controls in a fresh directory.

```sh
uv run --locked python benchmarks/scorecard.py build/bench
```

To include the four external implementations, review the pinned sources first. The external comparison runner uses Linux bubblewrap, a standalone Blender installation, a merged /usr layout and enabled user namespaces. It checks the revisions and runs the external Python scripts without network access or a mounted user home. The SDK itself has no dependency on these repositories.

```sh
uv run --locked python - <<'PY'
from benchmarks.scorecard import REVISIONS
from pathlib import Path
import subprocess

for owner, (repo, revision) in REVISIONS.items():
    dest = Path("build/rivals") / owner
    dest.mkdir(parents=True)
    subprocess.run(["git", "init", str(dest)], check=True)
    url = f"https://github.com/{owner}/{repo}.git"
    subprocess.run(["git", "-C", str(dest), "fetch", "--depth=1", url, revision], check=True)
    subprocess.run(["git", "-C", str(dest), "checkout", "--detach", revision], check=True)
PY
uv run --locked python benchmarks/scorecard.py build/comparison --rivals build/rivals
```

The output directory contains scores.csv, geometry.json, per-suite scores and local Blender fixtures. Run with `--summarize` on an existing output directory to regenerate the CSV. An invalid proposal differs from a missed feasible shot. A declined impossible case is a success.
