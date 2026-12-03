"""Synthetic acceptance checks for the downstream calibration bridge."""
from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tools.monitor_calibration_contract import decode_recorded_code, encode_relative_linear
from tools.photometric_calibration_bridge import (
    CameraProfile,
    CALIBRATION_SCHEMA,
    PROFILE_SCHEMA,
    RENDERER_INDEX_SCHEMA,
    CalibrationBridgeError,
    ComponentStatus,
    ExportedGgdNoise,
    OutOfDomainError,
    ResponseCurve,
    adapt_monitor_calibration,
    convert_code_values,
    convert_ggd_affine,
    global_pixel_xy,
    load_mock_profile,
    validate_compatibility,
    _evaluate_exported_noise_model,
)
from tools.photometric_refinement_contract import (
    load_synthetic_fixture as load_shared_synthetic_fixture,
    validate_profile_binding,
)


FIXTURES = Path(__file__).parent / "fixtures" / "photometric_refinement"


def profile(name: str):
    return load_mock_profile(FIXTURES / name)


def _ggd_model(*, sparse=False):
    rows = []
    for i in range(6):
        intensity = []
        for j in range(3):
            gx = []
            for k in range(3):
                if sparse and (i, j, k) != (0, 0, 0):
                    gx.append(None)
                else:
                    gx.append([float(i + j + k), 2.0 + j, 1.5 + 0.25 * k])
            intensity.append(gx)
        rows.append(intensity)
    return {
        "status": "provisional",
        "distribution": "generalized-gaussian",
        "conditioning": {"intensityBins": 6, "gradientBinEdgesNormalized": [-0.02, 0.02],
                         "gradientOperator": {"stencil": "3x3 Sobel", "scale": "1/8 then divide by 255",
                                             "units": "normalized luma code per pixel",
                                             "coordinates": "upright decoded camera luma pixels",
                                             "border": "OpenCV Sobel default reflect-101"}},
        "parameters": {"values": rows},
    }


def test_six_fixture_profiles_preserve_status_provenance_and_immutability():
    names = [
        "01_ideal_identity.json", "02_optical_gaussian_offset_response.json",
        "03_anisotropic_row_timing_conditional_noise.json",
        "04_provisional_effective_rectified_fallback.json",
        "05_invalid_corrupt_lut_and_absent_timing.json",
        "06_full_res_still_profile.json",
    ]
    loaded = [profile(name) for name in names]
    shared = loaded[0].camera_profile
    assert isinstance(shared, CameraProfile)
    assert shared.profile_id == loaded[0].capture_profile_id
    assert shared.to_dict()["schema"] == PROFILE_SCHEMA
    assert shared.geometry.status == "mock"
    assert loaded[0].to_dict()["components"]["noise"]["status"] == "mock"
    assert loaded[0].response.record.status == ComponentStatus.MOCK
    assert loaded[3].psf.record.status == ComponentStatus.PROVISIONAL
    assert loaded[4].response is None
    assert loaded[4].component("response").status == ComponentStatus.UNSUPPORTED
    assert loaded[4].component("timing").status == ComponentStatus.ABSENT
    assert loaded[0].component("geometry").source.endswith(names[0])
    with pytest.raises((AttributeError, TypeError)):
        loaded[0].profile_id = "mutable"
    with pytest.raises(TypeError):
        loaded[0].component_records[0].notes[0] = "mutate"


def test_bridge_profile_binds_to_shared_refiner_input_contract():
    bundle = profile("01_ideal_identity.json")
    shared_fixture = Path(__file__).parent.parent / "fixtures" / "photometric-refinement" / "shared-contract-v1.json"
    _, detection, _ = load_shared_synthetic_fixture(shared_fixture)
    rebound = replace(detection, capture_profile_id=bundle.capture_profile_id)
    validate_profile_binding(rebound, bundle.camera_profile)


def test_identity_powerlaw_and_lut_response_round_trip_derivative_and_ranges():
    identity = profile("01_ideal_identity.json").response
    encoded = identity.encode(0.37)
    assert encoded.valid and encoded.value == pytest.approx(0.37)
    assert identity.decode(encoded.value).value == pytest.approx(0.37)
    assert identity.derivative_encode(0.37).value == pytest.approx(1.0)

    nonlinear = profile("02_optical_gaussian_offset_response.json").response
    x = 0.42
    expected = 0.025 + 0.95 * x**1.8
    assert nonlinear.encode(x).value == pytest.approx(expected)
    assert nonlinear.decode(expected).value == pytest.approx(x, abs=1e-5)
    assert nonlinear.derivative_encode(x).value == pytest.approx(0.95 * 1.8 * x**0.8)

    lut = profile("04_provisional_effective_rectified_fallback.json").response
    for x in np.linspace(0.0, 1.0, 17):
        code = lut.encode(float(x)).value
        assert lut.decode(code).value == pytest.approx(x, abs=1e-12)
    assert lut.encode(0.0).value == pytest.approx(0.02)
    assert lut.encode(1.0).value == pytest.approx(1.0)
    assert lut.derivative_encode(0.5).value > 0
    with pytest.raises(OutOfDomainError):
        lut.decode(0.0)
    assert not lut.decode(0.0, outside="invalid").valid
    clipped = lut.decode(0.0, outside="clip")
    assert clipped.valid and clipped.clipped and clipped.value == pytest.approx(0.0)
    with pytest.raises(OutOfDomainError, match="unsupported"):
        lut.encode(1.1, outside="linear-extrapolate")
    extrapolating_lut = ResponseCurve.lut(lut.record, linear_samples=[0, 0.5, 1],
                                          code_samples=[0.1, 0.5, 1.0], allow_extrapolation=True)
    assert extrapolating_lut.encode(1.1, outside="linear-extrapolate").extrapolated


def test_response_lut_rejects_nonmonotone_and_inconsistent_inverse_samples():
    record = profile("01_ideal_identity.json").component("response")
    with pytest.raises(CalibrationBridgeError, match="strictly increasing"):
        ResponseCurve.lut(record, linear_samples=[0, 0.5, 1], code_samples=[0, 0.8, 0.7])
    with pytest.raises(CalibrationBridgeError, match="inconsistent"):
        ResponseCurve.lut(record, linear_samples=[0, 0.5, 1], code_samples=[0, 0.5, 1],
                          inverse_samples=[0, 0.2, 1], inverse_code_axis=[0, 0.5, 1],
                          inverse_tolerance=0.01)
    with pytest.raises(CalibrationBridgeError, match="cover the declared code support"):
        ResponseCurve.lut(record, linear_samples=[0, 0.5, 1], code_samples=[0, 0.5, 1],
                          inverse_samples=[0, 0.5, 1], inverse_code_axis=[0.1, 0.5, 0.9])
    with pytest.raises(CalibrationBridgeError, match="black level"):
        ResponseCurve.lut(record, linear_samples=[0, 0.5, 1], code_samples=[0, 0.5, 1], black_level=-0.1)


def test_psf_identity_isotropic_anisotropic_normalization_covariance_and_domains():
    ideal = profile("01_ideal_identity.json").psf
    assert ideal.kernel() == ((1.0,),)

    isotropic = profile("02_optical_gaussian_offset_response.json").psf
    kernel = np.asarray(isotropic.kernel())
    assert kernel.sum() == pytest.approx(1.0)
    np.testing.assert_allclose(isotropic.query_covariance(coordinate_domain="native",
                                                          radiometric_domain="relative-linear"),
                               [[0.81, 0], [0, 0.81]])
    assert isotropic.pixel_area_integration is True

    anisotropic = profile("03_anisotropic_row_timing_conditional_noise.json").psf
    matrix = np.asarray(anisotropic.covariance)
    assert np.linalg.eigvalsh(matrix).min() > 0
    assert np.asarray(anisotropic.kernel()).sum() == pytest.approx(1.0)
    with pytest.raises(CalibrationBridgeError, match="not distorted"):
        isotropic.query_covariance(coordinate_domain="distorted", radiometric_domain="relative-linear")

    provisional = profile("04_provisional_effective_rectified_fallback.json").psf
    with pytest.raises(CalibrationBridgeError, match="select an approximation"):
        provisional.kernel()
    assert np.asarray(provisional.kernel(sampling_policy="point-sampled")).sum() == pytest.approx(1.0)


def test_pixel_center_convention_camera_rays_and_native_rectified_mapping():
    geometry = profile("03_anisotropic_row_timing_conditional_noise.json").geometry
    np.testing.assert_allclose(geometry.map_point(0.0, 0.0, from_domain="native", to_domain="rectified"), (2, 1))
    np.testing.assert_allclose(geometry.map_point(2.0, 1.0, from_domain="rectified", to_domain="native"), (0, 0))
    np.testing.assert_allclose(geometry.camera_ray(1.5, 1.5), (0, 0, 1), atol=1e-12)
    ray_native_origin = geometry.camera_ray(0.0, 0.0, coordinate_domain="native")
    assert ray_native_origin[0] == pytest.approx((2.0 - 1.5) / 900.0, abs=1e-9)
    assert ray_native_origin[1] == pytest.approx((1.0 - 1.5) / 900.0, abs=1e-9)
    with pytest.raises(CalibrationBridgeError, match="outside"):
        geometry.camera_ray(5, 5)
    without_row_map = profile("01_ideal_identity.json").geometry
    with pytest.raises(CalibrationBridgeError, match="without an explicit source-row"):
        without_row_map.source_row_at(1, 1, coordinate_domain="native")
    assert global_pixel_xy((1.25, 2.5), (10, 20)) == pytest.approx((11.25, 22.5))


def test_global_and_row_timing_are_explicit_and_unmapped_rows_are_unavailable():
    global_timing = profile("01_ideal_identity.json").timing
    global_sample = global_timing.at_pixel(10, 20, coordinate_domain="native")
    assert global_sample.available
    assert global_sample.exposure_duration_s == pytest.approx(0.004)
    assert (global_sample.exposure_start_offset_s, global_sample.exposure_mid_offset_s,
            global_sample.exposure_end_offset_s) == pytest.approx((-0.002, 0, 0.002))
    assert global_timing.nominal_fps == 240

    row_profile = profile("03_anisotropic_row_timing_conditional_noise.json")
    row = row_profile.timing.at_pixel(1, 1, coordinate_domain="rectified", geometry=row_profile.geometry)
    assert row.available
    assert row.row_offset_s == pytest.approx(-0.0005)
    assert row.exposure_mid_offset_s == 0
    unmapped = row_profile.timing.at_pixel(1, 1, coordinate_domain="distorted")
    assert not unmapped.available
    assert "mapping" in unmapped.reason or "Source sensor row" in unmapped.reason

    metadata_only = profile("04_provisional_effective_rectified_fallback.json").timing
    sample = metadata_only.at_pixel(0, 0, coordinate_domain="rectified")
    assert metadata_only.nominal_fps == 240
    assert not sample.available and sample.exposure_duration_s is None
    assert "unavailable" in sample.reason


def test_synthetic_conditional_noise_and_exported_evaluator_golden_parity_and_units():
    smooth = profile("03_anisotropic_row_timing_conditional_noise.json").noise
    prediction = smooth.predict(0.5, 0.02, -0.01,
                                feature_stencil="3x3 Sobel /8, synthetic normalized luma")
    expected_location = 0.0002 + 0.0001 * 0.5 + 0.00005 * 0.02 - 0.00003 * -0.01 + 0.00001 * 0.02 * -0.01
    assert prediction.residual_location == pytest.approx(expected_location)
    assert prediction.alpha > 0 and prediction.beta > 0

    model = _ggd_model()
    record = profile("04_provisional_effective_rectified_fallback.json").component("noise")
    provider = ExportedGgdNoise(record, model, "3x3 Sobel", "normalized luma code per pixel",
                                "OpenCV Sobel default reflect-101")
    expected_code, gx, gy = 0.51, 0.003, -0.01
    raw = _evaluate_exported_noise_model(model, expected_code * 255.0, gx, gy)
    got = provider.predict(expected_code, gx, gy, feature_stencil="3x3 Sobel")
    assert (got.residual_location, got.alpha, got.beta) == pytest.approx(
        (raw["mu"] / 255.0, raw["alpha"] / 255.0, raw["beta"]))
    assert got.units == "normalized-code"
    assert got.fallback in ("interpolated", "sparse-neighborhood-interpolation")
    assert got.location_reference == "leave-one-decoded-frame-out reference"
    clipped = provider.predict(1.1, 1.2, 0.0, feature_stencil="3x3 Sobel")
    assert clipped.input_clipped
    assert clipped.fallback
    nearest = ExportedGgdNoise(record, _ggd_model(sparse=True), "3x3 Sobel", "normalized luma code per pixel",
                               "OpenCV Sobel default reflect-101")
    fallback = nearest.predict(0.99, 0.99, 0.99, feature_stencil="3x3 Sobel")
    assert fallback.fallback == "nearest-populated-cell"
    assert fallback.alpha > 0 and fallback.beta > 0
    with pytest.raises(CalibrationBridgeError, match="stencil"):
        provider.predict(0.5, 0, 0, feature_stencil="different-Sobel")
    with pytest.raises(CalibrationBridgeError, match="finite"):
        provider.predict(float("nan"), 0, 0, feature_stencil="3x3 Sobel")


def test_conditional_noise_reference_evaluator_golden_vector():
    model = _ggd_model()
    for i in range(6):
        for j in range(3):
            for k in range(3):
                model["parameters"]["values"][i][j][k] = [2.0, 4.0, 1.5]
    record = profile("04_provisional_effective_rectified_fallback.json").component("noise")
    provider = ExportedGgdNoise(record, model, "3x3 Sobel", "normalized luma code per pixel",
                                "OpenCV Sobel default reflect-101")
    result = provider.predict(0.5, 0.0, 0.0, feature_stencil="3x3 Sobel")
    assert result.residual_location == pytest.approx(2.0 / 255.0)
    assert result.alpha == pytest.approx(4.0 / 255.0)
    assert result.beta == pytest.approx(1.5)
    assert result.location_reference == "leave-one-decoded-frame-out reference"


def test_affine_code_conversion_scales_background_and_ggd_scale_consistently():
    assert convert_code_values(128.0, (0, 255), (0, 1)) == pytest.approx(128 / 255)
    np.testing.assert_allclose(convert_code_values(np.array([0, 255]), (0, 255), (16, 235)), [16, 235])
    mu, alpha, beta = convert_ggd_affine(128.0, 4.0, 1.7, (0, 255), (0, 1))
    assert mu == pytest.approx(128 / 255)
    assert alpha == pytest.approx(4 / 255)
    assert beta == pytest.approx(1.7)


def test_compatibility_rejects_mismatches_and_requires_explicit_experimental_choices():
    candidate = profile("05_invalid_corrupt_lut_and_absent_timing.json")
    mismatches = json.loads((FIXTURES / "05_invalid_corrupt_lut_and_absent_timing.json").read_text())["mismatchInputs"]
    base = {"imageSize": [1280, 720], "fullImageSize": [1280, 720], "imageDomain": "native",
            "codeRange": [0, 1], "channel": "Y", "colorSpace": "normalized-luma-code",
            "focusDistanceDiopters": 0.5, "processingProfileId": "mock-invalid-v1"}
    assert not validate_compatibility({**base, **mismatches["wrongResolution"]}, candidate, {}).compatible
    assert not validate_compatibility({**base, **mismatches["wrongCodeRange"]}, candidate, {}).compatible
    assert not validate_compatibility({**base, **mismatches["wrongFocus"]}, candidate, {}).compatible
    assert not validate_compatibility({**base, **mismatches["wrongProcessingProfile"]}, candidate, {}).compatible
    assert not validate_compatibility({**base, "channel": "R"}, candidate, {}).compatible
    assert candidate.component("timing").status == ComponentStatus.ABSENT
    assert candidate.component("response").status == ComponentStatus.UNSUPPORTED

    provisional = profile("04_provisional_effective_rectified_fallback.json")
    spec = {"imageSize": [1280, 720], "fullImageSize": [1280, 720], "imageDomain": "rectified",
            "codeRange": [0, 1], "channel": "Y", "colorSpace": "normalized-luma-code",
            "captureProfileId": provisional.capture_profile_id,
            "processingProfileId": provisional.processing_profile_id}
    model = {"psfId": "effective-sigma-0.9"}
    assert not validate_compatibility(spec, provisional, model).compatible
    model.update({"allowExperimentalFallbacks": ["psf"], "psfSamplingPolicy": "point-sampled"})
    report = validate_compatibility(spec, provisional, model)
    assert report.compatible and report.status == "compatible-with-fallbacks"
    assert any("psf-sampling" in value for value in report.selected_fallbacks)


def _calibration_export():
    black = 12.0
    linear_samples = np.linspace(0.0, 1.0, 256)
    recorded_samples = black + (255.0 - black) * linear_samples**2.2
    inverse_samples = np.clip((np.arange(256, dtype=float) - black) / (255.0 - black), 0.0, 1.0)**(1.0 / 2.2)
    forward_inverse = {"forwardLinearToRecordedCode": recorded_samples.tolist(),
                       "inverseRecordedCodeToRelativeLinear": inverse_samples.tolist()}
    noise = _ggd_model(sparse=True)
    noise.update({
        "model": "conditional-generalized-gaussian-marginal-luma",
        "units": {"alpha": "Y luma code value 0-255", "beta": "dimensionless"},
        "processingProfile": {"separateAppliedProfiles": ["high-speed-h264|yuv420p|bt709"]},
        "parameters": {"values": noise["parameters"]["values"],
                       "gridOrder": ["intensityBin", "gxBin", "gyBin", "muAlphaBeta"]},
    })
    return {
        "schema": CALIBRATION_SCHEMA,
        "cameraId": "synthetic-camera",
        "modes": {"720p240": {
            "imageSize": [1280, 720],
            "profile": {"profile": "camera2-high-speed", "focusDistanceDiopters": 0.5,
                        "cropRegion": [0, 0, 1280, 720], "videoStabilizationMode": "off",
                        "trackingExposureTimeNsRequested": 1_500_000, "exposureTimeNs": 4_000_000,
                        "iso": 800, "frameDurationNs": 4_168_750, "fpsRange": [240, 240],
                        "measuredSensorFps": 240.0, "highSpeedRecording": True,
                        "recordingSize": {"width": 1280, "height": 720}},
            "solution": {"cameraMatrix": [[1000, 0, 639.5], [0, 1000, 359.5], [0, 0, 1]],
                         "distortionOpenCV": [0, 0, 0, 0, 0], "imageSize": [1280, 720],
                         "nativeToRectified": [[1, 0, 1], [0, 1, 2], [0, 0, 1]],
                         "sourceRowLookup": [[10, 12], [14, 16]],
                         "sourceRowLookupOriginXY": [1, 2], "sourceRowLookupDomain": "rectified",
                         "rectificationId": "synthetic-map-v1",
                         "meetsTarget": True},
            "photometricResponse": {"exposureBracketResponse": {"rendererCurve": {
                "status": "provisional", "forwardAndInverseLuts256": {
                    "R": {**forward_inverse, "blackCode": black, "validRecordedCodeRange": [13, 254]},
                    "G": {**forward_inverse, "blackCode": black, "validRecordedCodeRange": [13, 254]},
                    "B": {**forward_inverse, "blackCode": black, "validRecordedCodeRange": [13, 254]},
                }}}},
            "effectivePsf": {"status": "estimated", "covariancePx2": [[0.81, 0], [0, 0.81]],
                             "coordinateDomain": "locally rectified marker-patch pixel coordinates",
                             "scope": "effective display and ISP blur"},
            "temporalCameraCalibration": {"status": "metadata-derived-provisional",
                "timingModel": {"status": "unavailable", "reason": "sensor row mapping missing"}},
            "noiseModel": noise,
        }},
        "rendererModels": {"schema": RENDERER_INDEX_SCHEMA,
            "processingProfile": "camera2-isp-h264-mp4",
            "coordinateConvention": "distorted image coordinates use top-left pixel centers (0,0)",
            "models": {
                "cameraGeometry": {"status": "validated", "jsonPointer": "/modes/720p240/solution",
                                   "validation": {"status": "passed", "source": "synthetic golden"},
                                   "fitDiagnostics": {"fitRmsPx": 0.1},
                                   "units": "native distorted image pixels"},
                "cameraResponse": {"status": "provisional", "jsonPointer": "/modes/720p240/photometricResponse/exposureBracketResponse/rendererCurve"},
                "effectivePsf": {"status": "estimated", "jsonPointer": "/modes/720p240/effectivePsf"},
                "exposureTiming": {"status": "unavailable", "jsonPointer": "/modes/720p240/temporalCameraCalibration"},
                "conditionalNoise": {"status": "provisional", "jsonPointer": "/modes/720p240/noiseModel"},
            }},
    }


def test_adapter_follows_current_export_pointers_and_never_treats_rgb_as_luma():
    exported = _calibration_export()
    luma = adapt_monitor_calibration(exported)
    assert luma.geometry.record.status == ComponentStatus.VALIDATED
    assert luma.response is None and luma.component("response").status == ComponentStatus.UNSUPPORTED
    assert "per RGB channel" in luma.component("response").notes[0]
    assert luma.psf is not None and luma.psf.sampling_convention == "unspecified"
    assert luma.geometry.map_point(0, 0, from_domain="native", to_domain="rectified") == pytest.approx((1, 2))
    assert luma.geometry.source_row_at(0, 0, coordinate_domain="native") == pytest.approx(10)
    assert luma.geometry.rectification_id == "synthetic-map-v1"
    assert "index validation" in luma.geometry.record.validity
    assert any("fitDiagnostics" in note for note in luma.geometry.record.notes)
    assert luma.timing.nominal_fps == 240
    timing_sample = luma.timing.at_pixel(0, 0, coordinate_domain="native")
    assert not timing_sample.available and timing_sample.exposure_duration_s is None
    assert luma.capture_settings.requested_tracking_exposure_s == pytest.approx(0.0015)
    assert luma.capture_settings.applied_exposure_s == pytest.approx(0.004)
    assert luma.capture_settings.applied_iso == 800
    assert luma.capture_settings.recording_size_wh == (1280, 720)
    assert luma.capture_settings.scope == "mode-level metadata; not a per-frame timing join"
    assert luma.capture_settings.source_metadata["trackingExposureTimeNsRequested"] == 1_500_000
    assert luma.capture_settings.temporal_metadata["timingModel"]["status"] == "unavailable"
    with pytest.raises(TypeError):
        luma.capture_settings.source_metadata["exposureTimeNs"] = 1
    assert luma.noise is not None
    assert luma.noise.record.processing_profile_id == "high-speed-h264|yuv420p|bt709"
    assert luma.camera_profile.geometry.status == "validated"
    assert luma.camera_profile.response.status == "unavailable"
    assert "per RGB channel" in luma.camera_profile.response.note

    processing_id = "high-speed-h264|yuv420p|bt709"
    red = adapt_monitor_calibration(exported, intensity_channel="R", response_channel="R",
                                    processing_profile_id=processing_id)
    assert red.response is not None and red.response.channel == "R"
    assert red.response.record.status == ComponentStatus.PROVISIONAL
    channel_curve = exported["modes"]["720p240"]["photometricResponse"]["exposureBracketResponse"]["rendererCurve"]["forwardAndInverseLuts256"]["R"]
    encoded = red.response.encode(0.4)
    assert encoded.value == pytest.approx(encode_relative_linear(channel_curve, 0.4)["value"] / 255.0)
    red_linear = red.response.decode(encoded.value)
    assert red_linear.value == pytest.approx(0.4, abs=0.005)
    assert red_linear.value == pytest.approx(decode_recorded_code(channel_curve, encoded.value * 255.0)["value"], abs=1e-12)
    assert red.noise is not None
    expected = _evaluate_exported_noise_model(exported["modes"]["720p240"]["noiseModel"], 128.0, 0.01, 0.0)
    got = red.noise.predict(128 / 255.0, 0.01, 0.0, feature_stencil="3x3 Sobel")
    assert got.residual_location == pytest.approx(expected["mu"] / 255.0)
    assert got.alpha == pytest.approx(expected["alpha"] / 255.0)
    assert got.fallback == expected["fallback"]
    assert red.noise.feature_border == "OpenCV Sobel default reflect-101"

    multiple_profiles = copy.deepcopy(exported)
    profile_a = copy.deepcopy(exported["modes"]["720p240"]["noiseModel"])
    profile_b = copy.deepcopy(exported["modes"]["720p240"]["noiseModel"])
    profile_a["processingProfile"]["separateAppliedProfiles"] = ["profile-a"]
    profile_b["processingProfile"]["separateAppliedProfiles"] = ["profile-b"]
    multiple_profiles["modes"]["720p240"]["noiseModel"] = {
        "status": "separate-profiles",
        "byProcessingProfile": {
            "profile-a": profile_a,
            "profile-b": profile_b,
        },
    }
    unresolved = adapt_monitor_calibration(multiple_profiles, intensity_channel="R", response_channel="R")
    assert unresolved.noise is None
    assert unresolved.component("noise").status == ComponentStatus.UNSUPPORTED
    selected = adapt_monitor_calibration(multiple_profiles, intensity_channel="R", response_channel="R",
                                         processing_profile_id="profile-a")
    assert selected.noise is not None
    assert selected.noise.record.processing_profile_id == "profile-a"


def test_adapter_rejects_wrong_length_export_lut():
    exported = _calibration_export()
    curve = exported["modes"]["720p240"]["photometricResponse"]["exposureBracketResponse"]["rendererCurve"]
    curve["forwardAndInverseLuts256"]["R"]["forwardLinearToRecordedCode"] = \
        curve["forwardAndInverseLuts256"]["R"]["forwardLinearToRecordedCode"][:-1]
    adapted = adapt_monitor_calibration(exported, intensity_channel="R", response_channel="R",
                                        processing_profile_id="high-speed-h264|yuv420p|bt709")
    assert adapted.response is None
    assert adapted.component("response").status == ComponentStatus.UNSUPPORTED
    assert any("exactly 256" in note for note in adapted.component("response").notes)


def test_adapter_marks_unresolved_renderer_pointer_unsupported_without_falling_back():
    exported = _calibration_export()
    exported["rendererModels"]["models"]["cameraGeometry"]["jsonPointer"] = "/modes/720p240/missingSolution"
    adapted = adapt_monitor_calibration(exported)
    assert adapted.geometry is None
    assert adapted.component("geometry").status == ComponentStatus.UNSUPPORTED
    assert any("did not resolve" in note for note in adapted.component("geometry").notes)


def test_adapter_does_not_import_direct_model_data_omitted_from_present_index():
    exported = _calibration_export()
    del exported["rendererModels"]["models"]["effectivePsf"]
    adapted = adapt_monitor_calibration(exported)
    assert adapted.psf is None
    assert adapted.component("psf").status == ComponentStatus.UNSUPPORTED
    assert any("direct-path values are not trusted" in note for note in adapted.component("psf").notes)


def test_unknown_export_schema_is_explicitly_unsupported_and_old_v1_direct_paths_load():
    unsupported_fixture = json.loads((FIXTURES / "07_unsupported_calibration_schema.json").read_text())
    unknown = adapt_monitor_calibration(unsupported_fixture)
    assert unknown.status == ComponentStatus.UNSUPPORTED
    assert unknown.camera_profile is None
    assert all(record.status == ComponentStatus.UNSUPPORTED for record in unknown.provenance())

    old_v1 = _calibration_export()
    del old_v1["rendererModels"]
    adapted = adapt_monitor_calibration(old_v1, intensity_channel="G", response_channel="G",
                                        processing_profile_id="high-speed-h264|yuv420p|bt709")
    assert adapted.geometry is not None
    assert adapted.response is not None
    assert adapted.component("timing").status == ComponentStatus.ABSENT


def test_current_v1_report_without_generic_models_keeps_components_unavailable():
    report = {"schema": CALIBRATION_SCHEMA, "cameraId": "existing-camera",
              "cameraMetadata": {"intrinsicCalibration": [900, 900, 640, 360, 0]},
              "modes": {"720p240": {"imageSize": [1280, 720],
                                     "profile": {"profile": "camera2-high-speed"},
                                     "solution": None}}}
    adapted = adapt_monitor_calibration(report)
    assert adapted.image_size == (1280, 720)
    assert adapted.capture_profile_id == "camera2-high-speed"
    assert adapted.geometry is None
    assert adapted.camera_profile.geometry.status == "unavailable"
    assert adapted.response is None and adapted.psf is None and adapted.noise is None
    assert adapted.encoding_is_explicit is False
    assert "no structured input channel" in adapted.camera_profile.response.note
    assert adapted.timing.nominal_fps is None
    assert not adapted.timing.at_pixel(0, 0, coordinate_domain="native").available
    incomplete_spec = {"imageSize": [1280, 720], "imageDomain": "native"}
    incomplete = validate_compatibility(incomplete_spec, adapted, {})
    assert not incomplete.compatible and any("does not declare image encoding" in e for e in incomplete.errors)
    explicit_spec = {**incomplete_spec, "channel": "Y", "colorSpace": "normalized-luma-code",
                     "codeRange": [0, 1], "originalBitDepth": 8, "quantizationStep": 1 / 255,
                     "captureProfileId": adapted.capture_profile_id}
    assert validate_compatibility(explicit_spec, adapted, {}).compatible


def test_direct_v1_geometry_retains_failed_validity_and_keeps_modes_separate():
    report = _calibration_export()
    video_mode = report["modes"]["720p240"]
    video_mode["solution"].update({"meetsTarget": False, "fitRmsPx": 1.554,
                                   "targetRmsPx": 0.5, "worstHeldOutRmsPx": 1.7})
    full_mode = copy.deepcopy(video_mode)
    full_mode["imageSize"] = [4032, 3024]
    full_mode["solution"]["imageSize"] = [4032, 3024]
    full_mode["solution"]["cameraMatrix"][0][0] = 2000
    report["modes"]["full-res"] = full_mode
    failed_mode = copy.deepcopy(video_mode)
    failed_mode["solution"] = {"imageSize": [1280, 720], "meetsTarget": False, "error": "no stable fit"}
    report["modes"]["failed"] = failed_mode

    video = adapt_monitor_calibration(report, mode="720p240")
    still = adapt_monitor_calibration(report, mode="full-res")
    failed = adapt_monitor_calibration(report, mode="failed")
    assert video.geometry.record.status == ComponentStatus.PROVISIONAL
    assert "worstHeldOutRmsPx=1.7" in video.geometry.record.validity
    assert video.geometry.image_size == (1280, 720)
    assert still.geometry.image_size == (4032, 3024)
    assert still.geometry.camera_matrix[0][0] == 2000
    assert video.geometry.camera_matrix[0][0] == 1000
    assert video.geometry is not still.geometry
    assert video.component("geometry").mode == "720p240"
    assert still.component("geometry").mode == "full-res"
    assert failed.geometry is None
    assert failed.component("geometry").status == ComponentStatus.UNSUPPORTED
    assert not validate_compatibility(
        {"imageSize": [4032, 3024], "imageDomain": "native", "codeRange": [0, 1],
         "channel": "Y", "colorSpace": "normalized-luma-code", "originalBitDepth": 8,
         "quantizationStep": 1 / 255}, video, {}).compatible


def test_h264_yuv_and_full_resolution_profiles_remain_separate():
    yuv = profile("01_ideal_identity.json")
    h264 = profile("04_provisional_effective_rectified_fallback.json")
    still = profile("06_full_res_still_profile.json")
    assert yuv.image_size == h264.image_size == (1280, 720)
    assert yuv.capture_profile_id != h264.capture_profile_id
    assert still.image_size == (4032, 3024)
    assert still.capture_profile_id == "synthetic-full-res-jpeg"
    mismatch = validate_compatibility(
        {"imageSize": [4032, 3024], "imageDomain": "native", "codeRange": [0, 1],
         "channel": "Y", "colorSpace": "normalized-luma-code", "captureProfileId": "synthetic-full-res-jpeg"},
        h264, {})
    assert not mismatch.compatible


def test_shading_is_queryable_but_background_and_foreground_application_are_explicit():
    camera = profile("03_anisotropic_row_timing_conditional_noise.json")
    shading = camera.shading
    assert shading is not None
    center_gain = shading.gain_at(1.5, 1.5, coordinate_domain="rectified")
    assert center_gain.value == pytest.approx((0.8 + 1.0 + 1.0 + 1.25) / 4)
    with pytest.raises(OutOfDomainError):
        shading.gain_at(20, 20, coordinate_domain="rectified")
    assert shading.gain_at(20, 20, coordinate_domain="rectified", outside="clip").clipped
    with pytest.raises(CalibrationBridgeError, match="not native"):
        shading.gain_at(1, 1, coordinate_domain="native")

    input_spec = {"imageSize": [4, 4], "imageDomain": "rectified", "codeRange": [0, 1],
                  "channel": "Y", "colorSpace": "normalized-luma-code",
                  "captureProfileId": camera.capture_profile_id,
                  "processingProfileId": camera.processing_profile_id,
                  "backgroundAlreadyProcessed": True}
    model = {"shadingId": "synthetic-map"}
    blocked = validate_compatibility(input_spec, camera, model)
    assert not blocked.compatible
    assert any("already processed background" in error for error in blocked.errors)
    model.update({"allowExperimentalFallbacks": ["shading"],
                  "shadingApplicationSemantics": "foreground-linear-normalization"})
    input_spec["backgroundAlreadyProcessed"] = False
    assert validate_compatibility(input_spec, camera, model).compatible


def test_conditional_noise_compatibility_requires_stencil_units_and_border_contract():
    camera = profile("03_anisotropic_row_timing_conditional_noise.json")
    spec = {"imageSize": [4, 4], "imageDomain": "rectified", "codeRange": [0, 1],
            "channel": "Y", "colorSpace": "normalized-luma-code",
            "captureProfileId": camera.capture_profile_id,
            "processingProfileId": camera.processing_profile_id}
    model = {"noiseId": "conditional-smooth"}
    incomplete_identity = {key: value for key, value in spec.items()
                           if key not in ("captureProfileId", "processingProfileId")}
    identity_report = validate_compatibility(incomplete_identity, camera, model)
    assert not identity_report.compatible
    assert any("captureProfileId" in error for error in identity_report.errors)
    assert any("processingProfileId" in error for error in identity_report.errors)
    report = validate_compatibility(spec, camera, model)
    assert not report.compatible
    assert any("noiseFeatureStencil" in error for error in report.errors)
    model.update({"noiseFeatureStencil": camera.noise.feature_stencil,
                  "noiseFeatureBorder": camera.noise.feature_border,
                  "noiseGradientUnits": camera.noise.gradient_units})
    assert validate_compatibility(spec, camera, model).compatible


def test_compatibility_flags_psf_double_counting_and_requires_domain_choice():
    provisional = profile("04_provisional_effective_rectified_fallback.json")
    spec = {"imageSize": [1280, 720], "imageDomain": "rectified", "codeRange": [0, 1],
            "channel": "Y", "colorSpace": "normalized-luma-code",
            "captureProfileId": provisional.capture_profile_id,
            "processingProfileId": provisional.processing_profile_id}
    model = {"psfId": "effective", "allowExperimentalFallbacks": ["psf"],
             "psfSamplingPolicy": "point-sampled", "modeledImageFormationEffects": ["sampling"]}
    report = validate_compatibility(spec, provisional, model)
    assert not report.compatible
    assert any("already includes" in item for item in report.errors)
    model["allowDoubleCountedPsfApproximation"] = True
    assert validate_compatibility(spec, provisional, model).compatible
