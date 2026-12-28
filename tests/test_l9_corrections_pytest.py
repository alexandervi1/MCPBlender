"""Regression tests for lote 9 corrections that do not need Blender runtime."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from PIL import Image

from server.tools.rendering import SetRenderOutputParams, render_animation

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("file_format", "expected_mode", "expected_depth"),
    [
        ("JPEG", "RGB", "8"),
        ("MP4", "RGB", "8"),
        ("OPEN_EXR", "RGBA", "32"),
        ("WEBP", "RGBA", "8"),
    ],
)
def test_set_render_output_schema_auto_defaults(
    file_format: str, expected_mode: str, expected_depth: str
) -> None:
    """Omitted color mode/depth default to compatible values per format."""
    params = SetRenderOutputParams(output_path="out", file_format=file_format)
    assert params.color_mode == expected_mode
    assert params.color_depth == expected_depth


def test_set_render_output_schema_keeps_explicit_incompatible() -> None:
    """Explicit incompatible values are preserved for handler validation."""
    params = SetRenderOutputParams(
        output_path="out", file_format="JPEG", color_mode="RGBA", color_depth="16"
    )
    assert params.color_mode == "RGBA"
    assert params.color_depth == "16"


class GifFakeAddon:
    """Fake TCP addon with GIF frame files and real scene output settings."""

    def __init__(self, original_path: str) -> None:
        self.original_path = original_path
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    @staticmethod
    def _make_png(color: tuple[int, int, int]) -> bytes:
        buffer = io.BytesIO()
        Image.new("RGB", (64, 64), color).save(buffer, format="PNG")
        return buffer.getvalue()

    def _response(self, payload: dict[str, Any]) -> dict[str, Any]:
        tool = payload["tool"]
        params = payload["params"]
        self.requests.append((tool, dict(params)))
        if tool == "get_scene_info":
            result: Any = {
                "name": "Scene",
                "render_settings": {
                    "filepath": self.original_path,
                    "file_format": "PNG",
                    "media_type": "IMAGE",
                    "color_mode": "RGBA",
                    "color_depth": "8",
                    "compression": None,
                    "ffmpeg_format": "MPEG4",
                    "ffmpeg_codec": "H264",
                    "fps": 30,
                    "fps_base": 1.0,
                },
            }
        elif tool == "render_animation":
            start = int(params.get("start_frame") or 1)
            end = int(params.get("end_frame") or start)
            prefix = str(params.get("output_path") or "")
            directory = Path(prefix).parent
            directory.mkdir(parents=True, exist_ok=True)
            files: list[str] = []
            for frame in range(start, end + 1):
                path = directory / f"frame_{frame:04d}.png"
                color = ((frame * 70) % 256, (frame * 40) % 256, 80)
                path.write_bytes(self._make_png(color))
                files.append(str(path))
            result = {
                "status": "rendered",
                "files": files,
                "frames_rendered": len(files),
                "waited": True,
                "wait_note": "Render completed synchronously.",
            }
        else:
            result = {"tool": tool, "params": params}
        return {
            "id": payload["id"],
            "success": True,
            "result": result,
            "error": None,
        }

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                payload = json.loads(line.decode("utf-8"))
                response = self._response(payload)
                writer.write(json.dumps(response).encode("utf-8") + b"\n")
                await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def start(self) -> GifFakeAddon:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def close(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()


async def test_gif_over_stdio_is_responsive_and_restores_output(
    tmp_path: Path,
) -> None:
    """Real stdio server handles GIF under 20 s and keeps the session alive."""
    original_path = str(tmp_path / "original_scene.png")
    gif_path = tmp_path / "anim.gif"
    addon = await GifFakeAddon(original_path).start()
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

    async def body(session: ClientSession) -> None:
        started = time.monotonic()
        result = await session.call_tool(
            "render_animation",
            {"output_path": str(gif_path), "start_frame": 1, "end_frame": 3, "wait": False},
        )
        elapsed = time.monotonic() - started
        assert elapsed < 20.0
        assert result.isError is False
        envelope = json.loads(result.content[0].text)
        assert envelope.get("success") is True
        assert gif_path.is_file()
        with Image.open(gif_path) as gif:
            assert gif.format == "GIF"
            frames = 0
            durations: list[int] = []
            try:
                while True:
                    frames += 1
                    durations.append(int(gif.info.get("duration", 0)))
                    gif.seek(gif.tell() + 1)
            except EOFError:
                pass
        assert frames == 3
        assert all(28 <= duration <= 36 for duration in durations)
        restore_calls = [
            call for tool, call in addon.requests
            if tool == "set_render_output" and call.get("output_path") == original_path
        ]
        assert restore_calls
        restored = restore_calls[-1]
        assert restored.get("file_format") == "PNG"
        assert restored.get("color_mode") == "RGBA"
        assert restored.get("color_depth") == "8"
        assert restored.get("media_type") == "IMAGE"
        second = await session.call_tool("list_lights", {})
        assert second.isError is False
        assert addon.requests[-1] == ("list_lights", {})

    try:
        with (tmp_path / "server-stderr.log").open("w", encoding="utf-8") as errlog:
            async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    await asyncio.wait_for(body(session), timeout=20.0)
    finally:
        await addon.close()


class RecordingBridge:
    """Direct fake bridge that records bridge calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(
        self, tool_name: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        params = dict(params or {})
        self.calls.append((tool_name, params))
        if tool_name == "get_scene_info":
            return {
                "success": True,
                "result": {
                    "render_settings": {
                        "filepath": "C:/orig/image.png",
                        "file_format": "PNG",
                        "media_type": "IMAGE",
                        "color_mode": "RGBA",
                        "color_depth": "8",
                        "compression": None,
                        "ffmpeg_format": "MP4",
                        "ffmpeg_codec": "H264",
                        "fps": 30,
                        "fps_base": 1.0,
                    }
                },
                "error": None,
            }
        if tool_name == "render_animation":
            if params.get("output_path", "").lower().endswith(".gif"):
                return {
                    "success": False,
                    "error": "RenderFailed",
                    "message": "simulated render failure",
                    "code": 500,
                }
            return {"success": True, "result": {"status": "rendered"}, "error": None}
        return {"success": True, "result": {"tool": tool_name}, "error": None}


async def test_render_animation_restores_output_when_pipeline_fails(tmp_path: Path) -> None:
    """Output path/format/color config is restored even when rendering fails."""
    bridge = RecordingBridge()
    result = await render_animation(
        bridge,
        {"output_path": str(tmp_path / "out.gif"), "start_frame": 1, "end_frame": 3},
    )
    assert result.get("success") is False
    restore_calls = [p for t, p in bridge.calls if t == "set_render_output"]
    assert len(restore_calls) >= 2
    restored = restore_calls[-1]
    assert restored["output_path"] == "C:/orig/image.png"
    assert restored["file_format"] == "PNG"
    assert restored["media_type"] == "IMAGE"
    assert restored["color_mode"] == "RGBA"
    assert restored["color_depth"] == "8"


async def test_render_animation_video_configures_and_restores_output(tmp_path: Path) -> None:
    """Video output is delegated to Blender FFMPEG and original config restored."""
    bridge = RecordingBridge()
    result = await render_animation(
        bridge,
        {"output_path": str(tmp_path / "movie.mp4"), "start_frame": 1, "end_frame": 3},
    )
    assert result.get("success") is True
    set_calls = [p for t, p in bridge.calls if t == "set_render_output"]
    assert any(call.get("file_format") in {"MP4", "FFMPEG"} for call in set_calls)
    render_calls = [p for t, p in bridge.calls if t == "render_animation"]
    assert render_calls and render_calls[0]["output_path"].endswith(".mp4")
    restored = [p for t, p in bridge.calls if t == "set_render_output"][-1]
    assert restored["output_path"] == "C:/orig/image.png"
    assert restored["file_format"] == "PNG"
