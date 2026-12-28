"""Hard-surface modeling helpers for clean mechanical and prop assets."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .common import ToolModel, build_tools, export_tools, register_toolset

Vector3 = tuple[float, float, float]


def _non_zero_size(value: Vector3) -> Vector3:
    """Reject zero-sized bounds on hard-surface parts."""
    if any(abs(component) <= 1e-12 for component in value):
        raise ValueError("size/components must be non-zero meters.")
    return value


class RoundedBoxParams(ToolModel):
    """Create a bevel-ready rounded box."""

    name: str = Field(..., min_length=1, description="Object name in bpy.data.objects.")
    location: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space XYZ center in meters (X/Y/Z axes, Z up).",
    )
    size: Vector3 = Field(
        (1.0, 1.0, 1.0),
        description="World-space XYZ bounding dimensions in meters (X/Y/Z axes, Z up); non-zero.",
    )
    bevel: float = Field(0.05, ge=0.0, description="Bevel width in local meters.")
    segments: int = Field(
        3, ge=1, le=32, description="Local bevel segment count (1-32) on the Bevel modifier."
    )
    material_name: str | None = Field(None, min_length=1, description="Existing material name.")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Custom object metadata.")

    @field_validator("size")
    @classmethod
    def valid_size(cls, value: Vector3) -> Vector3:
        """Reject zero dimensions."""
        return _non_zero_size(value)


class TaperedCylinderParams(ToolModel):
    """Create a cylinder with different top and bottom radii."""

    name: str = Field(..., min_length=1, description="Object name in bpy.data.objects.")
    location: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space XYZ center in meters (X/Y/Z axes, Z up).",
    )
    radius_bottom: float = Field(..., gt=0.0, description="Bottom radius in meters.")
    radius_top: float = Field(..., ge=0.0, description="Top radius in meters (0 creates a cone).")
    depth: float = Field(..., gt=0.0, description="Vertical height in meters along local Z (Z up).")
    vertices: int = Field(48, ge=3, le=256, description="Radial vertex count (3-256).")
    bevel: float = Field(0.0, ge=0.0, description="Optional bevel width in local meters.")
    material_name: str | None = Field(None, min_length=1, description="Existing material name.")


class CapsuleSegmentParams(ToolModel):
    """Create a capsule-like segment for limbs, handles, and sci-fi forms."""

    name: str = Field(..., min_length=1, description="Base name for the capsule parts.")
    location: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space XYZ center in meters (X/Y/Z axes, Z up).",
    )
    radius: float = Field(..., gt=0.0, description="Capsule radius in meters.")
    length: float = Field(..., gt=0.0, description="Total capsule length in meters.")
    axis: Literal["X", "Y", "Z"] = Field(
        "Z", description="Long axis for the capsule parts (X/Y/Z axes, Z up)."
    )
    material_name: str | None = Field(None, min_length=1, description="Existing material name.")


class PanelSeamParams(ToolModel):
    """Create a thin raised or inset panel seam."""

    target_name: str | None = Field(
        None, min_length=1, description="Optional parent object; world position is preserved."
    )
    name: str = Field(..., min_length=1, description="Seam object name.")
    location: Vector3 = Field(..., description="World-space XYZ location in meters (X/Y/Z, Z up).")
    size: Vector3 = Field(
        ..., description="World-space XYZ strip dimensions in meters (X length, Y base, Z depth)."
    )
    orientation: Vector3 = Field(
        (0.0, 0.0, 0.0), description="Euler XYZ orientation in radians (X/Y/Z axes, Z up)."
    )
    seam_width: float = Field(
        0.02,
        gt=0.0,
        description=(
            "Seam width adjustment in meters applied to local Y thickness around the 0.02 m "
            "baseline (effective Y = size.y + seam_width - 0.02)."
        ),
    )
    material_name: str | None = Field(None, min_length=1, description="Existing material name.")

    @field_validator("size")
    @classmethod
    def valid_size(cls, value: Vector3) -> Vector3:
        """Reject zero dimensions."""
        return _non_zero_size(value)


class RingJointParams(ToolModel):
    """Create a torus/cylindrical ring joint."""

    name: str = Field(..., min_length=1, description="Ring object name.")
    location: Vector3 = Field(..., description="World-space XYZ center in meters (X/Y/Z, Z up).")
    major_radius: float = Field(..., gt=0.0, description="Torus major radius in local meters.")
    minor_radius: float = Field(..., gt=0.0, description="Torus tube radius in local meters.")
    orientation: Vector3 = Field(
        (0.0, 0.0, 0.0), description="Euler XYZ orientation in radians (X/Y/Z axes, Z up)."
    )
    material_name: str | None = Field(None, min_length=1, description="Existing material name.")


class SlotCutParams(ToolModel):
    """Create a rectangular cutter and optionally apply it as a Boolean slot."""

    target: str = Field(..., min_length=1, description="Mesh object to cut (world-space object).")
    name: str = Field("Slot_Cutter", min_length=1, description="Cutter object name.")
    location: Vector3 = Field(..., description="World-space cutter XYZ center in meters (X/Y/Z, Z up).")
    size: Vector3 = Field(..., description="Cutter XYZ dimensions in meters (X/Y/Z axes, Z up).")
    apply: bool = Field(
        True, description="Apply a Boolean DIFFERENCE cut to target; false only creates the cutter."
    )
    keep_cutter: bool = Field(
        False, description="Keep the cutter object in the scene after applying the Boolean cut."
    )

    @field_validator("size")
    @classmethod
    def valid_size(cls, value: Vector3) -> Vector3:
        """Reject zero cutter dimensions."""
        return _non_zero_size(value)


class ScrewArrayParams(ToolModel):
    """Place screw/bolt heads at given points."""

    name_prefix: str = Field("Screw", min_length=1, description="Prefix for generated screw names.")
    points: list[Vector3] = Field(
        ..., min_length=1, description="World-space XYZ points in meters (X/Y/Z axes, Z up)."
    )
    radius: float = Field(0.08, gt=0.0, description="Screw head radius in world meters.")
    depth: float = Field(0.035, gt=0.0, description="Screw head height in meters along +Z.")
    material_name: str | None = Field(None, min_length=1, description="Existing material name.")


class VentGrilleParams(ToolModel):
    """Create a repeated grille/vent slat set."""

    name: str = Field(..., min_length=1, description="Base name for vent slat objects.")
    location: Vector3 = Field(..., description="World-space XYZ grille center in meters (X/Y/Z, Z up).")
    slat_count: int = Field(..., ge=1, le=200, description="Number of slats (1-200).")
    slat_size: Vector3 = Field(..., description="Each slat XYZ size in local meters (X/Y/Z, Z up).")
    spacing: float = Field(..., gt=0.0, description="Center-to-center spacing in world meters.")
    axis: Literal["X", "Y", "Z"] = Field(
        "X", description="Distribution axis for slats (X/Y/Z axes, Z up)."
    )
    material_name: str | None = Field(None, min_length=1, description="Existing material name.")

    @field_validator("slat_size")
    @classmethod
    def valid_slat_size(cls, value: Vector3) -> Vector3:
        """Reject zero slat dimensions."""
        return _non_zero_size(value)


class WeightedNormalsParams(ToolModel):
    """Apply weighted normals to hard-surface objects."""

    objects: list[str] = Field(
        ..., min_length=1, description="Geometry object names; modifiers are local to each object."
    )
    keep_sharp: bool = Field(True, description="Keep sharp edges on the Weighted Normal modifier.")
    weight: int = Field(
        50, ge=1, le=100, description="Weighted normal weight percentage (1-100); modifier local."
    )


class SupportLoopsParams(ToolModel):
    """Add bevel modifiers that behave like support loops."""

    object_name: str = Field(..., min_length=1, description="Mesh object receiving support loops.")
    width: float = Field(..., gt=0.0, description="Bevel width in local meters.")
    segments: int = Field(1, ge=1, le=8, description="Bevel segment count (1-8).")
    apply: bool = Field(False, description="Apply the bevel into the mesh; false keeps it editable.")


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "create_rounded_box",
        "Create a rounded hard-surface box with editable Bevel and Weighted Normal modifiers. "
        "Location and size are world-space meters on X/Y/Z axes with Z up; bevel width and "
        "segments use local object space and material is resolved before geometry changes.",
        RoundedBoxParams,
    ),
    (
        "create_tapered_cylinder",
        "Create a tapered cylinder/frustum with bottom/top radii, depth and vertices. Center "
        "location is world-space meters on X/Y/Z axes with Z up; radii/depth are local meters, "
        "optional bevel is editable, and material is validated before creation.",
        TaperedCylinderParams,
    ),
    (
        "create_capsule_segment",
        "Create a capsule body plus two cap objects centered at a world-space location in meters "
        "along the selected X/Y/Z axis with Z up. Radius and length are world meters; each part "
        "has local mesh coordinates and the optional material is validated first.",
        CapsuleSegmentParams,
    ),
    (
        "create_panel_seam",
        "Create a thin raised/inset panel seam strip with optional parent target. Location, size "
        "and orientation are world-space meters/radians on X/Y/Z axes with Z up; seam_width "
        "adjusts local Y thickness in meters and the parent keeps the seam world position.",
        PanelSeamParams,
    ),
    (
        "create_ring_joint",
        "Create an editable torus ring joint at a world-space location in meters on X/Y/Z axes "
        "with Z up. Major/minor radii and mesh coordinates are local meters, orientation is in "
        "Euler radians, and the optional material is validated before creation.",
        RingJointParams,
    ),
    (
        "create_slot_cut",
        "Cut a rectangular slot in a mesh target using a Boolean DIFFERENCE with a temporary "
        "cutter centered in world-space meters on X/Y/Z axes with Z up. Apply=true performs a "
        "real volume cut and removes the cutter unless keep_cutter; apply=false only creates "
        "the cutter helper without modifying the target.",
        SlotCutParams,
    ),
    (
        "add_screw_array",
        "Place screw/bolt heads (cylinder plus slot) at world-space XYZ points in meters on "
        "X/Y/Z axes with Z up; heads are world-Z aligned with radius/depth in meters, and "
        "material is validated before any object is created.",
        ScrewArrayParams,
    ),
    (
        "add_vent_grille",
        "Create repeated world-aligned vent slats centered at a world-space location in meters "
        "on X/Y/Z axes with Z up. slat_count/spacing/slat_size control the local boxes and "
        "distribution axis (X/Y/Z); optional material is validated before creation.",
        VentGrilleParams,
    ),
    (
        "apply_weighted_normals",
        "Add editable Weighted Normal modifiers to named geometry objects for clean hard-surface "
        "shading. keep_sharp and weight tune each modifier; object transforms stay in world-space "
        "meters on X/Y/Z axes with Z up and mesh coordinates stay local.",
        WeightedNormalsParams,
    ),
    (
        "add_support_loops",
        "Add a support-loop style Bevel modifier to one mesh (or apply the bevel into local mesh "
        "data). width is local meters, segments 1-8, axes follow X/Y/Z with Z up, and the object "
        "world transform is preserved in meters.",
        SupportLoopsParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry: Any) -> Any:
    """Register hard-surface tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
