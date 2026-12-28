"""Quality validation and review tools for production-oriented scenes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .common import ToolModel, build_tools, export_tools, register_toolset

Vector3 = tuple[float, float, float]
QualityCheck = Literal[
    "overlaps",
    "floating",
    "missing_materials",
    "missing_metadata",
    "bad_names",
    "unapplied_scale",
    "high_poly",
    "no_parent",
    "thin_geometry",
]
ALL_QUALITY_CHECKS: tuple[str, ...] = (
    "overlaps",
    "floating",
    "missing_materials",
    "missing_metadata",
    "bad_names",
    "unapplied_scale",
    "high_poly",
    "no_parent",
    "thin_geometry",
)


def _valid_vector3(value: tuple[float, ...] | None, *, nonnegative: bool = False) -> tuple[float, ...] | None:
    if value is None:
        return None
    if len(value) != 3:
        raise ValueError("Vector must have exactly 3 elements.")
    for item in value:
        if item != item or item in (float("inf"), float("-inf")):
            raise ValueError("Vector values must be finite numbers.")
        if nonnegative and item < 0:
            raise ValueError("Vector components must be >= 0.")
    return value


class ValidateSceneQualityParams(ToolModel):
    """Run a broad quality pass over a scene or object subset."""

    objects: list[str] | None = Field(
        None,
        description=(
            "Optional object names to validate (explicit empty lists error). Null/omitted checks "
            "all mesh objects. Validation is read-only and changes nothing in the scene."
        ),
    )
    checks: list[QualityCheck] | None = Field(
        default_factory=lambda: list(ALL_QUALITY_CHECKS),
        description=(
            "Quality checks to run; null/omitted means all valid checks "
            f"({', '.join(ALL_QUALITY_CHECKS)}). Unknown checks error listing all valid names."
        ),
    )
    ground_z: float = Field(
        0.0,
        description="World Z ground plane in meters used by the floating check; null uses 0.",
    )
    tolerance: float = Field(
        0.001,
        ge=0.0,
        description="World-space tolerance in meters for overlaps/floating/thin geometry (>=0); null uses 0.001.",
    )
    max_vertices: int = Field(
        100_000,
        ge=1,
        description="Maximum mesh vertex count before reporting HighPoly; null uses 100000.",
    )


class DetectOverlapsParams(ToolModel):
    """Detect bounding-box overlaps."""

    objects: list[str] | None = Field(
        None,
        description=(
            "Optional object names to compare (explicit empty lists error); null/omitted uses "
            "all mesh objects. Uses world-space evaluated bounding boxes, not meshes."
        ),
    )
    ignore_touching: bool = Field(
        True,
        description=(
            "True requires strictly interpenetrating bounding boxes (touching faces ignored); "
            "false counts touching boxes as overlaps. Null uses true."
        ),
    )
    tolerance: float = Field(
        0.001,
        ge=0.0,
        description="World-space separation tolerance in meters (>=0); null uses 0.001.",
    )
    limit: int = Field(
        200,
        ge=1,
        le=5000,
        description=(
            "Exact maximum number of overlaps returned (1..5000); truncated is true only when "
            "additional overlaps exist beyond limit. Null uses 200."
        ),
    )


class ValidateSymmetryParams(ToolModel):
    """Validate left/right symmetry."""

    left_objects: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Left-side object names in pair order; must have the same length as right_objects "
            "or validation errors. World evaluated bounds are compared."
        ),
    )
    right_objects: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Right-side object names in pair order; length must match left_objects. Axis and "
            "other-axis center/dimension errors are reported."
        ),
    )
    axis: Literal["X", "Y", "Z"] = Field(
        "X",
        description=(
            "Symmetry axis/plane normal: X means mirror plane X=0, Y means Y=0, Z means Z=0; "
            "also checks the other two center axes and dimensions. Null uses X."
        ),
    )
    tolerance: float = Field(
        0.05,
        ge=0.0,
        description="Allowed world-space center/dimension error in meters (>=0); null uses 0.05.",
    )


class CheckScaleConsistencyParams(ToolModel):
    """Check object dimensions against expected ranges."""

    objects: list[str] | None = Field(
        None,
        description="Object names to measure (explicit empty lists error); null/omitted uses all mesh objects.",
    )
    min_dimensions: Vector3 | None = Field(
        None,
        description="Optional minimum world evaluated dimensions [X, Y, Z] in meters (>=0); null omits minimum check.",
    )
    max_dimensions: Vector3 | None = Field(
        None,
        description="Optional maximum world evaluated dimensions [X, Y, Z] in meters (>=0); null omits maximum check.",
    )

    @field_validator("min_dimensions", "max_dimensions")
    @classmethod
    def _dimension_vector_valid(cls, value: Vector3 | None) -> Vector3 | None:
        return _valid_vector3(value, nonnegative=True)  # type: ignore[return-value]

    @model_validator(mode="after")
    def _has_bound(self) -> "CheckScaleConsistencyParams":
        if self.min_dimensions is None and self.max_dimensions is None:
            raise ValueError("Provide min_dimensions and/or max_dimensions.")
        if self.min_dimensions is not None and self.max_dimensions is not None:
            if any(
                self.min_dimensions[i] > self.max_dimensions[i]
                for i in range(3)
            ):
                raise ValueError("min_dimensions must not exceed max_dimensions on any axis.")
        return self


class GenerateQualityReportParams(ToolModel):
    """Generate a compact quality report."""

    objects: list[str] | None = Field(
        None,
        description=(
            "Optional object names included in every report section, including collection "
            "counts (explicit empty lists error); null/omitted uses all mesh objects."
        ),
    )
    include_counts: bool = Field(
        True,
        description="Add/remove the type_counts section; null uses true.",
    )
    include_materials: bool = Field(
        True,
        description="Add/remove the materials section for the selected objects; null uses true.",
    )
    include_collections: bool = Field(
        True,
        description=(
            "Add/remove the collections section; object counts respect the selected objects "
            "list even for collections. Null uses true."
        ),
    )
    include_issues: bool = Field(
        True,
        description=(
            "Add/remove the quality section generated by validate_scene_quality with all "
            "checks for the selected objects; null uses true."
        ),
    )


class SuggestModelImprovementsParams(ToolModel):
    """Suggest model improvements from quality checks."""

    objects: list[str] | None = Field(
        None,
        description="Optional object names to analyze (explicit empty lists error); null/omitted uses all meshes.",
    )
    target_quality: Literal["draft", "clean", "production"] = Field(
        "production",
        description=(
            "Quality target affecting general suggestions: draft resolves detected issues only, "
            "clean adds organization/handoff advice, production adds polish/normals/preview "
            "advice. Null uses production. Every suggestion is tagged detected issue or General."
        ),
    )


class PolishTopologyParams(ToolModel):
    """Clean mesh topology and optimize normals."""

    objects: list[str] | None = Field(
        None,
        description=(
            "Mesh objects to polish; null/empty uses active/selected meshes (error if none). All "
            "objects are validated before touching any; non-mesh/missing names error atomically. "
            "Shared meshes report all other affected objects."
        ),
    )
    merge_distance: float = Field(
        0.0001,
        ge=0.0,
        description="Merge-by-distance threshold in local mesh units/meters (>=0); null uses 0.0001.",
    )
    remove_loose_edges: bool = Field(
        True,
        description=(
            "True removes loose edges and loose vertices; false preserves loose geometry "
            "(loose vertices are never removed when false). Null uses true."
        ),
    )
    keep_sharp: bool = Field(
        True,
        description="Weighted Normal modifier keep_sharp setting; null uses true. Preserves existing modifiers.",
    )
    auto_smooth_angle: float = Field(
        30.0,
        ge=0.0,
        le=180.0,
        description=(
            "Smooth-by-angle threshold in degrees (0..180): edges with face angle above it are "
            "marked sharp; null uses 30. Transforms/origin/UVs/materials/weights/shape keys/"
            "custom normals/modifiers/children are preserved (topology skipped when shape keys or "
            "custom normals must be preserved, reported in warnings)."
        ),
    )

    @field_validator("objects")
    @classmethod
    def _objects_valid(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            if any(not isinstance(item, str) or not item.strip() for item in value):
                raise ValueError("objects entries must be non-empty strings.")
        return value


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "validate_scene_quality",
        "Run read-only quality checks over all mesh objects or an explicit non-empty objects "
        "list. Null/omitted checks runs ALL valid checks (overlaps, floating, "
        "missing_materials, missing_metadata, bad_names, unapplied_scale, high_poly, no_parent, "
        "thin_geometry); unknown checks error listing valid names. World-space bounds include "
        "matrix_world and modifiers; the validation changes nothing in the scene.",
        ValidateSceneQualityParams,
    ),
    (
        "detect_overlaps",
        "Detect world-space axis-aligned bounding box overlaps using evaluated bounds (matrix_"
        "world and modifiers). This compares bounding boxes, NOT meshes/triangles (conservative; "
        "explained in the response). limit is exact and truncated is true only when more "
        "results exist; ignore_touching and tolerance are validated; read-only query.",
        DetectOverlapsParams,
    ),
    (
        "validate_symmetry",
        "Validate left/right object pairs using world-space evaluated bounds. Requires left_objects "
        "and right_objects to have the same length (errors otherwise). axis X/Y/Z selects the "
        "mirror plane X=0/Y=0/Z=0 and also checks the other two center axes and dimensions; the "
        "response documents axis and symmetry_plane. Read-only validation changes nothing.",
        ValidateSymmetryParams,
    ),
    (
        "check_scale_consistency",
        "Check world-space evaluated dimensions (parent transforms and modifiers included) of "
        "selected objects against optional min_dimensions/max_dimensions ranges in meters. "
        "Empty object lists, invalid vectors and min > max error; read-only validation changes "
        "nothing in the scene.",
        CheckScaleConsistencyParams,
    ),
    (
        "generate_quality_report",
        "Generate a read-only quality report; each include_* flag adds or removes its section "
        "(type_counts, materials, collections, quality). The objects list is respected in every "
        "section including collection object counts. Null flags use true; empty objects lists "
        "error; validation changes nothing in the scene.",
        GenerateQualityReportParams,
    ),
    (
        "suggest_model_improvements",
        "Run validate_scene_quality with all checks and return suggestions: each suggestion is "
        "either 'Detected issue <Type>: ...' tied to an actual detected problem or 'General: ...'. "
        "target_quality (draft/clean/production) genuinely changes general advice. Read-only "
        "query over all meshes or an explicit non-empty objects list; changes nothing.",
        SuggestModelImprovementsParams,
    ),
    (
        "polish_topology",
        "Validate ALL target mesh objects before touching any, then merge doubles by "
        "merge_distance (local meters) and optionally remove loose edges/vertices only when "
        "remove_loose_edges=true (false preserves loose vertices/edges). Preserves object "
        "transforms/origin/visual position, UVs, materials, vertex groups, modifiers, children, "
        "hidden state, shape keys and custom normals: topology cleanup is skipped and reported "
        "with warnings when shape keys or custom normals must be preserved. Adds/reuses a marked "
        "Weighted Normal modifier with keep_sharp; auto_smooth_angle in degrees marks sharp "
        "edges. Shared meshes report all other affected objects. Returns vertices and faces "
        "before/after; executor wraps the whole operation in one undo step.",
        PolishTopologyParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry: Any) -> Any:
    """Register quality validation tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
