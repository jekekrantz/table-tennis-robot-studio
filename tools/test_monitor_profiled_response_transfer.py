"""Synthetic checks for profile-matched gray-swatch response rendering."""
from __future__ import annotations

import numpy as np

from tools.fit_synthetic_monitor_alignment import _prepare_sparse_render_source
from tools.monitor_camera_calibration import _renderer_response_profiles
from tools.prepare_monitor_alignment_dataset import (
    _capture_processing_profile,
    _photometric_models_by_profile,
)


def _view_fit(profile: str, pose: int, gain: float = 204.0,
              black: float = 12.0) -> dict:
    channels = {
        name: {"offsetCode": black, "gainCode": gain, "gamma": 1.0}
        for name in ("red", "green", "blue")
    }
    return {"processingProfileId": profile, "pose": pose,
            "channels": channels}


def test_gray_field_response_maps_display_codes_to_captured_luma():
    profile = "high-speed-h264|{\"exposureTimeNs\":4000000,\"iso\":800}"
    model = _renderer_response_profiles(
        [_view_fit(profile, pose) for pose in (1, 2, 3)])[profile]
    assert model["status"] == "provisional"
    assert model["blackCode"] == 12.0
    assert np.isclose(model["response"]["255"], 204.0)

    source = np.asarray([[0, 128, 255]], dtype=np.uint8)
    rendered, camera_gain, black_code = _prepare_sparse_render_source(
        source, (3, 1), (3, 1), model)
    predicted = rendered + black_code
    assert camera_gain.shape == (1, 3)
    assert np.allclose(predicted, [[12.0, 114.4, 216.0]], atol=0.1)


def test_gray_field_response_lut_preserves_fitted_gamma():
    profile = "high-speed-h264|nonlinear-profile"
    channels = {
        name: {"offsetCode": 10.0, "gainCode": 210.0, "gamma": 2.2}
        for name in ("red", "green", "blue")
    }
    model = _renderer_response_profiles([{
        "processingProfileId": profile, "pose": 1, "channels": channels,
    }])[profile]
    source = np.asarray([[16, 128, 255]], dtype=np.uint8)
    rendered, _, black_code = _prepare_sparse_render_source(
        source, (3, 1), (3, 1), model)
    predicted = rendered + black_code
    expected = 10.0 + 210.0 * (source.astype(np.float64) / 255.0) ** 2.2
    assert np.allclose(predicted, expected, atol=0.02)


def test_dataset_uses_only_exact_profile_and_prefers_full_shading_model():
    matching = "high-speed-h264|profile-a"
    other = "high-speed-h264|profile-b"
    response_model = {
        "status": "provisional", "levels": [16, 255],
        "response": {"16": 1.0, "255": 204.0},
        "blackCode": 12.0, "screenMap": [[1.0]], "cameraMap": [[1.0]],
    }
    shading_model = {
        "status": "estimated", "levels": [16, 255],
        "response": {"16": 2.0, "255": 220.0},
        "blackCode": 4.0, "screenMap": [[1.0]], "cameraMap": [[1.0]],
    }
    report = {
        "shadingCalibration": {"status": "separate-profiles",
                               "byProcessingProfile": {matching: shading_model}},
        "photometricResponse": {"rendererModelsByProcessingProfile": {
            matching: response_model, other: response_model}},
    }
    selected = _photometric_models_by_profile(report, {matching, other})
    assert selected[matching] is shading_model
    assert selected[other] is response_model
    assert _photometric_models_by_profile(report, {"high-speed-h264|unseen"}) == {}


def test_lossless_yuv_and_h264_use_distinct_applied_profiles():
    item = {
        "profile": {"exposureTimeNs": 8_000_000, "iso": 400,
                    "focusDistanceDiopters": 2.5},
        "diagnosticProfile": {"exposureTimeNs": 4_000_000, "iso": 800,
                              "focusDistanceDiopters": 2.5},
    }
    h264_id, h264_profile = _capture_processing_profile(
        item, "opencv-h264-fallback")
    yuv_id, yuv_profile = _capture_processing_profile(
        item, "lossless-camera2-yuv420")
    assert h264_id.startswith("high-speed-h264|")
    assert yuv_id.startswith("lossless-yuv420-diagnostic|")
    assert h264_id != yuv_id
    assert h264_profile["exposureTimeNs"] == 8_000_000
    assert yuv_profile["exposureTimeNs"] == 4_000_000
