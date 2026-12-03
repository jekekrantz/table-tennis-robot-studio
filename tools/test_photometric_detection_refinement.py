"""Synthetic interface tests for the modular detection refiner."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from tools.photometric_detection_refinement import (
    DetectionInput,
    ParameterSpec,
    _initial_hypotheses,
    _marginal_geometry_information,
    refine,
    solve_fixed_ggd_appearance,
    solve_linear_gaussian_appearance,
)


class MockRenderer:
    def __init__(self):
        self.candidate_displacements = []

    def render(self, input, camera, model, state, flags):
        observed = np.asarray(input.observed_code, dtype=np.float64)
        background = np.broadcast_to(np.asarray(input.background_location_code, dtype=np.float64), observed.shape)
        if flags.get("background_only"):
            return {"predicted_code": background.copy(), "effective_coverage": np.zeros_like(background),
                    "support_complete": True, "diagnostics": {"backgroundOnly": True}}
        geometry = state["geometry"]
        cy, cx = np.indices(observed.shape, dtype=np.float64)
        cx += input.roi_origin_xy[0]
        cy += input.roi_origin_xy[1]
        radius = geometry["radius_px"]
        contrast = state["appearance"]["contrast"]
        if getattr(model, "flat", False):
            coverage = np.zeros_like(background)
            contrast = 0.0
        if "exposure" in state:
            displacement = (state["exposure"].get("displacement_x", 0.0),
                            state["exposure"].get("displacement_y", 0.0))
            self.candidate_displacements.append(displacement)
            coverage_samples = []
            for time_fraction in np.linspace(-.5, .5, 9):
                distance = np.hypot(cx - (geometry["center_x"] + time_fraction * displacement[0]),
                                    cy - (geometry["center_y"] + time_fraction * displacement[1]))
                z = np.clip((distance - radius) * 4.0, -40, 40)
                coverage_samples.append(1.0 / (1.0 + np.exp(z)))
            coverage = np.mean(coverage_samples, axis=0)
        else:
            displacement = None
            distance = np.hypot(cx - geometry["center_x"], cy - geometry["center_y"])
            z = np.clip((distance - radius) * 4.0, -40, 40)
            coverage = 1.0 / (1.0 + np.exp(z))
        return {"predicted_code": background + contrast * coverage,
                "predicted_without_appearance": background,
                "basis_images": coverage[..., None],
                "effective_coverage": coverage, "support_complete": True,
                "diagnostics": {"coveragePixels": int(np.count_nonzero(coverage > .01)),
                                "displacement": displacement}}


class MockLikelihood:
    def __init__(self):
        self.sample_counts = []

    def evaluate(self, input, render, camera, config):
        observed = np.asarray(input.observed_code, dtype=np.float64)
        predicted = np.asarray(render["predicted_code"], dtype=np.float64)
        alpha = np.broadcast_to(np.asarray(input.background_alpha_code, dtype=np.float64), observed.shape)
        beta = np.broadcast_to(np.asarray(input.background_beta, dtype=np.float64), observed.shape)
        mask = config["scoring_mask"]
        residual = observed[mask] - predicted[mask]
        a = alpha[mask]
        b = beta[mask]
        nll = np.log(2.0) + np.log(a) + np.vectorize(math.lgamma)(1.0 / b) - np.log(b)
        nll += np.power(np.abs(residual) / a, b)
        self.sample_counts.append(int(np.count_nonzero(mask)))
        assert config["objective"] == "full_normalized_nll"
        assert config["fixed_sample_count"] == int(np.count_nonzero(mask))
        return {"nll": float(np.sum(nll)),
                "diagnostics": {"sampleCount": int(np.count_nonzero(mask)),
                                "nllPerPixel": float(np.mean(nll))}}


class MockModel:
    model_id = "mock-smooth-disk-v1"
    basis_id = "mock-sh0"

    def __init__(self, *, motion=False, clipped=False, analytic_gradient=False, profile=False,
                 profile_family="fixed_gaussian"):
        self.renderer = MockRenderer()
        self.likelihood = MockLikelihood()
        self.motion = motion
        self.clipped = clipped
        self.profile = profile
        self.profile_family = profile_family
        self.flat = False
        if analytic_gradient:
            # Test that the callback route is selected and its physical
            # parameter gradients are composed with Gaussian prior gradients.
            self.objective_gradient = self._gradient

    def _gradient(self, input, camera, model, state, render, likelihood, values, specs):
        # A finite-difference reference in the test fixture exercises the
        # analytic-provider interface without pretending to test renderer AD.
        gradient = {}
        for spec in specs:
            step = 1e-4 * max(1.0, abs(values[spec.name]))
            plus = dict(values); minus = dict(values)
            plus[spec.name] += step; minus[spec.name] -= step
            pstate = self.state_with_parameters(state, plus)
            mstate = self.state_with_parameters(state, minus)
            prender = self.renderer.render(input, camera, self, pstate, {})
            mrender = self.renderer.render(input, camera, self, mstate, {})
            pvalue = self.likelihood.evaluate(input, prender, camera,
                                              {"scoring_mask": input.score_mask(),
                                               "fixed_sample_count": np.count_nonzero(input.score_mask()),
                                               "objective": "full_normalized_nll"})["nll"]
            mvalue = self.likelihood.evaluate(input, mrender, camera,
                                              {"scoring_mask": input.score_mask(),
                                               "fixed_sample_count": np.count_nonzero(input.score_mask()),
                                               "objective": "full_normalized_nll"})["nll"]
            gradient[spec.name] = (pvalue - mvalue) / (2 * step)
        return gradient

    def support_bounds(self, input, camera):
        height, width = np.asarray(input.observed_code).shape
        ox, oy = input.roi_origin_xy
        if self.clipped:
            return ox - 1, oy, ox + width, oy + height
        return ox, oy, ox + width, oy + height

    def center_bounds(self, input, camera):
        return input.candidate_center_bounds_xy

    def initial_state(self, input, camera, seed):
        center = seed["center_xy"]
        contrast = 0.11 * (seed["polarity"] if seed["polarity"] else 1)
        state = {"geometry": {"center_x": float(center[0]), "center_y": float(center[1]),
                               "radius_px": float(seed["radius_px"] or input.candidate_radius_px or 4.5)},
                 "appearance": {"contrast": contrast}}
        if self.motion:
            state["exposure"] = {"displacement_x": 0.0, "displacement_y": 0.0}
        return state

    def parameter_schema(self, input, camera, state):
        xmin, ymin, xmax, ymax = input.candidate_center_bounds_xy
        radius_lo, radius_hi = input.candidate_radius_bounds_px
        result = [
            ParameterSpec("geometry.center_x", state["geometry"]["center_x"], xmin, xmax,
                          scale=1.0, block="geometry"),
            ParameterSpec("geometry.center_y", state["geometry"]["center_y"], ymin, ymax,
                          scale=1.0, block="geometry"),
            ParameterSpec("geometry.radius_px", state["geometry"]["radius_px"], radius_lo, radius_hi,
                          scale=.2, block="geometry", transform="log"),
            ParameterSpec("appearance.contrast", state["appearance"]["contrast"], -.25, .25,
                          scale=.08, block="appearance", profiled=self.profile),
        ]
        if self.motion:
            result.extend([
                ParameterSpec("exposure.displacement_x", state["exposure"]["displacement_x"], -8, 8,
                              scale=1.0, block="exposure"),
                ParameterSpec("exposure.displacement_y", state["exposure"]["displacement_y"], -8, 8,
                              scale=1.0, block="exposure"),
            ])
        return result

    def profiled_appearance_parameters(self, input, camera):
        return ["appearance.contrast"]

    def appearance_system(self, input, camera, model, state, render, score_mask):
        observed = np.asarray(input.observed_code, dtype=np.float64)
        alpha = np.broadcast_to(np.asarray(input.background_alpha_code, dtype=np.float64), observed.shape)
        system = {"family": self.profile_family, "response_family": "identity",
                  "linear_in_appearance": True,
                  "design_matrix": np.asarray(render["basis_images"])[score_mask].reshape(-1, 1),
                  "target": observed[score_mask] - np.asarray(input.background_location_code)[score_mask],
                  "parameter_names": ["appearance.contrast"]}
        if self.profile_family == "fixed_gaussian":
            system["weights"] = 2.0 / np.square(alpha[score_mask])
        else:
            system["alpha"] = alpha[score_mask]
            system["beta"] = np.broadcast_to(np.asarray(input.background_beta), observed.shape)[score_mask]
        return system

    @staticmethod
    def state_with_parameters(state, values):
        result = {key: dict(value) if isinstance(value, dict) else value for key, value in state.items()}
        for path, value in values.items():
            block, name = path.split(".", 1)
            result.setdefault(block, {})[name] = float(value)
        return result


def make_case(contrast=.14, *, scoring_window=None, motion=False, motion_displacement=(0.0, 0.0)):
    height = width = 41
    origin = (40, 50)
    background = np.full((height, width), 0.4, dtype=np.float64)
    truth = {"geometry": {"center_x": 60.35, "center_y": 70.15, "radius_px": 4.35},
             "appearance": {"contrast": float(contrast)}}
    if motion:
        truth["exposure"] = {"displacement_x": float(motion_displacement[0]),
                              "displacement_y": float(motion_displacement[1])}
    placeholder = DetectionInput(
        observed_code=background.copy(), background_location_code=background,
        background_alpha_code=np.full_like(background, .012), background_beta=np.full_like(background, 2.0),
        valid_mask=np.ones_like(background, dtype=bool), roi_origin_xy=origin,
        full_image_size=(1280, 720), candidate_center_xy=(58.0, 69.0), image_domain="rectified",
        code_representation="normalized_code", color_space="luma-code",
        original_bit_depth=8, quantization_step=1.0 / 255.0, clipping_bounds=(0.0, 1.0),
        scoring_window=scoring_window,
        candidate_center_bounds_xy=(55.0, 55.0, 66.0, 79.0),
        candidate_radius_px=4.5, candidate_radius_bounds_px=(3.0, 6.0),
        capture_profile_id="synthetic-test-profile")
    model = MockModel(motion=motion)
    rendered = model.renderer.render(placeholder, None, model, truth, {})
    rng = np.random.default_rng(42)
    # Small fixed noise keeps the exact conditional-GGD objective smooth while
    # preserving a deterministic and known geometry target.
    observed = rendered["predicted_code"] + rng.normal(0.0, .0025, size=background.shape)
    placeholder.observed_code = observed
    return placeholder, model, truth


def test_shared_contract_mapping_uses_explicit_coordinate_and_code_metadata():
    plane = np.full((2, 2), .4, dtype=np.float64)
    detection = DetectionInput.from_mapping({
        "observedCode": plane, "backgroundLocationCode": plane,
        "backgroundAlphaCode": np.full_like(plane, .02), "backgroundBeta": np.full_like(plane, 2.0),
        "validMask": np.ones_like(plane, dtype=bool), "roiOriginXY": (0, 0),
        "fullImageSize": (2, 2), "candidateCenterXY": (.5, .5), "imageDomain": "native",
        "codeRepresentation": "normalized_code", "colorSpace": "luma-code",
        "originalBitDepth": 10, "quantizationStep": 1.0 / 1023.0,
    })
    assert detection.image_domain == "native"
    assert detection.original_bit_depth == 10
    assert detection.quantization_step == pytest.approx(1.0 / 1023.0)
    np.testing.assert_array_equal(detection.arrays()[0], plane)


@pytest.mark.parametrize("contrast", [.14, -.13])
def test_refine_recovers_center_radius_for_both_signed_contrasts(contrast):
    detection, model, truth = make_case(contrast)
    result = refine(detection, camera=None, model=model, options={
        "optimizer": "l-bfgs-b", "max_evaluations": 500,
        "max_seed_hypotheses": 6, "compute_uncertainty": False,
    })

    assert result.status == "feasible"
    assert result.center_xy == pytest.approx((truth["geometry"]["center_x"],
                                               truth["geometry"]["center_y"]), abs=.2)
    assert result.area_equivalent_radius_px == pytest.approx(truth["geometry"]["radius_px"], abs=.25)
    assert result.ball_data_nll < result.background_only_nll
    assert result.likelihood_improvement > 0
    assert result.basis_id == "mock-sh0"
    assert result.calibration_fallback_flags == []
    assert result.shape_interpretation == "provider-defined"
    assert result.diagnostics["image_domain"] == "rectified"
    assert result.diagnostics["original_bit_depth"] == 8


def test_seed_generator_retains_positive_and_negative_residual_modes():
    height, width = 30, 40
    background = np.full((height, width), 0.4)
    observed = background.copy()
    observed[8:13, 7:12] += 0.25
    observed[17:22, 27:32] -= 0.25
    detection = DetectionInput(
        observed, background, np.full_like(background, .02), np.full_like(background, 2.0),
        np.ones_like(background, dtype=bool), (0, 0), (40, 30), (19.0, 14.0),
        candidate_center_bounds_xy=(0.0, 0.0, 39.0, 29.0))
    seeds = _initial_hypotheses(detection, observed, background,
                                np.full_like(background, .02), np.full_like(background, 2.0),
                                np.ones_like(background, dtype=bool),
                                type("O", (), {"seed_surprise_threshold_nats": 1.0,
                                               "max_seed_hypotheses": 12})(),
                                object(), None)

    assert {seed.polarity for seed in seeds} >= {-1, 0, 1}
    assert any(seed.center_xy[0] < 15 for seed in seeds if seed.polarity == 1)
    assert any(seed.center_xy[0] > 25 for seed in seeds if seed.polarity == -1)


def test_scoring_window_is_fixed_and_result_serializes_versioned_schema():
    detection, model, _ = make_case(scoring_window=(4, 5, 37, 36))
    expected_count = int(np.count_nonzero(detection.score_mask()))
    result = refine(detection, None, model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 3,
                                             "compute_uncertainty": False})

    assert all(count == expected_count for count in model.likelihood.sample_counts)
    assert result.diagnostics["fixed_sample_count"] == expected_count
    payload = json.loads(result.to_json())
    assert payload["schema_version"] == "detection-result-v1"
    assert payload["diagnostics"]["likelihood_improvement_is_probability"] is False


def test_explicit_free_blur_parameters_start_away_from_zero():
    detection, model, _ = make_case(motion=True)
    model.motion = True
    # Ensure this is an explicit zero blur seed; the refiner must use provider
    # parameter bounds for a deterministic nonzero initialization.
    detection.candidate_blur_displacement_xy = (0.0, 0.0)
    model.renderer.candidate_displacements.clear()
    result = refine(detection, None, model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                             "max_evaluations": 100, "compute_uncertainty": False})

    candidate_starts = [value for value in model.renderer.candidate_displacements if value is not None]
    assert candidate_starts
    assert np.linalg.norm(candidate_starts[0]) > 0.5
    assert result.diagnostics["seed_count"] == 1


def test_joint_fit_recovers_symmetric_motion_displacement_up_to_sign():
    truth_displacement = np.asarray([2.0, -1.0])
    detection, model, truth = make_case(motion=True, motion_displacement=truth_displacement)
    model.renderer.candidate_displacements.clear()
    result = refine(detection, None, model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                             "max_evaluations": 800, "compute_uncertainty": False})

    assert result.status == "feasible"
    assert result.center_xy == pytest.approx((truth["geometry"]["center_x"],
                                               truth["geometry"]["center_y"]), abs=.4)
    assert result.exposure_displacement_xy is not None
    fitted = np.asarray(result.exposure_displacement_xy)
    assert min(np.linalg.norm(fitted - truth_displacement),
               np.linalg.norm(fitted + truth_displacement)) < .55
    assert "symmetric_exposure_displacement_sign_ambiguous" in result.quality_flags


def test_support_that_would_be_clipped_returns_insufficient_support():
    detection, model, _ = make_case()
    model.clipped = True
    result = refine(detection, None, model, {"compute_uncertainty": False})
    assert result.status == "insufficient_support"
    assert "ROI" in result.diagnostics["reason"]


def test_invalid_background_noise_parameters_are_separate_from_rejection():
    detection, model, _ = make_case()
    detection.background_alpha_code = np.zeros_like(detection.observed_code)
    result = refine(detection, None, model)
    assert result.status == "invalid"
    assert result.validity == "invalid"


def test_uncertainty_reports_marginal_geometry_and_its_calibration_limit():
    detection, model, _ = make_case()
    model.local_gauss_newton_information = lambda input, camera, model, state, render, likelihood, values, specs: {
        "parameter_names": [spec.name for spec in specs],
        "information": np.eye(len(specs), dtype=np.float64) * 5.0,
    }
    result = refine(detection, None, model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 2,
                                             "max_evaluations": 400, "compute_uncertainty": True,
                                             "uncertainty_max_evaluations": 256})

    assert result.uncertainty["status"] in ("ok", "partially_supported")
    assert result.uncertainty["calibrated"] is False
    assert result.uncertainty["data_only"]["parameter_names"] == [
        "geometry.center_x", "geometry.center_y", "geometry.radius_px"]
    assert len(result.uncertainty["data_only"]["covariance"]) == 3
    assert result.uncertainty["gauss_newton_comparison"]["status"] == "compared"


def test_rank_aware_information_flags_a_weak_geometric_direction_without_damping():
    specs = [ParameterSpec("geometry.center_x", 0., -10, 10, block="geometry"),
             ParameterSpec("geometry.center_y", 0., -10, 10, block="geometry")]
    information = np.asarray([[1.0, 1.0], [1.0, 1.0]])
    result = _marginal_geometry_information(information, [0, 1], specs, 1e-8)
    assert result["rank"] == 1
    assert len(result["weak_directions"]) == 1
    assert result["non_psd"] is False
    assert np.isfinite(np.asarray(result["covariance"])).all()


def test_provider_gradient_path_runs_with_bounded_lbfgsb():
    detection, _, truth = make_case()
    model = MockModel(analytic_gradient=True)
    result = refine(detection, None, model, {"optimizer": "auto", "max_seed_hypotheses": 1,
                                             "max_evaluations": 400, "compute_uncertainty": False})
    assert result.diagnostics["optimizer"] == "L-BFGS-B"
    assert result.center_xy == pytest.approx((truth["geometry"]["center_x"],
                                               truth["geometry"]["center_y"]), abs=.3)


def test_powell_and_lbfgsb_minimize_the_same_true_objective():
    results = []
    for optimizer in ("powell", "l-bfgs-b"):
        detection, _, truth = make_case(.14)
        result = refine(detection, None, MockModel(), {"optimizer": optimizer,
                            "max_seed_hypotheses": 1, "max_evaluations": 400,
                            "compute_uncertainty": False})
        assert result.status == "feasible"
        assert result.center_xy == pytest.approx((truth["geometry"]["center_x"],
                                                   truth["geometry"]["center_y"]), abs=.25)
        results.append(result)
    assert results[0].ball_data_nll == pytest.approx(results[1].ball_data_nll, abs=.05)


def test_budget_exhaustion_returns_best_feasible_state_and_stop_reason():
    detection, model, _ = make_case()
    result = refine(detection, None, model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                             "max_evaluations": 1, "compute_uncertainty": False})
    assert result.status == "nonconverged"
    assert result.validity == "best_feasible_state"
    assert result.center_xy is not None
    assert result.diagnostics["best_feasible_state"] is True
    assert result.diagnostics["seed_results"][0]["status"] == "budget_exhausted"


def test_flat_rasterization_objective_is_not_reported_as_converged():
    detection, model, _ = make_case()
    model.flat = True
    result = refine(detection, None, model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                             "max_evaluations": 100, "compute_uncertainty": False})
    assert result.status == "nonconverged"
    assert result.diagnostics["plateau_check"]["objective_plateau"] is True
    assert "objective_plateau_or_rasterization_flat_region" in result.quality_flags


def test_frozen_parameter_subset_is_respected():
    detection, model, _ = make_case()
    result = refine(detection, None, model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                             "max_evaluations": 300, "compute_uncertainty": False,
                                             "freeze_parameters": ["appearance.contrast"]})
    assert result.parameter_values["appearance.contrast"] == pytest.approx(.11)
    assert "appearance.contrast" in result.diagnostics["frozen_parameters"]


def test_registry_backed_components_and_component_initializers_share_the_same_refine_api():
    detection, model, truth = make_case(.14)

    class Geometry:
        def support_bounds(self, input, camera):
            h, w = np.asarray(input.observed_code).shape
            x, y = input.roi_origin_xy
            return x, y, x + w, y + h

        def center_bounds(self, input, camera):
            return input.candidate_center_bounds_xy

        def initial_state(self, input, camera, seed):
            return {"center_x": seed["center_xy"][0], "center_y": seed["center_xy"][1],
                    "radius_px": seed["radius_px"] or input.candidate_radius_px}

        def parameter_schema(self, input, camera, state):
            xmin, ymin, xmax, ymax = input.candidate_center_bounds_xy
            rlo, rhi = input.candidate_radius_bounds_px
            return [
                {"name": "center_x", "initial": state["center_x"], "lower": xmin, "upper": xmax,
                 "scale": 1., "block": "geometry"},
                {"name": "center_y", "initial": state["center_y"], "lower": ymin, "upper": ymax,
                 "scale": 1., "block": "geometry"},
                {"name": "radius_px", "initial": state["radius_px"], "lower": rlo, "upper": rhi,
                 "scale": .2, "transform": "log", "block": "geometry"},
            ]

    class Appearance:
        basis_id = "registry-sh0"

        def initial_state(self, input, camera, seed):
            return {"contrast": .11}

        def parameter_schema(self, input, camera, state):
            return [{"name": "contrast", "initial": state["contrast"], "lower": -.25, "upper": .25,
                     "scale": .08, "block": "appearance"}]

    registry_model = {
        "model_id": "registry-mock-v1", "geometry_id": "geom-v1", "renderer_id": "render-v1",
        "likelihood_id": "nll-v1", "appearance_id": "appearance-v1",
        "registry": {"geom-v1": Geometry(), "render-v1": model.renderer,
                     "nll-v1": model.likelihood, "appearance-v1": Appearance()},
    }
    result = refine(detection, None, registry_model, {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                                       "max_evaluations": 400, "compute_uncertainty": False})
    assert result.status == "feasible"
    assert result.model_id == "registry-mock-v1"
    assert result.basis_id == "registry-sh0"
    assert result.center_xy == pytest.approx((truth["geometry"]["center_x"],
                                               truth["geometry"]["center_y"]), abs=.25)


def test_profiled_linear_gaussian_appearance_uses_exact_conditional_solve():
    detection, _, truth = make_case(.14)
    joint = refine(detection, None, MockModel(), {"optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                                  "max_evaluations": 400, "compute_uncertainty": False})
    model = MockModel(profile=True)
    result = refine(detection, None, model, {"appearance_strategy": "profile_linear_gaussian",
                                             "optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                             "max_evaluations": 400, "compute_uncertainty": False})
    assert result.status == "feasible"
    assert result.parameter_values["appearance.contrast"] == pytest.approx(.14, abs=.003)
    assert result.parameter_values["appearance.contrast"] == pytest.approx(
        joint.parameter_values["appearance.contrast"], abs=.003)
    assert result.ball_data_nll == pytest.approx(joint.ball_data_nll, abs=.05)
    assert result.diagnostics["appearance_profile"]["method"] in (
        "augmented-SVD", "bounded-QR-trust-region", "SLSQP-constrained-quadratic")
    assert result.diagnostics["appearance_strategy"] == "profile_linear_gaussian"


def test_exact_linear_appearance_solver_supports_regularization_bounds_and_radiance_constraints():
    rng = np.random.default_rng(7)
    design = rng.normal(size=(80, 3))
    truth = np.asarray([.7, .12, -.08])
    target = design @ truth
    positivity = np.asarray([[1, 1, 0], [1, -1, 0], [1, 0, 1], [1, 0, -1]], dtype=float)
    fitted, diagnostics = solve_linear_gaussian_appearance(
        design, target, np.ones(len(target)), prior_mean=np.zeros(3),
        prior_precision=np.eye(3) * 1e-10, lower_bounds=[0, -1, -1],
        upper_bounds=[1, 1, 1], positivity_matrix=positivity)
    np.testing.assert_allclose(fitted, truth, atol=1e-6)
    assert diagnostics["method"] == "SLSQP-constrained-quadratic"
    assert diagnostics["data_rank"] == 3


def test_fixed_ggd_profile_strategy_runs_smoothed_irls_inside_the_outer_fit():
    detection, _, _ = make_case(.14)
    model = MockModel(profile=True, profile_family="fixed_ggd")
    result = refine(detection, None, model, {"appearance_strategy": "fixed_ggd_irls",
                                             "optimizer": "l-bfgs-b", "max_seed_hypotheses": 1,
                                             "max_evaluations": 500, "compute_uncertainty": False})
    assert result.status == "feasible"
    assert result.parameter_values["appearance.contrast"] == pytest.approx(.14, abs=.004)
    assert result.diagnostics["appearance_profile"]["method"] == "smoothed-capped-IRLS"
    assert result.diagnostics["appearance_profile"]["strategy"] == "fixed_ggd_irls"


def test_fixed_ggd_irls_accepts_only_true_normalized_objective_nonincreasing_steps():
    design = np.ones((7, 1), dtype=np.float64)
    target = np.asarray([-.3, -.15, -.1, .0, .1, .2, .8])
    coefficients, diagnostics = solve_fixed_ggd_appearance(
        design, target, np.full(7, .2), np.full(7, .8), initial_coefficients=[.2],
        max_iterations=30, smoothing=1e-3)
    assert np.isfinite(coefficients).all()
    assert diagnostics["approximate"] is True
    assert diagnostics["beta_below_one_present"] is True
    assert diagnostics["true_objective_nonincreasing"] is True
    assert diagnostics["true_nll_plus_prior"] <= diagnostics["initial_true_nll_plus_prior"] + 1e-10
    assert diagnostics["accepted_steps"] >= 1
