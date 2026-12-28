"""Schema and description contract tests for lote 3 mesh tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.objects import (
    TOOLS,
    BevelParams,
    BridgeEdgeLoopsParams,
    EditModeParams,
    ExtrudeParams,
    InsetFacesParams,
    KnifeCutParams,
    LoopCutParams,
    MergeVerticesParams,
    RecalculateNormalsParams,
    SelectMeshElementsParams,
    SetVertexPositionParams,
    SubdivideParams,
)

LOTE3_TOOLS = [
    "enter_edit_mode",
    "exit_edit_mode",
    "select_mesh_elements",
    "extrude",
    "loop_cut",
    "bevel",
    "subdivide",
    "merge_vertices",
    "set_vertex_position",
    "knife_cut",
    "inset_faces",
    "bridge_edge_loops",
    "flip_normals",
    "recalculate_normals",
]


def test_lote3_descriptions_document_usage_units_and_local_space() -> None:
    for name in LOTE3_TOOLS:
        description = TOOLS[name].description
        lowered = description.lower()
        assert len(description) >= 80, f"{name} description is too terse"
        assert "meters" in lowered, name
        assert "x/y/z" in lowered, name
        assert "z up" in lowered, name
        assert "local" in lowered, name
    knife = TOOLS["knife_cut"].description.lower()
    assert "limited" in knife or "not supported" in knife
    assert any(
        term in knife
        for term in ("loop_cut", "subdivide", "bisect_plane", "execute_python")
    )


def test_lote3_field_descriptions_document_local_mesh_space() -> None:
    extrude_fields = ExtrudeParams.model_fields
    assert "local" in str(extrude_fields["axis"].description).lower()
    assert "local" in str(extrude_fields["distance"].description).lower()
    assert "meters" in str(extrude_fields["distance"].description).lower()
    loop_fields = LoopCutParams.model_fields
    assert "edge" in str(loop_fields["edge_index"].description).lower()
    assert "local" in str(loop_fields["edge_index"].description).lower()
    assert "slide" in str(loop_fields["slide"].description).lower()
    bevel_fields = BevelParams.model_fields
    assert "local" in str(bevel_fields["width"].description).lower()
    assert "meters" in str(bevel_fields["width"].description).lower()
    merge_fields = MergeVerticesParams.model_fields
    assert "local" in str(merge_fields["distance"].description).lower()
    position_fields = SetVertexPositionParams.model_fields
    assert "local" in str(position_fields["position"].description).lower()
    assert "meters" in str(position_fields["position"].description).lower()
    knife_fields = KnifeCutParams.model_fields
    assert "local" in str(knife_fields["points"].description).lower()
    inset_fields = InsetFacesParams.model_fields
    assert "local" in str(inset_fields["thickness"].description).lower()
    assert "local" in str(inset_fields["depth"].description).lower()
    bridge_fields = BridgeEdgeLoopsParams.model_fields
    assert "edge" in str(bridge_fields["loop_a"].description).lower()
    assert "local" in str(bridge_fields["loop_a"].description).lower()
    recalc_fields = RecalculateNormalsParams.model_fields
    assert "outside" in str(recalc_fields["outside"].description).lower()
    subs_fields = SubdivideParams.model_fields
    assert "cut" in str(subs_fields["cuts"].description).lower()
    select_fields = SelectMeshElementsParams.model_fields
    assert "index" in str(select_fields["indices"].description).lower()


def test_select_mesh_elements_optional_element_type() -> None:
    for mode in ("all", "none"):
        params = SelectMeshElementsParams(name="Cube", mode=mode)
        assert params.element_type is None
    with pytest.raises(ValidationError):
        SelectMeshElementsParams(name="Cube", mode="indices", indices=[0])
    with pytest.raises(ValidationError):
        SelectMeshElementsParams(name="Cube", mode="invert")


def test_lote3_schema_defaults_and_validation() -> None:
    enter = EditModeParams()
    assert enter.name is None
    selected = SelectMeshElementsParams(name="Cube", element_type="face", indices=[0])
    assert selected.mode == "indices"
    with pytest.raises(ValidationError):
        SelectMeshElementsParams(name="Cube", element_type="face", mode="indices", indices=[])
    with pytest.raises(ValidationError):
        SelectMeshElementsParams(
            name="Cube", element_type="face", mode="indices", indices=[-1]
        )
    extrude = ExtrudeParams(name="Cube")
    assert extrude.axis is None and extrude.distance == 1.0
    with pytest.raises(ValidationError):
        ExtrudeParams(name="Cube", axis=(0.0, 0.0, 0.0))
    loop = LoopCutParams(name="Cube", edge_index=0)
    assert loop.cuts == 1 and loop.slide == 0.0
    with pytest.raises(ValidationError):
        LoopCutParams(name="Cube", edge_index=-1)
    with pytest.raises(ValidationError):
        LoopCutParams(name="Cube", edge_index=0, cuts=0)
    with pytest.raises(ValidationError):
        LoopCutParams(name="Cube", edge_index=0, slide=2.0)
    bevel = BevelParams(name="Cube", width=0.1)
    assert bevel.segments == 1 and bevel.affect == "edges"
    with pytest.raises(ValidationError):
        BevelParams(name="Cube", width=0.0)
    with pytest.raises(ValidationError):
        BevelParams(name="Cube", width=0.1, segments=0)
    with pytest.raises(ValidationError):
        BevelParams(name="Cube", width=0.1, affect="faces")
    subdivide = SubdivideParams(name="Cube")
    assert subdivide.cuts == 1
    with pytest.raises(ValidationError):
        SubdivideParams(name="Cube", cuts=0)
    with pytest.raises(ValidationError):
        MergeVerticesParams(name="Cube", method="by_distance")
    with pytest.raises(ValidationError):
        MergeVerticesParams(name="Cube", method="by_distance", distance=-0.1)
    with pytest.raises(ValidationError):
        MergeVerticesParams(name="Cube", method="center", distance=0.1)
    center = MergeVerticesParams(name="Cube", method="center")
    assert center.distance is None
    with pytest.raises(ValidationError):
        SetVertexPositionParams(name="Cube", index=-1, position=(0.0, 0.0, 0.0))
    with pytest.raises(ValidationError):
        KnifeCutParams(name="Cube", points=[(0.0, 0.0, 0.0)])
    inset = InsetFacesParams(name="Cube", thickness=0.1)
    assert inset.depth == 0.0
    with pytest.raises(ValidationError):
        InsetFacesParams(name="Cube", thickness=0.0)
    with pytest.raises(ValidationError):
        BridgeEdgeLoopsParams(name="Cube", loop_a=[], loop_b=[1])
    with pytest.raises(ValidationError):
        BridgeEdgeLoopsParams(name="Cube", loop_a=[0, 1], loop_b=[1, 2])
    recalculate = RecalculateNormalsParams(name="Cube")
    assert recalculate.outside is True
