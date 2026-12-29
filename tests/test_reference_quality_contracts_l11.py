"""Schema and description contract tests for lote 11 reference/quality tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.quality_validation import TOOLS as QUALITY_TOOLS
from server.tools.quality_validation import (
    CheckScaleConsistencyParams,
    DetectOverlapsParams,
    GenerateQualityReportParams,
    PolishTopologyParams,
    SuggestModelImprovementsParams,
    ValidateSceneQualityParams,
    ValidateSymmetryParams,
)
from server.tools.reference_modeling import TOOLS as REFERENCE_TOOLS
from server.tools.reference_modeling import (
    AlignObjectToLandmarksParams,
    CalibrateReferenceScaleParams,
    CompareSilhouetteBoundsParams,
    GetLandmarksParams,
    ImportReferenceImageParams,
    LockReferenceParams,
    MeasureBetweenLandmarksParams,
    RenderOrthographicViewParams,
    SetLandmarkParams,
    SetupReferencePlanesParams,
)

REF_NAMES = [
    "import_reference_image",
    "setup_reference_planes",
    "lock_reference",
    "set_landmark",
    "get_landmarks",
    "measure_between_landmarks",
    "align_object_to_landmarks",
    "calibrate_reference_scale",
    "render_orthographic_view",
    "compare_silhouette_bounds",
]
QUALITY_NAMES = [
    "validate_scene_quality",
    "detect_overlaps",
    "validate_symmetry",
    "check_scale_consistency",
    "generate_quality_report",
    "suggest_model_improvements",
    "polish_topology",
]
ALL_CHECKS = [
    "overlaps",
    "floating",
    "missing_materials",
    "missing_metadata",
    "bad_names",
    "unapplied_scale",
    "high_poly",
    "no_parent",
    "thin_geometry",
]


def test_l11_tool_descriptions_document_units_axes_and_contracts() -> None:
    all_tools = {**REFERENCE_TOOLS, **QUALITY_TOOLS}
    for name in REF_NAMES + QUALITY_NAMES:
        description = all_tools[name].description
        assert len(description) >= 80, name
    text = {name: all_tools[name].description.lower() for name in all_tools}

    for token in ("world", "aspect", "opacity", "locked", "reuse"):
        assert token in text["import_reference_image"]
    for token in ("front", "side", "top", "exist", "collection"):
        assert token in text["setup_reference_planes"]
    for token in ("lock", "validate", "hide_select", "all"):
        assert token in text["lock_reference"]
    for token in ("world", "target_object", "create_empty", "reuse", "user"):
        assert token in text["set_landmark"]
    for token in ("world", "filter", "query"):
        assert token in text["get_landmarks"]
    for token in ("world", "distance", "meters", "parent"):
        assert token in text["measure_between_landmarks"]
    for token in ("world", "scale_to_distance", "zero", "parent"):
        assert token in text["align_object_to_landmarks"]
    for token in ("distance", "zero", "landmark", "do not move", "repeat"):
        assert token in text["calibrate_reference_scale"]
    for token in ("orthographic", "render=false", "restore", "view", "world"):
        assert token in text["render_orthographic_view"]
    for token in ("world", "min", "max", "tolerance", "evaluated"):
        assert token in text["compare_silhouette_bounds"]
    for token in ("checks", "all", "overlaps", "thin_geometry", "valid"):
        assert token in text["validate_scene_quality"]
    for token in ("bounding box", "not mesh", "limit", "truncated", "world"):
        assert token in text["detect_overlaps"]
    for token in ("left", "right", "same length", "axis", "plane", "world"):
        assert token in text["validate_symmetry"]
    for token in ("dimensions", "min", "max", "world", "modifier"):
        assert token in text["check_scale_consistency"]
    for token in ("objects", "collections", "include", "section"):
        assert token in text["generate_quality_report"]
    for token in ("issue", "general", "target_quality", "detected"):
        assert token in text["suggest_model_improvements"]
    for token in (
        "validate all",
        "preserve",
        "shape key",
        "custom normal",
        "shared mesh",
        "keep_sharp",
        "auto_smooth_angle",
        "vertex",
        "face",
        "undo",
    ):
        assert token in text["polish_topology"]


def test_l11_field_descriptions_and_validators() -> None:
    models = [
        ImportReferenceImageParams,
        SetupReferencePlanesParams,
        LockReferenceParams,
        SetLandmarkParams,
        GetLandmarksParams,
        MeasureBetweenLandmarksParams,
        AlignObjectToLandmarksParams,
        CalibrateReferenceScaleParams,
        RenderOrthographicViewParams,
        CompareSilhouetteBoundsParams,
        ValidateSceneQualityParams,
        DetectOverlapsParams,
        ValidateSymmetryParams,
        CheckScaleConsistencyParams,
        GenerateQualityReportParams,
        SuggestModelImprovementsParams,
        PolishTopologyParams,
    ]
    for model in models:
        for field_name, info in model.model_fields.items():
            assert info.description, f"{model.__name__}.{field_name}"

    import_params = ImportReferenceImageParams(image_path="/tmp/front.png")
    assert import_params.view == "FRONT"
    assert import_params.scale == 1.0 and import_params.opacity == 0.45
    assert import_params.locked is True and import_params.location == (0.0, 0.0, 0.0)
    with pytest.raises(ValidationError):
        ImportReferenceImageParams(image_path="/tmp/front.png", scale=0.0)
    with pytest.raises(ValidationError):
        ImportReferenceImageParams(image_path="/tmp/front.png", opacity=1.5)
    with pytest.raises(ValidationError):
        SetupReferencePlanesParams(front=None, side=None, top=None)
    assert SetupReferencePlanesParams(front="front.png").scale == 5.0

    landmark = SetLandmarkParams(name="head", location=(1, 2, 3))
    assert landmark.category == "default" and landmark.create_empty is True
    assert landmark.metadata == {}
    with pytest.raises(ValidationError):
        SetLandmarkParams(name="head", location=(1, 2))
    measure = MeasureBetweenLandmarksParams(a="a", b="b")
    assert measure.a == "a" and measure.b == "b"
    assert "world" in MeasureBetweenLandmarksParams.model_fields["a"].description.lower()
    align = AlignObjectToLandmarksParams(
        object_name="Cube", source_landmark="a", target_landmark="b"
    )
    assert align.scale_to_distance is None
    align_fields = AlignObjectToLandmarksParams.model_fields
    assert "zero" in align_fields["scale_to_distance"].description.lower()
    calibrate = CalibrateReferenceScaleParams(
        landmark_a="a", landmark_b="b", real_distance=1.8
    )
    assert calibrate.objects is None or calibrate.objects == []
    assert "empty" in CalibrateReferenceScaleParams.model_fields["objects"].description.lower()
    render = RenderOrthographicViewParams()
    assert render.view == "FRONT" and render.render is False
    assert render.resolution == (1024.0, 1024.0) and render.ortho_scale is None
    with pytest.raises(ValidationError):
        RenderOrthographicViewParams(ortho_scale=0.0)
    compare = CompareSilhouetteBoundsParams(
        objects=["Cube"], expected_min=(-1, -1, 0), expected_max=(1, 1, 2)
    )
    assert compare.tolerance == 0.05
    with pytest.raises(ValidationError):
        CompareSilhouetteBoundsParams(
            objects=["Cube"], expected_min=(1, 0, 0), expected_max=(-1, 1, 1)
        )
    with pytest.raises(ValidationError):
        CompareSilhouetteBoundsParams(
            objects=["Cube"], expected_min=(0, 0, 0), expected_max=(1, 1, 1), tolerance=-1
        )

    quality = ValidateSceneQualityParams()
    assert quality.checks == ALL_CHECKS
    assert quality.tolerance == 0.001 and quality.max_vertices == 100_000
    assert ValidateSceneQualityParams(checks=None).checks is None
    with pytest.raises(ValidationError):
        ValidateSceneQualityParams(checks=["unknown_check"])
    overlaps = DetectOverlapsParams()
    assert overlaps.ignore_touching is True and overlaps.limit == 200
    with pytest.raises(ValidationError):
        DetectOverlapsParams(limit=0)
    symmetry = ValidateSymmetryParams(left_objects=["L"], right_objects=["R"])
    assert symmetry.axis == "X" and symmetry.tolerance == 0.05
    with pytest.raises(ValidationError):
        ValidateSymmetryParams(left_objects=[], right_objects=["R"])
    scale = CheckScaleConsistencyParams(objects=["Cube"], min_dimensions=(0.1, 0.1, 0.1))
    assert scale.max_dimensions is None
    with pytest.raises(ValidationError):
        CheckScaleConsistencyParams(objects=["Cube"])
    report = GenerateQualityReportParams()
    assert report.include_counts is True and report.include_issues is True
    suggest = SuggestModelImprovementsParams()
    assert suggest.target_quality == "production"
    polish = PolishTopologyParams()
    assert polish.merge_distance == 0.0001 and polish.keep_sharp is True
    assert polish.auto_smooth_angle == 30.0 and polish.remove_loose_edges is True
    with pytest.raises(ValidationError):
        PolishTopologyParams(auto_smooth_angle=181)
    with pytest.raises(ValidationError):
        PolishTopologyParams(merge_distance=-0.1)
