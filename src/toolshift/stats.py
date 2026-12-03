"""Deciding whether a change in pick rate is real or noise.

Each row of the report pools every case that expects the same tool (or tools). A row's
change counts as real only when the 95% interval for the difference leaves out zero and
its nearest edge is at least `min_effect` away from it (10 points by default). When the
interval fits inside +/- `min_effect`, there is no real change. In between, a row whose
rates barely moved shows no sign of change (more runs would tighten the margin); a row
whose rates moved a lot but not surely enough needs more data.

v0.1 has no correction for testing many rows at once and no extra runs for unclear rows;
both arrive in v0.3. Run `toolshift calibrate` to see how often noise alone gets flagged.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from math import sqrt

from .runner import RunResult
from .suite import Case

Z = 1.959963984540054  # two-sided 95%
MIN_EFFECT = 0.10

CHANGED, NO_CHANGE, QUIET, UNCLEAR = ("Changed", "No real change", "No sign of change",
                                      "Not enough data")


def wilson(k: int, n: int) -> tuple[float, float]:
    """Wilson score interval for k passes out of n."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = (p + Z * Z / (2 * n)) / (1 + Z * Z / n)
    half = Z * sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / (1 + Z * Z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def newcombe(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float, float]:
    """Difference p2 - p1 with Newcombe's hybrid score interval (method 10)."""
    p1 = k1 / n1 if n1 else 0.0
    p2 = k2 / n2 if n2 else 0.0
    l1, u1 = wilson(k1, n1)
    l2, u2 = wilson(k2, n2)
    d = p2 - p1
    return d, d - sqrt((p2 - l2) ** 2 + (u1 - p1) ** 2), d + sqrt((u2 - p2) ** 2 + (p1 - l1) ** 2)


def verdict(diff: float, low: float, high: float, min_effect: float = MIN_EFFECT) -> str:
    """The verdict for a difference `diff` with its interval `low`..`high`."""
    if low >= min_effect or high <= -min_effect:
        return CHANGED
    if -min_effect < low and high < min_effect:
        return NO_CHANGE
    # Too few runs to rule a change out. Say whether the rates even moved: 15/15 against
    # 15/15 is not the same news as 9/15 against 14/15.
    return QUIET if abs(diff) < min_effect else UNCLEAR


@dataclass
class CaseMove:
    case: str
    base_k: int
    base_n: int
    head_k: int
    head_n: int
    head_picks: dict[str, int] = field(default_factory=dict)  # plain dict: asdict() garbles a Counter


@dataclass
class Row:
    group: str
    base_k: int = 0
    base_n: int = 0
    head_k: int = 0
    head_n: int = 0
    diff: float = 0.0
    low: float = 0.0
    high: float = 0.0
    verdict: str = UNCLEAR
    moves: list[CaseMove] = field(default_factory=list)


def _counts(runs: list[RunResult]) -> tuple[int, int]:
    counted = [r for r in runs if r.counted]
    return sum(r.outcome == "pass" for r in counted), len(counted)


def compare(cases: list[Case], base: dict[str, list[RunResult]],
            head: dict[str, list[RunResult]], min_effect: float = MIN_EFFECT) -> list[Row]:
    """One row per group of cases, worst change first."""
    rows: dict[str, Row] = {}
    for case in cases:
        if not case.reviewed or case.holdout:
            continue  # holdout and unreviewed cases are reported apart (see `report`)
        row = rows.setdefault(case.group, Row(case.group))
        bk, bn = _counts(base.get(case.id, []))
        hk, hn = _counts(head.get(case.id, []))
        row.base_k += bk
        row.base_n += bn
        row.head_k += hk
        row.head_n += hn
        if bn and hn and bk / bn != hk / hn:
            picks = Counter(r.first_pick for r in head.get(case.id, []) if r.counted)
            row.moves.append(CaseMove(case.id, bk, bn, hk, hn, dict(picks.most_common())))
    for row in rows.values():
        if row.base_n and row.head_n:
            row.diff, row.low, row.high = newcombe(row.base_k, row.base_n, row.head_k, row.head_n)
            row.verdict = verdict(row.diff, row.low, row.high, min_effect)
        row.moves.sort(key=lambda m: m.head_k / m.head_n - m.base_k / m.base_n)
    order = {CHANGED: 0, UNCLEAR: 1, QUIET: 2, NO_CHANGE: 3}
    return sorted(rows.values(), key=lambda r: (order[r.verdict], r.diff))
