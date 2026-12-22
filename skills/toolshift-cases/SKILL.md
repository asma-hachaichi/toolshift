---
name: toolshift-cases
description: Draft test cases for an MCP server so toolshift can tell when an edit to a tool's name, description or parameters changes which tool a model picks. Writes toolshift.yaml, records setup tools' replies as stubs, checks the result and walks the user through reviewing it. Use whenever someone wants to set up toolshift, write or extend a toolshift.yaml, test whether models choose the right MCP tool, generate prompts or evals for an MCP server's tool selection, or cover a tool they just added, even if they don't mention toolshift by name.
---

# Draft toolshift cases

toolshift asks a model the same questions with a server's old tools and its new ones, and
reports which tools now get picked more or less often. It is only as good as those questions.
Your job is to draft them, make sure they can run, and get a person to approve them.

A case is a user's question plus the tool it should lead to. Tools are never executed when
cases run: the first call to a tool that isn't a stubbed setup tool is the model's pick.

## Before you start

- Check that `toolshift --version` works in the environment that can start the server. If it
  doesn't, ask the user how they want it installed.
- Look for an existing `toolshift.yaml`. If there is one, add what is missing and leave the
  existing cases alone: their history is what makes a later comparison mean something.
- If the user wants cases rewritten because a description just changed, stop and explain why
  that defeats the purpose. Questions rewritten to fit the new wording pass by construction and
  hide the regression. New cases are for new tools and for gaps, not for changed wording.

## 1. See the tools as the model does

Write a `toolshift.yaml` next to the server's code with just the server for now:

```yaml
server:
  name: my_server                 # what users call it: the model sees mcp__my_server__<tool>
  command: ["python", "-m", "my_server"]
  # env: { MY_SETTING: "x" }      # settings only, never a secret: this file is committed
```

`command` runs from this file's folder. toolshift only starts servers this way for now, not
over HTTP.

Make sure the command runs the code in this folder. An installed copy of the package (an
editable install above all) can win over the folder you are in, and then the old and new
versions both load the same code and every comparison says "no change". For Python, print the
module's `__file__` from here; if it points elsewhere, set `env: { PYTHONPATH: src }` (or `.`).

Then take a snapshot and read it. Add `.toolshift/` to `.gitignore`:

```
toolshift snapshot --config toolshift.yaml --out .toolshift/main.json
```

The snapshot is what the model reads, including the server's `instructions`, so work from it
for what the tools claim. Read the server's code and tests for what the tools really do, and
its README, issues and existing evals for what users really ask. Where the code and a
description disagree, tell the user: that is a finding already.

Work out which role each tool plays. A tool can have both, so decide it per case:

- **Setup**: the model must call it before it can answer, such as opening a file. Stub it.
- **Lookup**: a careful model may read first, such as `get_ticket` before closing the ticket.
  Stub it in the cases where reading first is reasonable, or that run counts as a wrong pick.
- **Answer**: the user's question should lead to it. It gets cases, and must not be stubbed in
  them. An overview tool is often setup for a narrow question and the answer to a broad one
  ("what am I looking at?"), so it needs a stub in the first and none in the second.

Then list the groups of answer tools a model could mix up: overlapping descriptions, similar
names, one general and one specific. Spend most of the cases there. A tool with a unique,
clear name gets picked almost whatever its description says, so cases for it rarely catch
anything.

## 2. Record the setup tools

Do this for setup and lookup tools; skip it if there are none. The model needs believable
replies to get past them, or every run ends there. Write the calls in order, in one file kept beside the stubs so they
can be recorded again:

```yaml
# stubs/calls.yaml
- tool: load_dataset
  args: { path: examples/customers.csv }
  save: stubs/load_customers.json      # relative to toolshift.yaml
- tool: profile_dataset
  args: { dataset: customers }
  save: stubs/profile_customers.json
```

```
toolshift record --config toolshift.yaml --calls stubs/calls.yaml
```

This runs the tools for real; nothing else in toolshift does. So record only tools that read,
only against sample data that belongs to the project, and ask the user first if a call would
reach a live service, an account or data you can't tell is a sample. If it can't be recorded
safely, write the reply by hand from the code and tell the user it is hand-written.

Read each saved file. It gets committed and sent to the model, so it must hold no secrets,
personal data or private paths. Edit those out by hand (a full path becomes `/data/file.csv`)
and note the edit in `calls.yaml`, because recording again brings them back.

## 3. Write the cases

Aim for about 3 cases per tool that can be confused with another, 1 or 2 for the rest, and 2
or 3 where no tool should be used. More runs of a good case tell more than a fourth similar
one, and every case costs model runs each time its tool changes. Past about 30, ask first.

```yaml
model: claude-opus-5-5            # toolshift's default; ask which model the users run
effort: medium
repeats: 5
max_turns: 4                      # longest chain of setup calls, plus the pick, plus 1 spare

x-stubs:                          # reusable sets (plain YAML anchors)
  customers: &customers
    load_dataset: { file: stubs/load_customers.json }
    profile_dataset: { file: stubs/profile_customers.json }

cases:
  - id: dupes-before-import
    prompt: "Before I import customers.csv into our CRM, will it create duplicate contacts?"
    expect: [find_duplicates]
    reviewed: false
    stubs: *customers
  - id: sql-question
    prompt: "How do I write a SQL query that counts orders per customer?"
    expect: none
    reviewed: false
```

When one setup tool needs different replies for different arguments, list them, the most
specific first: `profile_dataset: [{ when: { dataset: orders }, file: a.json }, { file: b.json }]`.

What makes a case worth its runs:

- **The user's problem, not the tool's vocabulary.** "Will this import create duplicate
  contacts?" tests understanding. "Find duplicates in customers.csv" matches a tool's name and
  proves nothing. Write the prompt from the user's goal, then check that it doesn't echo the
  description's phrases either: those are exactly what a future edit will change.
- **One right answer that you can defend.** Read what each tool does and ask whether a
  sensible expert could start with another one. If two are equally good first steps, list
  both in `expect`. If you can't decide, the question is vague, so sharpen it. Don't list
  extra tools just to be safe: a case that accepts anything catches nothing.
- **A question the stubs don't already answer.** If the profile reply lists the duplicate
  count, a model asked "are there duplicates?" may rightly answer from it and pick nothing,
  which counts as a miss. Read the stubs next to each prompt, and ask for something only the
  expected tool returns: which rows, not how many.
- **The same answer on any day.** The model may know today's date. "Promise them an invoice by
  Friday" made it stop and ask in the week when Friday was Christmas. Leave out weekdays, "this
  month" and promises that a careful assistant would check first.
- **One first step.** The model's first call to a tool that isn't stubbed decides the run. For
  "wrap it up and let them know", either order is defensible, so accept both or ask for one thing.
- **Both sides of each confusable pair.** For tools A and B, write questions that need A where
  B is tempting, and the reverse. One-sided cases miss a tool that starts taking everything.
- **Enough detail to act on.** Name the file, id or place a real user would, matching the
  recorded stubs. Otherwise the model asks a question back and the run measures nothing.
- **Different voices.** Vary the length, tone and precision. Five rewordings of one sentence
  are one case that costs five times as much.
- **No-tool cases near the server's subject.** A general SQL question is a better one for a
  data server than the capital of France, because it could plausibly set off a tool.

Tools that write, send or delete can have cases too, since a pick is never executed.

Mark 1 case in about 8 `holdout: true`, only for tools that keep two others. toolshift reports
those apart, which shows whether someone tuned descriptions to fit the other cases.

Leave out the server's own skill or prompt file at first. `system_prompt_file: SKILL.md` adds
one, but text that names the tool for each problem can hide a bad description, and people who
install only the server never see it. Offer it to the user if most of their users have both.

Put `reviewed: false` on every case you draft. toolshift runs those but leaves them out of its
verdicts until a person agrees with the expected tool. That approval is not yours to give,
even when a case looks obvious.

## 4. Check it

```
toolshift check --config toolshift.yaml --snapshot .toolshift/main.json
```

This calls no model. It finds misspelled tools, cases that can't pass, tools without cases and
prompts that contain a tool's name. It can't see a prompt that echoes a description, or a
wrong expectation, so reread the prompts for those yourself. Fix every error, and fix or
explain each warning.

## 5. Get it reviewed

Show the cases in the conversation in two tables. First the ones you doubt: prompt, expected
tool, and the doubt; the user's time is best spent there. Then the rest: prompt, expected tool,
and the mistake it would catch. Also say which tools have no cases and why, which stubs you
edited or wrote by hand, which model you assumed, and what the suite costs: cases x repeats x
2 sides when everything runs, though usually only the cases for the changed tools do, and up to
4 times that for a group whose result is unclear.

Set `reviewed: true` only on cases the user approved. "Looks good" about the whole table
covers all of it. If nobody is there to review, stop here and leave them all unreviewed.

Then offer a trial, and say what it costs: one run per case per side, so 20 cases are 40 model
runs. `--backend claude-code` uses the user's Claude plan; the default uses an API key.

```
toolshift calibrate --config toolshift.yaml --snapshot .toolshift/main.json --repeats 1 --backend claude-code
```

For each case the model gets wrong, work out which it is (when it picked no tool, the report
quotes its answer, and `--json` has more of it): a wrong expectation, a vague prompt,
a stub that led it astray, or a tool description that really does mislead. The last is a
finding about the server and worth telling the user. Don't change `expect` to match what the
model did just to turn it green; bring it to the user with your reading of it.

## 6. Show how to use it

End with what the user does after editing a tool, since that is the point of the suite:

```
toolshift snapshot --config toolshift.yaml --out .toolshift/new.json
toolshift diff .toolshift/main.json .toolshift/new.json
toolshift run --config toolshift.yaml --base .toolshift/main.json --head .toolshift/new.json --backend claude-code
```

`diff` is free and shows which tools changed; `run` asks the model and reports the verdicts.
`main.json` must come from the code before the edit. For a check on every pull request, point
them to the GitHub Action in toolshift's README.
