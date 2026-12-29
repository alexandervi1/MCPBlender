"""Release metadata and tool-reference consistency tests for v1.1.0."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.tools import build_registry  # noqa: E402


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_version_metadata_is_consistent_at_1_1_0() -> None:
    """Package, server, addon, and lockfile versions all agree on 1.1.0."""
    pyproject = _read("pyproject.toml")
    project_version = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    assert project_version is not None
    server_version = re.search(
        r'(?m)^__version__\s*=\s*"([^"]+)"', _read("server/__init__.py")
    )
    compat_version = re.search(
        r'(?m)^__version__\s*=\s*"([^"]+)"', _read("blender_ai_mcp/__init__.py")
    )
    addon_tree = ast.parse(_read("blender_addon/__init__.py"))
    bl_info = None
    for node in addon_tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "bl_info":
                    bl_info = ast.literal_eval(node.value)
    assert bl_info is not None
    lock_text = _read("uv.lock")
    package_match = re.search(
        r'\[\[package\]\]\s+name = "blender-ai-mcp"\s+version = "([^"]+)"',
        lock_text,
    )
    assert project_version is not None and server_version is not None
    assert compat_version is not None and package_match is not None
    versions = {
        "pyproject": project_version.group(1),
        "server": server_version.group(1),
        "blender_ai_mcp": compat_version.group(1),
        "addon": ".".join(str(part) for part in bl_info["version"]),
        "uv.lock": package_match.group(1),
    }
    assert versions == {key: "1.1.0" for key in versions}

    requirements = _read("requirements.txt")
    for dependency in ("imageio>=2.30.0", "Pillow>=10.0.0"):
        assert dependency in requirements
    assert "numpy" not in requirements.lower()
    server_sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "server").rglob("*.py"))
    )
    assert "import numpy" not in server_sources
    assert "from numpy" not in server_sources
    assert "import imageio" not in server_sources
    assert "from imageio" not in server_sources


def test_tools_reference_has_exactly_current_168_tools_and_parameters() -> None:
    """docs/TOOLS.md lists each registered tool once with its current parameters."""
    text = _read("docs/TOOLS.md")
    rows = {}
    duplicates = []
    for line in text.splitlines():
        match = re.match(
            r"^\|\s*`([^`]+)`\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*$", line
        )
        if match:
            name, params, _description = match.groups()
            if name in rows:
                duplicates.append(name)
            rows[name] = params
    registry = build_registry(strict=True)
    assert len(registry) == 168
    assert duplicates == []
    assert len(rows) == 168
    assert set(rows) == set(registry)
    for name, spec in registry.items():
        expected = set(spec.input_schema.get("properties", {}).keys())
        documented = set(re.findall(r"`([^`]+)`", rows[name]))
        assert documented == expected, f"parameter mismatch for {name}"
