"""Real Blender background smoke tests for the MCP addon handlers."""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bmesh
import bpy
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
    """300 executions near the deadline mix normal completions and timeouts."""
    timeout_seconds = 0.05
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
    target_count = max(1_000, int(probe_count * timeout_seconds / probe_seconds))
    normal = 0
    timed_out = 0
    for index in range(300):
        factor = 0.70 + 0.80 * index / 299
        count = max(100, int(target_count * factor))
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
        elif response.get("success") is False:
            error = response.get("error") or {}
            if error.get("type") != "Timeout":
                raise AssertionError(f"race unexpected error: {response}")
            timed_out += 1
        else:
            raise AssertionError(f"race malformed response: {response}")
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
