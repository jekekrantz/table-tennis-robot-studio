"""Synthetic acceptance checks for the modular ball-refinement likelihoods."""
from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.integrate import quad
from scipy.stats import gennorm, norm

from tools.ball_refinement_likelihood import (
    CodeDomain,
    ConditionalGGDLikelihood,
    ConditionalNoiseField,
    CoverageAwareGGDLikelihood,
    DetectionLikelihoodInput,
    FixedBackgroundGGDLikelihood,
    FixedGaussianLikelihood,
    LikelihoodRender,
    NoiseFeatureSpec,
    PerPixelGaussianLikelihood,
    conditional_features,
    finite_difference_render_gradient,
    ggd_cdf,
    ggd_nll,
    ggd_nll_derivatives,
    ggd_pdf,
    ggd_scale_from_variance,
    ggd_smoothed_nll,
    ggd_variance,
    make_likelihood,
    score_hypotheses,
)
from tools.ball_refinement_noise_adapters import MonitorNoiseTableProvider


def _input(*, observed=None, background=.35, alpha=.12, beta=1.6,
           valid=None, **kwargs):
    if observed is None:
        observed = np.full((3, 4), .42, dtype=np.float64)
    shape = np.asarray(observed).shape
    return DetectionLikelihoodInput(
        observed_code=observed,
        background_location_code=np.full(shape, background),
        background_alpha_code=np.full(shape, alpha),
        background_beta=np.full(shape, beta),
        valid_mask=valid,
        **kwargs)


class _SyntheticConditionalProvider:
    feature_spec = NoiseFeatureSpec(stencil="central2", intensity_range=(0., 1.))

    def __init__(self):
        self.calls = []

    def evaluate(self, predicted_intensity, gradient_x, gradient_y):
        self.calls.append((np.array(predicted_intensity), np.array(gradient_x), np.array(gradient_y)))
        intensity = np.asarray(predicted_intensity)
        gx, gy = np.asarray(gradient_x), np.asarray(gradient_y)
        return ConditionalNoiseField(
            residual_location=.02 + .03 * intensity,
            alpha=.04 + .02 * intensity + .03 * np.abs(gx),
            beta=1.4 + .4 * np.clip(intensity, 0, 1),
            diagnostics={"fixture": "synthetic-conditional"})


def _padded_render(core, *, coverage=1.0, x_slope=0.0, y_slope=0.0):
    core = np.asarray(core, dtype=np.float64)
    h, w = core.shape
    padded = np.pad(core, 1, mode="edge")
    if x_slope:
        padded += np.arange(-1, w + 1, dtype=np.float64)[None, :] * x_slope
    if y_slope:
        padded += np.arange(-1, h + 1, dtype=np.float64)[:, None] * y_slope
    return LikelihoodRender(padded[1:-1, 1:-1], np.full(core.shape, coverage),
                            padded_predicted_code=padded,
                            scoring_slice=(slice(1, h + 1), slice(1, w + 1)))


def test_ggd_density_normalizes_and_matches_scipy_parameterization():
    location, alpha, beta = .4, .11, 1.37
    integral, _ = quad(lambda x: float(ggd_pdf(x, location, alpha, beta)),
                       -np.inf, np.inf, epsabs=1e-10)
    assert integral == pytest.approx(1.0, abs=1e-9)
    values = np.asarray([.0, .3, .4, .8])
    np.testing.assert_allclose(
        ggd_nll(values, location, alpha, beta, reduction="none"),
        -gennorm.logpdf(values, beta, loc=location, scale=alpha), rtol=1e-12)


def test_beta_two_matches_gaussian_and_cdf_has_correct_tails():
    location, sigma = .25, .08
    alpha = math.sqrt(2.0) * sigma
    values = np.asarray([.0, .25, .4])
    np.testing.assert_allclose(ggd_pdf(values, location, alpha, 2.0),
                               norm.pdf(values, loc=location, scale=sigma), rtol=1e-12)
    assert float(ggd_cdf(np.asarray([-np.inf]), location, alpha, 2.0)[0]) == 0.0
    assert float(ggd_cdf(np.asarray([np.inf]), location, alpha, 2.0)[0]) == 1.0


def test_variance_conversion_and_code_unit_scaling_round_trip():
    alpha, beta, unit_scale = .37, 1.25, 255.0
    variance = float(ggd_variance(alpha, beta))
    assert float(ggd_scale_from_variance(variance, beta)) == pytest.approx(alpha)
    scaled_variance = float(ggd_variance(alpha * unit_scale, beta))
    assert scaled_variance == pytest.approx(variance * unit_scale ** 2)
    value = float(ggd_nll(.8, .4, alpha, beta))
    value_scaled = float(ggd_nll(.8 * unit_scale, .4 * unit_scale,
                                 alpha * unit_scale, beta))
    assert value_scaled == pytest.approx(value + math.log(unit_scale))


def test_beta_below_one_is_finite_at_exact_match_and_true_location_derivative_is_flagged():
    value = ggd_nll(np.asarray([.2, .4]), np.asarray([.2, .3]), .1, .6, reduction="none")
    assert np.isfinite(value).all()
    derivatives = ggd_nll_derivatives(np.asarray([.2, .4]), np.asarray([.2, .3]), .1, .6)
    assert np.isnan(derivatives["location"][0])
    assert np.isfinite(derivatives["location"][1])
    smoothed = ggd_nll_derivatives(np.asarray([.2]), np.asarray([.2]), .1, .6,
                                   smoothing_epsilon=1e-4)
    assert np.isfinite(smoothed["location"]).all()


@pytest.mark.parametrize("beta", [.7, 1.0, 1.6, 2.0, 4.5])
def test_ggd_partial_derivatives_match_finite_difference_away_from_cusp(beta):
    observed, location, alpha = .77, .31, .23
    analytic = ggd_nll_derivatives(observed, location, alpha, beta)
    epsilon = 1e-6
    numeric_location = (ggd_nll(observed, location + epsilon, alpha, beta)
                        - ggd_nll(observed, location - epsilon, alpha, beta)) / (2 * epsilon)
    numeric_alpha = (ggd_nll(observed, location, alpha + epsilon, beta)
                     - ggd_nll(observed, location, alpha - epsilon, beta)) / (2 * epsilon)
    numeric_beta = (ggd_nll(observed, location, alpha, beta + epsilon)
                    - ggd_nll(observed, location, alpha, beta - epsilon)) / (2 * epsilon)
    assert float(analytic["location"]) == pytest.approx(numeric_location, rel=2e-6, abs=2e-6)
    assert float(analytic["alpha"]) == pytest.approx(numeric_alpha, rel=2e-6, abs=2e-6)
    assert float(analytic["beta"]) == pytest.approx(numeric_beta, rel=2e-6, abs=2e-6)


def test_smoothed_surrogate_derivatives_match_its_objective_separately_from_true_nll():
    observed, location, alpha, beta, smooth = .31, .31, .12, .65, 1e-4
    analytic = ggd_nll_derivatives(observed, location, alpha, beta,
                                   smoothing_epsilon=smooth)
    epsilon = 1e-7
    numeric = (ggd_smoothed_nll(observed, location + epsilon, alpha, beta,
                                epsilon=smooth)
               - ggd_smoothed_nll(observed, location - epsilon, alpha, beta,
                                  epsilon=smooth)) / (2 * epsilon)
    assert float(analytic["location"]) == pytest.approx(numeric, abs=2e-7)
    assert float(ggd_smoothed_nll(observed, location, alpha, beta, epsilon=smooth)) != \
        float(ggd_nll(observed, location, alpha, beta))


def test_fixed_gaussian_finite_difference_image_gradient_matches_exact_location_partial():
    observed = np.asarray([[.2, .5], [.7, .1]])
    data = _input(observed=observed, background=.35)
    predicted = np.asarray([[.3, .4], [.5, .2]])
    model = FixedGaussianLikelihood(.08)
    numeric = finite_difference_render_gradient(data, model,
                                               LikelihoodRender(predicted), epsilon=1e-6)
    alpha = math.sqrt(2.0) * .08
    expected = -2.0 * (observed - predicted) / alpha ** 2
    np.testing.assert_allclose(numeric, expected, rtol=2e-6, atol=2e-6)


@pytest.mark.parametrize("model", [
    FixedGaussianLikelihood(.08),
    PerPixelGaussianLikelihood(),
    FixedBackgroundGGDLikelihood(),
    CoverageAwareGGDLikelihood(),
])
def test_l0_l1_l2_l3_score_h0_h1_on_same_fixed_mask(model):
    valid = np.ones((3, 4), dtype=bool)
    valid[0, 0] = False
    observed = np.full((3, 4), .4)
    observed[0, 0] = np.nan
    data = _input(observed=observed, valid=valid, background_count=np.full((3, 4), 12))
    pair = score_hypotheses(data, model, LikelihoodRender(np.full((3, 4), .45), .7))
    assert pair.background_only.pixel_count == 11
    assert pair.detection.pixel_count == 11
    assert pair.background_only.score_mask_sha256 == pair.detection.score_mask_sha256
    assert pair.likelihood_improvement == pytest.approx(
        pair.background_only.data_nll - pair.detection.data_nll)
    assert pair.diagnostics["same_score_mask"] is True
    assert pair.detection.diagnostics["background_count_used_as_noise_multiplier"] is False


def test_mask_excludes_explicit_saturation_and_clip_endpoints_without_changing_hypotheses():
    observed = np.asarray([[0.0, .2, .4], [.6, .8, 1.0]])
    data = _input(observed=observed, saturated_mask=np.asarray([[0, 0, 0], [0, 1, 0]]),
                  clip_bounds=(0., 1.))
    pair = score_hypotheses(data, FixedGaussianLikelihood(.1),
                            LikelihoodRender(np.full(observed.shape, .5)))
    assert pair.background_only.pixel_count == pair.detection.pixel_count == 3


def test_invalid_pixels_can_carry_nan_observations_and_background_statistics():
    observed = np.asarray([[.2, np.nan], [.4, .5]])
    background = np.asarray([[.3, np.nan], [.3, .3]])
    alpha = np.asarray([[.1, np.nan], [.1, .1]])
    beta = np.asarray([[1.5, np.nan], [1.5, 1.5]])
    valid = np.asarray([[True, False], [True, True]])
    data = DetectionLikelihoodInput(observed, background, alpha, beta, valid_mask=valid)
    render = LikelihoodRender(np.asarray([[.4, np.nan], [.4, .5]]),
                              np.asarray([[.5, np.nan], [.5, .5]]))
    pair = score_hypotheses(data, CoverageAwareGGDLikelihood(), render)
    assert pair.background_only.pixel_count == pair.detection.pixel_count == 3


def test_input_domain_rejects_unnormalized_external_image_codes():
    with pytest.raises(ValueError, match="normalized to code range"):
        CodeDomain(minimum=0., maximum=255., bit_depth=8, quantization_step=1.)


def test_coverage_model_preserves_background_and_adds_configured_foreground_noise():
    data = _input(alpha=.1, beta=2.0)
    camera_floor = .003
    extra = .02
    model = CoverageAwareGGDLikelihood(camera_variance=camera_floor,
                                       foreground_beta=2.0,
                                       foreground_extra_variance=extra)
    h0, h1 = model.distribution_pair(data, data.background_render(),
                                     LikelihoodRender(np.full(data.shape, .8), 1.0))
    np.testing.assert_allclose(ggd_variance(h0.alpha, h0.beta), .1 ** 2 / 2., rtol=1e-12)
    np.testing.assert_allclose(ggd_variance(h1.alpha, h1.beta), camera_floor + extra, rtol=1e-12)
    # Subtracting the same camera floor and adding it back prevents double counting.
    h0_cam = CoverageAwareGGDLikelihood(camera_variance=camera_floor)
    params, _ = h0_cam.distribution_pair(data, data.background_render(),
                                         LikelihoodRender(np.full(data.shape, .8), 1.0))
    np.testing.assert_allclose(ggd_variance(params.alpha, params.beta), .1 ** 2 / 2., rtol=1e-12)


def test_coverage_model_interpolates_noisy_occluded_edge_with_full_variance_term():
    data = _input(background=.3, alpha=.12, beta=1.5)
    camera = lambda intensity: .004 + .01 * intensity
    model = CoverageAwareGGDLikelihood(camera_variance=camera,
                                       foreground_beta=2.2,
                                       foreground_extra_variance=.006)
    coverage = np.full(data.shape, .4)
    prediction = np.full(data.shape, .7)
    parameters = model.distribution(data, LikelihoodRender(prediction, coverage))
    vbg = float(ggd_variance(.12, 1.5))
    expected_variance = ((1 - .4) ** 2 * max(vbg - (.004 + .01 * .3), 0.0)
                         + (.004 + .01 * .7) + .4 ** 2 * .006)
    expected_beta = (1 - .4) * 1.5 + .4 * 2.2
    np.testing.assert_allclose(ggd_variance(parameters.alpha, parameters.beta),
                               expected_variance, rtol=1e-12)
    np.testing.assert_allclose(parameters.beta, expected_beta)


def test_conditional_endpoint_preserves_measured_background_and_full_coverage_generic_model():
    data = _input(background=.3, alpha=.09, beta=1.7,
                  background_gradient_x=np.zeros((3, 4)),
                  background_gradient_y=np.zeros((3, 4)))
    provider = _SyntheticConditionalProvider()
    model = ConditionalGGDLikelihood(provider)
    h1 = _padded_render(np.full(data.shape, .7), coverage=1.0, x_slope=.04, y_slope=.02)
    h0_fields, h1_fields = model.distribution_pair(data, data.background_render(), h1)
    np.testing.assert_allclose(h0_fields.location, .3)
    np.testing.assert_allclose(ggd_variance(h0_fields.alpha, h0_fields.beta),
                               ggd_variance(.09, 1.7), rtol=1e-10)
    expected_intensity, gx, gy = provider.calls[-1]
    expected_generic = provider.evaluate(expected_intensity, gx, gy)
    np.testing.assert_allclose(h1_fields.location,
                               h1.predicted_code + expected_generic.residual_location)
    np.testing.assert_allclose(h1_fields.alpha, expected_generic.alpha, rtol=1e-10)
    np.testing.assert_allclose(h1_fields.beta, expected_generic.beta, rtol=1e-10)


def test_conditional_endpoint_preserves_background_when_generic_noise_is_larger():
    data = _input(background=.3, alpha=.01, beta=2.0,
                  background_gradient_x=np.zeros((3, 4)),
                  background_gradient_y=np.zeros((3, 4)))
    render = _padded_render(np.full(data.shape, .65), coverage=.5)
    provider = _SyntheticConditionalProvider()
    endpoint = ConditionalGGDLikelihood(provider, correction="endpoint_preserving")
    conservative = ConditionalGGDLikelihood(provider, correction="conservative_excess")
    endpoint_h0, _ = endpoint.distribution_pair(data, data.background_render(), render)
    conservative_h0, _ = conservative.distribution_pair(data, data.background_render(), render)
    measured = float(ggd_variance(.01, 2.0))
    generic_alpha = .04 + .02 * .3
    generic_beta = 1.4 + .4 * .3
    generic_variance = float(ggd_variance(generic_alpha, generic_beta))
    assert generic_variance > measured
    np.testing.assert_allclose(ggd_variance(endpoint_h0.alpha, endpoint_h0.beta), measured,
                               rtol=1e-10)
    np.testing.assert_allclose(ggd_variance(conservative_h0.alpha, conservative_h0.beta),
                               generic_variance, rtol=1e-10)


def test_conditional_scores_use_predicted_features_not_observed_noisy_features():
    provider = _SyntheticConditionalProvider()
    model = ConditionalGGDLikelihood(provider)
    background_gradients = {"background_gradient_x": np.zeros((3, 4)),
                            "background_gradient_y": np.zeros((3, 4))}
    data_a = _input(observed=np.full((3, 4), .2), background=.3, **background_gradients)
    data_b = _input(observed=np.full((3, 4), .9), background=.3, **background_gradients)
    render = _padded_render(np.full((3, 4), .6), x_slope=.03)
    score_hypotheses(data_a, model, render)
    first_prediction_features = provider.calls[-1]
    score_hypotheses(data_b, model, render)
    second_prediction_features = provider.calls[-1]
    for left, right in zip(first_prediction_features, second_prediction_features):
        np.testing.assert_array_equal(left, right)


def test_conditional_fallback_is_reported_for_missing_or_unsupported_calibration():
    data = _input(background_gradient_x=np.zeros((3, 4)),
                  background_gradient_y=np.zeros((3, 4)))
    render = LikelihoodRender(np.full(data.shape, .6), .5)
    pair = score_hypotheses(data, ConditionalGGDLikelihood(None), render)
    assert pair.background_only.diagnostics["fallback"] == "l3"
    assert pair.detection.diagnostics["fallback"] == "l3"

    configured_l3 = CoverageAwareGGDLikelihood(camera_variance=.003)
    configured = ConditionalGGDLikelihood(None, fallback_model=configured_l3)
    configured_pair = score_hypotheses(_input(alpha=.1, beta=2.0), configured, render)
    assert configured_pair.background_only.diagnostics["fallback"] == "l3_coverage_aware_ggd"
    np.testing.assert_allclose(
        ggd_variance(configured_pair.background_only.distribution_summary["alpha_mean"], 2.0),
        .1 ** 2 / 2., rtol=1e-12)

    class UnsupportedProvider(_SyntheticConditionalProvider):
        def evaluate(self, predicted_intensity, gradient_x, gradient_y):
            result = super().evaluate(predicted_intensity, gradient_x, gradient_y)
            return ConditionalNoiseField(result.residual_location, result.alpha, result.beta,
                                         support=np.zeros_like(predicted_intensity, dtype=bool))

    unsupported = ConditionalGGDLikelihood(UnsupportedProvider(), fallback_model="l2")
    padded = _padded_render(np.full(data.shape, .6))
    pair = score_hypotheses(data, unsupported, padded)
    assert pair.background_only.diagnostics["fallback"] == "l2"
    assert pair.detection.diagnostics["generic_supported_pixels"] == 0


def test_sobel_conditional_features_use_padded_prediction_and_expected_units():
    y, x = np.mgrid[-1:4, -1:5]
    padded = .2 + .03 * x + .04 * y
    core = padded[1:-1, 1:-1]
    render = LikelihoodRender(core, 1.0, padded_predicted_code=padded,
                              scoring_slice=(slice(1, 4), slice(1, 5)))
    data = _input(observed=core, background=core, alpha=.1, beta=2.)
    spec = NoiseFeatureSpec(stencil="sobel3", intensity_range=(0., 255.),
                            gradient_units="normalized-code-per-pixel")
    intensity, gx, gy = conditional_features(data, render, spec)
    np.testing.assert_allclose(intensity, core * 255.0)
    np.testing.assert_allclose(gx, .03, atol=1e-12)
    np.testing.assert_allclose(gy, .04, atol=1e-12)


def test_finite_difference_reference_recomputes_l4_gradient_features_from_padding():
    data = _input(observed=np.full((2, 2), .55), background=.3,
                  background_gradient_x=np.zeros((2, 2)),
                  background_gradient_y=np.zeros((2, 2)))
    provider = _SyntheticConditionalProvider()
    model = ConditionalGGDLikelihood(provider)
    render = _padded_render(np.full((2, 2), .6), coverage=.8, x_slope=.02)
    gradient = finite_difference_render_gradient(data, model, render,
                                                 variable="predicted_code", epsilon=1e-5)
    assert gradient.shape == data.shape
    assert np.isfinite(gradient).all()
    assert len(provider.calls) > 2


def test_conditional_score_is_invariant_to_pixels_outside_declared_padding_stencil():
    rng = np.random.default_rng(20261203)
    core = rng.uniform(.25, .75, size=(2, 3))
    data = _input(observed=core + .03, background=.35,
                  background_gradient_x=np.zeros_like(core),
                  background_gradient_y=np.zeros_like(core))
    padded = np.pad(core, 2, mode="edge")
    score_slice = (slice(2, 4), slice(2, 5))
    render_a = LikelihoodRender(core, .8, padded_predicted_code=padded,
                                scoring_slice=score_slice)
    padded_b = padded.copy()
    padded_b[[0, -1], :] = rng.uniform(0., 1., size=(2, padded.shape[1]))
    padded_b[:, [0, -1]] = rng.uniform(0., 1., size=(padded.shape[0], 2))
    render_b = LikelihoodRender(core, .8, padded_predicted_code=padded_b,
                                scoring_slice=score_slice)
    score_a = score_hypotheses(data, ConditionalGGDLikelihood(_SyntheticConditionalProvider()),
                               render_a).detection.data_nll
    score_b = score_hypotheses(data, ConditionalGGDLikelihood(_SyntheticConditionalProvider()),
                               render_b).detection.data_nll
    assert score_a == pytest.approx(score_b, rel=0.0, abs=1e-12)


def test_monitor_noise_table_adapter_interpolates_in_table_units_and_converts_output():
    values = np.empty((6, 3, 3, 3), dtype=object)
    values.fill(None)
    values[2, 1, 1] = [2.55, 5.1, 1.5]
    table = {"status": "provisional",
             "conditioning": {"intensityBins": 6,
                              "gradientBinEdgesNormalized": [-.02, .02]},
             "parameters": {"values": values.tolist()}}
    provider = MonitorNoiseTableProvider(table)
    result = provider.evaluate(np.full((2, 2), (2.5 * 256 / 6)),
                               np.zeros((2, 2)), np.zeros((2, 2)))
    np.testing.assert_allclose(result.residual_location, 2.55 / 255.0)
    np.testing.assert_allclose(result.alpha, 5.1 / 255.0)
    np.testing.assert_allclose(result.beta, 1.5)
    assert result.diagnostics["adapter"].startswith("monitor_photometric_models")


def test_monitor_noise_table_requires_profile_selection_when_exports_are_separate():
    table = {"status": "separate-profiles", "byProcessingProfile": {}}
    with pytest.raises(ValueError, match="Select processing_profile"):
        MonitorNoiseTableProvider(table)


def test_monitor_noise_table_marks_out_of_domain_features_unsupported_for_l4_fallback():
    values = np.empty((6, 3, 3, 3), dtype=object)
    values.fill(None)
    values[2, 1, 1] = [2.55, 5.1, 1.5]
    table = {"status": "provisional",
             "conditioning": {"intensityBins": 6,
                              "gradientBinEdgesNormalized": [-.02, .02]},
             "parameters": {"values": values.tolist()}}
    provider = MonitorNoiseTableProvider(table)
    result = provider.evaluate(np.asarray([[-1., 100.]]), np.zeros((1, 2)), np.zeros((1, 2)))
    np.testing.assert_array_equal(result.support, [[False, True]])


def test_registry_constructs_stable_model_ids_and_rejects_unknown_models():
    assert make_likelihood("l0_fixed_gaussian", sigma_code=.1).model_id == "l0_fixed_gaussian"
    with pytest.raises(ValueError, match="Unknown likelihood"):
        make_likelihood("made-up")


def test_quantization_metadata_is_recorded_but_not_applied_as_sample_count_multiplier():
    data = _input(code_domain=CodeDomain(minimum=0., maximum=1., bit_depth=8,
                                         quantization_step=1. / 255.),
                  background_count=np.full((3, 4), 1000))
    low_count = score_hypotheses(data, FixedGaussianLikelihood(.1),
                                 LikelihoodRender(np.full(data.shape, .5)))
    data_more = DetectionLikelihoodInput(
        observed_code=data.observed_code,
        background_location_code=data.background_location_code,
        background_alpha_code=data.background_alpha_code,
        background_beta=data.background_beta,
        background_count=np.full(data.shape, 2))
    high_count = score_hypotheses(data_more, FixedGaussianLikelihood(.1),
                                  LikelihoodRender(np.full(data_more.shape, .5)))
    assert low_count.detection.data_nll == pytest.approx(high_count.detection.data_nll)
    assert low_count.detection.diagnostics["quantization_step_recorded_only"] == pytest.approx(1 / 255)
