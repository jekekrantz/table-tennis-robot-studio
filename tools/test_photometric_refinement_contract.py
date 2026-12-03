import json
from pathlib import Path

import numpy as np
import pytest

from tools.photometric_refinement_contract import (
    ComponentDescriptor,
    DetectionResult,
    DetectionInput,
    ExposureSamples,
    FitUncertainty,
    GeometryEvaluation,
    ModelRegistry,
    ModelSpec,
    ParameterValue,
    ShapeSummary,
    appearance_basis_values,
    candidate_seed_from_cpp_fields,
    candidate_seed_from_signed_proposal,
    default_model_registry,
    load_synthetic_fixture,
    normalize_ggd_code_units,
    validate_profile_binding,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures/photometric-refinement/shared-contract-v1.json"


def test_synthetic_fixture_round_trips_and_keeps_timing_unavailable():
    profile, data, truth = load_synthetic_fixture(FIXTURE)
    restored = DetectionInput.from_dict(json.loads(json.dumps(data.to_dict())))

    assert profile.profile_id == data.capture_profile_id
    assert profile.image_encoding.domain == data.image_domain == "native"
    assert profile.timing.status == "unavailable"
    assert data.frame_metadata.timestamp_seconds is None
    assert data.frame_metadata.row_readout_seconds is None
    assert data.observation_policy.saturated_pixel_policy == "exclude"
    assert data.observation_policy.background_border_policy == "already-processed-observed"
    assert np.array_equal(restored.observed_code, data.observed_code)
    assert restored.candidate.center_xy == (52.3, 40.8)
    assert truth["centerXY"] == [52.0, 41.0]
    validate_profile_binding(data, profile)


def test_input_rejects_mismatched_array_shapes_and_bad_ggd():
    _, data, _ = load_synthetic_fixture(FIXTURE)
    with pytest.raises(ValueError, match="shape"):
        DetectionInput.from_dict({**data.to_dict(), "residualBeta": [[2.0]]})

    payload = data.to_dict()
    payload["residualAlphaCode"][0][0] = 0.0
    with pytest.raises(ValueError, match="positive"):
        DetectionInput.from_dict(payload)


def test_model_registry_keeps_presets_interchangeable_and_rejects_double_blur():
    registry = default_model_registry()
    assert registry.model_ids() == ("B0", "B1")
    assert registry.get("B0").basis_id == "sh0"
    assert registry.get("B1").exposure_id == "uniform-line-exact"

    with pytest.raises(ValueError, match="blur"):
        registry.register(ModelSpec(
            "invalid-affine-motion", "effective-affine-disk", "sh1",
            "uniform-line-exact", "identity", "locally-constant-observed-background",
            "identity", "background-ggd",
        ))

    registry.register_component("likelihood_id", ComponentDescriptor("custom-robust"))
    registry.register(ModelSpec(
        "custom-B0", "circle", "sh0", "none", "identity",
        "locally-constant-observed-background", "identity", "custom-robust",
    ))
    assert registry.get("custom-B0").likelihood_id == "custom-robust"


def test_profile_binding_checks_domain_and_profile_id():
    profile, data, _ = load_synthetic_fixture(FIXTURE)
    payload = data.to_dict()
    payload["captureProfileId"] = "another-profile"
    mismatch = DetectionInput.from_dict(payload)
    with pytest.raises(ValueError, match="does not match"):
        validate_profile_binding(mismatch, profile)

    payload["captureProfileId"] = profile.profile_id
    payload["imageDomain"] = "rectified"
    mismatch_domain = DetectionInput.from_dict(payload)
    with pytest.raises(ValueError, match="domains differ"):
        validate_profile_binding(mismatch_domain, profile)


def test_roi_outside_image_requires_invalid_padding_pixels():
    _, data, _ = load_synthetic_fixture(FIXTURE)
    payload = data.to_dict()
    payload["roi"]["originXY"] = [-1, 37]
    with pytest.raises(ValueError, match="outside the full image"):
        DetectionInput.from_dict(payload)

    payload = data.to_dict()
    payload["roi"]["scoringWindowXYXY"] = [1.5, 1, 8, 8]
    with pytest.raises(ValueError, match="coordinates must be integers"):
        DetectionInput.from_dict(payload)


def test_shape_matrix_convention_reports_area_equivalent_radius_and_axes():
    shape = ShapeSummary(((9.0, 0.0), (0.0, 4.0)))
    assert shape.area_equivalent_radius_px == pytest.approx(6.0 ** 0.5)
    assert shape.semi_axes_px == pytest.approx((3.0, 2.0))


def test_appearance_basis_order_sign_and_coverage_weighting():
    normal = (1 / 3**0.5, 1 / 3**0.5, 1 / 3**0.5)
    sh0 = appearance_basis_values(normal, "sh0", coverage=0.25)
    sh1 = appearance_basis_values(normal, "sh1", coverage=0.25)
    sh2 = appearance_basis_values(normal, "sh2", coverage=0.25)
    assert sh0 == pytest.approx((0.25,))
    assert sh1 == pytest.approx((0.25, *(0.25 / 3**0.5 for _ in range(3))))
    assert sh2[:4] == pytest.approx(sh1)
    assert sh2[4:7] == pytest.approx((1 / 12, 1 / 12, 1 / 12))
    assert sh2[7] == pytest.approx(0.0)
    assert sh2[8] == pytest.approx(0.0)
    assert GeometryEvaluation(0.25, normal, sh0).coverage == 0.25


def test_exposure_samples_and_versioned_result_fields():
    exposure = ExposureSamples((-0.5, 0.5), (0.5, 0.5), (-0.002, 0.002))
    assert sum(exposure.weights) == pytest.approx(1.0)
    local_only = ExposureSamples((-0.5, 0.0, 0.5), (0.25, 0.5, 0.25))
    assert local_only.time_offsets_seconds is None
    result = DetectionResult(
        center_xy=(52.0, 41.0), center_time_convention="exposure-midpoint-center-row",
        apparent_shape=ShapeSummary(((4.0, 0.0), (0.0, 4.0))),
        model_id="B0", camera_profile_id="synthetic-native-luma-v1", basis_id="sh0",
        parameters=(ParameterValue("radius", 2.0, "px", 0.1, 20.0),),
        objective_components={"data": 12.0, "prior": 0.0},
        background_only_nll=20.0, ball_data_nll=12.0, likelihood_improvement=8.0,
        uncertainty=FitUncertainty(rank=3, condition_number=1.1),
        exposure_displacement_xy=(0.0, 0.0), exposure_displacement_sign_status="zero",
    )
    serialized = result.to_dict()
    assert serialized["schema"] == "photometric-detection-result/v1"
    assert serialized["apparentShapeMatrixPx2"] == [[4.0, 0.0], [0.0, 4.0]]
    assert serialized["areaEquivalentRadiusPx"] == pytest.approx(2.0)
    assert serialized["semiAxesPx"] == pytest.approx([2.0, 2.0])
    assert serialized["exposureDisplacementSignStatus"] == "zero"


def test_existing_candidate_and_ggd_adapters_preserve_units_and_orientation():
    signed = candidate_seed_from_signed_proposal([10.0, 20.0, 6.0, 8.0, 31.0, 9.5])
    cpp = candidate_seed_from_cpp_fields(10.0, 20.0, 4.0, 8.0, 0.3, 5.0, polarity=-1)
    assert signed.center_xy == (10.0, 20.0)
    assert signed.extent_xy == (6.0, 8.0)
    assert cpp.extent_xy == (8.0, 4.0)
    assert cpp.orientation_radians == pytest.approx(0.3)
    assert cpp.polarity == -1

    ggd = normalize_ggd_code_units([-2.55, 2.55], [2.55, 5.1], [1.0, 2.0])
    assert ggd.residual_location_code == pytest.approx([-0.01, 0.01])
    assert ggd.residual_alpha_code == pytest.approx([0.01, 0.02])
    assert ggd.residual_beta == pytest.approx([1.0, 2.0])
