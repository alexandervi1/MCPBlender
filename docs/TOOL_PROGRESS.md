# Tool Progress

Estado de las 168 herramientas publicadas por `build_registry()`.

Estados: `pendiente`, `mejorada`, `ya correcta`, `limitada`.

Entorno de verificación de referencia: Windows 11, Blender 5.3.1, Python 3.12,
`PYTHONDONTWRITEBYTECODE=1`, `BLENDER_USER_RESOURCES` temporal.

## Línea base del lote 1

- `pytest -q`: 222 passed
- `tests/blender_smoke.py`: 36 OK / 0 FALLA
- `ruff --select F821 blender_addon server`: 0
- `ruff --statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: 126

| Lote | Herramienta | Módulo | Estado | Casos que la prueban | Notas |
| --- | --- | --- | --- | --- | --- |
| 1 | `execute_python` | `scripting` | mejorada | `S_execute_python_last_expression`, `S_execute_python_allowed_imports`, `S_execute_python_validation`, `S_execute_python_timeout`, `S_execute_python_timeout_catches_exception`, `S_execute_python_preserves_context`, `S_execute_python_object_mode_isolation`, `S_execute_python_timeout_bare_except`, `S_execute_python_timeout_base_exception`, `S_execute_python_timeout_race`, `S_execute_python_timeout_overhead`, `S_execute_python_max_timeout`, `test_execute_python_schema_defaults_and_limits`, `test_execute_python_description_documents_limits`, `test_execute_python_timeout_maximum_110`, `test_scripting_descriptions_document_watchdog_and_object_mode`, `tests/test_ai_feedback.py::test_execute_python_*` | `timeout_seconds` con hilo vigilante y `PyThreadState_SetAsyncExc` (repetición cada 0.05 s, limpieza con lock y puntero nulo, reintento si llega `_ExecutionTimeout`), máximo 110 s (< `server/bridge.py` 120 s sin tocar bridge), `allowed_imports`, `return_last_expression`; el executor pasa a OBJECT antes de ejecutar (ya no está en `_MODE_EXEMPT_TOOLS`); límites: no interrumpe C bloqueante ni `finally: continue`; `S_execute_python_preserves_context` actualizado al nuevo contrato. |
| 1 | `evaluate_expression` | `scripting` | mejorada | `S_evaluate_expression_basic`, `S_evaluate_expression_validation`, `S_evaluate_expression_timeout`, `S_evaluate_expression_preserves_context`, `test_evaluate_expression_schema_defaults_and_limits`, `test_evaluate_expression_description_documents_limits`, `test_scripting_descriptions_document_watchdog_and_object_mode`, `F_systemexit_is_error` | `timeout_seconds` con el mismo hilo vigilante/`PyThreadState_SetAsyncExc` (límite 60 s, no interrumpe C); validación de expresión vacía/límites; sigue en `NO_UNDO_TOOLS` para conservar modo/selección/objeto activo; resultado `repr(value)`. |
| 1 | `install_addon` | `scripting` | mejorada | `S_install_addon_py_and_overwrite`, `S_install_addon_sources_and_errors`, `test_install_addon_schema_defaults_and_limits`, `test_install_addon_description_documents_options` | Corregido parámetro `path` (antes `addon_path`), implementados `enable`, `overwrite` (error `AddonAlreadyInstalled`), `module_name`, `source_type` (`auto`/`py`/`zip`), instalación .py/.zip y errores de ruta/extensión; probado solo con addon mínimo temporal y perfil temporal (Blender 5.3.1). |
| 2 | `create_object` | `objects` | mejorada | `O_create_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Corregido `scale` (se aplica tras el operador); probados los 9 primitivos, defaults, error `UnsupportedPrimitive` y creación con otro objeto en EDIT; descripción con unidades/ejes. |
| 2 | `delete_object` | `objects` | mejorada | `O_delete_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Validación de `name`/`names`/`selected`, lista vacía, duplicados y selección vacía; resuelve todos antes de borrar (sin cambios parciales); probado con otro objeto en EDIT. |
| 2 | `duplicate_object` | `objects` | mejorada | `O_duplicate_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Offset en espacio de mundo, copia de datos, mismas colecciones y soporte de objetos emparentados; probado con otro objeto en EDIT. |
| 2 | `move_object` | `objects` | mejorada | `O_move_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Movimiento absoluto/relativo/offset en espacio de mundo vía `matrix_world`; error claro si se pasan `location` y `offset` a la vez; probado con padre movido/rotado/escalado y malla ajena intacta. |
| 2 | `rotate_object` | `objects` | mejorada | `O_rotate_object`, `test_rotate_object_schema_contracts`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Implementado `mode` euler/quaternion (absoluto y relativo), validación de longitudes y cuaternión no nulo, `rotation_mode`/`rotation_quaternion`, respuesta Euler real convertida; probado con objeto emparentado y malla ajena intacta. |
| 2 | `scale_object` | `objects` | mejorada | `O_scale_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto (absoluto/relativo y emparentado); mejorada la descripción con unidades/ejes y tests de no regresión. |
| 2 | `rename_object` | `objects` | mejorada | `O_rename_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida `new_name` no vacío antes de tocar Blender; probados nombre igual, objeto ajeno intacto y error `ObjectNotFound`. |
| 2 | `list_objects` | `objects` | mejorada | `O_list_objects`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto; consulta en EDIT sin cambiar modo/selección/objeto activo; descripción actualizada. |
| 2 | `get_object_info` | `objects` | mejorada | `O_get_object_info`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto (conteos, modificadores, materiales, dimensiones y contexto en EDIT); descripción actualizada. |
| 2 | `select_object` | `objects` | mejorada | `O_select_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto (selected/active preservando selección ajena y geometría); descripción y defaults documentados. |
| 2 | `join_objects` | `objects` | mejorada | `O_join_objects`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida nombres/duplicados/tipos MESH antes de cambiar selección; restaura selección/activo si Blender falla; probado con `new_name`, no-mesh, faltante y otro objeto en EDIT. |
| 2 | `separate_object` | `objects` | mejorada | `O_separate_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida método y tipo MESH antes de tocar selección; aísla el objeto editado (deselecciona otros), restaura selección en error y modo OBJECT al salir; probados loose_parts/LOOSE, material, selection, inválido y otro objeto en EDIT. |
| 2 | `set_object_visibility` | `objects` | mejorada | `O_set_object_visibility`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida flags booleanos y exige al menos uno; probado viewport/render combinados y malla ajena intacta. |
| 2 | `parent_object` | `objects` | mejorada | `O_parent_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Corregidos ciclos/auto-padre, `keep_transform` true/false, unparent y re-parent con `matrix_parent_inverse` limpio; probado con padre movido/rotado/escalado. |
| 2 | `apply_transform` | `objects` | mejorada | `O_apply_transform`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Aísla la selección al objeto objetivo y restaura selección/activo; valida flags booleanos; probados defaults (solo scale), todos los componentes, objeto emparentado y malla ajena seleccionada intacta. |
| 3 | `enter_edit_mode` | `objects` | pendiente |  |  |
| 3 | `exit_edit_mode` | `objects` | pendiente |  |  |
| 3 | `select_mesh_elements` | `objects` | pendiente |  |  |
| 3 | `extrude` | `objects` | pendiente |  |  |
| 3 | `loop_cut` | `objects` | pendiente |  |  |
| 3 | `bevel` | `objects` | pendiente |  |  |
| 3 | `subdivide` | `objects` | pendiente |  |  |
| 3 | `merge_vertices` | `objects` | pendiente |  |  |
| 3 | `set_vertex_position` | `objects` | pendiente |  |  |
| 3 | `knife_cut` | `objects` | pendiente |  |  |
| 3 | `inset_faces` | `objects` | pendiente |  |  |
| 3 | `bridge_edge_loops` | `objects` | pendiente |  |  |
| 3 | `flip_normals` | `objects` | pendiente |  |  |
| 3 | `recalculate_normals` | `objects` | pendiente |  |  |
| 4 | `create_primitive` | `modeling_core` | pendiente |  |  |
| 4 | `create_curve_path` | `modeling_core` | pendiente |  |  |
| 4 | `create_pipe_along_path` | `modeling_core` | pendiente |  |  |
| 4 | `boolean_operation` | `modeling_core` | pendiente |  |  |
| 4 | `bevel_edges` | `modeling_core` | pendiente |  |  |
| 4 | `set_origin` | `modeling_core` | pendiente |  |  |
| 4 | `get_bounding_box` | `modeling_core` | pendiente |  |  |
| 4 | `snap_to_ground` | `modeling_core` | pendiente |  |  |
| 4 | `align_objects` | `modeling_core` | pendiente |  |  |
| 4 | `distribute_objects` | `modeling_core` | pendiente |  |  |
| 4 | `duplicate_along_axis` | `modeling_core` | pendiente |  |  |
| 4 | `create_component_group` | `modeling_core` | pendiente |  |  |
| 4 | `set_object_metadata` | `modeling_core` | pendiente |  |  |
| 4 | `find_objects` | `modeling_core` | pendiente |  |  |
| 4 | `validate_model` | `modeling_core` | pendiente |  |  |
| 4 | `setup_subdivision_modeling` | `modeling_core` | pendiente |  |  |
| 4 | `remesh_for_sculpting` | `modeling_core` | pendiente |  |  |
| 4 | `create_lowpoly_asset` | `asset_pipeline` | pendiente |  |  |
| 5 | `create_rounded_box` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `create_tapered_cylinder` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `create_capsule_segment` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `create_panel_seam` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `create_ring_joint` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `create_slot_cut` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `add_screw_array` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `add_vent_grille` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `apply_weighted_normals` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `add_support_loops` | `hard_surface_modeling` | pendiente |  |  |
| 5 | `add_modifier` | `modifiers` | pendiente |  |  |
| 5 | `set_modifier_property` | `modifiers` | pendiente |  |  |
| 5 | `apply_modifier` | `modifiers` | pendiente |  |  |
| 5 | `remove_modifier` | `modifiers` | pendiente |  |  |
| 5 | `list_modifiers` | `modifiers` | pendiente |  |  |
| 5 | `reorder_modifier` | `modifiers` | pendiente |  |  |
| 5 | `apply_displacement_map` | `modifiers` | pendiente |  |  |
| 6 | `create_material` | `materials` | pendiente |  |  |
| 6 | `assign_material` | `materials` | pendiente |  |  |
| 6 | `list_materials` | `materials` | pendiente |  |  |
| 6 | `delete_material` | `materials` | pendiente |  |  |
| 6 | `set_material_color` | `materials` | pendiente |  |  |
| 6 | `set_material_property` | `materials` | pendiente |  |  |
| 6 | `create_emission_material` | `materials` | pendiente |  |  |
| 6 | `create_glass_material` | `materials` | pendiente |  |  |
| 6 | `add_texture` | `materials` | pendiente |  |  |
| 6 | `setup_pbr_material` | `materials` | pendiente |  |  |
| 6 | `setup_advanced_pbr_material` | `materials` | pendiente |  |  |
| 6 | `enable_nodes` | `materials` | pendiente |  |  |
| 6 | `get_material_info` | `materials` | pendiente |  |  |
| 7 | `create_pbr_material` | `material_pro` | pendiente |  |  |
| 7 | `create_toon_material` | `material_pro` | pendiente |  |  |
| 7 | `create_procedural_material` | `material_pro` | pendiente |  |  |
| 7 | `add_edge_wear` | `material_pro` | pendiente |  |  |
| 7 | `assign_material_by_name` | `material_pro` | pendiente |  |  |
| 7 | `create_decal` | `material_pro` | pendiente |  |  |
| 7 | `add_outline_modifier` | `material_pro` | pendiente |  |  |
| 7 | `apply_material_variation` | `material_pro` | pendiente |  |  |
| 7 | `unwrap_uv` | `uv` | pendiente |  |  |
| 7 | `pack_uvs` | `uv` | pendiente |  |  |
| 7 | `scale_uvs` | `uv` | pendiente |  |  |
| 7 | `select_uv_island` | `uv` | pendiente |  |  |
| 7 | `export_uv_layout` | `uv` | pendiente |  |  |
| 8 | `get_scene_info` | `scene` | pendiente |  |  |
| 8 | `set_scene_property` | `scene` | pendiente |  |  |
| 8 | `set_unit_system` | `scene` | pendiente |  |  |
| 8 | `set_frame` | `scene` | pendiente |  |  |
| 8 | `set_frame_range` | `scene` | pendiente |  |  |
| 8 | `clear_scene` | `scene` | pendiente |  |  |
| 8 | `list_collections` | `scene` | pendiente |  |  |
| 8 | `create_collection` | `scene` | pendiente |  |  |
| 8 | `move_to_collection` | `scene` | pendiente |  |  |
| 8 | `set_world_color` | `scene` | pendiente |  |  |
| 8 | `create_camera` | `camera` | pendiente |  |  |
| 8 | `set_active_camera` | `camera` | pendiente |  |  |
| 8 | `set_camera_property` | `camera` | pendiente |  |  |
| 8 | `point_camera_at` | `camera` | pendiente |  |  |
| 8 | `camera_from_view` | `camera` | pendiente |  |  |
| 8 | `add_camera_constraint` | `camera` | pendiente |  |  |
| 9 | `create_light` | `lighting` | pendiente |  |  |
| 9 | `set_light_property` | `lighting` | pendiente |  |  |
| 9 | `delete_light` | `lighting` | pendiente |  |  |
| 9 | `list_lights` | `lighting` | pendiente |  |  |
| 9 | `create_three_point_lighting` | `lighting` | pendiente |  |  |
| 9 | `create_hdri_lighting` | `lighting` | pendiente |  |  |
| 9 | `setup_studio_backdrop_and_lighting` | `lighting` | pendiente |  |  |
| 9 | `set_render_engine` | `rendering` | pendiente |  |  |
| 9 | `set_render_resolution` | `rendering` | pendiente |  |  |
| 9 | `set_render_output` | `rendering` | pendiente |  |  |
| 9 | `set_cycles_samples` | `rendering` | pendiente |  |  |
| 9 | `set_eevee_settings` | `rendering` | pendiente |  |  |
| 9 | `render_image` | `rendering` | pendiente |  |  |
| 9 | `render_animation` | `rendering` | pendiente |  |  |
| 9 | `set_render_camera` | `rendering` | pendiente |  |  |
| 9 | `add_render_pass` | `rendering` | pendiente |  |  |
| 9 | `set_color_management` | `rendering` | pendiente |  |  |
| 9 | `set_renderer_effects` | `rendering` | pendiente |  |  |
| 9 | `render_viewport_to_base64` | `rendering` | pendiente |  |  |
| 10 | `insert_keyframe` | `animation` | pendiente |  |  |
| 10 | `delete_keyframe` | `animation` | pendiente |  |  |
| 10 | `set_interpolation` | `animation` | pendiente |  |  |
| 10 | `list_keyframes` | `animation` | pendiente |  |  |
| 10 | `create_rotation_animation` | `animation` | pendiente |  |  |
| 10 | `create_path_animation` | `animation` | pendiente |  |  |
| 10 | `set_fps` | `animation` | pendiente |  |  |
| 10 | `bake_animation` | `animation` | pendiente |  |  |
| 10 | `create_character_skeleton` | `animation` | pendiente |  |  |
| 10 | `bind_mesh_to_armature` | `animation` | pendiente |  |  |
| 10 | `pose_bone` | `animation` | pendiente |  |  |
| 10 | `apply_animation_preset` | `animation` | pendiente |  |  |
| 10 | `add_geometry_nodes_modifier` | `geometry_nodes` | pendiente |  |  |
| 10 | `create_node` | `geometry_nodes` | pendiente |  |  |
| 10 | `connect_nodes` | `geometry_nodes` | pendiente |  |  |
| 10 | `set_node_input` | `geometry_nodes` | pendiente |  |  |
| 10 | `set_geonode_input` | `geometry_nodes` | pendiente |  |  |
| 10 | `list_nodes` | `geometry_nodes` | pendiente |  |  |
| 11 | `import_reference_image` | `reference_modeling` | pendiente |  |  |
| 11 | `setup_reference_planes` | `reference_modeling` | pendiente |  |  |
| 11 | `lock_reference` | `reference_modeling` | pendiente |  |  |
| 11 | `set_landmark` | `reference_modeling` | pendiente |  |  |
| 11 | `get_landmarks` | `reference_modeling` | pendiente |  |  |
| 11 | `measure_between_landmarks` | `reference_modeling` | pendiente |  |  |
| 11 | `align_object_to_landmarks` | `reference_modeling` | pendiente |  |  |
| 11 | `calibrate_reference_scale` | `reference_modeling` | pendiente |  |  |
| 11 | `render_orthographic_view` | `reference_modeling` | pendiente |  |  |
| 11 | `compare_silhouette_bounds` | `reference_modeling` | pendiente |  |  |
| 11 | `validate_scene_quality` | `quality_validation` | pendiente |  |  |
| 11 | `detect_overlaps` | `quality_validation` | pendiente |  |  |
| 11 | `validate_symmetry` | `quality_validation` | pendiente |  |  |
| 11 | `check_scale_consistency` | `quality_validation` | pendiente |  |  |
| 11 | `generate_quality_report` | `quality_validation` | pendiente |  |  |
| 11 | `suggest_model_improvements` | `quality_validation` | pendiente |  |  |
| 11 | `polish_topology` | `quality_validation` | pendiente |  |  |
| 12 | `import_file` | `io` | pendiente |  |  |
| 12 | `export_file` | `io` | pendiente |  |  |
| 12 | `import_image_as_plane` | `io` | pendiente |  |  |
| 12 | `link_blend_file` | `io` | pendiente |  |  |
| 12 | `append_blend_file` | `io` | pendiente |  |  |

## Lote 1 finalizado

- Herramientas del lote: `execute_python`, `evaluate_expression`, `install_addon` (3/3).
- Estado: las 3 marcadas `mejorada`; el resto del inventario sigue `pendiente` (165).
- `tests/blender_smoke.py`: 54 de 54 OK en Blender 5.3.1 (`--background --factory-startup`).
- `pytest -q`: 230 passed.
- Ruff tests nuevos (`tests/blender_smoke.py`, `tests/test_addon_modes.py`, `tests/test_scripting_schemas.py`): limpio.
- Ruff `--select F821 blender_addon server`: 0.
- Ruff `--statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: 125 (no sube respecto a 126).
- `build_registry(strict=True)`: 168 herramientas publicadas.
- Compatibilidad: probado solo en Blender 5.3.1; se mantuvieron APIs con fallback para 3.6+ pero no se ejecutó en 3.6.
- Límite conocido: `timeout_seconds` usa un hilo vigilante con `PyThreadState_SetAsyncExc`; no interrumpe una llamada C bloqueante (render, etc.) y un bucle `while True` con `finally: continue` puede seguir sin cortarse. El máximo de `execute_python` es 110 s (margen bajo `DEFAULT_TIMEOUT` 120 s de `server/bridge.py`, no modificado).
- `S_execute_python_preserves_context` es el único test existente modificado: antes exigía conservar EDIT; ahora valida el contrato nuevo (arranque en OBJECT y malla intacta).

## Lote 2 finalizado

- Herramientas del lote: las 15 de `objects` (creación, transformación, selección y consulta).
- Estado: las 15 marcadas `mejorada`; las 3 de scripting siguen `mejorada` y las 150 restantes `pendiente`.
- Correcciones funcionales: `create_object` aplica `scale` tras el operador; `delete_object` valida modo de objetivo y selección vacía; `duplicate_object` aplica offset en espacio mundo, conserva colecciones y datos independientes; `move_object` usa espacio mundo (absoluto/relativo/offset) y rechaza location+offset; `rotate_object` implementa euler/quaternion (absoluto/relativo) y valida longitudes/esquema; `rename_object` rechaza nombres vacíos; `join_objects` valida antes de tocar selección, exige mallas y restaura selección si falla; `separate_object` valida método/malla, aísla la selección y restaura en error; `set_object_visibility` exige viewport o render y valida booleanos; `parent_object` valida ciclos y aplica `keep_transform` true/false/unparent limpiando `matrix_parent_inverse`; `apply_transform` aísla el objetivo y restaura selección/activo. `list_objects`, `get_object_info`, `select_object` y `scale_object` ya cumplían funcionalmente; se completaron sus descripciones. `get_object_info`/`list_objects` conservan modo/selección/activo en consultas.
- Mensajes Timeout de `execute_python`/`evaluate_expression` actualizados: mencionan el hilo vigilante, no «Python tracing».
- `tests/blender_smoke.py`: 70 de 70 OK en Blender 5.3.1 (`--background --factory-startup`, límite externo 60 s).
- `pytest -q`: 234 passed (`tests/test_object_contracts.py` nuevo con 4 tests de esquema/descripción; total +4 respecto a 230).
- Ruff tests nuevos/modificados (`tests/blender_smoke.py`, `tests/test_addon_modes.py`, `tests/test_scripting_schemas.py`, `tests/test_object_contracts.py`): limpio.
- Ruff `--select F821 blender_addon server`: 0.
- Ruff `--statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: 123 (baja de 125).
- `build_registry(strict=True)`: 168 herramientas publicadas.
- Compatibilidad: probado solo en Blender 5.3.1; se mantuvieron APIs estándar compatibles con 3.6+ (`mathutils.Quaternion`, `matrix_parent_inverse`, operadores de objetos), pero no se ejecutó en 3.6.
