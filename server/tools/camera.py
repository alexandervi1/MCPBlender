"""Camera MCP tools."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .common import NameParams, ToolModel, build_tools, export_tools, register_toolset

Vector3 = tuple[float, float, float]


class CreateCameraParams(ToolModel):
    """Create a camera."""

    name: str | None = Field(
        None, min_length=1, description="Optional camera object name; existing camera is reused."
    )
    camera_type: Literal["PERSP", "ORTHO", "PANO"] = Field(
        "PERSP", description="Projection type: PERSP (perspective), ORTHO, or PANO panorama."
    )
    location: Vector3 = Field(
        (0.0, -5.0, 3.0), description="World-space XYZ location in meters with Z up."
    )
    rotation: Vector3 = Field(
        (1.109319, 0.0, 0.0), description="Euler XYZ rotation in radians."
    )
    focal_length: float | None = Field(
        None, gt=0.0, description="Lens focal length in millimeters (mm), > 0."
    )
    ortho_scale: float | None = Field(
        None, gt=0.0, description="Orthographic camera width/scale in meters, > 0."
    )


class CameraPropertyParams(ToolModel):
    """Set a camera property."""

    name: str = Field(..., min_length=1, description="Existing camera object name.")
    property_name: str = Field(
        ...,
        min_length=1,
        description=(
            "Camera data property path, including nested paths such as dof.use_dof or "
            "dof.focus_object; units/axes follow the target property."
        ),
    )
    value: Any = Field(
        ...,
        description=(
            "JSON-serializable value; object pointers such as dof.focus_object accept object "
            "name strings or null."
        ),
    )


class PointCameraAtParams(ToolModel):
    """Aim a camera at an object or coordinate."""

    name: str = Field(..., min_length=1, description="Existing camera object name.")
    target_object: str | None = Field(
        None, min_length=1, description="Object name to aim at using its world-space location."
    )
    target_location: Vector3 | None = Field(
        None, description="World-space XYZ target point in meters with Z up."
    )
    track_axis: Literal[
        "TRACK_NEGATIVE_Z",
        "TRACK_Z",
        "TRACK_X",
        "TRACK_Y",
        "TRACK_NEGATIVE_X",
        "TRACK_NEGATIVE_Y",
    ] = Field(
        "TRACK_NEGATIVE_Z",
        description="Camera local axis aligned toward target; world direction checked via matrix_world.",
    )
    up_axis: Literal["UP_X", "UP_Y", "UP_Z"] = Field(
        "UP_Y", description="Camera local axis used as up axis for track-to orientation."
    )

    @model_validator(mode="after")
    def one_target(self) -> PointCameraAtParams:
        """Require exactly one target source."""
        if (self.target_object is None) == (self.target_location is None):
            raise ValueError("Provide exactly one of target_object or target_location.")
        return self


class CameraConstraintParams(ToolModel):
    """Add a camera constraint."""

    name: str = Field(..., min_length=1, description="Existing camera object name.")
    constraint_type: Literal["TRACK_TO", "FOLLOW_PATH", "COPY_ROTATION"] = Field(
        ..., description="Constraint type: TRACK_TO, FOLLOW_PATH, or COPY_ROTATION."
    )
    target_name: str = Field(
        ..., min_length=1, description="Target object name required by the constraint."
    )
    influence: float = Field(
        1.0, ge=0.0, le=1.0, description="Constraint influence blend factor from 0 to 1."
    )
    options: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Option dict of constraint-specific writable properties such as track_axis, up_axis, "
            "use_curve_follow, mix_mode; invalid keys/values error listing valid options."
        ),
    )


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "create_camera",
        "Create or update a camera object with projection PERSP, ORTHO, or PANO. location is "
        "world-space meters on X/Y/Z with Z up; rotation is Euler radians; focal_length is in "
        "millimeters (mm) and ortho_scale in meters. Reuses same-name cameras without duplication.",
        CreateCameraParams,
    ),
    (
        "set_active_camera",
        "Set the scene active render camera by object name; requires an existing CAMERA object "
        "and reports active/previous camera. Uses scene XYZ axes without moving objects.",
        NameParams,
    ),
    (
        "set_camera_property",
        "Set a camera data property or nested path such as lens (mm), clip_start (meters), "
        "dof.use_dof, dof.focus_object (object name or null). Rejects read-only, missing, or "
        "out-of-range values without partial changes; units/axes follow the target property.",
        CameraPropertyParams,
    ),
    (
        "point_camera_at",
        "Aim an existing camera in world space at target_object or target_location (meters, "
        "X/Y/Z Z up) using track_axis/up_axis, preserving world position even with rotated/scaled "
        "parents. Errors clearly if target is at the same position as the camera.",
        PointCameraAtParams,
    ),
    (
        "camera_from_view",
        "Copy an existing camera to the active interactive 3D viewport orientation; requires a "
        "3D viewport and is unavailable in --background (returns No3DView without creating a "
        "camera). Not tested with a GUI window here.",
        NameParams,
    ),
    (
        "add_camera_constraint",
        "Add or update a camera constraint of type TRACK_TO, FOLLOW_PATH, or COPY_ROTATION "
        "targeting target_name with influence 0..1 and validated options dict; repeated calls "
        "reuse matching constraints without accumulation and invalid options error with choices.",
        CameraConstraintParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry: Any) -> Any:
    """Register camera tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
