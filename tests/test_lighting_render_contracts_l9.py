"""Schema and description contract tests for lote 9 lighting/rendering tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.lighting import TOOLS as LIGHT_TOOLS
from server.tools.lighting import (
    CreateLightParams,
    HDRIParams,
    LightPropertyParams,
    SetupStudioBackdropAndLightingParams,
    ThreePointParams,
)
from server.tools.rendering import TOOLS as RENDER_TOOLS
from server.tools.rendering import (
    AddRenderPassParams,
    RenderAnimationParams,
    RenderImageParams,
    RenderViewportToBase64Params,
    SetColorManagementParams,
    SetCyclesSamplesParams,
    SetEeveeSettingsParams,
    SetRenderCameraParams,
    SetRenderEngineParams,
    SetRendererEffectsParams,
    SetRenderOutputParams,
    SetRenderResolutionParams,
)

LIGHT_TOOL_NAMES = [
    "create_light",
    "set_light_property",
    "delete_light",
    "list_lights",
    "create_three_point_lighting",
    "create_hdri_lighting",
    "setup_studio_backdrop_and_lighting",
]
RENDER_TOOL_NAMES = [
    "set_render_engine",
    "set_render_resolution",
    "set_render_output",
    "set_cycles_samples",
    "set_eevee_settings",
    "render_image",
    "render_animation",
    "set_render_camera",
    "add_render_pass",
    "set_color_management",
    "set_renderer_effects",
    "render_viewport_to_base64",
]


def test_lote9_descriptions_document_usage_units_and_limits() -> None:
    all_tools = {**LIGHT_TOOLS, **RENDER_TOOLS}
    for name in LIGHT_TOOL_NAMES + RENDER_TOOL_NAMES:
        desc = all_tools[name].description.lower()
        assert len(all_tools[name].description) >= 80, name
        assert any(term in desc for term in ("light", "render", "camera", "scene", "world")), name

    create = all_tools["create_light"].description.lower()
    for term in ("watts", "meters", "radians", "sun", "irradiance"):
        assert term in create, term
    assert "not watts" in create or "not watt" in create

    three = all_tools["create_three_point_lighting"].description.lower()
    for term in ("target", "world", "matrix_world", "meters", "user"):
        assert term in three, term

    hdri = all_tools["create_hdri_lighting"].description.lower()
    for term in ("rotation", "radians", "hdri", "user", "nodes", "missing", "warnings"):
        assert term in hdri, term

    studio = all_tools["setup_studio_backdrop_and_lighting"].description.lower()
    for term in ("backdrop", "target", "camera", "meters", "repeated", "atomic"):
        assert term in studio, term

    engine = all_tools["set_render_engine"].description.lower()
    for term in ("cycles", "eevee", "gpu", "cpu", "warning", "alias"):
        assert term in engine, term

    output = all_tools["set_render_output"].description.lower()
    for term in (
        "png", "jpeg", "mp4", "color_mode", "color_depth", "directory", "creates", "atomic"
    ):
        assert term in output, term

    eevee = all_tools["set_eevee_settings"].description.lower()
    for term in (
        "bloom", "ambient_occlusion", "screen_space_reflections", "applied", "unsupported"
    ):
        assert term in eevee, term

    image = all_tools["render_image"].description.lower()
    for term in ("use_viewport", "background", "wait", "synchronous", "camera", "path"):
        assert term in image, term

    anim = all_tools["render_animation"].description.lower()
    for term in ("start_frame", "end_frame", "restores", "path", "wait", "synchronous"):
        assert term in anim, term

    cm = all_tools["set_color_management"].description.lower()
    for term in ("view_transform", "look", "valid", "options", "exposure", "gamma"):
        assert term in cm, term

    effects = all_tools["set_renderer_effects"].description.lower()
    for term in ("bloom", "ambient_occlusion", "raytracing", "applied", "unsupported"):
        assert term in effects, term

    viewport = all_tools["render_viewport_to_base64"].description.lower()
    for term in ("png", "background", "opengl", "render_image", "temporary"):
        assert term in viewport, term


def test_lote9_field_descriptions_document_units_and_options() -> None:
    light_models = {
        "create_light": CreateLightParams,
        "set_light_property": LightPropertyParams,
        "create_three_point_lighting": ThreePointParams,
        "create_hdri_lighting": HDRIParams,
        "setup_studio_backdrop_and_lighting": SetupStudioBackdropAndLightingParams,
    }
    render_models = {
        "set_render_engine": SetRenderEngineParams,
        "set_render_resolution": SetRenderResolutionParams,
        "set_render_output": SetRenderOutputParams,
        "set_cycles_samples": SetCyclesSamplesParams,
        "set_eevee_settings": SetEeveeSettingsParams,
        "render_image": RenderImageParams,
        "render_animation": RenderAnimationParams,
        "set_render_camera": SetRenderCameraParams,
        "add_render_pass": AddRenderPassParams,
        "set_color_management": SetColorManagementParams,
        "set_renderer_effects": SetRendererEffectsParams,
        "render_viewport_to_base64": RenderViewportToBase64Params,
    }
    for name, model in {**light_models, **render_models}.items():
        for field_name, info in model.model_fields.items():
            assert info.description, f"{name}.{field_name}"

    text = {name: " ".join((v.description or "").lower() for v in m.model_fields.values())
            for name, m in light_models.items()}
    assert "meters" in text["create_light"] and "radians" in text["create_light"]
    assert "watts" in text["create_light"] and "sun" in text["create_light"]
    assert "old_value" in text["set_light_property"] or "previous" in text["set_light_property"]
    assert "matrix" in text["create_three_point_lighting"]
    assert "radians" in text["create_hdri_lighting"] and "strength" in text["create_hdri_lighting"]
    assert "camera" in text["setup_studio_backdrop_and_lighting"]

    rtext = {name: " ".join((v.description or "").lower() for v in m.model_fields.values())
             for name, m in render_models.items()}
    assert "gpu" in rtext["set_render_engine"] and "cycles" in rtext["set_render_engine"]
    assert "pixels" in rtext["set_render_resolution"]
    assert "directory" in rtext["set_render_output"] and "creates" in rtext["set_render_output"]
    assert "samples" in rtext["set_cycles_samples"]
    assert "applied" in rtext["set_eevee_settings"] or "unsupported" in rtext["set_eevee_settings"]
    assert "viewport" in rtext["render_image"] and "background" in rtext["render_image"]
    assert "wait" in rtext["render_image"] or "synchronous" in rtext["render_image"]
    assert "frames" in rtext["render_animation"] and "restores" in rtext["render_animation"]
    assert "camera" in rtext["set_render_camera"]
    assert "view_layer" in rtext["add_render_pass"]
    assert "view_transform" in rtext["set_color_management"]
    assert "raytracing" in rtext["set_renderer_effects"]


def test_lote9_schema_defaults_and_validation() -> None:
    light = CreateLightParams(light_type="POINT")
    assert light.location == (0.0, 0.0, 5.0)
    assert light.rotation == (0.0, 0.0, 0.0)
    assert light.energy == 500.0
    assert light.color == (1.0, 1.0, 1.0)
    assert light.size is None
    with pytest.raises(ValidationError):
        CreateLightParams(light_type="FISHEYE")
    with pytest.raises(ValidationError):
        CreateLightParams(light_type="POINT", energy=-1)
    with pytest.raises(ValidationError):
        CreateLightParams(light_type="POINT", size=0)
    with pytest.raises(ValidationError):
        CreateLightParams(light_type="POINT", color="not-a-color")
    three = ThreePointParams()
    assert three.target_object is None and three.distance > 0
    hdri = HDRIParams(hdri_path="env.exr")
    assert hdri.strength == 1.0 and hdri.rotation == 0.0

    eng = SetRenderEngineParams(engine="EEVEE")
    assert eng.device is None
    res = SetRenderResolutionParams(width=64, height=64)
    assert res.percentage == 100
    out = SetRenderOutputParams(output_path="out.png")
    assert out.file_format == "PNG" and out.color_mode == "RGBA" and out.color_depth == "8"
    assert out.compression is None
    with pytest.raises(ValidationError):
        SetRenderOutputParams(output_path="out.png", compression=101)
    with pytest.raises(ValidationError):
        SetRenderResolutionParams(width=0, height=64)
    samples = SetCyclesSamplesParams(render_samples=1)
    assert samples.viewport_samples is None and samples.use_denoising is None
    eevee = SetEeveeSettingsParams()
    assert eevee.ambient_occlusion is None and eevee.settings == {}
    img = RenderImageParams()
    assert img.write_still is True and img.use_viewport is False and img.wait is False
    anim = RenderAnimationParams(start_frame=1, end_frame=2)
    assert anim.wait is False
    with pytest.raises(ValidationError):
        RenderAnimationParams(start_frame=5, end_frame=2)
    with pytest.raises(ValidationError):
        AddRenderPassParams(pass_name="Z", enabled="yes")
    pass_params = AddRenderPassParams(pass_name="Z")
    assert pass_params.enabled is True and pass_params.view_layer is None
    cm = SetColorManagementParams(view_transform="AgX")
    assert cm.gamma is None and cm.exposure is None
    with pytest.raises(ValidationError):
        SetColorManagementParams(gamma=0)
    with pytest.raises(ValidationError):
        SetColorManagementParams(view_transform="   ")
    effects = SetRendererEffectsParams()
    assert effects.bloom is True and effects.ambient_occlusion is True
    assert effects.raytracing is True
    viewport = RenderViewportToBase64Params()
    assert viewport.model_dump() == {}
