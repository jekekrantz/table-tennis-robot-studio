"""Synthetic accuracy checks for the production curved-monitor optimizer and renderer."""
from __future__ import annotations

import json

import cv2
import numpy as np

from tools.monitor_camera_calibration import Pattern, analyze_burst, look_at, surface_points
from tools.synthetic_monitor_geometry import (
    camera_to_display_map,
    evaluate_optimizer_fixture,
    make_optimizer_fixture,
    render_config,
    render_curved_monitor_image,
)
from tools.monitor_marker_template_refinement import refine_marker_set


def test_curved_monitor_optimizer_recovers_exact_projected_coordinates():
    views, truth = make_optimizer_fixture(measurement_sigma_px=0.0)
    report = evaluate_optimizer_fixture(views, truth)

    assert len(views) == 7
    assert all(view["featureCount"] >= 90 for view in views)
    assert report["fitRmsPx"] < 0.001
    assert report["worstHeldOutRmsPx"] < 0.001
    assert report["worstGroundTruthHeldOutRmsPx"] < 0.001
    assert np.max(np.asarray(report["cameraMatrixAbsError"])) < 0.002
    assert np.max(np.asarray(report["distortionAbsError"])) < 0.00001
    assert report["meetsRmsTarget"] is True
    assert report["productionQuality"]["meetsTarget"] is True


def test_curved_monitor_optimizer_stays_below_half_pixel_with_noisy_coordinates():
    # 0.20 px per-axis noise is deliberately stated as measurement noise, not
    # a claim about a particular detector's real-world error distribution.
    views, truth = make_optimizer_fixture(measurement_sigma_px=0.20, seed=20261203)
    report = evaluate_optimizer_fixture(views, truth)

    assert 0.20 < report["fitRmsPx"] < 0.36
    assert report["worstHeldOutRmsPx"] < 0.5
    assert report["worstGroundTruthHeldOutRmsPx"] < 0.5
    assert report["meetsRmsTarget"] is True
    assert report["productionQuality"]["meetsTarget"] is True
    assert len(report["heldOutPoses"]) == len(views)


def test_inverse_ray_map_recovers_curved_monitor_source_coordinates():
    camera_size = (640, 480)
    display_size = (800, 360)
    display_mm = (798.0, 335.0)
    radius_mm = 3800.0
    camera_matrix = np.array([[550.0, 0, 319.5],
                              [0, 575.0, 239.5],
                              [0, 0, 1]], dtype=np.float64)
    distortion = np.array([-.04, .01, .0003, -.0002, 0.0], dtype=np.float64)
    rvec, tvec = look_at(np.array([80.0, 40.0, -600.0]), np.zeros(3))
    map_x, map_y, valid = camera_to_display_map(
        camera_matrix, distortion, rvec, tvec, camera_size,
        display_size, display_mm, radius_mm)
    source_points = np.float64([[130, 90], [400, 180], [660, 270]])
    object_points = surface_points(source_points, display_size, display_mm, radius_mm)
    camera_points = cv2.projectPoints(object_points, rvec, tvec,
                                     camera_matrix, distortion)[0].reshape(-1, 2).astype(np.float32)
    query = camera_points.reshape(1, -1, 2)
    recovered_x = cv2.remap(map_x, query, None, cv2.INTER_LINEAR).reshape(-1)
    recovered_y = cv2.remap(map_y, query, None, cv2.INTER_LINEAR).reshape(-1)
    recovered = np.column_stack((recovered_x, recovered_y))

    assert valid.sum() > 100_000
    assert np.all((camera_points[:, 0] >= 1) & (camera_points[:, 0] < camera_size[0]-1))
    assert np.all((camera_points[:, 1] >= 1) & (camera_points[:, 1] < camera_size[1]-1))
    assert np.max(np.linalg.norm(recovered-source_points, axis=1)) < 0.05


def test_refractive_layer_uses_snell_shift_for_flat_panel_rays():
    camera_size = (641, 481)
    display_size = (800, 360)
    display_mm = (798.0, 335.0)
    camera_matrix = np.array([[500.0, 0, 320.0],
                              [0, 500.0, 240.0],
                              [0, 0, 1]], dtype=np.float64)
    rvec, tvec = look_at(np.array([-600.0, 0.0, -600.0]), np.zeros(3))
    no_layer = camera_to_display_map(
        camera_matrix, np.zeros(5), rvec, tvec, camera_size,
        display_size, display_mm, 0.0)
    layered = camera_to_display_map(
        camera_matrix, np.zeros(5), rvec, tvec, camera_size,
        display_size, display_mm, 0.0,
        optical_layers=[{"thicknessMm": 1.0, "refractiveIndex": 1.5}])
    pixel = (240, 320)
    apparent_shift_px = float(layered[0][pixel]-no_layer[0][pixel])
    # At 45 degrees, 1 mm of n=1.5 material shifts the inferred screen point
    # by about 0.465 mm, or 0.47 pixels at this display's pixel pitch.
    assert 0.35 < abs(apparent_shift_px) < 0.60
    assert no_layer[2][pixel] and layered[2][pixel]


def test_virtual_camera_render_shows_expected_layer_induced_subpixel_shift():
    camera_size = (1280, 720)
    camera_matrix = np.array([[1051.1057, 0, 639.5],
                              [0, 1051.1057, 359.5],
                              [0, 0, 1]], dtype=np.float64)
    rvec, tvec = look_at(np.array([-470.0, 0.0, -470.0]), np.zeros(3))
    source = np.zeros((360, 800), np.uint8)
    source[175:185, 395:405] = 255
    no_layer, _ = render_curved_monitor_image(
        source, camera_matrix, np.zeros(5), rvec, tvec, camera_size,
        (798.0, 335.0), 0.0)
    layered, _ = render_curved_monitor_image(
        source, camera_matrix, np.zeros(5), rvec, tvec, camera_size,
        (798.0, 335.0), 0.0,
        optical_layers=[{"thicknessMm": 1.0, "refractiveIndex": 1.5}])

    yy, xx = np.mgrid[350:370, 620:660]
    base_crop = no_layer[350:370, 620:660].astype(np.float64)
    layer_crop = layered[350:370, 620:660].astype(np.float64)
    base_x = float(np.sum(xx*base_crop)/np.sum(base_crop))
    layer_x = float(np.sum(xx*layer_crop)/np.sum(layer_crop))
    base_y = float(np.sum(yy*base_crop)/np.sum(base_crop))
    layer_y = float(np.sum(yy*layer_crop)/np.sum(layer_crop))

    assert 0.4 < layer_x-base_x < 0.7
    assert abs(layer_y-base_y) < 0.1


def test_concentric_layer_stack_composes_on_curved_display():
    camera_size = (480, 360)
    display_size = (800, 360)
    display_mm = (798.0, 335.0)
    camera_matrix = np.array([[420.0, 0, 239.5],
                              [0, 425.0, 179.5],
                              [0, 0, 1]], dtype=np.float64)
    rvec, tvec = look_at(np.array([120.0, 70.0, -650.0]), np.zeros(3))
    one_layer = camera_to_display_map(
        camera_matrix, np.zeros(5), rvec, tvec, camera_size,
        display_size, display_mm, 3800.0,
        optical_layers=[{"thicknessMm": 0.5, "refractiveIndex": 1.5}])
    split_same_material = camera_to_display_map(
        camera_matrix, np.zeros(5), rvec, tvec, camera_size,
        display_size, display_mm, 3800.0,
        optical_layers=[{"thicknessMm": 0.2, "refractiveIndex": 1.5},
                        {"thicknessMm": 0.3, "refractiveIndex": 1.5}])

    assert np.array_equal(one_layer[2], split_same_material[2])
    assert np.max(np.abs(one_layer[0][one_layer[2]]-
                         split_same_material[0][split_same_material[2]])) < 1e-3
    assert np.max(np.abs(one_layer[1][one_layer[2]]-
                         split_same_material[1][split_same_material[2]])) < 1e-3


def test_curved_monitor_renderer_accepts_supplied_image_and_applies_blur_noise():
    width, height = 800, 360
    yy, xx = np.mgrid[:height, :width]
    source = np.stack((xx % 256, yy % 256, (xx+yy) % 256), axis=2).astype(np.uint8)
    camera_size = (640, 480)
    camera_matrix = np.array([[550.0, 0, 319.5],
                              [0, 575.0, 239.5],
                              [0, 0, 1]], dtype=np.float64)
    distortion = np.array([-.04, .01, .0003, -.0002, 0.0], dtype=np.float64)
    rvec, tvec = look_at(np.array([80.0, 40.0, -600.0]), np.zeros(3))

    rendered, valid = render_curved_monitor_image(
        source, camera_matrix, distortion, rvec, tvec, camera_size,
        (798.0, 335.0), 3800.0, sigma_px=0.8, noise_sigma=1.5, seed=31)

    assert rendered.shape == (camera_size[1], camera_size[0], 3)
    assert rendered.dtype == np.uint8
    assert valid.sum() > 100_000
    assert np.std(rendered[valid]) > 5


def test_rendered_aruco_target_corners_match_known_curved_projection():
    display_size = (3440, 1440)
    display_mm = (798.0, 335.0)
    radius_mm = 3800.0
    pattern = Pattern(display_size, display_mm, radius_mm, 0)
    camera_size = (1280, 720)
    camera_matrix = np.array([[1500.0, 0, 639.5],
                              [0, 1500.0, 359.5],
                              [0, 0, 1]], dtype=np.float64)
    distortion = np.array([-.05, .01, .0003, -.0002, 0.0], dtype=np.float64)
    rvec, tvec = look_at(np.array([0.0, 0.0, -400.0]), np.zeros(3))

    capture, _ = render_curved_monitor_image(
        pattern.image, camera_matrix, distortion, rvec, tvec, camera_size,
        display_mm, radius_mm)
    burst = analyze_burst([capture, capture.copy()], pattern, include_reference=True)
    marker_ids = burst["markerIds"]
    raw_quads = np.asarray(burst["image"], dtype=np.float32).reshape(-1, 4, 2)
    refined_quads, refinement = refine_marker_set(
        burst["referenceImage"], marker_ids, raw_quads, marker_side_px=pattern.tile)
    corner_errors = []
    refined_errors = []
    for marker_id, observed, refined in zip(marker_ids, raw_quads, refined_quads):
        expected = cv2.projectPoints(pattern.corners[marker_id], rvec, tvec,
                                     camera_matrix, distortion)[0].reshape(4, 2)
        corner_errors.extend(np.linalg.norm(observed-expected, axis=1))
        refined_errors.extend(np.linalg.norm(refined-expected, axis=1))
    corner_errors = np.asarray(corner_errors)
    refined_errors = np.asarray(refined_errors)

    assert len(marker_ids) >= 24
    assert np.sqrt(np.mean(corner_errors**2)) < 0.5
    assert refinement["acceptedMarkerCount"] >= 0.8*len(marker_ids)
    assert np.sqrt(np.mean(refined_errors**2)) < 0.5
    assert np.sqrt(np.mean(refined_errors**2)) < 0.4*np.sqrt(np.mean(corner_errors**2))


def test_marker_id_cap_preserves_full_screen_coverage_on_dense_ultrawide_targets():
    pattern = Pattern((6000, 1440), (798.0, 335.0), 3800.0, 0)
    corners = np.vstack(list(pattern.display_pixels.values()))

    assert 240 <= len(pattern.corners) <= 250
    assert np.ptp(corners[:, 0]) > 0.8*6000
    assert np.ptp(corners[:, 1]) > 0.8*1440


def test_render_config_writes_images_and_reproducibility_manifest(tmp_path):
    source_path = tmp_path/"monitor-image.png"
    source = np.zeros((360, 800, 3), np.uint8)
    source[40:320, 80:720] = (40, 120, 210)
    assert cv2.imwrite(str(source_path), source)
    config_path = tmp_path/"render.json"
    config = {
        "schema": "curved-monitor-render/v1",
        "display": {"physicalSizeMm": [798, 335], "radiusMm": 3800, "pixels": [800, 360],
                    "opticalLayers": [{"thicknessMm": 0.4, "refractiveIndex": 1.5}]},
        "camera": {"imageSize": [640, 480],
                   "cameraMatrix": [[550, 0, 319.5], [0, 575, 239.5], [0, 0, 1]],
                   "distortionOpenCV": [-.04, .01, .0003, -.0002, 0]},
        "views": [
            {"name": "front", "cameraPositionMm": [0, 0, -600], "aimPointMm": [0, 0, 0]},
            {"name": "right", "cameraPositionMm": [100, 0, -650], "aimPointMm": [0, 0, 0], "sigmaPx": .5},
        ],
    }
    config_path.write_text(json.dumps(config))
    output = tmp_path/"renders"

    manifest = render_config(source_path, config_path, output)

    assert len(manifest["captures"]) == 2
    assert len(manifest["sourceImageSha256"]) == 64
    assert manifest["display"]["opticalLayers"] == [
        {"thicknessMm": 0.4, "refractiveIndex": 1.5}]
    assert (output/"render-manifest.json").is_file()
    for capture in manifest["captures"]:
        rendered = cv2.imread(str(output/capture["path"]), cv2.IMREAD_COLOR)
        assert rendered.shape == (480, 640, 3)
        assert capture["validScreenPixels"] > 100_000
