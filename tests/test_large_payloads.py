"""Regression tests for large socket payloads and validation messages."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeBlenderBridge

from server import bridge as bridge_module
from server.bridge import BlenderBridge
from server.tools import build_registry

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ADDON_SERVER_PATH = PROJECT_ROOT / "blender_addon" / "server.py"
STREAM_LIMIT = 16 * 1024 * 1024

Responder = Callable[[dict[str, Any]], Awaitable[list[bytes]]]


def json_line(payload: dict[str, Any]) -> bytes:
    """Encode one newline-delimited JSON message."""
    return json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"


class FakeAddonServer:
    """Newline-delimited JSON TCP server with a per-request responder."""

    def __init__(self, responder: Responder) -> None:
        self.responder = responder
        self.requests: list[dict[str, Any]] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                request = json.loads(line.decode("utf-8"))
                self.requests.append(request)
                for response in await self.responder(request):
                    writer.write(response)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def start(self) -> FakeAddonServer:
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", 0, limit=STREAM_LIMIT
        )
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    def close(self) -> None:
        assert self._server is not None
        self._server.close()

    async def wait_closed(self) -> None:
        assert self._server is not None
        await self._server.wait_closed()


def normal_response(request: dict[str, Any]) -> bytes:
    """Build a successful response echoing the request identity."""
    return json_line(
        {
            "id": request["id"],
            "success": True,
            "result": {"tool": request["tool"], "params": request["params"]},
            "error": None,
        }
    )


@pytest.mark.asyncio
async def test_large_response_is_returned_intact() -> None:
    expected = "a" * 2_000_000

    async def responder(request: dict[str, Any]) -> list[bytes]:
        return [
            json_line(
                {
                    "id": request["id"],
                    "success": True,
                    "result": {"data": expected},
                    "error": None,
                }
            )
        ]

    server = await FakeAddonServer(responder).start()
    bridge = BlenderBridge(host="127.0.0.1", port=server.port, timeout=10)
    try:
        response = await bridge.call_tool("big_response", {})
        assert response["success"] is True
        assert response["result"] == {"data": expected}
    finally:
        await bridge.disconnect()
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize("failure", ["oversized", "invalid_json", "wrong_id"])
@pytest.mark.asyncio
async def test_protocol_failure_resets_connection(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge_module, "MAX_RESPONSE_BYTES", 100_000, raising=False)
    calls = 0

    async def responder(request: dict[str, Any]) -> list[bytes]:
        nonlocal calls
        calls += 1
        if calls == 1:
            if failure == "oversized":
                return [
                    json_line(
                        {
                            "id": request["id"],
                            "success": True,
                            "result": {"data": "x" * 300_000},
                            "error": None,
                        }
                    )
                ]
            if failure == "invalid_json":
                stale = normal_response({"id": "stale", "tool": "stale", "params": {}})
                return [b"not-json\n", stale]
            wrong = json_line(
                {"id": "wrong-id", "success": True, "result": {"stale": True}, "error": None}
            )
            return [wrong, normal_response({"id": "stale", "tool": "stale", "params": {}})]
        return [normal_response(request)]

    server = await FakeAddonServer(responder).start()
    bridge = BlenderBridge(host="127.0.0.1", port=server.port, timeout=10)
    try:
        first = await bridge.call_tool("probe", {})
        assert first["success"] is False
        assert first["error"] == "BlenderProtocolError"

        second = await bridge.call_tool("next", {"value": 42})
        assert second["success"] is True
        assert second["result"] == {"tool": "next", "params": {"value": 42}}
    finally:
        await bridge.disconnect()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_cancelled_call_does_not_corrupt_next_call() -> None:
    async def responder(request: dict[str, Any]) -> list[bytes]:
        if request["tool"] == "slow":
            await asyncio.sleep(0.2)
        return [normal_response(request)]

    server = await FakeAddonServer(responder).start()
    bridge = BlenderBridge(host="127.0.0.1", port=server.port, timeout=10)
    task = asyncio.create_task(bridge.call_tool("slow", {}))
    try:
        for _ in range(100):
            if server.requests:
                break
            await asyncio.sleep(0.01)
        assert server.requests
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        response = await bridge.call_tool("next", {"value": 1})
        assert response["success"] is True
        assert response["result"] == {"tool": "next", "params": {"value": 1}}
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await bridge.disconnect()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_oversized_request_is_rejected_before_addon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bridge_module, "MAX_REQUEST_BYTES", 1_000, raising=False)

    async def responder(request: dict[str, Any]) -> list[bytes]:
        return [normal_response(request)]

    server = await FakeAddonServer(responder).start()
    bridge = BlenderBridge(host="127.0.0.1", port=server.port, timeout=10)
    try:
        rejected = await bridge.call_tool("big_request", {"data": "x" * 5_000})
        assert rejected["success"] is False
        assert rejected["error"] == "BlenderProtocolError"
        assert server.requests == []

        response = await bridge.call_tool("small", {"value": 1})
        assert response["success"] is True
        assert response["result"] == {"tool": "small", "params": {"value": 1}}
        assert len(server.requests) == 1
    finally:
        await bridge.disconnect()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_real_addon_server_handles_large_and_oversized_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = types.ModuleType("fake_addon")
    package.__path__ = []  # type: ignore[attr-defined]
    executor = types.ModuleType("fake_addon.executor")

    async def execute_request(request: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": request["id"],
            "success": True,
            "result": len(request["params"]["code"]),
            "error": None,
        }

    executor.execute_request = execute_request  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fake_addon", package)
    monkeypatch.setitem(sys.modules, "fake_addon.executor", executor)

    spec = importlib.util.spec_from_file_location("fake_addon.server", ADDON_SERVER_PATH)
    assert spec is not None and spec.loader is not None
    addon = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "fake_addon.server", addon)
    spec.loader.exec_module(addon)
    monkeypatch.setattr(addon, "MAX_LINE_BYTES", 500_000)

    task = asyncio.create_task(addon._serve("127.0.0.1", 0))
    bridge: BlenderBridge | None = None
    try:
        for _ in range(500):
            if addon.is_running() and addon._server is not None:
                break
            await asyncio.sleep(0.01)
        assert addon.is_running()
        assert addon._server is not None
        port = int(addon._server.sockets[0].getsockname()[1])

        bridge = BlenderBridge(host="127.0.0.1", port=port, timeout=10)
        response = await bridge.call_tool("execute_code", {"code": "x" * 200_000})
        assert response["success"] is True
        assert response["result"] == 200_000

        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            big = json_line(
                {"id": "big", "tool": "execute_code", "params": {"code": "x" * 600_000}}
            )
            writer.write(big)
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), timeout=10)
            assert raw
            too_large = json.loads(raw.decode("utf-8"))
            assert too_large["error"]["type"] == "PayloadTooLarge"

            writer.write(
                json_line({"id": "normal", "tool": "execute_code", "params": {"code": "abc"}})
            )
            await writer.drain()
            raw_next = await asyncio.wait_for(reader.readline(), timeout=10)
            assert raw_next
            normal = json.loads(raw_next.decode("utf-8"))
            assert normal["success"] is True
            assert normal["result"] == 3
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
    finally:
        if bridge is not None:
            await bridge.disconnect()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    ("tool_name", "params", "prefix"),
    [
        ("create_object", {}, "object_type: "),
        ("create_light", {}, "light_type: "),
        ("list_objects", {"extra": 1}, "extra: "),
    ],
)
@pytest.mark.asyncio
async def test_validation_errors_name_the_field(
    tool_name: str, params: dict[str, Any], prefix: str
) -> None:
    registry = build_registry(strict=True)
    response = await registry[tool_name].handler(
        bridge=FakeBlenderBridge(), params=params
    )
    assert response["success"] is False
    assert response["error"] == "InvalidParams"
    assert response["message"].startswith(prefix)
