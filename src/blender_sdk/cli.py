"""One JSON response per invocation. Blender's console never leaks into stdout."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .assets import AssetLibrary
from .commands import catalog
from .model import Scene
from .project import Project
from .runner import FORMATS, Blender, BuildError
from .server import json_lines, serve
from .server import response as tool_response
from .toolbox import Toolbox


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="blender-sdk", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("schema", help="emit JSON Schema for scene files")
    validate = commands.add_parser("validate", help="check a model without Blender")
    build = commands.add_parser("build", help="compile a scene in background mode")
    register = commands.add_parser(
        "import", help="register a trusted static GLB, Blender, OBJ, PLY or STL asset"
    )
    register.add_argument("source", help="local asset file chosen by the host")
    register.add_argument("--name", help="public label in the asset catalog")
    register.add_argument(
        "--collection", help="select a collection from a Blender file"
    )
    register.add_argument(
        "--frame", type=int, help="snapshot frame for animated sources"
    )
    init = commands.add_parser("init", help="start a project from a scene JSON file")
    init.add_argument("--message", default="Initial scene")
    for sub in (build, init):
        sub.add_argument(
            "--assets",
            help="trusted asset library directory (defaults to assets beside scene JSON)",
        )
    tools = commands.add_parser("tools", help="print the JSON tool catalog")
    tools.add_argument("--format", choices=("mcp", "functions"), default="mcp")
    call = commands.add_parser("call", help="execute a project tool")
    call.add_argument("name", help="tool name from blender-sdk tools")
    source = call.add_mutually_exclusive_group()
    source.add_argument("--json", help="inline arguments object")
    source.add_argument("--args", help="JSON argument path, or - for stdin")
    server = commands.add_parser("serve", help="start a local stdio tool server")
    server.add_argument("--transport", choices=("mcp", "jsonl"), default="mcp")
    for sub in (call, init, server, register):
        sub.add_argument("--project", required=True, help="project directory")
    for command in (validate, build, init):
        command.add_argument("scene", help="input JSON path, or - for stdin")
    build.add_argument("--out", required=True, help="new directory to publish")
    build.add_argument(
        "--archive", action="store_true", help="also package the build as scene.zip"
    )
    build.add_argument("--formats", nargs="+", choices=FORMATS, default=["blend"])
    for sub in (build, call, server, register):
        sub.add_argument(
            "--threads", type=int, default=0, help="Blender threads (0 for auto)"
        )
        sub.add_argument(
            "--blender", help="executable path (default BLENDER_BIN or blender)"
        )
        sub.add_argument(
            "--timeout", type=float, default=300, help="worker timeout in seconds"
        )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "schema":
            print(json.dumps(Scene.model_json_schema(), indent=2))
            return 0
        if args.command == "tools":
            print(json.dumps(catalog(functions=args.format == "functions"), indent=2))
            return 0
        if args.command == "import":
            imported = Project(args.project).assets.import_file(
                args.source,
                name=args.name,
                collection=args.collection,
                frame=args.frame,
                blender=Blender(args.blender, args.timeout, args.threads),
            )
            print(json.dumps(imported.summary(), allow_nan=False))
            return 0
        if args.command in ("call", "serve"):
            with Toolbox(
                args.project, blender=Blender(args.blender, args.timeout, args.threads)
            ) as tools:
                if args.command == "serve":
                    if args.transport == "mcp":
                        serve(tools)
                    else:
                        json_lines(tools)
                    return 0
                if args.args:
                    arguments = json.loads(
                        sys.stdin.buffer.read()
                        if args.args == "-"
                        else Path(args.args).read_bytes()
                    )
                else:
                    arguments = json.loads(args.json) if args.json is not None else {}
                if not isinstance(arguments, dict):
                    raise TypeError("tool arguments must be a JSON object")
                reply = tools.call(args.name, arguments)
                print(
                    json.dumps(tool_response(reply), allow_nan=False),
                    file=sys.stdout if reply.ok else sys.stderr,
                )
                return (
                    0
                    if reply.ok
                    else (2 if reply.data.get("error") == "validation" else 1)
                )
        scene = (
            Scene.model_validate_json(sys.stdin.buffer.read())
            if args.scene == "-"
            else Scene.load(args.scene)
        )
        response: dict[str, Any] = {
            "model_sha256": scene.digest,
            "nodes": len(scene.nodes),
        }
        if args.command == "init":
            project = Project(args.project)
            source_library = AssetLibrary(
                args.assets or Path(args.scene).parent / "assets"
            )
            project.assets.include(scene, source_library)
            version = project.commit(scene, base=0, message=args.message)
            response.update(project=str(project.directory), revision=version.number)
        if args.command == "build":
            library = AssetLibrary(args.assets or Path(args.scene).parent / "assets")
            result = Blender(args.blender, args.timeout, args.threads, library).build(
                scene, args.out, formats=args.formats
            )
            if args.archive:
                response["archive"] = str(result.pack())
            response.update(
                directory=str(result.directory),
                artifacts={k: str(v) for k, v in result.artifacts.items()},
            )
        print(json.dumps(response))
        return 0
    except ValidationError as exc:
        details = exc.errors(
            include_input=False, include_context=False, include_url=False
        )
        print(json.dumps({"error": "validation", "issues": details}), file=sys.stderr)
        return 2
    except (BuildError, OSError, ValueError, TypeError, sqlite3.Error) as exc:
        print(
            json.dumps({"error": type(exc).__name__, "message": str(exc)}),
            file=sys.stderr,
        )
        return 1
