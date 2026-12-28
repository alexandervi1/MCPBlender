"""Schema and description contract tests for lote 6 material tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.materials import (
    TOOLS,
    AddTextureParams,
    AssignMaterialParams,
    CreateEmissionMaterialParams,
    CreateGlassMaterialParams,
    CreateMaterialParams,
    EnableNodesParams,
    GetMaterialInfoParams,
    ListMaterialsParams,
    SetMaterialColorParams,
    SetMaterialPropertyParams,
    SetupAdvancedPBRMaterialParams,
    SetupPBRMaterialParams,
)

LOTE6_TOOLS = [
    "create_material",
    "assign_material",
    "list_materials",
    "delete_material",
    "set_material_color",
    "set_material_property",
    "create_emission_material",
    "create_glass_material",
    "add_texture",
    "setup_pbr_material",
    "setup_advanced_pbr_material",
    "enable_nodes",
    "get_material_info",
]


def test_lote6_descriptions_document_use_colors_and_differences() -> None:
    for name in LOTE6_TOOLS:
        description = TOOLS[name].description
        lowered = description.lower()
        assert len(description) >= 80, f"{name} description is too terse"
        assert "material" in lowered, name
    create = TOOLS["create_material"].description.lower()
    assert "principled" in create and "hex" in create and "linear" in create
    setup_pbr = TOOLS["setup_pbr_material"].description.lower()
    assert "map" in setup_pbr and "normal map" in setup_pbr
    assert "srgb" in setup_pbr and "non-color" in setup_pbr
    advanced = TOOLS["setup_advanced_pbr_material"].description.lower()
    assert "triplanar" in advanced and "box" in advanced and "mapping" in advanced
    emission = TOOLS["create_emission_material"].description.lower()
    assert "emission color" in emission and "emission strength" in emission
    glass = TOOLS["create_glass_material"].description.lower()
    assert "transmission weight" in glass and "ior" in glass
    texture = TOOLS["add_texture"].description.lower()
    assert "image" in texture and "srgb" in texture and "non-color" in texture
    assert "normal map" in texture
    color = TOOLS["set_material_color"].description.lower()
    assert "hex" in color and "rgba" in color and "linear" in color
    listed = TOOLS["list_materials"].description.lower()
    assert "nodes" in listed and "unused" in listed
    enable = TOOLS["enable_nodes"].description.lower()
    assert "reset_tree" in enable and "user" in enable
    info = TOOLS["get_material_info"].description.lower()
    assert "link" in info and "user" in info
    assign = TOOLS["assign_material"].description.lower()
    assert "face" in assign and "shared" in assign
    delete = TOOLS["delete_material"].description.lower()
    assert "used" in delete and "object" in delete and "warning" in delete


def test_lote6_field_descriptions_document_formats_ranges_and_options() -> None:
    create = CreateMaterialParams.model_fields
    assert "hex" in str(create["base_color"].description).lower()
    assert "linear" in str(create["base_color"].description).lower()
    assert "range" in str(create["metallic"].description).lower() or "0" in str(
        create["metallic"].description
    )
    assert "use_nodes" in str(create["use_nodes"].description).lower() or "node" in str(
        create["use_nodes"].description
    ).lower()
    assign = AssignMaterialParams.model_fields
    assert "face" in str(assign["face_indices"].description).lower()
    assert "shared" in str(assign["face_indices"].description).lower()
    listed = ListMaterialsParams.model_fields
    assert "node" in str(listed["include_nodes"].description).lower()
    assert "unused" in str(listed["include_unused"].description).lower()
    set_color = SetMaterialColorParams.model_fields
    assert "hex" in str(set_color["color"].description).lower()
    assert "linear" in str(set_color["color"].description).lower()
    assert "duplicate" in str(set_color["duplicate_if_shared"].description).lower()
    set_prop = SetMaterialPropertyParams.model_fields
    assert "socket" in str(set_prop["property_name"].description).lower()
    assert "node" in str(set_prop["node_name"].description).lower()
    emission = CreateEmissionMaterialParams.model_fields
    assert "emission" in str(emission["color"].description).lower()
    glass = CreateGlassMaterialParams.model_fields
    assert "ior" in str(glass["ior"].description).lower()
    assert "transmission" in str(glass["transmission"].description).lower()
    texture = AddTextureParams.model_fields
    assert "srgb" in str(texture["colorspace"].description).lower()
    assert "non-color" in str(texture["colorspace"].description).lower()
    assert "socket" in str(texture["socket"].description).lower()
    pbr = SetupPBRMaterialParams.model_fields
    assert "srgb" in str(pbr["diffuse_map"].description).lower()
    assert "non-color" in str(pbr["normal_map"].description).lower()
    assert "normal map" in str(pbr["normal_map"].description).lower()
    adv = SetupAdvancedPBRMaterialParams.model_fields
    assert "triplanar" in str(adv["blend"].description).lower() or "box" in str(
        adv["blend"].description
    ).lower()
    enable = EnableNodesParams.model_fields
    assert "user" in str(enable["reset_tree"].description).lower()
    info = GetMaterialInfoParams.model_fields
    assert "link" in str(info["include_node_links"].description).lower()
    assert "user" in str(info["include_users"].description).lower()


def test_lote6_schema_defaults_and_validation() -> None:
    create = CreateMaterialParams(material_name="Mat")
    assert create.base_color == "#ffffff"
    assert create.metallic == 0.0 and create.roughness == 0.5
    assert create.specular == 0.5 and create.alpha == 1.0 and create.use_nodes is True
    assert CreateMaterialParams(material_name="M", base_color="#f0a").base_color == "#f0a"
    assert CreateMaterialParams(material_name="M", base_color=(0.1, 0.2, 0.3)).base_color == (
        0.1,
        0.2,
        0.3,
    )
    with pytest.raises(ValidationError):
        CreateMaterialParams(material_name="M", base_color="#12")
    with pytest.raises(ValidationError):
        CreateMaterialParams(material_name="M", base_color=(1.2, 0.0, 0.0))
    with pytest.raises(ValidationError):
        CreateMaterialParams(material_name="M", metallic=1.5)

    listed = ListMaterialsParams()
    assert listed.include_nodes is False and listed.include_unused is True
    assert ListMaterialsParams(include_nodes=True, include_unused=False).include_unused is False

    color = SetMaterialColorParams(material_name="M", color=(0.2, 0.4, 0.8))
    assert color.duplicate_if_shared is False and color.object_name is None
    with pytest.raises(ValidationError):
        SetMaterialColorParams(material_name="M", color=(0.2, 0.4, 0.8), duplicate_if_shared=True)

    texture = AddTextureParams(material_name="M", image_path="map.png")
    assert texture.socket == "Base Color" and texture.colorspace == "sRGB"
    assert texture.node_name is None and texture.uv_map is None
    with pytest.raises(ValidationError):
        AddTextureParams(material_name="M", image_path="map.png", colorspace="Wrong")

    pbr = SetupPBRMaterialParams(material_name="M", diffuse_map="a.png")
    assert pbr.normal_strength == 1.0 and pbr.displacement_scale == 0.1
    with pytest.raises(ValidationError):
        SetupPBRMaterialParams(material_name="M")

    adv = SetupAdvancedPBRMaterialParams(material_name="M", diffuse_map="a.png")
    assert adv.scale == (1.0, 1.0, 1.0) and adv.rotation == (0.0, 0.0, 0.0)
    assert adv.translation == (0.0, 0.0, 0.0) and adv.blend == 0.2
    assert adv.metallic == 0.0 and adv.roughness == 0.5 and adv.normal_strength == 1.0
    assert adv.color_tint is None

    enable = EnableNodesParams(material_name="M")
    assert enable.enable is True and enable.reset_tree is False
    info = GetMaterialInfoParams(material_name="M")
    assert info.include_node_links is True and info.include_users is True

    emission = CreateEmissionMaterialParams(material_name="E")
    assert emission.color == "#ffffff" and emission.strength == 1.0
    glass = CreateGlassMaterialParams(material_name="G")
    assert glass.color == "#ffffff" and glass.ior == 1.45
    assert glass.roughness == 0.0 and glass.transmission == 1.0
    with pytest.raises(ValidationError):
        CreateGlassMaterialParams(material_name="G", ior=1.0)

    prop = SetMaterialPropertyParams(
        material_name="M", property_name="Roughness", value=0.25
    )
    assert prop.node_name is None
