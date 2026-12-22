"""Snapshots: an MCP server's tool list as a model sees it, frozen to a JSON file.

A snapshot is what toolshift compares and what it sends to the model, so the job that
calls the model never has to start the server (and never runs code from a pull request).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

FORMAT = 1
# What a model can read when it picks a tool. Anything else on the tool is ignored.
FIELDS = ("name", "title", "description", "input_schema", "annotations")


def tool_dict(tool: Any) -> dict:
    """One tool from `tools/list`, reduced to the fields a model reads."""
    # by_alias: the protocol's own spelling (readOnlyHint), as the server sent it
    raw = tool if isinstance(tool, dict) else tool.model_dump(mode="json", by_alias=True,
                                                              exclude_none=True)
    if "inputSchema" in raw and "input_schema" not in raw:  # wire spelling
        raw = {**raw, "input_schema": raw["inputSchema"]}
    return {key: raw[key] for key in FIELDS if raw.get(key) not in (None, {}, "")}


def _hash(content: dict) -> str:
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def make(tools: list[Any], instructions: str | None = None) -> dict:
    """A snapshot from a list of tools, in a stable order with a hash of its content.

    `instructions` is the server's own guidance from its initialize reply. Clients such as
    Claude Code put it in the system prompt, so it shapes tool choice too.
    """
    items = sorted((tool_dict(t) for t in tools), key=lambda t: t["name"])
    content = {"instructions": instructions or "", "tools": items}
    return {"toolshift": FORMAT, "hash": _hash(content), **content}


def connect(command: list[str], env: dict[str, str] | None = None,
            cwd: str | Path | None = None) -> Any:
    """A client for a stdio MCP server; `async with` starts the server and stops it."""
    from mcp import Client, StdioServerParameters  # imported here so tests need no server

    return Client(StdioServerParameters(
        command=command[0],
        args=command[1:],
        env={**os.environ, **(env or {})},
        cwd=str(cwd) if cwd else None,
    ))


async def take(command: list[str], env: dict[str, str] | None = None,
               cwd: str | Path | None = None) -> dict:
    """Start a stdio MCP server, list its tools, and return a snapshot."""
    async with connect(command, env, cwd) as client:
        listed = await client.list_tools()
        instructions = client.instructions
    return make(listed.tools, instructions)


def write(path: str | Path, text: str) -> None:
    """Write an output file as UTF-8, creating its folder if needed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def save(snapshot: dict, path: str | Path) -> None:
    write(path, json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n")


def load(path: str | Path) -> dict:
    """Read a snapshot. Its hash is worked out again, never taken from the file.

    The file can come from a job that ran a pull request's code, and main's saved results are
    filed under this hash: a forged one would store fake results for later pull requests.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("toolshift") != FORMAT or not isinstance(data.get("tools"), list):
        raise ValueError(f"{path} is not a toolshift snapshot (format {FORMAT}).")
    data["hash"] = _hash({"instructions": data.get("instructions") or "", "tools": data["tools"]})
    return data


def system_prompt(snapshot: dict, base: str | None) -> str | None:
    """The suite's system prompt plus the server's instructions, as an MCP client sends them."""
    parts = [base] if base else []
    if snapshot.get("instructions"):
        parts.append("## Server instructions\n\n" + snapshot["instructions"])
    return "\n\n".join(parts) or None


def model_tools(snapshot: dict) -> list[dict]:
    """The tools in the shape the Claude Messages API takes."""
    return [{"name": t["name"], "description": t.get("description", ""),
             "input_schema": t.get("input_schema") or {"type": "object", "properties": {}}}
            for t in snapshot["tools"]]
