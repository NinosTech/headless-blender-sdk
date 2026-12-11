"""Run both sides of an actual MCP stdio connection, including multimodal responses."""

import asyncio
import base64
import os
import shutil
import sys

import pytest

from blender_sdk import catalog


@pytest.mark.blender
@pytest.mark.skipif(
    not shutil.which(os.environ.get("BLENDER_BIN", "blender")),
    reason="requires Blender",
)
def test_stdio_tools(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "blender_sdk", "serve", "--project", str(tmp_path)],
            env={"BLENDER_BIN": os.environ.get("BLENDER_BIN", "blender")},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = await client.list_tools()
            assert {t.name for t in tools.tools} == {t["name"] for t in catalog()}
            guide = (await client.call_tool("scene_guide", {})).structuredContent[
                "guide"
            ]
            created = await client.call_tool("scene_create", guide["create"])
            assert created.structuredContent["head"] == 1
            draft = await client.call_tool("scene_edit", guide["edit"])
            assert not draft.isError
            key = draft.structuredContent["revision"]
            view = {"size": 128, "samples": 2}
            result = await client.call_tool(
                "scene_preview", {"revision": key, "mask": True, "view": view}
            )
            assert [c.type for c in result.content] == ["text", "image", "image"]
            for block in result.content[1:]:
                assert block.mimeType == "image/png"
                assert base64.b64decode(block.data).startswith(b"\x89PNG")
            hit = await client.call_tool(
                "scene_pick", {"revision": key, "view": view, "x": 0.5, "y": 0.5}
            )
            assert hit.structuredContent["hit"]["name"] == "Piece"
            accept = await client.call_tool("scene_accept", {"base": 1, "draft": key})
            assert (
                accept.structuredContent["model_sha256"]
                == draft.structuredContent["model_sha256"]
            )
            stale = await client.call_tool("scene_edit", guide["edit"])
            assert stale.isError and stale.structuredContent["error"] == "conflict"
            bad = await client.call_tool("scene_pick", {"x": 2})
            assert bad.isError and bad.structuredContent["error"] == "validation"

    asyncio.run(asyncio.wait_for(exercise(), timeout=60))
