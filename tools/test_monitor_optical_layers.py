"""Synthetic checks for fitting effective glass thickness on curved screens."""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from monitor_camera_calibration import look_at, surface_points  # noqa: E402
from monitor_optical_layers import (  # noqa: E402
    apparent_screen_points,
    camera_center,
    fit_layered,
)


def _layer_fixture(thickness_mm: float = 2.5):
    camera_size = (1280, 720)
    display_size = (1720, 720)
    display_mm = (798.0, 335.0)
    radius = 3800.0
    matrix = np.asarray([[1000.0, 0.0, 639.5],
                         [0.0, 1020.0, 359.5],
                         [0.0, 0.0, 1.0]], dtype=np.float64)
    distortion = np.zeros(5, dtype=np.float64)

    centers = np.asarray([(x, y) for y in np.linspace(80, 640, 8)
                          for x in np.linspace(90, 1630, 12)], dtype=np.float32)
    half_width, half_height = 8.0, 8.0
    display_points = np.stack((centers + [-half_width, -half_height],
                               centers + [half_width, -half_height],
                               centers + [half_width, half_height],
                               centers + [-half_width, half_height]), axis=1)
    object_points = surface_points(display_points.reshape(-1, 2), display_size,
                                   display_mm, radius).reshape(-1, 3)
    poses = (((0.0, 0.0, -850.0), (0.0, 0.0, 0.0)),
             ((250.0, 0.0, -950.0), (0.0, 0.0, 0.0)),
             ((-250.0, 0.0, -950.0), (0.0, 0.0, 0.0)),
             ((0.0, 160.0, -900.0), (0.0, 0.0, 0.0)),
             ((0.0, -160.0, -900.0), (0.0, 0.0, 0.0)),
             ((300.0, 120.0, -1000.0), (0.0, 40.0, 0.0)),
             ((-300.0, -100.0, -1000.0), (0.0, -40.0, 0.0)))
    views = []
    for pose_id, (position, aim) in enumerate(poses):
        rotation, translation = look_at(np.asarray(position, dtype=np.float64),
                                        np.asarray(aim, dtype=np.float64))
        apparent = apparent_screen_points(object_points,
                                           camera_center(rotation, translation),
                                           radius, thickness_mm, 1.5)
        image = cv2.projectPoints(apparent, rotation, translation,
                                  matrix, distortion)[0].reshape(-1, 2)
        views.append({"object": object_points.copy(), "image": image.astype(np.float32),
                      "size": camera_size, "pose": pose_id})
    flags = (cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_FOCAL_LENGTH |
             cv2.CALIB_FIX_PRINCIPAL_POINT | cv2.CALIB_ZERO_TANGENT_DIST |
             cv2.CALIB_FIX_K1 | cv2.CALIB_FIX_K2 | cv2.CALIB_FIX_K3)
    return views, matrix, radius, flags


def test_zero_thickness_is_exact_identity():
    points = np.asarray([[12.0, 4.0, -0.02], [-140.0, 50.0, -2.5]])
    output = apparent_screen_points(points, [0.0, 0.0, -800.0], 3800.0, 0.0)
    np.testing.assert_array_equal(output, points.astype(np.float32))


def test_refracted_points_obey_renderer_inverse_map():
    from synthetic_monitor_geometry import camera_to_display_map

    camera_size = (1280, 720)
    display_size = (1720, 720)
    display_mm = (798.0, 335.0)
    radius = 3800.0
    matrix = np.asarray([[1000.0, 0.0, 639.5],
                         [0.0, 1000.0, 359.5],
                         [0.0, 0.0, 1.0]], dtype=np.float64)
    rotation = np.zeros((3, 1), dtype=np.float64)
    translation = np.asarray([[0.0], [0.0], [850.0]], dtype=np.float64)
    point = surface_points(np.asarray([[860.0, 360.0]], dtype=np.float32),
                           display_size, display_mm, radius)
    apparent = apparent_screen_points(point, [0.0, 0.0, -850.0], radius, 3.0, 1.5)
    pixel = cv2.projectPoints(apparent, rotation, translation,
                              matrix, np.zeros(5))[0].reshape(2)
    map_x, map_y, valid = camera_to_display_map(
        matrix, np.zeros(5), rotation, translation, camera_size, display_size,
        display_mm, radius, optical_layers=[{"thicknessMm": 3.0,
                                              "refractiveIndex": 1.5}])
    x0, y0 = np.floor(pixel).astype(int)
    wx, wy = pixel - [x0, y0]
    assert valid[y0:y0 + 2, x0:x0 + 2].all()
    mapped_pixel = []
    for mapping in (map_x, map_y):
        patch = mapping[y0:y0 + 2, x0:x0 + 2]
        mapped_pixel.append(float(
            patch[0, 0] * (1 - wx) * (1 - wy) +
            patch[0, 1] * wx * (1 - wy) +
            patch[1, 0] * (1 - wx) * wy +
            patch[1, 1] * wx * wy))
    assert np.linalg.norm(np.asarray(mapped_pixel) - [860.0, 360.0]) < 0.05


def test_layer_optimizer_recovers_known_curved_screen_thickness():
    views, matrix, radius, flags = _layer_fixture()
    training = views[:6]
    scores = {}
    for thickness in (0.0, 1.5, 2.5, 4.0):
        rms, _, _, _, _ = fit_layered(
            training, flags, radius, thickness, 1.5, matrix, iterations=4)
        scores[thickness] = float(rms)
    assert min(scores, key=scores.get) == 2.5, scores
    assert scores[2.5] < 2e-3, scores
    assert scores[0.0] > scores[2.5] * 5, scores
