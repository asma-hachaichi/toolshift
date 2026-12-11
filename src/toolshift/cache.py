"""Main-branch results, kept between pull requests so most of them pay for their own side only.

Each case's runs are stored under a key built from everything that could change them: the
base snapshot's hash (tools and server instructions), the model, effort, backend (with its
Claude Code version), system prompt, turn limit, repeats, the case itself with its stub
replies, and the toolshift version. Change any of these and the key changes, so a stale
entry is never read; it is only dropped once the file grows past `MAX_ENTRIES`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .runner import RunResult
from .suite import Case, Suite

MAX_ENTRIES = 2000


def case_key(suite: Suite, case: Case, snapshot: dict, repeats: int, backend: str) -> str:
    stubs = {name: [[r.text, r.when] for r in replies]
             for name, replies in sorted(suite.stubs_for(case).items())}
    content = {
        "toolshift": __version__, "snapshot": snapshot["hash"], "backend": backend,
        "model": suite.model, "effort": suite.effort, "system_prompt": suite.system_prompt,
        "max_turns": suite.max_turns, "repeats": repeats,
        "case": {"id": case.id, "prompt": case.prompt,
                 "expect": sorted(case.expect) if case.expect is not None else None,
                 "args": case.args},
        "stubs": stubs,
    }
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ResultsCache:
    """A JSON file of key -> runs. A missing or unreadable file is an empty cache."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        try:
            self.entries: dict[str, list[dict]] = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.entries, dict):
                self.entries = {}
        except (OSError, ValueError):
            self.entries = {}

    def get(self, key: str) -> list[RunResult] | None:
        runs = self.entries.get(key)
        if not isinstance(runs, list):
            return None
        try:
            return [RunResult(**r) for r in runs]
        except TypeError:  # written by an incompatible version
            return None

    def put(self, key: str, runs: list[RunResult]) -> None:
        # Only clean results are kept: an error or refusal is worth asking again next time
        if runs and all(r.counted for r in runs):
            self.entries.pop(key, None)
            self.entries[key] = [asdict(r) for r in runs]

    def save(self) -> None:
        keep = dict(list(self.entries.items())[-MAX_ENTRIES:])  # newest last
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(keep, separators=(",", ":")), encoding="utf-8")
