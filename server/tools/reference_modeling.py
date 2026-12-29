"""Reference-image and landmark tools for guided modeling."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .common import ToolModel, build_tools, export_tools, register_toolset

Vector2 = tuple[float, float]
Vector3 = tuple[float, float, float]


def _finite_vector(length: int):
    def validator(value: tuple[float, ...] | None) -> tuple[float, ...] | None:
        if value is None:
            return None
        if len(value) != length:
            raise ValueError(f"Vector must have exactly {length} elements.")
        for item in value:
            if item != item or item in (float("inf"), float("-inf")):
                raise ValueError("Vector values must be finite numbers.")
        return value

    return validator


class ImportReferenceImageParams(ToolModel):
    """Import an image as a Blender reference object."""

    image_path: str = Field(
        ...,
        min_length=1,
        description=(
            "Existing image file path (PNG/JPEG/etc.) loaded as a reference plane; missing "
            "or unreadable files error with InvalidImage before creating objects."
        ),
    )
    name: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional requested object name. Existing unmarked user objects with this name "
            "are never overwritten: a marked alternate name is created/reused."
        ),
    )
    view: Literal["FRONT", "SIDE", "TOP", "BACK", "CUSTOM"] = Field(
        "FRONT",
        description=(
            "Reference orientation: FRONT looks along +Y (plane in XZ), SIDE along -X "
            "(plane in YZ), BACK along -Y, TOP along -Z (plane in XY); CUSTOM leaves the "
            "plane in XY. Null/omitted uses FRONT."
        ),
    )
    location: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space plane origin [X, Y, Z] in Blender meters; null uses (0, 0, 0).",
    )
    scale: float = Field(
        1.0,
        gt=0.0,
        description=(
            "Longest plane side in meters (>0). Plane aspect ratio preserves image pixel "
            "width/height; null uses 1.0."
        ),
    )
    opacity: float = Field(
        0.45,
        ge=0.0,
        le=1.0,
        description="Image/material alpha opacity 0..1 applied to Principled Alpha and display color; null uses 0.45.",
    )
    locked: bool = Field(
        True,
        description=(
            "True locks location/rotation/scale and hide_select=True; false unlocks and makes "
            "the reference selectable. Null uses true."
        ),
    )

    @field_validator("location")
    @classmethod
    def _location_valid(cls, value: Vector3) -> Vector3:
        return _finite_vector(3)(value)  # type: ignore[return-value]


class SetupReferencePlanesParams(ToolModel):
    """Create front/side/top reference planes from image paths."""

    front: str | None = Field(
        None,
        description=(
            "Existing front image path (plane in XZ at +Y, looking along +Y); all provided "
            "paths are validated to exist before any plane is created. Null omits this view."
        ),
    )
    side: str | None = Field(
        None,
        description=(
            "Existing side image path (plane in YZ at -X, looking along -X); validated before "
            "creation. Null omits this view."
        ),
    )
    top: str | None = Field(
        None,
        description=(
            "Existing top image path (plane in XY at +Z, looking along -Z); validated before "
            "creation. Null omits this view."
        ),
    )
    scale: float = Field(
        5.0,
        gt=0.0,
        description="Longest side of each reference plane in meters (>0); aspect ratio follows image; null uses 5.0.",
    )
    opacity: float = Field(
        0.45,
        ge=0.0,
        le=1.0,
        description="Material alpha opacity 0..1 applied to every created plane; null uses 0.45.",
    )
    collection: str = Field(
        "References",
        min_length=1,
        description=(
            "Preferred marked collection name; existing user collections with the same name "
            "are not overwritten (a marked alternate is created). Null uses 'References'."
        ),
    )

    @model_validator(mode="after")
    def at_least_one_reference(self) -> "SetupReferencePlanesParams":
        """Require one image."""
        if not self.front and not self.side and not self.top:
            raise ValueError("Provide at least one of front, side, or top.")
        return self


class LockReferenceParams(ToolModel):
    """Lock or unlock reference objects."""

    objects: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Reference object names to lock/unlock. All names are validated before changing "
            "any object; empty lists or missing names error atomically."
        ),
    )
    locked: bool = Field(
        True,
        description="True locks location/rotation/scale and hides selection; false unlocks and makes selectable; null uses true.",
    )
    hide_select: bool = Field(
        True,
        description="When locked=True sets hide_select; locked=False always makes objects selectable; null uses true.",
    )


class SetLandmarkParams(ToolModel):
    """Store a named 3D landmark."""

    name: str = Field(
        ...,
        min_length=1,
        description=(
            "Logical landmark name stored in world space; existing marked landmarks with this "
            "logical name are reused, while same-named user objects are never overwritten."
        ),
    )
    location: Vector3 = Field(
        ...,
        description="World-space landmark position [X, Y, Z] in Blender meters, even when the marker object has a parent.",
    )
    target_object: str | None = Field(
        None,
        description=(
            "Optional existing target object name attached as metadata; missing targets error "
            "before creating/modifying the landmark. Null/omitted preserves none/current."
        ),
    )
    category: str = Field(
        "default",
        description="Landmark category/filter string (e.g. anatomy); null uses 'default'.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional JSON metadata dictionary stored under the landmark namespace; null/omitted uses {}.",
    )
    create_empty: bool = Field(
        True,
        description=(
            "True keeps the marker visible/unhidden (including when repeating on a hidden "
            "landmark); false hides it. Null uses true."
        ),
    )

    @field_validator("location")
    @classmethod
    def _location_valid(cls, value: Vector3) -> Vector3:
        return _finite_vector(3)(value)  # type: ignore[return-value]


class GetLandmarksParams(ToolModel):
    """Read stored landmarks."""

    names: list[str] | None = Field(
        None,
        description="Optional landmark names/object names filter; null/empty lists all landmarks. Query only.",
    )
    category: str | None = Field(
        None,
        description="Optional exact category filter; null does not filter. Query only, no scene changes.",
    )
    target_object: str | None = Field(
        None,
        description="Optional target_object metadata filter; null does not filter. Query returns world-space locations.",
    )


class MeasureBetweenLandmarksParams(ToolModel):
    """Measure distance between two landmarks."""

    a: str = Field(
        ...,
        min_length=1,
        description=(
            "First landmark logical name; measured in world coordinates (parent/rotation/scale "
            "aware), returning meters and a world-space vector."
        ),
    )
    b: str = Field(
        ...,
        min_length=1,
        description="Second landmark logical name; missing landmarks return LandmarkNotFound without changes.",
    )


class AlignObjectToLandmarksParams(ToolModel):
    """Move and optionally scale an object between landmarks."""

    object_name: str = Field(
        ...,
        min_length=1,
        description=(
            "Object to move in world space by target_world - source_world (works under rotated/"
            "scaled parents without adding world delta to local location)."
        ),
    )
    source_landmark: str = Field(
        ...,
        min_length=1,
        description="Source landmark name (world position); missing landmarks error before modifying the object.",
    )
    target_landmark: str = Field(
        ...,
        min_length=1,
        description="Target landmark name (world position); object world origin moves by the world-space delta.",
    )
    scale_to_distance: tuple[str, str] | None = Field(
        None,
        description=(
            "Optional landmark pair [a, b] whose world distance sets the object's largest world "
            "dimension; same landmark pair or zero distance errors instead of leaving scale zero. "
            "Null/omitted skips scaling."
        ),
    )

    @field_validator("scale_to_distance")
    @classmethod
    def _scale_pair_valid(cls, value: tuple[str, str] | None) -> tuple[str, str] | None:
        if value is not None:
            if any(not isinstance(item, str) or not item.strip() for item in value):
                raise ValueError("scale_to_distance landmarks must be non-empty names.")
        return value


class CalibrateReferenceScaleParams(ToolModel):
    """Scale references using two landmarks and a desired distance."""

    landmark_a: str = Field(
        ...,
        min_length=1,
        description="First landmark logical name; world distance to landmark_b is measured (must be >0).",
    )
    landmark_b: str = Field(
        ...,
        min_length=1,
        description="Second landmark logical name; coincident landmarks (distance zero) error without scaling.",
    )
    real_distance: float = Field(
        ...,
        gt=0.0,
        description="Desired physical distance in meters (>0); scale factor = real_distance / measured_distance.",
    )
    objects: list[str] | None = Field(
        None,
        description=(
            "Optional explicit reference object names to scale. Null/omitted calibrates all "
            "marked references; an explicit empty list errors and never affects all references. "
            "Repeat calibrations with the same signature skip rescaling and warn."
        ),
    )


class RenderOrthographicViewParams(ToolModel):
    """Set or render an orthographic review camera."""

    view: Literal["FRONT", "SIDE", "TOP", "BACK"] = Field(
        "FRONT",
        description=(
            "Axes-aligned view: FRONT looks +Y (ortho plane XZ), BACK looks -Y, SIDE looks -X "
            "(ortho plane YZ), TOP looks -Z (plane XY); camera is centered on evaluated world bounds."
        ),
    )
    camera_name: str = Field(
        "Reference_Ortho_Camera",
        min_length=1,
        description=(
            "Preferred marked orthographic camera name; user cameras with this name are never "
            "converted/overwritten (a marked alternate camera is created/reused)."
        ),
    )
    output_path: str | None = Field(
        None,
        description=(
            "Output image path (extension chooses format via batch 9 render helpers); required "
            "when render=True, optional when render=False. Null omitted leaves path unchanged."
        ),
    )
    resolution: Vector2 = Field(
        (1024.0, 1024.0),
        description="Rendered pixel resolution [width, height] as positive integers; null uses (1024, 1024).",
    )
    ortho_scale: float | None = Field(
        None,
        gt=0.0,
        description=(
            "Explicit orthographic view scale in meters (>0). Omitted/null (new default) "
            "auto-fits all visible evaluated world bounds with a 6% margin per side according "
            "to the view and resolution aspect; the response returns ortho_scale used. "
            "An explicit value is respected and warns when the model is cropped."
        ),
    )
    render: bool = Field(
        False,
        description=(
            "False leaves active camera/resolution/output_path changed and documented in "
            "persistent_changes; true renders the image and restores active camera, resolution, "
            "output config/path, selection/active object and current frame. Null uses false."
        ),
    )

    @field_validator("resolution")
    @classmethod
    def _resolution_valid(cls, value: Vector2) -> Vector2:
        _finite_vector(2)(value)
        if any(component < 1 or component != int(component) for component in value):
            raise ValueError("resolution must contain positive integer pixel sizes.")
        return value


class CompareSilhouetteBoundsParams(ToolModel):
    """Compare object bounds against expected reference bounds."""

    objects: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Objects whose combined world-space evaluated mesh/modifier bounds are compared "
            "(matrix_world and modifiers included, not raw local bound_box)."
        ),
    )
    expected_min: Vector3 = Field(
        ...,
        description="Expected minimum world bound [X, Y, Z] in meters; must be <= expected_max per axis.",
    )
    expected_max: Vector3 = Field(
        ...,
        description="Expected maximum world bound [X, Y, Z] in meters; must be >= expected_min per axis.",
    )
    tolerance: float = Field(
        0.05,
        ge=0.0,
        description="Maximum allowed absolute min/max error in meters (>=0); negative or null-invalid values error.",
    )

    @field_validator("expected_min", "expected_max")
    @classmethod
    def _expected_vector_valid(cls, value: Vector3) -> Vector3:
        return _finite_vector(3)(value)  # type: ignore[return-value]

    @model_validator(mode="after")
    def _ordered_bounds(self) -> "CompareSilhouetteBoundsParams":
        if any(self.expected_min[i] > self.expected_max[i] for i in range(3)):
            raise ValueError("expected_min must be <= expected_max on every axis.")
        return self


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "import_reference_image",
        "Import or reuse a marked image reference plane in world coordinates (location in "
        "meters). Preserves image aspect ratio in the plane dimensions, applies opacity to the "
        "material, supports FRONT/SIDE/TOP/BACK/CUSTOM axes, validates existing image files "
        "before touching the scene, honors locked (false makes it selectable), never overwrites "
        "same-named user objects and reuses marked objects/materials/images on repeat.",
        ImportReferenceImageParams,
    ),
    (
        "setup_reference_planes",
        "Create/reuse marked front, side and top image reference planes in a marked collection. "
        "Validates that all provided files exist before creating any plane (transactional: a "
        "missing file leaves zero planes/data), preserves per-image aspect ratio and opacity in "
        "meters, avoids overwriting user collections/objects and reuses planes on repeat.",
        SetupReferencePlanesParams,
    ),
    (
        "lock_reference",
        "Lock or unlock reference objects: validates all names before changing any object so a "
        "missing name leaves every object untouched; locked=true applies transform locks and "
        "hide_select, locked=false unlocks all and makes objects selectable. Null uses defaults.",
        LockReferenceParams,
    ),
    (
        "set_landmark",
        "Create or reuse a marked logical landmark stored in world coordinates (meters), even "
        "when the marker object has a parent. Validates target_object exists before changes, "
        "never overwrites same-named user objects, reuses marked landmarks on repeat, stores "
        "category/metadata/target and honors create_empty=true to unhide a previously hidden "
        "marker (false hides it).",
        SetLandmarkParams,
    ),
    (
        "get_landmarks",
        "Query marked landmarks with optional name/category/target_object filters, returning "
        "world-space locations in meters even for parented markers. This is a read-only query: "
        "it changes nothing in the scene, selection, active object, frame or edit mode.",
        GetLandmarksParams,
    ),
    (
        "measure_between_landmarks",
        "Measure the world-space distance in meters and vector between two marked landmarks "
        "using matrix_world, including when landmarks or parents are rotated/scaled. Missing "
        "landmarks give LandmarkNotFound; the query changes nothing in the scene.",
        MeasureBetweenLandmarksParams,
    ),
    (
        "align_object_to_landmarks",
        "Move an object in world space by target_landmark_world - source_landmark_world (works "
        "under rotated/scaled parents without adding a world delta to local location) and "
        "optionally uniformly scale around its moved world origin so its largest evaluated "
        "world dimension equals the scale_to_distance landmark distance in meters. Same/zero "
        "distance pairs error without changing transforms or leaving zero scale.",
        AlignObjectToLandmarksParams,
    ),
    (
        "calibrate_reference_scale",
        "Scale marked references (or an explicit non-empty objects list) by real_distance "
        "/ measured world landmark distance in meters. Zero measured distance and explicit "
        "empty objects error without scaling; landmarks are anchors and do not move (response "
        "states landmarks_moved=false and that measured landmark distance is unchanged). "
        "Repeating the same calibration skips rescaling with applied=false and a warning; "
        "null objects calibrates all marked references.",
        CalibrateReferenceScaleParams,
    ),
    (
        "render_orthographic_view",
        "Create/reuse a marked orthographic review camera for FRONT/SIDE/TOP/BACK views, "
        "centered and clipped around evaluated world model bounds (far or >10m models remain "
        "visible). ortho_scale omitted/null auto-fits visible bounds with a 6% margin per side "
        "for the view and resolution aspect and returns the used value plus clip_start/clip_end; "
        "an explicit ortho_scale is respected and warns if projected corners crop the model. "
        "Never converts or overwrites a user camera with the same name. render=true uses batch 9 "
        "render helpers, verifies the output file/resolution and restores active camera, "
        "resolution, output path/settings, selection, active object and frame; render=false "
        "documents persistent changes in persistent_changes (active camera, resolution_x/y and "
        "optional output_path).",
        RenderOrthographicViewParams,
    ),
    (
        "compare_silhouette_bounds",
        "Compare combined world-space evaluated mesh/modifier bounds (matrix_world, not raw "
        "local bounds) against expected_min/expected_max in meters with a non-negative "
        "tolerance. Inverted min/max and negative tolerance error with InvalidParams; this is "
        "a pure validation and changes nothing.",
        CompareSilhouetteBoundsParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry: Any) -> Any:
    """Register reference-modeling tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
