"""The test suite: which server to start, which model to ask, and what each prompt should lead to.

A suite is one YAML file the user owns (see the design doc, "Prompt suite format"):

    server:
      command: ["python", "-m", "my_server"]
      env: { MY_SETTING: "x" }
    model: claude-opus-5-5
    effort: medium
    system_prompt_file: SKILL.md
    repeats: 5
    max_turns: 3
    stubs:                       # canned replies for setup tools; the model moves past them
      load_dataset: { file: stubs/load.json }
    cases:
      - id: dupes
        prompt: "Will importing customers.csv create duplicate contacts?"
        expect: [find_duplicates]
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from string import Template
from typing import Any

import yaml

from .diff import ToolDiff

NO_TOOL = "(no tool)"
EFFORTS = {"low", "medium", "high", "xhigh", "max"}


class SuiteError(ValueError):
    """The suite file is wrong; the message says where and how to fix it."""


@dataclass(frozen=True)
class StubReply:
    """A canned reply to a setup tool. `when` picks it by argument values; empty matches all."""

    text: str
    when: dict = field(default_factory=dict)

    def matches(self, args: dict) -> bool:
        return all(args.get(k) == v for k, v in self.when.items())

    def render(self, args: dict) -> str:
        """`$name` in the reply is replaced by that argument's value."""
        return Template(self.text).safe_substitute({k: str(v) for k, v in args.items()})


@dataclass
class Case:
    id: str
    prompt: str
    expect: frozenset[str] | None  # None means the model should call no tool
    args: dict[str, dict] = field(default_factory=dict)
    holdout: bool = False
    reviewed: bool = True
    stubs: dict[str, list[StubReply]] = field(default_factory=dict)

    @property
    def group(self) -> str:
        """The row this case is counted in: its expected tools, or "(no tool)"."""
        return NO_TOOL if self.expect is None else " or ".join(sorted(self.expect))

    def passes(self, picks: list[tuple[str, dict]]) -> bool:
        if self.expect is None:
            return not picks
        return any(name in self.expect and _contains(args, self.args.get(name, {}))
                   for name, args in picks)


@dataclass
class Suite:
    path: Path
    command: list[str]
    env: dict[str, str]
    model: str
    effort: str
    system_prompt: str | None
    repeats: int
    max_turns: int
    stubs: dict[str, list[StubReply]]
    cases: list[Case]
    max_repeats: int | None = None  # runs per case per side an unclear result may grow to
    server_name: str = "toolshift"  # what Claude Code calls the server: mcp__<name>__<tool>

    def stubs_for(self, case: Case) -> dict[str, list[StubReply]]:
        """Suite-wide stubs, with the case's own replies tried first."""
        merged = {name: list(replies) for name, replies in self.stubs.items()}
        for name, replies in case.stubs.items():
            merged[name] = list(replies) + merged.get(name, [])
        return merged


def _contains(actual: dict, wanted: dict) -> bool:
    return all(actual.get(k) == v for k, v in wanted.items())


def _fail(where: str, problem: str) -> SuiteError:
    return SuiteError(f"{where}: {problem}")


def _stub_replies(spec: Any, base: Path, where: str) -> list[StubReply]:
    items = spec if isinstance(spec, list) else [spec]
    replies = []
    for i, item in enumerate(items):
        here = f"{where}[{i}]" if isinstance(spec, list) else where
        if not isinstance(item, dict) or ("reply" in item) == ("file" in item):
            raise _fail(here, "give exactly one of `reply` or `file`.")
        if "file" in item:
            file = base / item["file"]
            if not file.is_file():
                raise _fail(here, f"stub file {file} not found.")
            text = file.read_text(encoding="utf-8")
        else:
            text = item["reply"] if isinstance(item["reply"], str) else json.dumps(item["reply"])
        when = item.get("when") or {}
        if not isinstance(when, dict):
            raise _fail(here, "`when` must map argument names to values.")
        replies.append(StubReply(text=text, when=when))
    return replies


def _stubs(spec: Any, base: Path, where: str) -> dict[str, list[StubReply]]:
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        raise _fail(where, "map each setup tool's name to its reply.")
    return {name: _stub_replies(s, base, f"{where}.{name}") for name, s in spec.items()}


def _expect(value: Any, where: str) -> frozenset[str] | None:
    if value == "none":
        return None
    if isinstance(value, str):
        return frozenset([value])
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return frozenset(value)
    raise _fail(where, "`expect` must be a tool name, a list of tool names, or `none`.")


def load(path: str | Path, server_only: bool = False) -> Suite:
    """Read a suite. `server_only` skips the cases and stubs, which a new suite may not have yet."""
    path = Path(path).resolve()
    base = path.parent
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise SuiteError(f"{path} is not valid YAML: {exc}") from exc

    if server_only:
        data = {"server": data.get("server")}

    server = data.get("server") or {}
    command = server.get("command")
    if isinstance(command, str):
        command = command.split()
    if not command:
        if server.get("url"):
            raise _fail("server", "HTTP servers are not supported yet; use `command`.")
        raise _fail("server", "give the `command` that starts the MCP server.")

    server_name = str(server.get("name", "toolshift"))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", server_name):
        raise _fail("server.name", "use letters, digits, - and _ only.")

    effort = str(data.get("effort", "medium"))
    if effort not in EFFORTS:
        raise _fail("effort", f"must be one of {', '.join(sorted(EFFORTS))}.")

    system_prompt = None
    if data.get("system_prompt_file"):
        file = base / data["system_prompt_file"]
        if not file.is_file():
            raise _fail("system_prompt_file", f"{file} not found.")
        system_prompt = re.sub(r"\A---.*?---\s*", "", file.read_text(encoding="utf-8"),
                               flags=re.DOTALL)  # drop a skill's frontmatter
    elif data.get("system_prompt"):
        system_prompt = str(data["system_prompt"])

    cases, seen = [], set()
    for i, raw in enumerate(data.get("cases") or []):
        where = f"cases[{i}]"
        if not isinstance(raw, dict) or not raw.get("id") or not raw.get("prompt"):
            raise _fail(where, "each case needs an `id` and a `prompt`.")
        if raw["id"] in seen:
            raise _fail(where, f"the id {raw['id']!r} is used twice.")
        seen.add(raw["id"])
        cases.append(Case(
            id=str(raw["id"]),
            prompt=str(raw["prompt"]),
            expect=_expect(raw.get("expect"), where),
            args=raw.get("args") or {},
            holdout=bool(raw.get("holdout", False)),
            reviewed=bool(raw.get("reviewed", True)),
            stubs=_stubs(raw.get("stubs"), base, f"{where}.stubs"),
        ))
    if not cases and not server_only:
        raise _fail("cases", "the suite has no cases.")

    return Suite(
        path=path,
        command=[str(c) for c in command],
        env={str(k): str(v) for k, v in (server.get("env") or {}).items()},
        model=str(data.get("model", "claude-opus-5-5")),
        effort=effort,
        system_prompt=system_prompt,
        repeats=int(data.get("repeats", 5)),
        max_turns=int(data.get("max_turns", 3)),
        max_repeats=int(data["max_repeats"]) if data.get("max_repeats") else None,
        stubs=_stubs(data.get("stubs"), base, "stubs"),
        cases=cases,
        server_name=server_name,
    )


def affected(suite: Suite, change: ToolDiff) -> list[Case]:
    """The cases a change could move.

    Adding or removing a tool, changing the server's instructions, or changing a setup tool
    everyone passes through can move any case, so all of them run. Otherwise only cases that expect a changed tool run. (Cases
    that expect another tool but where main picked a changed one are not found yet.)
    """
    if change.empty:
        return []
    stubbed = set(suite.stubs) | {name for c in suite.cases for name in c.stubs}
    if change.added or change.removed or change.instructions_changed or (change.touched & stubbed):
        return list(suite.cases)
    return [c for c in suite.cases if c.expect and c.expect & change.touched]
