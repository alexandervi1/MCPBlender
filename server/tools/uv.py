"""UV mapping MCP tools for Blender."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .objects import ToolDefinition, _dispatch, _register_tool


class StrictModel(BaseModel):
    """Base model for strict UV tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class UVTargetParams(StrictModel):
    """Parameters for tools targeting one mesh object's UV data."""

    object_name: str = Field(..., min_length=1, description="Mesh object name (local UV data).")
    uv_map: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional UV map name (UV units 0..1). When omitted the active UV layer is used and "
            "preserved; when provided the requested layer is used (select_uv_island activates it)."
        ),
    )


class UnwrapUVParams(UVTargetParams):
    """Input model for ``unwrap_uv``."""

    method: Literal["SMART", "ANGLE_BASED", "CONFORMAL", "CUBE", "CYLINDER", "SPHERE"] = Field(
        "SMART",
        description=(
            "UV unwrap/projection method: SMART (angle-based smart project), ANGLE_BASED, "
            "CONFORMAL, CUBE, CYLINDER, or SPHERE; writes UV coordinates in 0..1 UV units."
        ),
    )
    angle_limit: float = Field(
        66.0, ge=1.0, le=89.0, description="Smart UV angle limit in degrees (1..89)."
    )
    island_margin: float = Field(
        0.03, ge=0.0, le=1.0, description="UV island margin in UV units (0..1)."
    )
    area_weight: float = Field(
        0.0, ge=0.0, le=1.0, description="Smart UV area weight (0..1, 0 = uniform)."
    )
    correct_aspect: bool = Field(True, description="Correct texture aspect ratio for projections.")
    selected_only: bool = Field(
        False, description="Unwrap only selected faces (requires a selected face); otherwise all faces."
    )


class PackUVsParams(UVTargetParams):
    """Input model for ``pack_uvs``."""

    margin: float = Field(
        0.03, ge=0.0, le=1.0, description="Island margin in UV units (0..1)."
    )
    rotate: bool = Field(True, description="Allow island rotation while packing into 0..1 UV space.")
    scale: bool = Field(True, description="Allow scaling islands to fit inside 0..1 UV space.")


class ScaleUVsParams(UVTargetParams):
    """Input model for ``scale_uvs``."""

    scale: tuple[float, float] = Field(
        ..., description="UV scale multipliers on U and V axes (both finite and non-zero)."
    )
    pivot: tuple[float, float] = Field(
        (0.5, 0.5), description="UV pivot coordinate in UV units (U, V) around which scaling occurs."
    )

    @model_validator(mode="after")
    def _non_zero(self) -> "ScaleUVsParams":
        for value in (*self.scale, *self.pivot):
            if not math.isfinite(float(value)):
                raise ValueError("UV scale and pivot components must be finite.")
        if self.scale[0] == 0 or self.scale[1] == 0:
            raise ValueError("UV scale components must be non-zero.")
        return self


class SelectUVIslandParams(UVTargetParams):
    """Input model for ``select_uv_island``."""

    face_index: int | None = Field(
        None, ge=0, description="Seed face index (0-based); selects the UV island containing it."
    )
    island_index: int | None = Field(
        None, ge=0, description="Island index (0-based in sorted island order) to select."
    )
    extend: bool = Field(
        False,
        description="Extend current mesh selection instead of replacing it with the UV island selection.",
    )

    @model_validator(mode="after")
    def _seed_required(self) -> "SelectUVIslandParams":
        if self.face_index is None and self.island_index is None:
            raise ValueError("Provide face_index or island_index.")
        if self.face_index is not None and self.island_index is not None:
            raise ValueError("Provide face_index or island_index, not both.")
        return self


class ExportUVLayoutParams(UVTargetParams):
    """Input model for ``export_uv_layout``."""

    output_path: str = Field(
        ..., min_length=1, description="Output layout file path (SVG/EPS/PNG; existing directory)."
    )
    size: tuple[int, int] = Field(
        (2048, 2048), description="Output image/layout size in pixels (positive width, height)."
    )
    opacity: float = Field(
        0.25, ge=0.0, le=1.0, description="Face fill opacity in 0..1 (unitless)."
    )
    mode: Literal["PNG", "EPS", "SVG"] = Field(
        "PNG",
        description=(
            "Export format: SVG/EPS work in background; PNG needs GPU drawing and can fail in "
            "--background (returns clear error suggesting SVG)."
        ),
    )
    modified: bool = Field(False, description="Use modified/evaluated mesh data for export.")
    uv_map: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional UV map name in 0..1 UV units to export; active UV layer is restored after "
            "export and is used when omitted."
        ),
    )

    @model_validator(mode="after")
    def _size_positive(self) -> "ExportUVLayoutParams":
        if self.size[0] <= 0 or self.size[1] <= 0:
            raise ValueError("size must contain positive dimensions.")
        return self


async def unwrap_uv(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Unwrap or project UV coordinates on a mesh."""

    return await _dispatch(bridge, "unwrap_uv", UnwrapUVParams, params)


async def pack_uvs(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Pack UV islands into the 0-1 UV space."""

    return await _dispatch(bridge, "pack_uvs", PackUVsParams, params)


async def scale_uvs(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Scale UV coordinates around a pivot."""

    return await _dispatch(bridge, "scale_uvs", ScaleUVsParams, params)


async def select_uv_island(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Select a UV island by face or island index."""

    return await _dispatch(bridge, "select_uv_island", SelectUVIslandParams, params)


async def export_uv_layout(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Export the UV layout to an image or vector file."""

    return await _dispatch(bridge, "export_uv_layout", ExportUVLayoutParams, params)


TOOLS: dict[str, ToolDefinition] = {
    "unwrap_uv": ToolDefinition(
        "unwrap_uv",
        "Unwrap or project mesh UVs using SMART, ANGLE_BASED, CONFORMAL, CUBE, CYLINDER or SPHERE "
        "with angle_limit/island_margin/area_weight/correct_aspect in UV units 0..1. selected_only "
        "limits changes to selected faces; uv_map selects/creates the target layer (preserving active "
        "UV layer when omitted). Use pack_uvs afterwards to fit islands into 0..1.",
        UnwrapUVParams,
        unwrap_uv,
    ),
    "pack_uvs": ToolDefinition(
        "pack_uvs",
        "Pack UV islands of the active/requested UV layer into the 0..1 UV space with margin in UV "
        "units, rotate and scale options, preserving the previous active UV layer. Reports the "
        "packed uv_map and shared mesh objects affected. Use unwrap_uv to generate UVs before packing.",
        PackUVsParams,
        pack_uvs,
    ),
    "scale_uvs": ToolDefinition(
        "scale_uvs",
        "Scale UV coordinates of the active or named uv_map around a pivot (U/V UV units, both "
        "finite; scale components non-zero), preserving active layer and other UV layers. Reports "
        "changed loop count, bounds and shared mesh objects affected. Use pack_uvs to fit islands "
        "or unwrap_uv to recompute coordinates.",
        ScaleUVsParams,
        scale_uvs,
    ),
    "select_uv_island": ToolDefinition(
        "select_uv_island",
        "Select a UV island in the requested/active UV layer by face_index or island_index (not "
        "both), with extend=True to add to the current mesh selection or False to replace it; "
        "operates in UV units 0..1, reports selected faces/island count and restores OBJECT mode. "
        "Use scale_uvs or pack_uvs to modify selected UV coordinates.",
        SelectUVIslandParams,
        select_uv_island,
    ),
    "export_uv_layout": ToolDefinition(
        "export_uv_layout",
        "Export the UV layout (uv_map or active layer) to SVG, EPS or PNG at output_path with size "
        "in pixels and opacity in 0..1. SVG/EPS work in background; PNG needs GPU drawing and in "
        "--background returns a clear UVExportFailed error suggesting SVG without leaving an empty "
        "file. Active UV layer is preserved; use select_uv_island or scale_uvs for UV edits.",
        ExportUVLayoutParams,
        export_uv_layout,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all UV tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
