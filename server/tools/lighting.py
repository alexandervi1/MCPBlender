"""Lighting MCP tools."""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .common import EmptyParams, ToolModel, build_tools, export_tools, register_toolset

Vector3 = tuple[float, float, float]


class CreateLightParams(ToolModel):
    """Create a light object."""

    name: str | None = Field(None, min_length=1, description="Optional light object name.")
    light_type: Literal["POINT", "SUN", "SPOT", "AREA"] = Field(
        ...,
        description=(
            "Blender light type: POINT (watts), SUN (energy is irradiance in W/m^2, NOT watts), "
            "SPOT (watts) or AREA (watts)."
        ),
    )
    location: Vector3 = Field(
        (0.0, 0.0, 5.0), description="World-space XYZ location in meters."
    )
    rotation: Vector3 = Field(
        (0.0, 0.0, 0.0), description="Euler XYZ rotation in radians."
    )
    energy: float = Field(
        500.0,
        ge=0,
        description=(
            "Light energy: watts for POINT/SPOT/AREA; for SUN this is irradiance in W/m^2 "
            "(not watts)."
        ),
    )
    color: str | tuple[float, float, float] | tuple[float, float, float, float] | list[float] = Field(
        (1.0, 1.0, 1.0),
        description=(
            "Light color: sRGB hex converted to linear RGB (alpha ignored), or linear RGB/RGBA "
            "sequence in 0..1."
        ),
    )
    size: float | None = Field(
        None,
        gt=0.0,
        description=(
            "Type-specific size (>0): AREA size in meters, POINT/SPOT radius in meters, or SUN "
            "angular diameter in radians."
        ),
    )

    @field_validator("color")
    @classmethod
    def valid_color(
        cls, value: str | tuple[float, float, float] | tuple[float, float, float, float] | list[float]
    ) -> str | tuple[float, float, float] | tuple[float, float, float, float] | list[float]:
        """Validate light color values."""
        if isinstance(value, str):
            text = value[1:] if value.startswith("#") else value
            if len(text) not in {3, 4, 6, 8}:
                raise ValueError("Hex colors must be RGB, RGBA, RRGGBB, or RRGGBBAA.")
            int(text, 16)
            return value
        if len(value) not in {3, 4}:
            raise ValueError("RGB/RGBA colors need 3 or 4 components.")
        if any(not math.isfinite(component) or component < 0 or component > 1 for component in value):
            raise ValueError("Color components must be finite values between 0 and 1.")
        return value


class LightNameParams(ToolModel):
    """Parameters targeting a light object by name."""

    name: str = Field(..., min_length=1, description="Light object name.")


class LightPropertyParams(LightNameParams):
    """Set a light data property."""

    property_name: str = Field(
        ...,
        min_length=1,
        description=(
            "Writable light data property name (energy in W or W/m^2 for SUN, color linear "
            "RGB, shadow_soft_size/angle in radians, spot_size, use_shadow); returns old_value."
        ),
    )
    value: Any = Field(..., description="JSON-serializable property value; units depend on property.")


class ThreePointParams(ToolModel):
    """Create three point lighting around a subject."""

    target_object: str | None = Field(
        None,
        description=(
            "Target object; its world matrix translation (matrix_world) is used. If omitted, "
            "the active object's world position or world origin is used."
        ),
    )
    distance: float = Field(5.0, gt=0, description="Distance from target in meters.")
    key_energy: float = Field(800.0, ge=0, description="Key AREA light energy in watts.")
    fill_energy: float = Field(250.0, ge=0, description="Fill AREA light energy in watts.")
    rim_energy: float = Field(450.0, ge=0, description="Rim AREA light energy in watts.")


class HDRIParams(ToolModel):
    """Load HDRI world lighting."""

    hdri_path: str = Field(..., min_length=1, description="Existing HDRI image file path.")
    strength: float = Field(1.0, ge=0, description="World HDRI strength multiplier.")
    rotation: float = Field(0.0, description="Environment Z rotation in radians.")


class SetupStudioBackdropAndLightingParams(ToolModel):
    """Set up a professional studio cyclorama backdrop, lights, and camera depth of field."""

    backdrop_name: str = Field("Studio_Backdrop", min_length=1, description="Cyclorama object name.")
    backdrop_size: float = Field(20.0, gt=0, description="Cyclorama dimension scale in meters.")
    backdrop_curve_radius: float = Field(
        4.0, ge=0, description="Bevel radius of the corner curve in meters."
    )
    backdrop_color: str = Field(
        "#e2e2e2",
        description="Cyclorama backdrop sRGB hex color converted to linear RGB.",
    )
    target_object: str | None = Field(
        None, description="Focus target object for camera and lights orientation (world transform)."
    )
    light_distance: float = Field(8.0, gt=0, description="Distance from target object in meters.")
    key_size: float = Field(4.0, gt=0, description="Key AREA light width in meters.")
    key_size_y: float = Field(3.0, gt=0, description="Key AREA light height in meters.")
    key_energy: float = Field(1200.0, ge=0, description="Key AREA light energy in watts.")
    fill_size: float = Field(5.0, gt=0, description="Fill AREA light size in meters.")
    fill_energy: float = Field(400.0, ge=0, description="Fill AREA light energy in watts.")
    rim_size: float = Field(3.0, gt=0, description="Rim AREA light size in meters.")
    rim_energy: float = Field(800.0, ge=0, description="Rim AREA light energy in watts.")
    camera_name: str | None = Field(
        None, description="Active camera override object name (must exist and be CAMERA)."
    )
    aperture_fstop: float = Field(
        2.8, gt=0, description="Camera depth of field f-stop aperture (unitless)."
    )
    view_transform: str = Field(
        "AgX", description="Render view transform name (e.g. AgX, Filmic, Standard)."
    )
    look: str = Field(
        "Medium High Contrast",
        description=(
            "Color grading look preset; legacy 'Medium High Contrast' maps to "
            "'AgX - Medium High Contrast' for AgX."
        ),
    )


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "create_light",
        "Create or update a light object with real bpy.data light data. POINT/SPOT/AREA "
        "energy is in watts; SUN energy is irradiance in W/m^2 (NOT watts). location is in "
        "meters and rotation in radians. size sets AREA size, POINT/SPOT shadow_soft_size in "
        "meters or SUN angle in radians. Hex colors convert from sRGB to linear RGB; repeats "
        "reuse the same-named light instead of accumulating lights.",
        CreateLightParams,
    ),
    (
        "set_light_property",
        "Set one validated writable light-data property by name, returning old_value and new "
        "value. Units depend on the property (energy watts or W/m^2 for SUN, color linear RGB, "
        "shadow_soft_size/angle/spot_size radians, use_shadow boolean). Rejects unknown or "
        "read-only properties and out-of-range/type-invalid values without partial changes.",
        LightPropertyParams,
    ),
    (
        "delete_light",
        "Delete a LIGHT object and its orphaned light datablock. Refuses non-light objects "
        "with InvalidObjectType, removes no other objects/data and returns the deleted light "
        "and data_removed flag. Use delete_object for meshes or cameras.",
        LightNameParams,
    ),
    (
        "list_lights",
        "Read-only query listing every LIGHT object with type, energy (watts or SUN W/m^2), "
        "linear RGB color, size/angle property, shadow and spot details. Does not change mode, "
        "selection, active object, frame or any scene data.",
        EmptyParams,
    ),
    (
        "create_three_point_lighting",
        "Create or update three AREA studio lights (Key_Light in watts, Fill_Light in watts, "
        "Rim_Light in watts) around a target. target_object uses matrix_world translation; "
        "position offsets are in meters and each light's matrix_world local -Z aims at the "
        "target world position. User lights with other names are never deleted; repeating "
        "updates the same three lights without accumulating.",
        ThreePointParams,
    ),
    (
        "create_hdri_lighting",
        "Create or update world HDRI environment lighting from an existing image file. "
        "rotation is Environment Mapping Z rotation in radians and strength is a unitless "
        "multiplier. A missing/unreadable HDRI errors before changing the world or creating "
        "images; rebuilding warns in warnings about removed user nodes and returns "
        "removed_user_nodes. Repeating reuses the world/image/nodes without accumulation.",
        HDRIParams,
    ),
    (
        "setup_studio_backdrop_and_lighting",
        "Atomically create or update a studio cyclorama backdrop (size and curve radius in "
        "meters, linearized backdrop color, bevel/subsurf), three AREA lights (energies in "
        "watts, sizes in meters) aimed at target_object world position, and a camera with "
        "depth of field (aperture_fstop) tracking the target. Validates target, camera_name "
        "(must exist and be CAMERA), view_transform and look before creating anything; "
        "repeated calls update existing backdrop/lights/camera/constraint without duplicates "
        "and preserve user lights.",
        SetupStudioBackdropAndLightingParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry: Any) -> Any:
    """Register lighting tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
