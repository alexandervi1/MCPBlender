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
| 2 | `rotate_object` | `objects` | mejorada | `O_rotate_object`, `O_rotate_all_modes`, `test_rotate_object_schema_contracts`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Implementado `mode` euler XYZ/quaternion (absoluto y relativo) partiendo de la orientación real (`matrix_basis`) en XYZ, ZYX, QUATERNION y AXIS_ANGLE; `_object_summary` devuelve rotación real también en AXIS_ANGLE; validación de longitudes/cuaternión no nulo. |
| 2 | `scale_object` | `objects` | mejorada | `O_scale_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto (absoluto/relativo y emparentado); mejorada la descripción con unidades/ejes y tests de no regresión. |
| 2 | `rename_object` | `objects` | mejorada | `O_rename_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida `new_name` no vacío antes de tocar Blender; probados nombre igual, objeto ajeno intacto y error `ObjectNotFound`. |
| 2 | `list_objects` | `objects` | mejorada | `O_list_objects`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto; consulta en EDIT sin cambiar modo/selección/objeto activo; descripción actualizada. |
| 2 | `get_object_info` | `objects` | mejorada | `O_get_object_info`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto (conteos, modificadores, materiales, dimensiones y contexto en EDIT); descripción actualizada. |
| 2 | `select_object` | `objects` | mejorada | `O_select_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Funcional ya correcto (selected/active preservando selección ajena y geometría); descripción y defaults documentados. |
| 2 | `join_objects` | `objects` | mejorada | `O_join_objects`, `O_hidden_and_separation_errors`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida nombres/duplicados/tipos MESH y objetos ocultos (`ObjectHidden`, indica cómo mostrarlos sin cambiar visibilidad) antes de cambiar selección; restaura selección/activo si Blender falla; probado con `new_name`, no-mesh, faltante y otro objeto en EDIT. |
| 2 | `separate_object` | `objects` | mejorada | `O_separate_object`, `O_hidden_and_separation_errors`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida método, tipo MESH y ocultos; detecta `NothingToSeparate` (loose/material/selección vacía) con mensaje y alternativa, no solo CANCELLED; aisla objeto editado y restaura selección/modo; probados loose_parts/LOOSE, material, selection, inválido y otro objeto en EDIT. |
| 2 | `set_object_visibility` | `objects` | mejorada | `O_set_object_visibility`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Valida flags booleanos y exige al menos uno; probado viewport/render combinados y malla ajena intacta. |
| 2 | `parent_object` | `objects` | mejorada | `O_parent_object`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Corregidos ciclos/auto-padre, `keep_transform` true/false, unparent y re-parent con `matrix_parent_inverse` limpio; probado con padre movido/rotado/escalado. |
| 2 | `apply_transform` | `objects` | mejorada | `O_apply_transform`, `O_hidden_and_separation_errors`, `test_lote2_schema_defaults_and_validation`, `test_lote2_tool_descriptions_document_usage_units_and_axes` | Aísla la selección al objetivo y restaura selección/activo; valida flags booleanos, objetos ocultos (`ObjectHidden`) y malla compartida (`SharedMesh`, sugiere `duplicate_object`) sin cambios; probados defaults (scale), todos los componentes, emparentado y malla ajena intacta. |
| 3 | `enter_edit_mode` | `objects` | mejorada | `M_enter_edit_mode`, `A_mode_restore_and_keep_edit`, `A_mode_other_object_editing`, `test_lote3_*` | Valida malla/no oculto/no vacía/objeto activo; al cambiar de objetivo sale del EDIT anterior, deselecciona otros y entra solo en el objetivo; probado OBJECT, EDIT, cambio de objetivo y errores sin cambios. |
| 3 | `exit_edit_mode` | `objects` | mejorada | `M_exit_edit_mode`, `A_mode_restore_and_keep_edit`, `test_lote3_*` | Sale a OBJECT conservando geometría; seguro en OBJECT y en escena vacía; respuesta con modo real. |
| 3 | `select_mesh_elements` | `objects` | mejorada | `M_select_mesh_elements`, `M_select_optional_element_type`, `E_mesh_select_and_extrude`, `test_lote3_*` | Valida `element_type`/`mode`/`indices` directos; `element_type` ahora es opcional con mode all/none y obligatorio con indices/invert (A2); all/none e invert por tipo (faces/edges/verts), índices por elemento, conteos reales en respuesta; conserva modo/selección ajena y restaura modo en error. |
| 3 | `extrude` | `objects` | mejorada | `M_extrude`, `E_mesh_select_and_extrude`, `test_lote3_*` | Exige selección no vacía; eje normalizado y distancia por defecto (+Z, 1 m); vector local convertido a mundo para que la distancia sea local con objetos movidos/rotados/escalados; valida eje cero; respuesta con vector local/mundo y conteos reales. |
| 3 | `loop_cut` | `objects` | mejorada | `M_loop_cut`, `E_loop_cut`, `C_loop_cut_slide`, `A_mode_failure_restores_object`, `test_lote3_*` | Valida `edge_index`/`cuts`/`slide` (-1..1), ring por bmesh, `use_grid_fill`; probados cuts=1/2, slide, índice fuera de rango, error restaura modo, objeto transformado local y otro en EDIT; respuesta con conteos reales. |
| 3 | `bevel` | `objects` | mejorada | `M_bevel`, `test_lote3_*` | Valida width>0/segments>=1/affect edges|vertices; exige selección de edges o vertices según affect; probados width, segments, affect vertices, defaults, errores y objetos movidos/otro en EDIT; sin cambios a medias. |
| 3 | `subdivide` | `objects` | mejorada | `M_subdivide`, `A_mode_restore_and_keep_edit`, `A_mode_other_object_editing`, `test_lote3_*` | Valida cuts>=1; exige selección; probados cuts=1/2, selección vacía, error sin cambios, objeto ya en EDIT conserva EDIT y otro en EDIT intacto; respuesta con conteos reales. |
| 3 | `merge_vertices` | `objects` | mejorada | `M_merge_vertices`, `test_lote3_*` | Valida method/`distance` (obligatoria no negativa solo en by_distance, prohibida en center); probados by_distance, CENTER, selección vacía, errores sin cambios y modos OBJECT/EDIT/otro en EDIT. |
| 3 | `set_vertex_position` | `objects` | mejorada | `M_set_vertex_position`, `test_lote3_*` | Valida index/posición (longitud y números finitos) y rango; mueve solo el vértice local indicado (no requiere selección); probados objeto transformado (coordenadas locales), errores, malla vacía/oculta/no-malla y modos. |
| 3 | `knife_cut` | `objects` | limitada | `M_knife_cut`, `E_knife_cut_unsupported`, `test_lote3_*` | No se implementó `bmesh.ops.bisect_plane` porque `points` es una lista de puntos sin normal de plano; devuelve `UnsupportedOperation` claro con alternativa (`loop_cut`, `subdivide`, `inset_faces` o `execute_python` con `bmesh.ops.bisect_plane(plane_co, plane_no)`), documenta espacio local y valida objetivo/oculto/malla vacía/no-malla antes de responder. |
| 3 | `inset_faces` | `objects` | mejorada | `M_inset_faces`, `test_lote3_*` | Valida thickness>0/depth numérico; exige selección de caras; probados thickness/depth observables (desplazamiento local), defaults, selección vacía, errores y modos OBJECT/EDIT/otro en EDIT. |
| 3 | `bridge_edge_loops` | `objects` | mejorada | `M_bridge_edge_loops`, `E_bridge_edge_loops`, `test_lote3_*` | Valida listas (≥2, no duplicadas, rango local), crea caras y detecta `NothingToBridge` si no hay caras nuevas; probados loops válidos, duplicado, single-edge, objeto transformado, ya en EDIT y otro en EDIT. |
| 3 | `flip_normals` | `objects` | mejorada | `M_flip_normals`, `test_lote3_*` | Exige selección de caras; voltea solo normales seleccionadas y deja caras ajenas intactas; probados normal invertida, selección vacía, errores y modos OBJECT/EDIT/otro en EDIT. |
| 3 | `recalculate_normals` | `objects` | mejorada | `M_recalculate_normals`, `test_lote3_*` | Valida `outside` booleano, exige selección de caras y recalcula normales hacia fuera (default true) o dentro (false) desde malla inconsistente; probados errores y modos OBJECT/EDIT/otro en EDIT. |
| 4 | `create_primitive` | `modeling_core` | mejorada | `MC_create_primitive`, `test_lote4_*` | Valida type/location/rotation/size/radius/depth/segments/bevel/metadata; crea las 16 primitivas, cápsula como una sola malla, respeta orientación/centro local y añade bevel/weighted-normal editables; probados defaults, todas las primitivas, errores sin objetos nuevos y otro objeto en EDIT. |
| 4 | `create_curve_path` | `modeling_core` | mejorada | `MC_create_curve_path`, `test_lote4_*` | Valida name/points (≥2), bevel_depth≥0, cyclic/metadata; crea curva POLY editable con puntos globales, radio real y metadata; probados defaults, errores directos sin objetos y otro en EDIT. |
| 4 | `create_pipe_along_path` | `modeling_core` | mejorada | `MC_create_pipe_along_path`, `test_lote4_*` | Valida radius/points/fill_caps/material antes de crear; asigna material y fill caps reales; material inexistente ya no deja objeto huérfano; probados defaults, errores y otro en EDIT. |
| 4 | `boolean_operation` | `modeling_core` | mejorada | `MC_boolean_operation`, `test_lote4_*` | UNION/DIFFERENCE/INTERSECT reales; apply=false deja modificador editable y conserva cutter; apply=true responde `cutter_removed`, aplica y elimina cutter si keep_cutter=false; resultado vacío restaura malla y lanza `EmptyBooleanResult`; valida mallas ocultas/compartidas, target≠cutter, tipo y operación; tercer objeto intacto. |
| 4 | `bevel_edges` | `modeling_core` | mejorada | `MC_bevel_edges`, `test_lote4_*` | Crea Bevel+WeightedNormal; angle_limit en radianes (None=sin límite), affect edges/vertices, segments/width reales; apply=false deja modificador editable y apply=true aplica con rollback; errores sin cambios y otra malla intacta. |
| 4 | `set_origin` | `modeling_core` | mejorada | `MC_set_origin`, `test_lote4_*` | GEOMETRY/CENTER_OF_MASS/CURSOR/WORLD_ORIGIN; conserva geometría visible global, restaura cursor, aísla selección/objeto activo y soporta emparentados; valida modo/location, oculto, malla vacía, tipo y malla compartida (`SharedMesh`). |
| 4 | `get_bounding_box` | `modeling_core` | mejorada | `MC_get_bounding_box`, `C_bounding_box_include_children`, `test_lote4_*` | Límites mundiales reales con include_children, combinación y deduplicación; consulta no cambia modo/selección/objeto activo; rechaza listas vacías y nombres inválidos sin cambios. |
| 4 | `snap_to_ground` | `modeling_core` | mejorada | `MC_snap_to_ground`, `test_lote4_*` | Usa límites/origen mundiales y matriz global (también emparentados), respeta ground_z/use_origin, conserva rotación/escala y objetos ajenos; valida listas vacías/duplicadas/números antes de mover. |
| 4 | `align_objects` | `modeling_core` | mejorada | `MC_align_objects`, `test_lote4_*` | MIN/CENTER/MAX/ORIGIN sobre límites mundiales y target global; defaults Z/MIN/first object, soporta movidos/rotados/escalados/emparentados; valida listas/axis/mode/target y ausencia de cambios parciales. |
| 4 | `distribute_objects` | `modeling_core` | mejorada | `MC_distribute_objects`, `test_lote4_*` | Modo spacing usa huecos entre límites mundiales con start opcional; modo range distribuye orígenes entre start/end; conserva rotación/escala y soporta emparentados; rechaza spacing+end, listas cortas, valores inválidos y no mueve si falta un objeto. |
| 4 | `duplicate_along_axis` | `modeling_core` | mejorada | `MC_duplicate_along_axis`, `test_lote4_*` | Offset en espacio mundo, mismas colecciones/parentesco que fuente, linked true comparte datos y false copia; nombres reales devueltos; valida count/offset/prefix/linked sin objetos sobrantes. |
| 4 | `create_component_group` | `modeling_core` | mejorada | `MC_create_component_group`, `test_lote4_*` | Crea EMPTY en solo la colección indicada, conserva transform mundial de hijos emparentados, asigna metadata; resuelve todos los hijos antes de crear (sin cambios parciales) y valida children/collection/metadata. |
| 4 | `set_object_metadata` | `modeling_core` | mejorada | `MC_set_object_metadata`, `test_lote4_*` | Merge real y merge=false limpia claves escalares previas del namespace; namespace personalizado y metadata JSON real; resuelve todos los objetos antes de escribir (sin cambios parciales); valida lista/metadata/namespace/merge. |
| 4 | `find_objects` | `modeling_core` | mejorada | `MC_find_objects`, `test_lote4_*` | Filtros name_contains, object_type (case-insensitive), material_name, metadata y within_bounds por centro global; limit real; consulta read-only conserva modo/selección/activo; valida filtros/bounds/limit sin cambios. |
| 4 | `validate_model` | `modeling_core` | mejorada | `MC_validate_model`, `test_lote4_*` | Detecta overlaps reales (sin falso positivo en caras tocándose), floating respecto a ground_z/tolerance y missing material (slots vacíos incluidos); flags desactivables; añadido a `NO_UNDO_TOOLS` para conservar modo/selección; valida objects vacío/tolerancia/objeto inexistente. |
| 4 | `setup_subdivision_modeling` | `modeling_core` | mejorada | `MC_setup_subdivision`, `test_lote4_*` | Crea Subdivision Surface editable (no aplicado) con levels/render_levels; crea pliegues reales por angle_limit (grados) y crease_weight en aristas afiladas/borde; conserva transform/geometría, valida oculto/malla vacía/compartida y parámetros. |
| 4 | `remesh_for_sculpting` | `modeling_core` | mejorada | `MC_remesh_for_sculpting`, `test_lote4_*` | VOXEL y QUADRIFLOW destructivos (sin modificador): voxel_size real, target_faces/use_symmetry/preserve_sharp con propiedades `use_preserve_sharp` de Blender 5.3; conserva transform, valida tipo/oculto/vacío/compartido y parámetros; respuesta applied/editable/destructive y conteos reales. |
| 4 | `create_lowpoly_asset` | `asset_pipeline` | mejorada | `MC_create_lowpoly_asset`, `test_lote4_*` | cargo_ship e industrial_cargo_ship diferenciados (gantry industrial), container_rows/tiers producen conteos distintos, include_crane/metadata/collection/scale/replace_existing reales; valida todos los parámetros antes de crear; objetos/materiales/parent/calidad reales y metadata coherente. |
| 5 | `create_rounded_box` | `hard_surface_modeling` | mejorada | `HS_create_rounded_box`, `test_lote5_*` | Valida material antes de crear, opera sobre el objeto realmente creado aunque el nombre colisione, aplica `bevel`/`segments` al modificador Bevel y conserva Weighted Normal, material y metadata; probados tamaño/ubicación globales y errores sin objetos. |
| 5 | `create_tapered_cylinder` | `hard_surface_modeling` | mejorada | `HS_create_tapered_cylinder`, `test_lote5_*` | Valida radios/depth/vertices/bevel y material antes de crear; probados cono (radius_top=0), cambio de vértices, bevel editable, dimensiones globales y errores sin huérfanos. |
| 5 | `create_capsule_segment` | `hard_surface_modeling` | mejorada | `HS_create_capsule_segment`, `B_missing_helpers_capsule_panel_ring`, `test_lote5_*` | Conserva las 3 partes Body/Cap_A/Cap_B, valida radio/longitud/axis y material antes de crear; probadas posiciones por eje X/Z, extensión total, material y errores sin partes. |
| 5 | `create_panel_seam` | `hard_surface_modeling` | mejorada | `HS_create_panel_seam`, `B_parent_panel_seam_world`, `B_missing_helpers_capsule_panel_ring`, `test_lote5_*` | `seam_width` ya no se ignora: ajusta el grosor local Y (efectivo `size.y + seam_width - 0.02`); valida target/material/size/width antes de crear, conserva posición mundial bajo padre y 8 vértices. |
| 5 | `create_ring_joint` | `hard_surface_modeling` | mejorada | `HS_create_ring_joint`, `B_missing_helpers_capsule_panel_ring`, `test_lote5_*` | Valida radios/ubicación/orientación y material antes de crear; probados geometría de toro, orientación, material, role/bounds reales y errores sin objeto. |
| 5 | `create_slot_cut` | `hard_surface_modeling` | mejorada | `HS_create_slot_cut`, `B_missing_helpers_slot_screw_vent`, `test_lote5_*` | Aplica Boolean DIFFERENCE real (probado por volumen y vértices), `keep_cutter`/`apply` y eliminación del cortador; valida target/oculto/malla compartida/tamaño antes de crear el cutter, sin huérfanos. |
| 5 | `add_screw_array` | `hard_surface_modeling` | mejorada | `HS_add_screw_array`, `B_missing_helpers_slot_screw_vent`, `test_lote5_*` | Valida todos los puntos/radio/depth/material antes de crear; probadas posiciones mundiales de cabezas/ranuras, número, tamaños, material y errores sin creación parcial. |
| 5 | `add_vent_grille` | `hard_surface_modeling` | mejorada | `HS_add_vent_grille`, `B_missing_helpers_slot_screw_vent`, `test_lote5_*` | Valida nombre/ubicación/slat_count/slat_size/spacing/axis/material antes de crear; probadas posiciones por eje X/Y, cantidad, separación, tamaño, material y errores sin parciales. |
| 5 | `apply_weighted_normals` | `hard_surface_modeling` | mejorada | `HS_apply_weighted_normals`, `test_lote5_*` | Resuelve y valida todos los objetos antes de añadir modificadores, con `keep_sharp` y `weight` reales; soporta malla compartida por objeto y rechaza listas vacías/objetos no malla sin parciales. |
| 5 | `add_support_loops` | `hard_surface_modeling` | mejorada | `HS_add_support_loops`, `test_lote5_*` | Delega en `bevel_edges` con validación de `width` y `segments` (1..8); apply=false añade Bevel+Weighted Normal editables, apply=true aplica el bevel y conserva la malla resultante; probados oculto/compartida/errores. |
| 5 | `add_modifier` | `modifiers` | mejorada | `MD_add_modifier`, `test_lote5_*` | Tipos válidos de Blender validados con lista de opciones; probados 16 tipos comunes, props iniciales y errores con rollback; tipos/props inválidos indican opciones válidas; inicializa raíz SKIN para evitar evaluación lenta. |
| 5 | `set_modifier_property` | `modifiers` | mejorada | `MD_set_modifier_property`, `test_lote5_*` | Valida propiedad escribible, tipo/enum/rango/longitud de array con mensajes de opciones válidas y rollback; probados float/int/bool/enum/array y 16 tipos de modificador sin cambios parciales. |
| 5 | `apply_modifier` | `modifiers` | mejorada | `MD_apply_modifier`, `test_lote5_*` | Compara geometría antes/después y devuelve conteos/bounds; `as_shapekey` y `keep_modifier` implementados; aplicar en índice no primero devuelve warning; probados shared/hidden/no-mesh/shapekey no deformante y errores. |
| 5 | `remove_modifier` | `modifiers` | mejorada | `MD_remove_modifier`, `test_lote5_*` | Elimina un modificador concreto conservando geometría y los demás; respuesta con tipo eliminado y restantes; valida objeto/malla/modificador inexistente sin cambios. |
| 5 | `list_modifiers` | `modifiers` | mejorada | `MD_list_modifiers`, `test_lote5_*` | `include_properties` ya no se ignora: true devuelve propiedades públicas serializables, false las omite; orden, tipo y read-only (preserva modo/selección/activo); probados lista vacía/no-malla/inexistente. |
| 5 | `reorder_modifier` | `modifiers` | mejorada | `MD_reorder_modifier`, `test_lote5_*` | Soporta UP/DOWN/TOP/BOTTOM/INDEX con primero/último y valida índice fuera de rango con rango válido; esquema exige index solo para INDEX; respuesta con old_index/index/order; probados hidden/no-malla/inexistentes. |
| 5 | `apply_displacement_map` | `modifiers` | mejorada | `MD_apply_displacement_map`, `test_lote5_*` | Probados los 7 tipos procedurales cambiando textura real; añadido modo IMAGE con `image_path`/`uv_map`/`texture_type=IMAGE`: archivo inexistente (`FileNotFound`), malla sin UV (`MissingUV`), UV inexistente y error sin textura/modificador; modifier Displace editable sin hornear. |
| 6 | `create_material` | `materials` | mejorada | `L6_create_material`, `test_lote6_*` | Reutiliza material sin duplicar; colores #RGB/#RGBA/#RRGGBB/#RRGGBBAA (sRGB convertido a lineal RGB, alpha sin convertir) o RGB/RGBA lineal en 0..1; valida rangos/enum; `use_nodes=false` se rechaza claro en 5.3; rellena Principled/Alpha/Base Color/Metallic/Roughness/Specular y reporta usuarios. |
| 6 | `assign_material` | `materials` | mejorada | `L6_assign_material`, `F_assign_material_faces`, `test_lote6_*` | Asigna a ranura existente/nueva, caras completas o `face_indices`; valida vacío/negativo/fuera de rango y tipo; informa slot, caras, ranuras y si la malla es compartida con affected_objects/warning. |
| 6 | `list_materials` | `materials` | mejorada | `L6_list_materials`, `test_lote6_*` | `include_unused` filtra users==0; `include_nodes` añade nombres/nodo_count y enlaces; consulta read-only conserva modo/selección/objeto activo. |
| 6 | `delete_material` | `materials` | mejorada | `L6_delete_material`, `test_lote6_*` | Material en uso se elimina avisando `used_by` y `warning`, sin borrar objetos/mallas/matrices; material inexistente MaterialNotFound; no borra materiales ajenos. |
| 6 | `set_material_color` | `materials` | mejorada | `L6_set_material_color`, `test_lote6_*` | Formatos hex (sRGB→lineal RGB) / RGB/RGBA lineal y alpha sin conversión; actualiza diffuse_color/Base Color/Alpha; avisa affected_objects para compartidos; `duplicate_if_shared` requiere object_name, crea/reutiliza `_Unique` sin duplicar en llamadas repetidas; maneja material sin Principled. |
| 6 | `set_material_property` | `materials` | mejorada | `L6_set_material_property`, `test_lote6_*` | Valida inputs Principled (color/rango/tipo/enum), propiedades de nodo y fallback a propiedad de material; devuelve old_value/value y usuarios; errores claros sin mutar `use_nodes` ni nodos. |
| 6 | `create_emission_material` | `materials` | mejorada | `L6_create_emission_material`, `C_material_parameters`, `test_lote6_*` | Configura Principled 5.3 Emission Color/Emission Strength conectado a Output y conserva nodo Emission compatible; colores/strength validados; repetir actualiza sin acumular nodos/materiales. |
| 6 | `create_glass_material` | `materials` | mejorada | `L6_create_glass_material`, `test_lote6_*` | Configura Principled 5.3 IOR, Transmission Weight/Transmission, Roughness, Alpha RGBA y use_screen_refraction; valida rangos/color antes de tocar; repetir no acumula nodos/materiales. |
| 6 | `add_texture` | `materials` | mejorada | `L6_add_texture`, `C_add_texture_options`, `test_lote6_*` | Valida archivo/colorspace/socket/UV antes de crear; reutiliza imagen/nodo/UV/Normal Map; sRGB o Non-Color (auto Non-Color en data sockets omitidos); Normal pasa por Normal Map; sin nodos huérfanos. |
| 6 | `setup_pbr_material` | `materials` | mejorada | `L6_setup_pbr_material`, `C_setup_pbr_maps`, `C_pbr_material_normal_strength`, `test_lote6_*` | Prevalida y carga mapas antes de mutar; diffuse sRGB, normal/roughness/metallic/displacement Non-Color; Normal Map node y Displacement conectados; conserva nodos de usuario; repetir reemplaza generados sin duplicar. |
| 6 | `setup_advanced_pbr_material` | `materials` | mejorada | `L6_setup_advanced_pbr_material`, `test_lote6_*` | Atómico ante archivo/color/rango inválidos; triple BOX projection/blend, Mapping scale/rotation/translation, Normal Map strength, color_tint Mix, fallback metallic/roughness solo sin mapa; repetir reconstruye sin duplicar; sin datos sobrantes en error. |
| 6 | `enable_nodes` | `materials` | mejorada | `L6_enable_nodes`, `test_lote6_*` | `reset_tree=true` reconstruye Principled BSDF + Material Output enlazados; `reset_tree=false` preserva nodos del usuario incluso sin Principled; Blender 5.3 mantiene node materials activos aunque enable=false (documentado); valida booleanos y usuarios. |
| 6 | `get_material_info` | `materials` | mejorada | `L6_get_material_info`, `test_lote6_*` | Devuelve nodos, `links` solo si include_node_links (from/to nodos y sockets), `users/used_by/user_count/material_users` solo si include_users, valores Principled reales y has_principled; material sin Principled no rompe; consulta preserva contexto. |
| 7 | `create_pbr_material` | `material_pro` | mejorada | `MP_create_pbr_material`, `test_lote7_*` | Acepta `base_color`/`diffuse`/`albedo`, `normal`, `roughness`, `metallic`, `emission`, `displacement`, `alpha` (y alias) o rechaza claves desconocidas enumerando válidas; mapas de color sRGB y datos Non-Color; Normal Map, Emission y Displacement reales; sin duplicar nodos/materiales/imágenes al repetir; avisa nodos de usuario con frase. |
| 7 | `create_toon_material` | `material_pro` | mejorada | `MP_create_toon_material`, `test_lote7_*` | Diffuse→ShaderToRGB→ColorRamp CONSTANT→Principled Base Color; `levels` controla el número exacto de paradas y `shadow_color`/`base_color` sus colores; repetir reconstruye sin duplicar y avisa nodos de usuario. |
| 7 | `create_procedural_material` | `material_pro` | mejorada | `MP_create_procedural_material`, `test_lote7_*` | Cada pattern (noise, marble, brushed_metal, concrete, plastic) crea un árbol distinto; `scale` afecta Mapping, `strength` afecta Bump, colores afectan ColorRamp; repetible y con avisos de nodos de usuario. |
| 7 | `add_edge_wear` | `material_pro` | mejorada | `MP_add_edge_wear`, `test_lote7_*` | Ajuste real Geometry Pointiness→ColorRamp→Mix→Base Color; repetir actualiza sin encadenar ni duplicar nodos; preserva nodos de usuario; material sin Principled da `ShaderNodeError` claro sin cambios. |
| 7 | `assign_material_by_name` | `material_pro` | mejorada | `MP_assign_material_by_name`, `test_lote7_*` | Atómico: valida todos los objetos/material antes de modificar; reemplaza ranuras y asigna todas las caras a slot 0; informa malla compartida/affected_objects; sin duplicar ranuras al repetir. |
| 7 | `create_decal` | `material_pro` | mejorada | `MP_create_decal`, `test_lote7_*` | Plane/texto/color/imagen reales; imagen sRGB enlazada a Base Color; `target_object` padre conserva posición y orientación mundial aunque esté girado; reutiliza material/objeto al repetir sin acumular; la imagen ausente no crea material/objeto; avisos de nodos de usuario. |
| 7 | `add_outline_modifier` | `material_pro` | mejorada | `MP_add_outline_modifier`, `test_lote7_*` | Solidify invertido por objeto con `thickness`, `use_flip_normals=True`, `material_offset` a ranura de contorno y material único por color; no altera material principal ni caras; repetir no duplica modifiers/ranuras/materiales; informa malla compartida. |
| 7 | `apply_material_variation` | `material_pro` | mejorada | `MP_apply_material_variation`, `test_lote7_*` | Copia/variación por objeto con `hue_shift` HSV real en Base Color/diffuse_color y `roughness_jitter` determinista en Principled; material original intacto; reutiliza materiales de variación al repetir; informa malla compartida. |
| 7 | `unwrap_uv` | `uv` | mejorada | `UV_unwrap_uv`, `test_lote7_*` | SMART/ANGLE_BASED/CONFORMAL/CUBE/CYLINDER/SPHERE generan coordenadas reales (finitas y distintas); `selected_only` respeta caras seleccionadas; usa `uv_map` pedido o activo, crea `UVMap` si no hay capas y restaura la capa activa previa cuando se pidió `uv_map`; valida malla vacía/no malla/oculta y devuelve afectados compartidos. |
| 7 | `pack_uvs` | `uv` | mejorada | `UV_pack_uvs`, `test_lote7_*` | `margin`, `rotate` y `scale` reales con `pack_islands`; UVs quedan dentro de 0..1; respeta `uv_map` sin tocar otras capas y restaura capa activa; errores UVMapNotFound/MissingUV/EmptyMesh/etc. sin cambios; informa malla compartida. |
| 7 | `scale_uvs` | `uv` | mejorada | `UV_scale_uvs`, `test_lote7_*` | Escala exacta alrededor de `pivot` en UV pedida/activa, conserva otras capas y capa activa; valida escala no nula, malla vacía/UV y errores sin cambios; informa afectados por malla compartida. |
| 7 | `select_uv_island` | `uv` | mejorada | `UV_select_uv_island`, `test_lote7_*` | Usa capa pedida/activa, `extend` acumula selección y devuelve `selected_faces` real acumulado; rechaza ambos índices; errores EmptyMesh/UVMapNotFound/nonmesh/out-of-range; conserva modo OBJECT; mantiene comportamiento de activar `uv_map` pedido. |
| 7 | `export_uv_layout` | `uv` | mejorada | `UV_export_uv_layout`, `test_lote7_*` | Usa `uv_map` real (SVGs de capas distintas difieren) y restaura capa activa; SVG y EPS generan archivo no vacío; PNG en background devuelve `UVExportFailed` proponiendo SVG/EPS sin dejar archivo vacío; valida modo/tamaño/opacidad/directorio y errores sin archivo. |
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

## Lote 3 (Parte A y Parte B) finalizado

- Parte A: `rotate_object` maneja XYZ, ZYX, QUATERNION y AXIS_ANGLE en absoluto/relativo con `matrix_basis` real y `_object_summary` real en AXIS_ANGLE; `join_objects`, `separate_object` y `apply_transform` dan errores claros para objetos ocultos sin cambiar visibilidad, `separate_object` informa `NothingToSeparate`, y `apply_transform` detecta malla compartida (`SharedMesh`) proponiendo `duplicate_object`.
- Parte B: las 14 herramientas de malla validan parámetros, objetivo oculto/no malla/malla vacía, selección vacía según operación e índices; conservan modo en EDIT si ya estaban en EDIT y restauran OBJECT si no; aíslan objetos ajenos; devuelven modo real y conteos `vertices`/`edges`/`faces`.
- `knife_cut` queda `limitada`: `points` no define un plano (falta normal); devuelve `UnsupportedOperation` con alternativas (`loop_cut`, `subdivide`, `inset_faces`, `execute_python` + `bmesh.ops.bisect_plane`).
- `tests/blender_smoke.py`: 86 de 86 OK en Blender 5.3.1 (`--background --factory-startup`, límite externo 60 s).
- `pytest -q`: 237 passed (`tests/test_mesh_contracts.py` nuevo con 3 tests de esquema/descripción; total +3 respecto a 234).
- Ruff tests nuevos/modificados (`tests/blender_smoke.py`, `tests/test_mesh_contracts.py`): limpio.
- Ruff `--select F821 blender_addon server`: 0.
- Ruff `--statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: 121 (baja de 123).
- `build_registry(strict=True)`: 168 herramientas publicadas.
- Tests existentes modificados: ninguno. `S_execute_python_preserves_context` de lote 1 no se tocó en este lote.
- Compatibilidad: probado solo en Blender 5.3.1; no se ejecutó en 3.6.
- Límites: `knife_cut` sigue limitada; operadores de malla trabajan en espacio local del objeto (metros, X/Y/Z, Z arriba) y no aplican el transform del objeto; `extrude` convierte el vector local a mundo antes del operador; timeouts y límites de lote 1/2 sin cambios.

## Lote 4 (Parte A y Parte B) finalizado

- A1: `S_execute_python_timeout_race` adaptativo: tras final normal aumenta la carga y tras Timeout la reduce, con 300 ejecuciones, exige ambos resultados y comprueba la llamada siguiente. Pasó 5/5 en solitario y 3/3 concurrentemente con `pytest`.
- A2: `select_mesh_elements` acepta `element_type` omitido con mode all/none y lo exige con indices/invert (esquema y handler), con tests nuevos en `test_mesh_contracts.py` y `M_select_optional_element_type`.
- Parte B: 18 herramientas de `modeling_core` y `asset_pipeline` con TDD; primitivas/curvas/tubos, booleano con rollback y cortador, bevel/origen/límites/alineación/distribución global, duplicación, grupos, metadata atómica, búsqueda, validación, subdivisión editable, remesh destructivo y lowpoly con tipos/parámetros reales; descripciones y campos con unidades/ejes/espacio.
- `tests/blender_smoke.py`: 105 de 105 OK en Blender 5.3.1 (`--background --factory-startup`, límite externo 60 s).
- `pytest -q`: 241 passed (`tests/test_modeling_core_contracts.py` nuevo con 3 tests; +1 test A2 en `test_mesh_contracts.py`; total +4 respecto a 237).
- Ruff tests nuevos/modificados (`tests/blender_smoke.py`, `tests/test_mesh_contracts.py`, `tests/test_modeling_core_contracts.py`): limpio.
- Ruff `--select F821 blender_addon server`: 0.
- Ruff `--statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: 115 (baja de 121).
- `build_registry(strict=True)`: 168 herramientas publicadas.
- Tests existentes modificados: solo `S_execute_python_timeout_race` (autorizado en A1) para hacerlo adaptativo; ningún otro test existente modificado.
- Compatibilidad: probado solo en Blender 5.3.1; no se ejecutó en 3.6.
- Límites: `create_primitive` tipo cápsula se genera como una única malla (sin objetos de partes separadas); `boolean_operation` con apply=false conserva el cortador porque el modificador lo referencia; `remesh_for_sculpting` es destructivo y no deja modificador; `setup_subdivision_modeling` deja Subdivision Surface editable y conserva el transform; `create_lowpoly_asset` reutiliza materiales con el mismo nombre al repetir asset y `replace_existing=false` deja sufijos de Blender.
## Lote 5 (Parte A + Parte B) finalizado
- Herramientas del lote: las 10 de `hard_surface_modeling` y las 7 de `modifiers` (17).
- Parte A: `create_primitive` con `torus` sin `radius`/`depth` ajusta exactamente `size` (escala el toro base); con `radius` (radio exterior) o `depth` (diámetro vertical) respeta la prioridad documentada en el esquema; test `MC_torus_size_and_priority` y `test_lote5_*`.
- Correcciones funcionales principales: `seam_width` real; validación/material atómica en helpers hard-surface; `create_slot_cut` corta por volumen y sin huérfanos; `add_modifier`/`set_modifier_property` validan tipo/propiedad/enum/rango/arrays con opciones válidas y rollback; `apply_modifier` implementa `as_shapekey`, `keep_modifier`, comparación real y warning no-primero; `list_modifiers` implementa `include_properties`; `reorder_modifier` valida índice y devuelve orden; `apply_displacement_map` reemplaza texturas correctamente y añade modo imagen/UV con errores de archivo/UV.
- Verificación final:
  - `blender_smoke.py` completo en Blender 5.3.1: **123 OK, 0 FALLA, 123 casos**, salida 0, límite externo 60 s (25.31 s).
  - `pytest -q`: **244 passed in 14.43s** (sin skip ni xfail).
  - `ruff check tests/blender_smoke.py tests/test_hard_surface_modifiers_contracts.py`: limpio.
  - `ruff check --select F821 blender_addon server`: 0.
  - `ruff check --statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: **111** (baja de 115).
  - `build_registry(strict=True)`: 168 herramientas.
- Tests existentes modificados: ninguno. Nuevo archivo `tests/test_hard_surface_modifiers_contracts.py` (3 tests); casos nuevos en `tests/blender_smoke.py`.
- Compatibilidad: probado solo en Blender 5.3.1; no se ejecutó en Blender 3.6 (se mantienen APIs/fallbacks estándar en lo tocado).
- Límites: `create_panel_seam` usa `seam_width` como ajuste de grosor local Y alrededor del baseline 0.02 m (`Y = size.y + seam_width - 0.02`); `create_capsule_segment` crea 3 objetos Body/Cap_A/Cap_B; `create_slot_cut` con `apply=false` solo crea el cortador y no añade modificador Boolean al target; `apply_modifier` con `as_shapekey=true` solo admite modificadores deformantes (limitación de Blender; error claro); `add_modifier` inicializa una raíz SKIN para evitar la evaluación lenta de Blender; `apply_displacement_map` deja un Displace editable sin hornear y solo exige UV en modo imagen; las herramientas de operadores (`apply_modifier`, `reorder_modifier`) rechazan objetos ocultos con `ObjectHidden`, mientras las de propiedad (`add_modifier`, `remove_modifier`, `set_modifier_property`, `list_modifiers`) trabajan sobre ellos sin cambiar visibilidad.
## Lote 6 (Parte A + Parte B) finalizado
- Lote: 13 herramientas de `materials` + A1/A2 pendientes del lote 5. Las 13 marcadas `mejorada`.
- A1: resolución genérica de propiedades puntero por tipo RNA (Object, Collection, Texture, NodeTree, Material, Image, etc.), `null` limpia, errores claros para nombre inexistente/tipo no admitido/auto-referencia y rollback en `add_modifier`/`set_modifier_property`; probados `object` en BOOLEAN, `mirror_object` en MIRROR y `offset_object` en ARRAY, textura, colección y node group.
- A2: `create_slot_cut` devuelve `warnings` si el cortador no toca el objetivo y limpia el material creado (y la ranura vacía que Blender añade al target) cuando no quedan usuarios; probado hit/miss/keep_cutter. Además restaura exactamente las ranuras de material del target (0 o 2 materiales, tocando o sin tocar) y reasigna índices de caras a ranuras originales.
- Correcciones de cierre lote 6:
  - A (watchdog): reemplazado `_time_limit` por `_run_with_time_limit` con hilos que solo inyectan `_ExecutionTimeout` si la pila ejecuta `<mcp_execute_python>`/`<mcp_evaluate_expression>`, `stop_event` y `join` garantizados aunque el timeout venza durante `worker.start()`; `execute_python` captura stdout con `sys.stdout`/`finally` y compila exec/eval con el nombre de archivo; `evaluate_expression` compila con su nombre de archivo. Test rojo determinista con `Thread.start` lento; 3/3 rondas completas de `blender_smoke.py` en paralelo con otro `blender_smoke.py` y `pytest` sin fallos.
  - B (colores): hex #RGB/#RGBA/#RRGGBB/#RRGGBBAA son sRGB y se convierten a RGB lineal (alpha sin convertir) en `_parse_color` para todas las herramientas que usan `_color`/`_parse_color` (materiales, luces, mundo, backdrop, etc.); RGB/RGBA numéricos siguen lineales; no hay doble conversión; descripciones actualizadas. Tests del lote 6 actualizados a la nueva semántica: `L6_create_material`, `L6_set_material_color`, `L6_create_emission_material`, `L6_create_glass_material`, `L6_setup_advanced_pbr_material`; nuevo `L6_fix_hex_srgb_linear` (#000000/#808080/#ffffff/alpha en materiales, luces y mundo).
  - C (nodos de usuario): `create_glass_material`, `create_emission_material` y `setup_advanced_pbr_material` detectan nodos no creados por la misma herramienta (propiedad de nombres generados), reconstruyen el árbol y devuelven `warnings` con sus nombres; material nuevo o reconstruido por la misma herramienta no avisa; test `L6_fix_user_node_warnings`.
  - D (ranuras): `create_slot_cut` conserva número y contenido exacto de ranuras del target con 0 o 2 materiales tanto en corte como en fallo; test `L6_fix_slot_material_slots`.
- Verificación final:
  - `blender_smoke.py` completo en Blender 5.3.1: **142 OK, 0 FALLA, 142 casos**, salida 0, límite externo 60 s (26.02 s).
  - `pytest -q`: **247 passed** (sin skip ni xfail; 3 tests de esquema nuevos en `tests/test_materials_contracts_l6.py` ya incluidos).
  - `ruff check tests/blender_smoke.py tests/test_materials_contracts_l6.py`: limpio.
  - `ruff check --select F821 blender_addon server`: 0.
  - `ruff check --statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: **101** (máximo permitido).
  - `build_registry(strict=True)`: 168 herramientas.
  - A concurrente: **3/3** rondas con `blender_smoke.py` completo + otro `blender_smoke.py` + `pytest` simultáneos, todos salida 0 (142 OK en ambos smokes por ronda).
- Tests existentes modificados: los 5 tests del lote 6 enumerados arriba (expectativas hex sRGB→lineal); `tests/blender_smoke.py` también recibió `L6_fix_*`. Ningún test previo al lote 6 fue modificado.
- Compatibilidad: probado solo en Blender 5.3.1; no se ejecutó en 3.6.
- Límites: en Blender 5.3 `Material.use_nodes` siempre queda True; `create_material(use_nodes=false)` devuelve InvalidParams claro y `enable_nodes(enable=false)` no puede desactivar realmente los nodos (documentado; reset_tree sí funciona). Hex se interpreta como sRGB→lineal directo (alpha sin conversión); tuplas RGB/RGBA son lineales 0..1 y NaN/inf se rechazan. `delete_material` en uso elimina el material y avisa usuarios, dejando objetos/mallas. `setup_pbr_material` conserva nodos de usuario no generados; `setup_advanced_pbr_material` reconstruye su árbol de forma determinista y atómica avisando nodos de usuario reemplazados. No se tocaron tests previos al lote 6 ni `server/bridge.py`; cambios sin commit.

## Lote 7 final (material_pro y UV)
- Parte A: `create_glass_material`, `create_emission_material` y `setup_advanced_pbr_material` devuelven en `warnings` frases que indican que el nodo de usuario se eliminó al reconstruir el material (`removed_user_nodes` conserva la lista de nombres); material nuevo o repetido por la misma herramienta no genera aviso.
- `blender_smoke.py` completo en Blender 5.3.1: **155 OK, 0 FALLA**, salida 0 (29.15 s); repetido junto a `pytest -q` en paralelo: **155 OK** y `PYTEST_EXIT=0`.
- `pytest -q`: **250 passed** (sin skip ni xfail; 3 tests de esquema nuevos en `tests/test_material_pro_uv_contracts_l7.py`).
- `ruff check tests/blender_smoke.py tests/test_material_pro_uv_contracts_l7.py`: limpio.
- `ruff check --select F821 blender_addon server`: 0.
- `ruff check --statistics blender_addon/executor.py blender_addon/handlers.py blender_addon/server.py`: **101** (máximo permitido).
- `build_registry(strict=True)`: 168 herramientas.
- `ai_mcp_bridge.zip`: regenerado con `blender_addon` completo; los 5 archivos idénticos byte a byte y sin `__pycache__`.
- Tests existentes modificados: ninguno previo al lote 7; se adaptó `L6_fix_user_node_warnings` (lote 6) al formato de frases en `warnings`.
- Compatibilidad: probado solo en Blender 5.3.1; no se ejecutó en 3.6.
- Límites: `create_pbr_material`/`create_toon_material`/`create_procedural_material`/`create_decal` reconstruyen su árbol de nodos de forma determinista y avisan en `warnings` con frases si había nodos de usuario; `add_edge_wear` preserva nodos de usuario y no requiere reconstruir. `apply_material_variation` varía el color de forma HSV y la rugosidad de forma determinista (offset acotado 0..1); si el material original no tiene Principled solo varía `diffuse_color`. `unwrap_uv` sin capas UV crea `UVMap`; el resto de herramientas UV requieren capa existente (`MissingUV`/`UVMapNotFound`). PNG de `export_uv_layout` no se pudo ejecutar en `--background` (falla por falta de GPU): se devuelve `UVExportFailed` proponiendo SVG/EPS sin archivo vacío; SVG y EPS sí se probaron. `pack_uvs` usa los parámetros reales `margin`/`rotate`/`scale` de `pack_islands`. `create_panel_seam` y límites del lote 6 siguen vigentes. Quedan en `handlers.py` definiciones antiguas renombradas `_legacy_*` sin uso (no registradas); no afectan el comportamiento. Cambios sin commit; lote 8 no iniciado.
