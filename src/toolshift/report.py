"""The report a reviewer reads: the verdict first, then the evidence."""

from __future__ import annotations

import re

from .diff import ToolDiff
from .runner import RunResult
from .stats import CHANGED, FLAGGED, QUIET, UNCLEAR, Row
from .suite import Case, Suite


_PLAIN = re.compile(r"[A-Za-z0-9_.,:;()' -]*")
_LINKS = re.compile(r"@|:(?=//)|www(?=\.)", re.IGNORECASE)
_SPECIAL = re.compile(r"([\\`*_{}\[\]<>()#+!|~&-])")


def safe(text: str, limit: int = 200) -> str:
    """Text a pull request controls (tool names, the change list), made inert in markdown.

    The report becomes a PR comment, so a tool named to look like a passing table row or a
    link must print as plain characters.
    """
    text = " ".join(str(text).split())[:limit]
    if _PLAIN.fullmatch(text) and "www." not in text.lower():
        return text
    # A backslash does not stop GitHub from linking URLs and notifying @names; a zero-width
    # space does
    return _LINKS.sub("\\g<0>\u200b", _SPECIAL.sub(r"\\\1", text))


def _pct(k: int, n: int) -> str:
    return f"{round(100 * k / n)}% ({k}/{n})" if n else "no runs"


def _pts(row: Row) -> str:
    if not (row.base_n and row.head_n):
        return "n/a"
    half = max(row.high - row.diff, row.diff - row.low)
    return f"{100 * row.diff:+.0f} ±{100 * half:.0f} pts"


def _all_runs(*sides: dict[str, list[RunResult]]) -> list[RunResult]:
    return [r for side in sides for runs in side.values() for r in runs]


def render(suite: Suite, change: ToolDiff | None, cases: list[Case], rows: list[Row],
           base: dict[str, list[RunResult]], head: dict[str, list[RunResult]],
           title: str = "toolshift", backend: str = "Claude API", reused: int = 0,
           note: str = "") -> str:
    changed = [r for r in rows if r.verdict in FLAGGED]
    unclear = [r for r in rows if r.verdict == UNCLEAR]
    if changed:
        headline = f"{len(changed)} tool group{'s' if len(changed) > 1 else ''} changed behavior"
    elif unclear:
        headline = (f"no confirmed change; {len(unclear)} group{'s' if len(unclear) > 1 else ''}"
                    " moved but need more runs")
    elif rows:
        headline = "no change in tool choice"
    else:
        headline = "no verdict, because no case counts yet"
    lines = [f"### {title}: {headline}", ""]

    if rows:
        lines += ["| Expected tool | Main | This change | Change | Verdict |",
                  "| --- | --- | --- | --- | --- |"]
    else:
        lines.append("Every case that ran is a holdout or not reviewed yet, so nothing was "
                     "compared. Remove `reviewed: false` from the cases you agree with.")
    for row in rows:
        lines.append(f"| {row.group} | {_pct(row.base_k, row.base_n)} | "
                     f"{_pct(row.head_k, row.head_n)} | {_pts(row)} | {row.verdict} |")

    if note:
        lines += ["", note]

    for row in changed:
        if not row.moves:
            continue
        lines += ["", f"Where {row.group} moved ({len(row.moves)} prompt"
                      f"{'s' if len(row.moves) > 1 else ''}):", ""]
        for move in row.moves:
            picks = ", ".join(f"{safe(name)} {count}/{move.head_n}"
                              for name, count in list(move.head_picks.items())[:3])
            lines.append(f"- {move.case}: {move.base_k}/{move.base_n} → "
                         f"{move.head_k}/{move.head_n}; now picks {picks}")

    shifted = [shift for row in rows for shift in row.shifts]
    if shifted:
        lines += ["", "Picks moved between tools these prompts accept (each still passes, "
                      "but the model now favors a different tool):", ""]
        by_case: dict[str, list] = {}
        for shift in shifted:
            by_case.setdefault(shift.case, []).append(shift)
        for case, shifts in by_case.items():
            lines.append(f"- {case}: " + ", ".join(
                f"{safe(s.tool)} {s.base_k}/{s.base_n} → {s.head_k}/{s.head_n}" for s in shifts))

    quiet = [r for r in rows if r.verdict == QUIET]
    if quiet:
        widest = max(quiet, key=lambda r: r.high - r.low)
        lines += ["", f"No sign of change: the pick rates moved less than 10 points, but with this "
                      f"few runs a shift up to the margin shown (as much as {_pts(widest).split(' ', 1)[1]}"
                      f" for {widest.group}) could still hide. Raise --repeats to tighten it."]

    apart = [c for c in cases if c.holdout or not c.reviewed]
    if apart:
        lines += ["", "Not counted in the verdicts:", ""]
        for case in apart:
            why = "holdout" if case.holdout else "not reviewed yet"
            b = sum(r.outcome == "pass" for r in base.get(case.id, []))
            h = sum(r.outcome == "pass" for r in head.get(case.id, []))
            lines.append(f"- {case.id} ({why}): main {b}/{len(base.get(case.id, []))}, "
                         f"this change {h}/{len(head.get(case.id, []))}")

    silent = []
    for case in cases:
        if case.expect is None:
            continue
        counted = [[r for r in side.get(case.id, []) if r.counted] for side in (base, head)]
        none = [[r for r in runs if not r.picks] for runs in counted]
        if any(none):
            runs = none[1] + none[0]  # this change's answers first
            said = next((r.said for r in runs if r.said), "")
            why = f'it said "{safe(said, 400)}"' if said else runs[0].detail or "it said nothing"
            silent.append(f"- {case.id} (main {len(none[0])}/{len(counted[0])}, this change "
                          f"{len(none[1])}/{len(counted[1])}): {why}")
    if silent:
        lines += ["", "The model picked no tool where one was expected (one answer shown for each):",
                  "", *silent[:10]]
        if len(silent) > 10:
            lines.append(f"- and {len(silent) - 10} more prompts")

    runs = _all_runs(base, head)
    odd = [r for r in runs if not r.counted]
    if odd:
        lines += ["", f"{len(odd)} run{'s' if len(odd) > 1 else ''} left out of the counts:", ""]
        for r in odd[:5]:
            lines.append(f"- {r.case}: {r.outcome}{': ' + r.detail if r.detail else ''}")

    tokens_in = sum(r.input_tokens + r.cache_read_tokens + r.cache_write_tokens for r in runs)
    tokens_out = sum(r.output_tokens for r in runs)
    cached = sum(r.cache_read_tokens for r in runs)
    lines += [""]
    if change is not None:
        lines.append("Changed tools: " + ("; ".join(safe(d) for d in change.describe()) or "none"))
    tokens = (f"{tokens_in:,} input tokens ({cached:,} from cache) · {tokens_out:,} output tokens"
              if tokens_in or tokens_out else "token counts not reported")
    count = f"{len(runs)} runs" + (f" ({reused} from the main-branch cache)" if reused else "")
    lines.append(f"{suite.model} · effort {suite.effort} · {backend} · {count} · {tokens}")
    return "\n".join(lines) + "\n"
