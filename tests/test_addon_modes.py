"""Tests for addon mode management without Blender."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = PROJECT_ROOT / "blender_addon"


class FakeObject:
    """Minimal Blender object with a switchable mode."""

    def __init__(self, name: str, mode: str = "OBJECT") -> None:
        self.name = name
        self.mode = mode
        self.selected = False

    def select_set(self, value: bool) -> None:
        self.selected = bool(value)


class FakeVector:
    """Iterable object mimicking mathutils.Vector."""

    def __init__(self, values: list[float]) -> None:
        self._values = tuple(values)

    def __iter__(self) -> Any:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __getitem__(self, index: int) -> float:
        return self._values[index]


def load_fake_addon(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[types.ModuleType, types.ModuleType, Any, list[str], list[str]]:
    """Load real handlers and executor with fake Blender modules."""
    mode_calls: list[str] = []
    undo_calls: list[str] = []
    active = FakeObject("Cube")
    context = types.SimpleNamespace(
        object=active,
        view_layer=types.SimpleNamespace(
            objects=types.SimpleNamespace(active=active)
        ),
    )

    def mode_set(mode: str) -> None:
        mode_calls.append(mode)
        context.object.mode = mode

    def undo_push(message: str) -> None:
        undo_calls.append(message)

    def failing_bevel(**kwargs: Any) -> None:
        raise RuntimeError(f"bevel failed: {kwargs}")

    bpy = types.ModuleType("bpy")
    bpy.context = context  # type: ignore[attr-defined]
    bpy.ops = types.SimpleNamespace(  # type: ignore[attr-defined]
        object=types.SimpleNamespace(mode_set=mode_set),
        ed=types.SimpleNamespace(undo_push=undo_push),
        mesh=types.SimpleNamespace(bevel=failing_bevel),
    )
    bmesh = types.ModuleType("bmesh")
    mathutils = types.ModuleType("mathutils")
    mathutils.Vector = FakeVector  # type: ignore[attr-defined]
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
    return handlers, executor, bpy, mode_calls, undo_calls


def test_scene_changing_tool_leaves_edit_mode_before_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handlers, executor, bpy, mode_calls, _ = load_fake_addon(monkeypatch)
    bpy.context.object.mode = "EDIT"
    observed: list[str] = []

    def move_object(params: dict[str, Any]) -> dict[str, Any]:
        observed.append(bpy.context.object.mode)
        return {"moved": True}

    monkeypatch.setitem(handlers.HANDLERS, "move_object", move_object)
    response = executor.dispatch_request(
        {"id": "1", "tool": "move_object", "params": {}}
    )
    assert response["success"] is True
    assert mode_calls == ["OBJECT"]
    assert observed == ["OBJECT"]


def test_list_objects_does_not_change_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers, executor, bpy, mode_calls, _ = load_fake_addon(monkeypatch)
    bpy.context.object.mode = "EDIT"
    observed: list[str] = []

    def list_objects(params: dict[str, Any]) -> list[dict[str, Any]]:
        observed.append(bpy.context.object.mode)
        return []

    monkeypatch.setitem(handlers.HANDLERS, "list_objects", list_objects)
    response = executor.dispatch_request(
        {"id": "2", "tool": "list_objects", "params": {}}
    )
    assert response["success"] is True
    assert mode_calls == []
    assert observed == ["EDIT"]


def test_failing_mesh_tool_restores_initial_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    _, executor, bpy, mode_calls, _ = load_fake_addon(monkeypatch)
    bpy.context.object.mode = "OBJECT"
    response = executor.dispatch_request(
        {"id": "3", "tool": "bevel", "params": {"width": 0.1}}
    )
    assert response["success"] is False
    assert response["error"]["type"] == "RuntimeError"
    assert bpy.context.object.mode == "OBJECT"
    assert mode_calls == ["EDIT", "OBJECT"]


def test_system_exit_in_handler_is_returned_as_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handlers, executor, _, _, _ = load_fake_addon(monkeypatch)

    def explode(params: dict[str, Any]) -> dict[str, Any]:
        raise SystemExit(3)

    monkeypatch.setitem(handlers.HANDLERS, "explode", explode)
    response = executor.dispatch_request(
        {"id": "4", "tool": "explode", "params": {}}
    )
    assert response["success"] is False
    assert response["error"]["type"] == "SystemExit"
    assert response["error"]["message"] == "3"


def test_vector_result_is_json_serializable(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers, executor, _, _, _ = load_fake_addon(monkeypatch)

    def vector_result(params: dict[str, Any]) -> dict[str, Any]:
        return {
            "value": FakeVector([1.0, 2.0, 3.0]),
            "nested": [FakeVector([4.0, 5.0])],
        }

    monkeypatch.setitem(handlers.HANDLERS, "vector_result", vector_result)
    response = executor.dispatch_request(
        {"id": "5", "tool": "vector_result", "params": {}}
    )
    assert response["success"] is True
    json.dumps(response)
    assert response["result"]["value"] == [1.0, 2.0, 3.0]
    assert response["result"]["nested"] == [[4.0, 5.0]]


def test_conversion_failure_returns_structured_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handlers, executor, _, _, _ = load_fake_addon(monkeypatch)

    class BrokenValue:
        def __str__(self) -> str:
            raise RuntimeError("cannot stringify")

    def broken_result(params: dict[str, Any]) -> dict[str, Any]:
        return {"bad": BrokenValue()}

    monkeypatch.setitem(handlers.HANDLERS, "broken_result", broken_result)
    response = executor.dispatch_request(
        {"id": "6", "tool": "broken_result", "params": {}}
    )
    assert response["success"] is False
    assert response["error"]["type"] == "SerializationError"
    json.dumps(response)
