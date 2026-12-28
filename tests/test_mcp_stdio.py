"""End-to-end tests for the MCP server over a real stdio transport."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, types
from mcp.client.stdio import StdioServerParameters, stdio_client

from server.tools import build_registry

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_TIMEOUT = 60.0


class FakeAddon:
    """Minimal persistent newline-delimited JSON Blender addon."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                payload = json.loads(line.decode("utf-8"))
                tool = payload["tool"]
                params = payload["params"]
                self.requests.append((tool, params))
                response = {
                    "id": payload["id"],
                    "success": True,
                    "result": {"tool": tool, "params": params},
                    "error": None,
                }
                writer.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")
                await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def start(self) -> FakeAddon:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def close(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()


SessionBody = Callable[[ClientSession, FakeAddon], Awaitable[None]]


async def run_with_session(tmp_path: Path, body: SessionBody) -> None:
    """Run one body with a live addon, MCP subprocess, and client session."""
    addon = await FakeAddon().start()
    env = dict(os.environ)
    env.update(
        {
            "BLENDER_MCP_HOST": "127.0.0.1",
            "BLENDER_MCP_PORT": str(addon.port),
            "USERPROFILE": str(tmp_path),
            "HOME": str(tmp_path),
        }
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "blender_ai_mcp.server.main"],
        cwd=str(PROJECT_ROOT),
        env=env,
    )
    try:
        with (tmp_path / "server-stderr.log").open("w", encoding="utf-8") as errlog:
            async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    await body(session, addon)
    finally:
        await addon.close()


def error_envelope(result: types.CallToolResult) -> dict[str, Any]:
    """Assert an MCP error result and decode the project JSON envelope."""
    assert result.isError is True
    assert result.content
    text = result.content[0].text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pytest.fail(f"Error result is not a JSON envelope: {text!r}")


async def test_stdio_lists_exactly_168_tools(tmp_path: Path) -> None:
    """The server publishes every registered tool."""

    async def body(session: ClientSession, addon: FakeAddon) -> None:
        result = await session.list_tools()
        assert len(result.tools) == 168

    await asyncio.wait_for(run_with_session(tmp_path, body), timeout=TEST_TIMEOUT)


async def test_stdio_tool_metadata_matches_registry(tmp_path: Path) -> None:
    """Names, descriptions, and schemas match the real registry."""

    async def body(session: ClientSession, addon: FakeAddon) -> None:
        published = {tool.name: tool for tool in (await session.list_tools()).tools}
        registry = build_registry(strict=True)
        assert set(published) == set(registry)
        for name, spec in registry.items():
            tool = published[name]
            assert tool.name == spec.name
            assert tool.description == spec.description
            assert tool.inputSchema == spec.input_schema
            properties = tool.inputSchema.get("properties", {})
            assert set(properties) != {"arguments"}, name
            assert tool.inputSchema.get("required") != ["arguments"], name

    await asyncio.wait_for(run_with_session(tmp_path, body), timeout=TEST_TIMEOUT)


async def test_stdio_list_objects_reaches_addon(tmp_path: Path) -> None:
    """A no-argument call crosses the stdio and socket boundary unchanged."""

    async def body(session: ClientSession, addon: FakeAddon) -> None:
        result = await session.call_tool("list_objects", {})
        assert result.isError is False
        assert addon.requests == [("list_objects", {})]

    await asyncio.wait_for(run_with_session(tmp_path, body), timeout=TEST_TIMEOUT)


async def test_stdio_create_object_forwards_exact_params(tmp_path: Path) -> None:
    """Tool arguments arrive at the addon exactly as the client sent them."""

    expected = {"object_type": "cube", "name": "X", "location": [1, 2, 3]}

    async def body(session: ClientSession, addon: FakeAddon) -> None:
        result = await session.call_tool("create_object", expected)
        assert result.isError is False
        assert addon.requests == [("create_object", expected)]

    await asyncio.wait_for(run_with_session(tmp_path, body), timeout=TEST_TIMEOUT)


async def test_stdio_errors_are_structured_and_session_survives(tmp_path: Path) -> None:
    """Unknown tools and invalid params fail cleanly without breaking the session."""

    async def body(session: ClientSession, addon: FakeAddon) -> None:
        unknown = await session.call_tool("does_not_exist", {})
        assert error_envelope(unknown)["error"] == "ToolNotFound"

        invalid = await session.call_tool("create_object", {})
        assert error_envelope(invalid)["error"] == "InvalidParams"

        result = await session.call_tool("list_objects", {})
        assert result.isError is False
        assert addon.requests == [("list_objects", {})]

    await asyncio.wait_for(run_with_session(tmp_path, body), timeout=TEST_TIMEOUT)
