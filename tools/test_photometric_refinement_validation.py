"""Acceptance tests for independent photometric-refinement truth and harness."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from tools.photometric_refinement_validation.benchmark import (
    CandidateBaselineRefiner,
    MODEL_PRESETS,
    SPLIT_MANIFEST,
    model_matrix,
    random_suite,
    ranking_metrics,
    run_benchmark,
    smoke_suite,
    summarize_rows,
    write_report,
)
from tools.photometric_refinement_validation.truth import (
    FixtureSpec,
    gaussian_psf_kernel,
    make_fixture,
    _ggd_sample,
    save_fixture,
)


def _weighted_moments(weights: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    yy, xx = np.indices(weights.shape, dtype=np.float64)
    total = float(np.sum(weights))
    center = np.asarray([np.sum(weights * xx) / total, np.sum(weights * yy) / total])
    delta_x, delta_y = xx - center[0], yy - center[1]
    covariance = np.asarray([
        [np.sum(weights * delta_x * delta_x), np.sum(weights * delta_x * delta_y)],
        [np.sum(weights * delta_x * delta_y), np.sum(weights * delta_y * delta_y)],
    ]) / total
    return total, center, covariance


def test_static_disk_truth_recovers_analytic_area_center_and_second_moment():
    radius = 10.0
    spec = FixtureSpec(
        case_id="analytic-disk", patch_width=96, patch_height=96,
        diameter_px=2.0 * radius, background_kind="flat", background_level=0.2,
        ball_contrast=0.6, appearance_order=0,
        psf_covariance_px2=((0.0, 0.0), (0.0, 0.0)),
        noise_alpha_code=0.0, background_replicates=0,
    )
    fixture = make_fixture(spec, seed=1101, supersample=16)
    area, center, covariance = _weighted_moments(fixture.arrays["effectiveCoverage"])

    assert area == pytest.approx(math.pi * radius ** 2, abs=0.25)
    assert center == pytest.approx([47.5, 47.5], abs=1e-3)
    assert covariance == pytest.approx(np.eye(2) * (radius ** 2 / 4.0), abs=0.1)


def test_motion_second_moment_adds_uniform_line_segment_covariance():
    displacement = np.asarray([2.4, -1.6])
    spec = FixtureSpec(
        case_id="analytic-motion", diameter_px=18.0, background_kind="flat",
        ball_contrast=0.4, appearance_order=0,
        displacement_px=tuple(displacement), exposure_samples=25,
        psf_covariance_px2=((0.0, 0.0), (0.0, 0.0)), noise_alpha_code=0.0,
        background_replicates=0,
    )
    fixture = make_fixture(spec, seed=1111, supersample=12)
    _, center, covariance = _weighted_moments(fixture.arrays["effectiveCoverage"])
    radius = spec.diameter_px / 2.0
    expected = np.eye(2) * (radius * radius / 4.0) + np.outer(displacement, displacement) / 12.0
    assert center == pytest.approx(fixture.truth["parameterTruth"]["centerLocalXY"], abs=0.03)
    assert covariance == pytest.approx(expected, abs=0.12)


def test_exposure_mixture_is_formed_in_linear_light_before_nonlinear_response():
    spec = FixtureSpec(
        case_id="gamma-mixture", patch_width=96, patch_height=96,
        diameter_px=20.0, background_kind="flat", background_level=0.2,
        ball_contrast=0.6, appearance_order=0,
        displacement_px=(2.3, 1.1), exposure_samples=13,
        response_gamma=0.55, response_offset=0.01, quantization_bits=16,
        psf_covariance_px2=((0.0, 0.0), (0.0, 0.0)), noise_alpha_code=0.0,
        background_replicates=0,
    )
    fixture = make_fixture(spec, seed=1201, supersample=16)
    coverage = fixture.arrays["effectiveCoverage"]
    y, x = np.argwhere((coverage > 0.1) & (coverage < 0.9))[0]
    bg_linear = float(fixture.arrays["backgroundLinear"][y, x])
    mixture_linear = (1.0 - coverage[y, x]) * bg_linear + coverage[y, x] * 0.8
    expected_code_unquantized = spec.response_offset + mixture_linear ** spec.response_gamma
    levels = (1 << spec.quantization_bits) - 1
    expected_code = round(expected_code_unquantized * levels) / levels
    encoded_endpoint_blend = (
        (1.0 - coverage[y, x]) * (spec.response_offset + bg_linear ** spec.response_gamma)
        + coverage[y, x] * (spec.response_offset + 0.8 ** spec.response_gamma)
    )

    assert fixture.arrays["observedLinear"][y, x] == pytest.approx(mixture_linear, abs=1e-6)
    assert fixture.arrays["observedCodeClean"][y, x] == pytest.approx(expected_code, abs=1.0 / levels)
    assert abs(expected_code - encoded_endpoint_blend) > 0.01


def test_psf_kernel_is_normalized_and_preserves_a_constant_field():
    covariance = np.asarray([[1.2, 0.23], [0.23, 0.7]])
    kernel = gaussian_psf_kernel(covariance, supersample=5)
    assert kernel.ndim == 2 and kernel.shape[0] % 2 == 1 and kernel.shape[1] % 2 == 1
    assert float(kernel.sum()) == pytest.approx(1.0, abs=1e-14)
    fixture = make_fixture(FixtureSpec(
        case_id="constant-field", background_kind="flat", background_level=0.36,
        ball_present=False, psf_covariance_px2=((1.0, 0.0), (0.0, 1.0)),
        noise_alpha_code=0.0, background_replicates=0,
    ), seed=1202, supersample=5)
    assert fixture.arrays["backgroundLinear"] == pytest.approx(0.36, abs=1e-6)


def test_spatial_integration_converges_as_supersampling_increases():
    spec = FixtureSpec(
        case_id="convergence", diameter_px=9.7,
        subpixel_center_xy=(0.21, -0.37), background_kind="flat",
        background_level=0.37, ball_contrast=-0.28, appearance_order=0,
        psf_covariance_px2=((0.0, 0.0), (0.0, 0.0)), noise_alpha_code=0.0,
        background_replicates=0,
    )
    images = {factor: make_fixture(spec, 1301, factor).arrays["observedLinear"]
              for factor in (2, 4, 8, 16, 24)}
    reference = images[24]
    errors = {factor: float(np.sqrt(np.mean((images[factor] - reference) ** 2)))
              for factor in (2, 4, 8, 16)}
    assert errors[8] < errors[4] < errors[2]
    assert errors[16] < errors[8]
    assert errors[16] < 2e-4


def test_exposure_time_integration_converges_as_sample_count_increases():
    base = FixtureSpec(
        case_id="temporal-convergence", diameter_px=8.0,
        displacement_px=(5.1, 2.2), exposure_samples=63,
        background_kind="flat", background_level=0.4, ball_contrast=0.3,
        appearance_order=0, psf_covariance_px2=((0.0, 0.0), (0.0, 0.0)),
        noise_alpha_code=0.0, background_replicates=0,
    )
    reference = make_fixture(base, seed=1351, supersample=8).arrays["observedLinear"]
    errors = {}
    for samples in (1, 3, 7, 15, 31):
        spec = FixtureSpec(**{**base.__dict__, "exposure_samples": samples})
        image = make_fixture(spec, seed=1351, supersample=8).arrays["observedLinear"]
        errors[samples] = float(np.sqrt(np.mean((image - reference) ** 2)))
    assert errors[7] < errors[3] < errors[1]
    assert errors[15] < errors[7]
    assert errors[31] < errors[15]


def test_generation_is_deterministic_and_emits_contract_shaped_mock_input(tmp_path):
    spec = FixtureSpec(case_id="deterministic", rolling_shutter_span_exposure=0.5,
                       displacement_px=(3.0, 1.0), background_kind="edge")
    left = make_fixture(spec, seed=1401, supersample=4)
    right = make_fixture(spec, seed=1401, supersample=4)
    for key in left.arrays:
        np.testing.assert_array_equal(left.arrays[key], right.arrays[key])
    image = left.detection_input["observedCode"]
    assert image.shape == (spec.patch_height, spec.patch_width)
    assert left.detection_input["backgroundAlphaCode"].shape == image.shape
    assert left.detection_input["backgroundBeta"].shape == image.shape
    assert left.detection_input["validMask"].shape == image.shape
    assert left.detection_input["roiOriginXY"] == list(spec.roi_origin_xy)
    assert left.detection_input["imageDomain"] == "rectified-luma-normalized-code"
    assert left.camera_profile["status"] == "mock"
    assert left.truth["status"] == "synthetic-mock"
    assert left.arrays["backgroundReplicatesCode"].shape == (
        spec.background_replicates, spec.patch_height, spec.patch_width
    )
    fixture_path, metadata_path = save_fixture(left, tmp_path / "fixture.npz")
    assert fixture_path.exists() and metadata_path.exists()
    metadata = json.loads(metadata_path.read_text())
    assert metadata["truth"]["schemaVersion"] == "photometric-synthetic-truth-v1"
    with np.load(fixture_path, allow_pickle=False) as data:
        np.testing.assert_array_equal(data["observedCode"], image)


def test_generated_ggd_noise_matches_declared_scale_and_shape_convention():
    alpha_value, beta_value = 0.02, 1.5
    alpha = np.full(120_000, alpha_value, dtype=np.float64)
    beta = np.full_like(alpha, beta_value)
    samples = _ggd_sample(np.random.default_rng(1402), alpha, beta)
    expected_variance = alpha_value ** 2 * math.gamma(3.0 / beta_value) / math.gamma(1.0 / beta_value)
    assert float(np.mean(samples)) == pytest.approx(0.0, abs=1.5e-4)
    assert float(np.var(samples)) == pytest.approx(expected_variance, rel=0.035)


def test_unavailable_profile_does_not_expose_truth_calibration_parameters():
    fixture = make_fixture(FixtureSpec(
        case_id="no-calibration-leak", calibration_available=False,
        response_gamma=0.83, psf_covariance_px2=((1.3, 0.0), (0.0, 0.8)),
        rolling_shutter_span_exposure=0.7,
    ), seed=1451, supersample=3)
    assert fixture.camera_profile["status"] == "unavailable"
    assert fixture.camera_profile["response"]["gamma"] is None
    assert fixture.camera_profile["psf"]["covariancePx2"] is None
    assert fixture.camera_profile["noise"]["id"] is None
    assert fixture.detection_input["frameMetadata"]["rollingShutterSpanExposure"] is None
    assert fixture.truth["parameterTruth"]["response"]["gamma"] == pytest.approx(0.83)


def test_random_seed_groups_are_fixed_disjoint_and_generators_reproduce():
    dev_a = random_suite(12, "development")
    dev_b = random_suite(12, "development")
    heldout = random_suite(12, "heldout")
    assert [seed for _, seed in dev_a] == [seed for _, seed in dev_b]
    assert {seed for _, seed in dev_a}.isdisjoint({seed for _, seed in heldout})
    assert SPLIT_MANIFEST["developmentSeeds"] == [51031, 51047, 51059]
    assert SPLIT_MANIFEST["heldOutSeeds"] == [91009, 91027, 91039]
    for (a, seed_a), (b, seed_b) in zip(dev_a, dev_b):
        assert seed_a == seed_b
        assert a == b
    assert set(MODEL_PRESETS) == {"B0", "B1", "B2", "B3", "B4", "B5"}
    from tools.photometric_refinement_validation.benchmark import one_factor_ablation_matrix
    ablations = one_factor_ablation_matrix()
    assert any(item["modelId"] == "ablate-shape-motion-affine-plus-line-strong-prior"
               for item in ablations)
    assert any(item.get("ablationFactor") == "initialization" for item in ablations)


def test_mock_baseline_reports_candidate_seed_error_and_hard_negatives():
    spec = FixtureSpec(case_id="candidate-baseline", candidate_offset_xy=(0.7, -0.4),
                       noise_alpha_code=0.0, background_replicates=0)
    fixture = make_fixture(spec, seed=1501, supersample=3)
    models = model_matrix(["candidate-baseline"])
    mock_result = CandidateBaselineRefiner().refine(
        fixture.detection_input, fixture.camera_profile, models[0], {}
    )
    candidate_radius = fixture.detection_input["candidateRadiusPx"]
    assert mock_result["apparentShapeMatrix"] == [
        [candidate_radius ** 2, 0.0], [0.0, candidate_radius ** 2]
    ]
    rows, summary = run_benchmark([fixture], CandidateBaselineRefiner(), models, "development")
    assert rows[0]["backend"] == "candidate-seed-baseline-not-fitted"
    assert rows[0]["mock"] is True
    assert rows[0]["centerErrorXpx"] == pytest.approx(0.7)
    assert rows[0]["centerErrorYpx"] == pytest.approx(-0.4)
    assert summary["byModel"]["candidate-baseline"]["centerErrorNormPx"]["count"] == 1
    assert summary["modelStatus"]["candidate-baseline"]["status"] == "mock-adapter-only"
    assert summary["pareto"]["status"] == "no production model comparison yet"

    hard_negative = make_fixture(FixtureSpec(case_id="hard-negative", ball_present=False,
                                             noise_alpha_code=0.0, background_replicates=0),
                                 seed=1502, supersample=3)
    negative_rows, negative_summary = run_benchmark(
        [hard_negative], CandidateBaselineRefiner(), models, "development"
    )
    assert negative_rows[0]["ballPresent"] is False
    assert negative_rows[0]["centerErrorNormPx"] is None
    assert negative_summary["byModel"]["candidate-baseline"]["hardNegativeCount"] == 1


def test_refiner_result_adapter_scores_predictions_nll_and_uncertainty():
    fixture = make_fixture(FixtureSpec(case_id="result-adapter", candidate_offset_xy=(0.7, -0.4),
                                        noise_alpha_code=0.004, background_replicates=2),
                           seed=1551, supersample=3)

    class ArrayRefiner:
        def refine(self, detection_input, camera_profile, model_spec, options):
            radius = float(detection_input["candidateRadiusPx"])
            return {
                "centerXY": detection_input["candidateCenterXY"],
                "areaEquivalentRadiusPx": radius,
                "semiAxesPx": [radius, radius],
                "exposureDisplacementXYPx": [0.0, 0.0],
                "predictedCode": detection_input["backgroundLocationCode"],
                "effectiveCoverage": np.zeros_like(detection_input["observedCode"]),
                "fitScore": 0.25,
                "fitSuccess": True,
                "objectiveComponents": {"imageNll": 1.2},
                "fitDiagnostics": {"success": True, "evaluations": 7},
                "uncertainty": {"status": "estimated", "rank": 2,
                                "conditionNumber": 2.0,
                                "centerCovariancePx2": [[1.0, 0.0], [0.0, 1.0]]},
                "fallbackFlags": [],
            }

    rows, summary = run_benchmark([fixture], ArrayRefiner(), model_matrix(["B1"]), "development")
    row = rows[0]
    assert row["fitSuccess"] is True
    assert row["evaluationCount"] == 7
    assert row["photometricRmseCode"] is not None
    assert row["coverageRmse"] is not None
    assert row["nll"]["all"] > 0
    assert row["uncertainty"]["ellipseCoverage"]["95"] is True
    assert row["covarianceRank"] == 2
    assert row["calibrationFallbackFlags"] == []
    assert summary["byModel"]["B1"]["fitSuccessCount"] == 1


def test_ranking_metrics_are_not_probability_calibration_and_report_writes_json_csv(tmp_path):
    ranked = ranking_metrics(np.asarray([0.1, 0.8, 0.2, 0.9]), np.asarray([False, True, False, True]))
    assert ranked["rocAuc"] == pytest.approx(1.0)
    assert ranked["averagePrecision"] == pytest.approx(1.0)
    assert ranked["calibratedProbability"] is False
    report_rows = [{"modelId": "mock", "ballPresent": True,
                    "centerErrorNormPx": 0.1, "centerErrorXpx": 0.1,
                    "centerErrorYpx": 0.0, "radiusErrorPx": 0.2,
                    "unsignedBlurErrorPx": 0.0, "runtimeSeconds": 0.001,
                    "evaluationCount": 3, "fitSuccess": True,
                    "detectionScore": 0.8, "diameterPx": 8.0,
                    "blurToDiameter": 0.2, "contrast": 0.3,
                    "backgroundEdge": False, "backgroundKind": "flat",
                    "noiseFamily": "ggd", "responseGamma": 1.0}]
    summary = summarize_rows(report_rows)
    assert summary["detectionRanking"]["status"].startswith("unavailable")
    json_path, csv_path = write_report(tmp_path / "report", report_rows, summary, {"suite": "test"})
    assert json.loads(json_path.read_text())["schemaVersion"] == "photometric-refinement-benchmark-v1"
    assert "modelId" in csv_path.read_text()


def test_smoke_matrix_covers_large_motion_and_hard_negative_families():
    cases = smoke_suite()
    assert any(np.linalg.norm(spec.displacement_px) > spec.diameter_px for spec, _ in cases)
    assert any(not spec.ball_present and spec.background_kind == "edge" for spec, _ in cases)
    assert any(spec.ball_contrast < 0 for spec, _ in cases)
    assert any(spec.ball_contrast > 0 for spec, _ in cases)
    assert any(not spec.calibration_available for spec, _ in cases)
    assert any(spec.center_offset_from_patch_center_xy[0] < -20 for spec, _ in cases)
    assert any(spec.response_gain > 1.0 for spec, _ in cases)
    assert any(spec.perspective_distance_over_radius is not None for spec, _ in cases)
