# Changelog

## Unreleased

- The Action's status no longer says "See the toolshift comment" when no questions were run and
  there is no comment. It says there was nothing to test.

## 0.4.1

- On PyPI: `pip install toolshift`. No change in how it works.

## 0.4.0

- `toolshift run` adds runs by itself where a result is unclear: a group that moved but could
  still be noise gets 2 and then 4 times its runs, within `--max-runs`. Other groups cost
  nothing extra. `max_repeats` in the suite, or `--max-repeats`, limits it or turns it off.
- To keep those second looks from raising false alarms, such runs are judged with a 98.4%
  interval instead of 95%. A group with no real change is flagged at most about 4% of the time
  (about 6% before). With 5 runs a side to start from, a drop from 98% to 60% is now caught 73%
  of the time instead of 29%.
- Main's saved results no longer depend on `repeats`, and include the extra runs.
- A move of exactly 10 points, such as 10/10 to 9/10, is no longer lost to rounding.

## 0.3.1

- Security fix: a pull request could store fake results for main, which later pull requests
  were then compared with. toolshift trusted the hash written in an uploaded snapshot; it now
  works the hash out from the tools themselves. It also trusted any run of the evaluate
  workflow, even one started from a pull request's edited copy; it now accepts only runs GitHub
  started from the default branch. Affects the GitHub Action in 0.2.0 and 0.3.0.

## 0.3.0

An AI assistant can now draft your test cases, and there is a demo to try toolshift on.

- A skill, `skills/toolshift-cases`, that has an AI assistant draft a server's test cases for
  you to review.
- `examples/helpdesk`: a demo server with overlapping tools, where shortening one description
  takes a tool from 30 of 30 right picks to 0 of 30.
- `toolshift record` saves setup tools' real replies as stub files, from a short list of calls.
- `toolshift check` finds cases that can never pass, tools no case covers, and prompts that
  give the tool's name away, without calling a model.
- `toolshift snapshot` works on a suite that has no cases yet, and output folders are created.
- `toolshift diff` and the README warn about a trap: an installed copy of your server can load
  for both sides, so a real change shows as none.
- When the model picks no tool where one was expected, the report quotes what it said instead.
- A run where every case is a holdout or unreviewed now says it reached no verdict. It used to
  say "no change in tool choice", and `calibrate` called the suite quiet enough to trust.
- Web links and @names in text from a pull request can no longer go live in the comment.

## 0.2.0

A GitHub Action: toolshift now comments on each pull request that changes a tool.

- Two workflows, so the job that runs a pull request's code never holds the model
  credential: `action/snapshot` saves the tool lists of the PR and its base with no secrets,
  and `action/evaluate` runs from the default branch, asks the model and comments. Pull
  requests from forks work the same way.
- The evaluate job checks that the uploaded files belong to the pull request it was started
  for, and reads the suite only from the default branch, so a pull request cannot raise
  `repeats`, switch models or change its own cases.
- One comment per pull request, edited in place on each push, and a `toolshift` commit
  status. `fail-on` (`never`, `regression`, `any-change`) decides when the status fails.
- Works with an API key or with `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`, which
  runs headless Claude Code on your Claude plan.
- Main's side is reused between pull requests (`--base-results`), keyed by everything that
  could change it. It travels as an artifact, because GitHub gives pull-request workflows a
  read-only cache.
- Tool names and descriptions from a pull request are escaped in the comment.
- A server that will not start gets one clear sentence instead of a traceback.
- `examples/workflows` holds the two files to copy; toolshift checks its own pull requests
  with `examples/selftest`.

Tested on a toolshift pull request: a planted deprecation note was flagged, the comment was
edited in place, and the next run reused main's results (10 model runs instead of 20).

## 0.1.0

The first version: a command-line tool you run locally. It shows whether a change to an
MCP server's tools changes which tool a model picks, with a margin of error.

- `snapshot` saves a server's tool list and its instructions; `diff` says which tools changed.
- `run` asks the same prompts against both versions and gives each tool group a verdict:
  Changed, Shifted between tools, Not enough data, No sign of change or No real change.
- `calibrate` runs one version against itself, to show how much the suite flags from noise.
- Two ways to call the model: the Claude API with a key, or headless Claude Code on your
  own Claude login, through a stand-in server so your real server never runs.
- Setup tools get canned replies, holdout and unreviewed cases are reported apart, and a
  run cap stops it from overspending.

Tried on datalint-mcp with Claude Opus 5.5: the noise check flagged nothing in 120 runs,
and a planted "Deprecated: use check_keys instead" note on `check_references` was flagged
in 180 (right picks 60/60 to 52/60, and one prompt traded `check_references` 16/30 for 1/30).
