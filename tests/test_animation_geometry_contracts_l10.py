"""Schema and description contract tests for lote 10 animation/geometry tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.animation import TOOLS as ANIM_TOOLS
from server.tools.animation import (
    ApplyAnimationPresetParams,
    BakeAnimationParams,
    BindMeshToArmatureParams,
    CreateCharacterSkeletonParams,
    CreatePathAnimationParams,
    CreateRotationAnimationParams,
    DeleteKeyframeParams,
    InsertKeyframeParams,
    ListKeyframesParams,
    PoseBoneParams,
    SetFPSParams,
    SetInterpolationParams,
)
from server.tools.geometry_nodes import TOOLS as GEO_TOOLS
from server.tools.geometry_nodes import (
    AddGeometryNodesModifierParams,
    ConnectNodesParams,
    CreateNodeParams,
    ListNodesParams,
    SetGeoNodeInputParams,
    SetNodeInputParams,
)

ANIM_NAMES = [
    "insert_keyframe",
    "delete_keyframe",
    "set_interpolation",
    "list_keyframes",
    "create_rotation_animation",
    "create_path_animation",
    "set_fps",
    "bake_animation",
    "create_character_skeleton",
    "bind_mesh_to_armature",
    "pose_bone",
    "apply_animation_preset",
]
GEO_NAMES = [
    "add_geometry_nodes_modifier",
    "create_node",
    "connect_nodes",
    "set_node_input",
    "set_geonode_input",
    "list_nodes",
]


def test_l10_descriptions_document_usage_units_and_behavior() -> None:
    all_tools = {**ANIM_TOOLS, **GEO_TOOLS}
    for name in ANIM_NAMES + GEO_NAMES:
        description = all_tools[name].description
        assert len(description) >= 80, name
    for name in ANIM_NAMES:
        description = all_tools[name].description.lower()
        assert "frame" in description, name
    for name in GEO_NAMES:
        description = all_tools[name].description.lower()
        assert "node" in description or "group" in description, name
    pose = all_tools["pose_bone"].description.lower()
    assert "degree" in pose and "radian" in pose, pose
    path = all_tools["create_path_animation"].description.lower()
    assert "curve" in path and "path_duration" in path and "constraint" in path, path
    preset = all_tools["apply_animation_preset"].description.lower()
    assert "action" in preset and "fake" in preset and "walk" in preset, preset
    assert "leg" in preset and "arm" in preset and "mesh" in preset, preset
    rotation = all_tools["create_rotation_animation"].description.lower()
    assert "quaternion" in rotation and "axis_angle" in rotation, rotation
    bake = all_tools["bake_animation"].description.lower()
    assert "object_names" in bake and "selected" in bake and "pose" in bake, bake
    assert "constraint" in bake and "parent" in bake and "step" in bake, bake
    fps = all_tools["set_fps"].description.lower()
    assert "duration" in fps and "fps_base" in fps and "frame" in fps, fps
    node_input = all_tools["set_node_input"].description.lower()
    assert "linked" in node_input and "warning" in node_input, node_input
    geo_input = all_tools["set_geonode_input"].description.lower()
    assert "modifier" in geo_input and "shared" in geo_input, geo_input
    connect = all_tools["connect_nodes"].description.lower()
    assert "index" in connect and "cycle" in connect and "incompatible" in connect, connect


def test_l10_field_descriptions_document_units_and_options() -> None:
    models = {
        "insert_keyframe": InsertKeyframeParams,
        "delete_keyframe": DeleteKeyframeParams,
        "set_interpolation": SetInterpolationParams,
        "list_keyframes": ListKeyframesParams,
        "create_rotation_animation": CreateRotationAnimationParams,
        "create_path_animation": CreatePathAnimationParams,
        "set_fps": SetFPSParams,
        "bake_animation": BakeAnimationParams,
        "create_character_skeleton": CreateCharacterSkeletonParams,
        "bind_mesh_to_armature": BindMeshToArmatureParams,
        "pose_bone": PoseBoneParams,
        "apply_animation_preset": ApplyAnimationPresetParams,
        "add_geometry_nodes_modifier": AddGeometryNodesModifierParams,
        "create_node": CreateNodeParams,
        "connect_nodes": ConnectNodesParams,
        "set_node_input": SetNodeInputParams,
        "set_geonode_input": SetGeoNodeInputParams,
        "list_nodes": ListNodesParams,
    }
    for name, model in models.items():
        for field_name, info in model.model_fields.items():
            assert info.description, f"{name}.{field_name}"
    text = {
        name: " ".join((v.description or "").lower() for v in m.model_fields.values())
        for name, m in models.items()
    }
    assert "degrees" in text["pose_bone"] and "radians" in text["pose_bone"]
    assert "path_duration" in text["create_path_animation"]
    assert "selected" in text["bake_animation"] and "pose" in text["bake_animation"]
    assert "object" in text["bake_animation"] and "step" in text["bake_animation"]
    assert "fake" in text["apply_animation_preset"] or "preserve" in text["apply_animation_preset"]
    rotation_text = text["create_rotation_animation"]
    assert "degrees" in rotation_text or "radians" in rotation_text
    assert "duration" in text["set_fps"] or "fps_base" in text["set_fps"]
    assert "name" in text["connect_nodes"] and "index" in text["connect_nodes"]
    assert "default" in text["create_node"] and "properties" in text["create_node"]
    assert "default" in text["add_geometry_nodes_modifier"]


def test_l10_schema_defaults_and_validation() -> None:
    insert = InsertKeyframeParams(object_name="Cube", data_path="location", frame=1)
    assert insert.index is None and insert.value is None
    delete = DeleteKeyframeParams(object_name="Cube", data_path="location")
    assert delete.frame is None and delete.index is None
    interp = SetInterpolationParams(object_name="Cube", interpolation="LINEAR")
    assert interp.data_path is None and interp.frame is None
    listed = ListKeyframesParams(object_name="Cube")
    assert listed.include_values is True
    rot = CreateRotationAnimationParams(object_name="Cube", start_frame=1, end_frame=30)
    assert rot.axis == "Z" and rot.revolutions == 1.0 and rot.interpolation == "LINEAR"
    with pytest.raises(ValidationError):
        CreateRotationAnimationParams(object_name="Cube", start_frame=10, end_frame=10)
    path = CreatePathAnimationParams(
        object_name="Cube", path_name="Path", start_frame=1, end_frame=30
    )
    assert path.follow_curve is True and path.use_fixed_location is False
    with pytest.raises(ValidationError):
        CreatePathAnimationParams(
            object_name="Cube", path_name="Path", start_frame=10, end_frame=5
        )
    fps = SetFPSParams(fps=24)
    assert fps.fps_base == 1.0
    with pytest.raises(ValidationError):
        SetFPSParams(fps=0)
    with pytest.raises(ValidationError):
        SetFPSParams(fps=24, fps_base=0)
    bake = BakeAnimationParams(start_frame=1, end_frame=10)
    assert bake.step == 1 and bake.visual_keying is True
    assert bake.clear_constraints is False and bake.clear_parents is False
    assert bake.bake_types == ["OBJECT"]
    with pytest.raises(ValidationError):
        BakeAnimationParams(start_frame=10, end_frame=1)
    with pytest.raises(ValidationError):
        BakeAnimationParams(start_frame=1, end_frame=10, step=0)
    with pytest.raises(ValidationError):
        BakeAnimationParams(start_frame=1, end_frame=10, object_names=[])
    skeleton = CreateCharacterSkeletonParams()
    assert skeleton.name == "Skeleton" and skeleton.skeleton_type == "HUMANOID"
    bind = BindMeshToArmatureParams(mesh_name="Mesh", armature_name="Arm")
    assert bind.mesh_name == "Mesh"
    pose = PoseBoneParams(armature_name="Arm", bone_name="Bone")
    assert pose.rotation is None and pose.location is None and pose.scale is None
    with pytest.raises(ValidationError):
        PoseBoneParams(armature_name="Arm", bone_name="Bone", rotation=[0, 0])
    preset = ApplyAnimationPresetParams(object_name="Cube")
    assert preset.preset_type == "BOUNCE" and preset.start_frame == 1
    assert preset.end_frame == 100 and preset.speed == 1.0 and preset.intensity == 1.0
    with pytest.raises(ValidationError):
        ApplyAnimationPresetParams(object_name="Cube", start_frame=10, end_frame=5)
    with pytest.raises(ValidationError):
        ApplyAnimationPresetParams(object_name="Cube", speed=0)

    add = AddGeometryNodesModifierParams(object_name="Cube")
    assert add.modifier_name == "Geometry Nodes" and add.create_default_io is True
    create = CreateNodeParams(object_name="Cube", node_type="GeometryNodeTransform")
    assert create.location == (0.0, 0.0) and create.properties == {}
    connect = ConnectNodesParams(
        object_name="Cube",
        from_node="A",
        from_socket="Geometry",
        to_node="B",
        to_socket=0,
    )
    assert connect.from_socket == "Geometry" and connect.to_socket == 0
    node_input = SetNodeInputParams(
        object_name="Cube", node_name="A", input_socket="Value", value=1.5
    )
    assert node_input.value == 1.5
    geo_input = SetGeoNodeInputParams(
        object_name="Cube", input_name="Value", value=True
    )
    assert geo_input.value is True
    list_params = ListNodesParams(object_name="Cube")
    assert list_params.include_links is True and list_params.include_socket_defaults is True
