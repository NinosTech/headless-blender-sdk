"""Evaluate Z-only contact placements, optionally running third-party methods."""

import argparse
import json
import sys
from pathlib import Path

import bpy


def compare(case, folder, rivals):
    methods = {k: v for k, v in case.items() if k in ("align", "support")}
    if rivals:
        from bl_bridge import core, level
        from blender_mcp.geometry_tools import _geometry_helpers_script

        namespace = {}
        exec(_geometry_helpers_script(), namespace)  # noqa: S102 - opt-in benchmark of the upstream Blender script
        for method, fn in [
            (
                "bounds",
                lambda: namespace["align_bounds"](
                    bpy.data.objects["Item"], bpy.data.objects["Base"]
                ),
            ),
            ("place_on", lambda: level.place_on("Item", ["Base"])),
            (
                "move_to_contact",
                lambda: core.move_to_contact("Item", "Base", axis="-Z"),
            ),
        ]:
            bpy.ops.wm.open_mainfile(
                filepath=str(folder / case["name"] / "scene.blend"), use_scripts=False
            )
            item = bpy.data.objects["Item"]
            xy = item.location.xy.copy()
            try:
                fn()
            except ValueError as e:
                if not any(
                    reason in str(e) for reason in ("does not reach", "Nothing under")
                ):
                    raise
                methods[method] = {"refusal": str(e)}
                continue
            assert (xy - item.location.xy).length < 1e-5
            methods[method] = {"z": item.location.z}
    expected = case["expected"]
    for result in methods.values():
        if "refusal" in result:
            result["status"] = "declined" if expected is None else "missed"
        elif expected is None:
            result["status"] = "invalid"
        else:
            error = result["z"] - expected
            result["signed_error"] = round(error, 8)
            result["status"] = "pass" if abs(error) <= 1e-5 else "invalid"
    return methods


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--rivals", type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])
    if args.rivals:
        sys.path.insert(0, str(args.rivals.resolve() / "asedias/addon"))
        sys.path.insert(0, str(args.rivals.resolve() / "tamerkarakan"))
    folder = args.folder.resolve()
    data = json.loads((folder / "cases.json").read_text())
    results = {}
    for case in data["cases"]:
        outcomes = compare(case, folder, args.rivals)
        results[case["name"]] = outcomes
        print(case["name"], {k: v["status"] for k, v in outcomes.items()}, flush=True)
    report = {
        "seed": data["seed"],
        "blender": bpy.app.version_string,
        "results": results,
    }
    (folder / "scores.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
