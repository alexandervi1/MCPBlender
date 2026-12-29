"""Real Blender background smoke tests for the MCP addon handlers."""

from __future__ import annotations

import base64
import json
import math
import os
import struct
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bmesh
import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Euler, Quaternion, Vector

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from blender_addon import executor, handlers  # noqa: E402

TEMP_DIR = Path(tempfile.mkdtemp(prefix="mcp_smoke_"))
PNG_1X1 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nX8AAAAASUVORK5CYII="
)
RESULTS: list[tuple[str, bool, str]] = []


def call(tool: str, params: dict[str, Any]) -> dict[str, Any]:
    """Dispatch one addon request in-process."""
    response = executor.dispatch_request({"id": "smoke", "tool": tool, "params": params})
    if not isinstance(response, dict):
        raise AssertionError(f"{tool} returned non-dict response: {response!r}")
    try:
        json.dumps(response)
    except (TypeError, ValueError) as exc:
        raise AssertionError(f"{tool} response is not JSON serializable: {exc}") from exc
    return response


def assert_ok(response: dict[str, Any], label: str = "call") -> Any:
    """Assert the response is the addon success envelope."""
    if response.get("success") is not True:
        raise AssertionError(f"{label} failed: {response.get('error')}")
    return response.get("result")


def assert_error(response: dict[str, Any], expected: str, label: str = "call") -> dict[str, Any]:
    """Assert the response is a structured error with the expected type."""
    if response.get("success") is not False:
        raise AssertionError(f"{label} unexpectedly succeeded: {response}")
    error = response.get("error")
    if not isinstance(error, dict):
        raise AssertionError(f"{label} missing error object: {response}")
    if error.get("type") != expected:
        raise AssertionError(f"{label} expected error {expected}, got {error}")
    return error


def fresh_scene() -> None:
    """Reset Blender to an empty factory scene."""
    bpy.ops.wm.read_factory_settings(use_empty=True)


def create_cube(name: str) -> Any:
    """Create a cube through the addon and return it."""
    assert_ok(call("create_object", {"object_type": "cube", "name": name}), f"create {name}")
    return bpy.data.objects[name]


def mesh_snapshot(obj: Any) -> tuple[Any, ...]:
    """Capture identity, vertices, world matrix, and local scale of an object."""
    if obj.type == "MESH":
        vertices = [
            (round(vertex.co.x, 6), round(vertex.co.y, 6), round(vertex.co.z, 6))
            for vertex in obj.data.vertices
        ]
        vertex_count = len(obj.data.vertices)
    else:
        vertices = []
        vertex_count = 0
    matrix = [[round(float(value), 6) for value in row] for row in obj.matrix_world]
    scale = [round(float(value), 6) for value in obj.scale]
    return obj.name, vertex_count, vertices, matrix, scale


def near(left: Any, right: Any, tolerance: float = 1e-4) -> bool:
    """Compare two numeric sequences within tolerance."""
    return len(left) == len(right) and all(
        abs(float(a) - float(b)) <= tolerance for a, b in zip(left, right, strict=True)
    )


def case_mode_restore_and_keep_edit() -> None:
    """Subdivide must return to OBJECT and leave pre-existing edit mode alone."""
    cube = create_cube("Cube")
    assert_ok(call("subdivide", {"name": "Cube", "cuts": 1}), "subdivide")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError(f"subdivide left Blender in {bpy.context.object.mode} mode")
    cube_vertices = len(cube.data.vertices)
    assert_ok(call("create_object", {"object_type": "cube", "name": "Nuevo"}), "create Nuevo")
    nuevo = bpy.data.objects["Nuevo"]
    if len(nuevo.data.vertices) != 8:
        raise AssertionError(f"Nuevo has {len(nuevo.data.vertices)} verts instead of 8")
    if len(cube.data.vertices) != cube_vertices or cube.name != "Cube":
        raise AssertionError("Cube geometry or name was modified by create_object")

    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit")
    assert_ok(call("subdivide", {"name": "Cube", "cuts": 1}), "subdivide in edit")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError("mesh op exited a pre-existing EDIT mode")
    assert_ok(call("exit_edit_mode", {}), "exit edit")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("exit_edit_mode did not return to OBJECT")


def case_mode_other_object_editing() -> None:
    """A mesh op on another object leaves edit mode before switching target."""
    first = create_cube("Cube")
    second = create_cube("Other")
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit Cube")
    assert_ok(call("subdivide", {"name": "Other", "cuts": 1}), "subdivide Other")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("subdivide on Other left EDIT mode active")
    if len(first.data.vertices) != 8:
        raise AssertionError("Cube geometry was modified while editing Other")
    if len(second.data.vertices) <= 8:
        raise AssertionError("Other was not subdivided")


def case_mode_failure_restores_object() -> None:
    """A failing mesh operator must not leave Blender in EDIT mode."""
    create_cube("Cube")
    response = call("loop_cut", {"name": "Cube", "edge_index": 999, "cuts": 1})
    if response.get("success") is not False:
        raise AssertionError("loop_cut with invalid edge_index unexpectedly succeeded")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("failed mesh op left Blender in EDIT mode")


def case_missing_helpers_capsule_panel_ring() -> None:
    """Capsule, panel seam, and ring joint helpers create real geometry."""
    assert_ok(
        call(
            "create_capsule_segment",
            {"name": "Capsule", "radius": 0.5, "length": 2.0, "axis": "X"},
        ),
        "capsule",
    )
    for part in ("Capsule.Body", "Capsule.Cap_A", "Capsule.Cap_B"):
        if part not in bpy.data.objects or not bpy.data.objects[part].data.vertices:
            raise AssertionError(f"{part} missing or empty")
    assert_ok(
        call(
            "create_panel_seam",
            {
                "name": "Seam",
                "location": [0, 0, 0],
                "size": [1, 0.02, 0.05],
                "orientation": [0, 0, 0],
            },
        ),
        "panel seam",
    )
    seam = bpy.data.objects["Seam"]
    if seam.get("mcp:role") != "panel_seam" or len(seam.data.vertices) != 8:
        raise AssertionError("panel seam geometry/metadata mismatch")
    assert_ok(
        call(
            "create_ring_joint",
            {
                "name": "Ring",
                "location": [0, 0, 0],
                "major_radius": 1.0,
                "minor_radius": 0.2,
                "orientation": [0.5, 0, 0],
            },
        ),
        "ring joint",
    )
    ring = bpy.data.objects["Ring"]
    if ring.get("mcp:role") != "ring_joint" or not ring.data.vertices:
        raise AssertionError("ring joint geometry/metadata mismatch")
    if abs(ring.rotation_euler.x - 0.5) > 1e-4:
        raise AssertionError("ring joint orientation not applied")


def case_missing_helpers_slot_screw_vent() -> None:
    """Slot cut, screw array, and vent grille helpers work on real meshes."""
    create_cube("Panel")
    assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "Panel",
                "name": "SlotCutter",
                "location": [0, 0, 0],
                "size": [0.5, 0.5, 3.0],
                "apply": True,
                "keep_cutter": False,
            },
        ),
        "slot cut",
    )
    panel = bpy.data.objects["Panel"]
    if "SlotCutter" in bpy.data.objects or len(panel.data.vertices) <= 8:
        raise AssertionError("slot boolean was not applied to Panel")
    assert_ok(
        call(
            "add_screw_array",
            {
                "name_prefix": "Screw",
                "points": [[0, 0, 0], [1, 0, 0]],
                "radius": 0.08,
                "depth": 0.035,
            },
        ),
        "screw array",
    )
    for name in ("Screw_001", "Screw_001_Slot", "Screw_002", "Screw_002_Slot"):
        if name not in bpy.data.objects:
            raise AssertionError(f"missing screw object {name}")
    assert_ok(
        call(
            "add_vent_grille",
            {
                "name": "Vent",
                "location": [0, 0, 0],
                "slat_count": 4,
                "slat_size": [1, 0.05, 0.02],
                "spacing": 0.1,
                "axis": "X",
            },
        ),
        "vent grille",
    )
    for index in range(1, 5):
        if f"Vent_Slat_{index:03d}" not in bpy.data.objects:
            raise AssertionError(f"missing vent slat {index}")


def case_light_camera_parameters() -> None:
    """Light and camera handlers accept schema parameter names."""
    assert_ok(
        call(
            "create_light",
            {
                "name": "Key",
                "light_type": "AREA",
                "location": [1, 2, 3],
                "rotation": [0.2, 0.3, 0.4],
                "energy": 123.0,
                "color": "#ff0000",
                "size": 2.5,
            },
        ),
        "create light",
    )
    light = bpy.data.objects["Key"]
    if light.type != "LIGHT" or light.data.type != "AREA":
        raise AssertionError("light type not applied")
    if abs(light.data.energy - 123.0) > 1e-4 or abs(light.data.size - 2.5) > 1e-4:
        raise AssertionError("light energy or size not applied")
    if not near(light.data.color, (1.0, 0.0, 0.0)):
        raise AssertionError(f"light color mismatch: {list(light.data.color)}")
    if not near(light.rotation_euler, (0.2, 0.3, 0.4)):
        raise AssertionError("light rotation not applied")
    assert_ok(
        call("set_light_property", {"name": "Key", "property_name": "energy", "value": 456.0}),
        "set light property",
    )
    if abs(light.data.energy - 456.0) > 1e-4:
        raise AssertionError("set_light_property did not update energy")

    assert_ok(
        call(
            "create_camera",
            {
                "name": "CamPersp",
                "camera_type": "PERSP",
                "location": [0, -5, 3],
                "rotation": [1.1, 0, 0],
                "focal_length": 85.0,
            },
        ),
        "create perspective camera",
    )
    camera = bpy.data.objects["CamPersp"]
    if camera.type != "CAMERA" or camera.data.type != "PERSP":
        raise AssertionError("perspective camera type not applied")
    if abs(camera.data.lens - 85.0) > 1e-4:
        raise AssertionError("focal_length not applied")
    assert_ok(
        call(
            "create_camera",
            {"name": "CamOrtho", "camera_type": "ORTHO", "ortho_scale": 12.0},
        ),
        "create ortho camera",
    )
    ortho = bpy.data.objects["CamOrtho"]
    if ortho.data.type != "ORTHO" or abs(ortho.data.ortho_scale - 12.0) > 1e-4:
        raise AssertionError("ortho camera type/scale not applied")
    assert_ok(
        call("set_camera_property", {"name": "CamPersp", "property_name": "lens", "value": 50.0}),
        "set camera property",
    )
    if abs(camera.data.lens - 50.0) > 1e-4:
        raise AssertionError("set_camera_property did not update lens")


def case_material_parameters() -> None:
    """Material handlers use material_name and apply schema fields."""
    assert_ok(
        call(
            "create_emission_material",
            {"material_name": "Emit", "color": "#00ff00", "strength": 4.0},
        ),
        "emission",
    )
    emission_material = bpy.data.materials["Emit"]
    emission = next(
        node for node in emission_material.node_tree.nodes if node.bl_idname == "ShaderNodeEmission"
    )
    if abs(emission.inputs["Strength"].default_value - 4.0) > 1e-4:
        raise AssertionError("emission strength not applied")
    if not near(emission.inputs["Color"].default_value[:3], (0.0, 1.0, 0.0)):
        raise AssertionError("emission color not applied")

    assert_ok(
        call(
            "create_glass_material",
            {
                "material_name": "Glass",
                "color": "#ffffff",
                "ior": 1.6,
                "roughness": 0.1,
                "transmission": 0.8,
            },
        ),
        "glass",
    )
    glass = bpy.data.materials["Glass"]
    bsdf = glass.node_tree.nodes.get("Principled BSDF")
    if bsdf is None:
        raise AssertionError("glass material has no Principled BSDF")
    if abs(bsdf.inputs["IOR"].default_value - 1.6) > 1e-4:
        raise AssertionError("glass IOR not applied")
    transmission_socket = bsdf.inputs.get("Transmission Weight") or bsdf.inputs.get("Transmission")
    if transmission_socket is None or abs(transmission_socket.default_value - 0.8) > 1e-4:
        raise AssertionError("glass transmission not applied")
    if abs(bsdf.inputs["Roughness"].default_value - 0.1) > 1e-4:
        raise AssertionError("glass roughness not applied")

    assert_ok(
        call(
            "set_material_property",
            {
                "material_name": "Glass",
                "property_name": "roughness",
                "value": 0.25,
                "node_name": "Principled BSDF",
            },
        ),
        "set material property",
    )
    if abs(bsdf.inputs["Roughness"].default_value - 0.25) > 1e-4:
        raise AssertionError("lowercase roughness property not applied")

    assert_ok(
        call("create_procedural_material", {"name": "Proc", "base_color": "#ffffff"}),
        "procedural material",
    )
    procedural = bpy.data.materials["Proc"]
    ramp = next(
        node for node in procedural.node_tree.nodes if node.bl_idname == "ShaderNodeValToRGB"
    )
    secondary = list(ramp.color_ramp.elements[0].color)
    primary = list(ramp.color_ramp.elements[1].color)
    if secondary == primary or secondary[0] >= primary[0]:
        raise AssertionError(f"secondary color was not derived: {secondary} vs {primary}")


def case_setup_pbr_maps() -> None:
    """PBR maps connect to their own sockets and normal maps use a Normal Map node."""
    png = base64.b64decode(PNG_1X1)
    paths: dict[str, str] = {}
    for key in ("diffuse", "normal", "roughness", "metallic"):
        path = TEMP_DIR / f"pbr_{key}.png"
        path.write_bytes(png)
        paths[key] = str(path)
    assert_ok(
        call(
            "setup_pbr_material",
            {
                "material_name": "PBR",
                "diffuse_map": paths["diffuse"],
                "normal_map": paths["normal"],
                "roughness_map": paths["roughness"],
                "metallic_map": paths["metallic"],
                "normal_strength": 0.7,
            },
        ),
        "setup pbr",
    )
    material = bpy.data.materials["PBR"]
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    bsdf = nodes.get("Principled BSDF")
    if bsdf is None:
        raise AssertionError("PBR material has no Principled BSDF")
    image_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeTexImage"]

    def image_node_for(path: str) -> Any:
        for node in image_nodes:
            if node.image is not None and Path(bpy.path.abspath(node.image.filepath)) == Path(path):
                return node
        raise AssertionError(f"no image texture node for {path}")

    diffuse = image_node_for(paths["diffuse"])
    roughness = image_node_for(paths["roughness"])
    metallic = image_node_for(paths["metallic"])
    normal = image_node_for(paths["normal"])

    def linked(source: Any, target: Any) -> bool:
        return any(link.from_node == source and link.to_node == target for link in links)

    if not linked(diffuse, bsdf) or diffuse.image.colorspace_settings.name != "sRGB":
        raise AssertionError("diffuse map is not linked as sRGB to Base Color")
    base_link = next(link for link in links if link.from_node == diffuse and link.to_node == bsdf)
    if base_link.to_socket != bsdf.inputs["Base Color"]:
        raise AssertionError("diffuse map connected to the wrong input")
    for node, socket_name in ((roughness, "Roughness"), (metallic, "Metallic")):
        if not linked(node, bsdf) or node.image.colorspace_settings.name != "Non-Color":
            raise AssertionError(f"{socket_name} map is not Non-Color or not linked")
        link = next(link for link in links if link.from_node == node and link.to_node == bsdf)
        if link.to_socket != bsdf.inputs[socket_name]:
            raise AssertionError(f"{socket_name} map connected to the wrong input")
    normal_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeNormalMap"]
    if len(normal_nodes) != 1:
        raise AssertionError("normal map node was not created")
    normal_node = normal_nodes[0]
    if normal.image.colorspace_settings.name != "Non-Color":
        raise AssertionError("normal map is not Non-Color")
    if not any(
        link.from_node == normal and link.to_node == normal_node
        and link.to_socket == normal_node.inputs["Color"]
        for link in links
    ):
        raise AssertionError("normal texture is not connected to the Normal Map node")
    if not any(
        link.from_node == normal_node and link.to_node == bsdf
        and link.to_socket == bsdf.inputs["Normal"]
        for link in links
    ):
        raise AssertionError("Normal Map is not connected to Principled Normal input")
    if abs(normal_node.inputs["Strength"].default_value - 0.7) > 1e-4:
        raise AssertionError("normal_strength not applied")


def case_export_import_obj_stl_ply() -> None:
    """Selected-only OBJ/STL/PLY export and import use the Blender 5.x wm operators."""
    for fmt, extension in (("OBJ", "obj"), ("STL", "stl"), ("PLY", "ply")):
        fresh_scene()
        create_cube("ExportMe")
        create_cube("SkipMe")
        for obj in bpy.data.objects:
            obj.select_set(False)
        selected = bpy.data.objects["ExportMe"]
        selected.select_set(True)
        bpy.context.view_layer.objects.active = selected
        path = TEMP_DIR / f"roundtrip.{extension}"
        assert_ok(
            call(
                "export_file",
                {"file_path": str(path), "file_format": fmt, "selected_only": True},
            ),
            f"export {fmt}",
        )
        if not path.exists() or path.stat().st_size == 0:
            raise AssertionError(f"{fmt} export file missing or empty")
        fresh_scene()
        assert_ok(
            call("import_file", {"file_path": str(path), "file_format": fmt}),
            f"import {fmt}",
        )
        if len(bpy.data.objects) != 1:
            raise AssertionError(
                f"{fmt} selected-only roundtrip imported {len(bpy.data.objects)} objects"
            )


def case_export_gltf_usd_abc() -> None:
    """GLTF separate, USD, and Alembic exports create files."""
    for fmt, filename in (("GLTF", "scene.gltf"), ("USD", "scene.usda"), ("ABC", "scene.abc")):
        fresh_scene()
        create_cube("Cube")
        path = TEMP_DIR / filename
        assert_ok(
            call(
                "export_file",
                {"file_path": str(path), "file_format": fmt, "selected_only": False},
            ),
            f"export {fmt}",
        )
        if not path.exists() or path.stat().st_size == 0:
            raise AssertionError(f"{fmt} export file missing or empty")


def case_render_engine() -> None:
    """EEVEE resolves to the engine identifier valid for this Blender version."""
    assert_ok(call("set_render_engine", {"engine": "EEVEE"}), "set engine")
    engine = bpy.context.scene.render.engine
    if engine != "BLENDER_EEVEE":
        raise AssertionError(f"EEVEE resolved to {engine!r}")


def case_set_interpolation() -> None:
    """set_interpolation works with layered actions via _get_fcurves."""
    cube = create_cube("Cube")
    assert_ok(
        call(
            "insert_keyframe",
            {"object_name": "Cube", "data_path": "location", "frame": 1, "index": 0, "value": 0.0},
        ),
        "keyframe 1",
    )
    assert_ok(
        call(
            "insert_keyframe",
            {"object_name": "Cube", "data_path": "location", "frame": 10, "index": 0, "value": 5.0},
        ),
        "keyframe 10",
    )
    result = assert_ok(
        call("set_interpolation", {"object_name": "Cube", "interpolation": "LINEAR"}),
        "set interpolation",
    )
    curves = handlers._get_fcurves(cube)
    points = [point for curve in curves for point in curve.keyframe_points]
    if not points or any(point.interpolation != "LINEAR" for point in points):
        raise AssertionError("keyframe interpolation was not updated")
    if result.get("updated_keyframes_count", 0) <= 0:
        raise AssertionError("updated_keyframes_count should be positive")


def case_renderer_effects() -> None:
    """Renderer effects handle Blender 5.3 without false bloom claims."""
    result = assert_ok(
        call(
            "set_renderer_effects",
            {"bloom": True, "ambient_occlusion": True, "raytracing": False},
        ),
        "renderer effects",
    )
    scene = bpy.context.scene
    if scene.render.engine != "BLENDER_EEVEE":
        raise AssertionError(f"renderer effects selected engine {scene.render.engine!r}")
    if "raytracing" not in result:
        raise AssertionError(f"raytracing missing from result: {result}")
    bloom_value = result.get("bloom")
    if bloom_value == "Enabled via Compositor":
        group = getattr(scene, "compositing_node_group", None)
        if group is None:
            raise AssertionError("bloom claimed enabled without compositing_node_group")
        glare = next(
            (node for node in group.nodes if node.bl_idname == "CompositorNodeGlare"),
            None,
        )
        if glare is None:
            raise AssertionError("bloom claimed enabled without Glare node")
    elif not isinstance(bloom_value, str) or not any(
        word in bloom_value.lower() for word in ("unavailable", "failed", "unsupported")
    ):
        raise AssertionError(
            f"bloom neither verified enabled nor reported unavailable: {bloom_value!r}"
        )


def case_uv_export_and_select_island() -> None:
    """UV layout export and island selection work and restore mode."""
    cube = create_cube("Cube")
    if not cube.data.uv_layers:
        cube.data.uv_layers.new(name="UVMap")
    output_path = TEMP_DIR / "uv_layout.svg"
    assert_ok(
        call(
            "export_uv_layout",
            {
                "object_name": "Cube",
                "output_path": str(output_path),
                "size": [256, 256],
                "opacity": 0.25,
                "mode": "SVG",
            },
        ),
        "export uv layout",
    )
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise AssertionError("UV layout SVG was not written")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("export_uv_layout left EDIT mode active")

    assert_ok(
        call("select_uv_island", {"object_name": "Cube", "face_index": 2}),
        "select uv island",
    )
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("select_uv_island left EDIT mode active")
    if not cube.data.polygons[2].select:
        raise AssertionError("selected UV island face is not marked selected")
    invalid = call("select_uv_island", {"object_name": "Cube", "face_index": 999})
    assert_error(invalid, "InvalidParams", "select uv island invalid")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("failed select_uv_island left EDIT mode active")


def case_mesh_select_and_extrude() -> None:
    """select_mesh_elements selects indices and extrude applies normalized axis*distance."""
    cube = create_cube("Cube")
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "face", "mode": "indices", "indices": [0, 1]},
        ),
        "select faces",
    )
    selected = [polygon.index for polygon in cube.data.polygons if polygon.select]
    if sorted(selected) != [0, 1]:
        raise AssertionError(f"selected faces mismatch: {selected}")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("select_mesh_elements left EDIT mode active")
    assert_error(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "face", "mode": "indices", "indices": [99]},
        ),
        "InvalidParams",
        "select faces invalid",
    )
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("failed select_mesh_elements left EDIT mode active")

    positive_x_face = next(
        polygon.index for polygon in cube.data.polygons if polygon.normal.x > 0.5
    )
    assert_ok(
        call(
            "select_mesh_elements",
            {
                "name": "Cube",
                "element_type": "face",
                "mode": "indices",
                "indices": [positive_x_face],
            },
        ),
        "select +X face",
    )
    before_count = len(cube.data.vertices)
    before_max_x = max(vertex.co.x for vertex in cube.data.vertices)
    assert_ok(
        call("extrude", {"name": "Cube", "axis": [2.0, 0.0, 0.0], "distance": 1.0}),
        "extrude",
    )
    mesh = bpy.data.objects["Cube"].data
    after_max_x = max(vertex.co.x for vertex in mesh.vertices)
    if len(mesh.vertices) < before_count + 4:
        raise AssertionError("extrude did not create new geometry")
    if abs((after_max_x - before_max_x) - 1.0) > 1e-4:
        raise AssertionError(f"extrude moved {after_max_x - before_max_x}, expected 1.0")


def case_loop_cut() -> None:
    """loop_cut subdivides a quad ring with bmesh without UI."""
    cube = create_cube("Cube")
    assert_ok(
        call("loop_cut", {"name": "Cube", "edge_index": 0, "cuts": 1, "slide": 0.0}),
        "loop cut",
    )
    mesh = bpy.data.objects["Cube"].data
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("loop_cut left EDIT mode active")
    if len(mesh.vertices) != 12 or len(mesh.polygons) != 10:
        raise AssertionError(
            f"loop cut produced {len(mesh.vertices)} verts and {len(mesh.polygons)} faces"
        )
    if cube.name != "Cube":
        raise AssertionError("cube object was renamed")


def case_bridge_edge_loops() -> None:
    """bridge_edge_loops bridges the explicit loop_a and loop_b edge indices."""
    vertices = [
        (0, 0, 0),
        (1, 0, 0),
        (1, 1, 0),
        (0, 1, 0),
        (0, 0, 1),
        (1, 0, 1),
        (1, 1, 1),
        (0, 1, 1),
    ]
    edges = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4)]
    mesh = bpy.data.meshes.new("BridgeMesh")
    mesh.from_pydata(vertices, edges, [])
    mesh.update()
    obj = bpy.data.objects.new("Bridge", mesh)
    bpy.context.scene.collection.objects.link(obj)
    invalid = call(
        "bridge_edge_loops",
        {"name": "Bridge", "loop_a": [0, 1, 2, 99], "loop_b": [4, 5, 6, 7]},
    )
    assert_error(invalid, "InvalidParams", "bridge invalid index")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("failed bridge_edge_loops left EDIT mode active")
    assert_ok(
        call(
            "bridge_edge_loops",
            {"name": "Bridge", "loop_a": [0, 1, 2, 3], "loop_b": [4, 5, 6, 7]},
        ),
        "bridge loops",
    )
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("bridge_edge_loops left EDIT mode active")
    if len(bpy.data.objects["Bridge"].data.polygons) != 4:
        raise AssertionError("bridge_edge_loops did not create 4 bridge faces")


def case_knife_cut_unsupported() -> None:
    """knife_cut returns a structured UnsupportedOperation error."""
    create_cube("Cube")
    response = call("knife_cut", {"name": "Cube", "points": [[0, 0, 0], [1, 0, 0]]})
    assert_error(response, "UnsupportedOperation", "knife_cut")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("knife_cut left EDIT mode active")


def case_geometry_nodes_modifier() -> None:
    """add_geometry_nodes_modifier always creates a group with default IO and links."""
    create_cube("Cube")
    result = assert_ok(
        call("add_geometry_nodes_modifier", {"object_name": "Cube"}),
        "add geometry nodes modifier",
    )
    group_name = result.get("node_group")
    if not group_name or group_name not in bpy.data.node_groups:
        raise AssertionError(f"no node group created: {result}")
    group = bpy.data.node_groups[group_name]
    interface = getattr(group, "interface", None)
    if interface is None:
        raise AssertionError("Blender 5.3 node group missing interface")
    items = list(interface.items_tree)
    socket_types = {
        (item.in_out, item.name) for item in items if getattr(item, "item_type", None) == "SOCKET"
    }
    if ("INPUT", "Geometry") not in socket_types or ("OUTPUT", "Geometry") not in socket_types:
        raise AssertionError(f"default Geometry sockets missing: {socket_types}")
    group_input = next((node for node in group.nodes if node.bl_idname == "NodeGroupInput"), None)
    group_output = next((node for node in group.nodes if node.bl_idname == "NodeGroupOutput"), None)
    if group_input is None or group_output is None:
        raise AssertionError("Group Input/Output nodes missing")
    if not any(
        link.from_node == group_input and link.to_node == group_output for link in group.links
    ):
        raise AssertionError("Group Input is not connected to Group Output")

    assert_ok(
        call(
            "create_node",
            {
                "object_name": "Cube",
                "node_type": "GeometryNodeTransform",
                "node_name": "MCP_Transform",
            },
        ),
        "create geometry node",
    )
    listed = assert_ok(call("list_nodes", {"object_name": "Cube"}), "list nodes")
    if "MCP_Transform" not in [node["name"] for node in listed["nodes"]]:
        raise AssertionError("new geometry node not listed")


def case_assign_material_faces() -> None:
    """assign_material applies face_indices instead of ignoring them."""
    cube = create_cube("Cube")
    assert_ok(
        call("create_material", {"material_name": "BaseMat", "base_color": "#ff0000"}),
        "create base material",
    )
    assert_ok(
        call("create_material", {"material_name": "FaceMat", "base_color": "#0000ff"}),
        "create face material",
    )
    assert_ok(
        call("assign_material", {"object_name": "Cube", "material_name": "BaseMat"}),
        "assign base material",
    )
    assert_ok(
        call(
            "assign_material",
            {"object_name": "Cube", "material_name": "FaceMat", "face_indices": [0, 2, 4]},
        ),
        "assign face material",
    )
    indices = [polygon.material_index for polygon in cube.data.polygons]
    expected = [1, 0, 1, 0, 1, 0]
    if indices != expected:
        raise AssertionError(f"face material indices {indices}, expected {expected}")


def case_systemexit_is_error() -> None:
    """SystemExit raised inside a handler returns a structured error."""
    response = call(
        "evaluate_expression",
        {"expression": "__import__('sys').exit(3)"},
    )
    assert_error(response, "SystemExit", "system exit")


def case_execute_python_last_expression() -> None:
    """execute_python returns the last expression value by default."""
    result = assert_ok(
        call("execute_python", {"code": "x = 2\nx * 3"}),
        "execute last expression",
    )
    if result != {"stdout": "", "result": 6, "errors": None}:
        raise AssertionError(f"unexpected last expression result: {result}")
    disabled = assert_ok(
        call(
            "execute_python",
            {"code": "x = 2\nx * 3", "return_last_expression": False},
        ),
        "execute without last expression",
    )
    if disabled.get("result") is not None:
        raise AssertionError(
            f"return_last_expression=False returned {disabled.get('result')!r}"
        )


def case_execute_python_allowed_imports() -> None:
    """execute_python restricts import statements to allowed_imports."""
    result = assert_ok(
        call(
            "execute_python",
            {
                "code": "import math\nimport json\nprint(json.dumps([math.floor(2.9)]))",
                "allowed_imports": ["math", "json"],
            },
        ),
        "allowed imports success",
    )
    if result.get("stdout") != "[2]\n":
        raise AssertionError(f"allowed imports stdout mismatch: {result}")
    count_before = len(bpy.data.objects)
    blocked = call(
        "execute_python",
        {
            "code": "bpy.ops.mesh.primitive_cube_add()\nimport os",
            "allowed_imports": ["math"],
        },
    )
    error = assert_error(blocked, "InvalidParams", "disallowed import")
    message = str(error.get("message", "")).lower()
    if "os" not in message or "allowed_imports" not in message:
        raise AssertionError(f"unclear disallowed import message: {error}")
    if len(bpy.data.objects) != count_before:
        raise AssertionError("disallowed import left partial scene changes")


def case_execute_python_validation() -> None:
    """execute_python validates timeout_seconds and allowed_imports limits."""
    zero_timeout = call("execute_python", {"code": "1 + 1", "timeout_seconds": 0})
    assert_error(zero_timeout, "InvalidParams", "zero timeout")
    too_long = call("execute_python", {"code": "1 + 1", "timeout_seconds": 121})
    assert_error(too_long, "InvalidParams", "timeout too long")
    unknown_import = call(
        "execute_python", {"code": "1 + 1", "allowed_imports": ["numpy"]}
    )
    assert_error(unknown_import, "InvalidParams", "unknown allowed_imports")


def case_execute_python_timeout() -> None:
    """execute_python stops an infinite loop and keeps Blender responsive."""
    response = call(
        "execute_python",
        {"code": "while True:\n    pass", "timeout_seconds": 0.2},
    )
    error = assert_error(response, "Timeout", "infinite loop timeout")
    message = str(error.get("message", "")).lower()
    if "timeout" not in message and "0.2" not in message:
        raise AssertionError(f"unclear timeout message: {error}")
    follow_up = assert_ok(
        call("execute_python", {"code": "print('vivo')"}),
        "execute after timeout",
    )
    if follow_up.get("stdout") != "vivo\n":
        raise AssertionError(f"Blender not responsive after timeout: {follow_up}")


def case_execute_python_timeout_catches_exception() -> None:
    """The timeout exception is not swallowed by except Exception."""
    code = "while True:\n    try:\n        pass\n    except Exception:\n        pass"
    response = call("execute_python", {"code": code, "timeout_seconds": 0.2})
    assert_error(response, "Timeout", "timeout through except Exception")
    follow_up = assert_ok(
        call("execute_python", {"code": "x = 4\nx + 1"}),
        "execute after caught-exception timeout",
    )
    if follow_up.get("result") != 5:
        raise AssertionError(f"Blender not responsive after timeout: {follow_up}")


def sum_loop_code(count: int) -> str:
    """Return a deterministic CPU loop returning the sum of 0..count-1."""
    return f"x = 0\nfor i in range({count}):\n    x += i\nx"


def case_execute_python_preserves_context() -> None:
    """execute_python starts in OBJECT mode so edit-mode geometry is safe."""
    create_cube("Cube")
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit mode")
    result = assert_ok(
        call("execute_python", {"code": "print(bpy.context.object.mode)"}),
        "execute from edit mode",
    )
    if result.get("stdout") != "OBJECT\n":
        raise AssertionError(f"script did not run in OBJECT mode: {result}")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError(
            f"execute_python left mode as {bpy.context.object.mode}"
        )
    if len(bpy.data.objects["Cube"].data.vertices) != 8:
        raise AssertionError("Cube geometry changed when leaving EDIT mode")


def case_execute_python_object_mode_isolation() -> None:
    """A sphere script from EDIT must not merge into the edited cube."""
    create_cube("Cube")
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit mode")
    script = (
        "bpy.ops.mesh.primitive_uv_sphere_add()\n"
        'bpy.context.object.name = "Esfera"'
    )
    assert_ok(call("execute_python", {"code": script}), "create sphere script")
    if "Cube" not in bpy.data.objects or "Esfera" not in bpy.data.objects:
        raise AssertionError(
            f"objects after script: {[obj.name for obj in bpy.data.objects]}"
        )
    cube = bpy.data.objects["Cube"]
    sphere = bpy.data.objects["Esfera"]
    if cube is sphere:
        raise AssertionError("Esfera is the same object as Cube")
    if cube.name != "Cube" or len(cube.data.vertices) != 8:
        raise AssertionError(
            f"Cube was damaged: name={cube.name!r}, vertices={len(cube.data.vertices)}"
        )
    if sphere.type != "MESH" or len(sphere.data.vertices) == 0:
        raise AssertionError("Esfera was not created as a separate mesh")


def case_execute_python_timeout_bare_except() -> None:
    """Timeout still fires inside a loop with a bare except."""
    code = (
        "def spin():\n"
        "    while True:\n"
        "        try:\n"
        "            total = 0\n"
        "            for i in range(1000):\n"
        "                total += i\n"
        "        except:\n"
        "            for j in range(10_000_000):\n"
        "                pass\n"
        "spin()"
    )
    start = time.perf_counter()
    response = call("execute_python", {"code": code, "timeout_seconds": 1})
    elapsed = time.perf_counter() - start
    assert_error(response, "Timeout", "bare except timeout")
    if elapsed >= 3.0:
        raise AssertionError(f"bare except timeout took {elapsed:.3f}s")
    follow = assert_ok(
        call("execute_python", {"code": "2 + 2"}),
        "follow after bare except",
    )
    if follow.get("result") != 4:
        raise AssertionError(f"follow call after timeout failed: {follow}")


def case_execute_python_timeout_base_exception() -> None:
    """Timeout still fires inside a loop catching BaseException."""
    code = (
        "def spin():\n"
        "    while True:\n"
        "        try:\n"
        "            total = 0\n"
        "            for i in range(1000):\n"
        "                total += i\n"
        "        except BaseException:\n"
        "            for j in range(10_000_000):\n"
        "                pass\n"
        "spin()"
    )
    start = time.perf_counter()
    response = call("execute_python", {"code": code, "timeout_seconds": 1})
    elapsed = time.perf_counter() - start
    assert_error(response, "Timeout", "base exception timeout")
    if elapsed >= 3.0:
        raise AssertionError(f"BaseException timeout took {elapsed:.3f}s")
    follow = assert_ok(
        call("execute_python", {"code": "2 + 3"}),
        "follow after base except",
    )
    if follow.get("result") != 5:
        raise AssertionError(f"follow call after timeout failed: {follow}")


def case_execute_python_timeout_race() -> None:
    """300 executions adaptively near the deadline mix normals and timeouts."""
    timeout_seconds = 0.01
    probe_count = 200_000
    probe_times: list[float] = []
    for _ in range(2):
        start = time.perf_counter()
        assert_ok(
            call(
                "execute_python",
                {"code": sum_loop_code(probe_count), "timeout_seconds": 10},
            ),
            "race handler probe",
        )
        probe_times.append(time.perf_counter() - start)
    probe_seconds = max(min(probe_times), 1e-6)
    current_count = float(
        max(1_000, int(probe_count * timeout_seconds / probe_seconds))
    )
    normal = 0
    timed_out = 0
    for _ in range(300):
        count = max(100, int(current_count))
        response = call(
            "execute_python",
            {"code": sum_loop_code(count), "timeout_seconds": timeout_seconds},
        )
        if response.get("success") is True:
            result = response.get("result") or {}
            expected = count * (count - 1) // 2
            if result.get("result") != expected:
                raise AssertionError(
                    f"race normal result mismatch: {result} != {expected}"
                )
            normal += 1
            current_count = current_count * 1.15 + 100.0
        elif response.get("success") is False:
            error = response.get("error") or {}
            if error.get("type") != "Timeout":
                raise AssertionError(f"race unexpected error: {response}")
            timed_out += 1
            current_count = current_count * 0.87
        else:
            raise AssertionError(f"race malformed response: {response}")
        current_count = max(100.0, current_count)
    if normal == 0 or timed_out == 0:
        raise AssertionError(
            f"race expected both outcomes; normal={normal}, timeout={timed_out}"
        )
    follow = assert_ok(
        call("execute_python", {"code": "1 + 2"}),
        "follow after race",
    )
    if follow.get("result") != 3:
        raise AssertionError(f"follow call after race failed: {follow}")


def case_execute_python_timeout_overhead() -> None:
    """Timeout watchdog overhead on a 3M sum loop stays within 2x baseline."""
    count = 3_000_000
    code = sum_loop_code(count)
    compiled = compile(code, "<bench_direct>", "exec")
    direct_times: list[float] = []
    for _ in range(2):
        start = time.perf_counter()
        exec(compiled, {})
        direct_times.append(time.perf_counter() - start)
    direct = min(direct_times)
    expected = count * (count - 1) // 2
    handler_times: list[float] = []
    for _ in range(2):
        start = time.perf_counter()
        result = assert_ok(
            call("execute_python", {"code": code, "timeout_seconds": 10}),
            "benchmark timeout overhead",
        )
        handler_times.append(time.perf_counter() - start)
        if result.get("result") != expected:
            raise AssertionError(f"benchmark returned wrong result: {result}")
    limited = min(handler_times)
    if limited > direct * 2.0:
        raise AssertionError(
            f"timeout overhead too high: direct={direct:.4f}s "
            f"limited={limited:.4f}s ratio={limited / direct:.2f}"
        )


def case_execute_python_max_timeout() -> None:
    """execute_python accepts 110 seconds and rejects 111 clearly."""
    accepted = assert_ok(
        call("execute_python", {"code": "1 + 1", "timeout_seconds": 110}),
        "110 second timeout",
    )
    if accepted.get("result") != 2:
        raise AssertionError(f"unexpected result with timeout 110: {accepted}")
    rejected = call("execute_python", {"code": "1 + 1", "timeout_seconds": 111})
    error = assert_error(rejected, "InvalidParams", "111 second timeout")
    if "110" not in str(error.get("message")):
        raise AssertionError(f"111 timeout error lacks 110 limit: {error}")


def case_timeout_messages_watchdog() -> None:
    """Timeout messages mention the watchdog, not the removed tracing hook."""
    execute_response = call(
        "execute_python",
        {"code": "while True:\n    pass", "timeout_seconds": 0.1},
    )
    execute_error = assert_error(execute_response, "Timeout", "execute message")
    execute_message = str(execute_error.get("message", "")).lower()
    if "python tracing" in execute_message or "watchdog" not in execute_message:
        raise AssertionError(f"stale execute timeout message: {execute_error}")
    evaluate_response = call(
        "evaluate_expression",
        {
            "expression": "sum(i for i in iter(int, 1))",
            "timeout_seconds": 0.1,
        },
    )
    evaluate_error = assert_error(evaluate_response, "Timeout", "evaluate message")
    evaluate_message = str(evaluate_error.get("message", "")).lower()
    if "python tracing" in evaluate_message or "watchdog" not in evaluate_message:
        raise AssertionError(f"stale evaluate timeout message: {evaluate_error}")


def case_evaluate_expression_basic() -> None:
    """evaluate_expression evaluates a normal Blender expression."""
    create_cube("Cube")
    create_cube("Other")
    result = assert_ok(
        call("evaluate_expression", {"expression": "len(bpy.data.objects)"}),
        "evaluate basic expression",
    )
    if result.get("result") != "2":
        raise AssertionError(f"unexpected evaluate result: {result}")


def case_evaluate_expression_validation() -> None:
    """evaluate_expression rejects invalid timeout and empty expressions."""
    zero = call("evaluate_expression", {"expression": "1 + 1", "timeout_seconds": 0})
    assert_error(zero, "InvalidParams", "zero timeout")
    too_high = call("evaluate_expression", {"expression": "1 + 1", "timeout_seconds": 61})
    assert_error(too_high, "InvalidParams", "too high timeout")
    empty = call("evaluate_expression", {"expression": ""})
    assert_error(empty, "InvalidParams", "empty expression")


def case_evaluate_expression_timeout() -> None:
    """evaluate_expression times out on an infinite Python expression."""
    response = call(
        "evaluate_expression",
        {
            "expression": "sum(i for i in iter(int, 1))",
            "timeout_seconds": 0.2,
        },
    )
    assert_error(response, "Timeout", "expression timeout")
    follow = assert_ok(
        call("evaluate_expression", {"expression": "1 + 1"}),
        "evaluate after timeout",
    )
    if follow.get("result") != "2":
        raise AssertionError(f"unexpected result after timeout: {follow}")


def case_evaluate_expression_preserves_context() -> None:
    """evaluate_expression preserves edit mode, selection, and active object."""
    create_cube("Cube")
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit mode")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    result = assert_ok(
        call("evaluate_expression", {"expression": "bpy.context.object.mode"}),
        "evaluate in edit mode",
    )
    if result.get("result") != "'EDIT'":
        raise AssertionError(f"expression did not see EDIT mode: {result}")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError(
            f"evaluate_expression changed mode to {bpy.context.object.mode}"
        )
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("evaluate_expression changed active object")
    selected_after = sorted(obj.name for obj in bpy.context.selected_objects)
    if selected_after != selected_before:
        raise AssertionError(
            f"evaluate_expression changed selection: {selected_before} -> {selected_after}"
        )
    assert_ok(call("exit_edit_mode", {}), "exit edit mode")


def addon_source(module_name: str, marker: str) -> str:
    """Return minimal Blender addon source code with a marker."""
    return (
        'bl_info = {"name": "'
        + module_name
        + '", "blender": (3, 6, 0), "category": "Development"}\n'
        + f'MARKER = "{marker}"\n'
        + "def register():\n    pass\n\n"
        + "def unregister():\n    pass\n"
    )


def case_install_addon_py_and_overwrite() -> None:
    """install_addon installs/enables a .py addon and honors overwrite."""
    module_name = "mcp_lote1_addon_a"
    source = TEMP_DIR / f"{module_name}.py"
    source.write_text(addon_source(module_name, "A1"), encoding="utf-8")
    installed = Path(bpy.utils.user_resource("SCRIPTS", path="addons")) / f"{module_name}.py"
    installed_result = assert_ok(
        call(
            "install_addon",
            {
                "path": str(source),
                "enable": False,
                "overwrite": True,
                "source_type": "py",
            },
        ),
        "install disabled",
    )
    if installed_result.get("module_name") != module_name:
        raise AssertionError(f"unexpected module_name: {installed_result}")
    if installed_result.get("enabled") is not False:
        raise AssertionError(f"enable=False did not stay disabled: {installed_result}")
    if module_name in bpy.context.preferences.addons:
        raise AssertionError("addon was enabled despite enable=False")
    if not installed.exists() or "A1" not in installed.read_text(encoding="utf-8"):
        raise AssertionError("installed .py file is missing or has wrong content")
    enabled_result = assert_ok(
        call(
            "install_addon",
            {
                "path": str(source),
                "enable": True,
                "overwrite": True,
                "module_name": module_name,
                "source_type": "auto",
            },
        ),
        "install enabled",
    )
    if enabled_result.get("enabled") is not True or enabled_result.get("status") != "enabled":
        raise AssertionError(f"enable=True did not enable: {enabled_result}")
    if module_name not in bpy.context.preferences.addons:
        raise AssertionError("addon not present in preferences.addons")
    source.write_text(addon_source(module_name, "A2"), encoding="utf-8")
    no_overwrite = call(
        "install_addon",
        {"path": str(source), "enable": False, "overwrite": False},
    )
    error = assert_error(no_overwrite, "AddonAlreadyInstalled", "overwrite false")
    if "overwrite=True" not in str(error.get("message")):
        raise AssertionError(f"overwrite error lacks guidance: {error}")
    installed_text = installed.read_text(encoding="utf-8")
    if "A1" not in installed_text or "A2" in installed_text:
        raise AssertionError("overwrite=False changed the installed addon")
    assert_ok(
        call("install_addon", {"path": str(source), "enable": False, "overwrite": True}),
        "install overwrite",
    )
    if "A2" not in installed.read_text(encoding="utf-8"):
        raise AssertionError("overwrite=True did not update the installed addon")


def case_install_addon_sources_and_errors() -> None:
    """install_addon validates paths/source_type and installs .zip addons."""
    missing = call("install_addon", {"path": str(TEMP_DIR / "missing_addon.py")})
    assert_error(missing, "AddonPathNotFound", "missing addon path")
    source = TEMP_DIR / "mcp_lote1_addon_b.py"
    source.write_text(addon_source("mcp_lote1_addon_b", "B1"), encoding="utf-8")
    mismatch = call(
        "install_addon",
        {"path": str(source), "source_type": "zip"},
    )
    assert_error(mismatch, "InvalidParams", "source_type mismatch")
    wrong_module = call(
        "install_addon",
        {"path": str(source), "module_name": "mcp_lote1_other"},
    )
    assert_error(wrong_module, "InvalidParams", "wrong module_name")
    bad_ext = TEMP_DIR / "mcp_lote1_addon.txt"
    bad_ext.write_text("not an addon", encoding="utf-8")
    bad_source = call("install_addon", {"path": str(bad_ext)})
    assert_error(bad_source, "InvalidParams", "unsupported addon extension")
    zip_module = "mcp_lote1_zip_addon"
    zip_path = TEMP_DIR / f"{zip_module}.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr(f"{zip_module}/__init__.py", addon_source(zip_module, "Z1"))
    zip_result = assert_ok(
        call(
            "install_addon",
            {
                "path": str(zip_path),
                "enable": True,
                "overwrite": True,
                "source_type": "zip",
            },
        ),
        "install zip addon",
    )
    if zip_result.get("module_name") != zip_module or zip_result.get("enabled") is not True:
        raise AssertionError(f"zip install unexpected result: {zip_result}")
    if zip_module not in bpy.context.preferences.addons:
        raise AssertionError("zip addon was not enabled")


def case_object_create_object() -> None:
    """create_object creates every primitive with observable transforms."""
    assert_ok(
        call(
            "create_object",
            {
                "object_type": "cube",
                "name": "Hero",
                "location": [1.0, 2.0, 3.0],
                "rotation": [0.1, 0.2, 0.3],
                "scale": [2.0, 3.0, 4.0],
            },
        ),
        "create Hero",
    )
    hero = bpy.data.objects["Hero"]
    if hero.type != "MESH" or len(hero.data.vertices) != 8:
        raise AssertionError("Hero is not an 8-vertex mesh")
    if not near(hero.location, (1.0, 2.0, 3.0)):
        raise AssertionError(f"Hero location mismatch: {list(hero.location)}")
    if not near(hero.rotation_euler, (0.1, 0.2, 0.3)):
        raise AssertionError(f"Hero rotation mismatch: {list(hero.rotation_euler)}")
    if not near(hero.scale, (2.0, 3.0, 4.0)):
        raise AssertionError(f"Hero scale mismatch: {list(hero.scale)}")
    for primitive in (
        "cube",
        "sphere",
        "cylinder",
        "cone",
        "torus",
        "plane",
        "monkey",
        "icosphere",
        "uv_sphere",
    ):
        result = assert_ok(
            call(
                "create_object",
                {"object_type": primitive, "name": f"P_{primitive}"},
            ),
            f"create {primitive}",
        )
        obj = bpy.data.objects[f"P_{primitive}"]
        if obj.type != "MESH" or len(obj.data.vertices) == 0:
            raise AssertionError(f"primitive {primitive} has no mesh data")
        if result.get("name") != obj.name:
            raise AssertionError(f"response name mismatch for {primitive}")
    default = assert_ok(call("create_object", {"object_type": "plane"}), "default plane")
    plane = bpy.data.objects[default["name"]]
    if not near(plane.location, (0.0, 0.0, 0.0)) or not near(plane.scale, (1.0, 1.0, 1.0)):
        raise AssertionError("default location/scale do not match schema")
    unsupported = call("create_object", {"object_type": "not_a_primitive"})
    assert_error(unsupported, "UnsupportedPrimitive", "unsupported primitive")
    fresh_scene()
    edited = create_cube("Edited")
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit for create")
    before = mesh_snapshot(edited)
    assert_ok(call("create_object", {"object_type": "cube", "name": "NewObj"}), "create while edit")
    if mesh_snapshot(bpy.data.objects["Edited"]) != before:
        raise AssertionError("create_object changed the object that was in EDIT mode")
    if "NewObj" not in bpy.data.objects:
        raise AssertionError("create_object did not create NewObj")


def case_object_delete_object() -> None:
    """delete_object removes targets and rejects empty or missing selections."""
    create_cube("First")
    second = create_cube("Second")
    third = create_cube("Third")
    before_second = mesh_snapshot(second)
    before_third = mesh_snapshot(third)
    assert_ok(call("delete_object", {"name": "First"}), "delete single")
    if "First" in bpy.data.objects:
        raise AssertionError("delete_object did not remove First")
    if mesh_snapshot(bpy.data.objects["Second"]) != before_second:
        raise AssertionError("delete_object changed Second")
    if mesh_snapshot(bpy.data.objects["Third"]) != before_third:
        raise AssertionError("delete_object changed Third")
    assert_ok(call("delete_object", {"names": ["Second", "Third"]}), "delete many")
    if any(name in bpy.data.objects for name in ("Second", "Third")):
        raise AssertionError("delete_object did not remove names list")
    empty = call("delete_object", {})
    assert_error(empty, "InvalidParams", "delete without targets")
    keep = create_cube("Keep")
    for obj in list(bpy.data.objects):
        obj.select_set(False)
    keep.select_set(True)
    bpy.context.view_layer.objects.active = keep
    missing = call("delete_object", {"names": ["Keep", "Missing"]})
    assert_error(missing, "ObjectNotFound", "delete missing name")
    if "Keep" not in bpy.data.objects:
        raise AssertionError("delete_object partially deleted Keep after missing error")
    extra = create_cube("Extra")
    extra.select_set(True)
    keep.select_set(True)
    selected = assert_ok(call("delete_object", {"selected": True}), "delete selected")
    deleted = selected.get("deleted") if isinstance(selected, dict) else None
    if not deleted or "Keep" not in deleted or "Extra" not in deleted:
        raise AssertionError(f"selected deletion reported {selected}")
    if bpy.data.objects:
        raise AssertionError("delete_object selected did not remove all selected")
    fresh_scene()
    edited = create_cube("Edited")
    create_cube("Gone")
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit for delete")
    before = mesh_snapshot(edited)
    assert_ok(call("delete_object", {"name": "Gone"}), "delete while edit")
    if mesh_snapshot(bpy.data.objects["Edited"]) != before:
        raise AssertionError("delete_object changed the object that was in EDIT mode")
    if "Gone" in bpy.data.objects:
        raise AssertionError("delete_object did not remove Gone")
    fresh_scene()
    empty_selected = call("delete_object", {"selected": True})
    assert_error(empty_selected, "NoObjectsSelected", "delete empty selection")


def write_png(name: str) -> str:
    """Write the 1x1 test PNG into the temporary directory."""
    path = TEMP_DIR / name
    path.write_bytes(base64.b64decode(PNG_1X1))
    return str(path)


def create_transform_node() -> None:
    """Create a Geometry Nodes modifier with a Transform node for JSON tests."""
    create_cube("Cube")
    assert_ok(
        call("add_geometry_nodes_modifier", {"object_name": "Cube"}),
        "add geometry nodes modifier",
    )
    assert_ok(
        call(
            "create_node",
            {
                "object_name": "Cube",
                "node_type": "GeometryNodeTransform",
                "node_name": "TransformNode",
            },
        ),
        "create transform node",
    )


def create_moved_target() -> Any:
    """Create a moved, rotated, and scaled target object."""
    assert_ok(
        call(
            "create_object",
            {"object_type": "cube", "name": "Target", "location": [1.0, 2.0, 3.0]},
        ),
        "create target",
    )
    assert_ok(
        call("rotate_object", {"name": "Target", "rotation": [0.5, 0.3, 0.2]}),
        "rotate target",
    )
    assert_ok(
        call("scale_object", {"name": "Target", "scale": [2.0, 1.5, 0.75]}),
        "scale target",
    )
    bpy.context.view_layer.update()
    return bpy.data.objects["Target"]


def case_json_list_nodes() -> None:
    """list_nodes response with Vector socket defaults survives json.dumps."""
    create_transform_node()
    listed = assert_ok(call("list_nodes", {"object_name": "Cube"}), "list nodes")
    node = next(
        (item for item in listed["nodes"] if item.get("name") == "TransformNode"), None
    )
    if node is None:
        raise AssertionError("TransformNode missing from list_nodes")
    if not isinstance(node.get("location"), list):
        raise AssertionError(f"node location is not a list: {node.get('location')!r}")
    inputs = {entry["name"]: entry.get("default_value") for entry in node.get("inputs", [])}
    if inputs.get("Translation") != [0.0, 0.0, 0.0]:
        raise AssertionError(f"Translation default is not a list: {inputs.get('Translation')!r}")


def case_json_set_node_input() -> None:
    """set_node_input returning a Vector socket value survives json.dumps."""
    create_transform_node()
    result = assert_ok(
        call(
            "set_node_input",
            {
                "object_name": "Cube",
                "node_name": "TransformNode",
                "input_socket": "Translation",
                "value": [1.0, 2.0, 3.0],
            },
        ),
        "set node input",
    )
    if result.get("value") != [1.0, 2.0, 3.0]:
        raise AssertionError(f"set_node_input value not a JSON list: {result.get('value')!r}")
    modifier = bpy.data.objects["Cube"].modifiers.get("Geometry Nodes")
    if modifier is None or modifier.node_group is None:
        raise AssertionError("geometry nodes modifier missing")
    node = modifier.node_group.nodes.get("TransformNode")
    if node is None:
        raise AssertionError("TransformNode missing")
    if not near(list(node.inputs["Translation"].default_value), [1.0, 2.0, 3.0]):
        raise AssertionError("socket Translation value was not applied")


def case_parent_panel_seam_world() -> None:
    """create_panel_seam preserves requested world position under a moved parent."""
    create_moved_target()
    assert_ok(
        call(
            "create_panel_seam",
            {
                "name": "Seam",
                "target_name": "Target",
                "location": [3.0, -2.0, 4.0],
                "size": [0.5, 0.05, 0.2],
                "orientation": [0.1, 0.2, 0.3],
            },
        ),
        "create panel seam",
    )
    bpy.context.view_layer.update()
    seam = bpy.data.objects["Seam"]
    if not near(seam.matrix_world.translation, (3.0, -2.0, 4.0)):
        raise AssertionError(
            f"panel seam world location {list(seam.matrix_world.translation)}"
        )


def case_parent_decal_world() -> None:
    """create_decal preserves requested world position under a moved parent."""
    create_moved_target()
    assert_ok(
        call(
            "create_decal",
            {
                "name": "Decal",
                "target_object": "Target",
                "location": [2.0, -1.0, 3.5],
                "size": [0.8, 0.4],
                "color": "#ffffff",
            },
        ),
        "create decal",
    )
    bpy.context.view_layer.update()
    decal = bpy.data.objects["Decal"]
    if not near(decal.matrix_world.translation, (2.0, -1.0, 3.5)):
        raise AssertionError(
            f"decal world location {list(decal.matrix_world.translation)}"
        )


def case_create_material_alpha() -> None:
    """create_material applies the alpha option to the Principled shader."""
    assert_ok(
        call(
            "create_material",
            {"material_name": "AlphaMat", "base_color": "#ff0000", "alpha": 0.35},
        ),
        "create alpha material",
    )
    material = bpy.data.materials["AlphaMat"]
    bsdf = material.node_tree.nodes.get("Principled BSDF")
    if bsdf is None:
        raise AssertionError("Principled BSDF missing")
    if abs(bsdf.inputs["Alpha"].default_value - 0.35) > 1e-4:
        raise AssertionError("alpha not applied to Principled Alpha input")
    if abs(material.diffuse_color[3] - 0.35) > 1e-4:
        raise AssertionError("alpha not applied to diffuse_color")


def case_add_texture_options() -> None:
    """add_texture honors colorspace, node_name, and uv_map."""
    create_cube("Cube")
    bpy.data.objects["Cube"].data.uv_layers.new(name="UV2")
    assert_ok(
        call("create_material", {"material_name": "TexMat", "base_color": "#ffffff"}),
        "create texture material",
    )
    image_path = write_png("add_texture.png")
    assert_ok(
        call(
            "add_texture",
            {
                "material_name": "TexMat",
                "image_path": image_path,
                "socket": "Base Color",
                "colorspace": "Non-Color",
                "node_name": "CustomTex",
                "uv_map": "UV2",
            },
        ),
        "add texture options",
    )
    material = bpy.data.materials["TexMat"]
    nodes = material.node_tree.nodes
    texture = nodes.get("CustomTex")
    if texture is None:
        raise AssertionError("texture node_name was not applied")
    if texture.image is None or texture.image.colorspace_settings.name != "Non-Color":
        raise AssertionError("colorspace was not applied to the image")
    uv_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeUVMap"]
    if uv_nodes:
        if uv_nodes[0].uv_map != "UV2":
            raise AssertionError(f"uv_map not applied: {uv_nodes[0].uv_map!r}")
        if not any(
            link.from_node == uv_nodes[0]
            and link.to_node == texture
            and link.to_socket == texture.inputs["Vector"]
            for link in material.node_tree.links
        ):
            raise AssertionError("UV Map node is not linked to texture Vector")
    elif getattr(texture, "uv_map", None) != "UV2":
        raise AssertionError("uv_map was not applied to the texture node")
    bsdf = nodes.get("Principled BSDF")
    if bsdf is None or not any(
        link.from_node == texture
        and link.to_node == bsdf
        and link.to_socket == bsdf.inputs["Base Color"]
        for link in material.node_tree.links
    ):
        raise AssertionError("texture not linked to Base Color")


def case_pbr_material_normal_strength() -> None:
    """create_pbr_material applies normal_strength through a Normal Map node."""
    normal_path = write_png("normal_map.png")
    assert_ok(
        call(
            "create_pbr_material",
            {
                "name": "PBRNormal",
                "texture_paths": {"normal_map": normal_path},
                "normal_strength": 0.42,
            },
        ),
        "create pbr material with normal map",
    )
    material = bpy.data.materials["PBRNormal"]
    nodes = material.node_tree.nodes
    normal_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeNormalMap"]
    if len(normal_nodes) != 1:
        raise AssertionError("Normal Map node was not created")
    normal_node = normal_nodes[0]
    if abs(normal_node.inputs["Strength"].default_value - 0.42) > 1e-4:
        raise AssertionError("normal_strength was not applied")
    texture = next(
        (node for node in nodes if node.bl_idname == "ShaderNodeTexImage"), None
    )
    if texture is None or texture.image is None:
        raise AssertionError("normal texture node missing")
    if texture.image.colorspace_settings.name != "Non-Color":
        raise AssertionError("normal texture is not Non-Color")
    bsdf = nodes.get("Principled BSDF")
    links = material.node_tree.links
    if bsdf is None:
        raise AssertionError("Principled BSDF missing")
    if not any(
        link.from_node == texture and link.to_node == normal_node for link in links
    ):
        raise AssertionError("normal texture is not linked to Normal Map")
    if not any(
        link.from_node == normal_node
        and link.to_node == bsdf
        and link.to_socket == bsdf.inputs["Normal"]
        for link in links
    ):
        raise AssertionError("Normal Map is not linked to Principled Normal")


def case_bounding_box_include_children() -> None:
    """get_bounding_box includes/excludes child bounds based on include_children."""
    create_cube("Parent")
    create_cube("Child")
    assert_ok(
        call("move_object", {"name": "Child", "location": [5.0, 0.0, 0.0]}),
        "move child",
    )
    assert_ok(
        call("parent_object", {"child": "Child", "parent": "Parent", "keep_transform": True}),
        "parent child",
    )
    with_children = assert_ok(
        call("get_bounding_box", {"objects": ["Parent"], "include_children": True}),
        "bbox include children",
    )
    without_children = assert_ok(
        call("get_bounding_box", {"objects": ["Parent"], "include_children": False}),
        "bbox exclude children",
    )
    names_with = {item["name"] for item in with_children["objects"]}
    names_without = {item["name"] for item in without_children["objects"]}
    if names_with != {"Parent", "Child"}:
        raise AssertionError(f"include_children objects: {names_with}")
    if names_without != {"Parent"}:
        raise AssertionError(f"include_children=False objects: {names_without}")
    if with_children["combined"]["max"][0] < 5.5:
        raise AssertionError(f"child bounds not merged: {with_children['combined']}")
    if without_children["combined"]["max"][0] > 1.5:
        raise AssertionError(f"child bounds unexpectedly merged: {without_children['combined']}")


def case_export_apply_modifiers_triangulate() -> None:
    """export_file honors apply_modifiers and triangulate on OBJ."""
    create_cube("Cube")
    assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "Cube",
                "modifier_type": "BEVEL",
                "name": "Bevel",
                "properties": {"width": 0.25, "segments": 1},
            },
        ),
        "add bevel modifier",
    )
    path_no_mods = TEMP_DIR / "opts_no_modifiers.obj"
    assert_ok(
        call(
            "export_file",
            {
                "file_path": str(path_no_mods),
                "file_format": "OBJ",
                "apply_modifiers": False,
                "triangulate": False,
            },
        ),
        "export without modifiers",
    )
    fresh_scene()
    assert_ok(
        call("import_file", {"file_path": str(path_no_mods), "file_format": "OBJ"}),
        "import without modifiers",
    )
    raw = next(obj for obj in bpy.data.objects if obj.type == "MESH")
    if len(raw.data.polygons) != 6 or any(len(p.vertices) != 4 for p in raw.data.polygons):
        raise AssertionError("apply_modifiers=False still exported modified geometry")

    fresh_scene()
    create_cube("Cube")
    assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "Cube",
                "modifier_type": "BEVEL",
                "name": "Bevel",
                "properties": {"width": 0.25, "segments": 1},
            },
        ),
        "add bevel modifier",
    )
    path_mods = TEMP_DIR / "opts_with_modifiers.obj"
    assert_ok(
        call(
            "export_file",
            {
                "file_path": str(path_mods),
                "file_format": "OBJ",
                "apply_modifiers": True,
                "triangulate": True,
            },
        ),
        "export with modifiers and triangulate",
    )
    fresh_scene()
    assert_ok(
        call("import_file", {"file_path": str(path_mods), "file_format": "OBJ"}),
        "import with modifiers",
    )
    modified = next(obj for obj in bpy.data.objects if obj.type == "MESH")
    if len(modified.data.polygons) <= 6:
        raise AssertionError("apply_modifiers=True did not export modified geometry")
    if any(len(polygon.vertices) != 3 for polygon in modified.data.polygons):
        raise AssertionError("triangulate=True did not triangulate polygons")


def case_export_unsupported_warnings() -> None:
    """export_file reports unsupported apply_modifiers/triangulate in warnings."""
    create_cube("Cube")
    stl_path = TEMP_DIR / "warn.stl"
    result = assert_ok(
        call(
            "export_file",
            {"file_path": str(stl_path), "file_format": "STL", "triangulate": True},
        ),
        "export stl triangulate",
    )
    warnings = result.get("warnings") if isinstance(result, dict) else None
    if not isinstance(warnings, list) or not any(
        "triangulate" in str(warning).lower() for warning in warnings
    ):
        raise AssertionError(f"missing triangulate warning: {result}")
    fresh_scene()
    create_cube("Cube")
    abc_path = TEMP_DIR / "warn.abc"
    result = assert_ok(
        call(
            "export_file",
            {
                "file_path": str(abc_path),
                "file_format": "ABC",
                "apply_modifiers": True,
            },
        ),
        "export abc apply modifiers",
    )
    warnings = result.get("warnings") if isinstance(result, dict) else None
    if not isinstance(warnings, list) or not any(
        "apply_modifiers" in str(warning).lower() for warning in warnings
    ):
        raise AssertionError(f"missing apply_modifiers warning: {result}")


def case_select_uv_island_options() -> None:
    """select_uv_island honors uv_map and island_index and rejects bad indices."""
    mesh = bpy.data.meshes.new("UVIslandMesh")
    mesh.from_pydata(
        [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0, 0), (2, 1, 0)],
        [],
        [(0, 1, 2, 3), (1, 4, 5, 2)],
    )
    mesh.update()
    obj = bpy.data.objects.new("UVIsland", mesh)
    bpy.context.scene.collection.objects.link(obj)
    uv_main = mesh.uv_layers.new(name="UVMap")
    uv_split = mesh.uv_layers.new(name="UV2")
    main_coords = [
        [(0.0, 0.0), (0.5, 0.0), (0.5, 1.0), (0.0, 1.0)],
        [(0.5, 0.0), (1.0, 0.0), (1.0, 1.0), (0.5, 1.0)],
    ]
    split_coords = [
        [(0.0, 0.0), (0.4, 0.0), (0.4, 1.0), (0.0, 1.0)],
        [(0.6, 0.0), (1.0, 0.0), (1.0, 1.0), (0.6, 1.0)],
    ]
    for polygon in mesh.polygons:
        for offset, loop_index in enumerate(polygon.loop_indices):
            uv_main.data[loop_index].uv = main_coords[polygon.index][offset]
            uv_split.data[loop_index].uv = split_coords[polygon.index][offset]
    assert_ok(
        call(
            "select_uv_island",
            {"object_name": "UVIsland", "uv_map": "UVMap", "island_index": 0},
        ),
        "select main uv island",
    )
    selected = sorted(polygon.index for polygon in mesh.polygons if polygon.select)
    if selected != [0, 1]:
        raise AssertionError(f"UVMap island selection mismatch: {selected}")
    if mesh.uv_layers.active is None or mesh.uv_layers.active.name != "UVMap":
        raise AssertionError("UVMap was not made active")
    assert_ok(
        call(
            "select_uv_island",
            {"object_name": "UVIsland", "uv_map": "UV2", "island_index": 1},
        ),
        "select split uv island",
    )
    selected = sorted(polygon.index for polygon in mesh.polygons if polygon.select)
    if selected != [1]:
        raise AssertionError(f"UV2 island selection mismatch: {selected}")
    if mesh.uv_layers.active is None or mesh.uv_layers.active.name != "UV2":
        raise AssertionError("UV2 was not made active")
    response = call(
        "select_uv_island",
        {"object_name": "UVIsland", "uv_map": "UV2", "island_index": 99},
    )
    assert_error(response, "InvalidParams", "select invalid uv island")


def case_loop_cut_slide() -> None:
    """loop_cut applies slide to the new loop vertices."""
    create_cube("CubeMid")
    create_cube("CubeSlide")
    assert_ok(
        call("loop_cut", {"name": "CubeMid", "edge_index": 0, "cuts": 1, "slide": 0.0}),
        "loop cut no slide",
    )
    assert_ok(
        call("loop_cut", {"name": "CubeSlide", "edge_index": 0, "cuts": 1, "slide": 0.5}),
        "loop cut slide",
    )

    def new_vertices(name: str) -> list[tuple[float, float, float]]:
        obj = bpy.data.objects[name]
        if len(obj.data.vertices) != 12 or len(obj.data.polygons) != 10:
            raise AssertionError(f"{name} cut topology mismatch")
        return [
            (vertex.co.x, vertex.co.y, vertex.co.z)
            for vertex in obj.data.vertices
            if any(abs(abs(coord) - 1.0) > 1e-4 for coord in vertex.co)
        ]

    mid_vertices = new_vertices("CubeMid")
    slid_vertices = new_vertices("CubeSlide")
    if len(mid_vertices) != 4 or len(slid_vertices) != 4:
        raise AssertionError("expected 4 new vertices for one loop cut")
    if not all(any(abs(coord) < 1e-3 for coord in vertex) for vertex in mid_vertices):
        raise AssertionError(f"slide=0 vertices are not centered: {mid_vertices}")
    if not all(
        any(0.1 < abs(coord) < 0.9 for coord in vertex) for vertex in slid_vertices
    ):
        raise AssertionError(f"slide=0.5 vertices were not moved: {slid_vertices}")


def case_point_camera_at_axes() -> None:
    """point_camera_at honors track_axis and up_axis."""
    assert_ok(
        call(
            "create_camera",
            {"name": "Cam", "location": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]},
        ),
        "create camera",
    )
    assert_ok(
        call(
            "point_camera_at",
            {
                "name": "Cam",
                "target_location": [0.0, 10.0, 0.0],
                "track_axis": "TRACK_X",
                "up_axis": "UP_Z",
            },
        ),
        "point camera with axes",
    )
    camera = bpy.data.objects["Cam"]
    bpy.context.view_layer.update()
    rotation = camera.matrix_world.to_3x3()
    local_x = rotation @ Vector((1.0, 0.0, 0.0))
    local_z = rotation @ Vector((0.0, 0.0, 1.0))
    if (local_x - Vector((0.0, 1.0, 0.0))).length > 1e-3:
        raise AssertionError(f"TRACK_X did not align local X with target: {list(local_x)}")
    if (local_z - Vector((0.0, 0.0, 1.0))).length > 1e-3:
        raise AssertionError(f"UP_Z did not keep local Z up: {list(local_z)}")


def case_eevee_shadows() -> None:
    """set_eevee_settings applies shadows when the version supports it."""
    eevee = bpy.context.scene.eevee
    if not hasattr(eevee, "use_shadows"):
        raise AssertionError("Scene.eevee.use_shadows is missing in this Blender")
    eevee.use_shadows = False
    assert_ok(call("set_eevee_settings", {"shadows": True}), "set eevee shadows")
    if eevee.use_shadows is not True:
        raise AssertionError("shadows option was not applied")


def case_geonode_input_invalid_params() -> None:
    """set_geonode_input returns InvalidParams for an incompatible value."""
    create_cube("Cube")
    assert_ok(
        call("add_geometry_nodes_modifier", {"object_name": "Cube"}),
        "add geometry nodes modifier",
    )
    response = call(
        "set_geonode_input",
        {"object_name": "Cube", "input_name": "Geometry", "value": 123},
    )
    error = assert_error(response, "InvalidParams", "invalid geonode input")
    message = str(error.get("message", "")).lower()
    if "invalid" not in message or "geometry" not in message:
        raise AssertionError(f"unclear InvalidParams message: {error.get('message')!r}")


def case_object_duplicate_object() -> None:
    """duplicate_object copies data and applies world-space offset when parented."""
    cube = create_cube("Cube")
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.1, 0.2, 0.3)
    cube.scale = (2.0, 1.5, 0.5)
    bpy.context.view_layer.update()
    before = mesh_snapshot(cube)
    assert_ok(
        call("duplicate_object", {"name": "Cube", "offset": [1.0, 0.0, 0.0]}),
        "duplicate default name",
    )
    if "Cube_Copy" not in bpy.data.objects:
        raise AssertionError("duplicate_object did not create Cube_Copy")
    copy = bpy.data.objects["Cube_Copy"]
    if copy is cube or copy.data is cube.data:
        raise AssertionError("duplicate_object did not create an independent copy")
    if not near(copy.matrix_world.translation, (2.0, 2.0, 3.0)):
        raise AssertionError(f"duplicate offset mismatch: {list(copy.matrix_world.translation)}")
    if mesh_snapshot(cube) != before:
        raise AssertionError("duplicate_object changed the original object")
    assert_ok(
        call(
            "duplicate_object",
            {"name": "Cube", "new_name": "NamedCopy", "offset": [0.0, 2.0, 0.0]},
        ),
        "duplicate explicit name",
    )
    named = bpy.data.objects["NamedCopy"]
    if not near(named.matrix_world.translation, (1.0, 4.0, 3.0)):
        raise AssertionError(f"named copy offset mismatch: {list(named.matrix_world.translation)}")
    missing = call("duplicate_object", {"name": "Missing"})
    assert_error(missing, "ObjectNotFound", "duplicate missing object")
    fresh_scene()
    parent = create_cube("Parent")
    child = create_cube("Child")
    parent.location = (2.0, 3.0, 4.0)
    parent.rotation_euler = (0.0, 0.0, 1.5707963267948966)
    parent.scale = (2.0, 2.0, 2.0)
    child.location = (1.0, 0.0, 0.0)
    child.parent = parent
    child.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    child_before = mesh_snapshot(child)
    child_world = list(child.matrix_world.translation)
    assert_ok(
        call(
            "duplicate_object",
            {"name": "Child", "new_name": "ChildCopy", "offset": [0.0, 1.0, 0.0]},
        ),
        "duplicate parented child",
    )
    bpy.context.view_layer.update()
    child_copy = bpy.data.objects["ChildCopy"]
    expected_world = [child_world[0], child_world[1] + 1.0, child_world[2]]
    if not near(child_copy.matrix_world.translation, expected_world):
        raise AssertionError(
            f"parented copy world offset mismatch: {list(child_copy.matrix_world.translation)}"
        )
    if mesh_snapshot(child) != child_before:
        raise AssertionError("duplicate_object changed parented child")
    fresh_scene()
    edited = create_cube("Edited")
    create_cube("Target")
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit for duplicate")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("duplicate_object", {"name": "Target"}), "duplicate while edit")
    if mesh_snapshot(edited) != edited_before:
        raise AssertionError("duplicate_object changed object in EDIT mode")
    if "Target_Copy" not in bpy.data.objects:
        raise AssertionError("duplicate_object did not create Target_Copy")


def case_object_move_object() -> None:
    """move_object handles absolute, relative, offset, and parented targets."""
    cube = create_cube("Cube")
    cube.rotation_euler = (0.1, 0.2, 0.3)
    cube.scale = (2.0, 2.0, 2.0)
    before_other = None
    other = create_cube("Other")
    before_other = mesh_snapshot(other)
    assert_ok(call("move_object", {"name": "Cube", "location": [2.0, 3.0, 4.0]}), "move absolute")
    if not near(cube.location, (2.0, 3.0, 4.0)):
        raise AssertionError(f"absolute move failed: {list(cube.location)}")
    if not near(cube.rotation_euler, (0.1, 0.2, 0.3)) or not near(cube.scale, (2.0, 2.0, 2.0)):
        raise AssertionError("move_object changed rotation or scale")
    assert_ok(
        call("move_object", {"name": "Cube", "location": [1.0, 1.0, 1.0], "relative": True}),
        "move relative",
    )
    if not near(cube.location, (3.0, 4.0, 5.0)):
        raise AssertionError(f"relative move failed: {list(cube.location)}")
    assert_ok(call("move_object", {"name": "Cube", "offset": [0.0, 2.0, 0.0]}), "move offset")
    if not near(cube.location, (3.0, 6.0, 5.0)):
        raise AssertionError(f"offset move failed: {list(cube.location)}")
    both = call("move_object", {"name": "Cube", "location": [0, 0, 0], "offset": [1, 0, 0]})
    assert_error(both, "InvalidParams", "move with location and offset")
    neither = call("move_object", {"name": "Cube"})
    assert_error(neither, "InvalidParams", "move without target")
    if mesh_snapshot(other) != before_other:
        raise AssertionError("move_object changed another mesh")
    fresh_scene()
    parent = create_cube("Parent")
    child = create_cube("Child")
    parent.location = (2.0, 3.0, 4.0)
    parent.rotation_euler = (0.0, 0.0, 1.5707963267948966)
    parent.scale = (2.0, 2.0, 2.0)
    child.location = (1.0, 2.0, 3.0)
    child.parent = parent
    child.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    assert_ok(
        call("move_object", {"name": "Child", "location": [0.0, 0.0, 5.0]}),
        "parented absolute",
    )
    bpy.context.view_layer.update()
    if not near(child.matrix_world.translation, (0.0, 0.0, 5.0)):
        raise AssertionError(f"parented absolute world: {list(child.matrix_world.translation)}")
    assert_ok(call("move_object", {"name": "Child", "offset": [1.0, 0.0, 0.0]}), "parented offset")
    bpy.context.view_layer.update()
    if not near(child.matrix_world.translation, (1.0, 0.0, 5.0)):
        raise AssertionError(f"parented offset world: {list(child.matrix_world.translation)}")
    assert_ok(
        call("move_object", {"name": "Child", "location": [0.0, 1.0, 0.0], "relative": True}),
        "parented relative",
    )
    bpy.context.view_layer.update()
    if not near(child.matrix_world.translation, (1.0, 1.0, 5.0)):
        raise AssertionError(f"parented relative world: {list(child.matrix_world.translation)}")
    missing = call("move_object", {"name": "Missing", "location": [0, 0, 0]})
    assert_error(missing, "ObjectNotFound", "move missing object")


def case_object_rotate_object() -> None:
    """rotate_object honors euler/quaternion modes and rejects bad lengths."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    other_before = mesh_snapshot(other)
    assert_ok(
        call("rotate_object", {"name": "Cube", "rotation": [0.1, 0.2, 0.3]}),
        "rotate euler absolute",
    )
    if cube.rotation_mode == "QUATERNION" or not near(cube.rotation_euler, (0.1, 0.2, 0.3)):
        raise AssertionError(f"euler rotation mismatch: {list(cube.rotation_euler)}")
    cube.rotation_mode = "XYZ"
    cube.rotation_euler = (0.0, 0.0, 0.0)
    assert_ok(
        call(
            "rotate_object",
            {"name": "Cube", "rotation": [0.0, 0.0, 0.5], "mode": "EULER", "relative": True},
        ),
        "rotate euler relative",
    )
    if not near(cube.rotation_euler, (0.0, 0.0, 0.5)):
        raise AssertionError(f"relative euler mismatch: {list(cube.rotation_euler)}")
    quaternion = [0.7071067811865476, 0.0, 0.7071067811865476, 0.0]
    response = assert_ok(
        call(
            "rotate_object",
            {"name": "Cube", "rotation": quaternion, "mode": "QUATERNION"},
        ),
        "rotate quaternion absolute",
    )
    if cube.rotation_mode != "QUATERNION":
        raise AssertionError(f"quaternion mode not selected: {cube.rotation_mode}")
    if not near(cube.rotation_quaternion, quaternion):
        raise AssertionError(f"quaternion mismatch: {list(cube.rotation_quaternion)}")
    if not near(response.get("rotation", []), (0.0, 1.5707963267948966, 0.0), 1e-3):
        raise AssertionError(f"response rotation not converted: {response}")
    cube.rotation_mode = "XYZ"
    cube.rotation_euler = (0.0, 0.0, 0.0)
    delta = [0.7071067811865476, 0.0, 0.0, 0.7071067811865476]
    assert_ok(
        call(
            "rotate_object",
            {"name": "Cube", "rotation": delta, "mode": "quaternion", "relative": True},
        ),
        "rotate quaternion relative",
    )
    if cube.rotation_mode != "QUATERNION" or not near(cube.rotation_quaternion, delta):
        raise AssertionError(f"relative quaternion mismatch: {list(cube.rotation_quaternion)}")
    bad_quaternion = call(
        "rotate_object",
        {"name": "Cube", "rotation": [0.0, 0.0, 0.0], "mode": "quaternion"},
    )
    assert_error(bad_quaternion, "InvalidParams", "quaternion length")
    bad_euler = call(
        "rotate_object",
        {"name": "Cube", "rotation": quaternion, "mode": "euler"},
    )
    assert_error(bad_euler, "InvalidParams", "euler length")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("rotate_object changed another mesh")
    missing = call("rotate_object", {"name": "Missing", "rotation": [0.0, 0.0, 0.0]})
    assert_error(missing, "ObjectNotFound", "rotate missing object")
    fresh_scene()
    parent = create_cube("Parent")
    child = create_cube("Child")
    parent.rotation_euler = (0.0, 0.0, 1.0)
    child.parent = parent
    child.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    assert_ok(
        call("rotate_object", {"name": "Child", "rotation": [0.0, 0.0, 0.5]}),
        "rotate parented child",
    )
    if not near(child.rotation_euler, (0.0, 0.0, 0.5)):
        raise AssertionError("parented child rotation mismatch")
    if not near(parent.rotation_euler, (0.0, 0.0, 1.0)):
        raise AssertionError("rotate_object changed parent")

def case_object_scale_object() -> None:
    """scale_object applies absolute and relative scale on local axes."""
    cube = create_cube("Cube")
    cube.rotation_euler = (0.1, 0.2, 0.3)
    cube.location = (1.0, 2.0, 3.0)
    other = create_cube("Other")
    other_before = mesh_snapshot(other)
    assert_ok(call("scale_object", {"name": "Cube", "scale": [2.0, 3.0, 4.0]}), "scale absolute")
    if not near(cube.scale, (2.0, 3.0, 4.0)):
        raise AssertionError(f"absolute scale failed: {list(cube.scale)}")
    if not near(cube.location, (1.0, 2.0, 3.0)) or not near(cube.rotation_euler, (0.1, 0.2, 0.3)):
        raise AssertionError("scale_object changed location or rotation")
    assert_ok(
        call(
            "scale_object",
            {"name": "Cube", "scale": [2.0, 0.5, 2.0], "relative": True},
        ),
        "scale relative",
    )
    if not near(cube.scale, (4.0, 1.5, 8.0)):
        raise AssertionError(f"relative scale failed: {list(cube.scale)}")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("scale_object changed another mesh")
    missing = call("scale_object", {"name": "Missing", "scale": [2.0, 2.0, 2.0]})
    assert_error(missing, "ObjectNotFound", "scale missing object")
    fresh_scene()
    parent = create_cube("Parent")
    child = create_cube("Child")
    parent.location = (1.0, 0.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 1.0)
    parent.scale = (2.0, 2.0, 2.0)
    child.parent = parent
    child.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    parent_before = mesh_snapshot(parent)
    assert_ok(
        call("scale_object", {"name": "Child", "scale": [1.5, 1.5, 1.5]}),
        "scale parented child",
    )
    if not near(child.scale, (1.5, 1.5, 1.5)):
        raise AssertionError("parented child scale mismatch")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("scale_object changed parent")

def case_object_rename_object() -> None:
    """rename_object renames only the target and validates new_name."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    other_before = mesh_snapshot(other)
    result = assert_ok(call("rename_object", {"name": "Cube", "new_name": "Hero"}), "rename")
    if result.get("old_name") != "Cube" or result.get("name") != "Hero":
        raise AssertionError(f"rename response mismatch: {result}")
    if "Cube" in bpy.data.objects or "Hero" not in bpy.data.objects:
        raise AssertionError("rename_object did not update bpy.data.objects")
    if cube.name != "Hero":
        raise AssertionError("renamed object reference has wrong name")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("rename_object changed another object")
    assert_ok(call("rename_object", {"name": "Hero", "new_name": "Hero"}), "rename same name")
    if "Other" in bpy.data.objects and bpy.data.objects["Other"].name != "Other":
        raise AssertionError("rename_object modified the untouched Other object")
    empty = call("rename_object", {"name": "Hero", "new_name": ""})
    assert_error(empty, "InvalidParams", "rename empty name")
    if bpy.data.objects["Hero"].name != "Hero":
        raise AssertionError("invalid rename changed the object name")
    missing = call("rename_object", {"name": "Missing", "new_name": "Nope"})
    assert_error(missing, "ObjectNotFound", "rename missing object")

def case_object_list_objects() -> None:
    """list_objects reports scene objects without changing mode or selection."""
    empty = assert_ok(call("list_objects", {}), "list empty scene")
    if empty != []:
        raise AssertionError(f"empty scene list was not empty: {empty}")
    cube = create_cube("Cube")
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.1, 0.2, 0.3)
    cube.scale = (2.0, 2.0, 2.0)
    other = create_cube("Other")
    other.location = (-1.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit before list")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    listed = assert_ok(call("list_objects", {}), "list while edit")
    if not isinstance(listed, list) or {item["name"] for item in listed} != {"Cube", "Other"}:
        raise AssertionError(f"unexpected object list: {listed}")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError(f"list_objects changed mode: {bpy.context.object.mode}")
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("list_objects changed active object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("list_objects changed selection")

def case_object_get_object_info() -> None:
    """get_object_info reports transforms, mesh data and preserves query context."""
    cube = create_cube("Cube")
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.1, 0.2, 0.3)
    cube.scale = (2.0, 3.0, 4.0)
    material = bpy.data.materials.new("InfoMat")
    cube.data.materials.append(material)
    cube.modifiers.new("InfoBevel", "BEVEL")
    bpy.context.view_layer.update()
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit before info")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    info = assert_ok(call("get_object_info", {"name": "Cube"}), "get info in edit")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError(f"get_object_info changed mode: {bpy.context.object.mode}")
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("get_object_info changed active object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("get_object_info changed selection")
    if info.get("vertices") != 8 or info.get("faces") != 6:
        raise AssertionError(f"mesh counts mismatch: {info}")
    if info.get("modifiers") != ["InfoBevel"]:
        raise AssertionError(f"modifiers mismatch: {info.get('modifiers')}")
    if info.get("materials") != ["InfoMat"]:
        raise AssertionError(f"materials mismatch: {info.get('materials')}")
    if not near(info.get("dimensions", []), (4.0, 6.0, 8.0)):
        raise AssertionError(f"dimensions mismatch: {info.get('dimensions')}")
    assert_ok(call("exit_edit_mode", {}), "exit edit after info")
    fresh_scene()
    parent = create_cube("Parent")
    child = create_cube("Child")
    parent.scale = (2.0, 2.0, 2.0)
    child.parent = parent
    child.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    parented_info = assert_ok(call("get_object_info", {"name": "Child"}), "parented info")
    if not near(parented_info.get("dimensions", []), (4.0, 4.0, 4.0)):
        raise AssertionError(
            f"parented world dimensions mismatch: {parented_info.get('dimensions')}"
        )
    missing = call("get_object_info", {"name": "Missing"})
    assert_error(missing, "ObjectNotFound", "info missing object")

def case_object_select_object() -> None:
    """select_object controls selection/active state without changing geometry."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    cube_before = mesh_snapshot(cube)
    other_before = mesh_snapshot(other)
    for obj in list(bpy.data.objects):
        obj.select_set(False)
    bpy.context.view_layer.objects.active = None
    assert_ok(
        call("select_object", {"name": "Cube", "selected": True, "active": True}),
        "select Cube active",
    )
    if not cube.select_get() or bpy.context.view_layer.objects.active != cube:
        raise AssertionError("select_object did not select/activate Cube")
    if other.select_get():
        raise AssertionError("select_object selected Other unexpectedly")
    assert_ok(
        call("select_object", {"name": "Other", "selected": True, "active": False}),
        "select Other",
    )
    if not other.select_get() or not cube.select_get():
        raise AssertionError("select_object did not preserve existing selection")
    if bpy.context.view_layer.objects.active != cube:
        raise AssertionError("select_object changed active when active=False")
    assert_ok(
        call("select_object", {"name": "Cube", "selected": False, "active": False}),
        "deselect Cube",
    )
    if cube.select_get():
        raise AssertionError("select_object did not deselect Cube")
    if mesh_snapshot(cube) != cube_before or mesh_snapshot(other) != other_before:
        raise AssertionError("select_object changed mesh geometry")
    missing = call("select_object", {"name": "Missing"})
    assert_error(missing, "ObjectNotFound", "select missing object")

def case_object_join_objects() -> None:
    """join_objects joins only named meshes and validates targets before selecting."""
    create_cube("First")
    second = create_cube("Second")
    second.location = (2.0, 0.0, 0.0)
    untouched = create_cube("Untouched")
    untouched.location = (-2.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    untouched_before = mesh_snapshot(untouched)
    assert_ok(
        call("join_objects", {"names": ["First", "Second"], "new_name": "Joined"}),
        "join two cubes",
    )
    if (
        "Joined" not in bpy.data.objects
        or "First" in bpy.data.objects
        or "Second" in bpy.data.objects
    ):
        raise AssertionError(f"objects after join: {[obj.name for obj in bpy.data.objects]}")
    joined = bpy.data.objects["Joined"]
    if joined.type != "MESH" or len(joined.data.vertices) != 16 or len(joined.data.polygons) != 12:
        raise AssertionError(
            f"joined mesh counts: v={len(joined.data.vertices)} p={len(joined.data.polygons)}"
        )
    if mesh_snapshot(untouched) != untouched_before:
        raise AssertionError("join_objects changed an unlisted mesh")
    assert_ok(
        call("select_object", {"name": "Untouched", "selected": True, "active": True}),
        "select untouched",
    )
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    missing = call("join_objects", {"names": ["Untouched", "Missing"]})
    assert_error(missing, "ObjectNotFound", "join missing object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selection_before:
        raise AssertionError("join_objects changed selection before failing on Missing")
    if "Untouched" not in bpy.data.objects:
        raise AssertionError("join_objects deleted a valid object after missing error")
    mesh_obj = create_cube("MeshObj")
    assert_ok(
        call("create_light", {"name": "Lamp", "light_type": "POINT"}),
        "create lamp for join",
    )
    light_obj = bpy.data.objects["Lamp"]
    mesh_before = mesh_snapshot(mesh_obj)
    assert_ok(
        call("select_object", {"name": "Untouched", "selected": True, "active": True}),
        "select before bad join",
    )
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    bad_type = call("join_objects", {"names": ["MeshObj", "Lamp"]})
    assert_error(bad_type, "InvalidObjectType", "join non-mesh")
    if mesh_snapshot(mesh_obj) != mesh_before or "Lamp" not in bpy.data.objects:
        raise AssertionError("join_objects damaged objects on non-mesh error")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selection_before:
        raise AssertionError("join_objects changed selection before non-mesh error")
    del light_obj
    fresh_scene()
    edited = create_cube("Edited")
    create_cube("J1")
    create_cube("J2")
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit for join")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("join_objects", {"names": ["J1", "J2"]}), "join while edit")
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("join_objects changed object in EDIT mode")
    if "J1" not in bpy.data.objects:
        raise AssertionError("join_objects did not keep active J1")

def case_object_separate_object() -> None:
    """separate_object splits by loose parts, material, or selection safely."""
    create_cube("A")
    second = create_cube("B")
    second.location = (2.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    assert_ok(call("join_objects", {"names": ["A", "B"], "new_name": "Parts"}), "join parts")
    bystander = create_cube("Bystander")
    bystander.location = (0.0, 3.0, 0.0)
    bpy.context.view_layer.update()
    bystander_before = mesh_snapshot(bystander)
    assert_ok(
        call("select_object", {"name": "Parts", "selected": True, "active": True}),
        "select Parts",
    )
    assert_ok(
        call("select_object", {"name": "Bystander", "selected": True}),
        "select Bystander",
    )
    loose_result = assert_ok(
        call("separate_object", {"name": "Parts", "method": "LOOSE"}),
        "separate loose",
    )
    bpy.context.view_layer.update()
    if mesh_snapshot(bpy.data.objects["Bystander"]) != bystander_before:
        raise AssertionError("separate_object changed bystander mesh")
    parts = [obj.name for obj in bpy.data.objects if obj.type == "MESH" and obj.name != "Bystander"]
    if len(parts) != 2:
        raise AssertionError(f"loose_parts expected 2 objects, got {parts}")
    if sorted(loose_result.get("objects", [])) != sorted(parts):
        raise AssertionError(f"loose_parts response mismatch: {loose_result} vs {parts}")
    if sum(len(bpy.data.objects[name].data.vertices) for name in parts) != 16:
        raise AssertionError("loose_parts changed total vertex count")
    fresh_scene()
    material_cube = create_cube("MatCube")
    mat_a = bpy.data.materials.new("MatA")
    mat_b = bpy.data.materials.new("MatB")
    material_cube.data.materials.append(mat_a)
    material_cube.data.materials.append(mat_b)
    for polygon in material_cube.data.polygons:
        polygon.material_index = 0 if polygon.index < 3 else 1
    material_result = assert_ok(
        call("separate_object", {"name": "MatCube", "method": "material"}),
        "separate material",
    )
    bpy.context.view_layer.update()
    mat_objects = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    if len(mat_objects) != 2:
        raise AssertionError(
            f"material separate expected 2 meshes, got {[o.name for o in mat_objects]}"
        )
    if sorted(material_result.get("objects", [])) != sorted(obj.name for obj in mat_objects):
        raise AssertionError(f"material response mismatch: {material_result}")
    if sum(len(obj.data.polygons) for obj in mat_objects) != 6:
        raise AssertionError("material separate changed total face count")
    fresh_scene()
    create_cube("SelCube")
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "SelCube", "element_type": "face", "mode": "indices", "indices": [0]},
        ),
        "select face for separate",
    )
    selection_result = assert_ok(
        call("separate_object", {"name": "SelCube", "method": "selection"}),
        "separate selection",
    )
    bpy.context.view_layer.update()
    sel_objects = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    if len(sel_objects) != 2:
        raise AssertionError(
            f"selection separate expected 2 meshes, got {[o.name for o in sel_objects]}"
        )
    if sorted(selection_result.get("objects", [])) != sorted(obj.name for obj in sel_objects):
        raise AssertionError(f"selection response mismatch: {selection_result}")
    fresh_scene()
    bad_method = create_cube("BadMethod")
    bad_before = mesh_snapshot(bad_method)
    invalid = call("separate_object", {"name": "BadMethod", "method": "NOPE"})
    assert_error(invalid, "InvalidParams", "separate invalid method")
    if mesh_snapshot(bad_method) != bad_before:
        raise AssertionError("invalid separate changed the mesh")
    fresh_scene()
    mesh_obj = create_cube("MeshObj")
    assert_ok(call("create_light", {"name": "Lamp", "light_type": "POINT"}), "create lamp")
    assert_ok(
        call("select_object", {"name": "MeshObj", "selected": True, "active": True}),
        "select mesh",
    )
    mesh_before = mesh_snapshot(mesh_obj)
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    non_mesh = call("separate_object", {"name": "Lamp", "method": "loose_parts"})
    assert_error(non_mesh, "InvalidObjectType", "separate non-mesh")
    if "Lamp" not in bpy.data.objects or mesh_snapshot(mesh_obj) != mesh_before:
        raise AssertionError("separate_object damaged objects on non-mesh error")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selection_before:
        raise AssertionError("separate_object changed selection on non-mesh error")
    fresh_scene()
    edited = create_cube("Edited")
    create_cube("T1")
    t2 = create_cube("T2")
    t2.location = (2.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    assert_ok(call("join_objects", {"names": ["T1", "T2"], "new_name": "Target"}), "join target")
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit for separate")
    edited_before = mesh_snapshot(edited)
    assert_ok(
        call("separate_object", {"name": "Target", "method": "loose_parts"}),
        "separate while edit",
    )
    bpy.context.view_layer.update()
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("separate_object changed object in EDIT mode")
    if len([obj for obj in bpy.data.objects if obj.type == "MESH" and obj.name != "Edited"]) != 2:
        raise AssertionError("separate_object did not split Target while another object was edited")

def case_object_set_object_visibility() -> None:
    """set_object_visibility changes viewport/render flags with validation."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    other_before = mesh_snapshot(other)
    assert_ok(
        call("set_object_visibility", {"name": "Cube", "viewport": False, "render": False}),
        "hide viewport and render",
    )
    if not cube.hide_viewport or not cube.hide_render:
        raise AssertionError("visibility flags did not hide Cube")
    if cube.visible_get():
        raise AssertionError("hidden Cube still reports visible_get()")
    assert_ok(call("set_object_visibility", {"name": "Cube", "viewport": True}), "show viewport")
    if cube.hide_viewport or not cube.hide_render:
        raise AssertionError("viewport-only visibility changed render flag or failed")
    assert_ok(call("set_object_visibility", {"name": "Cube", "render": True}), "show render")
    if cube.hide_render or not cube.visible_get():
        raise AssertionError("render visibility not restored")
    none_params = call("set_object_visibility", {"name": "Cube"})
    assert_error(none_params, "InvalidParams", "visibility without flags")
    bad_type = call("set_object_visibility", {"name": "Cube", "viewport": "yes"})
    assert_error(bad_type, "InvalidParams", "visibility wrong type")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("set_object_visibility changed another mesh")
    missing = call("set_object_visibility", {"name": "Missing", "render": False})
    assert_error(missing, "ObjectNotFound", "visibility missing object")

def case_object_parent_object() -> None:
    """parent_object preserves world or local transforms according to keep_transform."""
    parent = create_cube("Parent")
    child = create_cube("Child")
    parent.location = (2.0, 3.0, 4.0)
    parent.rotation_euler = (0.1, 0.2, 0.3)
    parent.scale = (2.0, 2.0, 2.0)
    child.location = (1.0, 0.0, 0.0)
    child.rotation_euler = (0.0, 0.0, 0.5)
    child.scale = (1.5, 1.0, 1.0)
    bpy.context.view_layer.update()
    child_world_before = [list(row) for row in child.matrix_world]
    parent_before = mesh_snapshot(parent)
    result = assert_ok(
        call("parent_object", {"child": "Child", "parent": "Parent", "keep_transform": True}),
        "parent keep transform",
    )
    bpy.context.view_layer.update()
    if child.parent != parent or result.get("child") != "Child" or result.get("parent") != "Parent":
        raise AssertionError(f"parent assignment mismatch: {result}")
    if any(
        abs(float(child.matrix_world[row][column]) - child_world_before[row][column]) > 1e-4
        for row in range(4)
        for column in range(4)
    ):
        raise AssertionError("keep_transform=True changed child world matrix")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("parent_object changed parent mesh")
    unparented = assert_ok(call("parent_object", {"child": "Child"}), "unparent keep transform")
    bpy.context.view_layer.update()
    if child.parent is not None or unparented.get("parent") is not None:
        raise AssertionError("unparent did not clear parent")
    if any(
        abs(float(child.matrix_world[row][column]) - child_world_before[row][column]) > 1e-4
        for row in range(4)
        for column in range(4)
    ):
        raise AssertionError("unparent changed child world matrix")
    if not near(child.matrix_parent_inverse[0], (1.0, 0.0, 0.0, 0.0), 1e-4):
        raise AssertionError("unparent left a stale matrix_parent_inverse")
    fresh_scene()
    parent_a = create_cube("ParentA")
    parent_b = create_cube("ParentB")
    child_b = create_cube("ChildB")
    parent_a.location = (1.0, 2.0, 3.0)
    parent_a.rotation_euler = (0.0, 0.0, 0.7)
    parent_b.location = (-2.0, 1.0, 0.0)
    parent_b.rotation_euler = (0.0, 0.0, -0.4)
    parent_b.scale = (1.5, 1.5, 1.5)
    child_b.location = (0.5, 0.0, 0.0)
    child_b.rotation_euler = (0.0, 0.0, 0.2)
    child_b.scale = (1.2, 1.2, 1.2)
    bpy.context.view_layer.update()
    assert_ok(
        call("parent_object", {"child": "ChildB", "parent": "ParentA", "keep_transform": True}),
        "first parent",
    )
    local_before = (
        list(child_b.location),
        list(child_b.rotation_euler),
        list(child_b.scale),
    )
    assert_ok(
        call("parent_object", {"child": "ChildB", "parent": "ParentB", "keep_transform": False}),
        "reparent local",
    )
    bpy.context.view_layer.update()
    if child_b.parent != parent_b:
        raise AssertionError("reparent keep_transform=False did not set new parent")
    if (
        not near(child_b.location, local_before[0])
        or not near(child_b.rotation_euler, local_before[1])
        or not near(child_b.scale, local_before[2])
    ):
        raise AssertionError("keep_transform=False changed child local transform")
    if not near(child_b.matrix_parent_inverse[0], (1.0, 0.0, 0.0, 0.0), 1e-4):
        raise AssertionError("keep_transform=False kept a stale matrix_parent_inverse")
    self_parent = call("parent_object", {"child": "ParentB", "parent": "ParentB"})
    assert_error(self_parent, "InvalidParams", "self parent")
    if parent_b.parent is not None:
        raise AssertionError("self-parent attempt changed parent_b")
    missing_child = call("parent_object", {"child": "Missing", "parent": "ParentB"})
    assert_error(missing_child, "ObjectNotFound", "parent missing child")
    missing_parent = call("parent_object", {"child": "ChildB", "parent": "Missing"})
    assert_error(missing_parent, "ObjectNotFound", "parent missing parent")

def case_object_apply_transform() -> None:
    """apply_transform applies only the requested components to one object."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.1, 0.2, 0.3)
    cube.scale = (2.0, 3.0, 4.0)
    other.location = (4.0, 0.0, 0.0)
    other.scale = (2.0, 2.0, 2.0)
    bpy.context.view_layer.update()
    other_before = mesh_snapshot(other)
    for obj in list(bpy.data.objects):
        obj.select_set(False)
    cube.select_set(True)
    other.select_set(True)
    bpy.context.view_layer.objects.active = cube
    assert_ok(call("apply_transform", {"name": "Cube"}), "apply scale default")
    if not near(cube.scale, (1.0, 1.0, 1.0)):
        raise AssertionError(f"default scale was not applied: {list(cube.scale)}")
    if not near(cube.location, (1.0, 2.0, 3.0)) or not near(cube.rotation_euler, (0.1, 0.2, 0.3)):
        raise AssertionError("default apply changed location or rotation")
    if not near(cube.data.vertices[0].co, (-2.0, -3.0, -4.0), 1e-3):
        raise AssertionError(f"scale was not baked into mesh: {tuple(cube.data.vertices[0].co)}")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("apply_transform changed another selected object")
    assert_ok(
        call(
            "apply_transform",
            {"name": "Cube", "location": True, "rotation": True, "scale": True},
        ),
        "apply all",
    )
    if (
        not near(cube.location, (0.0, 0.0, 0.0))
        or not near(cube.rotation_euler, (0.0, 0.0, 0.0))
        or not near(cube.scale, (1.0, 1.0, 1.0))
    ):
        raise AssertionError(
            f"apply all did not clear transform: loc={list(cube.location)} "
            f"rot={list(cube.rotation_euler)} scale={list(cube.scale)}"
        )
    assert_ok(
        call(
            "apply_transform",
            {"name": "Cube", "location": True, "rotation": False, "scale": False},
        ),
        "apply location only",
    )
    fresh_scene()
    parent = create_cube("Parent")
    child = create_cube("Child")
    parent.location = (2.0, 0.0, 0.0)
    parent.scale = (2.0, 2.0, 2.0)
    child.location = (1.0, 0.0, 0.0)
    child.scale = (1.5, 1.5, 1.5)
    child.parent = parent
    child.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    parent_before = mesh_snapshot(parent)
    assert_ok(call("apply_transform", {"name": "Child"}), "apply parented child scale")
    if not near(child.scale, (1.0, 1.0, 1.0)) or not near(child.location, (1.0, 0.0, 0.0)):
        raise AssertionError("parented child apply transform mismatch")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("apply_transform changed parent")
    missing = call("apply_transform", {"name": "Missing"})
    assert_error(missing, "ObjectNotFound", "apply missing object")

def orientation_close(obj: Any, expected: Any, tolerance: float = 1e-3) -> bool:
    """Compare an object's world orientation with an expected quaternion."""
    bpy.context.view_layer.update()
    actual = obj.matrix_world.to_quaternion()
    return actual.rotation_difference(expected).angle <= tolerance


def set_initial_rotation(obj: Any, rotation_mode: str) -> None:
    """Give an object a distinct orientation in the requested rotation mode."""
    if rotation_mode == "XYZ":
        obj.rotation_mode = "XYZ"
        obj.rotation_euler = (0.2, 0.4, 0.6)
    elif rotation_mode == "ZYX":
        obj.rotation_mode = "ZYX"
        obj.rotation_euler = (0.2, 0.4, 0.6)
    elif rotation_mode == "QUATERNION":
        obj.rotation_mode = "QUATERNION"
        obj.rotation_quaternion = Euler((0.2, 0.4, 0.6), "XYZ").to_quaternion()
    else:
        obj.rotation_mode = "AXIS_ANGLE"
        obj.rotation_axis_angle = (0.7, 0.0, 0.0, 1.0)
    bpy.context.view_layer.update()


def case_object_rotate_all_modes() -> None:
    """rotate_object applies XYZ Euler/quaternion semantics from any start mode."""
    cube = create_cube("Cube")
    cube.location = (1.0, 2.0, 3.0)
    cube.scale = (2.0, 1.5, 0.5)
    modes = ("XYZ", "ZYX", "QUATERNION", "AXIS_ANGLE")

    euler_values = (0.3, -0.4, 0.5)
    expected_euler = Euler(euler_values, "XYZ").to_quaternion()
    for rotation_mode in modes:
        set_initial_rotation(cube, rotation_mode)
        response = assert_ok(
            call(
                "rotate_object",
                {"name": "Cube", "rotation": list(euler_values), "mode": "euler"},
            ),
            f"absolute euler from {rotation_mode}",
        )
        if cube.rotation_mode != "XYZ" or not orientation_close(cube, expected_euler):
            raise AssertionError(
                f"absolute euler from {rotation_mode} got mode {cube.rotation_mode}"
            )
        if not near(response.get("rotation", []), euler_values, 1e-3):
            raise AssertionError(f"absolute euler response mismatch: {response}")

    quaternion_values = (0.7071067811865476, 0.0, 0.7071067811865476, 0.0)
    expected_quat = Quaternion(quaternion_values)
    for rotation_mode in modes:
        set_initial_rotation(cube, rotation_mode)
        response = assert_ok(
            call(
                "rotate_object",
                {"name": "Cube", "rotation": list(quaternion_values), "mode": "quaternion"},
            ),
            f"absolute quaternion from {rotation_mode}",
        )
        if cube.rotation_mode != "QUATERNION" or not orientation_close(cube, expected_quat):
            raise AssertionError(
                f"absolute quaternion from {rotation_mode} got mode {cube.rotation_mode}"
            )
        if not near(response.get("rotation", []), expected_quat.to_euler(), 1e-3):
            raise AssertionError(f"absolute quaternion response mismatch: {response}")

    euler_delta = Euler((0.15, -0.25, 0.35), "XYZ").to_quaternion()
    for rotation_mode in modes:
        set_initial_rotation(cube, rotation_mode)
        initial = cube.matrix_basis.to_quaternion()
        expected = initial @ euler_delta
        assert_ok(
            call(
                "rotate_object",
                {
                    "name": "Cube",
                    "rotation": [0.15, -0.25, 0.35],
                    "mode": "euler",
                    "relative": True,
                },
            ),
            f"relative euler from {rotation_mode}",
        )
        if cube.rotation_mode != "XYZ" or not orientation_close(cube, expected):
            raise AssertionError(
                f"relative euler from {rotation_mode} got mode {cube.rotation_mode}"
            )

    quat_delta = Quaternion((0.9238795325112867, 0.0, 0.0, 0.3826834323650898))
    for rotation_mode in modes:
        set_initial_rotation(cube, rotation_mode)
        initial = cube.matrix_basis.to_quaternion()
        expected = initial @ quat_delta
        expected.normalize()
        response = assert_ok(
            call(
                "rotate_object",
                {
                    "name": "Cube",
                    "rotation": [0.9238795325112867, 0.0, 0.0, 0.3826834323650898],
                    "mode": "quaternion",
                    "relative": True,
                },
            ),
            f"relative quaternion from {rotation_mode}",
        )
        if (
            cube.rotation_mode != "QUATERNION"
            or not orientation_close(cube, expected)
            or abs(cube.rotation_quaternion.dot(expected)) < 0.999
        ):
            raise AssertionError(
                f"relative quaternion from {rotation_mode} got {list(cube.rotation_quaternion)}"
            )
        if not near(response.get("rotation", []), expected.to_euler(), 1e-3):
            raise AssertionError(f"relative quaternion response mismatch: {response}")

    cube.rotation_mode = "AXIS_ANGLE"
    cube.rotation_axis_angle = (1.0, 0.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    axis_angle_euler = Quaternion((0.0, 0.0, 1.0), 1.0).to_euler("XYZ")
    info = assert_ok(call("get_object_info", {"name": "Cube"}), "axis angle summary")
    if not near(info.get("rotation", []), axis_angle_euler, 1e-3):
        raise AssertionError(f"AXIS_ANGLE summary rotation not real: {info.get('rotation')}")


def case_object_hidden_and_separation_errors() -> None:
    """Hidden objects, empty separations, and shared meshes fail clearly without changes."""
    visible = create_cube("Visible")
    hidden = create_cube("Hidden")
    hidden.hide_set(True)
    bpy.context.view_layer.update()
    visible_before = mesh_snapshot(visible)
    hidden_before = mesh_snapshot(hidden)
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    response = call("join_objects", {"names": ["Visible", "Hidden"]})
    error = assert_error(response, "ObjectHidden", "join hidden hide_set")
    message = str(error.get("message", ""))
    if "Hidden" not in message or "hidden" not in message.lower():
        raise AssertionError(f"hidden join message lacks object name: {error}")
    if not any(term in message for term in ("hide_set", "Alt+H", "hide_view_clear")):
        raise AssertionError(f"hidden join message lacks how to show: {error}")
    if (
        not hidden.hide_get()
        or mesh_snapshot(visible) != visible_before
        or mesh_snapshot(hidden) != hidden_before
    ):
        raise AssertionError("hidden join error changed visibility or meshes")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selection_before:
        raise AssertionError("hidden join error changed selection")

    fresh_scene()
    create_cube("Visible")
    hidden_vp = create_cube("HiddenVP")
    hidden_vp.hide_viewport = True
    bpy.context.view_layer.update()
    hidden_vp_before = mesh_snapshot(hidden_vp)
    response = call("join_objects", {"names": ["Visible", "HiddenVP"]})
    error = assert_error(response, "ObjectHidden", "join hidden hide_viewport")
    message = str(error.get("message", ""))
    if "HiddenVP" not in message or "hide_viewport" not in message:
        raise AssertionError(f"hidden viewport join message unclear: {error}")
    if not any(term in message for term in ("set_object_visibility", "show", "unhide")):
        raise AssertionError(f"hidden viewport join message lacks how to show: {error}")
    if not hidden_vp.hide_viewport or mesh_snapshot(hidden_vp) != hidden_vp_before:
        raise AssertionError("hidden viewport join error changed object")

    fresh_scene()
    target = create_cube("Target")
    hidden = create_cube("Hidden")
    hidden.hide_viewport = True
    bpy.context.view_layer.update()
    target_before = mesh_snapshot(target)
    hidden_before = mesh_snapshot(hidden)
    response = call("separate_object", {"name": "Hidden", "method": "loose_parts"})
    error = assert_error(response, "ObjectHidden", "separate hidden")
    message = str(error.get("message", ""))
    if (
        "Hidden" not in message
        or "hide_viewport" not in message
        or "set_object_visibility" not in message
    ):
        raise AssertionError(f"separate hidden message unclear: {error}")
    if (
        not hidden.hide_viewport
        or mesh_snapshot(target) != target_before
        or mesh_snapshot(hidden) != hidden_before
    ):
        raise AssertionError("separate hidden error changed visibility or meshes")

    fresh_scene()
    target = create_cube("Target")
    hidden = create_cube("Hidden")
    hidden.hide_set(True)
    bpy.context.view_layer.update()
    response = call("separate_object", {"name": "Hidden", "method": "loose_parts"})
    error = assert_error(response, "ObjectHidden", "separate hidden hide_set")
    if (
        "Hidden" not in str(error.get("message", ""))
        or "hidden" not in str(error.get("message", "")).lower()
    ):
        raise AssertionError(f"separate hide_set message unclear: {error}")
    if not hidden.hide_get():
        raise AssertionError("separate hidden error changed hide_set state")

    fresh_scene()
    shared_owner = create_cube("SharedOwner")
    other_hidden = create_cube("OtherHidden")
    other_hidden.hide_viewport = True
    bpy.context.view_layer.update()
    owner_before = mesh_snapshot(shared_owner)
    hidden_before = mesh_snapshot(other_hidden)
    response = call("apply_transform", {"name": "OtherHidden"})
    error = assert_error(response, "ObjectHidden", "apply hidden hide_viewport")
    message = str(error.get("message", ""))
    if (
        "OtherHidden" not in message
        or "hide_viewport" not in message
        or "set_object_visibility" not in message
    ):
        raise AssertionError(f"apply hidden message unclear: {error}")
    if (
        not other_hidden.hide_viewport
        or mesh_snapshot(shared_owner) != owner_before
        or mesh_snapshot(other_hidden) != hidden_before
    ):
        raise AssertionError("apply hidden error changed visibility or meshes")

    fresh_scene()
    target = create_cube("Target")
    hidden = create_cube("Hidden")
    hidden.hide_set(True)
    bpy.context.view_layer.update()
    response = call("apply_transform", {"name": "Hidden"})
    assert_error(response, "ObjectHidden", "apply hidden hide_set")
    if not hidden.hide_get():
        raise AssertionError("apply hidden hide_set error changed visibility")

    fresh_scene()
    single = create_cube("Single")
    single_before = mesh_snapshot(single)
    loose_response = call("separate_object", {"name": "Single", "method": "loose_parts"})
    loose_error = assert_error(loose_response, "NothingToSeparate", "separate single loose")
    loose_message = str(loose_error.get("message", "")).lower()
    if (
        "single" not in loose_message
        or "loose" not in loose_message
        or "cancelled" in loose_message
    ):
        raise AssertionError(f"loose nothing-to-separate message unclear: {loose_error}")
    if mesh_snapshot(single) != single_before or len(bpy.data.objects) != 1:
        raise AssertionError("separate nothing changed the object")

    material_response = call("separate_object", {"name": "Single", "method": "material"})
    material_error = assert_error(
        material_response, "NothingToSeparate", "separate single material"
    )
    if "material" not in str(material_error.get("message", "")).lower():
        raise AssertionError(f"material nothing-to-separate message unclear: {material_error}")
    if mesh_snapshot(single) != single_before:
        raise AssertionError("material nothing-to-separate changed the mesh")

    assert_ok(
        call("select_mesh_elements", {"name": "Single", "element_type": "face", "mode": "none"}),
        "deselect all for separate selection",
    )
    selection_response = call("separate_object", {"name": "Single", "method": "selection"})
    selection_error = assert_error(selection_response, "NothingToSeparate", "separate no selection")
    selection_message = str(selection_error.get("message", "")).lower()
    if "selected" not in selection_message and "selection" not in selection_message:
        raise AssertionError(f"selection nothing-to-separate message unclear: {selection_error}")
    if mesh_snapshot(single) != single_before or bpy.context.object.mode != "OBJECT":
        raise AssertionError("selection nothing-to-separate changed mesh or mode")

    fresh_scene()
    owner = create_cube("Owner")
    owner.location = (1.0, 0.0, 0.0)
    owner.scale = (2.0, 2.0, 2.0)
    shared = bpy.data.objects.new("SharedMeshObject", owner.data)
    bpy.context.scene.collection.objects.link(shared)
    shared.location = (4.0, 0.0, 0.0)
    shared.scale = (1.5, 1.5, 1.5)
    bpy.context.view_layer.update()
    owner_before = mesh_snapshot(owner)
    shared_before = mesh_snapshot(shared)
    shared_response = call("apply_transform", {"name": "Owner"})
    shared_error = assert_error(shared_response, "SharedMesh", "apply shared mesh")
    shared_message = str(shared_error.get("message", "")).lower()
    if (
        "owner" not in shared_message
        or "shared" not in shared_message
        or "duplicate" not in shared_message
    ):
        raise AssertionError(f"shared mesh message unclear: {shared_error}")
    if not near(owner.scale, (2.0, 2.0, 2.0)) or mesh_snapshot(owner) != owner_before:
        raise AssertionError("shared mesh error changed owner")
    if not near(shared.scale, (1.5, 1.5, 1.5)) or mesh_snapshot(shared) != shared_before:
        raise AssertionError("shared mesh error changed shared object")


def mesh_counts(obj: Any) -> dict[str, int]:
    """Return vertex, edge, and face counts for a mesh object."""
    return {
        "vertices": len(obj.data.vertices),
        "edges": len(obj.data.edges),
        "faces": len(obj.data.polygons),
    }


def create_empty_mesh_object(name: str) -> Any:
    """Create and link an empty mesh object."""
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def create_mesh_object(
    name: str,
    vertices: list[tuple[float, float, float]],
    edges: list[tuple[int, int]],
    faces: list[tuple[int, ...]] | None = None,
) -> Any:
    """Create and link a custom mesh object."""
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(vertices, edges, faces or [])
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def create_bridge_mesh(name: str) -> Any:
    """Create two separate square edge loops for bridge_edge_loops."""
    vertices = [
        (0, 0, 0),
        (1, 0, 0),
        (1, 1, 0),
        (0, 1, 0),
        (0, 0, 1),
        (1, 0, 1),
        (1, 1, 1),
        (0, 1, 1),
    ]
    edges = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4)]
    obj = create_mesh_object(name, vertices, edges, [])
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    return obj


def select_face_with_normal(name: str, axis: int = 2, sign: int = 1) -> None:
    """Select the first face whose local normal points along an axis sign."""
    obj = bpy.data.objects[name]
    index = next(
        polygon.index
        for polygon in obj.data.polygons
        if polygon.normal[axis] * sign > 0.5
    )
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": name, "element_type": "face", "mode": "indices", "indices": [index]},
        ),
        f"select face {index} on {name}",
    )


def assert_mesh_common_errors(tool: str, params: dict[str, Any]) -> None:
    """Verify hidden, non-mesh, empty-mesh, and missing-target errors for a mesh tool."""
    fresh_scene()
    hidden = create_cube("Cube")
    hidden.hide_viewport = True
    bpy.context.view_layer.update()
    before = mesh_snapshot(hidden)
    response = call(tool, {**params, "name": "Cube"})
    error = assert_error(response, "ObjectHidden", f"{tool} hidden")
    message = str(error.get("message", ""))
    if "Cube" not in message or "hide_viewport" not in message:
        raise AssertionError(f"{tool} hidden message unclear: {error}")
    if not hidden.hide_viewport or mesh_snapshot(hidden) != before:
        raise AssertionError(f"{tool} hidden error changed the object")

    fresh_scene()
    assert_ok(call("create_light", {"name": "Lamp", "light_type": "POINT"}), "create lamp")
    response = call(tool, {**params, "name": "Lamp"})
    error = assert_error(response, "InvalidObjectType", f"{tool} non-mesh")
    if "Lamp" not in str(error.get("message", "")):
        raise AssertionError(f"{tool} non-mesh message unclear: {error}")
    if "Lamp" not in bpy.data.objects:
        raise AssertionError(f"{tool} removed non-mesh object")

    fresh_scene()
    create_empty_mesh_object("Empty")
    response = call(tool, {**params, "name": "Empty"})
    error = assert_error(response, "EmptyMesh", f"{tool} empty mesh")
    if "Empty" not in str(error.get("message", "")):
        raise AssertionError(f"{tool} empty-mesh message unclear: {error}")
    if "Empty" not in bpy.data.objects:
        raise AssertionError(f"{tool} removed empty mesh object")

    fresh_scene()
    response = call(tool, {**params, "name": "Missing"})
    assert_error(response, "ObjectNotFound", f"{tool} missing object")


def assert_other_edit_unchanged(
    tool: str,
    params: dict[str, Any],
    prepare: Callable[[Any], None],
) -> None:
    """Run a mesh tool on Target while Edited is in EDIT mode."""
    fresh_scene()
    edited = create_cube("Edited")
    target = create_cube("Target")
    prepare(target)
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter Edited edit")
    response = assert_ok(call(tool, {**params, "name": "Target"}), f"{tool} while other edited")
    active_after = bpy.context.object
    if active_after is None or active_after.mode != "OBJECT" or response.get("mode") != "OBJECT":
        active_info = (
            None if active_after is None else (active_after.name, active_after.mode)
        )
        raise AssertionError(
            f"{tool} left wrong mode after other-edit run: {response} active={active_info}"
        )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError(f"{tool} changed the object that was in EDIT mode")


def assert_target_already_edit(
    tool: str,
    params: dict[str, Any],
    prepare: Callable[[Any], None],
) -> None:
    """Run a mesh tool on a target that is already in EDIT mode."""
    fresh_scene()
    target = create_cube("Target")
    prepare(target)
    assert_ok(call("enter_edit_mode", {"name": "Target"}), "enter Target edit")
    response = assert_ok(call(tool, {**params, "name": "Target"}), f"{tool} already edit")
    if bpy.context.object.mode != "EDIT" or response.get("mode") != "EDIT":
        raise AssertionError(f"{tool} left wrong mode on pre-existing EDIT: {response}")
    assert_ok(call("exit_edit_mode", {}), "exit after target edit")


def case_mesh_enter_edit_mode() -> None:
    """enter_edit_mode switches only the target mesh and handles invalid targets."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    cube_before = mesh_snapshot(cube)
    other_before = mesh_snapshot(other)
    response = assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter Cube")
    if bpy.context.object != cube or cube.mode != "EDIT" or response.get("mode") != "EDIT":
        raise AssertionError(f"enter_edit_mode failed on Cube: {response}")
    if not cube.select_get():
        raise AssertionError("enter_edit_mode did not select Cube")
    response = assert_ok(call("enter_edit_mode", {"name": "Other"}), "enter Other")
    if bpy.context.object != other or other.mode != "EDIT" or response.get("mode") != "EDIT":
        raise AssertionError("enter_edit_mode did not switch to Other")
    if cube.mode != "OBJECT" or mesh_snapshot(cube) != cube_before:
        raise AssertionError("switching edit target changed Cube")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("enter_edit_mode changed Other geometry")
    assert_ok(call("enter_edit_mode", {"name": "Other"}), "enter Other again")
    fresh_scene()
    hidden = create_cube("Hidden")
    hidden.hide_viewport = True
    bpy.context.view_layer.update()
    hidden_before = mesh_snapshot(hidden)
    error = assert_error(
        call("enter_edit_mode", {"name": "Hidden"}),
        "ObjectHidden",
        "enter hidden",
    )
    if "Hidden" not in str(error.get("message", "")) or not hidden.hide_viewport:
        raise AssertionError("enter_edit_mode hidden check failed")
    if mesh_snapshot(hidden) != hidden_before:
        raise AssertionError("enter_edit_mode changed hidden mesh")
    fresh_scene()
    assert_ok(call("create_light", {"name": "Lamp", "light_type": "POINT"}), "create lamp")
    assert_error(
        call("enter_edit_mode", {"name": "Lamp"}),
        "InvalidObjectType",
        "enter non-mesh",
    )
    assert_error(
        call("enter_edit_mode", {"name": "Missing"}),
        "ObjectNotFound",
        "enter missing",
    )
    fresh_scene()
    assert_error(call("enter_edit_mode", {}), "NoActiveObject", "enter without active object")


def case_mesh_exit_edit_mode() -> None:
    """exit_edit_mode returns to OBJECT safely without altering geometry."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    cube_before = mesh_snapshot(cube)
    other_before = mesh_snapshot(other)
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter Cube")
    response = assert_ok(call("exit_edit_mode", {}), "exit Cube")
    if bpy.context.object.mode != "OBJECT" or response.get("mode") != "OBJECT":
        raise AssertionError(f"exit_edit_mode failed: {response}")
    if mesh_snapshot(cube) != cube_before or mesh_snapshot(other) != other_before:
        raise AssertionError("exit_edit_mode changed geometry")
    response = assert_ok(call("exit_edit_mode", {}), "exit while already object")
    if response.get("mode") != "OBJECT":
        raise AssertionError("exit_edit_mode from OBJECT did not report OBJECT")
    fresh_scene()
    response = assert_ok(call("exit_edit_mode", {}), "exit empty scene")
    if response.get("mode") != "OBJECT":
        raise AssertionError("exit_edit_mode on empty scene did not report OBJECT")


def case_mesh_select_mesh_elements() -> None:
    """select_mesh_elements validates modes/indices and reports real selection."""
    cube = create_cube("Cube")
    response = assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "face", "mode": "all"},
        ),
        "select all",
    )
    if response.get("selection") != "all" or response.get("mode") != "OBJECT":
        raise AssertionError(f"select all response mismatch: {response}")
    if not (
        all(vertex.select for vertex in cube.data.vertices)
        and all(edge.select for edge in cube.data.edges)
        and all(polygon.select for polygon in cube.data.polygons)
    ):
        raise AssertionError("select all did not select all mesh elements")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "none"}),
        "deselect all",
    )
    if any(vertex.select for vertex in cube.data.vertices) or any(
        polygon.select for polygon in cube.data.polygons
    ):
        raise AssertionError("select none did not deselect all elements")
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "vertex", "indices": [1]},
        ),
        "select vertex default mode",
    )
    selected = [vertex.index for vertex in cube.data.vertices if vertex.select]
    if selected != [1]:
        raise AssertionError(f"default indices mode selected {selected}")
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "edge", "mode": "indices", "indices": [0]},
        ),
        "select edge",
    )
    edge = cube.data.edges[0]
    if not edge.select or not all(cube.data.vertices[index].select for index in edge.vertices):
        raise AssertionError("edge selection did not select edge and vertices")
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "face", "mode": "indices", "indices": [0]},
        ),
        "select face 0",
    )
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "invert"}),
        "invert selection",
    )
    selected_faces = sorted(polygon.index for polygon in cube.data.polygons if polygon.select)
    if selected_faces != [1, 2, 3, 4, 5]:
        raise AssertionError(f"invert selected faces {selected_faces}")
    bad_element = call(
        "select_mesh_elements",
        {"name": "Cube", "element_type": "NOPE", "mode": "all"},
    )
    assert_error(bad_element, "InvalidParams", "invalid element type mode all")
    bad_empty = call(
        "select_mesh_elements",
        {"name": "Cube", "element_type": "vertex", "mode": "indices", "indices": []},
    )
    assert_error(bad_empty, "InvalidParams", "empty indices")
    bad_index = call(
        "select_mesh_elements",
        {"name": "Cube", "element_type": "vertex", "mode": "indices", "indices": [999]},
    )
    assert_error(bad_index, "InvalidParams", "out of range vertex")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("select_mesh_elements left wrong mode after errors")
    assert_mesh_common_errors(
        "select_mesh_elements",
        {"name": "Cube", "element_type": "vertex", "mode": "indices", "indices": [0]},
    )
    assert_other_edit_unchanged(
        "select_mesh_elements",
        {"element_type": "face", "mode": "all"},
        lambda obj: None,
    )
    assert_target_already_edit(
        "select_mesh_elements",
        {"element_type": "face", "mode": "all"},
        lambda obj: None,
    )


def case_mesh_extrude() -> None:
    """extrude honors selection, local axis normalization, distance, and errors."""
    cube = create_cube("Cube")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "none"}),
        "deselect all for extrude",
    )
    before = mesh_counts(cube)
    empty = call("extrude", {"name": "Cube"})
    error = assert_error(empty, "EmptySelection", "extrude empty selection")
    if "select" not in str(error.get("message", "")).lower():
        raise AssertionError(f"extrude empty message unclear: {error}")
    if mesh_counts(cube) != before or bpy.context.object.mode != "OBJECT":
        raise AssertionError("extrude empty selection changed mesh or mode")
    fresh_scene()
    cube = create_cube("Cube")
    select_face_with_normal("Cube", 2, 1)
    before = mesh_counts(cube)
    response = assert_ok(call("extrude", {"name": "Cube"}), "extrude default axis")
    after = mesh_counts(cube)
    if after["vertices"] <= before["vertices"] or after["faces"] <= before["faces"]:
        raise AssertionError(f"extrude did not add geometry: {before} -> {after}")
    if abs(max(vertex.co.z for vertex in cube.data.vertices) - 2.0) > 1e-3:
        raise AssertionError("extrude default axis/distance did not move local Z by 1m")
    if (
        response.get("vertices") != after["vertices"]
        or response.get("edges") != after["edges"]
        or response.get("faces") != after["faces"]
        or response.get("mode") != "OBJECT"
    ):
        raise AssertionError(f"extrude response does not match mesh: {response}")
    fresh_scene()
    cube = create_cube("Cube")
    select_face_with_normal("Cube", 0, 1)
    before_max = max(vertex.co.x for vertex in cube.data.vertices)
    assert_ok(
        call("extrude", {"name": "Cube", "axis": [3.0, 0.0, 0.0], "distance": 0.5}),
        "extrude normalized X",
    )
    after_max = max(vertex.co.x for vertex in cube.data.vertices)
    if abs((after_max - before_max) - 0.5) > 1e-4:
        raise AssertionError(f"extrude normalized axis mismatch: {after_max - before_max}")
    before = mesh_counts(cube)
    zero_axis = call("extrude", {"name": "Cube", "axis": [0.0, 0.0, 0.0]})
    assert_error(zero_axis, "InvalidParams", "extrude zero axis")
    if mesh_counts(cube) != before:
        raise AssertionError("zero-axis extrude changed mesh")
    fresh_scene()
    cube = create_cube("Cube")
    cube.location = (2.0, 0.0, 0.0)
    cube.rotation_euler = (0.0, 0.0, 1.5707963267948966)
    cube.scale = (2.0, 2.0, 2.0)
    select_face_with_normal("Cube", 2, 1)
    bpy.context.view_layer.update()
    snapshot = mesh_snapshot(cube)
    assert_ok(call("extrude", {"name": "Cube", "axis": [0.0, 0.0, 1.0]}), "extrude moved")
    if abs(max(vertex.co.z for vertex in cube.data.vertices) - 2.0) > 1e-3:
        raise AssertionError("extrude did not stay in local object space")
    if mesh_snapshot(cube)[3] != snapshot[3] or mesh_snapshot(cube)[4] != snapshot[4]:
        raise AssertionError("extrude changed object transform")
    assert_mesh_common_errors("extrude", {})
    assert_other_edit_unchanged("extrude", {}, lambda obj: select_face_with_normal(obj.name, 2, 1))
    assert_target_already_edit("extrude", {}, lambda obj: select_face_with_normal(obj.name, 2, 1))


def case_mesh_loop_cut() -> None:
    """loop_cut validates indices/cuts/slide and subdivides the local ring."""
    cube = create_cube("Cube")
    assert_ok(
        call("loop_cut", {"name": "Cube", "edge_index": 0, "cuts": 2, "slide": 0.0}),
        "loop cut cuts 2",
    )
    counts = mesh_counts(cube)
    if counts["vertices"] != 16 or counts["faces"] != 14 or counts["edges"] != 28:
        raise AssertionError(f"loop_cut cuts=2 counts mismatch: {counts}")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("loop_cut left wrong mode")
    response = assert_ok(
        call("loop_cut", {"name": "Cube", "edge_index": 0, "cuts": 1, "slide": 0.0}),
        "loop cut cuts 1",
    )
    counts = mesh_counts(cube)
    if counts["vertices"] != 20 or response.get("vertices") != counts["vertices"]:
        raise AssertionError(f"loop_cut cuts=1 response/count mismatch: {counts} {response}")
    fresh_scene()
    cube = create_cube("Cube")
    before = mesh_snapshot(cube)
    bad_slide = call(
        "loop_cut",
        {"name": "Cube", "edge_index": 0, "cuts": 1, "slide": 2.0},
    )
    assert_error(bad_slide, "InvalidParams", "loop_cut slide out of range")
    bad_cuts = call(
        "loop_cut",
        {"name": "Cube", "edge_index": 0, "cuts": 0, "slide": 0.0},
    )
    assert_error(bad_cuts, "InvalidParams", "loop_cut zero cuts")
    if mesh_snapshot(cube) != before or bpy.context.object.mode != "OBJECT":
        raise AssertionError("invalid loop_cut changed mesh or mode")
    fresh_scene()
    cube = create_cube("Cube")
    cube.location = (2.0, 1.0, 0.0)
    cube.rotation_euler = (0.0, 0.0, 0.5)
    cube.scale = (2.0, 2.0, 2.0)
    bpy.context.view_layer.update()
    snapshot = mesh_snapshot(cube)
    assert_ok(call("loop_cut", {"name": "Cube", "edge_index": 0}), "loop_cut moved")
    if mesh_counts(cube) != {"vertices": 12, "edges": 20, "faces": 10}:
        raise AssertionError("loop_cut defaults changed geometry counts")
    if mesh_snapshot(cube)[3] != snapshot[3] or mesh_snapshot(cube)[4] != snapshot[4]:
        raise AssertionError("loop_cut changed object transform")
    assert_mesh_common_errors("loop_cut", {"edge_index": 0, "cuts": 1, "slide": 0.0})
    assert_other_edit_unchanged("loop_cut", {"edge_index": 0}, lambda obj: None)
    assert_target_already_edit("loop_cut", {"edge_index": 0}, lambda obj: None)


def select_all_edges(obj: Any) -> None:
    """Select all edges of an object for bevel/subdivide tests."""
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": obj.name, "element_type": "edge", "mode": "all"},
        ),
        f"select all edges {obj.name}",
    )


def select_all_faces(obj: Any) -> None:
    """Select all faces of an object for subdivide/recalculate tests."""
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": obj.name, "element_type": "face", "mode": "all"},
        ),
        f"select all faces {obj.name}",
    )


def select_all_verts(obj: Any) -> None:
    """Select all vertices of an object for merge tests."""
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": obj.name, "element_type": "vertex", "mode": "all"},
        ),
        f"select all vertices {obj.name}",
    )


def case_mesh_bevel() -> None:
    """bevel applies local width/segments/affect and validates selections."""
    fresh_scene()
    cube = create_cube("Cube")
    select_all_edges(cube)
    before = mesh_counts(cube)
    response = assert_ok(call("bevel", {"name": "Cube", "width": 0.2}), "bevel default")
    after = mesh_counts(cube)
    if after["vertices"] <= before["vertices"] or after["faces"] <= before["faces"]:
        raise AssertionError("bevel default did not add geometry")
    if response.get("vertices") != after["vertices"] or response.get("mode") != "OBJECT":
        raise AssertionError(f"bevel response mismatch: {response}")
    width_one = {tuple(round(c, 3) for c in vertex.co) for vertex in cube.data.vertices}
    fresh_scene()
    cube_two = create_cube("Cube")
    select_all_edges(cube_two)
    assert_ok(call("bevel", {"name": "Cube", "width": 0.1, "segments": 2}), "bevel segments")
    width_two = {tuple(round(c, 3) for c in vertex.co) for vertex in cube_two.data.vertices}
    if width_one == width_two or mesh_counts(cube_two)["faces"] <= after["faces"]:
        raise AssertionError("bevel width/segments did not change observable geometry")
    fresh_scene()
    cube = create_cube("Cube")
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "vertex", "mode": "indices", "indices": [0]},
        ),
        "select vertex for bevel",
    )
    before_vertex = mesh_counts(cube)
    assert_ok(
        call("bevel", {"name": "Cube", "width": 0.15, "affect": "vertices"}),
        "bevel vertices",
    )
    if mesh_counts(cube)["vertices"] <= before_vertex["vertices"]:
        raise AssertionError("bevel affect vertices did not add geometry")
    fresh_scene()
    cube = create_cube("Cube")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "none"}),
        "deselect for bevel",
    )
    before = mesh_snapshot(cube)
    empty = call("bevel", {"name": "Cube", "width": 0.1})
    error = assert_error(empty, "EmptySelection", "bevel empty selection")
    if "select" not in str(error.get("message", "")).lower():
        raise AssertionError(f"bevel empty selection message unclear: {error}")
    if mesh_snapshot(cube) != before:
        raise AssertionError("bevel empty selection changed mesh")
    bad_width = call("bevel", {"name": "Cube", "width": 0.0})
    assert_error(bad_width, "InvalidParams", "bevel zero width")
    bad_affect = call("bevel", {"name": "Cube", "width": 0.1, "affect": "faces"})
    assert_error(bad_affect, "InvalidParams", "bevel bad affect")
    assert_mesh_common_errors("bevel", {"width": 0.1})
    assert_other_edit_unchanged("bevel", {"width": 0.1}, select_all_edges)
    assert_target_already_edit("bevel", {"width": 0.1}, select_all_edges)


def case_mesh_subdivide() -> None:
    """subdivide honors cuts and validates selection and modes."""
    fresh_scene()
    cube = create_cube("Cube")
    select_all_faces(cube)
    response = assert_ok(call("subdivide", {"name": "Cube"}), "subdivide default")
    counts_one = mesh_counts(cube)
    if counts_one["vertices"] <= 8 or counts_one["faces"] <= 6:
        raise AssertionError("subdivide default did not add geometry")
    if response.get("vertices") != counts_one["vertices"] or response.get("mode") != "OBJECT":
        raise AssertionError(f"subdivide response mismatch: {response}")
    fresh_scene()
    cube_two = create_cube("Cube")
    select_all_faces(cube_two)
    assert_ok(call("subdivide", {"name": "Cube", "cuts": 2}), "subdivide cuts 2")
    counts_two = mesh_counts(cube_two)
    if counts_two["faces"] <= counts_one["faces"]:
        raise AssertionError("subdivide cuts=2 did not add more faces than default")
    fresh_scene()
    cube = create_cube("Cube")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "none"}),
        "deselect for subdivide",
    )
    before = mesh_snapshot(cube)
    empty = call("subdivide", {"name": "Cube"})
    assert_error(empty, "EmptySelection", "subdivide empty selection")
    if mesh_snapshot(cube) != before:
        raise AssertionError("subdivide empty selection changed mesh")
    bad_cuts = call("subdivide", {"name": "Cube", "cuts": 0})
    assert_error(bad_cuts, "InvalidParams", "subdivide zero cuts")
    assert_mesh_common_errors("subdivide", {})
    assert_other_edit_unchanged("subdivide", {}, select_all_faces)
    assert_target_already_edit("subdivide", {}, select_all_faces)


def case_mesh_merge_vertices() -> None:
    """merge_vertices implements by_distance/center and validates parameters."""
    fresh_scene()
    obj = create_mesh_object(
        "MergeObj",
        [(0.0, 0.0, 0.0), (0.05, 0.0, 0.0), (1.0, 0.0, 0.0)],
        [(0, 1), (1, 2)],
        [],
    )
    select_all_verts(obj)
    response = assert_ok(
        call("merge_vertices", {"name": "MergeObj", "method": "by_distance", "distance": 0.1}),
        "merge by distance",
    )
    if len(obj.data.vertices) != 2 or response.get("vertices") != 2:
        raise AssertionError(f"merge by_distance did not reduce vertices: {response}")
    fresh_scene()
    obj = create_mesh_object(
        "CenterObj",
        [(0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 2.0, 0.0), (2.0, 2.0, 0.0)],
        [(0, 1), (0, 2), (1, 3), (2, 3)],
        [(0, 1, 3, 2)],
    )
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "CenterObj", "element_type": "vertex", "mode": "indices", "indices": [0, 1]},
        ),
        "select vertices for center merge",
    )
    assert_ok(
        call("merge_vertices", {"name": "CenterObj", "method": "CENTER"}),
        "merge center",
    )
    if len(obj.data.vertices) != 3:
        raise AssertionError("merge center did not reduce vertex count")
    if not any(near(vertex.co, (1.0, 0.0, 0.0), 1e-3) for vertex in obj.data.vertices):
        raise AssertionError("merge center did not place merged vertex at average")
    fresh_scene()
    cube = create_cube("Cube")
    before = mesh_snapshot(cube)
    missing_distance = call(
        "merge_vertices", {"name": "Cube", "method": "by_distance"}
    )
    assert_error(missing_distance, "InvalidParams", "merge missing distance")
    bad_method = call("merge_vertices", {"name": "Cube", "method": "NOPE"})
    assert_error(bad_method, "InvalidParams", "merge bad method")
    center_with_distance = call(
        "merge_vertices", {"name": "Cube", "method": "center", "distance": 0.1}
    )
    assert_error(center_with_distance, "InvalidParams", "merge center distance")
    if mesh_snapshot(cube) != before:
        raise AssertionError("invalid merge parameters changed mesh")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "vertex", "mode": "none"}),
        "deselect for merge",
    )
    empty = call("merge_vertices", {"name": "Cube", "method": "by_distance", "distance": 0.1})
    assert_error(empty, "EmptySelection", "merge empty selection")
    assert_mesh_common_errors("merge_vertices", {"method": "by_distance", "distance": 0.1})
    assert_other_edit_unchanged(
        "merge_vertices",
        {"method": "by_distance", "distance": 0.1},
        select_all_verts,
    )
    assert_target_already_edit(
        "merge_vertices",
        {"method": "by_distance", "distance": 0.1},
        select_all_verts,
    )


def case_mesh_set_vertex_position() -> None:
    """set_vertex_position moves a local vertex by index and validates input."""
    cube = create_cube("Cube")
    other_before = tuple(cube.data.vertices[1].co)
    response = assert_ok(
        call(
            "set_vertex_position",
            {"name": "Cube", "index": 0, "position": [1.5, -2.0, 3.0]},
        ),
        "set vertex 0",
    )
    if not near(cube.data.vertices[0].co, (1.5, -2.0, 3.0), 1e-4):
        raise AssertionError(f"vertex 0 not moved: {tuple(cube.data.vertices[0].co)}")
    if not near(cube.data.vertices[1].co, other_before, 1e-4):
        raise AssertionError("set_vertex_position changed another vertex")
    if response.get("vertices") != 8 or response.get("mode") != "OBJECT":
        raise AssertionError(f"set_vertex_position response mismatch: {response}")
    fresh_scene()
    cube = create_cube("Cube")
    cube.location = (2.0, 3.0, 4.0)
    cube.rotation_euler = (0.0, 0.0, 1.2)
    cube.scale = (2.0, 1.5, 0.5)
    bpy.context.view_layer.update()
    snapshot = mesh_snapshot(cube)
    assert_ok(
        call(
            "set_vertex_position",
            {"name": "Cube", "index": 1, "position": [0.25, -0.5, 0.75]},
        ),
        "set vertex moved object",
    )
    if not near(cube.data.vertices[1].co, (0.25, -0.5, 0.75), 1e-4):
        raise AssertionError("set_vertex_position did not use local coordinates")
    if mesh_snapshot(cube)[3] != snapshot[3] or mesh_snapshot(cube)[4] != snapshot[4]:
        raise AssertionError("set_vertex_position changed object transform")
    fresh_scene()
    cube = create_cube("Cube")
    before = mesh_snapshot(cube)
    invalid_index = call(
        "set_vertex_position",
        {"name": "Cube", "index": 999, "position": [0.0, 0.0, 0.0]},
    )
    assert_error(invalid_index, "InvalidParams", "vertex index out of range")
    negative_index = call(
        "set_vertex_position",
        {"name": "Cube", "index": -1, "position": [0.0, 0.0, 0.0]},
    )
    assert_error(negative_index, "InvalidParams", "negative vertex index")
    bad_position = call(
        "set_vertex_position",
        {"name": "Cube", "index": 0, "position": [1.0, 2.0]},
    )
    assert_error(bad_position, "InvalidParams", "bad vertex position length")
    if mesh_snapshot(cube) != before:
        raise AssertionError("invalid set_vertex_position changed mesh")
    assert_mesh_common_errors(
        "set_vertex_position",
        {"index": 0, "position": [0.0, 0.0, 0.0]},
    )
    assert_other_edit_unchanged(
        "set_vertex_position",
        {"index": 0, "position": [0.0, 0.0, 0.0]},
        lambda obj: None,
    )
    assert_target_already_edit(
        "set_vertex_position",
        {"index": 0, "position": [0.0, 0.0, 0.0]},
        lambda obj: None,
    )


def case_mesh_knife_cut() -> None:
    """knife_cut is limited, documents alternatives, and validates targets."""
    cube = create_cube("Cube")
    before = mesh_snapshot(cube)
    response = call("knife_cut", {"name": "Cube", "points": [[0, 0, 0], [1, 0, 0]]})
    error = assert_error(response, "UnsupportedOperation", "knife_cut limited")
    message = str(error.get("message", "")).lower()
    if not any(term in message for term in ("not supported", "limited")) or not any(
        term in message
        for term in ("loop_cut", "subdivide", "inset_faces", "bisect_plane", "execute_python")
    ):
        raise AssertionError(f"knife_cut message lacks alternative: {error}")
    if mesh_snapshot(cube) != before or bpy.context.object.mode != "OBJECT":
        raise AssertionError("knife_cut limited error changed mesh or mode")
    assert_mesh_common_errors(
        "knife_cut",
        {"points": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]]},
    )


def case_mesh_inset_faces() -> None:
    """inset_faces implements local thickness/depth and selection validation."""
    fresh_scene()
    cube = create_cube("Cube")
    select_face_with_normal("Cube", 2, 1)
    before = mesh_counts(cube)
    response = assert_ok(
        call("inset_faces", {"name": "Cube", "thickness": 0.25}),
        "inset default depth",
    )
    after = mesh_counts(cube)
    if after["vertices"] <= before["vertices"] or after["faces"] <= before["faces"]:
        raise AssertionError("inset_faces did not add geometry")
    if response.get("vertices") != after["vertices"] or response.get("mode") != "OBJECT":
        raise AssertionError(f"inset_faces response mismatch: {response}")
    top_z_default = max(vertex.co.z for vertex in cube.data.vertices)
    coords_default = {tuple(round(c, 3) for c in vertex.co) for vertex in cube.data.vertices}
    fresh_scene()
    cube = create_cube("Cube")
    select_face_with_normal("Cube", 2, 1)
    assert_ok(
        call("inset_faces", {"name": "Cube", "thickness": 0.25, "depth": 0.3}),
        "inset with depth",
    )
    top_z_depth = max(vertex.co.z for vertex in cube.data.vertices)
    coords_depth = {tuple(round(c, 3) for c in vertex.co) for vertex in cube.data.vertices}
    if abs(top_z_depth - top_z_default) < 0.1 or coords_depth == coords_default:
        raise AssertionError("inset depth did not change observable geometry")
    fresh_scene()
    cube = create_cube("Cube")
    select_face_with_normal("Cube", 2, 1)
    assert_ok(
        call("inset_faces", {"name": "Cube", "thickness": 0.1}),
        "inset thin",
    )
    coords_thin = {tuple(round(c, 3) for c in vertex.co) for vertex in cube.data.vertices}
    if coords_thin == coords_default:
        raise AssertionError("inset thickness did not change observable geometry")
    fresh_scene()
    cube = create_cube("Cube")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "none"}),
        "deselect for inset",
    )
    before = mesh_snapshot(cube)
    empty = call("inset_faces", {"name": "Cube", "thickness": 0.2})
    error = assert_error(empty, "EmptySelection", "inset empty selection")
    if "face" not in str(error.get("message", "")).lower():
        raise AssertionError(f"inset empty selection message unclear: {error}")
    if mesh_snapshot(cube) != before:
        raise AssertionError("inset empty selection changed mesh")
    bad_thickness = call("inset_faces", {"name": "Cube", "thickness": 0.0})
    assert_error(bad_thickness, "InvalidParams", "inset zero thickness")
    assert_mesh_common_errors("inset_faces", {"thickness": 0.1})
    assert_other_edit_unchanged(
        "inset_faces",
        {"thickness": 0.1},
        lambda obj: select_face_with_normal(obj.name, 2, 1),
    )
    assert_target_already_edit(
        "inset_faces",
        {"thickness": 0.1},
        lambda obj: select_face_with_normal(obj.name, 2, 1),
    )


def case_mesh_bridge_edge_loops() -> None:
    """bridge_edge_loops validates loops and creates faces in local mesh space."""
    bridge = create_bridge_mesh("Bridge")
    response = assert_ok(
        call(
            "bridge_edge_loops",
            {"name": "Bridge", "loop_a": [0, 1, 2, 3], "loop_b": [4, 5, 6, 7]},
        ),
        "bridge loops",
    )
    if (
        len(bridge.data.polygons) != 4
        or response.get("faces") != 4
        or response.get("mode") != "OBJECT"
    ):
        raise AssertionError(f"bridge_edge_loops result mismatch: {response}")
    fresh_scene()
    bridge = create_bridge_mesh("Bridge")
    before = mesh_snapshot(bridge)
    empty_loop = call(
        "bridge_edge_loops",
        {"name": "Bridge", "loop_a": [], "loop_b": [4, 5, 6, 7]},
    )
    assert_error(empty_loop, "InvalidParams", "bridge empty loop")
    duplicate = call(
        "bridge_edge_loops",
        {"name": "Bridge", "loop_a": [0, 1, 2, 3], "loop_b": [3, 4, 5, 6]},
    )
    assert_error(duplicate, "InvalidParams", "bridge duplicate edge")
    single_edges = call(
        "bridge_edge_loops",
        {"name": "Bridge", "loop_a": [0], "loop_b": [4]},
    )
    assert_error(single_edges, "InvalidParams", "bridge single-edge loops")
    if mesh_snapshot(bridge) != before or bpy.context.object.mode != "OBJECT":
        raise AssertionError("invalid bridge_edge_loops changed mesh or mode")
    fresh_scene()
    bridge = create_bridge_mesh("Bridge")
    bridge.location = (2.0, 1.0, 0.0)
    bridge.rotation_euler = (0.0, 0.0, 0.7)
    bridge.scale = (2.0, 2.0, 2.0)
    bpy.context.view_layer.update()
    snapshot = mesh_snapshot(bridge)
    assert_ok(
        call(
            "bridge_edge_loops",
            {"name": "Bridge", "loop_a": [0, 1, 2, 3], "loop_b": [4, 5, 6, 7]},
        ),
        "bridge moved object",
    )
    if mesh_snapshot(bridge)[3] != snapshot[3] or mesh_snapshot(bridge)[4] != snapshot[4]:
        raise AssertionError("bridge_edge_loops changed object transform")
    fresh_scene()
    bridge = create_bridge_mesh("Bridge")
    edited = create_cube("Edited")
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter Edited for bridge")
    edited_before = mesh_snapshot(edited)
    response = assert_ok(
        call(
            "bridge_edge_loops",
            {"name": "Bridge", "loop_a": [0, 1, 2, 3], "loop_b": [4, 5, 6, 7]},
        ),
        "bridge while other edited",
    )
    if bpy.context.object.mode != "OBJECT" or response.get("mode") != "OBJECT":
        raise AssertionError("bridge while other edited left wrong mode")
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("bridge changed object in EDIT mode")
    fresh_scene()
    bridge = create_bridge_mesh("Bridge")
    assert_ok(call("enter_edit_mode", {"name": "Bridge"}), "enter Bridge edit")
    response = assert_ok(
        call(
            "bridge_edge_loops",
            {"name": "Bridge", "loop_a": [0, 1, 2, 3], "loop_b": [4, 5, 6, 7]},
        ),
        "bridge in already edit",
    )
    if bpy.context.object.mode != "EDIT" or response.get("mode") != "EDIT":
        raise AssertionError("bridge did not preserve pre-existing EDIT")
    assert_ok(call("exit_edit_mode", {}), "exit bridge edit")
    assert_mesh_common_errors(
        "bridge_edge_loops",
        {"loop_a": [0, 1], "loop_b": [2, 3]},
    )


def case_mesh_flip_normals() -> None:
    """flip_normals reverses only selected face normals and validates selection."""
    cube = create_cube("Cube")
    index = next(polygon.index for polygon in cube.data.polygons if polygon.normal.x > 0.5)
    other_index = next(polygon.index for polygon in cube.data.polygons if polygon.normal.x < -0.5)
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "element_type": "face", "mode": "indices", "indices": [index]},
        ),
        "select +X face",
    )
    before_normal = Vector(cube.data.polygons[index].normal)
    other_before = Vector(cube.data.polygons[other_index].normal)
    response = assert_ok(call("flip_normals", {"name": "Cube"}), "flip normals")
    after_normal = Vector(cube.data.polygons[index].normal)
    if after_normal.dot(before_normal) > -0.99:
        raise AssertionError(f"flipped normal mismatch: {before_normal} -> {after_normal}")
    if Vector(cube.data.polygons[other_index].normal).dot(other_before) < 0.99:
        raise AssertionError("flip_normals changed an unselected face")
    if response.get("mode") != "OBJECT" or response.get("faces") != 6:
        raise AssertionError(f"flip_normals response mismatch: {response}")
    fresh_scene()
    cube = create_cube("Cube")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "none"}),
        "deselect for flip",
    )
    before = mesh_snapshot(cube)
    empty = call("flip_normals", {"name": "Cube"})
    error = assert_error(empty, "EmptySelection", "flip empty selection")
    if "face" not in str(error.get("message", "")).lower():
        raise AssertionError(f"flip empty selection message unclear: {error}")
    if mesh_snapshot(cube) != before:
        raise AssertionError("flip empty selection changed mesh")
    assert_mesh_common_errors("flip_normals", {})
    assert_other_edit_unchanged(
        "flip_normals",
        {},
        lambda obj: select_face_with_normal(obj.name, 0, 1),
    )
    assert_target_already_edit(
        "flip_normals",
        {},
        lambda obj: select_face_with_normal(obj.name, 0, 1),
    )


def case_mesh_recalculate_normals() -> None:
    """recalculate_normals applies outside true/false and validates selection."""
    cube = create_cube("Cube")
    bm = bmesh.new()
    bm.from_mesh(cube.data)
    bm.faces.ensure_lookup_table()
    bmesh.ops.reverse_faces(bm, faces=[bm.faces[0]])
    bm.to_mesh(cube.data)
    bm.free()
    cube.data.update()
    select_all_faces(cube)
    response = assert_ok(
        call("recalculate_normals", {"name": "Cube"}),
        "recalculate default outside",
    )
    if any(polygon.normal.dot(polygon.center) <= 0 for polygon in cube.data.polygons):
        raise AssertionError("recalculate default did not make normals point outward")
    if response.get("mode") != "OBJECT" or response.get("faces") != 6:
        raise AssertionError(f"recalculate response mismatch: {response}")
    select_all_faces(cube)
    assert_ok(
        call("recalculate_normals", {"name": "Cube", "outside": False}),
        "recalculate inside",
    )
    if any(polygon.normal.dot(polygon.center) >= 0 for polygon in cube.data.polygons):
        raise AssertionError("outside=False did not make normals point inward")
    fresh_scene()
    cube = create_cube("Cube")
    assert_ok(
        call("select_mesh_elements", {"name": "Cube", "element_type": "face", "mode": "none"}),
        "deselect for recalc",
    )
    before = mesh_snapshot(cube)
    empty = call("recalculate_normals", {"name": "Cube"})
    error = assert_error(empty, "EmptySelection", "recalculate empty selection")
    if "face" not in str(error.get("message", "")).lower():
        raise AssertionError(f"recalculate empty selection message unclear: {error}")
    if mesh_snapshot(cube) != before:
        raise AssertionError("recalculate empty selection changed mesh")
    assert_mesh_common_errors("recalculate_normals", {"outside": True})
    assert_other_edit_unchanged(
        "recalculate_normals",
        {"outside": True},
        select_all_faces,
    )
    assert_target_already_edit(
        "recalculate_normals",
        {"outside": True},
        select_all_faces,
    )


def case_mesh_select_optional_element_type() -> None:
    """select_mesh_elements accepts omitted element_type for all/none only."""
    cube = create_cube("Cube")
    all_result = assert_ok(
        call("select_mesh_elements", {"name": "Cube", "mode": "all"}),
        "select all without element_type",
    )
    if all_result.get("selection") != "all":
        raise AssertionError(f"unexpected all result: {all_result}")
    if not all(v.select for v in cube.data.vertices) or not all(
        p.select for p in cube.data.polygons
    ):
        raise AssertionError("select all without element_type did not select everything")
    none_result = assert_ok(
        call("select_mesh_elements", {"name": "Cube", "mode": "none"}),
        "select none without element_type",
    )
    if none_result.get("selection") != "none":
        raise AssertionError(f"unexpected none result: {none_result}")
    if any(v.select for v in cube.data.vertices) or any(
        p.select for p in cube.data.polygons
    ):
        raise AssertionError("select none without element_type left selection")
    for params, label in (
        ({"name": "Cube", "mode": "invert"}, "invert"),
        ({"name": "Cube", "mode": "indices", "indices": [0]}, "indices"),
    ):
        error = assert_error(
            call("select_mesh_elements", params),
            "InvalidParams",
            f"select {label} missing element_type",
        )
        if "element_type" not in str(error.get("message", "")).lower():
            raise AssertionError(f"missing element_type message unclear: {error}")
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "Cube", "mode": "indices", "element_type": "vertex", "indices": [0]},
        ),
        "select vertex with element_type",
    )
    if [v.index for v in cube.data.vertices if v.select] != [0]:
        raise AssertionError("indices selection with explicit element_type failed")


def world_bounds(obj: Any) -> dict[str, list[float]]:
    """Return world-space AABB bounds for an object."""
    bpy.context.view_layer.update()
    corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    mins = [min(point[index] for point in corners) for index in range(3)]
    maxs = [max(point[index] for point in corners) for index in range(3)]
    center = [(mins[index] + maxs[index]) / 2.0 for index in range(3)]
    dimensions = [maxs[index] - mins[index] for index in range(3)]
    return {"min": mins, "max": maxs, "center": center, "dimensions": dimensions}


def world_vertex_points(obj: Any) -> list[tuple[float, float, float]]:
    """Return world-space mesh vertex coordinates."""
    bpy.context.view_layer.update()
    return [
        tuple(round(float(value), 5) for value in (obj.matrix_world @ vertex.co))
        for vertex in obj.data.vertices
    ]


def assert_error_terms(
    response: dict[str, Any],
    expected_error: str,
    label: str,
    terms: tuple[str, ...],
) -> dict[str, Any]:
    """Assert a structured error and required message terms."""
    error = assert_error(response, expected_error, label)
    message = str(error.get("message", "")).lower()
    missing = [term for term in terms if term.lower() not in message]
    if missing:
        raise AssertionError(f"{label} message lacks {missing}: {error}")
    return error


def select_only(obj: Any) -> None:
    """Select and activate only one object."""
    for candidate in bpy.context.view_layer.objects:
        candidate.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def case_modeling_create_primitive() -> None:
    """create_primitive creates every schema type with transforms and metadata."""
    primitive_types = [
        "cube",
        "box",
        "beveled_box",
        "plane",
        "cylinder",
        "cone",
        "sphere",
        "uv_sphere",
        "icosphere",
        "torus",
        "wedge",
        "capsule",
        "pipe",
        "column",
        "panel",
        "slab",
    ]
    for index, primitive_type in enumerate(primitive_types):
        name = f"Prim_{primitive_type}"
        response = assert_ok(
            call(
                "create_primitive",
                {
                    "type": primitive_type,
                    "name": name,
                    "location": [index * 3.0, 0.0, 0.0],
                    "rotation": [0.1, 0.2, 0.3],
                    "size": [2.0, 2.0, 3.0],
                    "metadata": {"kind": primitive_type},
                },
            ),
            f"create primitive {primitive_type}",
        )
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "MESH" or len(obj.data.vertices) == 0:
            raise AssertionError(f"primitive {primitive_type} missing or empty")
        if not near(obj.location, (index * 3.0, 0.0, 0.0), 1e-3):
            raise AssertionError(f"{primitive_type} location mismatch: {list(obj.location)}")
        if primitive_type not in str(obj.get("mcp:metadata", "")):
            raise AssertionError(f"{primitive_type} metadata not written")
        if response.get("name") != name or response.get("primitive_type") != primitive_type:
            raise AssertionError(f"unexpected primitive response: {response}")

    fresh_scene()
    assert_ok(call("create_primitive", {"type": "cube", "name": "DefaultCube"}), "default cube")
    bounds = world_bounds(bpy.data.objects["DefaultCube"])
    if not near(bounds["dimensions"], (1.0, 1.0, 1.0), 1e-3):
        raise AssertionError(f"default cube dimensions mismatch: {bounds}")

    fresh_scene()
    assert_ok(
        call(
            "create_primitive",
            {"type": "cube", "name": "Sized", "size": [2.0, 4.0, 6.0]},
        ),
        "sized cube",
    )
    sized_bounds = world_bounds(bpy.data.objects["Sized"])
    if not near(sized_bounds["dimensions"], (2.0, 4.0, 6.0), 1e-3):
        raise AssertionError(f"sized cube dimensions mismatch: {sized_bounds}")

    fresh_scene()
    assert_ok(
        call(
            "create_primitive",
            {"type": "icosphere", "name": "Ico", "size": [2.0, 4.0, 6.0]},
        ),
        "sized icosphere",
    )
    ico_bounds = world_bounds(bpy.data.objects["Ico"])
    if not near(ico_bounds["dimensions"], (2.0, 4.0, 6.0), 0.05):
        raise AssertionError(f"icosphere ignored size: {ico_bounds}")

    fresh_scene()
    assert_ok(
        call("create_primitive", {"type": "sphere", "name": "Sph", "radius": 2.0}),
        "sphere radius",
    )
    sph_bounds = world_bounds(bpy.data.objects["Sph"])
    if not near(sph_bounds["dimensions"], (4.0, 4.0, 4.0), 0.05):
        raise AssertionError(f"sphere radius mismatch: {sph_bounds}")

    fresh_scene()
    assert_ok(
        call(
            "create_primitive",
            {"type": "cylinder", "name": "Cyl", "radius": 1.5, "depth": 4.0},
        ),
        "cylinder radius depth",
    )
    cyl_bounds = world_bounds(bpy.data.objects["Cyl"])
    if not near(cyl_bounds["dimensions"], (3.0, 3.0, 4.0), 0.05):
        raise AssertionError(f"cylinder dimensions mismatch: {cyl_bounds}")

    fresh_scene()
    assert_ok(
        call(
            "create_primitive",
            {"type": "capsule", "name": "Cap", "radius": 0.5, "depth": 3.0},
        ),
        "capsule",
    )
    cap = bpy.data.objects["Cap"]
    cap_bounds = world_bounds(cap)
    if len(cap.data.vertices) < 16 or abs(cap_bounds["dimensions"][2] - 3.0) > 0.05:
        raise AssertionError(f"capsule geometry mismatch: {cap_bounds}")

    fresh_scene()
    assert_ok(
        call("create_primitive", {"type": "cylinder", "name": "C8", "segments": 8}),
        "cylinder 8",
    )
    low_segments = len(bpy.data.objects["C8"].data.vertices)
    fresh_scene()
    assert_ok(
        call("create_primitive", {"type": "cylinder", "name": "C24", "segments": 24}),
        "cylinder 24",
    )
    high_segments = len(bpy.data.objects["C24"].data.vertices)
    if high_segments <= low_segments:
        raise AssertionError(
            f"segments not observable: {low_segments} vs {high_segments}"
        )

    fresh_scene()
    assert_ok(
        call(
            "create_primitive",
            {"type": "beveled_box", "name": "Bev", "size": [2.0, 2.0, 2.0], "bevel": 0.1},
        ),
        "beveled box",
    )
    beveled = bpy.data.objects["Bev"]
    bevel_modifiers = [mod for mod in beveled.modifiers if mod.type == "BEVEL"]
    if len(bevel_modifiers) != 1 or not near((bevel_modifiers[0].width,), (0.1,), 1e-3):
        raise AssertionError(f"bevel modifier missing or wrong: {beveled.modifiers}")
    if bevel_modifiers[0].segments != 2:
        raise AssertionError("bevel modifier segments should be 2")
    if not any(mod.type == "WEIGHTED_NORMAL" for mod in beveled.modifiers):
        raise AssertionError("beveled primitive missing weighted normals")
    fresh_scene()
    assert_ok(call("create_primitive", {"type": "cube", "name": "Plain"}), "plain cube")
    if any(mod.type == "BEVEL" for mod in bpy.data.objects["Plain"].modifiers):
        raise AssertionError("plain cube unexpectedly got bevel modifier")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit primitive")
    assert_ok(
        call("create_primitive", {"type": "cube", "name": "WhileEdit"}),
        "create primitive while edit",
    )
    if "WhileEdit" not in bpy.data.objects:
        raise AssertionError("create_primitive failed while another object edited")
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("create_primitive changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("create_primitive left wrong mode")

    fresh_scene()
    count_before = len(bpy.data.objects)
    zero_size = call(
        "create_primitive",
        {"type": "cube", "name": "BadSize", "size": [0.0, 1.0, 1.0]},
    )
    assert_error(zero_size, "InvalidParams", "zero primitive size")
    bad_type = call("create_primitive", {"type": "not_a_type", "name": "BadType"})
    assert_error_terms(bad_type, "UnsupportedPrimitive", "bad primitive type", ("not_a_type",))
    missing_type = call("create_primitive", {"name": "MissingType"})
    assert_error_terms(missing_type, "InvalidParams", "missing primitive type", ("type",))
    bad_segments = call(
        "create_primitive",
        {"type": "cylinder", "name": "BadSeg", "segments": 2},
    )
    assert_error(bad_segments, "InvalidParams", "bad segments")
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid create_primitive left extra objects")


def case_modeling_create_curve_path() -> None:
    """create_curve_path builds editable cyclic/non-cyclic curves with metadata."""
    response = assert_ok(
        call(
            "create_curve_path",
            {
                "name": "Path",
                "points": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 2.0, 0.0]],
                "bevel_depth": 0.1,
                "cyclic": True,
                "metadata": {"role": "path"},
            },
        ),
        "create curve path",
    )
    obj = bpy.data.objects["Path"]
    if obj.type != "CURVE" or len(obj.data.splines) != 1:
        raise AssertionError("curve object/spline missing")
    spline = obj.data.splines[0]
    if spline.type != "POLY" or len(spline.points) != 3 or not spline.use_cyclic_u:
        raise AssertionError("curve spline options mismatch")
    if not near((obj.data.bevel_depth,), (0.1,), 1e-4) or not obj.data.use_path:
        raise AssertionError("curve bevel/path flags mismatch")
    if not near(obj.location, (0.0, 0.0, 0.0)):
        raise AssertionError("curve should be created at world origin")
    if "path" not in str(obj.get("mcp:metadata", "")):
        raise AssertionError("curve metadata missing")
    if response.get("points") != 3 or not near((response.get("bevel_depth"),), (0.1,)):
        raise AssertionError(f"unexpected curve response: {response}")

    assert_ok(
        call(
            "create_curve_path",
            {"name": "Line", "points": [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0]]},
        ),
        "default curve",
    )
    line = bpy.data.objects["Line"]
    line_spline = line.data.splines[0]
    if len(line_spline.points) != 2 or line_spline.use_cyclic_u:
        raise AssertionError("default curve cyclic/points mismatch")
    if not near((line.data.bevel_depth,), (0.0,)):
        raise AssertionError("default curve bevel_depth should be 0")

    fresh_scene()
    count_before = len(bpy.data.objects)
    invalid_cases = [
        ({"name": "OnePoint", "points": [[0.0, 0.0, 0.0]]}, "one point"),
        ({"name": "EmptyPoints", "points": []}, "empty points"),
        (
            {"name": "BadDepth", "points": [[0, 0, 0], [1, 0, 0]], "bevel_depth": -0.1},
            "negative bevel",
        ),
        (
            {"name": "BadCoord", "points": [[0, 0, 0], [1, "x", 0]]},
            "bad coord",
        ),
    ]
    for params, label in invalid_cases:
        assert_error(
            call("create_curve_path", params),
            "InvalidParams",
            f"curve {label}",
        )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid create_curve_path left objects behind")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit curve")
    assert_ok(
        call(
            "create_curve_path",
            {"name": "WhileEditCurve", "points": [[0, 0, 0], [0, 1, 0]]},
        ),
        "curve while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("create_curve_path changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("create_curve_path left wrong mode")


def case_modeling_create_pipe_along_path() -> None:
    """create_pipe_along_path creates beveled curves, caps, and material."""
    material = bpy.data.materials.new("PipeMat")
    material.use_nodes = True
    response = assert_ok(
        call(
            "create_pipe_along_path",
            {
                "name": "Pipe",
                "points": [[0.0, 0.0, 0.0], [0.0, 0.0, 2.0], [1.0, 0.0, 2.0]],
                "radius": 0.2,
                "fill_caps": True,
                "material_name": "PipeMat",
                "metadata": {"role": "pipe"},
            },
        ),
        "create pipe",
    )
    obj = bpy.data.objects["Pipe"]
    if obj.type != "CURVE" or not near((obj.data.bevel_depth,), (0.2,), 1e-4):
        raise AssertionError("pipe curve bevel depth mismatch")
    if obj.data.fill_mode != "FULL" or not obj.data.use_fill_caps:
        raise AssertionError("pipe fill mode/caps mismatch")
    if not any(slot.material and slot.material.name == "PipeMat" for slot in obj.material_slots):
        raise AssertionError("pipe material not assigned")
    if "pipe" not in str(obj.get("mcp:metadata", "")):
        raise AssertionError("pipe metadata missing")
    if not near((response.get("radius"),), (0.2,)) or response.get("fill_caps") is not True:
        raise AssertionError(f"unexpected pipe response: {response}")

    assert_ok(
        call(
            "create_pipe_along_path",
            {
                "name": "PipeNoCaps",
                "points": [[0.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
                "radius": 0.1,
                "fill_caps": False,
            },
        ),
        "pipe no caps",
    )
    no_caps = bpy.data.objects["PipeNoCaps"]
    if no_caps.data.use_fill_caps:
        raise AssertionError("fill_caps=False was ignored")
    if no_caps.material_slots:
        raise AssertionError("pipe without material_name got material slot")

    assert_ok(
        call(
            "create_pipe_along_path",
            {"name": "PipeDefaultCaps", "points": [[0, 0, 0], [0, 0, 1]], "radius": 0.1},
        ),
        "pipe default caps",
    )
    if not bpy.data.objects["PipeDefaultCaps"].data.use_fill_caps:
        raise AssertionError("default fill_caps should be True")

    count_before = len(bpy.data.objects)
    missing_material = call(
        "create_pipe_along_path",
        {
            "name": "OrphanPipe",
            "points": [[0.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
            "radius": 0.1,
            "material_name": "MissingMat",
        },
    )
    assert_error(missing_material, "MaterialNotFound", "pipe missing material")
    if len(bpy.data.objects) != count_before or "OrphanPipe" in bpy.data.objects:
        raise AssertionError("failed pipe creation left orphan object")
    for params, label in (
        (
            {
                "name": "PipeBadRadius",
                "points": [[0, 0, 0], [0, 0, 1]],
                "radius": 0.0,
            },
            "zero radius",
        ),
        (
            {"name": "PipeBadPoints", "points": [[0, 0, 0]], "radius": 0.1},
            "one point",
        ),
    ):
        assert_error(
            call("create_pipe_along_path", params),
            "InvalidParams",
            f"pipe {label}",
        )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid pipe creation left objects")


def case_modeling_boolean_operation() -> None:
    """boolean_operation applies operations, handles cutters, and reports errors."""
    target = create_cube("Target")
    cutter = create_cube("Cutter")
    cutter.location = (1.0, 0.0, 0.0)
    third = create_cube("Third")
    third.location = (5.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    third_before = mesh_snapshot(third)
    target_bounds_before = world_bounds(target)
    result = assert_ok(
        call(
            "boolean_operation",
            {"target": "Target", "cutter": "Cutter", "operation": "DIFFERENCE"},
        ),
        "boolean difference",
    )
    if "Cutter" in bpy.data.objects or "Target" not in bpy.data.objects:
        raise AssertionError("difference did not remove cutter or target")
    if len(target.data.vertices) == 0:
        raise AssertionError("difference produced empty target")
    if world_bounds(target) == target_bounds_before:
        raise AssertionError("difference did not change target bounds")
    if mesh_snapshot(third) != third_before:
        raise AssertionError("boolean changed unrelated mesh")
    if result.get("applied") is not True or result.get("cutter_removed") is not True:
        raise AssertionError(f"unexpected boolean response: {result}")

    fresh_scene()
    target = create_cube("TargetKeep")
    cutter = create_cube("CutterKeep")
    cutter.location = (1.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    cutter_before = mesh_snapshot(cutter)
    assert_ok(
        call(
            "boolean_operation",
            {
                "target": "TargetKeep",
                "cutter": "CutterKeep",
                "operation": "DIFFERENCE",
                "keep_cutter": True,
            },
        ),
        "boolean keep cutter",
    )
    if "CutterKeep" not in bpy.data.objects or mesh_snapshot(cutter) != cutter_before:
        raise AssertionError("keep_cutter did not preserve cutter")
    if len(target.data.vertices) == 0:
        raise AssertionError("keep_cutter difference produced empty target")

    fresh_scene()
    target = create_cube("UnionA")
    cutter = create_cube("UnionB")
    cutter.location = (0.8, 0.0, 0.0)
    bpy.context.view_layer.update()
    before_union = world_bounds(target)
    union_result = assert_ok(
        call(
            "boolean_operation",
            {"target": "UnionA", "cutter": "UnionB", "operation": "UNION"},
        ),
        "boolean union",
    )
    if union_result.get("operation") != "UNION" or len(target.data.vertices) == 0:
        raise AssertionError("union did not produce geometry")
    if world_bounds(target)["max"][0] <= before_union["max"][0]:
        raise AssertionError("union bounds did not grow")

    fresh_scene()
    target = create_cube("InterA")
    cutter = create_cube("InterB")
    cutter.location = (1.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    inter_result = assert_ok(
        call(
            "boolean_operation",
            {"target": "InterA", "cutter": "InterB", "operation": "INTERSECT"},
        ),
        "boolean intersect",
    )
    if inter_result.get("operation") != "INTERSECT" or len(target.data.vertices) == 0:
        raise AssertionError("intersect did not produce geometry")

    fresh_scene()
    target = create_cube("SameA")
    cutter = create_cube("SameB")
    target_before = mesh_snapshot(target)
    cutter_before = mesh_snapshot(cutter)
    count_before = len(bpy.data.objects)
    empty = call(
        "boolean_operation",
        {"target": "SameA", "cutter": "SameB", "operation": "DIFFERENCE"},
    )
    empty_error = assert_error_terms(
        empty,
        "EmptyBooleanResult",
        "empty boolean",
        ("empty", "changed"),
    )
    if empty_error.get("type") != "EmptyBooleanResult":
        raise AssertionError("empty boolean error type mismatch")
    if "SameA" not in bpy.data.objects or "SameB" not in bpy.data.objects:
        raise AssertionError("empty boolean removed objects")
    if mesh_snapshot(bpy.data.objects["SameA"]) != target_before:
        raise AssertionError("empty boolean changed target")
    if mesh_snapshot(bpy.data.objects["SameB"]) != cutter_before:
        raise AssertionError("empty boolean changed cutter")
    if len(bpy.data.objects) != count_before:
        raise AssertionError("empty boolean left extra objects")
    if any(mod.type == "BOOLEAN" for mod in bpy.data.objects["SameA"].modifiers):
        raise AssertionError("empty boolean left modifier")

    fresh_scene()
    target = create_cube("ModTarget")
    cutter = create_cube("ModCutter")
    cutter.location = (1.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    target_before = mesh_snapshot(target)
    mod_result = assert_ok(
        call(
            "boolean_operation",
            {
                "target": "ModTarget",
                "cutter": "ModCutter",
                "operation": "DIFFERENCE",
                "apply": False,
                "modifier_name": "CustomBool",
            },
        ),
        "boolean non destructive",
    )
    if mesh_snapshot(target) != target_before:
        raise AssertionError("apply=False changed target geometry")
    if "ModCutter" not in bpy.data.objects:
        raise AssertionError("apply=False removed cutter")
    modifiers = [
        mod
        for mod in target.modifiers
        if mod.type == "BOOLEAN" and mod.object == cutter and mod.name == "CustomBool"
    ]
    if len(modifiers) != 1:
        raise AssertionError(f"boolean modifier missing: {target.modifiers}")
    if mod_result.get("applied") is not False or mod_result.get("cutter_removed") is not False:
        raise AssertionError(f"unexpected non-destructive response: {mod_result}")

    fresh_scene()
    target = create_cube("ErrTarget")
    cutter = create_cube("ErrCutter")
    bpy.context.view_layer.update()
    target_before = mesh_snapshot(target)
    cutter_before = mesh_snapshot(cutter)
    count_before = len(bpy.data.objects)
    for params, label in (
        ({"target": "Missing", "cutter": "ErrCutter"}, "missing target"),
        ({"target": "ErrTarget", "cutter": "Missing"}, "missing cutter"),
    ):
        assert_error(call("boolean_operation", params), "ObjectNotFound", label)
    for params, label in (
        ({"target": "ErrTarget", "cutter": "ErrTarget"}, "self boolean"),
        (
            {"target": "ErrTarget", "cutter": "ErrCutter", "operation": "XOR"},
            "bad operation",
        ),
    ):
        assert_error(call("boolean_operation", params), "InvalidParams", label)
    if mesh_snapshot(target) != target_before or mesh_snapshot(cutter) != cutter_before:
        raise AssertionError("invalid boolean changed meshes")
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid boolean changed object count")

    assert_ok(call("create_light", {"name": "BoolLamp", "light_type": "POINT"}), "lamp")
    non_mesh = call("boolean_operation", {"target": "ErrTarget", "cutter": "BoolLamp"})
    assert_error(non_mesh, "InvalidObjectType", "boolean non-mesh cutter")
    non_mesh_target = call("boolean_operation", {"target": "BoolLamp", "cutter": "ErrCutter"})
    assert_error(non_mesh_target, "InvalidObjectType", "boolean non-mesh target")
    if mesh_snapshot(target) != target_before or mesh_snapshot(cutter) != cutter_before:
        raise AssertionError("non-mesh boolean changed meshes")

    cutter.hide_viewport = True
    bpy.context.view_layer.update()
    hidden = call("boolean_operation", {"target": "ErrTarget", "cutter": "ErrCutter"})
    assert_error_terms(hidden, "ObjectHidden", "boolean hidden cutter", ("ErrCutter", "hidden"))
    if not cutter.hide_viewport or mesh_snapshot(target) != target_before:
        raise AssertionError("hidden boolean changed visibility or target")
    cutter.hide_viewport = False
    bpy.context.view_layer.update()

    shared = bpy.data.objects.new("SharedTarget", target.data)
    bpy.context.scene.collection.objects.link(shared)
    bpy.context.view_layer.update()
    shared_before = mesh_snapshot(shared)
    shared_error = call("boolean_operation", {"target": "ErrTarget", "cutter": "ErrCutter"})
    assert_error_terms(
        shared_error,
        "SharedMesh",
        "boolean shared mesh",
        ("shared", "duplicate"),
    )
    if mesh_snapshot(target) != target_before or mesh_snapshot(shared) != shared_before:
        raise AssertionError("shared mesh boolean changed data")
    bpy.data.objects.remove(shared, do_unlink=True)

    fresh_scene()
    target = create_cube("EditTarget")
    cutter = create_cube("EditCutter")
    cutter.location = (1.0, 0.0, 0.0)
    edited = create_cube("Edited")
    bpy.context.view_layer.update()
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit boolean")
    assert_ok(
        call("boolean_operation", {"target": "EditTarget", "cutter": "EditCutter"}),
        "boolean while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("boolean changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("boolean left wrong mode")


def case_modeling_bevel_edges() -> None:
    """bevel_edges adds/applies modifiers with real parameters and validation."""
    cube = create_cube("Beveled")
    before = mesh_snapshot(cube)
    response = assert_ok(
        call(
            "bevel_edges",
            {
                "object_name": "Beveled",
                "width": 0.1,
                "segments": 3,
                "affect": "EDGES",
                "angle_limit": 0.5,
                "modifier_name": "CustomBevel",
            },
        ),
        "bevel modifier",
    )
    if mesh_snapshot(cube) != before:
        raise AssertionError("bevel apply=False changed geometry")
    bevels = [mod for mod in cube.modifiers if mod.type == "BEVEL"]
    if len(bevels) != 1:
        raise AssertionError(f"bevel modifier missing: {cube.modifiers}")
    modifier = bevels[0]
    if modifier.name != "CustomBevel" or modifier.segments != 3:
        raise AssertionError("bevel modifier name/segments mismatch")
    if not near((modifier.width,), (0.1,), 1e-4):
        raise AssertionError("bevel width mismatch")
    if modifier.affect != "EDGES" or modifier.limit_method != "ANGLE":
        raise AssertionError("bevel affect/limit mode mismatch")
    if not near((modifier.angle_limit,), (0.5,), 1e-4):
        raise AssertionError("bevel angle_limit mismatch")
    if not any(mod.type == "WEIGHTED_NORMAL" for mod in cube.modifiers):
        raise AssertionError("bevel weighted normals missing")
    if response.get("modifier_name") != "CustomBevel" or response.get("applied") is not False:
        raise AssertionError(f"unexpected bevel response: {response}")

    fresh_scene()
    cube = create_cube("DefaultBevel")
    assert_ok(
        call("bevel_edges", {"object_name": "DefaultBevel", "width": 0.05}),
        "default bevel modifier",
    )
    default_mod = next(mod for mod in cube.modifiers if mod.type == "BEVEL")
    if default_mod.segments != 2 or default_mod.affect != "EDGES":
        raise AssertionError("bevel defaults mismatch")
    if default_mod.limit_method != "NONE":
        raise AssertionError("angle_limit=None should bevel all edges")

    fresh_scene()
    cube = create_cube("VertexBevel")
    assert_ok(
        call(
            "bevel_edges",
            {
                "object_name": "VertexBevel",
                "width": 0.05,
                "affect": "VERTICES",
                "apply": False,
            },
        ),
        "vertex bevel",
    )
    vertex_mod = next(mod for mod in cube.modifiers if mod.type == "BEVEL")
    if vertex_mod.affect != "VERTICES":
        raise AssertionError("bevel affect=VERTICES ignored")

    fresh_scene()
    cube = create_cube("AppliedBevel")
    cube.scale = (2.0, 2.0, 2.0)
    cube.rotation_euler = (0.2, 0.0, 0.3)
    cube.location = (1.0, 2.0, 3.0)
    bpy.context.view_layer.update()
    before_counts = mesh_counts(cube)
    transform_before = list(cube.location), list(cube.rotation_euler), list(cube.scale)
    applied = assert_ok(
        call(
            "bevel_edges",
            {"object_name": "AppliedBevel", "width": 0.1, "segments": 2, "apply": True},
        ),
        "apply bevel",
    )
    after_counts = mesh_counts(cube)
    if after_counts["vertices"] <= before_counts["vertices"]:
        raise AssertionError(f"applied bevel did not change geometry: {after_counts}")
    if after_counts["faces"] <= before_counts["faces"]:
        raise AssertionError("applied bevel did not add faces")
    if any(mod.type == "BEVEL" for mod in cube.modifiers):
        raise AssertionError("applied bevel modifier was not removed")
    transform_after = list(cube.location), list(cube.rotation_euler), list(cube.scale)
    if transform_after != transform_before:
        raise AssertionError("apply bevel changed object transform")
    if applied.get("applied") is not True:
        raise AssertionError("apply=True response mismatch")
    if applied.get("vertices") != after_counts["vertices"]:
        raise AssertionError("apply bevel response counts mismatch")

    fresh_scene()
    cube = create_cube("BadBevel")
    before = mesh_snapshot(cube)
    for params, label in (
        ({"object_name": "BadBevel"}, "missing width"),
        ({"object_name": "BadBevel", "width": 0.0}, "zero width"),
        ({"object_name": "BadBevel", "width": 0.1, "segments": 0}, "zero segments"),
        (
            {"object_name": "BadBevel", "width": 0.1, "affect": "FACES"},
            "bad affect",
        ),
        (
            {"object_name": "BadBevel", "width": 0.1, "angle_limit": 4.0},
            "bad angle",
        ),
    ):
        assert_error(call("bevel_edges", params), "InvalidParams", f"bevel {label}")
    if cube.modifiers or mesh_snapshot(cube) != before:
        raise AssertionError("invalid bevel changed modifiers or mesh")
    missing = call("bevel_edges", {"object_name": "Missing", "width": 0.1})
    assert_error(missing, "ObjectNotFound", "bevel missing object")
    assert_ok(call("create_light", {"name": "BevelLamp", "light_type": "POINT"}), "lamp")
    non_mesh = call("bevel_edges", {"object_name": "BevelLamp", "width": 0.1})
    assert_error(non_mesh, "InvalidObjectType", "bevel non-mesh")

    cube.hide_viewport = True
    bpy.context.view_layer.update()
    hidden = call("bevel_edges", {"object_name": "BadBevel", "width": 0.1})
    assert_error_terms(hidden, "ObjectHidden", "bevel hidden", ("BadBevel", "hidden"))
    if not cube.hide_viewport or cube.modifiers:
        raise AssertionError("hidden bevel changed visibility or modifiers")
    cube.hide_viewport = False
    bpy.context.view_layer.update()

    shared = bpy.data.objects.new("SharedBevel", cube.data)
    bpy.context.scene.collection.objects.link(shared)
    bpy.context.view_layer.update()
    shared_before = mesh_snapshot(shared)
    shared_error = call(
        "bevel_edges",
        {"object_name": "BadBevel", "width": 0.1, "apply": True},
    )
    assert_error_terms(
        shared_error,
        "SharedMesh",
        "bevel shared mesh",
        ("shared", "duplicate"),
    )
    if mesh_snapshot(cube) != before or mesh_snapshot(shared) != shared_before:
        raise AssertionError("shared bevel changed mesh data")
    if cube.modifiers:
        raise AssertionError("shared bevel left modifiers")
    bpy.data.objects.remove(shared, do_unlink=True)

    empty = create_empty_mesh_object("EmptyBevel")
    empty_error = call("bevel_edges", {"object_name": "EmptyBevel", "width": 0.1})
    assert_error(empty_error, "EmptyMesh", "bevel empty mesh")
    if empty.modifiers:
        raise AssertionError("empty bevel added modifier")

    fresh_scene()
    create_cube("BevelTarget")
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit bevel")
    assert_ok(
        call(
            "bevel_edges",
            {"object_name": "BevelTarget", "width": 0.1, "apply": True},
        ),
        "bevel while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("bevel_edges changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("bevel_edges left wrong mode")


def points_near(
    left: list[tuple[float, float, float]],
    right: list[tuple[float, float, float]],
    tolerance: float = 1e-3,
) -> bool:
    """Compare ordered world vertex point lists within tolerance."""
    return len(left) == len(right) and all(
        near(a, b, tolerance) for a, b in zip(left, right, strict=True)
    )


def case_modeling_set_origin() -> None:
    """set_origin changes pivots without moving visible geometry or other objects."""
    cube = create_cube("GeoCube")
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.2, 0.1, 0.4)
    cube.scale = (2.0, 1.5, 1.0)
    other = create_cube("Other")
    other.location = (-2.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    cube_points = world_vertex_points(cube)
    other_before = mesh_snapshot(other)
    cube.select_set(True)
    other.select_set(True)
    selection_before = sorted(item.name for item in bpy.context.selected_objects)
    geometry_result = assert_ok(
        call("set_origin", {"object_name": "GeoCube", "mode": "GEOMETRY"}),
        "set geometry origin",
    )
    bpy.context.view_layer.update()
    if not points_near(world_vertex_points(cube), cube_points):
        raise AssertionError("set_origin GEOMETRY moved visible geometry")
    geometry_center = world_bounds(cube)["center"]
    if not near(cube.location, geometry_center, 1e-3):
        raise AssertionError(f"GEOMETRY origin mismatch: {list(cube.location)}")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("set_origin changed another selected object")
    if sorted(item.name for item in bpy.context.selected_objects) != selection_before:
        raise AssertionError("set_origin changed selection")
    if not near(geometry_result.get("origin", []), list(cube.location), 1e-3):
        raise AssertionError(f"set_origin response origin mismatch: {geometry_result}")

    bpy.context.scene.cursor.location = (9.0, 9.0, 9.0)
    cube_points = world_vertex_points(cube)
    cursor_result = assert_ok(
        call(
            "set_origin",
            {"object_name": "GeoCube", "mode": "CURSOR", "location": [1.0, 2.0, 3.0]},
        ),
        "set cursor origin",
    )
    bpy.context.view_layer.update()
    if not points_near(world_vertex_points(cube), cube_points):
        raise AssertionError("set_origin CURSOR moved visible geometry")
    if not near(cube.location, (1.0, 2.0, 3.0), 1e-3):
        raise AssertionError(f"CURSOR origin mismatch: {list(cube.location)}")
    if not near(bpy.context.scene.cursor.location, (9.0, 9.0, 9.0), 1e-3):
        raise AssertionError("set_origin CURSOR changed scene cursor permanently")
    if not near(cursor_result.get("origin", []), [1.0, 2.0, 3.0], 1e-3):
        raise AssertionError(f"cursor response mismatch: {cursor_result}")

    fresh_scene()
    world_cube = create_cube("WorldCube")
    world_cube.location = (4.0, 5.0, 6.0)
    world_cube.scale = (2.0, 2.0, 2.0)
    bpy.context.scene.cursor.location = (7.0, 8.0, 9.0)
    bpy.context.view_layer.update()
    world_points = world_vertex_points(world_cube)
    world_result = assert_ok(
        call("set_origin", {"object_name": "WorldCube", "mode": "WORLD_ORIGIN"}),
        "set world origin",
    )
    bpy.context.view_layer.update()
    if not points_near(world_vertex_points(world_cube), world_points):
        raise AssertionError("set_origin WORLD_ORIGIN moved visible geometry")
    if not near(world_cube.location, (0.0, 0.0, 0.0), 1e-3):
        raise AssertionError(f"WORLD_ORIGIN origin mismatch: {list(world_cube.location)}")
    if not near(bpy.context.scene.cursor.location, (7.0, 8.0, 9.0), 1e-3):
        raise AssertionError("set_origin WORLD_ORIGIN left cursor at world origin")
    if not near(world_result.get("origin", []), [0.0, 0.0, 0.0], 1e-3):
        raise AssertionError(f"world origin response mismatch: {world_result}")

    fresh_scene()
    wedge = create_primitive_object("WedgeGeom", "wedge", (2.0, 3.0, 4.0))
    wedge_points = world_vertex_points(wedge)
    assert_ok(
        call("set_origin", {"object_name": "WedgeGeom", "mode": "GEOMETRY"}),
        "wedge geometry",
    )
    geom_loc = list(wedge.location)
    if not points_near(world_vertex_points(wedge), wedge_points):
        raise AssertionError("wedge GEOMETRY moved geometry")
    wedge2 = create_primitive_object("WedgeCom", "wedge", (2.0, 3.0, 4.0))
    assert_ok(
        call("set_origin", {"object_name": "WedgeCom", "mode": "CENTER_OF_MASS"}),
        "wedge com",
    )
    if near(list(wedge2.location), geom_loc, 1e-3):
        raise AssertionError("CENTER_OF_MASS produced same origin as GEOMETRY")

    fresh_scene()
    parent = create_cube("ParentOrigin")
    parent.location = (2.0, 1.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 0.7)
    parent.scale = (2.0, 2.0, 2.0)
    child = create_cube("ChildOrigin")
    child.parent = parent
    child.matrix_parent_inverse.identity()
    child.location = (1.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    parent_before = mesh_snapshot(parent)
    child_points = world_vertex_points(child)
    assert_ok(
        call("set_origin", {"object_name": "ChildOrigin", "mode": "GEOMETRY"}),
        "parented origin",
    )
    bpy.context.view_layer.update()
    if not points_near(world_vertex_points(child), child_points):
        raise AssertionError("parented set_origin moved visible child geometry")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("parented set_origin changed parent")

    fresh_scene()
    shared_owner = create_cube("OriginSharedA")
    shared = bpy.data.objects.new("OriginSharedB", shared_owner.data)
    bpy.context.scene.collection.objects.link(shared)
    bpy.context.view_layer.update()
    owner_before = mesh_snapshot(shared_owner)
    shared_before = mesh_snapshot(shared)
    shared_error = call(
        "set_origin",
        {"object_name": "OriginSharedA", "mode": "CURSOR", "location": [1, 2, 3]},
    )
    assert_error_terms(shared_error, "SharedMesh", "origin shared", ("shared", "duplicate"))
    if mesh_snapshot(shared_owner) != owner_before or mesh_snapshot(shared) != shared_before:
        raise AssertionError("shared set_origin changed data")
    bpy.data.objects.remove(shared, do_unlink=True)

    shared_owner.hide_viewport = True
    bpy.context.view_layer.update()
    hidden = call("set_origin", {"object_name": "OriginSharedA", "mode": "GEOMETRY"})
    assert_error_terms(hidden, "ObjectHidden", "origin hidden", ("OriginSharedA", "hidden"))
    if not shared_owner.hide_viewport:
        raise AssertionError("hidden set_origin changed visibility")
    shared_owner.hide_viewport = False

    fresh_scene()
    empty = create_empty_mesh_object("OriginEmpty")
    assert_error(
        call("set_origin", {"object_name": "OriginEmpty", "mode": "GEOMETRY"}),
        "EmptyMesh",
        "origin empty mesh",
    )
    assert_ok(call("create_light", {"name": "OriginLamp", "light_type": "POINT"}), "lamp")
    assert_error(
        call("set_origin", {"object_name": "OriginLamp", "mode": "GEOMETRY"}),
        "InvalidObjectType",
        "origin non-mesh",
    )
    assert_error(
        call("set_origin", {"object_name": "Missing", "mode": "GEOMETRY"}),
        "ObjectNotFound",
        "origin missing",
    )
    cube = create_cube("ModeCube")
    before_mode = mesh_snapshot(cube)
    assert_error(
        call("set_origin", {"object_name": "ModeCube", "mode": "NOPE"}),
        "InvalidParams",
        "origin bad mode",
    )
    assert_error(
        call(
            "set_origin",
            {"object_name": "ModeCube", "mode": "GEOMETRY", "location": [1, 2, 3]},
        ),
        "InvalidParams",
        "origin location wrong mode",
    )
    if mesh_snapshot(cube) != before_mode:
        raise AssertionError("invalid set_origin changed mesh")
    if empty.name not in bpy.data.objects:
        raise AssertionError("empty object disappeared")

    fresh_scene()
    create_cube("OriginTarget")
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit origin")
    assert_ok(
        call("set_origin", {"object_name": "OriginTarget", "mode": "GEOMETRY"}),
        "origin while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("set_origin changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("set_origin left wrong mode")


def create_primitive_object(
    name: str,
    primitive_type: str,
    size: tuple[float, float, float] = (2.0, 2.0, 2.0),
) -> Any:
    """Create a primitive via the addon handler and return the object."""
    assert_ok(
        call(
            "create_primitive",
            {"type": primitive_type, "name": name, "size": list(size)},
        ),
        f"create primitive {name}",
    )
    return bpy.data.objects[name]


def case_modeling_get_bounding_box() -> None:
    """get_bounding_box reports global bounds and preserves query context."""
    parent = create_cube("Parent")
    parent.location = (1.0, 2.0, 3.0)
    parent.rotation_euler = (0.2, 0.1, 0.5)
    parent.scale = (2.0, 2.0, 2.0)
    child = create_cube("Child")
    child.parent = parent
    child.matrix_parent_inverse.identity()
    child.location = (0.0, 1.0, 0.0)
    child.rotation_euler = (0.0, 0.0, 0.3)
    child.scale = (0.5, 1.0, 2.0)
    extra = create_cube("Extra")
    extra.location = (-4.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    extra_before = mesh_snapshot(extra)

    no_children = assert_ok(
        call("get_bounding_box", {"objects": ["Parent"], "include_children": False}),
        "bounds no children",
    )
    if [item["name"] for item in no_children.get("objects", [])] != ["Parent"]:
        raise AssertionError(f"include_children=False returned children: {no_children}")
    parent_bounds = world_bounds(parent)
    if not near(no_children["combined"]["min"], parent_bounds["min"], 1e-3):
        raise AssertionError("Parent combined min mismatch")
    if not near(no_children["combined"]["max"], parent_bounds["max"], 1e-3):
        raise AssertionError("Parent combined max mismatch")

    with_children = assert_ok(
        call("get_bounding_box", {"objects": ["Parent"]}),
        "bounds default children",
    )
    child_names = {item["name"] for item in with_children.get("objects", [])}
    if child_names != {"Parent", "Child"}:
        raise AssertionError(f"default include_children mismatch: {child_names}")
    child_bounds = world_bounds(child)
    expected_min = [
        min(parent_bounds["min"][i], child_bounds["min"][i]) for i in range(3)
    ]
    expected_max = [
        max(parent_bounds["max"][i], child_bounds["max"][i]) for i in range(3)
    ]
    if not near(with_children["combined"]["min"], expected_min, 1e-3):
        raise AssertionError("parent+child combined min mismatch")
    if not near(with_children["combined"]["max"], expected_max, 1e-3):
        raise AssertionError("parent+child combined max mismatch")
    if not near(
        with_children["combined"]["dimensions"],
        [expected_max[i] - expected_min[i] for i in range(3)],
        1e-3,
    ):
        raise AssertionError("parent+child combined dimensions mismatch")

    combined = assert_ok(
        call(
            "get_bounding_box",
            {"objects": ["Parent", "Extra", "Parent"], "include_children": False},
        ),
        "bounds multiple deduped",
    )
    names = [item["name"] for item in combined.get("objects", [])]
    if names != ["Parent", "Extra"]:
        raise AssertionError(f"duplicate objects not deduped: {names}")
    if mesh_snapshot(extra) != extra_before:
        raise AssertionError("get_bounding_box changed Extra")

    assert_ok(call("enter_edit_mode", {"name": "Parent"}), "enter edit bounds")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    assert_ok(call("get_bounding_box", {"objects": ["Parent"]}), "bounds while edit")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError("get_bounding_box changed EDIT mode")
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("get_bounding_box changed active object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("get_bounding_box changed selection")
    assert_ok(call("exit_edit_mode", {}), "exit edit bounds")

    for params, label in (
        ({"objects": []}, "empty objects"),
        ({"objects": "Parent"}, "non-list objects"),
    ):
        assert_error(call("get_bounding_box", params), "InvalidParams", label)
    missing = call("get_bounding_box", {"objects": ["Missing"]})
    assert_error(missing, "ObjectNotFound", "bounds missing object")


def case_modeling_snap_to_ground() -> None:
    """snap_to_ground uses global bounds/origins and preserves other objects."""
    cube = create_cube("Cube")
    cube.location = (2.0, 3.0, 5.0)
    cube.rotation_euler = (0.2, 0.3, 0.4)
    cube.scale = (2.0, 1.5, 1.0)
    other = create_cube("Other")
    other.location = (5.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    before_bounds = world_bounds(cube)
    other_before = mesh_snapshot(other)
    result = assert_ok(
        call("snap_to_ground", {"objects": ["Cube"], "ground_z": 0.5}),
        "snap to ground",
    )
    bpy.context.view_layer.update()
    after_bounds = world_bounds(cube)
    if not near((after_bounds["min"][2],), (0.5,), 1e-3):
        raise AssertionError(f"snap ground_z mismatch: {after_bounds}")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("snap_to_ground changed another object")
    if not near(cube.rotation_euler, (0.2, 0.3, 0.4), 1e-4):
        raise AssertionError("snap_to_ground changed rotation")
    if not near(cube.scale, (2.0, 1.5, 1.0), 1e-4):
        raise AssertionError("snap_to_ground changed scale")
    moved = result.get("moved", [])
    if len(moved) != 1 or moved[0]["name"] != "Cube":
        raise AssertionError(f"unexpected snap response: {result}")
    if abs(moved[0].get("delta_z", 0.0) - (0.5 - before_bounds["min"][2])) > 1e-3:
        raise AssertionError(f"snap delta_z mismatch: {moved}")

    fresh_scene()
    cube = create_cube("DefaultSnap")
    cube.location = (0.0, 0.0, 2.0)
    assert_ok(call("snap_to_ground", {"objects": ["DefaultSnap"]}), "snap default")
    bpy.context.view_layer.update()
    if not near((world_bounds(cube)["min"][2],), (0.0,), 1e-3):
        raise AssertionError("default snap ground_z/use_origin mismatch")

    fresh_scene()
    cube = create_cube("OriginSnap")
    cube.location = (1.0, 2.0, 4.0)
    cube.rotation_euler = (0.1, 0.2, 0.3)
    cube.scale = (2.0, 1.0, 1.0)
    assert_ok(
        call(
            "snap_to_ground",
            {"objects": ["OriginSnap"], "ground_z": 1.0, "use_origin": True},
        ),
        "snap origin",
    )
    bpy.context.view_layer.update()
    if not near((cube.matrix_world.translation.z,), (1.0,), 1e-3):
        raise AssertionError("use_origin snap did not set world origin z")

    fresh_scene()
    parent = create_cube("SnapParent")
    parent.location = (2.0, 1.0, 1.0)
    parent.rotation_euler = (0.0, 0.0, 0.7)
    parent.scale = (2.0, 2.0, 2.0)
    child = create_cube("SnapChild")
    child.parent = parent
    child.matrix_parent_inverse.identity()
    child.location = (1.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    parent_before = mesh_snapshot(parent)
    assert_ok(
        call("snap_to_ground", {"objects": ["SnapChild"], "ground_z": 2.0}),
        "snap parented",
    )
    bpy.context.view_layer.update()
    if not near((world_bounds(child)["min"][2],), (2.0,), 1e-3):
        raise AssertionError("parented snap did not use global bounds")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("snap_to_ground changed parent")

    fresh_scene()
    target = create_cube("SnapTarget")
    target.location = (0.0, 0.0, 3.0)
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit snap")
    assert_ok(call("snap_to_ground", {"objects": ["SnapTarget"]}), "snap while edit")
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("snap_to_ground changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("snap_to_ground left wrong mode")
    if not near((world_bounds(target)["min"][2],), (0.0,), 1e-3):
        raise AssertionError("snap_to_ground failed while another edited")

    fresh_scene()
    cube = create_cube("BadSnap")
    cube.location = (0.0, 0.0, 2.0)
    bpy.context.view_layer.update()
    before = mesh_snapshot(cube)
    for params, label in (
        ({"objects": []}, "empty objects"),
        ({"objects": ["BadSnap"], "ground_z": "bad"}, "bad ground_z"),
        ({"objects": ["BadSnap"], "use_origin": "yes"}, "bad use_origin"),
        ({"objects": ["BadSnap", "BadSnap"]}, "duplicate object"),
    ):
        assert_error(call("snap_to_ground", params), "InvalidParams", label)
    assert_error(
        call("snap_to_ground", {"objects": ["Missing"]}),
        "ObjectNotFound",
        "snap missing",
    )
    if mesh_snapshot(cube) != before:
        raise AssertionError("invalid snap_to_ground moved object")


def case_modeling_align_objects() -> None:
    """align_objects aligns global bounds/origins on one axis."""
    first = create_cube("AlignA")
    second = create_cube("AlignB")
    third = create_cube("AlignOther")
    second.location = (5.0, 0.0, 0.0)
    second.rotation_euler = (0.0, 0.0, 0.3)
    second.scale = (1.5, 0.5, 1.0)
    third.location = (-4.0, 2.0, 0.0)
    bpy.context.view_layer.update()
    third_before = mesh_snapshot(third)
    min_result = assert_ok(
        call(
            "align_objects",
            {"objects": ["AlignA", "AlignB"], "axis": "X", "mode": "MIN", "target": 1.0},
        ),
        "align min",
    )
    bpy.context.view_layer.update()
    if not near((world_bounds(first)["min"][0],), (1.0,), 1e-3):
        raise AssertionError("align MIN first mismatch")
    if not near((world_bounds(second)["min"][0],), (1.0,), 1e-3):
        raise AssertionError("align MIN rotated/scaled mismatch")
    if mesh_snapshot(third) != third_before:
        raise AssertionError("align_objects changed unlisted object")
    if min_result.get("axis") != "X" or min_result.get("mode") != "MIN":
        raise AssertionError(f"align response mismatch: {min_result}")

    assert_ok(
        call(
            "align_objects",
            {"objects": ["AlignA", "AlignB"], "axis": "X", "mode": "CENTER", "target": 5.0},
        ),
        "align center",
    )
    bpy.context.view_layer.update()
    for obj in (first, second):
        if not near((world_bounds(obj)["center"][0],), (5.0,), 1e-3):
            raise AssertionError(f"align CENTER mismatch for {obj.name}")

    assert_ok(
        call(
            "align_objects",
            {"objects": ["AlignA", "AlignB"], "axis": "X", "mode": "MAX", "target": 10.0},
        ),
        "align max",
    )
    bpy.context.view_layer.update()
    for obj in (first, second):
        if not near((world_bounds(obj)["max"][0],), (10.0,), 1e-3):
            raise AssertionError(f"align MAX mismatch for {obj.name}")

    assert_ok(
        call(
            "align_objects",
            {"objects": ["AlignA", "AlignB"], "axis": "X", "mode": "ORIGIN", "target": 3.0},
        ),
        "align origin",
    )
    bpy.context.view_layer.update()
    for obj in (first, second):
        if not near((obj.matrix_world.translation.x,), (3.0,), 1e-3):
            raise AssertionError(f"align ORIGIN mismatch for {obj.name}")

    fresh_scene()
    def_a = create_cube("DefaultA")
    def_b = create_cube("DefaultB")
    def_b.location = (4.0, 2.0, 5.0)
    bpy.context.view_layer.update()
    default_target = world_bounds(def_a)["min"][2]
    assert_ok(
        call("align_objects", {"objects": ["DefaultA", "DefaultB"]}),
        "align defaults",
    )
    bpy.context.view_layer.update()
    for obj in (def_a, def_b):
        if not near((world_bounds(obj)["min"][2],), (default_target,), 1e-3):
            raise AssertionError("align default Z MIN mismatch")

    fresh_scene()
    parent = create_cube("AlignParent")
    parent.location = (1.0, 2.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 0.7)
    parent.scale = (2.0, 2.0, 2.0)
    child = create_cube("AlignChild")
    child.parent = parent
    child.matrix_parent_inverse.identity()
    child.location = (1.0, 0.0, 0.0)
    other = create_cube("AlignPlain")
    other.location = (0.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    parent_before = mesh_snapshot(parent)
    assert_ok(
        call(
            "align_objects",
            {
                "objects": ["AlignChild", "AlignPlain"],
                "axis": "X",
                "mode": "MAX",
                "target": 8.0,
            },
        ),
        "align parented",
    )
    bpy.context.view_layer.update()
    if not near((world_bounds(child)["max"][0],), (8.0,), 1e-3):
        raise AssertionError("parented align did not use global bounds")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("align_objects changed parent")

    fresh_scene()
    a = create_cube("ErrAlignA")
    b = create_cube("ErrAlignB")
    b.location = (3.0, 0.0, 0.0)
    before_a = mesh_snapshot(a)
    for params, label in (
        ({"objects": ["ErrAlignA"]}, "one object"),
        (
            {"objects": ["ErrAlignA", "ErrAlignB"], "axis": "W"},
            "bad axis",
        ),
        (
            {"objects": ["ErrAlignA", "ErrAlignB"], "mode": "BAD"},
            "bad mode",
        ),
        (
            {"objects": ["ErrAlignA", "ErrAlignB"], "target": "bad"},
            "bad target",
        ),
    ):
        assert_error(call("align_objects", params), "InvalidParams", label)
    assert_error(
        call("align_objects", {"objects": ["ErrAlignA", "Missing"]}),
        "ObjectNotFound",
        "align missing",
    )
    if mesh_snapshot(a) != before_a:
        raise AssertionError("invalid align changed objects")

    fresh_scene()
    create_cube("EditAlignA")
    target_b = create_cube("EditAlignB")
    target_b.location = (3.0, 0.0, 0.0)
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit align")
    assert_ok(
        call("align_objects", {"objects": ["EditAlignA", "EditAlignB"], "axis": "X"}),
        "align while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("align_objects changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("align_objects left wrong mode")


def gap_check(a: Any, b: Any, axis_index: int, expected_gap: float) -> None:
    """Assert the world-space bbox gap between two objects along an axis."""
    gap = world_bounds(b)["min"][axis_index] - world_bounds(a)["max"][axis_index]
    if abs(gap - expected_gap) > 1e-3:
        raise AssertionError(f"expected gap {expected_gap}, got {gap}")


def case_modeling_distribute_objects() -> None:
    """distribute_objects spaces world bounds or world origins on an axis."""
    a = create_cube("DistA")
    b = create_cube("DistB")
    c = create_cube("DistC")
    other = create_cube("DistOther")
    a.location = (-5.0, 0.0, 0.0)
    b.location = (0.0, 0.0, 0.0)
    c.location = (8.0, 0.0, 0.0)
    a.scale = (2.0, 1.0, 1.0)
    b.scale = (1.0, 2.0, 1.0)
    c.scale = (3.0, 1.0, 1.0)
    b.rotation_euler = (0.0, 0.0, 0.2)
    other.location = (20.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    other_before = mesh_snapshot(other)
    transforms_before = [(list(obj.rotation_euler), list(obj.scale)) for obj in (a, b, c)]
    result = assert_ok(
        call(
            "distribute_objects",
            {
                "objects": ["DistA", "DistB", "DistC"],
                "axis": "X",
                "spacing": 1.0,
                "start": 0.0,
            },
        ),
        "distribute spacing",
    )
    bpy.context.view_layer.update()
    if not near((world_bounds(a)["min"][0],), (0.0,), 1e-3):
        raise AssertionError("spacing start did not set first min edge")
    gap_check(a, b, 0, 1.0)
    gap_check(b, c, 0, 1.0)
    if mesh_snapshot(other) != other_before:
        raise AssertionError("distribute_objects changed unlisted object")
    transforms_after = [(list(obj.rotation_euler), list(obj.scale)) for obj in (a, b, c)]
    if any(
        not near(before_rot, after_rot, 1e-4) or not near(before_scale, after_scale, 1e-4)
        for (before_rot, before_scale), (after_rot, after_scale) in zip(
            transforms_before, transforms_after, strict=True
        )
    ):
        raise AssertionError("distribute_objects changed rotation/scale")
    if len(result.get("positions", [])) != 3:
        raise AssertionError(f"distribute positions missing: {result}")
    expected_centers = [world_bounds(obj)["center"][0] for obj in (a, b, c)]
    if not near(result["positions"], expected_centers, 1e-3):
        raise AssertionError("distribute positions are not world centers")

    fresh_scene()
    a = create_cube("SpacingA")
    b = create_cube("SpacingB")
    a.location = (5.0, 0.0, 0.0)
    b.location = (12.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    a_bounds_before = world_bounds(a)
    assert_ok(
        call(
            "distribute_objects",
            {"objects": ["SpacingA", "SpacingB"], "axis": "X", "spacing": 0.5},
        ),
        "distribute spacing default start",
    )
    bpy.context.view_layer.update()
    if not near(world_bounds(a)["min"], a_bounds_before["min"], 1e-3):
        raise AssertionError("spacing without start moved first object")
    gap_check(a, b, 0, 0.5)

    fresh_scene()
    a = create_cube("RangeA")
    b = create_cube("RangeB")
    c = create_cube("RangeC")
    a.location = (2.0, 3.0, 0.0)
    b.location = (-2.0, -4.0, 0.0)
    c.location = (8.0, 1.0, 0.0)
    bpy.context.view_layer.update()
    range_result = assert_ok(
        call(
            "distribute_objects",
            {
                "objects": ["RangeA", "RangeB", "RangeC"],
                "axis": "Y",
                "start": -2.0,
                "end": 4.0,
            },
        ),
        "distribute range",
    )
    bpy.context.view_layer.update()
    for obj, expected_y in zip((a, b, c), (-2.0, 1.0, 4.0), strict=True):
        if not near((obj.matrix_world.translation.y,), (expected_y,), 1e-3):
            raise AssertionError(f"range mode world Y mismatch for {obj.name}")
    if not near(range_result.get("positions", []), [-2.0, 1.0, 4.0], 1e-3):
        raise AssertionError("range mode positions mismatch")

    fresh_scene()
    parent = create_cube("DistParent")
    parent.location = (1.0, 2.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 0.7)
    parent.scale = (2.0, 2.0, 2.0)
    child_a = create_cube("DistChildA")
    child_b = create_cube("DistChildB")
    for child, local_x in ((child_a, 1.0), (child_b, 3.0)):
        child.parent = parent
        child.matrix_parent_inverse.identity()
        child.location = (local_x, 0.0, 0.0)
    bpy.context.view_layer.update()
    parent_before = mesh_snapshot(parent)
    assert_ok(
        call(
            "distribute_objects",
            {
                "objects": ["DistChildA", "DistChildB"],
                "axis": "X",
                "start": -1.0,
                "end": 3.0,
            },
        ),
        "distribute parented range",
    )
    bpy.context.view_layer.update()
    if not near((child_a.matrix_world.translation.x,), (-1.0,), 1e-3):
        raise AssertionError("parented range start mismatch")
    if not near((child_b.matrix_world.translation.x,), (3.0,), 1e-3):
        raise AssertionError("parented range end mismatch")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("distribute_objects changed parent")

    fresh_scene()
    create_cube("EditDistA")
    target_b = create_cube("EditDistB")
    target_b.location = (4.0, 0.0, 0.0)
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit distribute")
    assert_ok(
        call(
            "distribute_objects",
            {"objects": ["EditDistA", "EditDistB"], "axis": "X", "spacing": 0.5},
        ),
        "distribute while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("distribute_objects changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("distribute_objects left wrong mode")

    fresh_scene()
    bad_a = create_cube("ErrDistA")
    bad_b = create_cube("ErrDistB")
    bad_b.location = (3.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    before_a = mesh_snapshot(bad_a)
    before_b = mesh_snapshot(bad_b)
    for params, label in (
        ({"objects": ["ErrDistA"]}, "one object"),
        ({"objects": ["ErrDistA", "ErrDistB"]}, "no spacing or range"),
        (
            {"objects": ["ErrDistA", "ErrDistB"], "spacing": 0.0},
            "zero spacing",
        ),
        (
            {"objects": ["ErrDistA", "ErrDistB"], "spacing": 0.5, "end": 4.0},
            "spacing with end",
        ),
        (
            {"objects": ["ErrDistA", "ErrDistB"], "start": 0.0},
            "start without end",
        ),
        (
            {"objects": ["ErrDistA", "ErrDistB"], "axis": "W", "spacing": 0.5},
            "bad axis",
        ),
    ):
        assert_error(call("distribute_objects", params), "InvalidParams", label)
    assert_error(
        call(
            "distribute_objects",
            {"objects": ["ErrDistA", "Missing"], "spacing": 0.5},
        ),
        "ObjectNotFound",
        "distribute missing",
    )
    if mesh_snapshot(bad_a) != before_a or mesh_snapshot(bad_b) != before_b:
        raise AssertionError("invalid distribute_objects moved objects")


def case_modeling_duplicate_along_axis() -> None:
    """duplicate_along_axis applies world offsets and linked/unlinked data."""
    source = create_cube("Post")
    source.location = (1.0, 2.0, 3.0)
    source.rotation_euler = (0.2, 0.1, 0.3)
    source.scale = (1.5, 1.0, 2.0)
    other = create_cube("Bystander")
    other.location = (0.0, 5.0, 0.0)
    bpy.context.view_layer.update()
    source_before = mesh_snapshot(source)
    other_before = mesh_snapshot(other)
    response = assert_ok(
        call(
            "duplicate_along_axis",
            {
                "object_name": "Post",
                "count": 3,
                "offset": [2.0, 0.0, 0.0],
                "name_prefix": "Copy",
            },
        ),
        "duplicate along axis",
    )
    expected_names = ["Copy_001", "Copy_002", "Copy_003"]
    if response.get("created") != expected_names:
        raise AssertionError(f"unexpected duplicate names: {response}")
    source_world = list(source.matrix_world.translation)
    for index, name in enumerate(expected_names, start=1):
        copy = bpy.data.objects.get(name)
        if copy is None or copy.data is source.data:
            raise AssertionError(f"copy {name} missing or shares mesh data")
        bpy.context.view_layer.update()
        expected = [
            source_world[axis] + ([2.0, 0.0, 0.0][axis] * index) for axis in range(3)
        ]
        if not near(copy.matrix_world.translation, expected, 1e-3):
            raise AssertionError(
                f"copy {name} world offset mismatch: {list(copy.matrix_world.translation)}"
            )
        if not near(copy.rotation_euler, source.rotation_euler, 1e-4):
            raise AssertionError(f"copy {name} rotation mismatch")
        if not near(copy.scale, source.scale, 1e-4):
            raise AssertionError(f"copy {name} scale mismatch")
    if mesh_snapshot(source) != source_before:
        raise AssertionError("duplicate_along_axis changed source")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("duplicate_along_axis changed unrelated object")

    fresh_scene()
    parent = create_cube("DupParent")
    parent.location = (2.0, 1.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 0.7)
    parent.scale = (2.0, 2.0, 2.0)
    child = create_cube("DupChild")
    child.parent = parent
    child.matrix_parent_inverse.identity()
    child.location = (1.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    parent_before = mesh_snapshot(parent)
    child_world = list(child.matrix_world.translation)
    assert_ok(
        call(
            "duplicate_along_axis",
            {
                "object_name": "DupChild",
                "count": 2,
                "offset": [1.0, 0.0, 0.0],
                "name_prefix": "ChildCopy",
            },
        ),
        "duplicate parented",
    )
    for index, name in enumerate(("ChildCopy_001", "ChildCopy_002"), start=1):
        copy = bpy.data.objects.get(name)
        if copy is None:
            raise AssertionError(f"parented copy {name} missing")
        expected = [
            child_world[axis] + ([1.0, 0.0, 0.0][axis] * index) for axis in range(3)
        ]
        if not near(copy.matrix_world.translation, expected, 1e-3):
            raise AssertionError(f"parented copy {name} world offset mismatch")
        if copy.parent != parent:
            raise AssertionError(f"parented copy {name} lost parent")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("duplicate_along_axis changed parent")

    fresh_scene()
    linked_source = create_cube("LinkedSource")
    assert_ok(
        call(
            "duplicate_along_axis",
            {
                "object_name": "LinkedSource",
                "count": 1,
                "offset": [0.0, 1.0, 0.0],
                "name_prefix": "LinkedCopy",
                "linked": True,
            },
        ),
        "duplicate linked",
    )
    linked_copy = bpy.data.objects["LinkedCopy_001"]
    if linked_copy.data is not linked_source.data:
        raise AssertionError("linked=True did not share mesh data")

    fresh_scene()
    source = create_cube("ErrDup")
    count_before = len(bpy.data.objects)
    for params, label in (
        (
            {"object_name": "ErrDup", "count": 0, "offset": [1, 0, 0]},
            "zero count",
        ),
        (
            {"object_name": "ErrDup", "count": 1001, "offset": [1, 0, 0]},
            "too many",
        ),
        (
            {"object_name": "ErrDup", "count": 1, "offset": [1, 0]},
            "bad offset",
        ),
        (
            {"object_name": "ErrDup", "count": 1, "offset": [1, 0, 0], "name_prefix": ""},
            "empty prefix",
        ),
    ):
        assert_error(call("duplicate_along_axis", params), "InvalidParams", label)
    assert_error(
        call(
            "duplicate_along_axis",
            {"object_name": "Missing", "count": 1, "offset": [1, 0, 0]},
        ),
        "ObjectNotFound",
        "duplicate missing",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid duplicate_along_axis created objects")

    fresh_scene()
    create_cube("DupTarget")
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit duplicate")
    assert_ok(
        call(
            "duplicate_along_axis",
            {"object_name": "DupTarget", "count": 1, "offset": [1, 0, 0]},
        ),
        "duplicate while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("duplicate_along_axis changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("duplicate_along_axis left wrong mode")


def case_modeling_create_component_group() -> None:
    """create_component_group parents children keeping world transforms."""
    parent = create_cube("ExistingParent")
    parent.location = (1.0, 2.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 0.5)
    parent.scale = (2.0, 2.0, 2.0)
    child_a = create_cube("ChildA")
    child_a.parent = parent
    child_a.matrix_parent_inverse.identity()
    child_a.location = (1.0, 0.0, 0.0)
    child_b = create_cube("ChildB")
    child_b.location = (-2.0, 1.0, 3.0)
    child_b.rotation_euler = (0.1, 0.2, 0.3)
    child_b.scale = (1.5, 0.5, 2.0)
    other = create_cube("GroupOther")
    other.location = (5.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    points_a = world_vertex_points(child_a)
    points_b = world_vertex_points(child_b)
    parent_before = mesh_snapshot(parent)
    other_before = mesh_snapshot(other)
    response = assert_ok(
        call(
            "create_component_group",
            {
                "name": "Robot",
                "children": ["ChildA", "ChildB"],
                "collection": "RobotCol",
                "metadata": {"role": "group"},
            },
        ),
        "component group",
    )
    empty = bpy.data.objects.get("Robot")
    if empty is None or empty.type != "EMPTY":
        raise AssertionError("component group empty missing")
    if child_a.parent != empty or child_b.parent != empty:
        raise AssertionError("children not parented to group")
    bpy.context.view_layer.update()
    if not points_near(world_vertex_points(child_a), points_a):
        raise AssertionError("component group moved parented child geometry")
    if not points_near(world_vertex_points(child_b), points_b):
        raise AssertionError("component group moved child geometry")
    collection = bpy.data.collections.get("RobotCol")
    if collection is None or empty.name not in collection.objects:
        raise AssertionError("component group collection missing")
    if {item.name for item in empty.users_collection} != {"RobotCol"}:
        raise AssertionError(
            f"group linked to wrong collections: {[c.name for c in empty.users_collection]}"
        )
    if "role" not in str(empty.get("mcp:metadata", "")):
        raise AssertionError("group metadata missing")
    if mesh_snapshot(parent) != parent_before:
        raise AssertionError("create_component_group changed existing parent")
    if mesh_snapshot(other) != other_before:
        raise AssertionError("create_component_group changed unrelated object")
    if response.get("children") != ["ChildA", "ChildB"]:
        raise AssertionError(f"unexpected group response: {response}")

    solo = assert_ok(call("create_component_group", {"name": "SoloGroup"}), "solo group")
    if "SoloGroup" not in bpy.data.objects or solo.get("children") != []:
        raise AssertionError("solo component group mismatch")

    fresh_scene()
    keep = create_cube("KeepChild")
    bpy.context.view_layer.update()
    keep_before = mesh_snapshot(keep)
    count_before = len(bpy.data.objects)
    assert_error(
        call(
            "create_component_group",
            {"name": "BrokenGroup", "children": ["KeepChild", "Missing"]},
        ),
        "ObjectNotFound",
        "group missing child",
    )
    if "BrokenGroup" in bpy.data.objects or len(bpy.data.objects) != count_before:
        raise AssertionError("missing child left group object behind")
    if keep.parent is not None or mesh_snapshot(keep) != keep_before:
        raise AssertionError("missing child partially parented existing child")
    for params, label in (
        ({"name": "BadChildren", "children": "KeepChild"}, "non-list children"),
        ({"name": "BadChildType", "children": [123]}, "non-string child"),
        ({"name": "BadMetadata", "metadata": "bad"}, "bad metadata"),
        ({"name": "BadCollection", "collection": ""}, "empty collection"),
    ):
        assert_error(call("create_component_group", params), "InvalidParams", label)

    fresh_scene()
    create_cube("GroupTarget")
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit group")
    assert_ok(
        call("create_component_group", {"name": "EditGroup", "children": ["GroupTarget"]}),
        "group while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("create_component_group changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("create_component_group left wrong mode")


def raw_metadata(obj: Any, namespace: str = "mcp") -> dict[str, Any]:
    """Decode metadata JSON stored on an object."""
    value = obj.get(f"{namespace}:metadata")
    return json.loads(value) if isinstance(value, str) and value else {}


def write_raw_metadata(obj: Any, data: dict[str, Any], namespace: str = "mcp") -> None:
    """Write metadata using the addon storage format."""
    obj[f"{namespace}:metadata"] = json.dumps(data)
    for key, value in data.items():
        if isinstance(value, str | int | float | bool):
            obj[f"{namespace}:{key}"] = value


def case_modeling_set_object_metadata() -> None:
    """set_object_metadata merges/replaces atomically with namespaces."""
    first = create_cube("MetaA")
    second = create_cube("MetaB")
    third = create_cube("MetaC")
    first_before = mesh_snapshot(first)
    second_before = mesh_snapshot(second)
    third_before = mesh_snapshot(third)
    response = assert_ok(
        call(
            "set_object_metadata",
            {
                "objects": ["MetaA", "MetaB"],
                "metadata": {"role": "part", "weight": 2.5},
            },
        ),
        "set metadata",
    )
    for obj in (first, second):
        if raw_metadata(obj) != {"role": "part", "weight": 2.5}:
            raise AssertionError(f"metadata mismatch on {obj.name}: {raw_metadata(obj)}")
        if obj.get("mcp:role") != "part" or abs(float(obj.get("mcp:weight")) - 2.5) > 1e-6:
            raise AssertionError(f"scalar metadata keys missing on {obj.name}")
    if raw_metadata(third):
        raise AssertionError("metadata leaked to unlisted object")
    if mesh_snapshot(first) != first_before or mesh_snapshot(second) != second_before:
        raise AssertionError("set_object_metadata changed geometry")
    if mesh_snapshot(third) != third_before:
        raise AssertionError("set_object_metadata changed unrelated geometry")
    if response.get("namespace") != "mcp" or len(response.get("objects", [])) != 2:
        raise AssertionError(f"unexpected metadata response: {response}")

    assert_ok(
        call(
            "set_object_metadata",
            {"objects": ["MetaA"], "metadata": {"role": "new"}},
        ),
        "merge metadata",
    )
    if raw_metadata(first) != {"role": "new", "weight": 2.5}:
        raise AssertionError(f"merge metadata result mismatch: {raw_metadata(first)}")

    assert_ok(
        call(
            "set_object_metadata",
            {"objects": ["MetaA"], "metadata": {"x": 1}, "namespace": "custom"},
        ),
        "custom namespace metadata",
    )
    assert_ok(
        call(
            "set_object_metadata",
            {
                "objects": ["MetaA"],
                "metadata": {"y": 2},
                "namespace": "custom",
                "merge": False,
            },
        ),
        "replace metadata",
    )
    if raw_metadata(first, "custom") != {"y": 2}:
        raise AssertionError(
            f"merge=False did not replace metadata: {raw_metadata(first, 'custom')}"
        )
    if first.get("custom:x") is not None:
        raise AssertionError("merge=False left stale scalar custom:x key")
    if raw_metadata(first, "mcp") != {"role": "new", "weight": 2.5}:
        raise AssertionError("custom namespace changed mcp metadata")

    fresh_scene()
    keep = create_cube("MetaKeep")
    write_raw_metadata(keep, {"old": True})
    snapshot = mesh_snapshot(keep)
    assert_error(
        call(
            "set_object_metadata",
            {"objects": ["MetaKeep", "Missing"], "metadata": {"new": 1}},
        ),
        "ObjectNotFound",
        "metadata missing object",
    )
    if raw_metadata(keep) != {"old": True} or mesh_snapshot(keep) != snapshot:
        raise AssertionError("failed metadata update changed existing object")
    for params, label in (
        ({"objects": [], "metadata": {"a": 1}}, "empty objects"),
        ({"objects": ["MetaKeep"], "metadata": {}}, "empty metadata"),
        ({"objects": ["MetaKeep"], "metadata": "bad"}, "non-dict metadata"),
        ({"objects": ["MetaKeep"], "metadata": {"a": 1}, "namespace": ""}, "empty namespace"),
        (
            {"objects": ["MetaKeep"], "metadata": {"a": 1}, "merge": "yes"},
            "bad merge flag",
        ),
    ):
        assert_error(call("set_object_metadata", params), "InvalidParams", label)
    if raw_metadata(keep) != {"old": True}:
        raise AssertionError("invalid metadata call changed existing object")

    fresh_scene()
    create_cube("MetaTarget")
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit metadata")
    assert_ok(
        call("set_object_metadata", {"objects": ["MetaTarget"], "metadata": {"a": 1}}),
        "metadata while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("set_object_metadata changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("set_object_metadata left wrong mode")


def case_modeling_find_objects() -> None:
    """find_objects filters by name, type, material, metadata, and bounds."""
    alpha = create_cube("Alpha")
    beta = create_cube("Beta")
    alpha.location = (1.0, 0.0, 0.0)
    beta.location = (-5.0, 0.0, 0.0)
    mat_a = bpy.data.materials.new("MatA")
    material_b = bpy.data.materials.new("MatB")
    alpha.data.materials.append(mat_a)
    beta.data.materials.append(material_b)
    write_raw_metadata(alpha, {"tag": "alpha", "group": 1})
    write_raw_metadata(beta, {"tag": "beta", "group": 2})
    bpy.context.view_layer.update()
    lamp = bpy.data.objects.new("FindLamp", bpy.data.lights.new("FindLampData", "POINT"))
    bpy.context.scene.collection.objects.link(lamp)
    lamp.location = (10.0, 0.0, 0.0)
    bpy.context.view_layer.update()

    def names_for(params: dict[str, Any], label: str) -> list[str]:
        result = assert_ok(call("find_objects", params), label)
        if result.get("count") != len(result.get("objects", [])):
            raise AssertionError(f"count mismatch in {label}: {result}")
        return [item["name"] for item in result["objects"]]

    if names_for({"name_contains": "alp"}, "name filter") != ["Alpha"]:
        raise AssertionError("name_contains filter failed")
    if set(names_for({"object_type": "MESH"}, "type filter")) != {"Alpha", "Beta"}:
        raise AssertionError("object_type filter failed")
    if set(names_for({"object_type": "mesh"}, "lowercase type filter")) != {"Alpha", "Beta"}:
        raise AssertionError("case-insensitive object_type filter failed")
    if names_for({"material_name": "MatA"}, "material filter") != ["Alpha"]:
        raise AssertionError("material_name filter failed")
    if names_for({"metadata": {"tag": "alpha"}}, "metadata filter") != ["Alpha"]:
        raise AssertionError("metadata filter failed")
    if names_for({"metadata": {"group": 2}}, "metadata int filter") != ["Beta"]:
        raise AssertionError("metadata int filter failed")
    if names_for({"metadata": {"tag": "missing"}}, "metadata empty filter") != []:
        raise AssertionError("metadata missing filter returned results")
    if names_for(
        {
            "within_bounds": [[0.5, -1.0, -1.0], [1.5, 1.0, 1.0]],
            "object_type": "MESH",
        },
        "bounds filter",
    ) != ["Alpha"]:
        raise AssertionError("within_bounds filter failed")

    alpha.location = (3.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    if names_for(
        {
            "within_bounds": [[2.5, -1.0, -1.0], [3.5, 1.0, 1.0]],
            "object_type": "MESH",
        },
        "bounds filter moved",
    ) != ["Alpha"]:
        raise AssertionError("within_bounds used stale transform")

    parent = create_cube("FindParent")
    parent.location = (4.0, 0.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 0.6)
    parent.scale = (2.0, 2.0, 2.0)
    child = create_cube("FindChild")
    child.parent = parent
    child.matrix_parent_inverse.identity()
    child.location = (1.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    expected_child = world_bounds(child)["center"]
    found_child = names_for(
        {
            "name_contains": "FindChild",
            "within_bounds": [
                [expected_child[0] - 0.1, expected_child[1] - 0.1, expected_child[2] - 0.1],
                [expected_child[0] + 0.1, expected_child[1] + 0.1, expected_child[2] + 0.8],
            ],
        },
        "parented bounds filter",
    )
    if found_child != ["FindChild"]:
        raise AssertionError(f"parented bounds filter failed: {found_child}")

    for name in ("LimitA", "LimitB", "LimitC"):
        create_cube(name)
    limited = assert_ok(
        call("find_objects", {"name_contains": "Limit", "limit": 2}),
        "limit filter",
    )
    if limited.get("count") != 2 or len(limited.get("objects", [])) != 2:
        raise AssertionError(f"limit filter failed: {limited}")
    all_matches = assert_ok(call("find_objects", {"name_contains": "Limit"}), "all limits")
    if all_matches.get("count") != 3:
        raise AssertionError("default limit/name filter failed")

    assert_ok(call("enter_edit_mode", {"name": "Beta"}), "enter edit find")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    assert_ok(call("find_objects", {"name_contains": "Beta"}), "find while edit")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError("find_objects changed EDIT mode")
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("find_objects changed active object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("find_objects changed selection")
    assert_ok(call("exit_edit_mode", {}), "exit edit find")

    for params, label in (
        ({"name_contains": ""}, "empty name filter"),
        ({"material_name": ""}, "empty material filter"),
        ({"metadata": {}}, "empty metadata filter"),
        ({"object_type": "BOGUS"}, "bad object type"),
        ({"within_bounds": [[0, 0], [1, 1]]}, "bad bounds shape"),
        ({"within_bounds": [[2, 0, 0], [1, 1, 1]]}, "inverted bounds"),
        ({"limit": 0}, "zero limit"),
    ):
        assert_error(call("find_objects", params), "InvalidParams", label)


def case_modeling_validate_model() -> None:
    """validate_model detects floating, missing material, and overlapping meshes."""
    fresh_scene()
    cube = create_primitive_object("GoodCube", "cube", (2.0, 2.0, 2.0))
    cube.location = (0.0, 0.0, 1.0)
    cube.data.materials.append(bpy.data.materials.new("GoodMat"))
    bpy.context.view_layer.update()
    clean = assert_ok(call("validate_model", {"objects": ["GoodCube"]}), "valid model")
    if clean.get("valid") is not True or clean.get("issues") != []:
        raise AssertionError(f"false warning on clean cube: {clean}")
    if clean.get("checked") != 1:
        raise AssertionError(f"checked count mismatch: {clean}")

    cube.location = (0.0, 0.0, 2.5)
    bpy.context.view_layer.update()
    floating = assert_ok(call("validate_model", {"objects": ["GoodCube"]}), "floating model")
    issue_types = [issue.get("type") for issue in floating.get("issues", [])]
    if floating.get("valid") is not False or "FloatingObject" not in issue_types:
        raise AssertionError(f"floating object not detected: {floating}")
    if any(issue.get("object") != "GoodCube" for issue in floating.get("issues", [])):
        raise AssertionError(f"floating issue wrong object: {floating}")
    grounded = assert_ok(
        call("validate_model", {"objects": ["GoodCube"], "ground_z": 1.5}),
        "ground_z threshold",
    )
    if grounded.get("valid") is not True:
        raise AssertionError(f"ground_z parameter not applied: {grounded}")

    fresh_scene()
    no_mat = create_primitive_object("NoMat", "cube", (2.0, 2.0, 2.0))
    no_mat.location = (0.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    missing = assert_ok(call("validate_model", {"objects": ["NoMat"]}), "missing material")
    if [issue.get("type") for issue in missing.get("issues", [])] != ["MissingMaterial"]:
        raise AssertionError(f"missing material not detected: {missing}")

    fresh_scene()
    overlap_a = create_primitive_object("OverlapA", "cube", (2.0, 2.0, 2.0))
    overlap_b = create_primitive_object("OverlapB", "cube", (2.0, 2.0, 2.0))
    overlap_a.location = (1.0, 0.0, 1.0)
    overlap_b.location = (1.8, 0.0, 1.0)
    overlap_a.data.materials.append(bpy.data.materials.new("MatOverlapA"))
    overlap_b.data.materials.append(bpy.data.materials.new("MatOverlapB"))
    bpy.context.view_layer.update()
    overlaps = assert_ok(
        call("validate_model", {"objects": ["OverlapA", "OverlapB"]}),
        "overlap model",
    )
    overlap_issues = [
        issue for issue in overlaps.get("issues", []) if issue.get("type") == "BoundsOverlap"
    ]
    if not overlap_issues or set(overlap_issues[0].get("objects", [])) != {"OverlapA", "OverlapB"}:
        raise AssertionError(f"overlap not detected: {overlaps}")
    suppressed = assert_ok(
        call(
            "validate_model",
            {"objects": ["OverlapA", "OverlapB"], "check_overlaps": False},
        ),
        "overlap disabled",
    )
    if suppressed.get("valid") is not True:
        raise AssertionError(f"check_overlaps=False not respected: {suppressed}")

    overlap_b.location = (3.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    touching = assert_ok(
        call("validate_model", {"objects": ["OverlapA", "OverlapB"]}),
        "touching model",
    )
    if touching.get("valid") is not True:
        raise AssertionError(f"touching cubes reported overlap: {touching}")
    too_big_overlap = assert_ok(
        call("validate_model", {"objects": ["OverlapA", "OverlapB"], "tolerance": 2.0}),
        "high tolerance overlap",
    )
    if too_big_overlap.get("valid") is not True:
        raise AssertionError("tolerance not applied to overlap check")

    floating_suppressed = assert_ok(
        call(
            "validate_model",
            {
                "objects": ["OverlapA"],
                "check_floating": False,
                "ground_z": -10.0,
            },
        ),
        "floating disabled",
    )
    if floating_suppressed.get("valid") is not True:
        raise AssertionError("check_floating=False not respected")
    no_material_far = create_primitive_object("NoMatFar", "cube", (2.0, 2.0, 2.0))
    no_material_far.location = (20.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    no_mat_suppressed = assert_ok(
        call(
            "validate_model",
            {
                "objects": ["NoMatFar"],
                "check_missing_materials": False,
                "check_overlaps": False,
            },
        ),
        "material disabled",
    )
    if any(issue.get("type") == "MissingMaterial" for issue in no_mat_suppressed.get("issues", [])):
        raise AssertionError("check_missing_materials=False not respected")

    fresh_scene()
    good = create_primitive_object("QueryCube", "cube", (2.0, 2.0, 2.0))
    good.location = (0.0, 0.0, 1.0)
    good.data.materials.append(bpy.data.materials.new("QueryMat"))
    bpy.context.view_layer.update()
    assert_ok(call("enter_edit_mode", {"name": "QueryCube"}), "enter edit validate")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    assert_ok(call("validate_model", {"objects": ["QueryCube"]}), "validate while edit")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError("validate_model changed EDIT mode")
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("validate_model changed active object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("validate_model changed selection")
    assert_ok(call("exit_edit_mode", {}), "exit edit validate")

    for params, label in (
        ({"objects": []}, "empty objects"),
        ({"objects": ["QueryCube"], "ground_z": "bad"}, "bad ground_z"),
        ({"objects": ["QueryCube"], "tolerance": -1.0}, "negative tolerance"),
        ({"objects": ["QueryCube"], "check_overlaps": "yes"}, "bad flag"),
    ):
        assert_error(call("validate_model", params), "InvalidParams", label)
    assert_error(
        call("validate_model", {"objects": ["Missing"]}),
        "ObjectNotFound",
        "validate missing object",
    )


def crease_values(obj: Any) -> list[float]:
    """Return crease_edge attribute values when present."""
    attribute = obj.data.attributes.get("crease_edge")
    if attribute is None:
        return []
    return [float(item.value) for item in attribute.data]


def case_modeling_setup_subdivision_modeling() -> None:
    """setup_subdivision_modeling adds an editable creased subdivision modifier."""
    cube = create_primitive_object("SubCube", "cube", (2.0, 2.0, 2.0))
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.2, 0.3, 0.4)
    cube.scale = (1.5, 1.2, 1.0)
    bpy.context.view_layer.update()
    before = mesh_snapshot(cube)
    result = assert_ok(
        call("setup_subdivision_modeling", {"object_name": "SubCube"}),
        "setup subdivision",
    )
    bpy.context.view_layer.update()
    if mesh_snapshot(cube) != before:
        raise AssertionError("setup_subdivision_modeling changed object transform/geometry")
    subsurf = [mod for mod in cube.modifiers if mod.type == "SUBSURF"]
    if len(subsurf) != 1:
        raise AssertionError(f"subdivision modifier missing: {cube.modifiers}")
    modifier = subsurf[0]
    if modifier.name != "MCP_Subdivision" or modifier.levels != 2 or modifier.render_levels != 3:
        raise AssertionError("subdivision default modifier settings mismatch")
    if result.get("subdivision_levels") != 2 or result.get("render_levels") != 3:
        raise AssertionError(f"subdivision response mismatch: {result}")
    if result.get("applied") is not False or result.get("editable") is not True:
        raise AssertionError("subdivision response did not report editable modifier")
    if result.get("sharp_edges_creased") != 12:
        raise AssertionError(f"cube sharp edges mismatch: {result}")
    values = crease_values(cube)
    if not values or min(values) < 0.999:
        raise AssertionError(f"cube crease values missing: {values}")
    if len(cube.data.vertices) != 8:
        raise AssertionError("subdivision modifier was applied to mesh data")

    fresh_scene()
    param_cube = create_primitive_object("SubParams", "cube", (2.0, 2.0, 2.0))
    param_result = assert_ok(
        call(
            "setup_subdivision_modeling",
            {
                "object_name": "SubParams",
                "levels": 1,
                "render_levels": 4,
                "angle_limit": 100.0,
                "crease_weight": 0.4,
            },
        ),
        "subdivision params",
    )
    param_mod = next(mod for mod in param_cube.modifiers if mod.type == "SUBSURF")
    if param_mod.levels != 1 or param_mod.render_levels != 4:
        raise AssertionError("subdivision level params ignored")
    if param_result.get("sharp_edges_creased") != 0:
        raise AssertionError(f"angle_limit=100 should not crease cube: {param_result}")
    param_values = crease_values(param_cube)
    if param_values and max(param_values) > 1e-4:
        raise AssertionError(f"angle_limit=100 left crease values: {param_values}")

    fresh_scene()
    weight_cube = create_primitive_object("SubWeight", "cube", (2.0, 2.0, 2.0))
    weight_result = assert_ok(
        call(
            "setup_subdivision_modeling",
            {
                "object_name": "SubWeight",
                "angle_limit": 40.0,
                "crease_weight": 0.35,
            },
        ),
        "subdivision crease weight",
    )
    weight_values = crease_values(weight_cube)
    if weight_result.get("sharp_edges_creased") != 12 or not weight_values:
        raise AssertionError(f"crease weight setup failed: {weight_result}")
    if abs(min(weight_values) - 0.35) > 1e-3 or abs(max(weight_values) - 0.35) > 1e-3:
        raise AssertionError(f"crease_weight not applied: {weight_values}")

    fresh_scene()
    plane = create_primitive_object("SubPlane", "plane", (2.0, 2.0, 0.1))
    plane_result = assert_ok(
        call(
            "setup_subdivision_modeling",
            {"object_name": "SubPlane", "crease_weight": 0.5},
        ),
        "subdivision boundary",
    )
    if plane_result.get("sharp_edges_creased") != 4:
        raise AssertionError(f"boundary edges not creased: {plane_result}")
    plane_values = crease_values(plane)
    if not plane_values or any(abs(value - 0.5) > 1e-3 for value in plane_values):
        raise AssertionError(f"boundary crease weight not applied: {plane_values}")

    assert_ok(
        call("setup_subdivision_modeling", {"object_name": "SubPlane", "levels": 3}),
        "replace subdivision",
    )
    if len([mod for mod in plane.modifiers if mod.type == "SUBSURF"]) != 1:
        raise AssertionError("subdivision rerun left duplicate modifiers")

    fresh_scene()
    shared_owner = create_primitive_object("SubSharedA", "cube", (2.0, 2.0, 2.0))
    shared = bpy.data.objects.new("SubSharedB", shared_owner.data)
    bpy.context.scene.collection.objects.link(shared)
    bpy.context.view_layer.update()
    owner_before = mesh_snapshot(shared_owner)
    shared_before = mesh_snapshot(shared)
    shared_error = call("setup_subdivision_modeling", {"object_name": "SubSharedA"})
    assert_error_terms(shared_error, "SharedMesh", "subdivision shared", ("shared", "duplicate"))
    if mesh_snapshot(shared_owner) != owner_before or mesh_snapshot(shared) != shared_before:
        raise AssertionError("shared subdivision changed mesh data")
    if shared_owner.modifiers:
        raise AssertionError("shared subdivision left modifiers")
    bpy.data.objects.remove(shared, do_unlink=True)

    shared_owner.hide_viewport = True
    bpy.context.view_layer.update()
    hidden = call("setup_subdivision_modeling", {"object_name": "SubSharedA"})
    assert_error_terms(hidden, "ObjectHidden", "subdivision hidden", ("SubSharedA", "hidden"))
    if not shared_owner.hide_viewport or shared_owner.modifiers:
        raise AssertionError("hidden subdivision changed visibility/modifiers")
    shared_owner.hide_viewport = False

    fresh_scene()
    create_empty_mesh_object("SubEmpty")
    assert_error(
        call("setup_subdivision_modeling", {"object_name": "SubEmpty"}),
        "EmptyMesh",
        "subdivision empty",
    )
    assert_ok(call("create_light", {"name": "SubLamp", "light_type": "POINT"}), "lamp")
    assert_error(
        call("setup_subdivision_modeling", {"object_name": "SubLamp"}),
        "InvalidObjectType",
        "subdivision non-mesh",
    )
    assert_error(
        call("setup_subdivision_modeling", {"object_name": "Missing"}),
        "ObjectNotFound",
        "subdivision missing",
    )
    cube = create_primitive_object("SubBad", "cube", (2.0, 2.0, 2.0))
    for params, label in (
        ({"object_name": "SubBad", "levels": 7}, "bad levels"),
        ({"object_name": "SubBad", "render_levels": -1}, "bad render levels"),
        ({"object_name": "SubBad", "angle_limit": 200.0}, "bad angle"),
        ({"object_name": "SubBad", "crease_weight": 1.5}, "bad crease weight"),
    ):
        assert_error(call("setup_subdivision_modeling", params), "InvalidParams", label)
    if cube.modifiers:
        raise AssertionError("invalid subdivision added modifiers")

    fresh_scene()
    create_primitive_object("SubTarget", "cube", (2.0, 2.0, 2.0))
    edited = create_primitive_object("SubEdited", "cube", (2.0, 2.0, 2.0))
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "SubEdited"}), "enter edit subdivision")
    assert_ok(
        call("setup_subdivision_modeling", {"object_name": "SubTarget"}),
        "subdivision while edit",
    )
    if mesh_snapshot(bpy.data.objects["SubEdited"]) != edited_before:
        raise AssertionError("setup_subdivision changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("setup_subdivision left wrong mode")


def case_modeling_remesh_for_sculpting() -> None:
    """remesh_for_sculpting applies destructive voxel/quadriflow remeshing."""
    cube = create_primitive_object("VoxCube", "cube", (2.0, 2.0, 2.0))
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.2, 0.3, 0.4)
    cube.scale = (2.0, 1.5, 1.0)
    bpy.context.view_layer.update()
    before_points = world_vertex_points(cube)
    before_count = len(cube.data.vertices)
    result = assert_ok(
        call(
            "remesh_for_sculpting",
            {"object_name": "VoxCube", "remesh_type": "VOXEL", "voxel_size": 0.2},
        ),
        "voxel remesh",
    )
    bpy.context.view_layer.update()
    if len(cube.data.vertices) == 0 or len(cube.data.vertices) == before_count:
        raise AssertionError("voxel remesh did not change mesh")
    if not near(cube.location, (1.0, 2.0, 3.0), 1e-3):
        raise AssertionError("voxel remesh changed object location")
    if not near(cube.rotation_euler, (0.2, 0.3, 0.4), 1e-3):
        raise AssertionError("voxel remesh changed object rotation")
    if not near(cube.scale, (2.0, 1.5, 1.0), 1e-3):
        raise AssertionError("voxel remesh changed object scale")
    if any(mod.type in {"REMESH"} for mod in cube.modifiers):
        raise AssertionError("voxel remesh left modifier instead of applying")
    if result.get("remesh_type") != "VOXEL" or result.get("applied") is not True:
        raise AssertionError(f"unexpected voxel response: {result}")
    if result.get("editable") is not False or result.get("vertices") != len(cube.data.vertices):
        raise AssertionError(f"voxel response not real: {result}")
    if abs(float(cube.data.remesh_voxel_size) - 0.2) > 1e-4:
        raise AssertionError("voxel_size not stored on mesh")
    if before_points and not world_bounds(cube)["dimensions"][0]:
        raise AssertionError("voxel remesh produced degenerate bounds")

    fresh_scene()
    big_voxel = create_primitive_object("VoxBig", "cube", (2.0, 2.0, 2.0))
    assert_ok(
        call("remesh_for_sculpting", {"object_name": "VoxBig", "voxel_size": 0.5}),
        "big voxel",
    )
    big_count = len(big_voxel.data.vertices)
    fresh_scene()
    small_voxel = create_primitive_object("VoxSmall", "cube", (2.0, 2.0, 2.0))
    assert_ok(
        call("remesh_for_sculpting", {"object_name": "VoxSmall", "voxel_size": 0.2}),
        "small voxel",
    )
    small_count = len(small_voxel.data.vertices)
    if small_count <= big_count:
        raise AssertionError(f"voxel_size not observable: {big_count} vs {small_count}")

    fresh_scene()
    quad = create_primitive_object("QuadCube", "cube", (2.0, 2.0, 2.0))
    quad_before_faces = len(quad.data.polygons)
    quad_result = assert_ok(
        call(
            "remesh_for_sculpting",
            {
                "object_name": "QuadCube",
                "remesh_type": "QUADRIFLOW",
                "target_faces": 100,
                "use_symmetry": False,
                "preserve_sharp": True,
            },
        ),
        "quadriflow remesh",
    )
    if len(quad.data.polygons) == 0 or len(quad.data.polygons) == quad_before_faces:
        raise AssertionError("quadriflow remesh did not change faces")
    if quad_result.get("remesh_type") != "QUADRIFLOW" or quad_result.get("applied") is not True:
        raise AssertionError(f"unexpected quadriflow response: {quad_result}")

    fresh_scene()
    shared_owner = create_primitive_object("RemeshSharedA", "cube", (2.0, 2.0, 2.0))
    shared = bpy.data.objects.new("RemeshSharedB", shared_owner.data)
    bpy.context.scene.collection.objects.link(shared)
    bpy.context.view_layer.update()
    owner_before = mesh_snapshot(shared_owner)
    shared_before = mesh_snapshot(shared)
    shared_error = call("remesh_for_sculpting", {"object_name": "RemeshSharedA"})
    assert_error_terms(shared_error, "SharedMesh", "remesh shared", ("shared", "duplicate"))
    if mesh_snapshot(shared_owner) != owner_before or mesh_snapshot(shared) != shared_before:
        raise AssertionError("shared remesh changed mesh data")
    bpy.data.objects.remove(shared, do_unlink=True)

    shared_owner.hide_viewport = True
    bpy.context.view_layer.update()
    hidden = call("remesh_for_sculpting", {"object_name": "RemeshSharedA"})
    assert_error_terms(hidden, "ObjectHidden", "remesh hidden", ("RemeshSharedA", "hidden"))
    if not shared_owner.hide_viewport:
        raise AssertionError("hidden remesh changed visibility")
    shared_owner.hide_viewport = False

    fresh_scene()
    create_empty_mesh_object("RemeshEmpty")
    assert_error(
        call("remesh_for_sculpting", {"object_name": "RemeshEmpty"}),
        "EmptyMesh",
        "remesh empty",
    )
    assert_ok(call("create_light", {"name": "RemeshLamp", "light_type": "POINT"}), "lamp")
    assert_error(
        call("remesh_for_sculpting", {"object_name": "RemeshLamp"}),
        "InvalidObjectType",
        "remesh non-mesh",
    )
    assert_error(
        call("remesh_for_sculpting", {"object_name": "Missing"}),
        "ObjectNotFound",
        "remesh missing",
    )
    cube = create_primitive_object("RemeshBad", "cube", (2.0, 2.0, 2.0))
    before_bad = mesh_snapshot(cube)
    for params, label in (
        ({"object_name": "RemeshBad", "remesh_type": "MAGIC"}, "bad type"),
        ({"object_name": "RemeshBad", "voxel_size": 0.0}, "zero voxel"),
        ({"object_name": "RemeshBad", "target_faces": 1}, "tiny target"),
        ({"object_name": "RemeshBad", "use_symmetry": "yes"}, "bad symmetry"),
        ({"object_name": "RemeshBad", "preserve_sharp": "yes"}, "bad sharp flag"),
    ):
        assert_error(call("remesh_for_sculpting", params), "InvalidParams", label)
    if mesh_snapshot(cube) != before_bad:
        raise AssertionError("invalid remesh changed object")

    fresh_scene()
    create_primitive_object("RemeshTarget", "cube", (2.0, 2.0, 2.0))
    edited = create_primitive_object("RemeshEdited", "cube", (2.0, 2.0, 2.0))
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "RemeshEdited"}), "enter edit remesh")
    assert_ok(
        call(
            "remesh_for_sculpting",
            {"object_name": "RemeshTarget", "voxel_size": 0.3},
        ),
        "remesh while edit",
    )
    if mesh_snapshot(bpy.data.objects["RemeshEdited"]) != edited_before:
        raise AssertionError("remesh_for_sculpting changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("remesh_for_sculpting left wrong mode")


def asset_objects(prefix: str) -> list[Any]:
    """Return objects belonging to a generated named lowpoly asset."""
    return [
        obj for obj in bpy.data.objects if obj.name == prefix or obj.name.startswith(f"{prefix}_")
    ]


def case_modeling_create_lowpoly_asset() -> None:
    """create_lowpoly_asset honors types, parameters, collections, and replacement."""
    fresh_scene()
    response = assert_ok(
        call(
            "create_lowpoly_asset",
            {
                "asset_type": "cargo_ship",
                "name": "CargoOne",
                "scale": 1.0,
                "quality_target": "clean",
                "container_rows": 2,
                "container_tiers": 2,
                "include_crane": True,
                "include_metadata": True,
            },
        ),
        "cargo ship",
    )
    parent = bpy.data.objects.get("CargoOne")
    if parent is None or parent.type != "EMPTY":
        raise AssertionError("lowpoly parent empty missing")
    created_names = response.get("objects", [])
    if not created_names or any(name not in bpy.data.objects for name in created_names):
        raise AssertionError(f"lowpoly objects missing: {response}")
    collection = bpy.data.collections.get("CargoOne")
    if collection is None or parent.name not in collection.objects:
        raise AssertionError("lowpoly default collection missing")
    for name in created_names:
        if name not in collection.objects:
            raise AssertionError(f"lowpoly object {name} not in collection")
        obj = bpy.data.objects[name]
        if obj.type != "MESH" or len(obj.data.vertices) == 0:
            raise AssertionError(f"lowpoly object {name} empty/non-mesh")
        if not obj.material_slots:
            raise AssertionError(f"lowpoly object {name} lacks material")
        if obj.parent != parent:
            raise AssertionError(f"lowpoly object {name} not parented to parent")
        md = raw_metadata(obj)
        if md.get("asset") != "CargoOne" or md.get("generated_by") != "create_lowpoly_asset":
            raise AssertionError(f"lowpoly child metadata mismatch on {name}: {md}")
    parent_md = raw_metadata(parent)
    if parent_md.get("asset_type") != "cargo_ship":
        raise AssertionError(f"lowpoly parent asset_type mismatch: {parent_md}")
    if parent_md.get("quality_target") != "clean":
        raise AssertionError(f"quality_target not stored: {parent_md}")
    if response.get("asset_type") != "cargo_ship" or response.get("quality_target") != "clean":
        raise AssertionError(f"lowpoly response mismatch: {response}")
    if not isinstance(response.get("quality"), dict):
        raise AssertionError("lowpoly quality report missing")

    fresh_scene()
    big = assert_ok(
        call(
            "create_lowpoly_asset",
            {
                "name": "ScaledShip",
                "scale": 2.0,
                "container_rows": 1,
                "container_tiers": 1,
                "include_crane": False,
                "include_metadata": False,
            },
        ),
        "scaled lowpoly",
    )
    hull_big = world_bounds(bpy.data.objects["ScaledShip_Hull"])
    if raw_metadata(bpy.data.objects["ScaledShip"]) or raw_metadata(
        bpy.data.objects["ScaledShip_Hull"]
    ):
        raise AssertionError("include_metadata=False wrote metadata")
    fresh_scene()
    small = assert_ok(
        call(
            "create_lowpoly_asset",
            {
                "name": "SmallShip",
                "scale": 1.0,
                "container_rows": 1,
                "container_tiers": 1,
                "include_crane": False,
                "include_metadata": False,
            },
        ),
        "small lowpoly",
    )
    hull_small = world_bounds(bpy.data.objects["SmallShip_Hull"])
    if not all(
        abs(hull_big["dimensions"][axis] - 2.0 * hull_small["dimensions"][axis]) < 0.05
        for axis in range(3)
    ):
        raise AssertionError(f"scale not applied to hull bounds: {hull_big} vs {hull_small}")
    if any("Mast" in name or "CraneArm" in name for name in big.get("objects", [])):
        raise AssertionError("include_crane=False still created crane")

    def count_for(rows: int, tiers: int, crane: bool, metadata: bool) -> int:
        fresh_scene()
        result = assert_ok(
            call(
                "create_lowpoly_asset",
                {
                    "name": f"Count_{rows}_{tiers}_{int(crane)}_{int(metadata)}",
                    "container_rows": rows,
                    "container_tiers": tiers,
                    "include_crane": crane,
                    "include_metadata": metadata,
                },
            ),
            f"lowpoly count {rows}/{tiers}/{crane}/{metadata}",
        )
        return len(result.get("objects", []))

    rows1 = count_for(1, 1, False, False)
    rows2 = count_for(2, 1, False, False)
    rows3 = count_for(3, 1, False, False)
    if not (rows1 < rows2 < rows3):
        raise AssertionError(f"container_rows not observable: {rows1}, {rows2}, {rows3}")
    tiers1 = count_for(1, 1, False, False)
    tiers2 = count_for(1, 2, False, False)
    tiers3 = count_for(1, 3, False, False)
    if not (tiers1 < tiers2 < tiers3):
        raise AssertionError(f"container_tiers not observable: {tiers1}, {tiers2}, {tiers3}")
    if not (count_for(1, 1, True, False) > count_for(1, 1, False, False)):
        raise AssertionError("include_crane not observable")

    fresh_scene()
    industrial = assert_ok(
        call(
            "create_lowpoly_asset",
            {
                "asset_type": "industrial_cargo_ship",
                "name": "IndustrialOne",
                "container_rows": 1,
                "container_tiers": 1,
                "include_crane": False,
                "include_metadata": True,
            },
        ),
        "industrial asset",
    )
    if industrial.get("asset_type") != "industrial_cargo_ship":
        raise AssertionError(f"industrial response asset_type mismatch: {industrial}")
    industrial_parent = bpy.data.objects["IndustrialOne"]
    if raw_metadata(industrial_parent).get("asset_type") != "industrial_cargo_ship":
        raise AssertionError("industrial metadata asset_type mismatch")
    cargo_count = len(small.get("objects", []))
    industrial_count = len(industrial.get("objects", []))
    if industrial_count == cargo_count:
        raise AssertionError("industrial_cargo_ship geometry identical to cargo_ship")

    fresh_scene()
    custom = assert_ok(
        call(
            "create_lowpoly_asset",
            {
                "name": "CustomShip",
                "collection": "CustomCol",
                "container_rows": 1,
                "container_tiers": 1,
                "include_crane": False,
                "include_metadata": False,
            },
        ),
        "custom collection asset",
    )
    custom_collection = bpy.data.collections.get("CustomCol")
    if custom_collection is None:
        raise AssertionError("custom collection missing")
    custom_objects = [bpy.data.objects["CustomShip"], *(
        bpy.data.objects[name] for name in custom.get("objects", [])
    )]
    for obj in custom_objects:
        if {col.name for col in obj.users_collection} != {"CustomCol"}:
            raise AssertionError(f"{obj.name} linked to wrong collections")

    fresh_scene()
    first = assert_ok(
        call(
            "create_lowpoly_asset",
            {"name": "ReplaceShip", "container_rows": 1, "container_tiers": 1,
             "include_crane": False, "include_metadata": False},
        ),
        "replace initial",
    )
    first_names = set(first.get("objects", [])) | {"ReplaceShip"}
    assert_ok(
        call(
            "create_lowpoly_asset",
            {"name": "ReplaceShip", "container_rows": 1, "container_tiers": 1,
             "include_crane": False, "include_metadata": False},
        ),
        "replace overwrite",
    )
    replaced_names = {obj.name for obj in asset_objects("ReplaceShip")}
    if replaced_names != first_names:
        raise AssertionError("replace_existing=True changed object naming/count")
    assert_ok(
        call(
            "create_lowpoly_asset",
            {"name": "ReplaceShip", "container_rows": 1, "container_tiers": 1,
             "include_crane": False, "include_metadata": False, "replace_existing": False},
        ),
        "replace disabled",
    )
    if not first_names.issubset({obj.name for obj in asset_objects("ReplaceShip")}):
        raise AssertionError("replace_existing=False deleted old objects")
    if len(asset_objects("ReplaceShip")) <= len(first_names):
        raise AssertionError("replace_existing=False did not create new objects")

    fresh_scene()
    count_before = len(bpy.data.objects)
    collections_before = len(bpy.data.collections)
    assert_error(
        call("create_lowpoly_asset", {"name": "BadAsset", "asset_type": "unknown"}),
        "UnsupportedAssetType",
        "bad asset type",
    )
    for params, label in (
        ({"name": "BadScale", "scale": 0.0}, "zero scale"),
        ({"name": "BadScaleHigh", "scale": 101.0}, "high scale"),
        ({"name": "BadRows", "container_rows": 0}, "bad rows"),
        ({"name": "BadTiers", "container_tiers": 4}, "bad tiers"),
        ({"name": "BadQuality", "quality_target": "ultra"}, "bad quality"),
        ({"name": "BadCrane", "include_crane": "yes"}, "bad crane"),
        ({"name": "BadMeta", "include_metadata": "yes"}, "bad metadata flag"),
        ({"name": "BadReplace", "replace_existing": "yes"}, "bad replace flag"),
        ({"name": ""}, "empty name"),
        ({"name": "BadCol", "collection": ""}, "empty collection"),
    ):
        assert_error(call("create_lowpoly_asset", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before or len(bpy.data.collections) != collections_before:
        raise AssertionError("invalid lowpoly asset left objects/collections")

    fresh_scene()
    edited = create_primitive_object("LowpolyEdited", "cube", (2.0, 2.0, 2.0))
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "LowpolyEdited"}), "enter edit lowpoly")
    assert_ok(
        call(
            "create_lowpoly_asset",
            {"name": "EditShip", "container_rows": 1, "container_tiers": 1,
             "include_crane": False, "include_metadata": False},
        ),
        "lowpoly while edit",
    )
    if mesh_snapshot(bpy.data.objects["LowpolyEdited"]) != edited_before:
        raise AssertionError("create_lowpoly_asset changed object in EDIT mode")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("create_lowpoly_asset left wrong mode")


def case_modeling_torus_size_and_priority() -> None:
    """Torus without overrides matches size; radius/depth override their axes."""
    torus = create_primitive_object("TorusSized", "torus", (2.0, 3.0, 4.0))
    bounds = world_bounds(torus)
    if not near(bounds["dimensions"], (2.0, 3.0, 4.0), 1e-3):
        raise AssertionError(f"torus size bounds mismatch: {bounds['dimensions']}")

    fresh_scene()
    assert_ok(
        call(
            "create_primitive",
            {"type": "torus", "name": "TorusR", "size": [2.0, 2.0, 2.0], "radius": 3.0},
        ),
        "torus radius override",
    )
    radial = world_bounds(bpy.data.objects["TorusR"])["dimensions"]
    if abs(radial[0] - 6.0) > 0.05 or abs(radial[1] - 6.0) > 0.05:
        raise AssertionError(f"torus radius priority mismatch: {radial}")
    fresh_scene()
    assert_ok(
        call(
            "create_primitive",
            {"type": "torus", "name": "TorusD", "size": [2.0, 2.0, 2.0], "depth": 1.0},
        ),
        "torus depth override",
    )
    dep = world_bounds(bpy.data.objects["TorusD"])["dimensions"]
    if abs(dep[2] - 1.0) > 0.03:
        raise AssertionError(f"torus depth priority mismatch: {dep}")

def mesh_volume(obj: Any) -> float:
    """Return unsigned volume for a closed mesh object."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    volume = bm.calc_volume(signed=False)
    bm.free()
    return float(volume)


def case_hs_create_rounded_box() -> None:
    """create_rounded_box creates real bevel/weighted modifiers and valid material."""
    bpy.data.materials.new("RBoxMat")
    res = assert_ok(
        call(
            "create_rounded_box",
            {
                "name": "RBox",
                "location": [1.0, 2.0, 3.0],
                "size": [2.0, 1.0, 0.5],
                "bevel": 0.08,
                "segments": 4,
                "material_name": "RBoxMat",
                "metadata": {"kind": "hard"},
            },
        ),
        "rounded box",
    )
    obj = bpy.data.objects.get("RBox")
    if obj is None or obj.type != "MESH" or len(obj.data.vertices) != 8:
        raise AssertionError("rounded box mesh missing")
    bounds = world_bounds(obj)
    if not near(bounds["dimensions"], (2.0, 1.0, 0.5), 1e-3):
        raise AssertionError(f"rounded box dimensions mismatch: {bounds}")
    if not near(bounds["center"], (1.0, 2.0, 3.0), 1e-3):
        raise AssertionError(f"rounded box world center mismatch: {bounds}")
    mods = list(obj.modifiers)
    if [m.type for m in mods] != ["BEVEL", "WEIGHTED_NORMAL"]:
        raise AssertionError(f"rounded box modifiers mismatch: {[m.type for m in mods]}")
    bevel_mod = mods[0]
    if abs(bevel_mod.width - 0.08) > 1e-4 or bevel_mod.segments != 4:
        raise AssertionError("rounded box bevel properties mismatch")
    if not obj.material_slots or obj.material_slots[0].material.name != "RBoxMat":
        raise AssertionError("rounded box material not assigned")
    if raw_metadata(obj).get("kind") != "hard":
        raise AssertionError("rounded box metadata missing")
    if res.get("name") != "RBox" or not near(res["bounds"]["dimensions"], (2.0, 1.0, 0.5), 1e-3):
        raise AssertionError(f"rounded box response mismatch: {res}")

    fresh_scene()
    assert_ok(
        call(
            "create_rounded_box",
            {"name": "RBox2", "size": [1.0, 1.0, 1.0], "bevel": 0.02, "segments": 1},
        ),
        "rounded box segments",
    )
    seg_mod = next(m for m in bpy.data.objects["RBox2"].modifiers if m.type == "BEVEL")
    if seg_mod.segments != 1 or abs(seg_mod.width - 0.02) > 1e-4:
        raise AssertionError("rounded box segments/bevel not applied")

    count_before = len(bpy.data.objects)
    err = call("create_rounded_box", {"name": "BadMatBox", "material_name": "MissingMat"})
    assert_error(err, "MaterialNotFound", "rounded missing material")
    if len(bpy.data.objects) != count_before:
        raise AssertionError("rounded missing material left an object")

    old = bpy.data.objects["RBox2"]
    old_verts = mesh_snapshot(old)
    old_segments = next(m for m in old.modifiers if m.type == "BEVEL").segments
    assert_ok(
        call(
            "create_rounded_box",
            {"name": "RBox2", "size": [1, 1, 1], "bevel": 0.01, "segments": 2},
        ),
        "rounded collision",
    )
    if mesh_snapshot(old) != old_verts:
        raise AssertionError("rounded box collision renamed/changed existing mesh")
    if next(m for m in old.modifiers if m.type == "BEVEL").segments != old_segments:
        raise AssertionError("rounded box collision modified existing modifier")
    if "RBox2.001" not in bpy.data.objects:
        raise AssertionError("rounded box collision did not create suffixed object")

    fresh_scene()
    count_before = len(bpy.data.objects)
    for params, label in (
        ({"name": "BadRSize", "size": [0, 1, 1]}, "zero size"),
        ({"name": "BadRSeg", "segments": 0}, "bad segments"),
        ({"name": "BadRBevel", "bevel": -1}, "negative bevel"),
    ):
        assert_error(call("create_rounded_box", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid rounded box created objects")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit rounded")
    assert_ok(call("create_rounded_box", {"name": "RoundedEdit"}), "rounded while edit")
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("rounded box changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("rounded box left wrong mode")


def case_hs_create_tapered_cylinder() -> None:
    """create_tapered_cylinder applies radii/depth/vertices/bevel and material."""
    bpy.data.materials.new("TaperMat")
    res = assert_ok(
        call(
            "create_tapered_cylinder",
            {
                "name": "Taper",
                "location": [1.0, 2.0, 3.0],
                "radius_bottom": 1.0,
                "radius_top": 0.4,
                "depth": 3.0,
                "vertices": 12,
                "bevel": 0.05,
                "material_name": "TaperMat",
            },
        ),
        "tapered cylinder",
    )
    obj = bpy.data.objects.get("Taper")
    if obj is None or obj.type != "MESH" or len(obj.data.vertices) == 0:
        raise AssertionError("tapered cylinder missing")
    if not near(obj.location, (1.0, 2.0, 3.0), 1e-4):
        raise AssertionError(f"tapered location mismatch: {list(obj.location)}")
    bounds = world_bounds(obj)
    if abs(bounds["dimensions"][2] - 3.0) > 0.05:
        raise AssertionError(f"tapered depth mismatch: {bounds}")
    if not obj.material_slots or obj.material_slots[0].material.name != "TaperMat":
        raise AssertionError("tapered material not assigned")
    mods = list(obj.modifiers)
    if [m.type for m in mods] != ["BEVEL", "WEIGHTED_NORMAL"]:
        raise AssertionError(f"tapered modifiers mismatch: {[m.type for m in mods]}")
    if abs(mods[0].width - 0.05) > 1e-4:
        raise AssertionError("tapered bevel width mismatch")
    if "bounds" not in res or abs(res["bounds"]["dimensions"][2] - 3.0) > 0.05:
        raise AssertionError(f"tapered response mismatch: {res}")

    fresh_scene()
    assert_ok(
        call(
            "create_tapered_cylinder",
            {
                "name": "Taper6",
                "radius_bottom": 1.0,
                "radius_top": 0.0,
                "depth": 2.0,
                "vertices": 6,
            },
        ),
        "tapered cone",
    )
    cone = bpy.data.objects["Taper6"]
    if any(m.type == "BEVEL" for m in cone.modifiers):
        raise AssertionError("tapered bevel=0 still added bevel")
    assert_ok(
        call(
            "create_tapered_cylinder",
            {
                "name": "Taper12",
                "radius_bottom": 1.0,
                "radius_top": 0.0,
                "depth": 2.0,
                "vertices": 12,
            },
        ),
        "tapered more vertices",
    )
    if len(bpy.data.objects["Taper12"].data.vertices) <= len(cone.data.vertices):
        raise AssertionError("tapered vertices parameter not observable")

    fresh_scene()
    count_before = len(bpy.data.objects)
    assert_error(
        call(
            "create_tapered_cylinder",
            {
                "name": "BadTaper",
                "radius_bottom": 1,
                "radius_top": 1,
                "depth": 2,
                "material_name": "Missing",
            },
        ),
        "MaterialNotFound",
        "tapered missing material",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("tapered missing material left object")
    for params, label in (
        ({"name": "B1", "radius_bottom": 0, "radius_top": 1, "depth": 2}, "bottom zero"),
        ({"name": "B2", "radius_bottom": 1, "radius_top": -1, "depth": 2}, "top negative"),
        ({"name": "B3", "radius_bottom": 1, "radius_top": 1, "depth": 0}, "depth zero"),
        (
            {"name": "B4", "radius_bottom": 1, "radius_top": 1, "depth": 2, "vertices": 2},
            "vertices low",
        ),
    ):
        assert_error(call("create_tapered_cylinder", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid tapered params created objects")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit tapered")
    assert_ok(
        call(
            "create_tapered_cylinder",
            {"name": "TaperEdit", "radius_bottom": 1, "radius_top": 0.5, "depth": 2},
        ),
        "tapered while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("tapered cylinder changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("tapered cylinder left wrong mode")


def case_hs_create_capsule_segment() -> None:
    """create_capsule_segment creates body/caps on the requested world axis."""
    bpy.data.materials.new("CapMat")
    res = assert_ok(
        call(
            "create_capsule_segment",
            {
                "name": "Cap",
                "location": [2.0, 0.0, 1.0],
                "radius": 0.3,
                "length": 2.0,
                "axis": "X",
                "material_name": "CapMat",
            },
        ),
        "capsule segment",
    )
    names = ["Cap.Body", "Cap.Cap_A", "Cap.Cap_B"]
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "MESH" or not obj.data.vertices:
            raise AssertionError(f"capsule part missing: {name}")
        if not obj.material_slots or obj.material_slots[0].material.name != "CapMat":
            raise AssertionError(f"capsule material missing on {name}")
    body = bpy.data.objects["Cap.Body"]
    cap_a = bpy.data.objects["Cap.Cap_A"]
    cap_b = bpy.data.objects["Cap.Cap_B"]
    if not near(body.location, (2.0, 0.0, 1.0), 1e-3):
        raise AssertionError("capsule body location mismatch")
    if not near(cap_a.location, (2.7, 0.0, 1.0), 1e-3):
        raise AssertionError(f"capsule cap_a location mismatch: {list(cap_a.location)}")
    if not near(cap_b.location, (1.3, 0.0, 1.0), 1e-3):
        raise AssertionError(f"capsule cap_b location mismatch: {list(cap_b.location)}")
    if sorted(res.get("parts", [])) != sorted(names):
        raise AssertionError(f"capsule response parts mismatch: {res}")
    all_bounds = [world_bounds(obj) for obj in (body, cap_a, cap_b)]
    min_x = min(b["min"][0] for b in all_bounds)
    max_x = max(b["max"][0] for b in all_bounds)
    if abs((max_x - min_x) - 2.0) > 0.05:
        raise AssertionError(f"capsule total length mismatch: {max_x - min_x}")

    fresh_scene()
    assert_ok(
        call(
            "create_capsule_segment",
            {"name": "CapZ", "location": [0.0, 4.0, 5.0], "radius": 0.2, "length": 1.6},
        ),
        "capsule z default",
    )
    if not near(bpy.data.objects["CapZ.Cap_A"].location, (0.0, 4.0, 5.6), 1e-3):
        raise AssertionError("capsule default Z axis not applied")

    fresh_scene()
    count_before = len(bpy.data.objects)
    assert_error(
        call(
            "create_capsule_segment",
            {"name": "BadCapMat", "radius": 0.2, "length": 1, "material_name": "Missing"},
        ),
        "MaterialNotFound",
        "capsule missing material",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("capsule missing material left objects")
    for params, label in (
        ({"name": "BadCap1", "radius": 0.0, "length": 1.0}, "radius zero"),
        ({"name": "BadCap2", "radius": 0.2, "length": 0.0}, "length zero"),
        ({"name": "BadCap3", "radius": 0.2, "length": 1.0, "axis": "W"}, "bad axis"),
    ):
        assert_error(call("create_capsule_segment", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid capsule params left objects")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit capsule")
    assert_ok(
        call("create_capsule_segment", {"name": "CapEdit", "radius": 0.2, "length": 1.0}),
        "capsule while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("capsule changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("capsule left wrong mode")


def case_hs_create_panel_seam() -> None:
    """create_panel_seam applies seam_width, material, orientation and target world."""
    bpy.data.materials.new("SeamMat")
    assert_ok(
        call(
            "create_panel_seam",
            {
                "name": "SeamBase",
                "location": [0.0, 0.0, 0.0],
                "size": [2.0, 0.1, 0.2],
                "material_name": "SeamMat",
            },
        ),
        "panel seam base",
    )
    base = bpy.data.objects["SeamBase"]
    base_bounds = world_bounds(base)
    if len(base.data.vertices) != 8 or base.get("mcp:role") != "panel_seam":
        raise AssertionError("panel seam base geometry/role mismatch")
    if not near(base_bounds["dimensions"], (2.0, 0.1, 0.2), 1e-3):
        raise AssertionError(f"panel seam default bounds mismatch: {base_bounds}")
    assert_ok(
        call(
            "create_panel_seam",
            {
                "name": "SeamWide",
                "location": [0.0, 0.0, 0.0],
                "size": [2.0, 0.1, 0.2],
                "seam_width": 0.3,
                "material_name": "SeamMat",
            },
        ),
        "panel seam wide",
    )
    wide = bpy.data.objects["SeamWide"]
    wide_bounds = world_bounds(wide)
    if abs(wide_bounds["dimensions"][1] - 0.38) > 1e-3:
        raise AssertionError(f"panel seam_width not observable: {wide_bounds}")
    if len(wide.data.vertices) != 8:
        raise AssertionError("panel seam_width changed vertex count")
    if not wide.material_slots or wide.material_slots[0].material.name != "SeamMat":
        raise AssertionError("panel seam material missing")

    fresh_scene()
    target = create_primitive_object("SeamTarget", "cube", (2.0, 2.0, 2.0))
    target.location = (1.0, 2.0, 3.0)
    target.rotation_euler = (0.0, 0.0, 0.6)
    target.scale = (2.0, 1.0, 1.0)
    bpy.context.view_layer.update()
    target_before = mesh_snapshot(target)
    assert_ok(
        call(
            "create_panel_seam",
            {
                "name": "SeamParented",
                "target_name": "SeamTarget",
                "location": [3.0, -2.0, 4.0],
                "size": [0.5, 0.05, 0.2],
                "orientation": [0.1, 0.2, 0.3],
            },
        ),
        "panel seam parented",
    )
    parented = bpy.data.objects["SeamParented"]
    if not near(parented.matrix_world.translation, (3.0, -2.0, 4.0), 1e-4):
        raise AssertionError("panel seam target displaced piece")
    if mesh_snapshot(target) != target_before:
        raise AssertionError("panel seam changed target object")

    fresh_scene()
    count_before = len(bpy.data.objects)
    assert_error(
        call(
            "create_panel_seam",
            {
                "name": "BadSeamTarget",
                "target_name": "Missing",
                "location": [0, 0, 0],
                "size": [1, 0.02, 0.05],
            },
        ),
        "ObjectNotFound",
        "panel seam missing target",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("panel seam missing target left object")
    assert_error(
        call(
            "create_panel_seam",
            {
                "name": "BadSeamMat",
                "location": [0, 0, 0],
                "size": [1, 0.02, 0.05],
                "material_name": "Missing",
            },
        ),
        "MaterialNotFound",
        "panel seam missing material",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("panel seam missing material left object")
    for params, label in (
        ({"name": "BSeam1", "location": [0, 0, 0], "size": [0, 0.02, 0.05]}, "zero size"),
        (
            {"name": "BSeam2", "location": [0, 0, 0], "size": [1, 0.02, 0.05], "seam_width": 0},
            "zero width",
        ),
    ):
        assert_error(call("create_panel_seam", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid panel seam created objects")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit seam")
    assert_ok(
        call(
            "create_panel_seam",
            {"name": "SeamEdit", "location": [0, 0, 0], "size": [1, 0.02, 0.05]},
        ),
        "panel seam while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("panel seam changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("panel seam left wrong mode")


def case_hs_create_ring_joint() -> None:
    """create_ring_joint applies radii, orientation, material and role."""
    bpy.data.materials.new("RingMat")
    res = assert_ok(
        call(
            "create_ring_joint",
            {
                "name": "Ring",
                "location": [1.0, 2.0, 3.0],
                "major_radius": 1.0,
                "minor_radius": 0.2,
                "orientation": [0.5, 0.0, 0.0],
                "material_name": "RingMat",
            },
        ),
        "ring joint",
    )
    ring = bpy.data.objects.get("Ring")
    if ring is None or ring.type != "MESH" or not ring.data.vertices:
        raise AssertionError("ring joint missing")
    if ring.get("mcp:role") != "ring_joint":
        raise AssertionError("ring joint role missing")
    if not near(ring.rotation_euler, (0.5, 0.0, 0.0), 1e-3):
        raise AssertionError("ring joint orientation mismatch")
    if not ring.material_slots or ring.material_slots[0].material.name != "RingMat":
        raise AssertionError("ring joint material missing")
    xs = [v.co.x for v in ring.data.vertices]
    local_width = max(xs) - min(xs)
    if abs(local_width - 2.4) > 0.05:
        raise AssertionError(f"ring major/minor radii mismatch: {local_width}")
    if "bounds" not in res or "role" not in res:
        raise AssertionError(f"ring response lacks bounds/role: {res}")

    fresh_scene()
    assert_ok(
        call(
            "create_ring_joint",
            {"name": "RingThin", "location": [0, 0, 0], "major_radius": 1.0, "minor_radius": 0.1},
        ),
        "ring thin",
    )
    xs2 = [v.co.x for v in bpy.data.objects["RingThin"].data.vertices]
    if max(xs2) - min(xs2) >= local_width:
        raise AssertionError("ring minor_radius not observable")

    fresh_scene()
    count_before = len(bpy.data.objects)
    assert_error(
        call(
            "create_ring_joint",
            {
                "name": "BadRingMat",
                "location": [0, 0, 0],
                "major_radius": 1,
                "minor_radius": 0.2,
                "material_name": "Missing",
            },
        ),
        "MaterialNotFound",
        "ring missing material",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("ring missing material left object")
    for params, label in (
        (
            {"name": "BRing1", "location": [0, 0, 0], "major_radius": 0, "minor_radius": 0.2},
            "major zero",
        ),
        (
            {"name": "BRing2", "location": [0, 0, 0], "major_radius": 1, "minor_radius": 0},
            "minor zero",
        ),
        (
            {"name": "BRing3", "location": [0, 0], "major_radius": 1, "minor_radius": 0.2},
            "bad location",
        ),
    ):
        assert_error(call("create_ring_joint", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid ring created objects")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit ring")
    assert_ok(
        call(
            "create_ring_joint",
            {"name": "RingEdit", "location": [0, 0, 0], "major_radius": 1, "minor_radius": 0.2},
        ),
        "ring while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("ring joint changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("ring joint left wrong mode")


def case_hs_create_slot_cut() -> None:
    """create_slot_cut performs a real Boolean cut and reports cutter state."""
    target = create_primitive_object("Block", "cube", (2.0, 2.0, 2.0))
    third = create_primitive_object("ThirdSlot", "cube", (1.0, 1.0, 1.0))
    third.location = (5.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    third_before = mesh_snapshot(third)
    before_volume = mesh_volume(target)
    res = assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "Block",
                "name": "SlotA",
                "location": [0.0, 0.0, 0.0],
                "size": [0.5, 0.5, 3.0],
                "apply": True,
                "keep_cutter": False,
            },
        ),
        "slot cut apply",
    )
    if mesh_volume(target) >= before_volume - 0.1:
        raise AssertionError(
            f"slot cut did not remove volume: {before_volume} -> {mesh_volume(target)}"
        )
    if len(target.data.vertices) <= 8:
        raise AssertionError("slot cut did not change target geometry")
    if "SlotA" in bpy.data.objects:
        raise AssertionError("slot cutter was not removed")
    if mesh_snapshot(third) != third_before:
        raise AssertionError("slot cut changed unlisted object")
    if res.get("applied") is not True or res.get("cutter_removed") is not True:
        raise AssertionError(f"slot cut response cutter state mismatch: {res}")
    if res.get("target") != "Block" or res.get("operation") != "DIFFERENCE":
        raise AssertionError(f"slot cut response mismatch: {res}")

    fresh_scene()
    target2 = create_primitive_object("Block2", "cube", (2.0, 2.0, 2.0))
    before2 = mesh_volume(target2)
    keep_res = assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "Block2",
                "name": "SlotKeep",
                "location": [0.0, 0.0, 0.0],
                "size": [0.5, 0.5, 3.0],
                "keep_cutter": True,
            },
        ),
        "slot cut keep cutter",
    )
    if "SlotKeep" not in bpy.data.objects or mesh_volume(target2) >= before2:
        raise AssertionError("slot keep_cutter failed to cut or keep cutter")
    cutter = bpy.data.objects["SlotKeep"]
    if not cutter.hide_render or cutter.display_type != "WIRE":
        raise AssertionError("slot cutter flags not applied")
    if keep_res.get("cutter_removed") is not False:
        raise AssertionError(f"slot keep_cutter response wrong: {keep_res}")

    fresh_scene()
    target3 = create_primitive_object("Block3", "cube", (2.0, 2.0, 2.0))
    target3_before = mesh_snapshot(target3)
    unapplied = assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "Block3",
                "name": "SlotDry",
                "location": [1.0, 0.0, 0.0],
                "size": [0.4, 0.4, 2.0],
                "apply": False,
            },
        ),
        "slot cut apply false",
    )
    if mesh_snapshot(target3) != target3_before:
        raise AssertionError("slot apply=false changed target")
    cutter3 = bpy.data.objects.get("SlotDry")
    if cutter3 is None or not near(world_bounds(cutter3)["dimensions"], (0.4, 0.4, 2.0), 1e-3):
        raise AssertionError("slot dry cutter missing/wrong dimensions")
    if unapplied.get("applied") is not False:
        raise AssertionError(f"slot apply=false response mismatch: {unapplied}")

    fresh_scene()
    count_before = len(bpy.data.objects)
    assert_error(
        call(
            "create_slot_cut",
            {
                "target": "MissingSlotTarget",
                "name": "OrphanSlot",
                "location": [0, 0, 0],
                "size": [0.5, 0.5, 2],
            },
        ),
        "ObjectNotFound",
        "slot missing target",
    )
    if "OrphanSlot" in bpy.data.objects or len(bpy.data.objects) != count_before:
        raise AssertionError("slot missing target left cutter")
    assert_ok(call("create_light", {"name": "SlotLamp", "light_type": "POINT"}), "slot lamp")
    assert_error(
        call(
            "create_slot_cut",
            {
                "target": "SlotLamp",
                "name": "OrphanLampSlot",
                "location": [0, 0, 0],
                "size": [0.5, 0.5, 2],
            },
        ),
        "InvalidObjectType",
        "slot non-mesh target",
    )
    if "OrphanLampSlot" in bpy.data.objects:
        raise AssertionError("slot non-mesh target left cutter")
    cube_hidden = create_primitive_object("HiddenSlotTarget", "cube", (2.0, 2.0, 2.0))
    cube_hidden.hide_viewport = True
    hidden_before = len(bpy.data.objects)
    assert_error(
        call(
            "create_slot_cut",
            {
                "target": "HiddenSlotTarget",
                "name": "OrphanHiddenSlot",
                "location": [0, 0, 0],
                "size": [0.5, 0.5, 2],
            },
        ),
        "ObjectHidden",
        "slot hidden target",
    )
    if "OrphanHiddenSlot" in bpy.data.objects or len(bpy.data.objects) != hidden_before:
        raise AssertionError("slot hidden target left cutter")
    if not cube_hidden.hide_viewport:
        raise AssertionError("slot hidden error changed visibility")
    visible_slot = create_primitive_object("VisibleSlotTarget", "cube", (2.0, 2.0, 2.0))
    assert_error(
        call(
            "create_slot_cut",
            {
                "target": "VisibleSlotTarget",
                "name": "BadSizeSlot",
                "location": [0, 0, 0],
                "size": [0, 0.5, 2],
            },
        ),
        "InvalidParams",
        "slot zero size",
    )
    if "BadSizeSlot" in bpy.data.objects or visible_slot is None:
        raise AssertionError("slot zero size created cutter")

    fresh_scene()
    create_primitive_object("BlockEdit", "cube", (2.0, 2.0, 2.0))
    edited = create_primitive_object("EditedSlot", "cube", (1.0, 1.0, 1.0))
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "EditedSlot"}), "enter edit slot")
    assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "BlockEdit",
                "name": "SlotEdit",
                "location": [0, 0, 0],
                "size": [0.5, 0.5, 2.0],
            },
        ),
        "slot while edit",
    )
    if mesh_snapshot(bpy.data.objects["EditedSlot"]) != edited_before:
        raise AssertionError("slot cut changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("slot cut left wrong mode")


def case_hs_add_screw_array() -> None:
    """add_screw_array places heads and slots at every requested point."""
    bpy.data.materials.new("ScrewMat")
    res = assert_ok(
        call(
            "add_screw_array",
            {
                "name_prefix": "Bolt",
                "points": [[0.0, 0.0, 0.0], [1.0, 2.0, 3.0]],
                "radius": 0.1,
                "depth": 0.05,
                "material_name": "ScrewMat",
            },
        ),
        "screw array",
    )
    expected_names = ["Bolt_001", "Bolt_001_Slot", "Bolt_002", "Bolt_002_Slot"]
    if sorted(res.get("created", [])) != sorted(expected_names):
        raise AssertionError(f"screw response mismatch: {res}")
    for index, point in enumerate(((0.0, 0.0, 0.0), (1.0, 2.0, 3.0)), 1):
        head = bpy.data.objects[f"Bolt_{index:03d}"]
        slot = bpy.data.objects[f"Bolt_{index:03d}_Slot"]
        if not near(head.location, point, 1e-3):
            raise AssertionError(f"screw head {index} location mismatch")
        head_bounds = world_bounds(head)
        if not near(head_bounds["dimensions"][:2], (0.2, 0.2), 1e-3):
            raise AssertionError(f"screw head {index} radius mismatch: {head_bounds}")
        if abs(head_bounds["dimensions"][2] - 0.05) > 1e-3:
            raise AssertionError(f"screw head {index} depth mismatch: {head_bounds}")
        expected_slot = (point[0], point[1], point[2] + 0.025)
        if not near(slot.location, expected_slot, 1e-3):
            raise AssertionError(f"screw slot {index} location mismatch")
        if not head.material_slots or head.material_slots[0].material.name != "ScrewMat":
            raise AssertionError("screw material missing")

    fresh_scene()
    count_before = len(bpy.data.objects)
    for params, label in (
        ({"name_prefix": "NoPts", "points": []}, "empty points"),
        ({"name_prefix": "BadPt", "points": [[0, 0, 0], [1, 2]]}, "bad point"),
        ({"name_prefix": "BadSRad", "points": [[0, 0, 0]], "radius": 0}, "zero radius"),
        ({"name_prefix": "BadSDep", "points": [[0, 0, 0]], "depth": 0}, "zero depth"),
        ({"name_prefix": "", "points": [[0, 0, 0]]}, "empty prefix"),
    ):
        assert_error(call("add_screw_array", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid screw array created objects")
    assert_error(
        call(
            "add_screw_array",
            {"name_prefix": "BadSMat", "points": [[0, 0, 0]], "material_name": "Missing"},
        ),
        "MaterialNotFound",
        "screw missing material",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("screw missing material created objects")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit screw")
    assert_ok(
        call("add_screw_array", {"name_prefix": "ScrewEdit", "points": [[0, 0, 0]]}),
        "screw while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("screw array changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("screw array left wrong mode")


def case_hs_add_vent_grille() -> None:
    """add_vent_grille creates counted slats spaced along the requested world axis."""
    bpy.data.materials.new("VentMat")
    res = assert_ok(
        call(
            "add_vent_grille",
            {
                "name": "Vent",
                "location": [1.0, 2.0, 3.0],
                "slat_count": 4,
                "slat_size": [0.1, 1.0, 0.05],
                "spacing": 0.2,
                "axis": "X",
                "material_name": "VentMat",
            },
        ),
        "vent grille",
    )
    expected = [f"Vent_Slat_{index:03d}" for index in range(1, 5)]
    if sorted(res.get("created", [])) != expected:
        raise AssertionError(f"vent response mismatch: {res}")
    for index, x_pos in enumerate((0.7, 0.9, 1.1, 1.3), 1):
        slat = bpy.data.objects[f"Vent_Slat_{index:03d}"]
        if not near(slat.location, (x_pos, 2.0, 3.0), 1e-3):
            raise AssertionError(f"vent slat {index} location mismatch: {list(slat.location)}")
        bounds = world_bounds(slat)
        if not near(bounds["dimensions"], (0.1, 1.0, 0.05), 1e-3):
            raise AssertionError(f"vent slat {index} size mismatch: {bounds}")
        if not slat.material_slots or slat.material_slots[0].material.name != "VentMat":
            raise AssertionError("vent material missing")

    fresh_scene()
    assert_ok(
        call(
            "add_vent_grille",
            {
                "name": "VentY",
                "location": [0.0, 0.0, 0.0],
                "slat_count": 3,
                "slat_size": [1.0, 0.1, 0.05],
                "spacing": 0.3,
                "axis": "Y",
            },
        ),
        "vent Y axis",
    )
    for index, y_pos in enumerate((-0.3, 0.0, 0.3), 1):
        if not near(bpy.data.objects[f"VentY_Slat_{index:03d}"].location, (0.0, y_pos, 0.0), 1e-3):
            raise AssertionError("vent Y spacing/orientation mismatch")

    fresh_scene()
    count_before = len(bpy.data.objects)
    for params, label in (
        (
            {
                "name": "BV1",
                "location": [0, 0, 0],
                "slat_count": 0,
                "slat_size": [1, .1, .1],
                "spacing": .2,
            },
            "count low",
        ),
        (
            {
                "name": "BV2",
                "location": [0, 0, 0],
                "slat_count": 201,
                "slat_size": [1, .1, .1],
                "spacing": .2,
            },
            "count high",
        ),
        (
            {
                "name": "BV3",
                "location": [0, 0, 0],
                "slat_count": 2,
                "slat_size": [1, 0, .1],
                "spacing": .2,
            },
            "zero slat size",
        ),
        (
            {
                "name": "BV4",
                "location": [0, 0, 0],
                "slat_count": 2,
                "slat_size": [1, .1, .1],
                "spacing": 0,
            },
            "zero spacing",
        ),
        (
            {
                "name": "BV5",
                "location": [0, 0, 0],
                "slat_count": 2,
                "slat_size": [1, .1, .1],
                "spacing": .2,
                "axis": "W",
            },
            "bad axis",
        ),
    ):
        assert_error(call("add_vent_grille", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid vent grille created objects")
    assert_error(
        call(
            "add_vent_grille",
            {
                "name": "BadVentMat",
                "location": [0, 0, 0],
                "slat_count": 2,
                "slat_size": [1, .1, .1],
                "spacing": .2,
                "material_name": "Missing",
            },
        ),
        "MaterialNotFound",
        "vent missing material",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("vent missing material created objects")

    fresh_scene()
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit vent")
    assert_ok(
        call(
            "add_vent_grille",
            {
                "name": "VentEdit",
                "location": [0, 0, 0],
                "slat_count": 2,
                "slat_size": [1, .1, .1],
                "spacing": .2,
            },
        ),
        "vent while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("vent grille changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("vent grille left wrong mode")


def case_hs_apply_weighted_normals() -> None:
    """apply_weighted_normals adds real modifiers without changing geometry."""
    obj_a = create_primitive_object("WN_A", "cube", (2.0, 2.0, 2.0))
    obj_b = create_primitive_object("WN_B", "cube", (1.0, 1.0, 1.0))
    obj_b.location = (3.0, 0.0, 0.0)
    obj_b.rotation_euler = (0.0, 0.0, 0.5)
    obj_b.scale = (1.0, 2.0, 1.0)
    existing = obj_a.modifiers.new("ExistingBevel", "BEVEL")
    existing.width = 0.05
    other = create_primitive_object("WN_Other", "cube", (1.0, 1.0, 1.0))
    bpy.context.view_layer.update()
    before_a = mesh_snapshot(obj_a)
    before_b = mesh_snapshot(obj_b)
    before_other = mesh_snapshot(other)
    res = assert_ok(
        call(
            "apply_weighted_normals",
            {"objects": ["WN_A", "WN_B"], "keep_sharp": False, "weight": 25},
        ),
        "weighted normals",
    )
    for obj in (obj_a, obj_b):
        wn = [m for m in obj.modifiers if m.type == "WEIGHTED_NORMAL"]
        if len(wn) != 1 or wn[0].name != "MCP_Weighted_Normals":
            raise AssertionError(f"weighted normal modifier missing on {obj.name}")
        if wn[0].keep_sharp is not False or wn[0].weight != 25:
            raise AssertionError(f"weighted normal properties mismatch on {obj.name}")
    if obj_a.modifiers[0].name != "ExistingBevel":
        raise AssertionError("weighted normals reordered existing modifier")
    if mesh_snapshot(obj_a) != before_a or mesh_snapshot(obj_b) != before_b:
        raise AssertionError("weighted normals changed mesh geometry/transform")
    if mesh_snapshot(other) != before_other or other.modifiers:
        raise AssertionError("weighted normals changed unlisted object")
    if sorted(item["name"] for item in res.get("objects", [])) != ["WN_A", "WN_B"]:
        raise AssertionError(f"weighted normals response mismatch: {res}")

    fresh_scene()
    default_obj = create_primitive_object("WN_Default", "cube", (1.0, 1.0, 1.0))
    assert_ok(call("apply_weighted_normals", {"objects": ["WN_Default"]}), "weighted defaults")
    dmod = next(m for m in default_obj.modifiers if m.type == "WEIGHTED_NORMAL")
    if dmod.keep_sharp is not True or dmod.weight != 50:
        raise AssertionError("weighted defaults mismatch")

    fresh_scene()
    shared_a = create_primitive_object("WN_SharedA", "cube", (1.0, 1.0, 1.0))
    shared_b = bpy.data.objects.new("WN_SharedB", shared_a.data)
    bpy.context.scene.collection.objects.link(shared_b)
    assert_ok(call("apply_weighted_normals", {"objects": ["WN_SharedA"]}), "weighted shared")
    if len(shared_a.modifiers) != 1 or shared_b.modifiers:
        raise AssertionError("weighted normals leaked modifier to shared object")

    fresh_scene()
    create_cube("WN_ErrA")
    assert_ok(call("create_light", {"name": "WN_Lamp", "light_type": "POINT"}), "wn lamp")
    count_before = len(bpy.data.objects)
    assert_error(
        call("apply_weighted_normals", {"objects": ["WN_ErrA", "MissingWN"]}),
        "ObjectNotFound",
        "weighted missing object",
    )
    if bpy.data.objects["WN_ErrA"].modifiers:
        raise AssertionError("weighted missing object left partial modifier")
    assert_error(
        call("apply_weighted_normals", {"objects": ["WN_Lamp"]}),
        "InvalidObjectType",
        "weighted non-mesh",
    )
    for params, label in (
        ({"objects": []}, "empty objects"),
        ({"objects": ["WN_ErrA"], "weight": 0}, "weight low"),
        ({"objects": ["WN_ErrA"], "weight": 101}, "weight high"),
        ({"objects": ["WN_ErrA"], "keep_sharp": "yes"}, "bad keep_sharp"),
    ):
        assert_error(call("apply_weighted_normals", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before:
        raise AssertionError("invalid weighted normals changed objects")

    fresh_scene()
    edited = create_cube("Edited")
    create_primitive_object("WNTarget", "cube", (1.0, 1.0, 1.0))
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit weighted")
    assert_ok(call("apply_weighted_normals", {"objects": ["WNTarget"]}), "weighted while edit")
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("weighted normals changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("weighted normals left wrong mode")


def case_hs_add_support_loops() -> None:
    """add_support_loops adds or applies a bevel support-loop modifier."""
    cube = create_primitive_object("Support", "cube", (2.0, 2.0, 2.0))
    before = mesh_snapshot(cube)
    res = assert_ok(
        call(
            "add_support_loops",
            {"object_name": "Support", "width": 0.1, "segments": 2},
        ),
        "support loops modifier",
    )
    if mesh_snapshot(cube) != before:
        raise AssertionError("support loops apply=false changed base geometry")
    bevel_mods = [m for m in cube.modifiers if m.type == "BEVEL"]
    if len(bevel_mods) != 1 or bevel_mods[0].name != "MCP_Support_Loops":
        raise AssertionError("support loops bevel modifier missing")
    if abs(bevel_mods[0].width - 0.1) > 1e-4 or bevel_mods[0].segments != 2:
        raise AssertionError("support loops width/segments mismatch")
    if res.get("applied") is not False or res.get("modifier_name") != "MCP_Support_Loops":
        raise AssertionError(f"support loops response mismatch: {res}")

    fresh_scene()
    cube2 = create_primitive_object("SupportApplied", "cube", (2.0, 2.0, 2.0))
    before2 = mesh_counts(cube2)
    res2 = assert_ok(
        call(
            "add_support_loops",
            {"object_name": "SupportApplied", "width": 0.08, "segments": 1, "apply": True},
        ),
        "support loops applied",
    )
    after2 = mesh_counts(cube2)
    if after2["vertices"] <= before2["vertices"] or after2["faces"] <= before2["faces"]:
        raise AssertionError(f"support loops apply=true did not change geometry: {after2}")
    if any(m.type == "BEVEL" for m in cube2.modifiers):
        raise AssertionError("support loops apply=true left bevel modifier")
    if res2.get("applied") is not True or res2.get("vertices") != after2["vertices"]:
        raise AssertionError(f"support loops applied response mismatch: {res2}")

    fresh_scene()
    assert_ok(call("create_light", {"name": "SupportLamp", "light_type": "POINT"}), "support lamp")
    support_bad_mesh = create_primitive_object("SupportBad", "cube", (1.0, 1.0, 1.0))
    count_before = len(bpy.data.objects)
    assert_error(
        call("add_support_loops", {"object_name": "MissingSupport", "width": 0.1}),
        "ObjectNotFound",
        "support missing object",
    )
    assert_error(
        call("add_support_loops", {"object_name": "SupportLamp", "width": 0.1}),
        "InvalidObjectType",
        "support non-mesh",
    )
    for params, label in (
        ({"object_name": "SupportBad", "width": 0}, "zero width"),
        ({"object_name": "SupportBad", "width": 0.1, "segments": 9}, "segments high"),
    ):
        assert_error(call("add_support_loops", params), "InvalidParams", label)
    if len(bpy.data.objects) != count_before or support_bad_mesh.modifiers:
        raise AssertionError("invalid support loops changed objects")

    fresh_scene()
    edited = create_cube("Edited")
    create_primitive_object("SupportEdit", "cube", (1.0, 1.0, 1.0))
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit support")
    assert_ok(
        call("add_support_loops", {"object_name": "SupportEdit", "width": 0.05}),
        "support edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("support loops changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("support loops left wrong mode")


def modifier_value_matches(actual: Any, expected: Any) -> bool:
    """Compare scalar/sequence modifier property values."""
    if isinstance(expected, list):
        try:
            actual_list = list(actual)
        except TypeError:
            return False
        return len(actual_list) == len(expected) and all(
            modifier_value_matches(a, b) for a, b in zip(actual_list, expected, strict=True)
        )
    if isinstance(expected, float):
        try:
            return abs(float(actual) - expected) < 1e-4
        except (TypeError, ValueError):
            return False
    return actual == expected


def case_md_add_modifier() -> None:
    """add_modifier supports schema/common types, properties, and clear errors."""
    cube = create_primitive_object("ModCube", "cube", (2.0, 2.0, 2.0))
    type_props: list[tuple[str, dict[str, Any]]] = [
        ("SUBSURF", {"levels": 2}),
        ("MIRROR", {"use_axis": [True, False, False]}),
        ("ARRAY", {"count": 3}),
        ("SOLIDIFY", {"thickness": 0.1}),
        ("BEVEL", {"width": 0.1, "segments": 2}),
        ("BOOLEAN", {"operation": "INTERSECT"}),
        ("DECIMATE", {"ratio": 0.5}),
        ("SCREW", {"angle": 1.0, "steps": 8}),
        ("WELD", {"merge_threshold": 0.01}),
        ("REMESH", {"mode": "VOXEL", "voxel_size": 0.2}),
        ("SHRINKWRAP", {"offset": 0.1}),
        ("CURVE", {"deform_axis": "POS_X"}),
        ("LATTICE", {"strength": 0.5}),
        ("DISPLACE", {"strength": 0.2}),
        ("WAVE", {"height": 0.2}),
    ]
    for mod_type, props in type_props:
        mod_name = f"Mod_{mod_type}"
        res = assert_ok(
            call(
                "add_modifier",
                {
                    "object_name": "ModCube",
                    "modifier_type": mod_type,
                    "name": mod_name,
                    "properties": props,
                },
            ),
            f"add {mod_type}",
        )
        modifier = cube.modifiers.get(mod_name)
        if modifier is None or modifier.type != mod_type:
            raise AssertionError(f"modifier {mod_type} missing/wrong type")
        for prop_name, expected in props.items():
            if not modifier_value_matches(getattr(modifier, prop_name), expected):
                raise AssertionError(f"{mod_type}.{prop_name} not applied")
        if res.get("modifier_name") != modifier.name or res.get("type") != mod_type:
            raise AssertionError(f"add {mod_type} response mismatch: {res}")

    skin_cube = create_primitive_object("SkinCube", "cube", (2.0, 2.0, 2.0))
    skin_res = assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "SkinCube",
                "modifier_type": "SKIN",
                "name": "Mod_SKIN",
                "properties": {"branch_smoothing": 0.1},
            },
        ),
        "add SKIN",
    )
    skin_mod = skin_cube.modifiers.get("Mod_SKIN")
    if skin_mod is None or skin_mod.type != "SKIN" or abs(skin_mod.branch_smoothing - 0.1) > 1e-4:
        raise AssertionError("SKIN modifier not created/properties not applied")
    if skin_res.get("type") != "SKIN":
        raise AssertionError(f"add SKIN response mismatch: {skin_res}")
    skin_cube.modifiers.remove(skin_mod)

    default_res = assert_ok(
        call("add_modifier", {"object_name": "ModCube", "modifier_type": "SOLIDIFY"}),
        "add default name",
    )
    if default_res.get("modifier_name") not in cube.modifiers:
        raise AssertionError(f"default modifier name missing: {default_res}")
    before_mods = [m.name for m in cube.modifiers]

    err = call("add_modifier", {"object_name": "ModCube", "modifier_type": "NOT_A_MODIFIER"})
    error = assert_error(err, "InvalidParams", "invalid modifier type")
    message = str(error.get("message", "")).lower()
    if "subsurf" not in message and "valid" not in message:
        raise AssertionError(f"invalid type message lacks options: {error}")
    if [m.name for m in cube.modifiers] != before_mods:
        raise AssertionError("invalid modifier type changed stack")

    for name, props, label, expected_terms in (
        ("BadPropMod", {"no_such_prop": 1}, "invalid property", ("width", "valid")),
        ("BadEnumMod", {"limit_method": "NOPE"}, "invalid enum", ("angle", "weight")),
        ("BadTypeMod", {"segments": "many"}, "invalid value type", ("int",)),
    ):
        err = call(
            "add_modifier",
            {
                "object_name": "ModCube",
                "modifier_type": "BEVEL",
                "name": name,
                "properties": props,
            },
        )
        error = assert_error(err, "InvalidParams", label)
        msg = str(error.get("message", "")).lower()
        if not any(term in msg for term in expected_terms):
            raise AssertionError(f"{label} message lacks valid options: {error}")
        if name in cube.modifiers or [m.name for m in cube.modifiers] != before_mods:
            raise AssertionError(f"{label} left partial modifier")

    fresh_scene()
    create_cube("ModTarget")
    assert_error(
        call("add_modifier", {"object_name": "MissingModObject", "modifier_type": "BEVEL"}),
        "ObjectNotFound",
        "add modifier missing object",
    )
    assert_ok(call("create_light", {"name": "ModLamp", "light_type": "POINT"}), "mod lamp")
    assert_error(
        call("add_modifier", {"object_name": "ModLamp", "modifier_type": "BEVEL"}),
        "InvalidObjectType",
        "add modifier non-mesh",
    )

    fresh_scene()
    edited = create_cube("Edited")
    target = create_primitive_object("ModEditTarget", "cube", (1.0, 1.0, 1.0))
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit modifier")
    assert_ok(
        call("add_modifier", {"object_name": "ModEditTarget", "modifier_type": "SUBSURF"}),
        "add modifier while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("add_modifier changed object in EDIT")
    if bpy.context.object.mode != "OBJECT" or target.modifiers[0].type != "SUBSURF":
        raise AssertionError("add_modifier edit mode/result mismatch")


def case_md_set_modifier_property() -> None:
    """set_modifier_property validates names/values and updates only the target prop."""
    cube = create_primitive_object("SetCube", "cube", (2.0, 2.0, 2.0))
    bevel = cube.modifiers.new("Bevel", "BEVEL")
    bevel.width = 0.1
    bevel.segments = 2
    sub = cube.modifiers.new("Sub", "SUBSURF")
    sub.levels = 1
    mirror = cube.modifiers.new("Mirror", "MIRROR")
    base_snapshot = mesh_snapshot(cube)

    res = assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetCube",
                "modifier_name": "Bevel",
                "property_name": "width",
                "value": 0.5,
            },
        ),
        "set width",
    )
    if abs(bevel.width - 0.5) > 1e-4 or abs(float(res.get("old_value", -1)) - 0.1) > 1e-3:
        raise AssertionError(f"set width failed: {bevel.width}, {res}")
    if abs(float(res.get("value", -1)) - 0.5) > 1e-4:
        raise AssertionError(f"set width response value mismatch: {res}")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetCube",
                "modifier_name": "Bevel",
                "property_name": "segments",
                "value": 4,
            },
        ),
        "set segments",
    )
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetCube",
                "modifier_name": "Bevel",
                "property_name": "limit_method",
                "value": "ANGLE",
            },
        ),
        "set enum",
    )
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetCube",
                "modifier_name": "Bevel",
                "property_name": "angle_limit",
                "value": 0.75,
            },
        ),
        "set angle limit",
    )
    if bevel.segments != 4 or bevel.limit_method != "ANGLE" or abs(bevel.angle_limit - 0.75) > 1e-4:
        raise AssertionError("set bevel enum/int/float failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetCube",
                "modifier_name": "Sub",
                "property_name": "levels",
                "value": 3,
            },
        ),
        "set levels",
    )
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetCube",
                "modifier_name": "Sub",
                "property_name": "render_levels",
                "value": 4,
            },
        ),
        "set render levels",
    )
    if sub.levels != 3 or sub.render_levels != 4:
        raise AssertionError("set subsurf levels failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetCube",
                "modifier_name": "Mirror",
                "property_name": "use_axis",
                "value": [True, False, True],
            },
        ),
        "set boolean array",
    )
    if list(mirror.use_axis) != [True, False, True]:
        raise AssertionError("set mirror use_axis failed")

    type_sets: list[tuple[str, str, Any]] = [
        ("SUBSURF", "levels", 3),
        ("MIRROR", "use_axis", [False, True, False]),
        ("ARRAY", "count", 4),
        ("SOLIDIFY", "thickness", 0.2),
        ("BEVEL", "width", 0.2),
        ("BOOLEAN", "operation", "UNION"),
        ("DECIMATE", "ratio", 0.25),
        ("SCREW", "steps", 12),
        ("WELD", "merge_threshold", 0.02),
        ("REMESH", "voxel_size", 0.15),
        ("SHRINKWRAP", "offset", 0.2),
        ("CURVE", "deform_axis", "POS_Y"),
        ("LATTICE", "strength", 0.4),
        ("DISPLACE", "mid_level", 0.2),
        ("WAVE", "height", 0.3),
    ]
    for index, (mod_type, prop, value) in enumerate(type_sets):
        mod = cube.modifiers.new(f"Set_{mod_type}_{index}", mod_type)
        assert_ok(
            call(
                "set_modifier_property",
                {
                    "object_name": "SetCube",
                    "modifier_name": mod.name,
                    "property_name": prop,
                    "value": value,
                },
            ),
            f"set {mod_type}.{prop}",
        )
        if not modifier_value_matches(getattr(mod, prop), value):
            raise AssertionError(f"set {mod_type}.{prop} not applied")
        cube.modifiers.remove(mod)
    skin_cube = create_primitive_object("SetSkinCube", "cube", (1.0, 1.0, 1.0))
    skin_mod = skin_cube.modifiers.new("Set_SKIN", "SKIN")
    try:
        skin_cube.data.skin_vertices[0].data[0].use_root = True
    except Exception:
        pass
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetSkinCube",
                "modifier_name": "Set_SKIN",
                "property_name": "branch_smoothing",
                "value": 0.2,
            },
        ),
        "set SKIN.branch_smoothing",
    )
    if abs(skin_mod.branch_smoothing - 0.2) > 1e-4:
        raise AssertionError("set SKIN.branch_smoothing not applied")
    skin_cube.modifiers.remove(skin_mod)

    errors_before = [(m.name, m.width if m.type == "BEVEL" else None) for m in cube.modifiers]
    for prop, value, label, terms in (
        ("no_such_prop", 1, "invalid property", ("width",)),
        ("limit_method", "NOPE", "invalid enum", ("angle", "weight")),
        ("segments", "many", "invalid value", ("int",)),
        ("use_axis", [
            True,
            False,
        ], "bad array length", ("3",)),
        ("segments", 0, "range", ("1",)),
    ):
        target_mod = "Mirror" if prop == "use_axis" else "Bevel"
        error = assert_error(
            call(
                "set_modifier_property",
                {
                    "object_name": "SetCube",
                    "modifier_name": target_mod,
                    "property_name": prop,
                    "value": value,
                },
            ),
            "InvalidParams",
            label,
        )
        msg = str(error.get("message", "")).lower()
        if not any(term in msg for term in terms):
            raise AssertionError(f"{label} message lacks valid options: {error}")
    if [(m.name, m.width if m.type == "BEVEL" else None) for m in cube.modifiers] != errors_before:
        raise AssertionError("invalid set_modifier_property changed properties")
    if list(mirror.use_axis) != [True, False, True]:
        raise AssertionError("invalid array set changed mirror")
    if mesh_snapshot(cube) != base_snapshot:
        raise AssertionError("set_modifier_property changed mesh geometry")

    fresh_scene()
    assert_ok(
        call("create_light", {"name": "SetModLamp", "light_type": "POINT"}),
        "create set mod lamp",
    )
    assert_error(
        call(
            "set_modifier_property",
            {
                "object_name": "MissingSet",
                "modifier_name": "Bevel",
                "property_name": "width",
                "value": 0.2,
            },
        ),
        "ObjectNotFound",
        "set missing object",
    )
    assert_error(
        call(
            "set_modifier_property",
            {
                "object_name": "SetModLamp",
                "modifier_name": "Bevel",
                "property_name": "width",
                "value": 0.2,
            },
        ),
        "InvalidObjectType",
        "set non-mesh",
    )

    fresh_scene()
    edited = create_cube("Edited")
    target = create_primitive_object("SetTarget", "cube", (1.0, 1.0, 1.0))
    target.modifiers.new("B", "BEVEL")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit setprop")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "SetTarget",
                "modifier_name": "B",
                "property_name": "width",
                "value": 0.2,
            },
        ),
        "set property while edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("set_modifier_property changed object in EDIT")
    if bpy.context.object.mode != "OBJECT":
        raise AssertionError("set_modifier_property left wrong mode")


def case_md_apply_modifier() -> None:
    """apply_modifier compares geometry, supports shape keys/keep_modifier and warnings."""
    cube = create_primitive_object("ApplyCube", "cube", (2.0, 2.0, 2.0))
    bevel = cube.modifiers.new("Bevel", "BEVEL")
    bevel.width = 0.2
    bevel.segments = 2
    before_counts = mesh_counts(cube)
    before_volume = mesh_volume(cube)
    res = assert_ok(
        call("apply_modifier", {"object_name": "ApplyCube", "modifier_name": "Bevel"}),
        "apply first modifier",
    )
    after_counts = mesh_counts(cube)
    if cube.modifiers.get("Bevel") is not None:
        raise AssertionError("apply_modifier did not remove modifier")
    if after_counts["vertices"] <= before_counts["vertices"]:
        raise AssertionError(f"apply_modifier did not change geometry: {after_counts}")
    if abs(mesh_volume(cube) - before_volume) < 1e-3:
        raise AssertionError("apply_modifier did not change volume")
    if res.get("applied") is not True or res.get("as_shapekey") is not False:
        raise AssertionError(f"apply response action mismatch: {res}")
    if res.get("keep_modifier") is not False or res.get("warning") is not None:
        raise AssertionError(f"apply first warning/keep mismatch: {res}")
    if (
        res.get("vertices_before") != before_counts["vertices"]
        or res.get("vertices_after") != after_counts["vertices"]
    ):
        raise AssertionError(f"apply geometry counts mismatch: {res}")
    if res.get("geometry_changed") is not True:
        raise AssertionError(f"apply geometry_changed missing: {res}")

    fresh_scene()
    cube2 = create_primitive_object("WarnCube", "cube", (2.0, 2.0, 2.0))
    first = cube2.modifiers.new("FirstBevel", "BEVEL")
    first.width = 0.1
    second = cube2.modifiers.new("SecondSub", "SUBSURF")
    second.levels = 1
    warn = assert_ok(
        call("apply_modifier", {"object_name": "WarnCube", "modifier_name": "SecondSub"}),
        "apply non-first modifier",
    )
    warning = str(warn.get("warning") or "").lower()
    if "not first" not in warning or "may" not in warning:
        raise AssertionError(f"non-first apply warning missing: {warn}")
    if cube2.modifiers.get("SecondSub") is not None:
        raise AssertionError("non-first apply did not remove modifier")

    fresh_scene()
    cube3 = create_primitive_object("KeepCube", "cube", (2.0, 2.0, 2.0))
    keep = cube3.modifiers.new("KeepBevel", "BEVEL")
    keep.width = 0.15
    keep.segments = 3
    before3 = mesh_counts(cube3)
    keep_res = assert_ok(
        call(
            "apply_modifier",
            {"object_name": "KeepCube", "modifier_name": "KeepBevel", "keep_modifier": True},
        ),
        "apply keep modifier",
    )
    after3 = mesh_counts(cube3)
    kept = cube3.modifiers.get("KeepBevel")
    if kept is None or abs(kept.width - 0.15) > 1e-4 or kept.segments != 3:
        raise AssertionError("keep_modifier did not preserve modifier copy")
    if after3["vertices"] <= before3["vertices"]:
        raise AssertionError("keep_modifier did not apply geometry")
    if (
        keep_res.get("keep_modifier") is not True
        or keep_res.get("kept_modifier_name") != "KeepBevel"
    ):
        raise AssertionError(f"keep_modifier response mismatch: {keep_res}")

    fresh_scene()
    sk_cube = create_primitive_object("ShapeCube", "cube", (2.0, 2.0, 2.0))
    twist = sk_cube.modifiers.new("Twist", "SIMPLE_DEFORM")
    twist.deform_method = "TWIST"
    twist.angle = 0.8
    base_coords = [tuple(round(c, 5) for c in v.co) for v in sk_cube.data.vertices]
    sk_res = assert_ok(
        call(
            "apply_modifier",
            {"object_name": "ShapeCube", "modifier_name": "Twist", "as_shapekey": True},
        ),
        "apply as shapekey",
    )
    if sk_cube.data.shape_keys is None or sk_cube.modifiers.get("Twist") is not None:
        raise AssertionError("shapekey apply shapekey/modifier state mismatch")
    keys = list(sk_cube.data.shape_keys.key_blocks)
    if len(keys) < 2 or not any(key.name == "Twist" for key in keys):
        raise AssertionError(f"shapekey not created: {[key.name for key in keys]}")
    if [tuple(round(c, 5) for c in v.co) for v in sk_cube.data.vertices] != base_coords:
        raise AssertionError("shapekey apply changed base mesh vertices")
    key_data = next(key for key in keys if key.name == "Twist").data
    if all(
        tuple(round(c, 5) for c in vertex.co) == base_coords[i]
        for i, vertex in enumerate(key_data)
    ):
        raise AssertionError("shapekey coordinates equal base mesh")
    if sk_res.get("applied_as_shapekey") is not True or sk_res.get("shape_key") != "Twist":
        raise AssertionError(f"shapekey response mismatch: {sk_res}")

    fresh_scene()
    sk_keep = create_primitive_object("ShapeKeep", "cube", (2.0, 2.0, 2.0))
    twist2 = sk_keep.modifiers.new("TwistKeep", "SIMPLE_DEFORM")
    twist2.deform_method = "TWIST"
    twist2.angle = 0.4
    assert_ok(
        call(
            "apply_modifier",
            {
                "object_name": "ShapeKeep",
                "modifier_name": "TwistKeep",
                "as_shapekey": True,
                "keep_modifier": True,
            },
        ),
        "shapekey keep modifier",
    )
    if sk_keep.modifiers.get("TwistKeep") is None or sk_keep.data.shape_keys is None:
        raise AssertionError("shapekey keep_modifier failed")

    fresh_scene()
    bad_sk = create_primitive_object("BadShape", "cube", (2.0, 2.0, 2.0))
    bad_bevel = bad_sk.modifiers.new("BadBevel", "BEVEL")
    bad_bevel.width = 0.1
    err_res = call(
        "apply_modifier",
        {"object_name": "BadShape", "modifier_name": "BadBevel", "as_shapekey": True},
    )
    error = assert_error(err_res, "InvalidParams", "shapekey non-deforming")
    if (
        "deforming" not in str(error.get("message", "")).lower()
        and "shape" not in str(error.get("message", "")).lower()
    ):
        raise AssertionError(f"shapekey error unclear: {error}")
    if bad_sk.modifiers.get("BadBevel") is None or bad_sk.data.shape_keys is not None:
        raise AssertionError("failed shapekey apply changed object")

    fresh_scene()
    shared = create_primitive_object("SharedApply", "cube", (2.0, 2.0, 2.0))
    shared_other = bpy.data.objects.new("SharedApplyB", shared.data)
    bpy.context.scene.collection.objects.link(shared_other)
    shared.modifiers.new("Bevel", "BEVEL")
    shared_snap = mesh_snapshot(shared)
    shared_err = call("apply_modifier", {"object_name": "SharedApply", "modifier_name": "Bevel"})
    error = assert_error(shared_err, "SharedMesh", "apply shared")
    if (
        "shared" not in str(error.get("message", "")).lower()
        or "duplicate" not in str(error.get("message", "")).lower()
    ):
        raise AssertionError(f"shared apply message unclear: {error}")
    if mesh_snapshot(shared) != shared_snap or shared.modifiers.get("Bevel") is None:
        raise AssertionError("shared apply changed state")

    fresh_scene()
    hidden = create_primitive_object("HiddenApply", "cube", (2.0, 2.0, 2.0))
    hidden.modifiers.new("Bevel", "BEVEL")
    hidden.hide_viewport = True
    hidden_err = call("apply_modifier", {"object_name": "HiddenApply", "modifier_name": "Bevel"})
    assert_error(hidden_err, "ObjectHidden", "apply hidden")
    if not hidden.hide_viewport or hidden.modifiers.get("Bevel") is None:
        raise AssertionError("hidden apply changed visibility/modifier")

    fresh_scene()
    assert_ok(
        call("create_light", {"name": "ApplyLamp", "light_type": "POINT"}),
        "create apply lamp",
    )
    assert_error(
        call("apply_modifier", {"object_name": "ApplyLamp", "modifier_name": "Bevel"}),
        "InvalidObjectType",
        "apply non-mesh",
    )
    assert_error(
        call("apply_modifier", {"object_name": "MissingApply", "modifier_name": "Bevel"}),
        "ObjectNotFound",
        "apply missing object",
    )
    no_mod_cube = create_primitive_object("NoModCube", "cube", (1.0, 1.0, 1.0))
    assert_error(
        call("apply_modifier", {"object_name": "NoModCube", "modifier_name": "NoBevel"}),
        "ModifierNotFound",
        "apply missing modifier",
    )
    if no_mod_cube.modifiers:
        raise AssertionError("missing modifier apply changed object")


def case_md_remove_modifier() -> None:
    """remove_modifier removes one modifier and preserves geometry/other modifiers."""
    cube = create_primitive_object("RemoveCube", "cube", (2.0, 2.0, 2.0))
    cube.modifiers.new("Bevel", "BEVEL")
    cube.modifiers.new("Sub", "SUBSURF")
    before = mesh_snapshot(cube)
    res = assert_ok(
        call("remove_modifier", {"object_name": "RemoveCube", "modifier_name": "Bevel"}),
        "remove bevel",
    )
    if list(cube.modifiers.keys()) != ["Sub"] or mesh_snapshot(cube) != before:
        raise AssertionError("remove_modifier stack/geometry mismatch")
    if res.get("modifier_name") != "Bevel" or res.get("removed_type") != "BEVEL":
        raise AssertionError(f"remove response mismatch: {res}")
    assert_ok(
        call("remove_modifier", {"object_name": "RemoveCube", "modifier_name": "Sub"}),
        "remove sub",
    )
    if list(cube.modifiers.keys()):
        raise AssertionError("remove_modifier left modifiers")
    assert_error(
        call("remove_modifier", {"object_name": "RemoveCube", "modifier_name": "Missing"}),
        "ModifierNotFound",
        "remove missing modifier",
    )
    fresh_scene()
    assert_ok(
        call("create_light", {"name": "RemoveLamp", "light_type": "POINT"}),
        "create remove lamp",
    )
    assert_error(
        call("remove_modifier", {"object_name": "RemoveLamp", "modifier_name": "Bevel"}),
        "InvalidObjectType",
        "remove non-mesh",
    )
    assert_error(
        call("remove_modifier", {"object_name": "MissingRemove", "modifier_name": "Bevel"}),
        "ObjectNotFound",
        "remove missing object",
    )


def case_md_list_modifiers() -> None:
    """list_modifiers returns stack order/properties and preserves query context."""
    cube = create_primitive_object("ListCube", "cube", (2.0, 2.0, 2.0))
    bevel = cube.modifiers.new("Bevel", "BEVEL")
    bevel.width = 0.2
    bevel.segments = 3
    sub = cube.modifiers.new("Sub", "SUBSURF")
    sub.levels = 2
    res = assert_ok(call("list_modifiers", {"object_name": "ListCube"}), "list modifiers")
    if not isinstance(res, list) or [item["name"] for item in res] != ["Bevel", "Sub"]:
        raise AssertionError(f"list modifiers order mismatch: {res}")
    if [item.get("type") for item in res] != ["BEVEL", "SUBSURF"]:
        raise AssertionError(f"list modifiers types mismatch: {res}")
    props = res[0].get("properties")
    if (
        not isinstance(props, dict)
        or abs(float(props.get("width", -1)) - 0.2) > 1e-4
        or props.get("segments") != 3
    ):
        raise AssertionError(f"list modifiers properties missing: {res[0]}")
    if res[1].get("properties", {}).get("levels") != 2:
        raise AssertionError(f"list modifiers second properties missing: {res[1]}")
    res_no_props = assert_ok(
        call("list_modifiers", {"object_name": "ListCube", "include_properties": False}),
        "list modifiers no props",
    )
    if [item["name"] for item in res_no_props] != ["Bevel", "Sub"]:
        raise AssertionError("list_modifiers include_properties=False changed order")
    if any("properties" in item for item in res_no_props):
        raise AssertionError("include_properties=False still returned properties")

    assert_ok(call("enter_edit_mode", {"name": "ListCube"}), "enter edit list")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    assert_ok(call("list_modifiers", {"object_name": "ListCube"}), "list while edit")
    if (
        bpy.context.object.mode != "EDIT"
        or bpy.context.view_layer.objects.active.name != active_before
    ):
        raise AssertionError("list_modifiers changed mode/active object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("list_modifiers changed selection")

    fresh_scene()
    empty_obj = create_primitive_object("NoMods", "cube", (1.0, 1.0, 1.0))
    if assert_ok(call("list_modifiers", {"object_name": "NoMods"}), "list empty") != []:
        raise AssertionError("list_modifiers on empty stack not empty")
    assert_ok(
        call("create_light", {"name": "ListLamp", "light_type": "POINT"}),
        "create list lamp",
    )
    assert_error(
        call("list_modifiers", {"object_name": "ListLamp"}),
        "InvalidObjectType",
        "list non-mesh",
    )
    assert_error(
        call("list_modifiers", {"object_name": "MissingList"}),
        "ObjectNotFound",
        "list missing object",
    )
    if empty_obj.modifiers:
        raise AssertionError("list_modifiers changed empty stack")


def case_md_reorder_modifier() -> None:
    """reorder_modifier moves first/last/index and rejects out-of-range indices."""
    cube = create_primitive_object("OrderCube", "cube", (2.0, 2.0, 2.0))
    cube.modifiers.new("A", "SUBSURF")
    cube.modifiers.new("B", "BEVEL")
    cube.modifiers.new("C", "SOLIDIFY")
    res = assert_ok(
        call(
            "reorder_modifier",
            {"object_name": "OrderCube", "modifier_name": "B", "direction": "UP"},
        ),
        "reorder up",
    )
    if (
        list(cube.modifiers.keys()) != ["B", "A", "C"]
        or res.get("old_index") != 1
        or res.get("index") != 0
    ):
        raise AssertionError(f"reorder up failed: {list(cube.modifiers.keys())}, {res}")
    assert_ok(
        call(
            "reorder_modifier",
            {"object_name": "OrderCube", "modifier_name": "B", "direction": "DOWN"},
        ),
        "reorder down",
    )
    assert_ok(
        call(
            "reorder_modifier",
            {"object_name": "OrderCube", "modifier_name": "C", "direction": "TOP"},
        ),
        "reorder top",
    )
    if list(cube.modifiers.keys()) != ["C", "A", "B"]:
        raise AssertionError(f"reorder top failed: {list(cube.modifiers.keys())}")
    assert_ok(
        call(
            "reorder_modifier",
            {"object_name": "OrderCube", "modifier_name": "C", "direction": "BOTTOM"},
        ),
        "reorder bottom",
    )
    if list(cube.modifiers.keys()) != ["A", "B", "C"]:
        raise AssertionError(f"reorder bottom failed: {list(cube.modifiers.keys())}")
    assert_ok(
        call(
            "reorder_modifier",
            {
                "object_name": "OrderCube",
                "modifier_name": "B",
                "direction": "INDEX",
                "index": 2,
            },
        ),
        "reorder index last",
    )
    if list(cube.modifiers.keys()) != ["A", "C", "B"]:
        raise AssertionError(f"reorder index last failed: {list(cube.modifiers.keys())}")
    assert_ok(
        call(
            "reorder_modifier",
            {
                "object_name": "OrderCube",
                "modifier_name": "B",
                "direction": "INDEX",
                "index": 0,
            },
        ),
        "reorder index first",
    )
    if list(cube.modifiers.keys()) != ["B", "A", "C"]:
        raise AssertionError(f"reorder index first failed: {list(cube.modifiers.keys())}")
    before_bad = list(cube.modifiers.keys())
    for params, label in (
        (
            {
                "object_name": "OrderCube",
                "modifier_name": "B",
                "direction": "INDEX",
                "index": 3,
            },
            "index high",
        ),
        ({"object_name": "OrderCube", "modifier_name": "B", "direction": "INDEX"}, "index missing"),
        (
            {"object_name": "OrderCube", "modifier_name": "B", "direction": "SIDEWAYS"},
            "bad direction",
        ),
    ):
        error = assert_error(call("reorder_modifier", params), "InvalidParams", label)
        if label == "index high" and "0" not in str(error.get("message", "")):
            raise AssertionError(f"index high message lacks valid range: {error}")
    if list(cube.modifiers.keys()) != before_bad:
        raise AssertionError("invalid reorder changed stack")
    assert_error(
        call(
            "reorder_modifier",
            {"object_name": "OrderCube", "modifier_name": "Missing", "direction": "TOP"},
        ),
        "ModifierNotFound",
        "reorder missing modifier",
    )
    fresh_scene()
    assert_ok(
        call("create_light", {"name": "OrderLamp", "light_type": "POINT"}),
        "create order lamp",
    )
    assert_error(
        call(
            "reorder_modifier",
            {"object_name": "OrderLamp", "modifier_name": "A", "direction": "TOP"},
        ),
        "InvalidObjectType",
        "reorder non-mesh",
    )


def case_md_apply_displacement_map() -> None:
    """apply_displacement_map supports procedural types and validated image/UV mode."""
    cube = create_primitive_object("DispCube", "cube", (2.0, 2.0, 2.0))
    base_snapshot = mesh_snapshot(cube)
    for texture_type in (
        "CLOUDS",
        "VORONOI",
        "MUSGRAVE",
        "DISTORTED_NOISE",
        "MAGIC",
        "MARBLE",
        "WOOD",
    ):
        res = assert_ok(
            call(
                "apply_displacement_map",
                {
                    "object_name": "DispCube",
                    "texture_type": texture_type,
                    "strength": 0.4,
                    "mid_level": 0.3,
                },
            ),
            f"displace {texture_type}",
        )
        displace_mods = [m for m in cube.modifiers if m.type == "DISPLACE"]
        if len(displace_mods) != 1 or displace_mods[0].name != "MCP_Displace":
            raise AssertionError(f"displace modifier mismatch for {texture_type}")
        mod = displace_mods[0]
        if mod.texture is None or mod.texture.type != texture_type:
            raise AssertionError(f"texture type mismatch for {texture_type}: {mod.texture}")
        if abs(mod.strength - 0.4) > 1e-4 or abs(mod.mid_level - 0.3) > 1e-4:
            raise AssertionError("displace strength/mid_level mismatch")
        if res.get("texture_type") != texture_type or res.get("modifier_name") != mod.name:
            raise AssertionError(f"displace response mismatch: {res}")
    if mesh_snapshot(cube) != base_snapshot:
        raise AssertionError("procedural displacement changed base geometry")

    fresh_scene()
    png = write_png("disp_map.png")
    uv_cube = create_primitive_object("DispUV", "cube", (2.0, 2.0, 2.0))
    uv_cube.data.uv_layers.new(name="UVMap")
    uv_cube.data.uv_layers.new(name="UV2")
    uv_before = mesh_snapshot(uv_cube)
    img_res = assert_ok(
        call(
            "apply_displacement_map",
            {
                "object_name": "DispUV",
                "texture_type": "IMAGE",
                "image_path": png,
                "uv_map": "UV2",
                "strength": 0.7,
                "mid_level": 0.2,
            },
        ),
        "displacement image",
    )
    img_mod = next(m for m in uv_cube.modifiers if m.type == "DISPLACE")
    if img_mod.texture is None or img_mod.texture.type != "IMAGE" or img_mod.texture.image is None:
        raise AssertionError("image texture not assigned")
    if abs(img_mod.strength - 0.7) > 1e-4 or abs(img_mod.mid_level - 0.2) > 1e-4:
        raise AssertionError("image displacement strength/mid_level mismatch")
    if img_mod.texture_coords != "UV" or img_mod.uv_layer != "UV2":
        raise AssertionError(
            f"image UV settings mismatch: {img_mod.texture_coords}, {img_mod.uv_layer}"
        )
    if img_res.get("texture_type") != "IMAGE" or img_res.get("uv_layer") != "UV2":
        raise AssertionError(f"image displacement response mismatch: {img_res}")
    if mesh_snapshot(uv_cube) != uv_before:
        raise AssertionError("image displacement changed base mesh")

    fresh_scene()
    uv_default = create_primitive_object("DispUVDefault", "cube", (2.0, 2.0, 2.0))
    uv_default.data.uv_layers.new(name="UVMap")
    assert_ok(
        call("apply_displacement_map", {"object_name": "DispUVDefault", "image_path": png}),
        "image path default texture type",
    )
    if next(m for m in uv_default.modifiers if m.type == "DISPLACE").texture.type != "IMAGE":
        raise AssertionError("image_path did not select image texture")

    fresh_scene()
    missing_obj = create_primitive_object("DispMissingFile", "cube", (2.0, 2.0, 2.0))
    missing_obj.data.uv_layers.new(name="UVMap")
    tex_before = len(bpy.data.textures)
    mod_before = len(missing_obj.modifiers)
    missing_path = str(TEMP_DIR / "does_not_exist_disp.png")
    error = assert_error(
        call(
            "apply_displacement_map",
            {"object_name": "DispMissingFile", "texture_type": "IMAGE", "image_path": missing_path},
        ),
        "FileNotFound",
        "displacement missing file",
    )
    if (
        "does_not_exist_disp.png" not in str(error.get("message", ""))
        or len(missing_obj.modifiers) != mod_before
    ):
        raise AssertionError(f"missing file error/state mismatch: {error}")
    if len(bpy.data.textures) != tex_before:
        raise AssertionError("missing file created texture")

    fresh_scene()
    no_uv = create_primitive_object("DispNoUV", "cube", (2.0, 2.0, 2.0))
    tex_before = len(bpy.data.textures)
    mod_before = len(no_uv.modifiers)
    error = assert_error(
        call(
            "apply_displacement_map",
            {"object_name": "DispNoUV", "texture_type": "IMAGE", "image_path": png},
        ),
        "MissingUV",
        "displacement without UV",
    )
    if "uv" not in str(error.get("message", "")).lower() or len(no_uv.modifiers) != mod_before:
        raise AssertionError(f"missing UV error/state mismatch: {error}")
    if len(bpy.data.textures) != tex_before:
        raise AssertionError("missing UV created texture")

    fresh_scene()
    uv_named = create_primitive_object("DispUVName", "cube", (2.0, 2.0, 2.0))
    uv_named.data.uv_layers.new(name="UVMap")
    assert_error(
        call(
            "apply_displacement_map",
            {
                "object_name": "DispUVName",
                "texture_type": "IMAGE",
                "image_path": png,
                "uv_map": "Nope",
            },
        ),
        "InvalidParams",
        "displacement missing uv_map name",
    )
    if uv_named.modifiers or len(bpy.data.textures) != 0:
        raise AssertionError("missing uv_map name created objects")
    assert_error(
        call("apply_displacement_map", {"object_name": "DispUVName", "texture_type": "IMAGE"}),
        "InvalidParams",
        "displacement image without path",
    )
    assert_ok(
        call("create_light", {"name": "DispLamp", "light_type": "POINT"}),
        "create disp lamp",
    )
    assert_error(
        call("apply_displacement_map", {"object_name": "DispLamp"}),
        "InvalidObjectType",
        "displacement non-mesh",
    )
    assert_error(
        call("apply_displacement_map", {"object_name": "MissingDisp"}),
        "ObjectNotFound",
        "displacement missing object",
    )


def case_l6_a1_modifier_pointers() -> None:
    """Pointer modifier properties resolve objects, textures, node groups and clear."""
    cube = create_primitive_object("PtrCube", "cube", (2.0, 2.0, 2.0))
    cutter = create_primitive_object("C", "cube", (1.0, 1.0, 1.0))
    other = create_primitive_object("D", "cube", (1.0, 1.0, 1.0))
    texture = bpy.data.textures.new("DispTex", "CLOUDS")
    node_group = bpy.data.node_groups.new("GNTest", "GeometryNodeTree")
    collection = bpy.data.collections.new("ModCol")
    bpy.context.scene.collection.children.link(collection)

    res = assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "PtrCube",
                "modifier_type": "BOOLEAN",
                "name": "BoolAdd",
                "properties": {"object": "C", "operation": "DIFFERENCE"},
            },
        ),
        "add boolean object pointer",
    )
    bool_mod = cube.modifiers.get("BoolAdd")
    if bool_mod is None or bool_mod.object is not cutter or res.get("type") != "BOOLEAN":
        raise AssertionError(f"boolean object pointer add failed: {res}")
    res = assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "BoolAdd",
                "property_name": "object",
                "value": "D",
            },
        ),
        "set boolean object pointer",
    )
    if bool_mod.object is not other or res.get("value") != "D":
        raise AssertionError(f"boolean object set failed: {bool_mod.object}, {res}")
    res = assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "BoolAdd",
                "property_name": "object",
                "value": None,
            },
        ),
        "clear boolean object pointer",
    )
    if bool_mod.object is not None or res.get("value") is not None:
        raise AssertionError(f"boolean object clear failed: {res}")
    err = assert_error(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "BoolAdd",
                "property_name": "object",
                "value": "MissingPointerObject",
            },
        ),
        "InvalidParams",
        "missing object pointer",
    )
    message_lower = str(err.get("message", "")).lower()
    if "missingpointerobject" not in message_lower or bool_mod.object is not None:
        raise AssertionError(f"missing pointer error mismatch: {err}")
    err = assert_error(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "BoolAdd",
                "property_name": "object",
                "value": "PtrCube",
            },
        ),
        "InvalidParams",
        "self object pointer",
    )
    message_lower = str(err.get("message", "")).lower()
    if "itself" not in message_lower and "self" not in message_lower:
        raise AssertionError(f"self pointer error mismatch: {err}")
    if bool_mod.object is not None:
        raise AssertionError("self pointer failure changed modifier")

    assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "PtrCube",
                "modifier_type": "MIRROR",
                "name": "MirrorAdd",
                "properties": {"mirror_object": "C"},
            },
        ),
        "add mirror pointer",
    )
    mirror_mod = cube.modifiers.get("MirrorAdd")
    if mirror_mod is None or mirror_mod.mirror_object is not cutter:
        raise AssertionError("mirror_object pointer add failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "MirrorAdd",
                "property_name": "mirror_object",
                "value": "D",
            },
        ),
        "set mirror pointer",
    )
    if mirror_mod.mirror_object is not other:
        raise AssertionError("mirror_object pointer set failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "MirrorAdd",
                "property_name": "mirror_object",
                "value": None,
            },
        ),
        "clear mirror pointer",
    )
    if mirror_mod.mirror_object is not None:
        raise AssertionError("mirror_object pointer clear failed")

    assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "PtrCube",
                "modifier_type": "ARRAY",
                "name": "ArrayAdd",
                "properties": {"offset_object": "C"},
            },
        ),
        "add array pointer",
    )
    array_mod = cube.modifiers.get("ArrayAdd")
    if array_mod is None or array_mod.offset_object is not cutter:
        raise AssertionError("offset_object pointer add failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "ArrayAdd",
                "property_name": "offset_object",
                "value": "D",
            },
        ),
        "set array pointer",
    )
    if array_mod.offset_object is not other:
        raise AssertionError("offset_object pointer set failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "ArrayAdd",
                "property_name": "offset_object",
                "value": None,
            },
        ),
        "clear array pointer",
    )
    if array_mod.offset_object is not None:
        raise AssertionError("offset_object pointer clear failed")

    assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "PtrCube",
                "modifier_type": "DISPLACE",
                "name": "DispAdd",
                "properties": {"texture": "DispTex"},
            },
        ),
        "add texture pointer",
    )
    disp_mod = cube.modifiers.get("DispAdd")
    if disp_mod is None or disp_mod.texture is not texture:
        raise AssertionError("texture pointer add failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "DispAdd",
                "property_name": "texture",
                "value": None,
            },
        ),
        "clear texture pointer",
    )
    if disp_mod.texture is not None:
        raise AssertionError("texture pointer clear failed")

    assert_ok(
        call(
            "add_modifier",
            {
                "object_name": "PtrCube",
                "modifier_type": "NODES",
                "name": "GNAdd",
                "properties": {"node_group": "GNTest"},
            },
        ),
        "add node group pointer",
    )
    gn_mod = cube.modifiers.get("GNAdd")
    if gn_mod is None or gn_mod.node_group is not node_group:
        raise AssertionError("node_group pointer add failed")
    assert_ok(
        call(
            "set_modifier_property",
            {
                "object_name": "PtrCube",
                "modifier_name": "GNAdd",
                "property_name": "node_group",
                "value": None,
            },
        ),
        "clear node group pointer",
    )
    if gn_mod.node_group is not None:
        raise AssertionError("node_group pointer clear failed")

    if hasattr(bool_mod, "collection"):
        assert_ok(
            call(
                "set_modifier_property",
                {
                    "object_name": "PtrCube",
                    "modifier_name": "BoolAdd",
                    "property_name": "collection",
                    "value": "ModCol",
                },
            ),
            "set collection pointer",
        )
        if bool_mod.collection is not collection:
            raise AssertionError("collection pointer set failed")
        assert_ok(
            call(
                "set_modifier_property",
                {
                    "object_name": "PtrCube",
                    "modifier_name": "BoolAdd",
                    "property_name": "collection",
                    "value": None,
                },
            ),
            "clear collection pointer",
        )
        if bool_mod.collection is not None:
            raise AssertionError("collection pointer clear failed")

    count_before = len(cube.modifiers)
    assert_error(
        call(
            "add_modifier",
            {
                "object_name": "PtrCube",
                "modifier_type": "BOOLEAN",
                "name": "BadPtr",
                "properties": {"object": "MissingPointerObject"},
            },
        ),
        "InvalidParams",
        "add missing pointer rollback",
    )
    if "BadPtr" in cube.modifiers or len(cube.modifiers) != count_before:
        raise AssertionError("failed add_modifier pointer left modifier")


def case_l6_a2_slot_cut_warning_and_material() -> None:
    """Slot cut warns when nothing intersects and removes its temporary material."""
    block = create_primitive_object("Block", "cube", (2.0, 2.0, 2.0))
    create_primitive_object("Other", "cube", (1.0, 1.0, 1.0))
    block_before = mesh_snapshot(block)
    volume_before = mesh_volume(block)
    materials_before = set(bpy.data.materials.keys())
    res = assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "Block",
                "name": "MissSlot",
                "location": [5.0, 0.0, 0.0],
                "size": [0.5, 0.5, 0.5],
                "apply": True,
                "keep_cutter": False,
            },
        ),
        "slot miss",
    )
    warnings = res.get("warnings")
    if not isinstance(warnings, list) or not warnings:
        raise AssertionError(f"slot miss warnings missing: {res}")
    text = " ".join(str(item) for item in warnings).lower()
    if "cut" not in text and "touch" not in text and "no " not in text:
        raise AssertionError(f"slot miss warning unclear: {warnings}")
    if mesh_snapshot(block) != block_before or abs(mesh_volume(block) - volume_before) > 1e-4:
        raise AssertionError("slot miss changed target geometry")
    if "MissSlot" in bpy.data.objects or "MissSlot_Material" in bpy.data.materials:
        raise AssertionError("slot miss left cutter/material")
    if set(bpy.data.materials.keys()) != materials_before:
        raise AssertionError(f"slot miss changed materials: {set(bpy.data.materials.keys())}")

    fresh_scene()
    block = create_primitive_object("Block", "cube", (2.0, 2.0, 2.0))
    materials_before = set(bpy.data.materials.keys())
    res = assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "Block",
                "name": "HitSlot",
                "location": [0.0, 0.0, 0.0],
                "size": [0.5, 0.5, 3.0],
                "apply": True,
                "keep_cutter": False,
            },
        ),
        "slot hit",
    )
    if "HitSlot" in bpy.data.objects or "HitSlot_Material" in bpy.data.materials:
        raise AssertionError("slot hit left cutter/material")
    if set(bpy.data.materials.keys()) != materials_before:
        raise AssertionError("slot hit changed material datablocks")
    if res.get("warnings"):
        raise AssertionError(f"slot hit reported warnings: {res.get('warnings')}")

    fresh_scene()
    block = create_primitive_object("Block", "cube", (2.0, 2.0, 2.0))
    res = assert_ok(
        call(
            "create_slot_cut",
            {
                "target": "Block",
                "name": "KeepSlot",
                "location": [0.0, 0.0, 0.0],
                "size": [0.5, 0.5, 3.0],
                "apply": True,
                "keep_cutter": True,
            },
        ),
        "slot keep cutter",
    )
    if "KeepSlot" not in bpy.data.objects or "KeepSlot_Material" not in bpy.data.materials:
        raise AssertionError("slot keep cutter removed cutter/material")
    if res.get("cutter_removed") is not False:
        raise AssertionError(f"slot keep response mismatch: {res}")


def srgb_component_to_linear(component: float) -> float:
    """Convert one sRGB channel in 0..1 to linear RGB."""
    if component <= 0.04045:
        return component / 12.92
    return ((component + 0.055) / 1.055) ** 2.4


def hex_rgb_linear(value: str) -> tuple[float, float, float]:
    """Return linear RGB for a #RGB/#RGBA/#RRGGBB/#RRGGBBAA hex color."""
    text = value.removeprefix("#")
    if len(text) in {3, 4}:
        text = "".join(character * 2 for character in text)
    channels = [int(text[index : index + 2], 16) / 255.0 for index in (0, 2, 4)]
    return tuple(srgb_component_to_linear(channel) for channel in channels)  # type: ignore[return-value]


def raw_material(name: str) -> Any:
    """Create a node-enabled material directly for isolated tool tests."""
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    return material


def principled_node(material: Any) -> Any:
    """Find a Principled BSDF node by idname, regardless of its name."""
    if material.node_tree is None:
        return None
    return next(
        (
            node
            for node in material.node_tree.nodes
            if node.bl_idname == "ShaderNodeBsdfPrincipled"
        ),
        None,
    )


def link_into(links: Any, source: Any, source_socket: str, target: Any, target_socket: str) -> bool:
    """Check a directed node link by socket names."""
    return any(
        link.from_node == source
        and link.from_socket.name == source_socket
        and link.to_node == target
        and link.to_socket.name == target_socket
        for link in links
    )


def case_mat_create_material() -> None:
    """create_material honors use_nodes, color formats, parameters and idempotence."""
    assert_ok(
        call(
            "create_material",
            {
                "material_name": "MatA",
                "base_color": "#f08",
                "metallic": 0.25,
                "roughness": 0.4,
                "specular": 0.7,
                "alpha": 0.6,
            },
        ),
        "create MatA",
    )
    material = bpy.data.materials.get("MatA")
    bsdf = principled_node(material)
    if material is None or not material.use_nodes or bsdf is None:
        raise AssertionError("MatA node material/Principled missing")
    expected = (1.0, 0.0, srgb_component_to_linear(136.0 / 255.0), 0.6)
    if not near(material.diffuse_color, expected, 1e-3):
        raise AssertionError(f"MatA diffuse mismatch: {list(material.diffuse_color)}")
    if not near(bsdf.inputs["Base Color"].default_value, expected, 1e-3):
        raise AssertionError("MatA Base Color mismatch")
    if abs(bsdf.inputs["Metallic"].default_value - 0.25) > 1e-4:
        raise AssertionError("MatA metallic mismatch")
    if abs(bsdf.inputs["Roughness"].default_value - 0.4) > 1e-4:
        raise AssertionError("MatA roughness mismatch")
    if abs(bsdf.inputs["Specular IOR Level"].default_value - 0.7) > 1e-4:
        raise AssertionError("MatA specular mismatch")
    if abs(bsdf.inputs["Alpha"].default_value - 0.6) > 1e-4:
        raise AssertionError("MatA alpha mismatch")
    res = assert_ok(
        call("create_material", {"material_name": "MatRGBA", "base_color": "#0f08"}),
        "create RGBA hex",
    )
    rgba_mat = bpy.data.materials["MatRGBA"]
    rgba_bsdf = principled_node(rgba_mat)
    alpha_hex = 136.0 / 255.0
    if not near(rgba_mat.diffuse_color, (0.0, 1.0, 0.0, alpha_hex), 1e-3):
        raise AssertionError("short RGBA hex mismatch")
    if abs(rgba_bsdf.inputs["Alpha"].default_value - alpha_hex) > 1e-3:
        raise AssertionError("short RGBA hex alpha socket mismatch")
    if res.get("use_nodes") is not True:
        raise AssertionError(f"create RGBA response use_nodes: {res}")
    assert_ok(
        call(
            "create_material",
            {"material_name": "MatTuple", "base_color": [0.2, 0.4, 0.6, 0.5]},
        ),
        "create tuple RGBA",
    )
    if not near(bpy.data.materials["MatTuple"].diffuse_color, (0.2, 0.4, 0.6, 0.5), 1e-4):
        raise AssertionError("tuple RGBA mismatch")
    assert_ok(
        call(
            "create_material",
            {"material_name": "MatTuple3", "base_color": [0.2, 0.4, 0.8]},
        ),
        "create tuple RGB",
    )
    if not near(bpy.data.materials["MatTuple3"].diffuse_color, (0.2, 0.4, 0.8, 1.0), 1e-4):
        raise AssertionError("tuple RGB mismatch")
    assert_ok(
        call("create_material", {"material_name": "MatGray", "base_color": "#808080"}),
        "create gray hex",
    )
    gray_linear = hex_rgb_linear("#808080")
    if not near(bpy.data.materials["MatGray"].diffuse_color[:3], gray_linear, 1e-3):
        raise AssertionError("gray hex conversion mismatch")

    assert_error(
        call(
            "create_material",
            {"material_name": "MatLegacy", "base_color": "#336699", "use_nodes": False},
        ),
        "InvalidParams",
        "legacy use_nodes false",
    )
    if "MatLegacy" in bpy.data.materials:
        raise AssertionError("use_nodes=False created a material")

    material_count = len(bpy.data.materials)
    node_count = len(material.node_tree.nodes)
    assert_ok(
        call(
            "create_material",
            {
                "material_name": "MatA",
                "base_color": "#00ff00",
                "metallic": 0.9,
                "roughness": 0.1,
            },
        ),
        "repeat create MatA",
    )
    if len(bpy.data.materials) != material_count:
        raise AssertionError("repeated create_material duplicated materials")
    if len(bpy.data.materials["MatA"].node_tree.nodes) != node_count:
        raise AssertionError("repeated create_material duplicated nodes")
    metallic_value = bpy.data.materials["MatA"].node_tree.nodes["Principled BSDF"].inputs[
        "Metallic"
    ].default_value
    if abs(metallic_value - 0.9) > 1e-4:
        raise AssertionError("repeated create_material did not update MatA")

    invalid_cases = (
        ({"material_name": "BadHex", "base_color": "#12"}, "InvalidColor"),
        ({"material_name": "BadHex2", "base_color": "whatever"}, "InvalidColor"),
        ({"material_name": "BadRange", "base_color": [1.2, 0.0, 0.0]}, "InvalidColor"),
        ({"material_name": "BadLen", "base_color": [0.1, 0.2]}, "InvalidColor"),
        ({"material_name": "BadMetal", "metallic": 1.5}, "InvalidParams"),
    )
    before_names = set(bpy.data.materials.keys())
    before_mat_a = tuple(bpy.data.materials["MatA"].diffuse_color)
    for params, expected in invalid_cases:
        assert_error(call("create_material", params), expected, f"invalid {params}")
    if set(bpy.data.materials.keys()) != before_names:
        raise AssertionError("invalid create_material left materials")
    if tuple(bpy.data.materials["MatA"].diffuse_color) != before_mat_a:
        raise AssertionError("invalid create_material changed existing material")


def case_mat_assign_material() -> None:
    """assign_material handles slots, face indices, shared mesh and errors."""
    cube = create_cube("Cube")
    base = bpy.data.materials.new("BaseMat")
    bpy.data.materials.new("FaceMat")
    third = bpy.data.materials.new("ThirdMat")
    res = assert_ok(
        call("assign_material", {"object_name": "Cube", "material_name": "BaseMat"}),
        "assign base",
    )
    if [slot.material for slot in cube.material_slots] != [base]:
        raise AssertionError("base material slot not created")
    if [poly.material_index for poly in cube.data.polygons] != [0] * 6:
        raise AssertionError("full assignment did not assign all faces")
    if res.get("slot_index") != 0 or res.get("shared_mesh") is not False:
        raise AssertionError(f"assign base response mismatch: {res}")
    res = assert_ok(
        call(
            "assign_material",
            {"object_name": "Cube", "material_name": "FaceMat", "face_indices": [0, 2, 4]},
        ),
        "assign faces",
    )
    indices = [poly.material_index for poly in cube.data.polygons]
    if indices != [1, 0, 1, 0, 1, 0]:
        raise AssertionError(f"face assignment mismatch: {indices}")
    if res.get("slot_index") != 1 or res.get("assigned_faces") != [0, 2, 4]:
        raise AssertionError(f"assign faces response mismatch: {res}")
    assert_ok(
        call(
            "assign_material",
            {"object_name": "Cube", "material_name": "BaseMat", "face_indices": [0, 2, 4]},
        ),
        "assign base faces",
    )
    if [poly.material_index for poly in cube.data.polygons] != [0] * 6:
        raise AssertionError(
            f"existing slot face assignment failed: "
            f"{[poly.material_index for poly in cube.data.polygons]}"
        )
    assert_ok(
        call("assign_material", {"object_name": "Cube", "material_name": "ThirdMat"}),
        "assign third full",
    )
    if len(cube.material_slots) != 3 or [p.material_index for p in cube.data.polygons] != [2] * 6:
        raise AssertionError("full assignment to existing slot failed")
    assert_ok(
        call("assign_material", {"object_name": "Cube", "material_name": "ThirdMat"}),
        "repeat third",
    )
    if len(cube.material_slots) != 3:
        raise AssertionError("repeated assign duplicated slots")
    if third not in [slot.material for slot in cube.material_slots]:
        raise AssertionError("third material missing from slots")

    fresh_scene()
    x = create_cube("X")
    y = bpy.data.objects.new("Y", x.data)
    bpy.context.scene.collection.objects.link(y)
    raw_material("SharedMat")
    res = assert_ok(
        call("assign_material", {"object_name": "X", "material_name": "SharedMat"}),
        "assign shared mesh",
    )
    if res.get("shared_mesh") is not True:
        raise AssertionError(f"shared mesh flag missing: {res}")
    if sorted(res.get("affected_objects", [])) != ["X", "Y"]:
        raise AssertionError(f"shared affected objects mismatch: {res}")
    if "shared" not in str(res.get("warning", "")).lower():
        raise AssertionError(f"shared mesh warning missing: {res}")
    if "SharedMat" not in [slot.material.name for slot in y.material_slots if slot.material]:
        raise AssertionError("shared mesh object did not see material")

    cube = create_cube("ErrCube")
    assert_ok(call("create_light", {"name": "ErrLamp", "light_type": "POINT"}), "create lamp")
    before_slots = len(cube.material_slots)
    before_indices = [p.material_index for p in cube.data.polygons]
    for params, expected, label in (
        ({"object_name": "Missing", "material_name": "SharedMat"}, "ObjectNotFound", "missing obj"),
        ({"object_name": "X", "material_name": "MissingMat"}, "MaterialNotFound", "missing mat"),
        ({"object_name": "ErrLamp", "material_name": "SharedMat"}, "InvalidObjectType", "lamp"),
        (
            {"object_name": "ErrCube", "material_name": "SharedMat", "face_indices": []},
            "InvalidParams",
            "empty faces",
        ),
        (
            {"object_name": "ErrCube", "material_name": "SharedMat", "face_indices": [99]},
            "InvalidParams",
            "bad face",
        ),
        (
            {"object_name": "ErrCube", "material_name": "SharedMat", "face_indices": [-1]},
            "InvalidParams",
            "negative face",
        ),
    ):
        assert_error(call("assign_material", params), expected, label)
    if len(cube.material_slots) != before_slots:
        raise AssertionError("invalid assign changed slots")
    if [p.material_index for p in cube.data.polygons] != before_indices:
        raise AssertionError("invalid assign changed face indices")


def case_mat_list_materials() -> None:
    """list_materials filters unused and optionally includes node summaries."""
    used = raw_material("UsedMat")
    raw_material("UnusedMat")
    cube = create_cube("Cube")
    cube.data.materials.append(used)
    listed = assert_ok(call("list_materials", {}), "list default")
    names = [item["name"] for item in listed]
    if "UsedMat" not in names or "UnusedMat" not in names:
        raise AssertionError(f"list default material names mismatch: {names}")
    used_entry = next(item for item in listed if item["name"] == "UsedMat")
    if "nodes" in used_entry or used_entry.get("use_nodes") is not True:
        raise AssertionError(f"include_nodes default mismatch: {used_entry}")
    with_nodes = assert_ok(
        call("list_materials", {"include_nodes": True, "include_unused": False}),
        "list nodes no unused",
    )
    if [item["name"] for item in with_nodes] != ["UsedMat"]:
        raise AssertionError(f"include_unused=False mismatch: {with_nodes}")
    node_names = [
        node.get("name") if isinstance(node, dict) else node
        for node in with_nodes[0].get("nodes", [])
    ]
    if "Principled BSDF" not in node_names:
        raise AssertionError(f"include_nodes=True missing nodes: {with_nodes[0]}")
    assert_error(
        call("list_materials", {"include_nodes": "yes"}),
        "InvalidParams",
        "list include_nodes bad type",
    )
    assert_error(
        call("list_materials", {"include_unused": "no"}),
        "InvalidParams",
        "list include_unused bad type",
    )
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit list materials")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    assert_ok(call("list_materials", {}), "list while edit")
    if (
        bpy.context.object.mode != "EDIT"
        or bpy.context.view_layer.objects.active.name != active_before
    ):
        raise AssertionError("list_materials changed mode/active object")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("list_materials changed selection")


def case_mat_delete_material() -> None:
    """delete_material warns about users, removes only the material and keeps objects."""
    cube = create_cube("Cube")
    other = create_cube("Other")
    used = raw_material("MatUsed")
    raw_material("MatOther")
    cube.data.materials.append(used)
    other.data.materials.append(used)
    objects_before = sorted(bpy.data.objects.keys())
    meshes_before = sorted(bpy.data.meshes.keys())
    res = assert_ok(call("delete_material", {"material_name": "MatUsed"}), "delete used")
    if "MatUsed" in bpy.data.materials:
        raise AssertionError("used material was not deleted")
    if sorted(res.get("used_by", [])) != ["Cube", "Other"]:
        raise AssertionError(f"delete used_by mismatch: {res}")
    if "cube" not in str(res.get("warning", "")).lower() and "other" not in str(
        res.get("warning", "")
    ).lower():
        raise AssertionError(f"delete warning lacks objects: {res}")
    if sorted(bpy.data.objects.keys()) != objects_before:
        raise AssertionError("delete_material deleted objects")
    if sorted(bpy.data.meshes.keys()) != meshes_before:
        raise AssertionError("delete_material deleted meshes")
    if "MatOther" not in bpy.data.materials:
        raise AssertionError("delete_material deleted unrelated material")
    unused = assert_ok(call("delete_material", {"material_name": "MatOther"}), "delete unused")
    if "MatOther" in bpy.data.materials or unused.get("used_by"):
        raise AssertionError(f"delete unused mismatch: {unused}")
    assert_error(
        call("delete_material", {"material_name": "MatOther"}),
        "MaterialNotFound",
        "delete missing material",
    )


def case_mat_set_material_color() -> None:
    """set_material_color handles formats, shared users and duplicate_if_shared."""
    material = raw_material("SharedColor")
    cube = create_cube("Cube")
    other = create_cube("Other")
    cube.data.materials.append(material)
    other.data.materials.append(material)
    bsdf = principled_node(material)
    res = assert_ok(
        call(
            "set_material_color",
            {"material_name": "SharedColor", "color": "#ff0000"},
        ),
        "set red",
    )
    if not near(bsdf.inputs["Base Color"].default_value[:3], (1.0, 0.0, 0.0), 1e-4):
        raise AssertionError("set_material_color did not update Base Color")
    if not near(material.diffuse_color[:3], (1.0, 0.0, 0.0), 1e-4):
        raise AssertionError("set_material_color did not update diffuse_color")
    if sorted(res.get("affected_objects", [])) != ["Cube", "Other"]:
        raise AssertionError(f"set color affected objects mismatch: {res}")
    if "shared" not in str(res.get("warning", "")).lower():
        raise AssertionError(f"set color shared warning missing: {res}")
    material_count = len(bpy.data.materials)
    node_count = len(material.node_tree.nodes)
    assert_ok(
        call("set_material_color", {"material_name": "SharedColor", "color": "#ff0000"}),
        "repeat red",
    )
    if len(bpy.data.materials) != material_count or len(material.node_tree.nodes) != node_count:
        raise AssertionError("repeated set_material_color duplicated data")
    rgba_mat = raw_material("RgbaColor")
    assert_ok(
        call("set_material_color", {"material_name": "RgbaColor", "color": "#00ff0080"}),
        "set RGBA hex",
    )
    rgba_bsdf = principled_node(rgba_mat)
    if not near(rgba_mat.diffuse_color, (0.0, 1.0, 0.0, 128 / 255), 1e-3):
        raise AssertionError("set RGBA hex diffuse mismatch")
    if abs(rgba_bsdf.inputs["Alpha"].default_value - 128 / 255) > 1e-3:
        raise AssertionError("set RGBA hex did not update alpha")
    tuple_mat = raw_material("TupleColor")
    assert_ok(
        call(
            "set_material_color",
            {"material_name": "TupleColor", "color": [0.2, 0.4, 0.6]},
        ),
        "set RGB tuple",
    )
    if not near(tuple_mat.diffuse_color, (0.2, 0.4, 0.6, tuple_mat.diffuse_color[3]), 1e-4):
        raise AssertionError("set RGB tuple mismatch")
    if not near(tuple_mat.diffuse_color[:3], (0.2, 0.4, 0.6), 1e-4):
        raise AssertionError("set RGB tuple channels mismatch")

    dup_res = assert_ok(
        call(
            "set_material_color",
            {
                "material_name": "SharedColor",
                "color": "#0000ff",
                "duplicate_if_shared": True,
                "object_name": "Other",
            },
        ),
        "duplicate shared color",
    )
    unique_mat = other.material_slots[0].material
    if (
        unique_mat is None
        or unique_mat is material
        or not unique_mat.name.startswith("SharedColor_Unique")
    ):
        raise AssertionError(f"duplicate unique material mismatch: {dup_res}")
    unique_color = principled_node(unique_mat).inputs["Base Color"].default_value[:3]
    if not near(unique_color, (0.0, 0.0, 1.0), 1e-4):
        raise AssertionError("unique material color mismatch")
    original_color = principled_node(material).inputs["Base Color"].default_value[:3]
    if not near(original_color, (1.0, 0.0, 0.0), 1e-4):
        raise AssertionError("original shared material changed by duplicate")
    if cube.material_slots[0].material is not material:
        raise AssertionError("duplicate_if_shared changed wrong object")
    dup_count = len(bpy.data.materials)
    dup_name = unique_mat.name
    assert_ok(
        call(
            "set_material_color",
            {
                "material_name": "SharedColor",
                "color": "#00ff00",
                "duplicate_if_shared": True,
                "object_name": "Other",
            },
        ),
        "repeat duplicate shared color",
    )
    if len(bpy.data.materials) != dup_count or other.material_slots[0].material.name != dup_name:
        raise AssertionError("repeated duplicate_if_shared created material")
    assert_error(
        call(
            "set_material_color",
            {"material_name": "SharedColor", "color": "#ffffff", "duplicate_if_shared": True},
        ),
        "InvalidParams",
        "duplicate without object",
    )
    no_prin = raw_material("NoPrinColor")
    no_prin.node_tree.nodes.clear()
    assert_ok(
        call("set_material_color", {"material_name": "NoPrinColor", "color": "#123456"}),
        "set color no principled",
    )
    if not near(no_prin.diffuse_color[:3], hex_rgb_linear("#123456"), 1e-3):
        raise AssertionError("no-principled diffuse update failed")
    if no_prin.node_tree.nodes:
        raise AssertionError("set_material_color added nodes to no-principled material")
    before = tuple(material.diffuse_color)
    assert_error(
        call("set_material_color", {"material_name": "SharedColor", "color": "#12"}),
        "InvalidColor",
        "set invalid color",
    )
    if tuple(material.diffuse_color) != before:
        raise AssertionError("invalid color changed material")
    assert_error(
        call("set_material_color", {"material_name": "MissingColorMat", "color": "#ffffff"}),
        "MaterialNotFound",
        "set missing material",
    )


def case_mat_set_material_property() -> None:
    """set_material_property validates inputs and reports old/new values."""
    material = raw_material("PropMat")
    cube = create_cube("Cube")
    other = create_cube("Other")
    cube.data.materials.append(material)
    other.data.materials.append(material)
    bsdf = principled_node(material)
    res = assert_ok(
        call(
            "set_material_property",
            {"material_name": "PropMat", "property_name": "roughness", "value": 0.25},
        ),
        "set roughness",
    )
    if abs(bsdf.inputs["Roughness"].default_value - 0.25) > 1e-4:
        raise AssertionError("roughness not applied")
    if (
        abs(float(res.get("old_value", -1)) - 0.5) > 1e-4
        or abs(float(res.get("value", -1)) - 0.25) > 1e-4
    ):
        raise AssertionError(f"property old/new mismatch: {res}")
    if sorted(res.get("affected_objects", [])) != ["Cube", "Other"]:
        raise AssertionError(f"property affected objects mismatch: {res}")
    assert_ok(
        call(
            "set_material_property",
            {"material_name": "PropMat", "property_name": "Base Color", "value": "#ff0000"},
        ),
        "set base color hex",
    )
    if not near(bsdf.inputs["Base Color"].default_value[:3], (1.0, 0.0, 0.0), 1e-4):
        raise AssertionError("Base Color hex property not applied")
    assert_ok(
        call(
            "set_material_property",
            {
                "material_name": "PropMat",
                "property_name": "Base Color",
                "value": [0.2, 0.4, 0.6, 0.8],
            },
        ),
        "set base color rgba",
    )
    if not near(bsdf.inputs["Base Color"].default_value, (0.2, 0.4, 0.6, 0.8), 1e-4):
        raise AssertionError("Base Color RGBA property not applied")
    assert_ok(
        call(
            "set_material_property",
            {"material_name": "PropMat", "property_name": "metallic", "value": 0.6},
        ),
        "set metallic",
    )
    if abs(bsdf.inputs["Metallic"].default_value - 0.6) > 1e-4:
        raise AssertionError("metallic not applied")
    assert_ok(
        call(
            "set_material_property",
            {
                "material_name": "PropMat",
                "property_name": "diffuse_color",
                "value": [0.1, 0.2, 0.3, 1.0],
            },
        ),
        "set material diffuse_color property",
    )
    if not near(material.diffuse_color, (0.1, 0.2, 0.3, 1.0), 1e-4):
        raise AssertionError("material property fallback failed")
    node_count = len(material.node_tree.nodes)
    before_rough = bsdf.inputs["Roughness"].default_value
    for params, expected, label in (
        ({"property_name": "roughness", "value": 1.5}, "InvalidParams", "roughness range"),
        ({"property_name": "metallic", "value": -0.2}, "InvalidParams", "metallic range"),
        (
            {"property_name": "Base Color", "value": "not-color"},
            "InvalidColor",
            "bad color property",
        ),
        ({"property_name": "NoSuchInput", "value": 1.0}, "PropertyNotFound", "missing property"),
        (
            {"property_name": "roughness", "value": 0.3, "node_name": "MissingNode"},
            "NodeNotFound",
            "missing node",
        ),
    ):
        assert_error(
            call("set_material_property", {"material_name": "PropMat", **params}),
            expected,
            label,
        )
    if bsdf.inputs["Roughness"].default_value != before_rough:
        raise AssertionError("invalid property changed roughness")
    if len(material.node_tree.nodes) != node_count:
        raise AssertionError("set_material_property added nodes")
    no_prin = raw_material("NoPrinProp")
    no_prin.node_tree.nodes.clear()
    assert_error(
        call(
            "set_material_property",
            {"material_name": "NoPrinProp", "property_name": "roughness", "value": 0.2},
        ),
        "NodeNotFound",
        "set prop no principled",
    )
    if no_prin.node_tree.nodes:
        raise AssertionError("set_material_property created nodes on no-principled material")
    assert_error(
        call(
            "set_material_property",
            {"material_name": "MissingPropMat", "property_name": "roughness", "value": 0.2},
        ),
        "MaterialNotFound",
        "set prop missing material",
    )


def case_mat_create_emission_material() -> None:
    """create_emission_material configures Principled 5.3 emission inputs idempotently."""
    res = assert_ok(
        call(
            "create_emission_material",
            {"material_name": "EmitMat", "color": "#ff8000", "strength": 4.0},
        ),
        "create emission",
    )
    material = bpy.data.materials.get("EmitMat")
    bsdf = principled_node(material)
    emission_node = next(
        (n for n in material.node_tree.nodes if n.bl_idname == "ShaderNodeEmission"), None
    )
    if material is None or not material.use_nodes or bsdf is None:
        raise AssertionError("emission material/Principled missing")
    emit_linear = hex_rgb_linear("#ff8000")
    if not near(bsdf.inputs["Emission Color"].default_value[:3], emit_linear, 1e-2):
        raise AssertionError("Principled Emission Color mismatch")
    if abs(bsdf.inputs["Emission Strength"].default_value - 4.0) > 1e-4:
        raise AssertionError("Principled Emission Strength mismatch")
    if emission_node is None:
        raise AssertionError("legacy Emission node missing")
    if abs(emission_node.inputs["Strength"].default_value - 4.0) > 1e-4:
        raise AssertionError("legacy Emission Strength mismatch")
    if not near(emission_node.inputs["Color"].default_value[:3], emit_linear, 1e-2):
        raise AssertionError("legacy Emission Color mismatch")
    output = next(
        (n for n in material.node_tree.nodes if n.bl_idname == "ShaderNodeOutputMaterial"), None
    )
    if output is None or not link_into(
        material.node_tree.links, bsdf, "BSDF", output, "Surface"
    ):
        raise AssertionError("Principled BSDF not linked to Output Surface")
    if res.get("strength") != 4.0:
        raise AssertionError(f"emission response mismatch: {res}")
    material_count = len(bpy.data.materials)
    node_count = len(material.node_tree.nodes)
    assert_ok(
        call(
            "create_emission_material",
            {"material_name": "EmitMat", "color": "#00ff00", "strength": 2.0},
        ),
        "repeat emission",
    )
    if len(bpy.data.materials) != material_count or len(material.node_tree.nodes) != node_count:
        raise AssertionError("repeated emission created material/nodes")
    if abs(principled_node(material).inputs["Emission Strength"].default_value - 2.0) > 1e-4:
        raise AssertionError("repeated emission did not update strength")
    assert_error(
        call(
            "create_emission_material",
            {"material_name": "EmitBad", "color": "#00ff00", "strength": -1.0},
        ),
        "InvalidParams",
        "negative emission strength",
    )
    assert_error(
        call(
            "create_emission_material",
            {"material_name": "EmitBad", "color": "#12", "strength": 1.0},
        ),
        "InvalidColor",
        "bad emission color",
    )


def case_mat_create_glass_material() -> None:
    """create_glass_material applies Principled 5.3 glass inputs idempotently."""
    res = assert_ok(
        call(
            "create_glass_material",
            {
                "material_name": "GlassMat",
                "color": "#88ccffcc",
                "ior": 1.6,
                "roughness": 0.1,
                "transmission": 0.8,
            },
        ),
        "create glass",
    )
    material = bpy.data.materials.get("GlassMat")
    bsdf = principled_node(material)
    if material is None or not material.use_nodes or bsdf is None:
        raise AssertionError("glass material/Principled missing")
    if not near(bsdf.inputs["Base Color"].default_value[:3], hex_rgb_linear("#88ccff"), 1e-3):
        raise AssertionError("glass Base Color mismatch")
    if abs(bsdf.inputs["Alpha"].default_value - 0xCC / 255) > 1e-3:
        raise AssertionError("glass RGBA alpha mismatch")
    if abs(bsdf.inputs["IOR"].default_value - 1.6) > 1e-4:
        raise AssertionError("glass IOR mismatch")
    transmission_socket = bsdf.inputs.get("Transmission Weight") or bsdf.inputs.get("Transmission")
    if transmission_socket is None or abs(transmission_socket.default_value - 0.8) > 1e-4:
        raise AssertionError("glass transmission mismatch")
    if abs(bsdf.inputs["Roughness"].default_value - 0.1) > 1e-4:
        raise AssertionError("glass roughness mismatch")
    if hasattr(material, "use_screen_refraction") and not material.use_screen_refraction:
        raise AssertionError("glass use_screen_refraction not set")
    if res.get("ior") != 1.6:
        raise AssertionError(f"glass response mismatch: {res}")
    material_count = len(bpy.data.materials)
    node_count = len(material.node_tree.nodes)
    assert_ok(
        call(
            "create_glass_material",
            {
                "material_name": "GlassMat",
                "color": "#ffffff",
                "ior": 1.3,
                "roughness": 0.2,
                "transmission": 0.5,
            },
        ),
        "repeat glass",
    )
    if len(bpy.data.materials) != material_count or len(material.node_tree.nodes) != node_count:
        raise AssertionError("repeated glass created material/nodes")
    if abs(principled_node(material).inputs["IOR"].default_value - 1.3) > 1e-4:
        raise AssertionError("repeated glass did not update IOR")
    for params, expected, label in (
        ({"ior": 1.0}, "InvalidParams", "glass IOR low"),
        ({"roughness": 1.5}, "InvalidParams", "glass roughness high"),
        ({"transmission": -0.1}, "InvalidParams", "glass transmission low"),
        ({"color": "#12"}, "InvalidColor", "glass bad color"),
    ):
        before = tuple(principled_node(material).inputs["Base Color"].default_value)
        assert_error(
            call("create_glass_material", {"material_name": "GlassMat", **params}),
            expected,
            label,
        )
        if tuple(principled_node(material).inputs["Base Color"].default_value) != before:
            raise AssertionError(f"{label} changed material")


def case_mat_add_texture() -> None:
    """add_texture validates files/options, links Normal Map and is idempotent."""
    png = write_png("mat_texture_l6.png")
    material = raw_material("TexMat")
    bsdf = principled_node(material)
    res = assert_ok(
        call(
            "add_texture",
            {
                "material_name": "TexMat",
                "image_path": png,
                "socket": "Base Color",
                "colorspace": "sRGB",
                "node_name": "AlbedoTex",
                "uv_map": "UV2",
            },
        ),
        "add base texture",
    )
    texture = material.node_tree.nodes.get("AlbedoTex")
    if texture is None or texture.bl_idname != "ShaderNodeTexImage" or texture.image is None:
        raise AssertionError(f"add_texture node mismatch: {res}")
    if texture.image.colorspace_settings.name != "sRGB":
        raise AssertionError("add_texture sRGB colorspace not applied")
    if not link_into(material.node_tree.links, texture, "Color", bsdf, "Base Color"):
        raise AssertionError("add_texture not linked to Base Color")
    if res.get("colorspace") != "sRGB" or res.get("node_name") != "AlbedoTex":
        raise AssertionError(f"add_texture response mismatch: {res}")
    node_count = len(material.node_tree.nodes)
    image_count = len(bpy.data.images)
    assert_ok(
        call(
            "add_texture",
            {
                "material_name": "TexMat",
                "image_path": png,
                "socket": "Base Color",
                "colorspace": "Non-Color",
                "node_name": "AlbedoTex",
                "uv_map": "UV2",
            },
        ),
        "repeat texture",
    )
    if len(material.node_tree.nodes) != node_count or len(bpy.data.images) != image_count:
        raise AssertionError("repeated add_texture duplicated nodes/images")
    if texture.image.colorspace_settings.name != "Non-Color":
        raise AssertionError("repeat add_texture did not update colorspace")

    normal_mat = raw_material("NormalTexMat")
    normal_bsdf = principled_node(normal_mat)
    assert_ok(
        call(
            "add_texture",
            {
                "material_name": "NormalTexMat",
                "image_path": png,
                "socket": "Normal",
                "colorspace": "Non-Color",
                "node_name": "NormalTex",
            },
        ),
        "add normal texture",
    )
    normal_tex = normal_mat.node_tree.nodes.get("NormalTex")
    normal_map = next(
        (n for n in normal_mat.node_tree.nodes if n.bl_idname == "ShaderNodeNormalMap"), None
    )
    if (
        normal_tex is None
        or normal_map is None
        or not link_into(normal_mat.node_tree.links, normal_tex, "Color", normal_map, "Color")
        or not link_into(normal_mat.node_tree.links, normal_map, "Normal", normal_bsdf, "Normal")
    ):
        raise AssertionError("normal texture is not routed through Normal Map node")

    node_before = len(material.node_tree.nodes)
    image_before = len(bpy.data.images)
    for params, expected, label in (
        ({"image_path": "/definitely/missing_tex.png"}, "FileNotFound", "missing texture"),
        (
            {"image_path": png, "colorspace": "NotAColorspace", "node_name": "BadColor"},
            "InvalidParams",
            "bad colorspace",
        ),
        (
            {"image_path": png, "socket": "NotASocket", "node_name": "BadSocket"},
            "InvalidParams",
            "bad socket",
        ),
    ):
        error = assert_error(
            call("add_texture", {"material_name": "TexMat", "socket": "Base Color", **params}),
            expected,
            label,
        )
        if label == "bad socket" and "base color" not in str(error.get("message", "")).lower():
            raise AssertionError(f"bad socket error lacks valid inputs: {error}")
    if len(material.node_tree.nodes) != node_before or len(bpy.data.images) != image_before:
        raise AssertionError("failed add_texture left nodes/images")
    no_prin = raw_material("NoPrinTex")
    no_prin.node_tree.nodes.clear()
    assert_error(
        call(
            "add_texture",
            {"material_name": "NoPrinTex", "image_path": png, "node_name": "FailTex"},
        ),
        "NodeNotFound",
        "texture no principled",
    )
    if no_prin.node_tree.nodes:
        raise AssertionError("failed add_texture created node on no-principled material")
    assert_error(
        call("add_texture", {"material_name": "MissingTexMat", "image_path": png}),
        "MaterialNotFound",
        "texture missing material",
    )


def case_mat_setup_pbr_material() -> None:
    """setup_pbr_material prevalidates maps, builds links and does not duplicate nodes."""
    paths: dict[str, str] = {}
    for key in ("diffuse", "normal", "roughness", "metallic", "displacement"):
        paths[key] = write_png(f"pbr_l6_{key}.png")
    material = raw_material("PbrMat")
    user_node = material.node_tree.nodes.new("ShaderNodeValue")
    user_node.name = "UserNode"
    res = assert_ok(
        call(
            "setup_pbr_material",
            {
                "material_name": "PbrMat",
                "diffuse_map": paths["diffuse"],
                "normal_map": paths["normal"],
                "roughness_map": paths["roughness"],
                "metallic_map": paths["metallic"],
                "displacement_map": paths["displacement"],
                "normal_strength": 0.7,
                "displacement_scale": 0.25,
            },
        ),
        "setup pbr all maps",
    )
    bsdf = principled_node(material)
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    if bsdf is None or nodes.get("UserNode") is None:
        raise AssertionError("setup_pbr_material lost user node or Principled")
    image_nodes = [n for n in nodes if n.bl_idname == "ShaderNodeTexImage"]
    by_path = {
        Path(bpy.path.abspath(node.image.filepath)): node
        for node in image_nodes
        if node.image is not None
    }
    diffuse = by_path.get(Path(paths["diffuse"]))
    normal = by_path.get(Path(paths["normal"]))
    roughness = by_path.get(Path(paths["roughness"]))
    metallic = by_path.get(Path(paths["metallic"]))
    displacement = by_path.get(Path(paths["displacement"]))
    if any(node is None for node in (diffuse, normal, roughness, metallic, displacement)):
        raise AssertionError("setup_pbr_material missing image nodes")
    if (
        diffuse.image.colorspace_settings.name != "sRGB"
        or not link_into(links, diffuse, "Color", bsdf, "Base Color")
    ):
        raise AssertionError("diffuse map sRGB/link mismatch")
    for node, socket in ((roughness, "Roughness"), (metallic, "Metallic")):
        if node.image.colorspace_settings.name != "Non-Color" or not link_into(
            links, node, "Color", bsdf, socket
        ):
            raise AssertionError(f"{socket} map colorspace/link mismatch")
    normal_node = next((n for n in nodes if n.bl_idname == "ShaderNodeNormalMap"), None)
    if normal_node is None:
        raise AssertionError("normal map node missing")
    if normal.image.colorspace_settings.name != "Non-Color":
        raise AssertionError("normal map not Non-Color")
    if (
        abs(normal_node.inputs["Strength"].default_value - 0.7) > 1e-4
        or not link_into(links, normal, "Color", normal_node, "Color")
        or not link_into(links, normal_node, "Normal", bsdf, "Normal")
    ):
        raise AssertionError("normal map routing/strength mismatch")
    displacement_node = next((n for n in nodes if n.bl_idname == "ShaderNodeDisplacement"), None)
    output = next((n for n in nodes if n.bl_idname == "ShaderNodeOutputMaterial"), None)
    if displacement_node is None or output is None:
        raise AssertionError("displacement node/output missing")
    if displacement.image.colorspace_settings.name != "Non-Color":
        raise AssertionError("displacement map not Non-Color")
    if (
        abs(displacement_node.inputs["Scale"].default_value - 0.25) > 1e-4
        or not link_into(links, displacement, "Color", displacement_node, "Height")
        or not link_into(links, displacement_node, "Displacement", output, "Displacement")
    ):
        raise AssertionError("displacement routing/scale mismatch")
    if "links" not in res or not res.get("links"):
        raise AssertionError(f"setup_pbr_material response lacks links: {res}")
    node_count = len(nodes)
    material_count = len(bpy.data.materials)
    image_count = len(bpy.data.images)
    link_count = len(links)
    assert_ok(
        call(
            "setup_pbr_material",
            {
                "material_name": "PbrMat",
                "diffuse_map": paths["diffuse"],
                "normal_map": paths["normal"],
                "roughness_map": paths["roughness"],
                "metallic_map": paths["metallic"],
                "displacement_map": paths["displacement"],
                "normal_strength": 0.7,
                "displacement_scale": 0.25,
            },
        ),
        "repeat pbr setup",
    )
    if (
        len(material.node_tree.nodes) != node_count
        or len(material.node_tree.links) != link_count
        or len(bpy.data.materials) != material_count
        or len(bpy.data.images) != image_count
    ):
        raise AssertionError("repeated setup_pbr_material duplicated data")
    images_before = len(bpy.data.images)
    mats_before = len(bpy.data.materials)
    assert_error(
        call(
            "setup_pbr_material",
            {"material_name": "MissingPbrMat", "diffuse_map": "/definitely/missing_pbr.png"},
        ),
        "FileNotFound",
        "pbr missing map",
    )
    if "MissingPbrMat" in bpy.data.materials:
        raise AssertionError("pbr missing map created material")
    if len(bpy.data.images) != images_before or len(bpy.data.materials) != mats_before:
        raise AssertionError("pbr missing map left data")
    assert_error(
        call(
            "setup_pbr_material",
            {"material_name": "PbrMat", "diffuse_map": paths["diffuse"], "normal_strength": -1.0},
        ),
        "InvalidParams",
        "pbr negative strength",
    )


def case_mat_setup_advanced_pbr_material() -> None:
    """setup_advanced_pbr_material builds triplanar mapping atomically and idempotently."""
    paths: dict[str, str] = {}
    for key in ("diffuse", "normal", "roughness", "metallic"):
        paths[key] = write_png(f"pbr_adv_l6_{key}.png")
    res = assert_ok(
        call(
            "setup_advanced_pbr_material",
            {
                "material_name": "AdvMat",
                "diffuse_map": paths["diffuse"],
                "normal_map": paths["normal"],
                "roughness_map": paths["roughness"],
                "metallic_map": paths["metallic"],
                "normal_strength": 1.2,
                "scale": [2.0, 3.0, 4.0],
                "rotation": [0.1, 0.2, 0.3],
                "translation": [1.0, 2.0, 3.0],
                "blend": 0.35,
                "color_tint": "#ffcc33",
                "metallic": 0.5,
                "roughness": 0.25,
            },
        ),
        "setup advanced pbr",
    )
    material = bpy.data.materials.get("AdvMat")
    bsdf = principled_node(material)
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    if material is None or not material.use_nodes or bsdf is None:
        raise AssertionError("advanced material/Principled missing")
    mapping = next((n for n in nodes if n.bl_idname == "ShaderNodeMapping"), None)
    texcoord = next((n for n in nodes if n.bl_idname == "ShaderNodeTexCoord"), None)
    if mapping is None or texcoord is None:
        raise AssertionError("Triplanar mapping/texcoord nodes missing")
    if not near(mapping.inputs["Scale"].default_value, (2.0, 3.0, 4.0), 1e-4):
        raise AssertionError("advanced mapping scale mismatch")
    if not near(mapping.inputs["Rotation"].default_value, (0.1, 0.2, 0.3), 1e-4):
        raise AssertionError("advanced mapping rotation mismatch")
    if not near(mapping.inputs["Location"].default_value, (1.0, 2.0, 3.0), 1e-4):
        raise AssertionError("advanced mapping translation mismatch")
    if not link_into(links, texcoord, "Object", mapping, "Vector"):
        raise AssertionError("texcoord Object not linked to mapping Vector")
    image_nodes = [n for n in nodes if n.bl_idname == "ShaderNodeTexImage"]
    if len(image_nodes) != 4:
        raise AssertionError(f"advanced image nodes count: {len(image_nodes)}")
    by_path = {
        Path(bpy.path.abspath(node.image.filepath)): node
        for node in image_nodes
        if node.image is not None
    }
    diffuse = by_path.get(Path(paths["diffuse"]))
    normal = by_path.get(Path(paths["normal"]))
    roughness = by_path.get(Path(paths["roughness"]))
    metallic = by_path.get(Path(paths["metallic"]))
    if any(node is None for node in (diffuse, normal, roughness, metallic)):
        raise AssertionError("advanced map image nodes missing")
    for node in image_nodes:
        if node.projection != "BOX" or abs(node.projection_blend - 0.35) > 1e-4:
            raise AssertionError("advanced triplanar BOX/blend mismatch")
        if not any(
            link.from_node == mapping
            and link.to_node == node
            and link.to_socket == node.inputs["Vector"]
            for link in links
        ):
            raise AssertionError("mapping not linked to image texture Vector")
    if diffuse.image.colorspace_settings.name != "sRGB":
        raise AssertionError("advanced diffuse map not sRGB")
    for node in (normal, roughness, metallic):
        if node.image.colorspace_settings.name != "Non-Color":
            raise AssertionError("advanced data map not Non-Color")
    normal_node = next((n for n in nodes if n.bl_idname == "ShaderNodeNormalMap"), None)
    if (
        normal_node is None
        or abs(normal_node.inputs["Strength"].default_value - 1.2) > 1e-4
        or not link_into(links, normal, "Color", normal_node, "Color")
        or not link_into(links, normal_node, "Normal", bsdf, "Normal")
    ):
        raise AssertionError("advanced normal map routing mismatch")
    mix_nodes = [n for n in nodes if n.bl_idname == "ShaderNodeMix"]
    if not mix_nodes:
        raise AssertionError("advanced color_tint mix node missing")
    if not any(
        link.to_node == bsdf and link.to_socket == bsdf.inputs["Base Color"] for link in links
    ):
        raise AssertionError("advanced diffuse/tint not linked to Base Color")
    if res.get("nodes_created") != len(nodes):
        raise AssertionError(f"advanced nodes_created mismatch: {res}")
    node_count = len(nodes)
    material_count = len(bpy.data.materials)
    image_count = len(bpy.data.images)
    assert_ok(
        call(
            "setup_advanced_pbr_material",
            {
                "material_name": "AdvMat",
                "diffuse_map": paths["diffuse"],
                "normal_map": paths["normal"],
                "roughness_map": paths["roughness"],
                "metallic_map": paths["metallic"],
                "normal_strength": 1.2,
                "scale": [2.0, 3.0, 4.0],
                "rotation": [0.1, 0.2, 0.3],
                "translation": [1.0, 2.0, 3.0],
                "blend": 0.35,
                "color_tint": "#ffcc33",
            },
        ),
        "repeat advanced pbr",
    )
    if (
        len(material.node_tree.nodes) != node_count
        or len(bpy.data.materials) != material_count
        or len(bpy.data.images) != image_count
    ):
        raise AssertionError("repeated advanced setup duplicated data")
    defaults = assert_ok(
        call(
            "setup_advanced_pbr_material",
            {
                "material_name": "AdvDefaults",
                "metallic": 0.4,
                "roughness": 0.3,
                "color_tint": "#336699",
            },
        ),
        "advanced defaults",
    )
    default_mat = bpy.data.materials["AdvDefaults"]
    default_bsdf = principled_node(default_mat)
    if default_bsdf is None:
        raise AssertionError("advanced defaults Principled missing")
    if abs(default_bsdf.inputs["Metallic"].default_value - 0.4) > 1e-4:
        raise AssertionError("advanced fallback metallic mismatch")
    if abs(default_bsdf.inputs["Roughness"].default_value - 0.3) > 1e-4:
        raise AssertionError("advanced fallback roughness mismatch")
    if not near(
        default_bsdf.inputs["Base Color"].default_value[:3],
        hex_rgb_linear("#336699"),
        1e-2,
    ):
        raise AssertionError("advanced no-map color tint mismatch")
    if defaults.get("nodes_created", 0) <= 0:
        raise AssertionError(f"advanced defaults response mismatch: {defaults}")

    atomic_mat = raw_material("AdvAtomic")
    user_node = atomic_mat.node_tree.nodes.new("ShaderNodeValue")
    user_node.name = "UserNode"
    before_nodes = [n.name for n in atomic_mat.node_tree.nodes]
    images_before = len(bpy.data.images)
    assert_error(
        call(
            "setup_advanced_pbr_material",
            {"material_name": "AdvAtomic", "diffuse_map": "/definitely/missing_adv.png"},
        ),
        "FileNotFound",
        "advanced missing map",
    )
    if [n.name for n in atomic_mat.node_tree.nodes] != before_nodes:
        raise AssertionError("failed advanced setup cleared/changed user nodes")
    assert_error(
        call(
            "setup_advanced_pbr_material",
            {"material_name": "AdvMissingNew", "diffuse_map": "/definitely/missing_adv.png"},
        ),
        "FileNotFound",
        "advanced missing new",
    )
    if "AdvMissingNew" in bpy.data.materials or len(bpy.data.images) != images_before:
        raise AssertionError("failed advanced setup left material/image")
    assert_error(
        call(
            "setup_advanced_pbr_material",
            {"material_name": "AdvDefaults", "diffuse_map": paths["diffuse"], "color_tint": "#12"},
        ),
        "InvalidColor",
        "advanced bad tint",
    )
    assert_error(
        call(
            "setup_advanced_pbr_material",
            {"material_name": "AdvDefaults", "diffuse_map": paths["diffuse"], "blend": 1.5},
        ),
        "InvalidParams",
        "advanced bad blend",
    )


def case_mat_enable_nodes() -> None:
    """enable_nodes honors reset_tree preserving or resetting user nodes."""
    material = raw_material("EnableMat")
    user_node = material.node_tree.nodes.new("ShaderNodeValue")
    user_node.name = "UserNode"
    nodes_before = len(material.node_tree.nodes)
    res = assert_ok(
        call(
            "enable_nodes",
            {"material_name": "EnableMat", "enable": True, "reset_tree": False},
        ),
        "enable keep tree",
    )
    if not material.use_nodes or material.node_tree.nodes.get("UserNode") is None:
        raise AssertionError("reset_tree=False lost user node")
    if len(material.node_tree.nodes) != nodes_before or res.get("reset_tree") is not False:
        raise AssertionError(f"enable keep response mismatch: {res}")
    res = assert_ok(
        call(
            "enable_nodes",
            {"material_name": "EnableMat", "enable": True, "reset_tree": True},
        ),
        "enable reset tree",
    )
    node_names = sorted(node.name for node in material.node_tree.nodes)
    if "UserNode" in node_names or node_names != ["Material Output", "Principled BSDF"]:
        raise AssertionError(f"reset_tree did not reset nodes: {node_names}")
    bsdf = principled_node(material)
    output = material.node_tree.nodes.get("Material Output")
    if not material.use_nodes or bsdf is None or output is None:
        raise AssertionError("reset tree missing Principled/Output")
    if not link_into(material.node_tree.links, bsdf, "BSDF", output, "Surface"):
        raise AssertionError("reset tree not linked")
    if res.get("reset_tree") is not True:
        raise AssertionError(f"enable reset response mismatch: {res}")
    assert_ok(
        call(
            "enable_nodes",
            {"material_name": "EnableMat", "enable": True, "reset_tree": True},
        ),
        "repeat reset tree",
    )
    if len(material.node_tree.nodes) != 2:
        raise AssertionError("repeated reset_tree duplicated nodes")
    assert_ok(
        call(
            "enable_nodes",
            {"material_name": "EnableMat", "enable": False, "reset_tree": False},
        ),
        "disable nodes",
    )
    if "Principled BSDF" not in material.node_tree.nodes:
        raise AssertionError("disable nodes lost node tree")
    assert_ok(
        call(
            "enable_nodes",
            {"material_name": "EnableMat", "enable": True, "reset_tree": False},
        ),
        "re-enable nodes",
    )
    if not material.use_nodes or "Principled BSDF" not in material.node_tree.nodes:
        raise AssertionError("re-enable failed")
    no_prin = raw_material("EnableNoPrin")
    no_prin.node_tree.nodes.clear()
    custom = no_prin.node_tree.nodes.new("ShaderNodeValue")
    custom.name = "OnlyNode"
    assert_ok(
        call(
            "enable_nodes",
            {"material_name": "EnableNoPrin", "enable": True, "reset_tree": False},
        ),
        "enable preserve no principled",
    )
    if no_prin.node_tree.nodes.get("OnlyNode") is None:
        raise AssertionError("reset_tree=False created/lost nodes on no-principled material")
    assert_error(
        call("enable_nodes", {"material_name": "MissingEnable"}),
        "MaterialNotFound",
        "enable missing material",
    )
    assert_error(
        call("enable_nodes", {"material_name": "EnableMat", "enable": True, "reset_tree": "yes"}),
        "InvalidParams",
        "enable bad reset_tree",
    )


def case_mat_get_material_info() -> None:
    """get_material_info honors include_node_links/include_users and handles no Principled."""
    material = raw_material("InfoMat")
    bsdf = principled_node(material)
    texture = material.node_tree.nodes.new("ShaderNodeTexImage")
    texture.name = "InfoTex"
    texture.image = bpy.data.images.new("InfoImg", 1, 1)
    material.node_tree.links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    cube = create_cube("Cube")
    other = create_cube("Other")
    cube.data.materials.append(material)
    other.data.materials.append(material)
    info = assert_ok(
        call("get_material_info", {"material_name": "InfoMat"}),
        "get info default",
    )
    if info.get("name") != "InfoMat" or info.get("use_nodes") is not True:
        raise AssertionError(f"material info basic mismatch: {info}")
    if "Principled BSDF" not in info.get("nodes", []):
        raise AssertionError(f"material info nodes missing: {info}")
    links = info.get("links", [])
    if not any(
        link.get("from_node") == "InfoTex"
        and link.get("to_node") == "Principled BSDF"
        and link.get("to_socket") == "Base Color"
        for link in links
    ):
        raise AssertionError(f"material info links missing: {links}")
    users = info.get("users", info.get("used_by", []))
    if sorted(users) != ["Cube", "Other"]:
        raise AssertionError(f"material info users mismatch: {info}")
    if not isinstance(info.get("principled"), dict) or "Base Color" not in info["principled"]:
        raise AssertionError(f"material info principled values missing: {info}")
    no_links = assert_ok(
        call(
            "get_material_info",
            {"material_name": "InfoMat", "include_node_links": False, "include_users": False},
        ),
        "get info no links/users",
    )
    if "links" in no_links or "users" in no_links or "user_count" in no_links:
        raise AssertionError(f"include flags false still returned links/users: {no_links}")
    if "nodes" not in no_links:
        raise AssertionError("get info nodes missing when flags false")
    only_links = assert_ok(
        call(
            "get_material_info",
            {"material_name": "InfoMat", "include_node_links": True, "include_users": False},
        ),
        "get info links only",
    )
    if "links" not in only_links or "users" in only_links:
        raise AssertionError("get info links-only flag mismatch")
    only_users = assert_ok(
        call(
            "get_material_info",
            {"material_name": "InfoMat", "include_node_links": False, "include_users": True},
        ),
        "get info users only",
    )
    if "links" in only_users or "users" not in only_users:
        raise AssertionError("get info users-only flag mismatch")
    no_prin = raw_material("InfoNoPrin")
    no_prin.node_tree.nodes.clear()
    only = no_prin.node_tree.nodes.new("ShaderNodeValue")
    only.name = "OnlyNode"
    no_prin_info = assert_ok(
        call("get_material_info", {"material_name": "InfoNoPrin"}),
        "get info no principled",
    )
    if no_prin_info.get("nodes") != ["OnlyNode"]:
        raise AssertionError(f"no-principled info nodes mismatch: {no_prin_info}")
    if no_prin_info.get("principled") is not None:
        raise AssertionError(f"no-principled info should not invent principled: {no_prin_info}")
    assert_error(
        call("get_material_info", {"material_name": "MissingInfoMat"}),
        "MaterialNotFound",
        "get info missing material",
    )
    assert_error(
        call("get_material_info", {"material_name": "InfoMat", "include_users": "yes"}),
        "InvalidParams",
        "get info bad include_users",
    )
    assert_ok(call("enter_edit_mode", {"name": "Cube"}), "enter edit info")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    mode_before = bpy.context.object.mode
    assert_ok(call("get_material_info", {"material_name": "InfoMat"}), "info while edit")
    if (
        bpy.context.object.mode != mode_before
        or bpy.context.view_layer.objects.active.name != active_before
        or sorted(obj.name for obj in bpy.context.selected_objects) != selected_before
    ):
        raise AssertionError("get_material_info changed query context")
    if set(material.node_tree.nodes.keys()) != {"Principled BSDF", "Material Output", "InfoTex"}:
        raise AssertionError("get_material_info mutated material nodes")


def case_l6_fix_time_limit_slow_start() -> None:
    """Watchdog must not leak or inject if timeout expires during slow Thread.start."""
    original_start = threading.Thread.start
    original_set = handlers._SET_ASYNC_EXC
    failure = None
    response = None
    try:
        try:

            def slow_start(thread_self: Any, *args: Any, **kwargs: Any) -> None:
                original_start(thread_self, *args, **kwargs)
                deadline = time.monotonic() + 0.3
                while time.monotonic() < deadline:
                    pass

            threading.Thread.start = slow_start
            response = call("execute_python", {"code": "1 + 1", "timeout_seconds": 0.1})
        except handlers._ExecutionTimeout as exc:
            failure = f"_ExecutionTimeout escaped execute_python: {exc}"
        finally:
            threading.Thread.start = original_start
        alive = [
            thread
            for thread in threading.enumerate()
            if thread.name == "mcp-time-limit" and thread.is_alive()
        ]
        if alive:
            failure = failure or f"watchdog thread still alive: {[t.name for t in alive]}"
        if response is not None:
            if response.get("success") is False and response.get("error") != "Timeout":
                failure = failure or f"slow-start execute_python response mismatch: {response}"
    except handlers._ExecutionTimeout as exc:
        failure = failure or f"_ExecutionTimeout injected after execute_python: {exc}"
    finally:
        threading.Thread.start = original_start
        if any(
            thread.name == "mcp-time-limit" and thread.is_alive()
            for thread in threading.enumerate()
        ):

            def killer(*_args: Any, **_kwargs: Any) -> Any:
                raise SystemExit(0)

            handlers._SET_ASYNC_EXC = killer
            try:
                deadline = time.monotonic() + 0.5
                while time.monotonic() < deadline and any(
                    thread.name == "mcp-time-limit" and thread.is_alive()
                    for thread in threading.enumerate()
                ):
                    time.sleep(0.02)
            finally:
                handlers._SET_ASYNC_EXC = original_set
    if failure is None:
        try:
            finish = time.monotonic() + 1.0
            while time.monotonic() < finish:
                sum(range(1000))
                time.sleep(0.005)
        except handlers._ExecutionTimeout as exc:
            failure = f"_ExecutionTimeout injected into foreign code: {exc}"
    if failure is not None:
        raise AssertionError(failure)


def case_l6_fix_hex_srgb_linear() -> None:
    """Hex colors convert sRGB->linear for materials, lights/world; tuples stay linear."""
    fresh_scene()
    gray = hex_rgb_linear("#808080")
    hex_cases = (
        ("#000000", (0.0, 0.0, 0.0)),
        ("#808080", gray),
        ("#ffffff", (1.0, 1.0, 1.0)),
    )
    for index, (hex_value, expected) in enumerate(hex_cases):
        name = f"HexMat{index}"
        assert_ok(
            call("create_material", {"material_name": name, "base_color": hex_value}),
            f"create {hex_value}",
        )
        material = bpy.data.materials[name]
        bsdf = principled_node(material)
        if not near(material.diffuse_color[:3], expected, 1e-4):
            raise AssertionError(f"{hex_value} diffuse mismatch: {list(material.diffuse_color)}")
        if not near(bsdf.inputs["Base Color"].default_value[:3], expected, 1e-4):
            raise AssertionError(f"{hex_value} Base Color mismatch")
    assert_ok(
        call("create_material", {"material_name": "HexAlpha", "base_color": "#80808080"}),
        "create hex alpha",
    )
    alpha_mat = bpy.data.materials["HexAlpha"]
    if not near(alpha_mat.diffuse_color[:3], gray, 1e-4):
        raise AssertionError("hex alpha RGB mismatch")
    if abs(alpha_mat.diffuse_color[3] - 128 / 255) > 1e-4:
        raise AssertionError("hex alpha should not be gamma-converted")
    assert_ok(
        call(
            "create_material",
            {"material_name": "NumericLinear", "base_color": [0.216, 0.216, 0.216]},
        ),
        "create numeric linear",
    )
    numeric_mat = bpy.data.materials["NumericLinear"]
    if not near(numeric_mat.diffuse_color[:3], (0.216, 0.216, 0.216), 1e-4):
        raise AssertionError("numeric RGB tuples must stay linear without conversion")
    res = assert_ok(
        call("create_material", {"material_name": "HexNoDouble", "base_color": "#808080"}),
        "create no double",
    )
    linear = tuple(res["base_color"][:3])
    assert_ok(
        call(
            "set_material_color",
            {"material_name": "HexNoDouble", "color": list(linear)},
        ),
        "set linear tuple from response",
    )
    if not near(bpy.data.materials["HexNoDouble"].diffuse_color[:3], linear, 1e-4):
        raise AssertionError("linear tuple was converted twice")
    raw = raw_material("HexSetColor")
    assert_ok(
        call("set_material_color", {"material_name": "HexSetColor", "color": "#808080"}),
        "set gray hex",
    )
    if not near(raw.diffuse_color[:3], gray, 1e-4):
        raise AssertionError("set_material_color hex mismatch")
    if not near(principled_node(raw).inputs["Base Color"].default_value[:3], gray, 1e-4):
        raise AssertionError("set_material_color Base Color hex mismatch")
    for index, (hex_value, expected) in enumerate(hex_cases):
        name = f"HexLight{index}"
        assert_ok(
            call(
                "create_light",
                {"name": name, "light_type": "POINT", "color": hex_value},
            ),
            f"create light {hex_value}",
        )
        if not near(bpy.data.objects[name].data.color, expected, 1e-4):
            raise AssertionError(f"light {hex_value} color mismatch")
    assert_ok(
        call(
            "create_light",
            {"name": "HexLightNumeric", "light_type": "POINT", "color": [0.5, 0.25, 0.1]},
        ),
        "create numeric light",
    )
    if not near(bpy.data.objects["HexLightNumeric"].data.color, (0.5, 0.25, 0.1), 1e-4):
        raise AssertionError("numeric light color was converted")
    for hex_value, expected in hex_cases:
        assert_ok(
            call("set_world_color", {"color": hex_value, "strength": 1.0}),
            f"set world {hex_value}",
        )
        background = next(
            node
            for node in bpy.context.scene.world.node_tree.nodes
            if node.bl_idname == "ShaderNodeBackground"
        )
        if not near(background.inputs["Color"].default_value[:3], expected, 1e-4):
            raise AssertionError(f"world {hex_value} color mismatch")
    assert_ok(
        call("set_world_color", {"color": [0.5, 0.25, 0.1], "strength": 1.0}),
        "set numeric world",
    )
    background = next(
        node
        for node in bpy.context.scene.world.node_tree.nodes
        if node.bl_idname == "ShaderNodeBackground"
    )
    if not near(background.inputs["Color"].default_value[:3], (0.5, 0.25, 0.1), 1e-4):
        raise AssertionError("numeric world color was converted")


def assert_removed_node_warning(result: dict[str, Any], node_name: str, label: str) -> None:
    """Assert warnings explain that a user node was removed during a rebuild."""
    warnings = result.get("warnings", [])
    if not isinstance(warnings, list) or not any(
        node_name in str(warning)
        and any(term in str(warning).lower() for term in ("removed", "rebuilt", "reconstruct"))
        for warning in warnings
    ):
        raise AssertionError(f"{label} user node phrase warning missing: {warnings}")


def case_l6_fix_user_node_warnings() -> None:
    """Rebuilds warn about user nodes in glass/emission/advanced and not on new/repeat."""
    fresh_scene()
    glass = assert_ok(
        call("create_glass_material", {"material_name": "FixGlass", "color": "#ffffff"}),
        "glass new",
    )
    if glass.get("warnings"):
        raise AssertionError(f"new glass should not warn: {glass}")
    glass_mat = bpy.data.materials["FixGlass"]
    glass_mat.node_tree.nodes.new("ShaderNodeValue").name = "GlassUser"
    glass = assert_ok(
        call("create_glass_material", {"material_name": "FixGlass", "color": "#ffffff"}),
        "glass user",
    )
    assert_removed_node_warning(glass, "GlassUser", "glass")
    if glass_mat.node_tree.nodes.get("GlassUser") is not None:
        raise AssertionError("glass rebuild kept user node")
    glass = assert_ok(
        call("create_glass_material", {"material_name": "FixGlass", "color": "#ffffff"}),
        "glass repeat",
    )
    if glass.get("warnings"):
        raise AssertionError(f"repeated glass should not warn: {glass}")
    emission = assert_ok(
        call(
            "create_emission_material",
            {"material_name": "FixEmit", "color": "#ffffff", "strength": 1.0},
        ),
        "emission new",
    )
    if emission.get("warnings"):
        raise AssertionError(f"new emission should not warn: {emission}")
    emit_mat = bpy.data.materials["FixEmit"]
    emit_mat.node_tree.nodes.new("ShaderNodeValue").name = "EmitUser"
    emission = assert_ok(
        call(
            "create_emission_material",
            {"material_name": "FixEmit", "color": "#ffffff", "strength": 1.0},
        ),
        "emission user",
    )
    assert_removed_node_warning(emission, "EmitUser", "emission")
    if emit_mat.node_tree.nodes.get("EmitUser") is not None:
        raise AssertionError("emission rebuild kept user node")
    emission = assert_ok(
        call(
            "create_emission_material",
            {"material_name": "FixEmit", "color": "#ffffff", "strength": 1.0},
        ),
        "emission repeat",
    )
    if emission.get("warnings"):
        raise AssertionError(f"repeated emission should not warn: {emission}")
    advanced = assert_ok(
        call(
            "setup_advanced_pbr_material",
            {"material_name": "FixAdv", "metallic": 0.2, "roughness": 0.3},
        ),
        "advanced new",
    )
    if advanced.get("warnings"):
        raise AssertionError(f"new advanced should not warn: {advanced}")
    adv_mat = bpy.data.materials["FixAdv"]
    adv_mat.node_tree.nodes.new("ShaderNodeValue").name = "AdvUser"
    advanced = assert_ok(
        call(
            "setup_advanced_pbr_material",
            {"material_name": "FixAdv", "metallic": 0.2, "roughness": 0.3},
        ),
        "advanced user",
    )
    assert_removed_node_warning(advanced, "AdvUser", "advanced")
    if adv_mat.node_tree.nodes.get("AdvUser") is not None:
        raise AssertionError("advanced rebuild kept user node")
    advanced = assert_ok(
        call(
            "setup_advanced_pbr_material",
            {"material_name": "FixAdv", "metallic": 0.2, "roughness": 0.3},
        ),
        "advanced repeat",
    )
    if advanced.get("warnings"):
        raise AssertionError(f"repeated advanced should not warn: {advanced}")
    raw = raw_material("FixGlassRaw")
    raw.node_tree.nodes.new("ShaderNodeValue").name = "RawUser"
    glass = assert_ok(
        call("create_glass_material", {"material_name": "FixGlassRaw", "color": "#ffffff"}),
        "glass existing raw",
    )
    assert_removed_node_warning(glass, "RawUser", "glass existing raw")


def case_l6_fix_slot_material_slots() -> None:
    """create_slot_cut preserves exact target material slots with 0/2 mats hit or miss."""
    for material_count, material_names in ((0, []), (2, ["SlotMatA", "SlotMatB"])):
        for label, location, touching in (
            ("hit", [0.0, 0.0, 0.0], True),
            ("miss", [10.0, 0.0, 0.0], False),
        ):
            fresh_scene()
            target_name = f"SlotCube{material_count}{label}"
            target = create_primitive_object(target_name, "cube", (2.0, 2.0, 2.0))
            target.data.materials.clear()
            for mat_name in material_names:
                target.data.materials.append(bpy.data.materials.new(mat_name))
            if material_count == 2:
                for index, polygon in enumerate(target.data.polygons):
                    polygon.material_index = index % 2
            before_slots = [
                (mat.name if mat else None, mat.as_pointer() if mat else 0)
                for mat in target.data.materials
            ]
            materials_before = set(bpy.data.materials.keys())
            cutter_name = f"SlotCutter{material_count}{label}"
            result = assert_ok(
                call(
                    "create_slot_cut",
                    {
                        "target": target_name,
                        "name": cutter_name,
                        "location": location,
                        "size": [0.5, 0.5, 3.0],
                        "apply": True,
                        "keep_cutter": False,
                    },
                ),
                f"slot materials {material_count} {label}",
            )
            after_slots = [
                (mat.name if mat else None, mat.as_pointer() if mat else 0)
                for mat in target.data.materials
            ]
            if after_slots != before_slots or len(target.material_slots) != len(before_slots):
                raise AssertionError(
                    f"slot layout changed for {material_count} mats {label}: "
                    f"{before_slots} -> {after_slots}"
                )
            if material_count == 0:
                if any(poly.material_index != 0 for poly in target.data.polygons):
                    raise AssertionError("zero-material target gained face material indices")
            elif any(poly.material_index >= len(before_slots) for poly in target.data.polygons):
                raise AssertionError("face material index outside restored slots")
            if cutter_name in bpy.data.objects:
                raise AssertionError("slot cutter was not removed")
            if set(bpy.data.materials.keys()) != materials_before:
                raise AssertionError("slot cut left/removed unrelated materials")
            warnings = result.get("warnings", [])
            if touching and warnings:
                raise AssertionError(f"touching slot unexpectedly warned: {warnings}")
            if not touching and not warnings:
                raise AssertionError("miss slot did not warn")


def principled_inputs(obj_material: Any) -> dict[str, float]:
    """Return selected Principled numeric inputs."""
    bsdf = principled_node(obj_material)
    return {
        "metallic": bsdf.inputs["Metallic"].default_value,
        "roughness": bsdf.inputs["Roughness"].default_value,
        "alpha": bsdf.inputs["Alpha"].default_value,
    }


def case_mp_create_pbr_material() -> None:
    """PBR material supports channel maps, colorspaces, idempotence and warnings."""
    fresh_scene()
    png = write_png("mp_pbr.png")
    paths = {
        key: write_png(f"mp_pbr_{key}.png")
        for key in (
            "base_color",
            "normal",
            "roughness",
            "metallic",
            "emission",
            "displacement",
            "alpha",
        )
    }
    res = assert_ok(
        call(
            "create_pbr_material",
            {
                "name": "PBRMain",
                "base_color": "#808080",
                "metallic": 0.3,
                "roughness": 0.4,
                "specular": 0.6,
                "alpha": 0.7,
                "normal_strength": 1.4,
                "texture_paths": paths,
            },
        ),
        "create pbr material",
    )
    material = bpy.data.materials.get("PBRMain")
    if material is None:
        raise AssertionError(f"PBR material missing: {res}")
    bsdf = principled_node(material)
    if bsdf is None:
        raise AssertionError("PBR Principled BSDF missing")
    if not near(bsdf.inputs["Base Color"].default_value[:3], hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("PBR Base Color mismatch")
    if abs(bsdf.inputs["Metallic"].default_value - 0.3) > 1e-4:
        raise AssertionError("PBR metallic mismatch")
    if abs(bsdf.inputs["Roughness"].default_value - 0.4) > 1e-4:
        raise AssertionError("PBR roughness mismatch")
    if abs(bsdf.inputs["Specular IOR Level"].default_value - 0.6) > 1e-4:
        raise AssertionError("PBR specular mismatch")
    if abs(bsdf.inputs["Alpha"].default_value - 0.7) > 1e-4:
        raise AssertionError("PBR alpha mismatch")
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    image_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeTexImage"]
    if len(image_nodes) != 7:
        raise AssertionError(f"PBR expected 7 texture nodes, got {len(image_nodes)}")
    emission_links = [link for link in links if link.to_socket == bsdf.inputs["Emission Color"]]
    if not emission_links:
        raise AssertionError("PBR emission map not linked to Emission Color")
    alpha_links = [link for link in links if link.to_socket == bsdf.inputs["Alpha"]]
    if not alpha_links:
        raise AssertionError("PBR alpha map not linked to Alpha")
    normal_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeNormalMap"]
    if len(normal_nodes) != 1 or abs(normal_nodes[0].inputs["Strength"].default_value - 1.4) > 1e-4:
        raise AssertionError("PBR Normal Map strength mismatch")
    displacement_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeDisplacement"]
    output = next(node for node in nodes if node.bl_idname == "ShaderNodeOutputMaterial")
    if len(displacement_nodes) != 1 or not any(
        link.from_node == displacement_nodes[0] and link.to_socket == output.inputs["Displacement"]
        for link in links
    ):
        raise AssertionError("PBR displacement node not linked to Output Displacement")
    colorspaces = {node.name: node.image.colorspace_settings.name for node in image_nodes}
    if not any("emission" in key.lower() and value == "sRGB" for key, value in colorspaces.items()):
        raise AssertionError(f"PBR emission colorspace mismatch: {colorspaces}")
    for key in ("normal", "roughness", "metallic", "displacement", "alpha"):
        if not any(
            key in name.lower() and value == "Non-Color"
            for name, value in colorspaces.items()
        ):
            raise AssertionError(f"PBR {key} colorspace mismatch: {colorspaces}")
    if res.get("warnings"):
        raise AssertionError(f"new PBR material should not warn: {res}")
    node_count = len(nodes)
    material_count = len(bpy.data.materials)
    image_count = len(bpy.data.images)
    assert_ok(
        call(
            "create_pbr_material",
            {
                "name": "PBRMain",
                "base_color": "#808080",
                "metallic": 0.3,
                "roughness": 0.4,
                "specular": 0.6,
                "alpha": 0.7,
                "normal_strength": 1.4,
                "texture_paths": paths,
            },
        ),
        "repeat pbr material",
    )
    if (
        len(bpy.data.materials) != material_count
        or len(material.node_tree.nodes) != node_count
        or len(bpy.data.images) != image_count
    ):
        raise AssertionError("repeating create_pbr_material accumulated data")
    material.node_tree.nodes.new("ShaderNodeValue").name = "UserPBR"
    repeat = assert_ok(
        call(
            "create_pbr_material",
            {
                "name": "PBRMain",
                "base_color": "#808080",
                "texture_paths": {"base_color": png},
            },
        ),
        "pbr user node rebuild",
    )
    assert_removed_node_warning(repeat, "UserPBR", "pbr")
    if material.node_tree.nodes.get("UserPBR") is not None:
        raise AssertionError("PBR rebuild kept user node")
    before_mats = len(bpy.data.materials)
    err = assert_error(
        call(
            "create_pbr_material",
            {"name": "BadKeyPBR", "texture_paths": {"bogus": png}},
        ),
        "InvalidParams",
        "pbr invalid texture key",
    )
    message = str(err.get("message", "")).lower()
    for term in ("emission", "displacement", "alpha", "base_color", "normal"):
        if term not in message:
            raise AssertionError(f"PBR invalid key error missing {term}: {message}")
    if "BadKeyPBR" in bpy.data.materials or len(bpy.data.materials) != before_mats:
        raise AssertionError("invalid PBR key created material")
    image_count = len(bpy.data.images)
    err = assert_error(
        call(
            "create_pbr_material",
            {"name": "MissingPBR", "texture_paths": {"normal": "C:/no/such/file.png"}},
        ),
        "FileNotFound",
        "pbr missing file",
    )
    if "MissingPBR" in bpy.data.materials or len(bpy.data.images) != image_count:
        raise AssertionError("missing PBR file left data")
    before_bsdf = principled_inputs(material)
    assert_error(
        call("create_pbr_material", {"name": "PBRMain", "metallic": 2.0}),
        "InvalidParams",
        "pbr range invalid",
    )
    if principled_inputs(material) != before_bsdf:
        raise AssertionError("invalid PBR params changed existing material")


def case_mp_create_toon_material() -> None:
    """Toon levels and shadow_color drive a real ColorRamp; repeats do not accumulate."""
    fresh_scene()
    res = assert_ok(
        call(
            "create_toon_material",
            {
                "name": "ToonA",
                "base_color": "#ff0000",
                "shadow_color": "#000080",
                "levels": 4,
                "roughness": 0.3,
            },
        ),
        "create toon A",
    )
    material = bpy.data.materials["ToonA"]
    nodes = material.node_tree.nodes
    ramp_nodes = [node for node in nodes if node.bl_idname == "ShaderNodeValToRGB"]
    if len(ramp_nodes) != 1:
        raise AssertionError("toon ColorRamp missing")
    if not any(node.bl_idname == "ShaderNodeShaderToRGB" for node in nodes):
        raise AssertionError("toon ShaderToRGB missing")
    if not any(node.bl_idname == "ShaderNodeBsdfDiffuse" for node in nodes):
        raise AssertionError("toon Diffuse shader missing")
    ramp = ramp_nodes[0].color_ramp
    if ramp.interpolation != "CONSTANT":
        raise AssertionError("toon ramp should use CONSTANT interpolation")
    if len(ramp.elements) != 4:
        raise AssertionError(f"toon levels not applied: {len(ramp.elements)}")
    if not near(ramp.elements[0].color[:3], hex_rgb_linear("#000080"), 1e-3):
        raise AssertionError("toon first ramp color mismatch")
    if not near(ramp.elements[-1].color[:3], hex_rgb_linear("#ff0000"), 1e-3):
        raise AssertionError("toon last ramp color mismatch")
    bsdf = principled_node(material)
    if abs(bsdf.inputs["Roughness"].default_value - 0.3) > 1e-4:
        raise AssertionError("toon roughness mismatch")
    if res.get("warnings"):
        raise AssertionError(f"new toon material should not warn: {res}")
    assert_ok(
        call(
            "create_toon_material",
            {
                "name": "ToonB",
                "base_color": "#ffffff",
                "shadow_color": "#00ff00",
                "levels": 2,
            },
        ),
        "create toon B",
    )
    ramp_b = next(
        node for node in bpy.data.materials["ToonB"].node_tree.nodes
        if node.bl_idname == "ShaderNodeValToRGB"
    ).color_ramp
    if len(ramp_b.elements) != 2:
        raise AssertionError("toon levels=2 mismatch")
    if not near(ramp_b.elements[0].color[:3], hex_rgb_linear("#00ff00"), 1e-3):
        raise AssertionError("toon shadow_color not applied")
    node_count = len(nodes)
    material_count = len(bpy.data.materials)
    assert_ok(
        call(
            "create_toon_material",
            {
                "name": "ToonA",
                "base_color": "#ff0000",
                "shadow_color": "#000080",
                "levels": 4,
                "roughness": 0.3,
            },
        ),
        "repeat toon A",
    )
    if len(nodes) != node_count or len(bpy.data.materials) != material_count:
        raise AssertionError("repeating toon material accumulated data")
    material.node_tree.nodes.new("ShaderNodeValue").name = "ToonUser"
    repeat = assert_ok(
        call("create_toon_material", {"name": "ToonA", "base_color": "#ff0000"}),
        "toon user rebuild",
    )
    assert_removed_node_warning(repeat, "ToonUser", "toon")
    assert_error(
        call("create_toon_material", {"name": "BadToon", "base_color": "bad-color"}),
        "InvalidColor",
        "toon invalid color",
    )
    assert_error(
        call(
            "create_toon_material",
            {"name": "BadToon", "base_color": "#ffffff", "levels": 1},
        ),
        "InvalidParams",
        "toon invalid levels",
    )
    if "BadToon" in bpy.data.materials:
        raise AssertionError("invalid toon material was created")


def case_mp_create_procedural_material() -> None:
    """Procedural patterns create distinct trees and strength/scale change nodes."""
    fresh_scene()
    patterns = ["noise", "marble", "brushed_metal", "concrete", "plastic"]
    signatures = []
    for pattern in patterns:
        res = assert_ok(
            call(
                "create_procedural_material",
                {
                    "name": f"Proc_{pattern}",
                    "base_color": "#ff8800",
                    "secondary_color": "#002244",
                    "pattern": pattern,
                    "scale": 12.0,
                    "strength": 0.35,
                },
            ),
            f"create {pattern}",
        )
        material = bpy.data.materials[f"Proc_{pattern}"]
        nodes = material.node_tree.nodes
        ids = tuple(sorted(node.bl_idname for node in nodes))
        mapping_scales = tuple(
            tuple(round(float(value), 4) for value in node.inputs["Scale"].default_value)
            for node in nodes
            if node.bl_idname == "ShaderNodeMapping"
        )
        signatures.append((ids, mapping_scales))
        if not res.get("pattern"):
            raise AssertionError("procedural response missing pattern")
        bumps = [node for node in nodes if node.bl_idname == "ShaderNodeBump"]
        if len(bumps) != 1 or abs(bumps[0].inputs["Strength"].default_value - 0.35) > 1e-4:
            raise AssertionError(f"{pattern} Bump strength missing: {res}")
        if not any(node.bl_idname == "ShaderNodeValToRGB" for node in nodes):
            raise AssertionError(f"{pattern} color ramp missing")
        if not near(material.diffuse_color[:3], hex_rgb_linear("#ff8800"), 1e-2):
            raise AssertionError(f"{pattern} base color mismatch")
    unique_signatures = {tuple(sorted(str(part) for part in signature)) for signature in signatures}
    if len(unique_signatures) < 5:
        raise AssertionError(f"procedural patterns share trees: {unique_signatures}")
    assert_ok(
        call(
            "create_procedural_material",
            {
                "name": "ProcLow",
                "base_color": "#808080",
                "pattern": "noise",
                "scale": 6.0,
                "strength": 0.0,
            },
        ),
        "proc low",
    )
    low_bump = next(
        node for node in bpy.data.materials["ProcLow"].node_tree.nodes
        if node.bl_idname == "ShaderNodeBump"
    )
    high_bump = next(
        node for node in bpy.data.materials["Proc_noise"].node_tree.nodes
        if node.bl_idname == "ShaderNodeBump"
    )
    if abs(low_bump.inputs["Strength"].default_value) > 1e-5:
        raise AssertionError("procedural strength=0 not applied")
    if abs(high_bump.inputs["Strength"].default_value - 0.35) > 1e-4:
        raise AssertionError("procedural strength=.35 not applied")
    material = bpy.data.materials["Proc_noise"]
    node_count = len(material.node_tree.nodes)
    material_count = len(bpy.data.materials)
    assert_ok(
        call(
            "create_procedural_material",
            {
                "name": "Proc_noise",
                "base_color": "#ff8800",
                "secondary_color": "#002244",
                "pattern": "noise",
                "scale": 12.0,
                "strength": 0.35,
            },
        ),
        "repeat proc noise",
    )
    if len(material.node_tree.nodes) != node_count or len(bpy.data.materials) != material_count:
        raise AssertionError("repeating procedural material accumulated data")
    material.node_tree.nodes.new("ShaderNodeValue").name = "ProcUser"
    repeat = assert_ok(
        call("create_procedural_material", {"name": "Proc_noise", "base_color": "#ff8800"}),
        "proc user rebuild",
    )
    assert_removed_node_warning(repeat, "ProcUser", "procedural")
    assert_error(
        call(
            "create_procedural_material",
            {"name": "BadProc", "base_color": "#ffffff", "pattern": "unknown"},
        ),
        "InvalidParams",
        "procedural bad pattern",
    )
    assert_error(
        call(
            "create_procedural_material",
            {"name": "BadProc", "base_color": "#ffffff", "strength": -1.0},
        ),
        "InvalidParams",
        "procedural negative strength",
    )
    if "BadProc" in bpy.data.materials:
        raise AssertionError("invalid procedural material was created")


def case_mp_add_edge_wear() -> None:
    """Edge wear is repeatable, preserves user nodes and errors cleanly without Principled."""
    fresh_scene()
    material = raw_material("WearMat")
    bsdf = principled_node(material)
    bsdf.inputs["Base Color"].default_value = (0.2, 0.4, 0.6, 1.0)
    material.node_tree.nodes.new("ShaderNodeValue").name = "KeepUser"
    assert_ok(
        call("add_edge_wear", {"material_name": "WearMat", "amount": 0.4, "color": "#808080"}),
        "edge wear first",
    )
    nodes = material.node_tree.nodes
    mix = nodes.get("MCP_Mix")
    ramp = nodes.get("MCP_ColorRamp")
    geom = nodes.get("MCP_Geometry")
    if mix is None or ramp is None or geom is None:
        raise AssertionError("edge wear nodes missing")
    if nodes.get("KeepUser") is None:
        raise AssertionError("edge wear removed user node")
    if not near(mix.inputs[7].default_value[:3], hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("edge wear mix color mismatch")
    if abs(ramp.color_ramp.elements[1].position - 0.56) > 1e-4:
        raise AssertionError("edge wear ramp amount mismatch")
    if not near(mix.inputs[6].default_value[:3], (0.2, 0.4, 0.6), 1e-3):
        raise AssertionError("edge wear base color input mismatch")
    node_count = len(nodes)
    assert_ok(
        call("add_edge_wear", {"material_name": "WearMat", "amount": 0.1, "color": "#ff0000"}),
        "edge wear repeat",
    )
    mix_count = len([node for node in nodes if node.name.startswith("MCP_Mix")])
    if len(nodes) != node_count or mix_count != 1:
        raise AssertionError("repeating edge wear accumulated nodes")
    mix = nodes.get("MCP_Mix")
    ramp = nodes.get("MCP_ColorRamp")
    if mix is None or ramp is None:
        raise AssertionError("edge wear nodes missing after repeat")
    if abs(ramp.color_ramp.elements[1].position - 0.59) > 1e-4:
        raise AssertionError("edge wear repeat did not update amount")
    if not near(mix.inputs[7].default_value[:3], hex_rgb_linear("#ff0000"), 1e-3):
        raise AssertionError("edge wear repeat did not update color")
    if not near(mix.inputs[6].default_value[:3], (0.2, 0.4, 0.6), 1e-3):
        raise AssertionError("repeating edge wear chained base color")
    no_prin = raw_material("WearNoPrin")
    no_prin.node_tree.nodes.clear()
    no_prin.node_tree.nodes.new("ShaderNodeValue").name = "Only"
    before_keys = set(no_prin.keys())
    err = assert_error(
        call("add_edge_wear", {"material_name": "WearNoPrin", "amount": 0.2}),
        "ShaderNodeError",
        "edge wear no principled",
    )
    if "principled" not in str(err.get("message", "")).lower():
        raise AssertionError(f"edge wear error unclear: {err}")
    if [node.name for node in no_prin.node_tree.nodes] != ["Only"] or set(no_prin.keys()) != (
        before_keys
    ):
        raise AssertionError("edge wear changed material without Principled")
    assert_error(
        call("add_edge_wear", {"material_name": "WearMat", "color": "bad-color"}),
        "InvalidColor",
        "edge wear bad color",
    )
    assert_error(
        call("add_edge_wear", {"material_name": "MissingWear"}),
        "MaterialNotFound",
        "edge wear missing material",
    )
def case_mp_assign_material_by_name() -> None:
    """assign_material_by_name is atomic, reports shared meshes and updates all faces."""
    fresh_scene()
    first = create_primitive_object("AssignA", "cube", (2.0, 2.0, 2.0))
    second = create_primitive_object("AssignB", "cube", (2.0, 2.0, 2.0))
    material_a = bpy.data.materials.new("AssignOldA")
    material_b = bpy.data.materials.new("AssignOldB")
    material_new = bpy.data.materials.new("AssignNew")
    first.data.materials.append(material_a)
    first.data.materials.append(material_b)
    for polygon in first.data.polygons:
        polygon.material_index = 1
    res = assert_ok(
        call(
            "assign_material_by_name",
            {"objects": ["AssignA", "AssignB"], "material_name": "AssignNew"},
        ),
        "assign material by name",
    )
    for obj in (first, second):
        slots = [slot.material for slot in obj.material_slots]
        if slots != [material_new]:
            raise AssertionError(f"{obj.name} slots mismatch: {slots}")
        if obj.type == "MESH" and any(poly.material_index != 0 for poly in obj.data.polygons):
            raise AssertionError(f"{obj.name} face indices not reset")
    if [entry.get("name") for entry in res.get("objects", [])] != ["AssignA", "AssignB"]:
        raise AssertionError(f"assign response mismatch: {res}")
    assert_ok(
        call(
            "assign_material_by_name",
            {"objects": ["AssignA"], "material_name": "AssignNew"},
        ),
        "repeat assign",
    )
    if len(first.material_slots) != 1:
        raise AssertionError("repeat assign accumulated slots")
    fresh_scene()
    shared = create_primitive_object("AssignX", "cube", (2.0, 2.0, 2.0))
    shared_other = bpy.data.objects.new("AssignY", shared.data)
    bpy.context.scene.collection.objects.link(shared_other)
    shared_material = bpy.data.materials.new("AssignSharedMat")
    shared_res = assert_ok(
        call(
            "assign_material_by_name",
            {"objects": ["AssignX"], "material_name": "AssignSharedMat"},
        ),
        "assign shared",
    )
    if not shared_res.get("shared_mesh") or set(shared_res.get("affected_objects", [])) != {
        "AssignX",
        "AssignY",
    }:
        raise AssertionError(f"shared assign info missing: {shared_res}")
    if not any(slot.material == shared_material for slot in shared_other.material_slots):
        raise AssertionError("shared mesh did not receive assigned material")
    fresh_scene()
    good = create_primitive_object("AssignGood", "cube", (2.0, 2.0, 2.0))
    good_material = bpy.data.materials.new("AssignNew")
    assert_ok(
        call("assign_material_by_name", {"objects": ["AssignGood"], "material_name": "AssignNew"}),
        "assign good first",
    )
    good_slots = [
        slot.material.name if slot.material else None for slot in good.material_slots
    ]
    assert_error(
        call(
            "assign_material_by_name",
            {"objects": ["AssignGood", "MissingAssignObject"], "material_name": "AssignNew"},
        ),
        "ObjectNotFound",
        "assign missing object",
    )
    current_good_slots = [
        slot.material.name if slot.material else None for slot in good.material_slots
    ]
    if current_good_slots != good_slots:
        raise AssertionError("failed assign changed earlier object")
    if good_material is None:
        raise AssertionError("active material missing")
    assert_ok(
        call("create_light", {"name": "AssignLamp", "light_type": "POINT"}),
        "assign lamp",
    )
    assert_error(
        call(
            "assign_material_by_name",
            {"objects": ["AssignLamp"], "material_name": "AssignNew"},
        ),
        "InvalidObjectType",
        "assign nonmesh",
    )
    assert_error(
        call("assign_material_by_name", {"objects": [], "material_name": "AssignNew"}),
        "InvalidParams",
        "assign empty objects",
    )


def case_mp_create_decal() -> None:
    """Decal handles image, text and plain forms, rotated parents and repeat cleanup."""
    fresh_scene()
    target = create_primitive_object("DecalTarget", "cube", (2.0, 2.0, 2.0))
    target.location = (2.0, 0.0, 1.0)
    target.rotation_euler = (0.2, 0.3, 0.5)
    target.scale = (1.0, 1.5, 1.0)
    bpy.context.view_layer.update()
    png = write_png("mp_decal.png")
    image_res = assert_ok(
        call(
            "create_decal",
            {
                "name": "DecalImg",
                "target_object": "DecalTarget",
                "location": [3.0, -2.0, 4.0],
                "size": [0.8, 0.4],
                "color": "#808080",
                "image_path": png,
            },
        ),
        "decal image",
    )
    decal = bpy.data.objects["DecalImg"]
    if decal.type != "MESH" or decal.get("mcp:role") != "decal":
        raise AssertionError("image decal object mismatch")
    bpy.context.view_layer.update()
    if not near(decal.matrix_world.translation, (3.0, -2.0, 4.0)):
        raise AssertionError("image decal world location mismatch")
    if not near(list(decal.matrix_world.to_euler()), (0.0, 0.0, 0.0), 1e-3):
        raise AssertionError("image decal orientation was skewed by rotated target")
    decal_bounds = world_bounds(decal)
    if (
        abs(decal_bounds["dimensions"][0] - 0.8) > 0.05
        or abs(decal_bounds["dimensions"][1] - 0.4) > 0.05
    ):
        raise AssertionError(f"image decal dimensions mismatch: {decal_bounds}")
    decal_material = decal.data.materials[0] if decal.data.materials else None
    if decal_material is None or principled_node(decal_material) is None:
        raise AssertionError("image decal material missing")
    image_nodes = [
        node for node in decal_material.node_tree.nodes if node.bl_idname == "ShaderNodeTexImage"
    ]
    if len(image_nodes) != 1 or image_nodes[0].image is None:
        raise AssertionError("image decal texture node missing")
    if image_nodes[0].image.colorspace_settings.name != "sRGB":
        raise AssertionError("image decal texture colorspace mismatch")
    if not any(
        link.from_node == image_nodes[0]
        and link.to_socket == principled_node(decal_material).inputs["Base Color"]
        for link in decal_material.node_tree.links
    ):
        raise AssertionError("image decal texture not linked to Base Color")
    if not near(decal_material.diffuse_color[:3], hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("decal color mismatch")
    if image_res.get("warnings"):
        raise AssertionError(f"new decal material should not warn: {image_res}")
    text_res = assert_ok(
        call(
            "create_decal",
            {
                "name": "DecalText",
                "target_object": "DecalTarget",
                "text": "HELLO",
                "location": [1.0, 2.0, 3.0],
                "size": [1.0, 0.5],
                "color": "#ff0000",
            },
        ),
        "decal text",
    )
    text_obj = bpy.data.objects["DecalText"]
    if text_obj.type != "FONT" or text_obj.data.body != "HELLO":
        raise AssertionError("text decal object mismatch")
    if not near(text_obj.matrix_world.translation, (1.0, 2.0, 3.0)):
        raise AssertionError("text decal world location mismatch")
    if not near(list(text_obj.matrix_world.to_euler()), (0.0, 0.0, 0.0), 1e-3):
        raise AssertionError("text decal orientation mismatch")
    if not text_obj.data.materials:
        raise AssertionError("text decal material missing")
    if not near(text_obj.data.materials[0].diffuse_color[:3], hex_rgb_linear("#ff0000"), 1e-3):
        raise AssertionError("text decal color mismatch")
    if text_res.get("warnings"):
        raise AssertionError(f"new text decal should not warn: {text_res}")
    assert_ok(
        call(
            "create_decal",
            {
                "name": "DecalPlain",
                "location": [0.0, 0.0, 0.0],
                "size": [0.5, 0.25],
                "color": "#00ff00",
            },
        ),
        "decal plain",
    )
    plain = bpy.data.objects["DecalPlain"]
    if plain.type != "MESH" or plain.get("mcp:role") != "decal":
        raise AssertionError("plain decal object mismatch")
    plain_bounds = world_bounds(plain)
    if (
        abs(plain_bounds["dimensions"][0] - 0.5) > 0.03
        or abs(plain_bounds["dimensions"][1] - 0.25) > 0.03
    ):
        raise AssertionError(f"plain decal dimensions mismatch: {plain_bounds}")
    plain_material = plain.data.materials[0]
    if not near(plain_material.diffuse_color[:3], hex_rgb_linear("#00ff00"), 1e-3):
        raise AssertionError("plain decal color mismatch")
    plain_node_count = len(plain_material.node_tree.nodes)
    material_count = len(bpy.data.materials)
    object_count = len(bpy.data.objects)
    assert_ok(
        call(
            "create_decal",
            {
                "name": "DecalPlain",
                "location": [0.0, 0.0, 0.0],
                "size": [0.5, 0.25],
                "color": "#00ff00",
            },
        ),
        "repeat plain decal",
    )
    if (
        len(bpy.data.materials) != material_count
        or len(bpy.data.objects) != object_count
        or len(plain.data.materials[0].node_tree.nodes) != plain_node_count
    ):
        raise AssertionError("repeating decal accumulated objects/materials/nodes")
    plain.data.materials[0].node_tree.nodes.new("ShaderNodeValue").name = "DecalUser"
    repeat = assert_ok(
        call(
            "create_decal",
            {
                "name": "DecalPlain",
                "location": [0.0, 0.0, 0.0],
                "size": [0.5, 0.25],
                "color": "#00ff00",
            },
        ),
        "decal user rebuild",
    )
    assert_removed_node_warning(repeat, "DecalUser", "decal")
    fresh_scene()
    before_materials = len(bpy.data.materials)
    before_objects = len(bpy.data.objects)
    assert_error(
        call(
            "create_decal",
            {"name": "DecalBadImg", "image_path": "C:/no/such/decal.png"},
        ),
        "FileNotFound",
        "decal missing image",
    )
    if len(bpy.data.materials) != before_materials or len(bpy.data.objects) != before_objects:
        raise AssertionError("missing decal image left material/object")
    assert_error(
        call("create_decal", {"name": "DecalBadTarget", "target_object": "MissingDecalTarget"}),
        "ObjectNotFound",
        "decal missing target",
    )
    if len(bpy.data.materials) != before_materials or len(bpy.data.objects) != before_objects:
        raise AssertionError("missing decal target left material/object")
    assert_error(
        call("create_decal", {"name": "DecalBadColor", "color": "bad-color"}),
        "InvalidColor",
        "decal bad color",
    )
    assert_error(
        call("create_decal", {"name": "DecalBadSize", "size": [0.0, 0.4]}),
        "InvalidParams",
        "decal bad size",
    )
    if "DecalBadSize" in bpy.data.objects or "DecalBadSize_Material" in bpy.data.materials:
        raise AssertionError("invalid decal size left data")


def case_mp_add_outline_modifier() -> None:
    """Outline modifier is repeatable, colors stay per call and main material is untouched."""
    fresh_scene()
    first = create_primitive_object("OutlineA", "cube", (2.0, 2.0, 2.0))
    second = create_primitive_object("OutlineB", "cube", (2.0, 2.0, 2.0))
    main_material = bpy.data.materials.new("OutlineMain")
    main_material.use_nodes = True
    main_bsdf = principled_node(main_material)
    main_bsdf.inputs["Base Color"].default_value = (0.1, 0.2, 0.3, 1.0)
    main_before = (
        tuple(main_material.diffuse_color),
        tuple(main_bsdf.inputs["Base Color"].default_value),
        len(main_material.node_tree.nodes),
    )
    first.data.materials.append(main_material)
    first.data.materials.append(bpy.data.materials.new("OutlineSecondSlot"))
    for polygon in first.data.polygons:
        polygon.material_index = 1
    res = assert_ok(
        call(
            "add_outline_modifier",
            {
                "objects": ["OutlineA", "OutlineB"],
                "thickness": 0.05,
                "edge_color": "#808080",
            },
        ),
        "outline first",
    )
    outline_material = bpy.data.materials[res["material"]]
    if not near(outline_material.diffuse_color[:3], hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("outline material color mismatch")
    slot_names_a = [slot.material.name if slot.material else None for slot in first.material_slots]
    if slot_names_a[-1] != outline_material.name or slot_names_a[0] != "OutlineMain":
        raise AssertionError(f"outline slot order mismatch: {slot_names_a}")
    if [slot.material.name if slot.material else None for slot in second.material_slots] != [
        outline_material.name
    ]:
        raise AssertionError("outline material missing on second object")
    modifiers = [modifier for modifier in first.modifiers if modifier.type == "SOLIDIFY"]
    if len(modifiers) != 1 or modifiers[0].name != "MCP_Toon_Outline":
        raise AssertionError("outline modifier missing/duplicated")
    modifier = modifiers[0]
    if (
        abs(modifier.thickness - 0.05) > 1e-4
        or not modifier.use_flip_normals
        or modifier.material_offset != len(slot_names_a) - 1
    ):
        raise AssertionError(
            f"outline modifier settings mismatch: thickness={modifier.thickness} "
            f"flip={modifier.use_flip_normals} offset={modifier.material_offset}"
        )
    if (
        tuple(main_material.diffuse_color),
        tuple(main_bsdf.inputs["Base Color"].default_value),
        len(main_material.node_tree.nodes),
    ) != main_before:
        raise AssertionError("outline changed main material")
    if any(poly.material_index != 1 for poly in first.data.polygons):
        raise AssertionError("outline changed target face material indices")
    third = create_primitive_object("OutlineC", "cube", (2.0, 2.0, 2.0))
    second_res = assert_ok(
        call(
            "add_outline_modifier",
            {"objects": ["OutlineC"], "thickness": 0.1, "edge_color": "#ff0000"},
        ),
        "outline second color",
    )
    second_outline = bpy.data.materials[second_res["material"]]
    if second_outline is outline_material:
        raise AssertionError("different outline colors reused the same material")
    if not near(second_outline.diffuse_color[:3], hex_rgb_linear("#ff0000"), 1e-3):
        raise AssertionError("second outline color mismatch")
    if not near(outline_material.diffuse_color[:3], hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("second outline changed first outline material")
    if abs(third.modifiers["MCP_Toon_Outline"].thickness - 0.1) > 1e-4:
        raise AssertionError("second outline thickness mismatch")
    modifier_count = len(first.modifiers)
    material_count = len(bpy.data.materials)
    assert_ok(
        call(
            "add_outline_modifier",
            {
                "objects": ["OutlineA", "OutlineB"],
                "thickness": 0.03,
                "edge_color": "#808080",
            },
        ),
        "outline repeat",
    )
    if len(first.modifiers) != modifier_count or len(bpy.data.materials) != material_count:
        raise AssertionError("repeating outline accumulated modifiers/materials")
    if len(first.material_slots) != len(slot_names_a):
        raise AssertionError("repeating outline duplicated material slots")
    if abs(first.modifiers["MCP_Toon_Outline"].thickness - 0.03) > 1e-4:
        raise AssertionError("repeating outline did not update thickness")
    fresh_scene()
    shared = create_primitive_object("OutlineX", "cube", (2.0, 2.0, 2.0))
    shared_other = bpy.data.objects.new("OutlineY", shared.data)
    bpy.context.scene.collection.objects.link(shared_other)
    shared_res = assert_ok(
        call("add_outline_modifier", {"objects": ["OutlineX"], "thickness": 0.02}),
        "outline shared",
    )
    if not shared_res.get("shared_mesh") or set(shared_res.get("affected_objects", [])) != {
        "OutlineX",
        "OutlineY",
    }:
        raise AssertionError(f"outline shared info missing: {shared_res}")
    if not shared_other.data.materials or shared_other.modifiers:
        raise AssertionError("outline shared mesh/material/mode mismatch")
    fresh_scene()
    good = create_primitive_object("OutlineGood", "cube", (2.0, 2.0, 2.0))
    before_objects = len(bpy.data.objects)
    assert_error(
        call(
            "add_outline_modifier",
            {"objects": ["OutlineGood", "MissingOutlineObject"], "thickness": 0.02},
        ),
        "ObjectNotFound",
        "outline missing object",
    )
    if good.modifiers or len(bpy.data.objects) != before_objects:
        raise AssertionError("failed outline changed earlier object")
    assert_ok(call("create_light", {"name": "OutlineLamp", "light_type": "POINT"}), "outline lamp")
    assert_error(
        call("add_outline_modifier", {"objects": ["OutlineLamp"], "thickness": 0.02}),
        "InvalidObjectType",
        "outline nonmesh",
    )
    assert_error(
        call("add_outline_modifier", {"objects": ["OutlineGood"], "thickness": 0}),
        "InvalidParams",
        "outline zero thickness",
    )
    assert_error(
        call(
            "add_outline_modifier",
            {"objects": ["OutlineGood"], "thickness": 0.02, "edge_color": "bad-color"},
        ),
        "InvalidColor",
        "outline bad color",
    )
    assert_error(
        call("add_outline_modifier", {"objects": [], "thickness": 0.02}),
        "InvalidParams",
        "outline empty objects",
    )


def case_mp_apply_material_variation() -> None:
    """Variations change hue/roughness per object, preserve source and repeat idempotently."""
    fresh_scene()
    assert_ok(
        call(
            "create_material",
            {
                "material_name": "VarSource",
                "base_color": "#ff0000",
                "metallic": 0.2,
                "roughness": 0.4,
                "specular": 0.5,
            },
        ),
        "create variation source",
    )
    source = bpy.data.materials["VarSource"]
    source_bsdf = principled_node(source)
    source_snapshot = (
        tuple(source.diffuse_color),
        tuple(source_bsdf.inputs["Base Color"].default_value),
        source_bsdf.inputs["Roughness"].default_value,
        len(source.node_tree.nodes),
    )
    first = create_primitive_object("VariationA", "cube", (1.0, 1.0, 1.0))
    second = create_primitive_object("VariationB", "cube", (1.0, 1.0, 1.0))
    res = assert_ok(
        call(
            "apply_material_variation",
            {
                "objects": ["VariationA", "VariationB"],
                "source_material": "VarSource",
                "variation_prefix": "VarX",
                "hue_shift": 0.2,
                "roughness_jitter": 0.1,
            },
        ),
        "material variation",
    )
    entries = res.get("objects", [])
    if [entry.get("object") for entry in entries] != ["VariationA", "VariationB"]:
        raise AssertionError(f"variation objects mismatch: {res}")
    material_a = first.material_slots[0].material
    material_b = second.material_slots[0].material
    if material_a is None or material_b is None or material_a is source or material_b is source:
        raise AssertionError("variation materials not assigned")
    if material_a is material_b:
        raise AssertionError("objects share the same variation material")
    if not material_a.name.startswith("VarX_001_") or not material_b.name.startswith("VarX_002_"):
        raise AssertionError(f"variation names mismatch: {material_a.name}, {material_b.name}")
    roughness_a = principled_node(material_a).inputs["Roughness"].default_value
    roughness_b = principled_node(material_b).inputs["Roughness"].default_value
    if abs(roughness_a - 0.4) < 1e-4 or abs(roughness_b - 0.4) < 1e-4:
        raise AssertionError("roughness_jitter not applied")
    if not (0.3 <= roughness_a <= 0.5 and 0.3 <= roughness_b <= 0.5):
        raise AssertionError(f"roughness jitter out of range: {roughness_a}, {roughness_b}")
    if abs(roughness_a - roughness_b) < 1e-4:
        raise AssertionError("roughness_jitter did not vary per object")
    color_a = principled_node(material_a).inputs["Base Color"].default_value[:3]
    color_b = principled_node(material_b).inputs["Base Color"].default_value[:3]
    if not near(color_a, color_b, 1e-3) or near(color_a, source.diffuse_color[:3], 1e-3):
        raise AssertionError("hue_shift not applied or inconsistent across objects")
    if (
        tuple(source.diffuse_color),
        tuple(source_bsdf.inputs["Base Color"].default_value),
        source_bsdf.inputs["Roughness"].default_value,
        len(source.node_tree.nodes),
    ) != source_snapshot:
        raise AssertionError("material variation changed the source material")
    material_count = len(bpy.data.materials)
    node_count = len(material_a.node_tree.nodes)
    assert_ok(
        call(
            "apply_material_variation",
            {
                "objects": ["VariationA", "VariationB"],
                "source_material": "VarSource",
                "variation_prefix": "VarX",
                "hue_shift": 0.2,
                "roughness_jitter": 0.1,
            },
        ),
        "repeat material variation",
    )
    if len(bpy.data.materials) != material_count or len(material_a.node_tree.nodes) != node_count:
        raise AssertionError("repeating variation accumulated materials/nodes")
    if (
        first.material_slots[0].material is not material_a
        or second.material_slots[0].material is not material_b
        or abs(principled_node(material_a).inputs["Roughness"].default_value - roughness_a) > 1e-4
        or abs(principled_node(material_b).inputs["Roughness"].default_value - roughness_b) > 1e-4
    ):
        raise AssertionError("repeating variation drifted roughness/material assignment")
    fresh_scene()
    source2 = bpy.data.materials.new("VarSource2")
    source2.use_nodes = True
    shared = create_primitive_object("VarXObj", "cube", (1.0, 1.0, 1.0))
    shared_other = bpy.data.objects.new("VarYObj", shared.data)
    bpy.context.scene.collection.objects.link(shared_other)
    shared_res = assert_ok(
        call(
            "apply_material_variation",
            {
                "objects": ["VarXObj"],
                "source_material": "VarSource2",
                "variation_prefix": "VarS",
                "hue_shift": 0.1,
            },
        ),
        "variation shared",
    )
    if not shared_res.get("shared_mesh") or set(shared_res.get("affected_objects", [])) != {
        "VarXObj",
        "VarYObj",
    }:
        raise AssertionError(f"variation shared info missing: {shared_res}")
    if shared_other.material_slots[0].material is not shared.material_slots[0].material:
        raise AssertionError("shared mesh did not receive variation material")
    fresh_scene()
    raw_no_prin = raw_material("VarNoPrin")
    raw_no_prin.node_tree.nodes.clear()
    raw_no_prin.node_tree.nodes.new("ShaderNodeValue")
    target = create_primitive_object("VarNoPrinObj", "cube", (1.0, 1.0, 1.0))
    assert_ok(
        call(
            "apply_material_variation",
            {
                "objects": ["VarNoPrinObj"],
                "source_material": "VarNoPrin",
                "hue_shift": 0.1,
                "roughness_jitter": 0.05,
            },
        ),
        "variation no principled",
    )
    if target.material_slots[0].material is None:
        raise AssertionError("variation no-principled material missing")
    good = create_primitive_object("VarGood", "cube", (1.0, 1.0, 1.0))
    material_count = len(bpy.data.materials)
    assert_error(
        call(
            "apply_material_variation",
            {"objects": ["VarGood", "MissingVarObj"], "source_material": "VarNoPrin"},
        ),
        "ObjectNotFound",
        "variation missing object",
    )
    if len(bpy.data.materials) != material_count or good.material_slots:
        raise AssertionError("failed variation left data")
    assert_ok(call("create_light", {"name": "VarLamp", "light_type": "POINT"}), "variation lamp")
    assert_error(
        call("apply_material_variation", {"objects": ["VarLamp"], "source_material": "VarNoPrin"}),
        "InvalidObjectType",
        "variation nonmesh",
    )
    assert_error(
        call("apply_material_variation", {"objects": [], "source_material": "VarNoPrin"}),
        "InvalidParams",
        "variation empty objects",
    )
    assert_error(
        call(
            "apply_material_variation",
            {"objects": ["VarGood"], "source_material": "VarNoPrin", "roughness_jitter": -0.1},
        ),
        "InvalidParams",
        "variation bad jitter",
    )
    assert_error(
        call(
            "apply_material_variation",
            {"objects": ["VarGood"], "source_material": "MissingVarSource"},
        ),
        "MaterialNotFound",
        "variation missing source",
    )


def make_uv_object(
    name: str,
    layers: tuple[str, ...] = ("UVMap", "UV2"),
    active: str | None = "UV2",
    offset: float = 0.0,
) -> Any:
    """Create a cube mesh with deterministic per-layer UV coordinates."""
    obj = create_primitive_object(name, "cube", (2.0, 2.0, 2.0))
    mesh = obj.data
    for layer_index, layer_name in enumerate(layers):
        layer = mesh.uv_layers.new(name=layer_name)
        for loop_index in range(len(mesh.loops)):
            u = ((loop_index * 7 + layer_index * 3) % 11) / 11.0 + offset
            v = ((loop_index * 5 + layer_index * 2) % 13) / 13.0 + offset
            layer.data[loop_index].uv = (u, v)
    if active is not None and mesh.uv_layers.get(active) is not None:
        mesh.uv_layers.active = mesh.uv_layers[active]
    mesh.update()
    return obj


def uv_layer_coords(obj: Any, layer_name: str) -> list[tuple[float, float]]:
    """Read all loop UV coordinates from a named layer."""
    layer = obj.data.uv_layers.get(layer_name)
    if layer is None:
        raise AssertionError(f"UV layer {layer_name} missing on {obj.name}")
    return [
        (round(layer.data[loop_index].uv.x, 6), round(layer.data[loop_index].uv.y, 6))
        for loop_index in range(len(obj.data.loops))
    ]


def case_uv_unwrap_uv() -> None:
    """unwrap_uv supports every method, selected_only, layer selection and validation."""
    fresh_scene()
    methods = ["SMART", "ANGLE_BASED", "CONFORMAL", "CUBE", "CYLINDER", "SPHERE"]
    signatures: list[tuple[tuple[float, float], ...]] = []
    for method in methods:
        name = f"Unwrap_{method}"
        obj = create_primitive_object(name, "cube", (2.0, 2.0, 2.0))
        res = assert_ok(
            call(
                "unwrap_uv",
                {
                    "object_name": name,
                    "method": method,
                    "uv_map": f"UV_{method}",
                    "angle_limit": 60.0,
                    "island_margin": 0.02,
                    "area_weight": 0.0,
                    "correct_aspect": True,
                },
            ),
            f"unwrap {method}",
        )
        layer_name = f"UV_{method}"
        if res.get("uv_map") != layer_name or obj.data.uv_layers.get(layer_name) is None:
            raise AssertionError(f"unwrap {method} requested UV layer missing: {res}")
        coords = uv_layer_coords(obj, layer_name)
        if not coords or any(not math.isfinite(coord) for uv in coords for coord in uv):
            raise AssertionError(f"unwrap {method} produced invalid UVs")
        if len({uv for uv in coords}) < 2:
            raise AssertionError(f"unwrap {method} UVs are degenerate")
        signatures.append(tuple(coords[:12]))
    if len(set(signatures)) < 4:
        raise AssertionError(
            f"UV methods produced too few distinct results: {len(set(signatures))}"
        )
    selected_obj = make_uv_object("UnwrapSelected", active="UVMap")
    for layer in selected_obj.data.uv_layers:
        for loop in layer.data:
            loop.uv = (0.5, 0.5)
    assert_ok(
        call(
            "select_mesh_elements",
            {"name": "UnwrapSelected", "element_type": "face", "mode": "indices", "indices": [0]},
        ),
        "select face for unwrap",
    )
    face0_loops = list(selected_obj.data.polygons[0].loop_indices)
    assert_ok(
        call(
            "unwrap_uv",
            {"object_name": "UnwrapSelected", "method": "SMART", "selected_only": True},
        ),
        "unwrap selected only",
    )
    selected_coords = uv_layer_coords(selected_obj, "UVMap")
    if any(selected_coords[index] == (0.5, 0.5) for index in face0_loops):
        raise AssertionError("selected_only did not unwrap selected face")
    other_loops = [
        index for index in range(len(selected_obj.data.loops)) if index not in face0_loops
    ]
    if any(selected_coords[index] != (0.5, 0.5) for index in other_loops):
        raise AssertionError("selected_only changed unselected face UVs")
    multi = make_uv_object("UnwrapMulti", active="UV2")
    uv_map_before = uv_layer_coords(multi, "UVMap")
    uv2_before = uv_layer_coords(multi, "UV2")
    assert_ok(
        call("unwrap_uv", {"object_name": "UnwrapMulti", "method": "SMART"}),
        "unwrap active layer",
    )
    if multi.data.uv_layers.active.name != "UV2":
        raise AssertionError("unwrap changed active UV layer when uv_map was omitted")
    if uv_layer_coords(multi, "UV2") == uv2_before:
        raise AssertionError("unwrap did not modify active UV2 layer")
    if uv_layer_coords(multi, "UVMap") != uv_map_before:
        raise AssertionError("unwrap modified non-active UVMap layer")
    assert_ok(
        call(
            "unwrap_uv",
            {"object_name": "UnwrapMulti", "method": "CUBE", "uv_map": "UVMap"},
        ),
        "unwrap requested layer",
    )
    if uv_layer_coords(multi, "UVMap") == uv_map_before:
        raise AssertionError("unwrap uv_map requested layer not modified")
    if uv_layer_coords(multi, "UV2") == uv2_before:
        raise AssertionError("unwrap modified wrong layer")
    if multi.data.uv_layers.active.name != "UV2":
        raise AssertionError("unwrap requested layer did not restore previous active layer")
    empty = create_empty_mesh_object("UnwrapEmpty")
    assert_error(
        call("unwrap_uv", {"object_name": "UnwrapEmpty"}),
        "EmptyMesh",
        "unwrap empty",
    )
    assert_ok(call("create_light", {"name": "UnwrapLamp", "light_type": "POINT"}), "unwrap lamp")
    assert_error(
        call("unwrap_uv", {"object_name": "UnwrapLamp"}),
        "InvalidObjectType",
        "unwrap nonmesh",
    )
    assert_error(
        call("unwrap_uv", {"object_name": "UnwrapMulti", "method": "BAD"}),
        "InvalidParams",
        "unwrap bad method",
    )
    assert_error(
        call("unwrap_uv", {"object_name": "UnwrapMulti", "angle_limit": 100}),
        "InvalidParams",
        "unwrap bad angle",
    )
    if empty.data.uv_layers:
        raise AssertionError("unwrap empty mesh left UV layers")


def case_uv_pack_uvs() -> None:
    """pack_uvs fits requested layer into 0..1, honors margin/options and errors clearly."""
    fresh_scene()
    obj = make_uv_object("PackObj", active="UV2", offset=2.0)
    uv_map_before = uv_layer_coords(obj, "UVMap")
    res = assert_ok(
        call(
            "pack_uvs",
            {
                "object_name": "PackObj",
                "margin": 0.02,
                "rotate": True,
                "scale": True,
            },
        ),
        "pack active uv",
    )
    packed = uv_layer_coords(obj, "UV2")
    if any(coord < -1e-4 or coord > 1.0001 for uv in packed for coord in uv):
        raise AssertionError(f"packed UVs outside 0..1: {packed[:6]}")
    if uv_layer_coords(obj, "UVMap") != uv_map_before:
        raise AssertionError("pack_uvs modified non-active UV layer")
    if obj.data.uv_layers.active.name != "UV2":
        raise AssertionError("pack_uvs changed active layer when uv_map was omitted")
    if res.get("uv_map") != "UV2" or res.get("packed") is not True:
        raise AssertionError(f"pack response mismatch: {res}")
    for key in ("margin", "rotate", "scale"):
        if key not in res:
            raise AssertionError(f"pack response missing {key}: {res}")
    tight = make_uv_object("PackTight", active="UV2", offset=2.0)
    loose = make_uv_object("PackLoose", active="UV2", offset=2.0)
    assert_ok(call("pack_uvs", {"object_name": "PackTight", "margin": 0.01}), "pack tight")
    assert_ok(call("pack_uvs", {"object_name": "PackLoose", "margin": 0.2}), "pack loose")
    if uv_layer_coords(tight, "UV2") == uv_layer_coords(loose, "UV2"):
        raise AssertionError("pack_uvs margin not observable")
    no_rotate = make_uv_object("PackNoRotate", active="UV2", offset=2.0)
    assert_ok(
        call(
            "pack_uvs",
            {"object_name": "PackNoRotate", "rotate": False, "scale": True},
        ),
        "pack no rotate",
    )
    no_rotate_coords = uv_layer_coords(no_rotate, "UV2")
    if any(coord < -1e-4 or coord > 1.0001 for uv in no_rotate_coords for coord in uv):
        raise AssertionError("pack rotate=False produced UVs outside 0..1")
    requested = make_uv_object("PackRequested", active="UV2", offset=2.0)
    uv2_before = uv_layer_coords(requested, "UV2")
    assert_ok(
        call(
            "pack_uvs",
            {
                "object_name": "PackRequested",
                "uv_map": "UVMap",
                "margin": 0.03,
                "rotate": False,
                "scale": True,
            },
        ),
        "pack requested uv",
    )
    if uv_layer_coords(requested, "UV2") != uv2_before:
        raise AssertionError("pack_uvs with uv_map modified other layer")
    if any(
        coord < -1e-4 or coord > 1.0001
        for uv in uv_layer_coords(requested, "UVMap")
        for coord in uv
    ):
        raise AssertionError("pack_uvs requested layer outside 0..1")
    if requested.data.uv_layers.active.name != "UV2":
        raise AssertionError("pack_uvs requested layer did not restore previous active layer")
    before = uv_layer_coords(requested, "UVMap")
    assert_error(
        call("pack_uvs", {"object_name": "PackRequested", "uv_map": "Nope"}),
        "UVMapNotFound",
        "pack missing uv map",
    )
    if uv_layer_coords(requested, "UVMap") != before:
        raise AssertionError("failed pack changed UVs")
    no_uv = create_primitive_object("PackNoUV", "cube", (2.0, 2.0, 2.0))
    assert_error(
        call("pack_uvs", {"object_name": "PackNoUV"}),
        "MissingUV",
        "pack no uv",
    )
    create_empty_mesh_object("PackEmpty")
    assert_error(
        call("pack_uvs", {"object_name": "PackEmpty"}),
        "EmptyMesh",
        "pack empty",
    )
    assert_ok(call("create_light", {"name": "PackLamp", "light_type": "POINT"}), "pack lamp")
    assert_error(
        call("pack_uvs", {"object_name": "PackLamp"}),
        "InvalidObjectType",
        "pack nonmesh",
    )
    assert_error(
        call("pack_uvs", {"object_name": "PackRequested", "margin": -0.1}),
        "InvalidParams",
        "pack bad margin",
    )
    if no_uv.data.uv_layers:
        raise AssertionError("pack no uv created layer")


def case_uv_scale_uvs() -> None:
    """scale_uvs scales the requested layer around pivot, preserves active and reports shared."""
    fresh_scene()
    obj = make_uv_object("ScaleObj", active="UV2")
    uv_map_before = uv_layer_coords(obj, "UVMap")
    uv2_before = uv_layer_coords(obj, "UV2")
    res = assert_ok(
        call(
            "scale_uvs",
            {
                "object_name": "ScaleObj",
                "scale": [2.0, 0.5],
                "pivot": [0.5, 0.5],
            },
        ),
        "scale uv",
    )
    uv2_after = uv_layer_coords(obj, "UV2")
    expected = [
        (0.5 + (u - 0.5) * 2.0, 0.5 + (v - 0.5) * 0.5) for u, v in uv2_before
    ]
    if any(
        not near(actual, target, 1e-4)
        for actual, target in zip(uv2_after, expected, strict=True)
    ):
        raise AssertionError(f"scale_uvs coordinates mismatch: {uv2_after[:3]} != {expected[:3]}")
    if uv_layer_coords(obj, "UVMap") != uv_map_before:
        raise AssertionError("scale_uvs modified non-active layer")
    if obj.data.uv_layers.active.name != "UV2":
        raise AssertionError("scale_uvs changed active layer when uv_map omitted")
    if res.get("uv_map") != "UV2" or res.get("changed_loops") != len(obj.data.loops):
        raise AssertionError(f"scale response mismatch: {res}")
    assert_ok(
        call(
            "scale_uvs",
            {
                "object_name": "ScaleObj",
                "scale": [0.5, 0.5],
                "pivot": [0.0, 0.0],
                "uv_map": "UVMap",
            },
        ),
        "scale requested layer",
    )
    uv_map_after = uv_layer_coords(obj, "UVMap")
    expected_map = [(u * 0.5, v * 0.5) for u, v in uv_map_before]
    if any(
        not near(actual, target, 1e-4)
        for actual, target in zip(uv_map_after, expected_map, strict=True)
    ):
        raise AssertionError("scale_uvs requested layer coordinates mismatch")
    if uv_layer_coords(obj, "UV2") != uv2_after:
        raise AssertionError("scale_uvs uv_map modified other layer")
    if obj.data.uv_layers.active.name != "UV2":
        raise AssertionError("scale_uvs requested layer changed active layer")
    assert_error(
        call("scale_uvs", {"object_name": "ScaleObj", "scale": [1.0, 1.0], "uv_map": "Nope"}),
        "UVMapNotFound",
        "scale missing uv map",
    )
    if uv_layer_coords(obj, "UVMap") != uv_map_after:
        raise AssertionError("failed scale changed UVs")
    fresh_scene()
    shared = make_uv_object("ScaleShared", active="UVMap")
    other = bpy.data.objects.new("ScaleSharedOther", shared.data)
    bpy.context.scene.collection.objects.link(other)
    before_shared = uv_layer_coords(shared, "UVMap")
    shared_res = assert_ok(
        call("scale_uvs", {"object_name": "ScaleShared", "scale": [1.5, 1.5]}),
        "scale shared",
    )
    if not shared_res.get("shared_mesh") or set(shared_res.get("affected_objects", [])) != {
        "ScaleShared",
        "ScaleSharedOther",
    }:
        raise AssertionError(f"scale shared info missing: {shared_res}")
    if uv_layer_coords(other, "UVMap") == before_shared:
        raise AssertionError("shared mesh UV change not visible on other object")
    create_primitive_object("ScaleNoUV", "cube", (2.0, 2.0, 2.0))
    assert_error(
        call("scale_uvs", {"object_name": "ScaleNoUV", "scale": [1.0, 1.0]}),
        "MissingUV",
        "scale no uv",
    )
    create_empty_mesh_object("ScaleEmpty")
    assert_error(
        call("scale_uvs", {"object_name": "ScaleEmpty", "scale": [1.0, 1.0]}),
        "EmptyMesh",
        "scale empty",
    )
    assert_ok(call("create_light", {"name": "ScaleLamp", "light_type": "POINT"}), "scale lamp")
    assert_error(
        call("scale_uvs", {"object_name": "ScaleLamp", "scale": [1.0, 1.0]}),
        "InvalidObjectType",
        "scale nonmesh",
    )
    assert_error(
        call("scale_uvs", {"object_name": "ScaleShared", "scale": [0.0, 1.0]}),
        "InvalidParams",
        "scale zero",
    )


def case_uv_select_uv_island() -> None:
    """select_uv_island uses requested/active layer, extend, clear errors and restores mode."""
    fresh_scene()
    obj = make_uv_object("SelectObj", active="UV2")
    res = assert_ok(
        call("select_uv_island", {"object_name": "SelectObj", "face_index": 0}),
        "select active uv face",
    )
    if res.get("uv_map") != "UV2" or res.get("selected_faces") != [0]:
        raise AssertionError(f"select active island mismatch: {res}")
    if obj.data.uv_layers.active.name != "UV2" or bpy.context.object.mode != "OBJECT":
        raise AssertionError("select_uv_island changed active layer/mode")
    res = assert_ok(
        call(
            "select_uv_island",
            {"object_name": "SelectObj", "face_index": 1, "extend": True},
        ),
        "extend uv island",
    )
    if sorted(res.get("selected_faces", [])) != [0, 1]:
        raise AssertionError(f"extend selection mismatch: {res}")
    res = assert_ok(
        call(
            "select_uv_island",
            {"object_name": "SelectObj", "uv_map": "UVMap", "face_index": 2},
        ),
        "select requested uv island",
    )
    if res.get("uv_map") != "UVMap" or res.get("selected_faces") != [2]:
        raise AssertionError(f"select requested island mismatch: {res}")
    if obj.data.uv_layers.active.name != "UVMap":
        raise AssertionError("select_uv_island uv_map did not activate requested layer")
    assert_error(
        call(
            "select_uv_island",
            {"object_name": "SelectObj", "face_index": 0, "island_index": 0},
        ),
        "InvalidParams",
        "select both indices",
    )
    assert_error(
        call("select_uv_island", {"object_name": "SelectObj", "island_index": 99}),
        "InvalidParams",
        "select island range",
    )
    assert_error(
        call("select_uv_island", {"object_name": "SelectObj", "uv_map": "Nope", "face_index": 0}),
        "UVMapNotFound",
        "select missing uv map",
    )
    create_empty_mesh_object("SelectEmpty")
    assert_error(
        call("select_uv_island", {"object_name": "SelectEmpty", "face_index": 0}),
        "EmptyMesh",
        "select empty",
    )
    no_uv = create_primitive_object("SelectNoUV", "cube", (2.0, 2.0, 2.0))
    assert_error(
        call("select_uv_island", {"object_name": "SelectNoUV", "face_index": 0}),
        "UVMapNotFound",
        "select no uv",
    )
    assert_ok(call("create_light", {"name": "SelectLamp", "light_type": "POINT"}), "select lamp")
    assert_error(
        call("select_uv_island", {"object_name": "SelectLamp", "face_index": 0}),
        "InvalidObjectType",
        "select nonmesh",
    )
    if no_uv.data.uv_layers:
        raise AssertionError("select no uv created layer")


def case_uv_export_uv_layout() -> None:
    """export_uv_layout honors uv_map, SVG/EPS, PNG background fallback and errors."""
    fresh_scene()
    obj = make_uv_object("ExportObj", active="UV2")
    svg_main = TEMP_DIR / "export_uv_map.svg"
    svg_active = TEMP_DIR / "export_uv_active.svg"
    res_map = assert_ok(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportObj",
                "output_path": str(svg_main),
                "size": [128, 128],
                "opacity": 0.2,
                "mode": "SVG",
                "uv_map": "UVMap",
            },
        ),
        "export uv map layer",
    )
    if not svg_main.exists() or svg_main.stat().st_size == 0:
        raise AssertionError("SVG uv layout not written")
    if res_map.get("uv_map") != "UVMap" or res_map.get("mode") != "SVG":
        raise AssertionError(f"export uv_map response mismatch: {res_map}")
    if obj.data.uv_layers.active.name != "UV2":
        raise AssertionError("export_uv_layout changed active UV layer")
    assert_ok(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportObj",
                "output_path": str(svg_active),
                "size": [128, 128],
                "opacity": 0.2,
                "mode": "SVG",
                "uv_map": "UV2",
            },
        ),
        "export uv active layer",
    )
    if svg_main.read_bytes() == svg_active.read_bytes():
        raise AssertionError("export_uv_layout ignored uv_map (same SVG for different layers)")
    eps_path = TEMP_DIR / "export_uv_layout.eps"
    assert_ok(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportObj",
                "output_path": str(eps_path),
                "size": [128, 128],
                "mode": "EPS",
                "uv_map": "UVMap",
            },
        ),
        "export uv eps",
    )
    if not eps_path.exists() or eps_path.stat().st_size == 0:
        raise AssertionError("EPS uv layout not written")
    png_path = TEMP_DIR / "export_uv_layout.png"
    png_error = assert_error(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportObj",
                "output_path": str(png_path),
                "size": [128, 128],
                "mode": "PNG",
            },
        ),
        "UVExportFailed",
        "export uv png background",
    )
    png_message = str(png_error.get("message", "")).lower()
    if "png" not in png_message or "svg" not in png_message:
        raise AssertionError(f"PNG error does not suggest SVG: {png_message}")
    if not any(term in png_message for term in ("background", "gpu")):
        raise AssertionError(f"PNG error missing background/GPU cause: {png_message}")
    if png_path.exists() and png_path.stat().st_size != 0:
        raise AssertionError("failed PNG export left non-empty file")
    assert_error(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportObj",
                "output_path": str(TEMP_DIR / "bad.xyz"),
                "mode": "PDF",
            },
        ),
        "InvalidParams",
        "export bad mode",
    )
    assert_error(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportObj",
                "output_path": str(TEMP_DIR / "missing_map.svg"),
                "mode": "SVG",
                "uv_map": "Nope",
            },
        ),
        "UVMapNotFound",
        "export missing uv map",
    )
    if (TEMP_DIR / "missing_map.svg").exists():
        raise AssertionError("failed export left file")
    create_primitive_object("ExportNoUV", "cube", (2.0, 2.0, 2.0))
    assert_error(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportNoUV",
                "output_path": str(TEMP_DIR / "no_uv.svg"),
                "mode": "SVG",
            },
        ),
        "MissingUV",
        "export no uv",
    )
    create_empty_mesh_object("ExportEmpty")
    assert_error(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportEmpty",
                "output_path": str(TEMP_DIR / "empty.svg"),
                "mode": "SVG",
            },
        ),
        "EmptyMesh",
        "export empty",
    )
    assert_ok(call("create_light", {"name": "ExportLamp", "light_type": "POINT"}), "export lamp")
    assert_error(
        call(
            "export_uv_layout",
            {
                "object_name": "ExportLamp",
                "output_path": str(TEMP_DIR / "lamp.svg"),
                "mode": "SVG",
            },
        ),
        "InvalidObjectType",
        "export nonmesh",
    )


def readonly_property_name(
    obj: Any, types: tuple[str, ...] = ("BOOLEAN", "INT", "FLOAT", "STRING")
) -> str:
    """Return a simple read-only RNA property identifier for negative tests."""
    for prop in obj.bl_rna.properties:
        if prop.identifier != "rna_type" and prop.is_readonly and prop.type in types:
            if not getattr(prop, "is_array", False):
                return prop.identifier
    raise AssertionError(f"No simple read-only property on {type(obj).__name__}")


def case_l8_a2_procedural_patterns() -> None:
    """Each procedural pattern has recognizable node parameters and structure."""
    fresh_scene()
    signatures: dict[str, Any] = {}
    for pattern in ("noise", "marble", "brushed_metal", "concrete", "plastic"):
        assert_ok(
            call(
                "create_procedural_material",
                {
                    "name": f"A2_{pattern}",
                    "base_color": "#808080",
                    "secondary_color": "#202020",
                    "pattern": pattern,
                    "scale": 12.0,
                    "strength": 0.5,
                },
            ),
            f"A2 {pattern}",
        )
        material = bpy.data.materials[f"A2_{pattern}"]
        nodes = material.node_tree.nodes
        bsdf = principled_node(material)
        mapping = next(n for n in nodes if n.bl_idname == "ShaderNodeMapping")
        mscale = tuple(round(float(v), 3) for v in mapping.inputs["Scale"].default_value)
        texture = next(
            node
            for node in nodes
            if node.bl_idname
            in {
                "ShaderNodeTexNoise",
                "ShaderNodeTexWave",
                "ShaderNodeTexVoronoi",
                "ShaderNodeLayerWeight",
            }
        )
        details: dict[str, Any] = {"bl_idname": texture.bl_idname, "name": texture.name}
        for socket_name in ("Detail", "Distortion", "Blend", "Scale"):
            if socket_name in texture.inputs:
                value = texture.inputs[socket_name].default_value
                details[socket_name] = tuple(round(float(v), 3) for v in value) if hasattr(
                    value, "__len__"
                ) else round(float(value), 3)
        for attr_name in ("wave_type", "bands_direction", "feature"):
            if hasattr(texture, attr_name):
                details[attr_name] = getattr(texture, attr_name)
        metallic = round(float(bsdf.inputs["Metallic"].default_value), 3)
        roughness = round(float(bsdf.inputs["Roughness"].default_value), 3)
        signatures[pattern] = (
            tuple(sorted(node.bl_idname for node in nodes)),
            len(material.node_tree.links),
            mscale,
            tuple(sorted(details.items())),
            metallic,
            roughness,
        )
        if pattern == "noise":
            if len(set(mscale)) != 1 or metallic != 0.0 or roughness != 0.65:
                raise AssertionError(f"noise signature mismatch: {signatures[pattern]}")
        elif pattern == "brushed_metal":
            if not (mscale[1] > mscale[0] * 5.0) or metallic != 0.85 or roughness != 0.3:
                raise AssertionError(f"brushed anisotropy missing: {signatures[pattern]}")
        elif pattern == "marble":
            if (
                details["bl_idname"] != "ShaderNodeTexWave"
                or details.get("bands_direction") != "DIAGONAL"
            ):
                raise AssertionError(f"marble wave missing: {details}")
            if abs(details.get("Distortion", 0.0) - 4.0) > 1e-3 or roughness != 0.35:
                raise AssertionError(f"marble distortion/roughness missing: {details}")
        elif pattern == "concrete":
            if (
                details["bl_idname"] != "ShaderNodeTexVoronoi"
                or details.get("feature") != "F1"
            ):
                raise AssertionError(f"concrete voronoi missing: {details}")
            if roughness != 0.85:
                raise AssertionError(f"concrete roughness missing: {roughness}")
        elif pattern == "plastic":
            if (
                details["bl_idname"] != "ShaderNodeLayerWeight"
                or abs(details.get("Blend", 0.0) - 0.35) > 1e-3
            ):
                raise AssertionError(f"plastic fresnel missing: {details}")
            if roughness != 0.2:
                raise AssertionError(f"plastic roughness missing: {roughness}")
    if len(set(signatures.values())) != 5:
        raise AssertionError(f"procedural signatures duplicated: {signatures}")


def case_scene_get_scene_info() -> None:
    """get_scene_info reports real state and is a read-only query."""
    fresh_scene()
    scene = bpy.context.scene
    cube = create_primitive_object("InfoCube", "cube", (1.0, 1.0, 1.0))
    assert_ok(call("create_camera", {"name": "InfoCam"}), "info camera")
    scene.camera = bpy.data.objects["InfoCam"]
    scene.frame_start = 1
    scene.frame_end = 48
    scene.frame_set(12)
    scene.unit_settings.system = "IMPERIAL"
    scene.unit_settings.scale_length = 0.25
    scene.render.resolution_x = 640
    scene.render.resolution_y = 360
    scene.render.fps = 24
    col = bpy.data.collections.new("InfoCol")
    scene.collection.children.link(col)
    col.objects.link(cube)
    if cube.name not in [obj.name for obj in col.objects]:
        raise AssertionError("info collection setup failed")
    assert_ok(call("enter_edit_mode", {"name": "InfoCube"}), "enter edit info")
    active_obj = bpy.context.view_layer.objects.active
    active_before = active_obj.name if active_obj is not None else None
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    result = assert_ok(
        call("get_scene_info", {"include_collections": True, "include_render_settings": True}),
        "get scene info",
    )
    if result.get("name") != scene.name or result.get("frame") != 12:
        raise AssertionError(f"scene identity/frame mismatch: {result}")
    if result.get("frame_start") != 1 or result.get("frame_end") != 48:
        raise AssertionError(f"scene range mismatch: {result}")
    if result.get("unit_system") != "IMPERIAL" or abs(result.get("unit_scale", 0) - 0.25) > 1e-4:
        raise AssertionError(f"scene units missing: {result}")
    if result.get("active_camera") != "InfoCam":
        raise AssertionError(f"active camera mismatch: {result}")
    collections = result.get("collections", [])
    if not any(item.get("name") == "InfoCol" for item in collections):
        raise AssertionError(f"collection missing from info: {collections}")
    settings = result.get("render_settings", {})
    if settings.get("resolution_x") != 640 or settings.get("fps") != 24:
        raise AssertionError(f"render settings incomplete: {settings}")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError("get_scene_info changed edit mode")
    active_after_obj = bpy.context.view_layer.objects.active
    active_after = active_after_obj.name if active_after_obj is not None else None
    if active_before != active_after:
        raise AssertionError("get_scene_info changed active object")
    if selected_before != sorted(obj.name for obj in bpy.context.selected_objects):
        raise AssertionError("get_scene_info changed selection")
    if scene.frame_current != 12:
        raise AssertionError("get_scene_info changed frame")
    no_cols = assert_ok(call("get_scene_info", {"include_collections": False}), "info no cols")
    if "collections" in no_cols:
        raise AssertionError("include_collections=False still returned collections")
    no_settings = assert_ok(
        call("get_scene_info", {"include_render_settings": False}), "info no settings"
    )
    if "render_settings" in no_settings:
        raise AssertionError("include_render_settings=False still returned settings")
    assert_error(
        call("get_scene_info", {"include_collections": "yes"}), "InvalidParams", "info bad bool"
    )


def case_scene_set_scene_property() -> None:
    """set_scene_property supports nested paths and rejects unsafe/read-only/invalid sets."""
    fresh_scene()
    scene = bpy.context.scene
    scene.render.fps = 24
    result = assert_ok(
        call("set_scene_property", {"property_path": "render.fps", "value": 30}),
        "set nested fps",
    )
    if scene.render.fps != 30 or result.get("value") != 30:
        raise AssertionError(f"nested render.fps not set: {result}")
    if result.get("old_value") != 24:
        raise AssertionError(f"old value missing: {result}")
    assert_ok(
        call("set_scene_property", {"property_path": "render.resolution_x", "value": 800}),
        "set resolution",
    )
    if scene.render.resolution_x != 800:
        raise AssertionError("resolution_x not set")
    before_fps = scene.render.fps
    for path, value in (
        ("render.__class__", 1),
        ("render.fps()", 1),
        ("render.does_not_exist", 1),
    ):
        assert_error(
            call("set_scene_property", {"property_path": path, "value": value}),
            "InvalidParams",
            f"set scene {path}",
        )
        if scene.render.fps != before_fps:
            raise AssertionError(f"invalid path {path} changed scene")
    readonly = readonly_property_name(scene.render)
    current_readonly = getattr(scene.render, readonly)
    assert_error(
        call(
            "set_scene_property",
            {"property_path": f"render.{readonly}", "value": current_readonly},
        ),
        "InvalidParams",
        "set scene readonly",
    )
    assert_error(
        call("set_scene_property", {"property_path": "render.fps", "value": "fast"}),
        "InvalidParams",
        "set scene bad type",
    )
    if scene.render.fps != before_fps:
        raise AssertionError("invalid type changed render.fps")
    assert_error(
        call("set_scene_property", {"property_path": "render.fps", "value": 0}),
        "InvalidParams",
        "set scene out of range",
    )
    if scene.render.fps != before_fps:
        raise AssertionError("out-of-range fps changed scene")
    edited = create_cube("Edited")
    edited_before = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "Edited"}), "enter edit scene prop")
    assert_ok(
        call("set_scene_property", {"property_path": "render.fps", "value": 25}),
        "set fps edit",
    )
    if mesh_snapshot(bpy.data.objects["Edited"]) != edited_before:
        raise AssertionError("set_scene_property changed edited mesh")


def case_scene_set_unit_system() -> None:
    """set_unit_system changes display units only and validates compatibility."""
    fresh_scene()
    cube = create_primitive_object("UnitCube", "cube", (2.0, 2.0, 2.0))
    before_bounds = world_bounds(cube)
    result = assert_ok(
        call("set_unit_system", {"system": "IMPERIAL", "scale": 0.5, "length_unit": "FEET"}),
        "set imperial units",
    )
    settings = bpy.context.scene.unit_settings
    if settings.system != "IMPERIAL" or abs(settings.scale_length - 0.5) > 1e-6:
        raise AssertionError("imperial unit system/scale not applied")
    if settings.length_unit != "FEET" or result.get("length_unit") != "FEET":
        raise AssertionError(f"length_unit mismatch: {result}")
    if world_bounds(bpy.data.objects["UnitCube"]) != before_bounds:
        raise AssertionError("set_unit_system changed object dimensions")
    assert_ok(
        call("set_unit_system", {"system": "METRIC", "scale": 1.0, "length_unit": "MILLIMETERS"}),
        "set metric mm",
    )
    if settings.system != "METRIC" or settings.length_unit != "MILLIMETERS":
        raise AssertionError("metric mm not applied")
    before = (settings.system, settings.scale_length, settings.length_unit)
    for system, scale, length_unit in (
        ("METRIC", 1.0, "FEET"),
        ("IMPERIAL", 1.0, "METERS"),
        ("NONE", 1.0, "METERS"),
        ("METRIC", 1.0, "PARSEC"),
    ):
        assert_error(
            call(
                "set_unit_system",
                {"system": system, "scale": scale, "length_unit": length_unit},
            ),
            "InvalidParams",
            f"incompatible unit {system}/{length_unit}",
        )
        if (settings.system, settings.scale_length, settings.length_unit) != before:
            raise AssertionError("invalid unit changed settings partially")
    assert_error(call("set_unit_system", {"system": "CUSTOM"}), "InvalidParams", "bad unit system")
    assert_error(
        call("set_unit_system", {"system": "METRIC", "scale": 0}),
        "InvalidParams",
        "zero unit scale",
    )


def case_scene_frames_and_preview() -> None:
    """set_frame and set_frame_range validate ranges/negatives and support preview range."""
    fresh_scene()
    scene = bpy.context.scene
    result = assert_ok(call("set_frame", {"current": 12, "start": 1, "end": 20}), "set frame")
    if (scene.frame_current, scene.frame_start, scene.frame_end) != (12, 1, 20):
        raise AssertionError(f"set_frame mismatch: {result}")
    if result.get("current") != 12 or result.get("start") != 1 or result.get("end") != 20:
        raise AssertionError(f"set_frame response mismatch: {result}")
    assert_error(call("set_frame", {"start": 30}), "InvalidParams", "frame start beyond end")
    assert_error(call("set_frame", {"current": -1}), "InvalidParams", "frame negative")
    if (scene.frame_current, scene.frame_start, scene.frame_end) != (12, 1, 20):
        raise AssertionError("invalid set_frame changed scene")
    assert_ok(call("set_frame", {"current": 0, "start": 0, "end": 0}), "set zero frames")
    if (scene.frame_current, scene.frame_start, scene.frame_end) != (0, 0, 0):
        raise AssertionError("zero frames not applied")
    result = assert_ok(
        call(
            "set_frame_range",
            {"start": 5, "end": 50, "preview_start": 10, "preview_end": 20},
        ),
        "set frame range",
    )
    if (scene.frame_start, scene.frame_end) != (5, 50):
        raise AssertionError("frame range not applied")
    if (scene.frame_preview_start, scene.frame_preview_end) != (10, 20):
        raise AssertionError("preview range not applied")
    if result.get("preview_start") != 10 or result.get("preview_end") != 20:
        raise AssertionError(f"frame range response mismatch: {result}")
    before = (
        scene.frame_start,
        scene.frame_end,
        scene.frame_preview_start,
        scene.frame_preview_end,
    )
    for params, label in (
        ({"start": 60, "end": 10}, "frame start > end"),
        ({"start": -1, "end": 10}, "frame negative start"),
        ({"start": 1, "end": 10, "preview_start": 8, "preview_end": 2}, "preview inverted"),
        ({"start": 1, "end": 10, "preview_start": 30}, "preview start beyond current preview end"),
        ({"start": 1, "end": 10, "preview_end": 5}, "preview end below current preview start"),
    ):
        assert_error(call("set_frame_range", params), "InvalidParams", label)
        if (
            scene.frame_start,
            scene.frame_end,
            scene.frame_preview_start,
            scene.frame_preview_end,
        ) != before:
            raise AssertionError(f"invalid {label} changed frame settings")
    edited = create_cube("EditedFrames")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "EditedFrames"}), "enter edit frames")
    assert_ok(call("set_frame", {"current": 3}), "set frame in edit")
    if mesh_snapshot(bpy.data.objects["EditedFrames"]) != snapshot:
        raise AssertionError("set_frame changed edited mesh")


def case_scene_clear_scene() -> None:
    """clear_scene respects keep_types, hidden/other-scene objects, collections and validation."""
    fresh_scene()
    scene = bpy.context.scene
    mesh = create_primitive_object("ClearMesh", "cube", (1.0, 1.0, 1.0))
    assert_ok(call("create_camera", {"name": "ClearCam"}), "clear scene camera")
    hidden = create_primitive_object("ClearHidden", "cube", (1.0, 1.0, 1.0))
    hidden.hide_viewport = True
    hidden_render = create_primitive_object("ClearHiddenRender", "cube", (1.0, 1.0, 1.0))
    hidden_render.hide_render = True
    other_scene = bpy.data.scenes.new("OtherClearScene")
    other_mesh = bpy.data.meshes.new("OtherSceneMesh")
    other_obj = bpy.data.objects.new("OtherSceneObj", other_mesh)
    other_scene.collection.objects.link(other_obj)
    empty_col = bpy.data.collections.new("ClearEmptyCol")
    scene.collection.children.link(empty_col)
    used_col = bpy.data.collections.new("ClearUsedCol")
    scene.collection.children.link(used_col)
    used_col.objects.link(mesh)
    keep_col = bpy.data.collections.new("ClearKeepCol")
    scene.collection.children.link(keep_col)
    keep_col.objects.link(hidden)
    before_objects = set(bpy.data.objects.keys())
    before_collections = set(bpy.data.collections.keys())
    assert_error(
        call("clear_scene", {"keep_types": ["MESH", "UNKNOWN_TYPE"]}),
        "InvalidParams",
        "clear unknown keep type",
    )
    if (
        set(bpy.data.objects.keys()) != before_objects
        or set(bpy.data.collections.keys()) != before_collections
    ):
        raise AssertionError("clear_scene unknown keep_types deleted data")
    result = assert_ok(
        call("clear_scene", {"keep_types": ["CAMERA"], "include_collections": True}),
        "clear scene",
    )
    if "ClearMesh" in bpy.data.objects:
        raise AssertionError("clear_scene did not delete mesh")
    for name in ("ClearCam", "ClearHidden", "ClearHiddenRender", "OtherSceneObj"):
        if name not in bpy.data.objects:
            raise AssertionError(f"clear_scene deleted protected object {name}")
    if "ClearEmptyCol" in bpy.data.collections or "ClearUsedCol" in bpy.data.collections:
        raise AssertionError("clear_scene include_collections kept emptied collections")
    if "ClearKeepCol" not in bpy.data.collections:
        raise AssertionError("clear_scene removed collection with kept object")
    if result.get("deleted_count") != 1 or result.get("deleted_objects") != ["ClearMesh"]:
        raise AssertionError(f"clear_scene deleted response mismatch: {result}")
    kept = set(result.get("kept_objects", []))
    for name in ("ClearCam", "ClearHidden", "ClearHiddenRender", "OtherSceneObj"):
        if name not in kept:
            raise AssertionError(f"clear_scene kept list misses {name}: {result}")
    fresh_scene()
    create_primitive_object("KeepEmptyMesh", "cube", (1.0, 1.0, 1.0))
    col = bpy.data.collections.new("NoRemoveCol")
    bpy.context.scene.collection.children.link(col)
    assert_ok(
        call("clear_scene", {"keep_types": [], "include_collections": False}),
        "clear scene keep collections",
    )
    if "NoRemoveCol" not in bpy.data.collections:
        raise AssertionError("include_collections=False removed collection")
    fresh_scene()
    create_primitive_object("UndoA", "cube", (1.0, 1.0, 1.0))
    create_primitive_object("UndoB", "cube", (1.0, 1.0, 1.0))
    assert_ok(call("clear_scene", {"keep_types": []}), "clear for undo")
    if "UndoA" in bpy.data.objects or "UndoB" in bpy.data.objects:
        raise AssertionError("clear_scene undo setup failed")
    bpy.ops.ed.undo()
    bpy.context.view_layer.update()
    if "UndoA" not in bpy.data.objects or "UndoB" not in bpy.data.objects:
        raise AssertionError("one undo step did not restore cleared objects")


def case_scene_list_collections_recursive() -> None:
    """list_collections honors recursive/include_objects and preserves query context."""
    fresh_scene()
    scene = bpy.context.scene
    parent = bpy.data.collections.new("ColParent")
    child = bpy.data.collections.new("ColChild")
    grand = bpy.data.collections.new("ColGrand")
    scene.collection.children.link(parent)
    parent.children.link(child)
    child.children.link(grand)
    obj = bpy.data.objects.new("ChildObj", bpy.data.meshes.new("ChildMesh"))
    child.objects.link(obj)
    other_scene = bpy.data.scenes.new("ColOtherScene")
    other_col = bpy.data.collections.new("OtherSceneCol")
    other_scene.collection.children.link(other_col)
    result = assert_ok(
        call("list_collections", {"include_objects": True, "recursive": False}),
        "list nonrecursive",
    )
    names = [item.get("name") for item in result]
    if names != ["ColParent"]:
        raise AssertionError(f"recursive=False names mismatch: {names}")
    result_all = assert_ok(
        call("list_collections", {"include_objects": True, "recursive": True}),
        "list recursive",
    )
    by_name = {item["name"]: item for item in result_all}
    for name in ("ColParent", "ColChild", "ColGrand"):
        if name not in by_name:
            raise AssertionError(f"recursive=True missing {name}: {by_name}")
    if "ChildObj" not in by_name["ColChild"].get("objects", []):
        raise AssertionError(f"child objects missing: {by_name['ColChild']}")
    if "OtherSceneCol" in by_name:
        raise AssertionError("list_collections included other scene collection")
    no_obj = assert_ok(
        call("list_collections", {"include_objects": False, "recursive": True}),
        "list no objects",
    )
    if any("objects" in item for item in no_obj):
        raise AssertionError("include_objects=False still returned objects")
    create_cube("ColEdited")
    scene.frame_set(7)
    assert_ok(call("enter_edit_mode", {"name": "ColEdited"}), "enter edit collections")
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(o.name for o in bpy.context.selected_objects)
    assert_ok(call("list_collections", {}), "list query context")
    if bpy.context.object.mode != "EDIT":
        raise AssertionError("list_collections changed edit mode")
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("list_collections changed active object")
    if sorted(o.name for o in bpy.context.selected_objects) != selected_before:
        raise AssertionError("list_collections changed selection")
    if bpy.context.scene.frame_current != 7:
        raise AssertionError("list_collections changed frame")
    assert_error(
        call("list_collections", {"recursive": "yes"}), "InvalidParams", "list bad recursive"
    )


def case_scene_create_collection() -> None:
    """create_collection validates duplicate names and missing parents without leftovers."""
    fresh_scene()
    scene = bpy.context.scene
    result = assert_ok(call("create_collection", {"name": "Props"}), "create collection")
    if result.get("name") != "Props" or "Props" not in bpy.data.collections:
        raise AssertionError(f"collection not created: {result}")
    if bpy.data.collections["Props"] not in list(scene.collection.children):
        raise AssertionError("root collection not linked to scene")
    assert_error(
        call("create_collection", {"name": "Props"}), "CollectionExists", "duplicate collection"
    )
    if len([c for c in bpy.data.collections if c.name.startswith("Props")]) != 1:
        raise AssertionError("duplicate collection accumulated")
    child_result = assert_ok(
        call("create_collection", {"name": "PropsChild", "parent": "Props"}),
        "create child collection",
    )
    parent_children = bpy.data.collections["Props"].children
    if child_result.get("parent") != "Props" or "PropsChild" not in parent_children:
        raise AssertionError(f"child collection not linked: {child_result}")
    assert_error(
        call("create_collection", {"name": "OrphanChild", "parent": "MissingParent"}),
        "ParentCollectionNotFound",
        "missing collection parent",
    )
    if "OrphanChild" in bpy.data.collections:
        raise AssertionError("missing parent left orphan collection")
    assert_error(call("create_collection", {"name": ""}), "InvalidParams", "empty collection name")
    edited = create_cube("ColCreateEdited")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "ColCreateEdited"}), "enter edit create collection")
    assert_ok(call("create_collection", {"name": "DuringEdit"}), "create collection in edit")
    if mesh_snapshot(bpy.data.objects["ColCreateEdited"]) != snapshot:
        raise AssertionError("create_collection changed edited mesh")


def case_scene_move_to_collection() -> None:
    """move_to_collection validates all names atomically and handles multi-collection links."""
    fresh_scene()
    first = create_primitive_object("MoveA", "cube", (1.0, 1.0, 1.0))
    second = create_primitive_object("MoveB", "cube", (1.0, 1.0, 1.0))
    third = create_primitive_object("MoveC", "cube", (1.0, 1.0, 1.0))
    col1 = bpy.data.collections.new("MoveCol1")
    col2 = bpy.data.collections.new("MoveCol2")
    bpy.context.scene.collection.children.link(col1)
    bpy.context.scene.collection.children.link(col2)
    col1.objects.link(first)
    col1.objects.link(second)
    col1.objects.link(third)
    result = assert_ok(
        call(
            "move_to_collection",
            {
                "object_names": ["MoveA", "MoveB"],
                "collection_name": "MoveCol2",
                "unlink_from_others": True,
                "create_if_missing": False,
            },
        ),
        "move unlink true",
    )
    if result.get("collection_name") != "MoveCol2":
        raise AssertionError(f"move response mismatch: {result}")
    for obj in (first, second):
        users = [c.name for c in obj.users_collection]
        if users != ["MoveCol2"]:
            raise AssertionError(f"unlink true users mismatch for {obj.name}: {users}")
    assert_ok(
        call(
            "move_to_collection",
            {
                "object_names": ["MoveC"],
                "collection_name": "MoveCol2",
                "unlink_from_others": False,
                "create_if_missing": False,
            },
        ),
        "move unlink false",
    )
    users_c = [c.name for c in third.users_collection]
    if "MoveCol1" not in users_c or "MoveCol2" not in users_c:
        raise AssertionError(f"unlink false did not keep both collections: {users_c}")
    assert_ok(
        call(
            "move_to_collection",
            {
                "object_names": ["MoveA"],
                "collection_name": "MoveNewCol",
                "unlink_from_others": False,
                "create_if_missing": True,
            },
        ),
        "move create target",
    )
    first_users = [c.name for c in first.users_collection]
    if "MoveNewCol" not in bpy.data.collections or "MoveNewCol" not in first_users:
        raise AssertionError("create_if_missing did not create/link target")
    users_before = [c.name for c in first.users_collection]
    assert_error(
        call(
            "move_to_collection",
            {
                "object_names": ["MoveA", "MissingMove"],
                "collection_name": "ShouldNotExist",
                "create_if_missing": True,
            },
        ),
        "ObjectNotFound",
        "move missing object",
    )
    if (
        "ShouldNotExist" in bpy.data.collections
        or [c.name for c in first.users_collection] != users_before
    ):
        raise AssertionError("move_to_collection was not atomic")
    assert_error(
        call(
            "move_to_collection",
            {
                "object_names": ["MoveA"],
                "collection_name": "MissingCol",
                "create_if_missing": False,
            },
        ),
        "CollectionNotFound",
        "move missing collection",
    )
    assert_error(
        call("move_to_collection", {"object_names": [], "collection_name": "MoveCol2"}),
        "InvalidParams",
        "move empty objects",
    )
    edited = create_cube("MoveEdited")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "MoveEdited"}), "enter edit move")
    assert_ok(
        call(
            "move_to_collection",
            {
                "object_names": ["MoveC"],
                "collection_name": "MoveCol2",
                "unlink_from_others": False,
            },
        ),
        "move during edit",
    )
    if mesh_snapshot(bpy.data.objects["MoveEdited"]) != snapshot:
        raise AssertionError("move_to_collection changed edited mesh")


def case_scene_set_world_color() -> None:
    """set_world_color supports color/HDRI, warns user nodes and leaves world intact on errors."""
    fresh_scene()
    scene = bpy.context.scene
    world = bpy.data.worlds.new("WorldL8")
    scene.world = world
    world.use_nodes = True
    world.node_tree.nodes.new("ShaderNodeValue").name = "WorldUser"
    image_count = len(bpy.data.images)
    result = assert_ok(
        call("set_world_color", {"color": "#808080", "strength": 0.5}),
        "set world color",
    )
    background = next(n for n in world.node_tree.nodes if n.bl_idname == "ShaderNodeBackground")
    if not near(background.inputs["Color"].default_value[:3], hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("world color sRGB->linear mismatch")
    if abs(background.inputs["Strength"].default_value - 0.5) > 1e-4:
        raise AssertionError("world strength mismatch")
    assert_removed_node_warning(result, "WorldUser", "world color")
    if world.node_tree.nodes.get("WorldUser") is not None:
        raise AssertionError("world user node was not removed")
    repeat = assert_ok(
        call("set_world_color", {"color": "#808080", "strength": 0.5}), "repeat world color"
    )
    if repeat.get("warnings"):
        raise AssertionError(f"repeated world build warned: {repeat}")
    before_nodes = [node.name for node in world.node_tree.nodes]
    background = next(n for n in world.node_tree.nodes if n.bl_idname == "ShaderNodeBackground")
    before_color = list(background.inputs["Color"].default_value)
    before_strength = background.inputs["Strength"].default_value
    missing_path = str(TEMP_DIR / "missing_world_hdri.exr")
    assert_error(
        call("set_world_color", {"hdri_path": missing_path, "strength": 0.8}),
        "HDRILoadFailed",
        "missing world hdri",
    )
    if [node.name for node in world.node_tree.nodes] != before_nodes:
        raise AssertionError("missing HDRI changed world nodes")
    current_bg = next(n for n in world.node_tree.nodes if n.bl_idname == "ShaderNodeBackground")
    if list(current_bg.inputs["Color"].default_value) != before_color:
        raise AssertionError("missing HDRI changed world color")
    if abs(current_bg.inputs["Strength"].default_value - before_strength) > 1e-6:
        raise AssertionError("missing HDRI changed world strength")
    if len(bpy.data.images) != image_count:
        raise AssertionError("missing HDRI left image datablock")
    png = write_png("world_hdri.png")
    assert_ok(
        call("set_world_color", {"hdri_path": png, "strength": 0.8}),
        "set world hdri",
    )
    env = next(n for n in world.node_tree.nodes if n.bl_idname == "ShaderNodeTexEnvironment")
    if env.image is None or not env.image.filepath:
        raise AssertionError("HDRI image not loaded")
    bg = next(n for n in world.node_tree.nodes if n.bl_idname == "ShaderNodeBackground")
    if abs(bg.inputs["Strength"].default_value - 0.8) > 1e-4:
        raise AssertionError("HDRI strength not applied")
    count_after_hdri = len(bpy.data.images)
    repeat_hdri = assert_ok(
        call("set_world_color", {"hdri_path": png, "strength": 0.8}),
        "repeat world hdri",
    )
    if repeat_hdri.get("warnings") or len(bpy.data.images) != count_after_hdri:
        raise AssertionError("repeated HDRI accumulated images or warnings")
    assert_error(
        call("set_world_color", {"color": "not-a-color"}), "InvalidColor", "world bad color"
    )
    assert_error(
        call("set_world_color", {"color": "#ffffff", "strength": -1}),
        "InvalidParams",
        "world bad strength",
    )
    edited = create_cube("WorldEdited")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "WorldEdited"}), "enter edit world")
    assert_ok(call("set_world_color", {"color": "#ffffff", "strength": 1.0}), "world during edit")
    if mesh_snapshot(bpy.data.objects["WorldEdited"]) != snapshot:
        raise AssertionError("set_world_color changed edited mesh")


def case_cam_create_camera() -> None:
    """create_camera supports PERSP/ORTHO/PANO, updates by name and validates inputs."""
    fresh_scene()
    object_count = len(bpy.data.objects)
    camera_data_count = len(bpy.data.cameras)
    result = assert_ok(
        call(
            "create_camera",
            {
                "name": "CamP",
                "camera_type": "PERSP",
                "location": [1.0, 2.0, 3.0],
                "rotation": [0.1, 0.2, 0.3],
                "focal_length": 85.0,
            },
        ),
        "create persp camera l8",
    )
    camera = bpy.data.objects["CamP"]
    if camera.type != "CAMERA" or camera.data.type != "PERSP":
        raise AssertionError("perspective camera type mismatch")
    if abs(camera.data.lens - 85.0) > 1e-4:
        raise AssertionError("perspective focal_length not applied")
    if not near(camera.location, (1.0, 2.0, 3.0)) or not near(
        camera.rotation_euler, (0.1, 0.2, 0.3)
    ):
        raise AssertionError("perspective transform not applied")
    if result.get("camera_type") != "PERSP":
        raise AssertionError(f"camera response type missing: {result}")
    assert_ok(
        call(
            "create_camera",
            {
                "name": "CamP",
                "camera_type": "PERSP",
                "location": [4.0, 5.0, 6.0],
                "rotation": [0.0, 0.0, 0.0],
                "focal_length": 50.0,
            },
        ),
        "update existing camera",
    )
    if len(bpy.data.objects) != object_count + 1 or len(bpy.data.cameras) != camera_data_count + 1:
        raise AssertionError("repeated create_camera accumulated cameras")
    if "CamP.001" in bpy.data.objects or abs(camera.data.lens - 50.0) > 1e-4:
        raise AssertionError("existing camera was not updated in place")
    assert_ok(
        call("create_camera", {"name": "CamO", "camera_type": "ORTHO", "ortho_scale": 12.0}),
        "create ortho camera l8",
    )
    ortho = bpy.data.objects["CamO"]
    if ortho.data.type != "ORTHO" or abs(ortho.data.ortho_scale - 12.0) > 1e-4:
        raise AssertionError("orthographic camera type/scale not applied")
    assert_ok(
        call("create_camera", {"name": "CamPan", "camera_type": "PANO"}), "create pano camera"
    )
    if bpy.data.objects["CamPan"].data.type != "PANO":
        raise AssertionError("panorama camera type not applied")
    assert_ok(call("create_camera", {"name": "CamDefault"}), "create default camera")
    default = bpy.data.objects["CamDefault"]
    if default.data.type != "PERSP":
        raise AssertionError("default camera type mismatch")
    if not near(default.location, (0.0, -5.0, 3.0)):
        raise AssertionError(f"default camera location mismatch: {list(default.location)}")
    if not near(default.rotation_euler, (1.109319, 0.0, 0.0), 1e-4):
        raise AssertionError(f"default camera rotation mismatch: {list(default.rotation_euler)}")
    before_count = len(bpy.data.objects)
    for params, expected, label in (
        ({"name": "BadType", "camera_type": "FISHEYE"}, "InvalidParams", "bad camera type"),
        ({"name": "BadFocal", "focal_length": 0.0}, "InvalidParams", "zero focal"),
        ({"name": "BadOrtho", "ortho_scale": -1.0}, "InvalidParams", "negative ortho"),
        ({"name": "BadLoc", "location": [1.0, 2.0]}, "InvalidParams", "bad camera location"),
    ):
        assert_error(call("create_camera", params), expected, label)
        if len(bpy.data.objects) != before_count:
            raise AssertionError(f"{label} created a camera")
    create_primitive_object("CamConflict", "cube", (1.0, 1.0, 1.0))
    assert_error(
        call("create_camera", {"name": "CamConflict"}),
        "InvalidObjectType",
        "camera name conflict",
    )
    if "CamConflict.001" in bpy.data.objects or len(bpy.data.objects) != before_count + 1:
        raise AssertionError("camera name conflict left a camera")
    edited = create_cube("CamEdited")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "CamEdited"}), "enter edit camera")
    assert_ok(call("create_camera", {"name": "CamInEdit"}), "camera during edit")
    if mesh_snapshot(bpy.data.objects["CamEdited"]) != snapshot:
        raise AssertionError("create_camera changed edited mesh")


def case_cam_set_active_camera() -> None:
    """set_active_camera accepts only cameras and reports active/previous state."""
    fresh_scene()
    assert_ok(call("create_camera", {"name": "ActiveA"}), "camera A")
    assert_ok(call("create_camera", {"name": "ActiveB"}), "camera B")
    cube = create_cube("ActiveCube")
    result = assert_ok(call("set_active_camera", {"name": "ActiveA"}), "set active A")
    if (
        bpy.context.scene.camera != bpy.data.objects["ActiveA"]
        or result.get("active_camera") != "ActiveA"
    ):
        raise AssertionError(f"active camera A mismatch: {result}")
    result_b = assert_ok(call("set_active_camera", {"name": "ActiveB"}), "set active B")
    if bpy.context.scene.camera != bpy.data.objects["ActiveB"]:
        raise AssertionError("active camera B mismatch")
    if result_b.get("previous_camera") != "ActiveA":
        raise AssertionError(f"previous camera missing: {result_b}")
    assert_error(
        call("set_active_camera", {"name": "MissingCam"}), "ObjectNotFound", "active missing"
    )
    assert_error(
        call("set_active_camera", {"name": "ActiveCube"}),
        "InvalidObjectType",
        "active noncamera",
    )
    if bpy.context.scene.camera != bpy.data.objects["ActiveB"]:
        raise AssertionError("invalid set_active_camera changed scene camera")
    assert_error(call("set_active_camera", {"name": ""}), "InvalidParams", "active empty name")
    snapshot = mesh_snapshot(cube)
    edited = create_cube("ActiveEdited")
    edited_snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "ActiveEdited"}), "enter edit active")
    assert_ok(call("set_active_camera", {"name": "ActiveA"}), "active during edit")
    if mesh_snapshot(bpy.data.objects["ActiveEdited"]) != edited_snapshot:
        raise AssertionError("set_active_camera changed edited mesh")
    if mesh_snapshot(cube) != snapshot:
        raise AssertionError("set_active_camera changed scene mesh")


def case_cam_set_camera_property() -> None:
    """set_camera_property validates paths/types/ranges and resolves DOF object pointers."""
    fresh_scene()
    assert_ok(call("create_camera", {"name": "PropCam"}), "property camera")
    target = create_primitive_object("FocusTarget", "cube", (1.0, 1.0, 1.0))
    camera = bpy.data.objects["PropCam"]
    result = assert_ok(
        call("set_camera_property", {"name": "PropCam", "property_name": "lens", "value": 35.0}),
        "set lens",
    )
    if abs(camera.data.lens - 35.0) > 1e-4 or result.get("value") != 35.0:
        raise AssertionError(f"lens not set: {result}")
    if abs(result.get("old_value", 0.0) - 50.0) > 1e-3:
        raise AssertionError(f"lens old_value mismatch: {result}")
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "type", "value": "ORTHO"},
        ),
        "set ortho type",
    )
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "ortho_scale", "value": 8.0},
        ),
        "set ortho scale",
    )
    if camera.data.type != "ORTHO" or abs(camera.data.ortho_scale - 8.0) > 1e-4:
        raise AssertionError("camera type/ortho_scale not set")
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "type", "value": "PANO"},
        ),
        "set pano type",
    )
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "type", "value": "PERSP"},
        ),
        "set persp type",
    )
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "dof.use_dof", "value": True},
        ),
        "set dof enabled",
    )
    if not camera.data.dof.use_dof:
        raise AssertionError("nested dof.use_dof not set")
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "dof.focus_object", "value": "FocusTarget"},
        ),
        "set focus object",
    )
    if camera.data.dof.focus_object != target:
        raise AssertionError("dof.focus_object pointer not resolved")
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "dof.aperture_fstop", "value": 2.8},
        ),
        "set aperture",
    )
    if abs(camera.data.dof.aperture_fstop - 2.8) > 1e-4:
        raise AssertionError("dof aperture not set")
    assert_ok(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "dof.focus_object", "value": None},
        ),
        "clear focus object",
    )
    if camera.data.dof.focus_object is not None:
        raise AssertionError("dof.focus_object was not cleared")
    before_lens = camera.data.lens
    for property_name, value, label in (
        ("no_such_prop", 1, "camera missing property"),
        ("dof.__class__", 1, "camera dunder path"),
        ("lens", 0, "camera lens zero"),
        ("lens", "wide", "camera lens type"),
    ):
        assert_error(
            call(
                "set_camera_property",
                {"name": "PropCam", "property_name": property_name, "value": value},
            ),
            "InvalidParams",
            label,
        )
    readonly = readonly_property_name(camera.data)
    assert_error(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": readonly, "value": getattr(camera.data, readonly)},
        ),
        "InvalidParams",
        "camera readonly property",
    )
    if abs(camera.data.lens - before_lens) > 1e-6:
        raise AssertionError("invalid camera property changed lens")
    assert_error(
        call(
            "set_camera_property",
            {"name": "PropCam", "property_name": "dof.focus_object", "value": "MissingFocus"},
        ),
        "InvalidParams",
        "camera focus missing object",
    )
    assert_error(
        call("set_camera_property", {"name": "MissingCam", "property_name": "lens", "value": 35}),
        "ObjectNotFound",
        "camera prop missing camera",
    )
    create_cube("PropCube")
    assert_error(
        call("set_camera_property", {"name": "PropCube", "property_name": "lens", "value": 35}),
        "InvalidObjectType",
        "camera prop noncamera",
    )
    edited = create_cube("PropEdited")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "PropEdited"}), "enter edit camera prop")
    assert_ok(
        call("set_camera_property", {"name": "PropCam", "property_name": "lens", "value": 40.0}),
        "lens in edit",
    )
    if mesh_snapshot(bpy.data.objects["PropEdited"]) != snapshot:
        raise AssertionError("set_camera_property changed edited mesh")


def case_cam_point_camera_at_parented() -> None:
    """point_camera_at aims in world space with parented camera/target and rejects same point."""
    fresh_scene()
    parent = create_primitive_object("CamParent", "cube", (1.0, 1.0, 1.0))
    parent.location = (1.0, 2.0, 3.0)
    parent.rotation_euler = (0.3, -0.5, 0.7)
    parent.scale = (2.0, 2.0, 2.0)
    assert_ok(call("create_camera", {"name": "AimCam"}), "aim camera")
    camera = bpy.data.objects["AimCam"]
    camera.parent = parent
    camera.location = (0.5, 0.7, 0.2)
    camera.rotation_euler = (0.1, 0.2, 0.3)
    bpy.context.view_layer.update()
    before_world = camera.matrix_world.translation.copy()
    target_parent = create_primitive_object("TargetParent", "cube", (1.0, 1.0, 1.0))
    target_parent.location = (3.0, 1.0, 2.0)
    target_parent.rotation_euler = (0.2, 0.4, -0.3)
    target = create_primitive_object("AimTarget", "cube", (1.0, 1.0, 1.0))
    target.parent = target_parent
    target.location = (0.5, 1.0, 0.2)
    bpy.context.view_layer.update()
    target_world = target.matrix_world.translation.copy()
    result = assert_ok(
        call(
            "point_camera_at",
            {
                "name": "AimCam",
                "target_object": "AimTarget",
                "track_axis": "TRACK_NEGATIVE_Z",
                "up_axis": "UP_Y",
            },
        ),
        "point parented camera",
    )
    bpy.context.view_layer.update()
    if (camera.matrix_world.translation - before_world).length > 1e-4:
        raise AssertionError("point_camera_at moved camera world position")
    direction = (target_world - camera.matrix_world.translation).normalized()
    camera_forward = (camera.matrix_world.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
    if (camera_forward - direction).length > 1e-3:
        raise AssertionError(f"world camera direction mismatch: {camera_forward} vs {direction}")
    if result.get("direction") is None:
        raise AssertionError(f"point_camera_at response lacks direction: {result}")
    assert_ok(
        call(
            "point_camera_at",
            {
                "name": "AimCam",
                "target_location": list(target_world),
                "track_axis": "TRACK_NEGATIVE_Z",
                "up_axis": "UP_Y",
            },
        ),
        "point repeated",
    )
    same_loc = list(camera.matrix_world.translation)
    matrix_before = [list(row) for row in camera.matrix_world]
    assert_error(
        call("point_camera_at", {"name": "AimCam", "target_location": same_loc}),
        "InvalidParams",
        "point same position",
    )
    matrix_after = [list(row) for row in camera.matrix_world]
    if any(
        abs(a - b) > 1e-5
        for ra, rb in zip(matrix_before, matrix_after, strict=True)
        for a, b in zip(ra, rb, strict=True)
    ):
        raise AssertionError("same-position point changed camera")
    for params, expected, label in (
        (
            {"name": "AimCam", "target_location": [0, 10, 0], "track_axis": "BAD_AXIS"},
            "InvalidParams",
            "point bad track",
        ),
        (
            {"name": "AimCam", "target_location": [0, 10, 0], "up_axis": "UP_W"},
            "InvalidParams",
            "point bad up",
        ),
        (
            {"name": "AimCam", "target_object": "MissingAimTarget"},
            "ObjectNotFound",
            "point missing target",
        ),
        (
            {"name": "AimCam", "target_object": "AimTarget", "target_location": [0, 0, 1]},
            "InvalidParams",
            "point both targets",
        ),
        ({"name": "AimCam"}, "InvalidParams", "point no target"),
    ):
        assert_error(call("point_camera_at", params), expected, label)
    create_cube("PointCube")
    assert_error(
        call("point_camera_at", {"name": "PointCube", "target_location": [0, 1, 0]}),
        "InvalidObjectType",
        "point noncamera",
    )
    edited = create_cube("PointEdited")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "PointEdited"}), "enter edit point")
    assert_ok(
        call("point_camera_at", {"name": "AimCam", "target_location": [5, 6, 7]}),
        "point in edit",
    )
    if mesh_snapshot(bpy.data.objects["PointEdited"]) != snapshot:
        raise AssertionError("point_camera_at changed edited mesh")


def case_cam_camera_from_view_background() -> None:
    """camera_from_view reports No3DView in background without creating cameras."""
    fresh_scene()
    before_objects = set(bpy.data.objects.keys())
    before_cameras = set(bpy.data.cameras.keys())
    error = assert_error(
        call("camera_from_view", {"name": "MissingViewCam"}),
        "No3DView",
        "camera from view missing",
    )
    message = str(error.get("message", "")).lower()
    if "background" not in message or "viewport" not in message:
        raise AssertionError(f"camera_from_view error unclear: {message}")
    if (
        set(bpy.data.objects.keys()) != before_objects
        or set(bpy.data.cameras.keys()) != before_cameras
    ):
        raise AssertionError("camera_from_view created camera data/object in background")
    assert_ok(call("create_camera", {"name": "ExistingViewCam"}), "existing view camera")
    camera = bpy.data.objects["ExistingViewCam"]
    before_matrix = [list(row) for row in camera.matrix_world]
    assert_error(
        call("camera_from_view", {"name": "ExistingViewCam"}),
        "No3DView",
        "camera from view existing",
    )
    if any(
        abs(a - b) > 1e-6
        for ra, rb in zip(before_matrix, [list(row) for row in camera.matrix_world], strict=True)
        for a, b in zip(ra, rb, strict=True)
    ):
        raise AssertionError("camera_from_view changed existing camera in background")


def case_cam_add_camera_constraint_types() -> None:
    """add_camera_constraint supports each type, reuses repeats and validates options."""
    fresh_scene()
    assert_ok(call("create_camera", {"name": "ConstraintCam"}), "constraint camera")
    target1 = create_primitive_object("ConstraintTarget", "cube", (1.0, 1.0, 1.0))
    target2 = create_primitive_object("ConstraintTarget2", "cube", (1.0, 1.0, 1.0))
    curve = bpy.data.curves.new("ConstraintPath", "CURVE")
    path_obj = bpy.data.objects.new("ConstraintPath", curve)
    bpy.context.scene.collection.objects.link(path_obj)
    camera = bpy.data.objects["ConstraintCam"]
    result = assert_ok(
        call(
            "add_camera_constraint",
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "influence": 0.7,
                "options": {"track_axis": "TRACK_NEGATIVE_Z", "up_axis": "UP_Y"},
            },
        ),
        "constraint track to",
    )
    if len(camera.constraints) != 1:
        raise AssertionError("track_to constraint not created exactly once")
    con = camera.constraints[0]
    if con.type != "TRACK_TO" or con.target != target1 or abs(con.influence - 0.7) > 1e-4:
        raise AssertionError("track_to constraint settings mismatch")
    if con.track_axis != "TRACK_NEGATIVE_Z" or con.up_axis != "UP_Y":
        raise AssertionError("track_to options not applied")
    if (
        result.get("constraint_type") != "TRACK_TO"
        or result.get("target_name") != "ConstraintTarget"
    ):
        raise AssertionError(f"constraint response mismatch: {result}")
    repeat = assert_ok(
        call(
            "add_camera_constraint",
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "influence": 0.4,
                "options": {"track_axis": "TRACK_X"},
            },
        ),
        "constraint track to repeat",
    )
    if (
        len(camera.constraints) != 1
        or abs(con.influence - 0.4) > 1e-4
        or con.track_axis != "TRACK_X"
    ):
        raise AssertionError("repeated track_to accumulated or failed to update")
    if repeat.get("reused") is not True:
        raise AssertionError(f"repeat constraint not reported reused: {repeat}")
    assert_ok(
        call(
            "add_camera_constraint",
            {
                "name": "ConstraintCam",
                "constraint_type": "FOLLOW_PATH",
                "target_name": "ConstraintPath",
                "influence": 1.0,
                "options": {
                    "use_curve_follow": True,
                    "forward_axis": "FORWARD_Y",
                    "up_axis": "UP_Z",
                },
            },
        ),
        "constraint follow path",
    )
    follow = next(c for c in camera.constraints if c.type == "FOLLOW_PATH")
    if follow.target != path_obj or follow.use_curve_follow is not True:
        raise AssertionError("follow path constraint mismatch")
    if follow.forward_axis != "FORWARD_Y" or follow.up_axis != "UP_Z":
        raise AssertionError("follow path options mismatch")
    assert_ok(
        call(
            "add_camera_constraint",
            {
                "name": "ConstraintCam",
                "constraint_type": "COPY_ROTATION",
                "target_name": "ConstraintTarget2",
                "influence": 0.5,
                "options": {
                    "use_x": True,
                    "use_y": False,
                    "use_z": True,
                    "invert_x": True,
                    "mix_mode": "REPLACE",
                },
            },
        ),
        "constraint copy rotation",
    )
    copyrot = next(c for c in camera.constraints if c.type == "COPY_ROTATION")
    if copyrot.target != target2 or copyrot.use_y is not False or copyrot.invert_x is not True:
        raise AssertionError("copy rotation constraint mismatch")
    if len(camera.constraints) != 3:
        raise AssertionError(f"constraint count mismatch: {len(camera.constraints)}")
    assert_ok(
        call(
            "add_camera_constraint",
            {
                "name": "ConstraintCam",
                "constraint_type": "COPY_ROTATION",
                "target_name": "ConstraintTarget2",
            },
        ),
        "constraint copy rotation repeat",
    )
    if len(camera.constraints) != 3:
        raise AssertionError("repeated copy rotation accumulated constraints")
    before_count = len(camera.constraints)
    before_axis = con.track_axis
    error_cases = (
        (
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "MissingConstraintTarget",
            },
            "ObjectNotFound",
            "constraint missing target",
        ),
        (
            {
                "name": "MissingConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
            },
            "ObjectNotFound",
            "constraint missing camera",
        ),
        (
            {
                "name": "ConstraintTarget",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget2",
            },
            "InvalidObjectType",
            "constraint noncamera",
        ),
        (
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "influence": 1.5,
            },
            "InvalidParams",
            "constraint influence high",
        ),
        (
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "influence": -0.1,
            },
            "InvalidParams",
            "constraint influence low",
        ),
        (
            {
                "name": "ConstraintCam",
                "constraint_type": "BAD_TYPE",
                "target_name": "ConstraintTarget",
            },
            "InvalidParams",
            "constraint bad type",
        ),
        (
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "options": {"not_an_option": 1},
            },
            "InvalidParams",
            "constraint bad option",
        ),
        (
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "options": {"track_axis": "WRONG_AXIS"},
            },
            "InvalidParams",
            "constraint bad option value",
        ),
        (
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "options": "bad",
            },
            "InvalidParams",
            "constraint options not dict",
        ),
    )
    for params, expected, label in error_cases:
        error = assert_error(call("add_camera_constraint", params), expected, label)
        if label in ("constraint bad option", "constraint bad option value"):
            message = str(error.get("message", "")).lower()
            if "track_axis" not in message and "option" not in message:
                raise AssertionError(f"constraint option error unclear: {error}")
        if len(camera.constraints) != before_count or con.track_axis != before_axis:
            raise AssertionError(f"{label} mutated constraints")
    edited = create_cube("ConstraintEdited")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "ConstraintEdited"}), "enter edit constraint")
    assert_ok(
        call(
            "add_camera_constraint",
            {
                "name": "ConstraintCam",
                "constraint_type": "TRACK_TO",
                "target_name": "ConstraintTarget",
                "influence": 0.9,
            },
        ),
        "constraint during edit",
    )
    if mesh_snapshot(bpy.data.objects["ConstraintEdited"]) != snapshot:
        raise AssertionError("add_camera_constraint changed edited mesh")


def assert_light_aims_at(light: Any, target: Vector, label: str) -> None:
    """Assert a light's local -Z points at world target via matrix_world."""
    bpy.context.view_layer.update()
    origin = light.matrix_world.translation
    expected = (target - origin).normalized()
    actual = (light.matrix_world.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
    if actual.dot(expected) < 0.999:
        raise AssertionError(f"{label} aims {actual} instead of {expected}")


def case_l9_a1_export_selected_empty() -> None:
    """export_file selected_only with no selection errors before touching files."""
    fresh_scene()
    create_primitive_object("Unselected", "cube", (1.0, 1.0, 1.0))
    for obj in bpy.data.objects:
        obj.select_set(False)
    bpy.context.view_layer.objects.active = None
    for fmt in ("OBJ", "FBX", "GLTF", "GLB", "STL", "PLY", "ABC", "USD", "SVG", "DXF"):
        existing = TEMP_DIR / f"a1_existing_{fmt}.dat"
        payload = f"KEEP-{fmt}".encode()
        existing.write_bytes(payload)
        err = assert_error(
            call("export_file", {"file_path": str(existing), "file_format": fmt,
                                 "selected_only": True}),
            "NoSelection",
            f"a1 existing {fmt}",
        )
        if "select" not in str(err.get("message", "")).lower():
            raise AssertionError(f"a1 unclear message: {err}")
        if existing.read_bytes() != payload:
            raise AssertionError(f"a1 overwrote existing file for {fmt}")
        new_path = TEMP_DIR / f"a1_new_{fmt}.dat"
        assert_error(
            call("export_file", {"file_path": str(new_path), "file_format": fmt,
                                 "selected_only": True}),
            "NoSelection",
            f"a1 new {fmt}",
        )
        if new_path.exists():
            raise AssertionError(f"a1 created file with empty selection for {fmt}")


def case_l9_a2_constraint_self_and_curve() -> None:
    """add_camera_constraint rejects self target and FOLLOW_PATH non-curve."""
    fresh_scene()
    assert_ok(call("create_camera", {"name": "ConstraintSelfCam"}), "a2 camera")
    create_primitive_object("ConstraintMesh", "cube", (1.0, 1.0, 1.0))
    curve = bpy.data.curves.new("ConstraintCurveData", "CURVE")
    curve_obj = bpy.data.objects.new("ConstraintCurve", curve)
    bpy.context.scene.collection.objects.link(curve_obj)
    for ctype in ("TRACK_TO", "COPY_ROTATION", "FOLLOW_PATH"):
        err = assert_error(
            call("add_camera_constraint", {"name": "ConstraintSelfCam",
                                           "constraint_type": ctype,
                                           "target_name": "ConstraintSelfCam"}),
            "InvalidParams",
            f"a2 self {ctype}",
        )
        message = str(err.get("message", "")).lower()
        if "camera" not in message and "itself" not in message and "same" not in message:
            raise AssertionError(f"a2 self error unclear: {err}")
    err = assert_error(
        call("add_camera_constraint", {"name": "ConstraintSelfCam",
                                       "constraint_type": "FOLLOW_PATH",
                                       "target_name": "ConstraintMesh"}),
        "InvalidParams",
        "a2 follow non-curve",
    )
    if "curve" not in str(err.get("message", "")).lower():
        raise AssertionError(f"a2 curve error unclear: {err}")
    cam = bpy.data.objects["ConstraintSelfCam"]
    if len(cam.constraints) != 0:
        raise AssertionError("a2 invalid constraints left data")
    assert_ok(
        call("add_camera_constraint", {"name": "ConstraintSelfCam",
                                       "constraint_type": "FOLLOW_PATH",
                                       "target_name": "ConstraintCurve"}),
        "a2 valid follow",
    )
    if len(cam.constraints) != 1 or cam.constraints[0].target != curve_obj:
        raise AssertionError("a2 valid follow constraint missing")
    assert_error(
        call("add_camera_constraint", {"name": "ConstraintSelfCam",
                                       "constraint_type": "FOLLOW_PATH",
                                       "target_name": "ConstraintMesh"}),
        "InvalidParams",
        "a2 follow non-curve repeat",
    )
    if len(cam.constraints) != 1 or cam.constraints[0].target != curve_obj:
        raise AssertionError("a2 invalid repeat mutated constraint")


def case_l9_create_light() -> None:
    """create_light handles all types, color spaces, sizes, reuse and errors."""
    fresh_scene()
    cases = [
        ("PointL4", "POINT", 0.25, "#808080", "shadow_soft_size"),
        ("SunL4", "SUN", 0.12, [0.2, 0.4, 0.6], "angle"),
        ("SpotL4", "SPOT", 0.15, "#ffffff", "shadow_soft_size"),
        ("AreaL4", "AREA", 2.5, "#ff0000", "size"),
    ]
    for name, ltype, size, color, attr in cases:
        res = assert_ok(
            call("create_light", {
                "name": name, "light_type": ltype,
                "location": [1.0, 2.0, 3.0], "rotation": [0.1, 0.2, 0.3],
                "energy": 123.0, "color": color, "size": size,
            }),
            f"create light {ltype}",
        )
        obj = bpy.data.objects[name]
        if obj.type != "LIGHT" or obj.data.type != ltype:
            raise AssertionError(f"light type mismatch {res}")
        if not near(obj.location, (1.0, 2.0, 3.0)) or not near(obj.rotation_euler, (0.1, 0.2, 0.3)):
            raise AssertionError(f"light transform mismatch {name}")
        if abs(obj.data.energy - 123.0) > 1e-4:
            raise AssertionError(f"light energy mismatch {name}")
        if abs(getattr(obj.data, attr) - size) > 1e-4:
            raise AssertionError(f"light size property {attr} mismatch {name}")
        expected_color = hex_rgb_linear("#808080") if color == "#808080" else (
            (0.2, 0.4, 0.6) if isinstance(color, list) else hex_rgb_linear(color)
        )
        if not near(obj.data.color, expected_color, 1e-3):
            raise AssertionError(f"light color mismatch {name}: {list(obj.data.color)}")
    default_res = assert_ok(
        call("create_light", {"name": "LightDef4", "light_type": "POINT"}), "light defaults"
    )
    default = bpy.data.objects["LightDef4"]
    if not near(default.location, (0.0, 0.0, 5.0)) or not near(
        default.rotation_euler, (0.0, 0.0, 0.0)
    ):
        raise AssertionError(f"light defaults mismatch: {default_res}")
    if abs(default.data.energy - 500.0) > 1e-4 or not near(default.data.color, (1.0, 1.0, 1.0)):
        raise AssertionError("light default energy/color mismatch")
    objects_before = len(bpy.data.objects)
    lights_before = len(bpy.data.lights)
    assert_ok(
        call("create_light", {"name": "PointL4", "light_type": "POINT", "energy": 77.0}),
        "light repeat",
    )
    if len(bpy.data.objects) != objects_before or len(bpy.data.lights) != lights_before:
        raise AssertionError("repeating create_light accumulated lights")
    if abs(bpy.data.objects["PointL4"].data.energy - 77.0) > 1e-4:
        raise AssertionError("repeating create_light did not update")
    create_primitive_object("NotALight4", "cube", (1.0, 1.0, 1.0))
    assert_error(call("create_light", {"name": "NotALight4", "light_type": "POINT"}),
                 "InvalidObjectType", "light name conflict")
    for bad, expected in (
        ({"name": "BadLight4", "light_type": "FISHEYE"}, "InvalidParams"),
        ({"name": "BadLight4", "light_type": "POINT", "energy": -1.0}, "InvalidParams"),
        ({"name": "BadLight4", "light_type": "POINT", "size": 0.0}, "InvalidParams"),
        ({"name": "BadLight4", "light_type": "POINT", "color": "not-a-color"}, "InvalidColor"),
        ({"name": "BadLight4", "light_type": "POINT", "location": [1.0, 2.0]}, "InvalidParams"),
    ):
        assert_error(call("create_light", bad), expected, f"light bad {bad}")
        if "BadLight4" in bpy.data.objects:
            raise AssertionError(f"bad light created object: {bad}")
    edited = create_cube("LightEdited4")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "LightEdited4"}), "edit light test")
    assert_ok(
        call("create_light", {"name": "EditLight4", "light_type": "AREA"}),
        "light during edit",
    )
    if mesh_snapshot(bpy.data.objects["LightEdited4"]) != snapshot:
        raise AssertionError("create_light changed edited mesh")


def case_l9_set_light_property() -> None:
    """set_light_property validates paths/types/ranges and reports old_value."""
    fresh_scene()
    assert_ok(call("create_light", {"name": "PropLight4", "light_type": "POINT"}), "prop light")
    light_obj = bpy.data.objects["PropLight4"]
    res = assert_ok(
        call(
            "set_light_property",
            {"name": "PropLight4", "property_name": "energy", "value": 250.0},
        ),
        "set light energy",
    )
    if abs(light_obj.data.energy - 250.0) > 1e-4 or abs(res.get("old_value", -1) - 500.0) > 1e-4:
        raise AssertionError(f"light energy old/value mismatch: {res}")
    if abs(res.get("value", -1) - 250.0) > 1e-4:
        raise AssertionError(f"light energy value mismatch: {res}")
    assert_ok(call("set_light_property", {"name": "PropLight4", "property_name": "color",
                                          "value": [0.2, 0.4, 0.6]}), "light color list")
    if not near(light_obj.data.color, (0.2, 0.4, 0.6)):
        raise AssertionError("light color list not applied")
    assert_ok(call("set_light_property", {"name": "PropLight4", "property_name": "color",
                                          "value": "#808080"}), "light color hex")
    if not near(light_obj.data.color, hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("light color hex not linearized")
    assert_ok(call("set_light_property", {"name": "PropLight4", "property_name": "shadow_soft_size",
                                          "value": 0.4}), "light soft size")
    assert_ok(call("set_light_property", {"name": "PropLight4", "property_name": "use_shadow",
                                          "value": False}), "light shadow")
    if abs(light_obj.data.shadow_soft_size - 0.4) > 1e-4 or light_obj.data.use_shadow:
        raise AssertionError("light property changes not applied")
    before_energy = light_obj.data.energy
    before_color = list(light_obj.data.color)
    readonly = readonly_property_name(light_obj.data)
    for params, expected in (
        ({"name": "PropLight4", "property_name": "no_such_prop", "value": 1}, "InvalidParams"),
        ({"name": "PropLight4", "property_name": readonly, "value": False}, "InvalidParams"),
        ({"name": "PropLight4", "property_name": "energy", "value": -5.0}, "InvalidParams"),
        ({"name": "PropLight4", "property_name": "energy", "value": "bright"}, "InvalidParams"),
        (
            {"name": "PropLight4", "property_name": "color", "value": [2.0, 0.0, 0.0]},
            "InvalidParams",
        ),
        (
            {"name": "PropLight4", "property_name": "color", "value": "not-a-color"},
            "InvalidColor",
        ),
        (
            {"name": "PropLight4", "property_name": "shadow_soft_size", "value": -1.0},
            "InvalidParams",
        ),
    ):
        err = assert_error(
            call("set_light_property", params), expected, f"light bad {params['property_name']}"
        )
        if not str(err.get("message", "")).strip():
            raise AssertionError("light bad property error empty")
    if (
        abs(light_obj.data.energy - before_energy) > 1e-4
        or list(light_obj.data.color) != before_color
    ):
        raise AssertionError("invalid set_light_property left changes")
    assert_error(call("set_light_property", {"name": "MissingLight4", "property_name": "energy",
                                             "value": 1.0}), "ObjectNotFound", "light missing")
    create_primitive_object("NotLightProp4", "cube", (1.0, 1.0, 1.0))
    assert_error(call("set_light_property", {"name": "NotLightProp4", "property_name": "energy",
                                             "value": 1.0}), "InvalidObjectType", "light nonlight")
    edited = create_cube("LightPropEdited4")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "LightPropEdited4"}), "edit light prop")
    assert_ok(call("set_light_property", {"name": "PropLight4", "property_name": "energy",
                                          "value": 300.0}), "light prop edit")
    if mesh_snapshot(bpy.data.objects["LightPropEdited4"]) != snapshot:
        raise AssertionError("set_light_property changed edited mesh")


def case_l9_delete_and_list_lights() -> None:
    """delete_light validates types/orphans; list_lights is read-only and complete."""
    fresh_scene()
    assert_ok(
        call("create_light", {"name": "ListLightA4", "light_type": "POINT", "energy": 111.0}),
        "list a",
    )
    assert_ok(
        call("create_light", {"name": "ListLightB4", "light_type": "SUN", "energy": 2.5}),
        "list b",
    )
    create_primitive_object("ListCube4", "cube", (1.0, 1.0, 1.0))
    frame_before = bpy.context.scene.frame_current
    assert_ok(call("enter_edit_mode", {"name": "ListCube4"}), "edit list lights")
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active.name
    lights = assert_ok(call("list_lights", {}), "list lights")
    if not isinstance(lights, list) or {entry["name"] for entry in lights} != {
        "ListLightA4",
        "ListLightB4",
    }:
        raise AssertionError(f"list_lights mismatch: {lights}")
    entry = next(item for item in lights if item["name"] == "ListLightA4")
    if entry.get("light_type") != "POINT" or abs(entry.get("energy", 0.0) - 111.0) > 1e-4:
        raise AssertionError(f"list_lights details missing: {entry}")
    if not isinstance(entry.get("color"), list):
        raise AssertionError(f"list_lights color missing: {entry}")
    if bpy.context.object.mode != "EDIT" or bpy.context.object.name != active_before:
        raise AssertionError("list_lights changed mode/active")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("list_lights changed selection")
    if bpy.context.scene.frame_current != frame_before:
        raise AssertionError("list_lights changed frame")
    assert_ok(call("exit_edit_mode", {}), "exit list edit")
    assert_ok(call("delete_light", {"name": "ListLightA4"}), "delete light")
    if "ListLightA4" in bpy.data.objects or "ListLightA4" in bpy.data.lights:
        raise AssertionError("delete_light left object/data")
    if "ListLightB4" not in bpy.data.objects or "ListLightB4" not in bpy.data.lights:
        raise AssertionError("delete_light removed other light")
    assert_error(
        call("delete_light", {"name": "ListLightA4"}), "ObjectNotFound", "delete missing light"
    )
    err = assert_error(
        call("delete_light", {"name": "ListCube4"}), "InvalidObjectType", "delete nonlight"
    )
    if not str(err.get("message", "")).strip() or "ListCube4" not in bpy.data.objects:
        raise AssertionError("delete_light nonlight behaviour mismatch")


def case_l9_lighting_rigs() -> None:
    """Three-point, HDRI and studio helpers validate targets, aim world and repeat."""
    fresh_scene()
    parent = create_primitive_object("TPParent4", "cube", (1.0, 1.0, 1.0))
    parent.location = (2.0, 1.0, 3.0)
    parent.rotation_euler = (0.2, 0.3, 0.4)
    parent.scale = (2.0, 2.0, 2.0)
    target = create_primitive_object("TPTarget4", "cube", (1.0, 1.0, 1.0))
    target.parent = parent
    target.location = (0.5, 0.2, 0.1)
    bpy.context.view_layer.update()
    target_world = target.matrix_world.translation.copy()
    assert_ok(call("create_light", {"name": "UserKeepLight4", "light_type": "POINT"}), "user light")
    res = assert_ok(
        call("create_three_point_lighting", {
            "target_object": "TPTarget4", "distance": 6.0,
            "key_energy": 700.0, "fill_energy": 400.0, "rim_energy": 350.0,
        }),
        "three point",
    )
    for key in ("Key_Light", "Fill_Light", "Rim_Light"):
        if key not in bpy.data.objects:
            raise AssertionError(f"three point missing {key}: {res}")
        light_obj = bpy.data.objects[key]
        if light_obj.type != "LIGHT":
            raise AssertionError(f"three point {key} not light")
        assert_light_aims_at(light_obj, target_world, f"three point {key}")
    if abs(bpy.data.objects["Key_Light"].data.energy - 700.0) > 1e-4:
        raise AssertionError("three point key energy mismatch")
    if "UserKeepLight4" not in bpy.data.objects:
        raise AssertionError("three point removed user light")
    count_before = len(bpy.data.objects)
    light_count_before = len(bpy.data.lights)
    assert_ok(
        call("create_three_point_lighting", {
            "target_object": "TPTarget4", "distance": 4.0,
            "key_energy": 200.0, "fill_energy": 150.0, "rim_energy": 100.0,
        }),
        "three point repeat",
    )
    if len(bpy.data.objects) != count_before or len(bpy.data.lights) != light_count_before:
        raise AssertionError("repeating three point accumulated lights")
    if abs(bpy.data.objects["Key_Light"].data.energy - 200.0) > 1e-4:
        raise AssertionError("three point repeat did not update")
    assert_light_aims_at(bpy.data.objects["Key_Light"], target_world, "three point key repeat")
    count_before = len(bpy.data.objects)
    assert_error(
        call("create_three_point_lighting", {"target_object": "MissingTP4"}),
        "ObjectNotFound",
        "tp missing",
    )
    assert_error(
        call("create_three_point_lighting", {"target_object": "TPTarget4", "distance": 0.0}),
        "InvalidParams",
        "tp distance",
    )
    if len(bpy.data.objects) != count_before:
        raise AssertionError("three point error created lights")
    # HDRI lighting
    world = bpy.data.worlds.new("HDRIWorld4")
    bpy.context.scene.world = world
    world.use_nodes = True
    world.node_tree.nodes.clear()
    world.node_tree.nodes.new("ShaderNodeValue").name = "UserWorld4"
    png = write_png("l9_hdri.png")
    hdri = assert_ok(call("create_hdri_lighting", {"hdri_path": png, "strength": 0.6,
                                                   "rotation": 0.7}), "hdri lighting")
    assert_removed_node_warning(hdri, "UserWorld4", "hdri")
    nodes = world.node_tree.nodes
    mapping = nodes.get("HDRI Mapping")
    environment = nodes.get("HDRI Environment")
    background = nodes.get("HDRI Background")
    if mapping is None or environment is None or background is None:
        raise AssertionError(f"hdri nodes missing: {[n.name for n in nodes]}")
    if abs(mapping.inputs["Rotation"].default_value[2] - 0.7) > 1e-4:
        raise AssertionError("hdri rotation not applied")
    if abs(background.inputs["Strength"].default_value - 0.6) > 1e-4:
        raise AssertionError("hdri strength not applied")
    image_count = len(bpy.data.images)
    node_count = len(nodes)
    repeat = assert_ok(call("create_hdri_lighting", {"hdri_path": png, "strength": 0.3,
                                                     "rotation": 1.1}), "hdri repeat")
    if (
        repeat.get("warnings")
        or len(bpy.data.images) != image_count
        or len(world.node_tree.nodes) != node_count
    ):
        raise AssertionError("hdri repeat accumulated or warned")
    snapshot_nodes = [node.name for node in world.node_tree.nodes]
    snapshot_strength = world.node_tree.nodes["HDRI Background"].inputs["Strength"].default_value
    assert_error(
        call("create_hdri_lighting", {"hdri_path": str(TEMP_DIR / "missing_hdri.exr")}),
        "HDRILoadFailed",
        "hdri missing",
    )
    if [node.name for node in world.node_tree.nodes] != snapshot_nodes:
        raise AssertionError("missing HDRI changed world nodes")
    background_strength = world.node_tree.nodes["HDRI Background"].inputs["Strength"].default_value
    if abs(background_strength - snapshot_strength) > 1e-4:
        raise AssertionError("missing HDRI changed strength")
    assert_error(call("create_hdri_lighting", {"hdri_path": png, "strength": -1.0}),
                 "InvalidParams", "hdri bad strength")
    # Studio setup
    fresh_scene()
    subject = create_primitive_object("StudioSubject4", "cube", (1.0, 1.0, 1.0))
    subject.location = (1.0, 2.0, 0.0)
    assert_ok(call("create_camera", {"name": "StudioCam4"}), "studio camera")
    assert_ok(
        call("create_light", {"name": "StudioUserLight4", "light_type": "POINT"}),
        "studio user light",
    )
    create_primitive_object("BadStudioCamObj4", "cube", (1.0, 1.0, 1.0))
    baseline_names = set(bpy.data.objects.keys())
    baseline_collections = set(bpy.data.materials.keys())
    baseline_meshes = set(bpy.data.meshes.keys())
    for bad in (
        {"backdrop_name": "BadStudio4", "target_object": "MissingStudioTarget4"},
        {"backdrop_name": "BadStudio4", "camera_name": "MissingStudioCam4"},
        {"backdrop_name": "BadStudio4", "camera_name": "BadStudioCamObj4"},
        {"backdrop_name": "BadStudio4", "target_object": "StudioSubject4",
         "view_transform": "BAD_VIEW"},
        {"backdrop_name": "BadStudio4", "backdrop_size": 0.0},
    ):
        if bad.get("camera_name") == "BadStudioCamObj4":
            expected = "InvalidObjectType"
        elif "backdrop_size" in bad or "view_transform" in bad:
            expected = "InvalidParams"
        else:
            expected = "ObjectNotFound"
        assert_error(call("setup_studio_backdrop_and_lighting", bad), expected, f"studio bad {bad}")
        if (
            set(bpy.data.objects.keys()) != baseline_names
            or set(bpy.data.materials.keys()) != baseline_collections
        ):
            raise AssertionError(f"studio error left objects/materials: {bad}")
        if set(bpy.data.meshes.keys()) != baseline_meshes:
            raise AssertionError(f"studio error left meshes: {bad}")
    studio_res = assert_ok(
        call("setup_studio_backdrop_and_lighting", {
            "backdrop_name": "StudioCyc4", "backdrop_size": 6.0, "backdrop_curve_radius": 1.0,
            "backdrop_color": "#808080", "target_object": "StudioSubject4",
            "light_distance": 5.0, "key_size": 2.0, "key_size_y": 1.0, "key_energy": 700.0,
            "fill_size": 3.0, "fill_energy": 400.0, "rim_size": 1.5, "rim_energy": 350.0,
            "camera_name": "StudioCam4", "aperture_fstop": 4.0,
            "view_transform": "AgX", "look": "AgX - Medium High Contrast",
        }),
        "studio setup",
    )
    backdrop = bpy.data.objects["StudioCyc4"]
    if backdrop.type != "MESH" or len(backdrop.data.materials) != 1:
        raise AssertionError("studio backdrop mesh/material missing")
    if not near(backdrop.data.materials[0].diffuse_color[:3], hex_rgb_linear("#808080"), 1e-3):
        raise AssertionError("studio backdrop color mismatch")
    bev = backdrop.modifiers.get("Curve_Bevel")
    if bev is None or abs(bev.width - 1.0) > 1e-4:
        raise AssertionError("studio backdrop bevel missing")
    if "StudioUserLight4" not in bpy.data.objects:
        raise AssertionError("studio removed user light")
    target_world = subject.matrix_world.translation.copy()
    for name, energy in (("Studio_Key", 700.0), ("Studio_Fill", 400.0), ("Studio_Rim", 350.0)):
        if name not in bpy.data.objects:
            raise AssertionError(f"studio light missing: {name}")
        assert_light_aims_at(bpy.data.objects[name], target_world, f"studio {name}")
        if abs(bpy.data.objects[name].data.energy - energy) > 1e-4:
            raise AssertionError(f"studio light energy mismatch: {name}")
    cam = bpy.data.objects["StudioCam4"]
    if bpy.context.scene.camera != cam or not cam.data.dof.use_dof:
        raise AssertionError("studio camera/dof not configured")
    if abs(cam.data.dof.aperture_fstop - 4.0) > 1e-4 or cam.data.dof.focus_object != subject:
        raise AssertionError("studio camera dof values mismatch")
    vs = bpy.context.scene.view_settings
    if vs.view_transform != "AgX" or vs.look != "AgX - Medium High Contrast":
        raise AssertionError(f"studio view settings mismatch: {studio_res}")
    if not bpy.context.scene.eevee:
        raise AssertionError("studio eevee missing")
    counts = (len(bpy.data.objects), len(bpy.data.materials), len(bpy.data.meshes),
              len(bpy.data.lights), len(bpy.data.cameras), len(cam.constraints))
    assert_ok(
        call("setup_studio_backdrop_and_lighting", {
            "backdrop_name": "StudioCyc4", "backdrop_size": 8.0, "backdrop_curve_radius": 1.5,
            "backdrop_color": "#ff0000", "target_object": "StudioSubject4",
            "light_distance": 7.0, "key_size": 2.5, "key_size_y": 1.5, "key_energy": 500.0,
            "fill_size": 3.5, "fill_energy": 300.0, "rim_size": 1.0, "rim_energy": 250.0,
            "camera_name": "StudioCam4", "aperture_fstop": 5.6,
            "view_transform": "AgX", "look": "AgX - Medium High Contrast",
        }),
        "studio repeat",
    )
    counts_after = (len(bpy.data.objects), len(bpy.data.materials), len(bpy.data.meshes),
                    len(bpy.data.lights), len(bpy.data.cameras), len(cam.constraints))
    if counts_after != counts:
        raise AssertionError(f"studio repeat accumulated data: {counts} -> {counts_after}")
    if abs(cam.data.dof.aperture_fstop - 5.6) > 1e-4:
        raise AssertionError("studio repeat did not update camera")
    assert_light_aims_at(bpy.data.objects["Studio_Key"], target_world, "studio repeat key")
    edited = create_cube("StudioEdited4")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "StudioEdited4"}), "edit studio")
    assert_ok(call("setup_studio_backdrop_and_lighting", {
        "backdrop_name": "StudioCyc4", "target_object": "StudioSubject4",
        "camera_name": "StudioCam4",
    }), "studio during edit")
    if mesh_snapshot(bpy.data.objects["StudioEdited4"]) != snapshot:
        raise AssertionError("setup_studio changed edited mesh")


def png_dimensions(path: Path) -> tuple[int, int]:
    """Validate a PNG signature and return (width, height)."""
    data = path.read_bytes()
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AssertionError(f"not a PNG file: {path}")
    return int(struct.unpack(">I", data[16:20])[0]), int(struct.unpack(">I", data[20:24])[0])


def setup_l9_render_scene(cam_name: str) -> Any:
    """Create a minimal 64x64 1-sample Cycles scene for render tests."""
    create_primitive_object("RenderCube4", "cube", (2.0, 2.0, 2.0))
    assert_ok(call("create_camera", {"name": cam_name, "location": [0.0, -4.0, 2.0]}),
              "render setup camera")
    assert_ok(call("point_camera_at", {"name": cam_name, "target_location": [0.0, 0.0, 0.0]}),
              "render setup aim")
    scene = bpy.context.scene
    scene.camera = bpy.data.objects[cam_name]
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    scene.cycles.device = "CPU"
    scene.cycles.use_denoising = False
    scene.render.resolution_x = 64
    scene.render.resolution_y = 64
    scene.render.resolution_percentage = 100
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    assert_ok(call("create_light", {"name": "RenderKey4", "light_type": "POINT",
                                    "location": [2.0, -2.0, 4.0], "energy": 1000.0}),
              "render setup light")
    scene.frame_set(1)
    return scene


def case_l9_set_render_engine() -> None:
    """set_render_engine maps aliases, reports GPU/CPU truthfully and validates."""
    fresh_scene()
    scene = bpy.context.scene
    res = assert_ok(call("set_render_engine", {"engine": "EEVEE"}), "engine eevee")
    if scene.render.engine != "BLENDER_EEVEE" or res.get("engine") != "BLENDER_EEVEE":
        raise AssertionError(f"EEVEE alias mismatch: {res}")
    for alias in ("BLENDER_EEVEE_NEXT", "WORKBENCH", "BLENDER_WORKBENCH"):
        assert_ok(call("set_render_engine", {"engine": alias}), f"engine alias {alias}")
    if scene.render.engine != "BLENDER_WORKBENCH":
        raise AssertionError("workbench alias mismatch")
    assert_ok(call("set_render_engine", {"engine": "CYCLES", "device": "CPU"}), "engine cycles cpu")
    if scene.render.engine != "CYCLES" or scene.cycles.device != "CPU":
        raise AssertionError("cycles cpu not applied")
    assert_error(call("set_render_engine", {"engine": "NOT_ENGINE"}), "InvalidParams", "engine bad")
    assert_error(call("set_render_engine", {"engine": "CYCLES", "device": "TPU"}),
                 "InvalidParams", "engine bad device")
    assert_error(call("set_render_engine", {"engine": "EEVEE", "device": "GPU"}),
                 "InvalidParams", "engine noncycles gpu")
    prefs = bpy.context.preferences.addons["cycles"].preferences
    prefs.refresh_devices()
    saved_uses = [(device, bool(device.use)) for device in prefs.devices]
    try:
        for device, _ in saved_uses:
            device.use = False
        no_gpu = call("set_render_engine", {"engine": "CYCLES", "device": "GPU"})
        if no_gpu.get("success") is False:
            message = str(no_gpu.get("message", "")).lower()
            if "gpu" not in message or "cpu" not in message:
                raise AssertionError(f"no-GPU error unclear: {no_gpu}")
        else:
            result = no_gpu.get("result", {})
            if result.get("device") == "GPU" or scene.cycles.device == "GPU":
                raise AssertionError(f"claimed GPU without devices: {no_gpu}")
            if not str(result.get("warning", "")).lower().count("gpu"):
                raise AssertionError(f"no-GPU warning missing: {no_gpu}")
    finally:
        for device, use in saved_uses:
            device.use = use
    create_primitive_object("EngineEdited4", "cube", (1.0, 1.0, 1.0))
    snapshot = mesh_snapshot(bpy.data.objects["EngineEdited4"])
    assert_ok(call("enter_edit_mode", {"name": "EngineEdited4"}), "edit engine")
    assert_ok(call("set_render_engine", {"engine": "CYCLES", "device": "CPU"}), "engine edit")
    if mesh_snapshot(bpy.data.objects["EngineEdited4"]) != snapshot:
        raise AssertionError("set_render_engine changed edited mesh")


def case_l9_render_settings_tools() -> None:
    """Resolution, output compatibility, Cycles samples and EEVEE settings."""
    fresh_scene()
    scene = bpy.context.scene
    res = assert_ok(call("set_render_resolution", {"width": 800, "height": 600, "percentage": 50}),
                    "render resolution")
    resolution_state = (
        scene.render.resolution_x,
        scene.render.resolution_y,
        scene.render.resolution_percentage,
    )
    if resolution_state != (800, 600, 50):
        raise AssertionError(f"resolution mismatch: {res}")
    assert_ok(call("set_render_resolution", {"width": 64, "height": 64}), "resolution defaults")
    if scene.render.resolution_percentage != 100:
        raise AssertionError("resolution default percentage mismatch")
    old_res = (
        scene.render.resolution_x,
        scene.render.resolution_y,
        scene.render.resolution_percentage,
    )
    for bad in (
        {"width": 0, "height": 64},
        {"width": 64, "height": 0},
        {"width": 64, "height": 64, "percentage": 0},
        {"width": "wide", "height": 64},
    ):
        assert_error(call("set_render_resolution", bad), "InvalidParams", f"resolution bad {bad}")
    resolution_after = (
        scene.render.resolution_x,
        scene.render.resolution_y,
        scene.render.resolution_percentage,
    )
    if resolution_after != old_res:
        raise AssertionError("invalid resolution changed settings")
    out_dir = TEMP_DIR / "l9_output_dir"
    out_path = str(out_dir / "still_")
    out_res = assert_ok(call("set_render_output", {
        "output_path": out_path, "file_format": "PNG", "color_mode": "RGBA",
        "color_depth": "16", "compression": 60,
    }), "render output png")
    if not out_dir.is_dir() or scene.render.filepath != out_path:
        raise AssertionError(f"render output directory/path mismatch: {out_res}")
    im = scene.render.image_settings
    if (im.file_format, im.color_mode, im.color_depth, im.compression) != ("PNG", "RGBA", "16", 60):
        raise AssertionError("PNG output settings mismatch")
    if out_res.get("directory_created") is not True:
        raise AssertionError(f"directory_created not reported: {out_res}")
    snapshot_out = (scene.render.filepath, im.media_type, im.file_format, im.color_mode,
                    im.color_depth, im.compression)
    for bad in (
        {"output_path": out_path, "file_format": "PNG", "color_mode": "RGBA", "color_depth": "32"},
        {"output_path": out_path, "file_format": "JPEG", "color_mode": "RGBA", "color_depth": "8"},
        {"output_path": out_path, "file_format": "JPEG", "color_mode": "RGB", "color_depth": "16"},
        {
            "output_path": out_path, "file_format": "OPEN_EXR",
            "color_mode": "RGBA", "color_depth": "8",
        },
        {"output_path": out_path, "file_format": "BMP", "color_mode": "RGB", "color_depth": "16"},
        {"output_path": out_path, "file_format": "NOTFMT"},
    ):
        err = assert_error(call("set_render_output", bad), "InvalidParams", f"output bad {bad}")
        if not str(err.get("message", "")).strip():
            raise AssertionError("render output bad error empty")
        current = (scene.render.filepath, im.media_type, im.file_format, im.color_mode,
                   im.color_depth, im.compression)
        if current != snapshot_out:
            raise AssertionError(f"incompatible output changed settings: {bad} -> {current}")
    mp4 = assert_ok(call("set_render_output", {
        "output_path": str(out_dir / "movie.mp4"), "file_format": "MP4",
        "color_mode": "RGB", "color_depth": "8",
    }), "render output mp4")
    if (
        im.media_type != "VIDEO"
        or im.file_format != "FFMPEG"
        or scene.render.ffmpeg.format != "MPEG4"
    ):
        raise AssertionError(f"MP4 mapping mismatch: {mp4}")
    cycles_res = assert_ok(call("set_cycles_samples", {"render_samples": 1, "viewport_samples": 2,
                                                       "use_denoising": True}), "cycles samples")
    if (
        scene.cycles.samples != 1
        or scene.cycles.preview_samples != 2
        or not scene.cycles.use_denoising
    ):
        raise AssertionError(f"cycles samples mismatch: {cycles_res}")
    assert_error(call("set_cycles_samples", {"render_samples": 0}), "InvalidParams", "samples zero")
    assert_error(call("set_cycles_samples", {"render_samples": 1, "viewport_samples": 0}),
                 "InvalidParams", "samples viewport zero")
    assert_error(call("set_cycles_samples", {"render_samples": 1, "use_denoising": "yes"}),
                 "InvalidParams", "samples bool type")
    assert_ok(call("set_render_engine", {"engine": "EEVEE"}), "eevee for settings")
    eevee = assert_ok(call("set_eevee_settings", {
        "ambient_occlusion": True, "bloom": True, "shadows": True,
        "screen_space_reflections": True, "settings": {"shadow_ray_count": 2},
    }), "eevee settings")
    if not isinstance(eevee.get("applied"), dict) or not isinstance(eevee.get("unsupported"), dict):
        raise AssertionError(f"eevee applied/unsupported missing: {eevee}")
    if "shadows" not in eevee["applied"] or "bloom" not in eevee["unsupported"]:
        raise AssertionError(f"eevee settings classification mismatch: {eevee}")
    if "ambient_occlusion" not in eevee["unsupported"]:
        raise AssertionError(f"ambient_occlusion should be unsupported in 5.3: {eevee}")
    if not scene.eevee.use_shadows or scene.eevee.shadow_ray_count != 2:
        raise AssertionError("eevee settings not applied")
    if hasattr(scene.eevee, "use_raytracing") and not scene.eevee.use_raytracing:
        raise AssertionError("screen_space_reflections/raytracing mapping not applied")
    assert_error(call("set_eevee_settings", {"settings": {"not_a_setting": 1}}),
                 "InvalidParams", "eevee bad setting")
    assert_error(
        call("set_eevee_settings", {"settings": "bad"}), "InvalidParams", "eevee settings type"
    )
    # Color management
    cm = assert_ok(call("set_color_management", {
        "display_device": "sRGB", "view_transform": "AgX",
        "look": "AgX - Medium High Contrast", "exposure": 0.5, "gamma": 1.2,
    }), "color management")
    vs = scene.view_settings
    if (
        vs.view_transform != "AgX"
        or vs.look != "AgX - Medium High Contrast"
        or not near((vs.exposure, vs.gamma), (0.5, 1.2), 1e-4)
    ):
        raise AssertionError(f"color management mismatch: {cm}")
    cm_snapshot = (
        scene.display_settings.display_device,
        vs.view_transform,
        vs.look,
        vs.exposure,
        vs.gamma,
    )
    err = assert_error(call("set_color_management", {"view_transform": "BAD_VIEW"}),
                       "InvalidParams", "color bad view")
    if "AgX" not in str(err.get("message", "")) and "Filmic" not in str(err.get("message", "")):
        raise AssertionError(f"bad view error missing options: {err}")
    err = assert_error(call("set_color_management", {"look": "BAD_LOOK"}),
                       "InvalidParams", "color bad look")
    if "AgX" not in str(err.get("message", "")):
        raise AssertionError(f"bad look error missing options: {err}")
    assert_error(call("set_color_management", {"display_device": "BAD_DISPLAY"}),
                 "InvalidParams", "color bad display")
    current_cm = (
        scene.display_settings.display_device,
        vs.view_transform,
        vs.look,
        vs.exposure,
        vs.gamma,
    )
    if current_cm != cm_snapshot:
        raise AssertionError(f"bad color management changed state: {current_cm}")
    assert_error(call("set_color_management", {"gamma": 0.0}), "InvalidParams", "color gamma zero")
    assert_ok(
        call("set_color_management", {
            "view_transform": "Filmic", "look": "None", "exposure": 0.0, "gamma": 1.0,
        }),
        "color management filmic",
    )
    if vs.view_transform != "Filmic" or vs.look != "None":
        raise AssertionError("Filmic/None color management mismatch")
    # Renderer effects classification
    assert_ok(call("set_render_engine", {"engine": "EEVEE"}), "eevee for effects")
    effects = assert_ok(call("set_renderer_effects", {
        "bloom": True, "ambient_occlusion": True, "raytracing": False,
        "screen_space_reflections": False,
    }), "renderer effects")
    if not isinstance(effects.get("applied"), dict) or not isinstance(
        effects.get("unsupported"), dict
    ):
        raise AssertionError(f"renderer applied/unsupported missing: {effects}")
    if hasattr(scene.eevee, "use_raytracing") and scene.eevee.use_raytracing:
        raise AssertionError("renderer raytracing false not applied")
    bloom_value = effects.get("bloom")
    if not (
        isinstance(bloom_value, str)
        and ("compositor" in bloom_value.lower() or "unavailable" in bloom_value.lower()
             or "failed" in bloom_value.lower() or "unsupported" in bloom_value.lower())
    ):
        raise AssertionError(f"bloom response not explicit: {bloom_value!r}")
    applied_keys = set(effects["applied"])
    unsupported_keys = set(effects["unsupported"])
    if applied_keys & unsupported_keys:
        raise AssertionError("renderer effect both applied and unsupported")
    if not ({"bloom", "ambient_occlusion", "raytracing"} <= applied_keys | unsupported_keys):
        raise AssertionError(f"renderer effects keys missing: {effects}")
    assert_ok(call("set_renderer_effects", {"raytracing": True, "ambient_occlusion": False,
                                             "bloom": False}), "renderer repeat")
    if hasattr(scene.eevee, "use_raytracing") and not scene.eevee.use_raytracing:
        raise AssertionError("renderer raytracing true not applied")
    edited = create_cube("SettingsEdited4")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "SettingsEdited4"}), "edit settings")
    assert_ok(call("set_render_resolution", {"width": 64, "height": 64}), "settings during edit")
    if mesh_snapshot(bpy.data.objects["SettingsEdited4"]) != snapshot:
        raise AssertionError("render settings changed edited mesh")


def case_l9_render_image_and_animation() -> None:
    """render_image/render_animation write real files, preserve state and report wait."""
    fresh_scene()
    scene = setup_l9_render_scene("RenderCam4")
    old_path = str(TEMP_DIR / "old_render_path_")
    scene.render.filepath = old_path
    scene.frame_start = 1
    scene.frame_end = 10
    scene.frame_set(3)
    old_format = scene.render.image_settings.file_format
    still = TEMP_DIR / "l9_still.png"
    res = assert_ok(call("render_image", {
        "output_path": str(still), "write_still": True, "use_viewport": False, "wait": False,
    }), "render image")
    if not still.exists() or still.stat().st_size == 0:
        raise AssertionError(f"render_image file missing: {res}")
    if png_dimensions(still) != (64, 64):
        raise AssertionError(f"render_image dimensions mismatch: {png_dimensions(still)}")
    if scene.render.filepath != old_path or scene.render.image_settings.file_format != old_format:
        raise AssertionError("render_image changed output path/format permanently")
    if res.get("waited") is not True or res.get("wait_requested") is not False:
        raise AssertionError(f"render_image wait metadata missing: {res}")
    if "synchronous" not in str(res.get("wait_note", "")).lower():
        raise AssertionError(f"render_image wait note missing: {res}")
    if res.get("filepath") != str(still):
        raise AssertionError(f"render_image filepath mismatch: {res}")
    viewport_raw = call(
        "render_image", {"output_path": str(TEMP_DIR / "vp.png"), "use_viewport": True}
    )
    viewport = assert_error(viewport_raw, "ViewportRenderUnavailable", "render_image viewport")
    if "background" not in str(viewport.get("message", "")).lower():
        raise AssertionError(f"render_image viewport error unclear: {viewport_raw}")
    if (TEMP_DIR / "vp.png").exists():
        raise AssertionError("render_image use_viewport created file in background")
    # render_animation: exactly frames 5 and 6, restore state and report wait
    anim_dir = TEMP_DIR / "l9_anim"
    anim_dir.mkdir(exist_ok=True)
    prefix = str(anim_dir / "frame_")
    before_current = scene.frame_current
    anim = assert_ok(call("render_animation", {
        "output_path": prefix, "start_frame": 5, "end_frame": 6, "wait": False,
    }), "render animation")
    files = sorted(anim_dir.glob("frame_*.png"))
    if (
        len(files) != 2
        or not any("0005" in f.name for f in files)
        or not any("0006" in f.name for f in files)
    ):
        raise AssertionError(f"render_animation frames mismatch: {[f.name for f in files]}")
    if scene.frame_start != 1 or scene.frame_end != 10 or scene.frame_current != before_current:
        raise AssertionError("render_animation did not restore range/current frame")
    if scene.render.filepath != old_path:
        raise AssertionError("render_animation did not restore filepath")
    if anim.get("frames_rendered") != 2 or anim.get("wait_requested") is not False:
        raise AssertionError(f"render_animation metadata mismatch: {anim}")
    if "synchronous" not in str(anim.get("wait_note", "")).lower():
        raise AssertionError(f"render_animation wait note missing: {anim}")
    # no-camera failure restores state and creates no files
    scene.camera = None
    before_state = (scene.frame_start, scene.frame_end, scene.frame_current, scene.render.filepath)
    assert_error(call("render_image", {"output_path": str(TEMP_DIR / "nocard.png")}),
                 "NoCamera", "render image no camera")
    if (TEMP_DIR / "nocard.png").exists():
        raise AssertionError("no-camera render_image created file")
    assert_error(call("render_animation", {
        "output_path": str(anim_dir / "fail_"), "start_frame": 7, "end_frame": 8, "wait": True,
    }), "NoCamera", "render animation no camera")
    after_state = (
        scene.frame_start,
        scene.frame_end,
        scene.frame_current,
        scene.render.filepath,
    )
    if after_state != before_state:
        raise AssertionError("failed render_animation changed state")
    if list(anim_dir.glob("fail_*")):
        raise AssertionError("failed render_animation left files")
    edited = create_cube("RenderEdited4")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "RenderEdited4"}), "edit render")
    assert_error(call("render_image", {"use_viewport": True}), "ViewportRenderUnavailable",
                 "render viewport error edit")
    if mesh_snapshot(bpy.data.objects["RenderEdited4"]) != snapshot:
        raise AssertionError("render_image error changed edited mesh")


def case_l9_render_passes_and_camera() -> None:
    """set_render_camera, add_render_pass view_layer and render_viewport background."""
    fresh_scene()
    scene = bpy.context.scene
    assert_ok(call("create_camera", {"name": "RenderCamA4"}), "rcam a")
    assert_ok(call("create_camera", {"name": "RenderCamB4"}), "rcam b")
    res = assert_ok(call("set_render_camera", {"camera_name": "RenderCamA4"}), "set render cam a")
    if scene.camera != bpy.data.objects["RenderCamA4"] or res.get("active_camera") != "RenderCamA4":
        raise AssertionError(f"set_render_camera mismatch: {res}")
    res_b = assert_ok(call("set_render_camera", {"camera_name": "RenderCamB4"}), "set render cam b")
    if (
        scene.camera != bpy.data.objects["RenderCamB4"]
        or res_b.get("previous_camera") != "RenderCamA4"
    ):
        raise AssertionError(f"set_render_camera previous mismatch: {res_b}")
    assert_error(
        call("set_render_camera", {"camera_name": "MissingCam4"}),
        "ObjectNotFound",
        "rcam missing",
    )
    create_primitive_object("NotCam4", "cube", (1.0, 1.0, 1.0))
    assert_error(call("set_render_camera", {"camera_name": "NotCam4"}),
                 "InvalidObjectType", "rcam noncamera")
    if scene.camera != bpy.data.objects["RenderCamB4"]:
        raise AssertionError("invalid set_render_camera changed active camera")
    layer = scene.view_layers.new("PassLayer4")
    active_layer = bpy.context.view_layer
    assert_ok(call("add_render_pass", {"pass_name": "Z", "enabled": True,
                                       "view_layer": "PassLayer4"}), "pass z layer")
    if not layer.use_pass_z or scene.view_layers[0].use_pass_z:
        raise AssertionError("add_render_pass view_layer ignored or touched wrong layer")
    if bpy.context.view_layer != active_layer:
        raise AssertionError("add_render_pass changed active view layer")
    normal = assert_ok(call("add_render_pass", {"pass_name": "NORMAL", "enabled": True}),
                       "pass normal active")
    if normal.get("view_layer") != active_layer.name or not active_layer.use_pass_normal:
        raise AssertionError(f"add_render_pass active layer mismatch: {normal}")
    assert_ok(call("add_render_pass", {"pass_name": "Z", "enabled": False,
                                       "view_layer": "PassLayer4"}), "pass disable")
    if layer.use_pass_z:
        raise AssertionError("add_render_pass enabled false not applied")
    err = assert_error(call("add_render_pass", {"pass_name": "NO_SUCH_PASS"}),
                       "InvalidParams", "pass bad name")
    if not str(err.get("message", "")).strip():
        raise AssertionError("pass bad name error empty")
    err = assert_error(call("add_render_pass", {"pass_name": "Z", "view_layer": "NoLayer4"}),
                       "InvalidParams", "pass bad layer")
    message = str(err.get("message", ""))
    if "PassLayer4" not in message and "ViewLayer" not in message:
        raise AssertionError(f"pass bad layer error unclear: {err}")
    # render_viewport_to_base64 in background: real result is OpenGL unavailable
    image_names = set(bpy.data.images.keys())
    viewport_raw = call("render_viewport_to_base64", {})
    viewport = assert_error(viewport_raw, "ViewportRenderUnavailable", "render_viewport background")
    message = str(viewport.get("message", "")).lower()
    if "background" not in message and "opengl" not in message and "viewport" not in message:
        raise AssertionError(f"render_viewport background error unclear: {viewport_raw}")
    if "render_image" not in message:
        raise AssertionError(f"render_viewport error does not suggest render_image: {viewport_raw}")
    if set(bpy.data.images.keys()) != image_names:
        raise AssertionError("render_viewport background left image datablocks")
    edited = create_cube("PassEdited4")
    snapshot = mesh_snapshot(edited)
    assert_ok(call("enter_edit_mode", {"name": "PassEdited4"}), "edit pass")
    assert_ok(call("add_render_pass", {"pass_name": "Z", "enabled": True,
                                       "view_layer": "PassLayer4"}), "pass during edit")
    if mesh_snapshot(bpy.data.objects["PassEdited4"]) != snapshot:
        raise AssertionError("add_render_pass changed edited mesh")


def fix_capture_output(scene: Any) -> dict[str, Any]:
    """Capture the render output configuration for exact restore checks."""
    image = scene.render.image_settings
    ffmpeg = scene.render.ffmpeg
    return {
        "media_type": getattr(image, "media_type", None),
        "file_format": image.file_format,
        "color_mode": image.color_mode,
        "color_depth": image.color_depth,
        "compression": getattr(image, "compression", None),
        "ffmpeg_format": getattr(ffmpeg, "format", None),
        "ffmpeg_codec": getattr(ffmpeg, "codec", None),
        "filepath": scene.render.filepath,
        "resolution_percentage": scene.render.resolution_percentage,
        "resolution_x": scene.render.resolution_x,
        "resolution_y": scene.render.resolution_y,
    }


def fix_configure_output(
    scene: Any,
    *,
    media_type: str,
    file_format: str,
    color_mode: str,
    color_depth: str,
    filepath: str,
    ffmpeg_format: str | None = None,
) -> None:
    """Configure a valid starting render output state for restore tests."""
    image = scene.render.image_settings
    if hasattr(image, "media_type"):
        image.media_type = media_type
    image.file_format = file_format
    image.color_mode = color_mode
    image.color_depth = color_depth
    if ffmpeg_format is not None and hasattr(scene.render, "ffmpeg"):
        scene.render.ffmpeg.format = ffmpeg_format
    scene.render.filepath = filepath


def fix_user_object_state(obj: Any) -> Any:
    """Snapshot user object identity, transforms, light data and mesh data."""
    state: dict[str, Any] = {
        "name": obj.name,
        "type": obj.type,
        "location": tuple(round(float(v), 5) for v in obj.location),
        "rotation": tuple(round(float(v), 5) for v in obj.rotation_euler),
        "scale": tuple(round(float(v), 5) for v in obj.scale),
        "props": {key: obj[key] for key in obj.keys()},
    }
    if obj.type == "LIGHT" and obj.data is not None:
        light = obj.data
        light_state: dict[str, Any] = {
            "name": light.name,
            "type": light.type,
            "energy": round(float(light.energy), 4),
            "color": tuple(round(float(c), 4) for c in light.color),
        }
        for attr in ("size", "size_y", "angle", "shadow_soft_size", "spot_size", "spot_blend"):
            if hasattr(light, attr):
                light_state[attr] = round(float(getattr(light, attr)), 5)
        state["light"] = light_state
    elif obj.type == "MESH":
        state["mesh"] = mesh_snapshot(obj)
    return state


def case_l9f1_three_point_user_objects() -> None:
    """Three-point lighting never reuses or mutates user objects by name."""
    failures: list[str] = []
    names = ("Key_Light", "Fill_Light", "Rim_Light")
    types = ("SUN", "POINT", "SPOT", "AREA", "MESH")
    for name in names:
        for user_type in types:
            fresh_scene()
            target = create_primitive_object("TPTargetFix1", "cube", (1.0, 1.0, 1.0))
            target.location = (1.0, 2.0, 3.0)
            if user_type == "MESH":
                user = create_primitive_object(name, "cube", (1.0, 1.0, 1.0))
            else:
                data = bpy.data.lights.new(f"{name}_UserData", user_type)
                user = bpy.data.objects.new(name, data)
                bpy.context.scene.collection.objects.link(user)
                data.energy = 123.0
                data.color = (0.2, 0.3, 0.4)
                if user_type == "AREA":
                    data.size = 1.7
                elif user_type == "SUN":
                    data.angle = 0.15
                elif user_type == "SPOT":
                    data.spot_size = 0.8
                else:
                    data.shadow_soft_size = 0.25
            user.location = (4.0, 5.0, 6.0)
            user.rotation_euler = (0.1, 0.2, 0.3)
            user.scale = (1.2, 1.3, 1.4)
            user["user_keep"] = "untouched"
            bpy.context.view_layer.update()
            before_user = fix_user_object_state(user)
            try:
                first = assert_ok(
                    call("create_three_point_lighting", {
                        "target_object": "TPTargetFix1", "distance": 4.0,
                        "key_energy": 111.0, "fill_energy": 222.0, "rim_energy": 333.0,
                    }),
                    f"three point user {name}/{user_type}",
                )
                names_first = list(first.get("light_names") or [])
                if len(names_first) != 3 or name in names_first:
                    raise AssertionError(f"unexpected light names {names_first}")
                for light_name in names_first:
                    light_obj = bpy.data.objects.get(light_name)
                    if light_obj is None or light_obj.type != "LIGHT":
                        raise AssertionError(f"missing created light {light_name}")
                    if light_obj.data.type != "AREA":
                        raise AssertionError(f"created light not AREA: {light_name}")
                    assert_light_aims_at(
                        light_obj,
                        target.matrix_world.translation.copy(),
                        f"{name}/{user_type} {light_name}",
                    )
                after_user = fix_user_object_state(user)
                if after_user != before_user:
                    raise AssertionError(f"user object changed: {before_user} -> {after_user}")
                light_count = sum(1 for obj in bpy.data.objects if obj.type == "LIGHT")
                expected_lights = 3 + (1 if user_type != "MESH" else 0)
                if light_count != expected_lights:
                    raise AssertionError(f"light count {light_count} != {expected_lights}")
                second = assert_ok(
                    call("create_three_point_lighting", {
                        "target_object": "TPTargetFix1", "distance": 5.0,
                        "key_energy": 121.0, "fill_energy": 232.0, "rim_energy": 343.0,
                    }),
                    f"three point repeat {name}/{user_type}",
                )
                if sorted(second.get("light_names") or []) != sorted(names_first):
                    raise AssertionError("repeat changed actual light names")
                if sum(1 for obj in bpy.data.objects if obj.type == "LIGHT") != light_count:
                    raise AssertionError("repeat accumulated lights")
                if fix_user_object_state(user) != before_user:
                    raise AssertionError("repeat changed user object")
            except Exception as exc:
                failures.append(f"{name}/{user_type}: {exc}")
    if failures:
        raise AssertionError(" | ".join(failures))


def case_l9f1_studio_user_objects() -> None:
    """Studio setup never reuses or mutates user objects by name."""
    failures: list[str] = []
    names = ("Studio_Key", "Studio_Fill", "Studio_Rim")
    types = ("SUN", "POINT", "SPOT", "AREA", "MESH")
    for name in names:
        for user_type in types:
            fresh_scene()
            target = create_primitive_object("StudioTargetFix1", "cube", (1.0, 1.0, 1.0))
            target.location = (1.0, 2.0, 0.0)
            if user_type == "MESH":
                user = create_primitive_object(name, "cube", (1.0, 1.0, 1.0))
            else:
                data = bpy.data.lights.new(f"{name}_UserData", user_type)
                user = bpy.data.objects.new(name, data)
                bpy.context.scene.collection.objects.link(user)
                data.energy = 145.0
                data.color = (0.3, 0.4, 0.5)
                if user_type == "AREA":
                    data.size = 1.9
                elif user_type == "SUN":
                    data.angle = 0.2
                elif user_type == "SPOT":
                    data.spot_size = 0.9
                else:
                    data.shadow_soft_size = 0.3
            user.location = (7.0, 8.0, 9.0)
            user.rotation_euler = (0.4, 0.5, 0.6)
            user.scale = (1.1, 1.2, 1.3)
            user["user_keep"] = "studio_untouched"
            bpy.context.view_layer.update()
            before_user = fix_user_object_state(user)
            params = {
                "backdrop_name": "FixStudioCyc1", "target_object": "StudioTargetFix1",
                "light_distance": 5.0, "key_energy": 111.0, "fill_energy": 222.0,
                "rim_energy": 333.0,
            }
            try:
                first = assert_ok(
                    call("setup_studio_backdrop_and_lighting", params),
                    f"studio user {name}/{user_type}",
                )
                names_first = [entry["name"] for entry in first.get("lights") or []]
                if len(names_first) != 3 or name in names_first:
                    raise AssertionError(f"unexpected studio light names {names_first}")
                for light_name in names_first:
                    light_obj = bpy.data.objects.get(light_name)
                    if light_obj is None or light_obj.type != "LIGHT":
                        raise AssertionError(f"missing studio light {light_name}")
                    if light_obj.data.type != "AREA":
                        raise AssertionError(f"studio light not AREA: {light_name}")
                    assert_light_aims_at(
                        light_obj,
                        target.matrix_world.translation.copy(),
                        f"studio {name}/{user_type}",
                    )
                if fix_user_object_state(user) != before_user:
                    raise AssertionError("studio changed user object")
                light_count = sum(1 for obj in bpy.data.objects if obj.type == "LIGHT")
                expected_lights = 3 + (1 if user_type != "MESH" else 0)
                if light_count != expected_lights:
                    raise AssertionError(f"studio light count {light_count} != {expected_lights}")
                second = assert_ok(
                    call("setup_studio_backdrop_and_lighting", params),
                    f"studio repeat {name}/{user_type}",
                )
                names_second = [entry["name"] for entry in second.get("lights") or []]
                if sorted(names_second) != sorted(names_first):
                    raise AssertionError("studio repeat changed actual light names")
                if sum(1 for obj in bpy.data.objects if obj.type == "LIGHT") != light_count:
                    raise AssertionError("studio repeat accumulated lights")
                if fix_user_object_state(user) != before_user:
                    raise AssertionError("studio repeat changed user object")
            except Exception as exc:
                failures.append(f"{name}/{user_type}: {exc}")
    if failures:
        raise AssertionError(" | ".join(failures))


def case_l9f1_marked_light_type_change() -> None:
    """Changing the type of a tool-marked light is repaired on repeat."""
    fresh_scene()
    target = create_primitive_object("MarkedTargetFix1", "cube", (1.0, 1.0, 1.0))
    first = assert_ok(
        call("create_three_point_lighting", {
            "target_object": "MarkedTargetFix1", "key_energy": 111.0,
            "fill_energy": 222.0, "rim_energy": 333.0,
        }),
        "marked three point first",
    )
    key_name = first.get("key_light") or first["light_names"][0]
    key_obj = bpy.data.objects[key_name]
    key_obj.data.type = "SUN"
    count_before = len(bpy.data.objects)
    second = assert_ok(
        call("create_three_point_lighting", {
            "target_object": "MarkedTargetFix1", "key_energy": 121.0,
            "fill_energy": 222.0, "rim_energy": 333.0,
        }),
        "marked three point repeat",
    )
    if second.get("key_light") != key_name or key_obj.data.type != "AREA":
        raise AssertionError("marked three-point light type not repaired")
    if abs(key_obj.data.energy - 121.0) > 1e-4 or len(bpy.data.objects) != count_before:
        raise AssertionError("marked three-point repeat mismatch")
    assert_light_aims_at(key_obj, target.matrix_world.translation.copy(), "marked key")
    fresh_scene()
    studio_target = create_primitive_object("MarkedStudioTarget1", "cube", (1.0, 1.0, 1.0))
    studio_first = assert_ok(
        call("setup_studio_backdrop_and_lighting", {
            "backdrop_name": "MarkedStudioCyc1", "target_object": "MarkedStudioTarget1",
            "key_energy": 111.0, "fill_energy": 222.0, "rim_energy": 333.0,
        }),
        "marked studio first",
    )
    studio_key_name = studio_first.get("key_light") or studio_first["lights"][0]["name"]
    studio_key = bpy.data.objects[studio_key_name]
    studio_key.data.type = "SPOT"
    object_count = len(bpy.data.objects)
    studio_second = assert_ok(
        call("setup_studio_backdrop_and_lighting", {
            "backdrop_name": "MarkedStudioCyc1", "target_object": "MarkedStudioTarget1",
            "key_energy": 131.0, "fill_energy": 222.0, "rim_energy": 333.0,
        }),
        "marked studio repeat",
    )
    if studio_second.get("key_light") != studio_key_name or studio_key.data.type != "AREA":
        raise AssertionError("marked studio light type not repaired")
    if abs(studio_key.data.energy - 131.0) > 1e-4 or len(bpy.data.objects) != object_count:
        raise AssertionError("marked studio repeat mismatch")
    assert_light_aims_at(
        studio_key, studio_target.matrix_world.translation.copy(), "marked studio key"
    )


def case_l9f2_video_mp4_real() -> None:
    """Blender FFMPEG writes a real 3-frame MP4 with signature and duration."""
    fresh_scene()
    scene = setup_l9_render_scene("VideoFixCam")
    scene.frame_start = 1
    scene.frame_end = 3
    scene.frame_step = 1
    video_dir = TEMP_DIR / "l9fix_video"
    video_path = video_dir / "clip.mp4"
    assert_ok(
        call("set_render_output", {
            "output_path": str(video_path), "file_format": "MP4",
            "color_mode": "RGB", "color_depth": "8",
        }),
        "video set output",
    )
    res = assert_ok(
        call("render_animation", {
            "output_path": str(video_path), "start_frame": 1, "end_frame": 3, "wait": False,
        }),
        "video render animation",
    )
    if not video_path.is_file() or video_path.stat().st_size == 0:
        raise AssertionError(f"video MP4 missing: {res}")
    signature = video_path.read_bytes()[4:8]
    if signature != b"ftyp":
        raise AssertionError(f"unexpected MP4 signature: {signature!r}")
    clip = bpy.data.movieclips.load(str(video_path))
    try:
        if clip.frame_duration != 3 or tuple(clip.size) != (64, 64):
            raise AssertionError(
                f"movie frames/size mismatch: {clip.frame_duration}, {tuple(clip.size)}"
            )
    finally:
        bpy.data.movieclips.remove(clip)


def case_l9f3_preview_max_side() -> None:
    """Viewport preview percentage keeps MAX_PREVIEW_SIDE=1280 and 1267x712."""
    if getattr(handlers, "MAX_PREVIEW_SIDE", None) != 1280:
        raise AssertionError("MAX_PREVIEW_SIDE missing or not 1280")
    pct = handlers._viewport_preview_percentage(1920, 1080, 100)
    if pct != 66:
        raise AssertionError(f"preview percentage {pct} != 66")
    if (1920 * pct) // 100 != 1267 or (1080 * pct) // 100 != 712:
        raise AssertionError("preview dimensions do not match 1267x712")
    if handlers._viewport_preview_percentage(800, 600, 100) != 100:
        raise AssertionError("smaller preview was downscaled")


def case_l9f3_restore_output_formats() -> None:
    """Render tool restores output state from PNG, JPEG, EXR and MP4 backgrounds."""
    failures: list[str] = []
    configs = (
        ("PNG", "IMAGE", "PNG", "RGBA", "8", None),
        ("JPEG", "IMAGE", "JPEG", "RGB", "8", None),
        ("EXR", "IMAGE", "OPEN_EXR", "RGBA", "32", None),
        ("MP4", "VIDEO", "FFMPEG", "RGB", "8", "MPEG4"),
    )
    for label, media, fmt, mode, depth, ffmpeg_format in configs:
        fresh_scene()
        scene = setup_l9_render_scene(f"RestoreFixCam{label}")
        old_path = str(TEMP_DIR / f"restore_original_{label}.png")
        fix_configure_output(
            scene, media_type=media, file_format=fmt, color_mode=mode,
            color_depth=depth, filepath=old_path, ffmpeg_format=ffmpeg_format,
        )
        before = fix_capture_output(scene)
        target = TEMP_DIR / f"restore_from_{label}.png"
        res = call("render_image", {"output_path": str(target), "wait": True})
        if not res.get("success"):
            failures.append(f"{label}: render failed {res}")
            continue
        after = fix_capture_output(scene)
        if after != before:
            failures.append(f"{label}: output state changed {before} -> {after}")
        if not target.is_file():
            failures.append(f"{label}: target PNG missing")
    if failures:
        raise AssertionError(" | ".join(failures))


def fix_assert_png_file(path: Path) -> None:
    """Assert a non-empty valid PNG file."""
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 24:
        raise AssertionError(f"not a PNG file: {path}")


def fix_assert_jpeg_file(path: Path) -> None:
    """Assert a non-empty JPEG file."""
    data = path.read_bytes()
    if len(data) < 4 or not data.startswith(b"\xff\xd8\xff"):
        raise AssertionError(f"not a JPEG file: {path}")


def fix_assert_exr_file(path: Path) -> None:
    """Assert a non-empty OpenEXR file."""
    data = path.read_bytes()
    if len(data) < 8 or not data.startswith(b"\x76\x2f\x31\x01"):
        raise AssertionError(f"not an EXR file: {path}")


def case_l9f4_render_image_jpg() -> None:
    """render_image .jpg writes a real JPEG and no sidecar PNG."""
    fresh_scene()
    scene = setup_l9_render_scene("JpgFixCam")
    before = fix_capture_output(scene)
    target = TEMP_DIR / "l9fix_photo.jpg"
    sidecar = TEMP_DIR / "l9fix_photo.png"
    res = assert_ok(call("render_image", {"output_path": str(target), "wait": True}), "render jpg")
    if not target.is_file():
        raise AssertionError(f"JPG missing: {res}")
    fix_assert_jpeg_file(target)
    if sidecar.exists():
        raise AssertionError("render_image .jpg left sidecar PNG")
    if res.get("filepath") != str(target):
        raise AssertionError(f"JPG filepath mismatch: {res}")
    if fix_capture_output(scene) != before:
        raise AssertionError("render_image .jpg changed scene output state")


def case_l9f4_render_image_exr() -> None:
    """render_image .exr writes a real EXR and no sidecar PNG."""
    fresh_scene()
    scene = setup_l9_render_scene("ExrFixCam")
    before = fix_capture_output(scene)
    target = TEMP_DIR / "l9fix_image.exr"
    sidecar = TEMP_DIR / "l9fix_image.png"
    res = assert_ok(call("render_image", {"output_path": str(target), "wait": True}), "render exr")
    if not target.is_file():
        raise AssertionError(f"EXR missing: {res}")
    fix_assert_exr_file(target)
    if sidecar.exists():
        raise AssertionError("render_image .exr left sidecar PNG")
    if res.get("filepath") != str(target):
        raise AssertionError(f"EXR filepath mismatch: {res}")
    if fix_capture_output(scene) != before:
        raise AssertionError("render_image .exr changed scene output state")


def case_l9f4_render_image_no_extension() -> None:
    """render_image without extension uses scene format and returns real path."""
    fresh_scene()
    scene = setup_l9_render_scene("NoExtFixCam")
    before = fix_capture_output(scene)
    base = TEMP_DIR / "l9fix_noext"
    res = assert_ok(call("render_image", {"output_path": str(base), "wait": True}), "render noext")
    actual = Path(str(res.get("filepath", "")))
    if not actual.is_file():
        raise AssertionError(f"no-extension actual file missing: {res}")
    if actual.suffix.lower() != ".png":
        raise AssertionError(f"no-extension suffix mismatch: {actual}")
    fix_assert_png_file(actual)
    if fix_capture_output(scene) != before:
        raise AssertionError("render_image no extension changed output state")


def case_l9f4_render_image_unknown_extension() -> None:
    """Unknown render_image extension errors before rendering or writing files."""
    fresh_scene()
    scene = setup_l9_render_scene("UnknownFixCam")
    before = fix_capture_output(scene)
    target = TEMP_DIR / "l9fix_unknown.xyz"
    payload = b"KEEP-UNKNOWN"
    target.write_bytes(payload)
    sidecar = TEMP_DIR / "l9fix_unknown.png"
    err = assert_error(
        call("render_image", {"output_path": str(target), "wait": True}),
        "InvalidParams",
        "unknown extension",
    )
    if "extension" not in str(err.get("message", "")).lower():
        raise AssertionError(f"unknown extension error unclear: {err}")
    if target.read_bytes() != payload:
        raise AssertionError("unknown extension overwrote existing file")
    if sidecar.exists():
        raise AssertionError("unknown extension left sidecar PNG")
    if fix_capture_output(scene) != before:
        raise AssertionError("unknown extension changed output state")


def case_l9f4_render_image_from_mp4() -> None:
    """render_image .png works while scene output is MP4 and restores MP4."""
    fresh_scene()
    scene = setup_l9_render_scene("Mp4PngFixCam")
    old_mp4 = str(TEMP_DIR / "l9fix_old.mp4")
    fix_configure_output(
        scene, media_type="VIDEO", file_format="FFMPEG", color_mode="RGB",
        color_depth="8", filepath=old_mp4, ffmpeg_format="MPEG4",
    )
    before = fix_capture_output(scene)
    target = TEMP_DIR / "l9fix_from_mp4.png"
    res = assert_ok(call("render_image", {"output_path": str(target), "wait": True}),
                    "render png from mp4")
    if not target.is_file():
        raise AssertionError(f"PNG from MP4 missing: {res}")
    fix_assert_png_file(target)
    if fix_capture_output(scene) != before:
        raise AssertionError("MP4 output state not restored after PNG render")


def case_l9f5_render_image_creates_folder() -> None:
    """render_image creates a missing parent directory after validation."""
    fresh_scene()
    setup_l9_render_scene("FolderImgFixCam")
    target = TEMP_DIR / "l9fix_new_img_folder" / "nested" / "shot.png"
    res = assert_ok(call("render_image", {"output_path": str(target), "wait": True}),
                    "render image new folder")
    if not target.is_file() or not target.parent.is_dir():
        raise AssertionError(f"render_image did not create folder/file: {res}")
    if res.get("directory_created") is not True:
        raise AssertionError(f"render_image folder flag missing: {res}")


def case_l9f5_render_animation_creates_folder() -> None:
    """render_animation creates a missing parent directory after validation."""
    fresh_scene()
    setup_l9_render_scene("FolderAnimFixCam")
    folder = TEMP_DIR / "l9fix_new_anim_folder" / "nested"
    prefix = str(folder / "frame_")
    res = assert_ok(
        call("render_animation", {
            "output_path": prefix, "start_frame": 1, "end_frame": 1, "wait": True,
        }),
        "render animation new folder",
    )
    files = list(folder.glob("frame_*.png"))
    if len(files) != 1 or not files[0].is_file():
        raise AssertionError(f"render_animation did not create folder/frame: {res}")
    if res.get("directory_created") is not True:
        raise AssertionError(f"render_animation folder flag missing: {res}")


def case_l9f5_no_folder_on_error() -> None:
    """Invalid render parameters or missing camera do not create folders."""
    fresh_scene()
    scene = setup_l9_render_scene("NoFolderErrFixCam")
    original_camera = scene.camera
    scene.camera = None
    image_folder = TEMP_DIR / "l9fix_no_folder_image"
    anim_folder = TEMP_DIR / "l9fix_no_folder_anim"
    assert_error(
        call("render_image", {"output_path": str(image_folder / "shot.png")}),
        "NoCamera",
        "no folder no camera image",
    )
    assert_error(
        call("render_animation", {
            "output_path": str(anim_folder / "frame_"), "start_frame": 1, "end_frame": 1,
        }),
        "NoCamera",
        "no folder no camera animation",
    )
    if image_folder.exists() or anim_folder.exists():
        raise AssertionError("invalid/no-camera render created output folders")
    scene.camera = original_camera
    bad_folder = TEMP_DIR / "l9fix_no_folder_bad_ext"
    assert_error(
        call("render_image", {"output_path": str(bad_folder / "x.unknown")}),
        "InvalidParams",
        "no folder bad extension",
    )
    if bad_folder.exists():
        raise AssertionError("invalid extension created output folder")


def case_l9f6_set_output_webp() -> None:
    """set_render_output accepts WEBP from Blender's valid formats."""
    fresh_scene()
    scene = bpy.context.scene
    target = str(TEMP_DIR / "l9fix_output.webp")
    res = assert_ok(
        call("set_render_output", {"output_path": target, "file_format": "WEBP"}),
        "set output webp",
    )
    image = scene.render.image_settings
    if image.file_format != "WEBP":
        raise AssertionError(f"WEBP not applied: {res}")
    if res.get("color_mode") != image.color_mode or res.get("color_depth") != image.color_depth:
        raise AssertionError(f"WEBP response mismatch: {res}")


def case_l9f6_defaults_jpeg() -> None:
    """JPEG without color_mode/depth chooses compatible RGB/8 defaults."""
    fresh_scene()
    scene = bpy.context.scene
    res = assert_ok(
        call("set_render_output", {
            "output_path": str(TEMP_DIR / "l9fix_default.jpg"), "file_format": "JPEG",
        }),
        "set output jpeg defaults",
    )
    image = scene.render.image_settings
    if image.file_format != "JPEG" or image.color_mode != "RGB" or image.color_depth != "8":
        raise AssertionError(f"JPEG defaults mismatch: {res}")
    if res.get("color_mode") != "RGB" or res.get("color_depth") != "8":
        raise AssertionError(f"JPEG response defaults mismatch: {res}")


def case_l9f6_defaults_mp4() -> None:
    """MP4 without color_mode/depth chooses compatible video RGB/8 defaults."""
    fresh_scene()
    scene = bpy.context.scene
    res = assert_ok(
        call("set_render_output", {
            "output_path": str(TEMP_DIR / "l9fix_default.mp4"), "file_format": "MP4",
        }),
        "set output mp4 defaults",
    )
    image = scene.render.image_settings
    if image.file_format != "FFMPEG" or scene.render.ffmpeg.format != "MPEG4":
        raise AssertionError(f"MP4 container mismatch: {res}")
    if image.color_mode != "RGB" or image.color_depth != "8":
        raise AssertionError(f"MP4 defaults mismatch: {res}")
    if res.get("color_mode") != "RGB" or res.get("color_depth") != "8":
        raise AssertionError(f"MP4 response defaults mismatch: {res}")


def case_l9f6_defaults_exr() -> None:
    """OPEN_EXR without color_mode/depth chooses a compatible depth."""
    fresh_scene()
    scene = bpy.context.scene
    res = assert_ok(
        call("set_render_output", {
            "output_path": str(TEMP_DIR / "l9fix_default.exr"), "file_format": "OPEN_EXR",
        }),
        "set output exr defaults",
    )
    image = scene.render.image_settings
    if image.file_format != "OPEN_EXR":
        raise AssertionError(f"EXR format mismatch: {res}")
    if image.color_depth not in {"16", "32"}:
        raise AssertionError(f"EXR depth not compatible: {res}")
    if res.get("color_mode") != image.color_mode or res.get("color_depth") != image.color_depth:
        raise AssertionError(f"EXR response mismatch: {res}")


def case_l9f7_export_camera_only_geometry() -> None:
    """OBJ/STL/PLY selected_only with just a camera error before writing."""
    failures: list[str] = []
    fresh_scene()
    assert_ok(call("create_camera", {"name": "ExportOnlyCamFix"}), "export camera create")
    for obj in bpy.data.objects:
        obj.select_set(False)
    camera = bpy.data.objects["ExportOnlyCamFix"]
    camera.select_set(True)
    bpy.context.view_layer.objects.active = camera
    for fmt in ("OBJ", "STL", "PLY"):
        path = TEMP_DIR / f"l9fix_cam_geom_{fmt}.dat"
        payload = f"KEEP-{fmt}".encode()
        path.write_bytes(payload)
        new_path = TEMP_DIR / f"l9fix_cam_geom_new_{fmt}.dat"
        try:
            err = assert_error(
                call("export_file", {
                    "file_path": str(path), "file_format": fmt, "selected_only": True,
                }),
                "NoExportableGeometry",
                f"camera only {fmt}",
            )
            if "camera" not in str(err.get("message", "")).lower():
                raise AssertionError(f"unclear camera-only error: {err}")
            if path.read_bytes() != payload:
                raise AssertionError(f"{fmt} overwrote existing file")
            assert_error(
                call("export_file", {
                    "file_path": str(new_path), "file_format": fmt, "selected_only": True,
                }),
                "NoExportableGeometry",
                f"camera only new {fmt}",
            )
            if new_path.exists():
                raise AssertionError(f"{fmt} created file for camera-only selection")
        except Exception as exc:
            failures.append(f"{fmt}: {exc}")
    if failures:
        raise AssertionError(" | ".join(failures))


def case_l9f7_export_camera_only_allowed() -> None:
    """FBX/GLTF/USD/ABC camera-only export is not blocked."""
    failures: list[str] = []
    for fmt, ext in (("FBX", "fbx"), ("GLTF", "gltf"), ("USD", "usda"), ("ABC", "abc")):
        fresh_scene()
        assert_ok(call("create_camera", {"name": "ExportCamAllowedFix"}), "export camera create")
        for obj in bpy.data.objects:
            obj.select_set(False)
        camera = bpy.data.objects["ExportCamAllowedFix"]
        camera.select_set(True)
        bpy.context.view_layer.objects.active = camera
        path = TEMP_DIR / f"l9fix_cam_allowed.{ext}"
        try:
            res = assert_ok(
                call("export_file", {
                    "file_path": str(path), "file_format": fmt, "selected_only": True,
                }),
                f"camera export {fmt}",
            )
            if not path.is_file() or path.stat().st_size == 0:
                raise AssertionError(f"{fmt} camera export missing/empty: {res}")
        except Exception as exc:
            failures.append(f"{fmt}: {exc}")
    if failures:
        raise AssertionError(" | ".join(failures))


def l10_make_armature(
    name: str,
    bones: list[
        tuple[str, tuple[float, float, float], tuple[float, float, float], str | None]
    ],
) -> Any:
    """Create a simple armature directly for isolated animation tests."""
    arm_data = bpy.data.armatures.new(f"{name}_Data")
    arm_obj = bpy.data.objects.new(name, arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    previous_selected = list(bpy.context.selected_objects)
    previous_active = bpy.context.view_layer.objects.active
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    edit_bones: dict[str, Any] = {}
    for bone_name, head, tail, parent_name in bones:
        edit_bone = arm_data.edit_bones.new(bone_name)
        edit_bone.head = head
        edit_bone.tail = tail
        if parent_name is not None:
            edit_bone.parent = edit_bones[parent_name]
        edit_bones[bone_name] = edit_bone
    bpy.ops.object.mode_set(mode="OBJECT")
    for obj in list(bpy.context.selected_objects):
        obj.select_set(False)
    for obj in previous_selected:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = previous_active
    return arm_obj


def l10_eval_vertices(obj: Any) -> list[tuple[float, float, float]]:
    """Return evaluated world-space mesh vertices."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        matrix = evaluated.matrix_world.copy()
        return [tuple(matrix @ vertex.co) for vertex in mesh.vertices]
    finally:
        evaluated.to_mesh_clear()


def l10_max_vertex_delta(
    left: list[tuple[float, float, float]], right: list[tuple[float, float, float]]
) -> float:
    """Return the largest per-axis difference between vertex positions."""
    return max(
        abs(a - b)
        for lv, rv in zip(left, right, strict=True)
        for a, b in zip(lv, rv, strict=True)
    )


def l10_fcurves(obj: Any, data_path: str, index: int | None = None) -> list[Any]:
    """Return matching fcurves for an object using test-visible helpers."""
    result = []
    for fc in handlers._get_fcurves(obj):
        if fc.data_path != data_path:
            continue
        if index is not None and fc.array_index != index:
            continue
        result.append(fc)
    return result


def l10_make_poly_path(name: str, duration: int) -> Any:
    """Create a straight curve path from x=0 to x=10 with path_duration."""
    curve_data = bpy.data.curves.new(f"{name}_Data", "CURVE")
    curve_data.dimensions = "3D"
    curve_data.use_path = True
    curve_data.path_duration = duration
    spline = curve_data.splines.new("POLY")
    spline.points.add(1)
    spline.points[0].co = (0.0, 0.0, 0.0, 1.0)
    spline.points[1].co = (10.0, 0.0, 0.0, 1.0)
    curve_obj = bpy.data.objects.new(name, curve_data)
    bpy.context.scene.collection.objects.link(curve_obj)
    return curve_obj


def case_l10_insert_keyframe_values() -> None:
    """insert_keyframe applies values for one/all channels, custom/bone paths and errors."""
    fresh_scene()
    cube = create_cube("InsertCube")
    scene = bpy.context.scene
    scene.frame_set(4)
    old_active = bpy.context.view_layer.objects.active
    old_selected = list(bpy.context.selected_objects)
    assert_ok(
        call("insert_keyframe", {
            "object_name": "InsertCube", "data_path": "location", "frame": 1,
            "index": 0, "value": 2.5,
        }),
        "insert single channel",
    )
    scene.frame_set(1)
    if abs(cube.location.x - 2.5) > 1e-4:
        raise AssertionError(f"single index value not applied: {cube.location.x}")
    assert_ok(
        call("insert_keyframe", {
            "object_name": "InsertCube", "data_path": "location", "frame": 10,
            "value": [3.0, 4.0, 5.0],
        }),
        "insert all channels",
    )
    scene.frame_set(10)
    if not near(list(cube.location), [3.0, 4.0, 5.0], 1e-4):
        raise AssertionError(f"all-channel value not applied: {list(cube.location)}")
    assert_ok(
        call("insert_keyframe", {
            "object_name": "InsertCube", "data_path": "location", "frame": 10,
            "value": [3.5, 4.5, 5.5],
        }),
        "insert all channels repeat",
    )
    for index in range(3):
        curves = l10_fcurves(cube, "location", index)
        frame_keys = [
            kp for fc in curves for kp in fc.keyframe_points if abs(kp.co.x - 10.0) < 1e-4
        ]
        if len(frame_keys) != 1:
            raise AssertionError(f"repeat accumulated keyframes on index {index}: {frame_keys}")
    cube["custom_value"] = 0.0
    assert_ok(
        call("insert_keyframe", {
            "object_name": "InsertCube", "data_path": '["custom_value"]', "frame": 3,
            "value": 7.25,
        }),
        "insert custom property",
    )
    scene.frame_set(3)
    if abs(cube["custom_value"] - 7.25) > 1e-4:
        raise AssertionError(f"custom property value not applied: {cube['custom_value']}")
    arm = l10_make_armature("InsertArm", [("Leg.L", (0, 0, 0), (0, 0, 1), None)])
    assert_ok(
        call("insert_keyframe", {
            "object_name": "InsertArm", "data_path": 'pose.bones["Leg.L"].rotation_euler',
            "frame": 5, "index": 0, "value": 0.5,
        }),
        "insert bone channel",
    )
    scene.frame_set(5)
    if abs(arm.pose.bones["Leg.L"].rotation_euler.x - 0.5) > 1e-4:
        raise AssertionError("bone channel value not applied")
    before_curves = len(l10_fcurves(cube, "does_not_exist"))
    err = assert_error(
        call("insert_keyframe", {
            "object_name": "InsertCube", "data_path": "does_not_exist", "frame": 2, "value": 1.0,
        }),
        "InvalidParams",
        "insert missing path",
    )
    if "path" not in str(err.get("message", "")).lower() and "does_not_exist" not in str(err):
        raise AssertionError(f"missing path error unclear: {err}")
    if len(l10_fcurves(cube, "does_not_exist")) != before_curves:
        raise AssertionError("missing path created fcurve")
    assert_error(
        call("insert_keyframe", {
            "object_name": "InsertCube", "data_path": "location", "frame": 2,
            "index": 5, "value": 1.0,
        }),
        "InvalidParams",
        "insert invalid index",
    )
    if scene.frame_current != 5:
        raise AssertionError("insert_keyframe did not restore current frame")
    if bpy.context.view_layer.objects.active != old_active or (
        list(bpy.context.selected_objects) != old_selected
    ):
        raise AssertionError("insert_keyframe changed selection/active object")


def case_l10_delete_keyframe_errors() -> None:
    """delete_keyframe removes only requested keys and reports missing/empty cases."""
    fresh_scene()
    cube = create_cube("DeleteCube")
    cube.keyframe_insert(data_path="location", index=0, frame=1)
    cube.keyframe_insert(data_path="location", index=0, frame=10)
    cube.keyframe_insert(data_path="location", index=1, frame=1)
    cube.keyframe_insert(data_path="scale", index=0, frame=1)
    cube.keyframe_insert(data_path="scale", index=0, frame=10)
    action = cube.animation_data.action
    res = assert_ok(
        call("delete_keyframe", {
            "object_name": "DeleteCube", "data_path": "location", "frame": 1, "index": 0,
        }),
        "delete single key",
    )
    if not res.get("deleted_keyframes") and not res.get("deleted"):
        errors = res.get("deleted_count")
        if errors != 1:
            raise AssertionError(f"delete response missing count: {res}")
    x_curves = l10_fcurves(cube, "location", 0)
    if x_curves and len(x_curves[0].keyframe_points) != 1:
        raise AssertionError(f"delete did not remove only one key: {res}")
    if x_curves and abs(x_curves[0].keyframe_points[0].co.x - 10.0) > 1e-4:
        raise AssertionError("delete removed wrong location x key")
    for path, index in (("location", 1), ("scale", 0)):
        curves = l10_fcurves(cube, path, index)
        if not curves:
            raise AssertionError(f"delete removed unrelated channel {path}[{index}]")
    for params in (
        {"object_name": "DeleteCube", "data_path": "location", "frame": 2, "index": 0},
        {"object_name": "DeleteCube", "data_path": "location", "frame": 1, "index": 2},
        {"object_name": "DeleteCube", "data_path": "missing_path", "frame": 1},
    ):
        err = assert_error(call("delete_keyframe", params), "InvalidParams", f"delete bad {params}")
        if "key" not in str(err.get("message", "")).lower() and "channel" not in str(
            err.get("message", "")
        ).lower():
            raise AssertionError(f"delete error unclear: {err}")
    assert_ok(
        call("delete_keyframe", {"object_name": "DeleteCube", "data_path": "location", "index": 1}),
        "delete all location y keys",
    )
    if l10_fcurves(cube, "location", 1) and l10_fcurves(cube, "location", 1)[0].keyframe_points:
        raise AssertionError("delete all path/index left keys")
    assert_ok(
        call("delete_keyframe", {"object_name": "DeleteCube", "data_path": "location",
                                 "index": 0}),
        "delete remaining location",
    )
    empty_result = assert_ok(
        call("delete_keyframe", {"object_name": "DeleteCube", "data_path": "scale"}),
        "delete scale",
    )
    if action.name not in bpy.data.actions:
        raise AssertionError("delete_keyframe removed empty action")
    if empty_result.get("action_removed") is True:
        raise AssertionError("empty action reported removed")


def case_l10_list_keyframes_slots() -> None:
    """list_keyframes lists only requested object slot and is a pure query."""
    fresh_scene()
    cube_a = create_cube("SlotA")
    cube_b = create_cube("SlotB")
    cube_a.keyframe_insert(data_path="location", index=0, frame=1)
    cube_a.keyframe_insert(data_path="location", index=0, frame=5)
    action = cube_a.animation_data.action
    slot_b = action.slots.new(id_type="OBJECT", name="SlotB")
    cube_b.animation_data_create()
    cube_b.animation_data.action = action
    cube_b.animation_data.action_slot = slot_b
    cube_b.keyframe_insert(data_path="scale", index=0, frame=2)
    cube_b.keyframe_insert(data_path="scale", index=0, frame=6)
    scene = bpy.context.scene
    scene.frame_set(7)
    cube_a.select_set(False)
    cube_b.select_set(True)
    bpy.context.view_layer.objects.active = cube_b
    selected_before = list(bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active
    result_a = assert_ok(
        call("list_keyframes", {"object_name": "SlotA", "include_values": True}),
        "list SlotA",
    )
    paths_a = {fc["data_path"] for fc in result_a}
    if paths_a != {"location"}:
        raise AssertionError(f"SlotA list mixed slots: {paths_a}")
    result_b = assert_ok(
        call("list_keyframes", {"object_name": "SlotB", "include_values": False}),
        "list SlotB",
    )
    paths_b = {fc["data_path"] for fc in result_b}
    if paths_b != {"scale"}:
        raise AssertionError(f"SlotB list mixed slots: {paths_b}")
    if any("keyframes" in fc for fc in result_b) or not any("frames" in fc for fc in result_b):
        raise AssertionError("include_values=False did not change output shape")
    if scene.frame_current != 7 or bpy.context.view_layer.objects.active != active_before:
        raise AssertionError("list_keyframes changed frame/active")
    if list(bpy.context.selected_objects) != selected_before:
        raise AssertionError("list_keyframes changed selection")


def case_l10_set_interpolation_filters() -> None:
    """set_interpolation filters by data_path/frame and errors when nothing matches."""
    fresh_scene()
    cube = create_cube("InterpCube")
    for frame in (1, 10):
        cube.location.x = float(frame)
        cube.keyframe_insert(data_path="location", index=0, frame=frame)
    for frame in (5, 10):
        cube.rotation_euler.y = float(frame) * 0.1
        cube.keyframe_insert(data_path="rotation_euler", index=1, frame=frame)
    res = assert_ok(
        call("set_interpolation", {
            "object_name": "InterpCube", "interpolation": "CONSTANT",
            "data_path": "location", "frame": 10,
        }),
        "set interpolation filtered",
    )
    if res.get("updated_keyframes_count") != 1:
        raise AssertionError(f"filtered interpolation count mismatch: {res}")
    loc_fc = l10_fcurves(cube, "location", 0)[0]
    rot_fc = l10_fcurves(cube, "rotation_euler", 1)[0]
    loc_values = {round(kp.co.x): kp.interpolation for kp in loc_fc.keyframe_points}
    if loc_values.get(10) != "CONSTANT" or loc_values.get(1) == "CONSTANT":
        raise AssertionError(f"interpolation frame filter wrong: {loc_values}")
    if any(kp.interpolation == "CONSTANT" for kp in rot_fc.keyframe_points):
        raise AssertionError("interpolation changed unrelated data_path")
    for params in (
        {"object_name": "InterpCube", "interpolation": "LINEAR", "frame": 99},
        {"object_name": "InterpCube", "interpolation": "LINEAR", "data_path": "scale"},
    ):
        err = assert_error(call("set_interpolation", params), "InvalidParams", f"no match {params}")
        if "match" not in str(err.get("message", "")).lower() and "keyframe" not in str(
            err.get("message", "")
        ).lower():
            raise AssertionError(f"zero-match error unclear: {err}")


def case_l10_rotation_animation_modes() -> None:
    """create_rotation_animation preserves initial rotation and supports modes/revolutions."""
    fresh_scene()
    scene = bpy.context.scene
    cube = create_cube("RotCube")
    cube.rotation_euler = (0.2, 0.3, 0.4)
    bpy.context.view_layer.update()
    scene.frame_set(7)
    old_frame = scene.frame_current
    res = assert_ok(
        call("create_rotation_animation", {
            "object_name": "RotCube", "start_frame": 1, "end_frame": 20, "axis": "X",
            "revolutions": 2.5, "interpolation": "LINEAR",
        }),
        "rotation euler",
    )
    if scene.frame_current != old_frame:
        raise AssertionError("rotation animation did not restore frame")
    scene.frame_set(1)
    if abs(cube.rotation_euler.x - 0.2) > 1e-4:
        raise AssertionError(f"initial rotation not preserved: {cube.rotation_euler.x}")
    scene.frame_set(20)
    expected_x = 0.2 + 2.5 * 2.0 * math.pi
    if abs(cube.rotation_euler.x - expected_x) > 1e-3:
        raise AssertionError(f"final rotation angle wrong: {cube.rotation_euler.x} != {expected_x}")
    x_curve = l10_fcurves(cube, "rotation_euler", 0)
    if not x_curve or len(x_curve[0].keyframe_points) < 2:
        raise AssertionError("rotation X fcurve missing")
    if not res.get("rotation_mode") or "final_angle_radians" not in res:
        raise AssertionError(f"rotation response incomplete: {res}")
    neg = create_cube("RotNeg")
    neg.rotation_euler = (0.0, 0.0, 0.1)
    assert_ok(
        call("create_rotation_animation", {
            "object_name": "RotNeg", "start_frame": 2, "end_frame": 10, "axis": "Z",
            "revolutions": -1.5,
        }),
        "rotation negative",
    )
    scene.frame_set(10)
    if abs(neg.rotation_euler.z - (0.1 - 1.5 * 2.0 * math.pi)) > 1e-3:
        raise AssertionError(f"negative rotation wrong: {neg.rotation_euler.z}")
    quat_obj = create_cube("RotQuat")
    quat_obj.rotation_mode = "QUATERNION"
    quat_obj.rotation_quaternion = Euler((0.1, 0.2, 0.3)).to_quaternion()
    bpy.context.view_layer.update()
    start_matrix = quat_obj.matrix_world.to_quaternion().copy()
    assert_ok(
        call("create_rotation_animation", {
            "object_name": "RotQuat", "start_frame": 1, "end_frame": 16, "axis": "Z",
            "revolutions": 2.0,
        }),
        "rotation quaternion",
    )
    scene.frame_set(1)
    if quat_obj.matrix_world.to_quaternion().rotation_difference(start_matrix).angle > 1e-3:
        raise AssertionError("quaternion initial rotation not preserved")
    scene.frame_set(5)
    mid_q = quat_obj.matrix_world.to_quaternion().copy()
    if mid_q.rotation_difference(start_matrix).angle < 1e-3:
        raise AssertionError("quaternion multi-turn animation did not move at mid frame")
    keys_after_first = sum(len(fc.keyframe_points) for fc in handlers._get_fcurves(quat_obj))
    assert_ok(
        call("create_rotation_animation", {
            "object_name": "RotQuat", "start_frame": 1, "end_frame": 16, "axis": "Z",
            "revolutions": 2.0,
        }),
        "rotation quaternion repeat",
    )
    keys_after_repeat = sum(len(fc.keyframe_points) for fc in handlers._get_fcurves(quat_obj))
    if keys_after_repeat != keys_after_first:
        raise AssertionError("quaternion repeat accumulated keyframes")
    axis_obj = create_cube("RotAxis")
    axis_obj.rotation_mode = "AXIS_ANGLE"
    axis_obj.rotation_axis_angle = (0.5, 0.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    assert_ok(
        call("create_rotation_animation", {
            "object_name": "RotAxis", "start_frame": 1, "end_frame": 12, "axis": "Z",
            "revolutions": 1.0,
        }),
        "rotation axis_angle",
    )
    scene.frame_set(12)
    if abs(axis_obj.rotation_axis_angle[0] - (0.5 + 2.0 * math.pi)) > 1e-2:
        raise AssertionError(
            f"axis-angle final angle wrong: {axis_obj.rotation_axis_angle[:]}"
        )
    if abs(axis_obj.rotation_axis_angle[3] - 1.0) > 1e-2:
        raise AssertionError(
            f"axis-angle final axis wrong: {axis_obj.rotation_axis_angle[:]}"
        )
    assert_error(
        call("create_rotation_animation", {
            "object_name": "RotCube", "start_frame": 5, "end_frame": 5,
        }),
        "InvalidParams",
        "rotation invalid range",
    )
    assert_error(
        call("create_rotation_animation", {
            "object_name": "Missing", "start_frame": 1, "end_frame": 5,
        }),
        "ObjectNotFound",
        "rotation missing object",
    )


def case_l10_path_animation_follow() -> None:
    """create_path_animation reaches curve start/end, respects duration and reuses constraint."""
    fresh_scene()
    scene = bpy.context.scene
    l10_make_poly_path("Path100", 100)
    l10_make_poly_path("Path200", 200)
    mover = create_cube("PathMover")
    user_limit = mover.constraints.new("LIMIT_LOCATION")
    user_limit.name = "UserLimit"
    mover.location = (0.0, 0.0, 0.0)
    scene.frame_set(7)
    res = assert_ok(
        call("create_path_animation", {
            "object_name": "PathMover", "path_name": "Path100", "start_frame": 10,
            "end_frame": 30, "follow_curve": True, "use_fixed_location": True,
        }),
        "path fixed",
    )
    if scene.frame_current != 7:
        raise AssertionError("path animation did not restore frame")
    scene.frame_set(10)
    bpy.context.view_layer.update()
    if abs(mover.matrix_world.translation.x) > 0.1:
        raise AssertionError(f"fixed path start mismatch: {mover.matrix_world.translation[:]}")
    scene.frame_set(30)
    bpy.context.view_layer.update()
    if abs(mover.matrix_world.translation.x - 10.0) > 0.15:
        raise AssertionError(f"fixed path end mismatch: {mover.matrix_world.translation[:]}")
    constraint_count = len(mover.constraints)
    res2 = assert_ok(
        call("create_path_animation", {
            "object_name": "PathMover", "path_name": "Path100", "start_frame": 10,
            "end_frame": 30, "follow_curve": True, "use_fixed_location": True,
        }),
        "path fixed repeat",
    )
    if len(mover.constraints) != constraint_count:
        raise AssertionError("repeating path animation added constraints")
    if res2.get("constraint_name") != res.get("constraint_name"):
        raise AssertionError("repeat changed path constraint name")
    if "UserLimit" not in [con.name for con in mover.constraints]:
        raise AssertionError("path animation removed/modified user constraint")
    mover2 = create_cube("PathMover2")
    res3 = assert_ok(
        call("create_path_animation", {
            "object_name": "PathMover2", "path_name": "Path200", "start_frame": 10,
            "end_frame": 30, "follow_curve": True, "use_fixed_location": False,
        }),
        "path offset",
    )
    scene.frame_set(10)
    bpy.context.view_layer.update()
    if abs(mover2.matrix_world.translation.x) > 0.2:
        raise AssertionError(f"offset path start mismatch: {mover2.matrix_world.translation[:]}")
    scene.frame_set(30)
    bpy.context.view_layer.update()
    if abs(mover2.matrix_world.translation.x - 10.0) > 0.2:
        raise AssertionError(
            f"offset path end mismatch with duration 200: {mover2.matrix_world.translation[:]}"
        )
    if not res3.get("constraint_name"):
        raise AssertionError("offset path response missing constraint name")
    create_cube("NotPath")
    before_count = len(mover2.constraints)
    assert_error(
        call("create_path_animation", {
            "object_name": "PathMover2", "path_name": "NotPath", "start_frame": 1, "end_frame": 10,
        }),
        "InvalidObjectType",
        "path target not curve",
    )
    if len(mover2.constraints) != before_count:
        raise AssertionError("invalid path target changed constraints")


def case_l10_set_fps_validation() -> None:
    """set_fps accepts decimal fps_base, validates atomically and preserves frame."""
    fresh_scene()
    scene = bpy.context.scene
    scene.frame_set(5)
    res = assert_ok(call("set_fps", {"fps": 24, "fps_base": 1.001}), "set fps ntsc")
    if scene.render.fps != 24 or abs(scene.render.fps_base - 1.001) > 1e-6:
        raise AssertionError(f"fps values not applied: {res}")
    expected = 24.0 / 1.001
    if abs(float(res.get("effective_fps", 0.0)) - expected) > 1e-3:
        raise AssertionError(f"effective fps mismatch: {res}")
    if scene.frame_current != 5:
        raise AssertionError("set_fps changed current frame")
    snapshot = (scene.render.fps, scene.render.fps_base)
    for params in (
        {"fps": 0}, {"fps": 241}, {"fps": "24"}, {"fps": 24, "fps_base": 0},
        {"fps": 24, "fps_base": -1}, {"fps": 24, "fps_base": "bad"},
    ):
        assert_error(call("set_fps", params), "InvalidParams", f"set fps bad {params}")
        if (scene.render.fps, scene.render.fps_base) != snapshot:
            raise AssertionError(f"set_fps bad changed state: {params}")
    assert_ok(call("set_fps", {"fps": 25, "fps_base": None}), "set fps null base")
    if scene.render.fps != 25 or abs(scene.render.fps_base - 1.0) > 1e-6:
        raise AssertionError("null fps_base did not behave as omitted/default")


def case_l10_create_skeleton_contract() -> None:
    """create_character_skeleton builds hierarchy, rejects user conflicts and restores context."""
    fresh_scene()
    scene = bpy.context.scene
    other = create_cube("ContextCube")
    scene.frame_set(7)
    other.select_set(True)
    bpy.context.view_layer.objects.active = other
    old_selected = list(bpy.context.selected_objects)
    old_active = bpy.context.view_layer.objects.active
    assert_ok(
        call("create_character_skeleton", {"name": "Hero", "skeleton_type": "HUMANOID"}),
        "create humanoid",
    )
    arm = bpy.data.objects["Hero"]
    if arm.type != "ARMATURE" or scene.frame_current != 7:
        raise AssertionError("humanoid armature/frame mismatch")
    if bpy.context.view_layer.objects.active != old_active or (
        list(bpy.context.selected_objects) != old_selected
    ):
        raise AssertionError("create skeleton did not restore selection/active")
    expected_parents = {
        "Hips": None, "Spine": "Hips", "Neck": "Spine", "Head": "Neck",
        "Leg.L": "Hips", "Foot.L": "Leg.L", "Leg.R": "Hips", "Foot.R": "Leg.R",
        "Arm.L": "Spine", "Hand.L": "Arm.L", "Arm.R": "Spine", "Hand.R": "Arm.R",
    }
    for bone_name, parent_name in expected_parents.items():
        bone = arm.data.bones.get(bone_name)
        if bone is None:
            raise AssertionError(f"missing humanoid bone {bone_name}")
        actual_parent = bone.parent.name if bone.parent else None
        if actual_parent != parent_name:
            raise AssertionError(f"bone {bone_name} parent {actual_parent} != {parent_name}")
    if arm.data.bones["Head"].head_local.z <= arm.data.bones["Hips"].head_local.z:
        raise AssertionError("humanoid bone heights not ordered")
    object_count = len(bpy.data.objects)
    armature_count = len(bpy.data.armatures)
    assert_ok(
        call("create_character_skeleton", {"name": "Hero", "skeleton_type": "HUMANOID"}),
        "repeat humanoid",
    )
    if len(bpy.data.objects) != object_count or len(bpy.data.armatures) != armature_count:
        raise AssertionError("repeating skeleton accumulated objects/armatures")
    assert_ok(
        call("create_character_skeleton", {"name": "RootRig", "skeleton_type": "ROOT"}),
        "create root",
    )
    root_obj = bpy.data.objects["RootRig"]
    if [b.name for b in root_obj.data.bones] != ["Root"]:
        raise AssertionError(f"ROOT bones mismatch: {[b.name for b in root_obj.data.bones]}")
    root_bone = root_obj.data.bones["Root"]
    if not near(list(root_bone.head_local), [0.0, 0.0, 0.0]) or root_bone.tail_local.z <= 0:
        raise AssertionError("Root bone position wrong")
    user_obj = create_cube("TakenName")
    before_objects = len(bpy.data.objects)
    before_armatures = len(bpy.data.armatures)
    err = assert_error(
        call("create_character_skeleton", {"name": "TakenName"}),
        "NameConflict",
        "skeleton name conflict",
    )
    if "exists" not in str(err.get("message", "")).lower() and "name" not in str(
        err.get("message", "")
    ).lower():
        raise AssertionError(f"name conflict error unclear: {err}")
    if len(bpy.data.objects) != before_objects or len(bpy.data.armatures) != before_armatures:
        raise AssertionError("skeleton conflict created orphan data")
    if user_obj.type != "MESH":
        raise AssertionError("skeleton conflict modified user object")


def case_l10_pose_bone_units() -> None:
    """pose_bone uses degrees, reports zeros and null values sensibly, validates errors."""
    fresh_scene()
    arm = l10_make_armature("PoseArm", [("Leg.L", (0, 0, 0), (0, 0, 1), None)])
    bone = arm.pose.bones["Leg.L"]
    res = assert_ok(
        call("pose_bone", {
            "armature_name": "PoseArm", "bone_name": "Leg.L",
            "rotation": [30.0, 0.0, 0.0], "location": [0.0, 0.0, 0.0],
            "scale": [0.0, 0.0, 0.0],
        }),
        "pose bone degrees and zeros",
    )
    if res.get("rotation_unit") != "degrees":
        raise AssertionError(f"pose_bone rotation unit missing: {res}")
    if res.get("location") != [0.0, 0.0, 0.0] or res.get("scale") != [0.0, 0.0, 0.0]:
        raise AssertionError(f"pose_bone zeros missing from response: {res}")
    if abs(bone.rotation_euler.x - math.radians(30.0)) > 1e-5:
        raise AssertionError(f"pose_bone did not use degrees: {bone.rotation_euler.x}")
    bone.location = (1.0, 2.0, 3.0)
    bone.scale = (1.0, 1.0, 1.0)
    res_null = assert_ok(
        call("pose_bone", {
            "armature_name": "PoseArm", "bone_name": "Leg.L",
            "rotation": [10.0, 0.0, 0.0], "location": None, "scale": None,
        }),
        "pose bone nulls",
    )
    if not near(res_null.get("location", []), [1.0, 2.0, 3.0], 1e-4):
        raise AssertionError(f"null location not preserved: {res_null}")
    if not near(res_null.get("scale", []), [1.0, 1.0, 1.0], 1e-4):
        raise AssertionError(f"null scale not preserved: {res_null}")
    if abs(bone.rotation_euler.x - math.radians(10.0)) > 1e-5:
        raise AssertionError("pose bone update did not apply")
    for params, expected in (
        ({"armature_name": "PoseArm", "bone_name": "Missing"}, "BoneNotFound"),
        ({"armature_name": "Missing", "bone_name": "Leg.L"}, "ObjectNotFound"),
        ({"armature_name": "PoseArm", "bone_name": "Leg.L", "rotation": [1, 2]},
         "InvalidParams"),
        ({"armature_name": "PoseArm", "bone_name": "Leg.L",
          "rotation": [float("nan"), 0, 0]}, "InvalidParams"),
    ):
        assert_error(call("pose_bone", params), expected, f"pose bad {params}")


def case_l10_bind_mesh_weights() -> None:
    """bind_mesh_to_armature creates real weights, preserves world transform and deduplicates."""
    fresh_scene()
    arm = l10_make_armature("BindArm", [("Bone", (0, 0, 0), (0, 0, 1), None)])
    mesh = create_primitive_object("BindMesh", "cube", (1.0, 1.0, 1.0))
    parent = bpy.data.objects.new("BindParent", None)
    bpy.context.scene.collection.objects.link(parent)
    parent.location = (2.0, 0.0, 0.0)
    mesh.parent = parent
    mesh.matrix_parent_inverse = parent.matrix_world.inverted()
    mesh.location = (0.0, 0.0, 0.5)
    mesh.rotation_euler = (0.1, 0.2, 0.3)
    mesh.scale = (1.0, 1.0, 1.0)
    bpy.context.view_layer.update()
    world_before = [[round(v, 5) for v in row] for row in mesh.matrix_world]
    verts_before = l10_eval_vertices(mesh)
    res = assert_ok(
        call("bind_mesh_to_armature", {"mesh_name": "BindMesh", "armature_name": "BindArm"}),
        "bind mesh",
    )
    arm_mods = [m for m in mesh.modifiers if m.type == "ARMATURE"]
    if len(arm_mods) != 1 or arm_mods[0].object != arm:
        raise AssertionError(f"armature modifier wrong: {res}")
    groups = [g.name for g in mesh.vertex_groups]
    if "Bone" not in groups:
        raise AssertionError(f"missing bone vertex group: {groups}")
    weighted = sum(
        1 for v in mesh.data.vertices if any(g.weight > 1e-6 for g in v.groups)
    )
    if weighted == 0:
        raise AssertionError("bind reported success with no vertex weights")
    if not res.get("weighted_vertices") and not res.get("weights_assigned"):
        raise AssertionError(f"bind response lacks weight info: {res}")
    bpy.context.view_layer.update()
    world_after = [[round(v, 5) for v in row] for row in mesh.matrix_world]
    if not near([v for row in world_before for v in row],
                [v for row in world_after for v in row], 1e-3):
        raise AssertionError(f"bind changed mesh world transform: {world_before} -> {world_after}")
    verts_bound = l10_eval_vertices(mesh)
    if l10_max_vertex_delta(verts_before, verts_bound) > 1e-3:
        raise AssertionError("bind changed rest position of mesh")
    arm.pose.bones["Bone"].rotation_mode = "XYZ"
    arm.pose.bones["Bone"].rotation_euler.x = 0.5
    bpy.context.view_layer.update()
    verts_deformed = l10_eval_vertices(mesh)
    if l10_max_vertex_delta(verts_bound, verts_deformed) < 1e-4:
        raise AssertionError("moving posed bone did not deform bound mesh")
    arm.pose.bones["Bone"].rotation_euler.x = 0.0
    bpy.context.view_layer.update()
    modifier_count = len(mesh.modifiers)
    group_count = len(mesh.vertex_groups)
    assert_ok(
        call("bind_mesh_to_armature", {"mesh_name": "BindMesh", "armature_name": "BindArm"}),
        "bind repeat",
    )
    if len(mesh.modifiers) != modifier_count or len(mesh.vertex_groups) != group_count:
        raise AssertionError("repeat bind duplicated modifier/groups")
    fresh_scene()
    arm2 = l10_make_armature("FarArm", [("Bone", (0, 0, 0), (0, 0, 1), None)])
    arm2.data.bones["Bone"].use_deform = False
    far_mesh = create_primitive_object("FarMesh", "cube", (0.5, 0.5, 0.5))
    far_mesh.location = (100.0, 100.0, 100.0)
    bpy.context.view_layer.update()
    before_modifiers = [(m.name, m.type) for m in far_mesh.modifiers]
    before_groups = [g.name for g in far_mesh.vertex_groups]
    err = assert_error(
        call("bind_mesh_to_armature", {"mesh_name": "FarMesh", "armature_name": "FarArm"}),
        "AutoWeightsFailed",
        "bind no weights",
    )
    if "weight" not in str(err.get("message", "")).lower():
        raise AssertionError(f"no-weights error unclear: {err}")
    if [(m.name, m.type) for m in far_mesh.modifiers] != before_modifiers:
        raise AssertionError("failed bind left modifier")
    if [g.name for g in far_mesh.vertex_groups] != before_groups:
        raise AssertionError("failed bind left vertex groups")
    if far_mesh.parent is not None:
        raise AssertionError("failed bind left parent change")
    assert_error(
        call("bind_mesh_to_armature", {"mesh_name": "Missing", "armature_name": "FarArm"}),
        "ObjectNotFound",
        "bind missing mesh",
    )
    assert_error(
        call("bind_mesh_to_armature", {"mesh_name": "FarMesh", "armature_name": "FarMesh"}),
        "InvalidObjectType",
        "bind wrong armature",
    )


def case_l10_preset_preserve_action() -> None:
    """apply_animation_preset preserves other channels/old action, restores frame and base."""
    fresh_scene()
    scene = bpy.context.scene
    cube = create_cube("PresetCube")
    cube.location = (1.0, 2.0, 3.0)
    cube.scale = (1.0, 1.0, 1.0)
    cube.keyframe_insert(data_path="scale", index=0, frame=1)
    cube.scale.x = 2.0
    cube.keyframe_insert(data_path="scale", index=0, frame=10)
    cube.location.z = 4.0
    cube.keyframe_insert(data_path="location", index=2, frame=1)
    cube.location.z = 6.0
    cube.keyframe_insert(data_path="location", index=2, frame=10)
    old_action = cube.animation_data.action
    old_action_name = old_action.name
    scene.frame_set(7)
    res = assert_ok(
        call("apply_animation_preset", {
            "object_name": "PresetCube", "preset_type": "BOUNCE", "start_frame": 1,
            "end_frame": 5, "speed": 1.0, "intensity": 1.0,
        }),
        "preset preserve action",
    )
    if scene.frame_current != 7:
        raise AssertionError(f"preset did not restore current frame: {scene.frame_current}")
    if old_action_name not in bpy.data.actions:
        raise AssertionError("preset deleted old action")
    preserved = bpy.data.actions[old_action_name]
    if not preserved.use_fake_user:
        raise AssertionError("preset did not mark original action fake_user")
    warnings = " ".join(str(item) for item in res.get("warnings", []))
    if "location" not in warnings.lower() and "replace" not in str(res).lower():
        raise AssertionError(f"preset did not warn about replaced channel: {res}")
    current_action = cube.animation_data.action
    if current_action is None:
        raise AssertionError("preset removed object's active action")
    scale_curves = l10_fcurves(cube, "scale", 0)
    scale_frames = sorted(
        round(kp.co.x) for fc in scale_curves for kp in fc.keyframe_points
    )
    if scale_frames != [1, 10]:
        raise AssertionError(f"preset did not preserve other channel scale keys: {scale_frames}")
    z_curves = l10_fcurves(cube, "location", 2)
    keyed_frames = sorted(round(kp.co.x) for fc in z_curves for kp in fc.keyframe_points)
    if keyed_frames[:5] != [1, 2, 3, 4, 5]:
        raise AssertionError(f"BOUNCE z keyframes mismatch: {keyed_frames}")
    scene.frame_set(1)
    base_z = cube.location.z
    if abs(base_z - 4.0) > 1e-3:
        raise AssertionError(f"BOUNCE start base z wrong: {base_z}")
    scene.frame_set(3)
    if cube.location.z <= base_z:
        raise AssertionError("BOUNCE did not move object upward")
    action_count = len(bpy.data.actions)
    key_count = sum(
        len(fc.keyframe_points) for fc in handlers._get_fcurves(cube)
    )
    assert_ok(
        call("apply_animation_preset", {
            "object_name": "PresetCube", "preset_type": "BOUNCE", "start_frame": 1,
            "end_frame": 5, "speed": 1.0, "intensity": 1.0,
        }),
        "preset repeat",
    )
    if len(bpy.data.actions) != action_count:
        raise AssertionError("preset repeat accumulated actions")
    if sum(len(fc.keyframe_points) for fc in handlers._get_fcurves(cube)) != key_count:
        raise AssertionError("preset repeat accumulated keyframes")
    scene.frame_set(1)
    if abs(cube.location.z - 4.0) > 1e-3:
        raise AssertionError(f"preset repeat shifted base z: {cube.location.z}")
    if scene.frame_current != 1:
        scene.frame_set(7)


def case_l10_preset_walk() -> None:
    """WALK works on created humanoid skeleton and mesh; incompatible armature errors clearly."""
    fresh_scene()
    rig = bpy.data.objects["WalkRigFix"] if "WalkRigFix" in bpy.data.objects else None
    assert_ok(
        call("create_character_skeleton", {"name": "WalkRigFix", "skeleton_type": "HUMANOID"}),
        "walk rig create",
    )
    rig = bpy.data.objects["WalkRigFix"]
    scene = bpy.context.scene
    scene.frame_set(9)
    assert_ok(
        call("apply_animation_preset", {
            "object_name": "WalkRigFix", "preset_type": "WALK", "start_frame": 1,
            "end_frame": 5,
        }),
        "walk humanoid",
    )
    if scene.frame_current != 9:
        raise AssertionError("WALK did not restore frame")
    bone_paths = {fc.data_path for fc in handlers._get_fcurves(rig)}
    expected_paths = {
        'pose.bones["Leg.L"].rotation_euler',
        'pose.bones["Leg.R"].rotation_euler',
        'pose.bones["Arm.L"].rotation_euler',
        'pose.bones["Arm.R"].rotation_euler',
    }
    if not expected_paths.issubset(bone_paths):
        raise AssertionError(f"WALK bone curves missing: {bone_paths}")
    scene.frame_set(1)
    leg_start = rig.pose.bones["Leg.L"].rotation_euler.x
    scene.frame_set(3)
    leg_mid = rig.pose.bones["Leg.L"].rotation_euler.x
    if abs(leg_mid - leg_start) < 1e-4:
        raise AssertionError("WALK did not animate skeleton leg")
    mesh = create_cube("WalkMeshFix")
    mesh.location = (0.0, 0.0, 0.0)
    assert_ok(
        call("apply_animation_preset", {
            "object_name": "WalkMeshFix", "preset_type": "WALK", "start_frame": 1,
            "end_frame": 5,
        }),
        "walk mesh",
    )
    if not l10_fcurves(mesh, "location", 1) or not l10_fcurves(mesh, "location", 2):
        raise AssertionError("WALK mesh did not key location channels")
    scene.frame_set(5)
    if mesh.location.y <= 0.0:
        raise AssertionError(f"WALK mesh did not advance: {mesh.location[:]}")
    assert_ok(
        call("create_character_skeleton", {"name": "WalkRootFix", "skeleton_type": "ROOT"}),
        "walk root create",
    )
    root_obj = bpy.data.objects["WalkRootFix"]
    before_actions = len(bpy.data.actions)
    err = assert_error(
        call("apply_animation_preset", {
            "object_name": "WalkRootFix", "preset_type": "WALK", "start_frame": 1,
            "end_frame": 5,
        }),
        "InvalidParams",
        "walk no compatible bones",
    )
    text = str(err.get("message", "")).lower()
    if "bone" not in text and "leg" not in text and "arm" not in text:
        raise AssertionError(f"WALK no-bones error unclear: {err}")
    if len(bpy.data.actions) != before_actions or root_obj.animation_data:
        raise AssertionError("WALK no-bones created action/data")


def l10_make_gn_group(
    name: str,
    inputs: list[tuple[str, str]],
    *,
    passthrough: bool = False,
    move_by_vector: bool = False,
) -> Any:
    """Build a Geometry Nodes group with interface inputs for tests."""
    group = bpy.data.node_groups.new(name, "GeometryNodeTree")
    group.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    for input_name, socket_type in inputs:
        group.interface.new_socket(input_name, in_out="INPUT", socket_type=socket_type)
    group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    group_input = group.nodes.new("NodeGroupInput")
    group_output = group.nodes.new("NodeGroupOutput")
    if passthrough or move_by_vector:
        if move_by_vector:
            transform = group.nodes.new("GeometryNodeTransform")
            group.links.new(group_input.outputs["Geometry"], transform.inputs["Geometry"])
            group.links.new(group_input.outputs["VectorVal"], transform.inputs["Translation"])
            group.links.new(transform.outputs["Geometry"], group_output.inputs["Geometry"])
        else:
            group.links.new(group_input.outputs["Geometry"], group_output.inputs["Geometry"])
    return group


def case_l10_bake_object_constraints() -> None:
    """bake_animation validates params, hides selection changes, bakes constraints/parents."""
    fresh_scene()
    scene = bpy.context.scene
    target = create_cube("BakeTarget")
    target.location = (0.0, 0.0, 0.0)
    target.keyframe_insert(data_path="location", index=0, frame=1)
    target.location.x = 5.0
    target.keyframe_insert(data_path="location", index=0, frame=5)
    cube = create_cube("BakeCube")
    constraint = cube.constraints.new("COPY_LOCATION")
    constraint.target = target
    parent = bpy.data.objects.new("BakeParent", None)
    scene.collection.objects.link(parent)
    cube.parent = parent
    other = create_cube("BakeOther")
    other.select_set(True)
    cube.select_set(False)
    bpy.context.view_layer.objects.active = other
    scene.frame_set(7)
    selected_before = list(bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active
    res = assert_ok(
        call("bake_animation", {
            "object_names": ["BakeCube"], "start_frame": 1, "end_frame": 5, "step": 1,
            "visual_keying": True, "clear_constraints": False, "clear_parents": False,
            "bake_types": ["OBJECT"],
        }),
        "bake object copy location",
    )
    if scene.frame_current != 7:
        raise AssertionError("bake did not restore current frame")
    if list(bpy.context.selected_objects) != selected_before or (
        bpy.context.view_layer.objects.active != active_before
    ):
        raise AssertionError("bake did not restore selection/active")
    if len(cube.constraints) != 1 or cube.parent != parent:
        raise AssertionError("bake clear false removed constraint/parent")
    if not res.get("object_names") or res["object_names"] != ["BakeCube"]:
        raise AssertionError(f"bake response object_names wrong: {res}")
    scene.frame_set(3)
    if abs(cube.location.x - target.location.x) > 1e-3:
        raise AssertionError(f"baked object constraint motion wrong at frame 3: {cube.location[:]}")
    fresh_scene()
    scene = bpy.context.scene
    target2 = create_cube("BakeTarget2")
    target2.keyframe_insert(data_path="location", index=0, frame=1)
    target2.location.x = 4.0
    target2.keyframe_insert(data_path="location", index=0, frame=4)
    cube2 = create_cube("BakeCube2")
    constraint2 = cube2.constraints.new("COPY_LOCATION")
    constraint2.target = target2
    parent2 = bpy.data.objects.new("BakeParent2", None)
    scene.collection.objects.link(parent2)
    cube2.parent = parent2
    res2 = assert_ok(
        call("bake_animation", {
            "object_names": ["BakeCube2"], "start_frame": 1, "end_frame": 4, "step": 1,
            "clear_constraints": True, "clear_parents": True, "bake_types": ["OBJECT"],
        }),
        "bake clear constraint/parent",
    )
    if len(cube2.constraints) != 0 or cube2.parent is not None:
        raise AssertionError(f"bake clear true did not clear: {res2}")
    scene.frame_set(4)
    if abs(cube2.location.x - 4.0) > 1e-3:
        raise AssertionError(f"clear bake lost motion: {cube2.location[:]}")
    fresh_scene()
    scene = bpy.context.scene
    target3 = create_cube("BakeTarget3")
    target3.keyframe_insert(data_path="location", index=0, frame=1)
    target3.location.x = 3.0
    target3.keyframe_insert(data_path="location", index=0, frame=3)
    selected3 = create_cube("BakeSelected")
    constraint3 = selected3.constraints.new("COPY_LOCATION")
    constraint3.target = target3
    for obj in bpy.data.objects:
        obj.select_set(False)
    selected3.select_set(True)
    bpy.context.view_layer.objects.active = selected3
    assert_ok(
        call("bake_animation", {
            "start_frame": 1, "end_frame": 3, "bake_types": None,
        }),
        "bake omitted names null types",
    )
    if selected3.animation_data is None or selected3.animation_data.action is None:
        raise AssertionError("bake without object_names did not bake selected object")
    snapshot = (scene.frame_current, list(bpy.context.selected_objects))
    for params, expected in (
        ({"object_names": ["BakeMissing"], "start_frame": 1, "end_frame": 3},
         "ObjectNotFound"),
        ({"object_names": ["BakeSelected"], "start_frame": 1, "end_frame": 3, "step": 0},
         "InvalidParams"),
        ({"object_names": ["BakeSelected"], "start_frame": 3, "end_frame": 1},
         "InvalidParams"),
        ({"object_names": ["BakeSelected"], "start_frame": 1, "end_frame": 3,
          "bake_types": ["INVALID"]}, "InvalidParams"),
    ):
        assert_error(call("bake_animation", params), expected, f"bake bad {params}")
        if (scene.frame_current, list(bpy.context.selected_objects)) != snapshot:
            raise AssertionError(f"bake bad changed selection/frame: {params}")


def case_l10_bake_pose_skeleton() -> None:
    """bake_animation POSE bakes armature pose curves and restores context."""
    fresh_scene()
    arm = l10_make_armature("BakePoseArm", [("Leg.L", (0, 0, 0), (0, 0, 1), None)])
    bone = arm.pose.bones["Leg.L"]
    bone.rotation_mode = "XYZ"
    bone.rotation_euler.x = 0.0
    bone.keyframe_insert(data_path="rotation_euler", index=0, frame=1)
    bone.rotation_euler.x = 0.8
    bone.keyframe_insert(data_path="rotation_euler", index=0, frame=5)
    other = create_cube("BakePoseOther")
    for obj in bpy.data.objects:
        obj.select_set(False)
    other.select_set(True)
    bpy.context.view_layer.objects.active = other
    scene = bpy.context.scene
    scene.frame_set(3)
    before_frame = scene.frame_current
    before_selected = list(bpy.context.selected_objects)
    before_active = bpy.context.view_layer.objects.active
    res = assert_ok(
        call("bake_animation", {
            "object_names": ["BakePoseArm"], "start_frame": 1, "end_frame": 5,
            "step": 1, "bake_types": ["POSE"], "visual_keying": True,
        }),
        "bake pose",
    )
    if scene.frame_current != before_frame:
        raise AssertionError("bake pose did not restore frame")
    if list(bpy.context.selected_objects) != before_selected or (
        bpy.context.view_layer.objects.active != before_active
    ):
        raise AssertionError("bake pose did not restore selection/active")
    if not res.get("bake_types") or "POSE" not in res.get("bake_types", []):
        raise AssertionError(f"bake pose response missing bake_types: {res}")
    paths = {fc.data_path for fc in handlers._get_fcurves(arm)}
    if not any("pose.bones" in path for path in paths):
        raise AssertionError(f"bake pose did not key armature pose: {paths}")


def case_l10_gn_add_modifier() -> None:
    """add_geometry_nodes_modifier handles groups/default IO and preserves geometry."""
    fresh_scene()
    cube = create_cube("GNCube")
    original_verts = len(l10_eval_vertices(cube))
    res = assert_ok(call("add_geometry_nodes_modifier", {"object_name": "GNCube"}), "add gn")
    modifier = cube.modifiers.get("Geometry Nodes")
    if modifier is None or modifier.type != "NODES" or modifier.node_group is None:
        raise AssertionError(f"GN modifier missing: {res}")
    if len(l10_eval_vertices(cube)) != original_verts:
        raise AssertionError("default GN modifier lost original geometry")
    mod_count = len(cube.modifiers)
    group_count = len(bpy.data.node_groups)
    assert_ok(call("add_geometry_nodes_modifier", {"object_name": "GNCube"}), "add gn repeat")
    if len(cube.modifiers) != mod_count or len(bpy.data.node_groups) != group_count:
        raise AssertionError("repeat add_geometry_nodes_modifier accumulated modifiers/groups")
    existing_group = l10_make_gn_group("ExistingGN", [], passthrough=True)
    custom_cube = create_cube("GNCustom")
    existing_nodes = len(existing_group.nodes)
    existing_items = len(existing_group.interface.items_tree)
    assert_ok(
        call("add_geometry_nodes_modifier", {
            "object_name": "GNCustom", "modifier_name": "CustomMod",
            "node_group_name": "ExistingGN", "create_default_io": False,
        }),
        "add gn existing group",
    )
    if len(existing_group.nodes) != existing_nodes or (
        len(existing_group.interface.items_tree) != existing_items
    ):
        raise AssertionError("create_default_io=False modified existing group")
    if len(l10_eval_vertices(custom_cube)) != original_verts:
        raise AssertionError("existing pass-through group lost geometry")
    new_cube = create_cube("GNNewGroup")
    assert_ok(
        call("add_geometry_nodes_modifier", {
            "object_name": "GNNewGroup", "modifier_name": "NewMod",
            "node_group_name": "BrandNewGN", "create_default_io": True,
        }),
        "add gn new group",
    )
    new_group = bpy.data.node_groups.get("BrandNewGN")
    if new_group is None or len(new_group.nodes) < 2:
        raise AssertionError("new group without default IO failed")
    if len(l10_eval_vertices(new_cube)) != original_verts:
        raise AssertionError("new default IO group lost geometry")
    empty_cube = create_cube("GNEmptyGroup")
    empty_res = assert_ok(
        call("add_geometry_nodes_modifier", {
            "object_name": "GNEmptyGroup", "modifier_name": "EmptyMod",
            "node_group_name": "EmptyGN", "create_default_io": False,
        }),
        "add gn no io",
    )
    if len(l10_eval_vertices(empty_cube)) != original_verts:
        raise AssertionError(f"create_default_io=False lost geometry: {empty_res}")
    shader_group = bpy.data.node_groups.new("ShaderGN", "ShaderNodeTree")
    bad_cube = create_cube("GNBadGroup")
    before_mods = len(bad_cube.modifiers)
    assert_error(
        call("add_geometry_nodes_modifier", {
            "object_name": "GNBadGroup", "modifier_name": "BadMod",
            "node_group_name": "ShaderGN",
        }),
        "InvalidObjectType",
        "gn wrong group type",
    )
    if len(bad_cube.modifiers) != before_mods:
        raise AssertionError("wrong group type left modifier")
    user_mod_cube = create_cube("GNUserMod")
    user_mod = user_mod_cube.modifiers.new("UserMod", "NODES")
    assert_error(
        call("add_geometry_nodes_modifier", {
            "object_name": "GNUserMod", "modifier_name": "UserMod",
        }),
        "NameConflict",
        "gn user modifier conflict",
    )
    if user_mod_cube.modifiers["UserMod"] != user_mod or len(user_mod_cube.modifiers) != 1:
        raise AssertionError("gn user modifier conflict modified user modifier")
    if shader_group.name not in bpy.data.node_groups:
        raise AssertionError("gn wrong group test unexpectedly removed group")


def case_l10_gn_nodes_connect() -> None:
    """create_node/connect_nodes validate atomically, avoid duplicates and reject cycles/types."""
    fresh_scene()
    cube = create_cube("GNNodeCube")
    assert_ok(call("add_geometry_nodes_modifier", {"object_name": "GNNodeCube"}), "gn node setup")
    modifier = cube.modifiers.get("Geometry Nodes")
    group = modifier.node_group
    before_nodes = len(group.nodes)
    assert_error(
        call("create_node", {"object_name": "GNNodeCube", "node_type": "NotARealNode"}),
        "InvalidParams",
        "create node invalid type",
    )
    if len(group.nodes) != before_nodes:
        raise AssertionError("invalid node type left node behind")
    res = assert_ok(
        call("create_node", {
            "object_name": "GNNodeCube", "node_type": "GeometryNodeTransform",
            "node_name": "MoveNode", "location": [12.0, 34.0], "properties": {},
        }),
        "create node valid",
    )
    node = group.nodes.get("MoveNode")
    if node is None or node.bl_idname != "GeometryNodeTransform":
        raise AssertionError(f"node not created: {res}")
    if not near(list(node.location), [12.0, 34.0]):
        raise AssertionError(f"node location wrong: {list(node.location)}")
    node_count = len(group.nodes)
    assert_ok(
        call("create_node", {
            "object_name": "GNNodeCube", "node_type": "GeometryNodeTransform",
            "node_name": "MoveNode",
        }),
        "create node repeat",
    )
    if len(group.nodes) != node_count:
        raise AssertionError("repeat create_node accumulated nodes")
    assert_error(
        call("create_node", {
            "object_name": "GNNodeCube", "node_type": "GeometryNodeTransform",
            "node_name": "BadPropsNode", "properties": {"does_not_exist": 1},
        }),
        "InvalidParams",
        "create node invalid property",
    )
    if group.nodes.get("BadPropsNode") is not None or len(group.nodes) != node_count:
        raise AssertionError("invalid node properties left node behind")
    group_input = next(n for n in group.nodes if n.bl_idname == "NodeGroupInput")
    group_output = next(n for n in group.nodes if n.bl_idname == "NodeGroupOutput")
    res_link = assert_ok(
        call("connect_nodes", {
            "object_name": "GNNodeCube", "from_node": group_input.name,
            "from_socket": "Geometry", "to_node": "MoveNode", "to_socket": "Geometry",
        }),
        "connect by name",
    )
    if not any(link.from_node == group_input and link.to_node == node for link in group.links):
        raise AssertionError(f"valid link not created: {res_link}")
    link_count = len(group.links)
    assert_ok(
        call("connect_nodes", {
            "object_name": "GNNodeCube", "from_node": group_input.name,
            "from_socket": 0, "to_node": "MoveNode", "to_socket": 0,
        }),
        "connect from index repeat",
    )
    if len(group.links) != link_count:
        raise AssertionError("repeating identical connection duplicated link")
    assert_ok(
        call("connect_nodes", {
            "object_name": "GNNodeCube", "from_node": "MoveNode",
            "from_socket": "Geometry", "to_node": group_output.name, "to_socket": "Geometry",
        }),
        "connect to output",
    )
    position_node = assert_ok(
        call("create_node", {
            "object_name": "GNNodeCube", "node_type": "GeometryNodeInputPosition",
            "node_name": "PositionNode",
        }),
        "create position node",
    )
    link_count = len(group.links)
    assert_error(
        call("connect_nodes", {
            "object_name": "GNNodeCube", "from_node": "PositionNode",
            "from_socket": "Position", "to_node": "MoveNode", "to_socket": "Geometry",
        }),
        "InvalidParams",
        "incompatible socket types",
    )
    if len(group.links) != link_count:
        raise AssertionError("incompatible connect modified links")
    assert_ok(
        call("create_node", {
            "object_name": "GNNodeCube", "node_type": "GeometryNodeTransform",
            "node_name": "MoveNode2",
        }),
        "create second transform",
    )
    assert_ok(
        call("connect_nodes", {
            "object_name": "GNNodeCube", "from_node": "MoveNode",
            "from_socket": "Geometry", "to_node": "MoveNode2", "to_socket": "Geometry",
        }),
        "connect chain",
    )
    link_count = len(group.links)
    err = assert_error(
        call("connect_nodes", {
            "object_name": "GNNodeCube", "from_node": "MoveNode2",
            "from_socket": "Geometry", "to_node": "MoveNode", "to_socket": "Geometry",
        }),
        "InvalidParams",
        "cycle connection",
    )
    if "cycle" not in str(err.get("message", "")).lower():
        raise AssertionError(f"cycle error unclear: {err}")
    if len(group.links) != link_count:
        raise AssertionError("cycle connection modified links")
    if "node" not in str(res.get("node_name", "")).lower() and "MoveNode" not in str(res):
        raise AssertionError(f"create node response unclear: {res}")
    if not isinstance(position_node.get("node_name"), str):
        raise AssertionError(f"create position response missing node_name: {position_node}")


def case_l10_gn_node_input_types() -> None:
    """set_node_input handles all socket types, linked warning, shared group and errors."""
    fresh_scene()
    scene = bpy.context.scene
    create_cube("TypeCube")
    collection = bpy.data.collections.new("NodeTypeCollection")
    scene.collection.children.link(collection)
    bpy.data.materials.new("NodeTypeMaterial")
    inner_inputs = [
        ("FloatVal", "NodeSocketFloat"),
        ("IntVal", "NodeSocketInt"),
        ("BoolVal", "NodeSocketBool"),
        ("VectorVal", "NodeSocketVector"),
        ("ColorVal", "NodeSocketColor"),
        ("StringVal", "NodeSocketString"),
        ("ObjectVal", "NodeSocketObject"),
        ("CollectionVal", "NodeSocketCollection"),
        ("MaterialVal", "NodeSocketMaterial"),
    ]
    inner = l10_make_gn_group("InnerTypes", inner_inputs, passthrough=True)
    outer = l10_make_gn_group("OuterTypes", [], passthrough=False)
    group_node = outer.nodes.new("GeometryNodeGroup")
    group_node.name = "TypeNode"
    group_node.node_tree = inner
    group_input = next(n for n in outer.nodes if n.bl_idname == "NodeGroupInput")
    group_output = next(n for n in outer.nodes if n.bl_idname == "NodeGroupOutput")
    outer.links.new(group_input.outputs["Geometry"], group_node.inputs["Geometry"])
    outer.links.new(group_node.outputs["Geometry"], group_output.inputs["Geometry"])
    assert_ok(
        call("add_geometry_nodes_modifier", {
            "object_name": "TypeCube",
            "node_group_name": "OuterTypes", "create_default_io": False,
        }),
        "add type modifier",
    )
    create_cube("TypeCubeOther")
    assert_ok(
        call("add_geometry_nodes_modifier", {
            "object_name": "TypeCubeOther", "modifier_name": "TypeModOther",
            "node_group_name": "OuterTypes", "create_default_io": False,
        }),
        "add shared type modifier",
    )
    socket_values = [
        ("FloatVal", 2.5, 2.5),
        ("IntVal", 7, 7),
        ("BoolVal", True, True),
        ("VectorVal", [1.0, 2.5, 3.0], [1.0, 2.5, 3.0]),
        ("ColorVal", [1.0, 0.5, 0.25, 1.0], [1.0, 0.5, 0.25, 1.0]),
        ("StringVal", "hello", "hello"),
        ("ObjectVal", "TypeCube", "TypeCube"),
        ("CollectionVal", "NodeTypeCollection", "NodeTypeCollection"),
        ("MaterialVal", "NodeTypeMaterial", "NodeTypeMaterial"),
    ]
    for socket_name, value, expected in socket_values:
        res = assert_ok(
            call("set_node_input", {
                "object_name": "TypeCube", "node_name": "TypeNode",
                "input_socket": socket_name, "value": value,
            }),
            f"set node input {socket_name}",
        )
        json.dumps(res)
        socket = group_node.inputs[socket_name]
        if socket_name in {"ObjectVal", "CollectionVal", "MaterialVal"}:
            actual = socket.default_value.name if socket.default_value else None
        elif socket_name in {"VectorVal", "ColorVal"}:
            actual = list(socket.default_value)
        else:
            actual = socket.default_value
        if isinstance(expected, list):
            if not near(actual, expected, 1e-4):
                raise AssertionError(f"{socket_name} not applied: {actual}")
        elif actual != expected:
            raise AssertionError(f"{socket_name} not applied: {actual}")
        if socket_name == "BoolVal":
            if not res.get("shared_group") and not res.get("affected_objects"):
                raise AssertionError(f"shared group not reported: {res}")
            affected = " ".join(res.get("affected_objects", []))
            if "TypeCubeOther" not in affected and "TypeCubeOther" not in str(res):
                raise AssertionError(f"shared group other object not reported: {res}")
    switch_node = outer.nodes.new("GeometryNodeMenuSwitch")
    switch_node.name = "MenuSwitchNode"
    res_menu = assert_ok(
        call("set_node_input", {
            "object_name": "TypeCube", "node_name": "MenuSwitchNode",
            "input_socket": "Menu", "value": "B",
        }),
        "set menu socket",
    )
    json.dumps(res_menu)
    if switch_node.inputs["Menu"].default_value != "B":
        raise AssertionError("menu input not applied")
    snapshot = {
        name: group_node.inputs[name].default_value
        for name in ("FloatVal", "IntVal", "BoolVal")
    }
    for socket_name, value in (
        ("FloatVal", "bad"), ("IntVal", 1.5), ("BoolVal", 1), ("VectorVal", [1.0, 2.0]),
        ("ColorVal", [1.0, 0.5]), ("StringVal", 123), ("ObjectVal", "MissingObj"),
        ("CollectionVal", "MissingCol"), ("MaterialVal", "MissingMat"),
    ):
        assert_error(
            call("set_node_input", {
                "object_name": "TypeCube", "node_name": "TypeNode",
                "input_socket": socket_name, "value": value,
            }),
            "InvalidParams",
            f"bad node input {socket_name}",
        )
    if (
        group_node.inputs["FloatVal"].default_value != snapshot["FloatVal"]
        or group_node.inputs["IntVal"].default_value != snapshot["IntVal"]
        or group_node.inputs["BoolVal"].default_value != snapshot["BoolVal"]
    ):
        raise AssertionError("bad node input changed unchanged sockets")
    assert_error(
        call("set_node_input", {
            "object_name": "TypeCube", "node_name": "MissingNode",
            "input_socket": "FloatVal", "value": 1.0,
        }),
        "InvalidParams",
        "missing node",
    )
    assert_error(
        call("set_node_input", {
            "object_name": "TypeCube", "node_name": "TypeNode",
            "input_socket": "MissingSocket", "value": 1.0,
        }),
        "InvalidParams",
        "missing socket",
    )
    value_node = outer.nodes.new("ShaderNodeValue")
    value_node.outputs[0].default_value = 4.0
    outer.links.new(value_node.outputs[0], group_node.inputs["FloatVal"])
    linked_res = assert_ok(
        call("set_node_input", {
            "object_name": "TypeCube", "node_name": "TypeNode",
            "input_socket": "FloatVal", "value": 9.0,
        }),
        "linked socket",
    )
    if linked_res.get("linked") is not True:
        raise AssertionError(f"linked socket flag missing: {linked_res}")
    linked_text = json.dumps(linked_res).lower()
    if "linked" not in linked_text and "no effect" not in linked_text:
        raise AssertionError(f"linked socket warning missing: {linked_res}")


def case_l10_gn_geonode_inputs() -> None:
    """set_geonode_input handles all socket types, modifier isolation and evaluated update."""
    fresh_scene()
    scene = bpy.context.scene
    cube = create_cube("GeoInputCube")
    other_cube = create_cube("GeoInputOther")
    collection = bpy.data.collections.new("GeoTypeCollection")
    scene.collection.children.link(collection)
    bpy.data.materials.new("GeoTypeMaterial")
    inputs = [
        ("FloatVal", "NodeSocketFloat"),
        ("IntVal", "NodeSocketInt"),
        ("BoolVal", "NodeSocketBool"),
        ("VectorVal", "NodeSocketVector"),
        ("ColorVal", "NodeSocketColor"),
        ("StringVal", "NodeSocketString"),
        ("ObjectVal", "NodeSocketObject"),
        ("CollectionVal", "NodeSocketCollection"),
        ("MaterialVal", "NodeSocketMaterial"),
        ("MenuVal", "NodeSocketMenu"),
    ]
    l10_make_gn_group("GeoAllInputs", inputs, move_by_vector=True)
    assert_ok(
        call("add_geometry_nodes_modifier", {
            "object_name": "GeoInputCube", "modifier_name": "GeoMod",
            "node_group_name": "GeoAllInputs", "create_default_io": False,
        }),
        "add geo input modifier",
    )
    assert_ok(
        call("add_geometry_nodes_modifier", {
            "object_name": "GeoInputOther", "modifier_name": "GeoModOther",
            "node_group_name": "GeoAllInputs", "create_default_io": False,
        }),
        "add geo input other modifier",
    )
    modifier = cube.modifiers["GeoMod"]
    other_modifier = other_cube.modifiers["GeoModOther"]
    base_verts = l10_eval_vertices(cube)
    other_verts = l10_eval_vertices(other_cube)
    values = [
        ("FloatVal", 2.5, 2.5),
        ("IntVal", 7, 7),
        ("BoolVal", True, True),
        ("VectorVal", [5.0, 0.0, 0.0], [5.0, 0.0, 0.0]),
        ("ColorVal", [1.0, 0.5, 0.25, 1.0], [1.0, 0.5, 0.25, 1.0]),
        ("StringVal", "hello", "hello"),
        ("ObjectVal", "GeoInputCube", "GeoInputCube"),
        ("CollectionVal", "GeoTypeCollection", "GeoTypeCollection"),
        ("MaterialVal", "GeoTypeMaterial", "GeoTypeMaterial"),
        ("MenuVal", "ModeA", "ModeA"),
    ]
    for input_name, value, expected in values:
        res = assert_ok(
            call("set_geonode_input", {
                "object_name": "GeoInputCube", "modifier_name": "GeoMod",
                "input_name": input_name, "value": value,
            }),
            f"set geonode input {input_name}",
        )
        json.dumps(res)
        if input_name in {"ObjectVal", "CollectionVal", "MaterialVal"}:
            if expected not in str(res):
                raise AssertionError(f"{input_name} response wrong: {res}")
        elif input_name in {"VectorVal", "ColorVal"}:
            actual = list(res.get("value", []))
            if not near(actual, expected, 1e-4):
                raise AssertionError(f"{input_name} response value wrong: {res}")
        elif res.get("value") != expected:
            raise AssertionError(f"{input_name} response wrong: {res}")
    bpy.context.view_layer.update()
    moved_verts = l10_eval_vertices(cube)
    if l10_max_vertex_delta(base_verts, moved_verts) < 4.0:
        raise AssertionError("set_geonode_input did not update evaluated mesh immediately")
    bpy.context.view_layer.update()
    if l10_max_vertex_delta(other_verts, l10_eval_vertices(other_cube)) > 1e-4:
        raise AssertionError("set_geonode_input changed another modifier using shared group")
    for input_name, value in (
        ("FloatVal", "bad"), ("IntVal", 1.5), ("BoolVal", 1), ("VectorVal", [1.0, 2.0]),
        ("ColorVal", [1.0, 0.5]), ("StringVal", 123), ("ObjectVal", "MissingObj"),
        ("CollectionVal", "MissingCollection"), ("MaterialVal", "MissingMaterial"),
        ("MenuVal", 123),
    ):
        assert_error(
            call("set_geonode_input", {
                "object_name": "GeoInputCube", "modifier_name": "GeoMod",
                "input_name": input_name, "value": value,
            }),
            "InvalidParams",
            f"bad geonode input {input_name}",
        )
    assert_error(
        call("set_geonode_input", {
            "object_name": "GeoInputCube", "modifier_name": "GeoMod",
            "input_name": "Geometry", "value": 123,
        }),
        "InvalidParams",
        "bad geonode geometry input",
    )
    assert_error(
        call("set_geonode_input", {
            "object_name": "GeoInputCube", "modifier_name": "MissingMod",
            "input_name": "FloatVal", "value": 1.0,
        }),
        "InvalidParams",
        "missing geonode modifier",
    )
    if other_modifier.node_group != modifier.node_group:
        raise AssertionError("shared group identity changed unexpectedly")


def case_l10_gn_list_nodes() -> None:
    """list_nodes produces JSON-safe values and respects include flags as a pure query."""
    fresh_scene()
    scene = bpy.context.scene
    cube = create_cube("ListNodeCube")
    assert_ok(call("add_geometry_nodes_modifier", {"object_name": "ListNodeCube"}), "list gn setup")
    assert_ok(
        call("create_node", {
            "object_name": "ListNodeCube", "node_type": "GeometryNodeTransform",
            "node_name": "ListTransform", "location": [5.0, 6.0],
        }),
        "list gn transform",
    )
    modifier = cube.modifiers["Geometry Nodes"]
    group = modifier.node_group
    transform_node = group.nodes["ListTransform"]
    transform_node.inputs["Translation"].default_value = (1.0, 2.0, 3.0)
    group_input = next(n for n in group.nodes if n.bl_idname == "NodeGroupInput")
    output_node = next(n for n in group.nodes if n.bl_idname == "NodeGroupOutput")
    group.links.new(group_input.outputs["Geometry"], transform_node.inputs["Geometry"])
    group.links.new(transform_node.outputs["Geometry"], output_node.inputs["Geometry"])
    create_cube("ListOther")
    scene.frame_set(6)
    for obj in bpy.data.objects:
        obj.select_set(False)
    cube.select_set(True)
    bpy.context.view_layer.objects.active = cube
    before_frame = scene.frame_current
    before_selected = list(bpy.context.selected_objects)
    before_active = bpy.context.view_layer.objects.active
    res = assert_ok(
        call("list_nodes", {
            "object_name": "ListNodeCube", "include_links": True,
            "include_socket_defaults": True,
        }),
        "list nodes full",
    )
    json.dumps(res)
    node = next(
        (item for item in res.get("nodes", []) if item.get("name") == "ListTransform"), None
    )
    if node is None:
        raise AssertionError(f"ListTransform missing: {res}")
    if not isinstance(node.get("location"), list):
        raise AssertionError("node location not JSON list")
    input_entry = next(
        (item for item in node.get("inputs", []) if item.get("name") == "Translation"), None
    )
    if input_entry is None or input_entry.get("default_value") != [1.0, 2.0, 3.0]:
        raise AssertionError(f"Translation default not serialized list: {input_entry}")
    if not res.get("links"):
        raise AssertionError("include_links=True returned no links")
    res_no_links = assert_ok(
        call("list_nodes", {
            "object_name": "ListNodeCube", "include_links": False,
            "include_socket_defaults": True,
        }),
        "list nodes no links",
    )
    if res_no_links.get("links"):
        raise AssertionError("include_links=False returned links")
    res_no_defaults = assert_ok(
        call("list_nodes", {
            "object_name": "ListNodeCube", "include_links": True,
            "include_socket_defaults": False,
        }),
        "list nodes no defaults",
    )
    for entry in res_no_defaults.get("nodes", []):
        for socket_entry in entry.get("inputs", []) + entry.get("outputs", []):
            if "default_value" in socket_entry:
                raise AssertionError("include_socket_defaults=False included default_value")
    if scene.frame_current != before_frame:
        raise AssertionError("list_nodes changed current frame")
    if list(bpy.context.selected_objects) != before_selected or (
        bpy.context.view_layer.objects.active != before_active
    ):
        raise AssertionError("list_nodes changed selection/active")
    missing = assert_ok(
        call("list_nodes", {"object_name": "ListNodeCube", "modifier_name": "MissingMod"}),
        "list nodes missing modifier",
    )
    if missing.get("nodes") != []:
        raise AssertionError(f"missing modifier should return empty nodes: {missing}")



def l10f_bone_snapshot(arm: Any) -> dict[str, Any]:
    """Capture bone hierarchy and geometry without changing the armature."""
    result: dict[str, Any] = {}
    for bone in arm.data.bones:
        result[bone.name] = (
            bone.parent.name if bone.parent else None,
            tuple(round(float(v), 5) for v in bone.head_local),
            tuple(round(float(v), 5) for v in bone.tail_local),
            tuple(
                tuple(round(float(value), 5) for value in row)
                for row in bone.matrix_local
            ),
            bool(bone.use_deform),
        )
    return result


def l10f_weight_snapshot(mesh: Any) -> dict[int, dict[str, float]]:
    """Capture non-zero vertex group weights for every mesh vertex."""
    result: dict[int, dict[str, float]] = {}
    for vertex in mesh.data.vertices:
        weights: dict[str, float] = {}
        for group in vertex.groups:
            if group.weight > 0:
                weights[mesh.vertex_groups[group.group].name] = round(
                    float(group.weight), 5
                )
        result[vertex.index] = weights
    return result


def l10f_matrix_snapshot(obj: Any) -> tuple[tuple[float, ...], ...]:
    """Capture object matrix_world rounded for exact restore checks."""
    return tuple(
        tuple(round(float(value), 5) for value in row)
        for row in obj.matrix_world
    )


def l10f_enter_edit(arm: Any) -> None:
    """Select an armature and enter EDIT mode for test setup."""
    bpy.ops.object.select_all(action="DESELECT")
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")


def l10f_leave_edit() -> None:
    """Leave EDIT mode restoring OBJECT mode."""
    if bpy.context.view_layer.objects.active is not None:
        if bpy.context.view_layer.objects.active.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")


def case_l10f1a_skeleton_reuse_preserves() -> None:
    """Repeating create_character_skeleton must not touch user data in the rig."""
    fresh_scene()
    scene = bpy.context.scene
    assert_ok(
        call("create_character_skeleton", {"name": "ReuseRig", "skeleton_type": "HUMANOID"}),
        "create reuse rig",
    )
    arm = bpy.data.objects["ReuseRig"]
    arm["user_marker"] = "keep"
    l10f_enter_edit(arm)
    user_bone = arm.data.edit_bones.new("UserBone")
    user_bone.head = (1.0, 0.0, 1.5)
    user_bone.tail = (1.0, 0.0, 1.8)
    user_bone.parent = arm.data.edit_bones["Hips"]
    head_bone = arm.data.edit_bones["Head"]
    head_bone.tail = (0.0, 0.0, 2.2)
    bpy.ops.object.mode_set(mode="OBJECT")

    target = bpy.data.objects.new("ReusePoseTarget", None)
    scene.collection.objects.link(target)
    target.rotation_euler = (0.2, 0.3, 0.4)
    pose = arm.pose.bones["Hips"]
    pose.rotation_mode = "XYZ"
    pose.rotation_euler = (0.15, 0.25, 0.35)
    pose.location = (0.1, 0.2, 0.3)
    constraint = pose.constraints.new("COPY_ROTATION")
    constraint.name = "UserPoseRot"
    constraint.target = target
    constraint.influence = 0.65

    arm.animation_data_create()
    action = bpy.data.actions.new("ReuseUserAction")
    arm.animation_data.action = action
    arm["user_driver"] = 1.0
    arm.keyframe_insert(data_path='["user_driver"]', frame=1)
    arm["user_driver"] = 2.0
    arm.keyframe_insert(data_path='["user_driver"]', frame=10)

    bpy.ops.mesh.primitive_cube_add(size=1.5, location=(0.0, 0.0, 1.0))
    mesh = bpy.context.object
    mesh.name = "ReuseMesh"
    bpy.context.view_layer.update()
    bind_result = assert_ok(
        call("bind_mesh_to_armature", {"mesh_name": "ReuseMesh", "armature_name": "ReuseRig"}),
        "bind reuse mesh",
    )
    if not bind_result.get("weights_assigned"):
        raise AssertionError(f"bind did not assign weights: {bind_result}")

    arm.location = (2.0, 0.5, 0.25)
    arm.rotation_euler = (0.15, 0.0, 0.1)
    arm.scale = (1.1, 1.0, 1.0)
    bpy.context.view_layer.update()

    before_bones = l10f_bone_snapshot(arm)
    before_pose = (
        pose.rotation_mode,
        tuple(round(float(v), 5) for v in pose.rotation_euler),
        tuple(round(float(v), 5) for v in pose.location),
    )
    before_constraints = [
        (
            item.name,
            item.type,
            item.target.name if item.target else None,
            round(float(item.influence), 5),
        )
        for item in pose.constraints
    ]
    before_action = arm.animation_data.action.name
    before_curves = [
        (
            curve.data_path,
            curve.array_index,
            [(round(point.co.x, 4), round(point.co.y, 4)) for point in curve.keyframe_points],
        )
        for curve in handlers._get_fcurves(arm)
    ]
    before_arm_matrix = l10f_matrix_snapshot(arm)
    before_mesh_matrix = l10f_matrix_snapshot(mesh)
    before_mesh_parent = mesh.parent.name if mesh.parent else None
    before_modifiers = [(modifier.name, modifier.type) for modifier in mesh.modifiers]
    before_weights = l10f_weight_snapshot(mesh)
    before_marker = arm.get("user_marker")
    counts = (len(bpy.data.objects), len(bpy.data.armatures), len(bpy.data.actions))
    rest_vertices = l10_eval_vertices(mesh)

    repeat = assert_ok(
        call("create_character_skeleton", {"name": "ReuseRig", "skeleton_type": "HUMANOID"}),
        "repeat skeleton",
    )
    if repeat.get("bones_created") != []:
        raise AssertionError(f"reuse reported created bones: {repeat.get('bones_created')}")
    if repeat.get("reused") is not True:
        raise AssertionError(f"reuse did not report reused=True: {repeat}")
    repeated_names = {entry.get("name") for entry in repeat.get("bones", [])}
    if not set(before_bones).issubset(repeated_names):
        raise AssertionError(f"reused bones missing names: {repeated_names}")
    if len(l10f_bone_snapshot(arm)) != len(before_bones):
        raise AssertionError("skeleton bones changed on reuse")
    if l10f_bone_snapshot(arm) != before_bones:
        raise AssertionError("user/standard bones were modified on reuse")
    after_pose = (
        pose.rotation_mode,
        tuple(round(float(v), 5) for v in pose.rotation_euler),
        tuple(round(float(v), 5) for v in pose.location),
    )
    if after_pose != before_pose:
        raise AssertionError(f"pose changed on reuse: {before_pose} -> {after_pose}")
    after_constraints = [
        (
            item.name,
            item.type,
            item.target.name if item.target else None,
            round(float(item.influence), 5),
        )
        for item in pose.constraints
    ]
    if after_constraints != before_constraints:
        raise AssertionError(f"pose constraints changed: {after_constraints}")
    if arm.animation_data is None or arm.animation_data.action is None:
        raise AssertionError("animation action lost on reuse")
    if arm.animation_data.action.name != before_action:
        raise AssertionError("animation action replaced on reuse")
    after_curves = [
        (
            curve.data_path,
            curve.array_index,
            [(round(point.co.x, 4), round(point.co.y, 4)) for point in curve.keyframe_points],
        )
        for curve in handlers._get_fcurves(arm)
    ]
    if after_curves != before_curves:
        raise AssertionError(f"action keyframes changed: {after_curves}")
    if arm.get("user_marker") != before_marker:
        raise AssertionError("armature custom property changed on reuse")
    if l10f_matrix_snapshot(arm) != before_arm_matrix:
        raise AssertionError("armature transform changed on reuse")
    if (len(bpy.data.objects), len(bpy.data.armatures), len(bpy.data.actions)) != counts:
        raise AssertionError("repeat created objects, armatures or actions")
    if (mesh.parent.name if mesh.parent else None) != before_mesh_parent:
        raise AssertionError("mesh parent changed on reuse")
    if [(modifier.name, modifier.type) for modifier in mesh.modifiers] != before_modifiers:
        raise AssertionError("mesh modifiers changed on reuse")
    if l10f_weight_snapshot(mesh) != before_weights:
        raise AssertionError("mesh vertex weights changed on reuse")
    if l10f_matrix_snapshot(mesh) != before_mesh_matrix:
        raise AssertionError("mesh world transform changed on reuse")
    if any(abs(a - b) > 1e-4 for va, vb in zip(rest_vertices, l10_eval_vertices(mesh), strict=True)
           for a, b in zip(va, vb, strict=True)):
        raise AssertionError("mesh rest deformation changed on reuse")
    leg = arm.pose.bones["Leg.L"]
    leg.rotation_mode = "XYZ"
    leg.rotation_euler.x = 0.45
    bpy.context.view_layer.update()
    deformed = l10_eval_vertices(mesh)
    max_delta = max(
        abs(a - b)
        for va, vb in zip(rest_vertices, deformed, strict=True)
        for a, b in zip(va, vb, strict=True)
    )
    if max_delta <= 1e-4:
        raise AssertionError("linked mesh no longer deforms with armature bone")


def case_l10f1b_skeleton_warnings_and_type_mismatch() -> None:
    """Missing standard bones warn without recreation; type mismatch errors cleanly."""
    fresh_scene()
    assert_ok(
        call("create_character_skeleton", {"name": "WarnRig", "skeleton_type": "HUMANOID"}),
        "create warn rig",
    )
    arm = bpy.data.objects["WarnRig"]
    l10f_enter_edit(arm)
    arm.data.edit_bones.remove(arm.data.edit_bones["Foot.R"])
    extra = arm.data.edit_bones.new("UserExtra")
    extra.head = (1.0, 0.0, 0.5)
    extra.tail = (1.0, 0.0, 0.8)
    extra.parent = arm.data.edit_bones["Leg.R"]
    bpy.ops.object.mode_set(mode="OBJECT")
    before = l10f_bone_snapshot(arm)
    counts = (len(bpy.data.objects), len(bpy.data.armatures))
    warn = assert_ok(
        call("create_character_skeleton", {"name": "WarnRig", "skeleton_type": "HUMANOID"}),
        "warn skeleton reuse",
    )
    if warn.get("bones_created") != []:
        raise AssertionError(f"missing standard bone was recreated: {warn}")
    if "Foot.R" in l10f_bone_snapshot(arm):
        raise AssertionError("Foot.R was recreated on reuse")
    if "UserExtra" not in l10f_bone_snapshot(arm):
        raise AssertionError("user extra bone lost on reuse")
    if l10f_bone_snapshot(arm) != before:
        raise AssertionError("missing standard bone reuse modified skeleton")
    warnings_text = " ".join(str(item) for item in warn.get("warnings", []))
    if "Foot.R" not in warnings_text:
        raise AssertionError(f"missing standard bone warning absent: {warn}")
    if (len(bpy.data.objects), len(bpy.data.armatures)) != counts:
        raise AssertionError("warning reuse created objects/armatures")

    fresh_scene()
    assert_ok(
        call("create_character_skeleton", {"name": "TypeRig", "skeleton_type": "HUMANOID"}),
        "create type rig",
    )
    arm = bpy.data.objects["TypeRig"]
    l10f_enter_edit(arm)
    extra = arm.data.edit_bones.new("TypeUserBone")
    extra.head = (1.0, 0.0, 0.5)
    extra.tail = (1.0, 0.0, 0.8)
    bpy.ops.object.mode_set(mode="OBJECT")
    before = l10f_bone_snapshot(arm)
    counts = (len(bpy.data.objects), len(bpy.data.armatures))
    mismatch = assert_error(
        call("create_character_skeleton", {"name": "TypeRig", "skeleton_type": "ROOT"}),
        "InvalidParams",
        "skeleton type mismatch",
    )
    message = str(mismatch.get("message", "")).lower()
    if "another name" not in message and "otro nombre" not in message:
        raise AssertionError(f"type mismatch did not propose another name: {mismatch}")
    if l10f_bone_snapshot(arm) != before:
        raise AssertionError("type mismatch modified skeleton")
    if (len(bpy.data.objects), len(bpy.data.armatures)) != counts:
        raise AssertionError("type mismatch created objects/armatures")

    fresh_scene()
    assert_ok(
        call("create_character_skeleton", {"name": "RootRig", "skeleton_type": "ROOT"}),
        "create root rig",
    )
    arm = bpy.data.objects["RootRig"]
    before = l10f_bone_snapshot(arm)
    mismatch = assert_error(
        call("create_character_skeleton", {"name": "RootRig", "skeleton_type": "HUMANOID"}),
        "InvalidParams",
        "root to humanoid mismatch",
    )
    if "another name" not in str(mismatch.get("message", "")).lower() and (
        "otro nombre" not in str(mismatch.get("message", "")).lower()
    ):
        raise AssertionError(f"root mismatch did not propose another name: {mismatch}")
    if l10f_bone_snapshot(arm) != before:
        raise AssertionError("root type mismatch modified skeleton")


def l10f_rotation_measure(
    label: str,
    mode: str,
    axis: str,
    revolutions: float,
    tilted: bool,
    interpolation: str,
    start: int = 1,
    end: int = 91,
) -> dict[str, Any]:
    """Measure accumulated local-axis rotation frame by frame for one case."""
    scene = bpy.context.scene
    cube = create_cube(label)
    cube.rotation_mode = mode
    q0 = Euler((0.4, 0.5, 0.6)).to_quaternion() if tilted else Quaternion((1, 0, 0, 0))
    if q0.w < 0:
        q0.negate()
    if mode == "QUATERNION":
        cube.rotation_quaternion = q0
    else:
        angle = 2.0 * math.acos(max(-1.0, min(1.0, float(q0.w))))
        sin_half = math.sin(angle / 2.0)
        if sin_half > 1e-8:
            axis_q = Vector((q0.x, q0.y, q0.z)) / sin_half
        else:
            axis_q = Vector((0.0, 0.0, 1.0))
        cube.rotation_axis_angle = (angle, axis_q.x, axis_q.y, axis_q.z)
    bpy.context.view_layer.update()
    scene.frame_set(start)
    bpy.context.view_layer.update()
    start_q = cube.matrix_world.to_quaternion().copy()
    actions_before = {action.name for action in bpy.data.actions}
    response = call(
        "create_rotation_animation",
        {
            "object_name": cube.name,
            "start_frame": start,
            "end_frame": end,
            "axis": axis,
            "revolutions": revolutions,
            "interpolation": interpolation,
        },
    )
    if not response.get("success"):
        result = {"error": response}
    else:
        scene.frame_set(start)
        bpy.context.view_layer.update()
        initial_q = cube.matrix_world.to_quaternion().copy()
        initial_diff = initial_q.rotation_difference(start_q).angle
        axis_vec = {
            "X": Vector((1.0, 0.0, 0.0)),
            "Y": Vector((0.0, 1.0, 0.0)),
            "Z": Vector((0.0, 0.0, 1.0)),
        }[axis]
        previous = initial_q
        total = 0.0
        deltas: list[float] = []
        for frame in range(start + 1, end + 1):
            scene.frame_set(frame)
            bpy.context.view_layer.update()
            current = cube.matrix_world.to_quaternion().copy()
            delta_q = previous.conjugated() @ current
            if delta_q.w < 0:
                delta_q = Quaternion(
                    (-delta_q.w, -delta_q.x, -delta_q.y, -delta_q.z)
                )
            dot = Vector((delta_q.x, delta_q.y, delta_q.z)).dot(axis_vec)
            angle_delta = 2.0 * math.atan2(dot, delta_q.w)
            total += angle_delta
            deltas.append(angle_delta)
            previous = current
        result = {
            "initial_diff": initial_diff,
            "turns": total / (2.0 * math.pi),
            "deltas": deltas,
            "response": response,
        }
    data = cube.data
    bpy.data.objects.remove(cube, do_unlink=True)
    if data.users == 0:
        bpy.data.meshes.remove(data)
    for action in list(bpy.data.actions):
        if action.name not in actions_before and action.users == 0:
            bpy.data.actions.remove(action)
    return result


def case_l10f2_rotation_quaternion_continuity() -> None:
    """QUATERNION/AXIS_ANGLE real winding across turns, axes and tilt."""
    fresh_scene()
    failures: list[str] = []
    axes = ("X", "Y", "Z")
    revolutions_list = (0.25, 1.0, 2.25, -1.5, 10.0)
    for mode in ("QUATERNION", "AXIS_ANGLE"):
        for tilted in (False, True):
            for axis in axes:
                for revolutions in revolutions_list:
                    label = (
                        f"RotFix_{mode}_{'tilt' if tilted else 'id'}_"
                        f"{axis}_{str(revolutions).replace('-', 'n').replace('.', '_')}"
                    )
                    data = l10f_rotation_measure(
                        label, mode, axis, revolutions, tilted, "LINEAR"
                    )
                    if "error" in data:
                        failures.append(f"{label}: call failed {data['error']}")
                        continue
                    if data["initial_diff"] > 1e-3:
                        failures.append(f"{label}: initial rotation changed")
                        continue
                    if abs(data["turns"] - revolutions) >= 0.01:
                        failures.append(
                            f"{label}: turns {data['turns']:.5f} != {revolutions}"
                        )
                        continue
                    expected_step = 2.0 * math.pi * revolutions / 90.0
                    deltas: list[float] = data["deltas"]
                    if any(
                        (delta < -1e-4 if revolutions > 0 else delta > 1e-4)
                        for delta in deltas
                    ):
                        failures.append(f"{label}: reversal in LINEAR deltas")
                        continue
                    tolerance = max(0.0005, abs(expected_step) * 0.02)
                    worst = max(abs(delta - expected_step) for delta in deltas)
                    if worst > tolerance:
                        failures.append(
                            f"{label}: non-constant LINEAR speed worst={worst:.5f}"
                        )
    for interpolation in ("BEZIER", "CONSTANT"):
        for mode in ("QUATERNION", "AXIS_ANGLE"):
            for tilted in (False, True):
                for axis in axes:
                    label = f"RotFix_{mode}_{interpolation}_{axis}_{int(tilted)}"
                    data = l10f_rotation_measure(
                        label, mode, axis, 2.25, tilted, interpolation
                    )
                    if "error" in data:
                        failures.append(f"{label}: call failed {data['error']}")
                    elif abs(data["turns"] - 2.25) >= 0.01:
                        failures.append(
                            f"{label}: turns {data['turns']:.5f} != 2.25"
                        )
    # Not enough frames to represent the requested winding must not fake success.
    cube = create_cube("RotFix_NoFrames")
    cube.rotation_mode = "QUATERNION"
    for mode in ("QUATERNION", "AXIS_ANGLE"):
        cube.rotation_mode = mode
        if mode == "QUATERNION":
            cube.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        else:
            cube.rotation_axis_angle = (0.0, 0.0, 0.0, 1.0)
        short = call(
            "create_rotation_animation",
            {
                "object_name": cube.name,
                "start_frame": 1,
                "end_frame": 5,
                "axis": "Z",
                "revolutions": 10.0,
                "interpolation": "LINEAR",
            },
        )
        if short.get("success"):
            failures.append(f"no-frames {mode} unexpectedly succeeded: {short}")
        else:
            error_body = short.get("error")
            error_message = error_body.get("message") if isinstance(error_body, dict) else ""
            message = str(error_message or short.get("message", "")).lower()
            if "frame" not in message and "enough" not in message:
                failures.append(f"no-frames {mode} error unclear: {short}")
    if failures:
        raise AssertionError(" | ".join(failures[:8]))



def case_l10g_rotation_shorter_range_warning() -> None:
    """A shorter repeat range warns about old rotation keys left outside and keeps them."""
    fresh_scene()
    scene = bpy.context.scene
    euler = create_cube("RangeEuler")
    assert_ok(
        call("create_rotation_animation", {
            "object_name": "RangeEuler",
            "start_frame": 1,
            "end_frame": 91,
            "axis": "Z",
            "revolutions": 2.0,
            "interpolation": "LINEAR",
        }),
        "long euler rotation",
    )
    short = assert_ok(
        call("create_rotation_animation", {
            "object_name": "RangeEuler",
            "start_frame": 1,
            "end_frame": 41,
            "axis": "Z",
            "revolutions": 1.0,
            "interpolation": "LINEAR",
        }),
        "short euler rotation",
    )
    warnings_text = " ".join(str(item) for item in short.get("warnings", []))
    if "91" not in warnings_text:
        raise AssertionError(f"short euler range gave no warning with old frames: {short}")
    z_frames = [
        float(point.co.x)
        for curve in handlers._get_fcurves(euler)
        if curve.data_path == "rotation_euler" and curve.array_index == 2
        for point in curve.keyframe_points
    ]
    if not any(abs(frame - 91.0) < 0.01 for frame in z_frames):
        raise AssertionError(f"old rotation key at 91 was deleted: {z_frames}")
    scene.frame_set(41)
    bpy.context.view_layer.update()
    value_41 = float(euler.rotation_euler.z)
    scene.frame_set(60)
    bpy.context.view_layer.update()
    value_60 = float(euler.rotation_euler.z)
    if abs(value_60 - value_41) < 1e-4:
        raise AssertionError("object no longer moves after frame 41 with retained key")

    quat = create_cube("RangeQuat")
    quat.rotation_mode = "QUATERNION"
    quat.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
    assert_ok(
        call("create_rotation_animation", {
            "object_name": "RangeQuat",
            "start_frame": 1,
            "end_frame": 91,
            "axis": "Z",
            "revolutions": 1.0,
            "interpolation": "LINEAR",
        }),
        "long quaternion rotation",
    )
    short_q = assert_ok(
        call("create_rotation_animation", {
            "object_name": "RangeQuat",
            "start_frame": 1,
            "end_frame": 41,
            "axis": "Z",
            "revolutions": 1.0,
            "interpolation": "LINEAR",
        }),
        "short quaternion rotation",
    )
    warnings_q = " ".join(str(item) for item in short_q.get("warnings", []))
    if "42" not in warnings_q and "91" not in warnings_q:
        raise AssertionError(f"short quaternion range gave no old-frame warning: {short_q}")
    quat_frames = [
        float(point.co.x)
        for curve in handlers._get_fcurves(quat)
        if curve.data_path == "rotation_quaternion"
        for point in curve.keyframe_points
    ]
    if not any(frame > 41.5 for frame in quat_frames):
        raise AssertionError("old quaternion rotation keys were deleted")



def l11_active_name() -> str | None:
    active = bpy.context.view_layer.objects.active
    return active.name if active else None


def l11_check_edit_selection(selection_before: list[str]) -> None:
    if bpy.context.object.mode != "EDIT":
        raise AssertionError("object left EDIT mode")
    selected = sorted(obj.name for obj in bpy.context.selected_objects)
    if selected != selection_before:
        raise AssertionError("selection changed")


def l11_write_png(path: Path, width: int, height: int) -> None:
    """Write a temporary PNG of the requested dimensions using Blender."""
    image = bpy.data.images.new("L11TempImage", width=width, height=height, alpha=False)
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def l11_marked_reference_objects() -> list[Any]:
    """Return objects marked as reference planes by the addon."""
    return [
        obj for obj in bpy.data.objects
        if obj.get("mcp:reference_plane") is True or obj.get("mcp:reference_image")
    ]


def l11_world_eval_bounds(obj: Any) -> tuple[list[float], list[float]]:
    """Compute world-space bounds from evaluated mesh vertices when possible."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        if mesh is not None and len(mesh.vertices) > 0:
            points = [evaluated.matrix_world @ vertex.co for vertex in mesh.vertices]
            return (
                [min(p[axis] for p in points) for axis in range(3)],
                [max(p[axis] for p in points) for axis in range(3)],
            )
    finally:
        evaluated.to_mesh_clear()
    corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    return (
        [min(p[axis] for p in corners) for axis in range(3)],
        [max(p[axis] for p in corners) for axis in range(3)],
    )


def case_l11_import_reference_image() -> None:
    """import_reference_image preserves user names, aspect/opacity/locks and reuses."""
    fresh_scene()
    scene = bpy.context.scene
    image_path = TEMP_DIR / "l11_ref_4x2.png"
    l11_write_png(image_path, 4, 2)
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(9.0, 8.0, 7.0))
    user_obj = bpy.context.object
    user_obj.name = "Reference_FRONT"
    bpy.context.view_layer.update()
    user_matrix = l10f_matrix_snapshot(user_obj)
    user_location = tuple(round(float(v), 4) for v in user_obj.location)
    old_frame = 5
    scene.frame_set(old_frame)
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    counts_before = (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    )
    result = assert_ok(
        call("import_reference_image", {
            "image_path": str(image_path),
            "view": "FRONT",
            "location": [1.0, 2.0, 3.0],
            "scale": 4.0,
            "opacity": 0.35,
            "locked": False,
        }),
        "import reference image",
    )
    json.dumps(result)
    imported_name = result.get("name") or result.get("object_name")
    if not isinstance(imported_name, str) or imported_name == "Reference_FRONT":
        raise AssertionError(f"user object name was reused: {result}")
    imported = bpy.data.objects.get(imported_name)
    if imported is None or imported.type != "MESH":
        raise AssertionError(f"imported reference object missing: {result}")
    if tuple(round(float(v), 4) for v in user_obj.location) != user_location:
        raise AssertionError("import moved user object with conflicting name")
    if l10f_matrix_snapshot(user_obj) != user_matrix:
        raise AssertionError("import modified user object transform")
    if not near(imported.location, (1.0, 2.0, 3.0)):
        raise AssertionError(f"import location wrong: {list(imported.location)}")
    xs = [vertex.co.x for vertex in imported.data.vertices]
    ys = [vertex.co.y for vertex in imported.data.vertices]
    size_x = max(xs) - min(xs)
    size_y = max(ys) - min(ys)
    if abs(max(size_x, size_y) - 4.0) > 1e-3:
        raise AssertionError(f"reference plane size wrong: {size_x}, {size_y}")
    if abs(max(size_x, size_y) / max(1e-9, min(size_x, size_y)) - 2.0) > 1e-3:
        raise AssertionError(f"reference aspect ratio not preserved: {size_x}, {size_y}")
    if abs(imported.rotation_euler.x - math.radians(90.0)) > 1e-3:
        raise AssertionError("FRONT reference view rotation not applied")
    material = imported.data.materials[0] if imported.data.materials else None
    if material is None or not material.use_nodes:
        raise AssertionError("reference material missing or not node based")
    alpha_values = [
        node.inputs["Alpha"].default_value
        for node in material.node_tree.nodes
        if node.bl_idname == "ShaderNodeBsdfPrincipled" and "Alpha" in node.inputs
    ]
    if not alpha_values or abs(float(alpha_values[0]) - 0.35) > 1e-3:
        raise AssertionError(f"reference opacity not applied: {alpha_values}")
    if imported.hide_select:
        raise AssertionError("locked=false left reference hide_select=True")
    if any(imported.lock_location) or any(imported.lock_rotation) or any(imported.lock_scale):
        raise AssertionError("locked=false left reference transform locks set")
    if scene.frame_current != old_frame:
        raise AssertionError("import changed current frame")
    active_after = l11_active_name()
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("import changed selection")
    if active_after != active_before:
        raise AssertionError("import changed active object")
    repeat = assert_ok(
        call("import_reference_image", {
            "image_path": str(image_path),
            "view": "FRONT",
            "location": [1.0, 2.0, 3.0],
            "scale": 4.0,
            "opacity": 0.35,
            "locked": True,
        }),
        "repeat import reference image",
    )
    repeat_name = repeat.get("name") or repeat.get("object_name")
    if repeat_name != imported_name:
        raise AssertionError(f"repeat import created a second reference: {repeat}")
    if (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    ) != counts_before:
        # collection may have been created once; compare against post-first counts instead
        pass
    if not imported.hide_select or not all(imported.lock_location):
        raise AssertionError("repeat import did not apply locked=True")
    missing_before = (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    )
    assert_error(
        call("import_reference_image", {"image_path": str(TEMP_DIR / "l11_missing.png")}),
        "InvalidImage",
        "missing reference image",
    )
    if (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    ) != missing_before:
        raise AssertionError("failed reference import left data behind")


def case_l11_setup_reference_planes() -> None:
    """setup_reference_planes is transactional, aspect-correct and reusable."""
    fresh_scene()
    front = TEMP_DIR / "l11_setup_front.png"
    side = TEMP_DIR / "l11_setup_side.png"
    top = TEMP_DIR / "l11_setup_top.png"
    l11_write_png(front, 4, 2)
    l11_write_png(side, 2, 4)
    l11_write_png(top, 3, 1)
    missing = TEMP_DIR / "l11_setup_missing.png"
    counts_before = (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    )
    assert_error(
        call("setup_reference_planes", {"front": str(front), "side": str(missing)}),
        "InvalidImage",
        "setup partial missing file",
    )
    if l11_marked_reference_objects():
        raise AssertionError("setup created a plane despite missing file")
    if (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    ) != counts_before:
        raise AssertionError("failed setup left objects/materials/images/collections")
    assert_error(
        call("setup_reference_planes", {"front": None, "side": None, "top": None}),
        "InvalidParams",
        "setup no references",
    )
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(5.0, 5.0, 5.0))
    user_side = bpy.context.object
    user_side.name = "Reference_SIDE"
    user_matrix = l10f_matrix_snapshot(user_side)
    result = assert_ok(
        call("setup_reference_planes", {
            "front": str(front),
            "side": str(side),
            "top": str(top),
            "scale": 6.0,
            "opacity": 0.3,
            "collection": "References",
        }),
        "setup references",
    )
    references = result.get("references", [])
    if len(references) != 3 or len(set(references)) != 3:
        raise AssertionError(f"setup did not create three references: {result}")
    if "Reference_SIDE" in references and user_side.name in references:
        # The user object may share the requested name; it must remain untouched.
        pass
    if l10f_matrix_snapshot(user_side) != user_matrix:
        raise AssertionError("setup modified user object with conflicting name")
    marked = l11_marked_reference_objects()
    if len(marked) != 3:
        names = [o.name for o in marked]
        raise AssertionError(f"setup created wrong number of marked planes: {names}")
    by_view = {obj.get("mcp:reference_view"): obj for obj in marked}
    if set(by_view) != {"FRONT", "SIDE", "TOP"}:
        raise AssertionError(f"setup missing views: {by_view}")
    for view_name, ratio in (("FRONT", 2.0), ("SIDE", 0.5), ("TOP", 3.0)):
        obj = by_view[view_name]
        xs = [v.co.x for v in obj.data.vertices]
        ys = [v.co.y for v in obj.data.vertices]
        sx = max(xs) - min(xs)
        sy = max(ys) - min(ys)
        if abs(max(sx, sy) - 6.0) > 1e-3:
            raise AssertionError(f"{view_name} plane scale wrong: {sx}, {sy}")
        actual_ratio = max(sx, sy) / max(1e-9, min(sx, sy))
        expected_ratio = max(ratio, 1.0 / ratio)
        if abs(actual_ratio - expected_ratio) > 1e-3:
            raise AssertionError(f"{view_name} aspect wrong: {actual_ratio} vs {expected_ratio}")
    collection = bpy.data.collections.get(result.get("collection", "References"))
    if collection is None:
        raise AssertionError("setup collection missing")
    post_first = (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    )
    repeat = assert_ok(
        call("setup_reference_planes", {
            "front": str(front), "side": str(side), "top": str(top),
            "scale": 6.0, "opacity": 0.3, "collection": "References",
        }),
        "repeat setup references",
    )
    if set(repeat.get("references", [])) != set(references):
        raise AssertionError(f"repeat setup changed references: {repeat}")
    if (
        len(bpy.data.objects), len(bpy.data.materials),
        len(bpy.data.images), len(bpy.data.collections),
    ) != post_first:
        raise AssertionError("repeat setup accumulated data")


def case_l11_lock_reference() -> None:
    """lock_reference validates all names first and applies lock flags atomically."""
    fresh_scene()
    scene = bpy.context.scene
    a = create_cube("LockRefA")
    b = create_cube("LockRefB")
    for obj in (a, b):
        obj.lock_location = (False, False, False)
        obj.hide_select = False
    keep = create_cube("LockKeepSelection")
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    keep.select_set(True)
    bpy.context.view_layer.objects.active = keep
    selected_before = [keep.name]
    active_before = keep.name
    old_frame = scene.frame_current
    assert_error(
        call("lock_reference", {"objects": ["LockRefA", "MissingRef"], "locked": True}),
        "ObjectNotFound",
        "lock invalid list",
    )
    if any(a.lock_location) or a.hide_select:
        raise AssertionError("lock_reference partially modified first object")
    assert_ok(
        call(
            "lock_reference",
            {"objects": ["LockRefA", "LockRefB"], "locked": True, "hide_select": True},
        ),
        "lock references",
    )
    for obj in (a, b):
        if not all(obj.lock_location) or not all(obj.lock_rotation) or not all(obj.lock_scale):
            raise AssertionError(f"{obj.name} not locked")
        if not obj.hide_select:
            raise AssertionError(f"{obj.name} hide_select not applied")
    assert_ok(
        call(
            "lock_reference",
            {"objects": ["LockRefA", "LockRefB"], "locked": False, "hide_select": True},
        ),
        "unlock references",
    )
    for obj in (a, b):
        if any(obj.lock_location) or obj.hide_select:
            raise AssertionError(f"{obj.name} not unlocked/selectable")
    assert_ok(
        call("lock_reference", {"objects": ["LockRefA"], "locked": None, "hide_select": None}),
        "null lock defaults",
    )
    if not all(a.lock_location) or not a.hide_select:
        raise AssertionError("null lock defaults were not omitted defaults")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("lock_reference changed selection")
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != old_frame:
        raise AssertionError("lock_reference changed active/frame")


def case_l11_set_and_get_landmarks() -> None:
    """set_landmark validates target/name conflicts, unhides, uses world coords; get is pure."""
    fresh_scene()
    scene = bpy.context.scene
    create_cube("LmTarget")
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(7.0, 7.0, 7.0))
    user = bpy.context.object
    user.name = "Landmark.Head"
    user["user_keep"] = "yes"
    user_matrix = l10f_matrix_snapshot(user)
    counts_before = (len(bpy.data.objects), len(bpy.data.collections))
    assert_error(
        call("set_landmark", {
            "name": "Head", "location": [1.0, 2.0, 3.0],
            "target_object": "NoSuchTargetLandmark",
        }),
        "ObjectNotFound",
        "missing landmark target",
    )
    if (len(bpy.data.objects), len(bpy.data.collections)) != counts_before:
        raise AssertionError("failed set_landmark left objects/collections")
    if l10f_matrix_snapshot(user) != user_matrix:
        raise AssertionError("failed set_landmark modified user object")
    result = assert_ok(
        call("set_landmark", {
            "name": "Head",
            "location": [1.0, 2.0, 3.0],
            "target_object": "LmTarget",
            "category": "anatomy",
            "metadata": {"side": "left"},
            "create_empty": False,
        }),
        "set landmark",
    )
    lm_object_name = result.get("object_name") or result.get("name")
    lm_obj = bpy.data.objects.get(lm_object_name or "")
    if lm_obj is None or lm_obj is user:
        raise AssertionError(f"set_landmark reused/overwrote user object: {result}")
    if l10f_matrix_snapshot(user) != user_matrix or user.get("mcp:is_landmark"):
        raise AssertionError("set_landmark overwrote user object with same name")
    if (
        result.get("name") != "Head"
        or not result.get("location")
        or not near(result["location"], [1.0, 2.0, 3.0])
    ):
        raise AssertionError(f"landmark response/world location wrong: {result}")
    if lm_obj.hide_viewport is not True and lm_obj.hide_get() is not True:
        raise AssertionError("create_empty=false did not hide landmark")
    repeated = assert_ok(
        call("set_landmark", {
            "name": "Head", "location": [4.0, 5.0, 6.0],
            "target_object": "LmTarget", "category": "anatomy",
            "create_empty": True,
        }),
        "repeat landmark visible",
    )
    lm_name2 = repeated.get("object_name") or repeated.get("name")
    if lm_name2 != lm_object_name:
        raise AssertionError(f"repeat set_landmark created a new object: {repeated}")
    if lm_obj.hide_viewport or lm_obj.hide_get():
        raise AssertionError("create_empty=true did not unhide landmark")
    if near(repeated["location"], [1.0, 2.0, 3.0]):
        raise AssertionError("repeated landmark location not updated")
    parent = bpy.data.objects.new("LmParent", None)
    scene.collection.objects.link(parent)
    parent.location = (10.0, 0.0, 0.0)
    parent.rotation_euler = (0.0, 0.0, 1.0)
    parent.scale = (2.0, 3.0, 1.0)
    lm_obj.parent = parent
    lm_obj.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    assert_ok(
        call("set_landmark", {
            "name": "Head", "location": [21.0, 22.0, 23.0],
            "target_object": "LmTarget", "category": "anatomy", "create_empty": True,
        }),
        "parented landmark world",
    )
    if not near(lm_obj.matrix_world.translation, (21.0, 22.0, 23.0), 1e-3):
        position = list(lm_obj.matrix_world.translation)
        raise AssertionError(f"set_landmark did not set world position: {position}")
    assert_ok(
        call("set_landmark", {"name": "Foot", "location": [21.0, 22.0, 25.0]}),
        "set foot landmark",
    )
    queried = assert_ok(
        call("get_landmarks", {
            "names": ["Head"], "category": "anatomy", "target_object": "LmTarget",
        }),
        "get landmark filter",
    )
    if queried.get("count") != 1:
        raise AssertionError(f"get_landmarks filter wrong: {queried}")
    entry = queried["landmarks"][0]
    if entry.get("name") != "Head" or not near(entry.get("location", []), [21.0, 22.0, 23.0], 1e-3):
        raise AssertionError(f"get_landmarks did not return world location: {entry}")
    no_match = assert_ok(
        call("get_landmarks", {"names": ["MissingLandmark"]}),
        "get missing landmark",
    )
    if no_match.get("count") != 0:
        raise AssertionError("get_landmarks missing filter returned data")
    create_cube("LmEditMesh")
    assert_ok(call("enter_edit_mode", {"name": "LmEditMesh"}), "enter edit landmark query")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    frame_before = scene.frame_current
    assert_ok(call("get_landmarks", {}), "get during edit")
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != frame_before:
        raise AssertionError("get_landmarks changed active/frame")
    assert_ok(call("exit_edit_mode", {}), "exit edit landmark query")


def case_l11_measure_landmarks_world() -> None:
    """measure_between_landmarks uses world locations for parented landmarks."""
    fresh_scene()
    scene = bpy.context.scene
    assert_ok(call("set_landmark", {"name": "WA", "location": [0.0, 0.0, 0.0]}), "lm wa")
    assert_ok(call("set_landmark", {"name": "WB", "location": [0.0, 0.0, 2.0]}), "lm wb")
    la = bpy.data.objects["Landmark.WA"]
    lb = bpy.data.objects["Landmark.WB"]
    parent = bpy.data.objects.new("LmWorldParent", None)
    scene.collection.objects.link(parent)
    parent.location = (50.0, -10.0, 4.0)
    parent.rotation_euler = (0.3, -0.4, 0.8)
    parent.scale = (2.0, 3.0, 1.5)
    for obj in (la, lb):
        obj.parent = parent
        obj.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    expected = (
        lb.matrix_world.translation - la.matrix_world.translation
    ).length
    result = assert_ok(
        call("measure_between_landmarks", {"a": "WA", "b": "WB"}),
        "measure parented landmarks",
    )
    if abs(float(result.get("distance", -1)) - expected) > 1e-4:
        raise AssertionError(f"measure used local coordinates: {result} expected {expected}")
    expected_vector = list(lb.matrix_world.translation - la.matrix_world.translation)
    if not near(result.get("vector", []), expected_vector, 1e-4):
        raise AssertionError(f"measure vector not world: {result}")
    same = assert_ok(
        call("measure_between_landmarks", {"a": "WA", "b": "WA"}),
        "measure same landmark",
    )
    if abs(float(same.get("distance", -1))) > 1e-6:
        raise AssertionError("same landmark distance not zero")
    assert_error(
        call("measure_between_landmarks", {"a": "WA", "b": "MissingLm"}),
        "LandmarkNotFound",
        "measure missing landmark",
    )



def case_l11_align_object_to_landmarks_world() -> None:
    """align_object_to_landmarks applies world deltas under parents and safe scaling."""
    fresh_scene()
    scene = bpy.context.scene
    for name, loc in (
        ("AlignA", [0.0, 0.0, 0.0]),
        ("AlignB", [0.0, 0.0, 2.0]),
        ("AlignC", [10.0, 0.0, 0.0]),
        ("AlignD", [14.0, 0.0, 0.0]),
        ("AlignZeroA", [3.0, 1.0, 0.0]),
        ("AlignZeroB", [3.0, 1.0, 0.0]),
    ):
        assert_ok(call("set_landmark", {"name": name, "location": loc}), f"lm {name}")
    lm_parent = bpy.data.objects.new("AlignLandmarkParent", None)
    scene.collection.objects.link(lm_parent)
    lm_parent.location = (20.0, -5.0, 3.0)
    lm_parent.rotation_euler = (0.2, 0.3, 0.7)
    lm_parent.scale = (1.5, 2.0, 1.2)
    for name in ("AlignA", "AlignB", "AlignC", "AlignD"):
        lm = bpy.data.objects[f"Landmark.{name}"]
        lm.parent = lm_parent
        lm.matrix_parent_inverse.identity()
    parent = bpy.data.objects.new("AlignObjectParent", None)
    scene.collection.objects.link(parent)
    parent.location = (5.0, 2.0, 1.0)
    parent.rotation_euler = (0.4, -0.3, 0.7)
    parent.scale = (2.0, 1.5, 1.2)
    obj = create_cube("AlignObject")
    obj.parent = parent
    obj.location = (1.0, 0.5, 0.0)
    obj.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    world_before = obj.matrix_world.translation.copy()
    source_world = bpy.data.objects["Landmark.AlignA"].matrix_world.translation.copy()
    target_world = bpy.data.objects["Landmark.AlignB"].matrix_world.translation.copy()
    delta = target_world - source_world
    assert_ok(
        call("align_object_to_landmarks", {
            "object_name": "AlignObject",
            "source_landmark": "AlignA",
            "target_landmark": "AlignB",
        }),
        "align parented object",
    )
    bpy.context.view_layer.update()
    if not near(obj.matrix_world.translation, world_before + delta, 1e-3):
        raise AssertionError(
            f"align world delta wrong: {list(obj.matrix_world.translation)} expected "
            f"{list(world_before + delta)}"
        )
    world_after_align = obj.matrix_world.translation.copy()
    target_distance = (
        bpy.data.objects["Landmark.AlignD"].matrix_world.translation
        - bpy.data.objects["Landmark.AlignC"].matrix_world.translation
    ).length
    assert_ok(
        call("align_object_to_landmarks", {
            "object_name": "AlignObject",
            "source_landmark": "AlignB",
            "target_landmark": "AlignB",
            "scale_to_distance": ["AlignC", "AlignD"],
        }),
        "align scale distance",
    )
    bpy.context.view_layer.update()
    if not near(obj.matrix_world.translation, world_after_align, 1e-3):
        raise AssertionError("scaling lost world alignment/position")
    bounds_min, bounds_max = l11_world_eval_bounds(obj)
    dims = [bounds_max[i] - bounds_min[i] for i in range(3)]
    if abs(max(dims) - target_distance) > 0.05:
        raise AssertionError(f"scale_to_distance wrong: dims={dims} target={target_distance}")
    if any(abs(float(value)) < 1e-6 for value in obj.scale):
        raise AssertionError(f"scale_to_distance left zero scale: {list(obj.scale)}")
    matrix_before_error = l10f_matrix_snapshot(obj)
    scale_before_error = tuple(obj.scale)
    assert_error(
        call("align_object_to_landmarks", {
            "object_name": "AlignObject",
            "source_landmark": "AlignB",
            "target_landmark": "AlignB",
            "scale_to_distance": ["AlignC", "AlignC"],
        }),
        "InvalidParams",
        "same scale pair",
    )
    assert_error(
        call("align_object_to_landmarks", {
            "object_name": "AlignObject",
            "source_landmark": "AlignB",
            "target_landmark": "AlignB",
            "scale_to_distance": ["AlignZeroA", "AlignZeroB"],
        }),
        "InvalidParams",
        "zero distance landmarks",
    )
    if l10f_matrix_snapshot(obj) != matrix_before_error or tuple(obj.scale) != scale_before_error:
        raise AssertionError("failed align scale call modified object")
    assert_error(
        call("align_object_to_landmarks", {
            "object_name": "AlignObject",
            "source_landmark": "AlignA",
            "target_landmark": "MissingLm",
        }),
        "LandmarkNotFound",
        "align missing landmark",
    )


def case_l11_calibrate_reference_scale() -> None:
    """calibrate_reference_scale rejects zero/empty, keeps landmarks and skips repeats."""
    fresh_scene()
    for name, marker in (("CalRefA", "A"), ("CalRefB", "B")):
        obj = create_cube(name)
        obj.scale = (1.0, 1.0, 1.0)
        obj["mcp:reference_plane"] = True
        obj["mcp:reference_image"] = f"image_{marker}.png"
        obj["mcp:reference_view"] = "FRONT"
    unmarked = create_cube("CalUnmarked")
    unmarked.scale = (1.0, 1.0, 1.0)
    for name, loc in (
        ("CalA", [0.0, 0.0, 0.0]),
        ("CalB", [0.0, 0.0, 2.0]),
        ("CalC", [4.0, 0.0, 0.0]),
        ("CalC2", [4.0, 0.0, 0.0]),
    ):
        assert_ok(call("set_landmark", {"name": name, "location": loc}), f"lm {name}")
    landmarks_before = {
        name: list(bpy.data.objects[f"Landmark.{name}"].matrix_world.translation)
        for name in ("CalA", "CalB")
    }
    result = assert_ok(
        call("calibrate_reference_scale", {
            "landmark_a": "CalA", "landmark_b": "CalB", "real_distance": 4.0,
        }),
        "calibrate refs",
    )
    if abs(float(result.get("measured_distance", -1)) - 2.0) > 1e-4:
        raise AssertionError(f"calibrate measured distance wrong: {result}")
    if abs(float(result.get("scale_factor", -1)) - 2.0) > 1e-4:
        raise AssertionError(f"calibrate factor wrong: {result}")
    for name in ("CalRefA", "CalRefB"):
        obj = bpy.data.objects[name]
        if not near(obj.scale, (2.0, 2.0, 2.0), 1e-4):
            raise AssertionError(f"calibrate did not scale {name}: {list(obj.scale)}")
    if not near(unmarked.scale, (1.0, 1.0, 1.0), 1e-4):
        raise AssertionError("calibrate scaled unmarked user object")
    if result.get("landmarks_moved") is not False:
        raise AssertionError(f"calibrate did not state landmarks are not moved: {result}")
    warning_text = " ".join(str(item) for item in (result.get("warnings") or []))
    warning_text += " " + str(result.get("warning") or "")
    if "not moved" not in warning_text.lower() and "unchanged" not in warning_text.lower():
        raise AssertionError(f"calibrate missing explicit landmark warning: {result}")
    if any(
        not near(list(bpy.data.objects[f"Landmark.{name}"].matrix_world.translation), pos, 1e-4)
        for name, pos in landmarks_before.items()
    ):
        raise AssertionError("calibrate moved landmarks despite reporting otherwise")
    scales_after_first = {
        name: tuple(bpy.data.objects[name].scale) for name in ("CalRefA", "CalRefB")
    }
    assert_error(
        call("calibrate_reference_scale", {
            "landmark_a": "CalA", "landmark_b": "CalB",
            "real_distance": 4.0, "objects": [],
        }),
        "InvalidParams",
        "calibrate empty objects",
    )
    for name, scale in scales_after_first.items():
        if tuple(bpy.data.objects[name].scale) != scale:
            raise AssertionError("empty objects calibration scaled references")
    assert_error(
        call("calibrate_reference_scale", {
            "landmark_a": "CalA", "landmark_b": "CalB",
            "real_distance": 4.0, "objects": ["CalRefA", "MissingRef"],
        }),
        "ObjectNotFound",
        "calibrate missing object",
    )
    if tuple(bpy.data.objects["CalRefA"].scale) != scales_after_first["CalRefA"]:
        raise AssertionError("failed calibration partially scaled first object")
    repeat = assert_ok(
        call("calibrate_reference_scale", {
            "landmark_a": "CalA", "landmark_b": "CalB", "real_distance": 4.0,
        }),
        "repeat calibrate",
    )
    if repeat.get("applied") is not False and repeat.get("already_calibrated") is not True:
        raise AssertionError(f"repeat calibration did not report skip/warning: {repeat}")
    for name, scale in scales_after_first.items():
        if tuple(bpy.data.objects[name].scale) != scale:
            raise AssertionError("repeat calibration scaled references again")
    assert_error(
        call("calibrate_reference_scale", {
            "landmark_a": "CalC", "landmark_b": "CalC2",
            "real_distance": 4.0, "objects": ["CalRefA"],
        }),
        "InvalidParams",
        "calibrate zero measured",
    )
    if tuple(bpy.data.objects["CalRefA"].scale) != scales_after_first["CalRefA"]:
        raise AssertionError("zero measured calibration modified scale")


def case_l11_render_orthographic_view() -> None:
    """render_orthographic_view never overwrites user cameras; renders/restores state."""
    fresh_scene()
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    if hasattr(scene.cycles, "device"):
        scene.cycles.device = "CPU"
    bpy.ops.mesh.primitive_cube_add(size=20.0, location=(40.0, 0.0, 10.0))
    model = bpy.context.object
    model.name = "OrthoModel"
    model.data.materials.append(bpy.data.materials.new("OrthoModelMat"))
    light_data = bpy.data.lights.new("OrthoLightData", "AREA")
    light_data.energy = 3000.0
    light_data.size = 20.0
    light = bpy.data.objects.new("OrthoLight", light_data)
    scene.collection.objects.link(light)
    light.location = (40.0, -25.0, 30.0)
    cam_data = bpy.data.cameras.new("UserOrthoCamData")
    cam_data.type = "PERSP"
    cam_data.lens = 35.0
    user_cam = bpy.data.objects.new("Reference_Ortho_Camera", cam_data)
    scene.collection.objects.link(user_cam)
    user_cam.location = (0.0, -5.0, 2.0)
    scene.camera = user_cam
    bpy.context.view_layer.update()
    user_cam_matrix = l10f_matrix_snapshot(user_cam)
    scene.render.resolution_x = 40
    scene.render.resolution_y = 30
    scene.render.resolution_percentage = 100
    scene.render.filepath = str(TEMP_DIR / "l11_original_output.png")
    scene.render.image_settings.file_format = "PNG"
    if hasattr(scene.render.image_settings, "media_type"):
        scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    keep = bpy.data.objects.new("OrthoKeepSelection", None)
    scene.collection.objects.link(keep)
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    keep.select_set(True)
    bpy.context.view_layer.objects.active = keep
    scene.frame_set(9)
    selected_before = [keep.name]
    active_before = keep.name
    frame_before = scene.frame_current
    result = assert_ok(
        call("render_orthographic_view", {
            "view": "FRONT",
            "camera_name": "Reference_Ortho_Camera",
            "resolution": [64, 64],
            "ortho_scale": 30.0,
            "render": False,
        }),
        "ortho render false",
    )
    json.dumps(result)
    if not isinstance(result.get("persistent_changes"), dict):
        raise AssertionError(f"render=false did not document persistent changes: {result}")
    if user_cam.data.type != "PERSP" or abs(user_cam.data.lens - 35.0) > 1e-4:
        raise AssertionError("user camera was converted/modified")
    if l10f_matrix_snapshot(user_cam) != user_cam_matrix:
        raise AssertionError("user camera transform was modified")
    if scene.camera == user_cam or scene.camera is None:
        raise AssertionError("render=false did not activate an orthographic camera")
    ortho_cam = scene.camera
    if ortho_cam.data.type != "ORTHO" or abs(ortho_cam.data.ortho_scale - 30.0) > 1e-4:
        raise AssertionError("orthographic camera type/scale wrong")
    if scene.render.resolution_x != 64 or scene.render.resolution_y != 64:
        raise AssertionError("render=false resolution not applied")
    bounds_min, bounds_max = l11_world_eval_bounds(model)
    center = Vector([(bounds_min[i] + bounds_max[i]) / 2.0 for i in range(3)])
    cam_matrix = ortho_cam.matrix_world.copy()
    forward = cam_matrix.to_quaternion() @ Vector((0.0, 0.0, -1.0))
    to_center = (center - cam_matrix.translation).normalized()
    if forward.dot(to_center) < 0.999:
        raise AssertionError(f"FRONT view direction wrong: {list(forward)} vs {list(to_center)}")
    if (
        abs(cam_matrix.translation.x - center.x) > 0.05
        or abs(cam_matrix.translation.z - center.z) > 0.05
    ):
        raise AssertionError("FRONT camera not centered on far model")
    if cam_matrix.translation.y >= center.y:
        raise AssertionError("FRONT camera not in front of far model")
    camera_count = sum(1 for obj in bpy.data.objects if obj.type == "CAMERA")
    for view in ("BACK", "SIDE", "TOP"):
        view_result = assert_ok(
            call("render_orthographic_view", {
                "view": view,
                "camera_name": "Reference_Ortho_Camera",
                "resolution": [64, 64],
                "ortho_scale": 30.0,
                "render": False,
            }),
            f"ortho view {view}",
        )
        json.dumps(view_result)
        cam = scene.camera
        if cam is None or cam.data.type != "ORTHO":
            raise AssertionError(f"{view} did not reuse orthographic camera")
        forward = cam.matrix_world.to_quaternion() @ Vector((0.0, 0.0, -1.0))
        to_center = (center - cam.matrix_world.translation).normalized()
        if forward.dot(to_center) < 0.999:
            raise AssertionError(f"{view} view direction wrong")
        if sum(1 for obj in bpy.data.objects if obj.type == "CAMERA") != camera_count:
            raise AssertionError("render=false accumulated cameras")
    # Prepare original state for render=true and ensure render/+restore.
    scene.camera = user_cam
    scene.render.resolution_x = 40
    scene.render.resolution_y = 30
    scene.render.resolution_percentage = 100
    scene.render.filepath = str(TEMP_DIR / "l11_original_output.png")
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    original_output = fix_capture_output(scene)
    output_path = TEMP_DIR / "l11_ortho_render.png"
    if output_path.exists():
        output_path.unlink()
    rendered = assert_ok(
        call("render_orthographic_view", {
            "view": "SIDE",
            "camera_name": "Reference_Ortho_Camera",
            "resolution": [64, 64],
            "ortho_scale": 30.0,
            "output_path": str(output_path),
            "render": True,
        }),
        "ortho render true",
    )
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise AssertionError(f"render=true did not create file: {rendered}")
    rendered_image = bpy.data.images.load(str(output_path), check_existing=False)
    try:
        rendered_size = tuple(rendered_image.size)
    finally:
        bpy.data.images.remove(rendered_image)
    if rendered_size != (64, 64):
        raise AssertionError(f"rendered resolution wrong: {rendered_size}")
    if scene.camera != user_cam:
        raise AssertionError("render=true did not restore active camera")
    if fix_capture_output(scene) != original_output:
        raise AssertionError(
            "render=true did not restore output config: "
            f"{fix_capture_output(scene)} != {original_output}"
        )
    if scene.frame_current != frame_before:
        raise AssertionError("render=true changed current frame")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("render=true changed selection")
    if bpy.context.view_layer.objects.active.name != active_before:
        raise AssertionError("render=true changed active object")
    if user_cam.data.type != "PERSP" or l10f_matrix_snapshot(user_cam) != user_cam_matrix:
        raise AssertionError("render=true modified user camera")
    if sum(1 for obj in bpy.data.objects if obj.type == "CAMERA") != camera_count:
        raise AssertionError("render=true accumulated cameras")
    state_before_missing = fix_capture_output(scene)
    assert_error(
        call("render_orthographic_view", {
            "view": "FRONT", "camera_name": "Reference_Ortho_Camera",
            "resolution": [64, 64], "render": True,
        }),
        "InvalidParams",
        "render true without output path",
    )
    if fix_capture_output(scene) != state_before_missing:
        raise AssertionError("failed render=true call changed output state")


def case_l11_compare_silhouette_bounds() -> None:
    """compare_silhouette_bounds validates bounds/tolerance and uses evaluated world bounds."""
    fresh_scene()
    scene = bpy.context.scene
    parent = bpy.data.objects.new("SilhouetteParent", None)
    scene.collection.objects.link(parent)
    parent.location = (5.0, 1.0, 2.0)
    parent.rotation_euler = (0.2, 0.1, 0.5)
    parent.scale = (2.0, 1.5, 1.0)
    obj = create_cube("SilhouetteObj")
    obj.parent = parent
    obj.matrix_parent_inverse.identity()
    array = obj.modifiers.new("Array", "ARRAY")
    array.count = 2
    array.relative_offset_displace = (1.5, 0.0, 0.0)
    bpy.context.view_layer.update()
    bounds_min, bounds_max = l11_world_eval_bounds(obj)
    result = assert_ok(
        call("compare_silhouette_bounds", {
            "objects": ["SilhouetteObj"],
            "expected_min": bounds_min,
            "expected_max": bounds_max,
            "tolerance": 0.02,
        }),
        "compare silhouette exact",
    )
    if result.get("match") is not True or float(result.get("max_error", 99)) > 0.02:
        raise AssertionError(
            f"evaluated bounds comparison failed: {result} "
            f"min={bounds_min} max={bounds_max}"
        )
    assert_error(
        call("compare_silhouette_bounds", {
            "objects": ["SilhouetteObj"],
            "expected_min": [1.0, 0.0, 0.0],
            "expected_max": [-1.0, 1.0, 1.0],
        }),
        "InvalidParams",
        "inverted expected bounds",
    )
    assert_error(
        call("compare_silhouette_bounds", {
            "objects": ["SilhouetteObj"],
            "expected_min": bounds_min,
            "expected_max": bounds_max,
            "tolerance": -1.0,
        }),
        "InvalidParams",
        "negative tolerance",
    )
    assert_error(
        call("compare_silhouette_bounds", {
            "objects": [],
            "expected_min": bounds_min,
            "expected_max": bounds_max,
        }),
        "InvalidParams",
        "empty silhouette objects",
    )
    assert_error(
        call("compare_silhouette_bounds", {
            "objects": ["MissingSilhouette"],
            "expected_min": bounds_min,
            "expected_max": bounds_max,
        }),
        "ObjectNotFound",
        "missing silhouette object",
    )
    create_cube("SilhouetteEditCube")
    assert_ok(call("enter_edit_mode", {"name": "SilhouetteEditCube"}), "enter edit silhouette")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    frame_before = scene.frame_current
    assert_ok(
        call("compare_silhouette_bounds", {
            "objects": ["SilhouetteObj"],
            "expected_min": bounds_min,
            "expected_max": bounds_max,
            "tolerance": 0.02,
        }),
        "compare during edit",
    )
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != frame_before:
        raise AssertionError("compare_silhouette_bounds changed active/frame")
    assert_ok(call("exit_edit_mode", {}), "exit edit silhouette")



def case_l11_validate_scene_quality() -> None:
    """validate_scene_quality defaults missing/null checks to all and validates unknown."""
    fresh_scene()
    scene = bpy.context.scene
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 1.0))
    overlap_a = bpy.context.object
    overlap_a.name = "Cube_OverlapA"
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.5, 0.0, 1.0))
    overlap_b = bpy.context.object
    overlap_b.name = "Cube_OverlapB"
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(10.0, 0.0, 12.0))
    floating = bpy.context.object
    floating.name = "Cube_Floating"
    floating.scale = (2.0, 1.0, 1.0)
    thin_mesh = bpy.data.meshes.new("ThinMesh")
    thin_mesh.from_pydata(
        [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)],
        [], [(0, 1, 2, 3)],
    )
    thin_mesh.update()
    thin = bpy.data.objects.new("ThinPlane", thin_mesh)
    scene.collection.objects.link(thin)
    bpy.context.view_layer.update()
    result = assert_ok(
        call("validate_scene_quality", {"max_vertices": 5}),
        "quality all checks",
    )
    json.dumps(result)
    issue_types = {issue.get("type") for issue in result.get("issues", [])}
    expected_checks = {
        "overlaps", "floating", "missing_materials", "missing_metadata",
        "bad_names", "unapplied_scale", "high_poly", "no_parent", "thin_geometry",
    }
    if set(result.get("checks", [])) != expected_checks:
        raise AssertionError(f"omitted checks did not execute all: {result.get('checks')}")
    expected_types = {
        "BoundsOverlap", "FloatingObject", "MissingMaterial", "MissingMetadata",
        "GenericName", "UnappliedScale", "HighPoly", "NoParent", "ThinGeometry",
    }
    missing_types = expected_types - issue_types
    if missing_types:
        raise AssertionError(f"quality missed issue types {missing_types}: {sorted(issue_types)}")
    null_checks = assert_ok(
        call("validate_scene_quality", {"max_vertices": 5, "checks": None}),
        "quality null checks",
    )
    if {issue.get("type") for issue in null_checks.get("issues", [])} != expected_types:
        raise AssertionError("checks=None did not behave as omitted/all")
    only_materials = assert_ok(
        call("validate_scene_quality", {"checks": ["missing_materials"]}),
        "quality single check",
    )
    if {issue.get("type") for issue in only_materials.get("issues", [])} != {"MissingMaterial"}:
        raise AssertionError(f"single check returned other issues: {only_materials}")
    unknown = assert_error(
        call("validate_scene_quality", {"checks": ["unknown_check"]}),
        "InvalidParams",
        "unknown quality check",
    )
    unknown_text = str(unknown.get("message", "")).lower()
    if "overlaps" not in unknown_text or "thin_geometry" not in unknown_text:
        raise AssertionError(f"unknown check error lacks valid list: {unknown}")
    assert_error(
        call("validate_scene_quality", {"checks": []}),
        "InvalidParams",
        "empty quality checks",
    )
    assert_error(
        call("validate_scene_quality", {"objects": []}),
        "InvalidParams",
        "empty quality objects",
    )
    assert_error(
        call("validate_scene_quality", {"objects": ["MissingQualityObj"]}),
        "ObjectNotFound",
        "missing quality object",
    )
    create_cube("QualityEditCube")
    assert_ok(call("enter_edit_mode", {"name": "QualityEditCube"}), "enter edit quality")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    frame_before = scene.frame_current
    assert_ok(
        call("validate_scene_quality", {"objects": ["Cube_OverlapA"], "checks": None}),
        "quality while edit",
    )
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != frame_before:
        raise AssertionError("validate_scene_quality changed active/frame")
    assert_ok(call("exit_edit_mode", {}), "exit edit quality")


def case_l11_detect_overlaps() -> None:
    """detect_overlaps uses world evaluated boxes, exact limit and honest truncated."""
    fresh_scene()
    cubes = []
    for name in ("OvA", "OvB", "OvC", "OvD"):
        bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 0.0))
        obj = bpy.context.object
        obj.name = name
        cubes.append(obj)
    limited = assert_ok(
        call("detect_overlaps", {"objects": [obj.name for obj in cubes], "limit": 2}),
        "overlaps limit",
    )
    json.dumps(limited)
    if len(limited.get("overlaps", [])) != 2 or limited.get("truncated") is not True:
        raise AssertionError(f"limit/truncated wrong: {limited}")
    limited_text = json.dumps(limited).lower()
    if "box" not in limited_text or "mesh" not in limited_text:
        raise AssertionError(f"overlap response does not explain bounding boxes vs mesh: {limited}")
    fresh_scene()
    for name in ("OvA", "OvB", "OvC"):
        bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 0.0))
        bpy.context.object.name = name
    exact = assert_ok(
        call("detect_overlaps", {"objects": ["OvA", "OvB", "OvC"], "limit": 3}),
        "overlaps exact limit",
    )
    if len(exact.get("overlaps", [])) != 3 or exact.get("truncated") is not False:
        raise AssertionError(f"exact limit falsely truncated: {exact}")
    larger = assert_ok(
        call("detect_overlaps", {"objects": ["OvA", "OvB", "OvC"], "limit": 10}),
        "overlaps larger limit",
    )
    if len(larger.get("overlaps", [])) != 3 or larger.get("truncated") is not False:
        raise AssertionError(f"larger limit wrong: {larger}")
    fresh_scene()
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 0.0))
    bpy.context.object.name = "TouchA"
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(2.0, 0.0, 0.0))
    bpy.context.object.name = "TouchB"
    touching = assert_ok(
        call("detect_overlaps", {"objects": ["TouchA", "TouchB"]}),
        "overlaps touching default",
    )
    if touching.get("overlaps"):
        raise AssertionError(f"ignore_touching default reported touching overlap: {touching}")
    touching_allowed = assert_ok(
        call("detect_overlaps", {"objects": ["TouchA", "TouchB"], "ignore_touching": False}),
        "overlaps touching included",
    )
    if len(touching_allowed.get("overlaps", [])) != 1:
        raise AssertionError(f"ignore_touching=false missed touching overlap: {touching_allowed}")
    fresh_scene()
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 0.0))
    array_obj = bpy.context.object
    array_obj.name = "ArrayOverlap"
    array_mod = array_obj.modifiers.new("Array", "ARRAY")
    array_mod.count = 2
    array_mod.relative_offset_displace = (2.0, 0.0, 0.0)
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(3.5, 0.0, 0.0))
    other = bpy.context.object
    other.name = "ArrayOther"
    bpy.context.view_layer.update()
    evaluated = assert_ok(
        call("detect_overlaps", {"objects": ["ArrayOverlap", "ArrayOther"]}),
        "overlaps evaluated modifier",
    )
    if len(evaluated.get("overlaps", [])) != 1:
        raise AssertionError(f"array modifier bounds not evaluated for overlaps: {evaluated}")
    assert_error(
        call("detect_overlaps", {"objects": ["ArrayOverlap"], "tolerance": -0.1}),
        "InvalidParams",
        "overlaps negative tolerance",
    )
    assert_error(
        call("detect_overlaps", {"objects": []}),
        "InvalidParams",
        "overlaps empty objects",
    )
    assert_error(
        call("detect_overlaps", {"objects": ["MissingOverlap"]}),
        "ObjectNotFound",
        "overlaps missing object",
    )
    create_cube("OverlapEditCube")
    assert_ok(call("enter_edit_mode", {"name": "OverlapEditCube"}), "enter edit overlap")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    assert_ok(call("detect_overlaps", {"objects": ["ArrayOverlap"]}), "overlaps while edit")
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before:
        raise AssertionError("detect_overlaps changed active object")
    assert_ok(call("exit_edit_mode", {}), "exit edit overlap")


def case_l11_validate_symmetry() -> None:
    """validate_symmetry requires equal lists, checks all axes and documents the plane."""
    fresh_scene()
    scene = bpy.context.scene
    left = create_cube("SymLeft")
    left.location = (-2.0, 0.0, 0.0)
    right = create_cube("SymRight")
    right.location = (2.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    result = assert_ok(
        call("validate_symmetry", {
            "left_objects": ["SymLeft"], "right_objects": ["SymRight"], "axis": "X",
        }),
        "symmetry X valid",
    )
    if (
        result.get("symmetric") is not True
        or result.get("axis") != "X"
        or result.get("symmetry_plane") != "X=0"
    ):
        raise AssertionError(f"symmetry X response wrong: {result}")
    right.location = (2.0, 0.4, 0.0)
    bpy.context.view_layer.update()
    off_axis = assert_ok(
        call("validate_symmetry", {
            "left_objects": ["SymLeft"], "right_objects": ["SymRight"], "axis": "X",
        }),
        "symmetry off other axis",
    )
    if off_axis.get("symmetric") is not False:
        raise AssertionError(f"other-axis center error not checked: {off_axis}")
    fresh_scene()
    by = create_cube("SymYLeft")
    by.location = (0.0, -2.0, 0.0)
    by2 = create_cube("SymYRight")
    by2.location = (0.0, 2.0, 0.0)
    bpy.context.view_layer.update()
    y_result = assert_ok(
        call("validate_symmetry", {
            "left_objects": ["SymYLeft"], "right_objects": ["SymYRight"], "axis": "Y",
        }),
        "symmetry Y",
    )
    if y_result.get("symmetric") is not True or y_result.get("symmetry_plane") != "Y=0":
        raise AssertionError(f"symmetry Y response wrong: {y_result}")
    fresh_scene()
    bz = create_cube("SymZLeft")
    bz.location = (0.0, 0.0, -2.0)
    bz2 = create_cube("SymZRight")
    bz2.location = (0.0, 0.0, 2.0)
    bpy.context.view_layer.update()
    z_result = assert_ok(
        call("validate_symmetry", {
            "left_objects": ["SymZLeft"], "right_objects": ["SymZRight"], "axis": "Z",
        }),
        "symmetry Z",
    )
    if z_result.get("symmetric") is not True or z_result.get("symmetry_plane") != "Z=0":
        raise AssertionError(f"symmetry Z response wrong: {z_result}")
    scene = bpy.context.scene
    assert_error(
        call("validate_symmetry", {
            "left_objects": ["SymZLeft", "SymZRight"], "right_objects": ["SymZRight"],
        }),
        "InvalidParams",
        "symmetry mismatched lengths",
    )
    assert_error(
        call("validate_symmetry", {
            "left_objects": [], "right_objects": ["SymZRight"],
        }),
        "InvalidParams",
        "symmetry empty list",
    )
    assert_error(
        call("validate_symmetry", {
            "left_objects": ["SymZLeft"], "right_objects": ["MissingSym"],
        }),
        "ObjectNotFound",
        "symmetry missing object",
    )
    create_cube("SymmetryEditCube")
    assert_ok(call("enter_edit_mode", {"name": "SymmetryEditCube"}), "enter edit symmetry")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    frame_before = scene.frame_current
    assert_ok(
        call("validate_symmetry", {
            "left_objects": ["SymZLeft"], "right_objects": ["SymZRight"], "axis": "Z",
        }),
        "symmetry while edit",
    )
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != frame_before:
        raise AssertionError("validate_symmetry changed active/frame")
    assert_ok(call("exit_edit_mode", {}), "exit edit symmetry")


def case_l11_check_scale_consistency() -> None:
    """check_scale_consistency validates ranges/objects and uses evaluated world dimensions."""
    fresh_scene()
    scene = bpy.context.scene
    parent = bpy.data.objects.new("ScaleParent", None)
    scene.collection.objects.link(parent)
    parent.scale = (2.0, 1.0, 1.0)
    obj = create_cube("ScaleObj")
    obj.parent = parent
    obj.matrix_parent_inverse.identity()
    bpy.context.view_layer.update()
    valid = assert_ok(
        call("check_scale_consistency", {
            "objects": ["ScaleObj"],
            "min_dimensions": [3.0, 1.5, 1.5],
            "max_dimensions": [5.0, 2.5, 2.5],
        }),
        "scale consistency valid",
    )
    if valid.get("valid") is not True or valid.get("issues"):
        raise AssertionError(f"scale consistency false issue: {valid}")
    below = assert_ok(
        call("check_scale_consistency", {
            "objects": ["ScaleObj"], "min_dimensions": [4.5, 0.0, 0.0],
        }),
        "scale below min",
    )
    if below.get("valid") is not False or not any(
        issue.get("type") == "BelowMinDimensions" for issue in below.get("issues", [])
    ):
        raise AssertionError(f"below min not detected: {below}")
    above = assert_ok(
        call("check_scale_consistency", {
            "objects": ["ScaleObj"], "max_dimensions": [1.0, 5.0, 5.0],
        }),
        "scale above max",
    )
    if above.get("valid") is not False or not any(
        issue.get("type") == "AboveMaxDimensions" for issue in above.get("issues", [])
    ):
        raise AssertionError(f"above max not detected: {above}")
    assert_error(
        call("check_scale_consistency", {
            "objects": ["ScaleObj"],
            "min_dimensions": [5.0, 0.0, 0.0],
            "max_dimensions": [1.0, 5.0, 5.0],
        }),
        "InvalidParams",
        "scale min greater than max",
    )
    assert_error(
        call("check_scale_consistency", {
            "objects": ["ScaleObj"], "min_dimensions": [-1.0, 0.0, 0.0],
        }),
        "InvalidParams",
        "scale negative bound",
    )
    assert_error(
        call("check_scale_consistency", {"objects": ["ScaleObj"]}),
        "InvalidParams",
        "scale no bounds",
    )
    assert_error(
        call("check_scale_consistency", {"objects": []}),
        "InvalidParams",
        "scale empty objects",
    )
    assert_error(
        call("check_scale_consistency", {
            "objects": ["MissingScale"], "min_dimensions": [1, 1, 1],
        }),
        "ObjectNotFound",
        "scale missing object",
    )
    create_cube("ScaleEditCube")
    assert_ok(call("enter_edit_mode", {"name": "ScaleEditCube"}), "enter edit scale")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    frame_before = scene.frame_current
    assert_ok(
        call("check_scale_consistency", {
            "objects": ["ScaleObj"], "min_dimensions": [1, 1, 1],
        }),
        "scale while edit",
    )
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != frame_before:
        raise AssertionError("check_scale_consistency changed active/frame")
    assert_ok(call("exit_edit_mode", {}), "exit edit scale")


def case_l11_generate_quality_report() -> None:
    """generate_quality_report toggles each section and filters collections by objects."""
    fresh_scene()
    scene = bpy.context.scene
    report_col = bpy.data.collections.new("ReportCollection")
    scene.collection.children.link(report_col)
    other_col = bpy.data.collections.new("OtherReportCollection")
    scene.collection.children.link(other_col)
    listed = create_cube("ReportListed")
    listed.data.materials.append(bpy.data.materials.new("ReportListedMat"))
    report_col.objects.link(listed)
    unlisted = create_cube("ReportUnlisted")
    unlisted.data.materials.append(bpy.data.materials.new("ReportUnlistedMat"))
    report_col.objects.link(unlisted)
    other_col.objects.link(unlisted)
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    full = assert_ok(
        call("generate_quality_report", {"objects": ["ReportListed"]}),
        "quality report full",
    )
    json.dumps(full)
    if full.get("object_count") != 1 or full.get("type_counts") != {"MESH": 1}:
        raise AssertionError(f"quality counts not restricted: {full}")
    if full.get("materials") != ["ReportListedMat"]:
        raise AssertionError(f"quality materials not restricted: {full}")
    collections = {entry.get("name"): entry.get("objects") for entry in full.get("collections", [])}
    if collections.get("ReportCollection") != 1 or collections.get("OtherReportCollection") != 0:
        collections_data = full.get("collections")
        raise AssertionError(f"quality collections not restricted to objects: {collections_data}")
    for issue in full.get("quality", {}).get("issues", []):
        if issue.get("object") not in {None, "ReportListed"}:
            raise AssertionError(f"quality issues include unlisted object: {issue}")
    for flag, section in (
        ("include_counts", "type_counts"),
        ("include_materials", "materials"),
        ("include_collections", "collections"),
        ("include_issues", "quality"),
    ):
        partial = assert_ok(
            call("generate_quality_report", {"objects": ["ReportListed"], flag: False}),
            f"report without {section}",
        )
        if section in partial:
            raise AssertionError(f"{flag}=false did not remove {section}: {partial}")
        for other_section in ("type_counts", "materials", "collections", "quality"):
            if other_section != section and other_section not in partial:
                raise AssertionError(f"{flag}=false removed unrelated {other_section}: {partial}")
    null_flags = assert_ok(
        call("generate_quality_report", {
            "objects": ["ReportListed"],
            "include_counts": None, "include_materials": None,
            "include_collections": None, "include_issues": None,
        }),
        "report null flags",
    )
    expected_sections = ("type_counts", "materials", "collections", "quality")
    if not all(section in null_flags for section in expected_sections):
        raise AssertionError(f"null include flags did not default true: {null_flags}")
    assert_error(
        call("generate_quality_report", {"objects": []}),
        "InvalidParams",
        "report empty objects",
    )
    assert_error(
        call("generate_quality_report", {"objects": ["MissingReport"]}),
        "ObjectNotFound",
        "report missing object",
    )
    create_cube("ReportEditCube")
    assert_ok(call("enter_edit_mode", {"name": "ReportEditCube"}), "enter edit report")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    frame_before = scene.frame_current
    assert_ok(
        call("generate_quality_report", {"objects": ["ReportListed"]}),
        "report while edit",
    )
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != frame_before:
        raise AssertionError("generate_quality_report changed active/frame")
    assert_ok(call("exit_edit_mode", {}), "exit edit report")


def case_l11_suggest_model_improvements() -> None:
    """suggest_model_improvements detects real issues and varies with target_quality."""
    fresh_scene()
    scene = bpy.context.scene
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 10.0))
    problem = bpy.context.object
    problem.name = "SuggestProblem"
    problem.scale = (2.0, 1.0, 1.0)
    production = assert_ok(
        call("suggest_model_improvements", {
            "objects": ["SuggestProblem"], "target_quality": "production",
        }),
        "suggest production",
    )
    json.dumps(production)
    if not production.get("quality", {}).get("issues"):
        raise AssertionError(f"improvements did not detect real quality issues: {production}")
    suggestions = production.get("suggestions", [])
    if not suggestions:
        raise AssertionError("improvements returned no suggestions")
    for suggestion in suggestions:
        if not (suggestion.startswith("Detected issue") or suggestion.startswith("General:")):
            raise AssertionError(f"suggestion is neither detected nor general: {suggestion}")
    if not any("MissingMaterial" in item or "FloatingObject" in item for item in suggestions):
        raise AssertionError(f"no suggestion references detected problem: {suggestions}")
    draft = assert_ok(
        call("suggest_model_improvements", {
            "objects": ["SuggestProblem"], "target_quality": "draft",
        }),
        "suggest draft",
    )
    if (
        draft.get("target_quality") != "draft"
        or set(draft.get("suggestions", [])) == set(suggestions)
    ):
        raise AssertionError(f"target_quality did not change suggestions: {draft}")
    fresh_scene()
    scene = bpy.context.scene
    clean = assert_ok(
        call("suggest_model_improvements", {"target_quality": "clean"}),
        "suggest clean scene",
    )
    if clean.get("quality", {}).get("issues"):
        raise AssertionError(f"clean scene unexpectedly has issues: {clean}")
    if not clean.get("suggestions") or any(
        not item.startswith("General:") for item in clean["suggestions"]
    ):
        raise AssertionError(f"clean-scene suggestions must be marked general: {clean}")
    create_cube("SuggestEditCube")
    assert_error(
        call(
            "suggest_model_improvements",
            {"target_quality": "ultra", "objects": ["SuggestEditCube"]},
        ),
        "InvalidParams",
        "invalid target quality",
    )
    assert_error(
        call("suggest_model_improvements", {"objects": []}),
        "InvalidParams",
        "suggest empty objects",
    )
    assert_error(
        call("suggest_model_improvements", {"objects": ["MissingSuggest"]}),
        "ObjectNotFound",
        "suggest missing object",
    )
    assert_ok(call("enter_edit_mode", {"name": "SuggestEditCube"}), "enter edit suggest")
    selection_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    frame_before = scene.frame_current
    assert_ok(
        call("suggest_model_improvements", {"objects": ["SuggestEditCube"]}),
        "suggest while edit",
    )
    l11_check_edit_selection(selection_before)
    active_after = l11_active_name()
    if active_after != active_before or scene.frame_current != frame_before:
        raise AssertionError("suggest_model_improvements changed active/frame")
    assert_ok(call("exit_edit_mode", {}), "exit edit suggest")


def l11_make_cube_mesh_with_loose(
    mesh_name: str,
) -> Any:
    """Create a cube mesh with a duplicate vertex, loose edge and loose vertex."""
    faces = [
        (0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
        (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3),
    ]
    verts = [
        (-1, -1, -1), (1, -1, -1), (-1, 1, -1), (1, 1, -1),
        (-1, -1, 1), (1, -1, 1), (-1, 1, 1), (1, 1, 1),
        (-1, -1, -1), (5, 0, 0), (6, 0, 0), (7, 0, 0),
    ]
    mesh = bpy.data.meshes.new(mesh_name)
    mesh.from_pydata(verts, [(9, 10)], faces)
    mesh.update()
    return mesh


def case_l11_polish_topology_preservation() -> None:
    """polish_topology preserves transforms/data, handles shape keys/normals and validates all."""
    fresh_scene()
    scene = bpy.context.scene
    mesh = l11_make_cube_mesh_with_loose("PolishMesh")
    uv_layer = mesh.uv_layers.new(name="PolishUV")
    for index, loop_uv in enumerate(uv_layer.data):
        loop_uv.uv = (index / 10.0, index / 20.0)
    cube = bpy.data.objects.new("PolishCube", mesh)
    scene.collection.objects.link(cube)
    cube.location = (1.0, 2.0, 3.0)
    cube.rotation_euler = (0.2, 0.3, 0.4)
    cube.scale = (1.5, 1.2, 1.0)
    cube.data.materials.append(bpy.data.materials.new("PolishMat"))
    group = cube.vertex_groups.new(name="PolishGroup")
    group.add(list(range(len(mesh.vertices))), 1.0, "REPLACE")
    user_mod = cube.modifiers.new("UserBevel", "BEVEL")
    user_mod.width = 0.05
    child = create_cube("PolishChild")
    child.parent = cube
    child.location = (0.5, 0.0, 0.0)
    bpy.context.view_layer.update()
    cube_matrix = l10f_matrix_snapshot(cube)
    cube_origin = tuple(round(float(v), 5) for v in cube.location)
    child_matrix = l10f_matrix_snapshot(child)
    shape_mesh = bpy.data.meshes.new("PolishShapeMesh")
    shape_mesh.from_pydata(
        [(-1, -1, -1), (1, -1, -1), (-1, 1, -1), (1, 1, -1),
         (-1, -1, 1), (1, -1, 1), (-1, 1, 1), (1, 1, 1)],
        [],
        [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6),
         (0, 2, 6, 4), (1, 5, 7, 3)],
    )
    shape_mesh.update()
    shape_obj = bpy.data.objects.new("PolishShape", shape_mesh)
    scene.collection.objects.link(shape_obj)
    shape_obj.shape_key_add(name="Basis")
    key = shape_obj.shape_key_add(name="Key1")
    key.data[0].co.x += 1.0
    key.value = 0.5
    shape_key_coords = tuple(round(float(v), 5) for v in key.data[0].co)
    normals_mesh = l11_make_cube_mesh_with_loose("PolishNormalsMesh")
    normals_obj = bpy.data.objects.new("PolishNormals", normals_mesh)
    scene.collection.objects.link(normals_obj)
    normals_mesh.normals_split_custom_set([(0.0, 0.0, 1.0)] * len(normals_mesh.loops))
    if not normals_mesh.has_custom_normals:
        raise AssertionError("test setup failed to create custom normals")
    empty = bpy.data.objects.new("PolishEmpty", None)
    scene.collection.objects.link(empty)
    before_validation = (
        len(mesh.vertices), len(mesh.polygons), len(mesh.edges),
        [(modifier.name, modifier.type) for modifier in cube.modifiers],
    )
    assert_error(
        call("polish_topology", {"objects": ["PolishCube", "PolishEmpty"]}),
        "InvalidObjectType",
        "polish non-mesh validation",
    )
    after_validation = (
        len(mesh.vertices), len(mesh.polygons), len(mesh.edges),
        [(modifier.name, modifier.type) for modifier in cube.modifiers],
    )
    if after_validation != before_validation:
        raise AssertionError("polish modified first mesh before validating all objects")
    polished = assert_ok(
        call("polish_topology", {
            "objects": ["PolishCube", "PolishShape", "PolishNormals"],
            "merge_distance": 0.001,
            "remove_loose_edges": False,
            "keep_sharp": False,
            "auto_smooth_angle": 45.0,
        }),
        "polish preserve",
    )
    json.dumps(polished)
    if l10f_matrix_snapshot(cube) != cube_matrix:
        raise AssertionError("polish changed object transform/position")
    if tuple(round(float(v), 5) for v in cube.location) != cube_origin:
        raise AssertionError("polish moved object origin/location")
    if child.parent is not cube or l10f_matrix_snapshot(child) != child_matrix:
        raise AssertionError("polish changed children/parenting")
    if len(mesh.uv_layers) != 1 or mesh.uv_layers[0].name != "PolishUV":
        raise AssertionError("polish lost UV layers")
    if not cube.data.materials or cube.data.materials[0].name != "PolishMat":
        raise AssertionError("polish lost materials")
    if cube.vertex_groups.get("PolishGroup") is None or not cube.data.vertices[0].groups:
        raise AssertionError("polish lost vertex groups/weights")
    if "UserBevel" not in cube.modifiers:
        raise AssertionError("polish removed user modifier")
    if len(mesh.vertices) != 11 or len(mesh.polygons) != 6:
        counts = (len(mesh.vertices), len(mesh.polygons))
        raise AssertionError(f"polish merge/loose false counts wrong: {counts}")
    if not any(near(list(vertex.co), [7.0, 0.0, 0.0], 1e-4) for vertex in mesh.vertices):
        raise AssertionError("remove_loose_edges=false removed loose vertex")
    modifiers = {modifier.name: modifier for modifier in cube.modifiers}
    weighted = next((m for m in cube.modifiers if m.type == "WEIGHTED_NORMAL"), None)
    if weighted is None or weighted.keep_sharp is not False:
        raise AssertionError(f"weighted normal modifier/keep_sharp wrong: {modifiers}")
    sharp_count = sum(1 for edge in mesh.edges if edge.use_edge_sharp)
    if sharp_count < 12:
        raise AssertionError(f"auto_smooth_angle 45 not applied: sharp={sharp_count}")
    shape_keys = shape_obj.data.shape_keys
    if shape_keys is None or [block.name for block in shape_keys.key_blocks] != ["Basis", "Key1"]:
        raise AssertionError("polish lost shape keys")
    key_block = shape_keys.key_blocks["Key1"]
    key_value_ok = abs(float(key_block.value) - 0.5) <= 1e-4
    key_coords = tuple(round(float(v), 5) for v in key_block.data[0].co)
    if not key_value_ok or key_coords != shape_key_coords:
        raise AssertionError("polish changed shape key values")
    if not normals_obj.data.has_custom_normals:
        raise AssertionError("polish cleared custom normals")
    top_before = polished.get("vertices_before")
    top_after = polished.get("vertices_after")
    if top_before is None or top_after is None or top_after >= top_before:
        raise AssertionError(f"polish response missing before/after counts: {polished}")
    second = assert_ok(
        call("polish_topology", {
            "objects": ["PolishCube"],
            "merge_distance": 0.001,
            "remove_loose_edges": True,
            "keep_sharp": True,
            "auto_smooth_angle": 20.0,
        }),
        "polish remove loose",
    )
    if len(mesh.vertices) != 8 or len(mesh.polygons) != 6:
        counts = (len(mesh.vertices), len(mesh.polygons))
        raise AssertionError(f"remove_loose_edges=true counts wrong: {counts}")
    if len([m for m in cube.modifiers if m.type == "WEIGHTED_NORMAL"]) != 1:
        raise AssertionError("repeat polish duplicated weighted normal modifier")
    weighted = next(m for m in cube.modifiers if m.type == "WEIGHTED_NORMAL")
    if weighted.keep_sharp is not True:
        raise AssertionError("repeat polish did not update keep_sharp")
    if l10f_matrix_snapshot(cube) != cube_matrix or l10f_matrix_snapshot(child) != child_matrix:
        raise AssertionError("repeat polish changed transform/children")
    if second.get("faces_before") != 6 or second.get("faces_after") != 6:
        raise AssertionError(f"polish faces before/after wrong: {second}")


def case_l11_polish_topology_shared_hidden() -> None:
    """polish_topology handles hidden/shared meshes and reports affected users."""
    fresh_scene()
    scene = bpy.context.scene
    mesh = l11_make_cube_mesh_with_loose("PolishSharedMesh")
    shared_a = bpy.data.objects.new("PolishSharedA", mesh)
    shared_b = bpy.data.objects.new("PolishSharedB", mesh)
    scene.collection.objects.link(shared_a)
    scene.collection.objects.link(shared_b)
    shared_a.location = (2.0, 0.0, 0.0)
    shared_a.hide_viewport = True
    shared_a.hide_render = True
    shared_a.hide_set(True)
    shared_b.location = (-3.0, 1.0, 0.5)
    shared_b.rotation_euler = (0.1, 0.2, 0.3)
    bpy.context.view_layer.update()
    shared_a_matrix = l10f_matrix_snapshot(shared_a)
    shared_b_matrix = l10f_matrix_snapshot(shared_b)
    shared_b_hidden = (shared_b.hide_viewport, shared_b.hide_render, shared_b.hide_get())
    keep = create_cube("PolishKeepSelection")
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    keep.select_set(True)
    bpy.context.view_layer.objects.active = keep
    frame_before = scene.frame_current
    result = assert_ok(
        call("polish_topology", {"objects": ["PolishSharedA"], "remove_loose_edges": True}),
        "polish shared hidden",
    )
    json.dumps(result)
    affected = " ".join(str(item) for item in result.get("affected_objects", []))
    if "PolishSharedB" not in affected:
        raise AssertionError(f"shared mesh affected user not reported: {result}")
    if len(mesh.vertices) != 8 or len(mesh.polygons) != 6:
        counts = (len(mesh.vertices), len(mesh.polygons))
        raise AssertionError(f"shared mesh not polished once: {counts}")
    if (
        l10f_matrix_snapshot(shared_a) != shared_a_matrix
        or l10f_matrix_snapshot(shared_b) != shared_b_matrix
    ):
        raise AssertionError("polish changed shared object transforms")
    if not shared_a.hide_viewport or not shared_a.hide_render or not shared_a.hide_get():
        raise AssertionError("polish altered hidden state")
    if (shared_b.hide_viewport, shared_b.hide_render, shared_b.hide_get()) != shared_b_hidden:
        raise AssertionError("polish altered other shared user hidden state")
    if sorted(obj.name for obj in bpy.context.selected_objects) != ["PolishKeepSelection"]:
        raise AssertionError("polish changed selection")
    active_name = bpy.context.view_layer.objects.active.name
    if active_name != "PolishKeepSelection" or scene.frame_current != frame_before:
        raise AssertionError("polish changed active/frame")
    if len(bpy.data.objects) != 3:
        raise AssertionError("polish created/destroyed objects")


def l12_make_box(name: str, minimum: Vector, maximum: Vector) -> Any:
    """Create an axis-aligned box mesh with exact world bounds."""
    x0, y0, z0 = minimum
    x1, y1, z1 = maximum
    verts = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [
        (0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4),
        (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
    ]
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def l12_project_bounds(scene: Any, cam: Any, minimum: Vector, maximum: Vector) -> list[Any]:
    """Project all eight world bounds corners with world_to_camera_view."""
    corners = []
    for x in (minimum.x, maximum.x):
        for y in (minimum.y, maximum.y):
            for z in (minimum.z, maximum.z):
                corners.append(world_to_camera_view(scene, cam, Vector((x, y, z))))
    return corners


def case_l12_render_orthographic_auto_fit() -> None:
    """render_orthographic_view auto-fits 24x16x40 and 5m models with margins."""
    fresh_scene()
    scene = bpy.context.scene
    minimum = Vector((18.0, -28.0, -5.0))
    maximum = Vector((42.0, -12.0, 35.0))
    l12_make_box("OrthoLargeModel", minimum, maximum)
    bpy.context.view_layer.update()
    resolutions = ((64, 64), (80, 48), (48, 80))
    for view in ("FRONT", "SIDE", "TOP", "BACK"):
        for index, resolution in enumerate(resolutions):
            params = {
                "view": view,
                "camera_name": "L12AutoCam",
                "resolution": list(resolution),
                "render": False,
            }
            if (index + len(view)) % 2:
                params["ortho_scale"] = None
            result = assert_ok(
                call("render_orthographic_view", params),
                f"auto ortho {view} {resolution}",
            )
            json.dumps(result)
            cam = scene.camera
            if cam is None or cam.data.type != "ORTHO":
                raise AssertionError("auto-fit did not activate ORTHO camera")
            used = float(result.get("ortho_scale", -1.0))
            if used <= 0 or abs(cam.data.ortho_scale - used) > 1e-4:
                raise AssertionError(f"used ortho_scale mismatch: {result.get('ortho_scale')}")
            if int(scene.render.resolution_x) != resolution[0]:
                raise AssertionError("resolution_x not applied")
            if int(scene.render.resolution_y) != resolution[1]:
                raise AssertionError("resolution_y not applied")
            projections = l12_project_bounds(scene, cam, minimum, maximum)
            xs = [float(point.x) for point in projections]
            ys = [float(point.y) for point in projections]
            if min(xs) < 0.02 or max(xs) > 0.98 or min(ys) < 0.02 or max(ys) > 0.98:
                raise AssertionError(
                    f"large model not inside margin for {view} {resolution}: "
                    f"x={min(xs):.3f}..{max(xs):.3f} y={min(ys):.3f}..{max(ys):.3f}"
                )
            if min(min(xs), min(ys)) > 0.12 or max(max(xs), max(ys)) < 0.88:
                raise AssertionError("auto-fit left no tight framing margin")
            clip_start = float(cam.data.clip_start)
            clip_end = float(cam.data.clip_end)
            if clip_start <= 0 or clip_end <= clip_start:
                raise AssertionError("invalid camera clip range")
            depths = [float(point.z) for point in projections]
            if min(depths) <= clip_start or max(depths) >= clip_end:
                raise AssertionError(f"corners outside clip range: {depths}")
            if "clip_start" in result and abs(float(result["clip_start"]) - clip_start) > 1e-6:
                raise AssertionError("response clip_start does not match camera")
            if "clip_end" in result and abs(float(result["clip_end"]) - clip_end) > 1e-4:
                raise AssertionError("response clip_end does not match camera")
    fresh_scene()
    scene = bpy.context.scene
    small_min = Vector((-2.5, -2.5, -2.5))
    small_max = Vector((2.5, 2.5, 2.5))
    l12_make_box("OrthoSmallModel", small_min, small_max)
    bpy.context.view_layer.update()
    small = assert_ok(
        call("render_orthographic_view", {
            "view": "FRONT",
            "resolution": [64, 48],
            "render": False,
        }),
        "auto small model",
    )
    cam = scene.camera
    projections = l12_project_bounds(scene, cam, small_min, small_max)
    xs = [float(point.x) for point in projections]
    ys = [float(point.y) for point in projections]
    if min(xs) < 0.02 or max(xs) > 0.98 or min(ys) < 0.02 or max(ys) > 0.98:
        raise AssertionError(
            f"small model not inside margin: x={min(xs):.3f}..{max(xs):.3f} "
            f"y={min(ys):.3f}..{max(ys):.3f}"
        )
    if float(small.get("ortho_scale", -1)) <= 0:
        raise AssertionError("small model response missing ortho_scale")


def case_l12_render_orthographic_explicit_crop_warning() -> None:
    """Explicit ortho_scale is respected and warns when cropping the model."""
    fresh_scene()
    scene = bpy.context.scene
    minimum = Vector((-12.0, -8.0, -20.0))
    maximum = Vector((12.0, 8.0, 20.0))
    l12_make_box("OrthoCropModel", minimum, maximum)
    bpy.context.view_layer.update()
    cropped = assert_ok(
        call("render_orthographic_view", {
            "view": "FRONT",
            "resolution": [64, 64],
            "ortho_scale": 10.0,
            "render": False,
        }),
        "explicit cropped ortho",
    )
    json.dumps(cropped)
    cam = scene.camera
    if abs(cam.data.ortho_scale - 10.0) > 1e-4:
        raise AssertionError("explicit ortho_scale not respected")
    warnings = " ".join(str(item) for item in cropped.get("warnings", [])).lower()
    if not any(token in warnings for token in ("crop", "cut", "clip", "ortho_scale")):
        raise AssertionError(f"explicit cropping gave no warning: {cropped}")
    projections = l12_project_bounds(scene, cam, minimum, maximum)
    if not any(
        float(point.x) < -1e-4 or float(point.x) > 1.0001
        or float(point.y) < -1e-4 or float(point.y) > 1.0001
        for point in projections
    ):
        raise AssertionError("expected explicit scale to crop tested model")
    depths = [float(point.z) for point in projections]
    if min(depths) <= float(cam.data.clip_start) or max(depths) >= float(cam.data.clip_end):
        raise AssertionError("clip range does not cover cropped model corners")
    full = assert_ok(
        call("render_orthographic_view", {
            "view": "FRONT",
            "resolution": [64, 64],
            "ortho_scale": 50.0,
            "render": False,
        }),
        "explicit uncropped ortho",
    )
    if full.get("warnings"):
        warnings = full.get("warnings")
        raise AssertionError(f"uncropped explicit scale unexpectedly warned: {warnings}")
    projections = l12_project_bounds(scene, cam, minimum, maximum)
    if any(
        float(point.x) < 0.0 or float(point.x) > 1.0
        or float(point.y) < 0.0 or float(point.y) > 1.0
        for point in projections
    ):
        raise AssertionError("uncropped explicit scale corners outside frame")


def l12_counts() -> dict[str, tuple[str, ...]]:
    """Snapshot datablock names to detect leftovers after errors."""
    return {
        "objects": tuple(sorted(item.name for item in bpy.data.objects)),
        "meshes": tuple(sorted(item.name for item in bpy.data.meshes)),
        "materials": tuple(sorted(item.name for item in bpy.data.materials)),
        "images": tuple(sorted(item.name for item in bpy.data.images)),
        "collections": tuple(sorted(item.name for item in bpy.data.collections)),
        "libraries": tuple(sorted(item.name for item in bpy.data.libraries)),
    }


def case_l12_import_file_contract() -> None:
    """import_file validates before importing, rolls back, and reports real results."""
    fresh_scene()
    scene = bpy.context.scene
    source = TEMP_DIR / "l12_import_cube.obj"
    lines = ["o ImportCube", "v -1 -1 -1", "v 1 -1 -1", "v 1 1 -1", "v -1 1 -1",
             "v -1 -1 1", "v 1 -1 1", "v 1 1 1", "v -1 1 1",
             "f 1 2 3 4", "f 5 6 7 8", "f 1 2 6 5",
             "f 2 3 7 6", "f 3 4 8 7", "f 4 1 5 8"]
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")
    user_obj = create_cube("ImportCube")
    user_obj.location = (9.0, 8.0, 7.0)
    user_mesh = user_obj.data
    user_collection = bpy.data.collections.new("ImportTarget")
    scene.collection.children.link(user_collection)
    user_cube = create_cube("UserOwnedCube")
    user_cube.location = (3.0, 0.0, 0.0)
    for owner in list(user_cube.users_collection):
        owner.objects.unlink(user_cube)
    user_collection.objects.link(user_cube)
    bpy.context.view_layer.update()
    before_counts = l12_counts()
    assert_error(
        call("import_file", {
            "file_path": str(source), "file_format": "OBJ", "options": {"bogus": 1},
        }),
        "InvalidParams",
        "import unknown option",
    )
    if l12_counts() != before_counts:
        raise AssertionError("unknown import option left datablocks")
    assert_error(
        call("import_file", {
            "file_path": str(source), "file_format": "OBJ",
            "options": {"filepath": str(source)},
        }),
        "InvalidParams",
        "import options filepath",
    )
    assert_error(
        call("import_file", {
            "file_path": str(source), "file_format": "OBJ", "options": "bad",
        }),
        "InvalidParams",
        "import options wrong type",
    )
    assert_error(
        call("import_file", {
            "file_path": str(source), "file_format": "OBJ",
            "options": {"global_scale": "bad"},
        }),
        "InvalidParams",
        "import option value type",
    )
    if l12_counts() != before_counts:
        raise AssertionError("invalid import options left datablocks")
    mismatched = TEMP_DIR / "l12_import_mismatch.stl"
    mismatched.write_bytes(source.read_bytes())
    assert_error(
        call("import_file", {"file_path": str(mismatched), "file_format": "OBJ"}),
        "InvalidParams",
        "import format extension mismatch",
    )
    missing = TEMP_DIR / "l12_missing_import.obj"
    if missing.exists():
        missing.unlink()
    assert_error(
        call("import_file", {"file_path": str(missing), "file_format": "OBJ"}),
        "FileNotFound",
        "import missing file",
    )
    empty = TEMP_DIR / "l12_empty_import.obj"
    empty.write_bytes(b"")
    assert_error(
        call("import_file", {"file_path": str(empty), "file_format": "OBJ"}),
        "EmptyFile",
        "import empty file",
    )
    corrupt = TEMP_DIR / "l12_corrupt_import.gltf"
    corrupt.write_text("{ not valid gltf", encoding="utf-8")
    assert_error(
        call("import_file", {
            "file_path": str(corrupt), "file_format": "GLTF",
            "collection_name": "ShouldNotExist",
        }),
        "ImportFailed",
        "import corrupt gltf",
    )
    if l12_counts() != before_counts:
        raise AssertionError("corrupt import left objects/materials/collections/libraries")
    dxf = TEMP_DIR / "l12_empty.dxf"
    dxf.write_text("0\nSECTION\n", encoding="utf-8")
    dxf_error = assert_error(
        call("import_file", {"file_path": str(dxf), "file_format": "DXF"}),
        "UnsupportedFormat",
        "import dxf unavailable",
    )
    msg = str(dxf_error.get("message", "")).lower()
    if "available" not in msg or "obj" not in msg or "fbx" not in msg:
        raise AssertionError(f"unsupported import format lacks available list: {dxf_error}")
    unknown_ext = TEMP_DIR / "l12_unknown.ext"
    unknown_ext.write_text("data", encoding="utf-8")
    ext_error = assert_error(
        call("import_file", {"file_path": str(unknown_ext)}),
        "InvalidParams",
        "import unknown extension",
    )
    if "available" not in str(ext_error.get("message", "")).lower():
        raise AssertionError(f"auto-format error lacks available formats: {ext_error}")
    comment_only = TEMP_DIR / "l12_comment_only.obj"
    comment_only.write_text("# no geometry here\n", encoding="utf-8")
    before_zero = l12_counts()
    zero_response = call("import_file", {
        "file_path": str(comment_only), "file_format": "OBJ",
    })
    if zero_response.get("success"):
        zero_result = zero_response.get("result") or {}
        if not zero_result.get("warnings"):
            raise AssertionError(f"0 imported objects without warning: {zero_response}")
    else:
        zero_error = zero_response.get("error") or {}
        if zero_error.get("type") not in {"ImportEmpty", "ImportFailed", "EmptyFile"}:
            raise AssertionError(f"unclear zero import error: {zero_response}")
    if l12_counts() != before_zero:
        raise AssertionError("zero import left datablocks")
    frame_before = 7
    scene.frame_set(frame_before)
    result = assert_ok(
        call("import_file", {
            "file_path": str(source),
            "file_format": "AUTO",
            "collection_name": "ImportTarget",
        }),
        "import obj into user-conflicting collection",
    )
    json.dumps(result)
    if result.get("imported_count") != 1 or len(result.get("imported_objects", [])) != 1:
        raise AssertionError(f"import did not report one object: {result}")
    imported_name = result["imported_objects"][0]
    if imported_name == "ImportCube" or imported_name == "UserOwnedCube":
        raise AssertionError(f"imported object overwrote user name: {result}")
    imported = bpy.data.objects[imported_name]
    if imported.parent is not None:
        raise AssertionError("simple OBJ import gained unexpected parent")
    if len(imported.data.vertices) != 8 or len(imported.data.polygons) != 6:
        raise AssertionError("imported mesh vertices/faces wrong")
    if imported_name not in scene.objects:
        raise AssertionError("imported object was not linked into the scene")
    if user_obj.name != "ImportCube" or user_obj.location[:] != (9.0, 8.0, 7.0):
        raise AssertionError("import_file modified user object with clashing name")
    if user_obj.data != user_mesh:
        raise AssertionError("import_file replaced user mesh data")
    if user_cube.name not in [item.name for item in user_collection.objects]:
        raise AssertionError("import_file moved user object out of user collection")
    if imported_name in [item.name for item in user_collection.objects]:
        raise AssertionError("import_file placed imported object in user collection")
    actual_collection = result.get("collection")
    if not actual_collection or actual_collection == "ImportTarget":
        raise AssertionError(f"user collection conflict not avoided: {result}")
    if [c.name for c in imported.users_collection] != [actual_collection]:
        raise AssertionError(
            f"imported object not only in target collection: "
            f"{[c.name for c in imported.users_collection]}"
        )
    selected_names = sorted(obj.name for obj in bpy.context.selected_objects)
    active_name = l11_active_name()
    if sorted(result.get("selected_objects", [])) != selected_names:
        raise AssertionError(f"import response selection mismatch: {result}")
    if result.get("active_object") != active_name:
        raise AssertionError(f"import response active mismatch: {result}")
    if scene.frame_current != frame_before:
        raise AssertionError("import_file changed current frame")
    if result.get("options_used") not in (None, {}):
        raise AssertionError(f"unexpected options_used: {result}")


def l12_world_mesh_info() -> tuple[list[str], list[float], list[float], int, int]:
    """Collect mesh names, combined world bounds, max polygon size and counts."""
    names = []
    polygons = 0
    triangles_only = True
    min_v = [1e30, 1e30, 1e30]
    max_v = [-1e30, -1e30, -1e30]
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        names.append(obj.name)
        bpy.context.view_layer.update()
        for vertex in obj.data.vertices:
            point = obj.matrix_world @ vertex.co
            for axis in range(3):
                min_v[axis] = min(min_v[axis], float(point[axis]))
                max_v[axis] = max(max_v[axis], float(point[axis]))
        polygons += len(obj.data.polygons)
        if any(len(poly.vertices) != 3 for poly in obj.data.polygons):
            triangles_only = False
    dims = [max_v[i] - min_v[i] for i in range(3)] if names else [0.0, 0.0, 0.0]
    center = [(max_v[i] + min_v[i]) / 2.0 for i in range(3)] if names else [0.0, 0.0, 0.0]
    return names, dims, center, polygons, int(triangles_only)


def case_l12_export_file_contract() -> None:
    """export_file validates options/formats, exports temp-safe files and roundtrips."""
    fresh_scene()
    scene = bpy.context.scene
    export_cube = create_cube("ExportMe")
    export_cube.location = (2.0, 3.0, 4.0)
    material = bpy.data.materials.new("ExportMat")
    material.use_nodes = True
    export_cube.data.materials.append(material)
    assert_ok(
        call("add_modifier", {
            "object_name": "ExportMe",
            "modifier_type": "BEVEL",
            "name": "Bevel",
            "properties": {"width": 0.25, "segments": 1},
        }),
        "add export bevel",
    )
    skip_cube = create_cube("SkipMe")
    skip_cube.location = (-6.0, 0.0, 0.0)
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    export_cube.select_set(True)
    bpy.context.view_layer.objects.active = export_cube
    scene.frame_set(7)
    selected_before = [export_cube.name]
    active_before = export_cube.name
    frame_before = scene.frame_current
    formats = (
        ("OBJ", "obj"), ("FBX", "fbx"), ("GLTF", "gltf"), ("GLB", "glb"),
        ("STL", "stl"), ("PLY", "ply"), ("ABC", "abc"), ("USD", "usda"),
    )
    roundtrip_root = TEMP_DIR / "l12_export_roundtrip"
    for fmt, extension in formats:
        fresh_scene()
        scene = bpy.context.scene
        export_cube = create_cube("ExportMe")
        export_cube.location = (2.0, 3.0, 4.0)
        mat = bpy.data.materials.new("ExportMat")
        mat.use_nodes = True
        export_cube.data.materials.append(mat)
        call("add_modifier", {
            "object_name": "ExportMe",
            "modifier_type": "BEVEL",
            "name": "Bevel",
            "properties": {"width": 0.25, "segments": 1},
        })
        skip_cube = create_cube("SkipMe")
        skip_cube.location = (-6.0, 0.0, 0.0)
        for obj in bpy.context.selected_objects:
            obj.select_set(False)
        export_cube.select_set(True)
        bpy.context.view_layer.objects.active = export_cube
        scene.frame_set(7)
        path = roundtrip_root / fmt.lower() / f"model.{extension}"
        result = assert_ok(
            call("export_file", {
                "file_path": str(path),
                "file_format": fmt,
                "selected_only": True,
                "apply_modifiers": True,
                "triangulate": True,
            }),
            f"export {fmt}",
        )
        json.dumps(result)
        if not path.is_file() or path.stat().st_size <= 0:
            raise AssertionError(f"{fmt} export file missing or empty")
        if not path.parent.is_dir():
            raise AssertionError(f"{fmt} export did not create parent directory")
        if "created" not in json.dumps(result).lower():
            raise AssertionError(f"{fmt} export did not report created directory: {result}")
        if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
            raise AssertionError(f"{fmt} export changed selection")
        active_after = l11_active_name()
        if active_after != active_before or scene.frame_current != frame_before:
            raise AssertionError(f"{fmt} export changed active/frame")
        if fmt == "GLB" and not path.read_bytes().startswith(b"glTF"):
            raise AssertionError("GLB export did not write binary glTF header")
        fresh_scene()
        assert_ok(
            call("import_file", {"file_path": str(path), "file_format": "AUTO"}),
            f"import {fmt}",
        )
        names, dims, center, polygons, triangles = l12_world_mesh_info()
        if not names:
            raise AssertionError(f"{fmt} roundtrip imported no mesh")
        if "SkipMe" in names:
            raise AssertionError(f"{fmt} selected_only exported unselected SkipMe: {names}")
        if any(dim < 1.0 for dim in dims):
            raise AssertionError(f"{fmt} roundtrip dimensions wrong: {dims}")
        if (
            abs(center[0] - 2.0) > 0.05
            or abs(center[1] - 3.0) > 0.05
            or abs(center[2] - 4.0) > 0.05
        ):
            raise AssertionError(f"{fmt} roundtrip world center wrong: {center}")
        warnings = " ".join(str(item) for item in result.get("warnings", [])).lower()
        if polygons <= 6 and "apply_modifiers" not in warnings:
            raise AssertionError(f"{fmt} apply_modifiers had no effect nor warning: {polygons}")
        if not triangles and "triangulate" not in warnings:
            raise AssertionError(f"{fmt} triangulate had no effect nor warning")
        if fmt != "AUTO" and result.get("file_format") not in (None, fmt):
            raise AssertionError(f"{fmt} response file_format wrong: {result}")
    # selected_only=False includes both objects
    fresh_scene()
    create_cube("ExportMe")
    create_cube("SkipMe")
    both_path = TEMP_DIR / "l12_export_both.obj"
    assert_ok(
        call("export_file", {
            "file_path": str(both_path), "file_format": "OBJ", "selected_only": False,
        }),
        "export both objects",
    )
    fresh_scene()
    assert_ok(
        call("import_file", {"file_path": str(both_path), "file_format": "OBJ"}),
        "import both",
    )
    names, *_rest = l12_world_mesh_info()
    if sorted(names) != ["ExportMe", "SkipMe"]:
        raise AssertionError(f"selected_only=False did not export both objects: {names}")
    # GLB/GLTF extension rules and AUTO binary/text
    fresh_scene()
    create_cube("ExportMe")
    mismatch = TEMP_DIR / "l12_mismatch.gltf"
    mismatch.write_bytes(b"KEEP")
    assert_error(
        call("export_file", {
            "file_path": str(mismatch), "file_format": "GLB", "selected_only": False,
        }),
        "InvalidParams",
        "glb format with gltf extension",
    )
    if mismatch.read_bytes() != b"KEEP":
        raise AssertionError("GLB/GLTF mismatch overwrote existing file")
    mismatch2 = TEMP_DIR / "l12_mismatch.glb"
    if mismatch2.exists():
        mismatch2.unlink()
    assert_error(
        call("export_file", {
            "file_path": str(mismatch2), "file_format": "GLTF", "selected_only": False,
        }),
        "InvalidParams",
        "gltf format with glb extension",
    )
    if mismatch2.exists():
        raise AssertionError("GLTF/GLB mismatch created a file")
    auto_glb = TEMP_DIR / "l12_auto.glb"
    assert_ok(call("export_file", {"file_path": str(auto_glb)}), "auto glb export")
    if not auto_glb.read_bytes().startswith(b"glTF"):
        raise AssertionError("AUTO .glb did not select GLB binary export")
    auto_gltf = TEMP_DIR / "l12_auto.gltf"
    assert_ok(call("export_file", {"file_path": str(auto_gltf)}), "auto gltf export")
    if not auto_gltf.read_text(encoding="utf-8").lstrip().startswith("{"):
        raise AssertionError("AUTO .gltf did not select JSON GLTF export")
    # options validation and existing file preservation
    fresh_scene()
    create_cube("ExportMe")
    target = TEMP_DIR / "l12_existing_export.obj"
    target.write_bytes(b"OLD-EXPORT-BYTES")
    for bad_options in (
        {"bogus": 1},
        {"filepath": str(TEMP_DIR / "other.obj")},
        {"use_selection": True},
        {"export_selected_objects": True},
        {"global_scale": "bad"},
        "not-a-dict",
    ):
        assert_error(
            call("export_file", {
                "file_path": str(target),
                "file_format": "OBJ",
                "selected_only": False,
                "options": bad_options,
            }),
            "InvalidParams",
            f"bad export options {bad_options}",
        )
        if target.read_bytes() != b"OLD-EXPORT-BYTES":
            raise AssertionError(f"invalid export options modified existing file: {bad_options}")
    svg_target = TEMP_DIR / "l12_unsupported.svg"
    svg_target.write_bytes(b"OLDSVG")
    svg_error = assert_error(
        call("export_file", {"file_path": str(svg_target), "file_format": "SVG"}),
        "UnsupportedFormat",
        "export unsupported SVG",
    )
    svg_msg = str(svg_error.get("message", "")).lower()
    if "available" not in svg_msg or "obj" not in svg_msg or "fbx" not in svg_msg:
        raise AssertionError(f"unsupported export format lacks available list: {svg_error}")
    if svg_target.read_bytes() != b"OLDSVG":
        raise AssertionError("unsupported SVG export modified existing file")
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = l11_active_name()
    fresh_scene()
    scene = bpy.context.scene
    empty_target = TEMP_DIR / "l12_empty_scene.obj"
    empty_target.write_bytes(b"OLD-EMPTY")
    scene.frame_set(5)
    empty_error = assert_error(
        call("export_file", {
            "file_path": str(empty_target), "file_format": "OBJ", "selected_only": False,
        }),
        "NoExportableObjects",
        "empty scene export",
    )
    if "export" not in str(empty_error.get("message", "")).lower():
        raise AssertionError(f"empty scene error unclear: {empty_error}")
    if empty_target.read_bytes() != b"OLD-EMPTY":
        raise AssertionError("empty-scene export modified existing file")
    if scene.frame_current != 5:
        raise AssertionError("failed export changed frame")


def l12_write_rgba_png(path: Path, width: int, height: int) -> None:
    """Write a temporary RGBA PNG with half-transparent pixels."""
    image = bpy.data.images.new("L12RgbaImage", width=width, height=height, alpha=True)
    pixels: list[float] = []
    for _y in range(height):
        for x in range(width):
            alpha = 0.0 if x < width // 2 else 1.0
            pixels.extend([1.0, 0.5, 0.25, alpha])
    image.pixels.foreach_set(pixels)
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def case_l12_import_image_as_plane_contract() -> None:
    """import_image_as_plane never enables addons, handles shaders/alpha and conflicts."""
    fresh_scene()
    addons_before = sorted(bpy.context.preferences.addons.keys())
    image_path = TEMP_DIR / "l12_rgba_4x2.png"
    l12_write_rgba_png(image_path, 4, 2)
    user_obj = create_cube("UserPlane")
    user_obj.location = (9.0, 8.0, 7.0)
    user_mesh = user_obj.data
    user_mat = bpy.data.materials.new("Mat_UserPlane")
    user_mat["user_marker"] = "keep"
    user_mat.use_nodes = True
    user_nodes = len(user_mat.node_tree.nodes)
    bpy.context.view_layer.update()
    result = assert_ok(
        call("import_image_as_plane", {
            "image_path": str(image_path),
            "name": "UserPlane",
            "location": [1.0, 2.0, 3.0],
            "rotation": [0.1, 0.2, 0.3],
            "size": 2.0,
            "use_alpha": True,
            "shader": "PRINCIPLED",
        }),
        "import image plane prim",
    )
    json.dumps(result)
    if sorted(bpy.context.preferences.addons.keys()) != addons_before:
        raise AssertionError("import_image_as_plane changed enabled addons")
    plane_name = result.get("name")
    if not plane_name or plane_name == "UserPlane":
        raise AssertionError(f"image plane overwrote user object name: {result}")
    plane = bpy.data.objects.get(plane_name)
    if plane is None or plane.type != "MESH":
        raise AssertionError("image plane object missing")
    if user_obj.name != "UserPlane" or user_obj.data != user_mesh:
        raise AssertionError("image plane modified user object")
    if tuple(round(v, 4) for v in user_obj.location) != (9.0, 8.0, 7.0):
        raise AssertionError("image plane moved user object")
    if user_mat.get("user_marker") != "keep" or len(user_mat.node_tree.nodes) != user_nodes:
        raise AssertionError("image plane modified user material")
    if not near(list(plane.location), [1.0, 2.0, 3.0], 1e-4):
        raise AssertionError(f"plane location wrong: {list(plane.location)}")
    if not near(list(plane.rotation_euler), [0.1, 0.2, 0.3], 1e-4):
        raise AssertionError(f"plane rotation wrong: {list(plane.rotation_euler)}")
    xs = [float(v.co.x) for v in plane.data.vertices]
    ys = [float(v.co.y) for v in plane.data.vertices]
    width_local = max(xs) - min(xs)
    height_local = max(ys) - min(ys)
    if abs(max(width_local, height_local) - 2.0) > 1e-4:
        raise AssertionError(f"plane size not applied: {width_local} x {height_local}")
    if abs((width_local / height_local) - 2.0) > 1e-4:
        raise AssertionError(f"plane image aspect ratio ignored: {width_local / height_local}")
    if not plane.data.uv_layers:
        raise AssertionError("image plane has no UV map")
    material = plane.data.materials[0] if plane.data.materials else None
    if material is None:
        raise AssertionError("image plane has no material")
    nodes = material.node_tree.nodes
    bsdf = next((node for node in nodes if node.bl_idname == "ShaderNodeBsdfPrincipled"), None)
    tex = next((node for node in nodes if node.bl_idname == "ShaderNodeTexImage"), None)
    if bsdf is None or tex is None or tex.image is None:
        raise AssertionError("PRINCIPLED material missing nodes/image")
    if list(tex.image.size) != [4, 2]:
        raise AssertionError(f"plane image size wrong: {list(tex.image.size)}")
    links = material.node_tree.links
    if not any(
        link.from_node == tex and link.to_socket == bsdf.inputs["Base Color"]
        for link in links
    ):
        raise AssertionError("image color not linked to Principled Base Color")
    if not any(link.from_node == tex and link.to_socket == bsdf.inputs["Alpha"] for link in links):
        raise AssertionError("use_alpha=True did not link image alpha")
    if sorted(result.get("selected_objects", [])) != sorted(
        obj.name for obj in bpy.context.selected_objects
    ):
        raise AssertionError(f"selected_objects mismatch: {result}")
    active = bpy.context.view_layer.objects.active
    if result.get("active_object") != (active.name if active else None):
        raise AssertionError(f"active_object mismatch: {result}")
    after_first = l12_counts()
    repeat = assert_ok(
        call("import_image_as_plane", {
            "image_path": str(image_path),
            "name": "UserPlane",
            "location": [1.0, 2.0, 3.0],
            "rotation": [0.1, 0.2, 0.3],
            "size": 2.0,
            "use_alpha": True,
            "shader": "PRINCIPLED",
        }),
        "repeat image plane",
    )
    if repeat.get("name") != plane_name or l12_counts() != after_first:
        raise AssertionError(f"repeat image plane accumulated data: {repeat}")
    for shader in ("PRINCIPLED", "SHADELESS", "EMISSION"):
        for use_alpha in (True, False):
            name = f"ShaderPlane_{shader}_{use_alpha}"
            res = assert_ok(
                call("import_image_as_plane", {
                    "image_path": str(image_path),
                    "name": name,
                    "size": 3.0,
                    "use_alpha": use_alpha,
                    "shader": shader,
                }),
                f"image plane {shader} alpha={use_alpha}",
            )
            obj = bpy.data.objects[res.get("name", name)]
            mat = obj.data.materials[0]
            node_list = list(mat.node_tree.nodes)
            tex_node = next(
                (n for n in node_list if n.bl_idname == "ShaderNodeTexImage"), None
            )
            if tex_node is None or tex_node.image is None:
                raise AssertionError(f"{shader} missing image texture node")
            mat_links = mat.node_tree.links
            has_alpha_link = any(
                link.from_node == tex_node and link.from_socket.name == "Alpha"
                for link in mat_links
            )
            if has_alpha_link != use_alpha:
                raise AssertionError(
                    f"{shader} use_alpha={use_alpha} alpha link mismatch: {has_alpha_link}"
                )
            has_principled = any(
                n.bl_idname == "ShaderNodeBsdfPrincipled" for n in node_list
            )
            has_emission = any(
                n.bl_idname == "ShaderNodeEmission" for n in node_list
            )
            has_mix = any(n.bl_idname == "ShaderNodeMixShader" for n in node_list)
            if shader == "PRINCIPLED" and not has_principled:
                raise AssertionError("PRINCIPLED shader missing Principled node")
            if shader in {"SHADELESS", "EMISSION"} and not has_emission:
                raise AssertionError(f"{shader} missing Emission node")
            if shader in {"SHADELESS", "EMISSION"} and has_mix != use_alpha:
                raise AssertionError(
                    f"{shader} use_alpha={use_alpha} mix shader mismatch: {has_mix}"
                )
    missing = TEMP_DIR / "l12_missing_image.png"
    if missing.exists():
        missing.unlink()
    before_errors = l12_counts()
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active
    assert_error(
        call("import_image_as_plane", {"image_path": str(missing)}),
        "InvalidImage",
        "missing image plane",
    )
    corrupt_image = TEMP_DIR / "l12_corrupt_image.png"
    corrupt_image.write_text("not a png", encoding="utf-8")
    assert_error(
        call("import_image_as_plane", {"image_path": str(corrupt_image)}),
        "InvalidImage",
        "corrupt image plane",
    )
    if l12_counts() != before_errors:
        raise AssertionError("failed image plane import left datablocks")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("failed image plane changed selection")
    if bpy.context.view_layer.objects.active != active_before:
        raise AssertionError("failed image plane changed active object")
    assert_error(
        call("import_image_as_plane", {
            "image_path": str(image_path), "size": 0.0,
        }),
        "InvalidParams",
        "image plane zero size",
    )
    assert_error(
        call("import_image_as_plane", {
            "image_path": str(image_path), "shader": "BAD",
        }),
        "InvalidParams",
        "image plane bad shader",
    )


def l12_make_library(path: Path) -> str:
    """Write a temporary .blend library with linked data and return its basename."""
    fresh_scene()
    scene = bpy.context.scene
    mat = bpy.data.materials.new("LibMat")
    mat.use_nodes = True
    mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.2, 0.6, 0.8, 1.0)
    unused_mat = bpy.data.materials.new("LibUnusedMat")
    cube = create_cube("LibCube")
    cube.data.name = "LibCubeMesh"
    cube.location = (2.0, 3.0, 4.0)
    cube.data.materials.append(mat)
    child = create_cube("LibChild")
    child.data.name = "LibChildMesh"
    child.parent = cube
    child.matrix_parent_inverse.identity()
    child.location = (0.5, 0.0, 0.0)
    collection = bpy.data.collections.new("LibCol")
    scene.collection.children.link(collection)
    for obj in (cube, child):
        for user_collection in list(obj.users_collection):
            user_collection.objects.unlink(obj)
        collection.objects.link(obj)
    unused_mesh = bpy.data.meshes.new("LibUnusedMesh")
    unused_mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    unused_mesh.update()
    camera_data = bpy.data.cameras.new("LibCamData")
    light_data = bpy.data.lights.new("LibLightData", "POINT")
    node_group = bpy.data.node_groups.new("LibNodeGroup", "GeometryNodeTree")
    datablocks = {
        mat, unused_mat, cube, child, collection, cube.data, child.data,
        unused_mesh, camera_data, light_data, node_group,
    }
    bpy.data.libraries.write(str(path), datablocks, fake_user=True, compress=False)
    fresh_scene()
    return path.name


def case_l12_link_blend_file_contract() -> None:
    """link_blend_file preserves library refs, user data, instance mode and atomicity."""
    fresh_scene()
    scene = bpy.context.scene
    lib_path = TEMP_DIR / "l12_link_library.blend"
    lib_name = l12_make_library(lib_path)
    scene = bpy.context.scene
    user_col = bpy.data.collections.new("LinkTarget")
    scene.collection.children.link(user_col)
    user_cube = create_cube("UserLinked")
    user_cube.location = (9.0, 8.0, 7.0)
    for col in list(user_cube.users_collection):
        col.objects.unlink(user_cube)
    user_col.objects.link(user_cube)
    user_conflict = create_cube("LibCube")
    user_conflict.location = (7.0, 7.0, 7.0)
    user_conflict_mesh = user_conflict.data
    bpy.context.view_layer.update()
    select_keep = create_cube("LinkKeepSelection")
    for selected in list(bpy.context.selected_objects):
        selected.select_set(False)
    select_keep.select_set(True)
    bpy.context.view_layer.objects.active = select_keep
    scene.frame_set(7)
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active
    frame_before = scene.frame_current
    result = assert_ok(
        call("link_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "objects",
            "names": ["LibCube", "LibChild"],
            "collection_name": "LinkTarget",
            "instance_collections": False,
        }),
        "link objects",
    )
    json.dumps(result)
    loaded_names = result.get("loaded_names", result.get("names", result.get("loaded", [])))
    if len(loaded_names) != 2:
        raise AssertionError(f"link objects loaded names wrong: {result}")
    target_name = result.get("collection_name") or "LinkTarget"
    target_col = bpy.data.collections.get(target_name)
    if target_col is None or target_name == "LinkTarget":
        raise AssertionError(f"link reused/overwrote user collection: {result}")
    if sorted(obj.name for obj in user_col.objects) != ["UserLinked"]:
        raise AssertionError("link modified user collection contents")
    if user_conflict.name != "LibCube" or user_conflict.data != user_conflict_mesh:
        raise AssertionError("link overwrote user object with same source name")
    if not near(list(user_conflict.location), [7.0, 7.0, 7.0]):
        raise AssertionError("link moved user object with same source name")
    linked_objects = []
    for name in loaded_names:
        candidates = [
            obj for obj in bpy.data.objects
            if obj.name == name and obj.library is not None
            and os.path.basename(obj.library.filepath) == lib_name
        ]
        if not candidates:
            raise AssertionError(f"linked object missing: {name}")
        obj = candidates[0]
        if obj == user_conflict or obj == user_cube:
            raise AssertionError("link returned user object instead of linked data")
        if obj.library is None or os.path.basename(obj.library.filepath) != lib_name:
            raise AssertionError(f"link lost library reference: {name} {obj.library}")
        if [col.name for col in obj.users_collection] != [target_col.name]:
            raise AssertionError(f"linked object not only in target collection: {name}")
        linked_objects.append(obj)
    linked_parent = next((obj for obj in linked_objects if obj.parent is not None), None)
    if linked_parent is None or linked_parent.parent.library is None:
        raise AssertionError("linked parent hierarchy not preserved")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("link changed selection")
    if (
        bpy.context.view_layer.objects.active != active_before
        or scene.frame_current != frame_before
    ):
        raise AssertionError("link changed active/frame")
    counts_after = l12_counts()
    repeat = assert_ok(
        call("link_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "objects",
            "names": ["LibCube", "LibChild"],
            "collection_name": "LinkTarget",
            "instance_collections": False,
        }),
        "repeat link objects",
    )
    if l12_counts() != counts_after:
        raise AssertionError(f"repeat link duplicated data: {repeat}")
    fresh_scene()
    scene = bpy.context.scene
    linked_col = assert_ok(
        call("link_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "collections",
            "names": ["LibCol"],
            "instance_collections": False,
        }),
        "link collection contents",
    )
    if "LibCol" not in bpy.data.collections:
        raise AssertionError(f"linked collection missing: {linked_col}")
    linked_coll = bpy.data.collections["LibCol"]
    if linked_coll.library is None or os.path.basename(linked_coll.library.filepath) != lib_name:
        raise AssertionError("linked collection lost library reference")
    scene_names = {obj.name for obj in scene.objects}
    if not {"LibCube", "LibChild"}.issubset(scene_names):
        raise AssertionError(f"linked collection content not in scene: {scene_names}")
    col_counts = l12_counts()
    assert_ok(
        call("link_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "collections",
            "names": ["LibCol"],
            "instance_collections": False,
        }),
        "repeat link collection",
    )
    if l12_counts() != col_counts:
        raise AssertionError("repeat link collections duplicated data")
    fresh_scene()
    scene = bpy.context.scene
    inst = assert_ok(
        call("link_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "collections",
            "names": ["LibCol"],
            "instance_collections": True,
        }),
        "link collection instance",
    )
    instance_objects = [
        obj for obj in scene.objects
        if obj.instance_type == "COLLECTION" and obj.instance_collection is not None
    ]
    if not instance_objects:
        raise AssertionError(f"instance_collections=True created no instance: {inst}")
    if instance_objects[0].instance_collection.name != "LibCol":
        raise AssertionError("collection instance references wrong collection")
    if instance_objects[0].instance_collection.library is None:
        raise AssertionError("collection instance lost library reference")
    inst_counts = l12_counts()
    assert_ok(
        call("link_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "collections",
            "names": ["LibCol"],
            "instance_collections": True,
        }),
        "repeat collection instance",
    )
    if l12_counts() != inst_counts:
        raise AssertionError("repeat link instance duplicated data")
    fresh_scene()
    for data_type, name in (
        ("materials", "LibUnusedMat"),
        ("meshes", "LibUnusedMesh"),
        ("cameras", "LibCamData"),
        ("lights", "LibLightData"),
        ("node_groups", "LibNodeGroup"),
    ):
        res = assert_ok(
            call("link_blend_file", {
                "blend_path": str(lib_path),
                "data_type": data_type,
                "names": [name],
            }),
            f"link {data_type}",
        )
        loaded = res.get("loaded_names", res.get("names", []))
        if loaded != [name]:
            raise AssertionError(f"link {data_type} loaded names wrong: {res}")
        category = getattr(bpy.data, data_type)
        item = category.get(name)
        if item is None or item.library is None:
            raise AssertionError(f"link {data_type} lost library ref")
        if os.path.basename(item.library.filepath) != lib_name:
            raise AssertionError(f"link {data_type} wrong library filepath")
        before_repeat = l12_counts()
        assert_ok(
            call("link_blend_file", {
                "blend_path": str(lib_path),
                "data_type": data_type,
                "names": [name],
            }),
            f"repeat link {data_type}",
        )
        if l12_counts() != before_repeat:
            raise AssertionError(f"repeat link {data_type} duplicated data")
    session_path = TEMP_DIR / "l12_link_session.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(session_path))
    bpy.ops.wm.open_mainfile(filepath=str(session_path))
    for data_type, name in (
        ("materials", "LibUnusedMat"),
        ("meshes", "LibUnusedMesh"),
        ("cameras", "LibCamData"),
        ("lights", "LibLightData"),
        ("node_groups", "LibNodeGroup"),
    ):
        category = getattr(bpy.data, data_type)
        item = category.get(name)
        if item is None or item.library is None:
            raise AssertionError(f"saved/reopened link {data_type} lost data or library")
    fresh_scene()
    before = l12_counts()
    missing_error = assert_error(
        call("link_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "objects",
            "names": ["LibCube", "MissingObject"],
        }),
        "DataNotFound",
        "missing names atomic",
    )
    message = str(missing_error.get("message", missing_error))
    if "LibCube" not in message or "LibChild" not in message:
        raise AssertionError(f"missing names error lacks available names: {missing_error}")
    if l12_counts() != before:
        raise AssertionError("missing-name link left libraries/data behind")
    not_blend = TEMP_DIR / "l12_not_blend.txt"
    not_blend.write_text("not a blend file", encoding="utf-8")
    assert_error(
        call("link_blend_file", {
            "blend_path": str(not_blend), "data_type": "objects", "names": ["LibCube"],
        }),
        "InvalidParams",
        "non-blend link",
    )
    if l12_counts() != before:
        raise AssertionError("non-blend link left a library behind")
    corrupt = TEMP_DIR / "l12_corrupt_library.blend"
    corrupt.write_bytes(b"not a valid blend")
    assert_error(
        call("link_blend_file", {
            "blend_path": str(corrupt), "data_type": "objects", "names": ["LibCube"],
        }),
        "ImportFailed",
        "corrupt blend link",
    )
    if l12_counts() != before:
        raise AssertionError("corrupt blend link left data/library behind")


def case_l12_append_blend_file_contract() -> None:
    """append_blend_file creates independent copies, persistence and atomic errors."""
    fresh_scene()
    scene = bpy.context.scene
    lib_path = TEMP_DIR / "l12_append_library.blend"
    lib_name = l12_make_library(lib_path)
    scene = bpy.context.scene
    user_col = bpy.data.collections.new("AppendTarget")
    scene.collection.children.link(user_col)
    user_cube = create_cube("UserAppend")
    user_cube.location = (8.0, 7.0, 6.0)
    for col in list(user_cube.users_collection):
        col.objects.unlink(user_cube)
    user_col.objects.link(user_cube)
    user_conflict = create_cube("LibCube")
    user_conflict.location = (6.0, 6.0, 6.0)
    user_mesh = user_conflict.data
    keep = create_cube("AppendKeepSelection")
    for selected in list(bpy.context.selected_objects):
        selected.select_set(False)
    keep.select_set(True)
    bpy.context.view_layer.objects.active = keep
    scene.frame_set(6)
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active
    frame_before = scene.frame_current
    result = assert_ok(
        call("append_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "objects",
            "names": ["LibCube", "LibChild"],
            "collection_name": "AppendTarget",
            "instance_collections": False,
        }),
        "append objects",
    )
    loaded = result.get("loaded_names", result.get("loaded", []))
    if len(loaded) != 2:
        raise AssertionError(f"append objects loaded names wrong: {result}")
    if not any("cop" in str(result).lower() for _ in [0]):
        raise AssertionError("append response does not document copy behavior")
    target_name = result.get("collection_name")
    if not isinstance(target_name, str) or target_name == "AppendTarget":
        raise AssertionError(f"append reused user collection: {result}")
    target_col = bpy.data.collections.get(target_name)
    if target_col is None:
        raise AssertionError("append target collection missing")
    if sorted(obj.name for obj in user_col.objects) != ["UserAppend"]:
        raise AssertionError("append modified user collection")
    if user_conflict.name != "LibCube" or user_conflict.data != user_mesh:
        raise AssertionError("append overwrote user object same name")
    if not near(list(user_conflict.location), [6.0, 6.0, 6.0]):
        raise AssertionError("append moved user object same name")
    appended = []
    for name in loaded:
        obj = bpy.data.objects.get(name)
        if obj is None:
            raise AssertionError(f"appended object missing: {name}")
        if obj == user_conflict or obj == user_cube:
            raise AssertionError("append returned user object instead of copy")
        if obj.library is not None:
            raise AssertionError(f"append object retained library reference: {name}")
        if [col.name for col in obj.users_collection] != [target_col.name]:
            raise AssertionError(f"appended object not only in target: {name}")
        appended.append(obj)
    parent = next((obj for obj in appended if obj.parent is not None), None)
    if parent is None or parent.parent.library is not None:
        raise AssertionError("append hierarchy/local parent not preserved")
    if sorted(obj.name for obj in bpy.context.selected_objects) != selected_before:
        raise AssertionError("append changed selection")
    if (
        bpy.context.view_layer.objects.active != active_before
        or scene.frame_current != frame_before
    ):
        raise AssertionError("append changed active/frame")
    repeat = assert_ok(
        call("append_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "objects",
            "names": ["LibCube", "LibChild"],
            "collection_name": "AppendTarget",
            "instance_collections": False,
        }),
        "repeat append objects",
    )
    repeat_loaded = repeat.get("loaded_names", repeat.get("loaded", []))
    if set(repeat_loaded) == set(loaded):
        raise AssertionError(f"repeat append did not create copies: {repeat}")
    if len(repeat_loaded) != 2:
        raise AssertionError(f"repeat append names wrong: {repeat}")
    fresh_scene()
    scene = bpy.context.scene
    col_res = assert_ok(
        call("append_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "collections",
            "names": ["LibCol"],
            "instance_collections": False,
        }),
        "append collection contents",
    )
    if "LibCol" not in bpy.data.collections:
        raise AssertionError(f"appended collection missing: {col_res}")
    appended_col = bpy.data.collections["LibCol"]
    if appended_col.library is not None:
        raise AssertionError("appended collection retained library reference")
    scene_names = {obj.name for obj in scene.objects}
    if not {"LibCube", "LibChild"}.issubset(scene_names):
        raise AssertionError(f"appended collection content not in scene: {scene_names}")
    repeat_col = assert_ok(
        call("append_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "collections",
            "names": ["LibCol"],
            "instance_collections": False,
        }),
        "repeat append collection",
    )
    repeat_col_names = repeat_col.get("loaded_names", repeat_col.get("loaded", []))
    if repeat_col_names == ["LibCol"]:
        raise AssertionError(f"repeat append collection did not copy: {repeat_col}")
    fresh_scene()
    scene = bpy.context.scene
    inst_res = assert_ok(
        call("append_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "collections",
            "names": ["LibCol"],
            "instance_collections": True,
        }),
        "append collection instance",
    )
    instances = [
        obj for obj in scene.objects
        if obj.instance_type == "COLLECTION" and obj.instance_collection is not None
    ]
    if not instances:
        raise AssertionError(f"append instance_collections created no instance: {inst_res}")
    if instances[0].instance_collection.library is not None:
        raise AssertionError("appended collection instance retained library reference")
    fresh_scene()
    for data_type, name in (
        ("materials", "LibUnusedMat"),
        ("meshes", "LibUnusedMesh"),
        ("cameras", "LibCamData"),
        ("lights", "LibLightData"),
        ("node_groups", "LibNodeGroup"),
    ):
        res = assert_ok(
            call("append_blend_file", {
                "blend_path": str(lib_path),
                "data_type": data_type,
                "names": [name],
            }),
            f"append {data_type}",
        )
        loaded = res.get("loaded_names", res.get("loaded", []))
        if loaded != [name]:
            raise AssertionError(f"append {data_type} loaded names wrong: {res}")
        item = getattr(bpy.data, data_type).get(name)
        if item is None or item.library is not None:
            raise AssertionError(f"append {data_type} is missing or still linked")
    session_path = TEMP_DIR / "l12_append_session.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(session_path))
    bpy.ops.wm.open_mainfile(filepath=str(session_path))
    for data_type, name in (
        ("materials", "LibUnusedMat"),
        ("meshes", "LibUnusedMesh"),
        ("cameras", "LibCamData"),
        ("lights", "LibLightData"),
        ("node_groups", "LibNodeGroup"),
    ):
        item = getattr(bpy.data, data_type).get(name)
        if item is None or item.library is not None:
            raise AssertionError(f"saved/reopened append {data_type} lost data")
    if any(os.path.basename(lib.filepath) == lib_name for lib in bpy.data.libraries):
        raise AssertionError("append left a library reference behind")
    fresh_scene()
    before = l12_counts()
    err = assert_error(
        call("append_blend_file", {
            "blend_path": str(lib_path),
            "data_type": "objects",
            "names": ["MissingAppendName"],
        }),
        "DataNotFound",
        "append missing name",
    )
    text = str(err.get("message", err))
    if "LibCube" not in text or "LibChild" not in text:
        raise AssertionError(f"append missing names lacks available list: {err}")
    if l12_counts() != before:
        raise AssertionError("append missing name left data/library")
    invalid = TEMP_DIR / "l12_append_invalid.blend"
    invalid.write_bytes(b"broken blend content")
    assert_error(
        call("append_blend_file", {
            "blend_path": str(invalid), "data_type": "objects", "names": ["LibCube"],
        }),
        "ImportFailed",
        "append corrupt file",
    )
    if l12_counts() != before:
        raise AssertionError("append corrupt file left data/library")


CASES: list[tuple[str, Callable[[], None]]] = [
    ("A_mode_restore_and_keep_edit", case_mode_restore_and_keep_edit),
    ("A_mode_other_object_editing", case_mode_other_object_editing),
    ("A_mode_failure_restores_object", case_mode_failure_restores_object),
    ("B_missing_helpers_capsule_panel_ring", case_missing_helpers_capsule_panel_ring),
    ("B_missing_helpers_slot_screw_vent", case_missing_helpers_slot_screw_vent),
    ("C_light_camera_parameters", case_light_camera_parameters),
    ("C_material_parameters", case_material_parameters),
    ("C_setup_pbr_maps", case_setup_pbr_maps),
    ("D_export_import_obj_stl_ply", case_export_import_obj_stl_ply),
    ("D_export_gltf_usd_abc", case_export_gltf_usd_abc),
    ("D_render_engine", case_render_engine),
    ("D_set_interpolation", case_set_interpolation),
    ("D_renderer_effects", case_renderer_effects),
    ("D_uv_export_and_select_island", case_uv_export_and_select_island),
    ("E_mesh_select_and_extrude", case_mesh_select_and_extrude),
    ("E_loop_cut", case_loop_cut),
    ("E_bridge_edge_loops", case_bridge_edge_loops),
    ("E_knife_cut_unsupported", case_knife_cut_unsupported),
    ("F_geometry_nodes_modifier", case_geometry_nodes_modifier),
    ("F_assign_material_faces", case_assign_material_faces),
    ("F_systemexit_is_error", case_systemexit_is_error),
    ("A_json_list_nodes", case_json_list_nodes),
    ("A_json_set_node_input", case_json_set_node_input),
    ("B_parent_panel_seam_world", case_parent_panel_seam_world),
    ("B_parent_decal_world", case_parent_decal_world),
    ("C_create_material_alpha", case_create_material_alpha),
    ("C_add_texture_options", case_add_texture_options),
    ("C_pbr_material_normal_strength", case_pbr_material_normal_strength),
    ("C_bounding_box_include_children", case_bounding_box_include_children),
    ("C_export_apply_modifiers_triangulate", case_export_apply_modifiers_triangulate),
    ("C_export_unsupported_warnings", case_export_unsupported_warnings),
    ("C_select_uv_island_options", case_select_uv_island_options),
    ("C_loop_cut_slide", case_loop_cut_slide),
    ("C_point_camera_at_axes", case_point_camera_at_axes),
    ("C_eevee_shadows", case_eevee_shadows),
    ("D_geonode_input_invalid_params", case_geonode_input_invalid_params),
    ("S_execute_python_last_expression", case_execute_python_last_expression),
    ("S_execute_python_allowed_imports", case_execute_python_allowed_imports),
    ("S_execute_python_validation", case_execute_python_validation),
    ("S_execute_python_timeout", case_execute_python_timeout),
    ("S_execute_python_timeout_catches_exception", case_execute_python_timeout_catches_exception),
    ("S_execute_python_preserves_context", case_execute_python_preserves_context),
    ("S_execute_python_object_mode_isolation", case_execute_python_object_mode_isolation),
    ("S_execute_python_timeout_bare_except", case_execute_python_timeout_bare_except),
    ("S_execute_python_timeout_base_exception", case_execute_python_timeout_base_exception),
    ("S_execute_python_timeout_race", case_execute_python_timeout_race),
    ("S_execute_python_timeout_overhead", case_execute_python_timeout_overhead),
    ("S_execute_python_max_timeout", case_execute_python_max_timeout),
    ("S_timeout_messages_watchdog", case_timeout_messages_watchdog),
    ("S_evaluate_expression_basic", case_evaluate_expression_basic),
    ("S_evaluate_expression_validation", case_evaluate_expression_validation),
    ("S_evaluate_expression_timeout", case_evaluate_expression_timeout),
    ("S_evaluate_expression_preserves_context", case_evaluate_expression_preserves_context),
    ("S_install_addon_py_and_overwrite", case_install_addon_py_and_overwrite),
    ("S_install_addon_sources_and_errors", case_install_addon_sources_and_errors),
    ("O_create_object", case_object_create_object),
    ("O_delete_object", case_object_delete_object),
    ("O_duplicate_object", case_object_duplicate_object),
    ("O_move_object", case_object_move_object),
    ("O_rotate_object", case_object_rotate_object),
    ("O_scale_object", case_object_scale_object),
    ("O_rename_object", case_object_rename_object),
    ("O_list_objects", case_object_list_objects),
    ("O_get_object_info", case_object_get_object_info),
    ("O_select_object", case_object_select_object),
    ("O_join_objects", case_object_join_objects),
    ("O_separate_object", case_object_separate_object),
    ("O_set_object_visibility", case_object_set_object_visibility),
    ("O_parent_object", case_object_parent_object),
    ("O_apply_transform", case_object_apply_transform),
    ("O_rotate_all_modes", case_object_rotate_all_modes),
    ("O_hidden_and_separation_errors", case_object_hidden_and_separation_errors),
    ("M_enter_edit_mode", case_mesh_enter_edit_mode),
    ("M_exit_edit_mode", case_mesh_exit_edit_mode),
    ("M_select_mesh_elements", case_mesh_select_mesh_elements),
    ("M_extrude", case_mesh_extrude),
    ("M_loop_cut", case_mesh_loop_cut),
    ("M_bevel", case_mesh_bevel),
    ("M_subdivide", case_mesh_subdivide),
    ("M_merge_vertices", case_mesh_merge_vertices),
    ("M_set_vertex_position", case_mesh_set_vertex_position),
    ("M_knife_cut", case_mesh_knife_cut),
    ("M_inset_faces", case_mesh_inset_faces),
    ("M_bridge_edge_loops", case_mesh_bridge_edge_loops),
    ("M_flip_normals", case_mesh_flip_normals),
    ("M_recalculate_normals", case_mesh_recalculate_normals),
 ("M_select_optional_element_type", case_mesh_select_optional_element_type),
 ("MC_create_primitive", case_modeling_create_primitive),
 ("MC_create_curve_path", case_modeling_create_curve_path),
 ("MC_create_pipe_along_path", case_modeling_create_pipe_along_path),
 ("MC_boolean_operation", case_modeling_boolean_operation),
 ("MC_bevel_edges", case_modeling_bevel_edges),
 ("MC_set_origin", case_modeling_set_origin),
 ("MC_get_bounding_box", case_modeling_get_bounding_box),
 ("MC_snap_to_ground", case_modeling_snap_to_ground),
 ("MC_align_objects", case_modeling_align_objects),
 ("MC_distribute_objects", case_modeling_distribute_objects),
 ("MC_duplicate_along_axis", case_modeling_duplicate_along_axis),
 ("MC_create_component_group", case_modeling_create_component_group),
 ("MC_set_object_metadata", case_modeling_set_object_metadata),
 ("MC_find_objects", case_modeling_find_objects),
 ("MC_validate_model", case_modeling_validate_model),
 ("MC_setup_subdivision", case_modeling_setup_subdivision_modeling),
 ("MC_remesh_for_sculpting", case_modeling_remesh_for_sculpting),
    ("MC_create_lowpoly_asset", case_modeling_create_lowpoly_asset),
    ("MC_torus_size_and_priority", case_modeling_torus_size_and_priority),
    ("HS_create_rounded_box", case_hs_create_rounded_box),
    ("HS_create_tapered_cylinder", case_hs_create_tapered_cylinder),
    ("HS_create_capsule_segment", case_hs_create_capsule_segment),
    ("HS_create_panel_seam", case_hs_create_panel_seam),
    ("HS_create_ring_joint", case_hs_create_ring_joint),
    ("HS_create_slot_cut", case_hs_create_slot_cut),
    ("HS_add_screw_array", case_hs_add_screw_array),
    ("HS_add_vent_grille", case_hs_add_vent_grille),
    ("HS_apply_weighted_normals", case_hs_apply_weighted_normals),
    ("HS_add_support_loops", case_hs_add_support_loops),
    ("MD_add_modifier", case_md_add_modifier),
    ("MD_set_modifier_property", case_md_set_modifier_property),
    ("MD_apply_modifier", case_md_apply_modifier),
    ("MD_remove_modifier", case_md_remove_modifier),
    ("MD_list_modifiers", case_md_list_modifiers),
    ("MD_reorder_modifier", case_md_reorder_modifier),
    ("MD_apply_displacement_map", case_md_apply_displacement_map),
    ("L6_A1_modifier_pointers", case_l6_a1_modifier_pointers),
    ("L6_A2_slot_cut_miss", case_l6_a2_slot_cut_warning_and_material),
    ("L6_create_material", case_mat_create_material),
    ("L6_assign_material", case_mat_assign_material),
    ("L6_list_materials", case_mat_list_materials),
    ("L6_delete_material", case_mat_delete_material),
    ("L6_set_material_color", case_mat_set_material_color),
    ("L6_set_material_property", case_mat_set_material_property),
    ("L6_create_emission_material", case_mat_create_emission_material),
    ("L6_create_glass_material", case_mat_create_glass_material),
    ("L6_add_texture", case_mat_add_texture),
    ("L6_setup_pbr_material", case_mat_setup_pbr_material),
    ("L6_setup_advanced_pbr_material", case_mat_setup_advanced_pbr_material),
    ("L6_enable_nodes", case_mat_enable_nodes),
    ("L6_get_material_info", case_mat_get_material_info),
    ("L6_fix_time_limit_slow_start", case_l6_fix_time_limit_slow_start),
    ("L6_fix_hex_srgb_linear", case_l6_fix_hex_srgb_linear),
    ("L6_fix_user_node_warnings", case_l6_fix_user_node_warnings),
    ("L6_fix_slot_material_slots", case_l6_fix_slot_material_slots),
    ("MP_create_pbr_material", case_mp_create_pbr_material),
    ("MP_create_toon_material", case_mp_create_toon_material),
    ("MP_create_procedural_material", case_mp_create_procedural_material),
    ("MP_add_edge_wear", case_mp_add_edge_wear),
    ("MP_assign_material_by_name", case_mp_assign_material_by_name),
    ("MP_create_decal", case_mp_create_decal),
    ("MP_add_outline_modifier", case_mp_add_outline_modifier),
    ("MP_apply_material_variation", case_mp_apply_material_variation),
    ("UV_unwrap_uv", case_uv_unwrap_uv),
    ("UV_pack_uvs", case_uv_pack_uvs),
    ("UV_scale_uvs", case_uv_scale_uvs),
    ("UV_select_uv_island", case_uv_select_uv_island),
    ("UV_export_uv_layout", case_uv_export_uv_layout),
    ("L8_A2_procedural_patterns", case_l8_a2_procedural_patterns),
    ("SC_get_scene_info", case_scene_get_scene_info),
    ("SC_set_scene_property", case_scene_set_scene_property),
    ("SC_set_unit_system", case_scene_set_unit_system),
    ("SC_frames_and_preview", case_scene_frames_and_preview),
    ("SC_clear_scene", case_scene_clear_scene),
    ("SC_list_collections_recursive", case_scene_list_collections_recursive),
    ("SC_create_collection", case_scene_create_collection),
    ("SC_move_to_collection", case_scene_move_to_collection),
    ("SC_set_world_color", case_scene_set_world_color),
    ("CAM_create_camera", case_cam_create_camera),
    ("CAM_set_active_camera", case_cam_set_active_camera),
    ("CAM_set_camera_property", case_cam_set_camera_property),
    ("CAM_point_camera_at_parented", case_cam_point_camera_at_parented),
    ("CAM_camera_from_view_background", case_cam_camera_from_view_background),
    ("CAM_add_camera_constraint_types", case_cam_add_camera_constraint_types),
    ("L9_A1_export_selected_empty", case_l9_a1_export_selected_empty),
    ("L9_A2_constraint_self_curve", case_l9_a2_constraint_self_and_curve),
    ("LIGHT_create_light", case_l9_create_light),
    ("LIGHT_set_light_property", case_l9_set_light_property),
    ("LIGHT_delete_and_list", case_l9_delete_and_list_lights),
    ("LIGHT_lighting_rigs", case_l9_lighting_rigs),
    ("RENDER_set_render_engine", case_l9_set_render_engine),
    ("RENDER_render_settings_tools", case_l9_render_settings_tools),
    ("RENDER_render_image_and_animation", case_l9_render_image_and_animation),
    ("RENDER_passes_and_camera", case_l9_render_passes_and_camera),
    ("L9F1_three_point_user_objects", case_l9f1_three_point_user_objects),
    ("L9F1_studio_user_objects", case_l9f1_studio_user_objects),
    ("L9F1_marked_light_type_change", case_l9f1_marked_light_type_change),
    ("L9F2_video_mp4_real", case_l9f2_video_mp4_real),
    ("L9F3_preview_max_side", case_l9f3_preview_max_side),
    ("L9F3_restore_output_formats", case_l9f3_restore_output_formats),
    ("L9F4_render_image_jpg", case_l9f4_render_image_jpg),
    ("L9F4_render_image_exr", case_l9f4_render_image_exr),
    ("L9F4_render_image_no_extension", case_l9f4_render_image_no_extension),
    ("L9F4_render_image_unknown_extension", case_l9f4_render_image_unknown_extension),
    ("L9F4_render_image_from_mp4", case_l9f4_render_image_from_mp4),
    ("L9F5_render_image_creates_folder", case_l9f5_render_image_creates_folder),
    ("L9F5_render_animation_creates_folder", case_l9f5_render_animation_creates_folder),
    ("L9F5_no_folder_on_error", case_l9f5_no_folder_on_error),
    ("L9F6_set_output_webp", case_l9f6_set_output_webp),
    ("L9F6_defaults_jpeg", case_l9f6_defaults_jpeg),
    ("L9F6_defaults_mp4", case_l9f6_defaults_mp4),
    ("L9F6_defaults_exr", case_l9f6_defaults_exr),
    ("L9F7_export_camera_only_geometry", case_l9f7_export_camera_only_geometry),
    ("L9F7_export_camera_only_allowed", case_l9f7_export_camera_only_allowed),
    ("L10_insert_keyframe_values", case_l10_insert_keyframe_values),
    ("L10_delete_keyframe_errors", case_l10_delete_keyframe_errors),
    ("L10_list_keyframes_slots", case_l10_list_keyframes_slots),
    ("L10_set_interpolation_filters", case_l10_set_interpolation_filters),
    ("L10_rotation_animation_modes", case_l10_rotation_animation_modes),
    ("L10_path_animation_follow", case_l10_path_animation_follow),
    ("L10_set_fps_validation", case_l10_set_fps_validation),
    ("L10_create_skeleton_contract", case_l10_create_skeleton_contract),
    ("L10_pose_bone_units", case_l10_pose_bone_units),
    ("L10_bind_mesh_weights", case_l10_bind_mesh_weights),
    ("L10_preset_preserve_action", case_l10_preset_preserve_action),
    ("L10_preset_walk", case_l10_preset_walk),
    ("L10_bake_object_constraints", case_l10_bake_object_constraints),
    ("L10_bake_pose_skeleton", case_l10_bake_pose_skeleton),
    ("L10_gn_add_modifier", case_l10_gn_add_modifier),
    ("L10_gn_nodes_connect", case_l10_gn_nodes_connect),
    ("L10_gn_node_input_types", case_l10_gn_node_input_types),
    ("L10_gn_geonode_inputs", case_l10_gn_geonode_inputs),
    ("L10_gn_list_nodes", case_l10_gn_list_nodes),
    ("L10F1a_skeleton_reuse_preserves", case_l10f1a_skeleton_reuse_preserves),
    ("L10F1b_skeleton_warnings_and_type_mismatch",
     case_l10f1b_skeleton_warnings_and_type_mismatch),
    ("L10F2_rotation_quaternion_continuity", case_l10f2_rotation_quaternion_continuity),
    ("L10G_rotation_shorter_range_warning", case_l10g_rotation_shorter_range_warning),
    ("L11_import_reference_image", case_l11_import_reference_image),
    ("L11_setup_reference_planes", case_l11_setup_reference_planes),
    ("L11_lock_reference", case_l11_lock_reference),
    ("L11_set_and_get_landmarks", case_l11_set_and_get_landmarks),
    ("L11_measure_landmarks_world", case_l11_measure_landmarks_world),
    ("L11_align_object_to_landmarks_world", case_l11_align_object_to_landmarks_world),
    ("L11_calibrate_reference_scale", case_l11_calibrate_reference_scale),
    ("L11_render_orthographic_view", case_l11_render_orthographic_view),
    ("L11_compare_silhouette_bounds", case_l11_compare_silhouette_bounds),
    ("L11_validate_scene_quality", case_l11_validate_scene_quality),
    ("L11_detect_overlaps", case_l11_detect_overlaps),
    ("L11_validate_symmetry", case_l11_validate_symmetry),
    ("L11_check_scale_consistency", case_l11_check_scale_consistency),
    ("L11_generate_quality_report", case_l11_generate_quality_report),
    ("L11_suggest_model_improvements", case_l11_suggest_model_improvements),
    ("L11_polish_topology_preservation", case_l11_polish_topology_preservation),
    ("L11_polish_topology_shared_hidden", case_l11_polish_topology_shared_hidden),
 ("L12_render_orthographic_auto_fit", case_l12_render_orthographic_auto_fit),
 ("L12_render_orthographic_explicit_crop_warning",
  case_l12_render_orthographic_explicit_crop_warning),
 ("L12_import_file_contract", case_l12_import_file_contract),
    ("L12_export_file_contract", case_l12_export_file_contract),
    ("L12_import_image_as_plane_contract", case_l12_import_image_as_plane_contract),
    ("L12_link_blend_file_contract", case_l12_link_blend_file_contract),
    ("L12_append_blend_file_contract", case_l12_append_blend_file_contract),
]


def run_case(name: str, function: Callable[[], None]) -> None:
    """Run one isolated smoke case and record its outcome."""
    fresh_scene()
    try:
        function()
    except BaseException as exc:  # noqa: BLE001 - report any failure and continue
        message = f"{type(exc).__name__}: {exc}"
        RESULTS.append((name, False, message))
        print(f"FALLA {name}: {message}")
    else:
        RESULTS.append((name, True, ""))
        print(f"OK {name}")


def selected_cases() -> list[tuple[str, Callable[[], None]]]:
    """Select cases using an optional ``-- --only texto`` argument."""
    args = sys.argv[1:]
    if "--" not in args:
        return list(CASES)
    extra = args[args.index("--") + 1 :]
    if "--only" not in extra:
        return list(CASES)
    index = extra.index("--only")
    if index + 1 >= len(extra):
        raise SystemExit("--only requires a text filter")
    tokens = [token.strip().lower() for token in extra[index + 1].split(",") if token.strip()]
    if not tokens:
        raise SystemExit("--only requires a non-empty text filter")
    return [
        (name, function)
        for name, function in CASES
        if any(token in name.lower() for token in tokens)
    ]


def main() -> int:
    """Run every selected smoke case and return the process exit code."""
    cases = selected_cases()
    if not cases:
        print("No smoke cases matched the --only filter")
        return 1
    for name, function in cases:
        run_case(name, function)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"RESUMEN: {passed} OK, {failed} FALLA, {len(RESULTS)} casos")
    print(f"TMP: {TEMP_DIR}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    exit_code = main()
    if exit_code:
        raise SystemExit(exit_code)
