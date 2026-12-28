"""Tests for AI-facing image feedback, Python errors, and undo steps."""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from server.main import build_server
from server.tools import build_registry

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = PROJECT_ROOT / "blender_addon"
TEST_LOGGER = logging.getLogger("test-ai-feedback")


class FakeBridge:
    """Bridge stub returning one fixed response envelope."""

    def __init__(self, result: dict[str, Any]) -> None:
        self.response = {"id": "fake", "success": True, "result": result, "error": None}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, params))
        return self.response


def load_fake_addon(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[types.ModuleType, types.ModuleType, types.ModuleType, list[str]]:
    """Load the real addon handlers and executor with fake Blender modules."""
    undo_messages: list[str] = []

    def undo_push(message: str) -> None:
        undo_messages.append(message)

    bpy = types.ModuleType("bpy")
    bpy.ops = types.SimpleNamespace(  # type: ignore[attr-defined]
        ed=types.SimpleNamespace(undo_push=undo_push)
    )
    bmesh = types.ModuleType("bmesh")
    mathutils = types.ModuleType("mathutils")
    mathutils.Vector = tuple  # type: ignore[attr-defined]

    package = types.ModuleType("fake_blender_addon")
    package.__path__ = [str(ADDON_DIR)]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    monkeypatch.setitem(sys.modules, "bmesh", bmesh)
    monkeypatch.setitem(sys.modules, "mathutils", mathutils)
    monkeypatch.setitem(sys.modules, "fake_blender_addon", package)

    def load(name: str, path: Path) -> types.ModuleType:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        return module

    handlers = load("fake_blender_addon.handlers", ADDON_DIR / "handlers.py")
    package.handlers = handlers  # type: ignore[attr-defined]
    executor = load("fake_blender_addon.executor", ADDON_DIR / "executor.py")
    package.executor = executor  # type: ignore[attr-defined]
    return handlers, executor, bpy, undo_messages


@pytest.mark.asyncio
async def test_render_viewport_sends_image_content() -> None:
    raw_bytes = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    encoded = base64.b64encode(raw_bytes).decode("ascii")
    bridge = FakeBridge(
        {
            "success": True,
            "image_base64": f"data:image/png;base64,{encoded}",
            "format": "PNG",
        }
    )
    server = build_server(build_registry(), bridge, TEST_LOGGER)

    async with create_connected_server_and_client_session(server) as session:
        result = await session.call_tool("render_viewport_to_base64", {})

    assert result.isError is False
    assert len(result.content) == 2
    text_content, image_content = result.content
    assert text_content.type == "text"
    assert encoded not in text_content.text
    assert "format" in text_content.text
    assert "PNG" in text_content.text
    assert image_content.type == "image"
    assert image_content.mimeType == "image/png"
    assert base64.b64decode(image_content.data) == raw_bytes


@pytest.mark.parametrize("image_base64", [None, "not a data uri", 7])
@pytest.mark.asyncio
async def test_invalid_image_payload_stays_text_only(image_base64: Any) -> None:
    bridge = FakeBridge(
        {"success": True, "image_base64": image_base64, "format": "PNG"}
    )
    server = build_server(build_registry(), bridge, TEST_LOGGER)

    async with create_connected_server_and_client_session(server) as session:
        result = await session.call_tool("render_viewport_to_base64", {})

    assert result.isError is False
    assert len(result.content) == 1
    content = result.content[0]
    assert content.type == "text"
    assert json.loads(content.text) == bridge.response


def test_execute_python_success(monkeypatch: pytest.MonkeyPatch) -> None:
    _, executor, _, _ = load_fake_addon(monkeypatch)
    response = executor.dispatch_request(
        {"id": "c", "tool": "execute_python", "params": {"code": "print('hola')"}}
    )

    assert response["success"] is True
    assert response["result"] == {"stdout": "hola\n", "result": None, "errors": None}


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("print('antes')\nraise ValueError('roto')", "ValueError: roto"),
        ("print('antes')\nraise SystemExit(3)", "SystemExit: 3"),
    ],
)
def test_execute_python_failure_is_command_error(
    code: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, executor, _, _ = load_fake_addon(monkeypatch)
    response = executor.dispatch_request(
        {"id": "d", "tool": "execute_python", "params": {"code": code}}
    )

    assert response["success"] is False
    assert response["error"]["type"] == "PythonExecutionError"
    message = response["error"]["message"]
    assert expected in message
    assert "line 2" in message
    assert "antes" in message


def test_modifying_tools_create_undo_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers, executor, _, undo_messages = load_fake_addon(monkeypatch)

    def move(params: dict[str, Any]) -> dict[str, Any]:
        return {"moved": True}

    def scale(params: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("scale failed")

    def list_objects(params: dict[str, Any]) -> dict[str, Any]:
        return {"objects": []}

    monkeypatch.setitem(handlers.HANDLERS, "move_object", move)
    monkeypatch.setitem(handlers.HANDLERS, "scale_object", scale)
    monkeypatch.setitem(handlers.HANDLERS, "list_objects", list_objects)

    moved = executor.dispatch_request({"id": "1", "tool": "move_object", "params": {}})
    failed = executor.dispatch_request({"id": "2", "tool": "scale_object", "params": {}})
    listed = executor.dispatch_request({"id": "3", "tool": "list_objects", "params": {}})
    missing = executor.dispatch_request({"id": "4", "tool": "missing", "params": {}})

    assert moved["success"] is True
    assert failed["success"] is False
    assert listed["success"] is True
    assert missing["success"] is False
    assert undo_messages == ["MCP: move_object", "MCP: scale_object"]


def test_undo_push_failure_does_not_break_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handlers, executor, bpy, _ = load_fake_addon(monkeypatch)

    def move(params: dict[str, Any]) -> dict[str, Any]:
        return {"moved": True}

    def raising_undo_push(message: str) -> None:
        raise RuntimeError("undo failed")

    monkeypatch.setitem(handlers.HANDLERS, "move_object", move)
    monkeypatch.setattr(bpy.ops.ed, "undo_push", raising_undo_push)

    response = executor.dispatch_request({"id": "f", "tool": "move_object", "params": {}})
    assert response["success"] is True


def test_no_undo_tools_exist_in_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers, executor, _, _ = load_fake_addon(monkeypatch)
    missing = sorted(
        name for name in executor.NO_UNDO_TOOLS if name not in handlers.HANDLERS
    )
    assert missing == []
