"""Object and mesh-editing MCP tools for Blender."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from server.utils.validators import format_validation_error

Vector3 = tuple[float, float, float]


class ToolModel(BaseModel):
    """Base model for public tool input schemas."""

    model_config = ConfigDict(extra="forbid")


class NameModel(ToolModel):
    """Parameters for a single object target."""

    name: str = Field(..., min_length=1, description="Object name in the current Blender file.")


class CreateObjectParams(ToolModel):
    """Create a mesh primitive with transform data."""

    object_type: Literal[
        "cube",
        "sphere",
        "cylinder",
        "cone",
        "torus",
        "plane",
        "monkey",
        "icosphere",
        "uv_sphere",
    ] = Field(..., description="Mesh primitive shape to create.")
    name: str | None = Field(
        None,
        min_length=1,
        description="Optional object name; Blender chooses a default when omitted.",
    )
    location: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space XYZ location in meters (Blender units, Z up).",
    )
    rotation: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="Euler XYZ rotation in radians; uses right-handed X/Y/Z axes with Z up.",
    )
    scale: Vector3 = Field(
        (1.0, 1.0, 1.0),
        description="Local XYZ scale multipliers; no component may be zero.",
    )

    @field_validator("scale")
    @classmethod
    def non_zero_scale(cls, value: Vector3) -> Vector3:
        """Reject zero scale components."""
        if any(component == 0 for component in value):
            raise ValueError("Scale components must be non-zero.")
        return value


class DeleteObjectParams(ToolModel):
    """Delete one object, many objects, or selected objects."""

    name: str | None = Field(
        None, description="Single object name to delete; use only one target mode."
    )
    names: list[str] | None = Field(
        None, description="Object names to delete; use only one target mode."
    )
    selected: bool = Field(
        False, description="Delete currently selected objects when true; at least one must be selected."
    )


class DuplicateObjectParams(NameModel):
    """Duplicate an object with an offset."""

    new_name: str | None = Field(
        None, description="Optional name for the copy; defaults to <name>_Copy."
    )
    offset: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space XYZ offset in meters added to the copy; axes X/Y/Z, Z up.",
    )


class MoveObjectParams(NameModel):
    """Set or offset object location."""

    location: Vector3 | None = Field(
        None,
        description="Absolute world-space XYZ location in meters (X/Y/Z, Z up); exclusive with offset.",
    )
    offset: Vector3 | None = Field(
        None,
        description="World-space XYZ delta in meters added to the current position; exclusive with location.",
    )
    relative: bool = Field(
        False,
        description="Add location to current world position instead of replacing it; ignored with offset.",
    )


class RotateObjectParams(NameModel):
    """Set or offset object rotation."""

    rotation: Vector3 | tuple[float, float, float, float] = Field(
        ...,
        description=(
            "3 Euler XYZ values or 4 quaternion (w, x, y, z) values, in radians for Euler; "
            "axes are X/Y/Z with Z up."
        ),
    )
    mode: Literal["euler", "quaternion", "EULER", "QUATERNION"] = Field(
        "euler",
        description="Rotation representation: euler (XYZ radians) or quaternion (w, x, y, z).",
    )
    relative: bool = Field(
        False, description="Compose with the current rotation instead of replacing it."
    )

    @model_validator(mode="after")
    def validate_rotation_mode(self) -> "RotateObjectParams":
        """Match rotation length to the selected representation."""
        mode = self.mode.lower()
        expected = 4 if mode == "quaternion" else 3
        if len(self.rotation) != expected:
            raise ValueError(
                f"mode '{self.mode}' requires {expected} rotation values, got {len(self.rotation)}."
            )
        if mode == "quaternion" and all(float(value) == 0.0 for value in self.rotation):
            raise ValueError("Quaternion rotation cannot be all zeros.")
        return self


class ScaleObjectParams(NameModel):
    """Set or offset object scale."""

    scale: Vector3 = Field(..., description="Local XYZ scale multipliers; axes X/Y/Z with Z up.")
    relative: bool = Field(
        False, description="Multiply the current local scale instead of replacing it."
    )


class RenameObjectParams(NameModel):
    """Rename an object."""

    new_name: str = Field(..., min_length=1, description="New non-empty object name.")


class EmptyParams(ToolModel):
    """No parameters."""


class GetObjectInfoParams(NameModel):
    """Return detailed object information."""


class SelectObjectParams(ToolModel):
    """Select or deselect an object."""

    name: str = Field(..., min_length=1, description="Object name to select or deselect.")
    selected: bool = Field(True, description="Select (true) or deselect (false) the object.")
    active: bool = Field(False, description="Also make the object active when true.")


class JoinObjectsParams(ToolModel):
    """Join multiple mesh objects."""

    names: list[str] = Field(
        ..., min_length=2, description="Two or more mesh object names; the first becomes the join target."
    )
    new_name: str | None = Field(None, description="Optional name for the joined mesh object.")


class SeparateObjectParams(NameModel):
    """Separate a mesh object."""

    method: Literal[
        "loose_parts", "material", "selection", "LOOSE", "MATERIAL", "SELECTED"
    ] = Field(..., description="Separation mode: loose_parts, material, or selection.")


class SetObjectVisibilityParams(NameModel):
    """Set viewport and render visibility."""

    viewport: bool | None = Field(
        None, description="Viewport visibility: true shows, false hides; omit to leave unchanged."
    )
    render: bool | None = Field(
        None, description="Render visibility: true shows, false hides; omit to leave unchanged."
    )


class ParentObjectParams(ToolModel):
    """Set parent-child relationship."""

    child: str = Field(..., min_length=1, description="Object name to parent or unparent.")
    parent: str | None = Field(
        None, description="Parent object name; omit or null to unparent."
    )
    keep_transform: bool = Field(
        True,
        description="Preserve world transform when true, or keep local transform when false.",
    )


class ApplyTransformParams(NameModel):
    """Apply transform components to object data."""

    location: bool = Field(False, description="Bake location into object data when true.")
    rotation: bool = Field(False, description="Bake rotation into object data when true.")
    scale: bool = Field(True, description="Bake local scale into object data when true (default).")


class EditModeParams(ToolModel):
    """Enter or exit edit mode."""

    name: str | None = None


class SelectMeshElementsParams(NameModel):
    """Select mesh elements by index or mode."""

    element_type: Literal["vertex", "edge", "face", "VERT", "EDGE", "FACE"]
    mode: Literal["indices", "all", "none", "invert"] = "indices"
    indices: list[int] | None = None

    @model_validator(mode="after")
    def validate_indices(self) -> "SelectMeshElementsParams":
        """Require valid indices for index-selection mode."""
        if self.mode == "indices" and not self.indices:
            raise ValueError("indices are required when mode is indices.")
        if self.indices and any(index < 0 for index in self.indices):
            raise ValueError("indices must be non-negative.")
        return self


class ExtrudeParams(NameModel):
    """Extrude selected elements."""

    axis: Vector3 | None = None
    distance: float = 1.0


class LoopCutParams(NameModel):
    """Add loop cuts."""

    edge_index: int = Field(..., ge=0)
    cuts: int = Field(1, ge=1)
    slide: float = 0.0


class BevelParams(NameModel):
    """Bevel selected edges or vertices."""

    width: float = Field(..., gt=0)
    segments: int = Field(1, ge=1)
    affect: Literal["edges", "vertices", "EDGES", "VERTICES"] = "edges"


class SubdivideParams(NameModel):
    """Subdivide selected faces."""

    cuts: int = Field(1, ge=1)


class MergeVerticesParams(NameModel):
    """Merge selected vertices."""

    method: Literal["by_distance", "center", "BY_DISTANCE", "CENTER"]
    distance: float | None = None

    @model_validator(mode="after")
    def validate_distance(self) -> "MergeVerticesParams":
        """Require a non-negative merge distance for distance merging."""
        if self.method in {"by_distance", "BY_DISTANCE"}:
            if self.distance is None:
                raise ValueError("distance is required for by-distance merging.")
            if self.distance < 0:
                raise ValueError("distance must be non-negative.")
        return self


class SetVertexPositionParams(NameModel):
    """Move a vertex by index."""

    index: int = Field(..., ge=0)
    position: Vector3


class KnifeCutParams(NameModel):
    """Cut a mesh with points."""

    points: list[Vector3] = Field(..., min_length=2)


class InsetFacesParams(NameModel):
    """Inset selected faces."""

    thickness: float = Field(..., gt=0)
    depth: float = 0.0


class BridgeEdgeLoopsParams(NameModel):
    """Bridge two explicit edge loops."""

    loop_a: list[int]
    loop_b: list[int]

    @model_validator(mode="after")
    def validate_loops(self) -> "BridgeEdgeLoopsParams":
        """Require two non-empty loops with non-negative edge indices."""
        if not self.loop_a or not self.loop_b:
            raise ValueError("loop_a and loop_b must be non-empty.")
        if any(index < 0 for index in [*self.loop_a, *self.loop_b]):
            raise ValueError("edge-loop indices must be non-negative.")
        return self


class RecalculateNormalsParams(NameModel):
    """Recalculate selected normals."""

    outside: bool = True


@dataclass(frozen=True)
class ToolDefinition:
    """MCP tool metadata."""

    name: str
    description: str
    input_model: type[BaseModel]
    handler: Any

    @property
    def input_schema(self) -> dict[str, Any]:
        """Return JSON Schema for this tool."""
        return self.input_model.model_json_schema()


def _structured_error(error: str, message: str, code: int = 400) -> dict[str, Any]:
    return {"success": False, "error": error, "message": message, "code": code}


async def _send(bridge: Any, tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
    """Send a validated tool call through the Blender bridge."""
    for method_name in ("call_tool", "execute_tool", "send_command", "request", "call", "execute"):
        method = getattr(bridge, method_name, None)
        if method is None:
            continue
        result = method(tool_name, params)
        if inspect.isawaitable(result):
            result = await result
        return result
    return _structured_error("BridgeUnavailable", "Bridge object does not expose a supported call method.", 503)


async def _dispatch(
    bridge: Any,
    tool_name: str,
    model: type[BaseModel],
    params: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    raw = dict(params or {})
    raw.update(kwargs)
    try:
        model.model_validate(raw)
    except ValidationError as exc:
        return _structured_error("InvalidParams", format_validation_error(exc), 400)
    return await _send(bridge, tool_name, raw)


def _register_tool(registry: Any, spec: ToolDefinition) -> None:
    if hasattr(registry, "register_tool"):
        registry.register_tool(spec.name, spec.description, spec.input_schema, spec.handler)
    elif isinstance(registry, MutableMapping):
        registry[spec.name] = spec
    else:
        raise TypeError("registry must expose register_tool or be a mutable mapping")


def _make_tool(tool_name: str, model: type[BaseModel]) -> Any:
    async def tool(bridge: Any, params: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        """Validate parameters and forward the command to Blender."""
        return await _dispatch(bridge, tool_name, model, params, **kwargs)

    tool.__name__ = tool_name
    return tool


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "create_object",
        "Create a mesh primitive for new geometry when no specialized generator fits. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        CreateObjectParams,
    ),
    (
        "delete_object",
        "Delete objects by name, names, or current selection; use exactly one target mode. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        DeleteObjectParams,
    ),
    (
        "duplicate_object",
        "Duplicate an object and its data with a world-space offset. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        DuplicateObjectParams,
    ),
    (
        "move_object",
        "Move an object to an absolute or relative world-space location. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        MoveObjectParams,
    ),
    (
        "rotate_object",
        "Rotate an object using Euler radians or quaternion (w, x, y, z) mode, absolute or relative. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        RotateObjectParams,
    ),
    (
        "scale_object",
        "Scale an object on local axes, absolute or relative. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        ScaleObjectParams,
    ),
    (
        "rename_object",
        "Rename one object in the current file. "
        "Object transforms use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        RenameObjectParams,
    ),
    (
        "list_objects",
        "List all objects with transforms, visibility, and bounds; read-only query. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        EmptyParams,
    ),
    (
        "get_object_info",
        "Inspect one object's mesh counts, modifiers, materials, and transforms; read-only query. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        GetObjectInfoParams,
    ),
    (
        "select_object",
        "Select or deselect one object and optionally make it active. "
        "Object transforms use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        SelectObjectParams,
    ),
    (
        "join_objects",
        "Join two or more mesh objects into the first named object for combined geometry. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        JoinObjectsParams,
    ),
    (
        "separate_object",
        "Separate one mesh by loose parts, material, or selected elements. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        SeparateObjectParams,
    ),
    (
        "set_object_visibility",
        "Set viewport and/or render visibility for one object without deleting geometry. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        SetObjectVisibilityParams,
    ),
    (
        "parent_object",
        "Parent or unparent an object while preserving world or local transform; avoid cycles. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        ParentObjectParams,
    ),
    (
        "apply_transform",
        "Bake location, rotation, and/or scale into one object's data; default applies scale only. "
        "Coordinates use X/Y/Z axes with Z up; distances are meters (Blender units) and rotations are radians.",
        ApplyTransformParams,
    ),
    ("enter_edit_mode", "Enter edit mode.", EditModeParams),
    ("exit_edit_mode", "Exit edit mode.", EmptyParams),
    ("select_mesh_elements", "Select vertices, edges, or faces.", SelectMeshElementsParams),
    ("extrude", "Extrude selected elements.", ExtrudeParams),
    ("loop_cut", "Add loop cuts.", LoopCutParams),
    ("bevel", "Bevel mesh elements.", BevelParams),
    ("subdivide", "Subdivide selected faces.", SubdivideParams),
    ("merge_vertices", "Merge vertices.", MergeVerticesParams),
    ("set_vertex_position", "Move a vertex.", SetVertexPositionParams),
    ("knife_cut", "Knife cut mesh geometry.", KnifeCutParams),
    ("inset_faces", "Inset faces.", InsetFacesParams),
    ("bridge_edge_loops", "Bridge edge loops.", BridgeEdgeLoopsParams),
    ("flip_normals", "Flip normals.", NameModel),
    ("recalculate_normals", "Recalculate normals.", RecalculateNormalsParams),
]

TOOLS: dict[str, ToolDefinition] = {}
for _name, _description, _model in _SPECS:
    globals()[_name] = _make_tool(_name, _model)
    TOOLS[_name] = ToolDefinition(_name, _description, _model, globals()[_name])


def register_tools(registry: Any) -> Any:
    """Register object tools with a registry."""
    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "ToolDefinition", "register_tools", *TOOLS.keys()]
