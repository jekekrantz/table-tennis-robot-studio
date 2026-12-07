"""Synthetic accuracy checks for image-based marker corner refinement."""
from __future__ import annotations

import cv2
import numpy as np

from tools.analyze_monitor_corner_refinement import _target_marker_side_pixels
from tools.monitor_camera_calibration import Pattern
from tools.monitor_marker_template_refinement import refine_marker_corners


def _render_marker(marker_id: int, *, blur_sigma: float, noise_sigma: float,
                   seed: int, side: int = 98) -> tuple[np.ndarray, np.ndarray]:
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    marker = dictionary.generateImageMarker(marker_id, side)
    transform = np.asarray([[0.70, 0.08, 34.0],
                            [-0.04, 0.66, 28.0],
                            [0.0003, -0.00015, 1.0]], dtype=np.float64)
    frame = np.full((150, 170), 220, dtype=np.uint8)
    cv2.warpPerspective(marker, transform, (frame.shape[1], frame.shape[0]), frame,
                        flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_TRANSPARENT)
    if blur_sigma:
        frame = cv2.GaussianBlur(frame, (0, 0), blur_sigma)
    rng = np.random.default_rng(seed)
    observed = np.clip(frame.astype(np.float64) * 0.82 + 10.0 +
                       rng.normal(0.0, noise_sigma, frame.shape), 0, 255).astype(np.uint8)
    canonical = np.asarray([[-0.5, -0.5], [side - 0.5, -0.5],
                            [side - 0.5, side - 0.5], [-0.5, side - 0.5]],
                           dtype=np.float32)
    truth = cv2.perspectiveTransform(canonical.reshape(1, 4, 2),
                                     transform.astype(np.float32))[0]
    return observed, truth


def _inward_bias(corners: np.ndarray, amount: float) -> np.ndarray:
    horizontal = corners[1] - corners[0]
    horizontal /= np.linalg.norm(horizontal)
    vertical = corners[3] - corners[0]
    vertical /= np.linalg.norm(vertical)
    u_sign = np.asarray([1.0, -1.0, -1.0, 1.0])
    v_sign = np.asarray([1.0, 1.0, -1.0, -1.0])
    return corners - amount * (u_sign[:, None] * horizontal + v_sign[:, None] * vertical)


def _corner_rms(actual: np.ndarray, expected: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.sum((actual - expected) ** 2, axis=1))))


def test_template_fit_removes_exactly_known_inward_bias():
    image, truth = _render_marker(17, blur_sigma=0.0, noise_sigma=0.0, seed=3)
    biased = _inward_bias(truth, 0.6)

    refined, details = refine_marker_corners(image, 17, biased)

    assert details["accepted"]
    assert _corner_rms(refined, truth) < 0.25
    assert _corner_rms(refined, truth) < 0.4 * _corner_rms(biased, truth)


def test_template_fit_recovers_corners_with_blur_noise_and_photometric_change():
    image, truth = _render_marker(83, blur_sigma=0.45, noise_sigma=1.5, seed=20261203)
    biased = _inward_bias(truth, 0.6)

    refined, details = refine_marker_corners(image, 83, biased)

    assert details["accepted"]
    assert details["correlation"] > 0.9
    assert _corner_rms(refined, truth) < 0.5
    assert _corner_rms(refined, truth) < 0.65 * _corner_rms(biased, truth)


def test_psf_blurred_template_accepts_camera_sigma_scaled_to_rectified_marker():
    camera_sigma = 0.866
    image, truth = _render_marker(
        83, blur_sigma=camera_sigma, noise_sigma=2.0, seed=20261203)
    biased = _inward_bias(truth, 0.6)
    observed_side = float(np.mean(np.linalg.norm(
        np.roll(truth, -1, axis=0) - truth, axis=1)))
    template_sigma = camera_sigma * 98.0 / observed_side

    refined, details = refine_marker_corners(
        image, 83, biased, blur_sigma_px=template_sigma)

    assert details["accepted"]
    assert details["templateBlurSigmaPx"] == template_sigma
    assert _corner_rms(refined, truth) < 0.5


def test_projective_template_fit_is_available_for_comparison():
    image, truth = _render_marker(83, blur_sigma=0.45, noise_sigma=1.5, seed=20261203)
    biased = _inward_bias(truth, 0.6)

    refined, details = refine_marker_corners(
        image, 83, biased, motion_model=cv2.MOTION_HOMOGRAPHY)

    assert details["accepted"]
    assert details["warpModel"] == "homography"
    assert _corner_rms(refined, truth) < 0.5
    assert _corner_rms(refined, truth) < _corner_rms(biased, truth)


def test_template_fit_handles_the_larger_marker_layout():
    image, truth = _render_marker(41, blur_sigma=0.25, noise_sigma=0.7, seed=23, side=133)
    biased = _inward_bias(truth, 0.6)

    refined, details = refine_marker_corners(image, 41, biased, marker_side_px=133)

    assert details["accepted"]
    assert _corner_rms(refined, truth) < 0.3


def test_target_image_reports_the_actual_marker_template_size(tmp_path):
    pattern = Pattern((3440, 1440), (798.0, 335.0), 3800.0, 9)
    target_path = tmp_path / "target.png"
    assert cv2.imwrite(str(target_path), pattern.image)

    measured = _target_marker_side_pixels(target_path, [0, 1, 2, 17])

    assert measured == [112, 112, 112, 112]


def test_weak_or_large_shift_fit_preserves_original_corners():
    image, truth = _render_marker(29, blur_sigma=0.2, noise_sigma=0.5, seed=9)
    biased = _inward_bias(truth, 0.6)

    refined, details = refine_marker_corners(
        image, 29, biased, min_correlation=1.0, max_corner_shift_px=0.1)

    assert not details["accepted"]
    np.testing.assert_allclose(refined, biased, atol=1e-5, rtol=0.0)
