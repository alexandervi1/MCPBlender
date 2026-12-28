"""Rendering MCP tools for Blender."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .objects import ToolDefinition, _dispatch, _register_tool

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]


class StrictModel(BaseModel):
    """Base model for strict rendering tool parameters."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class SetRenderEngineParams(StrictModel):
    """Input model for ``set_render_engine``."""

    engine: Literal["CYCLES", "EEVEE", "BLENDER_EEVEE_NEXT", "WORKBENCH", "BLENDER_WORKBENCH"] = Field(
        ...,
        description=(
            "Render engine identifier or alias: CYCLES, EEVEE, BLENDER_EEVEE_NEXT, WORKBENCH "
            "or BLENDER_WORKBENCH."
        ),
    )
    device: Literal["CPU", "GPU"] | None = Field(
        None,
        description=(
            "Cycles device preference CPU/GPU; GPU warns and falls back to CPU when no "
            "compatible GPU is available."
        ),
    )


class SetRenderResolutionParams(StrictModel):
    """Input model for ``set_render_resolution``."""

    width: int = Field(..., ge=1, le=32768, description="Output width in pixels (1..32768).")
    height: int = Field(..., ge=1, le=32768, description="Output height in pixels (1..32768).")
    percentage: int = Field(100, ge=1, le=100, description="Resolution scale percentage 1..100.")


class SetRenderOutputParams(StrictModel):
    """Input model for ``set_render_output``."""

    output_path: str = Field(
        ...,
        min_length=1,
        description=(
            "Render output path; set_render_output creates a missing parent directory "
            "automatically and reports directory_created."
        ),
    )
    file_format: str = Field(
        "PNG",
        description=(
            "Blender output format validated dynamically from Blender's valid formats "
            "(for example PNG, JPEG, WEBP, OPEN_EXR, TIFF, BMP, TARGA, FFMPEG), plus video "
            "container aliases MP4/MOV/MKV/AVI mapped to FFMPEG in VIDEO media_type. When "
            "color_mode/color_depth are omitted, compatible defaults are chosen per format."
        ),
    )
    color_mode: Literal["BW", "RGB", "RGBA"] = Field(
        "RGBA",
        description=(
            "Output color_mode. If omitted, a compatible default is chosen automatically: "
            "RGBA for PNG/WEBP/OPEN_EXR, RGB for JPEG and MP4/MOV/MKV/AVI/FFMPEG. Explicit "
            "incompatible values error without changes."
        ),
    )
    color_depth: Literal["8", "10", "12", "16", "32"] = Field(
        "8",
        description=(
            "Output color_depth string. If omitted, a compatible default is chosen "
            "automatically: 8 for PNG/JPEG/WEBP/BMP/TARGA/video, 32 for OPEN_EXR. Explicit "
            "incompatible values error without changes."
        ),
    )
    compression: int | None = Field(
        None, ge=0, le=100, description="Optional compression quality percentage 0..100."
    )

    @model_validator(mode="after")
    def _compatible_defaults(self) -> "SetRenderOutputParams":
        """Choose compatible color defaults only when the user omitted them."""
        fmt = self.file_format.upper()
        if fmt in {"MP4", "MOV", "MKV", "AVI", "FFMPEG", "JPEG"}:
            default_mode, default_depth = "RGB", "8"
        elif fmt in {"OPEN_EXR", "OPEN_EXR_MULTILAYER"}:
            default_mode, default_depth = "RGBA", "32"
        elif fmt == "HDR":
            default_mode, default_depth = "RGB", "32"
        else:
            default_mode, default_depth = "RGBA", "8"
        if "color_mode" not in self.model_fields_set:
            object.__setattr__(self, "color_mode", default_mode)
        if "color_depth" not in self.model_fields_set:
            object.__setattr__(self, "color_depth", default_depth)
        return self


class SetCyclesSamplesParams(StrictModel):
    """Input model for ``set_cycles_samples``."""

    render_samples: int = Field(
        ..., ge=1, le=100000, description="Final Cycles render samples (1..100000)."
    )
    viewport_samples: int | None = Field(
        None, ge=1, le=100000, description="Optional Cycles viewport samples (1..100000)."
    )
    use_denoising: bool | None = Field(None, description="Optional Cycles denoising toggle.")


class SetEeveeSettingsParams(StrictModel):
    """Input model for ``set_eevee_settings``."""

    ambient_occlusion: bool | None = Field(
        None,
        description=(
            "Enable ambient occlusion where supported; reported in applied or unsupported."
        ),
    )
    bloom: bool | None = Field(
        None,
        description="Enable bloom where supported; reported in applied or unsupported.",
    )
    shadows: bool | None = Field(
        None, description="Enable shadows where supported; reported in applied or unsupported."
    )
    screen_space_reflections: bool | None = Field(
        None,
        description=(
            "Enable screen space reflections/raytracing where supported; reported in applied "
            "or unsupported."
        ),
    )
    settings: dict[str, JsonValue] = Field(
        default_factory=dict,
        description=(
            "Additional writable EEVEE RNA settings validated atomically; applied/unsupported "
            "results are reported."
        ),
    )


class RenderImageParams(StrictModel):
    """Input model for ``render_image``."""

    output_path: str | None = Field(
        None,
        min_length=1,
        description="Optional output PNG/image path override; scene output path/format are restored.",
    )
    write_still: bool = Field(True, description="Write rendered image file to disk.")
    use_viewport: bool = Field(
        False,
        description=(
            "Render from current viewport; in --background this returns "
            "ViewportRenderUnavailable instead of faking success."
        ),
    )
    wait: bool = Field(
        False,
        description=(
            "Request wait for render completion; rendering is synchronous so the call "
            "always waits and explains this in wait_note."
        ),
    )


class RenderAnimationParams(StrictModel):
    """Input model for ``render_animation``."""

    output_path: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional output prefix override; renders exactly the requested frames and "
            "restores scene path, range and current frame."
        ),
    )
    start_frame: int | None = Field(
        None, ge=0, description="Optional first animation frame to render (inclusive, >=0); frames are inclusive."
    )
    end_frame: int | None = Field(
        None, ge=0, description="Optional last animation frame to render (inclusive, >=0); frames are inclusive."
    )
    wait: bool = Field(
        False,
        description=(
            "Request wait for render completion; rendering is synchronous so it always waits "
            "and reports wait_note."
        ),
    )

    @model_validator(mode="after")
    def _ordered(self) -> "RenderAnimationParams":
        if self.start_frame is not None and self.end_frame is not None and self.end_frame < self.start_frame:
            raise ValueError("end_frame must be greater than or equal to start_frame.")
        return self


class SetRenderCameraParams(StrictModel):
    """Input model for ``set_render_camera``."""

    camera_name: str = Field(..., min_length=1, description="Camera object name.")


class AddRenderPassParams(StrictModel):
    """Input model for ``add_render_pass``."""

    pass_name: str = Field(
        ...,
        min_length=1,
        description="Render pass name, such as Z, NORMAL or AOV; unknown passes list valid names.",
    )
    enabled: bool = Field(True, description="Enable or disable the render pass.")
    view_layer: str | None = Field(
        None,
        description=(
            "Optional target view_layer name; defaults to the active view layer and leaves "
            "the active layer unchanged."
        ),
    )

    @field_validator("enabled", mode="before")
    @classmethod
    def _strict_enabled(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("enabled must be boolean.")
        return value


class SetColorManagementParams(StrictModel):
    """Input model for ``set_color_management``."""

    display_device: str | None = Field(
        None, description="Color-management display_device (e.g. sRGB); invalid values list valid options."
    )
    view_transform: str | None = Field(
        None, description="view_transform such as AgX, Filmic, Standard; invalid values list valid options."
    )
    look: str | None = Field(
        None, description="Look preset (e.g. 'AgX - Medium High Contrast' or 'None')."
    )
    exposure: float | None = Field(None, description="Exposure value in stops (finite float).")
    gamma: float | None = Field(None, gt=0.0, description="Gamma value (finite >0).")

    @field_validator("display_device", "view_transform", "look")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("String values must not be blank.")
        return value


class SetRendererEffectsParams(StrictModel):
    """Input model for ``set_renderer_effects``."""

    bloom: bool = Field(True, description="Request bloom; native/compositor support is reported in applied/unsupported.")
    ambient_occlusion: bool = Field(
        True, description="Request ambient occlusion; version support is reported in applied/unsupported."
    )
    raytracing: bool = Field(
        True, description="Enable raytracing where supported; reported in applied/unsupported."
    )
    screen_space_reflections: bool | None = Field(
        None,
        description=(
            "Optional legacy screen space reflections request; mapped to use_ssr/use_raytracing "
            "when available and reported in applied/unsupported."
        ),
    )


class RenderViewportToBase64Params(StrictModel):
    """Input model for ``render_viewport_to_base64``."""


async def set_render_engine(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set the active render engine."""

    return await _dispatch(bridge, "set_render_engine", SetRenderEngineParams, params)


async def set_render_resolution(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set render resolution and percentage."""

    return await _dispatch(bridge, "set_render_resolution", SetRenderResolutionParams, params)


async def set_render_output(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set render output path and format settings."""

    return await _dispatch(bridge, "set_render_output", SetRenderOutputParams, params)


async def set_cycles_samples(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set Cycles render and viewport sample counts."""

    return await _dispatch(bridge, "set_cycles_samples", SetCyclesSamplesParams, params)


async def set_eevee_settings(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set EEVEE ambient occlusion, bloom, shadow, and SSR settings."""

    return await _dispatch(bridge, "set_eevee_settings", SetEeveeSettingsParams, params)


async def render_image(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Trigger an image render."""

    return await _dispatch(bridge, "render_image", RenderImageParams, params)


def _bridge_result_data(response: Any) -> dict[str, Any]:
    if not isinstance(response, dict):
        return {}
    result = response.get("result")
    if isinstance(result, dict):
        return result
    return response


async def _capture_scene_output_snapshot(
    bridge: Any,
) -> tuple[dict[str, Any], float]:
    """Read original render output settings and effective fps from Blender."""
    snapshot: dict[str, Any] = {}
    fps = 24.0
    try:
        info_response = await bridge.call_tool("get_scene_info", {})
    except Exception:
        return snapshot, fps
    info = _bridge_result_data(info_response)
    settings = info.get("render_settings")
    if not isinstance(settings, dict):
        settings = info
    path = settings.get("filepath")
    fmt = settings.get("file_format")
    if isinstance(path, str):
        snapshot["output_path"] = path
    if isinstance(fmt, str):
        snapshot["file_format"] = fmt
    for key in (
        "media_type",
        "color_mode",
        "color_depth",
        "compression",
        "ffmpeg_format",
        "ffmpeg_codec",
    ):
        value = settings.get(key)
        if value is not None:
            snapshot[key] = value
    raw_fps = settings.get("fps", info.get("fps", 24))
    raw_base = settings.get("fps_base", info.get("fps_base", 1.0))
    try:
        fps_value = float(raw_fps)
        base_value = float(raw_base) if float(raw_base) > 0 else 1.0
        fps = fps_value / base_value if fps_value > 0 else 24.0
    except Exception:
        fps = 24.0
    return snapshot, fps


async def _restore_scene_output_snapshot(
    bridge: Any, snapshot: dict[str, Any]
) -> Any:
    """Restore the original output settings through Blender's tool."""
    if not snapshot.get("output_path") or not snapshot.get("file_format"):
        return None
    payload: dict[str, Any] = {
        "output_path": snapshot["output_path"],
        "file_format": snapshot["file_format"],
    }
    for key in (
        "media_type",
        "color_mode",
        "color_depth",
        "compression",
        "ffmpeg_format",
        "ffmpeg_codec",
    ):
        if snapshot.get(key) is not None:
            payload[key] = snapshot[key]
    return await bridge.call_tool("set_render_output", payload)


async def render_animation(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Render animation; Blender encodes video and Pillow builds GIF autonomously."""
    import os
    import tempfile

    params_dict = dict(params or {})
    try:
        RenderAnimationParams.model_validate(params_dict)
    except Exception:
        return await _dispatch(
            bridge, "render_animation", RenderAnimationParams, params_dict
        )
    output_path = params_dict.get("output_path")
    if not isinstance(output_path, str) or not output_path.strip():
        return await _dispatch(
            bridge, "render_animation", RenderAnimationParams, params_dict
        )
    ext = os.path.splitext(output_path)[1].lower()
    if ext not in {".mp4", ".gif", ".avi", ".mov", ".mkv"}:
        return await _dispatch(
            bridge, "render_animation", RenderAnimationParams, params_dict
        )
    snapshot, effective_fps = await _capture_scene_output_snapshot(bridge)
    result: dict[str, Any] | None = None
    work_error: Exception | None = None
    try:
        if ext == ".gif":
            with tempfile.TemporaryDirectory() as temp_dir:
                temp_pattern = os.path.join(temp_dir, "frame_").replace("\\", "/")
                config_response = await bridge.call_tool(
                    "set_render_output",
                    {
                        "output_path": temp_pattern,
                        "file_format": "PNG",
                        "color_mode": "RGBA",
                        "color_depth": "8",
                    },
                )
                if (
                    isinstance(config_response, dict)
                    and config_response.get("success") is False
                ):
                    raise RuntimeError(f"Output setup failed: {config_response}")
                render_params = {
                    "start_frame": params_dict.get("start_frame"),
                    "end_frame": params_dict.get("end_frame"),
                    "output_path": temp_pattern,
                    "wait": params_dict.get("wait", False),
                }
                render_response = await _dispatch(
                    bridge, "render_animation", RenderAnimationParams, render_params
                )
                if (
                    isinstance(render_response, dict)
                    and render_response.get("success") is False
                ):
                    result = render_response
                else:
                    render_data = _bridge_result_data(render_response)
                    files = render_data.get("files")
                    if not isinstance(files, list):
                        files = []
                    png_files = [
                        str(item) for item in files
                        if str(item).lower().endswith(".png") and os.path.isfile(str(item))
                    ]
                    if not png_files:
                        candidates = sorted(
                            os.path.join(temp_dir, name)
                            for name in os.listdir(temp_dir)
                            if name.lower().endswith(".png")
                        )
                        png_files = candidates
                    if not png_files:
                        raise RuntimeError(
                            "No frames were rendered into the temporary directory."
                        )
                    from PIL import Image

                    frames: list[Any] = []
                    for frame_path in png_files:
                        with Image.open(frame_path) as image:
                            frames.append(image.convert("RGB").copy())
                    duration_ms = max(10, int(round(1000.0 / effective_fps)))
                    adaptive = getattr(
                        getattr(Image, "Palette", Image), "ADAPTIVE", 1
                    )
                    palette_frames = [
                        frame.convert("P", palette=adaptive) for frame in frames
                    ]
                    out_dir = os.path.dirname(os.path.abspath(output_path))
                    if out_dir:
                        os.makedirs(out_dir, exist_ok=True)
                    palette_frames[0].save(
                        output_path,
                        format="GIF",
                        save_all=True,
                        append_images=palette_frames[1:],
                        duration=duration_ms,
                        loop=0,
                        disposal=2,
                    )
                    result = {
                        "success": True,
                        "result": {
                            "status": "rendered_and_compiled",
                            "output_path": output_path,
                            "frames_count": len(png_files),
                            "fps": effective_fps,
                            "duration_ms": duration_ms,
                            "format": "GIF",
                        },
                    }
        else:
            container = {
                ".mp4": "MP4",
                ".mov": "MOV",
                ".mkv": "MKV",
                ".avi": "AVI",
            }[ext]
            config_response = await bridge.call_tool(
                "set_render_output",
                {
                    "output_path": output_path,
                    "file_format": container,
                    "color_mode": "RGB",
                    "color_depth": "8",
                },
            )
            if (
                isinstance(config_response, dict)
                and config_response.get("success") is False
            ):
                raise RuntimeError(f"Output setup failed: {config_response}")
            render_params = dict(params_dict)
            render_params["output_path"] = output_path
            render_response = await _dispatch(
                bridge, "render_animation", RenderAnimationParams, render_params
            )
            if (
                isinstance(render_response, dict)
                and render_response.get("success") is False
            ):
                result = render_response
            else:
                render_data = _bridge_result_data(render_response)
                frames_count = render_data.get("frames_rendered")
                if frames_count is None:
                    files = render_data.get("files")
                    frames_count = len(files) if isinstance(files, list) else 0
                result = {
                    "success": True,
                    "result": {
                        "status": "rendered_and_compiled",
                        "output_path": output_path,
                        "frames_count": frames_count,
                        "fps": effective_fps,
                        "format": container,
                        "video_path": output_path,
                    },
                }
    except Exception as exc:
        work_error = exc
    restore_error: Exception | None = None
    try:
        restore_response = await _restore_scene_output_snapshot(bridge, snapshot)
        if isinstance(restore_response, dict) and restore_response.get("success") is False:
            restore_error = RuntimeError(f"Output restore failed: {restore_response}")
    except Exception as exc:
        restore_error = exc
    if work_error is not None:
        result = {
            "success": False,
            "error": "RenderFailed",
            "message": f"Animation render failed: {work_error}",
            "code": 500,
        }
    if result is None:
        result = {
            "success": False,
            "error": "RenderFailed",
            "message": "Animation render produced no result.",
            "code": 500,
        }
    if restore_error is not None:
        if result.get("success") is True:
            result = {
                "success": False,
                "error": "OutputRestoreFailed",
                "message": f"Output configuration restore failed: {restore_error}",
                "code": 500,
            }
        else:
            result["restore_error"] = str(restore_error)
    return result


async def set_render_camera(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set the camera used for rendering."""

    return await _dispatch(bridge, "set_render_camera", SetRenderCameraParams, params)


async def add_render_pass(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Enable or disable a render pass on a view layer."""

    return await _dispatch(bridge, "add_render_pass", AddRenderPassParams, params)


async def set_color_management(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set color-management display, view transform, exposure, and gamma."""

    return await _dispatch(bridge, "set_color_management", SetColorManagementParams, params)


async def set_renderer_effects(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Set renderer effects dynamically, adapting to active Blender version."""

    return await _dispatch(bridge, "set_renderer_effects", SetRendererEffectsParams, params)


async def render_viewport_to_base64(bridge: Any, params: Mapping[str, Any] | None = None) -> Any:
    """Render viewport using OpenGL and return Base64 image data."""

    return await _dispatch(bridge, "render_viewport_to_base64", RenderViewportToBase64Params, params)


TOOLS: dict[str, ToolDefinition] = {
    "set_render_engine": ToolDefinition(
        "set_render_engine",
        "Set the scene render engine accepting EEVEE aliases (EEVEE/BLENDER_EEVEE/"
        "BLENDER_EEVEE_NEXT resolved to this Blender's identifier), WORKBENCH aliases and "
        "CYCLES. For CYCLES, device CPU/GPU is applied truthfully: if GPU is requested with "
        "no compatible GPU, the response returns a clear warning, reports actual CPU and never claims GPU. "
        "Invalid engine/device values error without changes.",
        SetRenderEngineParams,
        set_render_engine,
    ),
    "set_render_resolution": ToolDefinition(
        "set_render_resolution",
        "Set render output width and height in pixels (1..32768) and percentage scale "
        "(1..100). Validates all values atomically and reports effective pixel dimensions; "
        "does not change object sizes or other render settings.",
        SetRenderResolutionParams,
        set_render_resolution,
    ),
    "set_render_output": ToolDefinition(
        "set_render_output",
        "Atomically set render output path, dynamic Blender file format (for example "
        "PNG/JPEG/WEBP/OPEN_EXR/TIFF/BMP/TARGA/FFMPEG), color_mode, color_depth and optional "
        "compression; MP4/MOV/MKV/AVI map to video media_type FFMPEG containers. Omitted "
        "color_mode/color_depth defaults are chosen per format and returned (JPEG/MP4 RGB 8, "
        "OPEN_EXR RGBA 32, WEBP/PNG RGBA 8). Explicit incompatible "
        "format/mode/depth/compression combinations error without partial changes; it creates "
        "a missing parent directory automatically and reports it.",
        SetRenderOutputParams,
        set_render_output,
    ),
    "set_cycles_samples": ToolDefinition(
        "set_cycles_samples",
        "Set Cycles final render_samples (1..100000), optional viewport_samples and optional "
        "use_denoising. Validates all sample values before applying atomically; requires the "
        "scene Cycles settings and reports the actual stored values.",
        SetCyclesSamplesParams,
        set_cycles_samples,
    ),
    "set_eevee_settings": ToolDefinition(
        "set_eevee_settings",
        "Set scene EEVEE options by feature name (bloom, ambient_occlusion, shadows, "
        "screen_space_reflections) and additional RNA settings atomically. Blender 4.2+/5.x "
        "EEVEE Next changed these features, so the response separates applied features from "
        "unsupported ones (and maps SSR to use_raytracing when available); unsupported bloom/"
        "ambient_occlusion are explicitly reported instead of faked.",
        SetEeveeSettingsParams,
        set_eevee_settings,
    ),
    "render_image": ToolDefinition(
        "render_image",
        "Render one still image from the scene camera to output_path (or the scene path when "
        "omitted), requiring a valid active camera. A known extension chooses the image format "
        "only for that render (unknown extensions error before rendering); without extension "
        "it uses the scene format and returns the real path. use_viewport=True is unavailable "
        "in --background and returns a clear error instead of faking success. Missing parent "
        "directories are created after validation/camera checks and reported. Rendering is "
        "synchronous in this bridge: wait is reported as waited=True with wait_note explaining "
        "the limitation, and the scene output path/format/mode state is restored after "
        "rendering or failure without sidecar files.",
        RenderImageParams,
        render_image,
    ),
    "render_animation": ToolDefinition(
        "render_animation",
        "Render the inclusive start_frame..end_frame animation range, producing exactly those "
        "frames and restores scene frame_start, frame_end, current frame, frame_step, output "
        "path and format state even when rendering fails. Video outputs (.mp4/.mov/.mkv/.avi) "
        "are encoded directly by Blender FFMPEG; .gif is composed with Pillow using real scene "
        "fps/fps_base, and initial output config is always restored. Missing parent directories "
        "are created after validation/camera checks and reported; invalid parameters or no "
        "camera never create folders. Rendering is synchronous: wait is reported with "
        "wait_note; requires an active camera.",
        RenderAnimationParams,
        render_animation,
    ),
    "set_render_camera": ToolDefinition(
        "set_render_camera",
        "Set the active render camera by camera_name; validates that the named object exists "
        "and is a CAMERA, reports previous and active camera, and errors without changing the "
        "active camera for missing/non-camera objects. See set_active_camera as the equivalent "
        "scene tool.",
        SetRenderCameraParams,
        set_render_camera,
    ),
    "add_render_pass": ToolDefinition(
        "add_render_pass",
        "Enable or disable a render pass (such as Z or NORMAL) on the active view_layer or on "
        "a named view_layer target. Validates the view layer and pass name, leaves the active "
        "view layer unchanged, and lists supported pass names/available view layers on error.",
        AddRenderPassParams,
        add_render_pass,
    ),
    "set_color_management": ToolDefinition(
        "set_color_management",
        "Set scene display_device, view_transform, look, exposure and gamma atomically. "
        "Invalid view_transform/look/display values return InvalidParams with valid options "
        "from Blender; on any error previous color-management values are restored. Look names "
        "depend on view_transform (e.g. 'AgX - Medium High Contrast').",
        SetColorManagementParams,
        set_color_management,
    ),
    "set_renderer_effects": ToolDefinition(
        "set_renderer_effects",
        "Configure renderer effects bloom, ambient_occlusion, raytracing and optional legacy "
        "screen_space_reflections, switching to EEVEE when needed. Blender 4.2+/5.x support "
        "changed; the response separates applied effects from unsupported ones instead of "
        "faking success, reports native/compositor bloom honestly, and applies raytracing "
        "where use_raytracing exists.",
        SetRendererEffectsParams,
        set_renderer_effects,
    ),
    "render_viewport_to_base64": ToolDefinition(
        "render_viewport_to_base64",
        "Capture the current 3D viewport as a PNG data URL. In --background there is no "
        "OpenGL context: it returns a clear ViewportRenderUnavailable error suggesting "
        "render_image instead of faking success. On success it validates PNG bytes, cleans "
        "temporary files and restores render path/format, without leaving temporary files "
        "or image datablocks.",
        RenderViewportToBase64Params,
        render_viewport_to_base64,
    ),
}


def register_tools(registry: Any) -> Any:
    """Register all rendering tools with a registry."""

    for spec in TOOLS.values():
        _register_tool(registry, spec)
    return registry


__all__ = ["TOOLS", "register_tools", *TOOLS.keys()]
