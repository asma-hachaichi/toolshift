# toolshift

**See whether a pull request changes which MCP tools a model picks, before you merge it.**

An agent picks a tool by reading its name, description and parameters. Rewording any of these
can quietly change what the model does, while the code compiles and the tests pass. toolshift
runs the same prompts against your server's tools on the main branch and on your change, and
tells you which tools now get picked more or less often, with a margin of error.

> Status: v0.4: the command-line tool, a GitHub Action that comments on pull requests, and a
> skill that drafts the test cases.

## What it catches

On a small [helpdesk server](https://github.com/asma-hachaichi/toolshift/tree/main/examples/helpdesk), we shortened one tool's description from
"Close a ticket and email the customer the resolution." to "Close a ticket." No behavior
changed, so ordinary tests would still pass. Claude stopped picking the tool:

| Expected tool | Main | This change | Change | Verdict |
| --- | --- | --- | --- | --- |
| close_ticket | 100% (30/30) | 0% (0/30) | -100 ±23 pts | Changed |

It wrote to the customer with another tool first instead. The [example](https://github.com/asma-hachaichi/toolshift/tree/main/examples/helpdesk)
shows how to repeat this. It is a strong case, chosen because the tools overlap: where a
tool's name already says it all, the same kind of edit often changes little.

**On a real pull request:** [datalint](https://github.com/asma-hachaichi/datalint-mcp), a server
that audits data files, runs toolshift on every pull request. To test it, we marked its
`find_outliers` tool as deprecated on purpose. Every unit test passed, but asked "Are there any
suspicious order amounts?", Claude went from picking the right tool 5 times out of 5 to never.
[See the comment toolshift left](https://github.com/asma-hachaichi/datalint-mcp/pull/10#issuecomment-7950170657).

## How it works

1. **Snapshot** each version of your server's tool list. This is the only step that starts
   your server.
2. **Diff** the two snapshots. If no tool changed, nothing else runs.
3. **Run** each affected prompt several times per side. Tools are never executed: setup tools
   you list under `stubs` get a canned reply so the model moves past them, and the first call
   to any other tool is recorded as the model's pick.
4. **Compare** pass rates per expected tool. A change is flagged only when the measured move is
   at least 10 points and the interval around it leaves out zero.
5. **Run more where it is unclear.** A group that moved but could still be noise gets twice the
   runs, then twice again (5, 10, 20 per prompt and side). Clear results cost nothing extra.
   Looking more than once would raise false alarms, so the interval is wider (98.4%): a tool
   group that did not really change is flagged at most about 4% of the time.

   Each tool group gets one of five verdicts:

   | Verdict | Means |
   | --- | --- |
   | Changed | The pick rate moved by 10 points or more, and it is not noise. |
   | Shifted between tools | Still passing, but where a prompt accepts several tools, the model now favors a different one. |
   | Not enough data | The rate moved by 10 points or more, but it could still be noise, even after the extra runs. |
   | No sign of change | The rate moved less than 10 points, with too few runs to rule out a move as big as the margin shown. |
   | No real change | Any move is surely under 10 points. Needs 53 runs per side or more. |

## Quick start

```shell
pip install toolshift

# In your server's repo: snapshot main (from a second checkout) and your working copy
git worktree add ../myserver-main main
toolshift snapshot --config toolshift.yaml --server-dir ../myserver-main --out main.json
toolshift snapshot --config toolshift.yaml --out pr.json

toolshift diff main.json pr.json          # free: which tools changed
toolshift calibrate --config toolshift.yaml --snapshot main.json   # noise floor, calls the model
toolshift run --config toolshift.yaml --base main.json --head pr.json
```

Check that each side runs its own code. If your server is installed in the environment (with
`pip install -e .`, say), `python -m my_server` can load that installed copy from both folders,
and every comparison then says "no tool changed". Setting `env: { PYTHONPATH: src }` in the
suite makes each checkout load its own `src` folder.

`run` and `calibrate` print how many model runs they plan and refuse to go over `--max-runs`
(400 by default), extra runs included. `--max-repeats` sets how far an unclear group may grow, up
to 4 times the repeats; set it to the repeats to turn extra runs off. `--out report.md` also saves the report as UTF-8, which is the clean way to
keep it from Windows PowerShell 5.1. `--no-system-prompt` leaves out the suite's system prompt,
to see how much of the tool choice comes from it rather than from the tools.

## Let an AI assistant draft the cases

[`skills/toolshift-cases`](https://github.com/asma-hachaichi/toolshift/blob/main/skills/toolshift-cases/SKILL.md) is a skill that writes a first
suite for your server: it reads the tools, finds the ones a model could mix up, records the
setup tools' replies, drafts the questions and shows them to you for approval. In Claude Code,
copy the folder into `~/.claude/skills/` and ask for "toolshift test cases for my MCP server".
It is one plain Markdown file, so you can also hand it to another coding assistant.

Drafted cases carry `reviewed: false`. toolshift runs them but leaves them out of its verdicts
until you agree with the expected tool and remove the flag. Use the skill for a new suite or a
new tool, not to rewrite cases after a description changes: questions fitted to the new wording
would hide the very thing you are testing for.

It uses two commands you can also run yourself. Neither calls a model:

```shell
toolshift record --config toolshift.yaml --calls stubs/calls.yaml        # save setup tools' real replies
toolshift check --config toolshift.yaml --snapshot main.json   # typos, impossible cases, gaps
```

`record` is the only command that runs your tools. It refuses any the server marks as
destructive; point it at sample data all the same.

## Two ways to call the model

| `--backend` | Needs | Good for |
| --- | --- | --- |
| `api` (default) | `ANTHROPIC_API_KEY` or an `ant auth login` profile | CI, speed, exact control of model and effort |
| `claude-code` | Claude Code installed and logged in | Local runs with no API key; seeing tools the way Claude Code users see them |

With `claude-code`, each run is a headless `claude -p` session. It connects to a stand-in
MCP server that serves the snapshot's exact tools and instructions, so your real server never
runs. toolshift stops each session as soon as the model makes its pick. Runs count against
your Claude plan's usage, take a few seconds each, and can shift when Claude Code updates, so
the report names the Claude Code version. Never compare results from the two backends with
each other: both sides of one run always use the same backend.

Set `server.name` in the suite to the name your users install the server under, so Claude
Code shows the tools as `mcp__<name>__<tool>`, the way they see them.

## On every pull request (GitHub Action)

toolshift comments on each pull request that changes a tool, edits that comment as new
commits arrive, and sets a `toolshift` commit status. It runs as two workflows, because the
job that runs a pull request's code must never hold the key that calls the model:

| Workflow | Runs | Holds a secret |
| --- | --- | --- |
| `toolshift` (snapshot) | the PR's code: installs and starts your server on the PR and on its base, saves both tool lists | No |
| `toolshift evaluate` | your default branch's code, once the first finishes: reads the two tool lists, asks the model, comments | Yes |

This also works for pull requests from forks, which GitHub never gives secrets to.

Setup:

1. Commit `toolshift.yaml` (and its stub files) to your default branch.
2. Copy [`examples/workflows/toolshift.yml`](https://github.com/asma-hachaichi/toolshift/blob/main/examples/workflows/toolshift.yml) and
   [`toolshift-evaluate.yml`](https://github.com/asma-hachaichi/toolshift/blob/main/examples/workflows/toolshift-evaluate.yml) into
   `.github/workflows/`, set the snapshot job's `install` to whatever makes your server's
   command work, and merge them to the default branch.
3. Add one repository secret: `ANTHROPIC_API_KEY`, or `CLAUDE_CODE_OAUTH_TOKEN` from
   `claude setup-token` to run on your Claude plan instead.

What to expect:

- **Your suite is always the default branch's.** A pull request that edits `toolshift.yaml`
  is checked against the current one; its new cases count once it merges. This also keeps a
  pull request from raising `repeats` or switching to a pricier model.
- **No tool change, no cost.** The snapshot job takes about a minute; when no tool changed,
  the evaluate job makes no model calls and posts nothing.
- **Main's side is cached** between pull requests, keyed by everything that could change its
  results, so most pull requests pay for their own side only.
- **`fail-on`** is `never` by default: the comment and a passing status, nothing blocks.
  `regression` fails the `toolshift` status when a tool group really dropped; `any-change`
  fails it on any flag. Make the status required in branch protection to block merging.
- **It catches accidents, not sabotage.** The tool lists come from a job that runs the pull
  request's own code, so its author could fake that pull request's result. They cannot reach
  your credential or change what later pull requests are compared with.
- Tool names and descriptions from the pull request are escaped in the comment, so a
  description cannot fake a passing table.

## The suite file

```yaml
server:
  command: ["python", "-m", "my_server"]
model: claude-opus-5-5
effort: medium
system_prompt_file: SKILL.md   # optional: what the model sees in production
repeats: 5
max_repeats: 20                # optional: an unclear group may grow to this (default 4x repeats)
max_turns: 3

stubs:                          # setup tools: canned replies, never executed
  load_dataset: { file: stubs/load.json }

cases:
  - id: dupes-before-import
    prompt: "Before I import customers.csv into our CRM, will it create duplicate contacts?"
    expect: [find_duplicates]   # passes if any listed tool is the model's pick
  - id: off-topic
    prompt: "What's the capital of France?"
    expect: none                # the model should call no tool
```

Write prompts in your users' words, not your tools' words: a prompt that says "find
duplicates" matches `find_duplicates` by name and proves nothing. See
[`examples/helpdesk`](https://github.com/asma-hachaichi/toolshift/tree/main/examples/helpdesk) for a server whose tools overlap, and
[`examples/datalint`](https://github.com/asma-hachaichi/toolshift/tree/main/examples/datalint) for a suite with setup tools and a system prompt.

## Development

```shell
python -m pip install -e ".[dev]"
python -m pytest -q
```

## Author

Built by [Asma Hachaichi](https://asma-hachaichi.github.io/portfolio/), an AI engineer who builds
AI agents, MCP servers and the model-in-the-loop evals that test them.
