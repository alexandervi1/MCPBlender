"""Schema and description contract tests for lote 7 material_pro/uv tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.material_pro import TOOLS as MP_TOOLS
from server.tools.material_pro import (
    AssignMaterialByNameParams,
    DecalParams,
    EdgeWearParams,
    MaterialVariationParams,
    OutlineParams,
    PBRMaterialParams,
    ProceduralMaterialParams,
    ToonMaterialParams,
)
from server.tools.uv import TOOLS as UV_TOOLS
from server.tools.uv import (
    ExportUVLayoutParams,
    PackUVsParams,
    ScaleUVsParams,
    SelectUVIslandParams,
    UnwrapUVParams,
)

MATERIAL_TOOLS = [
    "create_pbr_material",
    "create_toon_material",
    "create_procedural_material",
    "add_edge_wear",
    "assign_material_by_name",
    "create_decal",
    "add_outline_modifier",
    "apply_material_variation",
]
UV_TOOLS_NAMES = [
    "unwrap_uv",
    "pack_uvs",
    "scale_uvs",
    "select_uv_island",
    "export_uv_layout",
]


def test_lote7_descriptions_document_usage_units_and_differences() -> None:
    all_tools = {**MP_TOOLS, **UV_TOOLS}
    for name in MATERIAL_TOOLS:
        description = all_tools[name].description.lower()
        assert len(all_tools[name].description) >= 80, name
        assert "material" in description, name
    pbr = all_tools["create_pbr_material"].description.lower()
    for term in ("texture_paths", "emission", "displacement", "alpha", "srgb", "non-color"):
        assert term in pbr, term
    assert "create_material" in pbr or "setup_pbr_material" in pbr
    toon = all_tools["create_toon_material"].description.lower()
    for term in ("toon", "levels", "shadow_color", "color ramp", "pbr"):
        assert term in toon, term
    procedural = all_tools["create_procedural_material"].description.lower()
    for term in ("pattern", "strength", "scale", "noise", "marble", "brushed_metal"):
        assert term in procedural, term
    assert "concrete" in procedural and "plastic" in procedural
    wear = all_tools["add_edge_wear"].description.lower()
    for term in ("edge wear", "principled", "amount", "color", "repeat"):
        assert term in wear, term
    assign = all_tools["assign_material_by_name"].description.lower()
    for term in ("multiple objects", "slot", "shared", "assign_material"):
        assert term in assign, term
    decal = all_tools["create_decal"].description.lower()
    for term in ("decal", "image_path", "text", "target_object", "orientation", "meters"):
        assert term in decal, term
    outline = all_tools["add_outline_modifier"].description.lower()
    for term in ("solidify", "flip normals", "edge_color", "thickness", "main material"):
        assert term in outline, term
    variation = all_tools["apply_material_variation"].description.lower()
    for term in ("hue_shift", "roughness_jitter", "variation_prefix", "original"):
        assert term in variation, term
    for name in UV_TOOLS_NAMES:
        description = all_tools[name].description.lower()
        assert len(all_tools[name].description) >= 80, name
        assert "uv" in description, name
    unwrap = all_tools["unwrap_uv"].description.lower()
    for term in (
        "smart",
        "angle_based",
        "conformal",
        "cube",
        "cylinder",
        "sphere",
        "selected_only",
    ):
        assert term in unwrap, term
    pack = all_tools["pack_uvs"].description.lower()
    for term in ("0..1", "margin", "rotate", "scale"):
        assert term in pack, term
    scale_uv = all_tools["scale_uvs"].description.lower()
    for term in ("pivot", "uv_map", "scale"):
        assert term in scale_uv, term
    island = all_tools["select_uv_island"].description.lower()
    for term in ("face_index", "island_index", "extend", "selection"):
        assert term in island, term
    export = all_tools["export_uv_layout"].description.lower()
    for term in ("svg", "eps", "png", "uv_map", "background", "gpu"):
        assert term in export, term


def test_lote7_field_descriptions_document_units_and_options() -> None:
    pbr = PBRMaterialParams.model_fields
    assert "texture_paths" in pbr
    paths_desc = str(pbr["texture_paths"].description).lower()
    for term in ("emission", "displacement", "alpha", "base_color", "normal"):
        assert term in paths_desc, term
    toon = ToonMaterialParams.model_fields
    assert "level" in str(toon["levels"].description).lower()
    assert "shadow" in str(toon["shadow_color"].description).lower()
    procedural = ProceduralMaterialParams.model_fields
    pattern_desc = str(procedural["pattern"].description).lower()
    for term in ("noise", "marble", "brushed_metal", "concrete", "plastic"):
        assert term in pattern_desc, term
    assert "strength" in str(procedural["strength"].description).lower()
    assert "scale" in str(procedural["scale"].description).lower()
    wear = EdgeWearParams.model_fields
    assert "amount" in str(wear["amount"].description).lower()
    assert "color" in str(wear["color"].description).lower()
    variation = MaterialVariationParams.model_fields
    assert "hue" in str(variation["hue_shift"].description).lower()
    assert "roughness" in str(variation["roughness_jitter"].description).lower()
    decal = DecalParams.model_fields
    for field_name in ("image_path", "text", "target_object", "size", "color"):
        assert str(decal[field_name].description) != "None"
    outline = OutlineParams.model_fields
    for field_name in ("thickness", "edge_color"):
        assert str(outline[field_name].description) != "None"
    unwrap = UnwrapUVParams.model_fields
    assert "smart" in str(unwrap["method"].description).lower()
    assert "selected" in str(unwrap["selected_only"].description).lower()
    pack = PackUVsParams.model_fields
    for field_name in ("margin", "rotate", "scale"):
        assert str(pack[field_name].description) != "None"
    scale_uv = ScaleUVsParams.model_fields
    assert "scale" in str(scale_uv["scale"].description).lower()
    assert "pivot" in str(scale_uv["pivot"].description).lower()
    island = SelectUVIslandParams.model_fields
    for field_name in ("face_index", "island_index", "extend"):
        assert str(island[field_name].description) != "None"
    export = ExportUVLayoutParams.model_fields
    for field_name in ("output_path", "size", "opacity", "mode", "modified", "uv_map"):
        assert str(export[field_name].description) != "None"


def test_lote7_schema_defaults_and_validation() -> None:
    pbr = PBRMaterialParams(name="PBR")
    assert pbr.base_color == "#ffffff"
    assert pbr.metallic == 0.0 and pbr.roughness == 0.5
    assert pbr.specular == 0.5 and pbr.alpha == 1.0
    assert pbr.normal_strength == 1.0 and pbr.texture_paths == {}
    with pytest.raises(ValidationError):
        PBRMaterialParams(name="PBR", metallic=1.5)
    with pytest.raises(ValidationError):
        ToonMaterialParams(name="Toon", base_color="#fff000", levels=1)
    toon = ToonMaterialParams(name="Toon", base_color="#ff0000")
    assert toon.levels == 3 and toon.roughness == 0.55 and toon.shadow_color is None
    with pytest.raises(ValidationError):
        ToonMaterialParams(name="Toon", base_color="red")
    procedural = ProceduralMaterialParams(name="Proc", base_color="#ffffff")
    assert procedural.secondary_color == "#222222"
    assert procedural.pattern == "noise" and procedural.scale == 18.0
    assert procedural.strength == 0.25
    with pytest.raises(ValidationError):
        ProceduralMaterialParams(name="Proc", base_color="#ffffff", pattern="unknown")
    wear = EdgeWearParams(material_name="M")
    assert wear.amount == 0.2 and wear.color == "#d8d0b8"
    with pytest.raises(ValidationError):
        EdgeWearParams(material_name="M", amount=1.5)
    assert MaterialVariationParams(objects=["A"], source_material="M").roughness_jitter == 0.05
    with pytest.raises(ValidationError):
        MaterialVariationParams(objects=[], source_material="M")
    decal = DecalParams(name="Decal")
    assert decal.location == (0.0, 0.0, 0.0) and decal.size == (1.0, 0.35)
    assert decal.image_path is None and decal.text is None and decal.target_object is None
    outline = OutlineParams(objects=["A"])
    assert outline.thickness == 0.025 and outline.edge_color == "#000000"
    with pytest.raises(ValidationError):
        OutlineParams(objects=["A"], thickness=0)
    with pytest.raises(ValidationError):
        DecalParams(name="Decal", color="#12")
    unwrap = UnwrapUVParams(object_name="Cube")
    assert unwrap.uv_map is None and unwrap.method == "SMART"
    assert unwrap.angle_limit == 66.0 and unwrap.island_margin == 0.03
    assert unwrap.area_weight == 0.0 and unwrap.correct_aspect is True
    assert unwrap.selected_only is False
    with pytest.raises(ValidationError):
        UnwrapUVParams(object_name="Cube", angle_limit=95)
    pack = PackUVsParams(object_name="Cube")
    assert pack.margin == 0.03 and pack.rotate is True and pack.scale is True
    with pytest.raises(ValidationError):
        ScaleUVsParams(object_name="Cube", scale=(0.0, 1.0))
    scale_uv = ScaleUVsParams(object_name="Cube", scale=(2.0, 0.5))
    assert scale_uv.pivot == (0.5, 0.5)
    with pytest.raises(ValidationError):
        SelectUVIslandParams(object_name="Cube")
    island = SelectUVIslandParams(object_name="Cube", face_index=0, extend=True)
    assert island.extend is True
    export = ExportUVLayoutParams(object_name="Cube", output_path="out.png")
    assert export.size == (2048, 2048) and export.opacity == 0.25
    assert export.mode == "PNG" and export.modified is False
    with pytest.raises(ValidationError):
        ExportUVLayoutParams(object_name="Cube", output_path="out.png", size=(0, 10))
    with pytest.raises(ValidationError):
        AssignMaterialByNameParams(objects=[], material_name="M")
