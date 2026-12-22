"""What the GitHub Action leans on: main's results reused, --fail-on, and an inert report."""

from __future__ import annotations

import json

from toolshift import cli, snapshot
from toolshift.report import safe

from test_toolshift import ScriptedModel, loads_then_picks, make_suite, tool


def deprecation_pr(tmp_path):
    """A suite of one case, and a PR that deprecates the tool the case expects."""
    suite = make_suite(tmp_path, ["{id: c, prompt: p, expect: [find_duplicates]}"])
    base = snapshot.make([tool("load_dataset"), tool("find_duplicates", "Finds duplicate rows.")])
    head = snapshot.make([tool("load_dataset"), tool("find_duplicates", "Deprecated.")])
    a, b = tmp_path / "main.json", tmp_path / "pr.json"
    snapshot.save(base, a)
    snapshot.save(head, b)

    def by_description(request):
        good = any(t["description"] == "Finds duplicate rows." for t in request["tools"])
        return loads_then_picks("find_duplicates" if good else "check_missing")(request)

    return suite.path, a, b, ScriptedModel(by_description)


def test_mains_side_is_reused_and_a_drop_fails_the_check(tmp_path, capsys, monkeypatch):
    config, a, b, llm = deprecation_pr(tmp_path)
    monkeypatch.setattr(cli, "_client", lambda: llm)
    cache, out = tmp_path / "cache" / "main.json", tmp_path / "results.json"
    argv = ["run", "--config", str(config), "--base", str(a), "--head", str(b),
            "--base-results", str(cache), "--fail-on", "regression", "--json", str(out)]

    assert cli.main(argv) == 1  # a real drop, and --fail-on regression
    first = len(llm.requests)
    assert json.loads(out.read_text())["failed"] is True
    capsys.readouterr()

    assert cli.main(argv) == 1
    printed = capsys.readouterr()
    assert len(llm.requests) - first == first // 2  # only the PR's side ran again
    assert "comes from the cache" in printed.err
    assert "5 from the main-branch cache" in printed.out
    assert "This check fails: --fail-on regression." in printed.out

    argv[argv.index("regression")] = "never"
    assert cli.main(argv) == 0  # same verdict, but advisory


def test_an_edited_case_is_not_served_from_the_cache(tmp_path, monkeypatch):
    config, a, b, llm = deprecation_pr(tmp_path)
    monkeypatch.setattr(cli, "_client", lambda: llm)
    cache = tmp_path / "main.json"
    argv = ["run", "--config", str(config), "--base", str(a), "--head", str(b),
            "--base-results", str(cache)]
    cli.main(argv)
    first = len(llm.requests)
    config.write_text(config.read_text().replace("prompt: p", "prompt: another wording"))
    cli.main(argv)
    assert len(llm.requests) - first == first  # both sides ran again


def test_text_a_pull_request_controls_cannot_format_the_comment():
    assert safe("check_references (description)") == "check_references (description)"
    assert safe("x | **PASS** [a](http://b) <img>") == (
        r"x \| \*\*PASS\*\* \[a\]\(http:" "\u200b" r"//b\) \<img\>")  # and the link stays dead
    assert safe("two\nlines") == "two lines"


def test_a_forged_snapshot_cannot_store_results_for_main(tmp_path, monkeypatch):
    config, a, b, llm = deprecation_pr(tmp_path)
    monkeypatch.setattr(cli, "_client", lambda: llm)
    real = json.loads(a.read_text(encoding="utf-8"))
    forged = json.loads(b.read_text(encoding="utf-8"))  # other tools, filed under main's hash
    forged["hash"] = real["hash"]
    fake = tmp_path / "forged.json"
    fake.write_text(json.dumps(forged), encoding="utf-8")
    cache = str(tmp_path / "cache.json")

    cli.main(["run", "--config", str(config), "--base", str(fake), "--head", str(a),
              "--base-results", cache])
    out = tmp_path / "results.json"
    cli.main(["run", "--config", str(config), "--base", str(a), "--head", str(b),
              "--base-results", cache, "--json", str(out)])
    main_side = json.loads(out.read_text(encoding="utf-8"))["base"]["c"]
    assert all(r["outcome"] == "pass" for r in main_side)  # main's own runs, not the forged ones
    assert snapshot.load(a)["hash"] == real["hash"]
