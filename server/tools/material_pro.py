"""Professional material and look-development tools."""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .common import ToolModel, build_tools, export_tools, register_toolset

Color = str | tuple[float, float, float, float] | list[float]
Vector3 = tuple[float, float, float]
HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

PBR_TEXTURE_KEYS = {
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


class ColorMixin(ToolModel):
    """Shared color validation (sRGB hex or linear RGBA in 0..1)."""

    @field_validator("base_color", "color", "edge_color", check_fields=False)
    @classmethod
    def validate_color(cls, value: Color) -> Color:
        """Accept sRGB #RRGGBB/#RRGGBBAA or linear RGBA arrays."""
        if isinstance(value, str):
            if not HEX_RE.match(value):
                raise ValueError("Colors must be #RRGGBB, #RRGGBBAA, or RGBA values.")
            return value
        if len(value) != 4:
            raise ValueError("RGBA values must contain four numbers from 0 to 1.")
        for component in value:
            if isinstance(component, bool) or not isinstance(component, int | float):
                raise ValueError("RGBA values must contain numbers from 0 to 1.")
            number = float(component)
            if not math.isfinite(number) or number < 0 or number > 1:
                raise ValueError("RGBA values must be finite and between 0 and 1.")
        return value


class PBRMaterialParams(ColorMixin):
    """Create a principled PBR material."""

    name: str = Field(..., min_length=1, description="Material name (strings; local data).")
    base_color: Color = Field(
        "#ffffff",
        description=(
            "Base color: sRGB hex #RRGGBB/#RRGGBBAA converted to linear RGB, or linear "
            "RGBA values in 0..1; alpha is not gamma-converted."
        ),
    )
    metallic: float = Field(0.0, ge=0.0, le=1.0, description="Metallic factor in 0..1.")
    roughness: float = Field(0.5, ge=0.0, le=1.0, description="Roughness factor in 0..1.")
    specular: float = Field(0.5, ge=0.0, le=1.0, description="Specular IOR level in 0..1.")
    alpha: float = Field(1.0, ge=0.0, le=1.0, description="Alpha factor in 0..1.")
    normal_strength: float = Field(
        1.0, ge=0.0, description="Normal Map node strength (unitless, >=0)."
    )
    texture_paths: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Optional channel map files (image paths): base_color/diffuse/albedo (sRGB), "
            "normal (Non-Color, Normal Map node), roughness/metallic (Non-Color), "
            "emission (sRGB), displacement (Non-Color, Output Displacement), alpha "
            "(Non-Color); unknown keys are rejected."
        ),
    )

    @field_validator("texture_paths")
    @classmethod
    def validate_texture_keys(cls, value: dict[str, str]) -> dict[str, str]:
        """Reject unknown texture_paths keys with the valid key list."""
        for key in value:
            normalized = str(key).strip().lower().replace(" ", "_").replace("-", "_")
            if normalized not in PBR_TEXTURE_KEYS:
                valid = sorted(PBR_TEXTURE_KEYS)
                raise ValueError(
                    f"Unknown texture_paths key '{key}'. Valid keys include base_color, "
                    f"diffuse, albedo, normal, normal_map, roughness, metallic, emission, "
                    f"displacement, height, alpha and opacity plus *_map aliases: {valid}."
                )
        return value


class ToonMaterialParams(ColorMixin):
    """Create a toon/cel-shaded material."""

    name: str = Field(..., min_length=1, description="Material name.")
    base_color: Color = Field(
        ...,
        description="Lit base color: sRGB hex converted to linear RGB or linear RGBA in 0..1.",
    )
    shadow_color: Color | None = Field(
        None,
        description=(
            "Optional shadow ramp color: sRGB hex converted to linear RGB or linear RGBA "
            "in 0..1; omitted derives a darker version of base_color."
        ),
    )
    levels: int = Field(
        3, ge=2, le=8, description="Number of ColorRamp steps/levels (2..8, integer)."
    )
    roughness: float = Field(0.55, ge=0.0, le=1.0, description="Principled roughness in 0..1.")


class ProceduralMaterialParams(ColorMixin):
    """Create a procedural material using a selectable pattern."""

    name: str = Field(..., min_length=1, description="Material name.")
    base_color: Color = Field(
        ...,
        description="Primary color: sRGB hex converted to linear RGB or linear RGBA in 0..1.",
    )
    secondary_color: Color = Field(
        "#222222",
        description="Secondary color: sRGB hex converted to linear RGB or linear RGBA in 0..1.",
    )
    pattern: Literal["noise", "marble", "brushed_metal", "concrete", "plastic"] = Field(
        "noise",
        description=(
            "Pattern/tree type: noise (Noise), marble (Wave), brushed_metal (anisotropic "
            "Noise + metallic), concrete (Voronoi), plastic (Layer Weight Fresnel)."
        ),
    )
    scale: float = Field(
        18.0, gt=0.0, description="Overall procedural Mapping scale (unitless, >0), meters per unit."
    )
    strength: float = Field(
        0.25, ge=0.0, description="Bump strength applied to the pattern (unitless, >=0)."
    )


class EdgeWearParams(ToolModel):
    """Add an edge-wear style node setup marker to a material."""

    material_name: str = Field(..., min_length=1, description="Existing material name.")
    amount: float = Field(
        0.2, ge=0.0, le=1.0, description="Edge wear amount/contrast in 0..1."
    )
    color: Color = Field(
        "#d8d0b8",
        description="Wear color: sRGB hex converted to linear RGB or linear RGBA in 0..1.",
    )


class AssignMaterialByNameParams(ToolModel):
    """Assign a material to multiple objects."""

    objects: list[str] = Field(
        ..., min_length=1, description="Non-empty list of object names to receive the material."
    )
    material_name: str = Field(..., min_length=1, description="Existing material name.")


class DecalParams(ColorMixin):
    """Create a simple decal plane or text near an object."""

    name: str = Field(..., min_length=1, description="Decal object/material name.")
    target_object: str | None = Field(
        None, description="Optional parent/target object name; world location/orientation preserved."
    )
    image_path: str | None = Field(
        None, description="Optional existing image file path for decal material (sRGB texture)."
    )
    text: str | None = Field(
        None, description="Optional text content; when set creates a FONT object el decal."
    )
    location: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space XYZ location in meters (Blender units, X/Y/Z axes, Z up).",
    )
    size: tuple[float, float] = Field(
        (1.0, 0.35), description="Decal width and height in meters (X/Y local, both >0)."
    )
    color: Color = Field(
        "#ffffff",
        description="Decal base color: sRGB hex converted to linear RGB or linear RGBA in 0..1.",
    )

    @model_validator(mode="after")
    def _positive_size(self) -> "DecalParams":
        if self.size[0] <= 0 or self.size[1] <= 0:
            raise ValueError("size must contain positive width/height values in meters.")
        return self


class OutlineParams(ColorMixin):
    """Add an inverted-hull outline helper."""

    objects: list[str] = Field(
        ..., min_length=1, description="Non-empty list of mesh object names to outline."
    )
    thickness: float = Field(
        0.025, gt=0.0, description="Solidify outline thickness in meters (local units, >0)."
    )
    edge_color: Color = Field(
        "#000000",
        description="Outline color: sRGB hex converted to linear RGB or linear RGBA in 0..1.",
    )


class MaterialVariationParams(ToolModel):
    """Create material variations for selected objects."""

    objects: list[str] = Field(
        ..., min_length=1, description="Non-empty list of object names receiving variations."
    )
    source_material: str = Field(..., min_length=1, description="Source material name.")
    variation_prefix: str = Field(
        "Var", min_length=1, description="Prefix for generated variation material names."
    )
    hue_shift: float = Field(
        0.0, description="Hue shift in turns added to the source color (unitless; 0.5 = half turn)."
    )
    roughness_jitter: float = Field(
        0.05, ge=0.0, le=1.0, description="Per-object Principled roughness jitter in 0..1."
    )


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "create_pbr_material",
        "Create or update a PBR material with Principled values and optional texture_paths "
        "channel maps (base_color, diffuse, normal/normal_map, roughness, metallic, emission, "
        "displacement, alpha) in meters/local units. Color maps are sRGB, normal/roughness/"
        "metallic/displacement/alpha maps are Non-Color; normal uses a Normal Map node and "
        "emission/displacement/alpha connect to their Principled/Output sockets. Use create_material "
        "for a plain shader or setup_pbr_material for a legacy channel-map helper; unknown "
        "texture_paths keys are rejected listing valid keys.",
        PBRMaterialParams,
    ),
    (
        "create_toon_material",
        "Create or update a toon/cel-shaded material with a Diffuse->ShaderToRGB->color ramp chain "
        "feeding Principled Base Color. levels (2..8) sets the color ramp step count and shadow_color "
        "sets the shadow ramp color; sRGB hex converts to linear RGB. Use create_pbr_material for "
        "realistic PBR surfaces or create_material for a simple shader.",
        ToonMaterialParams,
    ),
    (
        "create_procedural_material",
        "Create or update a procedural material whose pattern (noise, marble, brushed_metal, "
        "concrete, plastic) builds a distinct tree: noise is isotropic Noise Texture detail 8 "
        "roughness 0.65; marble is diagonal Wave BANDS distortion 4; brushed_metal is "
        "anisotropic stretched Noise mapping (metallic 0.85, roughness 0.3); concrete is Voronoi "
        "F1 roughness 0.85; plastic is Layer Weight Fresnel blend 0.35 roughness 0.2. scale sets "
        "Mapping feature size (meters per unit), strength sets Bump strength, base_color and "
        "secondary_color drive ColorRamp (sRGB hex converts to linear RGB). Use "
        "create_pbr_material for image-map PBR materials instead.",
        ProceduralMaterialParams,
    ),
    (
        "add_edge_wear",
        "Add or replace an edge wear node setup in an existing Principled material using Geometry "
        "Pointiness -> ColorRamp -> Mix on Base Color, controlled by amount (0..1) and wear color "
        "in meters/local material space (sRGB hex converts to linear RGB). Repeating the call is "
        "idempotent (does not chain wear), preserves user nodes, and errors clearly without changes "
        "if the material has no Principled BSDF.",
        EdgeWearParams,
    ),
    (
        "assign_material_by_name",
        "Assign one existing material to multiple objects by replacing each object's material "
        "slots with that material and resetting mesh face material indices to slot 0 (material/local "
        "slot indices); validates every object before changing any, and reports shared mesh objects "
        "affected by the shared data. Use assign_material for per-face partial assignment.",
        AssignMaterialByNameParams,
    ),
    (
        "create_decal",
        "Create or update a decal plane, text decal, or image decal with material at a world-space "
        "location in meters (X/Y/Z axes, Z up); image_path creates an sRGB texture material, text "
        "creates a FONT object, and with neither a colored plane is made. target_object parents the "
        "decal while preserving world location and orientation (even on a rotated target). Repeating "
        "updates the same decal/material without duplicates.",
        DecalParams,
    ),
    (
        "add_outline_modifier",
        "Add or replace an inverted-hull Solidify outline modifier on mesh objects: thickness in "
        "meters (local Solidify units, >0), flip normals (use_flip_normals), and a dedicated outline material slot "
        "for edge_color (sRGB hex converts to linear RGB). The main material and face indices remain "
        "unchanged; shared mesh material slots affect all linked objects and are reported. Use "
        "apply_weighted_normals or add_support_loops for surface shading instead.",
        OutlineParams,
    ),
    (
        "apply_material_variation",
        "Create or reuse deterministic per-object material variations copied from source_material, "
        "applying hue_shift (turns) to the linear color and roughness_jitter (0..1) around the source "
        "Principled Roughness, named with variation_prefix. The original material is never changed, "
        "repeated calls reuse the same variation materials, and shared mesh data effects are reported.",
        MaterialVariationParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry: Any) -> Any:
    """Register professional material tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
