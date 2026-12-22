"""Tests for toolshift. No test calls a real model or starts a real server."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from toolshift import cli, report, snapshot, stats
from toolshift import suite as suite_mod
from toolshift.diff import diff
from toolshift.runner import ApiBackend, RunResult, run_cases, run_once

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "datalint" / "toolshift.yaml"


def tool(name, description="", **props):
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": props}}


# --- snapshots and diffs --------------------------------------------------------------

def test_snapshot_hash_ignores_order_and_reads_wire_spelling():
    a = snapshot.make([tool("b"), tool("a")])
    b = snapshot.make([{"name": "a", "description": "", "inputSchema": tool("a")["input_schema"]},
                       tool("b")])
    assert [t["name"] for t in a["tools"]] == ["a", "b"]
    assert a["hash"] == b["hash"]


def test_snapshot_hash_covers_server_instructions():
    assert snapshot.make([tool("a")], "Load first.")["hash"] != snapshot.make([tool("a")])["hash"]


def test_diff_names_what_changed():
    base = snapshot.make([tool("keep"), tool("old"), tool("edit", "Finds rows.")])
    head = snapshot.make([tool("keep"), tool("new"),
                          tool("edit", "Finds rows.", dataset={"type": "string"})], "New hint.")
    change = diff(base, head)
    assert change.added == ["new"] and change.removed == ["old"]
    assert change.changed == {"edit": ["parameters"]}
    assert change.instructions_changed
    assert diff(base, base).empty


# --- the suite file -------------------------------------------------------------------

def test_example_suite_loads():
    suite = suite_mod.load(EXAMPLE)
    assert len(suite.cases) == 12
    assert suite.system_prompt and not suite.system_prompt.startswith("---")
    by_id = {c.id: c for c in suite.cases}
    assert by_id["off-topic"].expect is None
    assert by_id["revenue-per-customer"].group == "check_keys or check_references"
    assert by_id["churn-training-ready"].holdout
    profile = suite.stubs_for(by_id["odd-order-amounts"])["profile_dataset"]
    assert '"orders"' in next(r for r in profile if r.matches({"dataset": "orders"})).text


def test_affected_cases(tmp_path):
    suite = suite_mod.load(EXAMPLE)
    base = snapshot.make([tool("find_outliers"), tool("detect_pii"), tool("profile_dataset")])

    only_outliers = diff(base, snapshot.make([tool("find_outliers", "Changed."), tool("detect_pii"),
                                              tool("profile_dataset")]))
    assert [c.id for c in suite_mod.affected(suite, only_outliers)] == ["odd-order-amounts", "churn-training-ready"]

    stubbed = diff(base, snapshot.make([tool("find_outliers"), tool("detect_pii"),
                                        tool("profile_dataset", "Changed.")]))
    assert len(suite_mod.affected(suite, stubbed)) == len(suite.cases)
    assert suite_mod.affected(suite, diff(base, base)) == []


def test_suite_errors_say_where(tmp_path):
    bad = tmp_path / "toolshift.yaml"
    bad.write_text("server: {command: [x]}\ncases:\n  - {id: a, prompt: hi, expect: 3}\n")
    with pytest.raises(suite_mod.SuiteError, match=r"cases\[0\]"):
        suite_mod.load(bad)


def test_stub_reply_fills_in_arguments():
    reply = suite_mod.StubReply('{"loaded": "$path"}', when={"path": "a.csv"})
    assert reply.matches({"path": "a.csv"}) and not reply.matches({"path": "b.csv"})
    assert reply.render({"path": "a.csv"}) == '{"loaded": "a.csv"}'


# --- statistics -----------------------------------------------------------------------

def test_wilson_interval():
    low, high = stats.wilson(0, 10)
    assert low == 0 and high == pytest.approx(0.2775, abs=1e-3)


def test_worked_example_from_the_design_doc_is_flagged():
    d, low, high = stats.newcombe(56, 60, 37, 60)
    assert d == pytest.approx(-0.3167, abs=1e-3)
    assert -0.47 < low < high < -0.15
    assert stats.verdict(d, low, high) == stats.CHANGED


def test_verdicts():
    assert stats.verdict(*stats.newcombe(48, 50, 48, 50)) == stats.NO_CHANGE
    # Too few runs to rule a change out: did the rates move at all?
    assert stats.verdict(*stats.newcombe(15, 15, 15, 15)) == stats.QUIET
    assert stats.verdict(*stats.newcombe(27, 30, 28, 30)) == stats.QUIET
    assert stats.verdict(*stats.newcombe(2, 5, 4, 5)) == stats.UNCLEAR
    # The deprecation note on datalint's check_references: real (the interval is about
    # -24 to -4 points) and 13 points measured, so it is a change.
    assert stats.verdict(*stats.newcombe(60, 60, 52, 60)) == stats.CHANGED


# --- the runner, with a scripted stand-in for the model ---------------------------------

def block(kind, **fields):
    return SimpleNamespace(type=kind, **fields)


def reply(*content, stop="tool_use"):
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=50,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(content=list(content), stop_reason=stop, usage=usage)


class ScriptedModel:
    """Answers each request with the next reply from `script(request)`."""

    def __init__(self, script):
        self.script, self.requests = script, []
        self.messages = self

    async def create(self, **request):
        self.requests.append(request)
        return self.script(request)


def loads_then_picks(pick, args=None):
    """Turn 1: the setup tool. Turn 2: the pick."""
    def script(request):
        if len(request["messages"]) == 1:
            return reply(block("tool_use", id="t1", name="load_dataset", input={"path": "customers.csv"}))
        return reply(block("tool_use", id="t2", name=pick, input=args or {}))
    return script


def make_suite(tmp_path, cases, max_turns=3):
    (tmp_path / "load.json").write_text('{"datasets": [{"dataset": "customers"}]}')
    lines = ["server: {command: [x]}", f"max_turns: {max_turns}",
             "stubs: {load_dataset: {file: load.json}}", "cases:"] + [f"  - {c}" for c in cases]
    path = tmp_path / "toolshift.yaml"
    path.write_text("\n".join(lines) + "\n")
    return suite_mod.load(path)


def run(llm, suite, case_id, snap=None):
    case = next(c for c in suite.cases if c.id == case_id)
    snap = snap or snapshot.make([tool("load_dataset"), tool("find_duplicates")])
    return asyncio.run(run_once(llm, suite, case, snapshot.model_tools(snap),
                                snapshot.system_prompt(snap, suite.system_prompt)))


def test_stubbed_setup_then_pick_passes(tmp_path):
    suite = make_suite(tmp_path, ["{id: d, prompt: dupes, expect: [find_duplicates]}"])
    llm = ScriptedModel(loads_then_picks("find_duplicates"))
    result = run(llm, suite, "d")
    assert result.outcome == "pass" and result.picks == ["find_duplicates"] and result.turns == 2
    stub_answer = llm.requests[1]["messages"][2]["content"][0]
    assert stub_answer["tool_use_id"] == "t1" and "customers" in stub_answer["content"]
    assert llm.requests[0]["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in llm.requests[0]


def test_wrong_pick_fails_and_arguments_are_checked(tmp_path):
    suite = make_suite(tmp_path, [
        "{id: d, prompt: dupes, expect: [find_duplicates]}",
        "{id: a, prompt: dupes, expect: [find_duplicates], args: {find_duplicates: {dataset: customers}}}",
    ])
    assert run(ScriptedModel(loads_then_picks("check_missing")), suite, "d").outcome == "fail"
    assert run(ScriptedModel(loads_then_picks("find_duplicates", {"dataset": "x"})), suite, "a").outcome == "fail"
    assert run(ScriptedModel(loads_then_picks("find_duplicates", {"dataset": "customers"})), suite, "a").outcome == "pass"


def test_no_tool_cases(tmp_path):
    suite = make_suite(tmp_path, ["{id: n, prompt: capital of France, expect: none}"])
    answer = ScriptedModel(lambda r: reply(block("text", text="Paris."), stop="end_turn"))
    assert run(answer, suite, "n").outcome == "pass"
    assert run(answer, suite, "n").said == "Paris."
    assert run(ScriptedModel(loads_then_picks("find_duplicates")), suite, "n").outcome == "fail"


def test_refusals_errors_and_turn_limit_are_reported_not_counted(tmp_path):
    suite = make_suite(tmp_path, ["{id: d, prompt: dupes, expect: [find_duplicates]}"], max_turns=2)
    refused = run(ScriptedModel(lambda r: reply(stop="refusal")), suite, "d")
    assert refused.outcome == "refusal" and not refused.counted

    def boom(request):
        raise RuntimeError("rate limited")
    failed = run(ScriptedModel(boom), suite, "d")
    assert failed.outcome == "error" and "rate limited" in failed.detail and not failed.counted

    looping = ScriptedModel(lambda r: reply(block("tool_use", id="t", name="load_dataset", input={})))
    stuck = run(looping, suite, "d")
    assert stuck.outcome == "fail" and "2 turns" in stuck.detail and len(looping.requests) == 2



def test_a_crashing_run_is_recorded_and_the_rest_still_run(tmp_path):
    suite = make_suite(tmp_path, ["{id: d, prompt: dupes, expect: [find_duplicates]}"])
    calls = []

    class Flaky:
        async def run(self, suite, case, snap):
            calls.append(1)
            if len(calls) == 2:
                raise PermissionError("folder in use")
            return RunResult(case=case.id, outcome="pass", picks=["find_duplicates"])

    results = asyncio.run(run_cases(Flaky(), suite, suite.cases, {}, repeats=3))["d"]
    assert [r.outcome for r in results].count("pass") == 2
    assert any(r.outcome == "error" and "folder in use" in r.detail for r in results)

def test_server_instructions_reach_the_system_prompt(tmp_path):
    suite = make_suite(tmp_path, ["{id: d, prompt: dupes, expect: [find_duplicates]}"])
    llm = ScriptedModel(loads_then_picks("find_duplicates"))
    run(llm, suite, "d", snapshot.make([tool("find_duplicates")], "Always load first."))
    assert "Always load first." in llm.requests[0]["system"]


# --- end to end, with the scripted model ------------------------------------------------

def test_a_reworded_tool_is_flagged_in_the_report(tmp_path):
    suite = make_suite(tmp_path, [f"{{id: c{i}, prompt: p{i}, expect: [find_duplicates]}}"
                                  for i in range(6)])
    base_snap = snapshot.make([tool("load_dataset"), tool("find_duplicates", "Finds duplicate rows.")])
    head_snap = snapshot.make([tool("load_dataset"), tool("find_duplicates", "Deprecated.")])

    def by_description(request):
        good = any(t["description"] == "Finds duplicate rows." for t in request["tools"])
        return loads_then_picks("find_duplicates" if good else "check_missing")(request)

    llm = ScriptedModel(by_description)
    base = asyncio.run(run_cases(ApiBackend(llm), suite, suite.cases, base_snap, repeats=5))
    head = asyncio.run(run_cases(ApiBackend(llm), suite, suite.cases, head_snap, repeats=5))
    rows = stats.compare(suite.cases, base, head)
    assert rows[0].verdict == stats.CHANGED and rows[0].base_k == 30 and rows[0].head_k == 0
    text = report.render(suite, diff(base_snap, head_snap), suite.cases, rows, base, head)
    assert "1 tool group changed behavior" in text
    assert "now picks check_missing 5/5" in text
    assert "find_duplicates (description)" in text
    out = tmp_path / "full.json"
    cli._finish(text, SimpleNamespace(out=None, json=str(out)),
                {"rows": [asdict(r) for r in rows]})
    assert json.loads(out.read_text())["rows"][0]["moves"][0]["head_picks"] == {"check_missing": 5}



def test_matching_rates_with_few_runs_read_as_no_sign_of_change(tmp_path):
    suite = make_suite(tmp_path, ["{id: c, prompt: p, expect: [find_duplicates]}"])
    snap = snapshot.make([tool("load_dataset"), tool("find_duplicates")])
    llm = ScriptedModel(loads_then_picks("find_duplicates"))
    base = asyncio.run(run_cases(ApiBackend(llm), suite, suite.cases, snap, repeats=5))
    head = asyncio.run(run_cases(ApiBackend(llm), suite, suite.cases, snap, repeats=5))
    rows = stats.compare(suite.cases, base, head)
    assert rows[0].verdict == stats.QUIET
    text = report.render(suite, None, suite.cases, rows, base, head)
    assert "no change in tool choice" in text
    assert "as much as ±43 pts for find_duplicates" in text


def test_a_missing_pick_shows_what_the_model_said(tmp_path):
    suite = make_suite(tmp_path, ["{id: d, prompt: dupes, expect: [find_duplicates]}",
                                  "{id: n, prompt: France, expect: none}"])
    silent = {"d": [RunResult("d", "fail", said="Ask @sam, see https://x.io or www.x.io <b>")],
              "n": [RunResult("n", "pass", said="Paris")]}
    picked = {"d": [RunResult("d", "pass", ["find_duplicates"])], "n": silent["n"]}
    text = report.render(suite, None, suite.cases, stats.compare(suite.cases, picked, silent),
                         picked, silent)
    assert "- d (main 0/1, this change 1/1): it said" in text and "Paris" not in text
    # model text is untrusted in a PR comment: no mention, link or tag may survive
    assert not any(live in text for live in ("@sam", "https://", "www.x", " <b>"))


def test_unreviewed_cases_give_no_verdict(tmp_path, monkeypatch, capsys):
    suite = make_suite(tmp_path, ["{id: d, prompt: p, expect: [find_duplicates], reviewed: false}"])
    snapshot.save(snapshot.make([tool("find_duplicates")]), tmp_path / "s.json")

    class Picks:
        async def run(self, suite, case, snap):
            return RunResult(case.id, "pass", ["find_duplicates"])
    monkeypatch.setattr(cli, "_backend", lambda args, suite: (Picks(), "test"))
    assert cli.main(["calibrate", "--config", str(suite.path), "--snapshot",
                     str(tmp_path / "s.json")]) == 0
    text = capsys.readouterr().out
    assert "no case counts yet" in text and "not measured" in text
    assert "Good:" not in text and "| Verdict |" not in text


def test_no_system_prompt_option_drops_the_suite_prompt(tmp_path):
    (tmp_path / "skill.md").write_text("---\nname: x\n---\nCall load first.")
    path = make_suite(tmp_path, ["{id: c, prompt: p, expect: none}"]).path
    path.write_text(path.read_text() + "system_prompt_file: skill.md\n")
    args = SimpleNamespace(config=str(path), no_system_prompt=False)
    assert cli._load(args).system_prompt == "Call load first."
    args.no_system_prompt = True
    assert cli._load(args).system_prompt is None


def test_a_trade_between_accepted_tools_is_reported(tmp_path):
    suite = make_suite(tmp_path, ["{id: rev, prompt: p, expect: [check_keys, check_references]}"])
    side = lambda keys, refs: {"rev": [RunResult("rev", "pass", picks=["check_keys"])] * keys
                               + [RunResult("rev", "pass", picks=["check_references"])] * refs}
    base, head = side(14, 16), side(29, 1)  # the deprecation note's revenue prompt
    rows = stats.compare(suite.cases, base, head)
    assert rows[0].verdict == stats.SHIFTED and rows[0].head_k == 30
    text = report.render(suite, None, suite.cases, rows, base, head)
    assert "1 tool group changed behavior" in text
    assert "- rev: check_keys 14/30 → 29/30, check_references 16/30 → 1/30" in text

    same = stats.compare(suite.cases, side(14, 16), side(16, 14))
    assert same[0].verdict == stats.QUIET and not same[0].shifts

def test_cli_diff_and_no_change_run_make_no_model_calls(tmp_path, capsys, monkeypatch):
    snap = snapshot.make([tool("find_duplicates")])
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    snapshot.save(snap, a)
    snapshot.save(snap, b)
    assert cli.main(["diff", str(a), str(b)]) == 0
    assert "No tool changed." in capsys.readouterr().out

    monkeypatch.setattr(cli, "_client", lambda: pytest.fail("the model must not be called"))
    assert cli.main(["run", "--config", str(EXAMPLE), "--base", str(a), "--head", str(b)]) == 0
    assert "no model calls were made" in capsys.readouterr().out


def test_cli_refuses_to_plan_past_max_runs(tmp_path, capsys, monkeypatch):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    snapshot.save(snapshot.make([tool("find_outliers")]), a)
    snapshot.save(snapshot.make([tool("find_outliers", "Changed.")]), b)
    monkeypatch.setattr(cli, "_client", lambda: pytest.fail("the model must not be called"))
    code = cli.main(["run", "--config", str(EXAMPLE), "--base", str(a), "--head", str(b),
                     "--max-runs", "5"])
    assert code == 2 and "nothing was run" in capsys.readouterr().err
