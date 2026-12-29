"""Closure tests for docs/TOOL_PROGRESS.md against the live tool registry."""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.tools import build_registry  # noqa: E402


def _progress_text() -> str:
    return (ROOT / "docs" / "TOOL_PROGRESS.md").read_text(encoding="utf-8")


def test_progress_rows_match_build_registry_exactly() -> None:
    """Documentation has exactly one row per published tool, no duplicates or omissions."""
    text = _progress_text()
    rows = re.findall(r"^\|\s*\d+\s*\|\s*`([^`]+)`\s*\|", text, re.M)
    registry = build_registry(strict=True)
    assert len(registry) == 168
    assert len(rows) == len(registry)
    assert len(set(rows)) == len(rows), "duplicate tool rows in TOOL_PROGRESS.md"
    duplicated = [name for name, count in Counter(rows).items() if count > 1]
    assert duplicated == []
    assert set(rows) == set(registry.keys())
    assert sorted(rows) == sorted(registry.keys())


def test_known_limits_section_exists_and_is_not_empty() -> None:
    """TOOL_PROGRESS.md includes a consolidated 'Límites conocidos' section."""
    text = _progress_text()
    match = re.search(r"^##\s+Límites conocidos\s*$", text, re.M)
    assert match is not None
    section = text[match.end():]
    bullets = [line for line in section.splitlines() if line.strip().startswith("- ")]
    assert len(bullets) >= 5
