"""Tests for `record` and `check`, the commands that help write a suite."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from toolshift import cli, record, snapshot
from toolshift import suite as suite_mod
from toolshift.check import check

SERVER = '''
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
server = MCPServer("demo")
opened = []

@server.tool()
def open_box(name: str) -> str:
    """Open a box."""
    opened.append(name)
    return f"{name} holds $5"

@server.tool()
def list_open() -> str:
    """List open boxes."""
    if not opened:
        raise ValueError("nothing is open")
    return ",".join(opened)

@server.tool(annotations=ToolAnnotations(destructiveHint=True))
def burn_box(name: str) -> str:
    """Burn a box."""
    raise SystemExit("burned")

server.run()
'''


@pytest.fixture
def project(tmp_path):
    (tmp_path / "server.py").write_text(SERVER, encoding="utf-8")
    config = tmp_path / "toolshift.yaml"
    config.write_text(f"server:\n  command: ['{sys.executable}', 'server.py']\n", encoding="utf-8")
    return tmp_path


def _record(project, calls):
    (project / "calls.yaml").write_text(calls, encoding="utf-8")
    return cli.main(["record", "--config", str(project / "toolshift.yaml"),
                     "--calls", str(project / "calls.yaml")])


def test_record_keeps_one_session_and_real_dollar_signs(project):
    assert _record(project, "- {tool: open_box, args: {name: a}, save: stubs/open.json}\n"
                            "- {tool: list_open, save: stubs/list.json}\n") == 0
    assert (project / "stubs/list.json").read_text(encoding="utf-8") == "a"
    text = (project / "stubs/open.json").read_text(encoding="utf-8")
    assert suite_mod.StubReply(text).render({"5": "x"}) == "a holds $5"


@pytest.mark.parametrize("call, why", [
    ("{tool: list_open, save: x.json}", "returned an error"),
    ("{tool: burn_box, args: {name: a}, save: x.json}", "destructive"),
    ("{tool: nope, save: x.json}", "no such tool"),
])
def test_record_saves_nothing_when_a_call_fails(project, capsys, call, why):
    assert _record(project, f"- {call}\n") == 1
    assert why in capsys.readouterr().err
    assert not (project / "x.json").exists()


def test_record_runs_when_the_suite_already_names_the_missing_stubs(project):
    with (project / "toolshift.yaml").open("a", encoding="utf-8") as config:
        config.write("stubs: { open_box: { file: open.json } }\n")
    assert _record(project, "- {tool: open_box, args: {name: a}, save: open.json}\n") == 0


def test_record_warns_about_your_home_folder(project, capsys):
    assert _record(project, "- {tool: open_box, args: {name: a}, save: x.json}\n") == 0
    assert "home folder" not in capsys.readouterr().err
    home = json.dumps({"path": str(Path.home() / "data.csv")})  # JSON doubles the backslashes
    (project / "calls.yaml").write_text(
        json.dumps([{"tool": "open_box", "args": {"name": home}, "save": "x.json"}]),
        encoding="utf-8")
    assert cli.main(["record", "--config", str(project / "toolshift.yaml"),
                     "--calls", str(project / "calls.yaml")]) == 0
    assert "home folder" in capsys.readouterr().err


def test_record_rejects_a_bad_calls_file(tmp_path):
    bad = tmp_path / "calls.yaml"
    bad.write_text("- {tool: a}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"calls\[0\]"):
        record.load_calls(bad)


def test_snapshot_works_before_there_are_cases(project):
    out = project / ".toolshift" / "main.json"  # the folder does not exist yet
    assert cli.main(["snapshot", "--config", str(project / "toolshift.yaml"),
                     "--out", str(out)]) == 0
    assert len(snapshot.load(out)["tools"]) == 3


def test_check_finds_cases_that_cannot_pass(tmp_path):
    snap = snapshot.make([{"name": n, "input_schema": {"properties": {"path": {}}}}
                          for n in ("load_file", "find_dupes", "detect_pii")])
    config = tmp_path / "toolshift.yaml"
    config.write_text("""
server: { command: x }
stubs: { load_file: { reply: ok, when: { file: a } } }
cases:
  - { id: typo, prompt: "Any repeats?", expect: find_dups }
  - { id: stubbed, prompt: Open it, expect: load_file }
  - { id: leaky, prompt: "Find dupes, please", expect: find_dupes, reviewed: false }
""", encoding="utf-8")
    errors, warnings = check(suite_mod.load(config), snap)
    assert [e.split(":")[0] for e in errors] == ["suite", "typo", "stubbed"]
    text = "\n".join(warnings)
    assert "leaky: the prompt contains the tool name find_dupes" in text
    assert "no case expects detect_pii" in text and "load_file" not in text
    assert "no case expects `none`" in text and "1 of 3 cases are not reviewed" in text


def test_the_helpdesk_example_matches_its_server():
    folder = Path(__file__).resolve().parents[1] / "examples" / "helpdesk"
    suite = suite_mod.load(folder / "toolshift.yaml")
    calls = record.load_calls(folder / "stubs" / "calls.yaml")

    async def job():
        async with snapshot.connect([sys.executable, "helpdesk_server.py"], cwd=folder) as client:
            return (snapshot.make((await client.list_tools()).tools),
                    await record.record(client, calls))
    snap, replies = asyncio.run(job())
    assert check(suite, snap)[0] == []
    assert [r.problem for r in replies] == ["", "", ""]
    for reply in replies:  # the committed stubs say what the server says; mcp 2.4 spaces JSON differently
        saved = (folder / reply.call.save).read_text(encoding="utf-8")
        assert json.loads(saved) == json.loads(reply.text)


def test_check_passes_the_example_suite():
    from test_toolshift import EXAMPLE
    suite = suite_mod.load(EXAMPLE)
    names = {n for c in suite.cases for n in (c.expect or ())} | {"load_dataset", "profile_dataset"}
    snap = snapshot.make([{"name": n, "input_schema": {"properties": {"dataset": {}}}} for n in names])
    assert check(suite, snap)[0] == []
