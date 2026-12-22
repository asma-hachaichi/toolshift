"""Check a suite against a server's tools without calling a model.

A typo in `expect` otherwise looks like a model that never picks the right tool, and costs
real runs to discover.
"""

from __future__ import annotations

import re

from .suite import Suite


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "


def check(suite: Suite, snapshot: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors make a case wrong or impossible to pass."""
    params = {t["name"]: set((t.get("input_schema") or {}).get("properties") or {})
              for t in snapshot["tools"]}
    errors: list[str] = []
    warnings: list[str] = []

    def stubs(where: str, spec: dict) -> None:
        for name, replies in spec.items():
            if name not in params:
                errors.append(f"{where}: stub for {name}, which the server does not have.")
                continue
            for key in sorted({k for r in replies for k in r.when} - params[name]):
                errors.append(f"{where}: stub for {name} matches on `{key}`, "
                              "which is not one of its parameters.")

    stubs("suite", suite.stubs)
    for case in suite.cases:
        stubs(case.id, case.stubs)
        stubbed = suite.stubs_for(case)
        for name in sorted(case.expect or ()):
            if name not in params:
                errors.append(f"{case.id}: expects {name}, which the server does not have.")
            elif name in stubbed:
                errors.append(f"{case.id}: expects {name}, but it is stubbed here, so it can "
                              "never count as the pick.")
        for name in sorted(set(case.args) - (case.expect or frozenset())):
            errors.append(f"{case.id}: `args` names {name}, which is not in `expect`.")
        for name in sorted(params):
            if len(_words(name).split()) > 1 and _words(name) in _words(case.prompt):
                warnings.append(f"{case.id}: the prompt contains the tool name {name}, "
                                "so it tests name matching, not understanding.")

    setup = set(suite.stubs) | {n for c in suite.cases for n in c.stubs}
    covered = {n for c in suite.cases for n in c.expect or ()}
    for name in sorted(set(params) - covered - setup):
        warnings.append(f"no case expects {name}.")
    if all(c.expect is not None for c in suite.cases):
        warnings.append("no case expects `none`, so a tool picked when it should not be goes unseen.")
    waiting = [c.id for c in suite.cases if not c.reviewed]
    if waiting:
        warnings.append(f"{len(waiting)} of {len(suite.cases)} cases are not reviewed yet: they "
                        "run, but do not count toward verdicts.")
    return errors, warnings
