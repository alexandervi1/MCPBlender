"""Scene-management MCP tools for Blender."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .materials import ColorValue, _validate_color_value
from .objects import ToolDefinition, _dispatch, _register_tool

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]


class StrictModel(BaseModel):
    """Base model for strict scene tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class GetSceneInfoParams(StrictModel):
    """Input model for ``get_scene_info``."""

    include_collections: bool = Field(True, description="Include collection summary.")
    include_render_settings: bool = Field(True, description="Include render settings.")


class SetScenePropertyParams(StrictModel):
    """Input model for ``set_scene_property``."""

    property_path: str = Field(
        ...,
        min_length=1,
        description="Nested dotted scene property path, e.g. render.fps or render.resolution_x.",
    )
    value: JsonValue = Field(..., description="JSON-serializable property value.")


class SetUnitSystemParams(StrictModel):
    """Input model for ``set_unit_system``."""

    system: Literal["METRIC", "IMPERIAL", "NONE"] = Field(..., description="Blender unit system.")
    scale: float = Field(1.0, gt=0.0, description="Display-only unit scale multiplier.")
    length_unit: str | None = Field(None, description="Optional Blender length unit.")


class SetFrameParams(StrictModel):
    """Input model for ``set_frame``."""

    current: int | None = Field(None, ge=0, description="Current frame.")
    start: int | None = Field(None, ge=0, description="Start frame.")
    end: int | None = Field(None, ge=0, description="End frame.")

    @model_validator(mode="after")
    def _some_frame(self) -> "SetFrameParams":
        if self.current is None and self.start is None and self.end is None:
            raise ValueError("Provide at least one of current, start, or end.")
        if self.start is not None and self.end is not None and self.end < self.start:
            raise ValueError("end must be greater than or equal to start.")
        return self


class SetFrameRangeParams(StrictModel):
    """Input model for ``set_frame_range``."""

    start: int = Field(..., ge=0, description="Start frame.")
    end: int = Field(..., ge=0, description="End frame.")
    preview_start: int | None = Field(None, ge=0, description="Optional preview start frame.")
    preview_end: int | None = Field(None, ge=0, description="Optional preview end frame.")

    @model_validator(mode="after")
    def _ordered(self) -> "SetFrameRangeParams":
        if self.end < self.start:
            raise ValueError("end must be greater than or equal to start.")
        if self.preview_start is not None and self.preview_end is not None and self.preview_end < self.preview_start:
            raise ValueError("preview_end must be greater than or equal to preview_start.")
        return self


class ClearSceneParams(StrictModel):
    """Input model for ``clear_scene``."""

    keep_types: list[str] = Field(
        default_factory=list,
        description=(
            "Object types to keep such as CAMERA or LIGHT; hidden objects and objects used by "
            "other scenes are also kept automatically. Undoable in one step."
        ),
    )
    include_collections: bool = Field(
        False,
        description="When true remove empty collections after deleting objects (undoable).",
    )


class ListCollectionsParams(StrictModel):
    """Input model for ``list_collections``."""

    include_objects: bool = Field(True, description="Include object names in each collection.")
    recursive: bool = Field(
        True, description="recursive=true traverses nested child collections; false uses roots."
    )


class CreateCollectionParams(StrictModel):
    """Input model for ``create_collection``."""

    name: str = Field(..., min_length=1, description="Collection name.")
    parent: str | None = Field(None, description="Optional parent collection.")


class MoveToCollectionParams(StrictModel):
    """Input model for ``move_to_collection``."""

    object_names: list[str] = Field(..., min_length=1, description="Objects to move or link.")
    collection_name: str = Field(..., min_length=1, description="Target collection.")
    unlink_from_others: bool = Field(True, description="Unlink from other collections after moving.")
    create_if_missing: bool = Field(True, description="Create target collection when absent.")


class SetWorldColorParams(StrictModel):
    """Input model for ``set_world_color``."""

    color: ColorValue | None = Field(
        None,
        description=(
            "World color: sRGB hex converted to linear RGB, or linear RGB/RGBA tuple in 0..1."
        ),
    )
    hdri_path: str | None = Field(None, min_length=1, description="HDRI image path for world lighting.")
    strength: float = Field(1.0, ge=0.0, description="World background strength.")

    @field_validator("color")
    @classmethod
    def _color(cls, value: ColorValue | None) -> ColorValue | None:
        return None if value is None else _validate_color_value(value)

    @model_validator(mode="after")
    def _source_required(self) -> "SetWorldColorParams":
        if self.color is None and self.hdri_path is None:
            raise ValueError("Provide color or hdri_path.")
        return self


async def get_scene_info(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Return scene name, units, frame range, camera, and render engine."""

    return await _dispatch(bridge, "get_scene_info", GetSceneInfoParams, params)


async def set_scene_property(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set a top-level scene property or dotted property path."""

    return await _dispatch(bridge, "set_scene_property", SetScenePropertyParams, params)


async def set_unit_system(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set metric, imperial, or unitless scene units."""

    return await _dispatch(bridge, "set_unit_system", SetUnitSystemParams, params)


async def set_frame(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set current, start, and/or end frame."""

    return await _dispatch(bridge, "set_frame", SetFrameParams, params)


async def set_frame_range(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set scene frame start and end values."""

    return await _dispatch(bridge, "set_frame_range", SetFrameRangeParams, params)


async def clear_scene(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Remove objects from the scene with optional type preservation."""

    return await _dispatch(bridge, "clear_scene", ClearSceneParams, params)


async def list_collections(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """List collections in the Blender file."""

    return await _dispatch(bridge, "list_collections", ListCollectionsParams, params)


async def create_collection(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Create a collection, optionally under another collection."""

    return await _dispatch(bridge, "create_collection", CreateCollectionParams, params)


async def move_to_collection(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Move or link objects into a collection."""

    return await _dispatch(bridge, "move_to_collection", MoveToCollectionParams, params)


async def set_world_color(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set world background color or HDRI lighting."""

    return await _dispatch(bridge, "set_world_color", SetWorldColorParams, params)


TOOLS: dict[str, ToolDefinition] = {
    "get_scene_info": ToolDefinition(
        "get_scene_info",
        "Read-only inspect current scene units, frame range/current frame, active render camera, "
        "render settings, and collection hierarchy. Never changes mode, selection, active object, "
        "or frame; units are display units and axes are X/Y/Z.",
        GetSceneInfoParams,
        get_scene_info,
    ),
    "set_scene_property": ToolDefinition(
        "set_scene_property",
        "Set a nested dotted scene property such as render.fps or render.resolution_x with "
        "RNA type/range/enum validation. Rejects private '__' paths, calls, read-only and unknown "
        "properties without partial changes; units/axes follow the target property.",
        SetScenePropertyParams,
        set_scene_property,
    ),
    "set_unit_system": ToolDefinition(
        "set_unit_system",
        "Configure scene display units (METRIC meters/millimeters, IMPERIAL feet/inches, NONE) via "
        "system, display scale, and compatible length_unit. Changes display units only, not "
        "object dimensions; incompatible length_unit errors clearly without changes.",
        SetUnitSystemParams,
        set_unit_system,
    ),
    "set_frame": ToolDefinition(
        "set_frame",
        "Set current frame and/or scene start/end frame range as non-negative integer frames. "
        "Rejects start greater than end or negative values with clear errors and no changes; "
        "does not modify geometry or object transforms.",
        SetFrameParams,
        set_frame,
    ),
    "set_frame_range": ToolDefinition(
        "set_frame_range",
        "Set scene animation start/end and optional preview_start/preview_end frame range; enables "
        "use_preview_range when preview bounds are supplied. Rejects end < start, negative frames, "
        "or inverted preview bounds atomically.",
        SetFrameRangeParams,
        set_frame_range,
    ),
    "clear_scene": ToolDefinition(
        "clear_scene",
        "Dangerously delete current-scene objects (undoable in one undo step) while preserving "
        "keep_types, hidden objects, and objects used by other scenes; optionally removes empty "
        "collections. Unknown keep_types error before deleting anything; reports deleted and kept "
        "object counts/names. Uses scene X/Y/Z axes.",
        ClearSceneParams,
        clear_scene,
    ),
    "list_collections": ToolDefinition(
        "list_collections",
        "Read-only list collections in the current scene with optional object names; recursive "
        "true traverses nested children, false lists scene-level roots. Preserves edit mode, "
        "selection, active object, and frame; excludes other-scene collections.",
        ListCollectionsParams,
        list_collections,
    ),
    "create_collection": ToolDefinition(
        "create_collection",
        "Create a uniquely named collection linked to the scene or an existing parent collection. "
        "Duplicate names and missing parents error clearly without orphan collections; scene "
        "X/Y/Z axes and display units apply.",
        CreateCollectionParams,
        create_collection,
    ),
    "move_to_collection": ToolDefinition(
        "move_to_collection",
        "Atomically validate all object names then link/move them to target collection. "
        "unlink_from_others=true leaves objects only in target; false keeps multiple collection "
        "links; objects never remain without a collection. Can create a missing target.",
        MoveToCollectionParams,
        move_to_collection,
    ),
    "set_world_color": ToolDefinition(
        "set_world_color",
        "Set world background color (sRGB hex converted to linear RGB, or linear RGB/RGBA 0..1) "
        "and/or HDRI image path with strength multiplier. Missing/invalid HDRI leaves world and "
        "nodes unchanged and creates no orphan data; rebuilding warns about removed user node "
        "names in warnings.",
        SetWorldColorParams,
        set_world_color,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all scene tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
