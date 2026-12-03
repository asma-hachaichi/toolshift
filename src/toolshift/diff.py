"""What changed between two snapshots, tool by tool."""

from __future__ import annotations

from dataclasses import dataclass, field

from .snapshot import FIELDS

LABELS = {"input_schema": "parameters"}


@dataclass
class ToolDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: dict[str, list[str]] = field(default_factory=dict)  # tool -> fields that changed
    instructions_changed: bool = False

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed or self.instructions_changed)

    @property
    def touched(self) -> set[str]:
        return set(self.added) | set(self.removed) | set(self.changed)

    def describe(self) -> list[str]:
        lines = ["server instructions (changed)"] if self.instructions_changed else []
        lines += [f"{name} (added)" for name in self.added]
        lines += [f"{name} (removed)" for name in self.removed]
        lines += [f"{name} ({', '.join(fields)})" for name, fields in self.changed.items()]
        return lines


def diff(base: dict, head: dict) -> ToolDiff:
    before = {t["name"]: t for t in base["tools"]}
    after = {t["name"]: t for t in head["tools"]}
    result = ToolDiff(
        added=sorted(after.keys() - before.keys()),
        removed=sorted(before.keys() - after.keys()),
        instructions_changed=(base.get("instructions") or "") != (head.get("instructions") or ""),
    )
    for name in sorted(before.keys() & after.keys()):
        fields = [LABELS.get(f, f) for f in FIELDS
                  if f != "name" and before[name].get(f) != after[name].get(f)]
        if fields:
            result.changed[name] = fields
    return result
