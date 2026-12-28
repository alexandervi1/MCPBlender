"""Schema and description contract tests for lote 2 object tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.objects import (
    TOOLS,
    ApplyTransformParams,
    CreateObjectParams,
    DeleteObjectParams,
    DuplicateObjectParams,
    GetObjectInfoParams,
    JoinObjectsParams,
    MoveObjectParams,
    ParentObjectParams,
    RenameObjectParams,
    RotateObjectParams,
    ScaleObjectParams,
    SelectObjectParams,
    SeparateObjectParams,
    SetObjectVisibilityParams,
)

LOTE2_TOOLS = [
    "create_object",
    "delete_object",
    "duplicate_object",
    "move_object",
    "rotate_object",
    "scale_object",
    "rename_object",
    "list_objects",
    "get_object_info",
    "select_object",
    "join_objects",
    "separate_object",
    "set_object_visibility",
    "parent_object",
    "apply_transform",
]


def test_lote2_tool_descriptions_document_usage_units_and_axes() -> None:
    for name in LOTE2_TOOLS:
        description = TOOLS[name].description
        lowered = description.lower()
        assert len(description) >= 60, f"{name} description is too terse"
        assert "meters" in lowered, name
        assert "radians" in lowered, name
        assert "x/y/z" in lowered, name
        assert "z up" in lowered, name


def test_lote2_spatial_field_descriptions_document_units() -> None:
    fields = CreateObjectParams.model_fields
    assert "meters" in str(fields["location"].description).lower()
    assert "radians" in str(fields["rotation"].description).lower()
    assert "x/y/z" in str(fields["rotation"].description).lower()
    move_fields = MoveObjectParams.model_fields
    assert "meters" in str(move_fields["location"].description).lower()
    assert "meters" in str(move_fields["offset"].description).lower()
    rotate_fields = RotateObjectParams.model_fields
    assert "radians" in str(rotate_fields["rotation"].description).lower()
    assert "euler" in str(rotate_fields["mode"].description).lower()
    assert "quaternion" in str(rotate_fields["mode"].description).lower()


def test_rotate_object_schema_contracts() -> None:
    params = RotateObjectParams(name="Cube", rotation=(0.0, 0.0, 0.0))
    assert params.mode == "euler"
    assert params.relative is False
    with pytest.raises(ValidationError):
        RotateObjectParams(name="Cube", rotation=(0.0, 0.0, 0.0), mode="quaternion")
    with pytest.raises(ValidationError):
        RotateObjectParams(name="Cube", rotation=(0.0, 0.0, 0.0, 0.0), mode="euler")
    with pytest.raises(ValidationError):
        RotateObjectParams(name="Cube", rotation=(0.0, 0.0, 0.0, 0.0), mode="quaternion")
    accepted = RotateObjectParams(
        name="Cube", rotation=(0.707, 0.0, 0.707, 0.0), mode="QUATERNION"
    )
    assert accepted.mode == "QUATERNION"


def test_lote2_schema_defaults_and_validation() -> None:
    created = CreateObjectParams(object_type="cube")
    assert created.location == (0.0, 0.0, 0.0)
    assert created.rotation == (0.0, 0.0, 0.0)
    assert created.scale == (1.0, 1.0, 1.0)
    with pytest.raises(ValidationError):
        CreateObjectParams(object_type="cube", scale=(1.0, 0.0, 1.0))
    deleted = DeleteObjectParams()
    assert deleted.name is None and deleted.names is None and deleted.selected is False
    duplicated = DuplicateObjectParams(name="Cube")
    assert duplicated.offset == (0.0, 0.0, 0.0) and duplicated.new_name is None
    moved = MoveObjectParams(name="Cube")
    assert moved.location is None and moved.offset is None and moved.relative is False
    scaled = ScaleObjectParams(name="Cube", scale=(1.0, 2.0, 3.0))
    assert scaled.relative is False
    with pytest.raises(ValidationError):
        RenameObjectParams(name="Cube", new_name="")
    selected = SelectObjectParams(name="Cube")
    assert selected.selected is True and selected.active is False
    with pytest.raises(ValidationError):
        JoinObjectsParams(names=["OnlyOne"])
    with pytest.raises(ValidationError):
        SeparateObjectParams(name="Cube", method="invalid")
    visibility = SetObjectVisibilityParams(name="Cube")
    assert visibility.viewport is None and visibility.render is None
    parent = ParentObjectParams(child="Child")
    assert parent.parent is None and parent.keep_transform is True
    applied = ApplyTransformParams(name="Cube")
    assert applied.location is False and applied.rotation is False and applied.scale is True
    assert GetObjectInfoParams(name="Cube").name == "Cube"
