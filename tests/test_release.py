"""What a release must get right, checked before the tag is pushed."""

from __future__ import annotations

import re
from pathlib import Path

from toolshift import __version__

ROOT = Path(__file__).parent.parent


def test_readme_links_work_on_pypi():
    links = re.findall(r"\]\(([^)]+)\)", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert links and [link for link in links if not link.startswith("https://")] == []


def test_example_workflows_use_this_version():
    for path in (ROOT / "examples" / "workflows").glob("*.yml"):
        assert re.findall(r"toolshift/action/\w+@v(\S+)",
                          path.read_text(encoding="utf-8")) == [__version__]


def test_changelog_starts_with_this_version_or_unreleased_changes():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## (.+)$", text, re.M).group(1) in (__version__, "Unreleased")
