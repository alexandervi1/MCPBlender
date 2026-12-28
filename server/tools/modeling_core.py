"""Universal modeling-core tools for free-form object creation and layout."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .common import ToolModel, build_tools, export_tools, register_toolset

Vector2 = tuple[float, float]
Vector3 = tuple[float, float, float]


class CreatePrimitiveParams(ToolModel):
    """Create a flexible primitive for arbitrary modeling tasks."""

    type: Literal[
        "cube",
        "box",
        "beveled_box",
        "plane",
        "cylinder",
        "cone",
        "sphere",
        "uv_sphere",
        "icosphere",
        "torus",
        "wedge",
        "capsule",
        "pipe",
        "column",
        "panel",
        "slab",
    ] = Field(..., description="Primitive type: cube, box, beveled_box, plane, cylinder, cone, sphere, uv_sphere, icosphere, torus, wedge, capsule, pipe, column, panel, or slab.")
    name: str | None = Field(None, min_length=1, description="Optional object name; defaults to the primitive type.")
    location: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="World-space XYZ location in meters (Blender units, Z up, X/Y/Z axes).",
    )
    rotation: Vector3 = Field(
        (0.0, 0.0, 0.0),
        description="Euler XYZ rotation in radians around X/Y/Z axes with Z up.",
    )
    size: Vector3 = Field(
        (1.0, 1.0, 1.0),
        description=(
            "XYZ bounding dimensions in meters (X/Y/Z axes, Z up); no component may be zero. "
            "For torus without radius/depth, world bounds match size exactly."
        ),
    )
    radius: float | None = Field(
        None,
        gt=0.0,
        description=(
            "Radius in meters for rounded/radial primitives; when provided, overrides radial "
            "size. For torus it is the outer X/Y radius."
        ),
    )
    depth: float | None = Field(
        None,
        gt=0.0,
        description=(
            "Depth/height override in meters along local Z; when provided, overrides size Z. "
            "For torus it is the full vertical tube diameter."
        ),
    )
    bevel: float = Field(
        0.0,
        ge=0.0,
        description="Optional bevel width in local meters for hard-surface primitives.",
    )
    segments: int = Field(
        24,
        ge=3,
        le=256,
        description="Segment count for radial primitives (affects topology).",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Custom semantic metadata attached to the created object.",
    )

    @field_validator("size")
    @classmethod
    def non_zero_size(cls, value: Vector3) -> Vector3:
        """Reject zero dimensions."""
        if any(component == 0 for component in value):
            raise ValueError("size components must be non-zero.")
        return value


class CreateCurvePathParams(ToolModel):
    """Create a curve path from points."""

    name: str = Field(..., min_length=1, description="New curve object name.")
    points: list[Vector3] = Field(
        ...,
        min_length=2,
        description="Polyline points in world-space meters (X/Y/Z axes, Z up); at least two points.",
    )
    bevel_depth: float = Field(
        0.0,
        ge=0.0,
        description="Curve bevel radius in meters (0 makes a flat path).",
    )
    cyclic: bool = Field(False, description="Close the polyline into a loop.")
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Custom semantic metadata attached to the curve object.",
    )


class CreatePipeAlongPathParams(ToolModel):
    """Create a pipe or tube following a polyline path."""

    name: str = Field(..., min_length=1, description="New pipe curve object name.")
    points: list[Vector3] = Field(
        ...,
        min_length=2,
        description="Polyline points in world-space meters (X/Y/Z axes, Z up); at least two points.",
    )
    radius: float = Field(..., gt=0.0, description="Pipe radius in meters.")
    fill_caps: bool = Field(True, description="Fill both open ends of the pipe.")
    material_name: str | None = Field(
        None,
        description="Existing material name to assign; missing materials return MaterialNotFound.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Custom semantic metadata attached to the pipe object.",
    )


class BooleanOperationParams(ToolModel):
    """Perform a Boolean operation between objects."""

    target: str = Field(..., min_length=1, description="Target mesh object that receives the result.")
    cutter: str = Field(..., min_length=1, description="Cutter mesh object used by the Boolean modifier.")
    operation: Literal["UNION", "DIFFERENCE", "INTERSECT"] = Field(
        "DIFFERENCE",
        description="Boolean operation to perform on the meshes.",
    )
    apply: bool = Field(True, description="Apply the Boolean modifier immediately (destructive).")
    keep_cutter: bool = Field(
        False,
        description="Keep the cutter object after applying; false removes it on success.",
    )
    modifier_name: str = Field(
        "MCP_Boolean",
        min_length=1,
        description="Name for the Boolean modifier when apply=false.",
    )


class BevelEdgesParams(ToolModel):
    """Add or apply a bevel modifier."""

    object_name: str = Field(..., min_length=1, description="Mesh object to bevel.")
    width: float = Field(..., gt=0.0, description="Bevel width in local object-space meters.")
    segments: int = Field(2, ge=1, le=64, description="Number of bevel segments.")
    affect: Literal["EDGES", "VERTICES"] = Field(
        "EDGES",
        description="Bevel selected edges or vertices.",
    )
    angle_limit: float | None = Field(
        None,
        ge=0.0,
        le=3.14159,
        description="Optional angle limit in radians; when omitted all edges are beveled.",
    )
    apply: bool = Field(False, description="Apply the bevel modifier (true) or leave it editable (false).")
    modifier_name: str = Field("MCP_Bevel", min_length=1, description="Name for the bevel modifier.")


class SetOriginParams(ToolModel):
    """Set object origin/pivot."""

    object_name: str = Field(..., min_length=1, description="Object whose origin will be changed.")
    mode: Literal["GEOMETRY", "CENTER_OF_MASS", "CURSOR", "WORLD_ORIGIN"] = Field(
        "GEOMETRY",
        description="Origin target in world space: bounds geometry center, center of mass, cursor, or world origin.",
    )
    location: Vector3 | None = Field(
        None,
        description="Temporary world-space XYZ cursor location in meters for mode CURSOR (X/Y/Z, Z up).",
    )


class BoundsParams(ToolModel):
    """Target objects for bounding-box queries."""

    objects: list[str] = Field(
        ...,
        min_length=1,
        description="Object names whose world-space bounding boxes are queried (meters, X/Y/Z, Z up).",
    )
    include_children: bool = Field(
        True,
        description="Include descendant objects in the combined world-space bounding box.",
    )


class SnapToGroundParams(ToolModel):
    """Move objects so their lowest bound sits on a ground height."""

    objects: list[str] = Field(
        ...,
        min_length=1,
        description="Object names to snap; transforms and bounds are evaluated in world space (meters, X/Y/Z, Z up).",
    )
    ground_z: float = Field(
        0.0,
        description="Target world-space ground height in meters on Z (X/Y/Z axes, Z up).",
    )
    use_origin: bool = Field(
        False,
        description="Snap the object origin to ground_z instead of its lowest bounding-box bound.",
    )


class AlignObjectsParams(ToolModel):
    """Align object bounds or origins along one axis."""

    objects: list[str] = Field(
        ...,
        min_length=2,
        description="Object names to align using global world-space bounds in meters (X/Y/Z axes, Z up).",
    )
    axis: Literal["X", "Y", "Z"] = Field("Z", description="World axis used for alignment.")
    mode: Literal["MIN", "CENTER", "MAX", "ORIGIN"] = Field(
        "MIN",
        description="Alignment reference: world bounds MIN, CENTER, MAX, or object ORIGIN.",
    )
    target: float | None = Field(
        None,
        description="Optional absolute world-space coordinate in meters on the chosen X/Y/Z axis; defaults to the first object.",
    )


class DistributeObjectsParams(ToolModel):
    """Distribute objects evenly between bounds on one axis."""

    objects: list[str] = Field(
        ...,
        min_length=2,
        description="Object names to distribute using global world-space coordinates in meters (X/Y/Z, Z up).",
    )
    axis: Literal["X", "Y", "Z"] = Field("X", description="World axis along which objects are distributed.")
    spacing: float | None = Field(
        None,
        gt=0.0,
        description="World-space gap in meters between adjacent bounding boxes when spacing mode is used.",
    )
    start: float | None = Field(
        None,
        description="World-space start coordinate in meters: first bounds min for spacing mode or first origin for range mode.",
    )
    end: float | None = Field(
        None,
        description="World-space end coordinate in meters for evenly distributed origin positions; not used with spacing.",
    )

    @model_validator(mode="after")
    def spacing_or_range(self) -> "DistributeObjectsParams":
        """Require spacing or a complete range and reject ignored end with spacing."""
        if self.spacing is None and (self.start is None or self.end is None):
            raise ValueError("Provide spacing or both start and end.")
        if self.spacing is not None and self.end is not None:
            raise ValueError("end cannot be combined with spacing; use start with spacing or start+end.")
        return self


class DuplicateAlongAxisParams(ToolModel):
    """Duplicate an object along an axis or vector."""

    object_name: str = Field(..., min_length=1, description="Source object to duplicate.")
    count: int = Field(..., ge=1, le=1000, description="Number of copies to create.")
    offset: Vector3 = Field(
        ...,
        description="World-space XYZ offset in meters between consecutive duplicates (X/Y/Z axes, Z up).",
    )
    name_prefix: str | None = Field(
        None,
        min_length=1,
        description="Optional prefix for copies; defaults to source name plus _001 numbering.",
    )
    linked: bool = Field(
        False,
        description="Share source mesh data between copies (true) or create independent data (false).",
    )


class CreateComponentGroupParams(ToolModel):
    """Create an empty parent and attach children as editable components."""

    name: str = Field(..., min_length=1, description="Name for the new EMPTY parent object.")
    children: list[str] = Field(
        default_factory=list,
        description="Child object names parented while preserving their world transforms (meters, X/Y/Z, Z up).",
    )
    collection: str | None = Field(
        None,
        min_length=1,
        description="Optional collection name for the group; omitted uses the active collection.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional semantic metadata attached to the group parent.",
    )


class SetObjectMetadataParams(ToolModel):
    """Attach semantic metadata to one or more objects."""

    objects: list[str] = Field(..., min_length=1, description="Object names that receive metadata.")
    metadata: dict[str, Any] = Field(
        ...,
        min_length=1,
        description="Non-empty key/value metadata dictionary to store on each object.",
    )
    namespace: str = Field(
        "mcp",
        min_length=1,
        description="Metadata namespace key prefix (for example mcp or custom).",
    )
    merge: bool = Field(
        True,
        description="Merge with existing metadata keys (true) or replace the namespace metadata (false).",
    )


class FindObjectsParams(ToolModel):
    """Find objects by name, type, material, metadata, or bounds."""

    name_contains: str | None = Field(None, description="Case-insensitive substring filter on object name.")
    object_type: str | None = Field(
        None,
        description="Blender object type filter such as MESH, CURVE, LIGHT, or EMPTY (case-insensitive).",
    )
    material_name: str | None = Field(None, description="Exact material name filter.")
    metadata: dict[str, Any] | None = Field(
        None,
        description="Metadata key/value filter matched against object metadata in namespace mcp.",
    )
    within_bounds: tuple[Vector3, Vector3] | None = Field(
        None,
        description="Inclusive world-space bounds (min, max) in meters on X/Y/Z axes with Z up; filters by object center.",
    )
    limit: int = Field(100, ge=1, le=1000, description="Maximum number of matching objects to return.")

    @model_validator(mode="after")
    def valid_filters(self) -> "FindObjectsParams":
        """Validate world-space bounds and non-empty string filters."""
        if self.name_contains is not None and not self.name_contains.strip():
            raise ValueError("name_contains must be non-empty when provided.")
        if self.material_name is not None and not self.material_name.strip():
            raise ValueError("material_name must be non-empty when provided.")
        if self.metadata is not None and not self.metadata:
            raise ValueError("metadata must be non-empty when provided.")
        if self.within_bounds is not None:
            low, high = self.within_bounds
            if any(low[index] > high[index] for index in range(3)):
                raise ValueError("within_bounds min must be <= max on every X/Y/Z axis.")
        return self


class ValidateModelParams(ToolModel):
    """Run basic scene/model quality checks."""

    objects: list[str] | None = Field(
        None,
        min_length=1,
        description="Mesh object names to validate; omit to check all mesh objects.",
    )
    check_overlaps: bool = Field(True, description="Report world-space bounding-box overlaps between objects.")
    check_floating: bool = Field(True, description="Report objects whose lowest world bound is above ground_z.")
    check_missing_materials: bool = Field(True, description="Report mesh objects without a material.")
    ground_z: float = Field(
        0.0,
        description="Ground height in world-space meters on Z (X/Y/Z axes, Z up) for floating checks.",
    )
    tolerance: float = Field(
        0.001,
        ge=0.0,
        description="Tolerance in meters for overlap and floating checks.",
    )


class SetupSubdivisionModelingParams(ToolModel):
    """Set up non-destructive subdivision modeling on a mesh."""

    object_name: str = Field(..., min_length=1, description="Mesh object name.")
    levels: int = Field(2, ge=0, le=6, description="Viewport subdivision levels for the editable modifier.")
    render_levels: int = Field(3, ge=0, le=6, description="Render subdivision levels for the editable modifier.")
    angle_limit: float = Field(
        40.0,
        ge=0.0,
        le=180.0,
        description="Angle threshold in degrees for sharp edge selection on the local mesh.",
    )
    crease_weight: float = Field(
        1.0,
        ge=0.0,
        le=1.0,
        description="Sharp edge crease weight (0 to 1).",
    )


class RemeshForSculptingParams(ToolModel):
    """Rebuild mesh as clean quads for sculpting."""

    object_name: str = Field(..., min_length=1, description="Mesh object name.")
    remesh_type: Literal["VOXEL", "QUADRIFLOW"] = Field(
        "VOXEL",
        description="Destructive remesh algorithm: VOXEL or QUADRIFLOW. The result is applied and not left as a modifier.",
    )
    voxel_size: float = Field(
        0.05,
        gt=0.0,
        description="Voxel size in local object-space meters (for VOXEL mode).",
    )
    target_faces: int = Field(
        3000,
        ge=10,
        le=1000000,
        description="Target face count (for QUADRIFLOW mode).",
    )
    use_symmetry: bool = Field(
        True,
        description="Enable mesh symmetry constraint (for QUADRIFLOW mode).",
    )
    preserve_sharp: bool = Field(
        True,
        description="Preserve sharp detailing (for QUADRIFLOW mode).",
    )


_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "create_primitive",
        "Create a configurable primitive (cube, box, plane, cylinder, cone, sphere, torus, wedge, capsule, pipe, panel, slab) "
        "with transform, optional bevel and metadata. Coordinates are world-space meters on X/Y/Z axes with Z up; "
        "rotations are radians and the mesh origin is centered on its local bounds. Torus matches size by default; "
        "explicit radius overrides radial dimensions (outer radius) and explicit depth overrides vertical size.",
        CreatePrimitiveParams,
    ),
    (
        "create_curve_path",
        "Create an editable polyline curve path from points for cables, roads, or guides. Points are world-space XYZ "
        "coordinates in meters (X/Y/Z axes, Z up), bevel_depth is a radius in meters, and cyclic closes the path.",
        CreateCurvePathParams,
    ),
    (
        "create_pipe_along_path",
        "Create a pipe or tube curve along a point path with radius, optional filled caps and material. Points use "
        "world-space meters on X/Y/Z axes with Z up; radius and bevel_depth are in meters and local origin is at world origin.",
        CreatePipeAlongPathParams,
    ),
    (
        "boolean_operation",
        "Run a Boolean UNION, DIFFERENCE, or INTERSECT between two mesh objects, optionally applying it and removing "
        "the cutter. Objects use local mesh space with transforms in world-space meters on X/Y/Z axes with Z up.",
        BooleanOperationParams,
    ),
    (
        "bevel_edges",
        "Add an editable Bevel modifier or apply a bevel to one mesh's selected edges/vertices. Width is in local "
        "object-space meters, angle_limit is radians, coordinates use X/Y/Z axes with Z up and the object transform is world-space.",
        BevelEdgesParams,
    ),
    (
        "set_origin",
        "Change an object's origin/pivot without moving visible geometry; modes target world-space bounds center, "
        "center of mass, cursor, or world origin in meters on X/Y/Z axes with Z up and isolate the target selection.",
        SetOriginParams,
    ),
    (
        "get_bounding_box",
        "Return world-space AABB bounds for one or more objects, optionally including children. Results are global "
        "coordinates in meters on X/Y/Z axes with Z up; this read-only query preserves mode and selection.",
        BoundsParams,
    ),
    (
        "snap_to_ground",
        "Snap one or more objects so their world-space lowest bounds or origins rest on ground_z. Positions are "
        "global meters on X/Y/Z axes with Z up; transforms are updated in world space while preserving rotation and scale.",
        SnapToGroundParams,
    ),
    (
        "align_objects",
        "Align two or more objects by world-space bounds MIN, CENTER, MAX or ORIGIN along one axis; target is a "
        "global coordinate in meters on X/Y/Z axes with Z up and parented children are handled in world space.",
        AlignObjectsParams,
    ),
    (
        "distribute_objects",
        "Distribute objects evenly along one axis using world-space bounding-box gaps (spacing) or origin positions "
        "from start to end. Distances are global meters on X/Y/Z axes with Z up.",
        DistributeObjectsParams,
    ),
    (
        "duplicate_along_axis",
        "Duplicate an object count times with a world-space offset in meters along X/Y/Z axes with Z up; copies "
        "preserve source transform, collections and parenting, with linked or independent mesh data.",
        DuplicateAlongAxisParams,
    ),
    (
        "create_component_group",
        "Create an EMPTY parent group and attach child objects while preserving their world transforms. Positions "
        "are global meters on X/Y/Z axes with Z up; the group can live in a named collection with metadata.",
        CreateComponentGroupParams,
    ),
    (
        "set_object_metadata",
        "Attach or replace JSON-like semantic metadata under a namespace on objects for later find_objects/validate "
        "queries. Metadata is unitless and object transforms remain in world-space meters on X/Y/Z axes with Z up.",
        SetObjectMetadataParams,
    ),
    (
        "find_objects",
        "Find objects by name substring, type, material, metadata, or center within world bounds. Bounds are global "
        "meters on X/Y/Z axes with Z up; this read-only query preserves mode, selection and active object.",
        FindObjectsParams,
    ),
    (
        "validate_model",
        "Check mesh objects for world-space bounds overlap, floating above ground_z, and missing materials. "
        "Distances use global meters on X/Y/Z axes with Z up; the read-only report preserves mode and selection.",
        ValidateModelParams,
    ),
    (
        "setup_subdivision_modeling",
        "Set up an editable non-destructive Subdivision Surface modifier on a mesh and crease sharp edges. "
        "Angle_limit is degrees, crease weight is unitless, coordinates are local meters on X/Y/Z axes with Z up, "
        "and the object's world transform is preserved without applying the modifier.",
        SetupSubdivisionModelingParams,
    ),
    (
        "remesh_for_sculpting",
        "Destructively remesh one mesh with VOXEL or QUADRIFLOW and leave the applied result editable for sculpting "
        "(no modifier retained). Voxel_size uses local object-space meters, target_faces is a count, axes are X/Y/Z "
        "with Z up, and object transforms remain world-space meters.",
        RemeshForSculptingParams,
    ),
]

TOOLS = build_tools(_SPECS)
export_tools(globals(), TOOLS)


def register_tools(registry: Any) -> Any:
    """Register universal modeling-core tools."""
    return register_toolset(registry, TOOLS)


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
