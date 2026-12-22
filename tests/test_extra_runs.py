"""Extra runs for unclear results: who gets them, when they stop, and how often they mislead."""

from __future__ import annotations

import json
from math import comb

import pytest

from toolshift import cli, snapshot, stats
from toolshift.runner import RunResult

from test_toolshift import make_suite, tool

GOOD, BAD = "Finds duplicate rows.", "Finds rows."


class Scripted:
    """Main always passes. On the change, `dupes` passes as `pattern` says; `pii` always does."""

    def __init__(self, pattern):
        self.pattern, self.calls = pattern, []

    async def run(self, suite, case, snap):
        changed = any(t.get("description") == BAD for t in snap["tools"])
        nth = self.calls.count((case.id, changed))
        self.calls.append((case.id, changed))
        ok = not changed or case.id != "dupes" or self.pattern[nth % len(self.pattern)] == "1"
        return RunResult(case.id, "pass" if ok else "fail", ["x"])

    def count(self, case, changed):
        return self.calls.count((case, changed))


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    suite = make_suite(tmp_path, ["{id: dupes, prompt: p, expect: [find_duplicates]}",
                                  "{id: pii, prompt: q, expect: [detect_pii]}",
                                  "{id: draft, prompt: r, expect: [find_duplicates], reviewed: false}"])
    for name, text in (("main", GOOD), ("pr", BAD)):
        snapshot.save(snapshot.make([tool("load_dataset"), tool("detect_pii"),
                                     tool("find_duplicates", text)]), tmp_path / f"{name}.json")

    def go(pattern, *extra):
        backend = Scripted(pattern)
        monkeypatch.setattr(cli, "_backend", lambda args, suite: (backend, "test"))
        code = cli.main(["run", "--all", "--config", str(suite.path), "--base",
                         str(tmp_path / "main.json"), "--head", str(tmp_path / "pr.json"),
                         "--json", str(tmp_path / "out.json"), *extra])
        printed = capsys.readouterr()
        rows = ({r["group"]: r for r in json.loads((tmp_path / "out.json").read_text())["rows"]}
                if code != 2 else {})
        return backend, rows, printed
    go.cache = str(tmp_path / "cache.json")
    return go


def test_only_the_unclear_group_gets_more_runs_until_it_is_clear(run):
    backend, rows, printed = run("10101")  # 3 of 5, the real miss this was built for
    assert rows["find_duplicates"]["verdict"] == stats.CHANGED
    assert backend.count("dupes", True) == backend.count("dupes", False) == 20
    assert backend.count("pii", True) == 5       # clear from the start
    assert backend.count("draft", True) == 5     # does not count, so more runs settle nothing
    assert "up to 20 per prompt and side, instead of 5" in printed.out
    assert "Adding 10 runs" in printed.err and "Adding 20 runs" in printed.err


def test_clear_results_cost_nothing_extra(run):
    for pattern in ("0", "1"):
        backend, _, printed = run(pattern)
        assert len(backend.calls) == 3 * 5 * 2 and "extra runs" not in printed.out


def test_max_runs_also_limits_the_extra_runs(run):
    backend, rows, printed = run("10101", "--max-runs", "45")  # 30, then 10; 20 more is too many
    assert len(backend.calls) == 40 and rows["find_duplicates"]["verdict"] == stats.UNCLEAR
    assert "up to 45 if results are unclear" in printed.err
    assert "More would have passed the limit of 45 model runs" in printed.out


def test_extra_runs_can_be_turned_off_but_not_past_what_the_rule_allows(run):
    backend, _, _ = run("10101", "--max-repeats", "5")
    assert len(backend.calls) == 30
    backend, _, printed = run("10101", "--max-repeats", "21")
    assert not backend.calls and "at most 4 times" in printed.err


def test_mains_extra_runs_are_saved_and_reused(run):
    run("10101", "--base-results", run.cache)
    backend, rows, _ = run("10101", "--base-results", run.cache)
    assert backend.count("dupes", False) == 0 and backend.count("dupes", True) == 20
    backend, rows, _ = run("1", "--base-results", run.cache)
    assert rows["find_duplicates"]["base_n"] == 5  # 20 are saved; both sides are judged on 5


def test_runs_that_all_failed_are_not_called_unclear(tmp_path):
    suite = make_suite(tmp_path, ["{id: d, prompt: p, expect: [find_duplicates]}"])
    broken = {"d": [RunResult("d", "error")] * 5}
    assert stats.need_more(suite.cases, stats.compare(suite.cases, broken, broken)) == []


def test_ten_points_counts_as_ten_points():
    assert stats.verdict(*stats.newcombe(10, 10, 9, 10)) == stats.UNCLEAR


def _false_alarm(p, start):
    """The exact chance that a group with the same true rate on both sides ends up flagged."""
    def pmf(n):
        return [comb(n, k) * p**k * (1 - p)**(n - k) for k in range(n + 1)]
    states, flagged, n = {(0, 0): 1.0}, 0.0, 0
    for size in (start, 2 * start, 4 * start):
        step, after = pmf(size - n), {}
        for (a, b), w in states.items():
            for i, x in enumerate(step):
                for j, y in enumerate(step):
                    after[a + i, b + j] = after.get((a + i, b + j), 0.0) + w * x * y
        states, n = {}, size
        for (a, b), w in after.items():
            verdict = stats.verdict(*stats.newcombe(a, n, b, n, stats.Z_GROWING))
            flagged += w * (verdict == stats.CHANGED)
            if verdict == stats.UNCLEAR:
                states[a, b] = w
    return flagged


@pytest.mark.parametrize("p", [0.5, 0.8, 0.9, 0.98])
def test_looking_again_does_not_raise_false_alarms(p):
    assert _false_alarm(p, 5) < 0.045
