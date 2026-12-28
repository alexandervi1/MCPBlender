"""Material and shader MCP tools for Blender."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .objects import ToolDefinition, _dispatch, _register_tool

ColorValue = str | tuple[float, float, float] | tuple[float, float, float, float]
JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]


class StrictModel(BaseModel):
    """Base model for strict material tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def _validate_color_value(value: ColorValue) -> ColorValue:
    """Validate a hex or numeric color value in the documented 0..1 range."""

    if isinstance(value, str):
        text = value.strip()
        hex_text = text[1:] if text.startswith("#") else text
        if len(hex_text) not in {3, 4, 6, 8}:
            raise ValueError("Color hex strings must be RGB, RGBA, RRGGBB, or RRGGBBAA.")
        try:
            int(hex_text, 16)
        except ValueError as exc:
            raise ValueError("Color hex strings must contain hexadecimal digits.") from exc
        return value
    if not 3 <= len(value) <= 4:
        raise ValueError("Color tuples must contain RGB or RGBA components.")
    if any(
        not math.isfinite(float(component)) or component < 0.0 or component > 1.0
        for component in value
    ):
        raise ValueError("Color tuple components must be finite numbers between 0 and 1.")
    return value


class MaterialNameParams(StrictModel):
    """Parameters for tools targeting one material."""

    material_name: str = Field(
        ...,
        min_length=1,
        description="Existing or new material name in the current Blender file.",
    )


class CreateMaterialParams(MaterialNameParams):
    """Input model for ``create_material``."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "material_name": "Brushed Steel",
                    "base_color": "#b8c0c8",
                    "metallic": 1.0,
                    "roughness": 0.34,
                }
            ]
        },
    )

    base_color: ColorValue = Field(
        "#ffffff",
        description=(
            "Base color as #RGB/#RGBA/#RRGGBB/#RRGGBBAA or RGB/RGBA tuple in 0..1. "
            "Hex strings are sRGB and converted to linear RGB (alpha unchanged); numeric "
            "RGB/RGBA tuples are already linear values in 0..1."
        ),
    )
    metallic: float = Field(
        0.0, ge=0.0, le=1.0, description="Principled metallic value in range 0.0..1.0."
    )
    roughness: float = Field(
        0.5, ge=0.0, le=1.0, description="Principled roughness value in range 0.0..1.0."
    )
    specular: float = Field(
        0.5,
        ge=0.0,
        le=1.0,
        description="Principled Specular IOR Level value in range 0.0..1.0.",
    )
    alpha: float = Field(1.0, ge=0.0, le=1.0, description="Material alpha in range 0.0..1.0.")
    use_nodes: bool = Field(
        True,
        description=(
            "Node-based material setup. Blender 5.3 always uses nodes; false is rejected clearly "
            "instead of silently ignored."
        ),
    )

    @field_validator("base_color")
    @classmethod
    def _color(cls, value: ColorValue) -> ColorValue:
        return _validate_color_value(value)


class AssignMaterialParams(MaterialNameParams):
    """Input model for ``assign_material``."""

    object_name: str = Field(..., min_length=1, description="Object receiving the material.")
    face_indices: list[int] | None = Field(
        None,
        description=(
            "Optional non-empty face indices for partial assignment on a mesh; omitted assigns all "
            "faces. Shared mesh data is reported in the response and affected_objects."
        ),
    )

    @field_validator("face_indices")
    @classmethod
    def _faces_non_negative(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and not value:
            raise ValueError("face_indices must be non-empty when provided.")
        if value and any(index < 0 for index in value):
            raise ValueError("face_indices must be non-negative.")
        return value


class ListMaterialsParams(StrictModel):
    """Input model for ``list_materials``."""

    include_nodes: bool = Field(
        False,
        description="Include node tree node names and links summary for each material.",
    )
    include_unused: bool = Field(
        True, description="Include unused (zero-user) materials when true; filter them out when false."
    )


class SetMaterialColorParams(MaterialNameParams):
    """Input model for ``set_material_color``."""

    color: ColorValue = Field(
        ...,
        description=(
            "New base color as #RGB/#RGBA/#RRGGBB/#RRGGBBAA or RGB/RGBA tuple in 0..1; "
            "hex strings are sRGB and converted to linear RGB (alpha unchanged), numeric "
            "RGB/RGBA tuples are treated as linear already."
        ),
    )
    duplicate_if_shared: bool = Field(
        False,
        description=(
            "Duplicate the material into a unique copy when shared by multiple objects; requires "
            "object_name."
        ),
    )
    object_name: str | None = Field(
        None,
        description=(
            "Object that receives the duplicated unique material when duplicate_if_shared=true; "
            "reuses an existing unique copy on repeat calls."
        ),
    )

    @field_validator("color")
    @classmethod
    def _color(cls, value: ColorValue) -> ColorValue:
        return _validate_color_value(value)

    @model_validator(mode="after")
    def _duplicate_requires_object(self) -> "SetMaterialColorParams":
        if self.duplicate_if_shared and not self.object_name:
            raise ValueError("object_name is required when duplicate_if_shared is true.")
        return self


class SetMaterialPropertyParams(MaterialNameParams):
    """Input model for ``set_material_property``."""

    property_name: str = Field(
        ...,
        min_length=1,
        description=(
            "Principled BSDF input socket name (case-insensitive), node property, or material "
            "property to set."
        ),
    )
    value: JsonValue = Field(
        ...,
        description=(
            "JSON-serializable value validated against the target socket/property type, range, "
            "enum options or color format."
        ),
    )
    node_name: str | None = Field(
        None,
        description="Optional node name override; when omitted uses Principled BSDF first.",
    )


class CreateEmissionMaterialParams(MaterialNameParams):
    """Input model for ``create_emission_material``."""

    color: ColorValue = Field(
        "#ffffff",
        description=(
            "Emission color as sRGB hex (converted to linear RGB) or linear RGB/RGBA tuple in "
            "0..1 applied to Principled Emission Color."
        ),
    )
    strength: float = Field(
        1.0,
        ge=0.0,
        description="Emission strength >= 0.0 applied to Principled Emission Strength.",
    )

    @field_validator("color")
    @classmethod
    def _color(cls, value: ColorValue) -> ColorValue:
        return _validate_color_value(value)


class CreateGlassMaterialParams(MaterialNameParams):
    """Input model for ``create_glass_material``."""

    color: ColorValue = Field(
        "#ffffff",
        description=(
            "Glass tint as sRGB hex (converted to linear RGB) or linear RGB/RGBA tuple in 0..1; "
            "RGBA alpha is applied to Alpha unchanged."
        ),
    )
    ior: float = Field(
        1.45, gt=1.0, le=3.0, description="Principled IOR (index of refraction) in range >1.0..3.0."
    )
    roughness: float = Field(
        0.0, ge=0.0, le=1.0, description="Glass roughness in range 0.0..1.0."
    )
    transmission: float = Field(
        1.0,
        ge=0.0,
        le=1.0,
        description="Transmission amount in range 0.0..1.0, applied to Transmission Weight/Transmission.",
    )

    @field_validator("color")
    @classmethod
    def _color(cls, value: ColorValue) -> ColorValue:
        return _validate_color_value(value)


class AddTextureParams(MaterialNameParams):
    """Input model for ``add_texture``."""

    image_path: str = Field(
        ..., min_length=1, description="Existing image file path accessible to Blender."
    )
    socket: str = Field(
        "Base Color",
        min_length=1,
        description=(
            "Target Principled shader input socket name; Normal routes through a Normal Map node."
        ),
    )
    colorspace: Literal["sRGB", "Non-Color", "Linear", "Raw"] = Field(
        "sRGB",
        description=(
            "Texture colorspace: sRGB for color maps, Non-Color for normal/roughness/metallic data "
            "maps (auto Non-Color for those data sockets when omitted)."
        ),
    )
    node_name: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional deterministic texture node name; reused on repeat calls to avoid duplicate "
            "nodes."
        ),
    )
    uv_map: str | None = Field(
        None, description="Optional UV map name connected to the texture Vector input."
    )


class SetupPBRMaterialParams(MaterialNameParams):
    """Input model for ``setup_pbr_material``."""

    diffuse_map: str | None = Field(
        None, description="Existing albedo/diffuse image path; connected as sRGB to Base Color."
    )
    normal_map: str | None = Field(
        None,
        description=(
            "Existing normal image path; Non-Color through a Normal Map node into Principled Normal."
        ),
    )
    roughness_map: str | None = Field(
        None, description="Existing roughness image path; Non-Color to Roughness."
    )
    metallic_map: str | None = Field(
        None, description="Existing metallic image path; Non-Color to Metallic."
    )
    displacement_map: str | None = Field(
        None,
        description="Existing displacement image path; Non-Color through Displacement to Output.",
    )
    normal_strength: float = Field(
        1.0, ge=0.0, description="Normal map strength >= 0.0 applied to Normal Map node."
    )
    displacement_scale: float = Field(
        0.1, ge=0.0, description="Displacement scale >= 0.0 on the Displacement node."
    )

    @model_validator(mode="after")
    def _one_map_required(self) -> "SetupPBRMaterialParams":
        if not any(
            [
                self.diffuse_map,
                self.normal_map,
                self.roughness_map,
                self.metallic_map,
                self.displacement_map,
            ]
        ):
            raise ValueError("Provide at least one PBR texture map.")
        return self


class SetupAdvancedPBRMaterialParams(MaterialNameParams):
    """Input model for ``setup_advanced_pbr_material``."""

    diffuse_map: str | None = Field(
        None, description="Existing diffuse image path; sRGB box-projected into Base Color/Mix."
    )
    normal_map: str | None = Field(
        None,
        description="Existing normal image path; Non-Color through Normal Map into Principled Normal.",
    )
    roughness_map: str | None = Field(
        None, description="Existing roughness image path; Non-Color box-projected to Roughness."
    )
    metallic_map: str | None = Field(
        None, description="Existing metallic image path; Non-Color box-projected to Metallic."
    )
    normal_strength: float = Field(
        1.0, ge=0.0, description="Normal map strength >= 0.0 on the Normal Map node."
    )
    scale: tuple[float, float, float] = Field(
        (1.0, 1.0, 1.0), description="Texture mapping scale XYZ on the Mapping node."
    )
    rotation: tuple[float, float, float] = Field(
        (0.0, 0.0, 0.0), description="Texture mapping rotation Euler radians on the Mapping node."
    )
    translation: tuple[float, float, float] = Field(
        (0.0, 0.0, 0.0), description="Texture mapping offset translation XYZ on the Mapping node."
    )
    blend: float = Field(
        0.2, ge=0.0, le=1.0, description="Triplanar BOX mapping blend factor in range 0.0..1.0."
    )
    color_tint: ColorValue | None = Field(
        None,
        description=(
            "Optional color tint as sRGB hex (converted to linear RGB) or linear RGB/RGBA in 0..1 "
            "mixed with Base Color texture, or used as Base Color when no diffuse_map is given."
        ),
    )
    metallic: float = Field(
        0.0,
        ge=0.0,
        le=1.0,
        description="Fallback Metallic in 0.0..1.0 used only when metallic_map is omitted.",
    )
    roughness: float = Field(
        0.5,
        ge=0.0,
        le=1.0,
        description="Fallback Roughness in 0.0..1.0 used only when roughness_map is omitted.",
    )

    @field_validator("color_tint")
    @classmethod
    def _tint_color(cls, value: ColorValue | None) -> ColorValue | None:
        return None if value is None else _validate_color_value(value)


class EnableNodesParams(MaterialNameParams):
    """Input model for ``enable_nodes``."""

    enable: bool = Field(
        True,
        description=(
            "Whether nodes should be enabled; Blender 5.3 keeps node materials active even when "
            "false is requested."
        ),
    )
    reset_tree: bool = Field(
        False,
        description=(
            "When true resets to default Principled BSDF + Material Output; when false preserves "
            "existing user nodes."
        ),
    )


class GetMaterialInfoParams(MaterialNameParams):
    """Input model for ``get_material_info``."""

    include_node_links: bool = Field(
        True, description="Include node link graph (from/to nodes and sockets) when true."
    )
    include_users: bool = Field(
        True, description="Include material users (object list and counts) when true."
    )


async def create_material(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Create a PBR material.

    Args:
        bridge: Blender bridge instance.
        params: Material color and principled shader properties.

    Returns:
        Bridge response with created material metadata.
    """

    return await _dispatch(bridge, "create_material", CreateMaterialParams, params)


async def assign_material(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Assign a material to an object or selected face indices."""

    return await _dispatch(bridge, "assign_material", AssignMaterialParams, params)


async def list_materials(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """List materials in the current Blender file."""

    return await _dispatch(bridge, "list_materials", ListMaterialsParams, params)


async def delete_material(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Delete a material by name."""

    return await _dispatch(bridge, "delete_material", MaterialNameParams, params)


async def set_material_color(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set a material's base color."""

    return await _dispatch(bridge, "set_material_color", SetMaterialColorParams, params)


async def set_material_property(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set a material or Principled BSDF input property."""

    return await _dispatch(bridge, "set_material_property", SetMaterialPropertyParams, params)


async def create_emission_material(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Create an emissive material."""

    return await _dispatch(bridge, "create_emission_material", CreateEmissionMaterialParams, params)


async def create_glass_material(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Create a glass material preset."""

    return await _dispatch(bridge, "create_glass_material", CreateGlassMaterialParams, params)


async def add_texture(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Add and connect an image texture node."""

    return await _dispatch(bridge, "add_texture", AddTextureParams, params)


async def setup_pbr_material(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Build a PBR node setup from supplied texture maps."""

    return await _dispatch(bridge, "setup_pbr_material", SetupPBRMaterialParams, params)


async def setup_advanced_pbr_material(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Create PBR material with triplanar projection and mapping scale/rotation/translation."""

    return await _dispatch(bridge, "setup_advanced_pbr_material", SetupAdvancedPBRMaterialParams, params)


async def enable_nodes(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Enable or disable node usage for a material."""

    return await _dispatch(bridge, "enable_nodes", EnableNodesParams, params)


async def get_material_info(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Inspect a material and its node tree."""

    return await _dispatch(bridge, "get_material_info", GetMaterialInfoParams, params)


TOOLS: dict[str, ToolDefinition] = {
    "create_material": ToolDefinition(
        "create_material",
        (
            "Create or update a Principled BSDF material with metallic, roughness, specular "
            "and alpha; use for a new simple material. Colors accept #RGB/#RGBA/#RRGGBB/#RRGGBBAA "
            "or RGB/RGBA tuples in 0..1; hex is sRGB converted to linear RGB (alpha unchanged) "
            "while tuples are linear already. Unlike create_glass_material or setup_pbr_material, "
            "this only creates the base shader."
        ),
        CreateMaterialParams,
        create_material,
    ),
    "assign_material": ToolDefinition(
        "assign_material",
        (
            "Assign a material to an object's material slot, or to specific face indices on a mesh; "
            "reports slots and shared mesh impact. Use after create_material to apply colors/shading, "
            "not to edit shader values. Shared mesh data warns and lists affected objects."
        ),
        AssignMaterialParams,
        assign_material,
    ),
    "list_materials": ToolDefinition(
        "list_materials",
        (
            "Read-only list of scene materials with users and optional node summaries; filter unused "
            "materials with include_unused=false and request nodes/links with include_nodes=true. "
            "Use get_material_info for one material's Principled values, links and users."
        ),
        ListMaterialsParams,
        list_materials,
    ),
    "delete_material": ToolDefinition(
        "delete_material",
        (
            "Delete one material by name; when in use, returns the list of object users in used_by "
            "and a warning, and removes nothing else (objects and meshes remain). Use set_material_color "
            "or assign_material to modify instead of deleting."
        ),
        MaterialNameParams,
        delete_material,
    ),
    "set_material_color": ToolDefinition(
        "set_material_color",
        (
            "Set a material's Base Color using #RGB/#RGBA/#RRGGBB/#RRGGBBAA or RGB/RGBA tuples in "
            "0..1; hex is sRGB converted to linear RGB (alpha unchanged) while numeric tuples are "
            "linear already. Reports affected objects for shared materials and can duplicate_if_shared "
            "into a unique copy for object_name."
        ),
        SetMaterialColorParams,
        set_material_color,
    ),
    "set_material_property": ToolDefinition(
        "set_material_property",
        (
            "Set one validated Principled BSDF input socket, node property or material property by "
            "name and return old/new values; validates color formats, 0..1 ranges and enum options. "
            "Use for shader values after creation, not for assigning materials to objects."
        ),
        SetMaterialPropertyParams,
        set_material_property,
    ),
    "create_emission_material": ToolDefinition(
        "create_emission_material",
        (
            "Create or update an emissive material with Principled BSDF Emission Color and Emission "
            "Strength (Blender 5.3 socket names), passing color/strength and keeping a legacy Emission "
            "node for compatibility. Rebuilding an existing material warns in warnings with any user "
            "node names it replaces. Use create_material for non-emissive surfaces."
        ),
        CreateEmissionMaterialParams,
        create_emission_material,
    ),
    "create_glass_material": ToolDefinition(
        "create_glass_material",
        (
            "Create or update a glass material using Blender 5.3 Principled IOR, Transmission Weight "
            "and Glass Roughness with optional RGBA tint/alpha. Rebuilding an existing material warns in "
            "warnings with any user node names it replaces. Use create_material for opaque surfaces; "
            "for image-driven surfaces use setup_pbr_material or setup_advanced_pbr_material."
        ),
        CreateGlassMaterialParams,
        create_glass_material,
    ),
    "add_texture": ToolDefinition(
        "add_texture",
        (
            "Add or reuse one image texture node on an existing material, with image colorspace (sRGB "
            "for color maps, Non-Color for normal/roughness/metallic data maps), optional UV map and "
            "Normal Map node routing; use setup_pbr_material to build a complete multi-map PBR graph."
        ),
        AddTextureParams,
        add_texture,
    ),
    "setup_pbr_material": ToolDefinition(
        "setup_pbr_material",
        (
            "Build or replace a complete PBR material node graph from image maps: diffuse sRGB to Base "
            "Color, roughness/metallic/displacement Non-Color, and normal Non-Color through a Normal Map "
            "node. Prevalidates files and preserves user nodes; use add_texture for a single map."
        ),
        SetupPBRMaterialParams,
        setup_pbr_material,
    ),
    "setup_advanced_pbr_material": ToolDefinition(
        "setup_advanced_pbr_material",
        (
            "Build an advanced PBR material with triplanar BOX mapping, Mapping scale/rotation/translation, "
            "sRGB diffuse tint/Mix and Non-Color normal/roughness/metallic maps with Normal Map node. "
            "Rebuilding an existing material warns in warnings with any user node names it replaces. "
            "Use setup_pbr_material for simple UV-mapped PBR graphs."
        ),
        SetupAdvancedPBRMaterialParams,
        setup_advanced_pbr_material,
    ),
    "enable_nodes": ToolDefinition(
        "enable_nodes",
        (
            "Enable material nodes and optionally reset_tree to the default Principled BSDF + Material "
            "Output setup; reset_tree=false preserves user nodes. Blender 5.3 node materials stay active "
            "even when enable=false; use get_material_info to inspect nodes."
        ),
        EnableNodesParams,
        enable_nodes,
    ),
    "get_material_info": ToolDefinition(
        "get_material_info",
        (
            "Read-only inspection of one material: node names, optional link graph, Principled input values, "
            "and optional material users object list/counts. Use list_materials for the whole scene; "
            "this query preserves mode, selection and active object."
        ),
        GetMaterialInfoParams,
        get_material_info,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all material tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
