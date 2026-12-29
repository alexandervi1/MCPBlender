"""Import and export MCP tools for Blender."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .objects import ToolDefinition, _dispatch, _register_tool

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]
ImportFormat = Literal["OBJ", "FBX", "GLTF", "GLB", "STL", "PLY", "ABC", "USD", "SVG"]
ExportFormat = Literal["OBJ", "FBX", "GLTF", "GLB", "STL", "PLY", "ABC", "USD"]


class StrictModel(BaseModel):
    """Base model for strict import/export tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ImportFileParams(StrictModel):
    """Input model for ``import_file``."""

    file_path: str = Field(
        ...,
        min_length=1,
        description=(
            "Path to an existing, non-empty 3D file. The extension must match the "
            "format (OBJ .obj, FBX .fbx, GLTF .gltf, GLB .glb, STL .stl, PLY .ply, "
            "ABC .abc, USD .usd/.usda/.usdc/.usdz, SVG .svg when its operator exists); "
            "missing, empty, corrupt or mismatched files return a clear error with no "
            "leftover objects, materials, images, collections or libraries."
        ),
    )
    file_format: ImportFormat | Literal["AUTO"] | None = Field(
        "AUTO",
        description=(
            "Input format. AUTO/null detects from the extension. Available formats are "
            "reported dynamically from real Blender operators (OBJ, FBX, GLTF, GLB, STL, "
            "PLY, ABC, USD and SVG when available); DXF/unavailable formats return an "
            "UnsupportedFormat error listing the formats that really exist."
        ),
    )
    collection_name: str | None = Field(
        None,
        description=(
            "Optional target collection name for imported objects (null/omitted keeps "
            "the importer default). Imported objects end only in a marked collection "
            "with parent hierarchy preserved; a user collection with the same name is "
            "never overwritten or modified (an alternate marked name is returned)."
        ),
    )
    options: dict[str, JsonValue] | None = Field(
        None,
        description=(
            "Importer-specific operator options validated against the real operator RNA "
            "before importing (null/omitted means {}). Unknown names, wrong types, or "
            "reserved filepath/directory/files keys fail before any data is loaded; "
            "options cannot override file_path."
        ),
    )


class ExportFileParams(StrictModel):
    """Input model for ``export_file``."""

    file_path: str = Field(
        ...,
        min_length=1,
        description=(
            "Output file path in world-model units (meters; exporter axes handle Blender "
            "Z-up conversion). Missing parent folders are created and reported. Export "
            "writes to a temporary directory and atomically replaces the target only on "
            "success, keeping any previous file intact on failure."
        ),
    )
    file_format: ExportFormat | Literal["AUTO"] | None = Field(
        "AUTO",
        description=(
            "Output format (AUTO/null detects from extension). Supported real operators: "
            "OBJ, FBX, GLTF, GLB, STL, PLY, ABC, USD; GLB requires .glb and GLTF requires "
            ".gltf. SVG/DXF or unavailable formats return a clear error listing available "
            "formats without touching existing files."
        ),
    )
    selected_only: bool | None = Field(
        False,
        description=(
            "Export only currently selected objects (NoSelection error if none); false "
            "exports the whole scene; null behaves as false. The option cannot be "
            "contradicted by options; selection, active object, mode and frame are never "
            "changed by export."
        ),
    )
    apply_modifiers: bool | None = Field(
        True,
        description=(
            "Apply object modifiers during export when the format operator supports it "
            "(FBX/OBJ/GLTF/GLB/STL/PLY; unsupported formats such as ABC/USD report an "
            "explicit warning). null uses true."
        ),
    )
    triangulate: bool | None = Field(
        False,
        description=(
            "Triangulate exported mesh geometry when the format supports it (FBX/OBJ/PLY/"
            "ABC/USD; formats without an option report a warning). null uses false. "
            "selected_only, apply_modifiers and triangulate are verified by reimporting."
        ),
    )
    options: dict[str, JsonValue] | None = Field(
        None,
        description=(
            "Exporter-specific operator options validated against the real operator RNA "
            "before writing (null/omitted {}). Unknown names, wrong types, filepath/"
            "directory/files keys, or options trying to override selected_only fail "
            "before creating folders/files or modifying the target."
        ),
    )


class ImportImageAsPlaneParams(StrictModel):
    """Input model for ``import_image_as_plane``."""

    image_path: str = Field(
        ...,
        min_length=1,
        description=(
            "Existing, non-empty readable image file path. Missing, empty or corrupt "
            "images return InvalidImage without leaving objects, materials or images."
        ),
    )
    name: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional preferred plane object name; if a user object already uses it, an "
            "alternate name is created and returned so user data is never overwritten or "
            "moved. Repeating the call reuses the marked plane; null uses ImagePlane."
        ),
    )
    location: tuple[float, float, float] | None = Field(
        (0.0, 0.0, 0.0),
        description="Plane world-space XYZ location in meters; null uses (0, 0, 0).",
    )
    rotation: tuple[float, float, float] | None = Field(
        (0.0, 0.0, 0.0),
        description="Plane Euler XYZ rotation in radians around world axes; null uses zeros.",
    )
    size: float | None = Field(
        1.0,
        gt=0.0,
        description=(
            "Largest plane dimension in meters (>0); the image pixel aspect ratio is "
            "preserved on the other axis; null uses 1.0."
        ),
    )
    use_alpha: bool | None = Field(
        True,
        description=(
            "When true, image alpha drives material transparency (Principled Alpha link "
            "or Mix Shader with Transparent in unlit modes); false creates an opaque "
            "material; null uses true."
        ),
    )
    shader: Literal["PRINCIPLED", "SHADELESS", "EMISSION"] | None = Field(
        "PRINCIPLED",
        description=(
            "Material shader preset: PRINCIPLED uses Principled BSDF; SHADELESS and "
            "EMISSION use unlit Emission shader with optional transparent alpha mix. "
            "The tool never enables addons or changes user preferences; null uses "
            "PRINCIPLED."
        ),
    )


class BlendLibraryParams(StrictModel):
    """Input model for ``link_blend_file`` and ``append_blend_file``."""

    blend_path: str = Field(
        ...,
        min_length=1,
        description=(
            "Path to an existing, non-empty .blend library file. Non-.blend extensions, "
            "missing files and corrupt blend data return clear errors without leaving any "
            "library, object or datablock behind."
        ),
    )
    data_type: Literal[
        "objects", "materials", "collections", "meshes", "cameras", "lights", "node_groups"
    ] = Field(
        ...,
        description=(
            "Type of datablock to load. Every requested name is validated against the "
            "library's available names for this data_type before loading; missing names "
            "return an error listing the available names and load nothing."
        ),
    )
    names: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Exact datablock names to load. Empty lists or blank entries are rejected. "
            "Loaded names returned are Blender's real names (append copies may be renamed "
            "with .001/.002 suffixes)."
        ),
    )
    collection_name: str | None = Field(
        None,
        description=(
            "Optional marked target collection for objects/collections. If a user "
            "collection has the same name, an alternate marked collection is created and "
            "returned; parent hierarchy is preserved. Ignored with a warning for data "
            "types without scene collections."
        ),
    )
    instance_collections: bool | None = Field(
        False,
        description=(
            "For data_type collections: true creates a collection-instance object in the "
            "scene; false links/appends the collection contents so objects reach the "
            "scene. Null behaves as false. Only meaningful for collections."
        ),
    )

    @model_validator(mode="after")
    def _names_not_blank(self) -> "BlendLibraryParams":
        if any(not name.strip() for name in self.names):
            raise ValueError("names must not contain blank strings.")
        return self


async def import_file(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Import a supported 3D file."""

    return await _dispatch(bridge, "import_file", ImportFileParams, params)


async def export_file(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Export the scene or selected objects to a supported 3D format."""

    return await _dispatch(bridge, "export_file", ExportFileParams, params)


async def import_image_as_plane(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Import an image and create a textured plane."""

    return await _dispatch(bridge, "import_image_as_plane", ImportImageAsPlaneParams, params)


async def link_blend_file(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Link datablocks from another .blend file."""

    return await _dispatch(bridge, "link_blend_file", BlendLibraryParams, params)


async def append_blend_file(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Append datablocks from another .blend file."""

    return await _dispatch(bridge, "append_blend_file", BlendLibraryParams, params)


TOOLS: dict[str, ToolDefinition] = {
    "import_file": ToolDefinition(
        "import_file",
        "Import a 3D file in Blender world meters/Z-up (OBJ, FBX, GLTF, GLB, STL, PLY, "
        "ABC, USD and SVG when its real operator exists; DXF/unavailable formats return "
        "a clear error with the available formats). Validates format/extension, file "
        "existence/non-empty readability and options before importing; options cannot "
        "change file_path. Failed/corrupt imports rollback every new object, data, "
        "material, image or collection. Imported objects can be placed only in a marked "
        "target collection preserving parent hierarchy without touching user collections "
        "or names. If 0 objects are imported it errors (or warns when other data was "
        "imported); the response documents real names, selected objects and active object.",
        ImportFileParams,
        import_file,
    ),
    "export_file": ToolDefinition(
        "export_file",
        "Export the scene or selected objects in world meters and Blender Z-up/axis "
        "conventions to OBJ, FBX, GLTF, GLB, STL, PLY, ABC or USD (AUTO detects by "
        "extension; GLB requires .glb and GLTF requires .gltf; SVG/DXF return an error "
        "listing the formats actually available). selected_only, apply_modifiers and "
        "triangulate are wired to real operator properties and verified by reimport; "
        "unsupported options report explicit warnings. Options are validated before "
        "writing and cannot change filepath or contradict selected_only. Missing parent "
        "folders are created and reported; export is written to a temporary directory "
        "and replaces the target atomically so a previous file stays intact on failure. "
        "Empty/non-exportable scenes error before writing; selection, active object, mode "
        "and frame never change.",
        ExportFileParams,
        export_file,
    ),
    "import_image_as_plane": ToolDefinition(
        "import_image_as_plane",
        "Import an existing image as a UV-mapped textured plane with aspect ratio "
        "preserved (size is the largest side in meters). Location is world XYZ meters and "
        "rotation is Euler XYZ radians; PRINCIPLED uses Principled BSDF while SHADELESS "
        "and EMISSION use unlit Emission shading, with use_alpha controlling transparent "
        "image alpha mixing in all presets. Never enables addons or changes Blender "
        "preferences; creates/reuses marked object, material and loaded image, avoids "
        "overwriting a user object with the same name and reports real names. Missing/"
        "corrupt images fail without leftovers; selection/active changes are documented "
        "in the response.",
        ImportImageAsPlaneParams,
        import_image_as_plane,
    ),
    "link_blend_file": ToolDefinition(
        "link_blend_file",
        "Link datablocks from another .blend file while keeping the library reference "
        "(objects/materials/collections/meshes/cameras/lights/node_groups). Validates the "
        ".blend path and every requested name against the library's available names "
        "before loading (missing names error with the available list and load nothing); "
        "invalid/corrupt files leave no library or data behind. For collections, "
        "instance_collections=true creates a scene collection instance while false links "
        "the content into the scene/target collection. Marked target collections and "
        "parent hierarchy preserve user data; repeated link does not duplicate datablocks "
        "or instances. Linked data without users is kept with local fake-user holders so "
        "it survives save/reopen; selection, active object and frame are preserved.",
        BlendLibraryParams,
        link_blend_file,
    ),
    "append_blend_file": ToolDefinition(
        "append_blend_file",
        "Append local copies of datablocks from another .blend file: unlike link, appended "
        "objects/materials/collections/meshes/cameras/lights/node_groups have no library "
        "reference. Validates the .blend and all requested names against the available "
        "names atomically (missing names error lists available names and load nothing; "
        "invalid/corrupt files leave no library/data). collection_name and "
        "instance_collections control scene placement like link. Repeating append creates "
        "independent renamed copies such as .001/.002 (the documented append behavior) "
        "and the response returns Blender's real loaded names. Unused appended data uses "
        "fake users so it survives save/reopen; selection, active object and frame stay "
        "unchanged.",
        BlendLibraryParams,
        append_blend_file,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all import/export tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
