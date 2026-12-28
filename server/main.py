"""MCP server entry point for Blender AI workflows."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .bridge import BlenderBridge
from .tools import RegisteredTool, build_registry

LOG_DIR = Path.home() / ".blender-ai-mcp" / "logs"


def configure_logging() -> logging.Logger:
    """Configure console and file logging."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("blender-ai-mcp")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    file_handler = logging.FileHandler(
        LOG_DIR / f"mcp-{datetime.now().strftime('%Y%m%d')}.log",
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(stream)
    logger.addHandler(file_handler)
    return logger


class ToolCallError(Exception):
    """Carry a JSON error envelope so the SDK returns it with isError=True."""


async def _execute_tool(
    registry: Mapping[str, RegisteredTool],
    bridge: Any,
    logger: logging.Logger,
    name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Run one registered tool and always return a response envelope."""
    spec = registry.get(name)
    if spec is None:
        response = {
            "success": False,
            "error": "ToolNotFound",
            "message": f"Tool '{name}' is not registered.",
            "code": 404,
        }
    else:
        logger.info("tool=%s params=%s", name, json.dumps(arguments, default=str))
        try:
            response = await spec.handler(bridge=bridge, params=arguments)
        except Exception as exc:  # noqa: BLE001 - keep the server alive
            logger.exception("tool=%s raised", name)
            response = {
                "success": False,
                "error": "InternalError",
                "message": f"{type(exc).__name__}: {exc}",
                "code": 500,
            }
    if response.get("success") is False:
        logger.error("tool=%s error=%s", name, response)
    return response


def _to_content(response: dict[str, Any]) -> list[types.TextContent | types.ImageContent]:
    """Convert a response to MCP content, sending embedded images as real images."""
    image = None
    result = response.get("result")
    data_uri = result.get("image_base64") if isinstance(result, dict) else None
    if isinstance(data_uri, str):
        header, separator, data = data_uri.partition(";base64,")
        if separator and header.startswith("data:image/"):
            image = types.ImageContent(
                type="image", data=data, mimeType=header.removeprefix("data:")
            )
            result = {**result, "image_base64": "(attached as image content)"}
            response = {**response, "result": result}
    text = json.dumps(response, ensure_ascii=False, default=str)
    content: list[types.TextContent | types.ImageContent] = [
        types.TextContent(type="text", text=text)
    ]
    if image is not None:
        content.append(image)
    return content


def build_server(
    registry: Mapping[str, RegisteredTool],
    bridge: Any,
    logger: logging.Logger,
) -> Server:
    """Create the low-level MCP server that exposes every registered tool."""
    server: Server = Server("blender-ai-mcp")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(name=spec.name, description=spec.description, inputSchema=spec.input_schema)
            for spec in registry.values()
        ]

    @server.call_tool()
    async def call_tool(
        name: str, arguments: dict[str, Any]
    ) -> list[types.TextContent | types.ImageContent]:
        response = await _execute_tool(registry, bridge, logger, name, arguments)
        if response.get("success") is False:
            raise ToolCallError(json.dumps(response, ensure_ascii=False, default=str))
        return _to_content(response)

    return server


async def _run_server() -> None:
    """Run the MCP server over stdio."""
    logger = configure_logging()
    registry = build_registry()
    server = build_server(registry, BlenderBridge(), logger)
    logger.info("Registered %s Blender MCP tools", len(registry))
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    """Run the MCP server over stdio."""
    asyncio.run(_run_server())


if __name__ == "__main__":
    main()
