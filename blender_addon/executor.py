"""Main-thread command execution for the AI MCP Blender addon."""

from __future__ import annotations

import asyncio
import threading
import traceback
from typing import Any

import bpy

try:
    import mathutils
except Exception:  # pragma: no cover - mathutils always exists inside Blender
    mathutils = None  # type: ignore[assignment]

from . import handlers

_MAIN_THREAD_ID = threading.get_ident()

# Tools that never change the scene. Any other tool gets its own undo step.
NO_UNDO_TOOLS = frozenset(
    {
        "check_scale_consistency",
        "compare_silhouette_bounds",
        "detect_overlaps",
        "evaluate_expression",
        "export_file",
        "find_objects",
        "generate_quality_report",
        "get_bounding_box",
        "get_landmarks",
        "get_material_info",
        "get_object_info",
        "get_scene_info",
        "install_addon",
        "list_collections",
        "list_keyframes",
        "list_lights",
        "list_materials",
        "list_modifiers",
        "list_nodes",
        "list_objects",
        "measure_between_landmarks",
        "render_viewport_to_base64",
        "suggest_model_improvements",
        "validate_model",
        "validate_scene_quality",
        "validate_symmetry",
    }
)

# Modes that intentionally change edit mode or manage it inside handlers._mesh_op.
_MODE_EXEMPT_TOOLS = frozenset(
    {
        "enter_edit_mode",
        "exit_edit_mode",
        "select_mesh_elements",
        "extrude",
        "loop_cut",
        "bevel",
        "subdivide",
        "merge_vertices",
        "set_vertex_position",
        "knife_cut",
        "inset_faces",
        "bridge_edge_loops",
        "flip_normals",
        "recalculate_normals",
    }
)


def _active_object() -> Any:
    """Return the active object without assuming a full UI context."""
    context = getattr(bpy, "context", None)
    obj = getattr(context, "object", None) if context is not None else None
    if obj is None and context is not None:
        view_layer = getattr(context, "view_layer", None)
        objects = getattr(view_layer, "objects", None)
        obj = getattr(objects, "active", None)
    return obj


def _ensure_object_mode(tool: str) -> None:
    """Leave non-OBJECT mode before a scene-changing tool runs."""
    if tool in NO_UNDO_TOOLS or tool in _MODE_EXEMPT_TOOLS:
        return
    if tool not in handlers.HANDLERS:
        return
    active = _active_object()
    if active is not None and getattr(active, "mode", "OBJECT") != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")


def _push_undo_step(tool: str) -> None:
    """Record one undo step so Ctrl+Z reverts exactly one tool call."""
    if tool in NO_UNDO_TOOLS or tool not in handlers.HANDLERS:
        return
    try:
        bpy.ops.ed.undo_push(message=f"MCP: {tool}")
    except Exception as exc:  # noqa: BLE001 - undo must never break a command.
        print(f"AI MCP Bridge could not record an undo step for {tool}: {exc}")


def _json_safe(value: Any) -> Any:
    """Convert Blender values into JSON-serializable Python types."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            if key is None or isinstance(key, (str, int, float, bool)):
                safe_key = key
            else:
                safe_key = str(key)
            result[safe_key] = _json_safe(item)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    if mathutils is not None:
        math_types = tuple(
            candidate
            for name in ("Vector", "Euler", "Quaternion", "Matrix", "Color")
            if isinstance(candidate := getattr(mathutils, name, None), type)
        )
        if math_types and isinstance(value, math_types):
            return [_json_safe(item) for item in value]
    bpy_types = getattr(bpy, "types", None)
    bpy_prop_array = getattr(bpy_types, "bpy_prop_array", None)
    if bpy_prop_array is not None and isinstance(value, bpy_prop_array):
        return [_json_safe(item) for item in value]
    if type(value).__name__ in {"bpy_prop_array", "IDPropertyArray"}:
        return [_json_safe(item) for item in value]
    bpy_struct = getattr(bpy_types, "bpy_struct", None)
    name = getattr(value, "name", None)
    if isinstance(name, str):
        if (bpy_struct is not None and isinstance(value, bpy_struct)) or type(
            value
        ).__module__.startswith("bpy"):
            return name
    return str(value)


def _error_response(
    request_id: str | None,
    error: str,
    message: str,
    code: int = 500,
    details: Any | None = None,
) -> dict[str, Any]:
    return {
        "id": request_id,
        "success": False,
        "result": None,
        "error": {
            "type": error,
            "message": message,
            "code": code,
            "details": details,
        },
    }


def _success_response(request_id: str | None, result: Any) -> dict[str, Any]:
    return {"id": request_id, "success": True, "result": result, "error": None}


def dispatch_request(request: dict[str, Any]) -> dict[str, Any]:
    """Validate and execute a command request on Blender's main thread.

    Args:
        request: Newline-delimited JSON request decoded into a dictionary.

    Returns:
        Structured response matching the addon socket protocol.
    """
    request_id = request.get("id") if isinstance(request, dict) else None
    try:
        if not isinstance(request, dict):
            raise handlers.CommandError("InvalidRequest", "Request must be a JSON object.", 400)
        tool = request.get("tool")
        if not isinstance(tool, str) or not tool:
            raise handlers.CommandError("InvalidRequest", "Request field 'tool' is required.", 400)
        params = request.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise handlers.CommandError("InvalidParams", "Request field 'params' must be an object.", 400)
        _ensure_object_mode(tool)
        try:
            result = handlers.dispatch(tool, params)
        finally:
            # Also after a failure: the tool may have changed part of the scene.
            _push_undo_step(tool)
        try:
            safe_result = _json_safe(result)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - never drop connection
            return _error_response(
                request_id,
                "SerializationError",
                f"Could not serialize result: {type(exc).__name__}: {exc}",
                500,
                None,
            )
        return _success_response(request_id, safe_result)
    except handlers.CommandError as exc:
        try:
            safe_details = _json_safe(exc.details)
        except (Exception, SystemExit) as details_exc:  # noqa: BLE001 - keep error structured
            safe_details = f"<unserializable details: {type(details_exc).__name__}>"
        return _error_response(request_id, exc.error, exc.message, exc.code, safe_details)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - Blender must never crash from remote input.
        return _error_response(
            request_id,
            exc.__class__.__name__,
            str(exc),
            500,
            traceback.format_exc(limit=12),
        )


async def execute_request(request: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
    """Execute a request on Blender's main thread from any async thread.

    Args:
        request: Command request dictionary.
        timeout: Maximum seconds to wait for command execution.

    Returns:
        Structured response dictionary.
    """
    if threading.get_ident() == _MAIN_THREAD_ID:
        return dispatch_request(request)

    loop = asyncio.get_running_loop()
    future: asyncio.Future[dict[str, Any]] = loop.create_future()

    def run_on_main_thread() -> None:
        response = dispatch_request(request)
        if not future.done():
            loop.call_soon_threadsafe(future.set_result, response)

    def timer_callback() -> None:
        try:
            run_on_main_thread()
        except Exception as exc:  # noqa: BLE001
            if not future.done():
                loop.call_soon_threadsafe(
                    future.set_result,
                    _error_response(
                        request.get("id"),
                        exc.__class__.__name__,
                        str(exc),
                        500,
                        traceback.format_exc(limit=12),
                    ),
                )
        return None

    bpy.app.timers.register(timer_callback, first_interval=0.0)

    try:
        return await asyncio.wait_for(future, timeout=timeout)
    except asyncio.TimeoutError:
        return _error_response(
            request.get("id"),
            "Timeout",
            f"Command did not complete within {timeout:.0f} seconds.",
            504,
        )
