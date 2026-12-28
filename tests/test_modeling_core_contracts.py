"""Schema and description contract tests for lote 4 modeling tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.asset_pipeline import TOOLS as ASSET_TOOLS
from server.tools.asset_pipeline import CreateLowpolyAssetParams
from server.tools.modeling_core import (
    TOOLS,
    AlignObjectsParams,
    BevelEdgesParams,
    BooleanOperationParams,
    BoundsParams,
    CreateComponentGroupParams,
    CreateCurvePathParams,
    CreatePipeAlongPathParams,
    CreatePrimitiveParams,
    DistributeObjectsParams,
    DuplicateAlongAxisParams,
    FindObjectsParams,
    RemeshForSculptingParams,
    SetObjectMetadataParams,
    SetOriginParams,
    SetupSubdivisionModelingParams,
    SnapToGroundParams,
    ValidateModelParams,
)

LOTE4_TOOLS = [
    "create_primitive",
    "create_curve_path",
    "create_pipe_along_path",
    "boolean_operation",
    "bevel_edges",
    "set_origin",
    "get_bounding_box",
    "snap_to_ground",
    "align_objects",
    "distribute_objects",
    "duplicate_along_axis",
    "create_component_group",
    "set_object_metadata",
    "find_objects",
    "validate_model",
    "setup_subdivision_modeling",
    "remesh_for_sculpting",
    "create_lowpoly_asset",
]


def test_lote4_descriptions_document_usage_units_axes_and_space() -> None:
    all_tools = {**TOOLS, **ASSET_TOOLS}
    for name in LOTE4_TOOLS:
        description = all_tools[name].description
        lowered = description.lower()
        assert len(description) >= 80, f"{name} description is too terse"
        assert "meter" in lowered, name
        assert "x/y/z" in lowered, name
        assert "z up" in lowered, name
        assert any(term in lowered for term in ("world", "global", "local")), name
    setup = TOOLS["setup_subdivision_modeling"].description.lower()
    assert "editable" in setup or "non-destructive" in setup
    remesh = TOOLS["remesh_for_sculpting"].description.lower()
    assert "destructive" in remesh or "applied" in remesh


def test_lote4_field_descriptions_document_units_and_options() -> None:
    primitive = CreatePrimitiveParams.model_fields
    assert "meter" in str(primitive["location"].description).lower()
    assert "radian" in str(primitive["rotation"].description).lower()
    assert "x/y/z" in str(primitive["size"].description).lower()
    curve = CreateCurvePathParams.model_fields
    assert "point" in str(curve["points"].description).lower()
    assert "meter" in str(curve["points"].description).lower()
    pipe = CreatePipeAlongPathParams.model_fields
    assert "meter" in str(pipe["radius"].description).lower()
    boolean = BooleanOperationParams.model_fields
    assert "cutter" in str(boolean["keep_cutter"].description).lower()
    bevel = BevelEdgesParams.model_fields
    assert "meter" in str(bevel["width"].description).lower()
    assert "radian" in str(bevel["angle_limit"].description).lower()
    origin = SetOriginParams.model_fields
    assert "world" in str(origin["mode"].description).lower()
    bounds = BoundsParams.model_fields
    assert "world" in str(bounds["objects"].description).lower()
    snap = SnapToGroundParams.model_fields
    assert "world" in str(snap["ground_z"].description).lower()
    align = AlignObjectsParams.model_fields
    assert "world" in str(align["target"].description).lower()
    distribute = DistributeObjectsParams.model_fields
    assert "world" in str(distribute["spacing"].description).lower()
    duplicate = DuplicateAlongAxisParams.model_fields
    assert "world" in str(duplicate["offset"].description).lower()
    group = CreateComponentGroupParams.model_fields
    assert "world" in str(group["children"].description).lower()
    meta = SetObjectMetadataParams.model_fields
    assert "namespace" in str(meta["namespace"].description).lower()
    find = FindObjectsParams.model_fields
    assert "world" in str(find["within_bounds"].description).lower()
    validate = ValidateModelParams.model_fields
    assert "meter" in str(validate["tolerance"].description).lower()
    setup_fields = SetupSubdivisionModelingParams.model_fields
    assert "modifier" in str(TOOLS["setup_subdivision_modeling"].description).lower()
    assert "degree" in str(setup_fields["angle_limit"].description).lower()
    remesh_fields = RemeshForSculptingParams.model_fields
    assert "voxel" in str(remesh_fields["voxel_size"].description).lower()
    assert "destructive" in str(TOOLS["remesh_for_sculpting"].description).lower()
    asset = CreateLowpolyAssetParams.model_fields
    assert "asset" in str(asset["asset_type"].description).lower()
    assert "scale" in str(asset["scale"].description).lower()


def test_lote4_schema_defaults_and_validation() -> None:
    primitive = CreatePrimitiveParams(type="cube")
    assert primitive.location == (0.0, 0.0, 0.0)
    assert primitive.rotation == (0.0, 0.0, 0.0)
    assert primitive.size == (1.0, 1.0, 1.0)
    assert primitive.bevel == 0.0 and primitive.segments == 24
    assert primitive.radius is None and primitive.depth is None
    with pytest.raises(ValidationError):
        CreatePrimitiveParams(type="cube", size=(0.0, 1.0, 1.0))

    curve = CreateCurvePathParams(name="Path", points=[(0, 0, 0), (1, 0, 0)])
    assert curve.bevel_depth == 0.0 and curve.cyclic is False
    with pytest.raises(ValidationError):
        CreateCurvePathParams(name="Path", points=[(0, 0, 0)])

    pipe = CreatePipeAlongPathParams(name="Pipe", points=[(0, 0, 0), (0, 0, 1)], radius=0.1)
    assert pipe.fill_caps is True and pipe.material_name is None
    with pytest.raises(ValidationError):
        CreatePipeAlongPathParams(name="Pipe", points=[(0, 0, 0), (0, 0, 1)], radius=0)

    boolean = BooleanOperationParams(target="A", cutter="B")
    assert boolean.operation == "DIFFERENCE"
    assert boolean.apply is True and boolean.keep_cutter is False
    assert boolean.modifier_name == "MCP_Boolean"

    bevel = BevelEdgesParams(object_name="Cube", width=0.05)
    assert bevel.segments == 2 and bevel.affect == "EDGES"
    assert bevel.apply is False and bevel.angle_limit is None
    with pytest.raises(ValidationError):
        BevelEdgesParams(object_name="Cube", width=0)

    origin = SetOriginParams(object_name="Cube")
    assert origin.mode == "GEOMETRY" and origin.location is None

    bounds = BoundsParams(objects=["Cube"])
    assert bounds.include_children is True
    with pytest.raises(ValidationError):
        BoundsParams(objects=[])

    snap = SnapToGroundParams(objects=["Cube"])
    assert snap.ground_z == 0.0 and snap.use_origin is False

    align = AlignObjectsParams(objects=["A", "B"])
    assert align.axis == "Z" and align.mode == "MIN" and align.target is None
    with pytest.raises(ValidationError):
        AlignObjectsParams(objects=["A"])

    distribute = DistributeObjectsParams(objects=["A", "B"], spacing=0.5)
    assert distribute.axis == "X"
    with pytest.raises(ValidationError):
        DistributeObjectsParams(objects=["A", "B"])
    with pytest.raises(ValidationError):
        DistributeObjectsParams(objects=["A", "B"], spacing=0)

    duplicate = DuplicateAlongAxisParams(object_name="Cube", count=2, offset=(1, 0, 0))
    assert duplicate.linked is False and duplicate.name_prefix is None
    with pytest.raises(ValidationError):
        DuplicateAlongAxisParams(object_name="Cube", count=0, offset=(1, 0, 0))

    group = CreateComponentGroupParams(name="Group")
    assert group.children == [] and group.collection is None and group.metadata == {}

    metadata = SetObjectMetadataParams(objects=["Cube"], metadata={"role": "test"})
    assert metadata.namespace == "mcp" and metadata.merge is True
    with pytest.raises(ValidationError):
        SetObjectMetadataParams(objects=["Cube"], metadata={})

    find = FindObjectsParams()
    assert find.limit == 100 and find.name_contains is None and find.within_bounds is None
    with pytest.raises(ValidationError):
        FindObjectsParams(limit=0)

    validate = ValidateModelParams()
    assert validate.objects is None
    assert validate.check_overlaps is True
    assert validate.check_floating is True
    assert validate.check_missing_materials is True
    assert validate.tolerance == 0.001
    with pytest.raises(ValidationError):
        ValidateModelParams(tolerance=-1)

    setup = SetupSubdivisionModelingParams(object_name="Cube")
    assert setup.levels == 2 and setup.render_levels == 3
    assert setup.angle_limit == 40.0 and setup.crease_weight == 1.0
    with pytest.raises(ValidationError):
        SetupSubdivisionModelingParams(object_name="Cube", levels=7)

    remesh = RemeshForSculptingParams(object_name="Cube")
    assert remesh.remesh_type == "VOXEL" and remesh.voxel_size == 0.05
    assert remesh.target_faces == 3000
    assert remesh.use_symmetry is True and remesh.preserve_sharp is True
    with pytest.raises(ValidationError):
        RemeshForSculptingParams(object_name="Cube", voxel_size=0)

    asset = CreateLowpolyAssetParams()
    assert asset.asset_type == "cargo_ship" and asset.name == "CargoShip"
    assert asset.collection is None and asset.scale == 1.0
    assert asset.quality_target == "clean"
    assert asset.container_rows == 2 and asset.container_tiers == 2
    assert asset.include_crane is True and asset.include_metadata is True
    assert asset.replace_existing is True
    with pytest.raises(ValidationError):
        CreateLowpolyAssetParams(scale=0)
    with pytest.raises(ValidationError):
        CreateLowpolyAssetParams(asset_type="unknown")
