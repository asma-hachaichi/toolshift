"""Tests for the Claude Code backend and its stand-in server. No test starts Claude Code."""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace

from toolshift import snapshot
from toolshift import suite as suite_mod
from toolshift.claude_code import ClaudeCodeBackend
from toolshift.replay import RECORDED

TOOLS = [
    {"name": "load_dataset", "description": "Load a file.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "find_duplicates", "description": "Find duplicate rows.",
     "input_schema": {"type": "object", "properties": {"dataset": {"type": "string"}}}},
]


def write_spec(tmp_path, stubs=None):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tools": TOOLS, "instructions": "Load first.",
                                "stubs": stubs or {}}))
    return spec


def test_stand_in_server_shows_exactly_the_snapshot(tmp_path):
    original = snapshot.make(TOOLS, "Load first.")
    served = asyncio.run(snapshot.take([sys.executable, "-m", "toolshift.replay",
                                        str(write_spec(tmp_path))]))
    assert served["hash"] == original["hash"]


def test_stand_in_server_answers_stubs_and_runs_nothing(tmp_path):
    from mcp import Client, StdioServerParameters

    spec = write_spec(tmp_path, {"load_dataset": [{"text": '{"loaded": "$path"}', "when": {}}]})
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "toolshift.replay", str(spec)])

    async def calls():
        async with Client(params) as client:
            stub = await client.call_tool("load_dataset", {"path": "a.csv"})
            other = await client.call_tool("find_duplicates", {"dataset": "a"})
            return stub.content[0].text, other.content[0].text

    assert asyncio.run(calls()) == ('{"loaded": "a.csv"}', RECORDED)


# --- reading Claude Code's event stream -------------------------------------------------

def events(*items):
    async def lines():
        for item in items:
            yield (json.dumps(item) + "\n").encode()
    return SimpleNamespace(stdout=lines())


def init(status="connected"):
    return {"type": "system", "subtype": "init", "mcp_servers": [{"name": "datalint", "status": status}]}


def call(message_id, tool, **args):
    return {"type": "assistant", "message": {"id": message_id, "content": [
        {"type": "tool_use", "id": f"t-{tool}", "name": f"mcp__datalint__{tool}", "input": args}]}}


def tool_result():
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x"}]}}


def result(error=False):
    return {"type": "result", "subtype": "error_during_execution" if error else "success",
            "is_error": error, "result": "done",
            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 900}}


def watch(tmp_path, stream, expect="[find_duplicates]", max_turns=3):
    (tmp_path / "load.json").write_text("{}")
    (tmp_path / "toolshift.yaml").write_text(
        f"server: {{name: datalint, command: [x]}}\nmax_turns: {max_turns}\n"
        "stubs: {load_dataset: {file: load.json}}\n"
        f"cases:\n  - {{id: c, prompt: p, expect: {expect}}}\n")
    suite = suite_mod.load(tmp_path / "toolshift.yaml")
    backend = ClaudeCodeBackend.__new__(ClaudeCodeBackend)
    backend.server_name = "datalint"
    run = SimpleNamespace(outcome="fail", detail="", turns=0, picks=[], input_tokens=0,
                          output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)
    finished = asyncio.run(backend._watch(stream, suite, suite.cases[0], {"load_dataset"}, run))
    return finished, run


def test_the_first_non_setup_call_is_the_pick_and_ends_the_session(tmp_path):
    stream = events(init(), call("m1", "load_dataset", path="a.csv"), tool_result(),
                    call("m2", "find_duplicates", dataset="a"), tool_result(),
                    call("m3", "check_missing"), result())
    finished, run = watch(tmp_path, stream)
    assert finished and run.outcome == "pass" and run.picks == ["find_duplicates"]
    assert run.turns == 2  # stopped before reading m3


def test_wrong_pick_and_parallel_calls_in_one_message(tmp_path):
    both = {"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "tool_use", "name": "mcp__datalint__check_missing", "input": {}},
        {"type": "tool_use", "name": "mcp__datalint__find_duplicates", "input": {}}]}}
    _, run = watch(tmp_path, events(init(), both, result()))
    assert run.outcome == "pass" and run.picks == ["check_missing", "find_duplicates"]

    _, run = watch(tmp_path, events(init(), call("m1", "check_missing"), result()))
    assert run.outcome == "fail" and run.picks == ["check_missing"]


def test_answer_without_tools_and_turn_limit(tmp_path):
    answer = {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "Paris"}]}}
    _, run = watch(tmp_path, events(init(), answer, result()), expect="none")
    assert run.outcome == "pass" and run.input_tokens == 10 and run.cache_read_tokens == 900
    assert run.said == "done"  # the session's final answer

    loops = [call(f"m{i}", "load_dataset") for i in range(5)]
    finished, run = watch(tmp_path, events(init(), *loops), max_turns=2)
    assert finished and run.outcome == "fail" and "2 turns" in run.detail


def test_problems_are_errors_not_wrong_picks(tmp_path):
    _, run = watch(tmp_path, events(init("failed"), call("m1", "find_duplicates")))
    assert run.outcome == "error" and "did not connect" in run.detail

    _, run = watch(tmp_path, events(init(), result(error=True)))
    assert run.outcome == "error"

    finished, _ = watch(tmp_path, events(init()))
    assert not finished  # no result at all: the caller reports Claude Code's stderr
