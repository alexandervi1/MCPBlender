"""Blender command handlers used by the addon socket server."""

from __future__ import annotations

import ast
import builtins
import colorsys
import contextlib
import ctypes
import functools
import importlib
import io
import json
import math
import os
import sys
import threading
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bpy
import bmesh
import mathutils
from mathutils import Vector


class CommandError(Exception):
    """Structured command failure."""

    def __init__(self, error: str, message: str, code: int = 400, details: Any | None = None) -> None:
        super().__init__(message)
        self.error = error
        self.message = message
        self.code = code
        self.details = details


Handler = Callable[[dict[str, Any]], Any]

MAX_PREVIEW_SIDE = 1280


def _restore_mode_after_call(function: Any) -> Any:
    """Restore the active object's mode even if a handler raises."""

    @functools.wraps(function)
    def wrapper(params: dict[str, Any]) -> Any:
        context = getattr(bpy, "context", None)
        active = getattr(context, "object", None) if context is not None else None
        initial_mode = getattr(active, "mode", "OBJECT") if active is not None else "OBJECT"
        try:
            return function(params)
        finally:
            latest = getattr(getattr(bpy, "context", None), "object", None)
            if latest is not None and getattr(latest, "mode", "OBJECT") != initial_mode:
                bpy.ops.object.mode_set(mode=initial_mode)

    return wrapper


class _ExecutionTimeout(BaseException):
    """Raised asynchronously when Python execution exceeds its deadline."""


_SET_ASYNC_EXC = ctypes.pythonapi.PyThreadState_SetAsyncExc
_SET_ASYNC_EXC.argtypes = [ctypes.c_ulong, ctypes.py_object]
_SET_ASYNC_EXC.restype = ctypes.c_int


_SCRIPT_FILENAMES = frozenset({"<mcp_execute_python>", "<mcp_evaluate_expression>"})


def _frame_runs_script(frame: Any) -> bool:
    """Return true if a Python frame stack belongs to execute_python/evaluate_expression."""
    while frame is not None:
        if frame.f_code.co_filename in _SCRIPT_FILENAMES:
            return True
        frame = frame.f_back
    return False


def _run_with_time_limit(
    function: Callable[[], Any], timeout_seconds: float, label: str
) -> Any:
    """Run function with a watchdog thread and async exception only in script frames."""
    thread_id = int(threading.get_ident())
    lock = threading.Lock()
    stop_event = threading.Event()
    finished = False

    def watchdog() -> None:
        if stop_event.wait(timeout_seconds):
            return
        while not stop_event.is_set():
            with lock:
                if finished:
                    return
                if _frame_runs_script(sys._current_frames().get(thread_id)):
                    _SET_ASYNC_EXC(thread_id, _ExecutionTimeout)
            stop_event.wait(0.05)

    worker = threading.Thread(target=watchdog, name="mcp-time-limit", daemon=True)
    started = False
    timed_out = False
    result = None
    error = None
    while True:
        try:
            if not started:
                started = True
                worker.start()
                try:
                    result = function()
                except _ExecutionTimeout:
                    timed_out = True
                except BaseException as exc:
                    error = exc
            with lock:
                finished = True
                _SET_ASYNC_EXC(thread_id, ctypes.py_object())
            break
        except _ExecutionTimeout:
            timed_out = True
    stop_event.set()
    worker.join()
    if error is not None:
        raise error
    if timed_out:
        raise _ExecutionTimeout(f"{label} exceeded {timeout_seconds:.3g} seconds")
    return result


def _allowed_script_imports(value: Any) -> list[str]:
    supported = ["bmesh", "bpy", "json", "math", "mathutils", "os"]
    if value is None:
        return supported
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise CommandError(
            "InvalidParams",
            f"allowed_imports must be a list of strings from {supported}.",
            400,
        )
    roots = {item.split(".", 1)[0] for item in value if item}
    unknown = sorted(roots - set(supported))
    if unknown:
        raise CommandError(
            "InvalidParams",
            f"Unsupported imports requested: {unknown}. Use a subset of {supported}.",
            400,
        )
    return sorted(roots)


def _script_timeout(params: dict[str, Any], default: float, maximum: float) -> float:
    raw_value = params.get("timeout_seconds", default)
    try:
        timeout = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise CommandError(
            "InvalidParams", "timeout_seconds must be a number of seconds.", 400
        ) from exc
    if timeout <= 0 or timeout > maximum:
        raise CommandError(
            "InvalidParams",
            f"timeout_seconds must be greater than 0 and at most {maximum:g} seconds.",
            400,
        )
    return timeout


def dispatch(tool: str, params: dict[str, Any]) -> Any:
    """Dispatch a socket command to a Blender handler."""
    handler = HANDLERS.get(tool)
    if handler is None:
        raise CommandError("UnknownTool", f"Tool '{tool}' is not implemented.", 404)
    return handler(params)


def _object(name: str) -> bpy.types.Object:
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise CommandError("ObjectNotFound", f"Object '{name}' does not exist.", 404)
    return obj


def _hidden_state(obj: Any) -> list[str]:
    """Return active viewport-hide flags for an object."""
    states: list[str] = []
    if getattr(obj, "hide_viewport", False):
        states.append("hide_viewport=True")
    try:
        if obj.hide_get():
            states.append("hide_set(True)")
    except Exception:  # noqa: BLE001 - hide_get is unavailable without a view layer
        pass
    return states


def _raise_if_hidden(obj: Any, operation: str) -> None:
    """Reject hidden objects with instructions for showing them without changing state."""
    states = _hidden_state(obj)
    if not states:
        return
    advice: list[str] = []
    if "hide_viewport=True" in states:
        advice.append("set_object_visibility(viewport=True) or set obj.hide_viewport=False")
    if "hide_set(True)" in states:
        advice.append("obj.hide_set(False), Alt+H, or bpy.ops.object.hide_view_clear()")
    raise CommandError(
        "ObjectHidden",
        f"Object '{obj.name}' is hidden ({' and '.join(states)}); cannot {operation}. "
        f"Show it first with {'; '.join(advice)}. Visibility was not changed.",
        409,
    )


def _raise_if_shared_data(obj: Any, operation: str) -> None:
    """Reject objects whose data-block is shared with other objects."""
    data = getattr(obj, "data", None)
    if data is None:
        return
    sharing = [
        other.name
        for other in bpy.data.objects
        if other is not obj and getattr(other, "data", None) is data
    ]
    if not sharing:
        return
    names_text = ", ".join(sharing[:5])
    if len(sharing) > 5:
        names_text += f", ... ({len(sharing)} total)"
    raise CommandError(
        "SharedMesh",
        f"Cannot {operation} '{obj.name}': data '{data.name}' is shared with "
        f"{names_text}. Duplicate the object first with duplicate_object (or make the "
        "mesh single-user) and work on the independent copy.",
        409,
    )


def _restore_selection(previous_selection: list[Any], previous_active: Any) -> None:
    """Restore object-mode selection and active object."""
    bpy.ops.object.select_all(action="DESELECT")
    for item in previous_selection:
        if item.name in bpy.data.objects:
            item.select_set(True)
    if previous_active is not None and previous_active.name in bpy.data.objects:
        bpy.context.view_layer.objects.active = previous_active
    else:
        bpy.context.view_layer.objects.active = None


def _mesh_loose_component_count(mesh: Any) -> int:
    """Count connected vertex components in a mesh without changing it."""
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.verts.ensure_lookup_table()
        remaining = set(bm.verts)
        count = 0
        while remaining:
            count += 1
            seed = remaining.pop()
            stack = [seed]
            while stack:
                vertex = stack.pop()
                for edge in vertex.link_edges:
                    other = edge.other_vert(vertex)
                    if other in remaining:
                        remaining.remove(other)
                        stack.append(other)
        return count
    finally:
        bm.free()


def _material(name: str) -> bpy.types.Material:
    material = bpy.data.materials.get(name)
    if material is None:
        raise CommandError("MaterialNotFound", f"Material '{name}' does not exist.", 404)
    return material


def _slot_identity(slot: Any) -> tuple[str, str] | None:
    if slot is None:
        return None
    return (
        str(getattr(slot, "identifier", "")),
        str(getattr(slot, "target_id_type", "")),
    )


def _action_object_users(obj: Any) -> list[str]:
    animation = getattr(obj, "animation_data", None)
    action = getattr(animation, "action", None) if animation else None
    if action is None:
        return []
    users: list[str] = []
    for candidate in bpy.data.objects:
        other_anim = getattr(candidate, "animation_data", None)
        if other_anim and getattr(other_anim, "action", None) == action:
            users.append(candidate.name)
    return sorted(users)


def _shared_action_fields(obj: Any) -> dict[str, Any]:
    animation = getattr(obj, "animation_data", None)
    action = getattr(animation, "action", None) if animation else None
    if action is None:
        return {
            "action": None,
            "shared_action": False,
            "affected_objects": [],
            "warnings": [],
        }
    others = [name for name in _action_object_users(obj) if name != obj.name]
    warnings: list[str] = []
    if others:
        warnings.append(
            f"Action '{action.name}' is shared with {others}; this change affects them."
        )
    return {
        "action": action.name,
        "shared_action": bool(others),
        "affected_objects": others,
        "warnings": warnings,
    }


def _remove_fcurve_from_object(obj: Any, fc: Any) -> bool:
    animation = getattr(obj, "animation_data", None)
    action = getattr(animation, "action", None) if animation else None
    if action is None:
        return False
    if hasattr(action, "layers") and hasattr(action, "slots"):
        slot = getattr(animation, "action_slot", None)
        if slot is None:
            return False
        ident = _slot_identity(slot)
        for layer in action.layers:
            for strip in layer.strips:
                for channelbag in getattr(strip, "channelbags", []):
                    cb_slot = getattr(channelbag, "slot", None)
                    if slot is not None and _slot_identity(cb_slot) != ident:
                        continue
                    curves = channelbag.fcurves
                    for index in range(len(curves)):
                        if curves[index] == fc:
                            curves.remove(fc)
                            return True
        return False
    fcurves = getattr(action, "fcurves", None)
    if fcurves is not None:
        for index in range(len(fcurves)):
            if fcurves[index] == fc:
                fcurves.remove(fc)
                return True
    return False


def _get_fcurves(obj: bpy.types.Object) -> list[bpy.types.FCurve]:
    if not obj.animation_data or not obj.animation_data.action:
        return []
    action = obj.animation_data.action
    if hasattr(action, "layers") and hasattr(action, "slots"):
        slot = getattr(obj.animation_data, "action_slot", None)
        if slot is None:
            return []
        slot_ident = _slot_identity(slot)
        fcurves: list[Any] = []
        for layer in action.layers:
            for strip in layer.strips:
                for channelbag in getattr(strip, "channelbags", []):
                    cb_slot = getattr(channelbag, "slot", None)
                    if slot is not None and _slot_identity(cb_slot) != slot_ident:
                        continue
                    fcurves.extend(channelbag.fcurves)
        return fcurves
    if hasattr(action, "fcurves"):
        return list(action.fcurves)
    return []


def _vec(value: Any, default: tuple[float, float, float]) -> tuple[float, float, float]:
    if value is None:
        return default
    if isinstance(value, int | float):
        val = float(value)
        return (val, val, val)
    try:
        if len(value) == 1:
            val = float(value[0])
            return (val, val, val)
    except Exception:
        pass
    return tuple(float(item) for item in value[:3])


def _srgb_to_linear(channel: float) -> float:
    """Convert one sRGB channel in 0..1 to linear RGB."""
    if channel <= 0.04045:
        return channel / 12.92
    return ((channel + 0.055) / 1.055) ** 2.4


def _parse_color(value: Any) -> tuple[tuple[float, float, float, float], bool]:
    """Parse hex (sRGB->linear RGB) or linear RGB/RGBA tuples; alpha is never converted."""
    if isinstance(value, str):
        text = value.strip()
        hex_value = text[1:] if text.startswith("#") else text
        if len(hex_value) not in {3, 4, 6, 8}:
            raise CommandError(
                "InvalidColor",
                "Use #RGB, #RGBA, #RRGGBB, #RRGGBBAA or RGB/RGBA tuples in 0..1.",
                400,
            )
        try:
            if len(hex_value) in {3, 4}:
                hex_value = "".join(char * 2 for char in hex_value)
            raw_channels = [
                int(hex_value[index : index + 2], 16) / 255.0
                for index in range(0, len(hex_value), 2)
            ]
            channels = [_srgb_to_linear(channel) for channel in raw_channels[:3]]
            if len(raw_channels) == 4:
                channels.append(raw_channels[3])
        except ValueError as exc:
            raise CommandError("InvalidColor", f"Invalid hex color {value!r}.", 400) from exc
        has_alpha = len(channels) == 4
        if len(channels) == 3:
            channels.append(1.0)
        return (channels[0], channels[1], channels[2], channels[3]), has_alpha
    if not isinstance(value, list | tuple) or len(value) not in {3, 4}:
        raise CommandError(
            "InvalidColor",
            "Colors must be hex strings or RGB/RGBA tuples with 3 or 4 values in 0..1.",
            400,
        )
    channels = []
    for component in value:
        if isinstance(component, bool) or not isinstance(component, int | float):
            raise CommandError("InvalidColor", "Color components must be numbers in 0..1.", 400)
        number = float(component)
        if not math.isfinite(number) or number < 0.0 or number > 1.0:
            raise CommandError("InvalidColor", "Color components must be finite and in 0..1.", 400)
        channels.append(number)
    has_alpha = len(channels) == 4
    if len(channels) == 3:
        channels.append(1.0)
    return (channels[0], channels[1], channels[2], channels[3]), has_alpha


def _color(value: Any) -> tuple[float, float, float, float]:
    """Return an RGBA tuple validated from hex/tuple color input."""
    return _parse_color(value)[0]


def _is_close(v1: Any, v2: Any, tol: float = 0.001) -> bool:
    try:
        return all(abs(a - b) < tol for a, b in zip(v1, v2))
    except Exception:
        return False


def _object_summary(obj: bpy.types.Object) -> dict[str, Any]:
    if hasattr(obj, "bound_box") and obj.bound_box:
        center = list(_bounds_for(obj)["center"])
        matches = _is_close(obj.location, center, tol=0.001)
    else:
        center = list(obj.location)
        matches = True

    if obj.rotation_mode == "QUATERNION":
        rotation = list(obj.rotation_quaternion.to_euler("XYZ"))
    elif obj.rotation_mode == "AXIS_ANGLE":
        angle, axis_x, axis_y, axis_z = obj.rotation_axis_angle
        axis = Vector((axis_x, axis_y, axis_z))
        if axis.length > 1e-12:
            rotation = list(mathutils.Quaternion(axis, angle).to_euler("XYZ"))
        else:
            rotation = [0.0, 0.0, 0.0]
    else:
        rotation = list(obj.rotation_euler)
    return {
        "name": obj.name,
        "type": obj.type,
        "location": list(obj.location),
        "rotation": rotation,
        "scale": list(obj.scale),
        "visible": obj.visible_get(),
        "hide_viewport": obj.hide_viewport,
        "hide_render": obj.hide_render,
        "bounding_box_center": center,
        "origin_matches_center": matches,
    }


def _bounds_for(obj: bpy.types.Object) -> dict[str, Any]:
    corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    min_v = Vector((min(point.x for point in corners), min(point.y for point in corners), min(point.z for point in corners)))
    max_v = Vector((max(point.x for point in corners), max(point.y for point in corners), max(point.z for point in corners)))
    center = (min_v + max_v) / 2
    return {
        "name": obj.name,
        "min": list(min_v),
        "max": list(max_v),
        "center": list(center),
        "dimensions": list(max_v - min_v),
    }


def _metadata_key(namespace: str) -> str:
    return f"{namespace}:metadata"


def _read_metadata(obj: bpy.types.Object, namespace: str = "mcp") -> dict[str, Any]:
    raw = obj.get(_metadata_key(namespace))
    if isinstance(raw, str):
        with contextlib.suppress(Exception):
            decoded = json.loads(raw)
            if isinstance(decoded, dict):
                return decoded
    if isinstance(raw, dict):
        return dict(raw)
    return {}


def _write_metadata(obj: bpy.types.Object, metadata: dict[str, Any], namespace: str = "mcp", merge: bool = True) -> dict[str, Any]:
    current = _read_metadata(obj, namespace) if merge else {}
    current.update(metadata)
    obj[_metadata_key(namespace)] = json.dumps(current, ensure_ascii=False, default=str)
    for key, value in current.items():
        if isinstance(value, str | int | float | bool):
            obj[f"{namespace}:{key}"] = value
    return current


def _ensure_collection(name: str) -> bpy.types.Collection:
    collection = bpy.data.collections.get(name)
    if collection is None:
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)
    return collection


def _link_to_collection(obj: bpy.types.Object, collection_name: str) -> None:
    collection = _ensure_collection(collection_name)
    if obj.name not in {item.name for item in collection.objects}:
        collection.objects.link(obj)


def _assign_material_if_available(obj: bpy.types.Object, material_name: str | None) -> None:
    if material_name:
        obj.data.materials.append(_material(material_name))


def _operator_has_property(operator: Any, property_name: str) -> bool:
    """Return whether a bpy operator exposes a given RNA property."""
    try:
        return property_name in operator.get_rna_type().properties.keys()
    except Exception:
        return False


def _parent_keep_world_transform(obj: Any, parent: Any) -> None:
    """Parent an object while preserving its current world transform."""
    bpy.context.view_layer.update()
    world_matrix = obj.matrix_world.copy()
    obj.parent = parent
    if parent is not None:
        obj.matrix_parent_inverse = parent.matrix_world.inverted()
    else:
        obj.matrix_parent_inverse.identity()
    obj.matrix_world = world_matrix
    bpy.context.view_layer.update()


def _link_object(obj: bpy.types.Object, collection_name: str | None = None) -> bpy.types.Object:
    """Link an object without relying on a viewport operator context."""
    if collection_name:
        collection = _ensure_collection(collection_name)
    else:
        collection = bpy.context.collection or bpy.context.scene.collection
    if obj.name not in collection.objects:
        collection.objects.link(obj)
    return obj


def _shade_flat(obj: bpy.types.Object) -> None:
    if getattr(obj, "data", None) and hasattr(obj.data, "polygons"):
        for polygon in obj.data.polygons:
            polygon.use_smooth = False


def _material_named(
    name: str,
    color: Any = "#ffffff",
    *,
    metallic: float = 0.0,
    roughness: float = 0.6,
) -> bpy.types.Material:
    material = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    material.use_nodes = True
    material.diffuse_color = _color(color)
    bsdf = material.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        values = {
            "Base Color": material.diffuse_color,
            "Metallic": metallic,
            "Roughness": roughness,
            "Specular IOR Level": 0.45,
            "Specular": 0.45,
        }
        for socket, value in values.items():
            if socket in bsdf.inputs:
                bsdf.inputs[socket].default_value = value
    return material


def _box_object(
    name: str,
    size: tuple[float, float, float],
    location: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
    material: bpy.types.Material | None = None,
    collection_name: str | None = None,
) -> bpy.types.Object:
    sx, sy, sz = abs(size[0]) / 2, abs(size[1]) / 2, abs(size[2]) / 2
    verts = [
        (-sx, -sy, -sz),
        (sx, -sy, -sz),
        (sx, sy, -sz),
        (-sx, sy, -sz),
        (-sx, -sy, sz),
        (sx, -sy, sz),
        (sx, sy, sz),
        (-sx, sy, sz),
    ]
    faces = [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    if material:
        obj.data.materials.append(material)
    _shade_flat(obj)
    return _link_object(obj, collection_name)


def _plane_object(
    name: str,
    size: tuple[float, float, float],
    location: tuple[float, float, float],
    rotation: tuple[float, float, float],
    collection_name: str | None = None,
) -> bpy.types.Object:
    sx, sy = abs(size[0]) / 2, abs(size[1]) / 2
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata([(-sx, -sy, 0.0), (sx, -sy, 0.0), (sx, sy, 0.0), (-sx, sy, 0.0)], [], [(0, 1, 2, 3)])
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = rotation
    return _link_object(obj, collection_name)


def _lowpoly_cylinder_object(
    name: str,
    radius: float,
    depth: float,
    segments: int,
    location: tuple[float, float, float],
    material: bpy.types.Material | None = None,
    collection_name: str | None = None,
) -> bpy.types.Object:
    segments = max(3, int(segments))
    half = depth / 2
    verts = []
    for z in (-half, half):
        for index in range(segments):
            angle = math.tau * index / segments
            verts.append((radius * math.cos(angle), radius * math.sin(angle), z))
    top_center = len(verts)
    verts.append((0.0, 0.0, half))
    bottom_center = len(verts)
    verts.append((0.0, 0.0, -half))
    faces = []
    for index in range(segments):
        next_index = (index + 1) % segments
        faces.append((index, next_index, segments + next_index, segments + index))
        faces.append((top_center, segments + index, segments + next_index))
        faces.append((bottom_center, next_index, index))
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    if material:
        obj.data.materials.append(material)
    _shade_flat(obj)
    return _link_object(obj, collection_name)


def _cyl(
    name: str,
    location: Any,
    radius: float,
    depth: float,
    material: bpy.types.Material | None = None,
    segments: int = 48,
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> bpy.types.Object:
    obj = _lowpoly_cylinder_object(name, radius, depth, segments, location, material)
    obj.rotation_euler = rotation
    return obj


def _sphere(
    name: str,
    location: Any,
    radius: float,
    material: bpy.types.Material | None = None,
) -> bpy.types.Object:
    bpy.ops.mesh.primitive_uv_sphere_add(
        segments=32, ring_count=16, radius=radius, location=location
    )
    obj = bpy.context.object
    obj.name = name
    if material:
        obj.data.materials.append(material)
    _shade_flat(obj)
    return obj


def _cube(
    name: str,
    location: Any,
    size: Any,
    material: bpy.types.Material | None = None,
    orientation: Any = (0.0, 0.0, 0.0),
) -> bpy.types.Object:
    return _box_object(name, size, location, orientation, material)


def _torus(
    name: str,
    location: Any,
    major_radius: float,
    minor_radius: float,
    material: bpy.types.Material | None = None,
    orientation: Any = (0.0, 0.0, 0.0),
) -> bpy.types.Object:
    bpy.ops.mesh.primitive_torus_add(
        major_radius=major_radius,
        minor_radius=minor_radius,
        location=location,
        rotation=orientation,
    )
    obj = bpy.context.object
    obj.name = name
    if material:
        obj.data.materials.append(material)
    _shade_flat(obj)
    return obj


def _axis_index(axis: str) -> int:
    return {"X": 0, "Y": 1, "Z": 2}[axis]


def _hex_or_rgba(value: Any) -> tuple[float, float, float, float]:
    return _color(value)


def _landmark_object_name(name: str) -> str:
    return f"Landmark.{name}"


def _l11_landmark_logical_name(obj: bpy.types.Object) -> str:
    raw = obj.get("mcp:landmark_name")
    if isinstance(raw, str) and raw.strip():
        return raw
    return obj.name.removeprefix("Landmark.")


def _landmark_data(obj: bpy.types.Object) -> dict[str, Any]:
    world_location = obj.matrix_world.translation
    return {
        "name": _l11_landmark_logical_name(obj),
        "object_name": obj.name,
        "location": [float(v) for v in world_location],
        "local_location": [float(v) for v in obj.location],
        "category": str(obj.get("mcp:landmark_category", "default")),
        "target_object": obj.get("mcp:target_object"),
        "metadata": _read_metadata(obj, "landmark"),
        "hidden": bool(obj.hide_viewport or obj.hide_render or obj.hide_get()),
    }


def _l11_find_landmark(name: str) -> bpy.types.Object | None:
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "Landmark name must be a non-empty string.", 400)
    for obj in bpy.data.objects:
        if obj.get("mcp:is_landmark") is True and _l11_landmark_logical_name(obj) == name:
            return obj
    return None


def _get_landmark(name: str) -> bpy.types.Object:
    obj = _l11_find_landmark(name)
    if obj is None:
        raise CommandError("LandmarkNotFound", f"Landmark '{name}' does not exist.", 404)
    return obj


def _l11_allocate_object_name(preferred: str) -> str:
    if bpy.data.objects.get(preferred) is None:
        return preferred
    candidate = f"{preferred}_MCP"
    if bpy.data.objects.get(candidate) is None:
        return candidate
    index = 2
    while bpy.data.objects.get(f"{candidate}_{index}") is not None:
        index += 1
    return f"{candidate}_{index}"


def _l11_allocate_collection_name(preferred: str) -> str:
    if bpy.data.collections.get(preferred) is None:
        return preferred
    candidate = f"{preferred}_MCP"
    if bpy.data.collections.get(candidate) is None:
        return candidate
    index = 2
    while bpy.data.collections.get(f"{candidate}_{index}") is not None:
        index += 1
    return f"{candidate}_{index}"


def _l11_get_or_create_collection(preferred: str, role: str) -> bpy.types.Collection:
    for collection in bpy.data.collections:
        if (
            collection.get("mcp:tool_collection") is True
            and collection.get("mcp:collection_role") == role
        ):
            return collection
    name = _l11_allocate_collection_name(preferred)
    collection = bpy.data.collections.new(name)
    collection["mcp:tool_collection"] = True
    collection["mcp:collection_role"] = role
    bpy.context.scene.collection.children.link(collection)
    return collection


def _l11_allocate_material_name(preferred: str) -> str:
    if bpy.data.materials.get(preferred) is None:
        return preferred
    candidate = f"{preferred}_MCP"
    if bpy.data.materials.get(candidate) is None:
        return candidate
    index = 2
    while bpy.data.materials.get(f"{candidate}_{index}") is not None:
        index += 1
    return f"{candidate}_{index}"


def _l11_allocate_mesh_name(preferred: str) -> str:
    if bpy.data.meshes.get(preferred) is None:
        return preferred
    candidate = f"{preferred}_MCP"
    if bpy.data.meshes.get(candidate) is None:
        return candidate
    index = 2
    while bpy.data.meshes.get(f"{candidate}_{index}") is not None:
        index += 1
    return f"{candidate}_{index}"


def _l11_safe_vector(value: Any, label: str, length: int, *, nonnegative: bool = False) -> list[float]:
    if not isinstance(value, list | tuple) or len(value) != length:
        raise CommandError("InvalidParams", f"{label} must contain {length} numbers.", 400)
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int | float):
            raise CommandError("InvalidParams", f"{label} elements must be numbers.", 400)
        number = float(item)
        if not math.isfinite(number):
            raise CommandError("InvalidParams", f"{label} elements must be finite.", 400)
        if nonnegative and number < 0.0:
            raise CommandError("InvalidParams", f"{label} elements must be >= 0.", 400)
        result.append(number)
    return result


def _l11_optional_bool(params: dict[str, Any], key: str, default: bool) -> bool:
    raw = params.get(key, default)
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise CommandError("InvalidParams", f"{key} must be boolean.", 400)
    return raw


def _l11_require_number(value: Any, label: str, *, minimum: float | None = None,
                        maximum: float | None = None, strict_min: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CommandError("InvalidParams", f"{label} must be a finite number.", 400)
    number = float(value)
    if not math.isfinite(number):
        raise CommandError("InvalidParams", f"{label} must be finite.", 400)
    if minimum is not None:
        if strict_min and number <= minimum:
            raise CommandError("InvalidParams", f"{label} must be > {minimum}.", 400)
        if not strict_min and number < minimum:
            raise CommandError("InvalidParams", f"{label} must be >= {minimum}.", 400)
    if maximum is not None and number > maximum:
        raise CommandError("InvalidParams", f"{label} must be <= {maximum}.", 400)
    return number


def _l11_world_bounds(obj: Any) -> dict[str, Any]:
    points: list[Any] = []
    try:
        depsgraph = bpy.context.evaluated_depsgraph_get()
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            if mesh is not None and len(mesh.vertices) > 0:
                points = [evaluated.matrix_world @ vertex.co for vertex in mesh.vertices]
        finally:
            evaluated.to_mesh_clear()
    except Exception:
        points = []
    if not points:
        corners = getattr(obj, "bound_box", None)
        if corners:
            points = [obj.matrix_world @ Vector(corner) for corner in corners]
        else:
            origin = obj.matrix_world.translation
            points = [origin.copy()]
    min_values = [min(point[axis] for point in points) for axis in range(3)]
    max_values = [max(point[axis] for point in points) for axis in range(3)]
    center = [(min_values[axis] + max_values[axis]) / 2.0 for axis in range(3)]
    return {
        "name": obj.name,
        "min": min_values,
        "max": max_values,
        "center": center,
        "dimensions": [max_values[axis] - min_values[axis] for axis in range(3)],
    }


def _l11_image_preflight(path: Any, label: str = "image_path") -> tuple[str, Any]:
    if not isinstance(path, str) or not path.strip():
        raise CommandError("InvalidParams", f"{label} must be a non-empty path.", 400)
    absolute = os.path.abspath(path)
    if not os.path.isfile(absolute):
        raise CommandError("InvalidImage", f"Image file does not exist: '{path}'.", 400)
    try:
        image = bpy.data.images.load(absolute, check_existing=True)
    except Exception as exc:
        raise CommandError("InvalidImage", f"Could not load image '{path}': {exc}", 400) from exc
    if image.size[0] <= 0 or image.size[1] <= 0:
        raise CommandError("InvalidImage", f"Image '{path}' has invalid dimensions.", 400)
    return absolute, image


def _l11_configure_reference_material(
    material: Any,
    image: Any,
    opacity: float,
) -> None:
    material.use_nodes = True
    material.diffuse_color = (1.0, 1.0, 1.0, opacity)
    with contextlib.suppress(Exception):
        material.blend_method = "BLEND"
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    texture = nodes.new("ShaderNodeTexImage")
    texture.image = image
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    if "Alpha" in bsdf.inputs:
        bsdf.inputs["Alpha"].default_value = opacity


def _l11_apply_reference_lock(obj: Any, locked: bool, hide_select: bool) -> None:
    if locked:
        obj.lock_location = (True, True, True)
        obj.lock_rotation = (True, True, True)
        obj.lock_scale = (True, True, True)
        obj.hide_select = bool(hide_select)
    else:
        obj.lock_location = (False, False, False)
        obj.lock_rotation = (False, False, False)
        obj.lock_scale = (False, False, False)
        obj.hide_select = False


def _l11_ensure_reference_plane(
    preferred_name: str,
    key: str,
    view: str,
    image: Any,
    image_path: str,
    location: Any,
    scale: float,
    opacity: float,
    collection: Any,
    locked: bool,
    hide_select: bool,
) -> tuple[Any, bool, Any, list[float], list[float]]:
    existing = next(
        (
            obj
            for obj in bpy.data.objects
            if obj.type == "MESH"
            and obj.get("mcp:reference_plane") is True
            and obj.get("mcp:reference_key") == key
        ),
        None,
    )
    reused = existing is not None
    if existing is None:
        name = _l11_allocate_object_name(preferred_name)
        mesh = bpy.data.meshes.new(_l11_allocate_mesh_name(f"{name}_Mesh"))
        mesh["mcp:reference_mesh"] = True
        obj = bpy.data.objects.new(name, mesh)
        collection.objects.link(obj)
        obj["mcp:reference_plane"] = True
    else:
        obj = existing
        if obj.data is None or obj.type != "MESH":
            raise CommandError("InvalidObjectType", f"Marked reference '{obj.name}' is not a mesh.", 400)
        mesh = obj.data
    image_width, image_height = int(image.size[0]), int(image.size[1])
    base = float(scale)
    if image_width >= image_height:
        width = base
        height = base * float(image_height) / float(image_width)
    else:
        height = base
        width = base * float(image_width) / float(image_height)
    vertices = [
        (-width / 2.0, -height / 2.0, 0.0),
        (width / 2.0, -height / 2.0, 0.0),
        (width / 2.0, height / 2.0, 0.0),
        (-width / 2.0, height / 2.0, 0.0),
    ]
    mesh.clear_geometry()
    mesh.from_pydata(vertices, [], [(0, 1, 2, 3)])
    mesh.update()
    material = None
    stored_material_name = obj.get("mcp:reference_material")
    if isinstance(stored_material_name, str):
        candidate = bpy.data.materials.get(stored_material_name)
        if candidate is not None and candidate.get("mcp:reference_material") is True:
            material = candidate
    if material is None and mesh.materials:
        first = mesh.materials[0]
        if first is not None and first.get("mcp:reference_material") is True:
            material = first
    if material is None:
        material = bpy.data.materials.new(_l11_allocate_material_name(f"{obj.name}_Material"))
        material["mcp:reference_material"] = True
    _l11_configure_reference_material(material, image, opacity)
    mesh.materials.clear()
    mesh.materials.append(material)
    rotations = {
        "FRONT": (math.radians(90.0), 0.0, 0.0),
        "SIDE": (math.radians(90.0), 0.0, math.radians(90.0)),
        "TOP": (0.0, 0.0, 0.0),
        "BACK": (math.radians(90.0), 0.0, math.radians(180.0)),
        "CUSTOM": (0.0, 0.0, 0.0),
    }
    obj.location = Vector(location)
    obj.rotation_mode = "XYZ"
    obj.rotation_euler = rotations[view]
    obj.scale = (1.0, 1.0, 1.0)
    with contextlib.suppress(Exception):
        obj.show_transparent = True
    obj.display_type = "TEXTURED"
    obj["mcp:reference_image"] = image_path
    obj["mcp:reference_view"] = view
    obj["mcp:reference_key"] = key
    obj["mcp:reference_material"] = material.name
    obj["mcp:reference_scale"] = float(scale)
    obj["mcp:reference_opacity"] = float(opacity)
    _l11_apply_reference_lock(obj, locked, hide_select)
    bpy.context.view_layer.update()
    return obj, reused, material, [width, height], [image_width, image_height]


def create_object(params: dict[str, Any]) -> dict[str, Any]:
    """Create a mesh primitive."""
    object_type = params.get("object_type") or params.get("type", "cube")
    location = _vec(params.get("location"), (0.0, 0.0, 0.0))
    rotation = _vec(params.get("rotation"), (0.0, 0.0, 0.0))
    scale = _vec(params.get("scale"), (1.0, 1.0, 1.0))
    operations = {
        "cube": bpy.ops.mesh.primitive_cube_add,
        "sphere": bpy.ops.mesh.primitive_uv_sphere_add,
        "uv_sphere": bpy.ops.mesh.primitive_uv_sphere_add,
        "icosphere": bpy.ops.mesh.primitive_ico_sphere_add,
        "cylinder": bpy.ops.mesh.primitive_cylinder_add,
        "cone": bpy.ops.mesh.primitive_cone_add,
        "torus": bpy.ops.mesh.primitive_torus_add,
        "plane": bpy.ops.mesh.primitive_plane_add,
    }
    if object_type == "monkey":
        if "primitive_monkey_add" not in dir(bpy.ops.mesh):
            raise CommandError(
                "UnsupportedPrimitive",
                "Monkey primitive requires Blender's add mesh extra objects operator.",
                400,
            )
        op = bpy.ops.mesh.primitive_monkey_add
    else:
        op = operations.get(object_type)
    if op is None:
        raise CommandError("UnsupportedPrimitive", f"Primitive '{object_type}' is not supported.", 400)
    op(location=location, rotation=rotation)
    obj = bpy.context.object
    obj.scale = scale
    if params.get("name"):
        obj.name = params["name"]
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.origin_set(type='ORIGIN_GEOMETRY', center='BOUNDS')
    return {**_object_summary(obj), "object_type": object_type}


def delete_object(params: dict[str, Any]) -> dict[str, Any]:
    """Delete objects by name(s) or selection."""
    if params.get("selected"):
        targets = list(bpy.context.selected_objects)
        if not targets:
            raise CommandError(
                "NoObjectsSelected",
                "selected=True but no objects are selected; select objects or pass name/names.",
                400,
            )
    else:
        names_value = params.get("names")
        name_value = params.get("name")
        if names_value is not None:
            if not isinstance(names_value, list) or not names_value:
                raise CommandError(
                    "InvalidParams", "names must be a non-empty list of object names.", 400
                )
            names = names_value
        elif name_value is not None:
            names = [name_value]
        else:
            raise CommandError(
                "InvalidParams",
                "Provide name, names, or selected=True to delete objects.",
                400,
            )
        if any(not isinstance(name, str) or not name for name in names):
            raise CommandError("InvalidParams", "Object names must be non-empty strings.", 400)
        if len(set(names)) != len(names):
            raise CommandError("InvalidParams", "names must not contain duplicates.", 400)
        targets = [_object(name) for name in names]
    deleted_names = [obj.name for obj in targets]
    for obj in targets:
        bpy.data.objects.remove(obj, do_unlink=True)
    return {"deleted": deleted_names}


def duplicate_object(params: dict[str, Any]) -> dict[str, Any]:
    """Duplicate one object with a world-space offset."""
    obj = _object(params["name"])
    offset = Vector(_vec(params.get("offset"), (0.0, 0.0, 0.0)))
    bpy.context.view_layer.update()
    world_matrix = obj.matrix_world.copy()
    copy = obj.copy()
    if obj.data is not None:
        copy.data = obj.data.copy()
    copy.name = params.get("new_name") or f"{obj.name}_Copy"
    collections = list(obj.users_collection)
    if collections:
        for collection in collections:
            collection.objects.link(copy)
    else:
        target_collection = bpy.context.collection or bpy.context.scene.collection
        target_collection.objects.link(copy)
    new_world = world_matrix.copy()
    new_world.translation = new_world.translation + offset
    copy.matrix_world = new_world
    bpy.context.view_layer.update()
    return _object_summary(copy)


def move_object(params: dict[str, Any]) -> dict[str, Any]:
    """Move an object to an absolute or relative world location."""
    obj = _object(params["name"])
    location = params.get("location")
    offset = params.get("offset")
    relative = bool(params.get("relative", False))
    if location is None and offset is None:
        raise CommandError(
            "InvalidParams",
            "move_object requires either 'location' or 'offset'. "
            "Provide one world-space XYZ vector in meters.",
            400,
        )
    if location is not None and offset is not None:
        raise CommandError(
            "InvalidParams",
            "Provide either 'location' or 'offset', not both. "
            "Use offset for a delta or location for an absolute target.",
            400,
        )
    bpy.context.view_layer.update()
    world_matrix = obj.matrix_world.copy()
    if offset is not None:
        world_matrix.translation = world_matrix.translation + Vector(
            _vec(offset, (0.0, 0.0, 0.0))
        )
    elif relative:
        world_matrix.translation = world_matrix.translation + Vector(
            _vec(location, (0.0, 0.0, 0.0))
        )
    else:
        world_matrix.translation = Vector(_vec(location, (0.0, 0.0, 0.0)))
    obj.matrix_world = world_matrix
    bpy.context.view_layer.update()
    return _object_summary(obj)


def rotate_object(params: dict[str, Any]) -> dict[str, Any]:
    """Rotate an object in euler radians or quaternion (w, x, y, z) mode."""
    obj = _object(params["name"])
    raw_rotation = params.get("rotation")
    if not isinstance(raw_rotation, list | tuple):
        raise CommandError(
            "InvalidParams",
            "rotation must be 3 euler values (radians) or 4 quaternion values (w, x, y, z).",
            400,
        )
    try:
        values = [float(value) for value in raw_rotation]
    except (TypeError, ValueError) as exc:
        raise CommandError("InvalidParams", "rotation values must be numbers.", 400) from exc
    mode = str(params.get("mode", "euler")).lower()
    relative = bool(params.get("relative", False))
    if mode == "quaternion":
        if len(values) != 4:
            raise CommandError(
                "InvalidParams",
                f"mode='quaternion' requires 4 values (w, x, y, z); got {len(values)}.",
                400,
            )
        quaternion = mathutils.Quaternion(values)
        if quaternion.magnitude <= 0.0:
            raise CommandError(
                "InvalidParams", "Quaternion rotation cannot be all zeros.", 400
            )
        quaternion.normalize()
        if relative:
            bpy.context.view_layer.update()
            current = obj.matrix_basis.to_quaternion().normalized()
            quaternion = current @ quaternion
            quaternion.normalize()
        obj.rotation_mode = "QUATERNION"
        obj.rotation_quaternion = quaternion
    elif mode == "euler":
        if len(values) != 3:
            raise CommandError(
                "InvalidParams",
                f"mode='euler' requires 3 radians (X, Y, Z); got {len(values)}.",
                400,
            )
        if relative:
            bpy.context.view_layer.update()
            current = obj.matrix_basis.to_quaternion().normalized()
            delta = mathutils.Euler(values, "XYZ").to_quaternion()
            result_quaternion = (current @ delta).normalized()
            obj.rotation_mode = "XYZ"
            obj.rotation_euler = result_quaternion.to_euler("XYZ")
        else:
            obj.rotation_mode = "XYZ"
            obj.rotation_euler = values
    else:
        raise CommandError(
            "InvalidParams",
            f"mode must be 'euler' or 'quaternion'; got '{params.get('mode')}'.",
            400,
        )
    bpy.context.view_layer.update()
    return _object_summary(obj)


def scale_object(params: dict[str, Any]) -> dict[str, Any]:
    """Scale an object."""
    obj = _object(params["name"])
    scale = Vector(_vec(params.get("scale"), (1.0, 1.0, 1.0)))
    obj.scale = Vector(obj.scale) * scale if params.get("relative") else scale
    return _object_summary(obj)


def rename_object(params: dict[str, Any]) -> dict[str, Any]:
    """Rename an object."""
    obj = _object(params["name"])
    new_name = params.get("new_name")
    if not isinstance(new_name, str) or not new_name.strip():
        raise CommandError(
            "InvalidParams", "new_name must be a non-empty object name.", 400
        )
    old_name = obj.name
    if new_name != old_name:
        obj.name = new_name
    return {"old_name": old_name, "name": obj.name}


def list_objects(params: dict[str, Any]) -> list[dict[str, Any]]:
    """List objects in the active file."""
    return [_object_summary(obj) for obj in bpy.data.objects]


def get_object_info(params: dict[str, Any]) -> dict[str, Any]:
    """Return detailed object metadata."""
    obj = _object(params["name"])
    mesh = obj.data if obj.type == "MESH" else None
    return {
        **_object_summary(obj),
        "dimensions": list(obj.dimensions),
        "vertices": len(mesh.vertices) if mesh else 0,
        "faces": len(mesh.polygons) if mesh else 0,
        "modifiers": [modifier.name for modifier in obj.modifiers],
        "materials": [slot.material.name for slot in obj.material_slots if slot.material],
    }


def select_object(params: dict[str, Any]) -> dict[str, Any]:
    """Select or deselect one object."""
    obj = _object(params["name"])
    obj.select_set(bool(params.get("selected", True)))
    if params.get("active"):
        bpy.context.view_layer.objects.active = obj
    return _object_summary(obj)


def join_objects(params: dict[str, Any]) -> dict[str, Any]:
    """Join named mesh objects into the first named object."""
    names = params.get("names")
    if not isinstance(names, list) or len(names) < 2:
        raise CommandError(
            "InvalidParams", "join_objects requires at least two object names.", 400
        )
    if any(not isinstance(name, str) or not name for name in names):
        raise CommandError("InvalidParams", "names must contain non-empty strings.", 400)
    if len(set(names)) != len(names):
        raise CommandError("InvalidParams", "names must not contain duplicates.", 400)
    new_name = params.get("new_name")
    if new_name is not None and (not isinstance(new_name, str) or not new_name.strip()):
        raise CommandError("InvalidParams", "new_name must be non-empty when provided.", 400)
    objects = [_object(name) for name in names]
    for obj in objects:
        if obj.type != "MESH":
            raise CommandError(
                "InvalidObjectType",
                f"join_objects requires mesh objects; '{obj.name}' is {obj.type}. "
                "Convert or choose mesh targets.",
                400,
            )
        _raise_if_hidden(obj, "join_objects")
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        for obj in objects:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = objects[0]
        join_result = bpy.ops.object.join()
        if "FINISHED" not in join_result:
            raise CommandError(
                "JoinFailed",
                f"Blender did not join the selected meshes (result: {sorted(join_result)}).",
                500,
            )
    except Exception as exc:
        bpy.ops.object.select_all(action="DESELECT")
        for obj in previous_selection:
            if obj.name in bpy.data.objects:
                obj.select_set(True)
        bpy.context.view_layer.objects.active = previous_active
        if isinstance(exc, CommandError):
            raise
        raise CommandError("JoinFailed", f"Blender join failed: {exc}", 500) from exc
    joined = bpy.context.object
    if new_name:
        joined.name = new_name
    return _object_summary(joined)


def separate_object(params: dict[str, Any]) -> dict[str, Any]:
    """Separate mesh geometry by loose parts, material, or selection."""
    method_map = {
        "loose_parts": "LOOSE",
        "LOOSE": "LOOSE",
        "material": "MATERIAL",
        "MATERIAL": "MATERIAL",
        "selection": "SELECTED",
        "SELECTED": "SELECTED",
    }
    method = params.get("method")
    if method not in method_map:
        raise CommandError(
            "InvalidParams",
            f"method must be loose_parts, material, or selection; got '{method}'.",
            400,
        )
    obj = _object(params["name"])
    if obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"separate_object requires a mesh object; '{obj.name}' is {obj.type}.",
            400,
        )
    _raise_if_hidden(obj, "separate_object")
    if len(obj.data.vertices) == 0:
        raise CommandError(
            "EmptyMesh",
            f"Mesh object '{obj.name}' has no geometry to separate; create mesh data first.",
            400,
        )
    separated_type = method_map[method]
    if separated_type == "LOOSE" and _mesh_loose_component_count(obj.data) <= 1:
        raise CommandError(
            "NothingToSeparate",
            f"Nothing to separate in '{obj.name}' with method 'loose_parts': "
            "the mesh has no loose parts. Use method 'material' or 'selection', "
            "or edit the geometry first.",
            400,
        )
    if separated_type == "MATERIAL":
        used_materials = {polygon.material_index for polygon in obj.data.polygons}
        if len(used_materials) <= 1:
            raise CommandError(
                "NothingToSeparate",
                f"Nothing to separate in '{obj.name}' with method 'material': "
                "faces use only one material index. Assign at least two materials to faces first.",
                400,
            )
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        if method_map[method] == "SELECTED":
            bm = bmesh.from_edit_mesh(obj.data)
            if not (
                any(vertex.select for vertex in bm.verts)
                or any(edge.select for edge in bm.edges)
                or any(face.select for face in bm.faces)
            ):
                raise CommandError(
                    "NothingToSeparate",
                    f"Nothing selected in '{obj.name}' for method 'selection'; "
                    "select vertices, edges, or faces with select_mesh_elements first.",
                    400,
                )
        separate_result = bpy.ops.mesh.separate(type=method_map[method])
        if "FINISHED" not in separate_result:
            if "CANCELLED" in separate_result:
                raise CommandError(
                    "NothingToSeparate",
                    f"Nothing to separate in '{obj.name}' with method '{method}'; "
                    "check the selected geometry or choose another separation method.",
                    400,
                )
            raise CommandError(
                "SeparateFailed",
                f"Blender did not separate '{obj.name}' (result: {sorted(separate_result)}).",
                500,
            )
    except Exception as exc:
        current = bpy.context.object
        if current is not None and current.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.select_all(action="DESELECT")
        for item in previous_selection:
            if item.name in bpy.data.objects:
                item.select_set(True)
        bpy.context.view_layer.objects.active = (
            previous_active
            if previous_active and previous_active.name in bpy.data.objects
            else None
        )
        if isinstance(exc, CommandError):
            raise
        raise CommandError(
            "SeparateFailed", f"Blender could not separate '{obj.name}': {exc}", 500
        ) from exc
    finally:
        current = bpy.context.object
        if current is not None and current.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
    return {"objects": [item.name for item in bpy.context.selected_objects]}


def set_object_visibility(params: dict[str, Any]) -> dict[str, Any]:
    """Set object viewport and/or render visibility flags."""
    obj = _object(params["name"])
    viewport = params.get("viewport")
    render = params.get("render")
    if viewport is None and render is None:
        raise CommandError(
            "InvalidParams",
            "Provide viewport and/or render booleans to set object visibility.",
            400,
        )
    if viewport is not None and not isinstance(viewport, bool):
        raise CommandError("InvalidParams", "viewport must be a boolean.", 400)
    if render is not None and not isinstance(render, bool):
        raise CommandError("InvalidParams", "render must be a boolean.", 400)
    if viewport is not None:
        obj.hide_viewport = not viewport
    if render is not None:
        obj.hide_render = not render
    return _object_summary(obj)


def parent_object(params: dict[str, Any]) -> dict[str, Any]:
    """Parent or unparent an object, preserving world or local transform as requested."""
    child = _object(params["child"])
    parent_name = params.get("parent")
    parent = _object(parent_name) if parent_name else None
    if parent is child:
        raise CommandError(
            "InvalidParams",
            "An object cannot be parented to itself; choose another parent or omit parent.",
            400,
        )
    ancestor = parent
    while ancestor is not None:
        if ancestor == child:
            raise CommandError(
                "InvalidParams",
                f"Cannot parent '{child.name}' to its descendant '{parent.name}'; "
                "choose a non-descendant parent.",
                400,
            )
        ancestor = ancestor.parent
    keep_transform = bool(params.get("keep_transform", True))
    if keep_transform:
        _parent_keep_world_transform(child, parent)
    else:
        bpy.context.view_layer.update()
        child.parent = parent
        child.matrix_parent_inverse.identity()
        bpy.context.view_layer.update()
    return {"child": child.name, "parent": parent.name if parent else None}


def apply_transform(params: dict[str, Any]) -> dict[str, Any]:
    """Apply requested transform components to one object's data."""
    obj = _object(params["name"])
    flags = {
        "location": params.get("location", False),
        "rotation": params.get("rotation", False),
        "scale": params.get("scale", True),
    }
    for flag_name, flag_value in flags.items():
        if not isinstance(flag_value, bool):
            raise CommandError("InvalidParams", f"{flag_name} must be a boolean.", 400)
    _raise_if_hidden(obj, "apply_transform")
    if obj.type == "MESH" and obj.data is not None:
        sharing = [
            other.name
            for other in bpy.data.objects
            if other is not obj and other.data == obj.data
        ]
        if sharing:
            names_text = ", ".join(sharing[:5])
            if len(sharing) > 5:
                names_text += f", ... ({len(sharing)} total)"
            raise CommandError(
                "SharedMesh",
                f"Cannot apply transform to '{obj.name}': mesh '{obj.data.name}' is shared with "
                f"{names_text}. Duplicate the object first with duplicate_object (or make the mesh "
                "single-user) and apply the transform to the independent copy.",
                409,
            )
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        result = bpy.ops.object.transform_apply(
            location=flags["location"],
            rotation=flags["rotation"],
            scale=flags["scale"],
        )
        if "FINISHED" not in result:
            raise CommandError(
                "ApplyTransformFailed",
                f"Blender did not apply transform for '{obj.name}' (result: {sorted(result)}).",
                500,
            )
    except Exception as exc:
        if isinstance(exc, CommandError):
            raise
        raise CommandError(
            "ApplyTransformFailed", f"Blender could not apply transform: {exc}", 500
        ) from exc
    finally:
        bpy.ops.object.select_all(action="DESELECT")
        for item in previous_selection:
            if item.name in bpy.data.objects:
                item.select_set(True)
        bpy.context.view_layer.objects.active = (
            previous_active
            if previous_active and previous_active.name in bpy.data.objects
            else None
        )
    return _object_summary(obj)


def _parse_vector3(value: Any, label: str) -> tuple[float, float, float]:
    """Parse a 3-number XYZ vector with a clear parameter error."""
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise CommandError(
            "InvalidParams",
            f"{label} must be 3 numeric XYZ values in local object space (X/Y/Z, Z up).",
            400,
        )
    try:
        numbers = [float(item) for item in value]
    except (TypeError, ValueError) as exc:
        raise CommandError(
            "InvalidParams",
            f"{label} must contain numeric XYZ values (meters, local object space).",
            400,
        ) from exc
    if any(not math.isfinite(number) for number in numbers):
        raise CommandError("InvalidParams", f"{label} values must be finite numbers.", 400)
    return numbers[0], numbers[1], numbers[2]


def _require_number(
    value: Any,
    label: str,
    *,
    positive: bool = False,
    nonnegative: bool = False,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    """Validate a finite numeric parameter and optional bounds."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CommandError("InvalidParams", f"{label} must be a number.", 400)
    number = float(value)
    if not math.isfinite(number):
        raise CommandError("InvalidParams", f"{label} must be a finite number.", 400)
    if positive and number <= 0:
        raise CommandError("InvalidParams", f"{label} must be greater than 0.", 400)
    if nonnegative and number < 0:
        raise CommandError("InvalidParams", f"{label} must be non-negative.", 400)
    if minimum is not None and number < minimum:
        raise CommandError("InvalidParams", f"{label} must be at least {minimum:g}.", 400)
    if maximum is not None and number > maximum:
        raise CommandError("InvalidParams", f"{label} must be at most {maximum:g}.", 400)
    return number


def _require_integer(value: Any, label: str, *, minimum: int | None = None) -> int:
    """Validate an integer parameter and optional lower bound."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandError("InvalidParams", f"{label} must be an integer.", 400)
    if minimum is not None and value < minimum:
        raise CommandError("InvalidParams", f"{label} must be at least {minimum}.", 400)
    return value


def _validate_mesh_target(target: Any, operation: str, *, allow_empty: bool = False) -> None:
    """Validate a mesh target before changing mode or geometry."""
    target_type = getattr(target, "type", "MESH")
    if target_type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"{operation} requires a mesh object; '{target.name}' is {target_type}. "
            "Choose or convert a mesh object.",
            400,
        )
    _raise_if_hidden(target, operation)
    data = getattr(target, "data", None)
    if data is not None and not allow_empty and len(data.vertices) == 0:
        raise CommandError(
            "EmptyMesh",
            f"Mesh object '{target.name}' has no geometry for {operation}; "
            "add vertices and faces before using this tool.",
            400,
        )


def _selected_counts(bm: Any) -> dict[str, int]:
    """Return selected vertex, edge, and face counts in a bmesh."""
    return {
        "selected_vertices": sum(1 for vertex in bm.verts if vertex.select),
        "selected_edges": sum(1 for edge in bm.edges if edge.select),
        "selected_faces": sum(1 for face in bm.faces if face.select),
    }


def _require_selection(bm: Any, target: Any, operation: str, kind: str) -> None:
    """Require a non-empty selection of the requested mesh element kind."""
    if kind == "verts":
        selected = any(vertex.select for vertex in bm.verts)
        label = "vertices"
        hint = "Select vertices with select_mesh_elements first."
    elif kind == "edges":
        selected = any(edge.select for edge in bm.edges)
        label = "edges"
        hint = "Select edges with select_mesh_elements first, or use affect='vertices'."
    elif kind == "faces":
        selected = any(face.select for face in bm.faces)
        label = "faces"
        hint = "Select faces with select_mesh_elements first."
    else:
        selected = (
            any(vertex.select for vertex in bm.verts)
            or any(edge.select for edge in bm.edges)
            or any(face.select for face in bm.faces)
        )
        label = "mesh elements"
        hint = "Select faces, edges, or vertices with select_mesh_elements first."
    if not selected:
        raise CommandError(
            "EmptySelection",
            f"No {label} are selected in '{target.name}' for {operation}; {hint}",
            400,
        )


def _mesh_counts_payload(target: Any) -> dict[str, int]:
    """Return current vertex, edge, and face counts for a mesh object."""
    data = getattr(target, "data", None)
    if data is None:
        return {"vertices": 0, "edges": 0, "faces": 0}
    return {
        "vertices": len(data.vertices),
        "edges": len(data.edges),
        "faces": len(data.polygons),
    }


def enter_edit_mode(params: dict[str, Any]) -> dict[str, Any]:
    """Enter edit mode on a named mesh or the active mesh object."""
    name = params.get("name")
    target = _object(name) if name else bpy.context.object
    if target is None:
        raise CommandError(
            "NoActiveObject",
            "No active object to edit; pass 'name' or activate a mesh object first.",
            400,
        )
    _validate_mesh_target(target, "enter_edit_mode")
    active = bpy.context.object
    if active is target and target.mode == "EDIT":
        return {"mode": "EDIT", "object": target.name, **_mesh_counts_payload(target)}
    if active is not None and active.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = target
    target.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    return {"mode": target.mode, "object": target.name, **_mesh_counts_payload(target)}


def exit_edit_mode(params: dict[str, Any]) -> dict[str, Any]:
    """Exit edit mode back to OBJECT mode safely."""
    active = bpy.context.object
    if active is None:
        return {"mode": "OBJECT", "object": None}
    if active.mode != "EDIT":
        return {"mode": active.mode, "object": active.name}
    bpy.ops.object.mode_set(mode="OBJECT")
    return {"mode": active.mode, "object": active.name}


def _mesh_op(name: str, params: dict[str, Any]) -> dict[str, Any]:
    """Run a named mesh operator in edit mode with local-space validation."""
    active = bpy.context.object
    target = _object(params["name"]) if params.get("name") else active
    if target is None:
        raise CommandError(
            "NoActiveObject",
            "No active mesh object is available; pass 'name' or activate a mesh object first.",
            400,
        )
    _validate_mesh_target(target, name)
    if name == "knife_cut":
        raise CommandError(
            "UnsupportedOperation",
            "knife_cut with freehand point lists is a limited operation and is not supported "
            "reliably in this background addon. points use local object-space XYZ meters "
            "(X/Y/Z, Z up). Use loop_cut, subdivide, or inset_faces for common topology edits, "
            "or execute_python with bmesh.ops.bisect_plane(plane_co=..., plane_no=...) for an "
            "explicit plane cut.",
            400,
        )

    validated: dict[str, Any] = {}
    if name == "select_mesh_elements":
        mode = params.get("mode", "indices")
        if mode not in {"indices", "all", "none", "invert"}:
            raise CommandError(
                "InvalidParams",
                f"mode must be 'indices', 'all', 'none', or 'invert'; got '{mode}'.",
                400,
            )
        raw_element_type = params.get("element_type")
        element_type: str | None = None
        if raw_element_type is None:
            if mode in {"indices", "invert"}:
                raise CommandError(
                    "InvalidParams",
                    "element_type is required when mode is 'indices' or 'invert'; "
                    "use vertex, edge, or face.",
                    400,
                )
        else:
            element_type = str(raw_element_type).upper()
            if element_type not in {"VERTEX", "VERT", "EDGE", "FACE"}:
                raise CommandError(
                    "InvalidParams",
                    f"Unsupported element_type '{raw_element_type}'; "
                    "use vertex, edge, or face.",
                    400,
                )
        indices = params.get("indices")
        if mode == "indices":
            if not isinstance(indices, list) or not indices:
                raise CommandError(
                    "InvalidParams",
                    "indices must be a non-empty list of integer indices when mode is 'indices'.",
                    400,
                )
            validated["indices"] = [
                _require_integer(index, "indices", minimum=0) for index in indices
            ]
        elif indices is not None:
            raise CommandError(
                "InvalidParams",
                "indices are only used with mode='indices'; omit indices for all/none/invert.",
                400,
            )
        validated["element_type"] = element_type
        validated["mode"] = mode
    elif name == "extrude":
        raw_axis = params.get("axis")
        if raw_axis is None:
            axis = (0.0, 0.0, 1.0)
        else:
            axis = _parse_vector3(raw_axis, "axis")
        magnitude = math.sqrt(sum(component * component for component in axis))
        if magnitude == 0:
            raise CommandError(
                "InvalidParams",
                "axis must be a non-zero local-space XYZ vector in meters.",
                400,
            )
        distance = _require_number(params.get("distance", 1.0), "distance")
        validated["axis"] = axis
        validated["distance"] = distance
        validated["vector"] = tuple(component / magnitude * distance for component in axis)
    elif name == "loop_cut":
        if "edge_index" not in params:
            raise CommandError(
                "InvalidParams",
                "edge_index is required and is a 0-based local mesh edge index.",
                400,
            )
        validated["edge_index"] = _require_integer(params["edge_index"], "edge_index", minimum=0)
        validated["cuts"] = _require_integer(params.get("cuts", 1), "cuts", minimum=1)
        validated["slide"] = _require_number(
            params.get("slide", 0.0), "slide", minimum=-1.0, maximum=1.0
        )
    elif name == "bevel":
        if "width" not in params:
            raise CommandError(
                "InvalidParams", "width is required in local object-space meters.", 400
            )
        validated["width"] = _require_number(params["width"], "width", positive=True)
        validated["segments"] = _require_integer(params.get("segments", 1), "segments", minimum=1)
        affect = params.get("affect", "edges")
        if not isinstance(affect, str) or affect.lower() not in {"edges", "vertices"}:
            raise CommandError(
                "InvalidParams", "affect must be 'edges' or 'vertices'.", 400
            )
        validated["affect"] = affect.upper()
    elif name == "subdivide":
        validated["cuts"] = _require_integer(params.get("cuts", 1), "cuts", minimum=1)
    elif name == "merge_vertices":
        method = params.get("method")
        if method not in {"by_distance", "BY_DISTANCE", "center", "CENTER"}:
            raise CommandError(
                "InvalidParams", f"method must be by_distance or center; got '{method}'.", 400
            )
        normalized_method = "BY_DISTANCE" if method.upper() == "BY_DISTANCE" else "CENTER"
        distance = params.get("distance")
        if normalized_method == "BY_DISTANCE":
            if distance is None:
                raise CommandError(
                    "InvalidParams",
                    "distance is required for by_distance merging and uses local "
                    "object-space meters.",
                    400,
                )
            validated["distance"] = _require_number(distance, "distance", nonnegative=True)
        elif distance is not None:
            raise CommandError(
                "InvalidParams",
                "distance only applies to method='by_distance'; omit it for center merging.",
                400,
            )
        validated["method"] = normalized_method
    elif name == "set_vertex_position":
        if "index" not in params:
            raise CommandError("InvalidParams", "index is required for set_vertex_position.", 400)
        validated["index"] = _require_integer(params["index"], "index", minimum=0)
        if "position" not in params:
            raise CommandError(
                "InvalidParams", "position is required as local object-space XYZ meters.", 400
            )
        validated["position"] = _parse_vector3(params["position"], "position")
    elif name == "inset_faces":
        if "thickness" not in params:
            raise CommandError("InvalidParams", "thickness is required in local meters.", 400)
        validated["thickness"] = _require_number(params["thickness"], "thickness", positive=True)
        validated["depth"] = _require_number(params.get("depth", 0.0), "depth")
    elif name == "bridge_edge_loops":
        for key in ("loop_a", "loop_b"):
            value = params.get(key)
            if not isinstance(value, list) or len(value) < 2:
                raise CommandError(
                    "InvalidParams",
                    f"{key} must be a list of at least two local mesh edge indices.",
                    400,
                )
            validated[key] = [_require_integer(index, key, minimum=0) for index in value]
        all_indices = validated["loop_a"] + validated["loop_b"]
        if len(set(all_indices)) != len(all_indices):
            raise CommandError(
                "InvalidParams", "loop_a and loop_b must not contain duplicate edges.", 400
            )
    elif name == "recalculate_normals":
        outside = params.get("outside", True)
        if not isinstance(outside, bool):
            raise CommandError("InvalidParams", "outside must be a boolean.", 400)
        validated["outside"] = outside

    initial_target_edit = (
        active is not None
        and active == target
        and getattr(active, "mode", "OBJECT") == "EDIT"
    )
    if active is not None and active.mode != "OBJECT" and not initial_target_edit:
        bpy.ops.object.mode_set(mode="OBJECT")
    if bpy.context.object != target:
        for obj in list(bpy.context.selected_objects):
            if obj != target:
                obj.select_set(False)
        bpy.context.view_layer.objects.active = target
    if hasattr(target, "select_set"):
        target.select_set(True)
    if target.mode != "EDIT":
        bpy.ops.object.mode_set(mode="EDIT")

    result_payload: dict[str, Any] = {"operation": name, "object": target.name}
    try:
        mesh_data = getattr(target, "data", None)
        bm = None
        if mesh_data is not None:
            bm = bmesh.from_edit_mesh(mesh_data)
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            bm.faces.ensure_lookup_table()
        if name == "select_mesh_elements":
            mode = validated["mode"]
            element_type = validated["element_type"]
            if mode in {"all", "none"}:
                action = "SELECT" if mode == "all" else "DESELECT"
                bpy.ops.mesh.select_all(action=action)
                bm = bmesh.from_edit_mesh(target.data)
                bm.verts.ensure_lookup_table()
                bm.edges.ensure_lookup_table()
                bm.faces.ensure_lookup_table()
                result_payload.update({"selection": mode, **_selected_counts(bm)})
            elif mode == "invert":
                attribute = {
                    "VERTEX": "verts",
                    "VERT": "verts",
                    "EDGE": "edges",
                    "FACE": "faces",
                }[element_type]
                collection = getattr(bm, attribute)
                for item in collection:
                    item.select = not item.select
                if attribute == "verts":
                    for edge in bm.edges:
                        edge.select = False
                    for face in bm.faces:
                        face.select = False
                elif attribute == "edges":
                    for vertex in bm.verts:
                        vertex.select = any(edge.select for edge in vertex.link_edges)
                    for face in bm.faces:
                        face.select = False
                else:
                    for vertex in bm.verts:
                        vertex.select = any(face.select for face in vertex.link_faces)
                    for edge in bm.edges:
                        edge.select = any(face.select for face in edge.link_faces)
                bmesh.update_edit_mesh(target.data)
                result_payload.update({"selection": mode, **_selected_counts(bm)})
            else:
                element_map = {"VERTEX": "verts", "VERT": "verts", "EDGE": "edges", "FACE": "faces"}
                label_map = {"verts": "Vertex", "edges": "Edge", "faces": "Face"}
                attribute = element_map[element_type]
                label = label_map[attribute]
                collection = getattr(bm, attribute)
                count = len(collection)
                for index in validated["indices"]:
                    if not 0 <= index < count:
                        raise CommandError(
                            "InvalidParams",
                            f"{label} index {index} is out of range (0-{count - 1}).",
                            400,
                        )
                for vert in bm.verts:
                    vert.select = False
                for edge in bm.edges:
                    edge.select = False
                for face in bm.faces:
                    face.select = False
                if attribute == "verts":
                    for index in validated["indices"]:
                        bm.verts[index].select = True
                elif attribute == "edges":
                    for index in validated["indices"]:
                        edge = bm.edges[index]
                        edge.select = True
                        for vertex in edge.verts:
                            vertex.select = True
                else:
                    for index in validated["indices"]:
                        face = bm.faces[index]
                        face.select = True
                        for vertex in face.verts:
                            vertex.select = True
                        for edge in face.edges:
                            edge.select = True
                bmesh.update_edit_mesh(target.data)
                result_payload.update(
                    {
                        "selection": "indices",
                        "selected": list(validated["indices"]),
                        **_selected_counts(bm),
                    }
                )
        elif name == "extrude":
            _require_selection(bm, target, name, "any")
            local_vector = Vector(validated["vector"])
            world_vector = target.matrix_world.to_3x3() @ local_vector
            extrude_result = bpy.ops.mesh.extrude_region_move(
                TRANSFORM_OT_translate={"value": tuple(world_vector)}
            )
            if "FINISHED" not in extrude_result:
                raise CommandError(
                    "ExtrudeFailed",
                    f"Blender did not extrude selected geometry on '{target.name}'.",
                    500,
                )
            result_payload["vector"] = list(local_vector)
            result_payload["world_vector"] = list(world_vector)
        elif name == "loop_cut":
            edge_index = validated["edge_index"]
            if not 0 <= edge_index < len(bm.edges):
                raise CommandError(
                    "InvalidParams",
                    f"Edge index {edge_index} is out of range (0-{len(bm.edges) - 1}).",
                    400,
                )
            cuts = validated["cuts"]
            slide = validated["slide"]
            ring: set[Any] = set()
            start = bm.edges[edge_index]
            ring.add(start)
            queue = [start]
            while queue:
                edge = queue.pop()
                edge_verts = set(edge.verts)
                for face in edge.link_faces:
                    if len(face.edges) != 4:
                        continue
                    opposite = next(
                        (
                            other
                            for other in face.edges
                            if other is not edge and not (set(other.verts) & edge_verts)
                        ),
                        None,
                    )
                    if opposite is not None and opposite not in ring:
                        ring.add(opposite)
                        queue.append(opposite)
            ring_edges = list(ring)
            reference_direction = Vector((1.0, 0.0, 0.0))
            if ring_edges:
                reference_edge = ring_edges[0]
                direction = reference_edge.verts[1].co - reference_edge.verts[0].co
                if direction.length > 1e-12:
                    reference_direction = direction
            original_edges: list[tuple[Vector, Vector]] = []
            for edge in ring_edges:
                start_point = edge.verts[0].co.copy()
                end_point = edge.verts[1].co.copy()
                if (end_point - start_point).dot(reference_direction) < 0:
                    start_point, end_point = end_point, start_point
                original_edges.append((start_point, end_point))
            subdivide_result = bmesh.ops.subdivide_edges(
                bm, edges=ring_edges, cuts=cuts, use_grid_fill=True
            )
            if slide != 0.0:
                new_vertices = [
                    geom for geom in subdivide_result.get("geom_split", []) if hasattr(geom, "co")
                ]
                per_edge: dict[int, list[tuple[float, Any]]] = {
                    index: [] for index in range(len(original_edges))
                }
                for vertex in new_vertices:
                    best_index = 0
                    best_distance: float | None = None
                    best_t = 0.0
                    for index, (edge_start, edge_end) in enumerate(original_edges):
                        edge_direction = edge_end - edge_start
                        length_sq = edge_direction.length_squared
                        if length_sq <= 1e-12:
                            continue
                        t_value = max(
                            0.0,
                            min(1.0, (vertex.co - edge_start).dot(edge_direction) / length_sq),
                        )
                        closest = edge_start + edge_direction * t_value
                        distance = (vertex.co - closest).length
                        if best_distance is None or distance < best_distance:
                            best_index = index
                            best_distance = distance
                            best_t = t_value
                    per_edge[best_index].append((best_t, vertex))
                for index, items in per_edge.items():
                    if not items:
                        continue
                    edge_start, edge_end = original_edges[index]
                    items.sort(key=lambda pair: pair[0])
                    for cut_index, (_, vertex) in enumerate(items):
                        base_t = (cut_index + 1) / (cuts + 1)
                        new_t = base_t + slide * (1.0 / (cuts + 1))
                        new_t = max(0.001, min(0.999, new_t))
                        vertex.co = edge_start + (edge_end - edge_start) * new_t
            bmesh.update_edit_mesh(target.data)
            result_payload.update({"edge_index": edge_index, "cuts": cuts, "slide": slide})
        elif name == "bevel":
            if bm is not None:
                _require_selection(
                    bm,
                    target,
                    name,
                    "edges" if validated["affect"] == "EDGES" else "verts",
                )
            bevel_result = bpy.ops.mesh.bevel(
                offset=validated["width"],
                segments=validated["segments"],
                affect=validated["affect"],
            )
            if "FINISHED" not in bevel_result:
                raise CommandError(
                    "BevelFailed",
                    f"Blender did not bevel selected geometry on '{target.name}'.",
                    500,
                )
            result_payload.update(
                {
                    "width": validated["width"],
                    "segments": validated["segments"],
                    "affect": validated["affect"],
                }
            )
        elif name == "subdivide":
            _require_selection(bm, target, name, "any")
            before_vertices = len(bm.verts)
            subdivide_result = bpy.ops.mesh.subdivide(number_cuts=validated["cuts"])
            if "FINISHED" not in subdivide_result:
                raise CommandError(
                    "SubdivideFailed",
                    f"Blender did not subdivide selected geometry on '{target.name}'.",
                    500,
                )
            check_bm = bmesh.from_edit_mesh(target.data)
            if len(check_bm.verts) <= before_vertices:
                raise CommandError(
                    "EmptySelection",
                    f"No selected edges or faces in '{target.name}' were subdivided; "
                    "select edges or faces with select_mesh_elements first.",
                    400,
                )
            result_payload["cuts"] = validated["cuts"]
        elif name == "merge_vertices":
            _require_selection(bm, target, name, "verts")
            before_vertices = len(bm.verts)
            if validated["method"] == "BY_DISTANCE":
                merge_result = bpy.ops.mesh.remove_doubles(threshold=validated["distance"])
            else:
                merge_result = bpy.ops.mesh.merge(type="CENTER")
            if "FINISHED" not in merge_result:
                raise CommandError(
                    "NothingToMerge",
                    f"Nothing to merge in '{target.name}'; "
                    "select at least two vertices or adjust distance.",
                    400,
                )
            check_bm = bmesh.from_edit_mesh(target.data)
            result_payload["removed_vertices"] = max(0, before_vertices - len(check_bm.verts))
            result_payload["method"] = validated["method"]
        elif name == "set_vertex_position":
            index = validated["index"]
            if not 0 <= index < len(bm.verts):
                raise CommandError(
                    "InvalidParams",
                    f"Vertex index {index} is out of range (0-{len(bm.verts) - 1}).",
                    400,
                )
            bm.verts[index].co = Vector(validated["position"])
            bmesh.update_edit_mesh(target.data)
            result_payload.update(
                {"index": index, "position": list(validated["position"])}
            )
        elif name == "inset_faces":
            _require_selection(bm, target, name, "faces")
            inset_result = bpy.ops.mesh.inset(
                thickness=validated["thickness"], depth=validated["depth"]
            )
            if "FINISHED" not in inset_result:
                raise CommandError(
                    "InsetFailed",
                    f"Blender did not inset selected faces on '{target.name}'.",
                    500,
                )
            result_payload.update(
                {"thickness": validated["thickness"], "depth": validated["depth"]}
            )
        elif name == "bridge_edge_loops":
            all_indices = validated["loop_a"] + validated["loop_b"]
            edge_count = len(bm.edges)
            for index in all_indices:
                if not 0 <= index < edge_count:
                    raise CommandError(
                        "InvalidParams",
                        f"Edge index {index} is out of range (0-{edge_count - 1}).",
                        400,
                    )
            bridge_edges = [bm.edges[index] for index in all_indices]
            before_faces = len(bm.faces)
            try:
                bmesh.ops.bridge_loops(bm, edges=bridge_edges)
            except Exception as exc:  # noqa: BLE001 - expose clear geometry guidance
                raise CommandError(
                    "NothingToBridge",
                    f"Could not bridge loops on '{target.name}': {exc}. Provide two compatible "
                    "closed edge loops with matching edge counts.",
                    400,
                ) from exc
            bmesh.update_edit_mesh(target.data)
            if len(bm.faces) <= before_faces:
                raise CommandError(
                    "NothingToBridge",
                    f"Nothing was bridged on '{target.name}': loop_a/loop_b must be two "
                    "compatible closed edge loops with matching edge counts.",
                    400,
                )
            result_payload.update(
                {
                    "loop_a": validated["loop_a"],
                    "loop_b": validated["loop_b"],
                    "bridged_faces": len(bm.faces) - before_faces,
                }
            )
        elif name == "flip_normals":
            _require_selection(bm, target, name, "faces")
            selected_faces = sum(1 for face in bm.faces if face.select)
            flip_result = bpy.ops.mesh.flip_normals()
            if "FINISHED" not in flip_result:
                raise CommandError(
                    "FlipNormalsFailed",
                    f"Blender did not flip selected face normals on '{target.name}'.",
                    500,
                )
            bmesh.update_edit_mesh(target.data)
            result_payload["flipped_faces"] = selected_faces
        elif name == "recalculate_normals":
            _require_selection(bm, target, name, "faces")
            recalc_result = bpy.ops.mesh.normals_make_consistent(
                inside=not validated["outside"]
            )
            if "FINISHED" not in recalc_result:
                raise CommandError(
                    "RecalculateNormalsFailed",
                    f"Blender did not recalculate selected face normals on '{target.name}'.",
                    500,
                )
            bmesh.update_edit_mesh(target.data)
            result_payload["outside"] = validated["outside"]
    finally:
        restore_mode = "EDIT" if initial_target_edit else "OBJECT"
        current = bpy.context.object
        if current is not None and current.mode != restore_mode:
            if current != target:
                bpy.context.view_layer.objects.active = target
                current = bpy.context.object
            if current is not None and current.mode != restore_mode:
                bpy.ops.object.mode_set(mode=restore_mode)
    current_object = bpy.context.object
    result_payload["mode"] = current_object.mode if current_object is not None else "OBJECT"
    result_payload.update(_mesh_counts_payload(target))
    return result_payload


def _principled_node(material: Any) -> Any:
    """Find the Principled BSDF node by idname, independent of node name."""
    if not getattr(material, "use_nodes", False) or material.node_tree is None:
        return None
    return next(
        (
            node
            for node in material.node_tree.nodes
            if node.bl_idname == "ShaderNodeBsdfPrincipled"
        ),
        None,
    )


def _ensure_principled(material: Any) -> Any:
    """Enable nodes and return a Principled BSDF linked to Output when practical."""
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    bsdf = _principled_node(material)
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.name = "Principled BSDF"
    output = next(
        (node for node in nodes if node.bl_idname == "ShaderNodeOutputMaterial"),
        None,
    )
    if output is None:
        output = nodes.new("ShaderNodeOutputMaterial")
        output.name = "Material Output"
    if not any(
        link.from_node == bsdf
        and link.from_socket.name == "BSDF"
        and link.to_node == output
        and link.to_socket.name == "Surface"
        for link in links
    ):
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    return bsdf


def _tool_node_names(material: Any, key: str) -> set[str]:
    """Read node names previously generated by a material tool."""
    raw = material.get(key, "") if material is not None else ""
    if not isinstance(raw, str) or not raw:
        return set()
    try:
        values = json.loads(raw)
    except Exception:
        return set()
    if not isinstance(values, list):
        return set()
    return {str(item) for item in values}


def _user_node_warning_messages(node_names: list[str]) -> list[str]:
    """Build human-readable warnings for user nodes removed by a rebuild."""
    return [
        f"User node '{node_name}' was not created by this tool and was removed when "
        "rebuilding the material."
        for node_name in node_names
    ]


def _material_user_nodes(material: Any, key: str) -> list[str]:
    """Return existing node names not created by this tool (baseline defaults excluded)."""
    if material is None or material.node_tree is None:
        return []
    stored = _tool_node_names(material, key)
    baseline = {"Principled BSDF", "Material Output"}
    return [
        node.name
        for node in material.node_tree.nodes
        if node.name not in stored and node.name not in baseline
    ]


def _store_tool_nodes(material: Any, key: str) -> None:
    """Persist the deterministic node names created by a material tool."""
    names = (
        [node.name for node in material.node_tree.nodes]
        if material is not None and material.use_nodes and material.node_tree is not None
        else []
    )
    if material is not None:
        material[key] = json.dumps(names)


def _material_usage(material: Any) -> list[str]:
    """Return sorted object names whose material slots reference material."""
    return sorted(
        {
            obj.name
            for obj in bpy.data.objects
            if any(slot.material == material for slot in obj.material_slots)
        }
    )


def _material_usage_fields(material: Any) -> dict[str, Any]:
    """Build affected_objects/warning fields for a material response."""
    used_by = _material_usage(material)
    result: dict[str, Any] = {"affected_objects": used_by}
    if len(used_by) > 1 or material.users > 1:
        joined = ", ".join(used_by) if used_by else "multiple data users"
        result["warning"] = (
            f"Material '{material.name}' is shared by "
            f"{max(len(used_by), material.users)} users ({joined}); "
            "this change affects all of them."
        )
    return result


_COLORSPACE_VALID: set[str] | None = None


def _valid_colorspaces() -> set[str]:
    """Return valid color-management colorspace names for images."""
    global _COLORSPACE_VALID
    if _COLORSPACE_VALID is None:
        temp = bpy.data.images.new("__mcp_colorspace_probe__", 1, 1)
        try:
            prop = temp.colorspace_settings.bl_rna.properties["name"]
            _COLORSPACE_VALID = {item.name for item in prop.enum_items}
        finally:
            current = bpy.data.images.get(temp.name)
            if current is not None:
                bpy.data.images.remove(current)
    return _COLORSPACE_VALID or set()


def _resolve_colorspace(requested: str) -> str:
    """Validate a colorspace name, mapping Linear/Raw aliases when needed."""
    valid = _valid_colorspaces()
    if requested in valid:
        return requested
    if requested == "Linear":
        candidates = sorted(
            name for name in valid if name.startswith("Linear ") and "709" in name
        )
        if candidates:
            return candidates[0]
        if "Linear" in valid:
            return "Linear"
    if requested == "Raw" and "Non-Color" in valid:
        return "Non-Color"
    raise CommandError(
        "InvalidParams",
        f"Unsupported colorspace '{requested}'; use sRGB, Non-Color, Linear, Raw or a "
        f"Blender colorspace from {sorted(valid)[:12]}.",
        400,
    )


def _require_existing_file(path: Any, label: str) -> str:
    """Validate that an image/file path exists and return its absolute path."""
    if not isinstance(path, str) or not path.strip():
        raise CommandError("InvalidParams", f"{label} must be a non-empty file path.", 400)
    absolute = bpy.path.abspath(path)
    if not os.path.isfile(absolute):
        raise CommandError("FileNotFound", f"{label} file '{path}' does not exist.", 404)
    return absolute


def _load_image_checked(path: Any, label: str) -> Any:
    """Load or reuse an image, with structured errors for missing/invalid files."""
    absolute = _require_existing_file(path, label)
    try:
        return bpy.data.images.load(absolute, check_existing=True)
    except Exception as exc:
        raise CommandError("InvalidImage", f"Could not load {label} '{path}': {exc}", 400) from exc


def _link_replace(links: Any, from_socket: Any, to_socket: Any) -> None:
    """Replace all incoming links on to_socket with from_socket."""
    for link in list(links):
        if link.to_socket == to_socket:
            links.remove(link)
    links.new(from_socket, to_socket)


def _validate_socket_value(socket: Any, value: Any) -> Any:
    """Validate/convert a value for a Principled/node input socket."""
    socket_type = getattr(socket, "type", "")
    socket_name = socket.name
    lowered = socket_name.lower()
    if socket_type == "RGBA":
        return _color(value)
    if socket_type == "VECTOR":
        if not isinstance(value, list | tuple):
            raise CommandError(
                "InvalidParams",
                f"Socket '{socket_name}' expects a list of {len(socket.default_value)} numbers.",
                400,
            )
        if len(value) != len(socket.default_value):
            raise CommandError(
                "InvalidParams",
                f"Socket '{socket_name}' expects {len(socket.default_value)} numbers; "
                f"got {len(value)}.",
                400,
            )
        numbers = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int | float):
                raise CommandError(
                    "InvalidParams", f"Socket '{socket_name}' expects numbers.", 400
                )
            number = float(item)
            if not math.isfinite(number):
                raise CommandError(
                    "InvalidParams", f"Socket '{socket_name}' must be finite.", 400
                )
            numbers.append(number)
        return tuple(numbers)
    if socket_type == "VALUE":
        normalized = {
            "metallic",
            "roughness",
            "alpha",
            "specular ior level",
            "specular",
            "transmission weight",
            "transmission",
            "coat weight",
            "sheen weight",
            "subsurface weight",
            "subsurface scale",
            "specular tint",
        }
        if lowered in normalized:
            return _require_number(value, socket_name, minimum=0.0, maximum=1.0)
        if lowered == "emission strength":
            return _require_number(value, socket_name, minimum=0.0)
        if lowered == "ior":
            return _require_number(value, socket_name, minimum=0.001)
        return _require_number(value, socket_name)
    if socket_type == "INT":
        if isinstance(value, bool) or not isinstance(value, int):
            raise CommandError(
                "InvalidParams", f"Socket '{socket_name}' expects an integer.", 400
            )
        return value
    if socket_type == "BOOLEAN":
        if not isinstance(value, bool):
            raise CommandError(
                "InvalidParams", f"Socket '{socket_name}' expects a boolean.", 400
            )
        return value
    if socket_type == "STRING":
        if not isinstance(value, str):
            raise CommandError(
                "InvalidParams", f"Socket '{socket_name}' expects a string.", 400
            )
        return value
    raise CommandError(
        "InvalidParams",
        f"Unsupported shader input type '{socket_type}' for socket '{socket_name}'.",
        400,
    )


def _set_material_property_target(
    material: Any,
    node: Any,
    property_name: str,
    value: Any,
    allow_material_fallback: bool = False,
) -> dict[str, Any]:
    """Set a validated socket/node/material property and return old/new values."""
    if node is not None:
        socket = None
        if hasattr(node, "inputs"):
            socket = next(
                (item for item in node.inputs if item.name.lower() == property_name.lower()),
                None,
            )
        if socket is not None:
            old_json = _modifier_property_json(socket.default_value)
            converted = _validate_socket_value(socket, value)
            try:
                socket.default_value = converted
            except Exception as exc:
                raise CommandError(
                    "InvalidParams",
                    f"Invalid value for input '{socket.name}': {exc}",
                    400,
                ) from exc
            new_json = _modifier_property_json(socket.default_value)
            return {
                "node_name": node.name,
                "property": socket.name,
                "target": "shader_input",
                "old_value": old_json,
                "value": new_json,
            }
        prop = node.bl_rna.properties.get(property_name)
        if prop is not None:
            if getattr(prop, "is_readonly", False):
                raise CommandError(
                    "PropertyNotFound",
                    f"Node property '{property_name}' on '{node.name}' is read-only.",
                    404,
                )
            old_raw = getattr(node, property_name)
            old_json = _modifier_property_json(old_raw)
            converted = _convert_modifier_value(node, property_name, prop, value)
            try:
                setattr(node, property_name, converted)
            except Exception as exc:
                raise CommandError(
                    "InvalidParams",
                    f"Invalid value for node property '{property_name}': {exc}",
                    400,
                ) from exc
            new_json = _modifier_property_json(getattr(node, property_name))
            return {
                "node_name": node.name,
                "property": property_name,
                "target": "node_property",
                "old_value": old_json,
                "value": new_json,
            }
        if allow_material_fallback:
            return _set_material_property_target(material, None, property_name, value, False)
        valid_inputs = [item.name for item in node.inputs] if hasattr(node, "inputs") else []
        raise CommandError(
            "PropertyNotFound",
            f"Property '{property_name}' does not exist on node '{node.name}'. "
            f"Valid shader inputs: {valid_inputs}.",
            404,
        )
    prop = material.bl_rna.properties.get(property_name)
    if prop is None:
        matches = [
            key
            for key in material.bl_rna.properties.keys()
            if key.lower() == property_name.lower() and key != "rna_type"
        ]
        if matches:
            property_name = matches[0]
            prop = material.bl_rna.properties.get(property_name)
    if prop is None or getattr(prop, "is_readonly", False):
        raise CommandError(
            "PropertyNotFound",
            f"Material property '{property_name}' does not exist or is read-only.",
            404,
        )
    old_raw = getattr(material, property_name)
    old_json = _modifier_property_json(old_raw)
    converted = _convert_modifier_value(material, property_name, prop, value)
    try:
        setattr(material, property_name, converted)
    except Exception as exc:
        raise CommandError(
            "InvalidParams",
            f"Invalid value for material property '{property_name}': {exc}",
            400,
        ) from exc
    new_json = _modifier_property_json(getattr(material, property_name))
    return {
        "node_name": None,
        "property": property_name,
        "target": "material_property",
        "old_value": old_json,
        "value": new_json,
    }


def create_material(params: dict[str, Any]) -> dict[str, Any]:
    """Create or update a Principled BSDF material without duplicating data."""
    name = params.get("material_name") or params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    base_color, has_alpha = _parse_color(
        params.get("base_color") or params.get("color") or "#ffffff"
    )
    alpha = (
        _require_number(params["alpha"], "alpha", minimum=0.0, maximum=1.0)
        if "alpha" in params and params["alpha"] is not None
        else (base_color[3] if has_alpha else 1.0)
    )
    metallic = _require_number(
        params.get("metallic", 0.0), "metallic", minimum=0.0, maximum=1.0
    )
    roughness = _require_number(
        params.get("roughness", 0.5), "roughness", minimum=0.0, maximum=1.0
    )
    specular = _require_number(
        params.get("specular", 0.5), "specular", minimum=0.0, maximum=1.0
    )
    use_nodes = params.get("use_nodes", True)
    if not isinstance(use_nodes, bool):
        raise CommandError("InvalidParams", "use_nodes must be a boolean.", 400)
    if not use_nodes:
        raise CommandError(
            "InvalidParams",
            "use_nodes=False is not supported by Blender 5.3 (materials always use nodes); "
            "omit use_nodes or keep it true and remove/disable node links instead.",
            400,
        )
    rgba = (base_color[0], base_color[1], base_color[2], alpha)
    material = bpy.data.materials.get(name)
    reused = material is not None
    if material is None:
        material = bpy.data.materials.new(name)
    material.diffuse_color = rgba
    if use_nodes:
        bsdf = _ensure_principled(material)
        for socket_name, value in (
            ("Base Color", rgba),
            ("Metallic", metallic),
            ("Roughness", roughness),
            ("Alpha", alpha),
            ("Specular IOR Level", specular),
            ("Specular", specular),
        ):
            if socket_name in bsdf.inputs:
                bsdf.inputs[socket_name].default_value = value
    else:
        material.use_nodes = False
    response: dict[str, Any] = {
        "name": material.name,
        "material_name": material.name,
        "base_color": list(rgba),
        "diffuse_color": list(material.diffuse_color),
        "use_nodes": material.use_nodes,
        "metallic": metallic,
        "roughness": roughness,
        "specular": specular,
        "alpha": alpha,
        "reused": reused,
        "node_count": len(material.node_tree.nodes)
        if material.use_nodes and material.node_tree is not None
        else 0,
    }
    response.update(_material_usage_fields(material))
    return response


def assign_material(params: dict[str, Any]) -> dict[str, Any]:
    """Assign a material to an object and optionally specific face indices."""
    object_name = params.get("object_name")
    material_name = params.get("material_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    if not isinstance(material_name, str) or not material_name.strip():
        raise CommandError("InvalidParams", "material_name must be a non-empty string.", 400)
    obj = _object(object_name)
    material = _material(material_name)
    data = getattr(obj, "data", None)
    if data is None or not hasattr(data, "materials"):
        raise CommandError(
            "InvalidObjectType",
            f"Object '{obj.name}' ({obj.type}) does not support materials.",
            400,
        )
    face_indices = params.get("face_indices")
    validated_faces = None
    if face_indices is not None:
        if obj.type != "MESH":
            raise CommandError("InvalidObjectType", f"Object '{obj.name}' is not a mesh.", 400)
        if not isinstance(face_indices, list | tuple) or not face_indices:
            raise CommandError("InvalidParams", "face_indices must be a non-empty list.", 400)
        face_count = len(obj.data.polygons)
        validated_faces = []
        for index in face_indices:
            if isinstance(index, bool) or not isinstance(index, int):
                raise CommandError("InvalidParams", "face_indices must contain integers.", 400)
            if not 0 <= index < face_count:
                raise CommandError(
                    "InvalidParams",
                    f"Face index {index} is out of range (0-{face_count - 1}).",
                    400,
                )
            validated_faces.append(index)
    shared_names = sorted(
        [
            obj.name,
            *(
                other.name
                for other in bpy.data.objects
                if other is not obj
                and other.type == obj.type
                and getattr(other, "data", None) is data
            ),
        ]
    )
    slot_index = next(
        (
            index
            for index, slot in enumerate(obj.material_slots)
            if slot.material == material
        ),
        None,
    )
    if slot_index is None:
        data.materials.append(material)
        slot_index = len(obj.material_slots) - 1
    if obj.type == "MESH":
        if validated_faces is None:
            assigned = list(range(len(obj.data.polygons)))
            for polygon in obj.data.polygons:
                polygon.material_index = slot_index
        else:
            assigned = list(validated_faces)
            for index in assigned:
                obj.data.polygons[index].material_index = slot_index
    else:
        assigned = []
    slots = [
        {"index": index, "material": slot.material.name if slot.material else None}
        for index, slot in enumerate(obj.material_slots)
    ]
    response: dict[str, Any] = {
        "object_name": obj.name,
        "material_name": material.name,
        "slot_index": slot_index,
        "material_index": slot_index,
        "assigned_faces": assigned,
        "assigned_face_count": len(assigned),
        "slots": slots,
        "shared_mesh": len(shared_names) > 1,
        "affected_objects": shared_names,
    }
    if validated_faces is not None:
        response["face_indices"] = list(validated_faces)
    if len(shared_names) > 1:
        response["warning"] = (
            f"Mesh data '{data.name}' is shared with {', '.join(shared_names)}; "
            "material slots and face assignments affect all of these objects."
        )
    return response


def list_materials(params: dict[str, Any]) -> list[dict[str, Any]]:
    """List materials, optionally filtering unused ones and including nodes."""
    include_nodes = params.get("include_nodes", False)
    include_unused = params.get("include_unused", True)
    if not isinstance(include_nodes, bool):
        raise CommandError("InvalidParams", "include_nodes must be a boolean.", 400)
    if not isinstance(include_unused, bool):
        raise CommandError("InvalidParams", "include_unused must be a boolean.", 400)
    result = []
    for material in bpy.data.materials:
        if not include_unused and material.users == 0:
            continue
        entry: dict[str, Any] = {
            "name": material.name,
            "use_nodes": material.use_nodes,
            "diffuse_color": list(material.diffuse_color),
            "users": material.users,
            "use_fake_user": bool(material.use_fake_user),
        }
        if include_nodes:
            nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else []
            links = material.node_tree.links if material.use_nodes and material.node_tree else []
            entry["nodes"] = [node.name for node in nodes]
            entry["node_count"] = len(nodes)
            entry["links"] = [
                {
                    "from_node": link.from_node.name,
                    "from_socket": link.from_socket.name,
                    "to_node": link.to_node.name,
                    "to_socket": link.to_socket.name,
                }
                for link in links
            ]
        result.append(entry)
    return result


def delete_material(params: dict[str, Any]) -> dict[str, Any]:
    """Delete one material, reporting users and deleting nothing else."""
    name = params.get("material_name") or params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    material = _material(name)
    used_by = _material_usage(material)
    warning = None
    if used_by:
        warning = (
            f"Material '{material.name}' was used by objects {', '.join(used_by)}; "
            "only the material was deleted and those objects remain with cleared slots."
        )
    bpy.data.materials.remove(material)
    return {
        "deleted": name,
        "deleted_name": name,
        "used_by": used_by,
        "user_count": len(used_by),
        "warning": warning,
    }


def set_material_color(params: dict[str, Any]) -> dict[str, Any]:
    """Set material color, handling formats, shared users and unique copies."""
    name = params.get("material_name") or params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    material = _material(name)
    color_value = params.get("base_color") if "base_color" in params else params.get("color")
    if color_value is None:
        raise CommandError("InvalidParameters", "Color value is required.", 400)
    rgba, has_alpha = _parse_color(color_value)
    duplicate_if_shared = params.get("duplicate_if_shared", False)
    if not isinstance(duplicate_if_shared, bool):
        raise CommandError("InvalidParams", "duplicate_if_shared must be a boolean.", 400)
    object_name = params.get("object_name")
    if object_name is not None and (not isinstance(object_name, str) or not object_name.strip()):
        raise CommandError("InvalidParams", "object_name must be non-empty when provided.", 400)
    if duplicate_if_shared and not object_name:
        raise CommandError(
            "InvalidParams",
            "object_name is required when duplicate_if_shared is true.",
            400,
        )
    target_material = material
    duplicated = False
    reused_unique = False
    if duplicate_if_shared and object_name:
        target_object = _object(object_name)
        original_users = _material_usage(material)
        target_uses_original = any(
            slot.material == material for slot in target_object.material_slots
        )
        if target_uses_original and (len(original_users) > 1 or material.users > 1):
            target_material = material.copy()
            target_material.name = f"{material.name}_Unique"
            for slot in target_object.material_slots:
                if slot.material == material:
                    slot.material = target_material
            duplicated = True
        elif target_uses_original:
            target_material = material
        else:
            unique_slot = next(
                (
                    slot.material
                    for slot in target_object.material_slots
                    if slot.material is not None
                    and slot.material.name.startswith(f"{material.name}_Unique")
                ),
                None,
            )
            if unique_slot is None:
                raise CommandError(
                    "InvalidParams",
                    f"Object '{target_object.name}' does not use material '{material.name}' "
                    "and has no existing unique copy.",
                    400,
                )
            target_material = unique_slot
            reused_unique = True
    warnings: list[str] = []
    current_alpha = target_material.diffuse_color[3]
    new_alpha = rgba[3] if has_alpha else current_alpha
    new_color = (rgba[0], rgba[1], rgba[2], new_alpha)
    target_material.diffuse_color = new_color
    bsdf = _principled_node(target_material)
    if target_material.use_nodes and bsdf is not None:
        bsdf.inputs["Base Color"].default_value = new_color
        if has_alpha and "Alpha" in bsdf.inputs:
            bsdf.inputs["Alpha"].default_value = new_alpha
    elif target_material.use_nodes:
        warnings.append(
            f"Material '{target_material.name}' has no Principled BSDF; only diffuse_color "
            "was updated."
        )
    usage = _material_usage_fields(target_material)
    if usage.get("warning"):
        warnings.append(str(usage["warning"]))
    response: dict[str, Any] = {
        "name": target_material.name,
        "material_name": target_material.name,
        "base_color": list(new_color),
        "diffuse_color": list(target_material.diffuse_color),
        "duplicated": duplicated,
        "reused_unique": reused_unique,
        "affected_objects": usage.get("affected_objects", []),
    }
    if warnings:
        response["warning"] = "; ".join(warnings)
        response["warnings"] = warnings
    return response


def set_material_property(params: dict[str, Any]) -> dict[str, Any]:
    """Set a validated Principled input, node property or material property."""
    material_name = params.get("material_name") or params.get("name")
    if not isinstance(material_name, str) or not material_name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    material = _material(material_name)
    property_name = params.get("property_name") or params.get("property")
    if not isinstance(property_name, str) or not property_name.strip():
        raise CommandError("InvalidParameters", "Property name is required.", 400)
    if "value" not in params:
        raise CommandError("InvalidParams", "value is required.", 400)
    node_name = params.get("node_name")
    if node_name is not None and (not isinstance(node_name, str) or not node_name.strip()):
        raise CommandError("InvalidParams", "node_name must be non-empty when provided.", 400)
    node = None
    if node_name is not None:
        if not material.use_nodes or material.node_tree is None:
            raise CommandError(
                "NodeNotFound",
                f"Material '{material.name}' has no node tree/node '{node_name}'.",
                404,
            )
        node = material.node_tree.nodes.get(node_name)
        if node is None:
            raise CommandError("NodeNotFound", f"Node '{node_name}' does not exist.", 404)
    elif material.use_nodes and material.node_tree is not None:
        node = _principled_node(material)
        if node is None:
            allowed_fallback = {"diffuse_color", "use_fake_user", "use_backface_culling"}
            if property_name.lower() not in allowed_fallback:
                raise CommandError(
                    "NodeNotFound",
                    f"Material '{material.name}' has no Principled BSDF node; create one or "
                    "set node_name explicitly.",
                    404,
                )
    result = _set_material_property_target(
        material,
        node,
        property_name,
        params["value"],
        allow_material_fallback=node_name is None,
    )
    response: dict[str, Any] = {
        "name": material.name,
        "material_name": material.name,
        **result,
    }
    response.update(_material_usage_fields(material))
    return response


def create_emission_material(params: dict[str, Any]) -> dict[str, Any]:
    """Create/update an emissive material using Blender 5.3 Principled socket names."""
    name = params.get("material_name") or params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    rgba, _ = _parse_color(params.get("color", "#ffffff"))
    strength = _require_number(params.get("strength", 1.0), "strength", minimum=0.0)
    tool_key = "mcp_tool_nodes_create_emission_material"
    existing_material = bpy.data.materials.get(name)
    user_nodes = (
        _material_user_nodes(existing_material, tool_key)
        if existing_material is not None
        else []
    )
    warnings = _user_node_warning_messages(user_nodes)
    material = existing_material or bpy.data.materials.new(name)
    material.use_nodes = True
    material.diffuse_color = rgba
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Material Output"
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.name = "Principled BSDF"
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    bsdf.inputs["Emission Color"].default_value = rgba
    bsdf.inputs["Emission Strength"].default_value = strength
    emission = nodes.new("ShaderNodeEmission")
    emission.name = "Emission"
    emission.inputs["Color"].default_value = rgba
    emission.inputs["Strength"].default_value = strength
    _store_tool_nodes(material, tool_key)
    response: dict[str, Any] = {
        "name": material.name,
        "material_name": material.name,
        "color": list(rgba),
        "strength": strength,
        "use_nodes": material.use_nodes,
        "nodes": [node.name for node in nodes],
        "emission_node": emission.name,
        "principled_node": bsdf.name,
        "warnings": warnings,
        "removed_user_nodes": user_nodes,
    }
    response.update(_material_usage_fields(material))
    return response


def create_glass_material(params: dict[str, Any]) -> dict[str, Any]:
    """Create/update a glass material with Blender 5.3 Principled transmission/IOR."""
    name = params.get("material_name") or params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    rgba, _ = _parse_color(params.get("color", "#ffffff"))
    ior = _require_number(params.get("ior", 1.45), "ior")
    if ior <= 1.0 or ior > 3.0:
        raise CommandError("InvalidParams", "ior must be greater than 1.0 and at most 3.0.", 400)
    roughness = _require_number(
        params.get("roughness", 0.0), "roughness", minimum=0.0, maximum=1.0
    )
    transmission = _require_number(
        params.get("transmission", 1.0), "transmission", minimum=0.0, maximum=1.0
    )
    tool_key = "mcp_tool_nodes_create_glass_material"
    existing_material = bpy.data.materials.get(name)
    user_nodes = (
        _material_user_nodes(existing_material, tool_key)
        if existing_material is not None
        else []
    )
    warnings = _user_node_warning_messages(user_nodes)
    material = existing_material or bpy.data.materials.new(name)
    material.use_nodes = True
    material.diffuse_color = rgba
    if hasattr(material, "use_screen_refraction"):
        material.use_screen_refraction = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Material Output"
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.name = "Principled BSDF"
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    bsdf.inputs["Base Color"].default_value = rgba
    bsdf.inputs["Alpha"].default_value = rgba[3]
    bsdf.inputs["Metallic"].default_value = 0.0
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["IOR"].default_value = ior
    for socket_name in ("Transmission Weight", "Transmission"):
        if socket_name in bsdf.inputs:
            bsdf.inputs[socket_name].default_value = transmission
            break
    _store_tool_nodes(material, tool_key)
    response: dict[str, Any] = {
        "name": material.name,
        "material_name": material.name,
        "base_color": list(rgba),
        "ior": ior,
        "roughness": roughness,
        "transmission": transmission,
        "use_nodes": material.use_nodes,
        "nodes": [node.name for node in nodes],
        "warnings": warnings,
        "removed_user_nodes": user_nodes,
    }
    response.update(_material_usage_fields(material))
    return response


def add_texture(params: dict[str, Any]) -> dict[str, Any]:
    """Add/reuse an image texture node, colorspace, UV link and optional Normal Map."""
    material_name = params.get("material_name") or params.get("name")
    if not isinstance(material_name, str) or not material_name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    material = _material(material_name)
    image_path = params.get("image_path")
    _require_existing_file(image_path, "Texture image")
    socket_name = params.get("socket", "Base Color")
    if not isinstance(socket_name, str) or not socket_name.strip():
        raise CommandError("InvalidParams", "socket must be a non-empty string.", 400)
    node_name_param = params.get("node_name")
    if node_name_param is not None and (
        not isinstance(node_name_param, str) or not node_name_param.strip()
    ):
        raise CommandError("InvalidParams", "node_name must be non-empty when provided.", 400)
    uv_map_name = params.get("uv_map")
    if uv_map_name is not None and (not isinstance(uv_map_name, str) or not uv_map_name.strip()):
        raise CommandError("InvalidParams", "uv_map must be non-empty when provided.", 400)
    lowered_socket = socket_name.lower()
    data_sockets = {"normal", "roughness", "metallic"}
    default_colorspace = "Non-Color" if lowered_socket in data_sockets else "sRGB"
    requested_colorspace = params.get("colorspace", default_colorspace)
    if not isinstance(requested_colorspace, str) or not requested_colorspace.strip():
        raise CommandError("InvalidParams", "colorspace must be a non-empty string.", 400)
    resolved_colorspace = _resolve_colorspace(requested_colorspace)
    if not material.use_nodes or material.node_tree is None:
        material.use_nodes = True
    bsdf = _principled_node(material)
    if bsdf is None:
        raise CommandError(
            "NodeNotFound",
            f"Material '{material.name}' has no Principled BSDF node; create one first.",
            404,
        )
    target_socket = next(
        (item for item in bsdf.inputs if item.name.lower() == lowered_socket),
        None,
    )
    if target_socket is None:
        valid_inputs = [item.name for item in bsdf.inputs]
        raise CommandError(
            "InvalidParams",
            f"Shader input '{socket_name}' does not exist on Principled BSDF; valid inputs: "
            f"{valid_inputs}.",
            400,
        )
    image = _load_image_checked(image_path, "Texture image")
    image.colorspace_settings.name = resolved_colorspace
    node_name = node_name_param or f"{target_socket.name} Texture"
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    existing = nodes.get(node_name)
    if existing is not None and existing.bl_idname != "ShaderNodeTexImage":
        raise CommandError(
            "InvalidParams",
            f"Node '{node_name}' exists but is not an Image Texture node.",
            400,
        )
    texture = existing or nodes.new("ShaderNodeTexImage")
    texture.name = node_name
    texture.image = image
    if uv_map_name:
        if hasattr(texture, "uv_map"):
            texture.uv_map = uv_map_name
        else:
            uv_node_name = f"UVMap {uv_map_name}"
            uv_node = nodes.get(uv_node_name)
            if uv_node is not None and uv_node.bl_idname != "ShaderNodeUVMap":
                raise CommandError(
                    "InvalidParams",
                    f"Node '{uv_node_name}' exists but is not a UV Map node.",
                    400,
                )
            if uv_node is None:
                uv_node = nodes.new("ShaderNodeUVMap")
                uv_node.name = uv_node_name
            uv_node.uv_map = uv_map_name
            _link_replace(links, uv_node.outputs["UV"], texture.inputs["Vector"])
    normal_map_name = None
    if lowered_socket == "normal":
        normal_map_name = f"{node_name} Normal Map"
        normal_node = nodes.get(normal_map_name)
        if normal_node is not None and normal_node.bl_idname != "ShaderNodeNormalMap":
            raise CommandError(
                "InvalidParams",
                f"Node '{normal_map_name}' exists but is not a Normal Map node.",
                400,
            )
        if normal_node is None:
            normal_node = nodes.new("ShaderNodeNormalMap")
            normal_node.name = normal_map_name
        _link_replace(links, texture.outputs["Color"], normal_node.inputs["Color"])
        _link_replace(links, normal_node.outputs["Normal"], target_socket)
    else:
        _link_replace(links, texture.outputs["Color"], target_socket)
    response: dict[str, Any] = {
        "material_name": material.name,
        "image": image.name,
        "image_path": image_path,
        "node_name": texture.name,
        "colorspace": image.colorspace_settings.name,
        "socket": target_socket.name,
        "uv_map": uv_map_name,
        "normal_map_node": normal_map_name,
        "node_count": len(nodes),
    }
    response.update(_material_usage_fields(material))
    return response


def setup_pbr_material(params: dict[str, Any]) -> dict[str, Any]:
    """Build/replace a PBR material node graph atomically and idempotently."""
    material_name = params.get("material_name") or params.get("name")
    if not isinstance(material_name, str) or not material_name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    map_keys = ("diffuse_map", "roughness_map", "metallic_map", "normal_map", "displacement_map")
    provided_maps = {key: params.get(key) for key in map_keys if params.get(key) is not None}
    if not provided_maps:
        raise CommandError(
            "InvalidParams",
            "Provide at least one PBR map: diffuse_map, roughness_map, metallic_map, "
            "normal_map, or displacement_map.",
            400,
        )
    normal_strength = _require_number(
        params.get("normal_strength", 1.0), "normal_strength", minimum=0.0
    )
    displacement_scale = _require_number(
        params.get("displacement_scale", 0.1), "displacement_scale", minimum=0.0
    )
    validated_paths = {
        key: _require_existing_file(path, key.replace("_", " ").capitalize())
        for key, path in provided_maps.items()
    }
    loaded_images: dict[str, Any] = {}
    for key, absolute in validated_paths.items():
        try:
            loaded_images[key] = bpy.data.images.load(absolute, check_existing=True)
        except Exception as exc:
            label = key.replace("_", " ").capitalize()
            raise CommandError(
                "InvalidImage", f"Could not load {label} '{provided_maps[key]}': {exc}", 400
            ) from exc
    material = bpy.data.materials.get(material_name) or bpy.data.materials.new(material_name)
    material.use_nodes = True
    bsdf = _ensure_principled(material)
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    output = next(
        (node for node in nodes if node.bl_idname == "ShaderNodeOutputMaterial"),
        None,
    )
    generated_names = {
        "Diffuse Map",
        "Roughness Map",
        "Metallic Map",
        "Normal Map Texture",
        "Normal Map",
        "Displacement Map",
        "Displacement",
    }
    for node in list(nodes):
        if node.name in generated_names:
            nodes.remove(node)

    def bind_map(key: str, node_name: str, colorspace: str) -> Any:
        texture = nodes.new("ShaderNodeTexImage")
        texture.name = node_name
        texture.image = loaded_images[key]
        texture.image.colorspace_settings.name = colorspace
        return texture

    if "diffuse_map" in loaded_images:
        texture = bind_map("diffuse_map", "Diffuse Map", "sRGB")
        _link_replace(links, texture.outputs["Color"], bsdf.inputs["Base Color"])
    if "roughness_map" in loaded_images:
        texture = bind_map("roughness_map", "Roughness Map", "Non-Color")
        _link_replace(links, texture.outputs["Color"], bsdf.inputs["Roughness"])
    if "metallic_map" in loaded_images:
        texture = bind_map("metallic_map", "Metallic Map", "Non-Color")
        _link_replace(links, texture.outputs["Color"], bsdf.inputs["Metallic"])
    if "normal_map" in loaded_images:
        texture = bind_map("normal_map", "Normal Map Texture", "Non-Color")
        normal_node = nodes.new("ShaderNodeNormalMap")
        normal_node.name = "Normal Map"
        normal_node.inputs["Strength"].default_value = normal_strength
        _link_replace(links, texture.outputs["Color"], normal_node.inputs["Color"])
        _link_replace(links, normal_node.outputs["Normal"], bsdf.inputs["Normal"])
    if "displacement_map" in loaded_images:
        texture = bind_map("displacement_map", "Displacement Map", "Non-Color")
        displacement_node = nodes.new("ShaderNodeDisplacement")
        displacement_node.name = "Displacement"
        displacement_node.inputs["Scale"].default_value = displacement_scale
        _link_replace(links, texture.outputs["Color"], displacement_node.inputs["Height"])
        if output is not None and "Displacement" in output.inputs:
            _link_replace(
                links,
                displacement_node.outputs["Displacement"],
                output.inputs["Displacement"],
            )
    return get_material_info({"material_name": material_name})


def enable_nodes(params: dict[str, Any]) -> dict[str, Any]:
    """Enable/disable nodes and optionally reset the tree to Principled+Output."""
    name = params.get("material_name") or params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    material = _material(name)
    enable = params.get("enable", params.get("enabled", True))
    reset_tree = params.get("reset_tree", False)
    if not isinstance(enable, bool):
        raise CommandError("InvalidParams", "enable must be a boolean.", 400)
    if not isinstance(reset_tree, bool):
        raise CommandError("InvalidParams", "reset_tree must be a boolean.", 400)
    if reset_tree:
        material.use_nodes = True
        nodes = material.node_tree.nodes
        links = material.node_tree.links
        nodes.clear()
        output = nodes.new("ShaderNodeOutputMaterial")
        output.name = "Material Output"
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.name = "Principled BSDF"
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    material.use_nodes = enable
    nodes_list = (
        [node.name for node in material.node_tree.nodes]
        if material.node_tree is not None
        else []
    )
    response: dict[str, Any] = {
        "name": material.name,
        "use_nodes": material.use_nodes,
        "reset_tree": reset_tree,
        "nodes": nodes_list,
    }
    response.update(_material_usage_fields(material))
    return response


def get_material_info(params: dict[str, Any]) -> dict[str, Any]:
    """Return read-only material node, link and user information."""
    name = params.get("material_name") or params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    material = _material(name)
    include_node_links = params.get("include_node_links", True)
    include_users = params.get("include_users", True)
    if not isinstance(include_node_links, bool):
        raise CommandError("InvalidParams", "include_node_links must be a boolean.", 400)
    if not isinstance(include_users, bool):
        raise CommandError("InvalidParams", "include_users must be a boolean.", 400)
    has_nodes = material.use_nodes and material.node_tree is not None
    nodes = material.node_tree.nodes if has_nodes else []
    links = material.node_tree.links if has_nodes else []
    bsdf = _principled_node(material)
    principled_values = None
    if bsdf is not None:
        principled_values = {}
        for socket in bsdf.inputs:
            if hasattr(socket, "default_value"):
                principled_values[socket.name] = _modifier_property_json(
                    socket.default_value
                )
    info: dict[str, Any] = {
        "name": material.name,
        "use_nodes": material.use_nodes,
        "nodes": [node.name for node in nodes],
        "node_count": len(nodes),
        "has_principled": bsdf is not None,
        "principled": principled_values,
    }
    if include_node_links:
        info["links"] = [
            {
                "from_node": link.from_node.name,
                "from_socket": link.from_socket.name,
                "to_node": link.to_node.name,
                "to_socket": link.to_socket.name,
            }
            for link in links
        ]
    if include_users:
        used_by = _material_usage(material)
        info["users"] = used_by
        info["used_by"] = used_by
        info["user_count"] = len(used_by)
        info["material_users"] = material.users
    return info


_SCENE_UNIT_LENGTHS = {
    "METRIC": {"ADAPTIVE", "METERS", "CENTIMETERS", "MILLIMETERS", "MICROMETERS", "KILOMETERS"},
    "IMPERIAL": {"ADAPTIVE", "INCHES", "FEET", "MILES", "THOU"},
    "NONE": {"ADAPTIVE"},
}

_CONSTRAINT_CLASSES = {
    "TRACK_TO": "TrackToConstraint",
    "FOLLOW_PATH": "FollowPathConstraint",
    "COPY_ROTATION": "CopyRotationConstraint",
}


def _enum_identifiers(prop: Any) -> list[str]:
    """Return RNA enum identifiers when the property exposes them."""
    try:
        return [item.identifier for item in prop.enum_items]
    except Exception:
        return []


def _rna_limits(prop: Any) -> tuple[Any, Any]:
    """Return effective finite RNA numeric limits for a property."""
    mins = [
        value
        for value in (getattr(prop, "hard_min", None), getattr(prop, "soft_min", None))
        if isinstance(value, int | float) and value > -1e20
    ]
    maxs = [
        value
        for value in (getattr(prop, "hard_max", None), getattr(prop, "soft_max", None))
        if isinstance(value, int | float) and value < 1e20
    ]
    return (max(mins) if mins else None, min(maxs) if maxs else None)


def _pointer_targets_for_prop(prop: Any) -> tuple[set[str], Any, str]:
    """Map an RNA pointer fixed type to its bpy.data collection."""
    fixed = getattr(prop, "fixed_type", None)
    names: set[str] = set()
    for attr in ("identifier", "name", "__name__"):
        value = getattr(fixed, attr, None)
        if isinstance(value, str) and value:
            names.add(value)
    if fixed is not None:
        names.add(type(fixed).__name__)
    targets = [
        ({"Object"}, bpy.data.objects, "Object"),
        ({"Collection"}, bpy.data.collections, "Collection"),
        ({"Texture"}, bpy.data.textures, "Texture"),
        ({"NodeTree"}, bpy.data.node_groups, "NodeTree"),
        ({"Material"}, bpy.data.materials, "Material"),
        ({"Image"}, bpy.data.images, "Image"),
        ({"Mesh"}, bpy.data.meshes, "Mesh"),
        ({"Curve"}, bpy.data.curves, "Curve"),
        ({"Scene"}, bpy.data.scenes, "Scene"),
        ({"World"}, bpy.data.worlds, "World"),
        ({"Camera"}, bpy.data.cameras, "Camera"),
        ({"Light"}, bpy.data.lights, "Light"),
        ({"Armature"}, bpy.data.armatures, "Armature"),
        ({"Lattice"}, bpy.data.lattices, "Lattice"),
        ({"Action"}, bpy.data.actions, "Action"),
        ({"Text"}, bpy.data.texts, "Text"),
    ]
    for type_names, collection, kind in targets:
        if names & type_names:
            return type_names, collection, kind
    raise CommandError(
        "InvalidParams",
        f"Unsupported pointer property target type {sorted(names)}.",
        400,
    )


def _validate_rna_value(prop: Any, value: Any, context: str, property_name: str) -> Any:
    """Validate and convert a JSON value for an RNA property."""
    prop_type = getattr(prop, "type", "")
    is_array = bool(getattr(prop, "is_array", False))
    array_len = int(getattr(prop, "array_length", 0) or 0)
    options = _enum_identifiers(prop) if prop_type == "ENUM" else []

    def fail(expected: str, extra: str = "") -> CommandError:
        suffix = f" {extra}" if extra else ""
        return CommandError(
            "InvalidParams",
            f"{context}: invalid value {value!r} for '{property_name}' "
            f"(expected {expected}).{suffix}",
            400,
        )

    def convert_scalar(raw: Any) -> Any:
        if prop_type == "BOOLEAN":
            if not isinstance(raw, bool):
                raise fail("boolean")
            return raw
        if prop_type == "INT":
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise fail("integer")
            minimum, maximum = _rna_limits(prop)
            if minimum is not None and raw < minimum:
                raise fail(f"integer >= {minimum}")
            if maximum is not None and raw > maximum:
                raise fail(f"integer <= {maximum}")
            return raw
        if prop_type == "FLOAT":
            if isinstance(raw, bool) or not isinstance(raw, int | float):
                raise fail("number")
            number = float(raw)
            if not math.isfinite(number):
                raise fail("finite number")
            minimum, maximum = _rna_limits(prop)
            if minimum is not None and number < minimum:
                raise fail(f"number >= {minimum}")
            if maximum is not None and number > maximum:
                raise fail(f"number <= {maximum}")
            return number
        if prop_type == "STRING":
            if not isinstance(raw, str):
                raise fail("string")
            return raw
        if prop_type == "ENUM":
            if not isinstance(raw, str):
                raise fail("enum string", f"Valid options: {options}.")
            if options and raw not in options:
                raise fail("one of the valid enum options", f"Valid options: {options}.")
            return raw
        if prop_type == "POINTER":
            if raw is None:
                return None
            if not isinstance(raw, str) or not raw.strip():
                raise fail("data-block name string or null")
            _, collection, kind = _pointer_targets_for_prop(prop)
            candidate = collection.get(raw)
            if candidate is None:
                raise CommandError(
                    "InvalidParams",
                    f"{context}: {kind} '{raw}' for '{property_name}' does not exist.",
                    400,
                )
            return candidate
        raise CommandError(
            "InvalidParams",
            f"{context}: unsupported property type '{prop_type}' for '{property_name}'.",
            400,
        )

    if is_array:
        if not isinstance(value, list | tuple):
            raise fail(f"array of length {array_len}")
        if len(value) != array_len:
            raise fail(f"array of length {array_len} (got {len(value)})")
        return [convert_scalar(item) for item in value]
    return convert_scalar(value)


def _set_nested_struct_property(
    root: Any, label: str, path: Any, value: Any
) -> tuple[dict[str, Any], Any]:
    """Validate and set a nested RNA property path atomically."""
    if not isinstance(path, str) or not path.strip():
        raise CommandError("InvalidParams", f"{label}: property path must be non-empty.", 400)
    if "__" in path or any(char in path for char in "()[]{}"):
        raise CommandError(
            "InvalidParams",
            f"{label}: property path '{path}' cannot contain private names or calls.",
            400,
        )
    parts = path.split(".")
    if any(not part or not part.isidentifier() or part.startswith("_") for part in parts):
        raise CommandError(
            "InvalidParams", f"{label}: invalid property path '{path}'.", 400
        )
    target = root
    for part in parts[:-1]:
        if not hasattr(target, part):
            raise CommandError(
                "InvalidParams",
                f"{label}: property path '{path}' does not exist (missing '{part}').",
                400,
            )
        next_target = getattr(target, part)
        if callable(next_target):
            raise CommandError(
                "InvalidParams", f"{label}: calls are not allowed in property path '{path}'.", 400
            )
        target = next_target
    prop_name = parts[-1]
    rna = getattr(target, "bl_rna", None)
    props = getattr(rna, "properties", None) if rna is not None else None
    prop = props.get(prop_name) if props is not None else None
    if prop is None:
        valid = sorted(
            p.identifier for p in props if p.identifier != "rna_type" and not p.is_readonly
        ) if props is not None else []
        raise CommandError(
            "InvalidParams",
            f"{label}: property '{path}' does not exist. Valid writable properties include: "
            f"{valid[:30]}.",
            400,
        )
    if getattr(prop, "is_readonly", False):
        raise CommandError(
            "InvalidParams", f"{label}: property '{path}' is read-only.", 400
        )
    old_raw = getattr(target, prop_name)
    converted = _validate_rna_value(prop, value, label, path)
    if label == "Camera":
        if prop_name in {"lens", "sensor_width", "sensor_height", "ortho_scale"}:
            if float(converted) <= 0.0:
                raise CommandError(
                    "InvalidParams",
                    f"Camera: '{path}' must be > 0; got {converted}.",
                    400,
                )
        if prop_name == "clip_start" and float(converted) < 0.0:
            raise CommandError("InvalidParams", f"Camera: '{path}' must be >= 0.", 400)
        if prop_name == "clip_end" and float(converted) <= 0.0:
            raise CommandError("InvalidParams", f"Camera: '{path}' must be > 0.", 400)
        if path.endswith("aperture_fstop") and float(converted) <= 0.0:
            raise CommandError("InvalidParams", f"Camera: '{path}' must be > 0.", 400)
        if path.endswith("focus_distance") and float(converted) < 0.0:
            raise CommandError("InvalidParams", f"Camera: '{path}' must be >= 0.", 400)
    if label == "Scene" and path == "render.fps" and int(converted) <= 0:
        raise CommandError("InvalidParams", "Scene: 'render.fps' must be > 0.", 400)
    old_restore = (
        list(old_raw)
        if hasattr(old_raw, "__iter__") and not isinstance(old_raw, str | bytes)
        else old_raw
    )
    try:
        setattr(target, prop_name, converted)
    except Exception as exc:
        try:
            setattr(target, prop_name, old_restore)
        except Exception:
            pass
        raise CommandError(
            "InvalidParams",
            f"{label}: could not set property '{path}': {exc}",
            400,
        ) from exc
    new_raw = getattr(target, prop_name)
    return {
        "property": path,
        "old_value": _modifier_property_json(old_raw),
        "value": _modifier_property_json(new_raw),
    }, new_raw


def _camera_object(name: Any) -> Any:
    """Resolve an existing camera object with clear errors."""
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    obj = _object(name)
    if obj.type != "CAMERA":
        raise CommandError(
            "InvalidObjectType", f"Object '{obj.name}' is not a CAMERA.", 400
        )
    return obj


def _scene_collections_flat(scene: Any, recursive: bool) -> list[tuple[Any, Any, int]]:
    """Return scene collections in pre-order as (collection, parent, depth)."""
    result: list[tuple[Any, Any, int]] = []
    seen: set[str] = set()

    def walk(collections: Any, parent: Any, depth: int) -> None:
        for col in collections:
            if col.name in seen:
                continue
            seen.add(col.name)
            result.append((col, parent, depth))
            if recursive:
                walk(col.children, col, depth + 1)

    walk(scene.collection.children, None, 0)
    return result


def _object_hidden_for_clear(obj: Any) -> bool:
    """Return whether an object is hidden from viewport/render/view-layer."""
    if obj.hide_viewport or obj.hide_render:
        return True
    try:
        return bool(obj.hide_get())
    except Exception:
        return False


def _scene_get_info_tool(params: dict[str, Any]) -> dict[str, Any]:
    include_collections = params.get("include_collections", True)
    include_render = params.get("include_render_settings", True)
    if not isinstance(include_collections, bool) or not isinstance(include_render, bool):
        raise CommandError("InvalidParams", "include_* parameters must be booleans.", 400)
    scene = bpy.context.scene
    settings = scene.unit_settings
    info: dict[str, Any] = {
        "name": scene.name,
        "frame": scene.frame_current,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_preview_start": getattr(scene, "frame_preview_start", None),
        "frame_preview_end": getattr(scene, "frame_preview_end", None),
        "render_engine": scene.render.engine,
        "active_camera": scene.camera.name if scene.camera else None,
        "unit_system": settings.system,
        "unit_scale": settings.scale_length,
        "length_unit": getattr(settings, "length_unit", None),
    }
    if include_collections:
        info["collections"] = [
            {
                "name": col.name,
                "objects": len(col.objects),
                "parent": parent.name if parent else None,
                "depth": depth,
            }
            for col, parent, depth in _scene_collections_flat(scene, True)
        ]
    if include_render:
        image_settings = scene.render.image_settings
        ffmpeg_settings = getattr(scene.render, "ffmpeg", None)
        info["render_settings"] = {
            "resolution_x": scene.render.resolution_x,
            "resolution_y": scene.render.resolution_y,
            "resolution_percentage": scene.render.resolution_percentage,
            "fps": scene.render.fps,
            "fps_base": scene.render.fps_base,
            "filepath": scene.render.filepath,
            "file_format": image_settings.file_format,
            "media_type": getattr(image_settings, "media_type", None),
            "color_mode": image_settings.color_mode,
            "color_depth": image_settings.color_depth,
            "compression": getattr(image_settings, "compression", None),
            "quality": getattr(image_settings, "quality", None),
            "ffmpeg_format": getattr(ffmpeg_settings, "format", None),
            "ffmpeg_codec": getattr(ffmpeg_settings, "codec", None),
            "engine": scene.render.engine,
            "film_transparent": scene.render.film_transparent,
        }
    return info


def _scene_set_unit_tool(params: dict[str, Any]) -> dict[str, Any]:
    system_raw = params.get("system")
    if not isinstance(system_raw, str) or system_raw.upper() not in _SCENE_UNIT_LENGTHS:
        raise CommandError(
            "InvalidParams", "system must be METRIC, IMPERIAL, or NONE.", 400
        )
    system = system_raw.upper()
    scale = _require_number(params.get("scale", 1.0), "scale", positive=True)
    length_raw = params.get("length_unit")
    if length_raw is not None:
        if not isinstance(length_raw, str) or not length_raw.strip():
            raise CommandError("InvalidParams", "length_unit must be non-empty.", 400)
        length_unit = length_raw.upper()
        allowed = _SCENE_UNIT_LENGTHS[system]
        if length_unit not in allowed:
            raise CommandError(
                "InvalidParams",
                f"length_unit '{length_unit}' is incompatible with system '{system}'; "
                f"valid options: {sorted(allowed)}.",
                400,
            )
    else:
        length_unit = None
    settings = bpy.context.scene.unit_settings
    settings.system = system
    settings.scale_length = scale
    if length_unit is not None:
        settings.length_unit = length_unit
    return {
        "system": settings.system,
        "scale": settings.scale_length,
        "length_unit": getattr(settings, "length_unit", None),
    }


def _frame_value(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandError("InvalidParams", f"{label} must be an integer.", 400)
    if value < 0:
        raise CommandError("InvalidParams", f"{label} must be non-negative.", 400)
    return value


def _scene_set_frame_tool(params: dict[str, Any]) -> dict[str, Any]:
    scene = bpy.context.scene
    provided = [key for key in ("current", "start", "end") if params.get(key) is not None]
    if not provided:
        raise CommandError(
            "InvalidParams", "Provide at least one of current, start, or end.", 400
        )
    current = (
        _frame_value(params.get("current"), "current")
        if params.get("current") is not None
        else scene.frame_current
    )
    start = (
        _frame_value(params.get("start"), "start")
        if params.get("start") is not None
        else scene.frame_start
    )
    end = (
        _frame_value(params.get("end"), "end")
        if params.get("end") is not None
        else scene.frame_end
    )
    if end < start:
        raise CommandError(
            "InvalidParams",
            f"end ({end}) must be greater than or equal to start ({start}).",
            400,
        )
    if "start" in params or "end" in params:
        scene.frame_start = start
        scene.frame_end = end
    if "current" in params:
        scene.frame_set(current)
    return {"current": scene.frame_current, "start": scene.frame_start, "end": scene.frame_end}


def _scene_set_frame_range_tool(params: dict[str, Any]) -> dict[str, Any]:
    scene = bpy.context.scene
    start = _frame_value(params.get("start"), "start")
    end = _frame_value(params.get("end"), "end")
    if end < start:
        raise CommandError(
            "InvalidParams",
            f"end ({end}) must be greater than or equal to start ({start}).",
            400,
        )
    preview_start = (
        _frame_value(params.get("preview_start"), "preview_start")
        if params.get("preview_start") is not None
        else getattr(scene, "frame_preview_start", 0)
    )
    preview_end = (
        _frame_value(params.get("preview_end"), "preview_end")
        if params.get("preview_end") is not None
        else getattr(scene, "frame_preview_end", 0)
    )
    if preview_end < preview_start:
        raise CommandError(
            "InvalidParams",
            f"preview_end ({preview_end}) must be >= preview_start ({preview_start}).",
            400,
        )
    scene.frame_start = start
    scene.frame_end = end
    if params.get("preview_start") is not None or params.get("preview_end") is not None:
        scene.use_preview_range = True
    if params.get("preview_end") is not None:
        scene.frame_preview_end = preview_end
    if params.get("preview_start") is not None:
        scene.frame_preview_start = preview_start
    return {
        "start": scene.frame_start,
        "end": scene.frame_end,
        "preview_start": getattr(scene, "frame_preview_start", None),
        "preview_end": getattr(scene, "frame_preview_end", None),
        "use_preview_range": getattr(scene, "use_preview_range", None),
    }


def _scene_clear_tool(params: dict[str, Any]) -> dict[str, Any]:
    scene = bpy.context.scene
    keep_raw = params.get("keep_types", [])
    include_collections = params.get("include_collections", False)
    if not isinstance(keep_raw, list | tuple):
        raise CommandError("InvalidParams", "keep_types must be a list of object types.", 400)
    if not isinstance(include_collections, bool):
        raise CommandError("InvalidParams", "include_collections must be boolean.", 400)
    valid_types = set(bpy.types.Object.bl_rna.properties["type"].enum_items.keys())
    keep_types: set[str] = set()
    for raw in keep_raw:
        if not isinstance(raw, str) or not raw.strip():
            raise CommandError("InvalidParams", "keep_types entries must be non-empty strings.", 400)
        normalized = raw.upper()
        if normalized not in valid_types:
            raise CommandError(
                "InvalidParams",
                f"Unknown object type '{raw}' in keep_types; valid types: {sorted(valid_types)}.",
                400,
            )
        keep_types.add(normalized)
    other_scenes = [other for other in bpy.data.scenes if other != scene]
    other_scene_names = {obj.name for other in other_scenes for obj in other.objects}
    deleted_objects: list[str] = []
    for obj in list(scene.objects):
        if obj.type in keep_types:
            continue
        if _object_hidden_for_clear(obj):
            continue
        if obj.name in other_scene_names:
            continue
        data = obj.data
        name = obj.name
        bpy.data.objects.remove(obj, do_unlink=True)
        deleted_objects.append(name)
        if data is not None and getattr(data, "users", 1) == 0:
            with contextlib.suppress(Exception):
                if isinstance(data, bpy.types.Mesh):
                    bpy.data.meshes.remove(data)
                elif isinstance(data, bpy.types.Camera):
                    bpy.data.cameras.remove(data)
                elif isinstance(data, bpy.types.Light):
                    bpy.data.lights.remove(data)
                elif isinstance(data, bpy.types.Curve):
                    bpy.data.curves.remove(data)
    collections_removed: list[str] = []
    if include_collections:
        hierarchy = _scene_collections_flat(scene, True)
        for col, _, _ in sorted(hierarchy, key=lambda item: item[2], reverse=True):
            if len(col.objects) != 0 or len(col.children) != 0:
                continue
            if any(col in other.collection.children_recursive for other in other_scenes):
                continue
            name = col.name
            bpy.data.collections.remove(col)
            collections_removed.append(name)
    kept_objects = sorted(bpy.data.objects.keys())
    return {
        "deleted_count": len(deleted_objects),
        "deleted_objects": sorted(deleted_objects),
        "kept_count": len(kept_objects),
        "kept_objects": kept_objects,
        "objects": len(bpy.data.objects),
        "collections": len(bpy.data.collections),
        "collections_removed": sorted(collections_removed),
    }


def _scene_list_collections_tool(params: dict[str, Any]) -> list[dict[str, Any]]:
    include_objects = params.get("include_objects", True)
    recursive = params.get("recursive", True)
    if not isinstance(include_objects, bool) or not isinstance(recursive, bool):
        raise CommandError("InvalidParams", "include_objects and recursive must be boolean.", 400)
    result: list[dict[str, Any]] = []
    for col, parent, depth in _scene_collections_flat(bpy.context.scene, recursive):
        entry: dict[str, Any] = {
            "name": col.name,
            "parent": parent.name if parent else None,
            "children": [child.name for child in col.children],
            "depth": depth,
        }
        if include_objects:
            entry["objects"] = [obj.name for obj in col.objects]
        result.append(entry)
    return result


def _scene_create_collection_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    parent_name = params.get("parent")
    if parent_name is not None and (not isinstance(parent_name, str) or not parent_name.strip()):
        raise CommandError("InvalidParams", "parent must be non-empty when provided.", 400)
    if bpy.data.collections.get(name) is not None:
        raise CommandError("CollectionExists", f"Collection '{name}' already exists.", 409)
    parent = None
    if parent_name is not None:
        parent = bpy.data.collections.get(parent_name)
        if parent is None:
            raise CommandError(
                "ParentCollectionNotFound",
                f"Parent collection '{parent_name}' does not exist.",
                404,
            )
    collection = bpy.data.collections.new(name)
    if parent is not None:
        parent.children.link(collection)
    else:
        bpy.context.scene.collection.children.link(collection)
    return {"name": collection.name, "parent": parent.name if parent else None}


def _scene_move_collection_tool(params: dict[str, Any]) -> dict[str, Any]:
    raw_names = params.get("object_names")
    if not isinstance(raw_names, list | tuple) or not raw_names:
        raise CommandError("InvalidParams", "object_names must be a non-empty list.", 400)
    collection_name = params.get("collection_name")
    if not isinstance(collection_name, str) or not collection_name.strip():
        raise CommandError("InvalidParams", "collection_name must be non-empty.", 400)
    unlink = params.get("unlink_from_others", True)
    create_missing = params.get("create_if_missing", True)
    if not isinstance(unlink, bool) or not isinstance(create_missing, bool):
        raise CommandError("InvalidParams", "unlink/create flags must be boolean.", 400)
    names: list[str] = []
    for raw in raw_names:
        if not isinstance(raw, str) or not raw.strip():
            raise CommandError("InvalidParams", "object_names entries must be strings.", 400)
        names.append(raw)
    objects = [_object(name) for name in names]
    collection = bpy.data.collections.get(collection_name)
    if collection is None and not create_missing:
        raise CommandError(
            "CollectionNotFound", f"Collection '{collection_name}' does not exist.", 404
        )
    created = False
    if collection is None:
        collection = bpy.data.collections.new(collection_name)
        bpy.context.scene.collection.children.link(collection)
        created = True
    for obj in objects:
        if obj.name not in collection.objects:
            collection.objects.link(obj)
        if unlink:
            for other in list(obj.users_collection):
                if other != collection:
                    other.objects.unlink(obj)
    return {
        "collection_name": collection.name,
        "object_names": [obj.name for obj in objects],
        "unlinked_from_others": unlink,
        "created_collection": created,
    }


def _scene_set_world_tool(params: dict[str, Any]) -> dict[str, Any]:
    color_raw = params.get("color")
    hdri_path = params.get("hdri_path")
    if color_raw is None and hdri_path is None:
        raise CommandError("InvalidParams", "Provide color or hdri_path.", 400)
    rgba = None
    if color_raw is not None:
        rgba, _ = _parse_color(color_raw)
    if hdri_path is not None and (not isinstance(hdri_path, str) or not hdri_path.strip()):
        raise CommandError("InvalidParams", "hdri_path must be non-empty.", 400)
    strength = _require_number(params.get("strength", 1.0), "strength", minimum=0.0)
    image = None
    if hdri_path is not None:
        absolute = bpy.path.abspath(hdri_path)
        if not os.path.isfile(absolute):
            raise CommandError(
                "HDRILoadFailed",
                f"HDRI file '{hdri_path}' does not exist or cannot be read.",
                404,
            )
        try:
            image = bpy.data.images.load(absolute, check_existing=True)
        except Exception as exc:
            raise CommandError(
                "HDRILoadFailed", f"Failed to load HDRI file '{hdri_path}': {exc}", 400
            ) from exc
    scene = bpy.context.scene
    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("World")
        scene.world = world
    tool_key = "mcp_tool_nodes_set_world_color"
    user_nodes = _material_user_nodes(world, tool_key)
    warnings = _user_node_warning_messages(user_nodes)
    world.use_nodes = True
    nodes = world.node_tree.nodes
    links = world.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputWorld")
    output.name = "World Output"
    background = nodes.new("ShaderNodeBackground")
    background.name = "Background"
    background.inputs["Strength"].default_value = strength
    links.new(background.outputs["Background"], output.inputs["Surface"])
    if image is not None:
        env = nodes.new("ShaderNodeTexEnvironment")
        env.name = "Environment Texture"
        env.image = image
        if rgba is not None:
            mix = nodes.new("ShaderNodeMixRGB")
            mix.name = "World Color Multiply"
            mix.blend_type = "MULTIPLY"
            mix.inputs["Fac"].default_value = 1.0
            links.new(env.outputs["Color"], mix.inputs["Color1"])
            mix.inputs["Color2"].default_value = rgba
            links.new(mix.outputs["Color"], background.inputs["Color"])
        else:
            links.new(env.outputs["Color"], background.inputs["Color"])
    else:
        background.inputs["Color"].default_value = rgba
    _store_tool_nodes(world, tool_key)
    response: dict[str, Any] = {
        "world": world.name,
        "strength": background.inputs["Strength"].default_value,
        "hdri_path": hdri_path,
        "image": image.name if image is not None else None,
        "color": list(rgba) if rgba is not None else None,
        "warnings": warnings,
        "removed_user_nodes": user_nodes,
        "nodes": [node.name for node in nodes],
    }
    return response


def _create_camera_tool(params: dict[str, Any]) -> dict[str, Any]:
    name_raw = params.get("name")
    if name_raw is not None and (not isinstance(name_raw, str) or not name_raw.strip()):
        raise CommandError("InvalidParams", "name must be non-empty when provided.", 400)
    type_raw = params.get("camera_type") or params.get("type") or "PERSP"
    if not isinstance(type_raw, str):
        raise CommandError("InvalidParams", "camera_type must be a string.", 400)
    camera_type = type_raw.upper()
    if camera_type not in {"PERSP", "ORTHO", "PANO"}:
        raise CommandError(
            "InvalidParams",
            f"camera_type must be PERSP, ORTHO, or PANO; got '{type_raw}'.",
            400,
        )
    location = _parse_vector3(params.get("location", (0.0, -5.0, 3.0)), "location")
    rotation = _parse_vector3(params.get("rotation", (1.109319, 0.0, 0.0)), "rotation")
    focal_raw = params.get("focal_length")
    ortho_raw = params.get("ortho_scale")
    focal = (
        _require_number(focal_raw, "focal_length", positive=True)
        if focal_raw is not None
        else None
    )
    ortho = (
        _require_number(ortho_raw, "ortho_scale", positive=True)
        if ortho_raw is not None
        else None
    )
    existing = bpy.data.objects.get(name_raw) if name_raw is not None else None
    if existing is not None:
        if existing.type != "CAMERA":
            raise CommandError(
                "InvalidObjectType",
                f"Object '{name_raw}' exists and is not a CAMERA.",
                409,
            )
        camera = existing
        reused = True
    else:
        object_name = name_raw or "Camera"
        if name_raw is None:
            existing_default = bpy.data.objects.get(object_name)
            if existing_default is not None and existing_default.type == "CAMERA":
                camera = existing_default
                reused = True
            else:
                object_name = "Camera"
                index = 1
                while bpy.data.objects.get(object_name) is not None:
                    object_name = f"Camera.{index:03d}"
                    index += 1
                reused = False
                data = bpy.data.cameras.new(object_name)
                camera = bpy.data.objects.new(object_name, data)
                bpy.context.scene.collection.objects.link(camera)
        else:
            data = bpy.data.cameras.new(name_raw)
            camera = bpy.data.objects.new(name_raw, data)
            bpy.context.scene.collection.objects.link(camera)
            reused = False
    camera.data.type = camera_type
    if focal is not None:
        camera.data.lens = focal
    if ortho is not None:
        camera.data.ortho_scale = ortho
    camera.location = location
    camera.rotation_mode = "XYZ"
    camera.rotation_euler = rotation
    result = _object_summary(camera)
    result.update(
        {
            "camera_type": camera.data.type,
            "focal_length": camera.data.lens,
            "ortho_scale": camera.data.ortho_scale,
            "reused": reused,
        }
    )
    return result


def _camera_set_active_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("camera_name") or params.get("name")
    camera = _camera_object(name)
    scene = bpy.context.scene
    previous = scene.camera.name if scene.camera else None
    scene.camera = camera
    return {
        "active_camera": camera.name,
        "previous_camera": previous,
        "changed": previous != camera.name,
    }


def _camera_set_property_tool(params: dict[str, Any]) -> dict[str, Any]:
    camera = _camera_object(params.get("name"))
    property_name = params.get("property_name") or params.get("property")
    if not isinstance(property_name, str) or not property_name.strip():
        raise CommandError("InvalidParams", "property_name must be non-empty.", 400)
    if "value" not in params:
        raise CommandError("InvalidParams", "value is required.", 400)
    info, _ = _set_nested_struct_property(
        camera.data, "Camera", property_name, params.get("value")
    )
    return {
        "name": camera.name,
        "property_name": property_name,
        "property": property_name,
        "old_value": info["old_value"],
        "value": info["value"],
    }


def _camera_point_at_tool(params: dict[str, Any]) -> dict[str, Any]:
    camera = _camera_object(params.get("name"))
    target_object = params.get("target_object")
    target_location = params.get("target_location")
    if (target_object is None) == (target_location is None):
        raise CommandError(
            "InvalidParams", "Provide exactly one of target_object or target_location.", 400
        )
    track_map = {
        "TRACK_NEGATIVE_Z": "-Z",
        "TRACK_Z": "Z",
        "TRACK_X": "X",
        "TRACK_Y": "Y",
        "TRACK_NEGATIVE_X": "-X",
        "TRACK_NEGATIVE_Y": "-Y",
    }
    up_map = {"UP_X": "X", "UP_Y": "Y", "UP_Z": "Z"}
    track_key = str(params.get("track_axis", "TRACK_NEGATIVE_Z")).upper()
    up_key = str(params.get("up_axis", "UP_Y")).upper()
    if track_key not in track_map:
        raise CommandError(
            "InvalidParams",
            f"Unsupported track_axis '{track_key}'; valid options: {sorted(track_map)}.",
            400,
        )
    if up_key not in up_map:
        raise CommandError(
            "InvalidParams",
            f"Unsupported up_axis '{up_key}'; valid options: {sorted(up_map)}.",
            400,
        )
    if target_object is not None:
        target = _object(target_object)
        bpy.context.view_layer.update()
        target_world = target.matrix_world.translation.copy()
    else:
        target_world = Vector(_parse_vector3(target_location, "target_location"))
    bpy.context.view_layer.update()
    camera_world = camera.matrix_world.copy()
    camera_world_pos = camera_world.translation.copy()
    direction = target_world - camera_world_pos
    if direction.length <= 1e-8:
        raise CommandError(
            "InvalidParams",
            "Target is at the same position as the camera; cannot aim camera.",
            400,
        )
    from mathutils import Matrix

    direction_normalized = direction.normalized()
    rotation = direction_normalized.to_track_quat(track_map[track_key], up_map[up_key])
    desired_world = Matrix.Translation(camera_world_pos) @ rotation.to_matrix().to_4x4()
    camera.matrix_world = desired_world
    bpy.context.view_layer.update()
    actual_forward = (
        camera.matrix_world.to_3x3() @ Vector((0.0, 0.0, -1.0))
    ).normalized()
    return {
        "name": camera.name,
        "target_location": list(target_world),
        "direction": list(direction_normalized),
        "track_axis": track_key,
        "up_axis": up_key,
        "world_position": list(camera.matrix_world.translation),
        "actual_forward": list(actual_forward),
    }


def _camera_from_view_tool(params: dict[str, Any]) -> dict[str, Any]:
    if bpy.app.background:
        raise CommandError(
            "No3DView",
            "camera_from_view requires an interactive 3D viewport; it is not available "
            "in --background mode. Use create_camera and point_camera_at instead.",
            400,
        )
    camera = _camera_object(params.get("name"))
    screen = getattr(bpy.context, "screen", None)
    if screen is None:
        raise CommandError(
            "No3DView", "No active 3D viewport found to copy a camera view from.", 400
        )
    for area in screen.areas:
        if area.type != "VIEW_3D":
            continue
        for space in area.spaces:
            if space.type != "VIEW_3D":
                continue
            view_matrix = space.region_3d.view_matrix
            world = view_matrix.inverted()
            camera.location = world.to_translation()
            camera.rotation_euler = world.to_euler()
            return {
                "name": camera.name,
                "status": "matched_viewport",
                "location": list(camera.location),
                "rotation": list(camera.rotation_euler),
            }
    raise CommandError(
        "No3DView", "No 3D viewport found to copy the camera view from.", 400
    )


def _constraint_valid_options(constraint_class: Any) -> list[str]:
    return sorted(
        prop.identifier
        for prop in constraint_class.bl_rna.properties
        if prop.identifier != "rna_type"
        and not prop.is_readonly
        and prop.identifier not in {"target", "influence"}
    )


def _camera_add_constraint_tool(params: dict[str, Any]) -> dict[str, Any]:
    camera = _camera_object(params.get("name"))
    ctype_raw = params.get("constraint_type")
    if not isinstance(ctype_raw, str) or ctype_raw.upper() not in _CONSTRAINT_CLASSES:
        raise CommandError(
            "InvalidParams",
            f"constraint_type must be one of {sorted(_CONSTRAINT_CLASSES)}.",
            400,
        )
    ctype = ctype_raw.upper()
    target_name = params.get("target_name")
    if not isinstance(target_name, str) or not target_name.strip():
        raise CommandError("InvalidParams", "target_name must be non-empty.", 400)
    target = _object(target_name)
    if target == camera:
        raise CommandError(
            "InvalidParams",
            f"Constraint target cannot be the same camera '{camera.name}' (itself).",
            400,
        )
    if ctype == "FOLLOW_PATH" and target.type != "CURVE":
        raise CommandError(
            "InvalidParams",
            f"FOLLOW_PATH target '{target.name}' must be a CURVE object; got {target.type}.",
            400,
        )
    influence = _require_number(
        params.get("influence", 1.0), "influence", minimum=0.0, maximum=1.0
    )
    options = params.get("options", {})
    if not isinstance(options, dict):
        raise CommandError("InvalidParams", "options must be an object/dict.", 400)
    constraint_class = getattr(bpy.types, _CONSTRAINT_CLASSES[ctype])
    props = constraint_class.bl_rna.properties
    valid_options = _constraint_valid_options(constraint_class)
    converted_options: dict[str, Any] = {}
    for key, value in options.items():
        if (
            not isinstance(key, str)
            or not key
            or not key.isidentifier()
            or key.startswith("_")
            or "__" in key
        ):
            raise CommandError(
                "InvalidParams",
                f"Invalid constraint option name {key!r}; valid options: {valid_options}.",
                400,
            )
        if key in {"target", "influence"}:
            raise CommandError(
                "InvalidParams",
                f"Option '{key}' is reserved; use target_name/influence parameters.",
                400,
            )
        prop = props.get(key)
        if prop is None or prop.is_readonly:
            raise CommandError(
                "InvalidParams",
                f"Invalid constraint option '{key}'; valid options: {valid_options}.",
                400,
            )
        converted_options[key] = _validate_rna_value(
            prop, value, f"Constraint {ctype}", key
        )
    existing = next(
        (
            constraint
            for constraint in camera.constraints
            if constraint.type == ctype and getattr(constraint, "target", None) == target
        ),
        None,
    )
    created = existing is None
    constraint = existing or camera.constraints.new(ctype)
    old_target = getattr(constraint, "target", None) if not created else None
    old_influence = constraint.influence if not created else None
    old_options = (
        {key: getattr(constraint, key) for key in converted_options}
        if not created
        else {}
    )
    try:
        constraint.target = target
        constraint.influence = influence
        for key, value in converted_options.items():
            setattr(constraint, key, value)
    except Exception as exc:
        if created:
            with contextlib.suppress(Exception):
                camera.constraints.remove(constraint)
        else:
            with contextlib.suppress(Exception):
                constraint.target = old_target
                constraint.influence = old_influence
                for key, value in old_options.items():
                    setattr(constraint, key, value)
        raise CommandError(
            "InvalidParams",
            f"Could not configure {ctype} constraint on '{camera.name}': {exc}",
            400,
        ) from exc
    return {
        "name": camera.name,
        "constraint_name": constraint.name,
        "constraint_type": ctype,
        "target_name": target.name,
        "influence": constraint.influence,
        "options": {
            key: _modifier_property_json(getattr(constraint, key))
            for key in converted_options
        },
        "reused": not created,
        "constraint_count": len(camera.constraints),
    }


def passthrough_scene(tool: str, params: dict[str, Any]) -> Any:
    """Handle scene, camera, light, modifier, animation, render, UV, geometry, and IO tools."""
    scene = bpy.context.scene
    if tool == "get_scene_info":
        return _scene_get_info_tool(params)
    if tool == "set_scene_property":
        if "value" not in params:
            raise CommandError("InvalidParams", "value is required.", 400)
        path = params.get("property_path") or params.get("property")
        info, _ = _set_nested_struct_property(scene, "Scene", path, params.get("value"))
        info["property_path"] = info["property"]
        return info
    if tool == "set_unit_system":
        return _scene_set_unit_tool(params)
    if tool == "set_frame":
        return _scene_set_frame_tool(params)
    if tool == "set_frame_range":
        return _scene_set_frame_range_tool(params)
    if tool == "clear_scene":
        return _scene_clear_tool(params)
    if tool == "list_collections":
        return _scene_list_collections_tool(params)
    if tool == "create_collection":
        return _scene_create_collection_tool(params)
    if tool == "move_to_collection":
        return _scene_move_collection_tool(params)
    if tool == "set_world_color":
        return _scene_set_world_tool(params)
    raise CommandError("UnsupportedTool", f"Tool '{tool}' needs a specialized handler.", 501)



def create_camera(params: dict[str, Any]) -> dict[str, Any]:
    return _create_camera_tool(params)



def _lights_list_tool(params: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for obj in bpy.data.objects:
        if obj.type != "LIGHT" or obj.data is None:
            continue
        data = obj.data
        light_type = str(data.type)
        if light_type == "SUN":
            size_value = float(getattr(data, "angle", 0.0))
            size_property = "angle"
        elif light_type == "AREA":
            size_value = float(getattr(data, "size", 0.0))
            size_property = "size"
        else:
            size_value = float(getattr(data, "shadow_soft_size", 0.0))
            size_property = "shadow_soft_size"
        entry = _object_summary(obj)
        entry.update({
            "light_type": light_type,
            "energy": float(data.energy),
            "color": [float(component) for component in data.color],
            "size": size_value,
            "size_property": size_property,
            "use_shadow": bool(data.use_shadow),
        })
        if light_type == "SUN":
            entry["angle"] = float(data.angle)
            entry["energy_unit"] = "irradiance (not watts)"
        else:
            entry["energy_unit"] = "watts"
        if light_type == "AREA":
            entry["size_y"] = float(data.size_y)
        if light_type == "SPOT":
            entry["spot_size"] = float(data.spot_size)
            entry["spot_blend"] = float(data.spot_blend)
        entries.append(entry)
    return sorted(entries, key=lambda item: item["name"])


def _light_delete_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    obj = _object(name)
    if obj.type != "LIGHT":
        raise CommandError(
            "InvalidObjectType",
            f"delete_light requires a LIGHT object; '{obj.name}' is {obj.type}.",
            400,
        )
    data = obj.data
    data_name = data.name if data is not None else None
    object_name = obj.name
    bpy.data.objects.remove(obj, do_unlink=True)
    data_removed = False
    if data is not None and data.users == 0:
        bpy.data.lights.remove(data)
        data_removed = True
    return {
        "deleted": object_name,
        "deleted_object": object_name,
        "light_data": data_name,
        "data_removed": data_removed,
    }


def _light_set_property_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    obj = _object(name)
    if obj.type != "LIGHT" or obj.data is None:
        raise CommandError(
            "InvalidObjectType",
            f"set_light_property requires a LIGHT object; '{obj.name}' is {obj.type}.",
            400,
        )
    property_name = params.get("property_name") or params.get("property")
    if not isinstance(property_name, str) or not property_name.strip():
        raise CommandError("InvalidParams", "property_name must be non-empty.", 400)
    if "value" not in params:
        raise CommandError("InvalidParams", "value is required.", 400)
    value = params["value"]
    if property_name == "color" and isinstance(value, str):
        rgba, _ = _parse_color(value)
        value = [rgba[0], rgba[1], rgba[2]]
    info, _ = _set_nested_struct_property(obj.data, "Light", property_name, value)
    return {
        "name": obj.name,
        "property": property_name,
        "property_name": property_name,
        "old_value": info["old_value"],
        "value": info["value"],
    }


def _create_light_tool(params: dict[str, Any]) -> dict[str, Any]:
    raw_name = params.get("name")
    if raw_name is not None and (not isinstance(raw_name, str) or not raw_name.strip()):
        raise CommandError("InvalidParams", "name must be non-empty when provided.", 400)
    light_type = params.get("light_type")
    if (
        not isinstance(light_type, str)
        or light_type.upper() not in {"POINT", "SUN", "SPOT", "AREA"}
    ):
        raise CommandError(
            "InvalidParams",
            "light_type must be one of ['AREA', 'POINT', 'SPOT', 'SUN'].",
            400,
        )
    light_type = light_type.upper()
    location = _parse_vector3(params.get("location", (0.0, 0.0, 5.0)), "location")
    rotation = _parse_vector3(params.get("rotation", (0.0, 0.0, 0.0)), "rotation")
    energy = _require_number(params.get("energy", 500.0), "energy", minimum=0.0)
    color_value = params.get("color", (1.0, 1.0, 1.0))
    rgba, _ = _parse_color(color_value)
    rgb = (rgba[0], rgba[1], rgba[2])
    size_raw = params.get("size")
    size_value = None if size_raw is None else _require_number(size_raw, "size", positive=True)
    target_name = raw_name.strip() if isinstance(raw_name, str) else "Light"
    existing = bpy.data.objects.get(target_name)
    if existing is not None and existing.type != "LIGHT":
        raise CommandError(
            "InvalidObjectType",
            f"Object '{target_name}' exists and is {existing.type}, not LIGHT.",
            400,
        )
    reused = existing is not None
    if existing is None:
        light_data = bpy.data.lights.new(target_name, light_type)
        light_obj = bpy.data.objects.new(target_name, light_data)
        bpy.context.scene.collection.objects.link(light_obj)
    else:
        light_obj = existing
        light_data = light_obj.data
    light_data.type = light_type
    if size_value is not None:
        if light_type == "SUN":
            light_data.angle = size_value
        elif light_type == "AREA":
            light_data.size = size_value
        else:
            light_data.shadow_soft_size = size_value
    light_data.energy = energy
    light_data.color = rgb
    light_obj.location = location
    light_obj.rotation_mode = "XYZ"
    light_obj.rotation_euler = rotation
    if light_type == "SUN":
        size_property = "angle"
        actual_size = float(light_data.angle)
    elif light_type == "AREA":
        size_property = "size"
        actual_size = float(light_data.size)
    else:
        size_property = "shadow_soft_size"
        actual_size = float(light_data.shadow_soft_size)
    response = _object_summary(light_obj)
    response.update({
        "light_type": light_type,
        "energy": float(light_data.energy),
        "color": [float(component) for component in light_data.color],
        "size": actual_size,
        "size_property": size_property,
        "reused": reused,
        "energy_unit": "irradiance (not watts)" if light_type == "SUN" else "watts",
    })
    return response


def create_light(params: dict[str, Any]) -> dict[str, Any]:
    return _create_light_tool(params)


def execute_python(params: dict[str, Any]) -> dict[str, Any]:
    """Execute validated Python in Blender with timeout and import controls."""
    code = params.get("code")
    if not isinstance(code, str) or not code:
        raise CommandError("InvalidParams", "code must be a non-empty string.", 400)
    timeout = _script_timeout(params, 10.0, 110.0)
    allowed_imports = _allowed_script_imports(params.get("allowed_imports"))
    return_last_expression = bool(params.get("return_last_expression", True))
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise CommandError("InvalidParams", f"Invalid Python syntax: {exc}", 400) from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root not in allowed_imports:
                    raise CommandError(
                        "InvalidParams",
                        f"Import '{alias.name}' is not allowed; allowed_imports={allowed_imports}. "
                        "Add it to allowed_imports if it is supported.",
                        400,
                    )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root not in allowed_imports:
                raise CommandError(
                    "InvalidParams",
                    f"Import from '{node.module}' is not allowed; "
                    f"allowed_imports={allowed_imports}. Add it to allowed_imports if supported.",
                    400,
                )
    last_expression: ast.Expression | None = None
    if return_last_expression and tree.body and isinstance(tree.body[-1], ast.Expr):
        last_expression = ast.Expression(tree.body[-1].value)
        ast.fix_missing_locations(last_expression)
        tree.body = tree.body[:-1]
    allowed_set = set(allowed_imports)
    real_import = builtins.__import__

    def guarded_import(
        name: str,
        globals_value: Any = None,
        locals_value: Any = None,
        fromlist: Any = (),
        level: int = 0,
    ) -> Any:
        root = name.split(".", 1)[0]
        if level == 0 and root not in allowed_set:
            raise ImportError(
                f"Import '{name}' is not allowed; allowed_imports={allowed_imports}"
            )
        return real_import(name, globals_value, locals_value, fromlist, level)

    stdout = io.StringIO()
    globals_dict = {
        "__builtins__": {**vars(builtins), "__import__": guarded_import},
        "bpy": bpy,
        "bmesh": bmesh,
        "math": math,
        "mathutils": mathutils,
        "os": os,
        "json": json,
    }
    code_object = compile(tree, "<mcp_execute_python>", "exec")
    eval_code = (
        compile(last_expression, "<mcp_execute_python>", "eval")
        if last_expression is not None
        else None
    )

    def run_script() -> Any:
        exec(code_object, globals_dict)
        if eval_code is not None:
            return eval(eval_code, globals_dict)
        return None

    previous_stdout = sys.stdout
    sys.stdout = stdout
    try:
        result = _run_with_time_limit(run_script, timeout, "Python execution")
        return {"stdout": stdout.getvalue(), "result": result, "errors": None}
    except _ExecutionTimeout as exc:
        raise CommandError(
            "Timeout",
            f"Python execution exceeded timeout_seconds={timeout:g}s. The watchdog "
            "thread cannot interrupt a blocking C call such as a render.",
            504,
        ) from exc
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        parts = [f"{type(exc).__name__}: {exc}", traceback.format_exc(limit=8).strip()]
        if stdout.getvalue():
            parts.append(f"stdout before the error:\n{stdout.getvalue()[-4000:]}")
        raise CommandError("PythonExecutionError", "\n\n".join(parts), 500) from exc
    finally:
        sys.stdout = previous_stdout


def evaluate_expression(params: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a Python expression with a watchdog timeout."""
    expression = params.get("expression")
    if not isinstance(expression, str) or not expression:
        raise CommandError("InvalidParams", "expression must be a non-empty string.", 400)
    timeout = _script_timeout(params, 5.0, 60.0)
    expression_code = compile(expression, "<mcp_evaluate_expression>", "eval")

    def run_expression() -> Any:
        return eval(expression_code, {"bpy": bpy, "math": math, "json": json}, {})

    try:
        value = _run_with_time_limit(run_expression, timeout, "Expression evaluation")
        return {"result": repr(value)}
    except _ExecutionTimeout as exc:
        raise CommandError(
            "Timeout",
            f"Expression evaluation exceeded timeout_seconds={timeout:g}s. "
            "The watchdog thread cannot interrupt a blocking C call.",
            504,
        ) from exc


def _modifier_type_names() -> list[str]:
    """Return valid Blender modifier type identifiers."""
    try:
        return sorted(bpy.types.Modifier.bl_rna.properties["type"].enum_items.keys())
    except Exception:
        return [
            "ARRAY",
            "BEVEL",
            "BOOLEAN",
            "CURVE",
            "DECIMATE",
            "DISPLACE",
            "LATTICE",
            "MIRROR",
            "REMESH",
            "SCREW",
            "SHRINKWRAP",
            "SKIN",
            "SOLIDIFY",
            "SUBSURF",
            "WAVE",
            "WELD",
        ]


def _require_modifier_object(obj: Any, operation: str) -> None:
    """Require an object type that owns a real modifier stack."""
    supported = {
        "MESH",
        "CURVE",
        "SURFACE",
        "FONT",
        "META",
        "LATTICE",
        "VOLUME",
        "POINTCLOUD",
        "GREASEPENCIL",
        "CURVES",
    }
    if getattr(obj, "type", None) not in supported or not hasattr(obj, "modifiers"):
        raise CommandError(
            "InvalidObjectType",
            f"{operation} requires a geometry object with modifiers; "
            f"'{obj.name}' is {getattr(obj, 'type', 'UNKNOWN')}.",
            400,
        )


def _modifier_valid_properties(modifier: Any) -> list[str]:
    """List writable public property names on a modifier."""
    names: list[str] = []
    for key in modifier.bl_rna.properties.keys():
        if key == "rna_type":
            continue
        prop = modifier.bl_rna.properties.get(key)
        if prop is None or getattr(prop, "is_readonly", False):
            continue
        names.append(key)
    return sorted(names)


def _modifier_property_json(value: Any) -> Any:
    """Convert a Blender property value to a JSON-compatible value."""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if (
        not isinstance(value, str | bytes | bytearray | dict)
        and hasattr(value, "__len__")
        and hasattr(value, "__getitem__")
    ):
        try:
            return [_modifier_property_json(item) for item in value]
        except Exception:
            pass
    if hasattr(value, "__iter__") and not isinstance(value, bytes | bytearray | dict):
        try:
            return [_modifier_property_json(item) for item in value]
        except Exception:
            pass
    if hasattr(value, "name"):
        return value.name
    return None


def _modifier_value_error(
    modifier: Any,
    prop_name: str,
    value: Any,
    expected: str,
    prop_type: Any,
    prop_name_for_error: str,
) -> CommandError:
    """Build a consistent invalid-property error listing valid options."""
    valid = _modifier_valid_properties(modifier)
    details = f"Valid writable properties: {valid}."
    if prop_type is not None and getattr(prop_type, "type", None) == "ENUM":
        try:
            options = [item.identifier for item in prop_type.enum_items]
        except Exception:
            options = []
        if options:
            details += f" Valid options: {options}."
    return CommandError(
        "InvalidParams",
        f"Invalid value {value!r} for modifier '" + modifier.name + "' property '"
        + prop_name_for_error + "': expected " + expected + ". " + details,
        400,
    )


def _convert_modifier_value(
    modifier: Any,
    prop_name: str,
    prop: Any,
    value: Any,
) -> Any:
    """Validate and convert one modifier property value."""
    prop_type = getattr(prop, "type", "")
    is_array = bool(getattr(prop, "is_array", False))
    array_len = int(getattr(prop, "array_length", 0) or 0)
    enum_options: list[str] = []
    if prop_type == "ENUM":
        try:
            enum_options = [item.identifier for item in prop.enum_items]
        except Exception:
            enum_options = []

    def convert_scalar(raw: Any) -> Any:
        if prop_type == "BOOLEAN":
            if not isinstance(raw, bool):
                raise _modifier_value_error(
                    modifier, prop_name, raw, "boolean (bool)", None, prop_name
                )
            return raw
        if prop_type == "INT":
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise _modifier_value_error(
                    modifier, prop_name, raw, "integer (int)", None, prop_name
                )
            limits = [getattr(prop, "hard_min", None), getattr(prop, "soft_min", None)]
            mins = [
                limit for limit in limits if isinstance(limit, int | float) and limit > -1e20
            ]
            if mins and raw < max(mins):
                raise _modifier_value_error(
                    modifier, prop_name, raw, f"integer (int) >= {max(mins)}", None, prop_name
                )
            limits = [getattr(prop, "hard_max", None), getattr(prop, "soft_max", None)]
            maxs = [limit for limit in limits if isinstance(limit, int | float) and limit < 1e20]
            if maxs and raw > min(maxs):
                raise _modifier_value_error(
                    modifier, prop_name, raw, f"integer (int) <= {min(maxs)}", None, prop_name
                )
            return int(raw)
        if prop_type == "FLOAT":
            if isinstance(raw, bool) or not isinstance(raw, int | float):
                raise _modifier_value_error(
                    modifier, prop_name, raw, "number (float)", None, prop_name
                )
            number = float(raw)
            if not math.isfinite(number):
                raise _modifier_value_error(
                    modifier, prop_name, raw, "finite number (float)", None, prop_name
                )
            limits = [getattr(prop, "hard_min", None), getattr(prop, "soft_min", None)]
            mins = [
                limit for limit in limits if isinstance(limit, int | float) and limit > -1e20
            ]
            if mins and number < max(mins):
                raise _modifier_value_error(
                    modifier, prop_name, raw, f"number (float) >= {max(mins)}", None, prop_name
                )
            limits = [getattr(prop, "hard_max", None), getattr(prop, "soft_max", None)]
            maxs = [limit for limit in limits if isinstance(limit, int | float) and limit < 1e20]
            if maxs and number > min(maxs):
                raise _modifier_value_error(
                    modifier, prop_name, raw, f"number (float) <= {min(maxs)}", None, prop_name
                )
            return number
        if prop_type == "STRING":
            if not isinstance(raw, str):
                raise _modifier_value_error(
                    modifier, prop_name, raw, "string (str)", None, prop_name
                )
            return raw
        if prop_type == "ENUM":
            if not isinstance(raw, str):
                raise _modifier_value_error(
                    modifier, prop_name, raw, f"enum string; valid options {enum_options}",
                    prop, prop_name
                )
            if enum_options and raw not in enum_options:
                raise _modifier_value_error(
                    modifier, prop_name, raw, f"enum option {enum_options}", prop, prop_name
                )
            return raw
        raise _modifier_value_error(
            modifier, prop_name, raw, f"supported property type (got {prop_type})", None, prop_name
        )

    if is_array:
        if not isinstance(value, list | tuple):
            raise _modifier_value_error(
                modifier, prop_name, value, f"array of length {array_len}", prop, prop_name
            )
        if len(value) != array_len:
            raise _modifier_value_error(
                modifier, prop_name, value, f"array of length {array_len} (got {len(value)})",
                prop, prop_name
            )
        return [convert_scalar(item) for item in value]
    if prop_type == "POINTER":
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise _modifier_value_error(
                modifier, prop_name, value, "object/data-block name string or null", None, prop_name
            )
        fixed = getattr(prop, "fixed_type", None)
        fixed_names: set[str] = set()
        for attr in ("identifier", "name", "__name__"):
            candidate_name = getattr(fixed, attr, None)
            if isinstance(candidate_name, str) and candidate_name:
                fixed_names.add(candidate_name)
        if fixed is not None:
            fixed_names.add(type(fixed).__name__)
        pointer_targets: list[tuple[set[str], Any, str]] = [
            ({"Object"}, bpy.data.objects, "Object"),
            ({"Collection"}, bpy.data.collections, "Collection"),
            ({"Texture"}, bpy.data.textures, "Texture"),
            ({"NodeTree"}, bpy.data.node_groups, "NodeTree"),
            ({"Material"}, bpy.data.materials, "Material"),
            ({"Image"}, bpy.data.images, "Image"),
            ({"Mesh"}, bpy.data.meshes, "Mesh"),
            ({"Curve"}, bpy.data.curves, "Curve"),
            ({"Scene"}, bpy.data.scenes, "Scene"),
            ({"World"}, bpy.data.worlds, "World"),
            ({"Camera"}, bpy.data.cameras, "Camera"),
            ({"Light"}, bpy.data.lights, "Light"),
            ({"Armature"}, bpy.data.armatures, "Armature"),
            ({"Action"}, bpy.data.actions, "Action"),
            ({"Text"}, bpy.data.texts, "Text"),
            ({"Lattice"}, bpy.data.lattices, "Lattice"),
            ({"MetaBall"}, bpy.data.metaballs, "MetaBall"),
            ({"PointCloud"}, bpy.data.pointclouds, "PointCloud"),
            ({"Volume"}, bpy.data.volumes, "Volume"),
        ]
        target = next(
            (item for item in pointer_targets if item[0] & fixed_names),
            None,
        )
        if target is None:
            raise CommandError(
                "InvalidParams",
                f"Unsupported pointer target type for modifier '{modifier.name}' property "
                f"'{prop_name}' (RNA type {sorted(fixed_names)}). Valid writable properties: "
                f"{_modifier_valid_properties(modifier)}.",
                400,
            )
        _, collection, kind = target
        candidate = collection.get(value)
        if candidate is not None:
            return candidate
        existing = sorted(collection.keys())[:20]
        raise CommandError(
            "InvalidParams",
            f"{kind} '{value}' does not exist for modifier '{modifier.name}' property "
            f"'{prop_name}'. Existing {kind}s include: {existing}.",
            400,
        )
    return convert_scalar(value)


def _set_modifier_property_checked(modifier: Any, prop_name: str, value: Any) -> tuple[Any, Any]:
    """Validate and set one modifier property, rolling back on error."""
    if not isinstance(prop_name, str) or not prop_name:
        raise CommandError("InvalidParams", "property_name must be a non-empty string.", 400)
    prop = modifier.bl_rna.properties.get(prop_name)
    valid = _modifier_valid_properties(modifier)
    if prop is None:
        raise CommandError(
            "InvalidParams",
            f"Modifier '{modifier.name}' has no property '{prop_name}'. "
            f"Valid writable properties: {valid}.",
            400,
        )
    if getattr(prop, "is_readonly", False):
        raise CommandError(
            "InvalidParams",
            f"Modifier '{modifier.name}' property '{prop_name}' is read-only. "
            f"Valid writable properties: {valid}.",
            400,
        )
    old_raw = getattr(modifier, prop_name)
    old_restore = list(old_raw) if bool(getattr(prop, "is_array", False)) else old_raw
    old_json = _modifier_property_json(old_raw)
    converted = _convert_modifier_value(modifier, prop_name, prop, value)
    try:
        setattr(modifier, prop_name, converted)
    except Exception as exc:
        with contextlib.suppress(Exception):
            setattr(modifier, prop_name, old_restore)
        raise _modifier_value_error(
            modifier, prop_name, value, f"compatible value ({exc})", prop, prop_name
        ) from exc
    return old_json, _modifier_property_json(getattr(modifier, prop_name))


def _add_modifier_tool(params: dict[str, Any]) -> dict[str, Any]:
    """Add one modifier with validated type/properties and rollback on failure."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _require_modifier_object(obj, "add_modifier")
    raw_type = params.get("modifier_type") or params.get("type")
    if not isinstance(raw_type, str) or not raw_type:
        raise CommandError("InvalidParams", "modifier_type must be a non-empty string.", 400)
    mod_type = raw_type.upper()
    valid_types = _modifier_type_names()
    if mod_type not in valid_types:
        raise CommandError(
            "InvalidParams",
            f"Unsupported modifier_type '{raw_type}'. Valid options: {valid_types}.",
            400,
        )
    name = params.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise CommandError("InvalidParams", "name must be non-empty when provided.", 400)
    properties = params.get("properties", {})
    if not isinstance(properties, dict):
        raise CommandError("InvalidParams", "properties must be an object/dict.", 400)
    modifier = obj.modifiers.new(name or mod_type, mod_type)
    if modifier is None:
        raise CommandError(
            "InvalidParams",
            f"Could not add modifier type '{mod_type}' to '{obj.name}' ({obj.type}).",
            400,
        )
    if mod_type == "SKIN" and obj.type == "MESH":
        with contextlib.suppress(Exception):
            skin_layers = obj.data.skin_vertices
            if len(skin_layers) == 0:
                skin_layers.new(name="Skin")
            layer = skin_layers[0]
            if len(layer.data) > 0 and not any(item.use_root for item in layer.data):
                layer.data[0].use_root = True
    try:
        for key, value in properties.items():
            _set_modifier_property_checked(modifier, key, value)
    except Exception:
        with contextlib.suppress(Exception):
            obj.modifiers.remove(modifier)
        raise
    return {
        "object_name": obj.name,
        "modifier_name": modifier.name,
        "type": modifier.type,
    }


def _get_modifier_target(params: dict[str, Any], tool_name: str) -> tuple[Any, Any]:
    """Resolve object and named modifier with clear errors."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _require_modifier_object(obj, tool_name)
    modifier_name = params.get("modifier_name")
    if not isinstance(modifier_name, str) or not modifier_name:
        raise CommandError("InvalidParams", "modifier_name must be a non-empty string.", 400)
    modifier = obj.modifiers.get(modifier_name)
    if modifier is None:
        raise CommandError(
            "ModifierNotFound",
            f"Modifier '{modifier_name}' does not exist on '{obj.name}'. "
            f"Available modifiers: {[m.name for m in obj.modifiers]}.",
            404,
        )
    return obj, modifier


def _set_modifier_property_tool(params: dict[str, Any]) -> dict[str, Any]:
    obj, modifier = _get_modifier_target(params, "set_modifier_property")
    prop_name = params.get("property_name") or params.get("property")
    if not isinstance(prop_name, str) or not prop_name:
        raise CommandError("InvalidParams", "property_name must be a non-empty string.", 400)
    if "value" not in params:
        raise CommandError("InvalidParams", "value is required for set_modifier_property.", 400)
    old_value, new_value = _set_modifier_property_checked(modifier, prop_name, params["value"])
    return {
        "object_name": obj.name,
        "modifier_name": modifier.name,
        "property_name": prop_name,
        "old_value": old_value,
        "value": new_value,
        "type": modifier.type,
    }


def _remove_modifier_tool(params: dict[str, Any]) -> dict[str, Any]:
    obj, modifier = _get_modifier_target(params, "remove_modifier")
    removed_name = modifier.name
    removed_type = modifier.type
    obj.modifiers.remove(modifier)
    return {
        "object_name": obj.name,
        "modifier_name": removed_name,
        "removed_type": removed_type,
        "remaining": [m.name for m in obj.modifiers],
    }


def _list_modifiers_tool(params: dict[str, Any]) -> list[dict[str, Any]]:
    object_name = params.get("object_name") or params.get("name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _require_modifier_object(obj, "list_modifiers")
    include_properties = params.get("include_properties", True)
    if not isinstance(include_properties, bool):
        raise CommandError("InvalidParams", "include_properties must be a boolean.", 400)
    result: list[dict[str, Any]] = []
    for index, modifier in enumerate(obj.modifiers):
        entry: dict[str, Any] = {
            "name": modifier.name,
            "type": modifier.type,
            "index": index,
        }
        if include_properties:
            props: dict[str, Any] = {}
            for key in modifier.bl_rna.properties.keys():
                if key in {"rna_type", "name", "type"}:
                    continue
                prop = modifier.bl_rna.properties.get(key)
                if prop is None or getattr(prop, "is_readonly", False):
                    continue
                try:
                    value = _modifier_property_json(getattr(modifier, key))
                except Exception:
                    continue
                props[key] = value
            entry["properties"] = props
        result.append(entry)
    return result


def _reorder_modifier_tool(params: dict[str, Any]) -> dict[str, Any]:
    obj, modifier = _get_modifier_target(params, "reorder_modifier")
    _raise_if_hidden(obj, "reorder_modifier")
    direction_raw = params.get("direction", "UP")
    if not isinstance(direction_raw, str) or not direction_raw:
        raise CommandError(
            "InvalidParams", "direction must be UP, DOWN, TOP, BOTTOM, or INDEX.", 400
        )
    direction = direction_raw.upper()
    if direction not in {"UP", "DOWN", "TOP", "BOTTOM", "INDEX"}:
        raise CommandError(
            "InvalidParams",
            f"Unsupported direction '{direction_raw}'; valid: UP, DOWN, TOP, BOTTOM, INDEX.",
            400,
        )
    count = len(obj.modifiers)
    old_index = obj.modifiers.find(modifier.name)
    raw_index = params.get("index")
    if direction == "INDEX":
        if raw_index is None:
            raise CommandError(
                "InvalidParams",
                f"index is required for direction INDEX; valid range is 0..{count - 1}.",
                400,
            )
        index = _require_integer(raw_index, "index", minimum=0)
        if index >= count:
            raise CommandError(
                "InvalidParams",
                f"index {index} is out of range for {count} modifiers; "
                f"valid range is 0..{count - 1}.",
                400,
            )
        target_index = index
    else:
        if raw_index is not None:
            raise CommandError(
                "InvalidParams",
                "index is only valid with direction 'INDEX'; omit it for UP/DOWN/TOP/BOTTOM.",
                400,
            )
        if direction == "UP":
            target_index = max(0, old_index - 1)
        elif direction == "DOWN":
            target_index = min(count - 1, old_index + 1)
        elif direction == "TOP":
            target_index = 0
        else:
            target_index = count - 1
    if target_index != old_index:
        previous_selection = list(bpy.context.selected_objects)
        previous_active = bpy.context.view_layer.objects.active
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        try:
            move_result = bpy.ops.object.modifier_move_to_index(
                modifier=modifier.name, index=target_index
            )
            if "FINISHED" not in move_result:
                raise CommandError(
                    "ReorderFailed",
                    f"Blender could not move modifier '{modifier.name}' to index {target_index}.",
                    500,
                )
        finally:
            _restore_selection(previous_selection, previous_active)
    order = [m.name for m in obj.modifiers]
    final_index = order.index(modifier.name)
    return {
        "object_name": obj.name,
        "modifier_name": modifier.name,
        "direction": direction,
        "old_index": old_index,
        "index": final_index,
        "order": order,
    }


def _mesh_geometry_changed(
    obj: Any, before_coords: list[Any], before_counts: dict[str, int]
) -> bool:
    after_counts = _mesh_counts_payload(obj)
    if after_counts != before_counts:
        return True
    if obj.type != "MESH":
        return False
    after_coords = [tuple(round(c, 5) for c in v.co) for v in obj.data.vertices]
    return after_coords != before_coords


def _apply_modifier_tool(params: dict[str, Any]) -> dict[str, Any]:
    obj, modifier = _get_modifier_target(params, "apply_modifier")
    as_shapekey = params.get("as_shapekey", False)
    keep_modifier = params.get("keep_modifier", False)
    if not isinstance(as_shapekey, bool):
        raise CommandError("InvalidParams", "as_shapekey must be a boolean.", 400)
    if not isinstance(keep_modifier, bool):
        raise CommandError("InvalidParams", "keep_modifier must be a boolean.", 400)
    _raise_if_hidden(obj, "apply_modifier")
    _raise_if_shared_data(obj, "apply a modifier to")
    if obj.type == "MESH" and (obj.data is None or len(obj.data.vertices) == 0):
        raise CommandError(
            "EmptyMesh", f"Mesh object '{obj.name}' has no geometry to apply a modifier to.", 400
        )
    if as_shapekey and obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"apply_modifier as_shapekey requires a MESH object; '{obj.name}' is {obj.type}.",
            400,
        )
    modifier_name = modifier.name
    modifier_type = modifier.type
    index = obj.modifiers.find(modifier_name)
    warning = None
    if index > 0:
        warning = (
            f"Applying modifier '{modifier_name}' at stack index {index} is not first; "
            "the resulting geometry may differ from the evaluated modifier stack."
        )
    before_counts = _mesh_counts_payload(obj)
    before_coords = (
        [tuple(round(c, 5) for c in v.co) for v in obj.data.vertices]
        if obj.type == "MESH"
        else []
    )
    before_bounds = _bounds_for(obj)
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    shape_key_name: str | None = None
    kept_modifier_name: str | None = None
    try:
        if as_shapekey:
            existing_keys = (
                {key.name for key in obj.data.shape_keys.key_blocks}
                if obj.data.shape_keys is not None
                else set()
            )
            try:
                shape_result = bpy.ops.object.modifier_apply_as_shapekey(
                    modifier=modifier_name, keep_modifier=keep_modifier
                )
            except Exception as exc:
                raise CommandError(
                    "InvalidParams",
                    f"Cannot apply modifier '{modifier_name}' as shape key on '{obj.name}': {exc}. "
                    "Only deforming modifiers (DISPLACE, WAVE, SIMPLE_DEFORM) can be applied as "
                    "shape keys; use as_shapekey=false for topology-changing modifiers.",
                    400,
                ) from exc
            if "FINISHED" not in shape_result:
                raise CommandError(
                    "ShapeKeyApplyFailed",
                    f"Blender did not apply modifier '{modifier_name}' as a shape key.",
                    500,
                )
            keys = list(obj.data.shape_keys.key_blocks) if obj.data.shape_keys else []
            new_keys = [key.name for key in keys if key.name not in existing_keys]
            shape_key_name = new_keys[-1] if new_keys else (keys[-1].name if keys else None)
            if keep_modifier and obj.modifiers.get(modifier_name) is not None:
                kept_modifier_name = modifier_name
        else:
            copy_modifier = None
            if keep_modifier:
                before_names = {m.name for m in obj.modifiers}
                copy_result = bpy.ops.object.modifier_copy(modifier=modifier_name)
                if "FINISHED" not in copy_result:
                    raise CommandError(
                        "ModifierCopyFailed",
                        f"Blender could not copy modifier '{modifier_name}' before applying it.",
                        500,
                    )
                copies = [m for m in obj.modifiers if m.name not in before_names]
                if not copies:
                    raise CommandError(
                        "ModifierCopyFailed",
                        f"Could not locate the retained copy of modifier '{modifier_name}'.",
                        500,
                    )
                copy_modifier = copies[-1]
            try:
                apply_result = bpy.ops.object.modifier_apply(modifier=modifier_name)
            except Exception as exc:
                if copy_modifier is not None:
                    with contextlib.suppress(Exception):
                        obj.modifiers.remove(copy_modifier)
                raise CommandError(
                    "ModifierApplyFailed",
                    f"Could not apply modifier '{modifier_name}' on '{obj.name}': {exc}.",
                    400,
                ) from exc
            if "FINISHED" not in apply_result:
                if copy_modifier is not None:
                    with contextlib.suppress(Exception):
                        obj.modifiers.remove(copy_modifier)
                raise CommandError(
                    "ModifierApplyFailed",
                    f"Blender did not apply modifier '{modifier_name}' on '{obj.name}'.",
                    500,
                )
            if copy_modifier is not None:
                copy_modifier.name = modifier_name
                kept_modifier_name = copy_modifier.name
    finally:
        _restore_selection(previous_selection, previous_active)
    after_counts = _mesh_counts_payload(obj)
    after_bounds = _bounds_for(obj)
    geometry_changed = _mesh_geometry_changed(obj, before_coords, before_counts)
    return {
        "object_name": obj.name,
        "modifier_name": modifier_name,
        "modifier_type": modifier_type,
        "applied": True,
        "as_shapekey": as_shapekey,
        "applied_as_shapekey": as_shapekey,
        "keep_modifier": keep_modifier,
        "kept_modifier_name": kept_modifier_name,
        "shape_key": shape_key_name,
        "geometry_changed": geometry_changed,
        "warning": warning,
        "warnings": [warning] if warning else [],
        "vertices_before": before_counts.get("vertices", 0),
        "vertices_after": after_counts.get("vertices", 0),
        "edges_before": before_counts.get("edges", 0),
        "edges_after": after_counts.get("edges", 0),
        "faces_before": before_counts.get("faces", 0),
        "faces_after": after_counts.get("faces", 0),
        "bounds_before": before_bounds,
        "bounds_after": after_bounds,
    }


def _generic_object_tool(tool: str, params: dict[str, Any]) -> Any:
    if tool == "set_active_camera" or tool == "set_render_camera":
        return _camera_set_active_tool(params)
    if tool == "set_camera_property":
        return _camera_set_property_tool(params)
    if tool == "point_camera_at":
        return _camera_point_at_tool(params)
    if tool == "camera_from_view":
        return _camera_from_view_tool(params)
    if tool == "add_camera_constraint":
        return _camera_add_constraint_tool(params)
    if tool == "list_lights":
        return _lights_list_tool(params)
    if tool == "delete_light":
        return _light_delete_tool(params)
    if tool == "set_light_property":
        return _light_set_property_tool(params)
    if tool == "add_modifier":
        return _add_modifier_tool(params)
    if tool == "set_modifier_property":
        return _set_modifier_property_tool(params)
    if tool == "apply_modifier":
        return _apply_modifier_tool(params)
    if tool == "remove_modifier":
        return _remove_modifier_tool(params)
    if tool == "reorder_modifier":
        return _reorder_modifier_tool(params)
    if tool == "list_modifiers":
        return _list_modifiers_tool(params)
    if tool == "insert_keyframe":
        return _insert_keyframe_tool(params)
    if tool == "delete_keyframe":
        return _delete_keyframe_tool(params)
    if tool == "list_keyframes":
        return _list_keyframes_tool(params)
    raise CommandError("UnsupportedTool", f"Tool '{tool}' needs a specialized handler.", 501)


def _capsule_object(
    name: str,
    radius: float,
    depth: float,
    segments: int,
) -> bpy.types.Object:
    """Create a single capsule mesh centered on its local origin along Z."""
    seg = max(8, int(segments))
    r = abs(radius)
    half_body = max(0.0, abs(depth) / 2.0 - r)
    ring_count = max(4, seg // 4)
    rings: list[tuple[float, float]] = []
    if half_body <= 1e-9:
        for k in range(1, ring_count * 2):
            theta = -math.pi / 2.0 + math.pi * k / (ring_count * 2)
            rings.append((r * math.cos(theta), r * math.sin(theta)))
    else:
        for k in range(1, ring_count + 1):
            theta = -math.pi / 2.0 + (math.pi / 2.0) * k / ring_count
            rings.append((r * math.cos(theta), -half_body + r * math.sin(theta)))
        rings.append((r, half_body))
        for k in range(1, ring_count):
            theta = (math.pi / 2.0) * k / ring_count
            rings.append((r * math.cos(theta), half_body + r * math.sin(theta)))
    verts: list[tuple[float, float, float]] = [(0.0, 0.0, -half_body - r)]
    for ring_radius, ring_z in rings:
        for index in range(seg):
            angle = math.tau * index / seg
            verts.append(
                (ring_radius * math.cos(angle), ring_radius * math.sin(angle), ring_z)
            )
    top_tip = len(verts)
    verts.append((0.0, 0.0, half_body + r))
    faces: list[tuple[int, ...]] = []
    first_ring = 1
    for index in range(seg):
        nxt = (index + 1) % seg
        faces.append((0, first_ring + nxt, first_ring + index))
    for ring_index in range(len(rings) - 1):
        lower = 1 + ring_index * seg
        upper = 1 + (ring_index + 1) * seg
        for index in range(seg):
            nxt = (index + 1) % seg
            faces.append(
                (lower + index, lower + nxt, upper + nxt, upper + index)
            )
    last_ring = 1 + (len(rings) - 1) * seg
    for index in range(seg):
        nxt = (index + 1) % seg
        faces.append((top_tip, last_ring + index, last_ring + nxt))
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    _shade_flat(obj)
    return _link_object(obj)


def _center_object_origin(obj: bpy.types.Object) -> None:
    """Center the object origin on its bounds without affecting other objects."""
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")


def _local_mesh_dimensions(obj: bpy.types.Object) -> tuple[float, float, float]:
    """Return local mesh AABB dimensions without object transforms."""
    if obj.type != "MESH" or not obj.data.vertices:
        return (1.0, 1.0, 1.0)
    xs = [vertex.co.x for vertex in obj.data.vertices]
    ys = [vertex.co.y for vertex in obj.data.vertices]
    zs = [vertex.co.z for vertex in obj.data.vertices]
    return (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))


def create_primitive(params: dict[str, Any]) -> dict[str, Any]:
    """Create a universal modeling primitive."""
    primitive_type = params.get("type")
    if not isinstance(primitive_type, str) or not primitive_type:
        raise CommandError(
            "InvalidParams",
            "type is required; choose a supported primitive type.",
            400,
        )
    supported = {
        "cube",
        "box",
        "beveled_box",
        "plane",
        "cylinder",
        "cone",
        "sphere",
        "uv_sphere",
        "icosphere",
        "torus",
        "wedge",
        "capsule",
        "pipe",
        "column",
        "panel",
        "slab",
        "monkey",
    }
    if primitive_type not in supported:
        raise CommandError(
            "UnsupportedPrimitive",
            f"Primitive '{primitive_type}' is not supported; choose one of "
            f"{sorted(supported)}.",
            400,
        )
    name = params.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise CommandError("InvalidParams", "name must be non-empty when provided.", 400)
    location = _parse_vector3(params.get("location", (0.0, 0.0, 0.0)), "location")
    rotation = _parse_vector3(params.get("rotation", (0.0, 0.0, 0.0)), "rotation")
    size = _parse_vector3(params.get("size", (1.0, 1.0, 1.0)), "size")
    if any(abs(component) <= 1e-12 for component in size):
        raise CommandError(
            "InvalidParams", "size components must be non-zero XYZ dimensions in meters.",
            400,
        )
    radius_explicit = params.get("radius") is not None
    depth_explicit = params.get("depth") is not None
    size_explicit = "size" in params
    default_radius = max(abs(size[0]), abs(size[1])) / 2.0
    radius = (
        _require_number(params["radius"], "radius", positive=True)
        if radius_explicit
        else default_radius
    )
    depth = (
        _require_number(params["depth"], "depth", positive=True)
        if depth_explicit
        else abs(size[2])
    )
    segments = _require_integer(params.get("segments", 24), "segments", minimum=3)
    if segments > 256:
        raise CommandError("InvalidParams", "segments must be at most 256.", 400)
    bevel_value = _require_number(params.get("bevel", 0.0), "bevel", nonnegative=True)
    metadata = params.get("metadata", {})
    if not isinstance(metadata, dict):
        raise CommandError("InvalidParams", "metadata must be an object/dict.", 400)
    display_name = name or primitive_type.title()
    obj: bpy.types.Object
    if primitive_type in {"cube", "box", "beveled_box", "panel", "slab"}:
        obj = _box_object(display_name, size, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    elif primitive_type == "plane":
        obj = _plane_object(display_name, size, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    elif primitive_type == "wedge":
        sx, sy, sz = abs(size[0]) / 2.0, abs(size[1]) / 2.0, abs(size[2])
        verts = [
            (-sx, -sy, -sz / 2.0),
            (sx, -sy, -sz / 2.0),
            (-sx, sy, -sz / 2.0),
            (sx, sy, -sz / 2.0),
            (-sx, -sy, sz / 2.0),
            (sx, -sy, sz / 2.0),
        ]
        faces = [(0, 1, 3, 2), (0, 4, 5, 1), (0, 2, 4), (1, 5, 3), (2, 3, 5, 4)]
        mesh = bpy.data.meshes.new(f"{display_name}Mesh")
        mesh.from_pydata(verts, [], faces)
        mesh.update()
        obj = bpy.data.objects.new(display_name, mesh)
        _link_object(obj)
    elif primitive_type == "capsule":
        obj = _capsule_object(display_name, radius, depth, segments)
        if size_explicit and not radius_explicit:
            obj.scale = (
                abs(size[0]) / max(2.0 * radius, 1e-9),
                abs(size[1]) / max(2.0 * radius, 1e-9),
                1.0,
            )
    elif primitive_type in {"cylinder", "column", "pipe"}:
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=segments,
            radius=radius,
            depth=depth,
            location=(0.0, 0.0, 0.0),
            rotation=(0.0, 0.0, 0.0),
        )
        obj = bpy.context.object
        if size_explicit and not radius_explicit:
            obj.scale = (
                abs(size[0]) / max(2.0 * radius, 1e-9),
                abs(size[1]) / max(2.0 * radius, 1e-9),
                1.0,
            )
        _center_object_origin(obj)
        if primitive_type == "pipe":
            solidify = obj.modifiers.new("Pipe_Wall", "SOLIDIFY")
            solidify.thickness = max(0.01, radius * 0.18)
    elif primitive_type == "cone":
        bpy.ops.mesh.primitive_cone_add(
            vertices=segments,
            radius1=radius,
            radius2=0.0,
            depth=depth,
            location=(0.0, 0.0, 0.0),
            rotation=(0.0, 0.0, 0.0),
        )
        obj = bpy.context.object
        if size_explicit and not radius_explicit:
            obj.scale = (
                abs(size[0]) / max(2.0 * radius, 1e-9),
                abs(size[1]) / max(2.0 * radius, 1e-9),
                1.0,
            )
        _center_object_origin(obj)
    elif primitive_type in {"sphere", "uv_sphere", "icosphere"}:
        if primitive_type == "icosphere":
            subdivisions = max(1, min(5, segments // 8))
            bpy.ops.mesh.primitive_ico_sphere_add(
                subdivisions=subdivisions,
                radius=1.0,
                location=(0.0, 0.0, 0.0),
                rotation=(0.0, 0.0, 0.0),
            )
        else:
            bpy.ops.mesh.primitive_uv_sphere_add(
                segments=segments,
                ring_count=max(8, segments // 2),
                radius=1.0,
                location=(0.0, 0.0, 0.0),
                rotation=(0.0, 0.0, 0.0),
            )
        obj = bpy.context.object
        if radius_explicit and not size_explicit:
            obj.scale = (radius, radius, radius)
        else:
            local_bounds = _local_mesh_dimensions(obj)
            obj.scale = (
                abs(size[0]) / max(local_bounds[0], 1e-9),
                abs(size[1]) / max(local_bounds[1], 1e-9),
                abs(size[2]) / max(local_bounds[2], 1e-9),
            )
        _center_object_origin(obj)
    elif primitive_type == "torus":
        major_segments = segments
        minor_segments = max(8, segments // 3)
        bpy.ops.mesh.primitive_torus_add(
            major_radius=1.0,
            minor_radius=0.25,
            major_segments=major_segments,
            minor_segments=minor_segments,
            location=(0.0, 0.0, 0.0),
            rotation=(0.0, 0.0, 0.0),
        )
        obj = bpy.context.object
        local_bounds = _local_mesh_dimensions(obj)
        target_x = 2.0 * radius if radius_explicit else abs(size[0])
        target_y = 2.0 * radius if radius_explicit else abs(size[1])
        target_z = abs(depth) if depth_explicit else abs(size[2])
        obj.scale = (
            target_x / max(local_bounds[0], 1e-9),
            target_y / max(local_bounds[1], 1e-9),
            target_z / max(local_bounds[2], 1e-9),
        )
        _center_object_origin(obj)
    elif primitive_type == "monkey":
        if "primitive_monkey_add" not in dir(bpy.ops.mesh):
            raise CommandError(
                "UnsupportedPrimitive",
                "Monkey primitive is not supported in this Blender version.",
                400,
            )
        bpy.ops.mesh.primitive_monkey_add(location=(0.0, 0.0, 0.0))
        obj = bpy.context.object
        obj.scale = (abs(size[0]), abs(size[1]), abs(size[2]))
    else:
        raise CommandError(
            "UnsupportedPrimitive",
            f"Primitive '{primitive_type}' is not supported.",
            400,
        )
    if name:
        obj.name = name
    obj.location = location
    obj.rotation_euler = rotation
    if bevel_value > 0:
        bevel = obj.modifiers.new("MCP_Primitive_Bevel", "BEVEL")
        bevel.width = bevel_value
        bevel.segments = 2
        obj.modifiers.new("MCP_Weighted_Normals", "WEIGHTED_NORMAL")
    if metadata:
        _write_metadata(obj, metadata)
    bpy.context.view_layer.update()
    bounds = _bounds_for(obj)
    return {
        **_object_summary(obj),
        "bounds": bounds,
        "primitive_type": primitive_type,
        "vertices": len(obj.data.vertices) if obj.type == "MESH" else 0,
        "faces": len(obj.data.polygons) if obj.type == "MESH" else 0,
        "modifiers": [modifier.name for modifier in obj.modifiers],
    }



def create_curve_path(params: dict[str, Any]) -> dict[str, Any]:
    """Create a validated polyline curve path in world-space meters."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    raw_points = params.get("points")
    if not isinstance(raw_points, list) or len(raw_points) < 2:
        raise CommandError(
            "InvalidParams",
            "points must contain at least 2 XYZ coordinates in meters (X/Y/Z, Z up).",
            400,
        )
    points = [_parse_vector3(point, f"points[{index}]") for index, point in enumerate(raw_points)]
    bevel_depth = _require_number(
        params.get("bevel_depth", 0.0), "bevel_depth", nonnegative=True
    )
    cyclic = params.get("cyclic", False)
    if not isinstance(cyclic, bool):
        raise CommandError("InvalidParams", "cyclic must be a boolean.", 400)
    metadata = params.get("metadata", {})
    if not isinstance(metadata, dict):
        raise CommandError("InvalidParams", "metadata must be an object/dict.", 400)
    curve = bpy.data.curves.new(name, "CURVE")
    curve.dimensions = "3D"
    curve.resolution_u = 2
    curve.bevel_depth = bevel_depth
    curve.use_path = True
    poly = curve.splines.new("POLY")
    poly.points.add(len(points) - 1)
    for point, co in zip(poly.points, points, strict=False):
        point.co = (float(co[0]), float(co[1]), float(co[2]), 1.0)
    poly.use_cyclic_u = cyclic
    obj = bpy.data.objects.new(name, curve)
    bpy.context.collection.objects.link(obj)
    if metadata:
        _write_metadata(obj, metadata)
    bpy.context.view_layer.update()
    return {
        **_object_summary(obj),
        "points": len(points),
        "bevel_depth": curve.bevel_depth,
        "bounds": _bounds_for(obj),
    }


def create_pipe_along_path(params: dict[str, Any]) -> dict[str, Any]:
    """Create a beveled curve pipe with caps and optional material."""
    material = None
    material_name = params.get("material_name")
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name:
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        material = _material(material_name)
    radius = _require_number(params.get("radius"), "radius", positive=True)
    fill_caps = params.get("fill_caps", True)
    if not isinstance(fill_caps, bool):
        raise CommandError("InvalidParams", "fill_caps must be a boolean.", 400)
    result = create_curve_path({**params, "bevel_depth": radius})
    obj = _object(result["name"])
    obj.data.fill_mode = "FULL"
    obj.data.use_fill_caps = fill_caps
    if material is not None:
        obj.data.materials.append(material)
    bpy.context.view_layer.update()
    return {
        **result,
        "radius": radius,
        "fill_caps": obj.data.use_fill_caps,
        "material_name": material.name if material is not None else None,
        "bounds": _bounds_for(obj),
    }


def boolean_operation(params: dict[str, Any]) -> dict[str, Any]:
    """Run a Boolean operation between target and cutter with rollback on empty results."""
    target_name = params.get("target")
    cutter_name = params.get("cutter")
    if not isinstance(target_name, str) or not target_name:
        raise CommandError("InvalidParams", "target must be a non-empty object name.", 400)
    if not isinstance(cutter_name, str) or not cutter_name:
        raise CommandError("InvalidParams", "cutter must be a non-empty object name.", 400)
    target = _object(target_name)
    cutter = _object(cutter_name)
    if target is cutter:
        raise CommandError(
            "InvalidParams",
            "target and cutter must be different objects; duplicate one first.",
            400,
        )
    for obj, label in ((target, "target"), (cutter, "cutter")):
        if obj.type != "MESH":
            raise CommandError(
                "InvalidObjectType",
                f"boolean_operation {label} '{obj.name}' must be a MESH object; got {obj.type}.",
                400,
            )
        _raise_if_hidden(obj, "boolean_operation")
    raw_operation = params.get("operation", "DIFFERENCE")
    if not isinstance(raw_operation, str):
        raise CommandError("InvalidParams", "operation must be UNION, DIFFERENCE, or INTERSECT.", 400)
    operation = raw_operation.upper()
    if operation not in {"UNION", "DIFFERENCE", "INTERSECT"}:
        raise CommandError(
            "InvalidParams",
            f"operation must be UNION, DIFFERENCE, or INTERSECT; got '{raw_operation}'.",
            400,
        )
    apply = params.get("apply", True)
    keep_cutter = params.get("keep_cutter", False)
    if not isinstance(apply, bool) or not isinstance(keep_cutter, bool):
        raise CommandError("InvalidParams", "apply and keep_cutter must be booleans.", 400)
    modifier_name = params.get("modifier_name", "MCP_Boolean")
    if not isinstance(modifier_name, str) or not modifier_name.strip():
        raise CommandError("InvalidParams", "modifier_name must be a non-empty string.", 400)
    if apply:
        _raise_if_shared_data(target, "apply a Boolean operation to")
    original_data_name = target.data.name
    backup_mesh = target.data.copy() if apply else None
    modifier = target.modifiers.new(modifier_name, "BOOLEAN")
    modifier.operation = operation
    modifier.solver = "EXACT"
    modifier.object = cutter
    actual_modifier_name = modifier.name
    if not apply:
        bpy.context.view_layer.update()
        return {
            "target": target.name,
            "cutter": cutter.name,
            "operation": operation,
            "applied": False,
            "modifier_name": actual_modifier_name,
            "cutter_removed": False,
            "vertices": len(target.data.vertices),
            "faces": len(target.data.polygons),
        }
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = target
        target.select_set(True)
        bpy.context.view_layer.update()
        apply_result = bpy.ops.object.modifier_apply(modifier=actual_modifier_name)
        if "FINISHED" not in apply_result:
            raise CommandError(
                "BooleanApplyFailed",
                f"Blender did not apply Boolean {operation} to '{target.name}'.",
                500,
            )
        if len(target.data.vertices) == 0 or len(target.data.polygons) == 0:
            raise CommandError(
                "EmptyBooleanResult",
                f"Boolean {operation} between '{target.name}' and '{cutter_name}' "
                "produced an empty mesh; nothing was changed. Adjust overlaps or geometry.",
                400,
            )
    except Exception as exc:  # noqa: BLE001 - restore state on any operator failure
        current_data = target.data
        target.data = backup_mesh
        if current_data.users == 0:
            bpy.data.meshes.remove(current_data)
        backup_mesh.name = original_data_name
        leftover = target.modifiers.get(actual_modifier_name)
        if leftover is not None:
            target.modifiers.remove(leftover)
        _restore_selection(previous_selection, previous_active)
        if isinstance(exc, CommandError):
            raise
        raise CommandError("BooleanFailed", f"Boolean {operation} failed: {exc}", 500) from exc
    if backup_mesh is not None and backup_mesh.users == 0:
        bpy.data.meshes.remove(backup_mesh)
    cutter_removed = False
    if not keep_cutter:
        cutter_data = cutter.data
        previous_selection = [item for item in previous_selection if item is not cutter]
        if previous_active is cutter:
            previous_active = None
        bpy.data.objects.remove(cutter, do_unlink=True)
        if cutter_data is not None and cutter_data.users == 0 and isinstance(cutter_data, bpy.types.Mesh):
            bpy.data.meshes.remove(cutter_data)
        cutter_removed = True
    _restore_selection(previous_selection, previous_active)
    bpy.context.view_layer.update()
    return {
        "target": target.name,
        "cutter": cutter_name,
        "operation": operation,
        "applied": True,
        "modifier_name": actual_modifier_name,
        "cutter_removed": cutter_removed,
        "vertices": len(target.data.vertices),
        "faces": len(target.data.polygons),
    }


def bevel_edges(params: dict[str, Any]) -> dict[str, Any]:
    """Add an editable bevel modifier or apply it destructively to one mesh."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    if obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"bevel_edges requires a MESH object; '{obj.name}' is {obj.type}.",
            400,
        )
    _raise_if_hidden(obj, "bevel_edges")
    if obj.data is None or len(obj.data.vertices) == 0:
        raise CommandError(
            "EmptyMesh",
            f"Mesh object '{obj.name}' has no geometry to bevel; create or add mesh data first.",
            400,
        )
    width = _require_number(params.get("width"), "width", positive=True)
    segments = _require_integer(params.get("segments", 2), "segments", minimum=1)
    if segments > 64:
        raise CommandError("InvalidParams", "segments must be at most 64.", 400)
    raw_affect = params.get("affect", "EDGES")
    if not isinstance(raw_affect, str) or raw_affect.upper() not in {"EDGES", "VERTICES"}:
        raise CommandError("InvalidParams", "affect must be EDGES or VERTICES.", 400)
    affect = raw_affect.upper()
    angle_limit: float | None = None
    if params.get("angle_limit") is not None:
        angle_limit = _require_number(params["angle_limit"], "angle_limit", nonnegative=True)
        if angle_limit > 3.14159:
            raise CommandError("InvalidParams", "angle_limit must be at most 3.14159 radians.", 400)
    apply = params.get("apply", False)
    if not isinstance(apply, bool):
        raise CommandError("InvalidParams", "apply must be a boolean.", 400)
    modifier_name = params.get("modifier_name", "MCP_Bevel")
    if not isinstance(modifier_name, str) or not modifier_name.strip():
        raise CommandError("InvalidParams", "modifier_name must be a non-empty string.", 400)
    if apply:
        _raise_if_shared_data(obj, "apply bevel to")
    original_data_name = obj.data.name
    backup_mesh = obj.data.copy() if apply else None
    modifier = obj.modifiers.new(modifier_name, "BEVEL")
    modifier.width = width
    modifier.segments = segments
    modifier.affect = affect
    if angle_limit is None:
        modifier.limit_method = "NONE"
    else:
        modifier.limit_method = "ANGLE"
        modifier.angle_limit = angle_limit
    actual_modifier_name = modifier.name
    weighted_name = obj.modifiers.new(
        f"{actual_modifier_name}_Weighted_Normals", "WEIGHTED_NORMAL"
    ).name
    if not apply:
        bpy.context.view_layer.update()
        return {
            "object_name": obj.name,
            "modifier_name": actual_modifier_name,
            "weighted_normals": weighted_name,
            "applied": False,
            "vertices": len(obj.data.vertices),
            "faces": len(obj.data.polygons),
        }
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.context.view_layer.update()
        apply_result = bpy.ops.object.modifier_apply(modifier=actual_modifier_name)
        if "FINISHED" not in apply_result or obj.modifiers.get(actual_modifier_name) is not None:
            raise CommandError(
                "BevelApplyFailed",
                f"Blender did not apply bevel modifier '{actual_modifier_name}' to '{obj.name}'.",
                500,
            )
    except Exception as exc:  # noqa: BLE001 - restore state on failure
        current_data = obj.data
        obj.data = backup_mesh
        if current_data.users == 0:
            bpy.data.meshes.remove(current_data)
        backup_mesh.name = original_data_name
        for mod_name in (actual_modifier_name, weighted_name):
            leftover = obj.modifiers.get(mod_name)
            if leftover is not None:
                obj.modifiers.remove(leftover)
        _restore_selection(previous_selection, previous_active)
        if isinstance(exc, CommandError):
            raise
        raise CommandError("BevelFailed", f"Bevel apply failed: {exc}", 500) from exc
    if backup_mesh is not None and backup_mesh.users == 0:
        bpy.data.meshes.remove(backup_mesh)
    _restore_selection(previous_selection, previous_active)
    bpy.context.view_layer.update()
    return {
        "object_name": obj.name,
        "modifier_name": actual_modifier_name,
        "weighted_normals": weighted_name,
        "applied": True,
        "vertices": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
    }


def _parent_depth(obj: Any) -> int:
    """Return parenting depth so roots are applied before children."""
    depth = 0
    current = getattr(obj, "parent", None)
    while current is not None:
        depth += 1
        current = getattr(current, "parent", None)
    return depth


def _apply_world_plans(plans: list[tuple[Any, float, Any]]) -> None:
    """Apply planned world-space matrices in parent-before-child order."""
    for obj, _, matrix in sorted(plans, key=lambda item: _parent_depth(item[0])):
        obj.matrix_world = matrix
    bpy.context.view_layer.update()


def set_origin(params: dict[str, Any]) -> dict[str, Any]:
    """Set object origin without moving visible geometry or the scene cursor."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    if obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META", "ARMATURE", "LATTICE"}:
        raise CommandError(
            "InvalidObjectType",
            f"set_origin does not support object type {obj.type} for '{obj.name}'; "
            "use a mesh, curve, surface, font, metaball, armature, or lattice.",
            400,
        )
    _raise_if_hidden(obj, "set_origin")
    if obj.type == "MESH" and (obj.data is None or len(obj.data.vertices) == 0):
        raise CommandError(
            "EmptyMesh",
            f"Mesh object '{obj.name}' has no geometry; set_origin requires non-empty geometry.",
            400,
        )
    _raise_if_shared_data(obj, "change the origin of")
    raw_mode = params.get("mode", "GEOMETRY")
    if not isinstance(raw_mode, str):
        raise CommandError("InvalidParams", "mode must be GEOMETRY, CENTER_OF_MASS, CURSOR, or WORLD_ORIGIN.", 400)
    mode = raw_mode.upper()
    if mode not in {"GEOMETRY", "CENTER_OF_MASS", "CURSOR", "WORLD_ORIGIN"}:
        raise CommandError(
            "InvalidParams",
            f"mode must be GEOMETRY, CENTER_OF_MASS, CURSOR, or WORLD_ORIGIN; got '{raw_mode}'.",
            400,
        )
    location: tuple[float, float, float] | None = None
    if params.get("location") is not None:
        if mode != "CURSOR":
            raise CommandError(
                "InvalidParams",
                "location only applies to mode='CURSOR'; omit location for other modes.",
                400,
            )
        location = _parse_vector3(params["location"], "location")
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    previous_cursor = bpy.context.scene.cursor.location.copy()
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.context.view_layer.update()
        if mode == "WORLD_ORIGIN":
            bpy.context.scene.cursor.location = (0.0, 0.0, 0.0)
            result = bpy.ops.object.origin_set(type="ORIGIN_CURSOR")
        elif mode == "CURSOR":
            if location is not None:
                bpy.context.scene.cursor.location = location
            result = bpy.ops.object.origin_set(type="ORIGIN_CURSOR")
        elif mode == "CENTER_OF_MASS":
            result = bpy.ops.object.origin_set(type="ORIGIN_CENTER_OF_MASS")
        else:
            result = bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")
        if "FINISHED" not in result:
            raise CommandError(
                "SetOriginFailed",
                f"Blender did not change origin of '{obj.name}' with mode {mode}.",
                500,
            )
    except Exception as exc:  # noqa: BLE001 - preserve original error after cleanup
        if isinstance(exc, CommandError):
            raise
        raise CommandError("SetOriginFailed", f"Blender set_origin failed: {exc}", 500) from exc
    finally:
        bpy.context.scene.cursor.location = previous_cursor
        _restore_selection(previous_selection, previous_active)
        bpy.context.view_layer.update()
    return {
        **_object_summary(obj),
        "origin": list(obj.location),
        "world_origin": list(obj.matrix_world.translation),
        "bounds": _bounds_for(obj),
        "mode": mode,
    }


def get_bounding_box(params: dict[str, Any]) -> dict[str, Any]:
    """Return global bounds for one or more objects."""
    raw_objects = params.get("objects")
    if not isinstance(raw_objects, list) or not raw_objects:
        raise CommandError(
            "InvalidParams",
            "objects must be a non-empty list of object names.",
            400,
        )
    if any(not isinstance(item, str) or not item for item in raw_objects):
        raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
    include_children = params.get("include_children", True)
    if not isinstance(include_children, bool):
        raise CommandError("InvalidParams", "include_children must be a boolean.", 400)
    resolved = [_object(name) for name in raw_objects]
    bpy.context.view_layer.update()
    names: list[str] = []
    seen: set[str] = set()

    def collect(obj: Any) -> None:
        if obj.name in seen:
            return
        seen.add(obj.name)
        names.append(obj.name)
        if include_children:
            for child in obj.children:
                collect(child)

    for obj in resolved:
        collect(obj)
    bounds = [_bounds_for(_object(name)) for name in names]
    min_v = Vector(
        (
            min(item["min"][0] for item in bounds),
            min(item["min"][1] for item in bounds),
            min(item["min"][2] for item in bounds),
        )
    )
    max_v = Vector(
        (
            max(item["max"][0] for item in bounds),
            max(item["max"][1] for item in bounds),
            max(item["max"][2] for item in bounds),
        )
    )
    return {
        "objects": bounds,
        "combined": {
            "min": list(min_v),
            "max": list(max_v),
            "center": list((min_v + max_v) / 2),
            "dimensions": list(max_v - min_v),
        },
    }


def snap_to_ground(params: dict[str, Any]) -> dict[str, Any]:
    """Move objects so their global bounds or world origin sits on ground Z."""
    raw_objects = params.get("objects")
    if not isinstance(raw_objects, list) or not raw_objects:
        raise CommandError("InvalidParams", "objects must be a non-empty list of names.", 400)
    if any(not isinstance(name, str) or not name for name in raw_objects):
        raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
    if len(set(raw_objects)) != len(raw_objects):
        raise CommandError("InvalidParams", "objects must not contain duplicates.", 400)
    ground_z = _require_number(params.get("ground_z", 0.0), "ground_z")
    use_origin = params.get("use_origin", False)
    if not isinstance(use_origin, bool):
        raise CommandError("InvalidParams", "use_origin must be a boolean.", 400)
    objects = [_object(name) for name in raw_objects]
    bpy.context.view_layer.update()
    plans: list[tuple[Any, float, Any]] = []
    for obj in objects:
        matrix = obj.matrix_world.copy()
        current = matrix.translation.z if use_origin else _bounds_for(obj)["min"][2]
        delta = ground_z - current
        matrix.translation.z += delta
        plans.append((obj, delta, matrix))
    _apply_world_plans(plans)
    moved = [
        {
            "name": obj.name,
            "delta_z": delta,
            "location": list(obj.location),
            "world_location": list(obj.matrix_world.translation),
        }
        for obj, delta, _ in plans
    ]
    return {"moved": moved, "ground_z": ground_z, "use_origin": use_origin}


def align_objects(params: dict[str, Any]) -> dict[str, Any]:
    """Align objects on a global axis using world bounds or origins."""
    raw_objects = params.get("objects")
    if not isinstance(raw_objects, list) or len(raw_objects) < 2:
        raise CommandError("InvalidParams", "objects must contain at least two object names.", 400)
    if any(not isinstance(name, str) or not name for name in raw_objects):
        raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
    if len(set(raw_objects)) != len(raw_objects):
        raise CommandError("InvalidParams", "objects must not contain duplicates.", 400)
    raw_axis = params.get("axis", "Z")
    if not isinstance(raw_axis, str) or raw_axis.upper() not in {"X", "Y", "Z"}:
        raise CommandError("InvalidParams", "axis must be X, Y, or Z.", 400)
    axis = raw_axis.upper()
    axis_index = {"X": 0, "Y": 1, "Z": 2}[axis]
    raw_mode = params.get("mode", "MIN")
    if not isinstance(raw_mode, str) or raw_mode.upper() not in {"MIN", "CENTER", "MAX", "ORIGIN"}:
        raise CommandError("InvalidParams", "mode must be MIN, CENTER, MAX, or ORIGIN.", 400)
    mode = raw_mode.upper()
    target_value: float | None = None
    if params.get("target") is not None:
        target_value = _require_number(params["target"], "target")
    objects = [_object(name) for name in raw_objects]
    bpy.context.view_layer.update()
    if target_value is None:
        first_bounds = _bounds_for(objects[0])
        first_world = objects[0].matrix_world.translation[axis_index]
        target_value = (
            float(first_world)
            if mode == "ORIGIN"
            else float(first_bounds[mode.lower()][axis_index])
        )
    plans: list[tuple[Any, float, Any]] = []
    for obj in objects:
        matrix = obj.matrix_world.copy()
        if mode == "ORIGIN":
            current = float(matrix.translation[axis_index])
        else:
            bounds = _bounds_for(obj)
            current = float(bounds[mode.lower()][axis_index])
        delta = target_value - current
        matrix.translation[axis_index] += delta
        plans.append((obj, delta, matrix))
    _apply_world_plans(plans)
    changed = [
        {
            "name": obj.name,
            "delta": delta,
            "location": list(obj.location),
            "world_location": list(obj.matrix_world.translation),
        }
        for obj, delta, _ in plans
    ]
    return {"axis": axis, "mode": mode, "target": target_value, "objects": changed}


def distribute_objects(params: dict[str, Any]) -> dict[str, Any]:
    """Distribute objects in global space by bbox gaps or world origins."""
    raw_objects = params.get("objects")
    if not isinstance(raw_objects, list) or len(raw_objects) < 2:
        raise CommandError("InvalidParams", "objects must contain at least two object names.", 400)
    if any(not isinstance(name, str) or not name for name in raw_objects):
        raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
    if len(set(raw_objects)) != len(raw_objects):
        raise CommandError("InvalidParams", "objects must not contain duplicates.", 400)
    raw_axis = params.get("axis", "X")
    if not isinstance(raw_axis, str) or raw_axis.upper() not in {"X", "Y", "Z"}:
        raise CommandError("InvalidParams", "axis must be X, Y, or Z.", 400)
    axis = raw_axis.upper()
    axis_index = {"X": 0, "Y": 1, "Z": 2}[axis]
    spacing_value: float | None = None
    start_value: float | None = None
    end_value: float | None = None
    if params.get("spacing") is not None:
        spacing_value = _require_number(params["spacing"], "spacing", positive=True)
        if params.get("end") is not None:
            raise CommandError(
                "InvalidParams",
                "end cannot be combined with spacing; use start with spacing, or use "
                "start and end without spacing.",
                400,
            )
        if params.get("start") is not None:
            start_value = _require_number(params["start"], "start")
    else:
        if params.get("start") is None or params.get("end") is None:
            raise CommandError(
                "InvalidParams",
                "Provide spacing, or both start and end world positions.",
                400,
            )
        start_value = _require_number(params["start"], "start")
        end_value = _require_number(params["end"], "end")
    objects = [_object(name) for name in raw_objects]
    bpy.context.view_layer.update()
    plans: list[tuple[Any, float, Any]] = []
    positions: list[float] = []
    if spacing_value is not None:
        bounds_list = [_bounds_for(obj) for obj in objects]
        half_extents = [item["dimensions"][axis_index] / 2.0 for item in bounds_list]
        if start_value is not None:
            cursor = start_value + half_extents[0]
        else:
            cursor = bounds_list[0]["min"][axis_index] + half_extents[0]
        for index, obj in enumerate(objects):
            center = bounds_list[index]["center"][axis_index]
            delta = cursor - center
            matrix = obj.matrix_world.copy()
            matrix.translation[axis_index] += delta
            plans.append((obj, delta, matrix))
            positions.append(cursor)
            if index + 1 < len(objects):
                cursor += half_extents[index] + spacing_value + half_extents[index + 1]
    else:
        assert start_value is not None and end_value is not None
        step = (end_value - start_value) / max(1, len(objects) - 1)
        positions = [start_value + index * step for index in range(len(objects))]
        for obj, position in zip(objects, positions, strict=True):
            matrix = obj.matrix_world.copy()
            delta = position - float(matrix.translation[axis_index])
            matrix.translation[axis_index] = position
            plans.append((obj, delta, matrix))
    _apply_world_plans(plans)
    changed = [
        {
            "name": obj.name,
            "delta": delta,
            "location": list(obj.location),
            "world_location": list(obj.matrix_world.translation),
        }
        for obj, delta, _ in plans
    ]
    return {
        "axis": axis,
        "positions": positions,
        "objects": changed,
        "metric": "bounds_gap" if spacing_value is not None else "origin_range",
        "spacing": spacing_value,
        "start": start_value,
        "end": end_value,
    }


def duplicate_along_axis(params: dict[str, Any]) -> dict[str, Any]:
    """Duplicate an object along a world-space offset vector."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    source = _object(object_name)
    count = _require_integer(params.get("count"), "count", minimum=1)
    if count > 1000:
        raise CommandError("InvalidParams", "count must be at most 1000.", 400)
    offset = _parse_vector3(params.get("offset"), "offset")
    name_prefix = params.get("name_prefix")
    if name_prefix is not None and (not isinstance(name_prefix, str) or not name_prefix.strip()):
        raise CommandError("InvalidParams", "name_prefix must be non-empty when provided.", 400)
    linked = params.get("linked", False)
    if not isinstance(linked, bool):
        raise CommandError("InvalidParams", "linked must be a boolean.", 400)
    bpy.context.view_layer.update()
    source_matrix = source.matrix_world.copy()
    source_data = getattr(source, "data", None)
    created: list[str] = []
    for index in range(1, count + 1):
        copy = source.copy()
        if source_data is not None:
            copy.data = source_data if linked else source_data.copy()
        copy.name = f"{name_prefix or source.name}_{index:03d}"
        source_collections = list(source.users_collection)
        if source_collections:
            for collection in source_collections:
                collection.objects.link(copy)
        else:
            _link_object(copy)
        matrix = source_matrix.copy()
        matrix.translation = matrix.translation + Vector(offset) * index
        copy.matrix_world = matrix
        created.append(copy.name)
    bpy.context.view_layer.update()
    return {
        "source": source.name,
        "created": created,
        "count": len(created),
        "offset": list(offset),
        "linked": linked,
    }


def create_component_group(params: dict[str, Any]) -> dict[str, Any]:
    """Create an empty parent and attach children preserving world transforms."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    children = params.get("children", [])
    if not isinstance(children, list) or any(
        not isinstance(child, str) or not child for child in children
    ):
        raise CommandError("InvalidParams", "children must be a list of non-empty object names.", 400)
    if len(set(children)) != len(children):
        raise CommandError("InvalidParams", "children must not contain duplicates.", 400)
    collection_name = params.get("collection")
    if collection_name is not None and (
        not isinstance(collection_name, str) or not collection_name.strip()
    ):
        raise CommandError("InvalidParams", "collection must be non-empty when provided.", 400)
    metadata = params.get("metadata", {})
    if not isinstance(metadata, dict):
        raise CommandError("InvalidParams", "metadata must be an object/dict.", 400)
    child_objects = [_object(child_name) for child_name in children]
    bpy.context.view_layer.update()
    empty = bpy.data.objects.new(name, None)
    empty.empty_display_type = "CUBE"
    empty.empty_display_size = 1.0
    if collection_name is not None:
        collection = _ensure_collection(collection_name)
        collection.objects.link(empty)
    else:
        target_collection = bpy.context.collection or bpy.context.scene.collection
        target_collection.objects.link(empty)
    if metadata:
        _write_metadata(empty, metadata)
    for child in child_objects:
        _parent_keep_world_transform(child, empty)
    bpy.context.view_layer.update()
    collections = [collection.name for collection in empty.users_collection]
    return {
        "name": empty.name,
        "children": [child.name for child in child_objects],
        "collection": collection_name or (collections[0] if collections else None),
        "collections": collections,
        "metadata": _read_metadata(empty),
        "location": list(empty.location),
    }


def set_object_metadata(params: dict[str, Any]) -> dict[str, Any]:
    """Attach, merge, or replace metadata on objects atomically."""
    raw_objects = params.get("objects")
    if not isinstance(raw_objects, list) or not raw_objects:
        raise CommandError("InvalidParams", "objects must be a non-empty list of names.", 400)
    if any(not isinstance(name, str) or not name for name in raw_objects):
        raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
    if len(set(raw_objects)) != len(raw_objects):
        raise CommandError("InvalidParams", "objects must not contain duplicates.", 400)
    metadata = params.get("metadata")
    if not isinstance(metadata, dict) or not metadata:
        raise CommandError("InvalidParams", "metadata must be a non-empty object/dict.", 400)
    namespace = params.get("namespace", "mcp")
    if not isinstance(namespace, str) or not namespace.strip():
        raise CommandError("InvalidParams", "namespace must be a non-empty string.", 400)
    merge = params.get("merge", True)
    if not isinstance(merge, bool):
        raise CommandError("InvalidParams", "merge must be a boolean.", 400)
    objects = [_object(name) for name in raw_objects]
    updated = []
    for obj in objects:
        if not merge:
            prefix = f"{namespace}:"
            for key in list(obj.keys()):
                if key.startswith(prefix):
                    del obj[key]
        current = _write_metadata(obj, metadata, namespace, merge)
        updated.append({"name": obj.name, "metadata": current})
    return {"namespace": namespace, "objects": updated, "merge": merge}


def find_objects(params: dict[str, Any]) -> dict[str, Any]:
    """Find objects using validated semantic and global spatial filters."""
    name_contains = params.get("name_contains")
    if name_contains is not None and (
        not isinstance(name_contains, str) or not name_contains
    ):
        raise CommandError("InvalidParams", "name_contains must be non-empty when provided.", 400)
    material_name = params.get("material_name")
    if material_name is not None and (
        not isinstance(material_name, str) or not material_name
    ):
        raise CommandError("InvalidParams", "material_name must be non-empty when provided.", 400)
    object_type_raw = params.get("object_type")
    object_type: str | None = None
    if object_type_raw is not None:
        if not isinstance(object_type_raw, str) or not object_type_raw:
            raise CommandError("InvalidParams", "object_type must be non-empty when provided.", 400)
        object_type = object_type_raw.upper()
        valid_types = {
            "MESH", "CURVE", "SURFACE", "META", "FONT", "LIGHT", "CAMERA",
            "EMPTY", "ARMATURE", "LATTICE", "SPEAKER", "GREASEPENCIL", "CURVES",
            "POINTCLOUD", "VOLUME",
        }
        if object_type not in valid_types:
            raise CommandError(
                "InvalidParams",
                f"object_type '{object_type_raw}' is not a Blender object type; "
                f"use one of {sorted(valid_types)}.",
                400,
            )
    metadata_filter = params.get("metadata")
    if metadata_filter is not None and (
        not isinstance(metadata_filter, dict) or not metadata_filter
    ):
        raise CommandError("InvalidParams", "metadata must be a non-empty object/dict.", 400)
    bounds_filter = params.get("within_bounds")
    min_bound: Vector | None = None
    max_bound: Vector | None = None
    if bounds_filter is not None:
        if not isinstance(bounds_filter, list | tuple) or len(bounds_filter) != 2:
            raise CommandError(
                "InvalidParams",
                "within_bounds must be [[min_x,min_y,min_z],[max_x,max_y,max_z]] in meters.",
                400,
            )
        min_values = _parse_vector3(bounds_filter[0], "within_bounds[0]")
        max_values = _parse_vector3(bounds_filter[1], "within_bounds[1]")
        if any(min_values[i] > max_values[i] for i in range(3)):
            raise CommandError(
                "InvalidParams",
                "within_bounds minimum values must be less than or equal to maximum values.",
                400,
            )
        min_bound = Vector(min_values)
        max_bound = Vector(max_values)
    limit = _require_integer(params.get("limit", 100), "limit", minimum=1)
    if limit > 1000:
        raise CommandError("InvalidParams", "limit must be at most 1000.", 400)
    bpy.context.view_layer.update()
    found = []
    for obj in bpy.data.objects:
        if name_contains and name_contains.lower() not in obj.name.lower():
            continue
        if object_type and obj.type != object_type:
            continue
        if material_name:
            materials = [slot.material.name for slot in obj.material_slots if slot.material]
            if material_name not in materials:
                continue
        if metadata_filter:
            metadata = _read_metadata(obj)
            if any(metadata.get(key) != value for key, value in metadata_filter.items()):
                continue
        if min_bound is not None and max_bound is not None:
            center = _bounds_for(obj)["center"]
            if any(
                center[index] < min_bound[index] or center[index] > max_bound[index]
                for index in range(3)
            ):
                continue
        found.append({**_object_summary(obj), "metadata": _read_metadata(obj)})
        if len(found) >= limit:
            break
    return {"objects": found, "count": len(found)}


def validate_model(params: dict[str, Any]) -> dict[str, Any]:
    """Run basic quality checks for arbitrary models using global bounds."""
    raw_objects = params.get("objects")
    if raw_objects is not None:
        if not isinstance(raw_objects, list) or not raw_objects:
            raise CommandError(
                "InvalidParams",
                "objects must be a non-empty list of names when provided; omit it to check all meshes.",
                400,
            )
        if any(not isinstance(name, str) or not name for name in raw_objects):
            raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
        if len(set(raw_objects)) != len(raw_objects):
            raise CommandError("InvalidParams", "objects must not contain duplicates.", 400)
        objects = [_object(name) for name in raw_objects]
    else:
        objects = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    check_overlaps = params.get("check_overlaps", True)
    check_floating = params.get("check_floating", True)
    check_missing = params.get("check_missing_materials", True)
    if not all(isinstance(flag, bool) for flag in (check_overlaps, check_floating, check_missing)):
        raise CommandError("InvalidParams", "check_* parameters must be booleans.", 400)
    ground_z = _require_number(params.get("ground_z", 0.0), "ground_z")
    tolerance = _require_number(params.get("tolerance", 0.001), "tolerance", nonnegative=True)
    bpy.context.view_layer.update()
    issues = []
    bounds = {obj.name: _bounds_for(obj) for obj in objects}
    if check_floating:
        for obj in objects:
            min_z = bounds[obj.name]["min"][2]
            if min_z > ground_z + tolerance:
                issues.append({"type": "FloatingObject", "object": obj.name, "min_z": min_z, "ground_z": ground_z})
    if check_missing:
        for obj in objects:
            if obj.type == "MESH" and (
                not obj.material_slots
                or all(slot.material is None for slot in obj.material_slots)
            ):
                issues.append({"type": "MissingMaterial", "object": obj.name})
    if check_overlaps:
        for index, obj_a in enumerate(objects):
            a = bounds[obj_a.name]
            for obj_b in objects[index + 1 :]:
                b = bounds[obj_b.name]
                overlap = all(a["min"][axis] < b["max"][axis] - tolerance and a["max"][axis] > b["min"][axis] + tolerance for axis in range(3))
                if overlap:
                    issues.append({"type": "BoundsOverlap", "objects": [obj_a.name, obj_b.name]})
                    if len(issues) > 200:
                        return {"valid": False, "issues": issues, "checked": len(objects), "truncated": True}
    return {"valid": not issues, "issues": issues, "checked": len(objects)}


def create_lowpoly_asset(params: dict[str, Any]) -> dict[str, Any]:
    """Validate and create a complete lowpoly asset preset."""
    asset_type = params.get("asset_type", "cargo_ship")
    if not isinstance(asset_type, str) or asset_type not in {
        "cargo_ship",
        "industrial_cargo_ship",
    }:
        raise CommandError(
            "UnsupportedAssetType",
            f"Asset type '{asset_type}' is not supported; choose cargo_ship or "
            "industrial_cargo_ship.",
            400,
        )
    name = params.get("name", "CargoShip")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    collection = params.get("collection")
    if collection is not None and (not isinstance(collection, str) or not collection.strip()):
        raise CommandError("InvalidParams", "collection must be non-empty when provided.", 400)
    scale = _require_number(params.get("scale", 1.0), "scale", positive=True, maximum=100.0)
    container_rows = _require_integer(params.get("container_rows", 2), "container_rows", minimum=1)
    if container_rows > 3:
        raise CommandError("InvalidParams", "container_rows must be between 1 and 3.", 400)
    container_tiers = _require_integer(params.get("container_tiers", 2), "container_tiers", minimum=1)
    if container_tiers > 3:
        raise CommandError("InvalidParams", "container_tiers must be between 1 and 3.", 400)
    quality_target = params.get("quality_target", "clean")
    if not isinstance(quality_target, str) or quality_target not in {"draft", "clean", "production"}:
        raise CommandError("InvalidParams", "quality_target must be draft, clean, or production.", 400)
    for flag_name in ("include_crane", "include_metadata", "replace_existing"):
        if not isinstance(params.get(flag_name, True), bool):
            raise CommandError("InvalidParams", f"{flag_name} must be a boolean.", 400)
    return _create_lowpoly_cargo_ship(params, asset_type)


def _create_lowpoly_cargo_ship(params: dict[str, Any], asset_type: str) -> dict[str, Any]:
    asset_name = str(params.get("name", "CargoShip"))
    collection_name = params.get("collection") or asset_name
    replace_existing = bool(params.get("replace_existing", True))
    scale = float(params.get("scale", 1.0))
    container_rows = int(params.get("container_rows", 2))
    container_tiers = int(params.get("container_tiers", 2))
    include_crane = bool(params.get("include_crane", True))
    include_metadata = bool(params.get("include_metadata", True))
    quality_target = str(params.get("quality_target", "clean"))

    collection = _ensure_collection(collection_name)
    if replace_existing:
        for obj in list(collection.objects):
            if obj.name == asset_name or obj.name.startswith(f"{asset_name}_"):
                bpy.data.objects.remove(obj, do_unlink=True)

    materials = {
        "hull": _material_named(f"{asset_name}_Mat_Hull", "#555c66", metallic=0.08, roughness=0.82),
        "deck": _material_named(f"{asset_name}_Mat_Deck", "#8f9499", metallic=0.03, roughness=0.72),
        "bridge": _material_named(f"{asset_name}_Mat_Bridge", "#d7dbd2", metallic=0.02, roughness=0.60),
        "funnel": _material_named(f"{asset_name}_Mat_Funnel", "#2e333a", metallic=0.10, roughness=0.75),
        "accent": _material_named(f"{asset_name}_Mat_Accent", "#ef8c29", roughness=0.60),
        "red": _material_named(f"{asset_name}_Mat_Container_Red", "#b83333", roughness=0.78),
        "blue": _material_named(f"{asset_name}_Mat_Container_Blue", "#3366bf", roughness=0.78),
        "green": _material_named(f"{asset_name}_Mat_Container_Green", "#389955", roughness=0.78),
        "yellow": _material_named(f"{asset_name}_Mat_Container_Yellow", "#d1ad33", roughness=0.78),
        "gray": _material_named(f"{asset_name}_Mat_Container_Gray", "#9499a3", roughness=0.80),
    }

    parent = bpy.data.objects.new(asset_name, None)
    parent.empty_display_type = "CUBE"
    parent.empty_display_size = max(1.0, scale)
    _link_object(parent, collection_name)

    def asset_box(role: str, size: tuple[float, float, float], location: tuple[float, float, float], material_key: str) -> bpy.types.Object:
        obj = _box_object(
            f"{asset_name}_{role}",
            tuple(component * scale for component in size),
            tuple(component * scale for component in location),
            material=materials[material_key],
            collection_name=collection_name,
        )
        obj.parent = parent
        return obj

    created: list[bpy.types.Object] = []
    hull = _lowpoly_hull_object(asset_name, scale, materials["hull"], collection_name)
    hull.parent = parent
    created.append(hull)
    created.append(asset_box("Deck", (7.4, 2.1, 0.35), (-0.2, 0.0, 1.725), "deck"))
    bridge = _lowpoly_bridge_object(asset_name, scale, materials["bridge"], collection_name)
    bridge.parent = parent
    created.append(bridge)
    funnel = _lowpoly_cylinder_object(
        f"{asset_name}_Funnel",
        0.28 * scale,
        0.95 * scale,
        8,
        (-3.25 * scale, 0.0, 2.375 * scale),
        materials["funnel"],
        collection_name,
    )
    funnel.parent = parent
    created.append(funnel)

    if include_crane:
        created.append(asset_box("Mast", (0.12, 0.12, 1.2), (-3.0, -0.95, 2.5), "accent"))
        arm = asset_box("CraneArm", (1.8, 0.1, 0.1), (-2.25, -0.95, 3.15), "accent")
        arm.rotation_euler.z = 0.5
        created.append(arm)

    if asset_type == "industrial_cargo_ship":
        gantry_z = 2.675 + (container_tiers - 1) * 0.55
        created.append(
            asset_box("Industrial_Gantry", (1.4, 0.9, 0.45), (0.8, 0.0, gantry_z), "accent")
        )

    material_cycle = ["red", "blue", "green", "yellow", "gray"]
    index = 1
    x_positions = [0.8, -0.7, -2.2][:container_rows]
    y_positions = [0.62, 0.0, -0.62]
    for tier in range(container_tiers):
        for x_pos in x_positions:
            for y_pos in y_positions:
                material_key = material_cycle[(index - 1) % len(material_cycle)]
                obj = asset_box(
                    f"Container_{index:02d}",
                    (1.25, 0.55, 0.55),
                    (x_pos, y_pos, 2.175 + tier * 0.55),
                    material_key,
                )
                created.append(obj)
                index += 1

    if include_metadata:
        _write_metadata(
            parent,
            {
                "asset_type": asset_type,
                "style": "lowpoly",
                "pipeline_stage": "generated_blockout",
                "quality_target": quality_target,
                "component_count": len(created),
                "container_rows": container_rows,
                "container_tiers": container_tiers,
                "scale": scale,
            },
        )
        for obj in created:
            _write_metadata(
                obj,
                {
                    "asset": asset_name,
                    "style": "lowpoly",
                    "role": obj.name.removeprefix(f"{asset_name}_").lower(),
                    "generated_by": "create_lowpoly_asset",
                },
            )

    bpy.context.view_layer.update()
    report = validate_scene_quality(
        {
            "objects": [obj.name for obj in created],
            "checks": ["overlaps", "floating", "missing_materials", "bad_names", "unapplied_scale", "high_poly"],
            "tolerance": 0.025 * scale,
        }
    )
    return {
        "name": parent.name,
        "asset_type": asset_type,
        "quality_target": quality_target,
        "scale": scale,
        "style": "lowpoly",
        "collection": collection.name,
        "objects": [obj.name for obj in created],
        "parent": parent.name,
        "quality": report,
        "pipeline": [
            "blockout",
            "component_layout",
            "material_assignment",
            "metadata_tagging",
            "quality_validation",
        ],
    }


def _lowpoly_hull_object(
    asset_name: str,
    scale: float,
    material: bpy.types.Material,
    collection_name: str,
) -> bpy.types.Object:
    verts = [
        (-4.8, -1.2, 0.2), (-4.8, 1.2, 0.2),
        (-3.4, -1.45, -0.05), (-3.4, 1.45, -0.05),
        (-0.8, -1.55, -0.10), (-0.8, 1.55, -0.10),
        (2.8, -1.45, -0.05), (2.8, 1.45, -0.05),
        (4.9, -0.95, 0.25), (4.9, 0.95, 0.25),
        (-4.2, -0.95, 1.45), (-4.2, 0.95, 1.45),
        (-2.2, -1.20, 1.20), (-2.2, 1.20, 1.20),
        (1.2, -1.15, 1.25), (1.2, 1.15, 1.25),
        (4.2, -0.80, 1.55), (4.2, 0.80, 1.55),
    ]
    faces = [
        (0, 2, 3, 1), (2, 4, 5, 3), (4, 6, 7, 5), (6, 8, 9, 7),
        (10, 11, 3, 2), (2, 0, 10), (1, 3, 11),
        (10, 12, 13, 11), (12, 14, 15, 13), (14, 16, 17, 15),
        (0, 1, 11, 10), (12, 2, 3, 13), (14, 4, 5, 15), (16, 6, 7, 17),
        (10, 11, 13, 12), (12, 13, 15, 14), (14, 15, 17, 16),
    ]
    mesh = bpy.data.meshes.new(f"{asset_name}_HullMesh")
    mesh.from_pydata([(x * scale, y * scale, z * scale) for x, y, z in verts], [], faces)
    mesh.update()
    obj = bpy.data.objects.new(f"{asset_name}_Hull", mesh)
    obj.data.materials.append(material)
    _shade_flat(obj)
    return _link_object(obj, collection_name)


def _lowpoly_bridge_object(
    asset_name: str,
    scale: float,
    material: bpy.types.Material,
    collection_name: str,
) -> bpy.types.Object:
    verts = [
        (-0.9, -0.7, 0.0), (0.9, -0.7, 0.0), (1.0, 0.7, 0.0), (-1.0, 0.7, 0.0),
        (-0.9, -0.7, 1.1), (0.9, -0.7, 1.1), (1.0, 0.7, 1.1), (-1.0, 0.7, 1.1),
        (0.0, 0.0, 1.45),
    ]
    faces = [(0, 1, 2, 3), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7), (4, 5, 8), (5, 6, 8), (6, 7, 8), (7, 4, 8)]
    mesh = bpy.data.meshes.new(f"{asset_name}_BridgeMesh")
    mesh.from_pydata([(x * scale, y * scale, z * scale) for x, y, z in verts], [], faces)
    mesh.update()
    obj = bpy.data.objects.new(f"{asset_name}_Bridge", mesh)
    obj.location = (3.15 * scale, 0.0, 1.9 * scale)
    obj.data.materials.append(material)
    _shade_flat(obj)
    return _link_object(obj, collection_name)


def _l11_reference_rollback(
    object_names: set[str],
    material_names: set[str],
    image_names: set[str],
    collection_names: set[str],
) -> None:
    for obj in list(bpy.data.objects):
        if obj.name not in object_names:
            bpy.data.objects.remove(obj, do_unlink=True)
    for material in list(bpy.data.materials):
        if material.name not in material_names and material.users == 0:
            bpy.data.materials.remove(material)
    for image in list(bpy.data.images):
        if image.name not in image_names and image.users == 0:
            bpy.data.images.remove(image)
    for collection in list(bpy.data.collections):
        if collection.name not in collection_names and len(collection.objects) == 0:
            bpy.data.collections.remove(collection)


def import_reference_image(params: dict[str, Any]) -> dict[str, Any]:
    """Import or update a marked, aspect-correct image reference plane."""
    raw_view = params.get("view", "FRONT")
    if raw_view is None:
        raw_view = "FRONT"
    if not isinstance(raw_view, str) or raw_view.upper() not in {
        "FRONT", "SIDE", "TOP", "BACK", "CUSTOM",
    }:
        raise CommandError("InvalidParams", "view must be FRONT, SIDE, TOP, BACK, or CUSTOM.", 400)
    view = raw_view.upper()
    raw_name = params.get("name")
    if raw_name is not None and (not isinstance(raw_name, str) or not raw_name.strip()):
        raise CommandError("InvalidParams", "name must be a non-empty string or null.", 400)
    raw_location = params.get("location", (0.0, 0.0, 0.0))
    location = (0.0, 0.0, 0.0) if raw_location is None else _l11_safe_vector(
        raw_location, "location", 3
    )
    raw_scale = params.get("scale", 1.0)
    scale = 1.0 if raw_scale is None else _l11_require_number(
        raw_scale, "scale", minimum=0.0, strict_min=True
    )
    raw_opacity = params.get("opacity", 0.45)
    opacity = 0.45 if raw_opacity is None else _l11_require_number(
        raw_opacity, "opacity", minimum=0.0, maximum=1.0
    )
    locked = _l11_optional_bool(params, "locked", True)
    preferred_name = raw_name if raw_name is not None else f"Reference_{view}"
    object_names = {obj.name for obj in bpy.data.objects}
    material_names = {mat.name for mat in bpy.data.materials}
    image_names = {img.name for img in bpy.data.images}
    collection_names = {col.name for col in bpy.data.collections}
    try:
        absolute, image = _l11_image_preflight(params.get("image_path"), "image_path")
        collection = _l11_get_or_create_collection("References", "references")
        obj, reused, material, plane_size, image_size = _l11_ensure_reference_plane(
            preferred_name,
            preferred_name,
            view,
            image,
            params.get("image_path", absolute),
            location,
            scale,
            opacity,
            collection,
            locked,
            locked,
        )
    except Exception:
        _l11_reference_rollback(
            object_names, material_names, image_names, collection_names
        )
        raise
    response = _object_summary(obj)
    response.update({
        "name": obj.name,
        "object_name": obj.name,
        "image_path": params.get("image_path", absolute),
        "view": view,
        "world_location": [float(v) for v in obj.matrix_world.translation],
        "plane_size": [float(plane_size[0]), float(plane_size[1])],
        "image_size": [int(image_size[0]), int(image_size[1])],
        "aspect_ratio": float(plane_size[0]) / max(1e-9, float(plane_size[1])),
        "scale": float(scale),
        "opacity": float(opacity),
        "locked": locked,
        "hide_select": bool(obj.hide_select),
        "material": material.name,
        "collection": collection.name,
        "reused": reused,
        "created": not reused,
        "warnings": [],
    })
    return response


def setup_reference_planes(params: dict[str, Any]) -> dict[str, Any]:
    """Create or update front/side/top reference planes transactionally."""
    raw_scale = params.get("scale", 5.0)
    scale = 5.0 if raw_scale is None else _l11_require_number(
        raw_scale, "scale", minimum=0.0, strict_min=True
    )
    raw_opacity = params.get("opacity", 0.45)
    opacity = 0.45 if raw_opacity is None else _l11_require_number(
        raw_opacity, "opacity", minimum=0.0, maximum=1.0
    )
    raw_collection = params.get("collection", "References")
    if raw_collection is None:
        raw_collection = "References"
    if not isinstance(raw_collection, str) or not raw_collection.strip():
        raise CommandError("InvalidParams", "collection must be a non-empty string.", 400)
    provided: list[tuple[str, str]] = []
    for key, view in (("front", "FRONT"), ("side", "SIDE"), ("top", "TOP")):
        raw_path = params.get(key)
        if raw_path is None:
            continue
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise CommandError("InvalidParams", f"{key} must be a non-empty image path or null.", 400)
        if not os.path.isfile(os.path.abspath(raw_path)):
            raise CommandError("InvalidImage", f"Image file does not exist: '{raw_path}'.", 400)
        provided.append((key, view))
    if not provided:
        raise CommandError("InvalidParams", "Provide at least one of front, side, or top.", 400)
    object_names = {obj.name for obj in bpy.data.objects}
    material_names = {mat.name for mat in bpy.data.materials}
    image_names = {img.name for img in bpy.data.images}
    collection_names = {col.name for col in bpy.data.collections}
    try:
        images: dict[str, Any] = {}
        for key, _view in provided:
            _absolute, image = _l11_image_preflight(params.get(key), key)
            images[key] = image
        collection = _l11_get_or_create_collection(raw_collection, "setup_references")
        positions = {
            "FRONT": (0.0, scale * 0.5, scale * 0.5),
            "SIDE": (-scale * 0.5, 0.0, scale * 0.5),
            "TOP": (0.0, 0.0, scale),
        }
        references: list[str] = []
        details: list[dict[str, Any]] = []
        reused_count = 0
        for key, view in provided:
            path = str(params.get(key))
            obj, reused, material, plane_size, image_size = _l11_ensure_reference_plane(
                f"Reference_{view}",
                f"setup:{collection.name}:{view}",
                view,
                images[key],
                path,
                positions[view],
                scale,
                opacity,
                collection,
                True,
                True,
            )
            references.append(obj.name)
            reused_count += 1 if reused else 0
            details.append({
                "name": obj.name,
                "view": view,
                "image_path": path,
                "world_location": [float(v) for v in obj.matrix_world.translation],
                "plane_size": [float(plane_size[0]), float(plane_size[1])],
                "image_size": [int(image_size[0]), int(image_size[1])],
                "material": material.name,
                "reused": reused,
            })
    except Exception:
        _l11_reference_rollback(
            object_names, material_names, image_names, collection_names
        )
        raise
    return {
        "collection": collection.name,
        "references": references,
        "count": len(references),
        "created_count": len(references) - reused_count,
        "reused_count": reused_count,
        "scale": float(scale),
        "opacity": float(opacity),
        "details": details,
        "warnings": [],
    }


def lock_reference(params: dict[str, Any]) -> dict[str, Any]:
    """Lock/unlock all listed references atomically after validating every name."""
    names = params.get("objects")
    if not isinstance(names, list) or not names:
        raise CommandError("InvalidParams", "objects must be a non-empty list of object names.", 400)
    resolved: list[Any] = []
    for name in names:
        if not isinstance(name, str) or not name.strip():
            raise CommandError("InvalidParams", "objects entries must be non-empty strings.", 400)
        resolved.append(_object(name))
    locked = _l11_optional_bool(params, "locked", True)
    hide_select = _l11_optional_bool(params, "hide_select", True)
    selected_before = list(bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active
    updated = []
    try:
        for obj in resolved:
            _l11_apply_reference_lock(obj, locked, hide_select)
            updated.append({
                "name": obj.name,
                "locked": locked,
                "hide_select": bool(obj.hide_select),
                "lock_location": list(obj.lock_location),
                "lock_rotation": list(obj.lock_rotation),
                "lock_scale": list(obj.lock_scale),
            })
    finally:
        _restore_selection(selected_before, active_before)
    return {"objects": updated, "locked": locked, "hide_select": hide_select}


def set_landmark(params: dict[str, Any]) -> dict[str, Any]:
    """Create/update a marked landmark in world space without overwriting users."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    raw_location = params.get("location")
    location = _l11_safe_vector(raw_location, "location", 3)
    raw_target = params.get("target_object")
    if raw_target is not None:
        if not isinstance(raw_target, str) or not raw_target.strip():
            raise CommandError("InvalidParams", "target_object must be a non-empty string or null.", 400)
        _object(raw_target)
    raw_category = params.get("category", "default")
    if raw_category is None:
        raw_category = "default"
    if not isinstance(raw_category, str) or not raw_category.strip():
        raise CommandError("InvalidParams", "category must be a non-empty string.", 400)
    raw_metadata = params.get("metadata", {})
    if raw_metadata is None:
        raw_metadata = {}
    if not isinstance(raw_metadata, dict):
        raise CommandError("InvalidParams", "metadata must be an object/dict.", 400)
    create_empty = _l11_optional_bool(params, "create_empty", True)
    obj = _l11_find_landmark(name)
    reused = obj is not None
    if obj is None:
        preferred = _landmark_object_name(name)
        object_name = preferred
        if bpy.data.objects.get(object_name) is not None:
            object_name = _l11_allocate_object_name(preferred)
        obj = bpy.data.objects.new(object_name, None)
        collection = _l11_get_or_create_collection("Landmarks", "landmarks")
        collection.objects.link(obj)
        obj["mcp:is_landmark"] = True
    else:
        collection = _l11_get_or_create_collection("Landmarks", "landmarks")
        if collection not in obj.users_collection:
            collection.objects.link(obj)
    obj.empty_display_type = "SPHERE"
    obj.empty_display_size = 0.18
    obj["mcp:is_landmark"] = True
    obj["mcp:landmark_name"] = name
    obj["mcp:landmark_category"] = raw_category
    if raw_target is not None:
        obj["mcp:target_object"] = raw_target
    if raw_metadata:
        _write_metadata(obj, raw_metadata, "landmark")
    matrix = obj.matrix_world.copy()
    matrix.translation = Vector(location)
    obj.matrix_world = matrix
    obj.hide_viewport = not create_empty
    obj.hide_render = not create_empty
    with contextlib.suppress(Exception):
        obj.hide_set(not create_empty)
    bpy.context.view_layer.update()
    response = _landmark_data(obj)
    response.update({
        "created": not reused,
        "reused": reused,
        "collection": collection.name,
        "create_empty": create_empty,
        "warnings": [],
    })
    return response


def get_landmarks(params: dict[str, Any]) -> dict[str, Any]:
    """Query marked landmarks in world coordinates without changing the scene."""
    raw_names = params.get("names")
    requested: set[str] | None = None
    if raw_names is not None:
        if not isinstance(raw_names, list | tuple):
            raise CommandError("InvalidParams", "names must be a list of strings or null.", 400)
        requested = set()
        for item in raw_names:
            if not isinstance(item, str) or not item.strip():
                raise CommandError("InvalidParams", "names entries must be non-empty strings.", 400)
            requested.add(item)
    raw_category = params.get("category")
    if raw_category is not None and (not isinstance(raw_category, str) or not raw_category.strip()):
        raise CommandError("InvalidParams", "category must be a non-empty string or null.", 400)
    raw_target = params.get("target_object")
    if raw_target is not None and (not isinstance(raw_target, str) or not raw_target.strip()):
        raise CommandError("InvalidParams", "target_object must be a non-empty string or null.", 400)
    result = []
    for obj in bpy.data.objects:
        if obj.get("mcp:is_landmark") is not True:
            continue
        data = _landmark_data(obj)
        if requested and data["name"] not in requested and data["object_name"] not in requested:
            continue
        if raw_category is not None and data["category"] != raw_category:
            continue
        if raw_target is not None and data.get("target_object") != raw_target:
            continue
        result.append(data)
    return {"landmarks": result, "count": len(result)}


def measure_between_landmarks(params: dict[str, Any]) -> dict[str, Any]:
    """Measure the world-space distance and vector between two marked landmarks."""
    name_a = params.get("a")
    name_b = params.get("b")
    a = _get_landmark(name_a)
    b = _get_landmark(name_b)
    world_a = a.matrix_world.translation
    world_b = b.matrix_world.translation
    vector = world_b - world_a
    return {
        "a": name_a,
        "b": name_b,
        "distance": float(vector.length),
        "vector": [float(v) for v in vector],
        "a_world": [float(v) for v in world_a],
        "b_world": [float(v) for v in world_b],
    }


def align_object_to_landmarks(params: dict[str, Any]) -> dict[str, Any]:
    """Apply a world-space landmark translation and optional safe uniform scaling."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    source = _get_landmark(params.get("source_landmark"))
    target = _get_landmark(params.get("target_landmark"))
    source_world = source.matrix_world.translation.copy()
    target_world = target.matrix_world.translation.copy()
    delta_world = target_world - source_world
    raw_scale_pair = params.get("scale_to_distance")
    scale_pair: tuple[str, str] | None = None
    if raw_scale_pair is not None:
        if not isinstance(raw_scale_pair, list | tuple) or len(raw_scale_pair) != 2:
            raise CommandError(
                "InvalidParams", "scale_to_distance must be a two-landmark pair or null.", 400
            )
        first, second = raw_scale_pair
        if (
            not isinstance(first, str)
            or not first.strip()
            or not isinstance(second, str)
            or not second.strip()
        ):
            raise CommandError(
                "InvalidParams", "scale_to_distance landmarks must be non-empty names.", 400
            )
        scale_pair = (first, second)
        scale_a = _get_landmark(first)
        scale_b = _get_landmark(second)
        target_distance = float(
            (scale_b.matrix_world.translation - scale_a.matrix_world.translation).length
        )
        current_bounds = _l11_world_bounds(obj)
        current_max = max(current_bounds["dimensions"])
        if target_distance <= 1e-9:
            raise CommandError(
                "InvalidParams",
                "scale_to_distance landmarks coincide or have zero world distance; "
                "refusing to scale the object to zero. No changes were made.",
                400,
            )
        if current_max <= 1e-9:
            raise CommandError(
                "InvalidParams",
                "Object has zero world size; cannot scale to landmark distance.",
                400,
            )
        factor = target_distance / current_max
    else:
        target_distance = None
        current_max = max(_l11_world_bounds(obj)["dimensions"])
        factor = None
    world = obj.matrix_world.copy()
    world.translation = world.translation + delta_world
    if factor is not None:
        position = world.translation.copy()
        world = mathutils.Matrix.Translation(position) @ (world.to_3x3() * factor).to_4x4()
    obj.matrix_world = world
    bpy.context.view_layer.update()
    after_bounds = _l11_world_bounds(obj)
    shared_others = [
        other.name
        for other in bpy.data.objects
        if other is not obj and other.type == "MESH" and obj.type == "MESH" and other.data == obj.data
    ]
    warnings = []
    if shared_others:
        warnings.append(
            f"Object '{obj.name}' shares mesh data with {', '.join(sorted(shared_others))}; "
            "only this object's transform was changed."
        )
    response = _object_summary(obj)
    response.update({
        "object_name": obj.name,
        "world_location": [float(v) for v in obj.matrix_world.translation],
        "delta": [float(v) for v in delta_world],
        "source_world": [float(v) for v in source_world],
        "target_world": [float(v) for v in target_world],
        "scale_factor": None if factor is None else float(factor),
        "target_distance": None if target_distance is None else float(target_distance),
        "world_max_dimension_before": float(current_max),
        "world_max_dimension_after": float(max(after_bounds["dimensions"])),
        "scale_to_distance": list(scale_pair) if scale_pair is not None else None,
        "shared_mesh_users": sorted(shared_others),
        "warnings": warnings,
    })
    return response


def calibrate_reference_scale(params: dict[str, Any]) -> dict[str, Any]:
    """Scale marked references from world landmark distance; skip exact repeats."""
    landmark_a = _get_landmark(params.get("landmark_a"))
    landmark_b = _get_landmark(params.get("landmark_b"))
    real_distance = _l11_require_number(
        params.get("real_distance"), "real_distance", minimum=0.0, strict_min=True
    )
    measured = float(
        (landmark_b.matrix_world.translation - landmark_a.matrix_world.translation).length
    )
    if measured <= 1e-9:
        raise CommandError(
            "InvalidParams",
            "Landmarks coincide; measured world distance is zero, so calibration "
            "is impossible. No scaling was applied.",
            400,
        )
    raw_objects = params.get("objects", None)
    explicit = "objects" in params and raw_objects is not None
    if explicit:
        if not isinstance(raw_objects, list):
            raise CommandError("InvalidParams", "objects must be a list of object names or null.", 400)
        if not raw_objects:
            raise CommandError(
                "InvalidParams",
                "objects list is empty; refusing to calibrate every reference. "
                "Omit objects or pass null to scale all marked references.",
                400,
            )
        objects: list[Any] = []
        seen: set[str] = set()
        for name in raw_objects:
            if not isinstance(name, str) or not name.strip():
                raise CommandError("InvalidParams", "objects entries must be non-empty strings.", 400)
            obj = _object(name)
            if obj.name not in seen:
                seen.add(obj.name)
                objects.append(obj)
    else:
        objects = [
            obj for obj in bpy.data.objects
            if obj.get("mcp:reference_plane") is True or obj.get("mcp:reference_image")
        ]
        objects.sort(key=lambda item: item.name)
    factor = real_distance / measured
    signature = (
        f"{landmark_a.name}|{landmark_b.name}|{real_distance:.9f}|{measured:.9f}|{factor:.9f}"
    )
    landmark_a_before = landmark_a.matrix_world.translation.copy()
    landmark_b_before = landmark_b.matrix_world.translation.copy()
    already = [obj for obj in objects if obj.get("mcp:reference_calibration_signature") == signature]
    pending = [obj for obj in objects if obj.get("mcp:reference_calibration_signature") != signature]
    if objects and len(already) == len(objects):
        warning = (
            f"References were already calibrated with this signature; no objects were "
            f"scaled again. Landmarks were not moved and do not move during calibration; "
            f"measured landmark distance remains {measured:.6g}."
        )
        return {
            "measured_distance": measured,
            "real_distance": real_distance,
            "scale_factor": 1.0,
            "computed_scale_factor": factor,
            "applied": False,
            "already_calibrated": True,
            "objects": [obj.name for obj in objects],
            "scaled_objects": [],
            "landmarks_moved": False,
            "landmark_distance_before": measured,
            "landmark_distance_after": measured,
            "warnings": [warning],
            "warning": warning,
        }
    saved_matrices = {obj.name: obj.matrix_world.copy() for obj in pending}
    try:
        for obj in pending:
            world = obj.matrix_world.copy()
            position = world.translation.copy()
            obj.matrix_world = (
                mathutils.Matrix.Translation(position) @ (world.to_3x3() * factor).to_4x4()
            )
            obj["mcp:reference_calibration_signature"] = signature
        bpy.context.view_layer.update()
    except Exception:
        for name, matrix in saved_matrices.items():
            target = bpy.data.objects.get(name)
            if target is not None:
                target.matrix_world = matrix
        raise
    warning = (
        f"Landmarks were not moved and do not move during calibration; measured "
        f"landmark distance remains {measured:.6g} (real_distance={real_distance:.6g}). "
        f"Applied scale factor {factor:.6g} only to reference objects."
    )
    warnings = [warning]
    if not explicit and not objects:
        warnings.append("No marked reference objects were found; no objects were scaled.")
    return {
        "measured_distance": measured,
        "real_distance": real_distance,
        "scale_factor": factor,
        "computed_scale_factor": factor,
        "applied": True,
        "already_calibrated": False,
        "objects": [obj.name for obj in objects],
        "scaled_objects": [obj.name for obj in pending],
        "landmarks_moved": False,
        "landmark_distance_before": measured,
        "landmark_distance_after": float(
            (landmark_b.matrix_world.translation - landmark_a.matrix_world.translation).length
        ),
        "landmark_a_world": [float(v) for v in landmark_a_before],
        "landmark_b_world": [float(v) for v in landmark_b_before],
        "warnings": warnings,
        "warning": warning,
    }


def _l11_scene_model_bounds() -> tuple[Vector, Vector]:
    min_v: list[float] | None = None
    max_v: list[float] | None = None
    for obj in bpy.data.objects:
        if obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            continue
        if obj.hide_render or obj.hide_viewport:
            continue
        bounds = _l11_world_bounds(obj)
        if min_v is None:
            min_v = list(bounds["min"])
            max_v = list(bounds["max"])
        else:
            for axis in range(3):
                min_v[axis] = min(min_v[axis], bounds["min"][axis])
                max_v[axis] = max(max_v[axis], bounds["max"][axis])
    if min_v is None or max_v is None:
        return Vector((-1.0, -1.0, -1.0)), Vector((1.0, 1.0, 1.0))
    return Vector(min_v), Vector(max_v)


def render_orthographic_view(params: dict[str, Any]) -> dict[str, Any]:
    """Create/reuse a marked ortho camera, auto-fit or explicit, and optionally render."""
    from bpy_extras.object_utils import world_to_camera_view
    raw_view = params.get("view", "FRONT")
    if raw_view is None:
        raw_view = "FRONT"
    if not isinstance(raw_view, str) or raw_view.upper() not in {
        "FRONT", "SIDE", "TOP", "BACK",
    }:
        raise CommandError("InvalidParams", "view must be FRONT, SIDE, TOP, or BACK.", 400)
    view = raw_view.upper()
    raw_camera_name = params.get("camera_name", "Reference_Ortho_Camera")
    if raw_camera_name is None:
        raw_camera_name = "Reference_Ortho_Camera"
    if not isinstance(raw_camera_name, str) or not raw_camera_name.strip():
        raise CommandError("InvalidParams", "camera_name must be a non-empty string.", 400)
    raw_resolution = params.get("resolution", (1024.0, 1024.0))
    if raw_resolution is None:
        raw_resolution = (1024.0, 1024.0)
    resolution = _l11_safe_vector(raw_resolution, "resolution", 2)
    width, height = resolution[0], resolution[1]
    if width != int(width) or height != int(height) or width < 1 or height < 1:
        raise CommandError("InvalidParams", "resolution must contain positive integer pixel sizes.", 400)
    width_int, height_int = int(width), int(height)
    raw_ortho_scale = params.get("ortho_scale")
    explicit_scale = raw_ortho_scale is not None
    if explicit_scale:
        ortho_scale_explicit = _l11_require_number(
            raw_ortho_scale, "ortho_scale", minimum=0.0, strict_min=True
        )
    else:
        ortho_scale_explicit = None
    render_flag = _l11_optional_bool(params, "render", False)
    raw_output = params.get("output_path")
    if raw_output is not None and (not isinstance(raw_output, str) or not raw_output.strip()):
        raise CommandError("InvalidParams", "output_path must be a non-empty string or null.", 400)
    if render_flag and raw_output is None:
        raise CommandError(
            "InvalidParams",
            "output_path is required when render=True so the rendered file can be checked.",
            400,
        )
    marked_camera = next(
        (
            obj
            for obj in bpy.data.objects
            if obj.type == "CAMERA"
            and obj.get("mcp:reference_ortho_camera") is True
            and obj.get("mcp:reference_ortho_camera_name") == raw_camera_name
            and obj.library is None
        ),
        None,
    )
    reused_camera = marked_camera is not None
    if marked_camera is None:
        name = raw_camera_name
        if bpy.data.objects.get(name) is not None:
            name = _l11_allocate_object_name(raw_camera_name)
        camera_data = bpy.data.cameras.new(f"{name}_Data")
        camera = bpy.data.objects.new(name, camera_data)
        bpy.context.scene.collection.objects.link(camera)
        camera["mcp:reference_ortho_camera"] = True
        camera["mcp:reference_ortho_camera_name"] = raw_camera_name
    else:
        camera = marked_camera
    scene = bpy.context.scene
    min_v, max_v = _l11_scene_model_bounds()
    center = (min_v + max_v) / 2.0
    model_size = max_v - min_v
    radius = max(float(max(model_size.x, model_size.y, model_size.z)) / 2.0, 1e-3)
    forward_map = {
        "FRONT": Vector((0.0, 1.0, 0.0)),
        "BACK": Vector((0.0, -1.0, 0.0)),
        "SIDE": Vector((-1.0, 0.0, 0.0)),
        "TOP": Vector((0.0, 0.0, -1.0)),
    }
    rotation_map = {
        "FRONT": (math.radians(90.0), 0.0, 0.0),
        "BACK": (math.radians(90.0), 0.0, math.radians(180.0)),
        "SIDE": (math.radians(90.0), 0.0, math.radians(90.0)),
        "TOP": (0.0, 0.0, 0.0),
    }
    forward = forward_map[view]
    camera.data.type = "ORTHO"
    camera.rotation_mode = "XYZ"
    camera.rotation_euler = rotation_map[view]
    old_res_x = scene.render.resolution_x
    old_res_y = scene.render.resolution_y
    scene.render.resolution_x = width_int
    scene.render.resolution_y = height_int
    corners = [
        Vector((x, y, z))
        for x in (min_v.x, max_v.x)
        for y in (min_v.y, max_v.y)
        for z in (min_v.z, max_v.z)
    ]
    temp_distance = radius * 4.0 + 10.0
    camera.location = center - forward * temp_distance
    camera.data.ortho_scale = 1.0 if not explicit_scale else float(ortho_scale_explicit)
    bpy.context.view_layer.update()
    auto_margin = 0.06
    if explicit_scale:
        ortho_scale_used = float(ortho_scale_explicit)
        ortho_scale_auto = False
    else:
        unit_projections = [world_to_camera_view(scene, camera, corner) for corner in corners]
        max_half = max(
            max(abs(float(point.x) - 0.5), abs(float(point.y) - 0.5))
            for point in unit_projections
        )
        allowed_half = max(0.05, 0.5 - auto_margin)
        ortho_scale_used = max(0.01, max_half / allowed_half) if max_half > 1e-9 else 1.0
        ortho_scale_auto = True
    camera.data.ortho_scale = float(ortho_scale_used)
    distance = max(10.0, float(ortho_scale_used) * 1.5 + radius * 2.0)
    camera.location = center - forward * distance
    clip_start = 0.01
    clip_end = distance + radius * 4.0 + 100.0
    with contextlib.suppress(Exception):
        camera.data.clip_start = clip_start
        camera.data.clip_end = clip_end
    bpy.context.view_layer.update()
    projections = [world_to_camera_view(scene, camera, corner) for corner in corners]
    proj_x = [float(point.x) for point in projections]
    proj_y = [float(point.y) for point in projections]
    proj_z = [float(point.z) for point in projections]
    fits_in_frame = (
        min(proj_x) >= -1e-5
        and max(proj_x) <= 1.0 + 1e-5
        and min(proj_y) >= -1e-5
        and max(proj_y) <= 1.0 + 1e-5
    )
    cropped = not fits_in_frame
    warnings: list[str] = []
    if explicit_scale and cropped:
        warnings.append(
            f"Explicit ortho_scale={ortho_scale_used:.6g} crops the visible model: "
            f"projected corners span x={min(proj_x):.4f}..{max(proj_x):.4f}, "
            f"y={min(proj_y):.4f}..{max(proj_y):.4f} (must stay within 0..1). "
            "Increase ortho_scale or omit/null it for auto-fit."
        )
    scene.render.resolution_x = old_res_x
    scene.render.resolution_y = old_res_y
    bpy.context.view_layer.update()
    old_camera = scene.camera
    old_width = old_res_x
    old_height = old_res_y
    old_output_path = scene.render.filepath
    old_camera_name = old_camera.name if old_camera is not None else None
    common = {
        "camera": camera.name,
        "object_name": camera.name,
        "view": view,
        "output_path": raw_output,
        "ortho_scale": float(ortho_scale_used),
        "ortho_scale_auto": ortho_scale_auto,
        "auto_fit_margin_fraction": auto_margin,
        "cropped": cropped,
        "fits_in_frame": fits_in_frame,
        "projected_bounds": {
            "x": [min(proj_x), max(proj_x)],
            "y": [min(proj_y), max(proj_y)],
            "depth": [min(proj_z), max(proj_z)],
        },
        "clip_start": float(camera.data.clip_start),
        "clip_end": float(camera.data.clip_end),
        "reused_camera": reused_camera,
        "camera_location": [float(v) for v in camera.matrix_world.translation],
        "camera_forward": [float(v) for v in forward],
        "model_bounds": {"min": list(min_v), "max": list(max_v), "center": list(center)},
        "resolution": [width_int, height_int],
        "warnings": warnings,
        "warning": warnings[0] if warnings else None,
    }
    if not render_flag:
        scene.camera = camera
        scene.render.resolution_x = width_int
        scene.render.resolution_y = height_int
        if raw_output is not None:
            scene.render.filepath = raw_output
        bpy.context.view_layer.update()
        common.update({
            "rendered": False,
            "persistent_changes": {
                "active_camera": {"before": old_camera_name, "after": camera.name},
                "resolution": {
                    "before": [old_width, old_height],
                    "after": [width_int, height_int],
                },
                "output_path": {
                    "before": old_output_path,
                    "after": scene.render.filepath,
                    "changed": scene.render.filepath != old_output_path,
                },
                "camera_type": "ORTHO",
                "ortho_scale": float(ortho_scale_used),
                "ortho_scale_auto": ortho_scale_auto,
            },
            "documentation": (
                "render=False leaves active_camera, resolution_x/y and (when supplied) "
                "output_path changed for review; render=True restores them. The marked "
                "orthographic camera, its type, ortho_scale, clip range and view pose persist. "
                "Omitted/null ortho_scale auto-fits visible world bounds with a 6% margin per side."
            ),
        })
        return common
    old_snapshot = _snapshot_render_output(scene)
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    old_frame = scene.frame_current
    try:
        scene.camera = camera
        scene.render.resolution_x = width_int
        scene.render.resolution_y = height_int
        scene.render.resolution_percentage = 100
        bpy.context.view_layer.update()
        render_result = render_image({"output_path": raw_output, "wait": True})
        actual_path = render_result.get("filepath") or raw_output
        if (
            not isinstance(actual_path, str)
            or not os.path.isfile(actual_path)
            or os.path.getsize(actual_path) <= 0
        ):
            raise CommandError("RenderFailed", f"Rendered file was not created: '{actual_path}'.", 500)
        image = bpy.data.images.load(actual_path, check_existing=False)
        try:
            actual_size = [int(image.size[0]), int(image.size[1])]
        finally:
            bpy.data.images.remove(image)
        if actual_size != [width_int, height_int]:
            raise CommandError(
                "RenderFailed",
                f"Rendered image resolution {actual_size} does not match requested "
                f"{[width_int, height_int]}.",
                500,
            )
    finally:
        with contextlib.suppress(Exception):
            scene.camera = old_camera
        _restore_render_output(scene, old_snapshot)
        _restore_selection(old_selected, old_active)
        with contextlib.suppress(Exception):
            scene.frame_set(old_frame)
        with contextlib.suppress(Exception):
            bpy.context.view_layer.update()
    common.update({
        "filepath": actual_path,
        "rendered": True,
        "render_resolution": [width_int, height_int],
        "actual_resolution": actual_size,
        "file_exists": True,
        "file_size": int(os.path.getsize(actual_path)),
        "restored": True,
        "restored_active_camera": old_camera_name,
        "restored_resolution": [old_width, old_height],
        "restored_output_path": old_output_path,
        "restoration_note": (
            "render=True restored the previous active camera, resolution, output path, "
            "image/output settings, selection, active object and current frame using the "
            "batch 9 render helpers; the marked orthographic camera remains available."
        ),
    })
    return common


def compare_silhouette_bounds(params: dict[str, Any]) -> dict[str, Any]:
    """Compare world-space evaluated bounds with validated expected silhouette bounds."""
    raw_objects = params.get("objects")
    if not isinstance(raw_objects, list) or not raw_objects:
        raise CommandError("InvalidParams", "objects must be a non-empty list of object names.", 400)
    objects = []
    for name in raw_objects:
        if not isinstance(name, str) or not name.strip():
            raise CommandError("InvalidParams", "objects entries must be non-empty strings.", 400)
        objects.append(_object(name))
    expected_min = Vector(_l11_safe_vector(params.get("expected_min"), "expected_min", 3))
    expected_max = Vector(_l11_safe_vector(params.get("expected_max"), "expected_max", 3))
    for axis in range(3):
        if expected_min[axis] > expected_max[axis]:
            raise CommandError(
                "InvalidParams",
                f"expected_min[{axis}]={expected_min[axis]} is greater than "
                f"expected_max[{axis}]={expected_max[axis]}.",
                400,
            )
    raw_tolerance = params.get("tolerance", 0.05)
    tolerance = 0.05 if raw_tolerance is None else _l11_require_number(
        raw_tolerance, "tolerance", minimum=0.0
    )
    actual_min = Vector((float("inf"), float("inf"), float("inf")))
    actual_max = Vector((float("-inf"), float("-inf"), float("-inf")))
    for obj in objects:
        bounds = _l11_world_bounds(obj)
        for axis in range(3):
            actual_min[axis] = min(actual_min[axis], bounds["min"][axis])
            actual_max[axis] = max(actual_max[axis], bounds["max"][axis])
    errors = {
        "min_delta": [float(actual_min[i] - expected_min[i]) for i in range(3)],
        "max_delta": [float(actual_max[i] - expected_max[i]) for i in range(3)],
    }
    max_error = max(abs(value) for values in errors.values() for value in values)
    center = (actual_min + actual_max) / 2.0
    return {
        "match": max_error <= tolerance,
        "max_error": float(max_error),
        "tolerance": float(tolerance),
        "actual": {
            "min": [float(v) for v in actual_min],
            "max": [float(v) for v in actual_max],
            "center": [float(v) for v in center],
            "dimensions": [float(actual_max[i] - actual_min[i]) for i in range(3)],
        },
        "expected": {
            "min": [float(v) for v in expected_min],
            "max": [float(v) for v in expected_max],
        },
        "errors": errors,
        "bounds_source": "World-space evaluated mesh/modifier bounds",
        "objects": [obj.name for obj in objects],
    }


def create_rounded_box(params: dict[str, Any]) -> dict[str, Any]:
    """Create a rounded box with editable bevel and weighted normals."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    location = _parse_vector3(params.get("location", (0.0, 0.0, 0.0)), "location")
    size = _parse_vector3(params.get("size", (1.0, 1.0, 1.0)), "size")
    if any(abs(component) <= 1e-12 for component in size):
        raise CommandError("InvalidParams", "size components must be non-zero.", 400)
    bevel = _require_number(params.get("bevel", 0.05), "bevel", nonnegative=True)
    segments = _require_integer(params.get("segments", 3), "segments", minimum=1)
    if segments > 32:
        raise CommandError("InvalidParams", "segments must be at most 32.", 400)
    metadata = params.get("metadata", {})
    if not isinstance(metadata, dict):
        raise CommandError("InvalidParams", "metadata must be an object/dict.", 400)
    material_name = params.get("material_name")
    material = None
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name.strip():
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        material = _material(material_name)
    result = create_primitive(
        {
            "type": "beveled_box",
            "name": name,
            "location": location,
            "size": size,
            "bevel": bevel,
            "metadata": metadata,
        }
    )
    obj = _object(result["name"])
    if material is not None:
        obj.data.materials.append(material)
    for modifier in obj.modifiers:
        if modifier.type == "BEVEL":
            modifier.segments = segments
    bpy.context.view_layer.update()
    return {
        **result,
        "bounds": _bounds_for(obj),
        "material_name": material.name if material is not None else None,
        "segments": segments,
    }


def create_tapered_cylinder(params: dict[str, Any]) -> dict[str, Any]:
    """Create a validated tapered cylinder or cone frustum."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    location = _parse_vector3(params.get("location", (0.0, 0.0, 0.0)), "location")
    radius_bottom = _require_number(params.get("radius_bottom"), "radius_bottom", positive=True)
    radius_top = _require_number(params.get("radius_top"), "radius_top", nonnegative=True)
    depth = _require_number(params.get("depth"), "depth", positive=True)
    vertices = _require_integer(params.get("vertices", 48), "vertices", minimum=3)
    if vertices > 256:
        raise CommandError("InvalidParams", "vertices must be at most 256.", 400)
    bevel_width = _require_number(params.get("bevel", 0.0), "bevel", nonnegative=True)
    material_name = params.get("material_name")
    material = None
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name.strip():
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        material = _material(material_name)
    bpy.ops.mesh.primitive_cone_add(
        vertices=vertices,
        radius1=radius_bottom,
        radius2=radius_top,
        depth=depth,
        location=location,
    )
    obj = bpy.context.object
    obj.name = name
    if material is not None:
        obj.data.materials.append(material)
    if bevel_width > 0:
        bevel = obj.modifiers.new("MCP_Taper_Bevel", "BEVEL")
        bevel.width = bevel_width
        bevel.segments = 2
        obj.modifiers.new("MCP_Weighted_Normals", "WEIGHTED_NORMAL")
    bpy.context.view_layer.update()
    return {
        **_object_summary(obj),
        "bounds": _bounds_for(obj),
        "vertices": len(obj.data.vertices),
        "modifiers": [modifier.name for modifier in obj.modifiers],
        "material_name": material.name if material is not None else None,
    }


def create_capsule_segment(params: dict[str, Any]) -> dict[str, Any]:
    """Create a validated capsule body and spherical caps along an axis."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    radius = _require_number(params.get("radius"), "radius", positive=True)
    length = _require_number(params.get("length"), "length", positive=True)
    axis_raw = params.get("axis", "Z")
    if not isinstance(axis_raw, str) or axis_raw.upper() not in {"X", "Y", "Z"}:
        raise CommandError("InvalidParams", "axis must be X, Y, or Z.", 400)
    axis = axis_raw.upper()
    location = _parse_vector3(params.get("location", (0.0, 0.0, 0.0)), "location")
    material_name = params.get("material_name")
    body_material = None
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name.strip():
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        body_material = _material(material_name)
    else:
        body_material = bpy.data.materials.new(f"{name}_Material")
    loc = Vector(location)
    rotation = {
        "X": (0.0, math.radians(90), 0.0),
        "Y": (math.radians(90), 0.0, 0.0),
        "Z": (0.0, 0.0, 0.0),
    }[axis]
    body = _cyl(
        f"{name}.Body",
        loc,
        radius,
        max(0.001, length - 2 * radius),
        body_material,
        48,
        rotation,
    )
    direction = {"X": Vector((1, 0, 0)), "Y": Vector((0, 1, 0)), "Z": Vector((0, 0, 1))}[axis]
    cap_a = _sphere(
        f"{name}.Cap_A",
        loc + direction * (length / 2 - radius),
        radius,
        body_material,
    )
    cap_b = _sphere(
        f"{name}.Cap_B",
        loc - direction * (length / 2 - radius),
        radius,
        body_material,
    )
    bpy.context.view_layer.update()
    return {
        "name": name,
        "parts": [body.name, cap_a.name, cap_b.name],
        "radius": radius,
        "length": length,
        "axis": axis,
        "material_name": body_material.name,
    }


def create_panel_seam(params: dict[str, Any]) -> dict[str, Any]:
    """Create a panel seam strip with seam_width-aware thickness and targets."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    location = _parse_vector3(params.get("location"), "location")
    size = _parse_vector3(params.get("size"), "size")
    if any(abs(component) <= 1e-12 for component in size):
        raise CommandError("InvalidParams", "size components must be non-zero.", 400)
    orientation = _parse_vector3(params.get("orientation", (0.0, 0.0, 0.0)), "orientation")
    seam_width = _require_number(params.get("seam_width", 0.02), "seam_width", positive=True)
    target_name = params.get("target_name")
    target_obj = None
    if target_name is not None:
        if not isinstance(target_name, str) or not target_name.strip():
            raise CommandError("InvalidParams", "target_name must be non-empty.", 400)
        target_obj = _object(target_name)
    material_name = params.get("material_name")
    material = None
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name.strip():
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        material = _material(material_name)
    effective_y = max(0.001, abs(size[1]) + seam_width - 0.02)
    obj = _cube(
        name,
        location,
        (abs(size[0]), effective_y, abs(size[2])),
        material,
        orientation,
    )
    obj["mcp:role"] = "panel_seam"
    if target_obj is not None:
        _parent_keep_world_transform(obj, target_obj)
    bpy.context.view_layer.update()
    return {
        **_object_summary(obj),
        "bounds": _bounds_for(obj),
        "role": "panel_seam",
        "seam_width": seam_width,
        "material_name": material.name if material is not None else None,
        "target_name": target_obj.name if target_obj is not None else None,
    }


def create_ring_joint(params: dict[str, Any]) -> dict[str, Any]:
    """Create a validated torus ring joint with world placement and orientation."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    location = _parse_vector3(params.get("location"), "location")
    orientation = _parse_vector3(params.get("orientation", (0.0, 0.0, 0.0)), "orientation")
    major_radius = _require_number(params.get("major_radius"), "major_radius", positive=True)
    minor_radius = _require_number(params.get("minor_radius"), "minor_radius", positive=True)
    material_name = params.get("material_name")
    material = None
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name.strip():
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        material = _material(material_name)
    else:
        material = bpy.data.materials.new(f"{name}_Material")
    obj = _torus(name, location, major_radius, minor_radius, material, orientation)
    obj["mcp:role"] = "ring_joint"
    bpy.context.view_layer.update()
    return {
        **_object_summary(obj),
        "bounds": _bounds_for(obj),
        "role": "ring_joint",
        "major_radius": major_radius,
        "minor_radius": minor_radius,
        "material_name": material.name,
    }


def create_slot_cut(params: dict[str, Any]) -> dict[str, Any]:
    """Create a rectangular cutter and optionally apply a Boolean cut."""
    target_name = params.get("target")
    if not isinstance(target_name, str) or not target_name.strip():
        raise CommandError("InvalidParams", "target must be a non-empty object name.", 400)
    target = _object(target_name)
    _validate_mesh_target(target, "create_slot_cut")
    name = params.get("name", "Slot_Cutter")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    location = _parse_vector3(params.get("location"), "location")
    size = _parse_vector3(params.get("size"), "size")
    if any(abs(component) <= 1e-12 for component in size):
        raise CommandError("InvalidParams", "size components must be non-zero.", 400)
    apply_value = params.get("apply", True)
    if not isinstance(apply_value, bool):
        raise CommandError("InvalidParams", "apply must be a boolean.", 400)
    keep_cutter = params.get("keep_cutter", False)
    if not isinstance(keep_cutter, bool):
        raise CommandError("InvalidParams", "keep_cutter must be a boolean.", 400)
    if apply_value:
        _raise_if_shared_data(target, "cut a slot in")
    original_materials = list(target.data.materials) if apply_value else []
    cutter_material = bpy.data.materials.new(f"{name}_Material")
    cutter = _cube(name, location, size, cutter_material)
    cutter_name = cutter.name
    cutter.display_type = "WIRE"
    cutter.hide_render = True

    def restore_target_materials() -> None:
        if target.type != "MESH" or target.data is None:
            return
        current_materials = list(target.data.materials)
        remapped_indices: list[int] = []
        for polygon in target.data.polygons:
            current_index = polygon.material_index
            current_material = (
                current_materials[current_index]
                if 0 <= current_index < len(current_materials)
                else None
            )
            target_index = 0
            if current_material is not None:
                for original_index, original_material in enumerate(original_materials):
                    if original_material is current_material:
                        target_index = original_index
                        break
            elif (
                0 <= current_index < len(original_materials)
                and original_materials[current_index] is None
            ):
                target_index = current_index
            remapped_indices.append(target_index if original_materials else 0)
        target.data.materials.clear()
        for original_material in original_materials:
            if original_material is None:
                with contextlib.suppress(Exception):
                    target.data.materials.append(None)
            else:
                target.data.materials.append(original_material)
        for polygon, material_index in zip(
            target.data.polygons, remapped_indices, strict=True
        ):
            polygon.material_index = material_index if original_materials else 0

    def cleanup_cutter_material() -> None:
        if cutter_material is not None and cutter_material.users == 0:
            with contextlib.suppress(Exception):
                bpy.data.materials.remove(cutter_material)

    if not apply_value:
        bpy.context.view_layer.update()
        return {
            "cutter": cutter.name,
            "target": target.name,
            "applied": False,
            "cutter_removed": False,
            "bounds": _bounds_for(cutter),
        }
    before_signature = (
        len(target.data.vertices),
        len(target.data.edges),
        len(target.data.polygons),
        tuple(tuple(round(value, 5) for value in vertex.co) for vertex in target.data.vertices),
        tuple(tuple(polygon.vertices) for polygon in target.data.polygons),
    )
    try:
        result = boolean_operation(
            {
                "target": target.name,
                "cutter": cutter.name,
                "operation": "DIFFERENCE",
                "apply": True,
                "keep_cutter": keep_cutter,
            }
        )
    except Exception:
        if cutter_name in bpy.data.objects:
            cutter_data = cutter.data
            bpy.data.objects.remove(cutter, do_unlink=True)
            if cutter_data is not None and cutter_data.users == 0:
                bpy.data.meshes.remove(cutter_data)
        restore_target_materials()
        cleanup_cutter_material()
        raise
    after_signature = (
        len(target.data.vertices),
        len(target.data.edges),
        len(target.data.polygons),
        tuple(tuple(round(value, 5) for value in vertex.co) for vertex in target.data.vertices),
        tuple(tuple(polygon.vertices) for polygon in target.data.polygons),
    )
    restore_target_materials()
    warnings: list[str] = []
    if after_signature == before_signature:
        warnings.append(
            f"Slot cutter '{cutter_name}' did not touch target '{target.name}'; no geometry was cut."
        )
    if cutter_name not in bpy.data.objects:
        cleanup_cutter_material()
    result["warnings"] = warnings
    return result


def add_screw_array(params: dict[str, Any]) -> dict[str, Any]:
    """Place validated screw/bolt heads and slots at world-space points."""
    name_prefix = params.get("name_prefix", "Screw")
    if not isinstance(name_prefix, str) or not name_prefix.strip():
        raise CommandError("InvalidParams", "name_prefix must be a non-empty string.", 400)
    raw_points = params.get("points")
    if not isinstance(raw_points, list) or not raw_points:
        raise CommandError(
            "InvalidParams",
            "points must be a non-empty list of XYZ coordinates in meters (X/Y/Z, Z up).",
            400,
        )
    points = [_parse_vector3(point, f"points[{index}]") for index, point in enumerate(raw_points)]
    radius = _require_number(params.get("radius", 0.08), "radius", positive=True)
    depth = _require_number(params.get("depth", 0.035), "depth", positive=True)
    material_name = params.get("material_name")
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name.strip():
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        material = _material(material_name)
    else:
        material = bpy.data.materials.new(f"{name_prefix}_Material")
    created = []
    for index, point in enumerate(points, 1):
        head = _cyl(
            f"{name_prefix}_{index:03d}",
            point,
            radius,
            depth,
            material,
            32,
        )
        slot = _cube(
            f"{head.name}_Slot",
            (point[0], point[1], point[2] + depth / 2),
            (radius * 1.3, 0.018, 0.012),
            material,
        )
        created.extend([head.name, slot.name])
    return {
        "created": created,
        "count": len(created),
        "points": len(points),
        "radius": radius,
        "depth": depth,
        "material_name": material.name,
    }


def add_vent_grille(params: dict[str, Any]) -> dict[str, Any]:
    """Create validated repeated vent slats along a world-space axis."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    location = _parse_vector3(params.get("location"), "location")
    slat_count = _require_integer(params.get("slat_count"), "slat_count", minimum=1)
    if slat_count > 200:
        raise CommandError("InvalidParams", "slat_count must be at most 200.", 400)
    slat_size = _parse_vector3(params.get("slat_size"), "slat_size")
    if any(abs(component) <= 1e-12 for component in slat_size):
        raise CommandError("InvalidParams", "slat_size components must be non-zero.", 400)
    spacing = _require_number(params.get("spacing"), "spacing", positive=True)
    axis_raw = params.get("axis", "X")
    if not isinstance(axis_raw, str) or axis_raw.upper() not in {"X", "Y", "Z"}:
        raise CommandError("InvalidParams", "axis must be X, Y, or Z.", 400)
    axis = _axis_index(axis_raw.upper())
    material_name = params.get("material_name")
    if material_name is not None:
        if not isinstance(material_name, str) or not material_name.strip():
            raise CommandError("InvalidParams", "material_name must be non-empty.", 400)
        material = _material(material_name)
    else:
        material = bpy.data.materials.new(f"{name}_Material")
    base = Vector(location)
    created = []
    start = -((slat_count - 1) * spacing) / 2
    for index in range(slat_count):
        loc = base.copy()
        loc[axis] += start + index * spacing
        obj = _cube(
            f"{name}_Slat_{index + 1:03d}",
            loc,
            slat_size,
            material,
        )
        created.append(obj.name)
    return {
        "created": created,
        "count": len(created),
        "axis": axis_raw.upper(),
        "spacing": spacing,
        "slat_size": list(slat_size),
        "material_name": material.name,
    }


def apply_weighted_normals(params: dict[str, Any]) -> dict[str, Any]:
    """Add validated weighted_normal modifiers without changing base geometry."""
    raw_objects = params.get("objects")
    if not isinstance(raw_objects, list) or not raw_objects:
        raise CommandError(
            "InvalidParams",
            "objects must be a non-empty list of mesh object names.",
            400,
        )
    if any(not isinstance(name, str) or not name.strip() for name in raw_objects):
        raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
    if len(set(raw_objects)) != len(raw_objects):
        raise CommandError("InvalidParams", "objects must not contain duplicates.", 400)
    keep_sharp = params.get("keep_sharp", True)
    if not isinstance(keep_sharp, bool):
        raise CommandError("InvalidParams", "keep_sharp must be a boolean.", 400)
    weight = _require_integer(params.get("weight", 50), "weight", minimum=1)
    if weight > 100:
        raise CommandError("InvalidParams", "weight must be between 1 and 100.", 400)
    objects = [_object(name) for name in raw_objects]
    for obj in objects:
        _validate_mesh_target(obj, "apply_weighted_normals")
    updated = []
    for obj in objects:
        modifier = obj.modifiers.new("MCP_Weighted_Normals", "WEIGHTED_NORMAL")
        modifier.keep_sharp = keep_sharp
        modifier.weight = weight
        updated.append(
            {
                "name": obj.name,
                "modifier": modifier.name,
                "type": modifier.type,
                "keep_sharp": modifier.keep_sharp,
                "weight": modifier.weight,
            }
        )
    return {"objects": updated, "count": len(updated)}


def add_support_loops(params: dict[str, Any]) -> dict[str, Any]:
    """Add or apply a bevel modifier as a support-loop equivalent."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    width = _require_number(params.get("width"), "width", positive=True)
    segments = _require_integer(params.get("segments", 1), "segments", minimum=1)
    if segments > 8:
        raise CommandError("InvalidParams", "segments must be between 1 and 8.", 400)
    apply_value = params.get("apply", False)
    if not isinstance(apply_value, bool):
        raise CommandError("InvalidParams", "apply must be a boolean.", 400)
    return bevel_edges(
        {
            "object_name": object_name,
            "width": width,
            "segments": segments,
            "apply": apply_value,
            "modifier_name": "MCP_Support_Loops",
        }
    )


















def _begin_material_rebuild(
    name: str, tool_key: str
) -> tuple[Any, Any, Any, list[str], list[str]]:
    """Reuse/create a material, clear nodes and collect user-node warnings."""
    existing = bpy.data.materials.get(name)
    user_nodes = _material_user_nodes(existing, tool_key) if existing is not None else []
    warnings = _user_node_warning_messages(user_nodes)
    material = existing or bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    return material, nodes, links, warnings, user_nodes


def _material_finish_response(
    response: dict[str, Any],
    material: Any,
    warnings: list[str] | None = None,
    user_nodes: list[str] | None = None,
) -> dict[str, Any]:
    """Attach shared-material usage details and optional rebuild warnings."""
    response.update(_material_usage_fields(material))
    if warnings is not None:
        response["warnings"] = warnings
        response["removed_user_nodes"] = user_nodes or []
    return response


_PBR_TEXTURE_KEYS = {
    "base_color",
    "basecolor",
    "albedo",
    "diffuse",
    "diffuse_map",
    "color",
    "normal",
    "normal_map",
    "normalmap",
    "roughness",
    "roughness_map",
    "metallic",
    "metallic_map",
    "metalness",
    "emission",
    "emission_map",
    "emission_color",
    "displacement",
    "displacement_map",
    "height",
    "height_map",
    "alpha",
    "alpha_map",
    "opacity",
    "opacity_map",
}
_PBR_TEXTURE_CANONICAL = {
    "base_color": "base_color",
    "basecolor": "base_color",
    "albedo": "base_color",
    "diffuse": "base_color",
    "diffuse_map": "base_color",
    "color": "base_color",
    "normal": "normal",
    "normal_map": "normal",
    "normalmap": "normal",
    "roughness": "roughness",
    "roughness_map": "roughness",
    "metallic": "metallic",
    "metallic_map": "metallic",
    "metalness": "metallic",
    "emission": "emission",
    "emission_map": "emission",
    "emission_color": "emission",
    "displacement": "displacement",
    "displacement_map": "displacement",
    "height": "displacement",
    "height_map": "displacement",
    "alpha": "alpha",
    "alpha_map": "alpha",
    "opacity": "alpha",
    "opacity_map": "alpha",
}


def _validate_pbr_texture_paths(raw: Any) -> dict[str, str]:
    """Validate texture_paths keys and existing files before touching the material."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise CommandError("InvalidParams", "texture_paths must be an object/dict.", 400)
    valid_list = sorted(_PBR_TEXTURE_KEYS)
    result: dict[str, str] = {}
    for key, path in raw.items():
        normalized = str(key).strip().lower().replace(" ", "_").replace("-", "_")
        if normalized not in _PBR_TEXTURE_KEYS:
            raise CommandError(
                "InvalidParams",
                f"Unknown texture_paths key '{key}'. Valid keys include base_color, diffuse, "
                f"albedo, normal, normal_map, roughness, metallic, emission, displacement, "
                f"height, alpha and opacity (plus *_map aliases): {valid_list}.",
                400,
            )
        canonical = _PBR_TEXTURE_CANONICAL[normalized]
        _require_existing_file(path, f"{canonical} texture")
        result[canonical] = str(path)
    return result


def _pbr_channel_images(
    loaded_images: dict[str, Any], colorspace_map: dict[str, str]
) -> dict[str, Any]:
    """Give channels sharing one image distinct datablocks when colorspaces differ."""
    groups: dict[int, list[str]] = {}
    for key, image in loaded_images.items():
        groups.setdefault(image.as_pointer(), []).append(key)
    channel_images: dict[str, Any] = {}
    for keys in groups.values():
        base_image = loaded_images[keys[0]]
        distinct = {colorspace_map[key] for key in keys}
        if len(distinct) == 1:
            only = next(iter(distinct))
            base_image.colorspace_settings.name = only
            for key in keys:
                channel_images[key] = base_image
            continue
        preferred = "sRGB" if "sRGB" in distinct else sorted(distinct)[0]
        base_image.colorspace_settings.name = preferred
        candidates = {preferred: base_image}
        for colorspace in sorted(distinct - {preferred}):
            suffix = colorspace.replace(" ", "_").replace("-", "_")
            copy_name = f"{base_image.name}__{suffix}"
            copy = bpy.data.images.get(copy_name)
            if copy is None:
                copy = base_image.copy()
                copy.name = copy_name
            copy.colorspace_settings.name = colorspace
            candidates[colorspace] = copy
        for key in keys:
            channel_images[key] = candidates[colorspace_map[key]]
    return channel_images


def _material_image_texture(
    nodes: Any,
    links: Any,
    node_name: str,
    image: Any,
    colorspace: str,
) -> Any:
    """Create a deterministic image texture node with validated colorspace."""
    texture = nodes.new("ShaderNodeTexImage")
    texture.name = node_name
    texture.image = image
    texture.image.colorspace_settings.name = colorspace
    return texture


def _write_principled_value(bsdf: Any, socket_name: str, value: Any) -> None:
    """Set a Principled input only when present in this Blender version."""
    if socket_name in bsdf.inputs:
        bsdf.inputs[socket_name].default_value = value


def create_pbr_material(params: dict[str, Any]) -> dict[str, Any]:
    """Create/update an idempotent PBR material with validated channel maps."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    base_rgba, has_alpha = _parse_color(params.get("base_color", "#ffffff"))
    alpha = (
        _require_number(params["alpha"], "alpha", minimum=0.0, maximum=1.0)
        if "alpha" in params and params["alpha"] is not None
        else (base_rgba[3] if has_alpha else 1.0)
    )
    metallic = _require_number(params.get("metallic", 0.0), "metallic", minimum=0.0, maximum=1.0)
    roughness = _require_number(params.get("roughness", 0.5), "roughness", minimum=0.0, maximum=1.0)
    specular = _require_number(params.get("specular", 0.5), "specular", minimum=0.0, maximum=1.0)
    normal_strength = _require_number(
        params.get("normal_strength", 1.0), "normal_strength", minimum=0.0
    )
    paths = _validate_pbr_texture_paths(params.get("texture_paths", {}))
    loaded_images: dict[str, Any] = {}
    for key, path in paths.items():
        loaded_images[key] = _load_image_checked(path, f"{key} texture")
    rgba = (base_rgba[0], base_rgba[1], base_rgba[2], alpha)
    tool_key = "mcp_tool_nodes_create_pbr_material"
    material, nodes, links, warnings, user_nodes = _begin_material_rebuild(name, tool_key)
    material.diffuse_color = rgba
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Material Output"
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.name = "Principled BSDF"
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    _write_principled_value(bsdf, "Base Color", rgba)
    _write_principled_value(bsdf, "Metallic", metallic)
    _write_principled_value(bsdf, "Roughness", roughness)
    _write_principled_value(bsdf, "Alpha", alpha)
    _write_principled_value(bsdf, "Specular IOR Level", specular)
    _write_principled_value(bsdf, "Specular", specular)
    created_nodes: dict[str, str] = {}
    colorspace_map = {
        "base_color": "sRGB",
        "normal": "Non-Color",
        "roughness": "Non-Color",
        "metallic": "Non-Color",
        "emission": "sRGB",
        "displacement": "Non-Color",
        "alpha": "Non-Color",
    }
    channel_images = _pbr_channel_images(loaded_images, colorspace_map)
    for key in (
        "base_color",
        "roughness",
        "metallic",
        "emission",
        "displacement",
        "alpha",
        "normal",
    ):
        if key not in loaded_images:
            continue
        texture = _material_image_texture(
            nodes,
            links,
            f"{key.replace('_', ' ').title()} Texture",
            channel_images[key],
            colorspace_map[key],
        )
        created_nodes[key] = texture.name
        if key == "normal":
            normal_node = nodes.new("ShaderNodeNormalMap")
            normal_node.name = "Normal Map"
            normal_node.inputs["Strength"].default_value = normal_strength
            links.new(texture.outputs["Color"], normal_node.inputs["Color"])
            if "Normal" in bsdf.inputs:
                links.new(normal_node.outputs["Normal"], bsdf.inputs["Normal"])
        elif key == "displacement":
            displacement_node = nodes.new("ShaderNodeDisplacement")
            displacement_node.name = "Displacement"
            links.new(texture.outputs["Color"], displacement_node.inputs["Height"])
            if "Displacement" in output.inputs:
                links.new(
                    displacement_node.outputs["Displacement"],
                    output.inputs["Displacement"],
                )
        elif key == "emission":
            _write_principled_value(bsdf, "Emission Strength", 1.0)
            if "Emission Color" in bsdf.inputs:
                links.new(texture.outputs["Color"], bsdf.inputs["Emission Color"])
        elif key == "alpha":
            if "Alpha" in bsdf.inputs:
                links.new(texture.outputs["Color"], bsdf.inputs["Alpha"])
        elif key == "base_color":
            links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
        elif key == "roughness":
            links.new(texture.outputs["Color"], bsdf.inputs["Roughness"])
        elif key == "metallic":
            links.new(texture.outputs["Color"], bsdf.inputs["Metallic"])
    _store_tool_nodes(material, tool_key)
    response: dict[str, Any] = {
        "name": material.name,
        "material_name": material.name,
        "base_color": list(rgba),
        "metallic": metallic,
        "roughness": roughness,
        "specular": specular,
        "alpha": alpha,
        "normal_strength": normal_strength,
        "texture_paths": paths,
        "texture_nodes": created_nodes,
        "nodes": [node.name for node in nodes],
        "node_count": len(nodes),
    }
    return _material_finish_response(response, material, warnings, user_nodes)


def create_toon_material(params: dict[str, Any]) -> dict[str, Any]:
    """Create/update a toon material with a real stepped ColorRamp."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    base_rgba, _ = _parse_color(params["base_color"])
    shadow_raw = params.get("shadow_color")
    if shadow_raw is None:
        shadow_rgba = (
            base_rgba[0] * 0.25,
            base_rgba[1] * 0.25,
            base_rgba[2] * 0.25,
            1.0,
        )
    else:
        shadow_rgba, _ = _parse_color(shadow_raw)
    levels = _require_integer(params.get("levels", 3), "levels", minimum=2)
    if levels > 8:
        raise CommandError("InvalidParams", "levels must be between 2 and 8.", 400)
    roughness = _require_number(
        params.get("roughness", 0.55), "roughness", minimum=0.0, maximum=1.0
    )
    tool_key = "mcp_tool_nodes_create_toon_material"
    material, nodes, links, warnings, user_nodes = _begin_material_rebuild(name, tool_key)
    material.diffuse_color = base_rgba
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Material Output"
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.name = "Principled BSDF"
    diffuse = nodes.new("ShaderNodeBsdfDiffuse")
    diffuse.name = "Toon Diffuse"
    shader_to_rgb = nodes.new("ShaderNodeShaderToRGB")
    shader_to_rgb.name = "Toon ShaderToRGB"
    ramp_node = nodes.new("ShaderNodeValToRGB")
    ramp_node.name = "Toon Ramp"
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    links.new(diffuse.outputs["BSDF"], shader_to_rgb.inputs["Shader"])
    links.new(shader_to_rgb.outputs["Color"], ramp_node.inputs["Fac"])
    links.new(ramp_node.outputs["Color"], bsdf.inputs["Base Color"])
    _write_principled_value(bsdf, "Roughness", roughness)
    ramp = ramp_node.color_ramp
    ramp.interpolation = "CONSTANT"
    while len(ramp.elements) > 2:
        ramp.elements.remove(ramp.elements[-1])
    positions = [index / (levels - 1) for index in range(levels)]
    while len(ramp.elements) < levels:
        ramp.elements.new(positions[len(ramp.elements)])
    for index, element in enumerate(ramp.elements):
        t = index / (levels - 1)
        element.position = positions[index]
        element.color = (
            shadow_rgba[0] + (base_rgba[0] - shadow_rgba[0]) * t,
            shadow_rgba[1] + (base_rgba[1] - shadow_rgba[1]) * t,
            shadow_rgba[2] + (base_rgba[2] - shadow_rgba[2]) * t,
            1.0,
        )
    material["mcp:material_style"] = "toon"
    material["mcp:toon_levels"] = levels
    material["mcp:shadow_color"] = json.dumps(list(shadow_rgba))
    _store_tool_nodes(material, tool_key)
    response: dict[str, Any] = {
        "name": material.name,
        "material_name": material.name,
        "style": "toon",
        "base_color": list(base_rgba),
        "shadow_color": list(shadow_rgba),
        "levels": levels,
        "ramp_steps": len(ramp.elements),
        "roughness": roughness,
        "nodes": [node.name for node in nodes],
        "node_count": len(nodes),
    }
    return _material_finish_response(response, material, warnings, user_nodes)


def create_procedural_material(params: dict[str, Any]) -> dict[str, Any]:
    """Create/update a procedural material; each pattern builds a distinct tree."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    base_rgba, _ = _parse_color(params["base_color"])
    secondary_raw = params.get("secondary_color")
    if secondary_raw is None:
        secondary_rgba = (
            base_rgba[0] * 0.25,
            base_rgba[1] * 0.25,
            base_rgba[2] * 0.25,
            1.0,
        )
    else:
        secondary_rgba, _ = _parse_color(secondary_raw)
    pattern = params.get("pattern", "noise")
    valid_patterns = ("noise", "marble", "brushed_metal", "concrete", "plastic")
    if not isinstance(pattern, str) or pattern not in valid_patterns:
        raise CommandError(
            "InvalidParams",
            f"pattern must be one of {list(valid_patterns)}; got {pattern!r}.",
            400,
        )
    scale = _require_number(params.get("scale", 18.0), "scale", positive=True)
    strength = _require_number(params.get("strength", 0.25), "strength", minimum=0.0)
    tool_key = "mcp_tool_nodes_create_procedural_material"
    material, nodes, links, warnings, user_nodes = _begin_material_rebuild(name, tool_key)
    material.diffuse_color = base_rgba
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Material Output"
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.name = "Principled BSDF"
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    _write_principled_value(bsdf, "Base Color", base_rgba)
    _write_principled_value(bsdf, "Roughness", 0.65)
    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.name = "Proc Coord"
    mapping = nodes.new("ShaderNodeMapping")
    mapping.name = "Proc Mapping"
    links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])
    if pattern == "brushed_metal":
        mapping.inputs["Scale"].default_value = (scale * 0.05, scale * 4.0, scale * 0.05)
        texture = nodes.new("ShaderNodeTexNoise")
        texture.name = "Proc Brushed Noise"
        _write_principled_value(bsdf, "Metallic", 0.85)
        _write_principled_value(bsdf, "Roughness", 0.3)
    elif pattern == "marble":
        mapping.inputs["Scale"].default_value = (scale, scale, scale)
        texture = nodes.new("ShaderNodeTexWave")
        texture.name = "Proc Marble Wave"
        texture.wave_type = "BANDS"
        texture.bands_direction = "DIAGONAL"
        if "Distortion" in texture.inputs:
            texture.inputs["Distortion"].default_value = 4.0
        _write_principled_value(bsdf, "Roughness", 0.35)
    elif pattern == "concrete":
        mapping.inputs["Scale"].default_value = (scale, scale, scale)
        texture = nodes.new("ShaderNodeTexVoronoi")
        texture.name = "Proc Concrete Voronoi"
        texture.feature = "F1"
        _write_principled_value(bsdf, "Roughness", 0.85)
    elif pattern == "plastic":
        mapping.inputs["Scale"].default_value = (scale, scale, scale)
        texture = nodes.new("ShaderNodeLayerWeight")
        texture.name = "Proc Plastic Fresnel"
        if "Blend" in texture.inputs:
            texture.inputs["Blend"].default_value = 0.35
        _write_principled_value(bsdf, "Roughness", 0.2)
    else:
        mapping.inputs["Scale"].default_value = (scale, scale, scale)
        texture = nodes.new("ShaderNodeTexNoise")
        texture.name = "Proc Noise"
        if "Detail" in texture.inputs:
            texture.inputs["Detail"].default_value = 8.0
        _write_principled_value(bsdf, "Roughness", 0.65)
    if "Vector" in texture.inputs:
        links.new(mapping.outputs["Vector"], texture.inputs["Vector"])
    if pattern == "plastic":
        height_socket = texture.outputs["Facing"]
    elif "Fac" in texture.outputs:
        height_socket = texture.outputs["Fac"]
    else:
        height_socket = texture.outputs["Color"]
    ramp_node = nodes.new("ShaderNodeValToRGB")
    ramp_node.name = "Proc ColorRamp"
    ramp = ramp_node.color_ramp
    ramp.elements[0].position = 0.25
    ramp.elements[0].color = secondary_rgba
    ramp.elements[1].position = 0.75
    ramp.elements[1].color = base_rgba
    links.new(height_socket, ramp_node.inputs["Fac"])
    links.new(ramp_node.outputs["Color"], bsdf.inputs["Base Color"])
    bump = nodes.new("ShaderNodeBump")
    bump.name = "Proc Bump"
    bump.inputs["Strength"].default_value = strength
    links.new(height_socket, bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    material["mcp:procedural_pattern"] = pattern
    material["mcp:procedural_strength"] = strength
    _store_tool_nodes(material, tool_key)
    response: dict[str, Any] = {
        "name": material.name,
        "material_name": material.name,
        "pattern": pattern,
        "scale": scale,
        "strength": strength,
        "base_color": list(base_rgba),
        "secondary_color": list(secondary_rgba),
        "nodes": [node.name for node in nodes],
        "node_count": len(nodes),
    }
    return _material_finish_response(response, material, warnings, user_nodes)


def add_edge_wear(params: dict[str, Any]) -> dict[str, Any]:
    """Add/replace edge-wear nodes without chaining or touching user nodes."""
    material = _material(params["material_name"])
    amount = _require_number(params.get("amount", 0.2), "amount", minimum=0.0, maximum=1.0)
    color_val = params.get("color", "#d8d0b8")
    wear_rgba, _ = _parse_color(color_val)
    bsdf = _principled_node(material)
    if bsdf is None:
        raise CommandError(
            "ShaderNodeError",
            f"Principled BSDF node not found in material '{material.name}'; "
            "add_edge_wear requires a Principled BSDF material.",
            400,
        )
    material.use_nodes = True
    nt = material.node_tree
    nodes = nt.nodes
    links = nt.links
    base_color_input = bsdf.inputs.get("Base Color")
    if base_color_input is None:
        raise CommandError(
            "ShaderNodeError",
            f"Principled BSDF in '{material.name}' has no Base Color input.",
            400,
        )
    old_mix = nodes.get("MCP_Mix")
    source_socket = None
    source_color = tuple(base_color_input.default_value)
    if old_mix is not None and any(
        link.from_node == old_mix and link.to_socket == base_color_input
        for link in links
    ):
        source_color = tuple(old_mix.inputs[6].default_value)
        source_link = next(
            (
                link
                for link in links
                if link.to_node == old_mix and link.to_socket == old_mix.inputs[6]
            ),
            None,
        )
        if source_link is not None:
            source_socket = source_link.from_socket
    else:
        existing_link = next(
            (link for link in links if link.to_socket == base_color_input),
            None,
        )
        if existing_link is not None:
            source_socket = existing_link.from_socket
    for node in list(nodes):
        if node.name in {"MCP_Geometry", "MCP_ColorRamp", "MCP_Mix"}:
            nodes.remove(node)
    for link in list(links):
        if link.to_socket == base_color_input:
            links.remove(link)
    geom = nodes.new("ShaderNodeNewGeometry")
    geom.name = "MCP_Geometry"
    geom.label = "Edge Wear Geometry"
    geom.location = (-600, 300)
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.name = "MCP_ColorRamp"
    ramp.label = "Edge Wear Contrast"
    ramp.location = (-400, 300)
    ramp.color_ramp.elements[0].position = 0.5
    ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    ramp.color_ramp.elements[1].position = max(0.501, min(0.9, 0.5 + (1.0 - amount) * 0.1))
    ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    mix = nodes.new("ShaderNodeMix")
    mix.name = "MCP_Mix"
    mix.label = "Edge Wear Mix"
    mix.data_type = "RGBA"
    mix.location = (-150, 300)
    if source_socket is not None:
        links.new(source_socket, mix.inputs[6])
    else:
        mix.inputs[6].default_value = source_color
    mix.inputs[7].default_value = wear_rgba
    links.new(geom.outputs["Pointiness"], ramp.inputs["Fac"])
    links.new(ramp.outputs["Color"], mix.inputs[0])
    links.new(mix.outputs[2], base_color_input)
    material["mcp:edge_wear_amount"] = amount
    material["mcp:edge_wear_color"] = json.dumps(list(wear_rgba))
    response: dict[str, Any] = {
        "material_name": material.name,
        "edge_wear_amount": amount,
        "edge_wear_color": color_val,
        "edge_wear_rgba": list(wear_rgba),
        "nodes": [geom.name, ramp.name, mix.name],
    }
    response.update(_material_usage_fields(material))
    return response


def _validate_material_assignment_objects(objects_raw: Any) -> list[Any]:
    """Resolve and validate a non-empty list of material-bearing objects."""
    if not isinstance(objects_raw, list | tuple) or not objects_raw:
        raise CommandError(
            "InvalidParams", "objects must be a non-empty list of object names.", 400
        )
    objects: list[Any] = []
    seen: set[str] = set()
    for name in objects_raw:
        if not isinstance(name, str) or not name.strip():
            raise CommandError("InvalidParams", "objects must contain non-empty strings.", 400)
        if name in seen:
            continue
        seen.add(name)
        obj = _object(name)
        data = getattr(obj, "data", None)
        if data is None or not hasattr(data, "materials"):
            raise CommandError(
                "InvalidObjectType",
                f"Object '{obj.name}' ({obj.type}) does not support materials.",
                400,
            )
        objects.append(obj)
    return objects


def _shared_data_names(obj: Any) -> list[str]:
    """Return object names (including obj) sharing the same mesh data-block."""
    data = getattr(obj, "data", None)
    if data is None or obj.type != "MESH":
        return [obj.name]
    return sorted(
        {
            obj.name,
            *(
                other.name
                for other in bpy.data.objects
                if other is not obj
                and other.type == obj.type
                and getattr(other, "data", None) is data
            ),
        }
    )


def assign_material_by_name(params: dict[str, Any]) -> dict[str, Any]:
    """Assign one material to multiple objects atomically and report shared meshes."""
    material = _material(params["material_name"])
    objects = _validate_material_assignment_objects(params.get("objects"))
    entries = []
    all_affected: set[str] = set()
    for obj in objects:
        data = obj.data
        affected = _shared_data_names(obj)
        all_affected.update(affected)
        data.materials.clear()
        data.materials.append(material)
        if obj.type == "MESH":
            for polygon in obj.data.polygons:
                polygon.material_index = 0
        entries.append(
            {
                "name": obj.name,
                "material_index": 0,
                "slots": [{"index": 0, "material": material.name}],
                "assigned_face_count": len(obj.data.polygons)
                if obj.type == "MESH"
                else 0,
                "shared_mesh": len(affected) > 1,
                "affected_objects": affected,
            }
        )
    response: dict[str, Any] = {
        "material_name": material.name,
        "objects": entries,
        "shared_mesh": any(entry["shared_mesh"] for entry in entries),
        "affected_objects": sorted(all_affected),
    }
    if response["shared_mesh"]:
        response["warning"] = (
            f"Assigning material '{material.name}' affects shared mesh data on "
            f"{', '.join(sorted(all_affected))}."
        )
    return response


def create_decal(params: dict[str, Any]) -> dict[str, Any]:
    """Create/update an idempotent image, text or plain decal with world orientation."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    target_name = params.get("target_object")
    target_obj = None
    if target_name is not None:
        if not isinstance(target_name, str) or not target_name.strip():
            raise CommandError("InvalidParams", "target_object must be non-empty.", 400)
        target_obj = _object(target_name)
    image_path = params.get("image_path")
    if image_path is not None and (not isinstance(image_path, str) or not image_path.strip()):
        raise CommandError("InvalidParams", "image_path must be non-empty when provided.", 400)
    text = params.get("text")
    if text is not None and not isinstance(text, str):
        raise CommandError("InvalidParams", "text must be a string when provided.", 400)
    location = _parse_vector3(params.get("location", (0.0, 0.0, 0.0)), "location")
    size_raw = params.get("size", (1.0, 0.35))
    if not isinstance(size_raw, list | tuple) or len(size_raw) != 2:
        raise CommandError("InvalidParams", "size must contain two dimensions (X/Y).", 400)
    size_values = []
    for component in size_raw:
        if isinstance(component, bool) or not isinstance(component, int | float):
            raise CommandError("InvalidParams", "size dimensions must be numbers.", 400)
        number = float(component)
        if not math.isfinite(number) or number <= 0:
            raise CommandError(
                "InvalidParams", "size dimensions must be positive finite numbers.", 400
            )
        size_values.append(number)
    rgba, _ = _parse_color(params.get("color", "#ffffff"))
    loaded_image = _load_image_checked(image_path, "Decal image") if image_path else None
    material_name = f"{name}_Material"
    tool_key = "mcp_tool_nodes_create_decal"
    existing_material = bpy.data.materials.get(material_name)
    user_nodes = _material_user_nodes(existing_material, tool_key) if existing_material else []
    warnings = _user_node_warning_messages(user_nodes)
    material = existing_material or bpy.data.materials.new(material_name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    material.diffuse_color = rgba
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Material Output"
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.name = "Principled BSDF"
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    _write_principled_value(bsdf, "Base Color", rgba)
    if loaded_image is not None:
        texture = _material_image_texture(nodes, links, "Decal Texture", loaded_image, "sRGB")
        links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    _store_tool_nodes(material, tool_key)
    old_obj = bpy.data.objects.get(name)
    reusable = (
        old_obj
        if old_obj is not None
        and old_obj.get("mcp:role") == "decal"
        and (
            (text is not None and old_obj.type == "FONT")
            or (text is None and old_obj.type == "MESH")
        )
        else None
    )
    if old_obj is not None and reusable is None and old_obj.get("mcp:role") == "decal":
        old_data = old_obj.data
        bpy.data.objects.remove(old_obj, do_unlink=True)
        if old_data is not None and old_data.users == 0:
            if isinstance(old_data, bpy.types.Mesh):
                bpy.data.meshes.remove(old_data)
            elif isinstance(old_data, bpy.types.Curve):
                bpy.data.curves.remove(old_data)
    if text is not None:
        if reusable is not None:
            obj = reusable
            curve = obj.data
            curve.body = text
            curve.materials.clear()
            curve.materials.append(material)
            obj.location = location
            obj.rotation_euler = (0.0, 0.0, 0.0)
            obj.scale = (size_values[0], size_values[1], 1.0)
        else:
            curve = bpy.data.curves.new(name, "FONT")
            curve.body = text
            curve.align_x = "CENTER"
            curve.align_y = "CENTER"
            curve.materials.append(material)
            obj = bpy.data.objects.new(name, curve)
            (bpy.context.collection or bpy.context.scene.collection).objects.link(obj)
            obj.location = location
            obj.scale = (size_values[0], size_values[1], 1.0)
    else:
        mesh = bpy.data.meshes.new(f"{name}Mesh")
        half_x = size_values[0] / 2.0
        half_y = size_values[1] / 2.0
        mesh.from_pydata(
            [
                (-half_x, -half_y, 0.0),
                (half_x, -half_y, 0.0),
                (half_x, half_y, 0.0),
                (-half_x, half_y, 0.0),
            ],
            [],
            [(0, 1, 2, 3)],
        )
        mesh.materials.append(material)
        mesh.update()
        if reusable is not None:
            obj = reusable
            old_data = obj.data
            obj.data = mesh
            if (
                old_data is not None
                and old_data.users == 0
                and isinstance(old_data, bpy.types.Mesh)
            ):
                bpy.data.meshes.remove(old_data)
            obj.rotation_euler = (0.0, 0.0, 0.0)
            obj.scale = (1.0, 1.0, 1.0)
            obj.location = location
        else:
            obj = bpy.data.objects.new(name, mesh)
            (bpy.context.collection or bpy.context.scene.collection).objects.link(obj)
            obj.location = location
    if target_obj is not None:
        _parent_keep_world_transform(obj, target_obj)
    obj["mcp:role"] = "decal"
    bpy.context.view_layer.update()
    response: dict[str, Any] = {
        **_object_summary(obj),
        "object_name": obj.name,
        "role": "decal",
        "bounds": _bounds_for(obj),
        "material_name": material.name,
        "size": size_values,
        "image_path": image_path,
        "has_text": text is not None,
        "text": text,
        "node_count": len(nodes),
    }
    response.update(_material_usage_fields(material))
    response["warnings"] = warnings
    response["removed_user_nodes"] = user_nodes
    return response


def _outline_material_for_color(rgba: tuple[float, float, float, float]) -> Any:
    """Reuse/create an outline material dedicated to one linear RGBA color."""
    wanted = json.dumps(list(rgba))
    existing_names = [
        material.name
        for material in bpy.data.materials
        if material.name == "MCP_Outline_Material"
        or material.name.startswith("MCP_Outline_Material.")
    ]
    for material_name in existing_names:
        material = bpy.data.materials.get(material_name)
        if material is None:
            continue
        if material.get("mcp:outline_color") == wanted and all(
            abs(actual - expected) < 1e-4
            for actual, expected in zip(material.diffuse_color, rgba, strict=False)
        ):
            return material
    base_name = "MCP_Outline_Material"
    name = base_name
    suffix = 1
    while bpy.data.materials.get(name) is not None:
        name = f"{base_name}.{suffix:03d}"
        suffix += 1
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    material.diffuse_color = rgba
    bsdf = _principled_node(material)
    if bsdf is not None:
        _write_principled_value(bsdf, "Base Color", rgba)
        _write_principled_value(bsdf, "Roughness", 1.0)
        _write_principled_value(bsdf, "Specular IOR Level", 0.0)
    if hasattr(material, "use_backface_culling"):
        material.use_backface_culling = True
    material["mcp:outline_color"] = wanted
    return material


def add_outline_modifier(params: dict[str, Any]) -> dict[str, Any]:
    """Add/replace an inverted-hull Solidify outline without touching the main material."""
    objects = _validate_material_assignment_objects(params.get("objects"))
    thickness = _require_number(params.get("thickness", 0.025), "thickness", positive=True)
    rgba, _ = _parse_color(params.get("edge_color", "#000000"))
    outline_material = _outline_material_for_color(rgba)
    updated = []
    all_affected: set[str] = set()
    shared_mesh = False
    for obj in objects:
        data = obj.data
        affected = _shared_data_names(obj)
        all_affected.update(affected)
        if len(affected) > 1:
            shared_mesh = True
        existing_slot = next(
            (
                index
                for index, slot in enumerate(data.materials)
                if slot == outline_material
            ),
            None,
        )
        if existing_slot is None:
            data.materials.append(outline_material)
            existing_slot = len(obj.material_slots) - 1
        for modifier in list(obj.modifiers):
            if modifier.name == "MCP_Toon_Outline" or modifier.name.startswith(
                "MCP_Toon_Outline."
            ):
                obj.modifiers.remove(modifier)
        modifier = obj.modifiers.new("MCP_Toon_Outline", "SOLIDIFY")
        modifier.thickness = thickness
        modifier.offset = 1.0
        modifier.use_flip_normals = True
        modifier.material_offset = existing_slot
        if hasattr(modifier, "material_offset_rim"):
            modifier.material_offset_rim = existing_slot
        updated.append(
            {
                "name": obj.name,
                "modifier": modifier.name,
                "material": outline_material.name,
                "material_index": existing_slot,
                "thickness": thickness,
                "shared_mesh": len(affected) > 1,
                "affected_objects": affected,
            }
        )
    response: dict[str, Any] = {
        "objects": updated,
        "material": outline_material.name,
        "edge_color": list(rgba),
        "thickness": thickness,
        "shared_mesh": shared_mesh,
        "affected_objects": sorted(all_affected),
    }
    if shared_mesh:
        response["warning"] = (
            f"Outline material slots affect shared mesh data on "
            f"{', '.join(sorted(all_affected))}; the Solidify modifier is per object."
        )
    return response


def apply_material_variation(params: dict[str, Any]) -> dict[str, Any]:
    """Create/reuse deterministic per-object variations without modifying the source."""
    source = _material(params["source_material"])
    objects = _validate_material_assignment_objects(params.get("objects"))
    prefix = params.get("variation_prefix", "Var")
    if not isinstance(prefix, str) or not prefix.strip():
        raise CommandError("InvalidParams", "variation_prefix must be non-empty.", 400)
    hue_shift = _require_number(params.get("hue_shift", 0.0), "hue_shift")
    roughness_jitter = _require_number(
        params.get("roughness_jitter", 0.05), "roughness_jitter", minimum=0.0, maximum=1.0
    )
    source_bsdf = _principled_node(source)
    source_roughness = (
        float(source_bsdf.inputs["Roughness"].default_value)
        if source_bsdf is not None and "Roughness" in source_bsdf.inputs
        else 0.5
    )
    offsets = (0.6, -0.6, 1.0, -1.0)
    entries = []
    all_affected: set[str] = set()
    shared_mesh = False
    warnings: list[str] = []
    if source_bsdf is None:
        warnings.append(
            f"Source material '{source.name}' has no Principled BSDF; roughness_jitter "
            "could not be applied to shader roughness."
        )
    for index, obj in enumerate(objects, 1):
        material_name = f"{prefix}_{index:03d}_{source.name}"
        existing = bpy.data.materials.get(material_name)
        if existing is None or existing == source:
            material = source.copy()
            material.name = material_name
        else:
            material = existing
            material.use_nodes = source.use_nodes
        source_rgb = list(source.diffuse_color[:3])
        hue, saturation, value = colorsys.rgb_to_hsv(
            source_rgb[0], source_rgb[1], source_rgb[2]
        )
        new_rgb = colorsys.hsv_to_rgb((hue + hue_shift) % 1.0, saturation, value)
        alpha = source.diffuse_color[3]
        new_color = (new_rgb[0], new_rgb[1], new_rgb[2], alpha)
        material.diffuse_color = new_color
        roughness = max(
            0.0,
            min(1.0, source_roughness + roughness_jitter * offsets[(index - 1) % len(offsets)]),
        )
        bsdf = _principled_node(material)
        if bsdf is not None:
            _write_principled_value(bsdf, "Base Color", new_color)
            _write_principled_value(bsdf, "Roughness", roughness)
        material["mcp:variation_source"] = source.name
        material["mcp:variation_index"] = index
        affected = _shared_data_names(obj)
        all_affected.update(affected)
        if len(affected) > 1:
            shared_mesh = True
        obj.data.materials.clear()
        obj.data.materials.append(material)
        if obj.type == "MESH":
            for polygon in obj.data.polygons:
                polygon.material_index = 0
        entries.append(
            {
                "object": obj.name,
                "material": material.name,
                "hue_shift": hue_shift,
                "roughness": roughness,
                "shared_mesh": len(affected) > 1,
                "affected_objects": affected,
            }
        )
    response: dict[str, Any] = {
        "source_material": source.name,
        "objects": entries,
        "shared_mesh": shared_mesh,
        "affected_objects": sorted(all_affected),
        "warnings": warnings,
    }
    if shared_mesh:
        response["warning"] = (
            f"Material variation assignment affects shared mesh data on "
            f"{', '.join(sorted(all_affected))}."
        )
    return response


_QUALITY_ALL_CHECKS = (
    "overlaps",
    "floating",
    "missing_materials",
    "missing_metadata",
    "bad_names",
    "unapplied_scale",
    "high_poly",
    "no_parent",
    "thin_geometry",
)


def _quality_objects(params: dict[str, Any]) -> list[bpy.types.Object]:
    raw = params.get("objects", None)
    if raw is None:
        return [obj for obj in bpy.data.objects if obj.type == "MESH"]
    if not isinstance(raw, list | tuple):
        raise CommandError("InvalidParams", "objects must be a list of object names or null.", 400)
    if not raw:
        raise CommandError(
            "InvalidParams",
            "objects list is empty; omit or pass null to use all mesh objects.",
            400,
        )
    result: list[Any] = []
    seen: set[str] = set()
    for name in raw:
        if not isinstance(name, str) or not name.strip():
            raise CommandError("InvalidParams", "objects entries must be non-empty strings.", 400)
        obj = _object(name)
        if obj.name not in seen:
            seen.add(obj.name)
            result.append(obj)
    return result


def _l11_overlap_pairs(
    objects: list[Any],
    tolerance: float,
    ignore_touching: bool,
    limit: int | None = None,
) -> tuple[list[list[str]], bool]:
    bounds = {obj.name: _l11_world_bounds(obj) for obj in objects}
    overlaps: list[list[str]] = []
    truncated = False
    for index, obj_a in enumerate(objects):
        a = bounds[obj_a.name]
        for obj_b in objects[index + 1:]:
            b = bounds[obj_b.name]
            if ignore_touching:
                overlap = all(
                    a["min"][axis] < b["max"][axis] - tolerance
                    and a["max"][axis] > b["min"][axis] + tolerance
                    for axis in range(3)
                )
            else:
                overlap = all(
                    a["min"][axis] <= b["max"][axis] + tolerance
                    and a["max"][axis] >= b["min"][axis] - tolerance
                    for axis in range(3)
                )
            if not overlap:
                continue
            if limit is not None and len(overlaps) >= limit:
                truncated = True
                return overlaps, truncated
            overlaps.append([obj_a.name, obj_b.name])
    return overlaps, truncated


def detect_overlaps(params: dict[str, Any]) -> dict[str, Any]:
    """Detect world-space bounding-box overlaps (not triangle/mesh intersection)."""
    objects = _quality_objects(params)
    raw_tolerance = params.get("tolerance", 0.001)
    tolerance = 0.001 if raw_tolerance is None else _l11_require_number(
        raw_tolerance, "tolerance", minimum=0.0
    )
    ignore_touching = _l11_optional_bool(params, "ignore_touching", True)
    raw_limit = params.get("limit", 200)
    if raw_limit is None:
        raw_limit = 200
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not 1 <= raw_limit <= 5000:
        raise CommandError("InvalidParams", "limit must be an integer between 1 and 5000.", 400)
    overlaps, truncated = _l11_overlap_pairs(objects, tolerance, ignore_touching, raw_limit)
    return {
        "overlaps": [{"objects": pair} for pair in overlaps],
        "count": len(overlaps),
        "limit": raw_limit,
        "truncated": truncated,
        "tolerance": float(tolerance),
        "ignore_touching": ignore_touching,
        "comparison": (
            "World-space axis-aligned bounding boxes (not mesh/triangle intersection); "
            "box overlap is a conservative broad-phase test."
        ),
        "method": "bounding_boxes_not_mesh_intersection",
    }


def validate_scene_quality(params: dict[str, Any]) -> dict[str, Any]:
    """Run all requested quality checks without changing scene state."""
    raw_checks = params.get("checks", None)
    if raw_checks is None:
        checks = list(_QUALITY_ALL_CHECKS)
    else:
        if not isinstance(raw_checks, list | tuple):
            raise CommandError("InvalidParams", "checks must be a list of check names or null.", 400)
        if not raw_checks:
            raise CommandError(
                "InvalidParams",
                "checks list is empty; omit or pass null to run all checks.",
                400,
            )
        checks = []
        unknown: list[str] = []
        for item in raw_checks:
            if not isinstance(item, str):
                raise CommandError("InvalidParams", "checks entries must be strings.", 400)
            normalized = item.strip().lower()
            if normalized not in _QUALITY_ALL_CHECKS:
                unknown.append(item)
            elif normalized not in checks:
                checks.append(normalized)
        if unknown:
            raise CommandError(
                "InvalidParams",
                f"Unknown quality check(s): {', '.join(unknown)}; valid checks are: "
                f"{', '.join(_QUALITY_ALL_CHECKS)}.",
                400,
            )
    objects = _quality_objects(params)
    raw_ground = params.get("ground_z", 0.0)
    ground_z = 0.0 if raw_ground is None else _l11_require_number(raw_ground, "ground_z")
    raw_tolerance = params.get("tolerance", 0.001)
    tolerance = 0.001 if raw_tolerance is None else _l11_require_number(
        raw_tolerance, "tolerance", minimum=0.0
    )
    raw_max_vertices = params.get("max_vertices", 100000)
    if raw_max_vertices is None:
        raw_max_vertices = 100000
    if (
        isinstance(raw_max_vertices, bool)
        or not isinstance(raw_max_vertices, int)
        or raw_max_vertices < 1
    ):
        raise CommandError("InvalidParams", "max_vertices must be an integer >= 1.", 400)
    bounds_by_name = {obj.name: _l11_world_bounds(obj) for obj in objects}
    issues: list[dict[str, Any]] = []
    if "overlaps" in checks:
        pairs, _truncated = _l11_overlap_pairs(objects, tolerance, True, None)
        for pair in pairs:
            issues.append({"type": "BoundsOverlap", "objects": pair})
    if "floating" in checks:
        for obj in objects:
            bounds = bounds_by_name[obj.name]
            min_z = bounds["min"][2]
            supported = False
            for other in objects:
                if other.name == obj.name:
                    continue
                other_bounds = bounds_by_name[other.name]
                horizontal = all(
                    bounds["min"][axis] < other_bounds["max"][axis] - tolerance
                    and bounds["max"][axis] > other_bounds["min"][axis] + tolerance
                    for axis in (0, 1)
                )
                vertical = abs(min_z - other_bounds["max"][2]) <= tolerance
                if horizontal and vertical:
                    supported = True
                    break
            if min_z > ground_z + tolerance and not supported:
                issues.append({"type": "FloatingObject", "object": obj.name, "min_z": min_z})
    if "missing_materials" in checks:
        for obj in objects:
            if not obj.material_slots or not any(slot.material for slot in obj.material_slots):
                issues.append({"type": "MissingMaterial", "object": obj.name})
    if "missing_metadata" in checks:
        for obj in objects:
            has_metadata = bool(_read_metadata(obj)) or any(
                str(key).startswith("mcp:") for key in obj.keys()
            )
            if not has_metadata:
                issues.append({"type": "MissingMetadata", "object": obj.name})
    if "bad_names" in checks:
        for obj in objects:
            if obj.name.startswith(("Cube", "Cylinder", "Sphere")):
                issues.append({"type": "GenericName", "object": obj.name, "name": obj.name})
    if "unapplied_scale" in checks:
        for obj in objects:
            if any(abs(float(component) - 1.0) > 0.001 for component in obj.scale):
                issues.append({
                    "type": "UnappliedScale",
                    "object": obj.name,
                    "scale": [float(v) for v in obj.scale],
                })
    if "high_poly" in checks:
        for obj in objects:
            data = getattr(obj, "data", None)
            vertices = getattr(data, "vertices", None)
            if vertices is not None and len(vertices) > raw_max_vertices:
                issues.append({
                    "type": "HighPoly",
                    "object": obj.name,
                    "vertices": len(vertices),
                    "max_vertices": raw_max_vertices,
                })
    if "no_parent" in checks:
        for obj in objects:
            if obj.parent is None:
                issues.append({"type": "NoParent", "object": obj.name})
    if "thin_geometry" in checks:
        for obj in objects:
            if obj.type != "MESH":
                continue
            dimensions = bounds_by_name[obj.name]["dimensions"]
            if min(dimensions) <= max(tolerance, 1e-9):
                issues.append({
                    "type": "ThinGeometry",
                    "object": obj.name,
                    "dimensions": [float(v) for v in dimensions],
                })
    return {
        "valid": not issues,
        "issues": issues,
        "checked": len(objects),
        "checks": checks,
        "objects": [obj.name for obj in objects],
    }


def _l11_object_name_list(raw: Any, label: str) -> list[Any]:
    if not isinstance(raw, list | tuple) or not raw:
        raise CommandError("InvalidParams", f"{label} must be a non-empty list of object names.", 400)
    result: list[Any] = []
    for name in raw:
        if not isinstance(name, str) or not name.strip():
            raise CommandError("InvalidParams", f"{label} entries must be non-empty strings.", 400)
        result.append(_object(name))
    return result


def validate_symmetry(params: dict[str, Any]) -> dict[str, Any]:
    """Validate paired world-space bounds across the selected symmetry plane."""
    left_objects = _l11_object_name_list(params.get("left_objects"), "left_objects")
    right_objects = _l11_object_name_list(params.get("right_objects"), "right_objects")
    if len(left_objects) != len(right_objects):
        raise CommandError(
            "InvalidParams",
            f"left_objects and right_objects must have the same length "
            f"({len(left_objects)} != {len(right_objects)}); refusing to ignore extras.",
            400,
        )
    raw_axis = params.get("axis", "X")
    if raw_axis is None:
        raw_axis = "X"
    if not isinstance(raw_axis, str) or raw_axis.upper() not in {"X", "Y", "Z"}:
        raise CommandError("InvalidParams", "axis must be X, Y, or Z.", 400)
    axis = raw_axis.upper()
    raw_tolerance = params.get("tolerance", 0.05)
    tolerance = 0.05 if raw_tolerance is None else _l11_require_number(
        raw_tolerance, "tolerance", minimum=0.0
    )
    axis_index = {"X": 0, "Y": 1, "Z": 2}[axis]
    others = [index for index in range(3) if index != axis_index]
    pairs = []
    issues = []
    for left, right in zip(left_objects, right_objects, strict=True):
        left_bounds = _l11_world_bounds(left)
        right_bounds = _l11_world_bounds(right)
        left_center = left_bounds["center"]
        right_center = right_bounds["center"]
        center_error = abs(float(left_center[axis_index] + right_center[axis_index]))
        other_errors = {
            "XYZ"[index]: abs(float(left_center[index] - right_center[index]))
            for index in others
        }
        dim_error = max(
            abs(float(left_bounds["dimensions"][index]) - float(right_bounds["dimensions"][index]))
            for index in range(3)
        )
        pair = {
            "left": left.name,
            "right": right.name,
            "axis": axis,
            "center_error": center_error,
            "other_axis_center_errors": other_errors,
            "dimension_error": dim_error,
        }
        pairs.append(pair)
        if center_error > tolerance or dim_error > tolerance or any(
            value > tolerance for value in other_errors.values()
        ):
            issues.append(pair)
    return {
        "symmetric": not issues,
        "axis": axis,
        "symmetry_plane": f"{axis}=0",
        "tolerance": float(tolerance),
        "pairs": pairs,
        "issues": issues,
        "checked_pairs": len(pairs),
        "note": (
            f"World-space evaluated bounds compared across plane {axis}=0: "
            f"paired {axis} centers sum to zero, other two center coordinates "
            "must match, and dimensions must match on all three axes."
        ),
    }


def check_scale_consistency(params: dict[str, Any]) -> dict[str, Any]:
    """Check evaluated world dimensions against validated min/max ranges."""
    objects = _quality_objects(params)
    raw_min = params.get("min_dimensions", None)
    raw_max = params.get("max_dimensions", None)
    min_dims = None if raw_min is None else _l11_safe_vector(
        raw_min, "min_dimensions", 3, nonnegative=True
    )
    max_dims = None if raw_max is None else _l11_safe_vector(
        raw_max, "max_dimensions", 3, nonnegative=True
    )
    if min_dims is None and max_dims is None:
        raise CommandError(
            "InvalidParams",
            "Provide min_dimensions, max_dimensions, or both (null counts as omitted).",
            400,
        )
    if min_dims is not None and max_dims is not None:
        for axis in range(3):
            if min_dims[axis] > max_dims[axis]:
                raise CommandError(
                    "InvalidParams",
                    f"min_dimensions[{axis}]={min_dims[axis]} is greater than "
                    f"max_dimensions[{axis}]={max_dims[axis]}.",
                    400,
                )
    issues = []
    measured = []
    for obj in objects:
        bounds = _l11_world_bounds(obj)
        dims = bounds["dimensions"]
        measured.append({"object": obj.name, "dimensions": [float(v) for v in dims]})
        if min_dims is not None and any(dims[idx] < min_dims[idx] for idx in range(3)):
            issues.append({
                "type": "BelowMinDimensions",
                "object": obj.name,
                "dimensions": [float(v) for v in dims],
                "min_dimensions": min_dims,
            })
        if max_dims is not None and any(dims[idx] > max_dims[idx] for idx in range(3)):
            issues.append({
                "type": "AboveMaxDimensions",
                "object": obj.name,
                "dimensions": [float(v) for v in dims],
                "max_dimensions": max_dims,
            })
    return {
        "valid": not issues,
        "issues": issues,
        "objects": [obj.name for obj in objects],
        "measured": measured,
        "min_dimensions": min_dims,
        "max_dimensions": max_dims,
        "bounds_source": "World-space evaluated mesh/modifier bounds",
    }


def generate_quality_report(params: dict[str, Any]) -> dict[str, Any]:
    """Generate a filtered report; each include_* strictly toggles its section."""
    objects = _quality_objects(params)
    include_counts = _l11_optional_bool(params, "include_counts", True)
    include_materials = _l11_optional_bool(params, "include_materials", True)
    include_collections = _l11_optional_bool(params, "include_collections", True)
    include_issues = _l11_optional_bool(params, "include_issues", True)
    report: dict[str, Any] = {"object_count": len(objects)}
    if include_counts:
        type_counts: dict[str, int] = {}
        for obj in objects:
            type_counts[obj.type] = type_counts.get(obj.type, 0) + 1
        report["type_counts"] = type_counts
    if include_materials:
        report["materials"] = sorted({
            slot.material.name
            for obj in objects
            for slot in obj.material_slots
            if slot.material is not None
        })
    if include_collections:
        allowed_names = {obj.name for obj in objects}
        collections = []
        for collection in sorted(bpy.data.collections, key=lambda item: item.name):
            filtered_count = sum(
                1 for item in collection.objects if item.name in allowed_names
            )
            collections.append({
                "name": collection.name,
                "objects": filtered_count,
                "total_objects": len(collection.objects),
            })
        report["collections"] = collections
    if include_issues:
        quality_payload: dict[str, Any] = {}
        if objects:
            quality_payload["objects"] = [obj.name for obj in objects]
        report["quality"] = validate_scene_quality(quality_payload)
    return report


def suggest_model_improvements(params: dict[str, Any]) -> dict[str, Any]:
    """Suggest improvements derived from real quality issues plus target-quality advice."""
    objects = _quality_objects(params)
    raw_target = params.get("target_quality", "production")
    if raw_target is None:
        raw_target = "production"
    if not isinstance(raw_target, str) or raw_target.lower() not in {
        "draft", "clean", "production",
    }:
        raise CommandError("InvalidParams", "target_quality must be draft, clean, or production.", 400)
    target_quality = raw_target.lower()
    quality_payload: dict[str, Any] = {}
    if objects:
        quality_payload["objects"] = [obj.name for obj in objects]
    quality = validate_scene_quality(quality_payload)
    issue_map: dict[str, set[str]] = {}
    for issue in quality["issues"]:
        issue_type = str(issue.get("type", "UnknownIssue"))
        names = issue_map.setdefault(issue_type, set())
        if isinstance(issue.get("object"), str):
            names.add(issue["object"])
        for item in issue.get("objects", []) or []:
            if isinstance(item, str):
                names.add(item)
    advice = {
        "MissingMaterial": "Assign PBR/toon materials to unshaded mesh objects.",
        "UnappliedScale": "Apply transforms or normalize scale before bevel/boolean operations.",
        "BoundsOverlap": "Resolve object bounding-box overlaps with get_bounding_box/align tools.",
        "FloatingObject": "Use snap_to_ground or adjust placement on floating objects.",
        "HighPoly": "Reduce polygon count or use decimate/modifiers on high-poly objects.",
        "GenericName": "Rename generic objects with semantic names.",
        "NoParent": "Parent loose parts under named root objects for easier management.",
        "MissingMetadata": "Attach semantic metadata to objects/collections.",
        "ThinGeometry": "Give thin geometry thickness or confirm planes/cloth are intended.",
    }
    suggestions: list[str] = []
    suggestion_items: list[dict[str, Any]] = []
    for issue_type in sorted(issue_map):
        names = sorted(issue_map[issue_type])
        text = advice.get(issue_type, "Review the detected issue and fix it before finalizing.")
        line = f"Detected issue {issue_type}: {text} Affected: {', '.join(names)}."
        suggestions.append(line)
        suggestion_items.append({
            "kind": "detected_issue",
            "issue_type": issue_type,
            "objects": names,
            "suggestion": line,
        })
    general_by_quality = {
        "draft": [
            "General: Draft target focuses on resolving detected issues; defer finishing polish and production checks.",
        ],
        "clean": [
            "General: Keep names, metadata and collection/root organization consistent for clean handoff.",
            "General: Review materials and UV assignment before moving to production detailing.",
        ],
        "production": [
            "General: Add bevels and weighted normals to hard-surface parts.",
            "General: Organize components under named roots and attach semantic metadata.",
            "General: Render orthographic previews for visual review.",
        ],
    }
    for line in general_by_quality[target_quality]:
        suggestions.append(line)
        suggestion_items.append({
            "kind": "general",
            "issue_type": None,
            "objects": [],
            "suggestion": line,
        })
    return {
        "quality": quality,
        "target_quality": target_quality,
        "detected_issue_types": sorted(issue_map),
        "suggestions": suggestions,
        "suggestion_items": suggestion_items,
    }


def _eevee_engine_id() -> str:
    """Return the EEVEE engine identifier accepted by this Blender version."""
    version = bpy.app.version
    if (4, 2, 0) <= version < (5, 0, 0):
        return "BLENDER_EEVEE_NEXT"
    return "BLENDER_EEVEE"



def _cycles_has_compatible_gpu() -> bool:
    addon = bpy.context.preferences.addons.get("cycles")
    if addon is None:
        return False
    prefs = getattr(addon, "preferences", None)
    if prefs is None:
        return False
    with contextlib.suppress(Exception):
        prefs.refresh_devices()
    for device in getattr(prefs, "devices", []):
        if bool(getattr(device, "use", False)):
            device_type = str(getattr(device, "type", "")).upper()
            if device_type not in {"", "CPU", "NONE"}:
                return True
    return False


def set_render_engine(params: dict[str, Any]) -> dict[str, Any]:
    raw = params.get("engine")
    if not isinstance(raw, str) or not raw.strip():
        raise CommandError("InvalidParams", "engine must be a non-empty string.", 400)
    requested = raw.strip().upper()
    engine_aliases = {
        "CYCLES": "CYCLES",
        "EEVEE": "EEVEE",
        "BLENDER_EEVEE": "EEVEE",
        "BLENDER_EEVEE_NEXT": "EEVEE",
        "WORKBENCH": "WORKBENCH",
        "BLENDER_WORKBENCH": "WORKBENCH",
    }
    if requested not in engine_aliases:
        raise CommandError(
            "InvalidParams",
            f"Unknown engine '{raw}'. Valid engines: {sorted(engine_aliases)}.",
            400,
        )
    canonical = engine_aliases[requested]
    raw_device = params.get("device")
    device = None
    if raw_device is not None:
        if not isinstance(raw_device, str) or raw_device.strip().upper() not in {"CPU", "GPU"}:
            raise CommandError("InvalidParams", "device must be CPU, GPU or null.", 400)
        device = raw_device.strip().upper()
    if device is not None and canonical != "CYCLES":
        raise CommandError(
            "InvalidParams",
            "device is only supported when engine is CYCLES.",
            400,
        )
    scene = bpy.context.scene
    old_engine = scene.render.engine
    old_device = str(getattr(scene.cycles, "device", "CPU")) if hasattr(scene, "cycles") else None
    target_engine = (
        _eevee_engine_id()
        if canonical == "EEVEE"
        else ("BLENDER_WORKBENCH" if canonical == "WORKBENCH" else "CYCLES")
    )
    warning = None
    actual_device = None
    try:
        scene.render.engine = target_engine
        if canonical == "CYCLES" and hasattr(scene, "cycles"):
            if device == "GPU":
                if _cycles_has_compatible_gpu():
                    scene.cycles.device = "GPU"
                    actual_device = "GPU"
                else:
                    scene.cycles.device = "CPU"
                    actual_device = "CPU"
                    warning = (
                        "No compatible Cycles GPU device is available; using CPU instead."
                    )
            elif device == "CPU":
                scene.cycles.device = "CPU"
                actual_device = "CPU"
            else:
                actual_device = str(scene.cycles.device)
    except Exception as exc:
        with contextlib.suppress(Exception):
            scene.render.engine = old_engine
            if old_device is not None:
                scene.cycles.device = old_device
        raise CommandError("InvalidParams", f"Could not set render engine: {exc}", 400) from exc
    return {
        "engine": scene.render.engine,
        "requested_engine": requested,
        "device": actual_device,
        "requested_device": device,
        "warning": warning,
        "warnings": [warning] if warning else [],
    }



def _render_int_value(value: Any, name: str, minimum: int, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise CommandError("InvalidParams", f"{name} must be an integer.", 400)
    if value < minimum or value > maximum:
        raise CommandError(
            "InvalidParams",
            f"{name} must be between {minimum} and {maximum}; got {value}.",
            400,
        )
    return value


def set_render_resolution(params: dict[str, Any]) -> dict[str, Any]:
    width = _render_int_value(params.get("width"), "width", 1, 32768)
    height = _render_int_value(params.get("height"), "height", 1, 32768)
    percentage = _render_int_value(params.get("percentage", 100), "percentage", 1, 100)
    scene = bpy.context.scene
    old = (
        scene.render.resolution_x,
        scene.render.resolution_y,
        scene.render.resolution_percentage,
    )
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = percentage
    effective_x = max(1, int(round(width * percentage / 100)))
    effective_y = max(1, int(round(height * percentage / 100)))
    return {
        "width": scene.render.resolution_x,
        "height": scene.render.resolution_y,
        "percentage": scene.render.resolution_percentage,
        "effective_width": effective_x,
        "effective_height": effective_y,
        "previous": list(old),
    }



def _snapshot_render_output(scene: Any) -> dict[str, Any]:
    """Capture all render output settings so they can be restored exactly."""
    im = scene.render.image_settings
    ffmpeg = getattr(scene.render, "ffmpeg", None)
    return {
        "filepath": scene.render.filepath,
        "media_type": getattr(im, "media_type", None),
        "file_format": im.file_format,
        "color_mode": im.color_mode,
        "color_depth": im.color_depth,
        "compression": getattr(im, "compression", None),
        "quality": getattr(im, "quality", None),
        "ffmpeg_format": getattr(ffmpeg, "format", None),
        "ffmpeg_codec": getattr(ffmpeg, "codec", None),
        "resolution_x": scene.render.resolution_x,
        "resolution_y": scene.render.resolution_y,
        "resolution_percentage": scene.render.resolution_percentage,
    }


def _viewport_preview_percentage(width: int, height: int, percentage: int) -> int:
    """Limit a viewport preview's longest side to MAX_PREVIEW_SIDE pixels."""
    longest = max(int(width), int(height), 1)
    limit = MAX_PREVIEW_SIDE * 100 // longest
    return max(1, min(int(percentage), limit))


def _restore_render_output(scene: Any, snapshot: dict[str, Any]) -> None:
    """Restore output settings: media_type first, then file_format, then the rest."""
    im = scene.render.image_settings
    ffmpeg = getattr(scene.render, "ffmpeg", None)
    media_type = snapshot.get("media_type")
    if media_type is not None and hasattr(im, "media_type"):
        with contextlib.suppress(Exception):
            im.media_type = media_type
    if snapshot.get("file_format") is not None:
        with contextlib.suppress(Exception):
            im.file_format = snapshot["file_format"]
    for key in ("color_mode", "color_depth", "compression", "quality"):
        value = snapshot.get(key)
        if value is not None and hasattr(im, key):
            with contextlib.suppress(Exception):
                setattr(im, key, value)
    if ffmpeg is not None:
        if snapshot.get("ffmpeg_format") is not None:
            with contextlib.suppress(Exception):
                ffmpeg.format = snapshot["ffmpeg_format"]
        if snapshot.get("ffmpeg_codec") is not None:
            with contextlib.suppress(Exception):
                ffmpeg.codec = snapshot["ffmpeg_codec"]
    if snapshot.get("filepath") is not None:
        scene.render.filepath = snapshot["filepath"]
    for key in ("resolution_x", "resolution_y", "resolution_percentage"):
        value = snapshot.get(key)
        if value is not None:
            with contextlib.suppress(Exception):
                setattr(scene.render, key, value)


@contextlib.contextmanager
def _render_output_guard(scene: Any) -> Any:
    """Save render output settings and always restore them on exit."""
    snapshot = _snapshot_render_output(scene)
    try:
        yield snapshot
    finally:
        _restore_render_output(scene, snapshot)


def _blender_valid_output_formats(scene: Any) -> set[str]:
    """Return Blender image formats plus supported video container aliases."""
    image = scene.render.image_settings
    formats: set[str] = set()
    try:
        formats = {
            str(item.identifier)
            for item in image.bl_rna.properties["file_format"].enum_items
        }
    except Exception:
        formats = set()
    formats.update({"MP4", "MOV", "MKV", "AVI"})
    return formats


def _output_container_format(fmt: str) -> str | None:
    return {
        "MP4": "MPEG4",
        "MOV": "QUICKTIME",
        "MKV": "MKV",
        "AVI": "AVI",
    }.get(fmt)


def _default_output_mode_depth(fmt: str) -> tuple[str, str]:
    upper = fmt.upper()
    if upper in {"MP4", "MOV", "MKV", "AVI", "FFMPEG", "JPEG"}:
        return "RGB", "8"
    if upper in {"OPEN_EXR", "OPEN_EXR_MULTILAYER"}:
        return "RGBA", "32"
    if upper == "HDR":
        return "RGB", "32"
    return "RGBA", "8"


def _image_extension_to_format(ext: str) -> str | None:
    return {
        ".png": "PNG",
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".exr": "OPEN_EXR",
        ".tif": "TIFF",
        ".tiff": "TIFF",
        ".bmp": "BMP",
        ".tga": "TARGA",
        ".webp": "WEBP",
        ".avif": "AVIF",
        ".hdr": "HDR",
        ".dpx": "DPX",
        ".cin": "CINEON",
        ".jp2": "JPEG2000",
        ".j2k": "JPEG2000",
    }.get(ext.lower())


def _scene_format_extension(scene: Any, fmt: str) -> str:
    extension = ""
    try:
        extension = str(scene.render.file_extension or "")
    except Exception:
        extension = ""
    if not extension:
        extension = {
            "PNG": ".png",
            "JPEG": ".jpg",
            "OPEN_EXR": ".exr",
            "TIFF": ".tif",
            "BMP": ".bmp",
            "TARGA": ".tga",
            "WEBP": ".webp",
            "AVIF": ".avif",
            "HDR": ".hdr",
        }.get(fmt.upper(), "." + fmt.lower())
    if not extension.startswith("."):
        extension = "." + extension
    return extension


def _configure_still_output_format(scene: Any, fmt: str) -> tuple[str, str]:
    """Configure a compatible still-image format for render_image."""
    image = scene.render.image_settings
    media_type = "MULTI_LAYER_IMAGE" if fmt == "OPEN_EXR_MULTILAYER" else "IMAGE"
    if hasattr(image, "media_type"):
        image.media_type = media_type
    try:
        image.file_format = fmt
    except Exception as exc:
        raise CommandError(
            "InvalidParams",
            f"Output format '{fmt}' is not supported for still images: {exc}",
            400,
        ) from exc
    default_mode, default_depth = _default_output_mode_depth(fmt)
    candidates = [
        (image.color_mode, image.color_depth),
        (default_mode, default_depth),
        ("RGBA", "8"),
        ("RGB", "8"),
        ("RGBA", "16"),
        ("RGBA", "32"),
        ("RGB", "32"),
        ("BW", "8"),
    ]
    for mode, depth in candidates:
        try:
            image.color_mode = mode
            image.color_depth = depth
            if image.color_mode == mode and image.color_depth == depth:
                return mode, depth
        except Exception:
            continue
    raise CommandError(
        "InvalidParams",
        f"Could not choose compatible color_mode/color_depth for format '{fmt}'.",
        400,
    )


def set_render_output(params: dict[str, Any]) -> dict[str, Any]:
    output_path = params.get("output_path")
    if not isinstance(output_path, str) or not output_path.strip():
        raise CommandError("InvalidParams", "output_path must be a non-empty string.", 400)
    raw_format = params.get("file_format", "PNG")
    if not isinstance(raw_format, str):
        raise CommandError("InvalidParams", "file_format must be a string.", 400)
    scene = bpy.context.scene
    fmt = raw_format.upper()
    valid_formats = _blender_valid_output_formats(scene)
    if fmt not in valid_formats:
        raise CommandError(
            "InvalidParams",
            f"Invalid file_format '{raw_format}'. Valid formats: {sorted(valid_formats)}.",
            400,
        )
    explicit_mode = None
    if "color_mode" in params and params.get("color_mode") is not None:
        raw_mode = params.get("color_mode")
        if not isinstance(raw_mode, str):
            raise CommandError("InvalidParams", "color_mode must be a string.", 400)
        explicit_mode = raw_mode.upper()
        if explicit_mode not in {"BW", "RGB", "RGBA"}:
            raise CommandError("InvalidParams", "color_mode must be BW, RGB or RGBA.", 400)
    explicit_depth = None
    if "color_depth" in params and params.get("color_depth") is not None:
        raw_depth = params.get("color_depth")
        if isinstance(raw_depth, int) and not isinstance(raw_depth, bool):
            raw_depth = str(raw_depth)
        if not isinstance(raw_depth, str) or raw_depth not in {"8", "10", "12", "16", "32"}:
            raise CommandError(
                "InvalidParams", "color_depth must be one of 8, 10, 12, 16, 32.", 400
            )
        explicit_depth = raw_depth
    compression = params.get("compression")
    if compression is not None:
        if not isinstance(compression, int) or isinstance(compression, bool):
            raise CommandError("InvalidParams", "compression must be an integer 0..100.", 400)
        if compression < 0 or compression > 100:
            raise CommandError("InvalidParams", "compression must be between 0 and 100.", 400)
    media_override = params.get("media_type")
    if media_override is not None and not isinstance(media_override, str):
        raise CommandError("InvalidParams", "media_type must be a string when provided.", 400)
    ffmpeg_format_override = params.get("ffmpeg_format")
    ffmpeg_codec_override = params.get("ffmpeg_codec")
    for key, override in (
        ("ffmpeg_format", ffmpeg_format_override),
        ("ffmpeg_codec", ffmpeg_codec_override),
    ):
        if override is not None and not isinstance(override, str):
            raise CommandError("InvalidParams", f"{key} must be a string when provided.", 400)
    image = scene.render.image_settings
    snapshot = _snapshot_render_output(scene)
    video = (
        media_override == "VIDEO"
        if media_override is not None
        else fmt in {"MP4", "MOV", "MKV", "AVI", "FFMPEG"}
    )
    default_mode, default_depth = _default_output_mode_depth(fmt)
    if explicit_mode is not None:
        modes = [explicit_mode]
    else:
        modes = []
        for candidate in (default_mode, "RGBA", "RGB", "BW"):
            if candidate not in modes:
                modes.append(candidate)
    if explicit_depth is not None:
        depths = [explicit_depth]
    else:
        depths = []
        for candidate in (default_depth, "8", "16", "32", "10", "12"):
            if candidate not in depths:
                depths.append(candidate)
    chosen: tuple[str, str] | None = None
    last_exc: Exception | None = None
    for mode in modes:
        if chosen is not None:
            break
        for depth in depths:
            _restore_render_output(scene, snapshot)
            try:
                if video:
                    if hasattr(image, "media_type"):
                        image.media_type = media_override or "VIDEO"
                    image.file_format = "FFMPEG"
                    container = ffmpeg_format_override or _output_container_format(fmt)
                    if container is not None:
                        scene.render.ffmpeg.format = container
                else:
                    media_type = media_override or (
                        "MULTI_LAYER_IMAGE"
                        if fmt == "OPEN_EXR_MULTILAYER"
                        else "IMAGE"
                    )
                    if hasattr(image, "media_type"):
                        image.media_type = media_type
                    image.file_format = fmt
                if ffmpeg_format_override is not None and hasattr(scene.render, "ffmpeg"):
                    scene.render.ffmpeg.format = ffmpeg_format_override
                if ffmpeg_codec_override is not None and hasattr(scene.render, "ffmpeg"):
                    scene.render.ffmpeg.codec = ffmpeg_codec_override
                image.color_mode = mode
                image.color_depth = depth
                if compression is not None and hasattr(image, "compression"):
                    image.compression = compression
                expected_format = "FFMPEG" if video else fmt
                if image.file_format != expected_format:
                    raise ValueError(f"format clamped to {image.file_format}")
                if image.color_mode != mode:
                    raise ValueError(f"color_mode clamped to {image.color_mode}")
                if image.color_depth != depth:
                    raise ValueError(f"color_depth clamped to {image.color_depth}")
                if (
                    compression is not None
                    and hasattr(image, "compression")
                    and image.compression != compression
                ):
                    raise ValueError(f"compression clamped to {image.compression}")
                chosen = (mode, depth)
                break
            except Exception as exc:
                last_exc = exc
    if chosen is None:
        _restore_render_output(scene, snapshot)
        valid_hint = (
            "Choose compatible fields explicitly, for example PNG RGBA 8/16, JPEG RGB 8, "
            "OPEN_EXR RGBA 16/32, WEBP RGBA 8, MP4/MOV/MKV/AVI RGB 8, or omit "
            "color_mode/color_depth to let the handler choose defaults."
        )
        raise CommandError(
            "InvalidParams",
            f"Incompatible render output settings for format '{fmt}': {last_exc}. {valid_hint}",
            400,
        ) from last_exc
    parent = os.path.dirname(os.path.abspath(output_path))
    directory_created = False
    try:
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
            directory_created = True
        scene.render.filepath = output_path
    except Exception as exc:
        _restore_render_output(scene, snapshot)
        raise CommandError(
            "DirectoryCreationError",
            f"Could not create or use output directory '{parent}': {exc}. "
            "No render settings were changed.",
            500,
        ) from exc
    response: dict[str, Any] = {
        "output_path": output_path,
        "filepath": scene.render.filepath,
        "file_format": image.file_format,
        "requested_file_format": fmt,
        "media_type": getattr(image, "media_type", None),
        "color_mode": image.color_mode,
        "color_depth": image.color_depth,
        "compression": getattr(image, "compression", None),
        "directory_created": directory_created,
        "valid_formats": sorted(valid_formats),
    }
    if video:
        response["ffmpeg_format"] = scene.render.ffmpeg.format
        response["ffmpeg_codec"] = scene.render.ffmpeg.codec
    return response



def set_cycles_samples(params: dict[str, Any]) -> dict[str, Any]:
    render_samples = _render_int_value(params.get("render_samples"), "render_samples", 1, 100000)
    viewport_samples = None
    if params.get("viewport_samples") is not None:
        viewport_samples = _render_int_value(
            params.get("viewport_samples"), "viewport_samples", 1, 100000
        )
    use_denoising = params.get("use_denoising")
    if use_denoising is not None and not isinstance(use_denoising, bool):
        raise CommandError("InvalidParams", "use_denoising must be boolean or null.", 400)
    scene = bpy.context.scene
    cycles = getattr(scene, "cycles", None)
    if cycles is None:
        raise CommandError("CyclesUnavailable", "Scene has no Cycles settings.", 400)
    cycles.samples = render_samples
    if viewport_samples is not None:
        cycles.preview_samples = viewport_samples
    if use_denoising is not None:
        cycles.use_denoising = use_denoising
    return {
        "render_samples": int(cycles.samples),
        "viewport_samples": int(cycles.preview_samples),
        "use_denoising": bool(cycles.use_denoising),
    }



def set_eevee_settings(params: dict[str, Any]) -> dict[str, Any]:
    scene = bpy.context.scene
    eevee = scene.eevee
    named: dict[str, bool | None] = {}
    for key in ("ambient_occlusion", "bloom", "shadows", "screen_space_reflections"):
        raw = params.get(key)
        if raw is not None and not isinstance(raw, bool):
            raise CommandError("InvalidParams", f"{key} must be boolean or null.", 400)
        named[key] = raw
    raw_settings = params.get("settings", {})
    if not isinstance(raw_settings, dict):
        raise CommandError("InvalidParams", "settings must be an object/dict.", 400)
    rna_props = eevee.bl_rna.properties
    converted_settings: dict[str, Any] = {}
    for key, value in raw_settings.items():
        if not isinstance(key, str) or not key or not key.isidentifier() or key.startswith("_"):
            raise CommandError("InvalidParams", f"Invalid EEVEE setting name {key!r}.", 400)
        prop = rna_props.get(key)
        if prop is None or prop.is_readonly:
            valid = sorted(
                p.identifier
                for p in rna_props
                if p.identifier != "rna_type" and not p.is_readonly
            )
            raise CommandError(
                "InvalidParams",
                f"Unknown or read-only EEVEE setting '{key}'. Valid settings include: "
                f"{valid[:30]}.",
                400,
            )
        converted_settings[key] = _validate_rna_value(prop, value, "EEVEE", key)
    applied: dict[str, Any] = {}
    unsupported: dict[str, str] = {}
    mapped: dict[str, str] = {}
    changes: dict[str, Any] = {}
    if named["ambient_occlusion"] is not None:
        attr = next(
            (name for name in ("use_gtao", "use_ambient_occlusion") if hasattr(eevee, name)),
            None,
        )
        if attr is None:
            unsupported["ambient_occlusion"] = (
                "Not available in this Blender version (EEVEE Next has no use_gtao/"
                "use_ambient_occlusion property)."
            )
        else:
            changes[attr] = named["ambient_occlusion"]
            applied["ambient_occlusion"] = named["ambient_occlusion"]
    if named["bloom"] is not None:
        if hasattr(eevee, "use_bloom"):
            changes["use_bloom"] = named["bloom"]
            applied["bloom"] = named["bloom"]
        else:
            unsupported["bloom"] = (
                "Not available in this Blender version (EEVEE Next has no native bloom; "
                "use set_renderer_effects compositor bloom)."
            )
    if named["shadows"] is not None:
        if hasattr(eevee, "use_shadows"):
            changes["use_shadows"] = named["shadows"]
            applied["shadows"] = named["shadows"]
        else:
            unsupported["shadows"] = "Not available in this Blender version."
    if named["screen_space_reflections"] is not None:
        if hasattr(eevee, "use_ssr"):
            changes["use_ssr"] = named["screen_space_reflections"]
            applied["screen_space_reflections"] = named["screen_space_reflections"]
        elif hasattr(eevee, "use_raytracing"):
            changes["use_raytracing"] = named["screen_space_reflections"]
            applied["screen_space_reflections"] = named["screen_space_reflections"]
            mapped["screen_space_reflections"] = "use_raytracing"
        else:
            unsupported["screen_space_reflections"] = (
                "Not available in this Blender version (no use_ssr or use_raytracing)."
            )
    for key, value in converted_settings.items():
        changes[key] = value
    old_values: dict[str, Any] = {}
    try:
        for attr, value in changes.items():
            if attr not in old_values:
                old_values[attr] = getattr(eevee, attr)
            setattr(eevee, attr, value)
    except Exception as exc:
        for attr, value in old_values.items():
            with contextlib.suppress(Exception):
                setattr(eevee, attr, value)
        raise CommandError(
            "InvalidParams", f"Could not apply EEVEE settings atomically: {exc}", 400
        ) from exc
    response: dict[str, Any] = {
        "engine": scene.render.engine,
        "applied": applied,
        "unsupported": unsupported,
        "mapped": mapped,
        "settings_applied": {
            key: _modifier_property_json(getattr(eevee, key)) for key in converted_settings
        },
    }
    for key, value in named.items():
        if value is None:
            continue
        if key in applied:
            response[key] = applied[key]
        else:
            response[key] = f"Unavailable: {unsupported.get(key, 'unsupported')}"
    return response



def _cleanup_new_render_files(
    parent: str,
    files_before: set[str],
    base_stem: str,
    keep_path: str | None = None,
) -> None:
    """Remove newly created render files with the requested stem except keep_path."""
    if not parent or not os.path.isdir(parent):
        return
    keep = os.path.abspath(keep_path) if keep_path else None
    try:
        entries = list(os.scandir(parent))
    except OSError:
        return
    for entry in entries:
        if not entry.is_file() or entry.name in files_before:
            continue
        if os.path.splitext(entry.name)[0] != base_stem:
            continue
        if keep is not None and os.path.abspath(entry.path) == keep:
            continue
        with contextlib.suppress(Exception):
            os.remove(entry.path)


def render_image(params: dict[str, Any]) -> dict[str, Any]:
    output_path = params.get("output_path")
    if output_path is not None and (not isinstance(output_path, str) or not output_path.strip()):
        raise CommandError("InvalidParams", "output_path must be non-empty when provided.", 400)
    for key, default in (("write_still", True), ("use_viewport", False), ("wait", False)):
        value = params.get(key, default)
        if not isinstance(value, bool):
            raise CommandError("InvalidParams", f"{key} must be boolean.", 400)
    write_still = params.get("write_still", True)
    use_viewport = params.get("use_viewport", False)
    wait = params.get("wait", False)
    scene = bpy.context.scene
    if use_viewport:
        if bpy.app.background:
            raise CommandError(
                "ViewportRenderUnavailable",
                "render_image use_viewport=True requires an interactive 3D viewport and is "
                "not available in --background (no OpenGL context). Use use_viewport=False.",
                400,
            )
    else:
        camera = scene.camera
        if camera is None or camera.type != "CAMERA":
            raise CommandError(
                "NoCamera",
                "No active render camera is set. Use set_render_camera or create_camera first.",
                400,
            )
    if use_viewport:
        if bpy.context.screen is None or not any(
            area.type == "VIEW_3D" for area in bpy.context.screen.areas
        ):
            raise CommandError(
                "ViewportRenderUnavailable",
                "No 3D viewport is available for use_viewport=True.",
                400,
            )
    target_input = output_path if output_path is not None else scene.render.filepath
    if write_still and (not isinstance(target_input, str) or not target_input.strip()):
        raise CommandError("InvalidParams", "No output path is configured for render_image.", 400)
    requested_format: str | None = None
    requested_ext = ""
    if isinstance(target_input, str) and target_input.strip():
        requested_ext = os.path.splitext(target_input)[1].lower()
        if requested_ext:
            requested_format = _image_extension_to_format(requested_ext)
            if requested_format is None:
                supported = sorted({ext for ext in (
                    ".png", ".jpg", ".jpeg", ".exr", ".tif", ".tiff", ".bmp",
                    ".tga", ".webp", ".avif", ".hdr", ".dpx", ".cin", ".jp2", ".j2k",
                )})
                raise CommandError(
                    "InvalidParams",
                    f"Unknown output file extension '{requested_ext}'. Supported image "
                    f"extensions: {supported}. No render was started.",
                    400,
                )
        else:
            image_state = scene.render.image_settings
            media_type = getattr(image_state, "media_type", "IMAGE")
            current_format = image_state.file_format
            if media_type == "VIDEO" or current_format in {
                "FFMPEG", "MP4", "MOV", "MKV", "AVI"
            }:
                raise CommandError(
                    "InvalidParams",
                    f"Cannot render a still image without an extension while scene output is "
                    f"video format '{current_format}'; use a .png/.jpg/.exr extension.",
                    400,
                )
    parent = os.path.dirname(os.path.abspath(target_input)) if target_input else ""
    directory_created = False
    if write_still and target_input:
        if parent and not os.path.isdir(parent):
            try:
                os.makedirs(parent, exist_ok=True)
                directory_created = True
            except Exception as exc:
                raise CommandError(
                    "DirectoryCreationError",
                    f"Could not create output directory '{parent}': {exc}. "
                    "No render was started.",
                    500,
                ) from exc
    files_before: set[str] = set()
    if write_still and parent and os.path.isdir(parent):
        files_before = {item.name for item in os.scandir(parent) if item.is_file()}
    base_stem = os.path.splitext(os.path.basename(target_input))[0] if target_input else ""
    old_state = _snapshot_render_output(scene)
    used_format = requested_format or scene.render.image_settings.file_format
    actual_path: str | None = target_input
    try:
        with _render_output_guard(scene):
            if output_path is not None:
                scene.render.filepath = output_path
            if requested_format is not None:
                _configure_still_output_format(scene, requested_format)
            else:
                used_format = scene.render.image_settings.file_format
                extension = _scene_format_extension(scene, used_format)
                if target_input and not os.path.splitext(target_input)[1]:
                    actual_path = target_input + extension
                else:
                    actual_path = target_input
            if use_viewport:
                bpy.ops.render.opengl(write_still=bool(write_still), view_context=True)
            else:
                bpy.ops.render.render(write_still=bool(write_still))
    except Exception as exc:
        if write_still and target_input:
            _cleanup_new_render_files(parent, files_before, base_stem)
        raise CommandError("RenderFailed", f"render_image failed: {exc}", 500) from exc
    if write_still:
        final_path = actual_path
        if (
            final_path
            and (not os.path.isfile(final_path) or os.path.getsize(final_path) == 0)
            and parent
            and os.path.isdir(parent)
        ):
            new_files = [
                os.path.join(parent, item.name)
                for item in os.scandir(parent)
                if item.is_file() and item.name not in files_before
            ]
            matching = [
                item for item in new_files
                if os.path.basename(item).startswith(base_stem)
            ]
            candidates = matching or new_files
            if len(candidates) == 1 and final_path:
                with contextlib.suppress(Exception):
                    os.replace(candidates[0], final_path)
        if not final_path or not os.path.isfile(final_path) or os.path.getsize(final_path) == 0:
            _cleanup_new_render_files(parent, files_before, base_stem)
            raise CommandError(
                "RenderFailed",
                f"Render finished but output file '{final_path}' was not created or is empty.",
                500,
            )
        _cleanup_new_render_files(parent, files_before, base_stem, keep_path=final_path)
    else:
        final_path = None
    wait_note = (
        "Rendering is synchronous in this bridge; call waited until completion."
        if not wait
        else "Render completed synchronously."
    )
    percentage = max(1, scene.render.resolution_percentage) / 100.0
    return {
        "status": "rendered",
        "filepath": final_path,
        "output_path": output_path,
        "write_still": bool(write_still),
        "use_viewport": bool(use_viewport),
        "width": max(1, int(round(scene.render.resolution_x * percentage))),
        "height": max(1, int(round(scene.render.resolution_y * percentage))),
        "format": used_format,
        "format_preserved": scene.render.image_settings.file_format == old_state["file_format"],
        "path_restored": scene.render.filepath == old_state["filepath"],
        "directory_created": directory_created,
        "waited": True,
        "wait_requested": wait,
        "wait_note": wait_note,
    }



def render_animation(params: dict[str, Any]) -> dict[str, Any]:
    output_path = params.get("output_path")
    if output_path is not None and (not isinstance(output_path, str) or not output_path.strip()):
        raise CommandError("InvalidParams", "output_path must be non-empty when provided.", 400)
    wait = params.get("wait", False)
    if not isinstance(wait, bool):
        raise CommandError("InvalidParams", "wait must be boolean.", 400)
    start_param = params.get("start_frame")
    end_param = params.get("end_frame")
    for name, value in (("start_frame", start_param), ("end_frame", end_param)):
        if value is not None:
            if not isinstance(value, int) or isinstance(value, bool):
                raise CommandError("InvalidParams", f"{name} must be an integer.", 400)
            if value < 0:
                raise CommandError("InvalidParams", f"{name} must be >= 0.", 400)
    scene = bpy.context.scene
    camera = scene.camera
    if camera is None or camera.type != "CAMERA":
        raise CommandError(
            "NoCamera",
            "No active render camera is set; render_animation requires a camera.",
            400,
        )
    old_start = scene.frame_start
    old_end = scene.frame_end
    old_current = scene.frame_current
    old_path = scene.render.filepath
    old_step = scene.frame_step
    new_start = old_start if start_param is None else start_param
    new_end = old_end if end_param is None else end_param
    if new_end < new_start:
        raise CommandError(
            "InvalidParams",
            f"end_frame ({new_end}) must be >= start_frame ({new_start}).",
            400,
        )
    target_prefix = output_path if output_path is not None else old_path
    if not isinstance(target_prefix, str) or not target_prefix.strip():
        raise CommandError("InvalidParams", "No output path configured for render_animation.", 400)
    parent = os.path.dirname(os.path.abspath(target_prefix))
    directory_created = False
    if parent and not os.path.isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
            directory_created = True
        except Exception as exc:
            raise CommandError(
                "DirectoryCreationError",
                f"Could not create output directory '{parent}': {exc}. "
                "No render was started.",
                500,
            ) from exc
    image_state = scene.render.image_settings
    media_type = getattr(image_state, "media_type", "IMAGE")
    current_format = image_state.file_format
    is_video_output = (
        media_type == "VIDEO"
        or current_format in {"FFMPEG", "MP4", "MOV", "MKV", "AVI"}
    )
    files_before = {
        item.name for item in os.scandir(parent) if item.is_file()
    } if parent else set()
    error: Exception | None = None
    result: Any = None
    try:
        with _render_output_guard(scene):
            scene.frame_start = new_start
            scene.frame_end = new_end
            scene.frame_step = 1
            if output_path is not None:
                scene.render.filepath = output_path
            scene.frame_set(new_start)
            result = bpy.ops.render.render(animation=True)
    except Exception as exc:
        error = exc
    finally:
        with contextlib.suppress(Exception):
            scene.frame_start = old_start
            scene.frame_end = old_end
            scene.frame_step = old_step
            scene.frame_set(old_current)
    if error is not None:
        raise CommandError(
            "RenderFailed", f"render_animation failed: {error}", 500
        ) from error
    if isinstance(result, set) and "FINISHED" not in result:
        raise CommandError("RenderFailed", f"render_animation returned {result}.", 500)
    files_after = [
        os.path.join(parent, item.name)
        for item in sorted(os.scandir(parent), key=lambda entry: entry.name)
        if item.is_file() and item.name not in files_before
    ] if parent else []
    expected_frames = list(range(new_start, new_end + 1))
    if is_video_output:
        if (
            output_path is not None
            and os.path.isfile(output_path)
            and os.path.getsize(output_path) > 0
        ):
            files_after = [output_path]
        elif not files_after:
            raise CommandError(
                "RenderFailed",
                "render_animation produced no video output file.",
                500,
            )
    else:
        if len(files_after) != len(expected_frames):
            raise CommandError(
                "RenderFailed",
                f"render_animation produced {len(files_after)} file(s) for "
                f"{len(expected_frames)} requested frame(s).",
                500,
            )
    wait_note = (
        "Rendering is synchronous in this bridge; call waited until completion."
        if not wait
        else "Render completed synchronously."
    )
    return {
        "status": "rendered",
        "filepath": target_prefix,
        "output_path": output_path,
        "frame_start": new_start,
        "frame_end": new_end,
        "frames": expected_frames,
        "frames_rendered": len(expected_frames),
        "files": files_after,
        "is_video": is_video_output,
        "directory_created": directory_created,
        "restored": {
            "frame_start": old_start,
            "frame_end": old_end,
            "frame_current": old_current,
            "filepath": old_path,
        },
        "waited": True,
        "wait_requested": wait,
        "wait_note": wait_note,
    }



def add_render_pass(params: dict[str, Any]) -> dict[str, Any]:
    pass_name = params.get("pass_name")
    if not isinstance(pass_name, str) or not pass_name.strip():
        raise CommandError("InvalidParams", "pass_name must be a non-empty string.", 400)
    enabled = params.get("enabled", True)
    if not isinstance(enabled, bool):
        raise CommandError("InvalidParams", "enabled must be boolean.", 400)
    view_layer_name = params.get("view_layer")
    if view_layer_name is not None and (
        not isinstance(view_layer_name, str) or not view_layer_name.strip()
    ):
        raise CommandError("InvalidParams", "view_layer must be non-empty when provided.", 400)
    scene = bpy.context.scene
    if view_layer_name is not None:
        layer = scene.view_layers.get(view_layer_name)
        if layer is None:
            available = [item.name for item in scene.view_layers]
            raise CommandError(
                "InvalidParams",
                f"View layer '{view_layer_name}' does not exist; available: {available}.",
                404,
            )
    else:
        layer = bpy.context.view_layer
    clean = pass_name.strip()
    attr_name = clean if clean.startswith("use_pass_") else f"use_pass_{clean.lower()}"
    if not attr_name.isidentifier() or "__" in attr_name:
        raise CommandError("InvalidParams", f"Invalid pass_name '{pass_name}'.", 400)
    props = layer.bl_rna.properties
    prop = props.get(attr_name)
    if prop is None or prop.type != "BOOLEAN":
        supported = sorted(
            p.identifier[len("use_pass_"):].upper()
            for p in props
            if p.identifier.startswith("use_pass_") and p.type == "BOOLEAN"
        )
        raise CommandError(
            "InvalidParams",
            f"Unknown render pass '{pass_name}'. Supported passes include: {supported}.",
            400,
        )
    old_value = bool(getattr(layer, attr_name))
    setattr(layer, attr_name, enabled)
    return {
        "view_layer": layer.name,
        "pass_name": clean.upper(),
        "property": attr_name,
        "enabled": bool(getattr(layer, attr_name)),
        "previous": old_value,
    }



def set_color_management(params: dict[str, Any]) -> dict[str, Any]:
    scene = bpy.context.scene
    display = scene.display_settings
    vs = scene.view_settings
    raw_display = params.get("display_device")
    raw_transform = params.get("view_transform")
    raw_look = params.get("look")
    for name, raw in (
        ("display_device", raw_display),
        ("view_transform", raw_transform),
        ("look", raw_look),
    ):
        if raw is not None and (not isinstance(raw, str) or not raw.strip()):
            raise CommandError("InvalidParams", f"{name} must be a non-empty string.", 400)
    exposure = params.get("exposure")
    if exposure is not None:
        exposure = _require_number(exposure, "exposure")
    gamma = params.get("gamma")
    if gamma is not None:
        gamma = _require_number(gamma, "gamma", positive=True)
    snapshot = (
        display.display_device,
        vs.view_transform,
        vs.look,
        vs.exposure,
        vs.gamma,
    )
    try:
        if raw_display is not None:
            try:
                display.display_device = raw_display
            except Exception as exc:
                raise CommandError(
                    "InvalidParams",
                    f"Invalid display_device '{raw_display}'. Valid options: {exc}",
                    400,
                ) from exc
        if raw_transform is not None:
            try:
                vs.view_transform = raw_transform
            except Exception as exc:
                raise CommandError(
                    "InvalidParams",
                    f"Invalid view_transform '{raw_transform}'. Valid options: {exc}",
                    400,
                ) from exc
        if raw_look is not None:
            try:
                vs.look = raw_look
            except Exception as exc:
                raise CommandError(
                    "InvalidParams",
                    f"Invalid look '{raw_look}'. Valid options: {exc}",
                    400,
                ) from exc
        if exposure is not None:
            vs.exposure = float(exposure)
        if gamma is not None:
            vs.gamma = float(gamma)
    except Exception:
        with contextlib.suppress(Exception):
            display.display_device = snapshot[0]
            vs.view_transform = snapshot[1]
            vs.look = snapshot[2]
            vs.exposure = snapshot[3]
            vs.gamma = snapshot[4]
        raise
    return {
        "display_device": display.display_device,
        "view_transform": vs.view_transform,
        "look": vs.look,
        "exposure": float(vs.exposure),
        "gamma": float(vs.gamma),
        "previous": list(snapshot),
    }












def _uv_require_mesh(
    obj: Any,
    operation: str,
    *,
    require_uv: bool = False,
    allow_hidden: bool = False,
) -> None:
    """Validate a mesh object and optional UV layer requirement."""
    if obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"{operation} requires a MESH object; '{obj.name}' is {obj.type}.",
            400,
        )
    if not allow_hidden:
        _raise_if_hidden(obj, operation)
    data = getattr(obj, "data", None)
    if data is None or len(data.vertices) == 0:
        raise CommandError(
            "EmptyMesh",
            f"Mesh object '{obj.name}' has no geometry for {operation}.",
            400,
        )
    if require_uv and len(data.uv_layers) == 0:
        raise CommandError(
            "MissingUV",
            f"Mesh '{obj.name}' has no UV map; create/unwrap UVs before {operation}.",
            400,
        )


def _uv_layers_summary(obj: Any) -> list[str]:
    """Return UV layer names in stack order."""
    return [layer.name for layer in obj.data.uv_layers]


def _uv_active_name(obj: Any) -> str | None:
    """Return the active UV layer name when present."""
    active = obj.data.uv_layers.active if obj.data is not None else None
    return active.name if active is not None else None


def _uv_restore_active(obj: Any, previous_name: str | None) -> None:
    """Restore a previously active UV layer if it still exists."""
    if previous_name is None:
        return
    layer = obj.data.uv_layers.get(previous_name)
    if layer is not None:
        obj.data.uv_layers.active = layer


def _uv_get_layer(obj: Any, uv_map_name: Any, *, create: bool = False) -> Any:
    """Resolve a requested UV layer or the active layer, with clear errors."""
    if uv_map_name is not None:
        if not isinstance(uv_map_name, str) or not uv_map_name.strip():
            raise CommandError("InvalidParams", "uv_map must be a non-empty string.", 400)
        layer = obj.data.uv_layers.get(uv_map_name)
        if layer is None and create:
            layer = obj.data.uv_layers.new(name=uv_map_name)
        if layer is None:
            available = _uv_layers_summary(obj)
            raise CommandError(
                "UVMapNotFound",
                f"UV map '{uv_map_name}' does not exist on '{obj.name}'; "
                f"available UV maps: {available}.",
                404,
            )
        return layer
    if len(obj.data.uv_layers) == 0:
        raise CommandError(
            "MissingUV",
            f"Mesh '{obj.name}' has no UV map; create/unwrap UVs first.",
            400,
        )
    active = obj.data.uv_layers.active
    if active is None:
        active = obj.data.uv_layers[0]
        obj.data.uv_layers.active = active
    return active


def _uv_bounds(obj: Any, layer_name: str) -> dict[str, list[float]]:
    """Return UV min/max bounds for a named layer."""
    layer = obj.data.uv_layers.get(layer_name)
    if layer is None or len(layer.data) == 0:
        return {"min": [0.0, 0.0], "max": [0.0, 0.0]}
    values_u = [value.uv.x for value in layer.data]
    values_v = [value.uv.y for value in layer.data]
    return {
        "min": [min(values_u), min(values_v)],
        "max": [max(values_u), max(values_v)],
    }


def _uv_shared_info(objects: list[Any]) -> tuple[bool, list[str], str | None]:
    """Collect shared-mesh affected objects and an AI-readable warning."""
    affected: set[str] = set()
    for obj in objects:
        affected.update(_shared_data_names(obj))
    shared = any(len(_shared_data_names(obj)) > 1 for obj in objects)
    warning = (
        f"UV edits on shared mesh data affect {', '.join(sorted(affected))}."
        if shared
        else None
    )
    return shared, sorted(affected), warning


def _uv_add_shared_fields(
    response: dict[str, Any], shared: bool, affected: list[str], warning: str | None
) -> dict[str, Any]:
    """Attach shared-mesh metadata to a UV response."""
    response["shared_mesh"] = shared
    response["affected_objects"] = affected
    if warning:
        response["warning"] = warning
    return response


@_restore_mode_after_call
def unwrap_uv(params: dict[str, Any]) -> dict[str, Any]:
    """Unwrap/project UVs with method validation, selection and active-layer restoration."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _uv_require_mesh(obj, "unwrap_uv")
    method_raw = params.get("method", "SMART")
    if not isinstance(method_raw, str):
        raise CommandError("InvalidParams", "method must be a string.", 400)
    method = method_raw.upper()
    valid_methods = ("SMART", "ANGLE_BASED", "CONFORMAL", "CUBE", "CYLINDER", "SPHERE")
    if method not in valid_methods:
        raise CommandError(
            "InvalidParams",
            f"method must be one of {list(valid_methods)}; got {method_raw!r}.",
            400,
        )
    angle_limit = _require_number(
        params.get("angle_limit", 66.0), "angle_limit", minimum=1.0, maximum=89.0
    )
    island_margin = _require_number(
        params.get("island_margin", 0.03), "island_margin", minimum=0.0, maximum=1.0
    )
    area_weight = _require_number(
        params.get("area_weight", 0.0), "area_weight", minimum=0.0, maximum=1.0
    )
    correct_aspect = params.get("correct_aspect", True)
    selected_only = params.get("selected_only", False)
    if not isinstance(correct_aspect, bool):
        raise CommandError("InvalidParams", "correct_aspect must be a boolean.", 400)
    if not isinstance(selected_only, bool):
        raise CommandError("InvalidParams", "selected_only must be a boolean.", 400)
    uv_map_name = params.get("uv_map")
    if uv_map_name is not None and (not isinstance(uv_map_name, str) or not uv_map_name.strip()):
        raise CommandError("InvalidParams", "uv_map must be non-empty when provided.", 400)
    if selected_only and not any(polygon.select for polygon in obj.data.polygons):
        raise CommandError(
            "InvalidParams",
            "selected_only=True requires at least one selected face on the mesh.",
            400,
        )
    previous_active = _uv_active_name(obj)
    if uv_map_name is not None:
        layer = _uv_get_layer(obj, uv_map_name, create=True)
        obj.data.uv_layers.active = layer
    elif len(obj.data.uv_layers) == 0:
        layer = obj.data.uv_layers.new(name="UVMap")
        obj.data.uv_layers.active = layer
    else:
        layer = _uv_get_layer(obj, None)
    layer_name = layer.name
    previous_selection = list(bpy.context.selected_objects)
    previous_object = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            if not selected_only:
                bpy.ops.mesh.select_all(action="SELECT")
            if method == "SMART":
                result = bpy.ops.uv.smart_project(
                    angle_limit=math.radians(angle_limit),
                    island_margin=island_margin,
                    area_weight=area_weight,
                    correct_aspect=correct_aspect,
                )
            elif method == "CUBE":
                result = bpy.ops.uv.cube_project(cube_size=1.0, correct_aspect=correct_aspect)
            elif method == "CYLINDER":
                result = bpy.ops.uv.cylinder_project(scale_to_bounds=False)
            elif method == "SPHERE":
                result = bpy.ops.uv.sphere_project(scale_to_bounds=False)
            else:
                result = bpy.ops.uv.unwrap(
                    method=method,
                    margin=island_margin,
                    correct_aspect=correct_aspect,
                )
            if "FINISHED" not in result:
                raise RuntimeError(f"UV operator returned {result}")
        finally:
            current = bpy.context.object
            if current is not None and current.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
    except CommandError:
        _uv_restore_active(obj, previous_active)
        raise
    except Exception as exc:
        _uv_restore_active(obj, previous_active)
        raise CommandError(
            "UVUnwrapFailed",
            f"unwrap_uv method {method} failed on '{obj.name}': {exc}",
            400,
        ) from exc
    finally:
        _restore_selection(previous_selection, previous_object or obj)
    if uv_map_name is not None:
        _uv_restore_active(obj, previous_active)
    current_layer = obj.data.uv_layers.get(layer_name)
    if current_layer is None:
        raise CommandError(
            "UVMapNotFound", f"UV map '{layer_name}' disappeared during unwrap_uv.", 404
        )
    shared, affected, warning = _uv_shared_info([obj])
    response: dict[str, Any] = {
        "object_name": obj.name,
        "uv_map": layer_name,
        "method": method,
        "selected_only": selected_only,
        "layers": _uv_layers_summary(obj),
        "active_uv_layer": _uv_active_name(obj),
        "loop_count": len(current_layer.data),
        "uv_bounds": _uv_bounds(obj, layer_name),
    }
    return _uv_add_shared_fields(response, shared, affected, warning)


@_restore_mode_after_call
def pack_uvs(params: dict[str, Any]) -> dict[str, Any]:
    """Pack UV islands into 0..1 with margin/rotate/scale and active-layer restoration."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _uv_require_mesh(obj, "pack_uvs", require_uv=True)
    margin = _require_number(params.get("margin", 0.03), "margin", minimum=0.0, maximum=1.0)
    rotate = params.get("rotate", True)
    scale = params.get("scale", True)
    if not isinstance(rotate, bool):
        raise CommandError("InvalidParams", "rotate must be a boolean.", 400)
    if not isinstance(scale, bool):
        raise CommandError("InvalidParams", "scale must be a boolean.", 400)
    uv_map_name = params.get("uv_map")
    if uv_map_name is not None and (not isinstance(uv_map_name, str) or not uv_map_name.strip()):
        raise CommandError("InvalidParams", "uv_map must be non-empty when provided.", 400)
    previous_active = _uv_active_name(obj)
    layer = _uv_get_layer(obj, uv_map_name)
    layer_name = layer.name
    if uv_map_name is not None:
        obj.data.uv_layers.active = layer
    previous_selection = list(bpy.context.selected_objects)
    previous_object = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bpy.ops.mesh.select_all(action="SELECT")
            result = bpy.ops.uv.pack_islands(margin=margin, rotate=rotate, scale=scale)
            if "FINISHED" not in result:
                raise RuntimeError(f"UV operator returned {result}")
        finally:
            current = bpy.context.object
            if current is not None and current.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
    except CommandError:
        _uv_restore_active(obj, previous_active)
        raise
    except Exception as exc:
        _uv_restore_active(obj, previous_active)
        raise CommandError(
            "UVPackFailed", f"pack_uvs failed on '{obj.name}': {exc}", 400
        ) from exc
    finally:
        _restore_selection(previous_selection, previous_object or obj)
    if uv_map_name is not None:
        _uv_restore_active(obj, previous_active)
    current_layer = obj.data.uv_layers.get(layer_name)
    if current_layer is None:
        raise CommandError(
            "UVMapNotFound", f"UV map '{layer_name}' disappeared during pack_uvs.", 404
        )
    shared, affected, warning = _uv_shared_info([obj])
    response: dict[str, Any] = {
        "object_name": obj.name,
        "uv_map": layer_name,
        "packed": True,
        "margin": margin,
        "rotate": rotate,
        "scale": scale,
        "layers": _uv_layers_summary(obj),
        "active_uv_layer": _uv_active_name(obj),
        "loop_count": len(current_layer.data),
        "uv_bounds": _uv_bounds(obj, layer_name),
    }
    return _uv_add_shared_fields(response, shared, affected, warning)


@_restore_mode_after_call
def scale_uvs(params: dict[str, Any]) -> dict[str, Any]:
    """Scale one UV layer around a pivot without changing other layers or active state."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _uv_require_mesh(obj, "scale_uvs", require_uv=True, allow_hidden=True)
    scale_raw = params.get("scale")
    if not isinstance(scale_raw, list | tuple) or len(scale_raw) != 2:
        raise CommandError("InvalidParams", "scale must contain two numbers (U/V).", 400)
    scale_values = []
    for component in scale_raw:
        if isinstance(component, bool) or not isinstance(component, int | float):
            raise CommandError("InvalidParams", "scale components must be numbers.", 400)
        number = float(component)
        if not math.isfinite(number) or number == 0.0:
            raise CommandError("InvalidParams", "scale components must be finite non-zero.", 400)
        scale_values.append(number)
    pivot_raw = params.get("pivot", (0.5, 0.5))
    if not isinstance(pivot_raw, list | tuple) or len(pivot_raw) != 2:
        raise CommandError("InvalidParams", "pivot must contain two numbers (U/V).", 400)
    pivot_values = []
    for component in pivot_raw:
        if isinstance(component, bool) or not isinstance(component, int | float):
            raise CommandError("InvalidParams", "pivot components must be numbers.", 400)
        number = float(component)
        if not math.isfinite(number):
            raise CommandError("InvalidParams", "pivot components must be finite.", 400)
        pivot_values.append(number)
    uv_map_name = params.get("uv_map")
    if uv_map_name is not None and (not isinstance(uv_map_name, str) or not uv_map_name.strip()):
        raise CommandError("InvalidParams", "uv_map must be non-empty when provided.", 400)
    layer = _uv_get_layer(obj, uv_map_name)
    for uv_data in layer.data:
        uv_data.uv.x = pivot_values[0] + (uv_data.uv.x - pivot_values[0]) * scale_values[0]
        uv_data.uv.y = pivot_values[1] + (uv_data.uv.y - pivot_values[1]) * scale_values[1]
    obj.data.update()
    shared, affected, warning = _uv_shared_info([obj])
    response: dict[str, Any] = {
        "object_name": obj.name,
        "uv_map": layer.name,
        "scaled": True,
        "scale": scale_values,
        "pivot": pivot_values,
        "changed_loops": len(layer.data),
        "layers": _uv_layers_summary(obj),
        "active_uv_layer": _uv_active_name(obj),
        "uv_bounds": _uv_bounds(obj, layer.name),
    }
    return _uv_add_shared_fields(response, shared, affected, warning)


@_restore_mode_after_call
def select_uv_island(params: dict[str, Any]) -> dict[str, Any]:
    """Select a UV island by face/island index, extending or replacing mesh selection."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _uv_require_mesh(obj, "select_uv_island", require_uv=False)
    uv_map_name = params.get("uv_map")
    if uv_map_name is not None and (not isinstance(uv_map_name, str) or not uv_map_name.strip()):
        raise CommandError("InvalidParams", "uv_map must be non-empty when provided.", 400)
    if uv_map_name is None and len(obj.data.uv_layers) == 0:
        raise CommandError(
            "UVMapNotFound", f"No UV map is available on mesh '{obj.name}'.", 404
        )
    face_index = params.get("face_index")
    island_index = params.get("island_index")
    if face_index is None and island_index is None:
        raise CommandError("InvalidParams", "Provide face_index or island_index.", 400)
    if face_index is not None and island_index is not None:
        raise CommandError(
            "InvalidParams", "Provide face_index or island_index, not both.", 400
        )
    for label, value in (("face_index", face_index), ("island_index", island_index)):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise CommandError(
                "InvalidParams", f"{label} must be a non-negative integer.", 400
            )
    extend = params.get("extend", False)
    if not isinstance(extend, bool):
        raise CommandError("InvalidParams", "extend must be a boolean.", 400)
    previous_active = _uv_active_name(obj)
    if uv_map_name is not None:
        layer = _uv_get_layer(obj, uv_map_name)
        obj.data.uv_layers.active = layer
    else:
        layer = _uv_get_layer(obj, None)
    layer_name = layer.name
    previous_selection = list(bpy.context.selected_objects)
    previous_object = bpy.context.view_layer.objects.active
    target_faces: list[int] | None = None
    selected_faces: list[int] = []
    islands_count = 0
    success = False
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bm = bmesh.from_edit_mesh(obj.data)
            bm.faces.ensure_lookup_table()
            uv_layer = bm.loops.layers.uv.get(layer_name)
            if uv_layer is None:
                raise CommandError(
                    "UVMapNotFound", f"UV map '{layer_name}' is unavailable in edit mesh.", 404
                )
            face_count = len(bm.faces)
            if face_count == 0:
                raise CommandError("EmptyMesh", f"Mesh '{obj.name}' has no faces.", 400)
            parents = list(range(face_count))

            def find(index: int) -> int:
                while parents[index] != index:
                    parents[index] = parents[parents[index]]
                    index = parents[index]
                return index

            def union(first: int, second: int) -> None:
                root_a = find(first)
                root_b = find(second)
                if root_a != root_b:
                    parents[root_b] = root_a

            edge_owner: dict[Any, int] = {}
            for face in bm.faces:
                for loop in face.loops:
                    next_loop = loop.link_loop_next
                    uv_a = loop[uv_layer].uv
                    uv_b = next_loop[uv_layer].uv
                    point_a = (loop.vert.index, round(uv_a.x, 6), round(uv_a.y, 6))
                    point_b = (next_loop.vert.index, round(uv_b.x, 6), round(uv_b.y, 6))
                    key = (point_a, point_b) if point_a <= point_b else (point_b, point_a)
                    if key in edge_owner:
                        union(face.index, edge_owner[key])
                    else:
                        edge_owner[key] = face.index
            groups: dict[int, list[int]] = {}
            for face in bm.faces:
                groups.setdefault(find(face.index), []).append(face.index)
            islands = sorted((sorted(indices) for indices in groups.values()), key=lambda i: i[0])
            islands_count = len(islands)
            if island_index is not None:
                if not 0 <= island_index < len(islands):
                    raise CommandError(
                        "InvalidParams",
                        f"UV island index {island_index} is out of range (0-{len(islands) - 1}).",
                        400,
                    )
                target_faces = islands[island_index]
            else:
                if not 0 <= int(face_index) < face_count:
                    raise CommandError(
                        "InvalidParams",
                        f"Face index {face_index} is out of range (0-{face_count - 1}).",
                        400,
                    )
                target_faces = next(indices for indices in islands if face_index in indices)
            if not extend:
                for vert in bm.verts:
                    vert.select = False
                for edge in bm.edges:
                    edge.select = False
                for face in bm.faces:
                    face.select = False
            for index in target_faces:
                face = bm.faces[index]
                face.select = True
                for vertex in face.verts:
                    vertex.select = True
                for edge in face.edges:
                    edge.select = True
            bmesh.update_edit_mesh(obj.data)
            selected_faces = [face.index for face in bm.faces if face.select]
        finally:
            current = bpy.context.object
            if current is not None and current.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
        success = True
    finally:
        if not success:
            _uv_restore_active(obj, previous_active)
        _restore_selection(previous_selection, previous_object or obj)
    return {
        "object_name": obj.name,
        "selected": True,
        "uv_map": layer_name,
        "active_uv_layer": _uv_active_name(obj),
        "face_index": face_index,
        "island_index": island_index,
        "extend": extend,
        "selected_faces": selected_faces,
        "islands": islands_count,
    }


@_restore_mode_after_call
def export_uv_layout(params: dict[str, Any]) -> dict[str, Any]:
    """Export UV layout SVG/EPS/PNG using requested UV layer and safe background errors."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name.strip():
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    _uv_require_mesh(obj, "export_uv_layout", require_uv=True)
    output_raw = params.get("output_path")
    if not isinstance(output_raw, str) or not output_raw.strip():
        raise CommandError("InvalidParams", "output_path must be a non-empty file path.", 400)
    output_path = bpy.path.abspath(output_raw)
    parent_dir = os.path.dirname(output_path) or "."
    if not os.path.isdir(parent_dir):
        raise CommandError(
            "FileNotFound",
            f"Output directory '{parent_dir}' does not exist.",
            404,
        )
    mode_raw = params.get("mode", "PNG")
    if not isinstance(mode_raw, str) or mode_raw.upper() not in {"SVG", "EPS", "PNG"}:
        raise CommandError(
            "InvalidParams",
            f"mode must be one of ['SVG', 'EPS', 'PNG']; got {mode_raw!r}.",
            400,
        )
    mode = mode_raw.upper()
    size_raw = params.get("size", (2048, 2048))
    if not isinstance(size_raw, list | tuple) or len(size_raw) != 2:
        raise CommandError("InvalidParams", "size must contain two positive integers.", 400)
    size_values = []
    for component in size_raw:
        if isinstance(component, bool) or not isinstance(component, int) or component <= 0:
            raise CommandError("InvalidParams", "size must contain positive integers.", 400)
        size_values.append(component)
    opacity = _require_number(params.get("opacity", 0.25), "opacity", minimum=0.0, maximum=1.0)
    modified = params.get("modified", False)
    if not isinstance(modified, bool):
        raise CommandError("InvalidParams", "modified must be a boolean.", 400)
    uv_map_name = params.get("uv_map")
    if uv_map_name is not None and (not isinstance(uv_map_name, str) or not uv_map_name.strip()):
        raise CommandError("InvalidParams", "uv_map must be non-empty when provided.", 400)
    previous_active = _uv_active_name(obj)
    layer = _uv_get_layer(obj, uv_map_name)
    layer_name = layer.name
    if mode == "PNG" and bpy.app.background:
        raise CommandError(
            "UVExportFailed",
            "PNG export requires GPU drawing, which is unavailable in Blender background "
            "mode; use mode='SVG' or mode='EPS' instead.",
            400,
        )
    if uv_map_name is not None:
        obj.data.uv_layers.active = layer
    existed_before = os.path.exists(output_path)
    previous_selection = list(bpy.context.selected_objects)
    previous_object = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bpy.ops.mesh.select_all(action="SELECT")
            result = bpy.ops.uv.export_layout(
                filepath=output_path,
                size=tuple(size_values),
                opacity=opacity,
                mode=mode,
                modified=modified,
                check_existing=False,
            )
            if "FINISHED" not in result:
                raise RuntimeError(f"UV operator returned {result}")
        finally:
            current = bpy.context.object
            if current is not None and current.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
    except CommandError:
        _uv_restore_active(obj, previous_active)
        raise
    except Exception as exc:
        if os.path.exists(output_path) and (
            not existed_before or os.path.getsize(output_path) == 0
        ):
            with contextlib.suppress(OSError):
                os.remove(output_path)
        _uv_restore_active(obj, previous_active)
        suggestion = (
            "PNG export requires GPU drawing unavailable in background mode; use mode='SVG' "
            "or mode='EPS'."
            if mode == "PNG"
            else "Use mode='SVG' as a portable vector fallback."
        )
        raise CommandError(
            "UVExportFailed",
            f"export_uv_layout mode {mode} failed: {exc}. {suggestion}",
            400,
        ) from exc
    finally:
        _restore_selection(previous_selection, previous_object or obj)
        if uv_map_name is not None:
            _uv_restore_active(obj, previous_active)
    if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        if os.path.exists(output_path):
            with contextlib.suppress(OSError):
                os.remove(output_path)
        raise CommandError(
            "UVExportFailed",
            f"export_uv_layout mode {mode} produced no output file; use mode='SVG' or "
            "mode='EPS' instead.",
            400,
        )
    return {
        "object_name": obj.name,
        "filepath": output_path,
        "mode": mode,
        "size": size_values,
        "opacity": opacity,
        "modified": modified,
        "uv_map": layer_name,
        "active_uv_layer": _uv_active_name(obj),
        "layers": _uv_layers_summary(obj),
        "file_size": os.path.getsize(output_path),
    }


def _ensure_node_group_io(node_group: Any) -> None:
    """Ensure a Geometry Nodes group exposes linked Geometry I/O sockets."""
    interface = getattr(node_group, "interface", None)
    if interface is not None:
        if hasattr(interface, "items_tree"):
            existing = list(interface.items_tree)
        else:
            items = getattr(interface, "items", [])
            existing = list(items() if callable(items) else items)

        def has_socket(in_out: str, name: str) -> bool:
            return any(
                getattr(item, "item_type", "SOCKET") == "SOCKET"
                and getattr(item, "in_out", None) == in_out
                and getattr(item, "name", None) == name
                for item in existing
            )

        if not has_socket("INPUT", "Geometry"):
            interface.new_socket(
                name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry"
            )
        if not has_socket("OUTPUT", "Geometry"):
            interface.new_socket(
                name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
            )
    else:
        if not any(socket.name == "Geometry" for socket in node_group.inputs):
            node_group.inputs.new("NodeSocketGeometry", "Geometry")
        if not any(socket.name == "Geometry" for socket in node_group.outputs):
            node_group.outputs.new("NodeSocketGeometry", "Geometry")
    nodes = node_group.nodes
    group_input = next((node for node in nodes if node.bl_idname == "NodeGroupInput"), None)
    if group_input is None:
        group_input = nodes.new("NodeGroupInput")
    group_output = next((node for node in nodes if node.bl_idname == "NodeGroupOutput"), None)
    if group_output is None:
        group_output = nodes.new("NodeGroupOutput")
    if group_input.outputs and group_output.inputs:
        input_socket = group_input.outputs.get("Geometry") or group_input.outputs[0]
        output_socket = group_output.inputs.get("Geometry") or group_output.inputs[0]
        already_linked = any(
            link.from_node == group_input
            and link.from_socket == input_socket
            and link.to_node == group_output
            and link.to_socket == output_socket
            for link in node_group.links
        )
        if not already_linked:
            node_group.links.new(input_socket, output_socket)


def _geonode_modifier_and_group(
    obj: Any, modifier_name: str | None, *, required: bool = True
) -> tuple[Any | None, Any | None]:
    name = modifier_name or "Geometry Nodes"
    modifier = obj.modifiers.get(name)
    if modifier is None or modifier.type != "NODES":
        if required:
            raise CommandError(
                "InvalidParams",
                f"Geometry Nodes modifier '{name}' is not set up on object '{obj.name}'.",
                400,
            )
        return None, None
    group = getattr(modifier, "node_group", None)
    if group is None:
        if required:
            raise CommandError(
                "InvalidParams",
                f"Geometry Nodes modifier '{name}' on '{obj.name}' has no node group.",
                400,
            )
        return None, None
    if group.bl_idname != "GeometryNodeTree":
        raise CommandError(
            "InvalidObjectType",
            f"Node group '{group.name}' is not a GeometryNodeTree.",
            400,
        )
    return modifier, group


def _node_group_users(group: Any) -> list[str]:
    users: list[str] = []
    for obj in bpy.data.objects:
        for mod in obj.modifiers:
            if (
                mod.type == "NODES"
                and getattr(mod, "node_group", None) == group
                and obj.name not in users
            ):
                users.append(obj.name)
    return sorted(users)


def _node_group_shared_fields(
    group: Any, target_obj: Any, *, affects_all_users: bool = True
) -> dict[str, Any]:
    users = _node_group_users(group)
    others = [name for name in users if name != target_obj.name]
    warnings: list[str] = []
    if others and affects_all_users:
        warnings.append(
            f"Node group '{group.name}' is shared with {others}; this change affects them."
        )
    elif others:
        warnings.append(
            f"Node group '{group.name}' is also used by {others}; this change is limited "
            "to the targeted parameter."
        )
    return {
        "node_group": group.name,
        "shared_group": bool(others),
        "affected_objects": users if affects_all_users else [target_obj.name],
        "other_affected_objects": others,
        "group_shared_with": others,
        "warnings": warnings,
    }


def _json_safe_socket_value(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if hasattr(value, "name") and not hasattr(value, "__len__"):
        return value.name
    if hasattr(value, "to_list"):
        with contextlib.suppress(Exception):
            return [_json_safe_socket_value(item) for item in value.to_list()]
    if hasattr(value, "__len__") and hasattr(value, "__getitem__") and not isinstance(
        value, str | bytes | bytearray | dict
    ):
        try:
            return [_json_safe_socket_value(value[index]) for index in range(len(value))]
        except Exception:
            pass
    if hasattr(value, "__iter__") and not isinstance(value, bytes | bytearray | dict):
        try:
            return [_json_safe_socket_value(item) for item in value]
        except Exception:
            pass
    if hasattr(value, "name"):
        return value.name
    try:
        return float(value)
    except Exception:
        return str(value)


def _refresh_all_node_group_users(group: Any) -> None:
    for obj_name in _node_group_users(group):
        obj = bpy.data.objects.get(obj_name)
        if obj is None:
            continue
        with contextlib.suppress(Exception):
            obj.update_tag()
        if obj.type == "MESH" and getattr(obj, "data", None) is not None:
            with contextlib.suppress(Exception):
                obj.data.update()
    bpy.context.view_layer.update()


def add_geometry_nodes_modifier(params: dict[str, Any]) -> dict[str, Any]:
    obj = _object(params.get("object_name"))
    raw_modifier_name = params.get("modifier_name", "Geometry Nodes")
    if raw_modifier_name is None:
        raw_modifier_name = "Geometry Nodes"
    if not isinstance(raw_modifier_name, str) or not raw_modifier_name.strip():
        raise CommandError("InvalidParams", "modifier_name must be a non-empty string.", 400)
    modifier_name = raw_modifier_name
    raw_group_name = params.get("node_group_name")
    if raw_group_name is not None:
        if not isinstance(raw_group_name, str) or not raw_group_name.strip():
            raise CommandError(
                "InvalidParams", "node_group_name must be non-empty when provided.", 400
            )
    raw_default_io = params.get("create_default_io", True)
    create_default_io = True if raw_default_io is None else raw_default_io
    if not isinstance(create_default_io, bool):
        raise CommandError("InvalidParams", "create_default_io must be boolean.", 400)
    owned_raw = obj.get("mcp:geonode_modifiers", "[]")
    try:
        owned = json.loads(owned_raw) if isinstance(owned_raw, str) else owned_raw
    except Exception:
        owned = []
    if not isinstance(owned, list):
        owned = []
    existing_modifier = obj.modifiers.get(modifier_name)
    reused_modifier = False
    if existing_modifier is not None:
        if modifier_name not in owned or existing_modifier.type != "NODES":
            raise CommandError(
                "NameConflict",
                f"Modifier '{modifier_name}' already exists on '{obj.name}' and was not "
                "created by add_geometry_nodes_modifier.",
                400,
            )
        reused_modifier = True
    created_group = False
    reused_group = False
    group = None
    if raw_group_name:
        group = bpy.data.node_groups.get(raw_group_name)
        if group is not None:
            if group.bl_idname != "GeometryNodeTree":
                raise CommandError(
                    "InvalidObjectType",
                    f"Node group '{raw_group_name}' is a {group.bl_idname}, not a "
                    "GeometryNodeTree.",
                    400,
                )
            reused_group = True
        else:
            group = bpy.data.node_groups.new(raw_group_name, "GeometryNodeTree")
            group["mcp:geonode_created"] = True
            created_group = True
    elif reused_modifier and getattr(existing_modifier, "node_group", None) is not None:
        group = existing_modifier.node_group
        if group.bl_idname != "GeometryNodeTree":
            raise CommandError(
                "InvalidObjectType",
                f"Node group '{group.name}' is not a GeometryNodeTree.",
                400,
            )
        reused_group = True
    else:
        base_name = f"{obj.name} {modifier_name}"
        candidate = base_name
        if bpy.data.node_groups.get(candidate) is not None:
            index = 2
            while bpy.data.node_groups.get(f"{base_name}_MCP_{index}") is not None:
                index += 1
            candidate = f"{base_name}_MCP_{index}"
        group = bpy.data.node_groups.new(candidate, "GeometryNodeTree")
        group["mcp:geonode_created"] = True
        created_group = True
    warnings: list[str] = []
    io_added = False
    if create_default_io:
        before_nodes = len(group.nodes)
        before_items = len(group.interface.items_tree)
        _ensure_node_group_io(group)
        io_added = (
            len(group.nodes) != before_nodes or len(group.interface.items_tree) != before_items
        )
    modifier = existing_modifier
    created_modifier = False
    if modifier is None:
        modifier = obj.modifiers.new(modifier_name, "NODES")
        created_modifier = True
        owned.append(modifier.name)
        obj["mcp:geonode_modifiers"] = json.dumps(sorted(set(owned)))
    modifier.node_group = group
    has_output_link = any(
        node.bl_idname == "NodeGroupOutput"
        and any(link.to_node == node for link in group.links)
        for node in group.nodes
    )
    if not create_default_io and not has_output_link:
        modifier.show_viewport = False
        modifier.show_render = False
        warnings.append(
            "create_default_io=False left the group without a connected Group Output; "
            "modifier viewport/render were disabled so original geometry is preserved."
        )
    else:
        modifier.show_viewport = True
        modifier.show_render = True
    with contextlib.suppress(Exception):
        obj.update_tag()
    if obj.type == "MESH" and getattr(obj, "data", None) is not None:
        with contextlib.suppress(Exception):
            obj.data.update()
    bpy.context.view_layer.update()
    shared = _node_group_shared_fields(group, obj, affects_all_users=True)
    warnings = warnings + list(shared.get("warnings", []))
    shared["warnings"] = warnings
    response = {
        "object_name": obj.name,
        "modifier_name": modifier.name,
        "modifier_type": modifier.type,
        "node_group": group.name,
        "created_modifier": created_modifier,
        "reused_modifier": reused_modifier,
        "created_group": created_group,
        "reused_group": reused_group,
        "create_default_io": create_default_io,
        "default_io_added": io_added,
        "modifier_enabled": bool(modifier.show_viewport),
    }
    response.update(shared)
    return response


def _geonode_created_nodes(group: Any) -> list[str]:
    raw = group.get("mcp:geonode_nodes", "[]")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        parsed = []
    return [item for item in parsed if isinstance(item, str)] if isinstance(parsed, list) else []


def _save_geonode_created_nodes(group: Any, names: list[str]) -> None:
    group["mcp:geonode_nodes"] = json.dumps(sorted(set(names)))


def _validate_node_location(value: Any) -> tuple[float, float]:
    if value is None:
        return 0.0, 0.0
    if not isinstance(value, list | tuple) or len(value) != 2:
        raise CommandError("InvalidParams", "location must be a list of 2 numbers.", 400)
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int | float):
            raise CommandError("InvalidParams", "location elements must be numbers.", 400)
        number = float(item)
        if not math.isfinite(number):
            raise CommandError("InvalidParams", "location elements must be finite.", 400)
        result.append(number)
    return result[0], result[1]


def _validate_node_properties(node: Any, properties: Any) -> dict[str, Any]:
    if properties is None:
        return {}
    if not isinstance(properties, dict):
        raise CommandError("InvalidParams", "properties must be an object/dict.", 400)
    converted: dict[str, Any] = {}
    for key, value in properties.items():
        if not isinstance(key, str) or not key:
            raise CommandError("InvalidParams", "Property names must be non-empty strings.", 400)
        prop = node.bl_rna.properties.get(key)
        if prop is None or prop.is_readonly:
            raise CommandError(
                "InvalidParams",
                f"Invalid or read-only property '{key}' for node '{node.name}' "
                f"({node.bl_idname}).",
                400,
            )
        try:
            converted[key] = _validate_rna_value(prop, value, "Node", key)
        except CommandError as exc:
            raise CommandError(
                "InvalidParams",
                f"Invalid value for node property '{key}' on '{node.name}': {exc.message}",
                400,
            ) from exc
    return converted


def create_node(params: dict[str, Any]) -> dict[str, Any]:
    obj = _object(params.get("object_name"))
    modifier, group = _geonode_modifier_and_group(obj, params.get("modifier_name"))
    raw_type = params.get("node_type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        raise CommandError("InvalidParams", "node_type must be a non-empty string.", 400)
    node_type = raw_type.strip()
    raw_name = params.get("node_name")
    if raw_name is not None and (not isinstance(raw_name, str) or not raw_name.strip()):
        raise CommandError("InvalidParams", "node_name must be non-empty when provided.", 400)
    location = _validate_node_location(params.get("location", (0.0, 0.0)))
    properties = params.get("properties", {})
    if properties is None:
        properties = {}
    owned = _geonode_created_nodes(group)
    existing = None
    if raw_name is not None:
        existing = group.nodes.get(raw_name)
        if existing is not None:
            if raw_name not in owned:
                raise CommandError(
                    "NameConflict",
                    f"Node '{raw_name}' already exists in group '{group.name}' and was "
                    "not created by create_node.",
                    400,
                )
            if existing.bl_idname != node_type:
                raise CommandError(
                    "InvalidParams",
                    f"Node '{raw_name}' exists with type {existing.bl_idname}, not {node_type}.",
                    400,
                )
    reused = existing is not None
    if reused:
        node = existing
        converted = _validate_node_properties(node, properties)
        old_props = {key: getattr(node, key) for key in converted}
        old_location = tuple(node.location)
        try:
            node.location = location
            for key, value in converted.items():
                setattr(node, key, value)
        except Exception as exc:
            node.location = old_location
            for key, value in old_props.items():
                with contextlib.suppress(Exception):
                    setattr(node, key, value)
            raise CommandError(
                "InvalidParams", f"Could not update node '{node.name}': {exc}", 400
            ) from exc
    else:
        if raw_name is None:
            candidate = node_type
            if group.nodes.get(candidate) is not None:
                index = 2
                while group.nodes.get(f"{node_type}_MCP_{index}") is not None:
                    index += 1
                candidate = f"{node_type}_MCP_{index}"
        else:
            candidate = raw_name
        try:
            node = group.nodes.new(node_type)
            node.name = candidate
        except Exception as exc:
            raise CommandError(
                "InvalidParams",
                f"Node type '{node_type}' is not valid in GeometryNodeTree: {exc}",
                400,
            ) from exc
        try:
            converted = _validate_node_properties(node, properties)
            node.location = location
            for key, value in converted.items():
                setattr(node, key, value)
        except Exception:
            with contextlib.suppress(Exception):
                group.nodes.remove(node)
            raise
        owned.append(node.name)
        _save_geonode_created_nodes(group, owned)
    _refresh_all_node_group_users(group)
    shared = _node_group_shared_fields(group, obj, affects_all_users=True)
    shared["warnings"] = list(shared.get("warnings", []))
    actual_props = {
        key: _modifier_property_json(getattr(node, key)) for key in converted
    }
    response = {
        "object_name": obj.name,
        "modifier_name": modifier.name,
        "node_group": group.name,
        "node_name": node.name,
        "node_type": node.bl_idname,
        "location": [float(node.location[0]), float(node.location[1])],
        "properties": actual_props,
        "created": not reused,
        "reused": reused,
    }
    response.update(shared)
    return response


def _socket_type_name(socket: Any) -> str:
    raw = str(getattr(socket, "type", "") or getattr(socket, "bl_idname", "")).upper()
    mapping = {
        "VALUE": "VALUE", "FLOAT": "VALUE", "NODESOCKETFLOAT": "VALUE",
        "INT": "INT", "NODESOCKETINT": "INT",
        "BOOLEAN": "BOOLEAN", "BOOL": "BOOLEAN", "NODESOCKETBOOL": "BOOLEAN",
        "VECTOR": "VECTOR", "NODESOCKETVECTOR": "VECTOR",
        "RGBA": "RGBA", "COLOR": "RGBA", "NODESOCKETCOLOR": "RGBA",
        "STRING": "STRING", "NODESOCKETSTRING": "STRING",
        "OBJECT": "OBJECT", "NODESOCKETOBJECT": "OBJECT",
        "COLLECTION": "COLLECTION", "NODESOCKETCOLLECTION": "COLLECTION",
        "MATERIAL": "MATERIAL", "NODESOCKETMATERIAL": "MATERIAL",
        "MENU": "MENU", "NODESOCKETMENU": "MENU",
        "GEOMETRY": "GEOMETRY", "NODESOCKETGEOMETRY": "GEOMETRY",
    }
    return mapping.get(raw, raw)


def _resolve_node_socket(
    sockets: Any, ref: Any, node_name: str, direction: str
) -> tuple[Any, int]:
    label = "from_socket" if direction == "output" else "to_socket"
    if isinstance(ref, bool):
        raise CommandError("InvalidParams", f"{label} must be a name or integer index.", 400)
    if isinstance(ref, int):
        if ref < 0 or ref >= len(sockets):
            raise CommandError(
                "InvalidParams",
                f"Socket index {ref} is out of range for {direction}s on node '{node_name}' "
                f"(count {len(sockets)}).",
                400,
            )
        return sockets[ref], ref
    if isinstance(ref, str) and ref.strip():
        matches = [(index, socket) for index, socket in enumerate(sockets) if socket.name == ref]
        if not matches:
            raise CommandError(
                "InvalidParams",
                f"Socket '{ref}' not found among {direction}s on node '{node_name}'.",
                400,
            )
        if len(matches) == 1:
            return matches[0][1], matches[0][0]
        enabled = [(index, socket) for index, socket in matches if getattr(socket, "enabled", True)]
        if len(enabled) == 1:
            return enabled[0][1], enabled[0][0]
        raise CommandError(
            "InvalidParams",
            f"Socket name '{ref}' is ambiguous on node '{node_name}' "
            f"({len(matches)} matches); use a numeric index.",
            400,
        )
    raise CommandError("InvalidParams", f"{label} must be a non-empty name or index.", 400)


def _sockets_are_compatible(from_socket: Any, to_socket: Any) -> bool:
    from_type = _socket_type_name(from_socket)
    to_type = _socket_type_name(to_socket)
    if from_type == to_type:
        return True
    numeric = {"VALUE", "INT", "BOOLEAN", "VECTOR", "RGBA"}
    return from_type in numeric and to_type in numeric


def _group_has_link_path(group: Any, start_node: Any, target_node: Any) -> bool:
    stack = [start_node]
    visited: set[Any] = set()
    while stack:
        node = stack.pop()
        if node == target_node:
            return True
        if node in visited:
            continue
        visited.add(node)
        for link in group.links:
            if link.from_node == node:
                stack.append(link.to_node)
    return False


def connect_nodes(params: dict[str, Any]) -> dict[str, Any]:
    obj = _object(params.get("object_name"))
    modifier, group = _geonode_modifier_and_group(obj, params.get("modifier_name"))
    from_name = params.get("from_node")
    to_name = params.get("to_node")
    if not isinstance(from_name, str) or not from_name.strip():
        raise CommandError("InvalidParams", "from_node must be a non-empty string.", 400)
    if not isinstance(to_name, str) or not to_name.strip():
        raise CommandError("InvalidParams", "to_node must be a non-empty string.", 400)
    from_node = group.nodes.get(from_name)
    to_node = group.nodes.get(to_name)
    if from_node is None or to_node is None:
        missing = from_name if from_node is None else to_name
        raise CommandError("InvalidParams", f"Node '{missing}' not found in group '{group.name}'.", 400)
    out_socket, out_index = _resolve_node_socket(
        from_node.outputs, params.get("from_socket"), from_node.name, "output"
    )
    in_socket, in_index = _resolve_node_socket(
        to_node.inputs, params.get("to_socket"), to_node.name, "input"
    )
    if not _sockets_are_compatible(out_socket, in_socket):
        raise CommandError(
            "InvalidParams",
            f"Incompatible socket types: {_socket_type_name(out_socket)} "
            f"({from_node.name}.{out_socket.name}) cannot connect to "
            f"{_socket_type_name(in_socket)} ({to_node.name}.{in_socket.name}).",
            400,
        )
    exact = next(
        (
            link for link in group.links
            if link.from_node == from_node and link.from_socket == out_socket
            and link.to_node == to_node and link.to_socket == in_socket
        ),
        None,
    )
    shared = _node_group_shared_fields(group, obj, affects_all_users=True)
    if exact is not None:
        response = {
            "connected": True,
            "reused": True,
            "replaced_existing": False,
            "from_node": from_node.name,
            "from_socket": out_socket.name,
            "from_socket_index": out_index,
            "to_node": to_node.name,
            "to_socket": in_socket.name,
            "to_socket_index": in_index,
            "link_count": len(group.links),
        }
        response.update(shared)
        return response
    if from_node == to_node or _group_has_link_path(group, to_node, from_node):
        raise CommandError(
            "InvalidParams",
            f"Connecting {from_node.name}.{out_socket.name} to {to_node.name}.{in_socket.name} "
            "would create a cycle in the node graph.",
            400,
        )
    replacing_links = [
        link for link in group.links
        if link.to_node == to_node and link.to_socket == in_socket
    ]
    try:
        group.links.new(out_socket, in_socket)
    except Exception as exc:
        raise CommandError(
            "InvalidParams", f"Could not create link: {exc}", 400
        ) from exc
    _refresh_all_node_group_users(group)
    response = {
        "connected": True,
        "reused": False,
        "replaced_existing": bool(replacing_links),
        "replaced_links": len(replacing_links),
        "from_node": from_node.name,
        "from_socket": out_socket.name,
        "from_socket_index": out_index,
        "from_socket_type": _socket_type_name(out_socket),
        "to_node": to_node.name,
        "to_socket": in_socket.name,
        "to_socket_index": in_index,
        "to_socket_type": _socket_type_name(in_socket),
        "link_count": len(group.links),
    }
    response.update(shared)
    return response


def _normalize_socket_kind(raw: Any) -> str:
    text = str(raw or "").upper()
    mapping = {
        "VALUE": "VALUE", "FLOAT": "VALUE", "NODESOCKETFLOAT": "VALUE",
        "INT": "INT", "NODESOCKETINT": "INT",
        "BOOLEAN": "BOOLEAN", "BOOL": "BOOLEAN", "NODESOCKETBOOL": "BOOLEAN",
        "VECTOR": "VECTOR", "NODESOCKETVECTOR": "VECTOR",
        "RGBA": "RGBA", "COLOR": "RGBA", "NODESOCKETCOLOR": "RGBA",
        "STRING": "STRING", "NODESOCKETSTRING": "STRING",
        "OBJECT": "OBJECT", "NODESOCKETOBJECT": "OBJECT",
        "COLLECTION": "COLLECTION", "NODESOCKETCOLLECTION": "COLLECTION",
        "MATERIAL": "MATERIAL", "NODESOCKETMATERIAL": "MATERIAL",
        "MENU": "MENU", "NODESOCKETMENU": "MENU",
        "GEOMETRY": "GEOMETRY", "NODESOCKETGEOMETRY": "GEOMETRY",
    }
    return mapping.get(text, text)


def _convert_socket_value(kind: str, value: Any, label: str) -> Any:
    if kind == "GEOMETRY":
        raise CommandError(
            "InvalidParams",
            f"Invalid value for {label}: socket type GEOMETRY does not accept a "
            "default value.",
            400,
        )
    if kind in {"OBJECT", "COLLECTION", "MATERIAL"}:
        if value is None:
            return None
        if isinstance(value, str) and value.strip():
            datablocks = {
                "OBJECT": bpy.data.objects,
                "COLLECTION": bpy.data.collections,
                "MATERIAL": bpy.data.materials,
            }[kind]
            found = datablocks.get(value)
            if found is None and kind == "COLLECTION":
                scene = bpy.context.scene
                if scene is not None and scene.collection.name == value:
                    found = scene.collection
            if found is None:
                raise CommandError(
                    "InvalidParams",
                    f"Invalid value for {label}: {kind.title().lower()} '{value}' not found.",
                    400,
                )
            return found
        expected = {
            "OBJECT": bpy.types.Object,
            "COLLECTION": bpy.types.Collection,
            "MATERIAL": bpy.types.Material,
        }[kind]
        if isinstance(value, expected):
            return value
        raise CommandError(
            "InvalidParams",
            f"Invalid value for {label}: expected a {kind.lower()} name string or null.",
            400,
        )
    if value is None:
        raise CommandError("InvalidParams", f"Invalid value for {label}: value is required.", 400)
    if kind == "VALUE":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise CommandError("InvalidParams", f"Invalid value for {label}: expected float.", 400)
        number = float(value)
        if not math.isfinite(number):
            raise CommandError("InvalidParams", f"Invalid value for {label}: must be finite.", 400)
        return number
    if kind == "INT":
        if isinstance(value, bool) or not isinstance(value, int):
            raise CommandError("InvalidParams", f"Invalid value for {label}: expected int.", 400)
        return value
    if kind == "BOOLEAN":
        if not isinstance(value, bool):
            raise CommandError("InvalidParams", f"Invalid value for {label}: expected bool.", 400)
        return value
    if kind == "STRING":
        if not isinstance(value, str):
            raise CommandError("InvalidParams", f"Invalid value for {label}: expected string.", 400)
        return value
    if kind == "MENU":
        if not isinstance(value, str) or not value:
            raise CommandError(
                "InvalidParams", f"Invalid value for {label}: menu value must be non-empty string.", 400
            )
        return value
    if kind in {"VECTOR", "RGBA"}:
        if not isinstance(value, list | tuple):
            raise CommandError("InvalidParams", f"Invalid value for {label}: expected list.", 400)
        if kind == "VECTOR":
            if len(value) != 3:
                raise CommandError(
                    "InvalidParams", f"Invalid value for {label}: vector must have 3 numbers.", 400
                )
            expected_len = 3
        else:
            if len(value) not in {3, 4}:
                raise CommandError(
                    "InvalidParams", f"Invalid value for {label}: color must have 3 or 4 numbers.", 400
                )
            expected_len = 4
        numbers: list[float] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int | float):
                raise CommandError(
                    "InvalidParams", f"Invalid value for {label}: elements must be numbers.", 400
                )
            number = float(item)
            if not math.isfinite(number):
                raise CommandError(
                    "InvalidParams", f"Invalid value for {label}: elements must be finite.", 400
                )
            if kind == "RGBA" and not 0.0 <= number <= 1.0:
                raise CommandError(
                    "InvalidParams",
                    f"Invalid value for {label}: color elements must be in 0..1.",
                    400,
                )
            numbers.append(number)
        if kind == "RGBA" and len(numbers) == 3:
            numbers.append(1.0)
        if len(numbers) != expected_len:
            raise CommandError("InvalidParams", f"Invalid value for {label}.", 400)
        return numbers
    raise CommandError(
        "InvalidParams",
        f"Invalid value for {label}: unsupported socket type '{kind}'.",
        400,
    )


def _socket_value_json(value: Any) -> Any:
    return _json_safe_socket_value(value)


def set_node_input(params: dict[str, Any]) -> dict[str, Any]:
    obj = _object(params.get("object_name"))
    modifier, group = _geonode_modifier_and_group(obj, params.get("modifier_name"))
    node_name = params.get("node_name")
    if not isinstance(node_name, str) or not node_name.strip():
        raise CommandError("InvalidParams", "node_name must be a non-empty string.", 400)
    node = group.nodes.get(node_name)
    if node is None:
        raise CommandError(
            "InvalidParams", f"Node '{node_name}' not found in group '{group.name}'.", 400
        )
    ref = params.get("input_socket")
    if ref is None:
        ref = params.get("input_name")
    if ref is None:
        raise CommandError("InvalidParams", "input_socket is required.", 400)
    socket, socket_index = _resolve_node_socket(node.inputs, ref, node.name, "input")
    kind = _normalize_socket_kind(socket.type or socket.bl_idname)
    converted = _convert_socket_value(kind, params.get("value"), f"node input '{socket.name}'")
    old_value = getattr(socket, "default_value", None)
    if hasattr(old_value, "__iter__") and not isinstance(old_value, str | bytes):
        old_copy = list(old_value)
    else:
        old_copy = old_value
    try:
        socket.default_value = converted
    except Exception as exc:
        with contextlib.suppress(Exception):
            socket.default_value = old_copy
        raise CommandError(
            "InvalidParams",
            f"Invalid value for node input '{socket.name}' (type {kind}): {exc}",
            400,
        ) from exc
    linked = bool(getattr(socket, "is_linked", False))
    _refresh_all_node_group_users(group)
    shared = _node_group_shared_fields(group, obj, affects_all_users=True)
    warnings = list(shared.get("warnings", []))
    if linked:
        warnings.append(
            f"Socket '{socket.name}' is linked; its default_value has no effect on the "
            "evaluated result."
        )
    shared["warnings"] = warnings
    response = {
        "object_name": obj.name,
        "modifier_name": modifier.name,
        "node_group": group.name,
        "node_name": node.name,
        "socket": socket.name,
        "socket_name": socket.name,
        "socket_index": socket_index,
        "socket_type": kind,
        "value": _socket_value_json(getattr(socket, "default_value", None)),
        "linked": linked,
        "warning": warnings[0] if warnings else None,
    }
    response.update(shared)
    return response


def _interface_input_items(group: Any) -> list[Any]:
    interface = getattr(group, "interface", None)
    if interface is None:
        return []
    items = getattr(interface, "items_tree", None)
    if items is None:
        raw_items = getattr(interface, "items", [])
        items = raw_items() if callable(raw_items) else raw_items
    return [item for item in items if getattr(item, "item_type", "SOCKET") == "SOCKET"]


def _modifier_input_entry(modifier: Any, identifier: str) -> Any | None:
    props = getattr(modifier, "properties", None)
    inputs = getattr(props, "inputs", None) if props is not None else None
    if inputs is None:
        return None
    with contextlib.suppress(Exception):
        return getattr(inputs, identifier)
    with contextlib.suppress(Exception):
        return inputs[identifier]
    return None


def set_geonode_input(params: dict[str, Any]) -> dict[str, Any]:
    obj = _object(params.get("object_name"))
    modifier, group = _geonode_modifier_and_group(obj, params.get("modifier_name"))
    input_name = params.get("input_name")
    if not isinstance(input_name, str) or not input_name.strip():
        raise CommandError("InvalidParams", "input_name must be a non-empty string.", 400)
    matches = [
        item for item in _interface_input_items(group)
        if getattr(item, "in_out", None) == "INPUT" and item.name == input_name
    ]
    if not matches and getattr(group, "interface", None) is None:
        old_item = group.inputs.get(input_name) if hasattr(group, "inputs") else None
        if old_item is not None:
            matches = [old_item]
    if not matches:
        raise CommandError(
            "InvalidParams",
            f"Group input '{input_name}' not found in group '{group.name}'.",
            400,
        )
    if len(matches) > 1:
        raise CommandError(
            "InvalidParams",
            f"Group input name '{input_name}' is ambiguous on group '{group.name}'.",
            400,
        )
    item = matches[0]
    identifier = item.identifier
    socket_type = getattr(item, "socket_type", "NodeSocketFloat")
    kind = _normalize_socket_kind(socket_type)
    converted = _convert_socket_value(
        kind, params.get("value"), f"Geometry Nodes input '{input_name}'"
    )
    entry = _modifier_input_entry(modifier, identifier)
    if entry is not None:
        try:
            if kind in {"OBJECT", "COLLECTION", "MATERIAL"}:
                entry["value"] = converted
            elif kind in {"VECTOR", "RGBA"}:
                try:
                    entry["value"] = list(converted)
                except Exception:
                    entry["value"] = tuple(converted)
            else:
                entry["value"] = converted
        except Exception as exc:
            raise CommandError(
                "InvalidParams",
                f"Invalid value for Geometry Nodes input '{input_name}': {exc}",
                400,
            ) from exc
        try:
            raw_value = entry.get("value") if hasattr(entry, "get") else entry["value"]
        except Exception:
            raw_value = None
        actual = _socket_value_json(raw_value)
    else:
        try:
            modifier[identifier] = converted
        except Exception as exc:
            raise CommandError(
                "InvalidParams",
                f"Invalid value for Geometry Nodes input '{input_name}': {exc}",
                400,
            ) from exc
        actual = _socket_value_json(converted)
    with contextlib.suppress(Exception):
        obj.update_tag()
    if obj.type == "MESH" and getattr(obj, "data", None) is not None:
        with contextlib.suppress(Exception):
            obj.data.update()
    bpy.context.view_layer.update()
    shared = _node_group_shared_fields(group, obj, affects_all_users=False)
    warnings = list(shared.get("warnings", []))
    shared["warnings"] = warnings
    response = {
        "object_name": obj.name,
        "modifier_name": modifier.name,
        "node_group": group.name,
        "input_name": input_name,
        "input_identifier": identifier,
        "socket_type": kind,
        "value": actual,
        "modifier_only": True,
        "warning": warnings[0] if warnings else None,
    }
    response.update(shared)
    return response


def _socket_index(sockets: Any, socket: Any) -> int | None:
    for index, candidate in enumerate(sockets):
        if candidate == socket:
            return index
    return None


def list_nodes(params: dict[str, Any]) -> dict[str, Any]:
    obj = _object(params.get("object_name"))
    modifier, group = _geonode_modifier_and_group(
        obj, params.get("modifier_name"), required=False
    )
    raw_links = params.get("include_links", True)
    include_links = True if raw_links is None else raw_links
    if not isinstance(include_links, bool):
        raise CommandError("InvalidParams", "include_links must be boolean.", 400)
    raw_defaults = params.get("include_socket_defaults", True)
    include_defaults = True if raw_defaults is None else raw_defaults
    if not isinstance(include_defaults, bool):
        raise CommandError("InvalidParams", "include_socket_defaults must be boolean.", 400)
    if modifier is None or group is None:
        return {"nodes": [], "links": []}
    nodes_list: list[dict[str, Any]] = []
    for node in group.nodes:
        node_info: dict[str, Any] = {
            "name": node.name,
            "type": node.bl_idname,
            "label": node.label,
            "location": [float(node.location[0]), float(node.location[1])],
        }
        inputs_info = []
        outputs_info = []
        for socket in node.inputs:
            entry = {
                "name": socket.name,
                "identifier": socket.identifier,
                "type": _socket_type_name(socket),
                "is_linked": bool(getattr(socket, "is_linked", False)),
            }
            if include_defaults:
                entry["default_value"] = _socket_value_json(
                    getattr(socket, "default_value", None)
                )
            inputs_info.append(entry)
        for socket in node.outputs:
            entry = {
                "name": socket.name,
                "identifier": socket.identifier,
                "type": _socket_type_name(socket),
                "is_linked": bool(getattr(socket, "is_linked", False)),
            }
            if include_defaults:
                entry["default_value"] = _socket_value_json(
                    getattr(socket, "default_value", None)
                )
            outputs_info.append(entry)
        if include_defaults:
            node_info["inputs"] = inputs_info
            node_info["outputs"] = outputs_info
        nodes_list.append(node_info)
    links_list: list[dict[str, Any]] = []
    if include_links:
        for link in group.links:
            links_list.append({
                "from_node": link.from_node.name,
                "from_socket": link.from_socket.name,
                "from_socket_index": _socket_index(link.from_node.outputs, link.from_socket),
                "to_node": link.to_node.name,
                "to_socket": link.to_socket.name,
                "to_socket_index": _socket_index(link.to_node.inputs, link.to_socket),
            })
    return {"nodes": nodes_list, "links": links_list}


_L12_DATA_ATTRS = (
    "objects",
    "meshes",
    "materials",
    "images",
    "collections",
    "curves",
    "actions",
    "node_groups",
    "cameras",
    "lights",
    "libraries",
)


def _l12_snapshot_names() -> dict[str, set[str]]:
    snapshot: dict[str, set[str]] = {}
    for attr in _L12_DATA_ATTRS:
        category = getattr(bpy.data, attr, None)
        snapshot[attr] = {item.name for item in category} if category is not None else set()
    return snapshot


def _l12_rollback_names(before: dict[str, set[str]]) -> None:
    for attr, remove_order in (
        ("objects", "remove"),
        ("collections", "remove"),
        ("curves", "remove"),
        ("meshes", "remove"),
        ("materials", "remove"),
        ("images", "remove"),
        ("actions", "remove"),
        ("node_groups", "remove"),
        ("cameras", "remove"),
        ("lights", "remove"),
        ("libraries", "remove"),
    ):
        category = getattr(bpy.data, attr, None)
        if category is None:
            continue
        for item in list(category):
            if item.name in before.get(attr, set()):
                continue
            with contextlib.suppress(Exception):
                getattr(category, remove_order)(item)
    with contextlib.suppress(Exception):
        bpy.context.view_layer.update()


def _l12_new_names(before: dict[str, set[str]]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for attr in _L12_DATA_ATTRS:
        category = getattr(bpy.data, attr, None)
        if category is None:
            continue
        new_names = sorted(
            item.name for item in category if item.name not in before.get(attr, set())
        )
        if new_names:
            result[attr] = new_names
    return result


def _l12_import_operators() -> dict[str, tuple[Any, tuple[str, ...]]]:
    operators: dict[str, tuple[Any, tuple[str, ...]]] = {}
    import_scene = bpy.ops.import_scene
    import_mesh = getattr(bpy.ops, "import_mesh", None)
    wm = bpy.ops.wm
    if "fbx" in dir(import_scene):
        operators["FBX"] = (import_scene.fbx, (".fbx",))
    if "obj_import" in dir(wm):
        operators["OBJ"] = (wm.obj_import, (".obj",))
    elif "obj" in dir(import_scene):
        operators["OBJ"] = (import_scene.obj, (".obj",))
    if "gltf" in dir(import_scene):
        operators["GLTF"] = (import_scene.gltf, (".gltf",))
        operators["GLB"] = (import_scene.gltf, (".glb",))
    if "stl_import" in dir(wm):
        operators["STL"] = (wm.stl_import, (".stl",))
    elif import_mesh is not None and "stl" in dir(import_mesh):
        operators["STL"] = (import_mesh.stl, (".stl",))
    if "ply_import" in dir(wm):
        operators["PLY"] = (wm.ply_import, (".ply",))
    elif import_mesh is not None and "ply" in dir(import_mesh):
        operators["PLY"] = (import_mesh.ply, (".ply",))
    if "alembic_import" in dir(wm):
        operators["ABC"] = (wm.alembic_import, (".abc",))
    if "usd_import" in dir(wm):
        operators["USD"] = (wm.usd_import, (".usd", ".usda", ".usdc", ".usdz"))
    import_curve = getattr(bpy.ops, "import_curve", None)
    if import_curve is not None and "svg" in dir(import_curve):
        operators["SVG"] = (import_curve.svg, (".svg",))
    return operators


def _l12_resolve_format(
    file_path: str,
    raw_format: Any,
    mode: str,
    operators: dict[str, tuple[Any, tuple[str, ...]]],
) -> tuple[str, Any]:
    available = sorted(operators)
    if raw_format is None:
        raw_format = "AUTO"
    if not isinstance(raw_format, str) or not raw_format.strip():
        raise CommandError("InvalidParams", f"file_format must be a string or null for {mode}.", 400)
    requested = raw_format.upper()
    ext = os.path.splitext(file_path)[1].lower()
    ext_map: dict[str, str] = {}
    for fmt, (_operator, extensions) in operators.items():
        for extension in extensions:
            ext_map[extension] = fmt
    if requested == "AUTO":
        fmt = ext_map.get(ext)
        if fmt is None or fmt not in operators:
            raise CommandError(
                "InvalidParams",
                f"Could not determine {mode} format from extension '{ext or '(none)'}'. "
                f"Available formats: {', '.join(available)}.",
                400,
            )
    else:
        fmt = requested
        if fmt not in operators:
            raise CommandError(
                "UnsupportedFormat",
                f"{mode.capitalize()} format '{fmt}' is not available in this Blender version. "
                f"Available formats: {', '.join(available)}.",
                400,
            )
    operator, extensions = operators[fmt]
    if ext not in extensions:
        expected = ", ".join(extensions)
        raise CommandError(
            "InvalidParams",
            f"file_format {fmt} does not match extension '{ext or '(none)'}' for "
            f"'{os.path.basename(file_path)}' ({mode}); expected {expected}.",
            400,
        )
    return fmt, operator


def _l12_validate_options(
    operator: Any,
    raw_options: Any,
    reserved: set[str],
    *,
    reserved_reason: str,
) -> dict[str, Any]:
    if raw_options is None:
        return {}
    if not isinstance(raw_options, dict):
        raise CommandError("InvalidParams", "options must be a JSON object/dict or null.", 400)
    rna_type = operator.get_rna_type()
    props = {
        prop.identifier: prop
        for prop in rna_type.properties
        if prop.identifier not in {"rna_type", "filepath", "directory", "files"}
    }
    cleaned: dict[str, Any] = {}
    for key, value in raw_options.items():
        if not isinstance(key, str) or not key:
            raise CommandError("InvalidParams", "options keys must be non-empty strings.", 400)
        if key in reserved:
            raise CommandError(
                "InvalidParams",
                f"options cannot set '{key}': {reserved_reason}.",
                400,
            )
        prop = props.get(key)
        if prop is None:
            valid = ", ".join(sorted(props))
            raise CommandError(
                "InvalidParams",
                f"Unknown option '{key}' for {rna_type.identifier}. Valid options: {valid}.",
                400,
            )
        try:
            converted = _validate_rna_value(prop, value, "Option", key)
        except CommandError as exc:
            raise CommandError(
                "InvalidParams",
                f"Invalid value for option '{key}': {exc.message}",
                400,
            ) from exc
        cleaned[key] = converted
    return cleaned


def import_file(params: dict[str, Any]) -> dict[str, Any]:
    """Import a supported 3D file with validation, rollback and collection control."""
    file_path = params.get("file_path")
    if not isinstance(file_path, str) or not file_path.strip():
        raise CommandError("InvalidParams", "file_path must be a non-empty string.", 400)
    raw_collection = params.get("collection_name")
    if raw_collection is not None and (
        not isinstance(raw_collection, str) or not raw_collection.strip()
    ):
        raise CommandError("InvalidParams", "collection_name must be a non-empty string or null.", 400)
    operators = _l12_import_operators()
    fmt, import_operator = _l12_resolve_format(
        file_path, params.get("file_format"), "import", operators
    )
    options = _l12_validate_options(
        import_operator,
        params.get("options"),
        {"filepath", "directory", "files"},
        reserved_reason="use the file_path parameter instead",
    )
    absolute = os.path.abspath(file_path)
    if not os.path.isfile(absolute):
        raise CommandError("FileNotFound", f"Import file does not exist: '{file_path}'.", 404)
    if os.path.getsize(absolute) <= 0:
        raise CommandError("EmptyFile", f"Import file is empty: '{file_path}'.", 400)
    scene = bpy.context.scene
    old_frame = scene.frame_current
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    before = _l12_snapshot_names()
    call_kwargs = {"filepath": absolute, **options}
    try:
        operator_result = import_operator(**call_kwargs)
        if operator_result and "FINISHED" not in operator_result:
            raise CommandError(
                "ImportFailed",
                f"Blender did not import '{file_path}' as {fmt} "
                f"(operator result: {sorted(operator_result)}).",
                400,
            )
    except Exception as exc:
        _l12_rollback_names(before)
        _restore_selection(old_selected, old_active)
        with contextlib.suppress(Exception):
            scene.frame_set(old_frame)
        if isinstance(exc, CommandError):
            raise
        raise CommandError(
            "ImportFailed",
            f"Blender could not import '{file_path}' as {fmt}: {exc}",
            400,
        ) from exc
    new_names = _l12_new_names(before)
    new_object_names = new_names.get("objects", [])
    new_objects = [bpy.data.objects[name] for name in new_object_names if name in bpy.data.objects]
    other_data = {key: value for key, value in new_names.items() if key != "objects"}
    warnings: list[str] = []
    if not new_objects:
        if other_data:
            warnings.append(
                "Import produced 0 objects but loaded other data: "
                + ", ".join(f"{key}={len(value)}" for key, value in other_data.items())
            )
        else:
            _l12_rollback_names(before)
            _restore_selection(old_selected, old_active)
            with contextlib.suppress(Exception):
                scene.frame_set(old_frame)
            raise CommandError(
                "ImportEmpty",
                f"No objects were imported from '{file_path}' ({fmt}); the file may be empty, "
                "corrupt or contain no supported geometry. No data was left behind.",
                400,
            )
    actual_collection = None
    if raw_collection is not None and new_objects:
        collection = _l11_get_or_create_collection(
            raw_collection, f"io_import:{raw_collection}"
        )
        if collection.name not in scene.collection.children:
            with contextlib.suppress(Exception):
                scene.collection.children.link(collection)
        for obj in new_objects:
            if collection not in obj.users_collection:
                collection.objects.link(obj)
            for owner in list(obj.users_collection):
                if owner != collection:
                    owner.objects.unlink(obj)
        for new_col_name in sorted(new_names.get("collections", []), reverse=True):
            if new_col_name == collection.name:
                continue
            new_col = bpy.data.collections.get(new_col_name)
            if new_col is not None and not new_col.objects and not new_col.children:
                with contextlib.suppress(Exception):
                    bpy.data.collections.remove(new_col)
        actual_collection = collection.name
    with contextlib.suppress(Exception):
        scene.frame_set(old_frame)
    bpy.context.view_layer.update()
    active = bpy.context.view_layer.objects.active
    return {
        "file_path": file_path,
        "format": fmt,
        "imported_count": len(new_objects),
        "imported_objects": [obj.name for obj in new_objects],
        "imported_other": other_data,
        "collection": actual_collection,
        "selected_objects": sorted(obj.name for obj in bpy.context.selected_objects),
        "active_object": active.name if active is not None else None,
        "options_used": options,
        "warnings": warnings,
        "warning": warnings[0] if warnings else None,
    }


def _l12_export_operators() -> dict[str, tuple[Any, tuple[str, ...]]]:
    operators: dict[str, tuple[Any, tuple[str, ...]]] = {}
    export_scene = bpy.ops.export_scene
    export_mesh = getattr(bpy.ops, "export_mesh", None)
    wm = bpy.ops.wm
    if "fbx" in dir(export_scene):
        operators["FBX"] = (export_scene.fbx, (".fbx",))
    if "obj_export" in dir(wm):
        operators["OBJ"] = (wm.obj_export, (".obj",))
    elif "obj" in dir(export_scene):
        operators["OBJ"] = (export_scene.obj, (".obj",))
    if "gltf" in dir(export_scene):
        operators["GLTF"] = (export_scene.gltf, (".gltf",))
        operators["GLB"] = (export_scene.gltf, (".glb",))
    if "stl_export" in dir(wm):
        operators["STL"] = (wm.stl_export, (".stl",))
    elif export_mesh is not None and "stl" in dir(export_mesh):
        operators["STL"] = (export_mesh.stl, (".stl",))
    if "ply_export" in dir(wm):
        operators["PLY"] = (wm.ply_export, (".ply",))
    elif export_mesh is not None and "ply" in dir(export_mesh):
        operators["PLY"] = (export_mesh.ply, (".ply",))
    if "alembic_export" in dir(wm):
        operators["ABC"] = (wm.alembic_export, (".abc",))
    if "usd_export" in dir(wm):
        operators["USD"] = (wm.usd_export, (".usd", ".usda", ".usdc", ".usdz"))
    return operators


def _l12_cleanup_created_dirs(created_dirs: list[str]) -> None:
    for directory in reversed(created_dirs):
        with contextlib.suppress(Exception):
            os.rmdir(directory)


def export_file(params: dict[str, Any]) -> dict[str, Any]:
    """Export selected/all exportable objects via temp files with full validation."""
    file_path = params.get("file_path")
    if not isinstance(file_path, str) or not file_path.strip():
        raise CommandError("InvalidParams", "file_path must be a non-empty string.", 400)
    raw_selected = params.get("selected_only", False)
    if raw_selected is None:
        raw_selected = False
    if not isinstance(raw_selected, bool):
        raise CommandError("InvalidParams", "selected_only must be a boolean or null.", 400)
    selected_only = raw_selected
    if selected_only and not bpy.context.selected_objects:
        raise CommandError(
            "NoSelection",
            "selected_only=True requires at least one selected object; select objects "
            "before exporting. No file was created or modified.",
            400,
        )
    raw_apply = params.get("apply_modifiers", True)
    if raw_apply is None:
        raw_apply = True
    if not isinstance(raw_apply, bool):
        raise CommandError("InvalidParams", "apply_modifiers must be a boolean or null.", 400)
    raw_tri = params.get("triangulate", False)
    if raw_tri is None:
        raw_tri = False
    if not isinstance(raw_tri, bool):
        raise CommandError("InvalidParams", "triangulate must be a boolean or null.", 400)
    geometry_types = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
    geometry_only = {"OBJ", "STL", "PLY"}
    raw_format_value = params.get("file_format")
    raw_format = (
        "AUTO"
        if raw_format_value is None
        else raw_format_value.upper()
        if isinstance(raw_format_value, str)
        else raw_format_value
    )
    if selected_only and isinstance(raw_format, str) and raw_format in geometry_only:
        target_now = list(bpy.context.selected_objects)
        geometry_now = [obj for obj in target_now if obj.type in geometry_types]
        if target_now and not geometry_now:
            selected_types = sorted({obj.type for obj in target_now}) or ["NONE"]
            raise CommandError(
                "NoExportableGeometry",
                f"selected_only=True for {raw_format} requires at least one selected "
                f"geometry object (MESH/CURVE/SURFACE/FONT/META); selected objects are "
                f"{selected_types}. Cameras are not exported by {raw_format}. No file was "
                "created or modified.",
                400,
            )
    operators = _l12_export_operators()
    fmt, export_operator = _l12_resolve_format(
        file_path, params.get("file_format"), "export", operators
    )
    selection_reserved = {
        "use_selection",
        "export_selected_objects",
        "selected_objects_only",
        "selected",
    }
    options = _l12_validate_options(
        export_operator,
        params.get("options"),
        {"filepath", "directory", "files"} | selection_reserved,
        reserved_reason="use file_path and selected_only parameters instead",
    )
    scene = bpy.context.scene
    target_objects = (
        list(bpy.context.selected_objects)
        if selected_only
        else list(scene.objects)
    )
    if fmt in geometry_only and selected_only and target_objects:
        valid_objects = [obj for obj in target_objects if obj.type in geometry_types]
        if not valid_objects:
            selected_types = sorted({obj.type for obj in target_objects}) or ["NONE"]
            raise CommandError(
                "NoExportableGeometry",
                f"selected_only=True for {fmt} requires at least one selected geometry "
                f"object (MESH/CURVE/SURFACE/FONT/META); selected objects are "
                f"{selected_types}. Cameras are not exported by {fmt}. No file was created "
                "or modified.",
                400,
            )
    elif fmt in geometry_only:
        valid_objects = [obj for obj in target_objects if obj.type in geometry_types]
    else:
        valid_objects = list(target_objects)
    if not valid_objects:
        raise CommandError(
            "NoExportableObjects",
            f"No exportable objects found for {fmt} export; nothing was written. "
            "Create geometry/objects or change selected_only.",
            400,
        )
    absolute = os.path.abspath(file_path)
    target_path = Path(absolute)
    parent = target_path.parent
    created_dirs: list[str] = []
    warnings: list[str] = []
    to_create: list[Path] = []
    probe = parent
    while not probe.exists():
        to_create.append(probe)
        if probe.parent == probe:
            break
        probe = probe.parent
    try:
        for directory in reversed(to_create):
            directory.mkdir()
            created_dirs.append(str(directory))
    except Exception as exc:
        _l12_cleanup_created_dirs(created_dirs)
        raise CommandError(
            "ExportFailed", f"Could not create output directory '{parent}': {exc}", 400
        ) from exc
    if created_dirs:
        message = f"Created output directory: {parent}"
        warnings.append(message)
    rna_props = {
        prop.identifier: prop for prop in export_operator.get_rna_type().properties
    }
    opts = dict(options)
    if fmt == "FBX":
        selection_kwargs = {"use_selection": selected_only}
    elif fmt == "OBJ":
        if "obj_export" in dir(bpy.ops.wm):
            selection_kwargs = {"export_selected_objects": selected_only}
        else:
            selection_kwargs = {"use_selection": selected_only}
    elif fmt in ("GLTF", "GLB"):
        selection_kwargs = {
            "export_format": "GLB" if fmt == "GLB" else "GLTF_SEPARATE",
            "use_selection": selected_only,
        }
    elif fmt == "STL":
        if "stl_export" in dir(bpy.ops.wm):
            selection_kwargs = {"export_selected_objects": selected_only}
        else:
            selection_kwargs = {"use_selection": selected_only}
    elif fmt == "PLY":
        if "ply_export" in dir(bpy.ops.wm):
            selection_kwargs = {"export_selected_objects": selected_only}
        else:
            selection_kwargs = {"use_selection": selected_only}
    elif fmt == "ABC":
        selection_kwargs = {"selected": selected_only}
    else:
        selection_kwargs = {"selected_objects_only": selected_only}

    def set_export_option(
        option_name: str, value: Any, candidates: tuple[str, ...]
    ) -> None:
        if any(candidate in opts for candidate in candidates):
            return
        for candidate in candidates:
            if candidate in rna_props:
                opts[candidate] = value
                return
        if value:
            warnings.append(f"{fmt} exporter does not support {option_name}.")

    set_export_option(
        "apply_modifiers",
        raw_apply,
        ("apply_modifiers", "use_mesh_modifiers", "export_apply"),
    )
    set_export_option(
        "triangulate",
        raw_tri,
        (
            "export_triangulated_mesh",
            "use_triangles",
            "triangulate_meshes",
            "triangulate",
        ),
    )
    import shutil

    temp_dir = parent / f".mcp_l12_tmp_{os.getpid()}_{id(params):x}"
    with contextlib.suppress(Exception):
        shutil.rmtree(temp_dir, ignore_errors=True)
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_path = temp_dir / target_path.name
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    old_frame = scene.frame_current
    old_mode = old_active.mode if old_active is not None else "OBJECT"
    mode_switched = False
    exported_ok = False
    try:
        if old_mode != "OBJECT" and old_active is not None:
            bpy.ops.object.mode_set(mode="OBJECT")
            mode_switched = True
        call_kwargs = {
            **selection_kwargs,
            **opts,
            "filepath": str(temp_path),
        }
        try:
            export_result = export_operator(**call_kwargs)
            if export_result and "FINISHED" not in export_result:
                raise CommandError(
                    "ExportFailed",
                    f"Blender did not export '{file_path}' as {fmt} "
                    f"(operator result: {sorted(export_result)}).",
                    400,
                )
        except Exception as exc:
            if isinstance(exc, CommandError):
                raise
            raise CommandError(
                "ExportFailed",
                f"Blender could not export '{file_path}' as {fmt}: {exc}",
                400,
            ) from exc
        temp_files = sorted(item for item in temp_dir.rglob("*") if item.is_file())
        if not temp_path.is_file():
            raise CommandError(
                "ExportFailed",
                f"{fmt} exporter did not create any output file for '{file_path}'.",
                400,
            )
        for item in temp_files:
            relative = item.relative_to(temp_dir)
            final_path = parent / relative
            final_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(item, final_path)
        exported_ok = True
    except Exception:
        with contextlib.suppress(Exception):
            shutil.rmtree(temp_dir, ignore_errors=True)
        if not exported_ok:
            _l12_cleanup_created_dirs(created_dirs)
        raise
    finally:
        with contextlib.suppress(Exception):
            shutil.rmtree(temp_dir, ignore_errors=True)
        _restore_selection(old_selected, old_active)
        if mode_switched and old_active is not None:
            with contextlib.suppress(Exception):
                bpy.context.view_layer.objects.active = old_active
                old_active.select_set(True)
                bpy.ops.object.mode_set(mode=old_mode)
        with contextlib.suppress(Exception):
            scene.frame_set(old_frame)
        with contextlib.suppress(Exception):
            bpy.context.view_layer.update()
    final_size = target_path.stat().st_size if target_path.is_file() else 0
    active = bpy.context.view_layer.objects.active
    return {
        "filepath": file_path,
        "absolute_path": str(target_path),
        "file_format": fmt,
        "file_size": int(final_size),
        "exported_objects": [obj.name for obj in valid_objects],
        "exported_count": len(valid_objects),
        "selected_only": selected_only,
        "apply_modifiers": raw_apply,
        "triangulate": raw_tri,
        "options_used": opts,
        "created_directories": created_dirs,
        "selected_objects": sorted(obj.name for obj in bpy.context.selected_objects),
        "active_object": active.name if active is not None else None,
        "frame": scene.frame_current,
        "warnings": warnings,
        "warning": warnings[0] if warnings else None,
    }


def _l12_load_image(image_path: Any, label: str = "image_path") -> tuple[str, Any]:
    if not isinstance(image_path, str) or not image_path.strip():
        raise CommandError("InvalidParams", f"{label} must be a non-empty string.", 400)
    absolute = os.path.abspath(image_path)
    if not os.path.isfile(absolute):
        raise CommandError("InvalidImage", f"Image file does not exist: '{image_path}'.", 400)
    if os.path.getsize(absolute) == 0:
        raise CommandError("InvalidImage", f"Image file is empty: '{image_path}'.", 400)
    try:
        image = bpy.data.images.load(absolute, check_existing=True)
    except Exception as exc:
        raise CommandError(
            "InvalidImage", f"Could not load image '{image_path}': {exc}", 400
        ) from exc
    if image.size[0] <= 0 or image.size[1] <= 0:
        raise CommandError(
            "InvalidImage", f"Image '{image_path}' has invalid dimensions.", 400
        )
    return absolute, image


def _l12_configure_image_plane_material(
    material: Any, image: Any, shader: str, use_alpha: bool
) -> None:
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    if shader == "PRINCIPLED":
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        if use_alpha and "Alpha" in bsdf.inputs:
            links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
        elif "Alpha" in bsdf.inputs:
            bsdf.inputs["Alpha"].default_value = 1.0
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    else:
        emission = nodes.new("ShaderNodeEmission")
        links.new(tex.outputs["Color"], emission.inputs["Color"])
        emission.inputs["Strength"].default_value = 1.0
        if use_alpha:
            transparent = nodes.new("ShaderNodeBsdfTransparent")
            mix = nodes.new("ShaderNodeMixShader")
            links.new(tex.outputs["Alpha"], mix.inputs[0])
            links.new(transparent.outputs[0], mix.inputs[1])
            links.new(emission.outputs[0], mix.inputs[2])
            links.new(mix.outputs[0], output.inputs["Surface"])
        else:
            links.new(emission.outputs[0], output.inputs["Surface"])
    material.diffuse_color = (1.0, 1.0, 1.0, 1.0)
    if use_alpha:
        with contextlib.suppress(Exception):
            material.blend_method = "BLEND"
        with contextlib.suppress(Exception):
            material.surface_render_method = "DITHERED"
    else:
        with contextlib.suppress(Exception):
            material.blend_method = "OPAQUE"
    material["mcp:image_plane_material"] = True
    material["mcp:image_plane_shader"] = shader
    material["mcp:image_plane_use_alpha"] = bool(use_alpha)


def _l12_fill_plane_mesh(mesh: Any, width: float, height: float) -> None:
    mesh.clear_geometry()
    hw, hh = width / 2.0, height / 2.0
    mesh.from_pydata(
        [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)],
        [],
        [(0, 1, 2, 3)],
    )
    mesh.update()
    uv_layer = mesh.uv_layers.get("UVMap") or mesh.uv_layers.new(name="UVMap")
    coords = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    for loop in mesh.loops:
        uv_layer.data[loop.index].uv = coords[loop.vertex_index]


def _l12_allocate_material_name(preferred: str) -> str:
    if bpy.data.materials.get(preferred) is None:
        return preferred
    for suffix in range(1, 10000):
        candidate = f"{preferred}_MCP" if suffix == 1 else f"{preferred}_MCP_{suffix}"
        if bpy.data.materials.get(candidate) is None:
            return candidate
    return f"{preferred}_MCP_{id(object()):x}"


def import_image_as_plane(params: dict[str, Any]) -> dict[str, Any]:
    """Import an image as a marked, aspect-correct plane without enabling addons."""
    raw_name = params.get("name")
    if raw_name is None:
        requested_name = "ImagePlane"
    elif not isinstance(raw_name, str) or not raw_name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string or null.", 400)
    else:
        requested_name = raw_name.strip()
    raw_location = params.get("location", (0.0, 0.0, 0.0))
    location = (0.0, 0.0, 0.0) if raw_location is None else _l11_safe_vector(
        raw_location, "location", 3
    )
    raw_rotation = params.get("rotation", (0.0, 0.0, 0.0))
    rotation = (0.0, 0.0, 0.0) if raw_rotation is None else _l11_safe_vector(
        raw_rotation, "rotation", 3
    )
    raw_size = params.get("size", 1.0)
    size = 1.0 if raw_size is None else _l11_require_number(
        raw_size, "size", minimum=0.0, strict_min=True
    )
    use_alpha = _l11_optional_bool(params, "use_alpha", True)
    raw_shader = params.get("shader", "PRINCIPLED")
    if raw_shader is None:
        raw_shader = "PRINCIPLED"
    if not isinstance(raw_shader, str) or raw_shader.upper() not in {
        "PRINCIPLED", "SHADELESS", "EMISSION",
    }:
        raise CommandError(
            "InvalidParams", "shader must be PRINCIPLED, SHADELESS, or EMISSION.", 400
        )
    shader = raw_shader.upper()
    image_path = params.get("image_path")
    if not isinstance(image_path, str) or not image_path.strip():
        raise CommandError("InvalidParams", "image_path must be a non-empty string.", 400)
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    scene = bpy.context.scene
    before = _l12_snapshot_names()
    try:
        absolute, image = _l12_load_image(image_path, "image_path")
        key = f"{requested_name}|{absolute}"
        existing = next(
            (
                obj for obj in bpy.data.objects
                if obj.type == "MESH"
                and obj.get("mcp:image_plane") is True
                and obj.get("mcp:image_plane_key") == key
            ),
            None,
        )
        reused = existing is not None
        if existing is not None:
            obj = existing
            if not obj.users_collection:
                scene.collection.objects.link(obj)
        else:
            actual_name = requested_name
            if bpy.data.objects.get(actual_name) is not None:
                actual_name = _l11_allocate_object_name(requested_name)
            mesh = bpy.data.meshes.new(f"{actual_name}_Mesh")
            obj = bpy.data.objects.new(actual_name, mesh)
            scene.collection.objects.link(obj)
            obj["mcp:image_plane"] = True
            obj["mcp:image_plane_key"] = key
        img_w, img_h = int(image.size[0]), int(image.size[1])
        if img_w >= img_h:
            width = float(size)
            height = float(size) * img_h / img_w
        else:
            height = float(size)
            width = float(size) * img_w / img_h
        _l12_fill_plane_mesh(obj.data, width, height)
        material = None
        stored_material = obj.get("mcp:image_plane_material")
        if isinstance(stored_material, str):
            candidate = bpy.data.materials.get(stored_material)
            if candidate is not None and candidate.get("mcp:image_plane_material") is True:
                material = candidate
        if material is None:
            material = next(
                (
                    mat for mat in bpy.data.materials
                    if mat.get("mcp:image_plane_material") is True
                    and mat.get("mcp:image_plane_owner") == key
                ),
                None,
            )
        if material is None:
            material = bpy.data.materials.new(_l12_allocate_material_name(f"Mat_{requested_name}"))
            material["mcp:image_plane_owner"] = key
        _l12_configure_image_plane_material(material, image, shader, use_alpha)
        obj.data.materials.clear()
        obj.data.materials.append(material)
        obj["mcp:image_plane_material"] = material.name
        obj["mcp:image_plane_shader"] = shader
        obj["mcp:image_plane_use_alpha"] = bool(use_alpha)
        obj["mcp:image_plane_size"] = float(size)
        obj.location = Vector(location)
        obj.rotation_euler = Vector(rotation)
        obj.scale = (1.0, 1.0, 1.0)
        bpy.context.view_layer.update()
        for selected in list(bpy.context.selected_objects):
            selected.select_set(False)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.context.view_layer.update()
        return {
            "name": obj.name,
            "object_name": obj.name,
            "image_path": image_path,
            "image_size": [img_w, img_h],
            "shader": shader,
            "use_alpha": bool(use_alpha),
            "size": float(size),
            "plane_size": [float(width), float(height)],
            "aspect_ratio": float(img_w) / float(img_h),
            "location": [float(v) for v in obj.location],
            "rotation": [float(v) for v in obj.rotation_euler],
            "material": material.name,
            "reused": reused,
            "created": not reused,
            "selected_objects": sorted(o.name for o in bpy.context.selected_objects),
            "active_object": (
                bpy.context.view_layer.objects.active.name
                if bpy.context.view_layer.objects.active is not None
                else None
            ),
            "warnings": [],
        }
    except Exception:
        _l12_rollback_names(before)
        _restore_selection(old_selected, old_active)
        raise


def link_blend_file(params: dict[str, Any]) -> dict[str, Any]:
    return _load_blend_library("link", params)


def append_blend_file(params: dict[str, Any]) -> dict[str, Any]:
    return _load_blend_library("append", params)


_L12_BLEND_DATA_TYPES = {
    "objects",
    "collections",
    "meshes",
    "materials",
    "cameras",
    "lights",
    "node_groups",
}


def _l12_holder_key(library_path: str, data_type: str, name: str) -> str:
    return f"{library_path}|{data_type}|{name}"


def _l12_ensure_link_holder(data_type: str, item: Any, library_path: str) -> None:
    key = _l12_holder_key(library_path, data_type, item.name)
    if data_type == "materials":
        for mesh in bpy.data.meshes:
            if mesh.get("mcp:l12_holder_key") == key:
                if item.name not in [mat.name for mat in mesh.materials if mat]:
                    mesh.materials.clear()
                    mesh.materials.append(item)
                return
        holder = bpy.data.meshes.new(f"L12_KEEP_MAT_{item.name}")
        holder["mcp:l12_holder_key"] = key
        holder["mcp:l12_holder_type"] = "linked_material"
        holder.use_fake_user = True
        holder.materials.append(item)
        return
    if data_type in {"meshes", "cameras", "lights"}:
        collection = bpy.data.objects
        for obj in collection:
            if obj.get("mcp:l12_holder_key") == key:
                if obj.data is not item:
                    obj.data = item
                return
        holder_obj = bpy.data.objects.new(f"L12_KEEP_{data_type.upper()}_{item.name}", item)
        holder_obj["mcp:l12_holder_key"] = key
        holder_obj["mcp:l12_holder_type"] = f"linked_{data_type}"
        holder_obj.use_fake_user = True
        return
    if data_type == "node_groups":
        for obj in bpy.data.objects:
            if obj.get("mcp:l12_holder_key") == key:
                modifier = obj.modifiers.get("L12_KeepNodeGroup")
                if modifier is not None:
                    modifier.node_group = item
                return
        holder_mesh = bpy.data.meshes.new(f"L12_KEEP_NG_Mesh_{item.name}")
        holder_mesh.use_fake_user = True
        holder_obj = bpy.data.objects.new(f"L12_KEEP_NG_{item.name}", holder_mesh)
        holder_obj["mcp:l12_holder_key"] = key
        holder_obj["mcp:l12_holder_type"] = "linked_node_group"
        modifier = holder_obj.modifiers.new("L12_KeepNodeGroup", "NODES")
        modifier.node_group = item
        holder_obj.use_fake_user = True
        return


def _l12_library_still_referenced(library: Any) -> bool:
    for attr in _L12_DATA_ATTRS:
        category = getattr(bpy.data, attr, None)
        if category is None:
            continue
        for item in category:
            if getattr(item, "library", None) == library:
                return True
    return False


def _l12_link_collection_to_scene(collection: Any, target_col: Any | None) -> None:
    parent = target_col if target_col is not None else bpy.context.scene.collection
    if collection.name not in parent.children:
        parent.children.link(collection)
    if target_col is not None:
        scene_children = bpy.context.scene.collection.children
        if target_col.name not in scene_children and not _l12_collection_in_scene(target_col):
            bpy.context.scene.collection.children.link(target_col)


def _l12_collection_in_scene(collection: Any) -> bool:
    stack = [bpy.context.scene.collection]
    seen = set()
    while stack:
        current = stack.pop()
        if current == collection:
            return True
        key = current.name
        if key in seen:
            continue
        seen.add(key)
        stack.extend(list(current.children))
    return False


def _l12_ensure_collection_instance(
    collection: Any, mode: str, library_path: str, target_col: Any | None
) -> Any:
    key = f"{mode}|{library_path}|{collection.name}"
    for obj in bpy.data.objects:
        if (
            obj.get("mcp:io_collection_instance") is True
            and obj.get("mcp:io_collection_instance_key") == key
            and obj.instance_collection == collection
        ):
            return obj
    preferred = f"{collection.name}_Instance"
    name = preferred if bpy.data.objects.get(preferred) is None else _l11_allocate_object_name(preferred)
    instance_obj = bpy.data.objects.new(name, None)
    instance_obj.instance_type = "COLLECTION"
    instance_obj.instance_collection = collection
    instance_obj["mcp:io_collection_instance"] = True
    instance_obj["mcp:io_collection_instance_key"] = key
    parent = target_col if target_col is not None else bpy.context.scene.collection
    parent.objects.link(instance_obj)
    return instance_obj


def _load_blend_library(mode: str, params: dict[str, Any]) -> dict[str, Any]:
    """Link or append data from a .blend with validation, holders and atomic rollback."""
    blend_path = params.get("blend_path")
    if not isinstance(blend_path, str) or not blend_path.strip():
        raise CommandError("InvalidParams", "blend_path must be a non-empty string.", 400)
    if os.path.splitext(blend_path)[1].lower() != ".blend":
        raise CommandError(
            "InvalidParams",
            "blend_path must point to a .blend file; no data was loaded.",
            400,
        )
    data_type = params.get("data_type")
    if not isinstance(data_type, str) or data_type not in _L12_BLEND_DATA_TYPES:
        raise CommandError(
            "InvalidParams",
            "data_type must be one of: "
            + ", ".join(sorted(_L12_BLEND_DATA_TYPES))
            + ".",
            400,
        )
    raw_names = params.get("names")
    if not isinstance(raw_names, list) or not raw_names:
        raise CommandError("InvalidParams", "names must be a non-empty list of strings.", 400)
    requested: list[str] = []
    for name in raw_names:
        if not isinstance(name, str) or not name.strip():
            raise CommandError("InvalidParams", "names entries must be non-empty strings.", 400)
        if name not in requested:
            requested.append(name)
    collection_name = params.get("collection_name")
    if collection_name is not None and (
        not isinstance(collection_name, str) or not collection_name.strip()
    ):
        raise CommandError(
            "InvalidParams", "collection_name must be a non-empty string or null.", 400
        )
    instance_collections = _l11_optional_bool(params, "instance_collections", False)
    absolute = os.path.abspath(blend_path)
    if not os.path.isfile(absolute):
        raise CommandError("FileNotFound", f"Blend file does not exist: '{blend_path}'.", 404)
    if os.path.getsize(absolute) == 0:
        raise CommandError("ImportFailed", f"Blend file is empty: '{blend_path}'.", 400)
    scene = bpy.context.scene
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    old_frame = scene.frame_current
    before = _l12_snapshot_names()
    warnings: list[str] = []
    loaded_items: list[Any] = []
    try:
        try:
            with bpy.data.libraries.load(absolute, link=(mode == "link")) as (data_from, data_to):
                source_names = list(getattr(data_from, data_type, []) or [])
                available = sorted(source_names)
                missing = [name for name in requested if name not in source_names]
                if missing:
                    raise CommandError(
                        "DataNotFound",
                        f"Datablock name(s) not found in '{blend_path}' for data_type "
                        f"'{data_type}': {', '.join(missing)}. Available {data_type}: "
                        f"{', '.join(available) if available else '(none)'}. No data was loaded.",
                        404,
                    )
                setattr(data_to, data_type, list(requested))
            loaded_items = [
                item
                for item in (getattr(data_to, data_type, []) or [])
                if item is not None
            ]
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(
                "ImportFailed",
                f"Could not load Blend file '{blend_path}' as {mode}: {exc}",
                400,
            ) from exc
        if any(item is None for item in loaded_items) or not loaded_items:
            raise CommandError(
                "ImportFailed",
                f"No {data_type} were {mode}ed from '{blend_path}'. No data was kept.",
                400,
            )
        loaded_names = [item.name for item in loaded_items]
        target_col = None
        if collection_name is not None and data_type in {"objects", "collections"}:
            target_col = _l11_get_or_create_collection(
                collection_name, f"io_blend:{collection_name}"
            )
            if not _l12_collection_in_scene(target_col):
                bpy.context.scene.collection.children.link(target_col)
        instance_objects: list[str] = []
        if data_type == "objects":
            destination = target_col if target_col is not None else scene.collection
            for item in loaded_items:
                if destination.name not in [col.name for col in item.users_collection]:
                    destination.objects.link(item)
                if mode == "link":
                    item.use_fake_user = True
        elif data_type == "collections":
            for item in loaded_items:
                if instance_collections:
                    inst_obj = _l12_ensure_collection_instance(
                        item, mode, absolute, target_col
                    )
                    instance_objects.append(inst_obj.name)
                else:
                    _l12_link_collection_to_scene(item, target_col)
        if mode == "link":
            for item in loaded_items:
                if data_type in {"materials", "meshes", "cameras", "lights", "node_groups"}:
                    _l12_ensure_link_holder(data_type, item, absolute)
                with contextlib.suppress(Exception):
                    item.use_fake_user = True
        else:
            for item in loaded_items:
                with contextlib.suppress(Exception):
                    item.use_fake_user = True
            for library in list(bpy.data.libraries):
                if library.name in before.get("libraries", set()):
                    continue
                if not _l12_library_still_referenced(library):
                    with contextlib.suppress(Exception):
                        bpy.data.libraries.remove(library)
                warnings.append(
                    "Append creates independent copies; repeating append may create "
                    "renamed copies such as .001; loaded names reflect Blender's real names."
                )
        if collection_name is not None and data_type not in {"objects", "collections"}:
            warnings.append(
                f"collection_name '{collection_name}' is ignored for data_type '{data_type}'."
            )
        if instance_collections and data_type != "collections":
            warnings.append(
                "instance_collections only applies to data_type 'collections'."
            )
        _restore_selection(old_selected, old_active)
        if scene.frame_current != old_frame:
            scene.frame_set(old_frame)
        active = bpy.context.view_layer.objects.active
        return {
            "mode": mode,
            "blend_path": blend_path,
            "filepath": blend_path,
            "data_type": data_type,
            "requested_names": requested,
            "loaded": loaded_names,
            "loaded_names": loaded_names,
            "names": loaded_names,
            "loaded_count": len(loaded_names),
            "collection_name": target_col.name if target_col is not None else None,
            "instance_collections": bool(instance_collections),
            "instance_objects": instance_objects,
            "library_references": (
                sorted(
                    {
                        item.library.filepath
                        for item in loaded_items
                        if getattr(item, "library", None) is not None
                    }
                )
                if mode == "link"
                else []
            ),
            "selected_objects": sorted(obj.name for obj in bpy.context.selected_objects),
            "active_object": active.name if active is not None else None,
            "frame": scene.frame_current,
            "warnings": warnings,
        }
    except Exception:
        _l12_rollback_names(before)
        _restore_selection(old_selected, old_active)
        if scene.frame_current != old_frame:
            with contextlib.suppress(Exception):
                scene.frame_set(old_frame)
        raise


def install_addon(params: dict[str, Any]) -> dict[str, Any]:
    """Install a .py or .zip addon and optionally enable it."""
    addon_path = params.get("path")
    if not isinstance(addon_path, str) or not addon_path:
        raise CommandError("InvalidParams", "path must be a non-empty .py or .zip file path.", 400)
    if not os.path.isfile(addon_path):
        raise CommandError(
            "AddonPathNotFound",
            f"Addon path '{addon_path}' does not exist or is not a file. "
            "Provide a .py or .zip addon path.",
            404,
        )
    requested_type = str(params.get("source_type", "auto")).lower()
    suffix = os.path.splitext(addon_path)[1].lower()
    if requested_type == "auto":
        if suffix == ".py":
            resolved_type = "py"
        elif suffix == ".zip":
            resolved_type = "zip"
        else:
            raise CommandError(
                "InvalidParams",
                f"Unsupported addon source '{addon_path}': expected a .py addon or .zip archive.",
                400,
            )
    elif requested_type == "py":
        if suffix != ".py":
            raise CommandError(
                "InvalidParams",
                f"source_type='py' requires a .py addon file, got '{suffix or 'no extension'}'. "
                "Pass a .py addon path or use source_type='auto'.",
                400,
            )
        resolved_type = "py"
    elif requested_type == "zip":
        if suffix != ".zip":
            raise CommandError(
                "InvalidParams",
                f"source_type='zip' requires a .zip archive, got '{suffix or 'no extension'}'. "
                "Pass a .zip addon path or use source_type='auto'.",
                400,
            )
        resolved_type = "zip"
    else:
        raise CommandError(
            "InvalidParams",
            f"source_type must be 'auto', 'py', or 'zip'; got '{requested_type}'.",
            400,
        )
    derived_name = os.path.splitext(os.path.basename(addon_path))[0]
    module_name = params.get("module_name") or derived_name
    if not isinstance(module_name, str) or not module_name:
        raise CommandError("InvalidParams", "module_name must be a non-empty string.", 400)
    if resolved_type == "py" and module_name != derived_name:
        raise CommandError(
            "InvalidParams",
            f"module_name '{module_name}' does not match .py addon module '{derived_name}'. "
            f"Omit module_name or use '{derived_name}'.",
            400,
        )
    overwrite = bool(params.get("overwrite", True))
    enable = bool(params.get("enable", True))
    install_operator = bpy.ops.preferences.addon_install
    install_kwargs: dict[str, Any] = {"filepath": addon_path}
    if _operator_has_property(install_operator, "overwrite"):
        install_kwargs["overwrite"] = overwrite
    if _operator_has_property(install_operator, "enable_on_install"):
        install_kwargs["enable_on_install"] = False
    try:
        install_result = install_operator(**install_kwargs)
    except Exception as exc:  # noqa: BLE001 - report Blender install failures
        raise CommandError(
            "AddonInstallFailed",
            f"Blender could not install addon '{addon_path}': {exc}. "
            "Check the addon file and Blender permissions.",
            500,
        ) from exc
    if "FINISHED" not in install_result:
        if not overwrite and "CANCELLED" in install_result:
            raise CommandError(
                "AddonAlreadyInstalled",
                f"Addon '{module_name}' is already installed; pass overwrite=True to replace it.",
                409,
            )
        raise CommandError(
            "AddonInstallFailed",
            f"Blender did not install addon '{addon_path}' "
            f"(operator result: {sorted(install_result)}). "
            "Check the addon file and Blender permissions.",
            500,
        )
    if enable:
        enable_operator = bpy.ops.preferences.addon_enable
        try:
            enable_result = enable_operator(module=module_name)
        except Exception as exc:  # noqa: BLE001 - report Blender enable failures
            raise CommandError(
                "AddonEnableFailed",
                f"Addon '{module_name}' was installed but enabling failed: {exc}. "
                "Check module_name or pass enable=False.",
                500,
            ) from exc
        enabled = module_name in bpy.context.preferences.addons
        if "FINISHED" not in enable_result or not enabled:
            raise CommandError(
                "AddonEnableFailed",
                f"Addon '{module_name}' was installed but Blender could not enable it. "
                "Check module_name or pass enable=False.",
                500,
            )
    else:
        enabled = module_name in bpy.context.preferences.addons
    return {
        "module_name": module_name,
        "installed": True,
        "enabled": enabled,
        "status": "enabled" if enabled else "installed",
        "path": addon_path,
        "source_type": resolved_type,
    }



_LIGHT_ROLE_PROPERTY = "mcp:light_role"


def _tool_light_by_role(role: str) -> Any:
    """Return the LIGHT object created by this tool for role, if still present."""
    for obj in bpy.data.objects:
        if obj.type == "LIGHT" and obj.get(_LIGHT_ROLE_PROPERTY) == role:
            return obj
    return None


def _alternate_tool_light_name(preferred: str) -> str:
    """Pick a non-colliding object name, preserving the user's object."""
    if bpy.data.objects.get(preferred) is None:
        return preferred
    candidate = f"{preferred}_MCP"
    if bpy.data.objects.get(candidate) is None:
        return candidate
    index = 2
    while bpy.data.objects.get(f"{candidate}_{index}") is not None:
        index += 1
    return f"{candidate}_{index}"


def _apply_tool_area_light(
    preferred_name: str,
    role: str,
    position: Vector,
    target_world: Vector,
    energy: float,
    size_x: float,
    size_y: float | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Create or reuse a marked AREA light and aim it at target_world."""
    light_obj = _tool_light_by_role(role)
    if light_obj is None:
        name = _alternate_tool_light_name(preferred_name)
        light_data = bpy.data.lights.new(name, "AREA")
        light_obj = bpy.data.objects.new(name, light_data)
        bpy.context.scene.collection.objects.link(light_obj)
    light_obj[_LIGHT_ROLE_PROPERTY] = role
    light_obj.data.type = "AREA"
    light_data = light_obj.data
    light_data.energy = energy
    light_data.size = size_x
    if size_y is not None and hasattr(light_data, "size_y"):
        light_data.size_y = size_y
    direction = target_world - position
    if direction.length <= 1e-8:
        direction = Vector((0.0, 0.0, -1.0))
    quat = direction.to_track_quat("-Z", "Y")
    from mathutils import Matrix

    light_obj.matrix_world = Matrix.Translation(position) @ quat.to_matrix().to_4x4()
    entry: dict[str, Any] = {
        "name": light_obj.name,
        "light_type": "AREA",
        "energy": float(light_data.energy),
        "size": float(light_data.size),
        "location": [float(v) for v in light_obj.matrix_world.translation],
    }
    if size_y is not None and hasattr(light_data, "size_y"):
        entry["size_y"] = float(light_data.size_y)
    return light_obj, entry


def create_three_point_lighting(params: dict[str, Any]) -> dict[str, Any]:
    target_name = params.get("target_object")
    target_obj = None
    if target_name is not None:
        if not isinstance(target_name, str) or not target_name.strip():
            raise CommandError("InvalidParams", "target_object must be non-empty.", 400)
        target_obj = _object(target_name)
        bpy.context.view_layer.update()
        target_world = target_obj.matrix_world.translation.copy()
    else:
        bpy.context.view_layer.update()
        active = bpy.context.view_layer.objects.active
        target_world = (
            active.matrix_world.translation.copy()
            if active is not None
            else Vector((0.0, 0.0, 0.0))
        )
    distance = _require_number(params.get("distance", 5.0), "distance", positive=True)
    key_energy = _require_number(params.get("key_energy", 800.0), "key_energy", minimum=0.0)
    fill_energy = _require_number(params.get("fill_energy", 250.0), "fill_energy", minimum=0.0)
    rim_energy = _require_number(params.get("rim_energy", 450.0), "rim_energy", minimum=0.0)
    desired = [
        ("Key_Light", "three_point_key", Vector((-0.7, -0.7, 0.6)) * distance, key_energy, 1.5),
        ("Fill_Light", "three_point_fill", Vector((0.9, -0.5, 0.3)) * distance, fill_energy, 2.0),
        ("Rim_Light", "three_point_rim", Vector((0.2, 0.9, 0.7)) * distance, rim_energy, 1.2),
    ]
    updated: list[dict[str, Any]] = []
    for name, role, offset, energy, size in desired:
        position = target_world + offset
        _, entry = _apply_tool_area_light(
            name, role, position, target_world, energy, size
        )
        updated.append(entry)
    return {
        "target": target_obj.name if target_obj is not None else None,
        "target_world": [float(v) for v in target_world],
        "distance": distance,
        "lights": updated,
        "light_names": [item["name"] for item in updated],
        "key_light": updated[0]["name"],
        "fill_light": updated[1]["name"],
        "rim_light": updated[2]["name"],
    }



def create_hdri_lighting(params: dict[str, Any]) -> dict[str, Any]:
    hdri_path = params.get("hdri_path")
    if not isinstance(hdri_path, str) or not hdri_path.strip():
        raise CommandError("InvalidParams", "hdri_path must be a non-empty string.", 400)
    strength = _require_number(params.get("strength", 1.0), "strength", minimum=0.0)
    rotation = _require_number(params.get("rotation", 0.0), "rotation")
    absolute = bpy.path.abspath(hdri_path)
    if not os.path.isfile(absolute):
        raise CommandError(
            "HDRILoadFailed",
            f"HDRI file '{hdri_path}' does not exist; world was not changed.",
            404,
        )
    try:
        image = bpy.data.images.load(absolute, check_existing=True)
    except Exception as exc:
        raise CommandError(
            "HDRILoadFailed",
            f"Could not load HDRI '{hdri_path}': {exc}; world was not changed.",
            400,
        ) from exc
    scene = bpy.context.scene
    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("World")
        scene.world = world
    tool_key = "mcp_tool_nodes_create_hdri_lighting"
    user_nodes = _material_user_nodes(world, tool_key)
    warnings = _user_node_warning_messages(user_nodes)
    world.use_nodes = True
    nodes = world.node_tree.nodes
    links = world.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputWorld")
    output.name = "HDRI Output"
    background = nodes.new("ShaderNodeBackground")
    background.name = "HDRI Background"
    env_texture = nodes.new("ShaderNodeTexEnvironment")
    env_texture.name = "HDRI Environment"
    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.name = "HDRI Coord"
    mapping = nodes.new("ShaderNodeMapping")
    mapping.name = "HDRI Mapping"
    env_texture.image = image
    background.inputs["Strength"].default_value = strength
    mapping.inputs["Rotation"].default_value = (0.0, 0.0, rotation)
    links.new(tex_coord.outputs["Generated"], mapping.inputs["Vector"])
    links.new(mapping.outputs["Vector"], env_texture.inputs["Vector"])
    links.new(env_texture.outputs["Color"], background.inputs["Color"])
    links.new(background.outputs["Background"], output.inputs["Surface"])
    _store_tool_nodes(world, tool_key)
    return {
        "world": world.name,
        "hdri_path": hdri_path,
        "image": image.name,
        "strength": float(background.inputs["Strength"].default_value),
        "rotation": float(rotation),
        "nodes": [node.name for node in nodes],
        "mapping_rotation": [float(v) for v in mapping.inputs["Rotation"].default_value],
        "warnings": warnings,
        "removed_user_nodes": user_nodes,
    }


def _apply_key_interpolation_after_insert(
    obj: Any, data_path: str, frames: list[int], interpolation: str
) -> None:
    frame_set = set(frames)
    for fc in _get_fcurves(obj):
        if fc.data_path != data_path:
            continue
        for kp in fc.keyframe_points:
            if any(abs(kp.co.x - float(frame)) <= 1e-4 for frame in frame_set):
                kp.interpolation = interpolation
        fc.update()


def create_rotation_animation(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("object_name") or params.get("name")
    obj = _object(name)
    sf = _require_int_value(params.get("start_frame"), "start_frame", minimum=0)
    ef = _require_int_value(params.get("end_frame"), "end_frame", minimum=0)
    if ef <= sf:
        raise CommandError("InvalidParams", "end_frame must be greater than start_frame.", 400)
    raw_axis = params.get("axis", "Z")
    if raw_axis is None:
        raw_axis = "Z"
    if not isinstance(raw_axis, str) or raw_axis.upper() not in {"X", "Y", "Z"}:
        raise CommandError("InvalidParams", "axis must be X, Y, or Z.", 400)
    axis = raw_axis.upper()
    revolutions = params.get("revolutions", 1.0)
    if revolutions is None:
        revolutions = 1.0
    if isinstance(revolutions, bool) or not isinstance(revolutions, int | float):
        raise CommandError("InvalidParams", "revolutions must be a finite number.", 400)
    revolutions = float(revolutions)
    if not math.isfinite(revolutions):
        raise CommandError("InvalidParams", "revolutions must be finite.", 400)
    raw_interpolation = params.get("interpolation", "LINEAR")
    interpolation = str("LINEAR" if raw_interpolation is None else raw_interpolation).upper()
    if interpolation not in {"LINEAR", "BEZIER", "CONSTANT"}:
        raise CommandError("InvalidParams", "Invalid interpolation mode.", 400)
    delta = revolutions * 2.0 * math.pi
    axis_vectors = {
        "X": Vector((1.0, 0.0, 0.0)),
        "Y": Vector((0.0, 1.0, 0.0)),
        "Z": Vector((0.0, 0.0, 1.0)),
    }
    axis_vector = axis_vectors[axis]
    scene = bpy.context.scene
    old_frame = scene.frame_current
    mode = obj.rotation_mode
    if mode in {"QUATERNION", "AXIS_ANGLE"}:
        intervals = ef - sf
        required_intervals = int(math.floor(abs(delta) / math.pi)) + 1
        if abs(delta) > 0.0 and intervals < required_intervals:
            raise CommandError(
                "InvalidParams",
                f"Not enough frames between start_frame={sf} and end_frame={ef} to "
                f"represent {revolutions} revolutions: {intervals} frame intervals "
                f"available, need at least {required_intervals} (less than 180 degrees "
                "per frame). Increase end_frame or reduce revolutions.",
                400,
            )
    keyed_frames: list[int] = []
    key_data_path = "rotation_euler"
    try:
        scene.frame_set(sf)
        if mode == "QUATERNION":
            from mathutils import Quaternion
            key_data_path = "rotation_quaternion"
            q0 = obj.rotation_quaternion.copy()
            initial_value = [float(v) for v in q0]
            previous_q = q0.copy()
            final_q = q0.copy()
            span = float(ef - sf)
            for frame in range(sf, ef + 1):
                progress = (frame - sf) / span
                half = (delta * progress) / 2.0
                sin_half = math.sin(half)
                axis_quat = Quaternion(
                    (
                        math.cos(half),
                        axis_vector.x * sin_half,
                        axis_vector.y * sin_half,
                        axis_vector.z * sin_half,
                    )
                )
                q = q0 @ axis_quat
                if q.dot(previous_q) < 0.0:
                    q = Quaternion((-q.w, -q.x, -q.y, -q.z))
                obj.rotation_quaternion = q
                obj.keyframe_insert(data_path="rotation_quaternion", frame=frame)
                previous_q = q.copy()
                final_q = q.copy()
                keyed_frames.append(frame)
            _apply_key_interpolation_after_insert(
                obj, "rotation_quaternion", keyed_frames, interpolation
            )
            final_value = [float(v) for v in final_q]
        elif mode == "AXIS_ANGLE":
            from mathutils import Quaternion
            key_data_path = "rotation_axis_angle"
            initial_aa = [float(v) for v in obj.rotation_axis_angle]
            initial_value = initial_aa
            init_angle = initial_aa[0]
            init_axis = Vector(initial_aa[1:4])
            if init_axis.length > 1e-8:
                init_axis.normalize()
            else:
                init_axis = axis_vector.copy()
            aligned = abs(init_axis.dot(axis_vector)) > 0.9999
            span = float(ef - sf)
            if init_angle == 0.0 or aligned:
                base_axis = init_axis if aligned else axis_vector
                if aligned and base_axis.dot(axis_vector) < 0:
                    base_axis = -base_axis
                final_value = [initial_aa[0], base_axis.x, base_axis.y, base_axis.z]
                for frame in range(sf, ef + 1):
                    progress = (frame - sf) / span
                    angle = init_angle + delta * progress
                    values = [
                        float(angle),
                        float(base_axis.x),
                        float(base_axis.y),
                        float(base_axis.z),
                    ]
                    obj.rotation_axis_angle = values
                    obj.keyframe_insert(data_path="rotation_axis_angle", frame=frame)
                    final_value = values
                    keyed_frames.append(frame)
            else:
                half0 = init_angle / 2.0
                sin0 = math.sin(half0)
                q0 = Quaternion(
                    (
                        math.cos(half0),
                        init_axis.x * sin0,
                        init_axis.y * sin0,
                        init_axis.z * sin0,
                    )
                )
                previous_q = q0.copy()
                previous_axis = init_axis.copy()
                final_value = initial_aa
                for frame in range(sf, ef + 1):
                    progress = (frame - sf) / span
                    half = (delta * progress) / 2.0
                    sin_half = math.sin(half)
                    axis_quat = Quaternion(
                        (
                            math.cos(half),
                            axis_vector.x * sin_half,
                            axis_vector.y * sin_half,
                            axis_vector.z * sin_half,
                        )
                    )
                    q = q0 @ axis_quat
                    if q.dot(previous_q) < 0.0:
                        q = Quaternion((-q.w, -q.x, -q.y, -q.z))
                    previous_q = q.copy()
                    angle_q = 2.0 * math.acos(max(-1.0, min(1.0, float(q.w))))
                    sin_out = math.sin(angle_q / 2.0)
                    if sin_out > 1e-8:
                        axis_q = Vector((q.x, q.y, q.z)) / sin_out
                        previous_axis = axis_q.copy()
                    else:
                        axis_q = previous_axis.copy()
                    values = [
                        float(angle_q),
                        float(axis_q.x),
                        float(axis_q.y),
                        float(axis_q.z),
                    ]
                    obj.rotation_axis_angle = values
                    obj.keyframe_insert(data_path="rotation_axis_angle", frame=frame)
                    final_value = values
                    keyed_frames.append(frame)
            _apply_key_interpolation_after_insert(
                obj, "rotation_axis_angle", keyed_frames, interpolation
            )
        else:
            key_data_path = "rotation_euler"
            initial_euler = Vector(obj.rotation_euler)
            initial_value = [float(v) for v in initial_euler]
            axis_index = {"X": 0, "Y": 1, "Z": 2}[axis]
            obj.rotation_euler = initial_euler
            obj.keyframe_insert(data_path="rotation_euler", index=axis_index, frame=sf)
            keyed_frames.append(sf)
            final_euler = initial_euler.copy()
            final_euler[axis_index] += delta
            obj.rotation_euler = final_euler
            obj.keyframe_insert(data_path="rotation_euler", index=axis_index, frame=ef)
            keyed_frames.append(ef)
            _apply_key_interpolation_after_insert(
                obj, "rotation_euler", keyed_frames, interpolation
            )
            final_euler_list = [float(v) for v in final_euler]
            final_value = final_euler_list
    finally:
        scene.frame_set(old_frame)
    response = {
        "object_name": obj.name,
        "start_frame": sf,
        "end_frame": ef,
        "axis": axis,
        "revolutions": revolutions,
        "delta_radians": delta,
        "delta_degrees": math.degrees(delta),
        "rotation_mode": mode,
        "keyed_data_path": key_data_path,
        "initial_value": initial_value,
        "final_value": final_value,
        "final_angle_radians": delta if mode == "AXIS_ANGLE" and keyed_frames else (
            (initial_euler[{"X": 0, "Y": 1, "Z": 2}[axis]] + delta)
            if mode != "QUATERNION" else None
        ),
        "final_angle_degrees": math.degrees(delta) if mode != "QUATERNION" else None,
        "keyed_frames": keyed_frames,
        "keyframes_created": len(keyed_frames),
        "frame_restored": scene.frame_current == old_frame,
    }
    outside_frames_raw: list[float] = []
    for curve in _get_fcurves(obj):
        if curve.data_path not in {
            "rotation_euler",
            "rotation_quaternion",
            "rotation_axis_angle",
        }:
            continue
        for point in curve.keyframe_points:
            frame_value = float(point.co.x)
            if frame_value < sf - 1e-4 or frame_value > ef + 1e-4:
                outside_frames_raw.append(round(frame_value, 4))
    outside_frames: list[int | float] = []
    for value in sorted(set(outside_frames_raw)):
        if abs(value - round(value)) < 1e-4:
            outside_frames.append(int(round(value)))
        else:
            outside_frames.append(value)
    response["out_of_range_rotation_frames"] = outside_frames
    response.update(_shared_action_fields(obj))
    warnings = list(response.get("warnings", []))
    outside_warning = None
    if outside_frames:
        frames_text = ", ".join(str(frame) for frame in outside_frames)
        outside_warning = (
            f"Existing rotation keyframes outside requested range "
            f"[{sf}, {ef}] were left untouched (not deleted): frames {frames_text}."
        )
        warnings.append(outside_warning)
    response["warnings"] = warnings
    response["warning"] = outside_warning if outside_warning else (warnings[0] if warnings else None)
    return response


def _path_constraint_names(obj: Any) -> list[str]:
    raw = obj.get("mcp:path_constraints", "[]")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        parsed = []
    if not isinstance(parsed, list):
        return []
    return [name for name in parsed if isinstance(name, str)]


def _save_path_constraint_names(obj: Any, names: list[str]) -> None:
    obj["mcp:path_constraints"] = json.dumps(sorted(set(names)))


def create_path_animation(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("object_name") or params.get("name")
    obj = _object(name)
    path_name = params.get("path_name")
    if not isinstance(path_name, str) or not path_name.strip():
        raise CommandError("InvalidParams", "path_name must be a non-empty string.", 400)
    path = _object(path_name)
    if path.type != "CURVE":
        raise CommandError(
            "InvalidObjectType",
            f"Path target '{path.name}' must be a CURVE object; got {path.type}.",
            400,
        )
    sf = _require_int_value(params.get("start_frame"), "start_frame", minimum=0)
    ef = _require_int_value(params.get("end_frame"), "end_frame", minimum=0)
    if ef <= sf:
        raise CommandError("InvalidParams", "end_frame must be greater than start_frame.", 400)
    follow_raw = params.get("follow_curve", True)
    follow_curve = True if follow_raw is None else follow_raw
    if not isinstance(follow_curve, bool):
        raise CommandError("InvalidParams", "follow_curve must be boolean.", 400)
    fixed_raw = params.get("use_fixed_location", False)
    use_fixed = False if fixed_raw is None else fixed_raw
    if not isinstance(use_fixed, bool):
        raise CommandError("InvalidParams", "use_fixed_location must be boolean.", 400)
    path_duration = int(getattr(path.data, "path_duration", 0) or 0)
    if path_duration <= 0:
        raise CommandError(
            "InvalidParams",
            f"Curve '{path.name}' has invalid path_duration {path_duration}; must be > 0.",
            400,
        )
    if hasattr(path.data, "use_path") and not path.data.use_path:
        path.data.use_path = True
    owned_names = _path_constraint_names(obj)
    constraint = None
    reused = False
    for existing in obj.constraints:
        if existing.name in owned_names and existing.type == "FOLLOW_PATH":
            constraint = existing
            reused = True
            break
    if constraint is None:
        preferred = "MCP_PathAnimation"
        candidate = preferred
        if obj.constraints.get(candidate) is not None:
            index = 2
            while obj.constraints.get(f"{preferred}_{index}") is not None:
                index += 1
            candidate = f"{preferred}_{index}"
        constraint = obj.constraints.new("FOLLOW_PATH")
        constraint.name = candidate
        owned_names.append(constraint.name)
        _save_path_constraint_names(obj, owned_names)
    constraint.target = path
    constraint.use_curve_follow = follow_curve
    constraint.use_fixed_location = use_fixed
    scene = bpy.context.scene
    old_frame = scene.frame_current
    try:
        if use_fixed:
            constraint.offset_factor = 0.0
            constraint.keyframe_insert(data_path="offset_factor", frame=sf)
            constraint.offset_factor = 1.0
            constraint.keyframe_insert(data_path="offset_factor", frame=ef)
            channel = "offset_factor"
            start_value, end_value = 0.0, 1.0
        else:
            constraint.offset = 0.0
            constraint.keyframe_insert(data_path="offset", frame=sf)
            constraint.offset = -float(path_duration)
            constraint.keyframe_insert(data_path="offset", frame=ef)
            channel = "offset"
            start_value, end_value = 0.0, -float(path_duration)
        prefix = f'constraints["{constraint.name}"].'
        for fc in _get_fcurves(obj):
            if fc.data_path != prefix + channel:
                continue
            for kp in fc.keyframe_points:
                if abs(kp.co.x - sf) <= 1e-4 or abs(kp.co.x - ef) <= 1e-4:
                    kp.interpolation = "LINEAR"
            fc.update()
        scene.frame_set(old_frame)
    finally:
        scene.frame_set(old_frame)
    response = {
        "object_name": obj.name,
        "constraint_name": constraint.name,
        "reused": reused,
        "path_name": path.name,
        "path_duration": path_duration,
        "start_frame": sf,
        "end_frame": ef,
        "follow_curve": follow_curve,
        "use_fixed_location": use_fixed,
        "keyed_channel": channel,
        "start_value": start_value,
        "end_value": end_value,
        "frame_restored": scene.frame_current == old_frame,
    }
    response.update(_shared_action_fields(obj))
    return response


def set_fps(params: dict[str, Any]) -> dict[str, Any]:
    fps = _require_int_value(params.get("fps"), "fps", minimum=1)
    if fps > 240:
        raise CommandError("InvalidParams", "fps must be between 1 and 240.", 400)
    base_raw = params.get("fps_base", 1.0)
    if base_raw is None:
        fps_base = 1.0
    else:
        if isinstance(base_raw, bool) or not isinstance(base_raw, int | float):
            raise CommandError("InvalidParams", "fps_base must be a positive finite number.", 400)
        fps_base = float(base_raw)
        if not math.isfinite(fps_base) or fps_base <= 0.0:
            raise CommandError("InvalidParams", "fps_base must be > 0 and finite.", 400)
    scene = bpy.context.scene
    old = (scene.render.fps, scene.render.fps_base)
    try:
        scene.render.fps = fps
        scene.render.fps_base = fps_base
    except Exception as exc:
        scene.render.fps, scene.render.fps_base = old
        raise CommandError("InvalidParams", f"Could not set fps: {exc}", 400) from exc
    effective = float(scene.render.fps) / float(scene.render.fps_base)
    return {
        "fps": int(scene.render.fps),
        "fps_base": float(scene.render.fps_base),
        "effective_fps": effective,
        "frame_duration_seconds": 1.0 / effective,
        "note": "fps/fps_base changes playback timing only; existing keyframes and frame numbers are unchanged.",
    }


def _optional_bool(params: dict[str, Any], key: str, default: bool) -> bool:
    value = params.get(key, default)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise CommandError("InvalidParams", f"{key} must be boolean.", 400)
    return value


def bake_animation(params: dict[str, Any]) -> dict[str, Any]:
    sf = _require_int_value(params.get("start_frame"), "start_frame", minimum=0)
    ef = _require_int_value(params.get("end_frame"), "end_frame", minimum=0)
    if ef < sf:
        raise CommandError("InvalidParams", "end_frame must be greater than or equal to start_frame.", 400)
    raw_step = params.get("step", 1)
    step = _require_int_value(1 if raw_step is None else raw_step, "step", minimum=1)
    visual_keying = _optional_bool(params, "visual_keying", True)
    clear_constraints = _optional_bool(params, "clear_constraints", False)
    clear_parents = _optional_bool(params, "clear_parents", False)
    raw_types = params.get("bake_types")
    if raw_types is None:
        bake_types = ["OBJECT"]
    else:
        if not isinstance(raw_types, list) or not raw_types:
            raise CommandError("InvalidParams", "bake_types must be a non-empty list of OBJECT/POSE.", 400)
        bake_types = []
        for item in raw_types:
            if not isinstance(item, str) or item.upper() not in {"OBJECT", "POSE"}:
                raise CommandError("InvalidParams", f"Invalid bake_type '{item}'; valid: OBJECT, POSE.", 400)
            upper = item.upper()
            if upper not in bake_types:
                bake_types.append(upper)
    raw_names = params.get("object_names")
    if raw_names is None:
        target_objects = list(bpy.context.selected_objects)
        if not target_objects:
            raise CommandError(
                "InvalidParams",
                "object_names was omitted and no objects are selected to bake.",
                400,
            )
    else:
        if not isinstance(raw_names, list) or not raw_names:
            raise CommandError("InvalidParams", "object_names must be a non-empty list of strings.", 400)
        seen: set[str] = set()
        target_objects = []
        for name in raw_names:
            if not isinstance(name, str) or not name.strip():
                raise CommandError("InvalidParams", "object_names entries must be non-empty strings.", 400)
            if name in seen:
                continue
            seen.add(name)
            target_objects.append(_object(name))
    scene = bpy.context.scene
    old_frame = scene.frame_current
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    old_mode = old_active.mode if old_active is not None else "OBJECT"
    processed_names = [obj.name for obj in target_objects]
    source_shared: set[str] = set()
    for target_obj in target_objects:
        for other_name in _action_object_users(target_obj):
            if other_name not in processed_names:
                source_shared.add(other_name)
    try:
        bpy.ops.object.select_all(action="DESELECT")
        for obj in target_objects:
            obj.select_set(True)
        active_target = target_objects[0]
        if "POSE" in bake_types:
            armature_target = next((obj for obj in target_objects if obj.type == "ARMATURE"), None)
            if armature_target is not None:
                active_target = armature_target
        bpy.context.view_layer.objects.active = active_target
        pose_mode_target = None
        if "POSE" in bake_types:
            armatures = [obj for obj in target_objects if obj.type == "ARMATURE"]
            if armatures:
                pose_mode_target = armatures[0]
                bpy.context.view_layer.objects.active = pose_mode_target
                if pose_mode_target.mode != "POSE":
                    bpy.ops.object.mode_set(mode="POSE")
                for pose_bone in pose_mode_target.pose.bones:
                    pose_bone.select = True
        result = bpy.ops.nla.bake(
            frame_start=sf,
            frame_end=ef,
            step=step,
            only_selected=True,
            visual_keying=visual_keying,
            clear_constraints=clear_constraints,
            clear_parents=clear_parents,
            bake_types=set(bake_types),
            use_current_action=True,
        )
        if "FINISHED" not in result:
            raise CommandError("BakeFailed", f"Blender nla.bake returned {result}.", 500)
    finally:
        with contextlib.suppress(Exception):
            active_now = bpy.context.view_layer.objects.active
            if active_now is not None and active_now.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
        for obj in list(bpy.context.selected_objects):
            with contextlib.suppress(Exception):
                obj.select_set(False)
        for obj in old_selected:
            with contextlib.suppress(Exception):
                obj.select_set(True)
        with contextlib.suppress(Exception):
            bpy.context.view_layer.objects.active = old_active
        with contextlib.suppress(Exception):
            if old_active is not None and old_active.mode != old_mode:
                bpy.ops.object.mode_set(mode=old_mode)
        with contextlib.suppress(Exception):
            scene.frame_set(old_frame)
    actions: dict[str, str | None] = {}
    for obj in target_objects:
        animation = getattr(obj, "animation_data", None)
        action = getattr(animation, "action", None) if animation else None
        actions[obj.name] = action.name if action else None
    warnings: list[str] = []
    if source_shared:
        warnings.append(
            "Bake uses the current action which is shared with "
            f"{sorted(source_shared)}; those objects are affected."
        )
    return {
        "baked": True,
        "object_names": processed_names,
        "shared_action": bool(source_shared),
        "affected_objects": sorted(source_shared),
        "warnings": warnings,
        "start_frame": sf,
        "end_frame": ef,
        "step": step,
        "visual_keying": visual_keying,
        "clear_constraints": clear_constraints,
        "clear_parents": clear_parents,
        "bake_types": bake_types,
        "actions": actions,
        "frame_restored": scene.frame_current == old_frame,
        "selection_restored": list(bpy.context.selected_objects) == old_selected,
        "active_restored": bpy.context.view_layer.objects.active == old_active,
    }


def _require_int_value(value: Any, label: str, minimum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise CommandError("InvalidParams", f"{label} must be an integer.", 400)
    if minimum is not None and value < minimum:
        raise CommandError("InvalidParams", f"{label} must be >= {minimum}.", 400)
    return value


def _normalize_data_path(obj: Any, data_path: Any) -> tuple[str, Any]:
    if not isinstance(data_path, str) or not data_path.strip():
        raise CommandError("InvalidParams", "data_path must be a non-empty string.", 400)
    try:
        return data_path, obj.path_resolve(data_path)
    except Exception as exc:
        if data_path in obj.keys():
            return f'["{data_path}"]', obj[data_path]
        raise CommandError(
            "InvalidParams",
            f"Data path '{data_path}' does not exist on object '{obj.name}'.",
            400,
        ) from exc


def _split_final_path(obj: Any, key_path: str) -> tuple[Any, str, bool]:
    if key_path.endswith("]"):
        bracket = key_path.rfind("[")
        prefix = key_path[:bracket]
        token = key_path[bracket + 1:-1]
        container = obj.path_resolve(prefix) if prefix else obj
        if token.startswith(("\"", "'")) and token.endswith(("\"", "'")):
            return container, token[1:-1], True
        if token.lstrip("-").isdigit():
            return container, token, True
        return container, token, True
    if "." in key_path:
        prefix, attr = key_path.rsplit(".", 1)
        return obj.path_resolve(prefix), attr, False
    return obj, key_path, False


def _current_path_value(obj: Any, key_path: str) -> tuple[Any, Any, str, bool]:
    container, key, is_bracket = _split_final_path(obj, key_path)
    if is_bracket:
        if isinstance(key, str) and key.lstrip("-").isdigit():
            return container, int(key), key, True
        return container, key, key, True
    return container, key, key, False


def _assign_data_path_value(
    obj: Any, data_path: Any, value: Any, index: int | None
) -> tuple[str, Any]:
    key_path, _ = _normalize_data_path(obj, data_path)
    container, key, key_name, is_bracket = _current_path_value(obj, key_path)
    try:
        if is_bracket:
            if isinstance(key, int):
                actual = container[key]
            else:
                actual = container[key]
        else:
            actual = getattr(container, key)
    except Exception as exc:
        raise CommandError(
            "InvalidParams", f"Data path '{data_path}' cannot be resolved: {exc}", 400
        ) from exc
    if index is not None:
        _require_int_value(index, "index", minimum=0)
        if isinstance(actual, str | bytes) or not hasattr(actual, "__setitem__"):
            raise CommandError(
                "InvalidParams",
                f"Data path '{data_path}' is not an indexable array for index {index}.",
                400,
            )
        try:
            length = len(actual)
        except Exception as exc:
            raise CommandError("InvalidParams", f"Cannot read length of '{data_path}'.", 400) from exc
        if index >= length:
            raise CommandError(
                "InvalidParams",
                f"index {index} is out of range for '{data_path}' (length {length}).",
                400,
            )
        try:
            actual[index] = value
        except Exception as exc:
            raise CommandError(
                "InvalidParams", f"Invalid value for '{data_path}'[{index}]: {exc}", 400
            ) from exc
    else:
        try:
            if is_bracket:
                container[key] = value
            else:
                setattr(container, key, value)
        except Exception as exc:
            raise CommandError(
                "InvalidParams", f"Invalid value for '{data_path}': {exc}", 400
            ) from exc
    try:
        after = obj.path_resolve(key_path)
    except Exception:
        after = None
    return key_path, _modifier_property_json(after)


def _action_has_keyframes(action: Any) -> bool:
    if action is None:
        return False
    if hasattr(action, "layers") and hasattr(action, "slots"):
        for layer in action.layers:
            for strip in layer.strips:
                for channelbag in getattr(strip, "channelbags", []):
                    for fc in channelbag.fcurves:
                        if len(fc.keyframe_points):
                            return True
        return False
    for fc in getattr(action, "fcurves", []):
        if len(fc.keyframe_points):
            return True
    return False


def _insert_keyframe_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("object_name") or params.get("name")
    obj = _object(name)
    data_path = params.get("data_path")
    frame = _require_int_value(params.get("frame"), "frame", minimum=0)
    index = params.get("index")
    if index is not None:
        _require_int_value(index, "index", minimum=0)
    value_present = "value" in params and params["value"] is not None
    key_path, current = _normalize_data_path(obj, data_path)
    if index is not None and not hasattr(current, "__getitem__"):
        raise CommandError(
            "InvalidParams", f"Data path '{data_path}' is not an array; index is invalid.", 400
        )
    if index is not None:
        try:
            if index >= len(current):
                raise CommandError(
                    "InvalidParams",
                    f"index {index} is out of range for '{data_path}' (length {len(current)}).",
                    400,
                )
        except TypeError as exc:
            raise CommandError(
                "InvalidParams", f"Data path '{data_path}' is not an array.", 400
            ) from exc
    if value_present:
        key_path, applied_value = _assign_data_path_value(obj, data_path, params["value"], index)
    else:
        applied_value = _modifier_property_json(current)
    idx_arg = index if index is not None else -1
    try:
        obj.keyframe_insert(data_path=key_path, frame=frame, index=idx_arg)
    except Exception as exc:
        raise CommandError(
            "InvalidParams",
            f"Could not insert keyframe on '{key_path}' at frame {frame}: {exc}",
            400,
        ) from exc
    keyed: list[dict[str, Any]] = []
    for fc in _get_fcurves(obj):
        if fc.data_path != key_path:
            continue
        if index is not None and fc.array_index != index:
            continue
        for kp in fc.keyframe_points:
            if abs(kp.co.x - frame) <= 1e-4:
                keyed.append({
                    "data_path": fc.data_path,
                    "array_index": fc.array_index,
                    "frame": float(kp.co.x),
                    "value": float(kp.co.y),
                    "interpolation": kp.interpolation,
                })
    response = {
        "object_name": obj.name,
        "data_path": key_path,
        "frame": frame,
        "index": index,
        "applied_value": applied_value,
        "keyed_values": keyed,
        "keyframes": keyed,
    }
    response.update(_shared_action_fields(obj))
    return response


def _delete_keyframe_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("object_name") or params.get("name")
    obj = _object(name)
    raw_path = params.get("data_path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise CommandError("InvalidParams", "data_path must be a non-empty string.", 400)
    frame = params.get("frame")
    if frame is not None:
        frame = _require_int_value(frame, "frame", minimum=0)
    index = params.get("index")
    if index is not None:
        index = _require_int_value(index, "index", minimum=0)
    path = raw_path
    if raw_path not in obj.keys():
        try:
            obj.path_resolve(raw_path)
        except Exception:
            if raw_path in obj.keys():
                path = f'["{raw_path}"]'
    elif not raw_path.startswith("["):
        path = f'["{raw_path}"]'
    matching = [
        fc for fc in _get_fcurves(obj)
        if fc.data_path == path and (index is None or fc.array_index == index)
    ]
    if not matching:
        raise CommandError(
            "InvalidParams",
            f"Channel '{raw_path}'"
            + (f" index {index}" if index is not None else "")
            + " not found on object; no keyframes deleted.",
            400,
        )
    has_key = any(
        frame is None or abs(kp.co.x - frame) <= 0.01
        for fc in matching
        for kp in fc.keyframe_points
    )
    if not has_key:
        raise CommandError(
            "InvalidParams",
            f"No keyframe keys found for channel '{raw_path}'"
            + (f" at frame {frame}" if frame is not None else "")
            + "; no keyframes deleted.",
            400,
        )
    deleted: list[dict[str, Any]] = []
    for fc in matching:
        removed_any = False
        for kp in reversed(list(fc.keyframe_points)):
            if frame is not None and abs(kp.co.x - frame) > 0.01:
                continue
            deleted.append({
                "data_path": fc.data_path,
                "array_index": fc.array_index,
                "frame": float(kp.co.x),
                "value": float(kp.co.y),
            })
            fc.keyframe_points.remove(kp)
            removed_any = True
        if removed_any:
            fc.update()
    action = obj.animation_data.action if obj.animation_data else None
    action_empty = not _action_has_keyframes(action)
    shared = _shared_action_fields(obj)
    warnings = list(shared.get("warnings", []))
    if action_empty and action is not None:
        warnings.append(
            f"Action '{action.name}' now has no keyframes; it was kept to avoid data loss."
        )
    shared["warnings"] = warnings
    response = {
        "object_name": obj.name,
        "data_path": raw_path,
        "frame": frame,
        "index": index,
        "deleted_keyframes": deleted,
        "deleted_count": len(deleted),
        "deleted_frames": sorted({item["frame"] for item in deleted}),
        "action_empty": action_empty,
        "action_removed": False,
    }
    response.update(shared)
    return response


def _list_keyframes_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("object_name") or params.get("name")
    obj = _object(name)
    filter_dp = params.get("data_path")
    if filter_dp is not None:
        if not isinstance(filter_dp, str) or not filter_dp.strip():
            raise CommandError("InvalidParams", "data_path must be non-empty when provided.", 400)
        if filter_dp in obj.keys() and not filter_dp.startswith("["):
            filter_dp = f'["{filter_dp}"]'
    include_values = params.get("include_values", True)
    if include_values is None:
        include_values = True
    if not isinstance(include_values, bool):
        raise CommandError("InvalidParams", "include_values must be boolean.", 400)
    results: list[dict[str, Any]] = []
    for fc in _get_fcurves(obj):
        if filter_dp is not None and fc.data_path != filter_dp:
            continue
        entry: dict[str, Any] = {
            "data_path": fc.data_path,
            "array_index": fc.array_index,
        }
        if include_values:
            entry["keyframes"] = [
                {
                    "frame": float(kp.co.x),
                    "value": float(kp.co.y),
                    "interpolation": kp.interpolation,
                }
                for kp in fc.keyframe_points
            ]
        else:
            entry["frames"] = [float(kp.co.x) for kp in fc.keyframe_points]
        results.append(entry)
    return results


def set_interpolation(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("object_name") or params.get("name")
    obj = _object(name)
    raw_interp = params.get("interpolation")
    if not isinstance(raw_interp, str) or raw_interp.upper() not in {
        "LINEAR", "BEZIER", "CONSTANT"
    }:
        raise CommandError(
            "InvalidParams", "interpolation must be LINEAR, BEZIER, or CONSTANT.", 400
        )
    interpolation = raw_interp.upper()
    data_path = params.get("data_path")
    if data_path is not None:
        if not isinstance(data_path, str) or not data_path.strip():
            raise CommandError("InvalidParams", "data_path must be non-empty when provided.", 400)
        if data_path in obj.keys() and not data_path.startswith("["):
            data_path = f'["{data_path}"]'
    frame = params.get("frame")
    if frame is not None:
        frame = _require_int_value(frame, "frame", minimum=0)
    if not obj.animation_data or not obj.animation_data.action:
        raise CommandError(
            "InvalidParams", f"Object '{obj.name}' has no active action/keyframes.", 400
        )
    matched: list[Any] = []
    for fc in _get_fcurves(obj):
        if data_path is not None and fc.data_path != data_path:
            continue
        for kp in fc.keyframe_points:
            if frame is not None and abs(kp.co.x - frame) > 0.01:
                continue
            matched.append(kp)
    if not matched:
        raise CommandError(
            "InvalidParams",
            f"No matching keyframes found on object '{obj.name}' for the requested filters; "
            "no interpolation changed.",
            400,
        )
    for kp in matched:
        kp.interpolation = interpolation
    response = {
        "object_name": obj.name,
        "updated_keyframes_count": len(matched),
        "interpolation": interpolation,
        "data_path": data_path,
        "frame": frame,
    }
    response.update(_shared_action_fields(obj))
    return response


def setup_advanced_pbr_material(params: dict[str, Any]) -> dict[str, Any]:
    """Build an atomic, idempotent triplanar PBR material node tree."""
    material_name = params.get("material_name") or params.get("name")
    if not isinstance(material_name, str) or not material_name.strip():
        raise CommandError("InvalidParameters", "Material name is required.", 400)
    scale = _parse_vector3(params.get("scale", (1.0, 1.0, 1.0)), "scale")
    rotation = _parse_vector3(params.get("rotation", (0.0, 0.0, 0.0)), "rotation")
    translation = _parse_vector3(params.get("translation", (0.0, 0.0, 0.0)), "translation")
    blend = _require_number(params.get("blend", 0.2), "blend", minimum=0.0, maximum=1.0)
    normal_strength = _require_number(
        params.get("normal_strength", 1.0), "normal_strength", minimum=0.0
    )
    metallic = _require_number(
        params.get("metallic", 0.0), "metallic", minimum=0.0, maximum=1.0
    )
    roughness = _require_number(
        params.get("roughness", 0.5), "roughness", minimum=0.0, maximum=1.0
    )
    color_tint_raw = params.get("color_tint")
    color_tint = _parse_color(color_tint_raw)[0] if color_tint_raw is not None else None
    tool_key = "mcp_tool_nodes_setup_advanced_pbr_material"
    map_keys = ("diffuse_map", "roughness_map", "metallic_map", "normal_map")
    provided_maps = {key: params.get(key) for key in map_keys if params.get(key) is not None}
    validated_paths = {
        key: _require_existing_file(path, key.replace("_", " ").capitalize())
        for key, path in provided_maps.items()
    }
    loaded_images: dict[str, Any] = {}
    for key, absolute in validated_paths.items():
        try:
            loaded_images[key] = bpy.data.images.load(absolute, check_existing=True)
        except Exception as exc:
            label = key.replace("_", " ").capitalize()
            raise CommandError(
                "InvalidImage", f"Could not load {label} '{provided_maps[key]}': {exc}", 400
            ) from exc
    existing_material = bpy.data.materials.get(material_name)
    user_nodes = (
        _material_user_nodes(existing_material, tool_key)
        if existing_material is not None
        else []
    )
    warnings = _user_node_warning_messages(user_nodes)
    material = existing_material or bpy.data.materials.new(material_name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Material Output"
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.name = "Principled BSDF"
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    tex_coord = nodes.new("ShaderNodeTexCoord")
    mapping = nodes.new("ShaderNodeMapping")
    links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])
    mapping.inputs["Scale"].default_value = scale
    mapping.inputs["Rotation"].default_value = rotation
    mapping.inputs["Location"].default_value = translation

    def create_map(key: str, socket_name: str, colorspace: str, is_normal: bool = False) -> Any:
        if key not in loaded_images:
            return None
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = loaded_images[key]
        texture.image.colorspace_settings.name = colorspace
        texture.projection = "BOX"
        texture.projection_blend = blend
        links.new(mapping.outputs["Vector"], texture.inputs["Vector"])
        if is_normal:
            normal_node = nodes.new("ShaderNodeNormalMap")
            normal_node.name = "Normal Map"
            normal_node.inputs["Strength"].default_value = normal_strength
            links.new(texture.outputs["Color"], normal_node.inputs["Color"])
            links.new(normal_node.outputs["Normal"], bsdf.inputs[socket_name])
        elif socket_name == "Base Color" and color_tint is not None:
            mix = nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.blend_type = "MULTIPLY"
            mix.inputs[0].default_value = 1.0
            links.new(texture.outputs["Color"], mix.inputs[6])
            mix.inputs[7].default_value = color_tint
            links.new(mix.outputs[2], bsdf.inputs[socket_name])
        else:
            links.new(texture.outputs["Color"], bsdf.inputs[socket_name])
        return texture

    create_map("diffuse_map", "Base Color", "sRGB")
    create_map("roughness_map", "Roughness", "Non-Color")
    create_map("metallic_map", "Metallic", "Non-Color")
    create_map("normal_map", "Normal", "Non-Color", is_normal=True)
    if "diffuse_map" not in loaded_images and color_tint is not None:
        bsdf.inputs["Base Color"].default_value = color_tint
    if "metallic_map" not in loaded_images:
        bsdf.inputs["Metallic"].default_value = metallic
    if "roughness_map" not in loaded_images:
        bsdf.inputs["Roughness"].default_value = roughness
    _store_tool_nodes(material, tool_key)
    response: dict[str, Any] = {
        "material_name": material.name,
        "nodes_created": len(nodes),
        "nodes": [node.name for node in nodes],
        "warnings": warnings,
        "removed_user_nodes": user_nodes,
    }
    response.update(_material_usage_fields(material))
    return response



def _resolve_studio_look(view_transform: str, look: str) -> str:
    scene = bpy.context.scene
    virtual_settings = scene.view_settings
    old_transform = virtual_settings.view_transform
    old_look = virtual_settings.look
    try:
        try:
            virtual_settings.view_transform = view_transform
        except Exception as exc:
            raise CommandError(
                "InvalidParams",
                f"Invalid view_transform '{view_transform}'. Valid options: {exc}",
                400,
            ) from exc
        candidates = [look]
        if look == "Medium High Contrast" and view_transform == "AgX":
            candidates.append("AgX - Medium High Contrast")
        last_error: Exception | None = None
        for candidate in candidates:
            try:
                virtual_settings.look = candidate
                return str(virtual_settings.look)
            except Exception as exc:
                last_error = exc
        raise CommandError(
            "InvalidParams",
            f"Invalid look '{look}' for view_transform '{view_transform}'. "
            f"Valid options: {last_error}",
            400,
        )
    finally:
        try:
            virtual_settings.view_transform = old_transform
            virtual_settings.look = old_look
        except Exception:
            pass


def setup_studio_backdrop_and_lighting(params: dict[str, Any]) -> dict[str, Any]:
    backdrop_name = params.get("backdrop_name", "Studio_Backdrop")
    if not isinstance(backdrop_name, str) or not backdrop_name.strip():
        raise CommandError("InvalidParams", "backdrop_name must be non-empty.", 400)
    backdrop_size = _require_number(
        params.get("backdrop_size", 20.0), "backdrop_size", positive=True
    )
    curve_radius = _require_number(
        params.get("backdrop_curve_radius", 4.0), "backdrop_curve_radius", minimum=0.0
    )
    rgba, _ = _parse_color(params.get("backdrop_color", "#e2e2e2"))
    target_name = params.get("target_object")
    target_obj = None
    if target_name is not None:
        if not isinstance(target_name, str) or not target_name.strip():
            raise CommandError("InvalidParams", "target_object must be non-empty.", 400)
        target_obj = _object(target_name)
    camera_name = params.get("camera_name")
    camera_obj = None
    if camera_name is not None:
        if not isinstance(camera_name, str) or not camera_name.strip():
            raise CommandError("InvalidParams", "camera_name must be non-empty.", 400)
        camera_obj = _object(camera_name)
        if camera_obj.type != "CAMERA":
            raise CommandError(
                "InvalidObjectType",
                f"camera_name '{camera_name}' is {camera_obj.type}, not CAMERA.",
                400,
            )
    light_distance = _require_number(
        params.get("light_distance", 8.0), "light_distance", positive=True
    )
    key_size = _require_number(params.get("key_size", 4.0), "key_size", positive=True)
    key_size_y = _require_number(params.get("key_size_y", 3.0), "key_size_y", positive=True)
    key_energy = _require_number(params.get("key_energy", 1200.0), "key_energy", minimum=0.0)
    fill_size = _require_number(params.get("fill_size", 5.0), "fill_size", positive=True)
    fill_energy = _require_number(params.get("fill_energy", 400.0), "fill_energy", minimum=0.0)
    rim_size = _require_number(params.get("rim_size", 3.0), "rim_size", positive=True)
    rim_energy = _require_number(params.get("rim_energy", 800.0), "rim_energy", minimum=0.0)
    aperture = _require_number(params.get("aperture_fstop", 2.8), "aperture_fstop", positive=True)
    view_transform = params.get("view_transform", "AgX")
    look = params.get("look", "Medium High Contrast")
    if not isinstance(view_transform, str) or not view_transform.strip():
        raise CommandError("InvalidParams", "view_transform must be non-empty.", 400)
    if not isinstance(look, str) or not look.strip():
        raise CommandError("InvalidParams", "look must be non-empty.", 400)
    resolved_look = _resolve_studio_look(view_transform, look)
    existing_backdrop = bpy.data.objects.get(backdrop_name)
    if existing_backdrop is not None and existing_backdrop.get("mcp:role") != "studio_backdrop":
        raise CommandError(
            "InvalidObjectType",
            f"Object '{backdrop_name}' exists and was not created by studio setup.",
            400,
        )
    studio_lights = [
        ("Studio_Key", "studio_key", key_energy, key_size, key_size_y,
         Vector((-0.8, -1.0, 0.8))),
        ("Studio_Fill", "studio_fill", fill_energy, fill_size, fill_size,
         Vector((1.0, -0.6, 0.4))),
        ("Studio_Rim", "studio_rim", rim_energy, rim_size, rim_size,
         Vector((0.2, 1.0, 0.9))),
    ]
    if camera_obj is None:
        scene_camera = bpy.context.scene.camera
        if scene_camera is not None:
            camera_obj = scene_camera
        else:
            existing_studio_camera = bpy.data.objects.get("Studio_Camera")
            if existing_studio_camera is not None:
                if existing_studio_camera.type != "CAMERA":
                    raise CommandError(
                        "InvalidObjectType",
                        "Object 'Studio_Camera' exists and is not CAMERA.",
                        400,
                    )
                camera_obj = existing_studio_camera
    from mathutils import Matrix

    scene = bpy.context.scene
    bpy.context.view_layer.update()
    target_world = (
        target_obj.matrix_world.translation.copy()
        if target_obj is not None
        else Vector((0.0, 0.0, 0.0))
    )
    old_mesh = None
    if existing_backdrop is not None:
        old_mesh = existing_backdrop.data
        bpy.data.objects.remove(existing_backdrop, do_unlink=True)
    mesh = bpy.data.meshes.new(backdrop_name)
    s = backdrop_size
    verts = [
        (-s, -s, 0.0), (s, -s, 0.0), (s, s, 0.0), (-s, s, 0.0),
        (-s, s, s), (s, s, s),
    ]
    faces = [(0, 1, 2, 3), (3, 2, 5, 4)]
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    if old_mesh is not None and old_mesh != mesh and old_mesh.users == 0:
        bpy.data.meshes.remove(old_mesh)
    backdrop_obj = bpy.data.objects.new(backdrop_name, mesh)
    bpy.context.scene.collection.objects.link(backdrop_obj)
    backdrop_obj["mcp:role"] = "studio_backdrop"
    bev = backdrop_obj.modifiers.new("Curve_Bevel", "BEVEL")
    bev.width = curve_radius
    bev.segments = 16
    bev.limit_method = "ANGLE"
    bev.angle_limit = math.radians(45.0)
    sub = backdrop_obj.modifiers.new("Subsurf", "SUBSURF")
    sub.levels = 2
    sub.render_levels = 2
    material_name = f"Mat_{backdrop_name}"
    material = bpy.data.materials.get(material_name)
    if material is None:
        material = bpy.data.materials.new(material_name)
    material.use_nodes = True
    material.diffuse_color = rgba
    bsdf = _principled_node(material)
    if bsdf is None:
        nodes = material.node_tree.nodes
        links = material.node_tree.links
        output = next((n for n in nodes if n.bl_idname == "ShaderNodeOutputMaterial"), None)
        if output is None:
            output = nodes.new("ShaderNodeOutputMaterial")
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    _write_principled_value(bsdf, "Base Color", rgba)
    _write_principled_value(bsdf, "Roughness", 0.8)
    if material.name not in [m.name for m in mesh.materials]:
        mesh.materials.append(material)
    backdrop_obj.matrix_world = Matrix.Translation((0.0, 0.0, 0.0))
    light_results: list[dict[str, Any]] = []
    for light_name, role, energy, size_x, size_y, offset in studio_lights:
        position = target_world + offset * light_distance
        _, entry = _apply_tool_area_light(
            light_name, role, position, target_world, energy, size_x, size_y
        )
        light_results.append(entry)
    if camera_obj is None:
        cam_data = bpy.data.cameras.new("Studio_Camera")
        camera_obj = bpy.data.objects.new("Studio_Camera", cam_data)
        bpy.context.scene.collection.objects.link(camera_obj)
    scene.camera = camera_obj
    camera_pos = target_world + Vector((0.0, -1.2 * light_distance, 0.4 * light_distance))
    cam_dir = target_world - camera_pos
    if cam_dir.length <= 1e-8:
        cam_dir = Vector((0.0, 0.0, -1.0))
    cam_quat = cam_dir.to_track_quat("-Z", "Y")
    camera_obj.matrix_world = Matrix.Translation(camera_pos) @ cam_quat.to_matrix().to_4x4()
    track = next(
        (
            c
            for c in camera_obj.constraints
            if c.type == "TRACK_TO" and getattr(c, "target", None) == target_obj
        ),
        None,
    )
    if track is None:
        track = camera_obj.constraints.new("TRACK_TO")
    if target_obj is not None:
        track.target = target_obj
    track.track_axis = "TRACK_NEGATIVE_Z"
    track.up_axis = "UP_Y"
    camera_obj.data.dof.use_dof = True
    if target_obj is not None:
        camera_obj.data.dof.focus_object = target_obj
    else:
        camera_obj.data.dof.focus_distance = (
            camera_obj.matrix_world.translation - target_world
        ).length
    camera_obj.data.dof.aperture_fstop = aperture
    scene.view_settings.view_transform = view_transform
    scene.view_settings.look = resolved_look
    return {
        "backdrop": backdrop_obj.name,
        "backdrop_size": backdrop_size,
        "backdrop_curve_radius": curve_radius,
        "backdrop_color": [float(v) for v in rgba],
        "backdrop_material": material.name,
        "backdrop_modifiers": [mod.name for mod in backdrop_obj.modifiers],
        "lights": light_results,
        "key_light": light_results[0]["name"],
        "fill_light": light_results[1]["name"],
        "rim_light": light_results[2]["name"],
        "camera": camera_obj.name,
        "camera_constraint": track.name,
        "aperture_fstop": aperture,
        "view_transform": view_transform,
        "look": resolved_look,
        "warnings": [],
    }


def _l11_allocate_modifier_name(obj: Any, preferred: str) -> str:
    if obj.modifiers.get(preferred) is None:
        return preferred
    candidate = f"{preferred}_MCP"
    if obj.modifiers.get(candidate) is None:
        return candidate
    index = 2
    while obj.modifiers.get(f"{candidate}_{index}") is not None:
        index += 1
    return f"{candidate}_{index}"


def _l11_polish_mesh_topology(
    mesh: Any,
    merge_distance: float,
    remove_loose_edges: bool,
) -> None:
    bm = bmesh.new()
    bm.from_mesh(mesh)
    try:
        if len(bm.verts) > 0:
            bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=float(merge_distance))
        if remove_loose_edges:
            loose_edges = [edge for edge in bm.edges if not edge.link_faces]
            if loose_edges:
                bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
            loose_verts = [vertex for vertex in bm.verts if not vertex.link_edges]
            if loose_verts:
                bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()


def _l11_polish_shading(mesh: Any, auto_smooth_angle: float) -> None:
    edge_normals: dict[tuple[int, int], list[Any]] = {}
    for polygon in mesh.polygons:
        polygon.use_smooth = True
        normal = polygon.normal.copy()
        vertices = list(polygon.vertices)
        for index, vertex in enumerate(vertices):
            other = vertices[(index + 1) % len(vertices)]
            key = (min(int(vertex), int(other)), max(int(vertex), int(other)))
            edge_normals.setdefault(key, []).append(normal)
    threshold = math.radians(float(auto_smooth_angle))
    for edge in mesh.edges:
        key = (min(int(edge.vertices[0]), int(edge.vertices[1])),
               max(int(edge.vertices[0]), int(edge.vertices[1])))
        normals = edge_normals.get(key, [])
        sharp = False
        if len(normals) >= 2:
            first = normals[0]
            second = normals[1]
            if first.length > 1e-12 and second.length > 1e-12:
                first.normalize()
                second.normalize()
                dot = max(-1.0, min(1.0, float(first.dot(second))))
                sharp = math.acos(dot) > threshold
        edge.use_edge_sharp = sharp
    if hasattr(mesh, "use_auto_smooth"):
        mesh.use_auto_smooth = True
        mesh.auto_smooth_angle = threshold


def _l11_ensure_polish_modifier(obj: Any, keep_sharp: bool) -> Any:
    stored = obj.get("mcp:polish_weighted_normal")
    modifier = obj.modifiers.get(stored) if isinstance(stored, str) else None
    if modifier is None or modifier.type != "WEIGHTED_NORMAL":
        name = _l11_allocate_modifier_name(obj, "MCP_Weighted_Normals")
        modifier = obj.modifiers.new(name=name, type="WEIGHTED_NORMAL")
        obj["mcp:polish_weighted_normal"] = modifier.name
    modifier.keep_sharp = bool(keep_sharp)
    return modifier


def polish_topology(params: dict[str, Any]) -> dict[str, Any]:
    """Polish topology safely without applying transforms, moving origins or losing data."""
    raw_objects = params.get("objects", None)
    if raw_objects is None or raw_objects == []:
        objects = [
            obj for obj in bpy.context.selected_objects
            if obj.type == "MESH"
        ]
        if not objects:
            raise CommandError(
                "NoObjectsSelected",
                "Provide objects list or select at least one mesh object.",
                400,
            )
    else:
        if not isinstance(raw_objects, list | tuple):
            raise CommandError("InvalidParams", "objects must be a list of mesh names or null.", 400)
        objects = []
        seen: set[str] = set()
        for name in raw_objects:
            if not isinstance(name, str) or not name.strip():
                raise CommandError("InvalidParams", "objects entries must be non-empty strings.", 400)
            obj = _object(name)
            if obj.type != "MESH":
                raise CommandError(
                    "InvalidObjectType",
                    f"Object '{obj.name}' is not a mesh (type={obj.type}); no objects were modified.",
                    400,
                )
            if obj.name not in seen:
                seen.add(obj.name)
                objects.append(obj)
    raw_merge = params.get("merge_distance", 0.0001)
    merge_distance = 0.0001 if raw_merge is None else _l11_require_number(
        raw_merge, "merge_distance", minimum=0.0
    )
    remove_loose_edges = _l11_optional_bool(params, "remove_loose_edges", True)
    keep_sharp = _l11_optional_bool(params, "keep_sharp", True)
    raw_angle = params.get("auto_smooth_angle", 30.0)
    auto_smooth_angle = 30.0 if raw_angle is None else _l11_require_number(
        raw_angle, "auto_smooth_angle", minimum=0.0, maximum=180.0
    )
    unique_meshes: dict[int, dict[str, Any]] = {}
    for obj in objects:
        key = id(obj.data)
        entry = unique_meshes.setdefault(key, {"mesh": obj.data, "objects": []})
        entry["objects"].append(obj)
    details: list[dict[str, Any]] = []
    warnings: list[str] = []
    affected_objects: set[str] = set()
    shared_meshes: list[dict[str, Any]] = []
    total_vertices_before = 0
    total_vertices_after = 0
    total_faces_before = 0
    total_faces_after = 0
    for entry in unique_meshes.values():
        mesh = entry["mesh"]
        mesh_objects = entry["objects"]
        vertices_before = len(mesh.vertices)
        faces_before = len(mesh.polygons)
        shape_keys_present = mesh.shape_keys is not None
        custom_normals_present = bool(
            getattr(mesh, "has_custom_normals", False)
            or getattr(mesh, "has_custom_split_normals", False)
        )
        skipped_reason = None
        if shape_keys_present and custom_normals_present:
            skipped_reason = "shape_keys_and_custom_normals_preserved_topology_skipped"
        elif shape_keys_present:
            skipped_reason = "shape_keys_preserved_topology_skipped"
        elif custom_normals_present:
            skipped_reason = "custom_normals_preserved_topology_skipped"
        else:
            try:
                _l11_polish_mesh_topology(mesh, merge_distance, remove_loose_edges)
            except Exception as exc:
                raise CommandError(
                    "PolishFailed",
                    f"Topology polish failed for mesh '{mesh.name}': {exc}",
                    500,
                ) from exc
        _l11_polish_shading(mesh, auto_smooth_angle)
        vertices_after = len(mesh.vertices)
        faces_after = len(mesh.polygons)
        all_mesh_objects = sorted({
            other.name for other in bpy.data.objects
            if other.type == "MESH" and other.data == mesh
        })
        target_names = {obj.name for obj in mesh_objects}
        for obj in mesh_objects:
            modifier = _l11_ensure_polish_modifier(obj, keep_sharp)
            shared_users = sorted(name for name in all_mesh_objects if name != obj.name)
            affected_objects.update(shared_users)
            detail_warnings: list[str] = []
            if skipped_reason == "shape_keys_preserved_topology_skipped":
                message = (
                    f"Object '{obj.name}' has shape keys; merge/loose topology cleanup was "
                    "skipped to preserve them."
                )
                detail_warnings.append(message)
                warnings.append(message)
            elif skipped_reason == "custom_normals_preserved_topology_skipped":
                message = (
                    f"Object '{obj.name}' has custom normals; merge/loose topology cleanup "
                    "was skipped to preserve them."
                )
                detail_warnings.append(message)
                warnings.append(message)
            elif skipped_reason == "shape_keys_and_custom_normals_preserved_topology_skipped":
                message = (
                    f"Object '{obj.name}' has shape keys and custom normals; merge/loose "
                    "topology cleanup was skipped to preserve them."
                )
                detail_warnings.append(message)
                warnings.append(message)
            if shared_users:
                message = (
                    f"Mesh data for '{obj.name}' is shared with: {', '.join(shared_users)}; "
                    "topology/shading changes also affect those objects."
                )
                detail_warnings.append(message)
                warnings.append(message)
            details.append({
                "name": obj.name,
                "vertices_before": vertices_before,
                "vertices_after": vertices_after,
                "faces_before": faces_before,
                "faces_after": faces_after,
                "modifier_name": modifier.name,
                "keep_sharp": bool(modifier.keep_sharp),
                "auto_smooth_angle": float(auto_smooth_angle),
                "shape_keys_preserved": shape_keys_present,
                "custom_normals_preserved": custom_normals_present,
                "skipped_topology_reason": skipped_reason,
                "shared_mesh_users": shared_users,
                "warnings": detail_warnings,
            })
            total_vertices_before += vertices_before
            total_vertices_after += vertices_after
            total_faces_before += faces_before
            total_faces_after += faces_after
        if len(all_mesh_objects) > 1:
            shared_meshes.append({
                "mesh": mesh.name,
                "users": all_mesh_objects,
                "targets": sorted(target_names),
            })
    response = {
        "polished_count": len(details),
        "objects": [detail["name"] for detail in details],
        "vertices_before": total_vertices_before,
        "vertices_after": total_vertices_after,
        "faces_before": total_faces_before,
        "faces_after": total_faces_after,
        "details": details,
        "affected_objects": sorted(affected_objects),
        "shared_meshes": shared_meshes,
        "warnings": warnings,
        "preserved": [
            "object transforms/matrix_world and origin",
            "UV layers, materials and vertex groups",
            "user modifiers and children/parenting",
            "custom normals and shape keys (topology skipped for those meshes)",
            "hidden state, selection, active object and current frame",
        ],
        "limitations": (
            "Merge/loose cleanup is skipped for meshes with shape keys or custom normals so "
            "they are preserved; shared mesh users are listed; one undo step covers the call."
        ),
    }
    return response


@_restore_mode_after_call
def setup_subdivision_modeling(params: dict[str, Any]) -> dict[str, Any]:
    """Add an editable creased subdivision modifier without moving the object."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    if obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"setup_subdivision_modeling requires a MESH object; '{obj.name}' is {obj.type}.",
            400,
        )
    _raise_if_hidden(obj, "setup_subdivision_modeling")
    if obj.data is None or len(obj.data.vertices) == 0:
        raise CommandError(
            "EmptyMesh",
            f"Mesh object '{obj.name}' has no geometry for subdivision modeling.",
            400,
        )
    _raise_if_shared_data(obj, "set up subdivision modeling on")
    levels = _require_integer(params.get("levels", 2), "levels", minimum=0)
    render_levels = _require_integer(params.get("render_levels", 3), "render_levels", minimum=0)
    if levels > 6 or render_levels > 6:
        raise CommandError("InvalidParams", "levels and render_levels must be between 0 and 6.", 400)
    angle_limit_deg = _require_number(params.get("angle_limit", 40.0), "angle_limit", minimum=0.0, maximum=180.0)
    crease_weight = _require_number(
        params.get("crease_weight", 1.0), "crease_weight", minimum=0.0, maximum=1.0
    )
    angle_limit = math.radians(angle_limit_deg)
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.context.view_layer.update()
        bpy.ops.object.mode_set(mode="EDIT")
        bm = bmesh.from_edit_mesh(obj.data)
        bm.normal_update()
        if hasattr(bm.edges.layers, "crease"):
            crease_layer = bm.edges.layers.crease.verify()
        else:
            crease_layer = bm.edges.layers.float.get("crease_edge") or bm.edges.layers.float.new(
                "crease_edge"
            )
        for edge in bm.edges:
            edge[crease_layer] = 0.0
        sharp_count = 0
        for edge in bm.edges:
            if edge.is_boundary:
                edge[crease_layer] = crease_weight
                sharp_count += 1
            elif len(edge.link_faces) == 2:
                f1, f2 = edge.link_faces
                if f1.normal.angle(f2.normal) >= angle_limit:
                    edge[crease_layer] = crease_weight
                    sharp_count += 1
        bmesh.update_edit_mesh(obj.data)
        bpy.ops.object.mode_set(mode="OBJECT")
    except Exception as exc:  # noqa: BLE001 - keep clear failure and object mode
        current = bpy.context.object
        if current is not None and current.mode != "OBJECT" and current.name == obj.name:
            bpy.ops.object.mode_set(mode="OBJECT")
        if isinstance(exc, CommandError):
            raise
        raise CommandError("SubdivisionSetupFailed", f"Subdivision setup failed: {exc}", 500) from exc
    finally:
        bpy.ops.object.mode_set(mode="OBJECT") if bpy.context.object is not None else None
        _restore_selection(previous_selection, previous_active)
    modifier_name = "MCP_Subdivision"
    existing = obj.modifiers.get(modifier_name)
    if existing is not None:
        obj.modifiers.remove(existing)
    sub_mod = obj.modifiers.new(name=modifier_name, type="SUBSURF")
    sub_mod.levels = levels
    sub_mod.render_levels = render_levels
    sub_mod.boundary_smooth = "ALL"
    bpy.context.view_layer.update()
    return {
        "object_name": obj.name,
        "sharp_edges_creased": sharp_count,
        "subdivision_levels": levels,
        "render_levels": render_levels,
        "angle_limit": angle_limit_deg,
        "crease_weight": crease_weight,
        "modifier_name": sub_mod.name,
        "applied": False,
        "editable": True,
        "vertices": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
    }


def remesh_for_sculpting(params: dict[str, Any]) -> dict[str, Any]:
    """Apply a destructive voxel or QuadriFlow remesh while keeping transforms."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    if obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"remesh_for_sculpting requires a MESH object; '{obj.name}' is {obj.type}.",
            400,
        )
    _raise_if_hidden(obj, "remesh_for_sculpting")
    if obj.data is None or len(obj.data.vertices) == 0:
        raise CommandError(
            "EmptyMesh",
            f"Mesh object '{obj.name}' has no geometry to remesh.",
            400,
        )
    _raise_if_shared_data(obj, "remesh")
    raw_type = params.get("remesh_type", "VOXEL")
    if not isinstance(raw_type, str) or raw_type.upper() not in {"VOXEL", "QUADRIFLOW"}:
        raise CommandError(
            "InvalidParams",
            "remesh_type must be VOXEL or QUADRIFLOW.",
            400,
        )
    remesh_type = raw_type.upper()
    voxel_size = _require_number(params.get("voxel_size", 0.05), "voxel_size", positive=True)
    target_faces = _require_integer(params.get("target_faces", 3000), "target_faces", minimum=10)
    if target_faces > 1000000:
        raise CommandError("InvalidParams", "target_faces must be at most 1000000.", 400)
    use_symmetry = params.get("use_symmetry", True)
    preserve_sharp = params.get("preserve_sharp", True)
    if not isinstance(use_symmetry, bool) or not isinstance(preserve_sharp, bool):
        raise CommandError("InvalidParams", "use_symmetry and preserve_sharp must be booleans.", 400)
    previous_selection = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.context.view_layer.update()
        if remesh_type == "VOXEL":
            obj.data.remesh_voxel_size = voxel_size
            if hasattr(obj.data, "remesh_mode"):
                obj.data.remesh_mode = "VOXEL"
            if hasattr(obj.data, "use_remesh_fix_poles"):
                obj.data.use_remesh_fix_poles = True
            remesh_result = bpy.ops.object.voxel_remesh()
            parameter_value = voxel_size
        else:
            operator = bpy.ops.object.quadriflow_remesh
            props = operator.get_rna_type().properties.keys()
            kwargs: dict[str, Any] = {
                "target_faces": target_faces,
                "use_mesh_symmetry": use_symmetry,
            }
            if "use_preserve_sharp" in props:
                kwargs["use_preserve_sharp"] = preserve_sharp
            elif "preserve_sharp" in props:
                kwargs["preserve_sharp"] = preserve_sharp
            try:
                remesh_result = operator(**kwargs)
            except Exception as exc:  # noqa: BLE001 - expose operator/version reason
                raise CommandError(
                    "QuadriflowFailed",
                    f"Quadriflow remesh failed for '{obj.name}': {exc}. "
                    "Try remesh_type='VOXEL' or another target_faces value.",
                    400,
                ) from exc
            parameter_value = target_faces
        if "FINISHED" not in remesh_result:
            raise CommandError(
                "RemeshFailed",
                f"Blender did not remesh '{obj.name}' (result: {sorted(remesh_result)}). "
                "Adjust remesh_type/size parameters and try again.",
                400,
            )
    except Exception as exc:  # noqa: BLE001 - restore selection and report clear failure
        if isinstance(exc, CommandError):
            raise
        raise CommandError("RemeshFailed", f"Remesh failed for '{obj.name}': {exc}", 400) from exc
    finally:
        _restore_selection(previous_selection, previous_active)
        bpy.context.view_layer.update()
    if len(obj.data.vertices) == 0:
        raise CommandError(
            "EmptyRemesh",
            f"Remesh produced an empty mesh for '{obj.name}'; reduce voxel_size or adjust target_faces.",
            400,
        )
    return {
        "object_name": obj.name,
        "remesh_type": remesh_type,
        "parameter_value": parameter_value,
        "voxel_size": voxel_size,
        "target_faces": target_faces,
        "use_symmetry": use_symmetry,
        "preserve_sharp": preserve_sharp,
        "applied": True,
        "editable": False,
        "destructive": True,
        "vertices": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "bounds": _bounds_for(obj),
    }


def _set_glare_bloom(glare_node: Any) -> None:
    """Configure a Glare node as bloom across Blender 3.6-5.3 APIs."""
    if hasattr(glare_node, "glare_type"):
        glare_node.glare_type = "BLOOM"
        if hasattr(glare_node, "quality"):
            glare_node.quality = "MEDIUM"
        return
    for socket_name, value in (("Type", "Bloom"), ("Quality", "Medium")):
        if socket_name in glare_node.inputs:
            try:
                glare_node.inputs[socket_name].default_value = value
            except Exception:  # noqa: BLE001 - best effort for enum socket changes
                pass


def _enable_compositor_bloom(scene: Any) -> str:
    """Enable a compositor Glare bloom, using the API of this Blender version."""
    version = bpy.app.version
    if version >= (5, 0, 0):
        group = getattr(scene, "compositing_node_group", None)
        if group is None:
            group = bpy.data.node_groups.get("MCP_Compositor")
            if group is None:
                group = bpy.data.node_groups.new("MCP_Compositor", "CompositorNodeTree")
            interface = getattr(group, "interface", None)
            if interface is not None:
                if hasattr(interface, "items_tree"):
                    existing = list(interface.items_tree)
                else:
                    raw_items = getattr(interface, "items", [])
                    existing = list(raw_items() if callable(raw_items) else raw_items)
                has_output = any(
                    getattr(item, "item_type", "SOCKET") == "SOCKET"
                    and getattr(item, "in_out", None) == "OUTPUT"
                    for item in existing
                )
                if not has_output:
                    interface.new_socket(
                        name="Image", in_out="OUTPUT", socket_type="NodeSocketColor"
                    )
            scene.compositing_node_group = group
        if hasattr(scene, "use_nodes"):
            try:
                scene.use_nodes = True
            except Exception:  # noqa: BLE001 - deprecated flag may be read-only
                pass
    else:
        tree = getattr(scene, "node_tree", None)
        if tree is None:
            try:
                scene.use_nodes = True
            except Exception:  # noqa: BLE001 - old compositor toggle
                pass
            tree = getattr(scene, "node_tree", None)
        if tree is None:
            return "Bloom unavailable: scene compositor node tree is not accessible."
        group = tree
    nodes = group.nodes
    links = group.links
    render_layers = next(
        (
            node
            for node in nodes
            if node.bl_idname in {"CompositorNodeRLayers", "CompositorNodeRlayers"}
            or getattr(node, "type", None) == "R_LAYERS"
        ),
        None,
    )
    if render_layers is None:
        try:
            render_layers = nodes.new("CompositorNodeRLayers")
        except Exception as exc:  # noqa: BLE001 - compositor node API variance
            return f"Bloom unavailable: Render Layers node failed: {exc}"
    glare_node = next(
        (
            node
            for node in nodes
            if node.bl_idname == "CompositorNodeGlare" or getattr(node, "type", None) == "GLARE"
        ),
        None,
    )
    if glare_node is None:
        try:
            glare_node = nodes.new("CompositorNodeGlare")
        except Exception as exc:  # noqa: BLE001 - compositor node API variance
            return f"Bloom unavailable: Glare node failed: {exc}"
    _set_glare_bloom(glare_node)
    output_node = next(
        (
            node
            for node in nodes
            if node.bl_idname in {"NodeGroupOutput", "CompositorNodeComposite"}
            or getattr(node, "type", None) == "COMPOSITE"
        ),
        None,
    )
    if output_node is None:
        output_type = "NodeGroupOutput" if version >= (5, 0, 0) else "CompositorNodeComposite"
        try:
            output_node = nodes.new(output_type)
        except Exception as exc:  # noqa: BLE001 - compositor node API variance
            return f"Bloom unavailable: compositor output node failed: {exc}"
    image_output = render_layers.outputs.get("Image") if hasattr(render_layers.outputs, "get") else None
    if image_output is None and len(render_layers.outputs):
        image_output = render_layers.outputs[0]
    glare_input = glare_node.inputs.get("Image") if hasattr(glare_node.inputs, "get") else None
    if glare_input is None and len(glare_node.inputs):
        glare_input = glare_node.inputs[0]
    if image_output is not None and glare_input is not None:
        if not any(
            link.from_node == render_layers and link.to_node == glare_node for link in links
        ):
            links.new(image_output, glare_input)
    glare_outputs = glare_node.outputs
    glare_output = glare_outputs.get("Image") if hasattr(glare_outputs, "get") else None
    if glare_output is None and len(glare_outputs):
        glare_output = glare_outputs[0]
    output_input = None
    if output_node is not None:
        output_input = (
            output_node.inputs.get("Image") if hasattr(output_node.inputs, "get") else None
        )
        if output_input is None and len(output_node.inputs):
            output_input = output_node.inputs[0]
    if glare_output is not None and output_input is not None:
        if not any(
            link.from_node == glare_node and link.to_node == output_node for link in links
        ):
            links.new(glare_output, output_input)
    return "Enabled via Compositor"



def set_renderer_effects(params: dict[str, Any]) -> dict[str, Any]:
    for key in ("bloom", "ambient_occlusion", "raytracing", "screen_space_reflections"):
        if key in params and params[key] is not None and not isinstance(params[key], bool):
            raise CommandError("InvalidParams", f"{key} must be boolean.", 400)
    bloom = bool(params.get("bloom", True))
    ao = bool(params.get("ambient_occlusion", True))
    if "raytracing" in params:
        raytracing = bool(params["raytracing"])
    elif "screen_space_reflections" in params and params["screen_space_reflections"] is not None:
        raytracing = bool(params["screen_space_reflections"])
    else:
        raytracing = True
    ssr_requested = params.get("screen_space_reflections")
    scene = bpy.context.scene
    applied: dict[str, Any] = {}
    unsupported: dict[str, str] = {}
    response: dict[str, Any] = {}
    if scene.render.engine not in {"EEVEE", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"}:
        try:
            set_render_engine({"engine": "EEVEE"})
        except CommandError as exc:
            message = f"Bloom unavailable: {exc}"
            return {
                "engine": scene.render.engine,
                "bloom": message,
                "applied": {},
                "unsupported": {"bloom": message},
                "raytracing": False,
            }
    response["engine"] = scene.render.engine
    eevee = scene.eevee
    if hasattr(eevee, "use_gtao"):
        eevee.use_gtao = ao
        applied["ambient_occlusion"] = ao
        response["ambient_occlusion"] = ao
    elif hasattr(eevee, "use_ambient_occlusion"):
        eevee.use_ambient_occlusion = ao
        applied["ambient_occlusion"] = ao
        response["ambient_occlusion"] = ao
    else:
        message = "Ambient occlusion is not available in this Blender EEVEE version."
        unsupported["ambient_occlusion"] = message
        response["ambient_occlusion"] = f"Unavailable: {message}"
    if hasattr(eevee, "use_raytracing"):
        eevee.use_raytracing = raytracing
        applied["raytracing"] = bool(eevee.use_raytracing)
        response["raytracing"] = bool(eevee.use_raytracing)
        if ssr_requested is not None:
            applied["screen_space_reflections"] = bool(ssr_requested)
            response["screen_space_reflections"] = bool(ssr_requested)
    elif hasattr(eevee, "use_ssr"):
        eevee.use_ssr = raytracing
        applied["raytracing"] = raytracing
        applied["screen_space_reflections"] = raytracing
        response["raytracing"] = raytracing
        response["screen_space_reflections"] = raytracing
    else:
        message = "Raytracing/screen-space reflections are not available in this EEVEE."
        unsupported["raytracing"] = message
        response["raytracing"] = f"Unavailable: {message}"
    if hasattr(eevee, "use_bloom"):
        eevee.use_bloom = bloom
        applied["bloom"] = bloom
        response["bloom"] = bool(eevee.use_bloom)
    else:
        if bloom:
            try:
                result = _enable_compositor_bloom(scene)
            except Exception as exc:
                result = f"Bloom unavailable: {exc}"
            if isinstance(result, str) and result == "Enabled via Compositor":
                applied["bloom"] = result
                response["bloom"] = result
            else:
                message = result if isinstance(result, str) else "Bloom unavailable."
                if not any(
                    word in message.lower() for word in ("unavailable", "failed", "unsupported")
                ):
                    message = f"Bloom unavailable: {message}"
                unsupported["bloom"] = message
                response["bloom"] = message
        else:
            message = "Native bloom is unavailable in this Blender EEVEE version."
            unsupported["bloom"] = message
            response["bloom"] = "Disabled (native bloom unavailable)"
    response["applied"] = applied
    response["unsupported"] = unsupported
    return response



def render_viewport_to_base64(params: dict[str, Any]) -> dict[str, Any]:
    if bpy.app.background:
        raise CommandError(
            "ViewportRenderUnavailable",
            "render_viewport_to_base64 requires an OpenGL/3D viewport and cannot run in "
            "--background (no OpenGL context). Use render_image with a camera instead.",
            400,
        )
    screen = bpy.context.screen
    area = next((a for a in screen.areas if a.type == "VIEW_3D"), None) if screen else None
    if area is None:
        raise CommandError(
            "ViewportRenderUnavailable",
            "No 3D viewport is available to capture. Use render_image with a camera instead.",
            400,
        )
    scene = bpy.context.scene
    images_before = set(bpy.data.images.keys())
    import base64
    import tempfile

    raw = b""
    with tempfile.TemporaryDirectory(prefix="mcp_viewport_") as temp_dir:
        temp_file = os.path.join(temp_dir, "viewport.png")
        try:
            with _render_output_guard(scene):
                image = scene.render.image_settings
                if hasattr(image, "media_type"):
                    image.media_type = "IMAGE"
                image.file_format = "PNG"
                scene.render.filepath = temp_file
                scene.render.resolution_percentage = _viewport_preview_percentage(
                    scene.render.resolution_x,
                    scene.render.resolution_y,
                    scene.render.resolution_percentage,
                )
                bpy.ops.render.opengl(write_still=True, view_context=True)
                if not os.path.isfile(temp_file) or os.path.getsize(temp_file) == 0:
                    raise CommandError(
                        "ViewportRenderFailed",
                        "Viewport render produced no file.",
                        500,
                    )
                with open(temp_file, "rb") as handle:
                    raw = handle.read()
        finally:
            for image_name in list(bpy.data.images.keys()):
                if image_name not in images_before:
                    image_datablock = bpy.data.images.get(image_name)
                    if image_datablock is not None and image_datablock.users == 0:
                        with contextlib.suppress(Exception):
                            bpy.data.images.remove(image_datablock)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise CommandError(
            "ViewportRenderFailed", "Viewport render is not a valid PNG.", 500
        )
    encoded = base64.b64encode(raw).decode("ascii")
    return {
        "success": True,
        "format": "PNG",
        "mime_type": "image/png",
        "image_base64": f"data:image/png;base64,{encoded}",
        "bytes": len(raw),
        "background": False,
    }


def _skeleton_bone_specs(skeleton_type: str) -> list[tuple[str, Any, Any, str | None]]:
    if skeleton_type == "HUMANOID":
        return [
            ("Hips", (0.0, 0.0, 1.0), (0.0, 0.0, 1.2), None),
            ("Spine", (0.0, 0.0, 1.2), (0.0, 0.0, 1.5), "Hips"),
            ("Neck", (0.0, 0.0, 1.5), (0.0, 0.0, 1.6), "Spine"),
            ("Head", (0.0, 0.0, 1.6), (0.0, 0.0, 1.85), "Neck"),
            ("Leg.L", (0.15, 0.0, 1.0), (0.15, 0.0, 0.5), "Hips"),
            ("Foot.L", (0.15, 0.0, 0.5), (0.15, 0.2, 0.0), "Leg.L"),
            ("Leg.R", (-0.15, 0.0, 1.0), (-0.15, 0.0, 0.5), "Hips"),
            ("Foot.R", (-0.15, 0.0, 0.5), (-0.15, 0.2, 0.0), "Leg.R"),
            ("Arm.L", (0.2, 0.0, 1.45), (0.5, 0.0, 1.2), "Spine"),
            ("Hand.L", (0.5, 0.0, 1.2), (0.6, 0.0, 1.1), "Arm.L"),
            ("Arm.R", (-0.2, 0.0, 1.45), (-0.5, 0.0, 1.2), "Spine"),
            ("Hand.R", (-0.5, 0.0, 1.2), (-0.6, 0.0, 1.1), "Arm.R"),
        ]
    return [("Root", (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), None)]


def create_character_skeleton(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name", "Skeleton")
    if name is None:
        name = "Skeleton"
    if not isinstance(name, str) or not name.strip():
        raise CommandError("InvalidParams", "name must be a non-empty string.", 400)
    raw_type = params.get("skeleton_type", "HUMANOID")
    if raw_type is None:
        raw_type = "HUMANOID"
    if not isinstance(raw_type, str) or raw_type.upper() not in {"HUMANOID", "ROOT"}:
        raise CommandError("InvalidParams", "skeleton_type must be HUMANOID or ROOT.", 400)
    skeleton_type = raw_type.upper()
    scene = bpy.context.scene
    old_frame = scene.frame_current
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    existing = bpy.data.objects.get(name)
    if existing is not None:
        if existing.type != "ARMATURE" or existing.get("mcp:skeleton_created") is not True:
            raise CommandError(
                "NameConflict",
                f"Object '{name}' already exists and was not created by "
                "create_character_skeleton.",
                400,
            )
        stored_type_raw = existing.get("mcp:skeleton_type")
        if isinstance(stored_type_raw, str) and stored_type_raw.strip():
            stored_type = stored_type_raw.upper()
        else:
            existing_bone_names = set(existing.data.bones.keys())
            stored_type = (
                "ROOT"
                if existing_bone_names and existing_bone_names.issubset({"Root"})
                else "HUMANOID"
            )
        if stored_type != skeleton_type:
            raise CommandError(
                "InvalidParams",
                f"Object '{name}' already exists as a skeleton with skeleton_type "
                f"'{stored_type}'; changing it to '{skeleton_type}' is not allowed. "
                "Use another name for the new skeleton. No changes were made.",
                400,
            )
        standard_names = [item[0] for item in _skeleton_bone_specs(skeleton_type)]
        existing_names = set(existing.data.bones.keys())
        missing = [item for item in standard_names if item not in existing_names]
        warnings: list[str] = []
        if missing:
            warnings.append(
                f"Existing skeleton '{name}' is missing standard {skeleton_type} "
                f"bone(s): {', '.join(missing)}; missing bones were not recreated."
            )
        existing_details = [
            {
                "name": bone.name,
                "parent": bone.parent.name if bone.parent else None,
                "head": [float(v) for v in bone.head_local],
                "tail": [float(v) for v in bone.tail_local],
            }
            for bone in existing.data.bones
        ]
        return {
            "armature_name": existing.name,
            "skeleton_type": skeleton_type,
            "bones_created": [],
            "bones": existing_details,
            "existing_bones": existing_details,
            "missing_bones": missing,
            "warnings": warnings,
            "warning": warnings[0] if warnings else None,
            "created": False,
            "reused": True,
            "frame_restored": scene.frame_current == old_frame,
        }
    arm_data = bpy.data.armatures.new(f"{name}_Data")
    arm_obj = bpy.data.objects.new(name, arm_data)
    scene.collection.objects.link(arm_obj)
    arm_obj["mcp:skeleton_created"] = True
    arm_obj["mcp:skeleton_type"] = skeleton_type
    bones_created: list[str] = []
    try:
        bpy.ops.object.select_all(action="DESELECT")
        arm_obj.select_set(True)
        bpy.context.view_layer.objects.active = arm_obj
        if arm_obj.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.mode_set(mode="EDIT")
        edit_bones: dict[str, Any] = {}
        for bone_name, head, tail, parent_name in _skeleton_bone_specs(skeleton_type):
            edit_bone = arm_data.edit_bones.new(bone_name)
            edit_bone.head = head
            edit_bone.tail = tail
            if parent_name is not None:
                edit_bone.parent = edit_bones[parent_name]
            edit_bones[bone_name] = edit_bone
            bones_created.append(bone_name)
        bpy.ops.object.mode_set(mode="OBJECT")
    except Exception:
        with contextlib.suppress(Exception):
            if bpy.context.view_layer.objects.active is not None:
                bpy.ops.object.mode_set(mode="OBJECT")
        raise
    finally:
        _restore_selection(old_selected, old_active)
        with contextlib.suppress(Exception):
            scene.frame_set(old_frame)
    bone_details = [
        {
            "name": bone.name,
            "parent": bone.parent.name if bone.parent else None,
            "head": [float(v) for v in bone.head_local],
            "tail": [float(v) for v in bone.tail_local],
        }
        for bone in arm_obj.data.bones
    ]
    return {
        "armature_name": arm_obj.name,
        "skeleton_type": skeleton_type,
        "bones_created": bones_created,
        "bones": bone_details,
        "existing_bones": [],
        "missing_bones": [],
        "warnings": [],
        "warning": None,
        "created": True,
        "reused": False,
        "frame_restored": scene.frame_current == old_frame,
    }


def _weighted_vertex_count(mesh_obj: Any, arm_obj: Any) -> int:
    bone_names = {bone.name for bone in arm_obj.data.bones}
    valid_indices = {
        group.index for group in mesh_obj.vertex_groups if group.name in bone_names
    }
    count = 0
    for vertex in mesh_obj.data.vertices:
        if any(
            group.group in valid_indices and group.weight > 1e-6 for group in vertex.groups
        ):
            count += 1
    return count


def bind_mesh_to_armature(params: dict[str, Any]) -> dict[str, Any]:
    mesh_obj = _object(params.get("mesh_name"))
    if mesh_obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"Object '{mesh_obj.name}' is not a MESH.",
            400,
        )
    arm_obj = _object(params.get("armature_name"))
    if arm_obj.type != "ARMATURE":
        raise CommandError(
            "InvalidObjectType",
            f"Object '{arm_obj.name}' is not an ARMATURE.",
            400,
        )
    if mesh_obj.data is None or len(mesh_obj.data.vertices) == 0:
        raise CommandError("EmptyMesh", "Cannot bind an empty mesh to an armature.", 400)
    if len(arm_obj.data.bones) == 0:
        raise CommandError("InvalidParams", "Armature has no bones to bind to.", 400)
    scene = bpy.context.scene
    old_frame = scene.frame_current
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    old_mode = old_active.mode if old_active is not None else "OBJECT"
    world_before = mesh_obj.matrix_world.copy()
    existing_modifier = next(
        (
            mod for mod in mesh_obj.modifiers
            if mod.type == "ARMATURE" and getattr(mod, "object", None) == arm_obj
        ),
        None,
    )
    if existing_modifier is not None and _weighted_vertex_count(mesh_obj, arm_obj) > 0:
        try:
            _restore_selection(old_selected, old_active)
        finally:
            with contextlib.suppress(Exception):
                scene.frame_set(old_frame)
        return {
            "mesh_name": mesh_obj.name,
            "armature_name": arm_obj.name,
            "modifier_name": existing_modifier.name,
            "reused": True,
            "weights_assigned": True,
            "weighted_vertices": _weighted_vertex_count(mesh_obj, arm_obj),
            "total_vertices": len(mesh_obj.data.vertices),
            "vertex_groups": [group.name for group in mesh_obj.vertex_groups],
            "world_position_preserved": True,
            "status": "Mesh already bound to this armature; reused existing modifier.",
        }
    before_modifiers = {mod.name for mod in mesh_obj.modifiers}
    before_groups = {group.name for group in mesh_obj.vertex_groups}
    parent_before = mesh_obj.parent
    matrix_parent_inverse_before = mesh_obj.matrix_parent_inverse.copy()
    new_modifier = None
    try:
        bpy.ops.object.select_all(action="DESELECT")
        mesh_obj.select_set(True)
        arm_obj.select_set(True)
        bpy.context.view_layer.objects.active = arm_obj
        if arm_obj.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        result = bpy.ops.object.parent_set(type="ARMATURE_AUTO")
        if "FINISHED" not in result:
            raise CommandError("BindFailed", f"parent_set returned {result}.", 500)
        mesh_obj.matrix_world = world_before
        bpy.context.view_layer.update()
        armature_modifiers = [
            mod for mod in mesh_obj.modifiers
            if mod.type == "ARMATURE" and getattr(mod, "object", None) == arm_obj
        ]
        new_modifier = next(
            (mod for mod in reversed(armature_modifiers) if mod.name not in before_modifiers),
            armature_modifiers[0] if armature_modifiers else None,
        )
        weighted = _weighted_vertex_count(mesh_obj, arm_obj)
        if new_modifier is None or weighted == 0:
            raise CommandError(
                "AutoWeightsFailed",
                f"Automatic weights did not assign any bone weights to '{mesh_obj.name}' "
                f"from '{arm_obj.name}' (weighted vertices: {weighted}). Ensure the mesh "
                "overlaps the armature bones and try again.",
                400,
            )
        mesh_obj.matrix_world = world_before
        bpy.context.view_layer.update()
    except Exception:
        for mod in list(mesh_obj.modifiers):
            if mod.name not in before_modifiers:
                with contextlib.suppress(Exception):
                    mesh_obj.modifiers.remove(mod)
        for group in list(mesh_obj.vertex_groups):
            if group.name not in before_groups:
                with contextlib.suppress(Exception):
                    mesh_obj.vertex_groups.remove(group)
        with contextlib.suppress(Exception):
            mesh_obj.parent = parent_before
            mesh_obj.matrix_parent_inverse = matrix_parent_inverse_before
            mesh_obj.matrix_world = world_before
        raise
    finally:
        with contextlib.suppress(Exception):
            if arm_obj.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
        _restore_selection(old_selected, old_active)
        with contextlib.suppress(Exception):
            if old_active is not None and old_active.mode != old_mode:
                bpy.ops.object.mode_set(mode=old_mode)
        with contextlib.suppress(Exception):
            scene.frame_set(old_frame)
    weighted = _weighted_vertex_count(mesh_obj, arm_obj)
    world_after = [[float(v) for v in row] for row in mesh_obj.matrix_world]
    world_expected = [[float(v) for v in row] for row in world_before]
    preserved = max(
        abs(a - b)
        for row_a, row_b in zip(world_after, world_expected, strict=True)
        for a, b in zip(row_a, row_b, strict=True)
    ) <= 1e-3
    return {
        "mesh_name": mesh_obj.name,
        "armature_name": arm_obj.name,
        "modifier_name": new_modifier.name if new_modifier else None,
        "reused": False,
        "weights_assigned": weighted > 0,
        "weighted_vertices": weighted,
        "total_vertices": len(mesh_obj.data.vertices),
        "vertex_groups": [group.name for group in mesh_obj.vertex_groups],
        "world_position_preserved": preserved,
        "frame_restored": scene.frame_current == old_frame,
        "status": "Bound with automatic weights",
    }


def _validate_optional_vector(value: Any, label: str) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise CommandError("InvalidParams", f"{label} must be a list of 3 numbers.", 400)
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int | float):
            raise CommandError("InvalidParams", f"{label} elements must be numbers.", 400)
        number = float(item)
        if not math.isfinite(number):
            raise CommandError("InvalidParams", f"{label} elements must be finite.", 400)
        result.append(number)
    return result


def pose_bone(params: dict[str, Any]) -> dict[str, Any]:
    arm_obj = _object(params.get("armature_name"))
    if arm_obj.type != "ARMATURE":
        raise CommandError(
            "InvalidObjectType", f"Object '{arm_obj.name}' is not an ARMATURE.", 400
        )
    bone_name = params.get("bone_name")
    if not isinstance(bone_name, str) or not bone_name.strip():
        raise CommandError("InvalidParams", "bone_name must be a non-empty string.", 400)
    bone = arm_obj.pose.bones.get(bone_name)
    if bone is None:
        raise CommandError(
            "BoneNotFound",
            f"Bone '{bone_name}' does not exist in armature '{arm_obj.name}'.",
            400,
        )
    rotation = _validate_optional_vector(params.get("rotation"), "rotation")
    location = _validate_optional_vector(params.get("location"), "location")
    scale = _validate_optional_vector(params.get("scale"), "scale")
    if rotation is not None:
        bone.rotation_mode = "XYZ"
        bone.rotation_euler = (
            math.radians(rotation[0]),
            math.radians(rotation[1]),
            math.radians(rotation[2]),
        )
    if location is not None:
        bone.location = (location[0], location[1], location[2])
    if scale is not None:
        bone.scale = (scale[0], scale[1], scale[2])
    bpy.context.view_layer.update()
    return {
        "armature_name": arm_obj.name,
        "bone_name": bone_name,
        "rotation_unit": "degrees",
        "rotation_degrees": [math.degrees(float(v)) for v in bone.rotation_euler],
        "rotation_euler": [float(v) for v in bone.rotation_euler],
        "location": [float(v) for v in bone.location],
        "scale": [float(v) for v in bone.scale],
        "rotation_mode": bone.rotation_mode,
        "applied": {
            "rotation": rotation is not None,
            "location": location is not None,
            "scale": scale is not None,
        },
    }








def apply_displacement_map(params: dict[str, Any]) -> dict[str, Any]:
    """Add an editable Displace modifier with a procedural or image texture."""
    object_name = params.get("object_name")
    if not isinstance(object_name, str) or not object_name:
        raise CommandError("InvalidParams", "object_name must be a non-empty string.", 400)
    obj = _object(object_name)
    if obj.type != "MESH":
        raise CommandError(
            "InvalidObjectType",
            f"apply_displacement_map requires a MESH object; '{obj.name}' is {obj.type}.",
            400,
        )
    if obj.data is None or len(obj.data.vertices) == 0:
        raise CommandError(
            "EmptyMesh", f"Mesh object '{obj.name}' has no geometry for displacement.", 400
        )
    strength = _require_number(params.get("strength", 0.5), "strength")
    mid_level = _require_number(params.get("mid_level", 0.5), "mid_level")
    raw_texture_type = params.get("texture_type", "CLOUDS")
    if not isinstance(raw_texture_type, str) or not raw_texture_type:
        raise CommandError("InvalidParams", "texture_type must be a non-empty string.", 400)
    texture_type = raw_texture_type.upper()
    valid_texture_types = [
        "CLOUDS",
        "VORONOI",
        "MUSGRAVE",
        "DISTORTED_NOISE",
        "MAGIC",
        "MARBLE",
        "WOOD",
        "IMAGE",
    ]
    if texture_type not in valid_texture_types:
        raise CommandError(
            "InvalidParams",
            f"Unsupported texture_type '{raw_texture_type}'. Valid options: {valid_texture_types}.",
            400,
        )
    image_path = params.get("image_path")
    uv_map = params.get("uv_map")
    if image_path is not None and (not isinstance(image_path, str) or not image_path.strip()):
        raise CommandError("InvalidParams", "image_path must be non-empty when provided.", 400)
    if uv_map is not None and (not isinstance(uv_map, str) or not uv_map.strip()):
        raise CommandError("InvalidParams", "uv_map must be non-empty when provided.", 400)
    image_mode = texture_type == "IMAGE" or image_path is not None
    selected_uv: str | None = None
    loaded_image: Any = None
    if image_mode:
        if image_path is None:
            raise CommandError(
                "InvalidParams",
                "image_path is required for IMAGE texture_type; provide an existing image file.",
                400,
            )
        if not os.path.isfile(bpy.path.abspath(image_path)):
            raise CommandError(
                "FileNotFound",
                f"Displacement image file '{image_path}' does not exist; "
                "provide an existing image file.",
                404,
            )
        uv_layers = obj.data.uv_layers
        if len(uv_layers) == 0:
            raise CommandError(
                "MissingUV",
                f"Mesh '{obj.name}' has no UV map; unwrap/create UVs before applying image "
                f"displacement '{image_path}'.",
                400,
            )
        available_uvs = [layer.name for layer in uv_layers]
        if uv_map is not None:
            if uv_map not in available_uvs:
                raise CommandError(
                    "InvalidParams",
                    f"UV map '{uv_map}' not found on '{obj.name}'; "
                    f"available UV maps: {available_uvs}.",
                    400,
                )
            selected_uv = uv_map
        else:
            active = uv_layers.active
            selected_uv = active.name if active is not None else available_uvs[0]
        try:
            loaded_image = bpy.data.images.load(bpy.path.abspath(image_path), check_existing=True)
        except Exception as exc:
            raise CommandError(
                "InvalidImage", f"Could not load displacement image '{image_path}': {exc}", 400
            ) from exc
        texture_type = "IMAGE"
    tex_name = f"DisplaceTex_{obj.name}"
    tex = bpy.data.textures.get(tex_name)
    if tex is not None and tex.type != texture_type:
        bpy.data.textures.remove(tex)
        tex = None
    if tex is None:
        tex = bpy.data.textures.new(name=tex_name, type=texture_type)
    if texture_type == "IMAGE":
        tex.image = loaded_image
    mod_name = "MCP_Displace"
    mod = obj.modifiers.get(mod_name)
    if mod is not None and mod.type != "DISPLACE":
        mod = obj.modifiers.new(mod_name, "DISPLACE")
    elif mod is None:
        mod = obj.modifiers.new(mod_name, "DISPLACE")
    mod.texture = tex
    mod.strength = strength
    mod.mid_level = mid_level
    if image_mode:
        mod.texture_coords = "UV"
        if hasattr(mod, "uv_layer"):
            mod.uv_layer = selected_uv or ""
    bpy.context.view_layer.update()
    return {
        "object_name": obj.name,
        "modifier_name": mod.name,
        "texture_name": tex.name,
        "texture_type": texture_type,
        "strength": mod.strength,
        "mid_level": mod.mid_level,
        "image_path": image_path if image_mode else None,
        "uv_layer": selected_uv,
        "texture_coords": mod.texture_coords,
        "applied": False,
        "editable": True,
    }


def _preset_channels(channels: list[tuple[str, int]]) -> set[tuple[str, int]]:
    return {(str(path), int(index)) for path, index in channels}


def _read_preset_base(
    obj: Any, preset_type: str, armature_bones: list[str]
) -> dict[str, Any]:
    if preset_type == "BOUNCE":
        return {"base_z": float(obj.location.z)}
    if preset_type == "WAVE":
        return {"base_rot_y": float(obj.rotation_euler.y)}
    if obj.type == "ARMATURE":
        bases: dict[str, float] = {}
        for bone_name in armature_bones:
            bone = obj.pose.bones[bone_name]
            if bone.rotation_mode == "XYZ":
                bases[bone_name] = float(bone.rotation_euler.x)
            elif bone.rotation_mode == "QUATERNION":
                bases[bone_name] = float(bone.rotation_quaternion.to_euler("XYZ").x)
            elif bone.rotation_mode == "AXIS_ANGLE":
                angle, x, y, z = bone.rotation_axis_angle
                from mathutils import Quaternion
                quat = Quaternion((x, y, z), angle) if (x or y or z) else Quaternion()
                bases[bone_name] = float(quat.to_euler("XYZ").x)
            else:
                bases[bone_name] = float(bone.rotation_euler.x)
        return {"bone_rotation_x": bases}
    return {"base_y": float(obj.location.y), "base_z": float(obj.location.z)}


def _prepare_preset_action(
    obj: Any, preset_type: str, channels: list[tuple[str, int]]
) -> dict[str, Any]:
    animation = obj.animation_data or obj.animation_data_create()
    existing = getattr(animation, "action", None)
    warnings: list[str] = []
    original_action_name = None
    original_preserved = False
    original_fake_user = False
    source_shared_with: list[str] = []
    reused = False
    if existing is None:
        action = bpy.data.actions.new(f"{obj.name}_PresetAction")
        action["mcp:preset_owner"] = obj.name
        animation.action = action
    else:
        users = [name for name in _action_object_users(obj) if name != obj.name]
        owner = existing.get("mcp:preset_owner") if hasattr(existing, "get") else None
        if owner == obj.name and not users:
            action = existing
            reused = True
        else:
            original_action_name = existing.name
            source_shared_with = users
            old_slot = getattr(animation, "action_slot", None)
            old_slot_ident = _slot_identity(old_slot)
            existing.use_fake_user = True
            original_preserved = True
            original_fake_user = True
            action = existing.copy()
            action.name = f"{obj.name}_PresetAction"
            action.use_fake_user = False
            action["mcp:preset_owner"] = obj.name
            animation.action = action
            if hasattr(animation, "action_slot"):
                if getattr(animation, "action_slot", None) is None and hasattr(action, "slots"):
                    slots = list(action.slots)
                    chosen = None
                    for slot in slots:
                        if old_slot_ident and _slot_identity(slot) == old_slot_ident:
                            chosen = slot
                            break
                    if chosen is None:
                        for slot in slots:
                            if slot.target_id_type == "OBJECT" and slot.name == obj.name:
                                chosen = slot
                                break
                    if chosen is None and slots:
                        chosen = slots[0]
                    if chosen is not None:
                        animation.action_slot = chosen
    owned_before: set[tuple[str, int]] = set()
    try:
        raw_marker = action.get("mcp:preset_channels", "[]")
        parsed = json.loads(raw_marker) if isinstance(raw_marker, str) else raw_marker
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, list) and len(item) == 2:
                    owned_before.add((str(item[0]), int(item[1])))
    except Exception:
        owned_before = set()
    desired = _preset_channels(channels)
    to_remove = desired | (owned_before if reused else set())
    replaced: list[str] = []
    for fc in list(_get_fcurves(obj)):
        key = (fc.data_path, int(fc.array_index))
        if key not in to_remove:
            continue
        if len(fc.keyframe_points) and not (reused and key in owned_before):
            replaced.append(f"{fc.data_path}[{fc.array_index}]")
        _remove_fcurve_from_object(obj, fc)
    if replaced:
        warnings.append(
            "Preset replaced existing channel(s): "
            + ", ".join(sorted(replaced))
            + (f"; original action '{original_action_name}' was preserved with fake_user."
               if original_action_name else ".")
        )
    if original_action_name:
        warnings.append(
            f"Original action '{original_action_name}' preserved with fake_user; "
            f"object now uses '{action.name}'."
        )
    if source_shared_with:
        warnings.append(
            f"Original action '{original_action_name}' is shared with {source_shared_with}; "
            "those objects keep the original action unchanged."
        )
    action["mcp:preset_owner"] = obj.name
    action["mcp:preset_channels"] = json.dumps(
        [[path, int(index)] for path, index in sorted(desired)]
    )
    return {
        "action": action,
        "reused": reused,
        "original_action": original_action_name,
        "original_preserved": original_preserved,
        "original_fake_user": original_fake_user,
        "source_shared_with": source_shared_with,
        "replaced_channels": sorted(replaced),
        "warnings": warnings,
        "owned_before": sorted(owned_before),
    }


def apply_animation_preset(params: dict[str, Any]) -> dict[str, Any]:
    obj = _object(params.get("object_name"))
    raw_preset = params.get("preset_type", "BOUNCE")
    if raw_preset is None:
        raw_preset = "BOUNCE"
    if not isinstance(raw_preset, str) or raw_preset.upper() not in {"BOUNCE", "WAVE", "WALK"}:
        raise CommandError("InvalidParams", "preset_type must be BOUNCE, WAVE, or WALK.", 400)
    preset_type = raw_preset.upper()
    raw_start = params.get("start_frame", 1)
    raw_end = params.get("end_frame", 100)
    start_frame = _require_int_value(1 if raw_start is None else raw_start, "start_frame", minimum=0)
    end_frame = _require_int_value(100 if raw_end is None else raw_end, "end_frame", minimum=0)
    if end_frame <= start_frame:
        raise CommandError("InvalidParams", "end_frame must be greater than start_frame.", 400)
    speed = params.get("speed", 1.0)
    intensity = params.get("intensity", 1.0)
    if speed is None:
        speed = 1.0
    if intensity is None:
        intensity = 1.0
    if (
        isinstance(speed, bool)
        or not isinstance(speed, int | float)
        or not math.isfinite(float(speed))
        or float(speed) <= 0.0
    ):
        raise CommandError("InvalidParams", "speed must be a finite number > 0.", 400)
    if (
        isinstance(intensity, bool)
        or not isinstance(intensity, int | float)
        or not math.isfinite(float(intensity))
        or float(intensity) < 0.0
    ):
        raise CommandError("InvalidParams", "intensity must be a finite number >= 0.", 400)
    speed = float(speed)
    intensity = float(intensity)
    armature_bones: list[str] = []
    if preset_type == "WALK" and obj.type == "ARMATURE":
        armature_bones = [
            bone_name for bone_name in ("Leg.L", "Leg.R", "Arm.L", "Arm.R")
            if bone_name in obj.pose.bones
        ]
        if not armature_bones:
            raise CommandError(
                "InvalidParams",
                "WALK requires compatible armature bones Leg.L, Leg.R, Arm.L, or Arm.R; "
                f"armature '{obj.name}' has {[bone.name for bone in obj.pose.bones]}.",
                400,
            )
    if preset_type == "BOUNCE":
        channels = [("location", 2)]
    elif preset_type == "WAVE":
        channels = [("rotation_euler", 1)]
    elif obj.type == "ARMATURE":
        channels = [
            (f'pose.bones["{bone_name}"].rotation_euler', 0) for bone_name in armature_bones
        ]
    else:
        channels = [("location", 1), ("location", 2)]
    scene = bpy.context.scene
    old_frame = scene.frame_current
    base: dict[str, Any] = {}
    prep: dict[str, Any] = {}
    keyed_frames: list[int] = []
    try:
        scene.frame_set(start_frame)
        base = _read_preset_base(obj, preset_type, armature_bones)
        prep = _prepare_preset_action(obj, preset_type, channels)
        for frame in range(start_frame, end_frame + 1):
            scene.frame_set(frame)
            t = (frame - start_frame) * 0.1 * speed
            if preset_type == "BOUNCE":
                obj.location.z = base["base_z"] + abs(math.sin(t)) * intensity
                obj.keyframe_insert(data_path="location", index=2, frame=frame)
            elif preset_type == "WAVE":
                t_wave = (frame - start_frame) * 0.15 * speed
                obj.rotation_euler.y = (
                    base["base_rot_y"]
                    + math.sin(t_wave) * math.radians(15.0) * intensity
                )
                obj.keyframe_insert(data_path="rotation_euler", index=1, frame=frame)
            elif obj.type == "ARMATURE":
                t_walk = (frame - start_frame) * 0.15 * speed
                for bone_name in armature_bones:
                    bone = obj.pose.bones[bone_name]
                    bone.rotation_mode = "XYZ"
                    base_x = base["bone_rotation_x"].get(bone_name, 0.0)
                    if bone_name.startswith("Leg"):
                        sign = 1.0 if bone_name.endswith(".L") else -1.0
                        angle = base_x + sign * math.sin(t_walk) * math.radians(20.0) * intensity
                    else:
                        sign = -1.0 if bone_name.endswith(".L") else 1.0
                        angle = base_x + sign * math.sin(t_walk) * math.radians(15.0) * intensity
                    bone.rotation_euler.x = angle
                    obj.keyframe_insert(
                        data_path=f'pose.bones["{bone_name}"].rotation_euler',
                        index=0,
                        frame=frame,
                    )
            else:
                t_mesh = (frame - start_frame) * 0.1 * speed
                obj.location.y = base["base_y"] + t_mesh * intensity
                obj.location.z = base["base_z"] + abs(math.sin(t_mesh * 2.0)) * 0.2 * intensity
                obj.keyframe_insert(data_path="location", index=1, frame=frame)
                obj.keyframe_insert(data_path="location", index=2, frame=frame)
            keyed_frames.append(frame)
        for fc in _get_fcurves(obj):
            key = (fc.data_path, int(fc.array_index))
            if key not in _preset_channels(channels):
                continue
            for kp in fc.keyframe_points:
                if start_frame <= kp.co.x <= end_frame:
                    kp.interpolation = "LINEAR"
            fc.update()
    finally:
        scene.frame_set(old_frame)
    action = prep.get("action")
    shared = _shared_action_fields(obj)
    warnings = list(prep.get("warnings", [])) + list(shared.get("warnings", []))
    response = {
        "object_name": obj.name,
        "preset_type": preset_type,
        "start_frame": start_frame,
        "end_frame": end_frame,
        "speed": speed,
        "intensity": intensity,
        "action": action.name if action else None,
        "action_reused": prep.get("reused", False),
        "original_action": prep.get("original_action"),
        "original_action_preserved": prep.get("original_preserved", False),
        "original_action_fake_user": prep.get("original_fake_user", False),
        "source_action_shared_with": prep.get("source_shared_with", []),
        "replaced_channels": prep.get("replaced_channels", []),
        "base_values": base,
        "keyed_channels": [[path, index] for path, index in channels],
        "keyed_frames": keyed_frames,
        "frame_restored": scene.frame_current == old_frame,
        "warnings": warnings,
    }
    response.update(shared)
    response["warnings"] = warnings
    if prep.get("source_shared_with"):
        response["affected_objects"] = sorted(set(
            list(response.get("affected_objects", [])) + list(prep["source_shared_with"])
        ))
        response["shared_action"] = True
    return response


HANDLERS: dict[str, Handler] = {
    "set_renderer_effects": set_renderer_effects,
    "render_viewport_to_base64": render_viewport_to_base64,
    "create_character_skeleton": create_character_skeleton,
    "bind_mesh_to_armature": bind_mesh_to_armature,
    "pose_bone": pose_bone,
    "apply_displacement_map": apply_displacement_map,
    "apply_animation_preset": apply_animation_preset,

    "create_object": create_object,
    "delete_object": delete_object,
    "duplicate_object": duplicate_object,
    "move_object": move_object,
    "rotate_object": rotate_object,
    "scale_object": scale_object,
    "rename_object": rename_object,
    "list_objects": list_objects,
    "get_object_info": get_object_info,
    "select_object": select_object,
    "join_objects": join_objects,
    "separate_object": separate_object,
    "set_object_visibility": set_object_visibility,
    "parent_object": parent_object,
    "apply_transform": apply_transform,
    "setup_advanced_pbr_material": setup_advanced_pbr_material,
    "setup_studio_backdrop_and_lighting": setup_studio_backdrop_and_lighting,
    "polish_topology": polish_topology,
    "setup_subdivision_modeling": setup_subdivision_modeling,
    "remesh_for_sculpting": remesh_for_sculpting,
    "enter_edit_mode": enter_edit_mode,
    "exit_edit_mode": exit_edit_mode,
    "create_material": create_material,
    "assign_material": assign_material,
    "list_materials": list_materials,
    "delete_material": delete_material,
    "set_material_color": set_material_color,
    "set_material_property": set_material_property,
    "create_emission_material": create_emission_material,
    "create_glass_material": create_glass_material,
    "add_texture": add_texture,
    "setup_pbr_material": setup_pbr_material,
    "enable_nodes": enable_nodes,
    "get_material_info": get_material_info,
    "create_camera": create_camera,
    "create_light": create_light,
    "create_primitive": create_primitive,
    "create_curve_path": create_curve_path,
    "create_pipe_along_path": create_pipe_along_path,
    "boolean_operation": boolean_operation,
    "bevel_edges": bevel_edges,
    "set_origin": set_origin,
    "get_bounding_box": get_bounding_box,
    "snap_to_ground": snap_to_ground,
    "align_objects": align_objects,
    "distribute_objects": distribute_objects,
    "duplicate_along_axis": duplicate_along_axis,
    "create_component_group": create_component_group,
    "set_object_metadata": set_object_metadata,
    "find_objects": find_objects,
    "validate_model": validate_model,
    "import_reference_image": import_reference_image,
    "setup_reference_planes": setup_reference_planes,
    "lock_reference": lock_reference,
    "set_landmark": set_landmark,
    "get_landmarks": get_landmarks,
    "measure_between_landmarks": measure_between_landmarks,
    "align_object_to_landmarks": align_object_to_landmarks,
    "calibrate_reference_scale": calibrate_reference_scale,
    "render_orthographic_view": render_orthographic_view,
    "compare_silhouette_bounds": compare_silhouette_bounds,
    "create_rounded_box": create_rounded_box,
    "create_tapered_cylinder": create_tapered_cylinder,
    "create_capsule_segment": create_capsule_segment,
    "create_panel_seam": create_panel_seam,
    "create_ring_joint": create_ring_joint,
    "create_slot_cut": create_slot_cut,
    "add_screw_array": add_screw_array,
    "add_vent_grille": add_vent_grille,
    "apply_weighted_normals": apply_weighted_normals,
    "add_support_loops": add_support_loops,
    "create_pbr_material": create_pbr_material,
    "create_toon_material": create_toon_material,
    "create_procedural_material": create_procedural_material,
    "add_edge_wear": add_edge_wear,
    "assign_material_by_name": assign_material_by_name,
    "create_decal": create_decal,
    "add_outline_modifier": add_outline_modifier,
    "apply_material_variation": apply_material_variation,
    "validate_scene_quality": validate_scene_quality,
    "create_lowpoly_asset": create_lowpoly_asset,
    "detect_overlaps": detect_overlaps,
    "validate_symmetry": validate_symmetry,
    "check_scale_consistency": check_scale_consistency,
    "generate_quality_report": generate_quality_report,
    "suggest_model_improvements": suggest_model_improvements,
    "execute_python": execute_python,
    "evaluate_expression": evaluate_expression,
    "create_three_point_lighting": create_three_point_lighting,
    "create_hdri_lighting": create_hdri_lighting,
    "set_interpolation": set_interpolation,
    "create_rotation_animation": create_rotation_animation,
    "create_path_animation": create_path_animation,
    "set_fps": set_fps,
    "bake_animation": bake_animation,
    "set_render_engine": set_render_engine,
    "set_render_resolution": set_render_resolution,
    "set_render_output": set_render_output,
    "set_cycles_samples": set_cycles_samples,
    "set_eevee_settings": set_eevee_settings,
    "render_image": render_image,
    "render_animation": render_animation,
    "add_render_pass": add_render_pass,
    "set_color_management": set_color_management,
    "unwrap_uv": unwrap_uv,
    "pack_uvs": pack_uvs,
    "scale_uvs": scale_uvs,
    "select_uv_island": select_uv_island,
    "export_uv_layout": export_uv_layout,
    "add_geometry_nodes_modifier": add_geometry_nodes_modifier,
    "create_node": create_node,
    "connect_nodes": connect_nodes,
    "set_node_input": set_node_input,
    "set_geonode_input": set_geonode_input,
    "list_nodes": list_nodes,
    "install_addon": install_addon,
    "import_file": import_file,
    "export_file": export_file,
    "import_image_as_plane": import_image_as_plane,
    "link_blend_file": link_blend_file,
    "append_blend_file": append_blend_file,
}

for _name in ("select_mesh_elements", "extrude", "loop_cut", "bevel", "subdivide", "merge_vertices", "set_vertex_position", "knife_cut", "inset_faces", "bridge_edge_loops", "flip_normals", "recalculate_normals"):
    HANDLERS[_name] = lambda params, name=_name: _mesh_op(name, params)

for _name in ("get_scene_info", "set_scene_property", "set_unit_system", "set_frame", "set_frame_range", "clear_scene", "list_collections", "create_collection", "move_to_collection", "set_world_color"):
    HANDLERS[_name] = lambda params, name=_name: passthrough_scene(name, params)

for _name in ("set_active_camera", "set_camera_property", "point_camera_at", "camera_from_view", "add_camera_constraint", "set_light_property", "delete_light", "list_lights", "add_modifier", "set_modifier_property", "apply_modifier", "remove_modifier", "list_modifiers", "reorder_modifier", "insert_keyframe", "delete_keyframe", "list_keyframes", "set_render_camera"):
    HANDLERS[_name] = lambda params, name=_name: _generic_object_tool(name, params)

