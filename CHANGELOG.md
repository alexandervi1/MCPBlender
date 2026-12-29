# Changelog

All notable changes to `blender-ai-mcp` are documented here.

## [1.1.1] - 2026-12-28

### Fixed

- Installation on Python 3.14: updated `pydantic` to `2.12.5` and `typing-extensions`
  to `4.15.0` (with the corresponding `pydantic-core` resolution in `uv.lock`) so
  wheels/installation work on Python 3.14.
- Python compatibility statement: Python 3.10 o posterior; probado con 3.12 y 3.14.

### Changed

- Version metadata, release documentation, and the addon ZIP are updated to 1.1.1.
  The 168 tools and their behavior are unchanged.

## [1.1.0] - 2026-12-28

### Release and distribution

- Prepared the local **1.1.0** release: synchronized version metadata in `pyproject.toml`, `uv.lock`, `server/__init__.py`, `blender_ai_mcp/__init__.py`, and the Blender addon `bl_info` to `1.1.0`.
- The Blender addon is installed from the release asset `ai_mcp_bridge.zip` (not by selecting `blender_addon/__init__.py`). Updating the addon requires restarting Blender.
- Documented server installation from the `v1.1.0` source tag into a virtual environment and MCP configuration using the absolute path to the environment's `blender-ai-mcp` executable, so the server runs from any working directory.
- Synchronized `requirements.txt` with the project dependencies (`imageio` and `Pillow` added).
- Tested only on **Blender 5.3.1**; Blender 3.6 LTS and 4.x are untested.
- The tool reference now covers all **168 tools** with current parameter schemas, and `docs/TOOL_PROGRESS.md` includes a consolidated **Límites conocidos** section.

### Import/export, orthographic views, and references (batches 11–12)

- `import_file` and `export_file` now detect the actual Blender operators available, validate file extensions and options before loading or writing, reject unknown/invalid options and options that override file paths or selection, and report the available formats when a format is unavailable (DXF unsupported; SVG import only when its operator exists).
- `export_file` creates and reports missing output directories, writes through a temporary directory with atomic replacement so an existing file stays intact on failure, requires GLB/GLTF extensions to match the format, and never changes selection, active object, mode, or frame. `selected_only`, `apply_modifiers`, and `triangulate` are wired to real exporter properties and verified by reimporting OBJ, FBX, GLTF, GLB, STL, PLY, ABC, and USD.
- `import_file` reports Blender's real names and selection, places objects only in a marked target collection while preserving parent hierarchy without touching user collections/objects, rolls back failed/corrupt imports, and errors when zero objects are imported (or warns when other data was imported).
- `import_image_as_plane` creates image planes without enabling addons or changing preferences, preserves image aspect ratio, handles PRINCIPLED/SHADELESS/EMISSION shaders and `use_alpha`, avoids user object name conflicts, and reuses marked object/material/image data.
- `link_blend_file` and `append_blend_file` validate all requested names against the library's available names before loading, support `instance_collections`, preserve user collections/objects by using marked targets, keep linked library references versus local append copies, keep unused data across save/reopen (fake-user holders for link, fake user for append), avoid duplicating repeated links, and return actual renamed names when repeated appends create `.001`/`.002` copies.
- `render_orthographic_view`: omitted/null `ortho_scale` now auto-fits all visible evaluated bounds with a 6% margin per side for the view and resolution aspect, returns the used scale and computed `clip_start`/`clip_end`, and projects corners with `world_to_camera_view`. Explicit `ortho_scale` values are respected and produce a warning when the model is cropped. `render=true` uses the render helpers, verifies file/resolution, and restores active camera, resolution, output settings/path, selection, active object, and frame; `render=false` documents persistent changes.
- Reference modeling: landmarks use world coordinates under parents; `set_landmark` validates `target_object`, unhides on `create_empty=true`, and preserves colliding user names; `align_object_to_landmarks` applies world deltas and avoids zero scale; `calibrate_reference_scale` rejects zero distance/empty object lists, reports that landmarks are not moved, and skips repeated identical calibration with a warning.
- Quality validation: omitted/null `checks` now runs every check (including `thin_geometry`) and unknown checks error with the valid list; `detect_overlaps` compares evaluated world bounding boxes (not meshes) with exact limits/truncation; `validate_symmetry` requires equal-length lists and checks all axes/dimensions; `generate_quality_report` respects `objects` in collections; `suggest_model_improvements` runs all checks, labels suggestions as detected issues or general, and responds to `target_quality`; `polish_topology` validates all objects first, preserves transforms, origins, UVs, materials, weights, modifiers, children, shape keys, custom normals, hidden state, and shared-mesh users, respects `remove_loose_edges=false`, configures `keep_sharp`/`auto_smooth_angle`, and returns vertices/faces before and after.

### Animation and Geometry Nodes (batch 10 and corrections)

- `create_character_skeleton` no longer rebuilds an existing marked skeleton on repeat: it preserves user-added/edited bones, pose, constraints, actions, transforms, and linked meshes/weights, returns `bones_created=[]` plus existing bone names, warns about missing standard bones without recreating them, and rejects `HUMANOID`/`ROOT` type changes with a clear error proposing another name.
- `create_rotation_animation` keeps quaternion continuity by flipping signs across hemispheres, keys QUATERNION/AXIS_ANGLE per frame including tilted initial orientations, rejects impossible frame ranges, and preserves old out-of-range rotation keys while warning with their frame numbers when repeated with a shorter range. LINEAR/BEZIER/CONSTANT behavior is documented; Euler behavior is unchanged.
- Animation editing: `insert_keyframe` applies values and validates paths/indices; `delete_keyframe` and `set_interpolation` validate filters and preserve unrelated channels; layered action slots and shared actions are reported; `create_path_animation` uses real curve path duration; `set_fps` validates `fps_base`; `bake_animation` validates options and restores context without accumulating actions; `bind_mesh_to_armature` verifies weights, preserves world position, reuses modifiers, and rolls back failures; `pose_bone` uses documented degrees and reports location/scale; `apply_animation_preset` preserves prior actions/channels and restores the frame with stable repeated bases.
- Geometry Nodes: `add_geometry_nodes_modifier` creates/reuses marked modifiers and groups with safe defaults; `create_node`, `connect_nodes`, `set_node_input`, `set_geonode_input`, and `list_nodes` validate types/sockets/cycles, support Blender 5 modifier inputs, report linked/shared socket or group effects, serialize default values safely, and avoid orphan nodes/data on errors.

### Materials, modeling, scene, rendering, and scripting (batches 1–9)

- Modeling and asset tools: deterministic primitives, curves, pipes, booleans, bevels/modifiers, world-space bounds, snapping, alignment, distribution, component groups, semantic metadata, object search, and validation; curated lowpoly asset pipeline; hard-surface helpers for rounded boxes, tapered cylinders, capsules, panel seams, ring joints, slot cuts, screws, vents, weighted normals, and support loops.
- Material tools: PBR, toon, procedural, decal, edge-wear, outline, material assignment/variations, deterministic node-tree construction with warnings when user nodes are replaced; UV unwrap, packing, scaling, island selection, and layout export.
- Scene and camera tools: world-space transforms, collections, metadata, hidden/visible state, render and unit settings, frame controls, camera creation/properties, camera constraints, and clear/background-aware camera-from-view behavior.
- Lighting and rendering: three-point/studio lighting, HDRI setup, render engine/output controls with restoration, Cycles/EEVEE settings, render passes, studio backdrop/camera DOF, honest renderer-effects support, and animation output. Video containers (MP4/MOV/MKV/AVI) are encoded with Blender FFMPEG and GIFs are composed with Pillow without importing `numpy` or `imageio` in `server/` (avoiding Windows server import blocks).
- Scripting: `execute_python` and `evaluate_expression` use timeout watchdogs, import whitelists/validation, and structured errors; `install_addon` installs from the local filesystem without external dependency downloads.
- Blender addon bridge and MCP server: local newline-delimited JSON bridge on loopback port `9876`, Pydantic-validated 168-tool registry, low-level MCP stdio server with correct published input schemas and structured `ToolNotFound`/`InvalidParams`/execution errors.

### Behavior changes and upgrade notes

- Replace the addon using the new `ai_mcp_bridge.zip` release asset and restart Blender.
- Update MCP configurations to launch the absolute `blender-ai-mcp` executable from the virtual environment with `BLENDER_MCP_HOST=127.0.0.1`.
- `render_orthographic_view` default `ortho_scale` changed from fixed `6.0` to auto-fit (`null`/omitted); explicit scale now warns when cropping.
- Repeated `create_character_skeleton` is additive/non-destructive instead of rebuilding bones, and repeated `create_rotation_animation` with a shorter range warns and keeps old keys.
- Quality validation defaults changed: omitted/null `checks` means all checks; `suggest_model_improvements` runs all checks; `polish_topology` preserves transforms/origin/custom normals and skips topology cleanup for shape keys/custom normals with an explicit report.
- Landmarks and alignment use world coordinates and protect user data; `link_blend_file` and `append_blend_file` are atomic on missing names and distinguish link references from append copies.
- Import/export validation is stricter: options are checked before work, unsupported formats return available-format errors, and GLB/GLTF extensions must match.
- Security reminder: any local program can connect to port `9876` and execute code in Blender; stop the bridge when finished and never expose it to a network.

## [1.0.0]

- Initial project release of the local Blender MCP server and Blender addon bridge, including the base tool registry, object/material/scene/camera/lighting/modifier/animation/rendering/UV/Geometry Nodes/scripting/import-export tool categories, initial setup documentation, example MCP configuration, and MIT license.
