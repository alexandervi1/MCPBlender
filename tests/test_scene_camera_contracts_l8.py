"""Schema and description contract tests for lote 8 scene and camera tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.camera import TOOLS as CAM_TOOLS
from server.tools.camera import (
    CameraConstraintParams,
    CameraPropertyParams,
    CreateCameraParams,
    PointCameraAtParams,
)
from server.tools.material_pro import TOOLS as MP_TOOLS
from server.tools.scene import TOOLS as SCENE_TOOLS
from server.tools.scene import (
    ClearSceneParams,
    CreateCollectionParams,
    GetSceneInfoParams,
    ListCollectionsParams,
    MoveToCollectionParams,
    SetFrameParams,
    SetFrameRangeParams,
    SetScenePropertyParams,
    SetUnitSystemParams,
    SetWorldColorParams,
)

SCENE_TOOL_NAMES = ["get_scene_info", "set_scene_property", "set_unit_system", "set_frame",
                    "set_frame_range", "clear_scene", "list_collections", "create_collection",
                    "move_to_collection", "set_world_color"]
CAMERA_TOOL_NAMES = ["create_camera", "set_active_camera", "set_camera_property",
                     "point_camera_at", "camera_from_view", "add_camera_constraint"]


def test_lote8_descriptions_document_usage_units_axes_and_options() -> None:
    all_tools = {**SCENE_TOOLS, **CAM_TOOLS}
    for name in SCENE_TOOL_NAMES + CAMERA_TOOL_NAMES:
        desc = all_tools[name].description.lower()
        assert len(all_tools[name].description) >= 80, name
        assert any(term in desc for term in ("scene", "camera", "collection", "world")), name
    clear = all_tools["clear_scene"].description.lower()
    for term in ("delete", "undo", "keep_types", "hidden", "other scene"):
        assert term in clear, term
    units = all_tools["set_unit_system"].description.lower()
    for term in ("display", "scale", "length_unit", "meters"):
        assert term in units, term
    collections = all_tools["list_collections"].description.lower()
    assert "recursive" in collections and "read-only" in collections
    world = all_tools["set_world_color"].description.lower()
    for term in ("color", "hdri", "strength", "user node"):
        assert term in world, term
    create_cam = all_tools["create_camera"].description.lower()
    for term in ("persp", "ortho", "pano", "mm", "meters", "radians", "x/y/z"):
        assert term in create_cam, term
    point = all_tools["point_camera_at"].description.lower()
    for term in ("world", "track_axis", "up_axis", "parent", "same position", "meters"):
        assert term in point, term
    view = all_tools["camera_from_view"].description.lower()
    assert "background" in view and "viewport" in view
    constraint = all_tools["add_camera_constraint"].description.lower()
    for term in ("track_to", "follow_path", "copy_rotation", "influence", "target", "options"):
        assert term in constraint, term
    procedural = MP_TOOLS["create_procedural_material"].description.lower()
    for term in ("noise", "marble", "brushed_metal", "concrete", "plastic", "anisotropic"):
        assert term in procedural, term


def test_lote8_field_descriptions_document_units_and_validation() -> None:
    scene_models = {
        "set_scene_property": SetScenePropertyParams,
        "set_unit_system": SetUnitSystemParams,
        "set_frame": SetFrameParams,
        "set_frame_range": SetFrameRangeParams,
        "clear_scene": ClearSceneParams,
        "list_collections": ListCollectionsParams,
        "create_collection": CreateCollectionParams,
        "move_to_collection": MoveToCollectionParams,
        "set_world_color": SetWorldColorParams,
    }
    for model in scene_models.values():
        for field_name, info in model.model_fields.items():
            assert info.description, f"{model.__name__}.{field_name}"
    scene_desc = {k: " ".join((v.model_fields[f].description or "").lower() for f in v.model_fields)
                  for k, v in scene_models.items()}
    assert "nested" in scene_desc["set_scene_property"]
    assert "display" in scene_desc["set_unit_system"]
    assert "preview" in scene_desc["set_frame_range"]
    assert "hidden" in scene_desc["clear_scene"] and "undo" in scene_desc["clear_scene"]
    assert "recursive" in scene_desc["list_collections"]
    assert "parent" in scene_desc["create_collection"]
    assert "unlink" in scene_desc["move_to_collection"]
    assert "hdri" in scene_desc["set_world_color"]
    cam_fields = (
        CreateCameraParams.model_fields,
        CameraPropertyParams.model_fields,
        PointCameraAtParams.model_fields,
        CameraConstraintParams.model_fields,
    )
    for fields in cam_fields:
        for field_name, info in fields.items():
            assert info.description, field_name
    create_text = " ".join(str(CreateCameraParams.model_fields[f].description).lower()
                           for f in CreateCameraParams.model_fields)
    assert "millimeters" in create_text and "radians" in create_text and "meters" in create_text
    point_text = " ".join(str(PointCameraAtParams.model_fields[f].description).lower()
                          for f in PointCameraAtParams.model_fields)
    assert "meters" in point_text and "world" in point_text and "axis" in point_text
    cons_text = " ".join(str(CameraConstraintParams.model_fields[f].description).lower()
                         for f in CameraConstraintParams.model_fields)
    assert "influence" in cons_text and "option" in cons_text


def test_no_legacy_functions_remain_in_handlers() -> None:
    from pathlib import Path

    source = Path("blender_addon/handlers.py").read_text(encoding="utf-8")
    assert "_legacy_" not in source


def test_lote8_schema_defaults_and_validation() -> None:
    info = GetSceneInfoParams()
    assert info.include_collections is True and info.include_render_settings is True
    unit = SetUnitSystemParams(system="METRIC")
    assert unit.scale == 1.0 and unit.length_unit is None
    with pytest.raises(ValidationError):
        SetUnitSystemParams(system="METRIC", scale=0.0)
    frame = SetFrameParams(current=0)
    assert frame.current == 0
    with pytest.raises(ValidationError):
        SetFrameParams()
    with pytest.raises(ValidationError):
        SetFrameParams(start=10, end=5)
    with pytest.raises(ValidationError):
        SetFrameParams(current=-1)
    rng = SetFrameRangeParams(start=1, end=100, preview_start=10, preview_end=20)
    assert rng.preview_start == 10
    with pytest.raises(ValidationError):
        SetFrameRangeParams(start=10, end=5)
    with pytest.raises(ValidationError):
        SetFrameRangeParams(start=1, end=100, preview_start=20, preview_end=10)
    with pytest.raises(ValidationError):
        SetFrameRangeParams(start=-1, end=10)
    clear = ClearSceneParams()
    assert clear.keep_types == [] and clear.include_collections is False
    listed = ListCollectionsParams()
    assert listed.recursive is True and listed.include_objects is True
    coll = CreateCollectionParams(name="Props")
    assert coll.parent is None
    move = MoveToCollectionParams(object_names=["Cube"], collection_name="Props")
    assert move.unlink_from_others is True and move.create_if_missing is True
    world = SetWorldColorParams(color="#808080")
    assert world.strength == 1.0 and world.hdri_path is None
    with pytest.raises(ValidationError):
        SetWorldColorParams()
    with pytest.raises(ValidationError):
        SetWorldColorParams(color="not-a-color")
    with pytest.raises(ValidationError):
        SetWorldColorParams(color="#ffffff", strength=-1.0)
    cam = CreateCameraParams()
    assert cam.camera_type == "PERSP"
    assert cam.location == (0.0, -5.0, 3.0)
    assert cam.rotation == (1.109319, 0.0, 0.0)
    assert cam.focal_length is None and cam.ortho_scale is None
    with pytest.raises(ValidationError):
        CreateCameraParams(camera_type="PERSP", focal_length=0.0)
    with pytest.raises(ValidationError):
        CreateCameraParams(camera_type="ORTHO", ortho_scale=0.0)
    point = PointCameraAtParams(name="Cam", target_location=(1.0, 2.0, 3.0))
    assert point.track_axis == "TRACK_NEGATIVE_Z" and point.up_axis == "UP_Y"
    with pytest.raises(ValidationError):
        PointCameraAtParams(name="Cam")
    with pytest.raises(ValidationError):
        PointCameraAtParams(name="Cam", target_object="Cube", target_location=(1.0, 2.0, 3.0))
    con = CameraConstraintParams(name="Cam", constraint_type="TRACK_TO", target_name="Cube")
    assert con.influence == 1.0 and con.options == {}
    with pytest.raises(ValidationError):
        CameraConstraintParams(name="Cam", constraint_type="TRACK_TO", target_name="Cube",
                               influence=1.5)
