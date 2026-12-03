# Changelog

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
