"""Asset pipeline tools for higher-level model generation workflows."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .common import ToolModel, build_tools, export_tools, register_toolset


class CreateLowpolyAssetParams(ToolModel):
    """Create a complete lowpoly asset from a curated production preset."""

    asset_type: Literal["cargo_ship", "industrial_cargo_ship"] = Field(
        "cargo_ship",
        description="Asset preset type: cargo_ship or industrial_cargo_ship (industrial adds gantry details).",
    )
    name: str = Field(
        "CargoShip",
        min_length=1,
        description="Base name for the generated asset, its parent and components.",
    )
    collection: str | None = Field(
        None,
        min_length=1,
        description="Optional collection name; omitted creates/uses a collection named after the asset.",
    )
    scale: float = Field(
        1.0,
        gt=0.0,
        le=100.0,
        description="Uniform scale factor for the generated asset in world-space meters (X/Y/Z axes, Z up).",
    )
    quality_target: Literal["draft", "clean", "production"] = Field(
        "clean",
        description="Quality target stored in metadata and reported in the asset result.",
    )
    container_rows: int = Field(
        2,
        ge=1,
        le=3,
        description="Number of container rows along the hull (1 to 3).",
    )
    container_tiers: int = Field(
        2,
        ge=1,
        le=3,
        description="Number of stacked container tiers (1 to 3).",
    )
    include_crane: bool = Field(True, description="Include editable mast and crane arm components.")
    include_metadata: bool = Field(
        True,
        description="Attach semantic metadata to the parent and generated component objects.",
    )
    replace_existing: bool = Field(
        True,
        description="Remove existing generated objects with the same asset name prefix before creating.",
    )


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "create_lowpoly_asset",
        "Create a complete lowpoly cargo_ship or industrial_cargo_ship preset with parent, components, materials, "
        "metadata and quality report. Asset scale and placement use world-space meters on X/Y/Z axes with Z up; "
        "generated mesh geometry is local to each object and components are parented in one collection.",
        CreateLowpolyAssetParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry):
    """Register asset pipeline tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]