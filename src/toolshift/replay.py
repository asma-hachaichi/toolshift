"""A stand-in MCP server that serves a snapshot's tools and never runs any of them.

Claude Code needs a real MCP server to talk to. Pointing it at the user's server would run
that server's code (and, in CI, a pull request's code next to the credentials), so toolshift
starts this instead: the same tool list and instructions as the snapshot, canned replies for
the setup tools, and a "recorded" note for anything else.

    python -m toolshift.replay spec.json

`spec.json` = {"tools": [...snapshot tools...], "instructions": "...",
               "stubs": {"tool": [{"text": "...", "when": {...}}]}}
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .runner import stub_reply
from .suite import StubReply

RECORDED = '{"note": "toolshift recorded this call; the tool did not run."}'


def build(spec: dict) -> Server:
    tools = [
        types.Tool(
            name=t["name"],
            title=t.get("title"),
            description=t.get("description"),
            inputSchema=t.get("input_schema") or {"type": "object", "properties": {}},
            annotations=(types.ToolAnnotations.model_validate(t["annotations"])
                         if t.get("annotations") else None),
        )
        for t in spec["tools"]
    ]
    stubs = {name: [StubReply(r["text"], r.get("when") or {}) for r in replies]
             for name, replies in (spec.get("stubs") or {}).items()}

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx, params) -> types.CallToolResult:
        args = dict(params.arguments or {})
        if params.name in stubs:
            text, is_error = stub_reply(stubs[params.name], args)
        else:
            text, is_error = RECORDED, False
        return types.CallToolResult(content=[types.TextContent(text=text)], isError=is_error)

    return Server("toolshift-replay", instructions=spec.get("instructions") or None,
                  on_list_tools=list_tools, on_call_tool=call_tool)


async def serve(path: str | Path) -> None:
    server = build(json.loads(Path(path).read_text(encoding="utf-8")))
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(serve(sys.argv[1]))
