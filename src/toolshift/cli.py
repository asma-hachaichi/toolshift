"""Command line: snapshot, record, check, diff, run, calibrate.

    toolshift snapshot --config toolshift.yaml --server-dir ../main-checkout --out main.json
    toolshift snapshot --config toolshift.yaml --out pr.json
    toolshift record --config toolshift.yaml --calls stubs/calls.yaml
    toolshift check --config toolshift.yaml --snapshot main.json
    toolshift diff main.json pr.json
    toolshift run --config toolshift.yaml --base main.json --head pr.json
    toolshift calibrate --config toolshift.yaml --snapshot main.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

from . import __version__, record, report, snapshot, stats, suite as suite_mod
from .check import check
from .diff import diff
from .cache import ResultsCache, case_key
from .runner import run_cases


def _client():
    import anthropic  # credentials come from the environment or an `ant auth login` profile

    return anthropic.AsyncAnthropic(max_retries=4)


def _backend(args, suite):
    """The backend and its label for the report. Both sides of a comparison use the same one."""
    if args.backend == "claude-code":
        from .claude_code import ClaudeCodeBackend

        backend = ClaudeCodeBackend(server_name=suite.server_name)
        print(f"Backend: headless Claude Code ({backend.version}), on your Claude login.",
              file=sys.stderr)
        return backend, f"Claude Code {backend.version}"
    from .runner import ApiBackend

    return ApiBackend(_client()), "Claude API"


def _concurrency(args) -> int:
    return args.concurrency or (4 if args.backend == "claude-code" else 8)


def _with_server(args, suite, job):
    """Run `job(cwd)`, which talks to the real server. None, with one clear line, if it can't."""
    cwd = Path(args.server_dir).resolve() if args.server_dir else suite.path.parent
    try:
        return cwd, asyncio.run(job(cwd))
    except Exception as exc:  # the MCP client reports a dead server as nested task errors
        print(f"toolshift: could not use the server `{' '.join(suite.command)}` (in {cwd}). "
              "Check that this command starts the MCP server there; for a Python server, "
              f"that it is installed in this environment. ({type(exc).__name__})",
              file=sys.stderr)
        return cwd, None


def _cmd_snapshot(args) -> int:
    suite = suite_mod.load(args.config, server_only=True)
    cwd, snap = _with_server(args, suite,
                             lambda cwd: snapshot.take(suite.command, suite.env, cwd))
    if snap is None:
        return 2
    snapshot.save(snap, args.out)
    print(f"{len(snap['tools'])} tools from {' '.join(suite.command)} (in {cwd}) -> {args.out}",
          file=sys.stderr)
    return 0


def _cmd_record(args) -> int:
    """Save setup tools' real replies as stub files. The one command that runs tools."""
    suite = suite_mod.load(args.config, server_only=True)
    calls = record.load_calls(args.calls)

    async def job(cwd):
        async with snapshot.connect(suite.command, suite.env, cwd) as client:
            return await record.record(client, calls)

    _, replies = _with_server(args, suite, job)
    if replies is None:
        return 2
    for reply in replies:
        if reply.problem:
            print(f"toolshift: {reply.call.tool}: {reply.problem}. Stopped here.", file=sys.stderr)
            return 1
        path = suite.path.parent / reply.call.save
        snapshot.write(path, reply.text)
        print(f"{reply.call.tool} -> {path} ({len(reply.text):,} characters)", file=sys.stderr)
        if record.has_home_path(reply.text):
            print(f"  warning: {reply.call.save} contains your home folder's path; edit it out.",
                  file=sys.stderr)
    print("Read these before you commit them: they go into your repo and to the model.",
          file=sys.stderr)
    return 0


def _cmd_check(args) -> int:
    suite = suite_mod.load(args.config)
    errors, warnings = check(suite, snapshot.load(args.snapshot))
    for line in [f"error: {e}" for e in errors] + [f"warning: {w}" for w in warnings]:
        print(line)
    print(f"{len(suite.cases)} cases, {len(errors)} errors, {len(warnings)} warnings.")
    return 1 if errors else 0


def _cmd_diff(args) -> int:
    change = diff(snapshot.load(args.base), snapshot.load(args.head))
    print("\n".join(change.describe()) or "No tool changed.")
    if change.empty:
        print("If you expected a change, check that each folder's server runs its own code: an "
              "installed copy of the package can win over the folder.", file=sys.stderr)
    return 0


def _plan(n_cases: int, repeats: int, sides: int, max_runs: int) -> int:
    planned = n_cases * repeats * sides
    shape = f"{n_cases} cases x {repeats} runs" + (f" x {sides} sides" if sides > 1 else "")
    print(f"Planned: {shape} = {planned} model runs.", file=sys.stderr)
    if planned > max_runs:
        print(f"That is over --max-runs {max_runs}; nothing was run.", file=sys.stderr)
        return -1
    return planned


def _runs(side: dict) -> dict:
    return {case: [asdict(r) for r in runs] for case, runs in side.items()}


def _finish(text: str, args, payload: dict) -> int:
    print(text)
    if args.out:
        snapshot.write(args.out, text)
    if args.json:
        snapshot.write(args.json, json.dumps(payload, indent=2, default=str) + "\n")
    return 0


def _load(args) -> suite_mod.Suite:
    suite = suite_mod.load(args.config)
    if args.no_system_prompt:
        suite = replace(suite, system_prompt=None)
        print("System prompt left out (--no-system-prompt).", file=sys.stderr)
    return suite


def _fails(rows: list[stats.Row], fail_on: str) -> bool:
    """Whether the check should fail: `regression` on a real drop, `any-change` on any flag."""
    if fail_on == "regression":
        return any(r.verdict == stats.CHANGED and r.diff < 0 for r in rows)
    if fail_on == "any-change":
        return any(r.verdict in stats.FLAGGED for r in rows)
    return False


def _max_repeats(args, suite, repeats: int) -> int:
    """How many runs per case and side an unclear result may grow to."""
    limit = stats.MAX_GROWTH * repeats
    most = args.max_repeats or suite.max_repeats
    if most is None:
        return limit
    if args.max_repeats and most > limit:
        raise ValueError(f"--max-repeats can be at most {stats.MAX_GROWTH} times the repeats "
                         f"({limit} here): the verdicts are worked out for that.")
    return max(repeats, min(most, limit))


def _cmd_run(args) -> int:
    suite = _load(args)
    base_snap, head_snap = snapshot.load(args.base), snapshot.load(args.head)
    change = diff(base_snap, head_snap)
    cases = list(suite.cases) if args.all else suite_mod.affected(suite, change)
    if not cases:
        text = ("### toolshift: no tool change\n\nNo tool changed in a way these cases can see, "
                "so no model calls were made.\n")
        _finish(text, args, {"ran": False, "failed": False, "rows": []})
        return 0
    repeats = args.repeats or suite.repeats
    most = _max_repeats(args, suite, repeats)
    # The cache key needs the backend's label; the API client waits until the plan is allowed
    backend, label = _backend(args, suite) if args.backend == "claude-code" else (None, "Claude API")

    # Main's side can come from earlier pull requests: same snapshot, same everything else
    cache = ResultsCache(args.base_results) if args.base_results else None
    keys = {c.id: case_key(suite, c, base_snap, label) for c in cases}
    saved = {c.id: (cache.get(keys[c.id]) or []) if cache else [] for c in cases}
    reusable = [c for c in cases if len(saved[c.id]) >= repeats]
    if reusable:
        print(f"Main's side of {len(reusable)} of {len(cases)} cases comes from the cache.",
              file=sys.stderr)
    on_main = sum(max(0, repeats - len(saved[c.id])) for c in cases)
    planned = len(cases) * repeats + on_main
    counted = sum(c.reviewed and not c.holdout for c in cases)
    worst = min(args.max_runs, planned + 2 * (most - repeats) * counted)
    print(f"Planned: {len(cases)} cases x {repeats} runs on this change"
          + (f" + {on_main} runs on main" if on_main else ", main from the cache")
          + f" = {planned} model runs"
          + (f", up to {worst} if results are unclear." if worst > planned else "."),
          file=sys.stderr)
    if planned > args.max_runs:
        print(f"That is over --max-runs {args.max_runs}; nothing was run.", file=sys.stderr)
        return 2
    if backend is None:
        backend, label = _backend(args, suite)

    main = {c.id: list(saved[c.id]) for c in cases}  # every run we have, used or not
    head: dict[str, list] = {c.id: [] for c in cases}
    size = {c.id: repeats for c in cases}  # runs per side each case is judged on
    z = stats.Z_GROWING if most > repeats else stats.Z

    async def measure():
        """Run every case, then double the runs of unclear groups until clear or at the limit."""
        spent, grown, note = 0, list(cases), ""
        while True:
            more_main = {c.id: max(0, size[c.id] - len(main[c.id])) for c in grown}
            more_head = {c.id: size[c.id] - len(head[c.id]) for c in grown}
            for side, snap, more in ((main, base_snap, more_main), (head, head_snap, more_head)):
                fresh = await run_cases(backend, suite, grown, snap, more, _concurrency(args))
                for case_id, runs in fresh.items():
                    side[case_id] += runs
            spent += sum(more_main.values()) + sum(more_head.values())
            base = {case_id: runs[:size[case_id]] for case_id, runs in main.items()}
            rows = stats.compare(cases, base, head, args.min_effect, z)
            grown = [c for c in stats.need_more(cases, rows) if size[c.id] < most]
            if not grown:
                return base, rows, note
            bigger = {c.id: min(2 * size[c.id], most) for c in grown}
            cost = sum(bigger[c.id] - size[c.id] + max(0, bigger[c.id] - len(main[c.id]))
                       for c in grown)
            if spent + cost > args.max_runs:
                return base, rows, (f" More would have passed the limit of "
                                    f"{args.max_runs} model runs.")
            print(f"Unclear so far: {', '.join(sorted({c.group for c in grown}))}. "
                  f"Adding {cost} runs.", file=sys.stderr)
            size.update(bigger)

    base, rows, note = asyncio.run(measure())
    if cache:
        for case_id, runs in main.items():
            if len(runs) > len(saved[case_id]):
                cache.put(keys[case_id], runs)
        cache.save()
    reused = sum(min(len(saved[c.id]), size[c.id]) for c in cases)
    if max(size.values()) > repeats:
        note = (f"Unclear results got extra runs: up to {max(size.values())} per prompt and side, "
                f"instead of {repeats}." + note)
    text = report.render(suite, change, cases, rows, base, head, backend=label, reused=reused,
                         note=note.strip())
    failed = _fails(rows, args.fail_on)
    if failed:
        text += f"\nThis check fails: --fail-on {args.fail_on}.\n"
    _finish(text, args, {"ran": True, "failed": failed, "rows": [asdict(r) for r in rows],
                         "base": _runs(base), "head": _runs(head)})
    return 1 if failed else 0


def _calibrate_json(rows: list[stats.Row], first: dict, second: dict) -> dict:
    return {"rows": [asdict(r) for r in rows], "first": _runs(first), "second": _runs(second)}


def _cmd_calibrate(args) -> int:
    """Main against itself. Anything flagged here is noise, so it should flag nothing."""
    suite = _load(args)
    snap = snapshot.load(args.snapshot)
    cases = list(suite.cases)
    repeats = args.repeats or suite.repeats
    if _plan(len(cases), repeats, 2, args.max_runs) < 0:
        return 2

    backend, label = _backend(args, suite)

    async def twice():
        first = await run_cases(backend, suite, cases, snap, repeats, _concurrency(args))
        second = await run_cases(backend, suite, cases, snap, repeats, _concurrency(args))
        return first, second

    first, second = asyncio.run(twice())
    rows = stats.compare(cases, first, second, args.min_effect)
    text = report.render(suite, None, cases, rows, first, second, title="toolshift calibrate",
                         backend=label)
    flagged = sum(r.verdict in stats.FLAGGED for r in rows)
    if not rows:
        noise = "Noise floor: not measured, because no case counts toward a verdict yet."
        return _finish(f"{text}\n{noise}\n", args, _calibrate_json(rows, first, second))
    text += (f"\nNoise floor: {flagged} of {len(rows)} groups flagged with no change at all. "
             + ("Good: the suite is quiet enough to trust." if not flagged else
                "Add cases or repeats before trusting a real run."))
    return _finish(text, args, _calibrate_json(rows, first, second))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="toolshift", description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=f"toolshift {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("snapshot", help="list a server's tools into a snapshot file")
    p.add_argument("--config", default="toolshift.yaml")
    p.add_argument("--server-dir", help="start the server here (default: the config's folder)")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=_cmd_snapshot)

    p = sub.add_parser("record", help="run setup tools for real and save their replies as stubs")
    p.add_argument("--config", default="toolshift.yaml")
    p.add_argument("--calls", required=True, help="YAML list of calls: tool, args, save")
    p.add_argument("--server-dir", help="start the server here (default: the config's folder)")
    p.set_defaults(fn=_cmd_record)

    p = sub.add_parser("check", help="check the suite against a snapshot (no model calls)")
    p.add_argument("--config", default="toolshift.yaml")
    p.add_argument("--snapshot", required=True)
    p.set_defaults(fn=_cmd_check)

    p = sub.add_parser("diff", help="show which tools changed between two snapshots")
    p.add_argument("base")
    p.add_argument("head")
    p.set_defaults(fn=_cmd_diff)

    for name, fn, help_text in (
        ("run", _cmd_run, "compare tool choice between two snapshots (calls the model)"),
        ("calibrate", _cmd_calibrate, "run one snapshot against itself to measure noise"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--config", default="toolshift.yaml")
        if name == "run":
            p.add_argument("--base", required=True)
            p.add_argument("--head", required=True)
            p.add_argument("--all", action="store_true", help="run every case, not only affected ones")
            p.add_argument("--base-results",
                           help="a cache file of main's results: reused when nothing that "
                                "affects them changed, updated with any new ones")
            p.add_argument("--max-repeats", type=int,
                           help="runs per case per side an unclear result may grow to (default: "
                                "the suite's, or 4 times the repeats; the repeats turn it off)")
            p.add_argument("--fail-on", choices=["never", "regression", "any-change"],
                           default="never",
                           help="exit 1 when a tool group really dropped (regression) or was "
                                "flagged at all (any-change); the report is written either way")
        else:
            p.add_argument("--snapshot", required=True)
        p.add_argument("--repeats", type=int, help="runs per case per side (default: the suite's)")
        p.add_argument("--backend", choices=["api", "claude-code"], default="api",
                       help="api: Claude API with a key (default). claude-code: headless "
                            "Claude Code on your own login, no key needed")
        p.add_argument("--concurrency", type=int,
                       help="runs at once (default: 8 for api, 4 for claude-code)")
        p.add_argument("--max-runs", type=int, default=400, help="refuse to plan more runs than this")
        p.add_argument("--min-effect", type=float, default=stats.MIN_EFFECT)
        p.add_argument("--no-system-prompt", action="store_true",
                       help="leave out the suite's system prompt (the server's own "
                            "instructions still count), to see how much it shapes tool choice")
        p.add_argument("--out", help="also write the report to this file, as UTF-8")
        p.add_argument("--json", help="also write full results to this file")
        p.set_defaults(fn=fn)

    args = parser.parse_args(argv)
    # The report uses ± and ·. Redirected output otherwise takes the Windows code page, which
    # garbles them; PowerShell 5.1 users get a clean file with --out.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    try:
        return args.fn(args)
    except (suite_mod.SuiteError, ValueError, FileNotFoundError) as exc:
        print(f"toolshift: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
