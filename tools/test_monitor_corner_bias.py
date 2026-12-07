"""Synthetic checks for marker-local corner bias estimation and removal."""
from __future__ import annotations

import cv2
import numpy as np

from tools.monitor_corner_bias import apply_marker_corner_bias, fit_marker_corner_bias
from tools.synthetic_monitor_geometry import make_optimizer_fixture


_U_SIGN = np.asarray([1.0, -1.0, -1.0, 1.0])
_V_SIGN = np.asarray([1.0, 1.0, -1.0, -1.0])


def _apply_known_inward_bias(view, horizontal_px, vertical_px):
    result = dict(view)
    quads = np.asarray(view["image"], dtype=np.float64).reshape(-1, 4, 2)
    horizontal = quads[:, 1] - quads[:, 0]
    vertical = quads[:, 3] - quads[:, 0]
    horizontal /= np.linalg.norm(horizontal, axis=1, keepdims=True)
    vertical /= np.linalg.norm(vertical, axis=1, keepdims=True)
    offsets = (horizontal_px * _U_SIGN[None, :, None] * horizontal[:, None, :] +
               vertical_px * _V_SIGN[None, :, None] * vertical[:, None, :])
    result["image"] = (quads + offsets).reshape(-1, 2).astype(np.float32)
    return result


def _apply_known_orientation_bias(view):
    result = dict(view)
    quads = np.asarray(view["image"], dtype=np.float64).reshape(-1, 4, 2)
    horizontal = quads[:, 1] - quads[:, 0]
    vertical = quads[:, 3] - quads[:, 0]
    horizontal /= np.linalg.norm(horizontal, axis=1, keepdims=True)
    vertical /= np.linalg.norm(vertical, axis=1, keepdims=True)
    cos2 = horizontal[:, 0] ** 2 - horizontal[:, 1] ** 2
    sin2 = 2.0 * horizontal[:, 0] * horizontal[:, 1]
    inward_u = 0.70 + 0.35 * cos2 - 0.25 * sin2
    inward_v = 0.55 - 0.20 * cos2 + 0.30 * sin2
    offsets = (inward_u[:, None, None] * _U_SIGN[None, :, None] * horizontal[:, None, :] +
               inward_v[:, None, None] * _V_SIGN[None, :, None] * vertical[:, None, :])
    result["image"] = (quads + offsets).reshape(-1, 2).astype(np.float32)
    return result


def _heldout_projection_error(view, truth):
    pose = truth["poses"][int(view["pose"])]
    expected = cv2.projectPoints(
        view["object"], np.asarray(pose["rotationVector"], dtype=np.float64),
        np.asarray(pose["translationVector"], dtype=np.float64),
        np.asarray(truth["cameraMatrix"], dtype=np.float64),
        np.asarray(truth["distortionOpenCV"], dtype=np.float64))[0].reshape(-1, 2)
    delta = np.asarray(view["image"], dtype=np.float64) - expected
    return float(np.sqrt(np.mean(np.sum(delta * delta, axis=1))))


def test_bias_fit_recovers_known_inward_offsets_on_exact_curved_monitor_data():
    views, truth = make_optimizer_fixture(measurement_sigma_px=0.0, seed=20261203)
    biased = [_apply_known_inward_bias(view, 0.75, 0.55) for view in views]
    model = fit_marker_corner_bias(
        biased[:-1], np.asarray(truth["cameraMatrix"]),
        np.asarray(truth["distortionOpenCV"]))
    corrected = apply_marker_corner_bias(biased[-1], model)

    intercept = np.asarray(model["coefficientsUvPx"])[0]
    assert np.allclose(intercept, [0.75, 0.55], atol=0.04)
    assert _heldout_projection_error(corrected, truth) < 0.05


def test_bias_fit_reduces_noisy_curved_monitor_measurements_below_half_pixel():
    views, truth = make_optimizer_fixture(
        measurement_sigma_px=0.10, seed=20261204)
    biased = [_apply_known_inward_bias(view, 0.70, 0.50) for view in views]
    model = fit_marker_corner_bias(
        biased[:-1], np.asarray(truth["cameraMatrix"]),
        np.asarray(truth["distortionOpenCV"]))
    corrected = apply_marker_corner_bias(biased[-1], model)

    assert _heldout_projection_error(biased[-1], truth) > 0.75
    assert _heldout_projection_error(corrected, truth) < 0.25


def test_orientation_sensitive_bias_fit_recovers_edge_angle_dependent_offsets():
    views, truth = make_optimizer_fixture(measurement_sigma_px=0.0, seed=20261205)
    biased = [_apply_known_orientation_bias(view) for view in views]
    matrix = np.asarray(truth["cameraMatrix"])
    distortion = np.asarray(truth["distortionOpenCV"])
    model = fit_marker_corner_bias(
        biased[:-1], matrix, distortion, orientation_sensitive=True)
    corrected = apply_marker_corner_bias(biased[-1], model)

    assert model["featureNames"][-2:] == ["edgeOrientationCos2", "edgeOrientationSin2"]
    assert _heldout_projection_error(corrected, truth) < 0.10
