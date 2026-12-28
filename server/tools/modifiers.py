"""Modifier-stack MCP tools for Blender."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .objects import ToolDefinition, _dispatch, _register_tool

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]


class StrictModel(BaseModel):
    """Base model for strict modifier tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ModifierTargetParams(StrictModel):
    """Parameters for a named modifier on an object."""

    object_name: str = Field(
        ..., min_length=1, description="Geometry object containing the modifier (world-space object)."
    )
    modifier_name: str = Field(..., min_length=1, description="Modifier name in the local stack.")


class AddModifierParams(StrictModel):
    """Input model for ``add_modifier``."""

    object_name: str = Field(..., min_length=1, description="Geometry object receiving the modifier.")
    modifier_type: str = Field(
        ...,
        min_length=1,
        description="Blender modifier type identifier such as SUBSURF, BEVEL, ARRAY or MIRROR.",
    )
    name: str | None = Field(None, min_length=1, description="Optional modifier name.")
    properties: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="Initial modifier property values by name; validated against Blender RNA properties.",
    )


class SetModifierPropertyParams(ModifierTargetParams):
    """Input model for ``set_modifier_property``."""

    property_name: str = Field(
        ..., min_length=1, description="Writable local modifier property name."
    )
    value: JsonValue = Field(..., description="JSON-serializable property value to validate and set.")


class ApplyModifierParams(ModifierTargetParams):
    """Input model for ``apply_modifier``."""

    as_shapekey: bool = Field(
        False, description="Apply as a shape key when supported by a deforming modifier."
    )
    keep_modifier: bool = Field(
        False, description="Keep a copy of the modifier after applying when supported."
    )


class RemoveModifierParams(ModifierTargetParams):
    """Input model for ``remove_modifier``."""


class ListModifiersParams(StrictModel):
    """Input model for ``list_modifiers``."""

    object_name: str = Field(..., min_length=1, description="Geometry object to inspect.")
    include_properties: bool = Field(
        True, description="Include public modifier properties in each stack entry."
    )


class ReorderModifierParams(ModifierTargetParams):
    """Input model for ``reorder_modifier``."""

    direction: Literal["UP", "DOWN", "TOP", "BOTTOM", "INDEX"] = Field(
        ..., description="Stack move direction (UP, DOWN, TOP, BOTTOM or INDEX)."
    )
    index: int | None = Field(
        None, ge=0, description="Target zero-based stack index for direction INDEX."
    )

    @model_validator(mode="after")
    def validate_index_usage(self) -> "ReorderModifierParams":
        """Require index only with direction INDEX."""
        if self.direction == "INDEX" and self.index is None:
            raise ValueError("index is required when direction is INDEX.")
        if self.direction != "INDEX" and self.index is not None:
            raise ValueError("index is only valid when direction is INDEX.")
        return self


class ApplyDisplacementMapParams(StrictModel):
    """Input model for ``apply_displacement_map``."""

    object_name: str = Field(..., min_length=1, description="Mesh object receiving displacement.")
    texture_type: Literal[
        "CLOUDS",
        "VORONOI",
        "MUSGRAVE",
        "DISTORTED_NOISE",
        "MAGIC",
        "MARBLE",
        "WOOD",
        "IMAGE",
    ] = Field(
        "CLOUDS",
        description="Procedural texture type or IMAGE for a file-backed displacement map.",
    )
    image_path: str | None = Field(
        None,
        min_length=1,
        description="Existing image file path for IMAGE displacement (required for IMAGE).",
    )
    uv_map: str | None = Field(
        None,
        min_length=1,
        description="UV map name for image displacement; defaults to active UV map.",
    )
    strength: float = Field(0.5, description="Local displacement strength/factor in modifier units.")
    mid_level: float = Field(0.5, description="Texture mid level in modifier units.")


async def add_modifier(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Add a Blender modifier to an object."""

    return await _dispatch(bridge, "add_modifier", AddModifierParams, params)


async def set_modifier_property(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set a property on an existing modifier."""

    return await _dispatch(bridge, "set_modifier_property", SetModifierPropertyParams, params)


async def apply_modifier(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Apply a modifier to mesh data."""

    return await _dispatch(bridge, "apply_modifier", ApplyModifierParams, params)


async def remove_modifier(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Remove a modifier from an object."""

    return await _dispatch(bridge, "remove_modifier", RemoveModifierParams, params)


async def list_modifiers(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """List modifiers on an object."""

    return await _dispatch(bridge, "list_modifiers", ListModifiersParams, params)


async def reorder_modifier(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Move a modifier within the modifier stack."""

    return await _dispatch(bridge, "reorder_modifier", ReorderModifierParams, params)


async def apply_displacement_map(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Add a displacement modifier and texture to a mesh."""

    return await _dispatch(bridge, "apply_displacement_map", ApplyDisplacementMapParams, params)


TOOLS: dict[str, ToolDefinition] = {
    "add_modifier": ToolDefinition(
        "add_modifier",
        "Add a modifier to a geometry object with optional name/properties; modifier types and "
        "properties are validated. Geometry stays in local mesh meters on X/Y/Z axes with Z up "
        "and object positions stay world-space meters.",
        AddModifierParams,
        add_modifier,
    ),
    "set_modifier_property": ToolDefinition(
        "set_modifier_property",
        "Set one writable modifier property with type/enum validation and clear valid-option errors. "
        "Property units are local to the modifier; geometry is local meters on X/Y/Z axes with Z up "
        "and object transforms remain world-space meters.",
        SetModifierPropertyParams,
        set_modifier_property,
    ),
    "apply_modifier": ToolDefinition(
        "apply_modifier",
        "Apply a named modifier to mesh data or as a shape key, comparing geometry before/after and "
        "returning a warning if the modifier is not first because the result may differ. Options "
        "as_shapekey and keep_modifier are honored; coordinates are local meters on X/Y/Z axes "
        "with Z up and world transforms are preserved.",
        ApplyModifierParams,
        apply_modifier,
    ),
    "remove_modifier": ToolDefinition(
        "remove_modifier",
        "Remove one named modifier from an object's stack without changing mesh geometry or other "
        "modifiers; local mesh units are meters on X/Y/Z axes with Z up and object locations are "
        "world-space meters.",
        RemoveModifierParams,
        remove_modifier,
    ),
    "list_modifiers": ToolDefinition(
        "list_modifiers",
        "Read-only query listing modifier stack order/types and optionally public properties for an "
        "object, preserving mode, selection and active object. Coordinates stay local meters on "
        "X/Y/Z axes with Z up and transforms stay world-space meters.",
        ListModifiersParams,
        list_modifiers,
    ),
    "reorder_modifier": ToolDefinition(
        "reorder_modifier",
        "Move a modifier within the local stack using UP/DOWN/TOP/BOTTOM or a valid zero-based "
        "INDEX; out-of-range indices fail clearly. Local geometry stays in meters on X/Y/Z axes "
        "with Z up and object transforms stay world-space meters.",
        ReorderModifierParams,
        reorder_modifier,
    ),
    "apply_displacement_map": ToolDefinition(
        "apply_displacement_map",
        "Add an editable Displace modifier and texture to a mesh: procedural texture_type or an "
        "existing image file (image_path with UV map required; missing file or missing UV errors). "
        "Local geometry uses meters on X/Y/Z axes with Z up and object transforms stay world-space "
        "meters; the modifier is not baked.",
        ApplyDisplacementMapParams,
        apply_displacement_map,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all modifier tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
