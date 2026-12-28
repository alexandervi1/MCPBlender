"""Geometry Nodes MCP tools for Blender."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .objects import ToolDefinition, _dispatch, _register_tool

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]


class StrictModel(BaseModel):
    """Base model for strict Geometry Nodes tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class GeoNodeTargetParams(StrictModel):
    """Parameters for Geometry Nodes tools targeting one object."""

    object_name: str = Field(
        ..., min_length=1, description="Object with a Geometry Nodes modifier; object name."
    )
    modifier_name: str | None = Field(
        None,
        description=(
            "Geometry Nodes modifier name; null or omitted uses 'Geometry Nodes'."
        ),
    )


class AddGeometryNodesModifierParams(StrictModel):
    """Input model for ``add_geometry_nodes_modifier``."""

    object_name: str = Field(..., min_length=1, description="Object receiving the modifier.")
    modifier_name: str = Field(
        "Geometry Nodes",
        min_length=1,
        description="Geometry Nodes modifier name; existing user modifiers are never overwritten.",
    )
    node_group_name: str | None = Field(
        None,
        description=(
            "Existing GeometryNodeTree group name (other group types error) or new group "
            "to create; null/omitted creates a deterministic group for the modifier."
        ),
    )
    create_default_io: bool | None = Field(
        True,
        description=(
            "Create default Group Input/Output and pass-through link when missing; false "
            "leaves the group empty and disables an empty modifier so original geometry "
            "is preserved and reported; null uses true."
        ),
    )


class CreateNodeParams(GeoNodeTargetParams):
    """Input model for ``create_node``."""

    node_type: str = Field(
        ..., min_length=1, description="Blender GeometryNodeTree node type identifier."
    )
    node_name: str | None = Field(
        None, min_length=1, description="Optional node name; null creates/reuses a default name."
    )
    location: tuple[float, float] | None = Field(
        (0.0, 0.0), description="Node editor XY location (editor grid units); null uses (0,0)."
    )
    properties: dict[str, JsonValue] | None = Field(
        default_factory=dict,
        description=(
            "Initial node properties validated atomically against RNA; invalid defaults, "
            "read-only keys or bad values error without leaving an orphan node; null uses {}."
        ),
    )


class ConnectNodesParams(GeoNodeTargetParams):
    """Input model for ``connect_nodes``."""

    from_node: str = Field(..., min_length=1, description="Output node name.")
    from_socket: str | int = Field(
        ...,
        description=(
            "Output socket name (duplicate names error as ambiguous) or 0-based numeric index."
        ),
    )
    to_node: str = Field(..., min_length=1, description="Input node name.")
    to_socket: str | int = Field(
        ...,
        description=(
            "Input socket name (duplicate names error as ambiguous) or 0-based numeric index."
        ),
    )


class SetNodeInputParams(GeoNodeTargetParams):
    """Input model for ``set_node_input``."""

    node_name: str = Field(..., min_length=1, description="Node name inside the node group.")
    input_socket: str | int = Field(
        ...,
        description=(
            "Input socket name (ambiguous duplicates error) or 0-based numeric index."
        ),
    )
    value: JsonValue = Field(
        ...,
        description=(
            "JSON-serializable default_value: FLOAT/INT/BOOLEAN/VECTOR/COLOR/STRING plus "
            "OBJECT/COLLECTION/MATERIAL names or null and MENU strings; linked sockets warn "
            "that the default has no effect; GEOMETRY sockets reject default values."
        ),
    )


class SetGeoNodeInputParams(GeoNodeTargetParams):
    """Input model for ``set_geonode_input``."""

    input_name: str = Field(..., min_length=1, description="Exposed group input socket name.")
    value: JsonValue = Field(
        ...,
        description=(
            "JSON-serializable exposed input value for each socket type (OBJECT/COLLECTION/"
            "MATERIAL names/null, MENU strings, vectors/colors lists); only this modifier "
            "changes even when the node group is shared with other objects."
        ),
    )


class ListNodesParams(GeoNodeTargetParams):
    """Input model for ``list_nodes``."""

    include_links: bool | None = Field(
        True, description="Include node links in the JSON-safe query response; null uses true."
    )
    include_socket_defaults: bool | None = Field(
        True,
        description=(
            "Include JSON-safe socket default values; false omits default_value fields; "
            "null uses true."
        ),
    )

    @model_validator(mode="after")
    def _valid(self) -> "ListNodesParams":
        return self


async def add_geometry_nodes_modifier(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Add a Geometry Nodes modifier to an object."""

    return await _dispatch(bridge, "add_geometry_nodes_modifier", AddGeometryNodesModifierParams, params)


async def create_node(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Create a node in a Geometry Nodes tree."""

    return await _dispatch(bridge, "create_node", CreateNodeParams, params)


async def connect_nodes(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Connect two Geometry Nodes sockets."""

    return await _dispatch(bridge, "connect_nodes", ConnectNodesParams, params)


async def set_node_input(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set a node input socket default value."""

    return await _dispatch(bridge, "set_node_input", SetNodeInputParams, params)


async def set_geonode_input(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set an exposed Geometry Nodes group input value."""

    return await _dispatch(bridge, "set_geonode_input", SetGeoNodeInputParams, params)


async def list_nodes(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """List nodes and links in a Geometry Nodes tree."""

    return await _dispatch(bridge, "list_nodes", ListNodesParams, params)


TOOLS: dict[str, ToolDefinition] = {
    "add_geometry_nodes_modifier": ToolDefinition(
        "add_geometry_nodes_modifier",
        "Add or reuse a marked Geometry Nodes modifier/node group on an object. Validates "
        "existing group type, creates default pass-through Group Input/Output when requested "
        "so original geometry is preserved, avoids duplicate modifiers/groups on repeat, "
        "and reports shared-group users.",
        AddGeometryNodesModifierParams,
        add_geometry_nodes_modifier,
    ),
    "create_node": ToolDefinition(
        "create_node",
        "Create or reuse a Geometry Nodes node in the object's modifier node group. Validates "
        "node type and properties atomically without leaving orphan nodes, sets editor XY "
        "location, and reports shared group effects on other objects.",
        CreateNodeParams,
        create_node,
    ),
    "connect_nodes": ToolDefinition(
        "connect_nodes",
        "Connect Geometry Nodes sockets by name or 0-based index. Duplicate names error as "
        "ambiguous, incompatible socket types and graph cycles are rejected without creating "
        "links, and repeating the same link does not accumulate duplicates.",
        ConnectNodesParams,
        connect_nodes,
    ),
    "set_node_input": ToolDefinition(
        "set_node_input",
        "Set a node input socket default value for FLOAT/INT/BOOLEAN/VECTOR/COLOR/STRING/"
        "OBJECT/COLLECTION/MATERIAL/MENU types with validation. A linked socket returns a "
        "warning that default_value has no effect; changes shared node groups and reports "
        "affected objects.",
        SetNodeInputParams,
        set_node_input,
    ),
    "set_geonode_input": ToolDefinition(
        "set_geonode_input",
        "Set one exposed Geometry Nodes modifier input value for all supported socket types "
        "with validation and immediate evaluated-mesh update. The modifier is backed by "
        "Blender 5 properties.inputs or legacy modifier inputs; only this modifier changes "
        "even when the shared node group is used by other objects.",
        SetGeoNodeInputParams,
        set_geonode_input,
    ),
    "list_nodes": ToolDefinition(
        "list_nodes",
        "Read-only Geometry Nodes query returning JSON-safe nodes with serializable socket "
        "default values and links. Supports include_links and include_socket_defaults in "
        "both true/false values without changing selection, active object, mode or frame.",
        ListNodesParams,
        list_nodes,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all Geometry Nodes tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
