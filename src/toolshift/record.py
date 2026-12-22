"""Record setup tools' real replies, to use as stubs.

The calls file is a YAML list, run top to bottom in one server session, because later setup
calls often need earlier ones (profile a dataset only after loading it):

    - tool: load_dataset
      args: { path: examples/customers.csv }
      save: stubs/load_customers.json     # relative to the suite file, like a stub's `file`

This really runs the tools, unlike everything else in toolshift, so it is only ever started
by hand and refuses a tool that its server marks as destructive.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class Call:
    tool: str
    save: str
    args: dict = field(default_factory=dict)


@dataclass
class Reply:
    call: Call
    text: str = ""
    problem: str = ""  # why there is nothing to save


def load_calls(path: str | Path) -> list[Call]:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise ValueError(f"{path}: list the calls to record, each with `tool`, `args` and `save`.")
    calls = []
    for i, item in enumerate(data):
        if not isinstance(item, dict) or not item.get("tool") or not item.get("save"):
            raise ValueError(f"{path}: calls[{i}] needs a `tool` and a `save` file.")
        args = item.get("args") or {}
        if not isinstance(args, dict):
            raise ValueError(f"{path}: calls[{i}].args must map argument names to values.")
        calls.append(Call(str(item["tool"]), str(item["save"]), args))
    return calls


def has_home_path(text: str) -> bool:
    """Whether a reply gives away the user's home folder, however its slashes are written."""
    return Path.home().as_posix().lower() in re.sub(r"[\\/]+", "/", text).lower()


def _text(result: Any) -> str:
    parts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
    if not parts and result.structured_content is not None:
        parts = [json.dumps(result.structured_content, indent=2, ensure_ascii=False)]
    return "\n".join(parts)


async def record(client: Any, calls: list[Call]) -> list[Reply]:
    """Make each call on a connected client. Stops at the first problem: later calls may need it."""
    tools = {t.name: t for t in (await client.list_tools()).tools}
    replies = []
    for call in calls:
        reply = Reply(call)
        replies.append(reply)
        tool = tools.get(call.tool)
        if tool is None:
            reply.problem = "the server has no such tool"
            return replies
        hints = tool.model_dump(mode="json", by_alias=True).get("annotations") or {}
        if hints.get("destructiveHint"):
            reply.problem = ("the server marks it as destructive, so it was not called; "
                             "write this stub by hand")
            return replies
        result = await client.call_tool(call.tool, call.args)
        text = _text(result)
        if result.is_error:
            reply.problem = f"the tool returned an error: {text[:300]}"
        elif not text:
            reply.problem = "the reply has no text to save"
        if reply.problem:
            return replies
        reply.text = text.replace("$", "$$")  # a stub's `$name` is a placeholder; keep real $ signs
    return replies
