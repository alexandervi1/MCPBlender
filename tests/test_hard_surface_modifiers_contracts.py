"""Schema and description contract tests for lote 5 hard-surface/modifier tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.hard_surface_modeling import TOOLS as HS_TOOLS
from server.tools.hard_surface_modeling import (
    CapsuleSegmentParams,
    PanelSeamParams,
    RingJointParams,
    RoundedBoxParams,
    ScrewArrayParams,
    SlotCutParams,
    SupportLoopsParams,
    TaperedCylinderParams,
    VentGrilleParams,
    WeightedNormalsParams,
)
from server.tools.modeling_core import CreatePrimitiveParams
from server.tools.modifiers import TOOLS as MOD_TOOLS
from server.tools.modifiers import (
    AddModifierParams,
    ApplyDisplacementMapParams,
    ApplyModifierParams,
    ListModifiersParams,
    ReorderModifierParams,
    SetModifierPropertyParams,
)

LOTE5_TOOLS = [
    "create_rounded_box",
    "create_tapered_cylinder",
    "create_capsule_segment",
    "create_panel_seam",
    "create_ring_joint",
    "create_slot_cut",
    "add_screw_array",
    "add_vent_grille",
    "apply_weighted_normals",
    "add_support_loops",
    "add_modifier",
    "set_modifier_property",
    "apply_modifier",
    "remove_modifier",
    "list_modifiers",
    "reorder_modifier",
    "apply_displacement_map",
]


def test_lote5_descriptions_document_usage_units_axes_and_space() -> None:
    all_tools = {**HS_TOOLS, **MOD_TOOLS}
    for name in LOTE5_TOOLS:
        description = all_tools[name].description
        lowered = description.lower()
        assert len(description) >= 80, f"{name} description is too terse"
        assert "meter" in lowered, name
        assert "x/y/z" in lowered, name
        assert "z up" in lowered, name
        assert any(term in lowered for term in ("world", "global", "local")), name
    slot = all_tools["create_slot_cut"].description.lower()
    assert "boolean" in slot and "cut" in slot and "cutter" in slot
    supports = all_tools["add_support_loops"].description.lower()
    assert "bevel" in supports and "support" in supports
    weighted = all_tools["apply_weighted_normals"].description.lower()
    assert "weighted" in weighted and "modifier" in weighted
    apply_mod = all_tools["apply_modifier"].description.lower()
    assert "shape key" in apply_mod and "warning" in apply_mod
    list_mod = all_tools["list_modifiers"].description.lower()
    assert "properties" in list_mod and "read-only" in list_mod
    disp = all_tools["apply_displacement_map"].description.lower()
    assert "displace" in disp and "uv" in disp and "image" in disp


def test_lote5_field_descriptions_document_units_and_options() -> None:
    prim = CreatePrimitiveParams.model_fields
    assert "torus" in str(prim["radius"].description).lower()
    assert "torus" in str(prim["depth"].description).lower()
    rounded = RoundedBoxParams.model_fields
    assert "meter" in str(rounded["location"].description).lower()
    assert "meter" in str(rounded["size"].description).lower()
    assert "local" in str(rounded["segments"].description).lower()
    tapered = TaperedCylinderParams.model_fields
    assert "meter" in str(tapered["radius_bottom"].description).lower()
    assert "meter" in str(tapered["depth"].description).lower()
    capsule = CapsuleSegmentParams.model_fields
    assert "x/y/z" in str(capsule["axis"].description).lower()
    seam = PanelSeamParams.model_fields
    assert "width" in str(seam["seam_width"].description).lower()
    assert "meter" in str(seam["seam_width"].description).lower()
    slot = SlotCutParams.model_fields
    assert "cutter" in str(slot["keep_cutter"].description).lower()
    screw = ScrewArrayParams.model_fields
    assert "meter" in str(screw["points"].description).lower()
    vent = VentGrilleParams.model_fields
    assert "meter" in str(vent["spacing"].description).lower()
    assert "x/y/z" in str(vent["axis"].description).lower()
    weighted = WeightedNormalsParams.model_fields
    assert "weight" in str(weighted["weight"].description).lower()
    support = SupportLoopsParams.model_fields
    assert "local" in str(support["width"].description).lower()
    add_mod = AddModifierParams.model_fields
    assert "property" in str(add_mod["properties"].description).lower()
    apply_mod = ApplyModifierParams.model_fields
    assert "shape key" in str(apply_mod["as_shapekey"].description).lower()
    assert "keep" in str(apply_mod["keep_modifier"].description).lower()
    listed = ListModifiersParams.model_fields
    assert "propert" in str(listed["include_properties"].description).lower()
    reorder = ReorderModifierParams.model_fields
    assert "index" in str(reorder["index"].description).lower()
    disp = ApplyDisplacementMapParams.model_fields
    assert "image" in str(disp["image_path"].description).lower()
    assert "uv" in str(disp["uv_map"].description).lower()


def test_lote5_schema_defaults_and_validation() -> None:
    rounded = RoundedBoxParams(name="RBox")
    assert rounded.location == (0.0, 0.0, 0.0)
    assert rounded.size == (1.0, 1.0, 1.0)
    assert rounded.bevel == 0.05 and rounded.segments == 3
    assert rounded.material_name is None and rounded.metadata == {}
    with pytest.raises(ValidationError):
        RoundedBoxParams(name="RBox", size=(0.0, 1.0, 1.0))
    with pytest.raises(ValidationError):
        RoundedBoxParams(name="RBox", segments=0)

    tapered = TaperedCylinderParams(name="Taper", radius_bottom=1.0, radius_top=0.0, depth=2.0)
    assert tapered.vertices == 48 and tapered.bevel == 0.0 and tapered.material_name is None
    with pytest.raises(ValidationError):
        TaperedCylinderParams(name="Taper", radius_bottom=0.0, radius_top=1.0, depth=2.0)
    with pytest.raises(ValidationError):
        TaperedCylinderParams(name="Taper", radius_bottom=1.0, radius_top=1.0, depth=0.0)

    capsule = CapsuleSegmentParams(name="Cap", radius=0.2, length=1.0)
    assert capsule.axis == "Z" and capsule.location == (0.0, 0.0, 0.0)
    with pytest.raises(ValidationError):
        CapsuleSegmentParams(name="Cap", radius=0.0, length=1.0)

    seam = PanelSeamParams(name="Seam", location=(0, 0, 0), size=(1, 0.02, 0.05))
    assert seam.seam_width == 0.02 and seam.target_name is None
    with pytest.raises(ValidationError):
        PanelSeamParams(name="Seam", location=(0, 0, 0), size=(0, 0.02, 0.05))
    with pytest.raises(ValidationError):
        PanelSeamParams(name="Seam", location=(0, 0, 0), size=(1, 0.02, 0.05), seam_width=0)

    ring = RingJointParams(name="Ring", location=(0, 0, 0), major_radius=1.0, minor_radius=0.2)
    assert ring.orientation == (0.0, 0.0, 0.0) and ring.material_name is None
    with pytest.raises(ValidationError):
        RingJointParams(name="Ring", location=(0, 0, 0), major_radius=0.0, minor_radius=0.2)

    slot = SlotCutParams(target="Cube", location=(0, 0, 0), size=(0.5, 0.5, 2.0))
    assert slot.name == "Slot_Cutter" and slot.apply is True and slot.keep_cutter is False
    with pytest.raises(ValidationError):
        SlotCutParams(target="Cube", location=(0, 0, 0), size=(0.5, 0.0, 2.0))

    screws = ScrewArrayParams(points=[(0, 0, 0)])
    assert screws.name_prefix == "Screw" and screws.radius == 0.08 and screws.depth == 0.035
    with pytest.raises(ValidationError):
        ScrewArrayParams(points=[])

    vent = VentGrilleParams(
        name="Vent", location=(0, 0, 0), slat_count=2, slat_size=(1, 0.1, 0.1), spacing=0.2
    )
    assert vent.axis == "X" and vent.material_name is None
    with pytest.raises(ValidationError):
        VentGrilleParams(
            name="Vent", location=(0, 0, 0), slat_count=2, slat_size=(0, 0.1, 0.1), spacing=0.2
        )
    with pytest.raises(ValidationError):
        VentGrilleParams(
            name="Vent", location=(0, 0, 0), slat_count=2, slat_size=(1, 0.1, 0.1), spacing=0
        )

    weighted = WeightedNormalsParams(objects=["Cube"])
    assert weighted.keep_sharp is True and weighted.weight == 50
    with pytest.raises(ValidationError):
        WeightedNormalsParams(objects=["Cube"], weight=0)
    with pytest.raises(ValidationError):
        WeightedNormalsParams(objects=[])

    support = SupportLoopsParams(object_name="Cube", width=0.05)
    assert support.segments == 1 and support.apply is False
    with pytest.raises(ValidationError):
        SupportLoopsParams(object_name="Cube", width=0.0)

    add = AddModifierParams(object_name="Cube", modifier_type="BEVEL")
    assert add.name is None and add.properties == {}
    with pytest.raises(ValidationError):
        AddModifierParams(object_name="Cube", modifier_type="")

    set_mod = SetModifierPropertyParams(
        object_name="Cube", modifier_name="Bevel", property_name="width", value=0.1
    )
    assert set_mod.value == 0.1

    apply_mod = ApplyModifierParams(object_name="Cube", modifier_name="Bevel")
    assert apply_mod.as_shapekey is False and apply_mod.keep_modifier is False

    listed = ListModifiersParams(object_name="Cube")
    assert listed.include_properties is True

    with pytest.raises(ValidationError):
        ReorderModifierParams(object_name="Cube", modifier_name="Bevel", direction="INDEX")
    with pytest.raises(ValidationError):
        ReorderModifierParams(
            object_name="Cube", modifier_name="Bevel", direction="UP", index=1
        )

    disp = ApplyDisplacementMapParams(object_name="Disp")
    assert disp.texture_type == "CLOUDS"
    assert disp.strength == 0.5 and disp.mid_level == 0.5
    assert disp.image_path is None and disp.uv_map is None
    assert (
        ApplyDisplacementMapParams(object_name="Disp", texture_type="IMAGE").texture_type
        == "IMAGE"
    )
    with pytest.raises(ValidationError):
        ApplyDisplacementMapParams(object_name="Disp", texture_type="NOT_A_TEXTURE")
