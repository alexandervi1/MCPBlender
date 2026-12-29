"""Schema and description contract tests for lote 12 IO tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.io import TOOLS as IO_TOOLS
from server.tools.io import (
    BlendLibraryParams,
    ExportFileParams,
    ImportFileParams,
    ImportImageAsPlaneParams,
)
from server.tools.reference_modeling import RenderOrthographicViewParams

MODELS = [
    ImportFileParams,
    ExportFileParams,
    ImportImageAsPlaneParams,
    BlendLibraryParams,
]


def test_l12_io_descriptions_document_units_axes_and_contracts() -> None:
    """Each IO tool description explains scope, units, axes and link/append differences."""
    text = {
        name: f"{spec.description} {spec.input_schema}".lower()
        for name, spec in IO_TOOLS.items()
    }
    for name, spec in IO_TOOLS.items():
        assert len(spec.description) >= 120, f"{name} description too short"
    for token in ("available", "options", "collection", "rollback", "selected", "world", "meters"):
        assert token in text["import_file"], f"import_file missing {token}"
    for token in (
        "selected_only", "apply_modifiers", "triangulate", "folder", "atomic",
        "glb", "gltf", "frame", "selection", "available",
    ):
        assert token in text["export_file"], f"export_file missing {token}"
    for token in (
        "aspect", "alpha", "principled", "shadeless", "emission", "addons",
        "preferences", "selection",
    ):
        assert token in text["import_image_as_plane"], f"image plane missing {token}"
    for token in (
        "link", "library", "available", "instance_collections", "collections",
        "repeat", "selection",
    ):
        assert token in text["link_blend_file"], f"link missing {token}"
    for token in (
        "append", "link", "copies", "library", "available", "instance_collections",
        "names", "selection",
    ):
        assert token in text["append_blend_file"], f"append missing {token}"


def test_l12_io_field_descriptions_and_schema_values() -> None:
    """Fields carry units/axes/options and defaults/null behavior match the contract."""
    for model in MODELS:
        for field_name, info in model.model_fields.items():
            assert info.description, f"{model.__name__}.{field_name} missing description"

    import_fields = ImportFileParams.model_fields
    assert "existing" in import_fields["file_path"].description.lower()
    assert "extension" in import_fields["file_path"].description.lower()
    assert "available" in import_fields["file_format"].description.lower()
    assert "marked" in import_fields["collection_name"].description.lower()
    assert "filepath" in import_fields["options"].description.lower()

    defaults = ImportFileParams(file_path="scene.obj")
    assert defaults.file_format == "AUTO"
    assert defaults.collection_name is None
    assert defaults.options is None
    null_import = ImportFileParams(file_path="scene.obj", file_format=None, options=None)
    assert null_import.file_format is None and null_import.options is None
    with pytest.raises(ValidationError):
        ImportFileParams(file_path="scene.dxf", file_format="DXF")
    assert ImportFileParams(file_path="curves.svg", file_format="SVG").file_format == "SVG"

    export_fields = ExportFileParams.model_fields
    assert "atomic" in export_fields["file_path"].description.lower()
    assert "glb" in export_fields["file_format"].description.lower()
    assert "gltf" in export_fields["file_format"].description.lower()
    assert "selected" in export_fields["selected_only"].description.lower()
    assert "modifiers" in export_fields["apply_modifiers"].description.lower()
    assert "triangulate" in export_fields["triangulate"].description.lower()
    assert "selected_only" in export_fields["options"].description.lower()

    export = ExportFileParams(file_path="scene.glb")
    assert export.file_format == "AUTO" and export.selected_only is False
    assert export.apply_modifiers is True and export.triangulate is False
    assert export.options is None
    null_export = ExportFileParams(
        file_path="scene.glb", selected_only=None, apply_modifiers=None,
        triangulate=None, options=None,
    )
    assert null_export.selected_only is None and null_export.apply_modifiers is None
    with pytest.raises(ValidationError):
        ExportFileParams(file_path="scene.svg", file_format="SVG")
    with pytest.raises(ValidationError):
        ExportFileParams(file_path="scene.dxf", file_format="DXF")

    image_fields = ImportImageAsPlaneParams.model_fields
    assert "corrupt" in image_fields["image_path"].description.lower()
    assert "user" in image_fields["name"].description.lower()
    assert "world" in image_fields["location"].description.lower()
    assert "radians" in image_fields["rotation"].description.lower()
    assert "aspect" in image_fields["size"].description.lower()
    assert "alpha" in image_fields["use_alpha"].description.lower()
    assert "preferences" in image_fields["shader"].description.lower()

    image = ImportImageAsPlaneParams(image_path="image.png")
    assert image.location == (0.0, 0.0, 0.0)
    assert image.rotation == (0.0, 0.0, 0.0)
    assert image.size == 1.0 and image.use_alpha is True and image.shader == "PRINCIPLED"
    null_image = ImportImageAsPlaneParams(
        image_path="image.png", name=None, location=None, rotation=None,
        size=None, use_alpha=None, shader=None,
    )
    assert null_image.location is None and null_image.shader is None
    with pytest.raises(ValidationError):
        ImportImageAsPlaneParams(image_path="image.png", size=0.0)
    with pytest.raises(ValidationError):
        ImportImageAsPlaneParams(image_path="image.png", shader="BAD")

    blend_fields = BlendLibraryParams.model_fields
    assert ".blend" in blend_fields["blend_path"].description.lower()
    assert "available" in blend_fields["data_type"].description.lower()
    assert "empty" in blend_fields["names"].description.lower()
    assert "user" in blend_fields["collection_name"].description.lower()
    assert "instance" in blend_fields["instance_collections"].description.lower()

    blend = BlendLibraryParams(blend_path="lib.blend", data_type="objects", names=["Cube"])
    assert blend.collection_name is None and blend.instance_collections is False
    null_blend = BlendLibraryParams(
        blend_path="lib.blend", data_type="collections", names=["Col"],
        collection_name=None, instance_collections=None,
    )
    assert null_blend.instance_collections is None
    with pytest.raises(ValidationError):
        BlendLibraryParams(blend_path="lib.blend", data_type="objects", names=[])
    with pytest.raises(ValidationError):
        BlendLibraryParams(blend_path="lib.blend", data_type="objects", names=[" "])
    with pytest.raises(ValidationError):
        BlendLibraryParams(blend_path="lib.blend", data_type="bad", names=["Cube"])

    render = RenderOrthographicViewParams()
    assert render.ortho_scale is None
    assert "auto-fits" in RenderOrthographicViewParams.model_fields["ortho_scale"].description
