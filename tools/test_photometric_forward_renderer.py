"""Synthetic acceptance tests for work pack 02's forward renderer."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from tools.photometric_forward_renderer import (
    DetectionInput,
    ForwardRenderer,
    GaussianMomentExposure,
    GaussianPSF,
    GeometryEvaluation,
    IdentityResponse,
    LUTResponse,
    PowerLawResponse,
    RenderFlags,
    RendererModelSpec,
    RendererRegistry,
    RendererState,
)


class SyntheticCamera:
    profile_id = "synthetic-camera-v1"

    def __init__(self, *responses):
        self._responses = {response.response_id: response for response in responses}
        self.response_id = responses[0].response_id

    def response_for(self, response_id):
        return self._responses[response_id]


class SyntheticGeometry:
    """Simple disk/constant geometry mock; integration stays renderer-owned."""

    motion_is_embedded = False

    def evaluate_canonical(self, points_xy, time_offset, geometry_state,
                           exposure_displacement_xy, basis_id):
        state = geometry_state
        if state.get("kind") == "empty":
            coverage = np.zeros(points_xy.shape[:2], dtype=np.float64)
            normal = np.zeros(points_xy.shape[:2] + (3,), dtype=np.float64)
            return GeometryEvaluation(coverage, normal)
        if state.get("kind") == "constant":
            coverage = np.full(points_xy.shape[:2], state["coverage"], dtype=np.float64)
            normal = np.zeros(points_xy.shape[:2] + (3,), dtype=np.float64)
            normal[..., 2] = 1.0
            return GeometryEvaluation(coverage, normal)

        center = np.asarray(state["center_xy"], dtype=np.float64)
        displacement = np.asarray(exposure_displacement_xy, dtype=np.float64)
        center = center + float(time_offset) * displacement
        dx = points_xy[..., 0] - center[0]
        dy = points_xy[..., 1] - center[1]
        radius = float(state["radius_px"])
        distance = np.hypot(dx, dy)
        coverage = (distance <= radius).astype(np.float64)
        nx = dx / max(radius, 1e-12)
        ny = dy / max(radius, 1e-12)
        nz = np.sqrt(np.maximum(0.0, 1.0 - nx * nx - ny * ny))
        normal = np.stack([nx, ny, nz], axis=-1)
        return GeometryEvaluation(coverage, normal)


def build_renderer(response=None, geometry=None, psf=None, compositor=None):
    registry = RendererRegistry.with_core_operators()
    registry.register_geometry("synthetic-circle", geometry or SyntheticGeometry())
    psf_id = "identity"
    if psf is not None:
        registry.register_psf(psf)
        psf_id = psf.operator_id
    if compositor is not None:
        registry.compositors[compositor.compositor_id] = compositor
    camera = SyntheticCamera(response or IdentityResponse())
    return ForwardRenderer(registry), camera, psf_id


def model(psf_id="identity", compositor_id="locally-constant-background",
          response_id=None, basis_id="sh0", exposure_id="none",
          supersampling=4, temporal_samples=65, **kwargs):
    return RendererModelSpec(
        geometry_id="synthetic-circle",
        basis_id=basis_id,
        exposure_id=exposure_id,
        psf_id=psf_id,
        background_compositor_id=compositor_id,
        response_id=response_id,
        supersampling=supersampling,
        temporal_samples=temporal_samples,
        **kwargs,
    )


def image_input(background, valid=None, origin=(0, 0), sharp=None, scoring=None):
    code = np.asarray(background, dtype=np.float64)
    return DetectionInput(
        observed_code=code.copy(),
        background_location_code=code.copy(),
        roi_origin_xy=origin,
        valid_mask=valid,
        scoring_window_xyxy=scoring,
        sharp_background_linear=sharp,
    )


def circle_state(center=(16.0, 16.0), radius=4.3, appearance=0.7,
                 displacement=(0.0, 0.0)):
    return RendererState(
        geometry_state={"kind": "circle", "center_xy": center, "radius_px": radius},
        appearance_coefficients=np.asarray([appearance], dtype=np.float64),
        exposure_displacement_xy=displacement,
    )


def constant_state(coverage, appearance):
    return RendererState(
        geometry_state={"kind": "constant", "coverage": coverage},
        appearance_coefficients=np.asarray([appearance], dtype=np.float64),
    )


def test_no_ball_roundtrips_processed_background_through_nonlinear_response():
    response = PowerLawResponse(gamma=0.55, response_id="synthetic-gamma")
    renderer, camera, psf_id = build_renderer(response)
    background_linear = np.linspace(0.02, 0.8, 77).reshape(7, 11)
    background_code = response.encode(background_linear)
    inp = image_input(background_code)
    empty = RendererState({"kind": "empty"}, np.asarray([0.6]))

    result = renderer.render(inp, camera, model(psf_id, response_id=response.response_id), empty)

    np.testing.assert_allclose(result.predicted_linear, background_linear, atol=1e-12)
    np.testing.assert_allclose(result.predicted_code, background_code, atol=1e-12)
    assert result.diagnostics["background_not_reblurred"] is True


def test_local_processed_background_is_not_filtered_by_configured_psf():
    psf = GaussianPSF.isotropic(1.0, operator_id="no-background-reblur")
    renderer, camera, psf_id = build_renderer(psf=psf)
    background = np.full((13, 19), 0.12)
    background[:, 10:] = 0.86
    inp = image_input(background)
    state = RendererState({"kind": "empty"}, np.asarray([0.75]))
    result = renderer.render(inp, camera, model(psf_id), state)

    np.testing.assert_allclose(result.predicted_linear, background, atol=1e-12)
    np.testing.assert_array_equal(result.predicted_code, background)
    assert result.diagnostics["background_not_reblurred"] is True


def test_full_coverage_hides_background_and_partial_equal_radiance_is_unchanged():
    renderer, camera, psf_id = build_renderer()
    background = np.full((9, 13), 0.18)
    inp = image_input(background)
    full = renderer.render(inp, camera, model(psf_id), constant_state(1.0, 0.72))
    np.testing.assert_allclose(full.predicted_linear, 0.72, atol=1e-12)

    partial = renderer.render(inp, camera, model(psf_id), constant_state(0.43, 0.18))
    np.testing.assert_allclose(partial.predicted_linear, background, atol=1e-12)


def test_half_coverage_mixes_linear_radiance_before_nonlinear_encoding():
    response = PowerLawResponse(gamma=0.5, response_id="gamma-half")
    renderer, camera, psf_id = build_renderer(response)
    inp = image_input(np.zeros((5, 7)))
    result = renderer.render(inp, camera, model(psf_id, response_id=response.response_id),
                             constant_state(0.5, 1.0))

    assert result.predicted_linear[2, 3] == pytest.approx(0.5, abs=1e-12)
    assert result.predicted_code[2, 3] == pytest.approx(np.sqrt(0.5), abs=1e-12)
    assert result.predicted_code[2, 3] != pytest.approx(0.5)


def test_sh_basis_order_and_premultiplication_match_shared_contract():
    renderer, camera, psf_id = build_renderer()
    basis_model = model(psf_id, basis_id="sh2")
    state = RendererState(
        {"kind": "circle", "center_xy": (7.0, 6.0), "radius_px": 2.5},
        np.asarray([0.4, 0.01, 0.02, 0.03, 0.01, -0.02, 0.0, 0.01, -0.01]),
    )
    result = renderer.render(image_input(np.full((13, 15), 0.2)), camera, basis_model,
                             state, RenderFlags(include_appearance_jacobian=True))

    assert result.basis_images.shape == (13, 15, 9)
    np.testing.assert_allclose(result.basis_images[..., 0], result.effective_coverage, atol=1e-12)
    assert result.appearance_jacobian_linear.shape == (13, 15, 9)
    assert result.appearance_jacobian_code.shape == (13, 15, 9)


def test_supersampled_circle_area_converges_to_analytic_disk_area():
    renderer, camera, psf_id = build_renderer()
    inp = image_input(np.full((32, 32), 0.2), origin=(100, 200))
    state = circle_state(center=(115.0, 215.0), radius=5.2)
    areas = []
    for sampling in (2, 4, 8, 16):
        rendered = renderer.render(inp, camera, model(psf_id, supersampling=sampling), state)
        areas.append(float(rendered.effective_coverage.sum()))
    expected = np.pi * 5.2 ** 2
    errors = [abs(area - expected) for area in areas]
    assert errors[-1] < errors[0]
    assert errors[-1] < 0.5


def test_uniform_line_is_reversal_symmetric_and_preserves_integrated_area():
    renderer, camera, psf_id = build_renderer()
    inp = image_input(np.full((35, 39), 0.15))
    m = model(psf_id, exposure_id="uniform-line", temporal_samples=129, supersampling=4)
    forward = renderer.render(inp, camera, m, circle_state(center=(19.0, 17.0),
                                                           radius=4.2, displacement=(7.0, -2.0)))
    backward = renderer.render(inp, camera, m, circle_state(center=(19.0, 17.0),
                                                            radius=4.2, displacement=(-7.0, 2.0)))
    static = renderer.render(inp, camera, model(psf_id, supersampling=16),
                             circle_state(center=(19.0, 17.0), radius=4.2))

    np.testing.assert_allclose(forward.effective_coverage, backward.effective_coverage, atol=1e-12)
    expected_area = np.pi * 4.2 ** 2
    assert forward.effective_coverage.sum() == pytest.approx(expected_area, abs=0.08)
    assert static.effective_coverage.sum() == pytest.approx(expected_area, abs=0.08)
    assert forward.diagnostics["temporal_samples_used"] == 129
    assert forward.diagnostics["exposure_blur_sign_ambiguous"] is True


def test_gaussian_motion_covariance_and_psf_moments_are_normalized():
    displacement = np.asarray([12.0, -6.0])
    expected = np.outer(displacement, displacement) / 12.0
    np.testing.assert_allclose(GaussianMomentExposure().covariance_px2(tuple(displacement)), expected)
    np.testing.assert_array_equal(GaussianMomentExposure().covariance_px2((0.0, 0.0)), np.zeros((2, 2)))

    covariance = np.asarray([[0.72, 0.18], [0.18, 0.31]])
    psf = GaussianPSF(covariance, operator_id="synthetic-rotated-psf")
    impulse = np.zeros((101, 101), dtype=np.float64)
    impulse[50, 50] = 1.0
    blurred = psf.apply(impulse, sampling_scale=1)
    yy, xx = np.indices(blurred.shape)
    mass = blurred.sum()
    center = np.asarray([(blurred * xx).sum() / mass, (blurred * yy).sum() / mass])
    dx, dy = xx - center[0], yy - center[1]
    measured = np.asarray([[(blurred * dx * dx).sum(), (blurred * dx * dy).sum()],
                           [(blurred * dx * dy).sum(), (blurred * dy * dy).sum()]]) / mass
    assert mass == pytest.approx(1.0, abs=1e-10)
    np.testing.assert_allclose(measured, covariance, atol=0.025)


def test_gaussian_psf_and_motion_zero_limits_are_identity():
    renderer, camera, _ = build_renderer()
    psf = GaussianPSF.isotropic(0.0, operator_id="zero-psf")
    registry = renderer.registry
    registry.register_psf(psf)
    inp = image_input(np.full((17, 19), 0.31))
    state = circle_state(center=(8.0, 9.0), radius=3.0, displacement=(0.0, 0.0))
    plain = renderer.render(inp, camera, model("identity"), state)
    zero = renderer.render(inp, camera, model("zero-psf", exposure_id="gaussian-moment"), state)
    np.testing.assert_allclose(zero.predicted_linear, plain.predicted_linear, atol=1e-12)
    assert zero.diagnostics["zero_blur_orientation_unobservable"] is True


def test_gaussian_motion_bound_keeps_operator_padding_fixed_across_states():
    renderer, camera, psf_id = build_renderer()
    inp = image_input(np.full((35, 39), 0.2))
    fixed_model = model(psf_id, exposure_id="gaussian-moment",
                        exposure_displacement_bound_px=10.0)
    still = renderer.render(inp, camera, fixed_model,
                            circle_state(center=(19.0, 17.0), radius=4.0, displacement=(0.0, 0.0)))
    moving = renderer.render(inp, camera, fixed_model,
                             circle_state(center=(19.0, 17.0), radius=4.0, displacement=(8.0, -2.0)))

    assert still.diagnostics["spatial_operator_support_px"] == moving.diagnostics["spatial_operator_support_px"]
    assert still.diagnostics["support_padding_state_dependent"] is False
    assert moving.diagnostics["support_padding_state_dependent"] is False
    assert np.isfinite(moving.predicted_code).all()


def test_local_and_sharp_compositors_agree_for_constant_background():
    psf = GaussianPSF.isotropic(0.8, operator_id="sigma-0.8")
    renderer, camera, psf_id = build_renderer(psf=psf)
    bg_linear = np.full((25, 29), 0.25)
    inp = image_input(bg_linear, sharp=bg_linear)
    state = circle_state(center=(14.0, 12.0), radius=4.2, appearance=0.68)
    local = renderer.render(inp, camera, model(psf_id), state)
    reference = renderer.render(
        inp, camera,
        model(psf_id, compositor_id="sharp-reference-background"), state)

    np.testing.assert_allclose(local.predicted_linear, reference.predicted_linear, atol=2e-10)
    assert local.diagnostics["background_not_reblurred"] is True
    assert reference.diagnostics["background_not_reblurred"] is False


def test_edge_crossing_emits_mismatch_risk_and_reference_compositor_changes_prediction():
    psf = GaussianPSF.isotropic(0.8, operator_id="edge-psf")
    renderer, camera, psf_id = build_renderer(psf=psf)
    sharp = np.full((25, 29), 0.1, dtype=np.float64)
    sharp[:, 14:] = 0.8
    inp = image_input(sharp, sharp=sharp)
    state = circle_state(center=(14.0, 12.0), radius=4.5, appearance=0.4)
    local = renderer.render(inp, camera, model(psf_id), state)
    reference = renderer.render(
        inp, camera,
        model(psf_id, compositor_id="sharp-reference-background"), state)

    assert local.diagnostics["boundary_model_mismatch"]["edge_crossing_risk"] is True
    assert local.diagnostics["boundary_model_mismatch"]["edge_pixels_in_coverage"] > 0
    assert np.max(np.abs(local.predicted_linear - reference.predicted_linear)) > 1e-3
    assert reference.diagnostics["sharp_reference_background_padding_risk"] is True


def test_finite_difference_jacobian_keeps_roi_mask_and_scoring_window_fixed():
    renderer, camera, psf_id = build_renderer()
    valid = np.ones((19, 21), dtype=bool)
    valid[:2] = False
    inp = image_input(np.full((19, 21), 0.2), valid=valid, origin=(400, 900),
                      scoring=(3, 4, 18, 15))
    base = circle_state(center=(410.0, 909.0), radius=3.8, appearance=0.5)
    minus_state = replace(base, geometry_state={**base.geometry_state, "center_xy": (409.875, 909.0)})
    plus_state = replace(base, geometry_state={**base.geometry_state, "center_xy": (410.125, 909.0)})
    jac = renderer.finite_difference_state_jacobian(
        inp, camera, model(psf_id), {"center_x": (minus_state, plus_state, 0.125)})
    minus = renderer.render(inp, camera, model(psf_id), minus_state)
    plus = renderer.render(inp, camera, model(psf_id), plus_state)

    np.testing.assert_allclose(jac.by_parameter_linear["center_x"],
                               (plus.predicted_linear - minus.predicted_linear) / 0.25)
    assert jac.by_parameter_linear["center_x"].shape == inp.observed_code.shape
    assert np.array_equal(minus.valid_mask, plus.valid_mask)
    assert minus.scoring_window_xyxy == (3, 4, 18, 15)
    assert minus.roi_origin_xy == (400, 900)


def test_appearance_code_jacobian_matches_finite_difference():
    response = PowerLawResponse(gamma=0.65, response_id="jac-gamma")
    renderer, camera, psf_id = build_renderer(response)
    inp = image_input(response.encode(np.full((17, 17), 0.2)))
    state = circle_state(center=(8.0, 8.0), radius=3.2, appearance=0.65)
    result = renderer.render(inp, camera, model(psf_id, response_id=response.response_id), state,
                             RenderFlags(include_appearance_jacobian=True))
    step = 1e-6
    minus = replace(state, appearance_coefficients=np.asarray([0.65 - step]))
    plus = replace(state, appearance_coefficients=np.asarray([0.65 + step]))
    numeric = (renderer.render(inp, camera, model(psf_id, response_id=response.response_id), plus).predicted_code -
               renderer.render(inp, camera, model(psf_id, response_id=response.response_id), minus).predicted_code) / (2 * step)
    np.testing.assert_allclose(result.appearance_jacobian_code[..., 0], numeric,
                               rtol=2e-5, atol=2e-7)


def test_feature_padding_is_returned_with_global_origin_and_stable_mask():
    renderer, camera, psf_id = build_renderer()
    valid = np.ones((11, 13), dtype=bool)
    inp = image_input(np.full((11, 13), 0.2), valid=valid, origin=(120, 240))
    result = renderer.render(inp, camera, model(psf_id), circle_state(center=(126, 245)),
                             RenderFlags(feature_padding_px=3))
    assert result.padded_predicted_code.shape == (17, 19)
    assert result.padded_roi_origin_xy == (117, 237)
    assert np.array_equal(result.valid_mask, valid)
    assert result.scoring_window_xyxy == (0, 0, 13, 11)


def test_response_lut_black_offset_and_saturation_are_explicit():
    response = PowerLawResponse(gamma=1.8, code_min=0.06, code_max=0.94,
                                response_id="black-offset")
    x = np.asarray([0.0, 0.1, 0.5, 1.0])
    np.testing.assert_allclose(response.decode(response.encode(x)), x, atol=1e-12)
    assert response.encode(np.asarray([-1.0]))[0] == pytest.approx(0.06)
    assert response.encode(np.asarray([2.0]))[0] == pytest.approx(0.94)
    lut = LUTResponse(np.asarray([0.0, 0.3, 1.0]), np.asarray([0.05, 0.4, 0.95]))
    values = np.asarray([0.0, 0.1, 0.3, 0.75, 1.0])
    np.testing.assert_allclose(lut.decode(lut.encode(values)), values, atol=1e-12)
    assert lut.derivative(np.asarray([0.2]))[0] == pytest.approx((0.4 - 0.05) / 0.3)


def test_invalid_models_and_response_domains_fail_with_specific_errors():
    renderer, camera, psf_id = build_renderer()
    inp = image_input(np.full((5, 7), 0.2))
    with pytest.raises(ValueError, match="unknown geometry ID"):
        renderer.render(inp, camera, replace(model(psf_id), geometry_id="missing"),
                        constant_state(0.5, 0.6))
    with pytest.raises(ValueError, match=r"normalized \[0,1\]"):
        renderer.render(image_input(np.full((5, 7), 2.0)), camera, model(psf_id),
                        constant_state(0.5, 0.6))


def test_signed_sharpening_kernel_is_rejected_as_an_opacity_psf():
    class SignedOperator:
        operator_id = "signed-sharpener"
        is_opacity_preserving = False

        def support_radius_px(self, sampling_scale):
            return 1

        def apply(self, image, sampling_scale):
            return image

    renderer, camera, _ = build_renderer()
    renderer.registry.register_psf(SignedOperator())
    with pytest.raises(ValueError, match="signed sharpening kernels"):
        renderer.render(image_input(np.full((5, 7), 0.2)), camera,
                        model("signed-sharpener"), constant_state(0.5, 0.6))


def test_capture_profile_and_image_domain_must_match_explicitly():
    renderer, camera, psf_id = build_renderer()
    inp = image_input(np.full((5, 7), 0.2))
    mismatched_capture = replace(inp, capture_profile_id="another-camera")
    with pytest.raises(ValueError, match="capture_profile_id"):
        renderer.render(mismatched_capture, camera, model(psf_id), constant_state(0.5, 0.6))
    camera.image_domain = "native"
    with pytest.raises(ValueError, match="image domains"):
        renderer.render(inp, camera, model(psf_id), constant_state(0.5, 0.6))


def test_encoded_domain_psf_is_not_moved_before_camera_response():
    class EncodedOperator:
        operator_id = "encoded-blur"
        is_opacity_preserving = True
        domain = "encoded-code"

        def support_radius_px(self, sampling_scale):
            return 1

        def apply(self, image, sampling_scale):
            return image

    renderer, camera, _ = build_renderer()
    renderer.registry.register_psf(EncodedOperator())
    with pytest.raises(ValueError, match="encoded-domain kernels"):
        renderer.render(image_input(np.full((5, 7), 0.2)), camera,
                        model("encoded-blur"), constant_state(0.5, 0.6))
