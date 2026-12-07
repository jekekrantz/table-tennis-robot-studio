"""Synthetic checks for curved-monitor radius sensitivity handling."""
from __future__ import annotations

import numpy as np

from tools.analyze_monitor_corner_refinement import _reparameterize_display_radius
from tools.monitor_camera_calibration import surface_points


def test_reparameterizing_radius_matches_exact_cylindrical_surface_points():
    display_size = (3440, 1440)
    display_mm = (798.0, 335.0)
    pixels = np.asarray([[120, 80], [1720, 720], [3200, 1300], [600, 1100]], dtype=np.float64)
    source_radius = 3800.0
    target_radius = 3500.0
    objects = surface_points(pixels, display_size, display_mm, source_radius)
    view = {"object": objects.astype(np.float32), "image": np.zeros((len(pixels), 2), np.float32),
            "size": (1280, 720), "pose": 0}

    adjusted = _reparameterize_display_radius(view, source_radius, target_radius)
    expected = surface_points(pixels, display_size, display_mm, target_radius)

    assert np.max(np.abs(adjusted["object"] - expected)) < 1e-4


def test_chord_width_geometry_matches_exact_cylindrical_surface_points():
    display_size = (3440, 1440)
    display_mm = (798.0, 335.0)
    pixels = np.asarray([[120, 80], [1720, 720], [3200, 1300], [600, 1100]], dtype=np.float64)
    source_radius = 3800.0
    target_radius = 3500.0
    objects = surface_points(pixels, display_size, display_mm, source_radius)
    view = {"object": objects.astype(np.float32), "image": np.zeros((len(pixels), 2), np.float32),
            "size": (1280, 720), "pose": 0}

    adjusted = _reparameterize_display_radius(
        view, source_radius, target_radius, 798.0, 801.0, "chord")
    chord_x = ((pixels[:, 0] + 0.5) / display_size[0] - 0.5) * 801.0
    theta = np.arcsin(chord_x / target_radius)
    y = ((pixels[:, 1] + 0.5) / display_size[1] - 0.5) * display_mm[1]
    expected = np.column_stack((chord_x, y, target_radius * (np.cos(theta) - 1)))

    assert np.max(np.abs(adjusted["object"] - expected)) < 1e-4


def test_quartic_surface_sag_is_zero_at_center_and_exact_at_edges():
    display_size = (3440, 1440)
    display_mm = (798.0, 335.0)
    pixels = np.asarray([[0, 80], [860, 80], [1720, 720], [2580, 1300], [3439, 1300]],
                        dtype=np.float64)
    source_radius = 3800.0
    target_radius = 3500.0
    quartic_sag_mm = 0.7
    objects = surface_points(pixels, display_size, display_mm, source_radius)
    view = {"object": objects.astype(np.float32),
            "image": np.zeros((len(pixels), 2), np.float32), "size": (1280, 720), "pose": 0}

    adjusted = _reparameterize_display_radius(
        view, source_radius, target_radius, display_mm[0], display_mm[0], "arc",
        quartic_sag_mm)
    expected = surface_points(pixels, display_size, display_mm, target_radius)
    normalized_x = ((pixels[:, 0] + 0.5) / display_size[0] - 0.5) * 2.0
    expected[:, 2] += quartic_sag_mm * normalized_x**4

    assert np.max(np.abs(adjusted["object"] - expected)) < 1e-4


def test_quartic_surface_sag_requires_a_target_width():
    view = {"object": np.zeros((1, 3), dtype=np.float32)}

    try:
        _reparameterize_display_radius(view, 3800.0, 3500.0, quartic_sag_mm=0.5)
    except ValueError as error:
        assert "target width" in str(error)
    else:
        raise AssertionError("quartic sag without a target width should be rejected")


def test_cubic_surface_sag_adds_an_antisymmetric_edge_depth_offset():
    display_size = (3440, 1440)
    display_mm = (798.0, 335.0)
    pixels = np.asarray([[0, 80], [860, 80], [1719.5, 720], [2580, 1300], [3439, 1300]],
                        dtype=np.float64)
    source_radius = 3800.0
    target_radius = 3500.0
    cubic_sag_mm = -0.8
    objects = surface_points(pixels, display_size, display_mm, source_radius)
    view = {"object": objects.astype(np.float32),
            "image": np.zeros((len(pixels), 2), np.float32), "size": (1280, 720), "pose": 0}

    adjusted = _reparameterize_display_radius(
        view, source_radius, target_radius, display_mm[0], display_mm[0], "arc",
        cubic_sag_mm=cubic_sag_mm)
    expected = surface_points(pixels, display_size, display_mm, target_radius)
    base = expected.copy()
    normalized_x = ((pixels[:, 0] + 0.5) / display_size[0] - 0.5) * 2.0
    expected[:, 2] += cubic_sag_mm * normalized_x**3

    assert np.max(np.abs(adjusted["object"] - expected)) < 1e-4
    assert adjusted["object"][0, 2] > base[0, 2]
    assert adjusted["object"][-1, 2] < base[-1, 2]
