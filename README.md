# toolshift

**See whether a pull request changes which MCP tools a model picks, before you merge it.**

An agent picks a tool by reading its name, description and parameters. Rewording any of these
can quietly change what the model does, while the code compiles and the tests pass. toolshift
runs the same prompts against your server's tools on the main branch and on your change, and
tells you which tools now get picked more or less often, with a margin of error.

> Status: v0.1, a command-line tool you run locally. The GitHub Action arrives in v0.2.

## How it works

1. **Snapshot** each version of your server's tool list. This is the only step that starts
   your server.
2. **Diff** the two snapshots. If no tool changed, nothing else runs.
3. **Run** each affected prompt several times per side. Tools are never executed: setup tools
   you list under `stubs` get a canned reply so the model moves past them, and the first call
   to any other tool is recorded as the model's pick.
4. **Compare** pass rates per expected tool. A change is flagged only when the 95% interval
   for the difference leaves out zero and is at least 10 points from it.

## Quick start

```shell
pip install -e .
# Snapshot main (from a second checkout) and your working copy
git worktree add ../myserver-main main
toolshift snapshot --config toolshift.yaml --server-dir ../myserver-main --out main.json
toolshift snapshot --config toolshift.yaml --out pr.json

toolshift diff main.json pr.json          # free: which tools changed
toolshift calibrate --config toolshift.yaml --snapshot main.json   # noise floor, calls the model
toolshift run --config toolshift.yaml --base main.json --head pr.json
```

`run` and `calibrate` call the Claude API. They read credentials from `ANTHROPIC_API_KEY` or
an `ant auth login` profile, print how many model runs they plan, and refuse to go over
`--max-runs` (400 by default).

## The suite file

```yaml
server:
  command: ["python", "-m", "my_server"]
model: claude-opus-5-5
effort: medium
system_prompt_file: SKILL.md   # optional: what the model sees in production
repeats: 5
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
[`examples/datalint`](examples/datalint) for a full suite.

## Development

```shell
python -m pip install -e ".[dev]"
python -m pytest -q
```
