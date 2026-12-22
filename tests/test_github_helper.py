"""The evaluate action's GitHub helper, with `gh` replaced by a recorder. No network."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "action" / "evaluate" / "github.py"


@pytest.fixture
def helper(monkeypatch):
    spec = importlib.util.spec_from_file_location("toolshift_github_helper", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, value in {"GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://github.com",
                        "GITHUB_RUN_ID": "7", "HEAD_SHA": "abc1234def"}.items():
        monkeypatch.setenv(name, value)
    module.calls = []

    def fake_gh(*args, data=None):
        module.calls.append((args, data))
        return module.replies.pop(0) if module.replies else ""

    module.replies = []
    monkeypatch.setattr(module, "gh", fake_gh)
    return module


def test_verify_accepts_only_the_pull_request_this_run_is_for(helper, tmp_path, capsys):
    pr = tmp_path / "pr.json"
    pr.write_text(json.dumps({"number": 12}))
    helper.replies = ["abc1234def\n"]
    helper.verify(str(pr))
    assert capsys.readouterr().out.strip() == "12"

    helper.replies = ["0000000999\n"]  # the PR moved on, or pr.json was forged
    with pytest.raises(SystemExit, match="stale or forged"):
        helper.verify(str(pr))

    for bad in ('{"number": "12; rm -rf /"}', '{"number": true}', '{"number": -1}', "not json"):
        pr.write_text(bad)
        with pytest.raises(SystemExit):
            helper.verify(str(pr))


def test_comment_is_edited_in_place_and_skipped_when_there_is_nothing_to_say(helper, tmp_path):
    report, results = tmp_path / "report.md", tmp_path / "results.json"
    report.write_text("### toolshift: 1 tool group changed behavior\n")
    results.write_text(json.dumps({"ran": True}))

    helper.replies = [""]  # no earlier comment
    helper.comment("12", str(report), str(results))
    (args, data) = helper.calls[-1]
    assert args[0] == "repos/o/r/issues/12/comments" and "POST" in args
    assert data["body"].startswith(helper.MARKER) and "/actions/runs/7" in data["body"]

    helper.replies = ["991\n"]  # our earlier comment
    helper.comment("12", str(report), str(results))
    assert helper.calls[-1][0][0] == "repos/o/r/issues/comments/991"

    results.write_text(json.dumps({"ran": False}))
    helper.calls.clear()
    helper.replies = [""]  # no tool changed, never commented: stay quiet
    helper.comment("12", str(report), str(results))
    assert len(helper.calls) == 1  # only the lookup


def test_status_names_the_check_and_links_the_run(helper):
    helper.status("failure", "Tool choice changed (fail-on: regression)")
    args, data = helper.calls[-1]
    assert args[0] == "repos/o/r/statuses/abc1234def"
    assert data["context"] == "toolshift" and data["state"] == "failure"
    assert data["target_url"] == "https://github.com/o/r/actions/runs/7"


def test_a_passing_status_mentions_the_comment_only_when_something_ran(helper, tmp_path):
    results = tmp_path / "results.json"
    for ran, words in ((True, "See the toolshift comment"), (False, "Nothing to test")):
        results.write_text(json.dumps({"ran": ran}))
        helper.passed(str(results))
        _, data = helper.calls[-1]
        assert data["state"] == "success" and data["description"].startswith(words)


def test_mains_results_come_only_from_earlier_runs_of_the_evaluate_workflow(helper, capsys,
                                                                             monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "30")
    helper.replies = ["555\n",                      # this run's workflow
                      "30\n29\n28\n",               # its runs, newest first: this one first
                      "toolshift-results\n",        # run 29 kept no main results
                      "toolshift-main-results\n"]   # run 28 did
    helper.cache_run()
    assert capsys.readouterr().out.strip() == "28"
    assert helper.calls[1][0][0].startswith("repos/o/r/actions/workflows/555/runs")

    helper.replies = ["555\n", "30\n", ""]  # the first run ever: nothing to reuse
    helper.cache_run()
    assert capsys.readouterr().out.strip() == ""


def test_mains_results_come_only_from_runs_of_the_default_branch(helper, capsys):
    helper.replies = ["55\n", "7\n6\n5\n", "toolshift-results\n", "toolshift-main-results\n"]
    helper.cache_run()
    assert capsys.readouterr().out.strip() == "5"  # skips this run and one with no such artifact
    listing = helper.calls[1][0][0]
    assert listing.startswith("repos/o/r/actions/workflows/55/runs?") and "event=workflow_run" in listing
