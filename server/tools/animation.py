"""Animation and keyframe MCP tools for Blender."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .objects import ToolDefinition, Vector3, _dispatch, _register_tool

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]


class StrictModel(BaseModel):
    """Base model for strict animation tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class AnimationTargetParams(StrictModel):
    """Parameters for tools targeting one animated object."""

    object_name: str = Field(..., min_length=1, description="Animated object name.")


class InsertKeyframeParams(AnimationTargetParams):
    """Input model for ``insert_keyframe``."""

    data_path: str = Field(
        ...,
        min_length=1,
        description=(
            "Animatable data path: nested properties (e.g. location, pose.bones[\"Leg.L\"]."
            "rotation_euler) or custom properties (e.g. [\"weight\"]); missing paths error."
        ),
    )
    frame: int = Field(..., ge=0, description="Frame number (integer >= 0).")
    index: int | None = Field(
        None,
        ge=0,
        description="Optional array channel index >= 0; omit to key all array channels.",
    )
    value: JsonValue | None = Field(
        None,
        description=(
            "Optional value applied before keying; null/omitted keys the current value. "
            "Arrays without index require matching length."
        ),
    )


class DeleteKeyframeParams(AnimationTargetParams):
    """Input model for ``delete_keyframe``."""

    data_path: str = Field(
        ..., min_length=1, description="Channel data path to delete; missing paths error."
    )
    frame: int | None = Field(
        None, ge=0, description="Optional keyframe frame >= 0; null/omitted deletes all frames."
    )
    index: int | None = Field(
        None, ge=0, description="Optional array index channel; null deletes all channels."
    )


class SetInterpolationParams(AnimationTargetParams):
    """Input model for ``set_interpolation``."""

    interpolation: Literal["LINEAR", "BEZIER", "CONSTANT"] = Field(
        ..., description="F-curve interpolation: LINEAR, BEZIER or CONSTANT."
    )
    data_path: str | None = Field(
        None, description="Optional exact data_path filter; null applies all channels."
    )
    frame: int | None = Field(
        None, ge=0, description="Optional keyframe frame >= 0 filter; null applies all frames."
    )


class ListKeyframesParams(AnimationTargetParams):
    """Input model for ``list_keyframes``."""

    data_path: str | None = Field(
        None, description="Optional data_path filter; null lists all object channels."
    )
    include_values: bool | None = Field(
        True, description="Include keyframe values/interpolation; null/true includes values."
    )


class CreateRotationAnimationParams(AnimationTargetParams):
    """Input model for ``create_rotation_animation``."""

    start_frame: int = Field(..., ge=0, description="Start frame (integer >= 0).")
    end_frame: int = Field(..., ge=0, description="End frame (integer > start_frame).")
    axis: Literal["X", "Y", "Z"] | None = Field(
        "Z", description="Local rotation axis X/Y/Z; revolutions are full 360-degree turns (2pi radians); null uses Z."
    )
    revolutions: float | None = Field(
        1.0, description="Number of complete revolutions (multiple/negative); delta = revolutions*360 degrees; null uses 1."
    )
    interpolation: Literal["LINEAR", "BEZIER", "CONSTANT"] | None = Field(
        "LINEAR",
        description=(
            "Interpolation mode for generated rotation keyframes; null uses LINEAR. "
            "LINEAR keys every frame for constant angular speed with no reversals; "
            "BEZIER smooths/eases between per-frame keys; CONSTANT holds each keyed "
            "pose until the next frame key."
        ),
    )

    @model_validator(mode="after")
    def _ordered(self) -> "CreateRotationAnimationParams":
        if self.end_frame <= self.start_frame:
            raise ValueError("end_frame must be greater than start_frame.")
        return self


class CreatePathAnimationParams(AnimationTargetParams):
    """Input model for ``create_path_animation``."""

    path_name: str = Field(
        ...,
        min_length=1,
        description="Curve path object name; curve path_duration (frames) controls full traversal.",
    )
    start_frame: int = Field(..., ge=0, description="Start frame (integer >= 0).")
    end_frame: int = Field(..., ge=0, description="End frame (integer > start_frame).")
    follow_curve: bool | None = Field(
        True, description="Orient object along the curve path; null uses true."
    )
    use_fixed_location: bool | None = Field(
        False,
        description=(
            "Use fixed location offset_factor 0..1; false uses offset in frames "
            "(-path_duration at end); null uses false."
        ),
    )

    @model_validator(mode="after")
    def _ordered(self) -> "CreatePathAnimationParams":
        if self.end_frame <= self.start_frame:
            raise ValueError("end_frame must be greater than start_frame.")
        return self


class SetFPSParams(StrictModel):
    """Input model for ``set_fps``."""

    fps: int = Field(..., ge=1, le=240, description="Scene frames per second integer 1..240.")
    fps_base: float | None = Field(
        1.0,
        gt=0.0,
        description=(
            "Decimal fps_base divisor > 0 (e.g. 1.001 for 24000/1001); effective fps = "
            "fps/fps_base and changes playback duration, not frame numbers; null uses 1.0."
        ),
    )


class BakeAnimationParams(StrictModel):
    """Input model for ``bake_animation``."""

    object_names: list[str] | None = Field(
        None,
        description=(
            "Object names to bake; null/omitted bakes the currently selected objects "
            "(documented behavior). Empty list is invalid."
        ),
    )
    start_frame: int = Field(..., ge=0, description="Bake start frame (>= 0).")
    end_frame: int = Field(..., ge=0, description="Bake end frame (>= start_frame).")
    step: int | None = Field(
        1, ge=1, description="Frame step integer >= 1 between baked frames; null uses 1."
    )
    visual_keying: bool | None = Field(True, description="Bake visual transforms; null uses true.")
    clear_constraints: bool | None = Field(
        False, description="Clear constraints after baking; false leaves them intact; null uses false."
    )
    clear_parents: bool | None = Field(
        False, description="Clear parents after baking; false leaves them intact; null uses false."
    )
    bake_types: list[Literal["POSE", "OBJECT"]] | None = Field(
        default_factory=lambda: ["OBJECT"],
        description=(
            "Bake types list containing POSE and/or OBJECT (default OBJECT; null/omitted "
            "defaults to OBJECT); type/step/frames validated before selection changes."
        ),
    )

    @field_validator("object_names")
    @classmethod
    def _names(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and not value:
            raise ValueError("object_names must be omitted or contain at least one name.")
        return value

    @model_validator(mode="after")
    def _ordered(self) -> "BakeAnimationParams":
        if self.end_frame < self.start_frame:
            raise ValueError("end_frame must be greater than or equal to start_frame.")
        return self


class CreateCharacterSkeletonParams(StrictModel):
    """Input model for ``create_character_skeleton``."""

    name: str | None = Field(
        "Skeleton", min_length=1, description="Skeleton armature object name; null uses Skeleton."
    )
    skeleton_type: Literal["HUMANOID", "ROOT"] | None = Field(
        "HUMANOID",
        description=(
            "Skeleton preset: HUMANOID (Hips/Spine/Neck/Head and Leg/Arm hierarchy) or "
            "ROOT (single Root bone at origin); null uses HUMANOID."
        ),
    )


class BindMeshToArmatureParams(StrictModel):
    """Input model for ``bind_mesh_to_armature``."""

    mesh_name: str = Field(..., min_length=1, description="Mesh object name to bind.")
    armature_name: str = Field(..., min_length=1, description="Armature object name.")


class PoseBoneParams(StrictModel):
    """Input model for ``pose_bone``."""

    armature_name: str = Field(..., min_length=1, description="Armature object name.")
    bone_name: str = Field(..., min_length=1, description="Bone name inside the armature.")
    rotation: list[float] | None = Field(
        None,
        description=(
            "Rotation Euler (X, Y, Z) in degrees (not radians; converted internally to "
            "radians); null/omitted leaves rotation unchanged."
        ),
    )
    location: list[float] | None = Field(
        None,
        description=(
            "Location translation offset [X, Y, Z] in local Blender meters/units; zero "
            "values are included in the response; null leaves unchanged."
        ),
    )
    scale: list[float] | None = Field(
        None,
        description=(
            "Scale factor [X, Y, Z]; zero values are included in the response; null leaves "
            "scale unchanged."
        ),
    )

    @field_validator("rotation", "location", "scale")
    @classmethod
    def _validate_3d_vector(cls, value: list[float] | None) -> list[float] | None:
        if value is not None and len(value) != 3:
            raise ValueError("Vector must have exactly 3 elements.")
        return value


class ApplyAnimationPresetParams(StrictModel):
    """Input model for ``apply_animation_preset``."""

    object_name: str = Field(..., min_length=1, description="Target object name.")
    preset_type: Literal["BOUNCE", "WAVE", "WALK"] | None = Field(
        "BOUNCE",
        description=(
            "Preset BOUNCE (location z), WAVE (rotation y) or WALK (Leg.L/Leg.R/Arm.L/"
            "Arm.R bones on armature or location on mesh). Preserves other channels and "
            "keeps replaced original action with fake_user warning; null uses BOUNCE."
        ),
    )
    start_frame: int | None = Field(1, ge=0, description="Start frame (>= 0); null uses 1.")
    end_frame: int | None = Field(100, ge=1, description="End frame (> start_frame); null uses 100.")
    speed: float | None = Field(1.0, gt=0.0, description="Positive animation speed factor; null uses 1.0.")
    intensity: float | None = Field(
        1.0, ge=0.0, description="Non-negative animation intensity factor; null uses 1.0."
    )

    @model_validator(mode="after")
    def _ordered(self) -> "ApplyAnimationPresetParams":
        start = 1 if self.start_frame is None else self.start_frame
        end = 100 if self.end_frame is None else self.end_frame
        if end <= start:
            raise ValueError("end_frame must be greater than start_frame.")
        return self


async def insert_keyframe(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Insert an object keyframe for a data path."""

    return await _dispatch(bridge, "insert_keyframe", InsertKeyframeParams, params)


async def delete_keyframe(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Delete keyframes from an object data path."""

    return await _dispatch(bridge, "delete_keyframe", DeleteKeyframeParams, params)


async def set_interpolation(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set interpolation on matching F-curves or keyframes."""

    return await _dispatch(bridge, "set_interpolation", SetInterpolationParams, params)


async def list_keyframes(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """List keyframes for an object."""

    return await _dispatch(bridge, "list_keyframes", ListKeyframesParams, params)


async def create_rotation_animation(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Animate full rotations over a frame range."""

    return await _dispatch(bridge, "create_rotation_animation", CreateRotationAnimationParams, params)


async def create_path_animation(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Animate an object along a curve path."""

    return await _dispatch(bridge, "create_path_animation", CreatePathAnimationParams, params)


async def set_fps(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set scene frames per second."""

    return await _dispatch(bridge, "set_fps", SetFPSParams, params)


async def bake_animation(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Bake constraints or physics to keyframes."""

    return await _dispatch(bridge, "bake_animation", BakeAnimationParams, params)


async def create_character_skeleton(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Create a basic character armature/skeleton."""

    return await _dispatch(bridge, "create_character_skeleton", CreateCharacterSkeletonParams, params)


async def bind_mesh_to_armature(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Bind a mesh to an armature using automatic weights."""

    return await _dispatch(bridge, "bind_mesh_to_armature", BindMeshToArmatureParams, params)


async def pose_bone(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Translate, rotate or scale a specific bone in an armature."""

    return await _dispatch(bridge, "pose_bone", PoseBoneParams, params)


async def apply_animation_preset(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Apply a procedural animation preset to an object or armature."""

    return await _dispatch(bridge, "apply_animation_preset", ApplyAnimationPresetParams, params)


TOOLS: dict[str, ToolDefinition] = {
    "insert_keyframe": ToolDefinition(
        "insert_keyframe",
        "Insert or replace a keyframe at a frame (integer >=0) for nested, bone or custom "
        "properties. Applies value before keying (single index or all channels), validates "
        "paths/indexes, avoids duplicate same-frame keys and reports shared action users.",
        InsertKeyframeParams,
        insert_keyframe,
    ),
    "delete_keyframe": ToolDefinition(
        "delete_keyframe",
        "Delete keyframe(s) at a frame or all frames from one channel/index without touching "
        "other channels. Missing channels/keys error clearly; empty actions are kept and "
        "reported to avoid data loss.",
        DeleteKeyframeParams,
        delete_keyframe,
    ),
    "set_interpolation": ToolDefinition(
        "set_interpolation",
        "Set LINEAR/BEZIER/CONSTANT interpolation on keyframes filtered by data_path and frame "
        "for the object's action slot. Zero matching keyframes is an error, not silent success.",
        SetInterpolationParams,
        set_interpolation,
    ),
    "list_keyframes": ToolDefinition(
        "list_keyframes",
        "Read-only keyframe query for the requested object's layered Blender 5 action slot "
        "(or legacy 3.6 fcurves), never mixing curves from other slots. Supports include_values "
        "and data_path filters with JSON-safe output.",
        ListKeyframesParams,
        list_keyframes,
    ),
    "create_rotation_animation": ToolDefinition(
        "create_rotation_animation",
        "Animate full revolutions (1 revolution = 360 degrees = 2pi radians) around local axis "
        "X/Y/Z over start_frame..end_frame frames across 0.25/1/2.25/-1.5/10 turns. Works in "
        "Euler, QUATERNION and AXIS_ANGLE modes, preserves initial rotation, flips each new "
        "quaternion sign when its dot with the previous quaternion is negative to avoid "
        "opposite-hemisphere reversals, keys every frame for AXIS_ANGLE and QUATERNION "
        "(including tilted initial orientations), and rejects with a clear error when there are "
        "not enough frames (< 180 degrees per frame). LINEAR gives constant angular speed with "
        "no reversals; BEZIER eases between per-frame keys; CONSTANT holds each keyed pose "
        "until the next frame key. Euler behavior is unchanged; current frame is restored and "
        "repeating does not accumulate keys. Existing rotation keyframes outside a shorter "
        "requested range are never deleted; their frames are reported in warnings/warning and "
        "out_of_range_rotation_frames.",
        CreateRotationAnimationParams,
        create_rotation_animation,
    ),
    "create_path_animation": ToolDefinition(
        "create_path_animation",
        "Animate an object along a CURVE path with a marked FOLLOW_PATH constraint that is "
        "reused on repeat. Uses the curve path_duration frames (offset -path_duration) or "
        "offset_factor 0..1; reaches curve start at start_frame and end at end_frame, validates "
        "curve targets and preserves user constraints.",
        CreatePathAnimationParams,
        create_path_animation,
    ),
    "set_fps": ToolDefinition(
        "set_fps",
        "Set scene render fps integer and decimal fps_base (e.g. 1.001 for 24000/1001). "
        "effective fps=fps/fps_base changes playback duration only, not existing frame numbers; "
        "invalid values error atomically without changing state.",
        SetFPSParams,
        set_fps,
    ),
    "bake_animation": ToolDefinition(
        "bake_animation",
        "Bake animation for object_names (or currently selected objects when omitted) across "
        "start_frame..end_frame with step>=1. Supports POSE (armature bones, pose mode) and "
        "OBJECT, validates bake_types/null and step/frames, can clear constraints or parents, "
        "and always restores selection, active object and current frame.",
        BakeAnimationParams,
        bake_animation,
    ),
    "create_character_skeleton": ToolDefinition(
        "create_character_skeleton",
        "Create a marked armature skeleton in HUMANOID (hierarchical Hips/Spine/Neck/Head, "
        "Leg/Foot, Arm/Hand bones) or ROOT (single Root bone) mode. Repeating with the same "
        "name and skeleton_type reuses the marked skeleton WITHOUT modifying or deleting "
        "anything: user-added/edited bones, hierarchy, pose, constraints, animation actions, "
        "armature transform and linked meshes/weights are preserved. On reuse bones_created "
        "is empty and existing bones are returned in bones/existing_bones; missing standard "
        "bones are NOT recreated and are reported in warnings/missing_bones. Reusing with a "
        "different skeleton_type (HUMANOID<->ROOT) errors clearly without changes and tells "
        "you to use another name. A name used by a user object errors NameConflict without "
        "orphan data; selection, active object and current frame are restored when creating.",
        CreateCharacterSkeletonParams,
        create_character_skeleton,
    ),
    "bind_mesh_to_armature": ToolDefinition(
        "bind_mesh_to_armature",
        "Bind a mesh to an armature with ARMATURE_AUTO weights, verify real vertex weights "
        "exist, preserve mesh world position and transforms, reuse the armature modifier on "
        "repeat, rollback cleanly if no weights were assigned and restore selection, active "
        "object and current frame.",
        BindMeshToArmatureParams,
        bind_mesh_to_armature,
    ),
    "pose_bone": ToolDefinition(
        "pose_bone",
        "Pose an armature bone using rotation in degrees (not radians; converted internally), "
        "location and scale. Always returns rotation_unit='degrees' plus actual location/scale "
        "including zeros; null/omitted fields leave values unchanged and current frame is preserved.",
        PoseBoneParams,
        pose_bone,
    ),
    "apply_animation_preset": ToolDefinition(
        "apply_animation_preset",
        "Apply BOUNCE, WAVE or WALK presets over frames (speed/intensity) preserving other "
        "channel keys and the original action with fake_user + warning if channels are replaced. "
        "WALK animates Leg.L/Leg.R/Arm.L/Arm.R bones on armatures or mesh location animation "
        "and errors clearly when no compatible bones exist; current frame and base position "
        "are preserved on repeat.",
        ApplyAnimationPresetParams,
        apply_animation_preset,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all animation tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]