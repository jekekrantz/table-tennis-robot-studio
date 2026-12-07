"""Regression checks for direct fitting with a different capture sampler."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct
import zlib

import cv2
import numpy as np
import pytest

from tools.fit_synthetic_monitor_alignment import (
    _downsample_capture_prediction,
    _prepare_sparse_render_source,
    _render_monitor_target_sparse_mapped,
    _sparse_camera_map,
    display_outline_points,
    estimate_screen_edge_blur_sigma,
    fit,
    fit_image_pyramid,
    observed_screen_edge_points,
    observed_screen_signed_distance,
    overlay_grid_error,
    projected_boundary_residual,
    projected_edge_point_residual,
    sparse_render_plan,
    _supersampled_camera_matrix,
)
from tools.synthetic_monitor_alignment_dataset import make_dataset
from tools.monitor_camera_calibration import surface_points
import tools.prepare_monitor_alignment_dataset as direct_adapter
from tools.synthetic_monitor_geometry import camera_to_display_map, look_at
from tools.monitor_photometric_models import render_monitor_target
from tools.monitor_view_response import center_view_cosine, response_affine
from tools.prepare_monitor_alignment_dataset import _stable_luma, prepare


def test_overlay_grid_error_is_zero_for_the_true_intrinsics():
    pose = {1: look_at(np.array([0.0, 0.0, -850.0]), np.zeros(3))}
    display = {"pixels": [480, 200], "physicalSizeMm": [798.0, 335.0],
               "radiusMm": 3800.0}
    truth = [262.5, 267.5, 159.5, 89.5]
    error = overlay_grid_error(truth, truth, pose, np.zeros(5), (320, 180), display)
    assert error["pooledRmsPx"] == 0
    shifted = overlay_grid_error([*truth[:2], truth[2] + 2, truth[3]], truth,
                                 pose, np.zeros(5), (320, 180), display)
    assert abs(shifted["pooledRmsPx"] - 2) < 1e-10


def test_synthetic_dataset_saves_exact_float_truth_image(tmp_path):
    from tools.evaluate_estimated_synthetic_ggd_alignment import _expected_image

    dataset_dir = tmp_path / "truth-image-dataset"
    dataset = make_dataset(
        dataset_dir, display_size=(480, 200), camera_size=(320, 180),
        positions=1, frames=2, frame_noise_sigma=0,
        capture_renderer="supersampled-2x", camera_error_scale=0.25,
        seed=20261209)
    row = dataset["captures"][0]
    truth = np.load(dataset_dir / row["truthImagePath"], allow_pickle=False)
    with np.load(dataset_dir / row["burstPath"], allow_pickle=False) as archive:
        frames = archive["frames"]
    measured = cv2.imread(str(dataset_dir / row["measurementPath"]),
                          cv2.IMREAD_GRAYSCALE)

    assert truth.dtype == np.float32
    assert frames.dtype == np.float32
    assert np.array_equal(frames[0], truth)
    assert np.array_equal(frames[1], truth)
    assert np.array_equal(measured, np.rint(truth).astype(np.uint8))
    assert np.any(np.abs(truth - np.rint(truth)) > 1e-3)
    estimated_reference, reference_kind = _expected_image(dataset_dir, row)
    assert reference_kind == "float32-truth"
    assert np.array_equal(estimated_reference, truth)


def test_within_pose_pattern_holdout_is_disjoint_and_does_not_drive_fit(tmp_path):
    dataset_dir = tmp_path / "pattern-holdout-dataset"
    dataset = make_dataset(
        dataset_dir, display_size=(480, 200), camera_size=(320, 180),
        positions=2, frames=2, frame_noise_sigma=0,
        capture_renderer="supersampled-2x", camera_error_scale=0.25,
        seed=20261207)
    report = fit(dataset_dir, tmp_path / "pattern-holdout-fit", bands=(1, 3),
                 stride=16, max_nfev=3, training_poses=(1,),
                 evaluate_holdout_local=False)

    split = report["withinPosePatternSplit"]
    training_ids = set(split["trainingPatternIdsByPose"]["1"])
    heldout_ids = set(split["heldOutPatternIdsByPose"]["1"])
    assert training_ids
    assert heldout_ids
    assert training_ids.isdisjoint(heldout_ids)
    assert all(pattern.endswith(("texture-01", "texture-02"))
               for pattern in training_ids)
    assert any(pattern.endswith("texture-03") for pattern in heldout_ids)
    assert any("-sharp-" in pattern for pattern in heldout_ids)
    assert report["trainingPoses"] == [1]
    assert report["heldOutPoses"] == [2]
    assert split["trainingCaptures"] == report["trainingCaptures"]
    assert split["heldOutCaptures"] == report["heldOutCaptures"]

    # Corrupt only within-pose held-out observations. The estimated camera
    # must stay fixed; the held-out score should change because it is an
    # evaluation set rather than part of the optimizer objective.
    for row in dataset["captures"]:
        if row["pose"] != 1 or row["patternId"] not in heldout_ids:
            continue
        burst_path = dataset_dir / row["burstPath"]
        with np.load(burst_path) as data:
            frames = data["frames"].copy()
        frames.fill(0)
        np.savez_compressed(burst_path, frames=frames)

    corrupted = fit(dataset_dir, tmp_path / "pattern-holdout-corrupted-fit",
                     bands=(1, 3), stride=16, max_nfev=3,
                     training_poses=(1,), evaluate_holdout_local=False)
    assert np.allclose(report["fittedCameraParameters"],
                       corrupted["fittedCameraParameters"], rtol=0, atol=1e-10)
    assert report["finalRmsCode"] == pytest.approx(corrupted["finalRmsCode"], abs=1e-10)
    assert abs(report["finalHeldOutRmsCode"] -
               corrupted["finalHeldOutRmsCode"]) > 1.0


def test_exposure_iso_holdout_is_scored_separately_and_excluded_from_fit(tmp_path):
    dataset_dir = tmp_path / "exposure-holdout-dataset"
    dataset = make_dataset(
        dataset_dir, display_size=(480, 200), camera_size=(320, 180),
        positions=2, frames=2, frame_noise_sigma=0,
        capture_renderer="supersampled-2x", camera_error_scale=0.25,
        seed=20261208)
    repeated = []
    for row_index, row in enumerate(dataset["captures"]):
        row["targetPatternId"] = row["patternId"]
        row["exposureTimeNs"], row["iso"] = 8_000_000, 400
        if row["pose"] != 1 or row["band"] != 3:
            continue
        clone = dict(row)
        clone["captureId"] = f"bracket-{row_index + 1:05d}"
        clone["patternId"] = f"{clone['captureId']}::{row['patternId']}"
        clone["exposureTimeNs"], clone["iso"] = 4_000_000, 800
        clone["burstPath"] = f"pose-01/{clone['captureId']}-burst.npz"
        source_burst = dataset_dir / row["burstPath"]
        with np.load(source_burst) as data:
            frames = data["frames"].astype(np.float32).copy()
        frames = np.clip(np.rint(0.8 * frames + 12.0), 0, 255).astype(np.uint8)
        np.savez_compressed(dataset_dir / clone["burstPath"], frames=frames,
                            robustMean=frames.astype(np.float32).mean(axis=0))
        repeated.append(clone)
    dataset["captures"].extend(repeated)
    (dataset_dir / "dataset.json").write_text(json.dumps(dataset, indent=2) + "\n")

    fit_args = dict(bands=(1, 3), stride=16, max_nfev=3,
                    training_poses=(1,), evaluate_holdout_local=False,
                    holdout_exposure_iso=(4_000_000, 800))
    report = fit(dataset_dir, tmp_path / "exposure-holdout-fit", **fit_args)
    exposure_report = report["heldOutExposureIso"]
    assert exposure_report["exposureTimeNs"] == 4_000_000
    assert exposure_report["iso"] == 800
    assert exposure_report["captureCount"] > 0
    assert report["heldOutCaptures"] == report["withinPosePatternSplit"]["heldOutCaptures"]
    assert exposure_report["finalRmsCode"] > report["finalRmsCode"]
    from tools.serve_monitor_alignment_viewer import Review
    viewer = Review(dataset_dir, tmp_path / "exposure-holdout-fit" / "fit.json")
    assert viewer.state()["fitSummary"]["heldOutExposureIso"] == exposure_report
    primary = next(row for row in dataset["captures"]
                   if row["pose"] == 1 and row["band"] == 3 and
                   row["patternId"] == repeated[0]["targetPatternId"])
    compared = repeated[0]
    paired_metrics = viewer.exposure_difference_metrics(
        1, primary["patternId"], compared["patternId"])
    first_image = viewer._measurement(1, primary["patternId"])
    second_image = viewer._measurement(1, compared["patternId"])
    raw_difference = first_image - second_image
    scoring_mask = viewer._mask(1)
    expected_values = raw_difference[scoring_mask]
    assert paired_metrics["rmsCode"] == pytest.approx(
        np.sqrt(np.mean(expected_values ** 2)), abs=1e-6)
    assert paired_metrics["biasCode"] == pytest.approx(
        np.mean(expected_values), abs=1e-6)
    assert paired_metrics["scoredPixels"] == int(scoring_mask.sum())
    with pytest.raises(ValueError, match="same target pattern"):
        viewer.exposure_difference_metrics(1, primary["patternId"],
                                           dataset["captures"][1]["patternId"])
    import cv2
    encoded = viewer.image(1, primary["patternId"], 0, "exposure-difference",
                           "native", compare_pattern=compared["patternId"])
    difference_png = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8),
                                  cv2.IMREAD_GRAYSCALE)
    assert np.array_equal(difference_png,
                          np.clip(128 + raw_difference * 5, 0, 255).astype(np.uint8))
    from http.server import ThreadingHTTPServer
    from threading import Thread
    from urllib.request import urlopen
    from tools.serve_monitor_alignment_viewer import make_handler
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(viewer))
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        pair_args = (f"pose=1&pattern={primary['patternId']}"
                     f"&comparePattern={compared['patternId']}&iteration=0")
        with urlopen(f"{base_url}/api/exposure-difference-metrics?{pair_args}") as response:
            endpoint_metrics = json.loads(response.read())
        assert endpoint_metrics["rmsCode"] == pytest.approx(paired_metrics["rmsCode"])
        with urlopen(f"{base_url}/api/image?pose=1&pattern={primary['patternId']}"
                     f"&comparePattern={compared['patternId']}&iteration=0"
                     "&layer=exposure-difference&view=native") as response:
            assert response.headers["Content-Type"] == "image/png"
            assert response.read().startswith(b"\x89PNG\r\n\x1a\n")
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)

    pyramid = fit_image_pyramid(
        dataset_dir, tmp_path / "exposure-holdout-pyramid", factors=(2, 1),
        bands=(1, 3), stride=16, max_nfev=2, training_poses=(1,),
        evaluate_holdout_local=False, holdout_exposure_iso=(4_000_000, 800))
    assert pyramid["heldOutExposureIso"]["captureCount"] > 0
    coarse_fit = json.loads((tmp_path / "exposure-holdout-pyramid" /
                             pyramid["imagePyramid"]["stages"][0]["fitPath"]).read_text())
    assert coarse_fit["heldOutExposureIso"]["captureCount"] == 0

    for row in repeated:
        path = dataset_dir / row["burstPath"]
        with np.load(path) as data:
            frames = data["frames"].copy()
        frames.fill(0)
        np.savez_compressed(path, frames=frames,
                            robustMean=frames.astype(np.float32).mean(axis=0))
    corrupted = fit(dataset_dir, tmp_path / "exposure-holdout-corrupted-fit", **fit_args)
    assert np.allclose(report["fittedCameraParameters"],
                       corrupted["fittedCameraParameters"], rtol=0, atol=1e-10)
    assert report["finalRmsCode"] == pytest.approx(corrupted["finalRmsCode"], abs=1e-10)
    assert abs(exposure_report["finalRmsCode"] -
               corrupted["heldOutExposureIso"]["finalRmsCode"]) > 1.0


def test_image_pyramid_recovers_curved_monitor_geometry_and_viewer_uses_full_res_units(tmp_path):
    dataset_dir = tmp_path / "pyramid-dataset"
    make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                 positions=3, frames=2, frame_noise_sigma=0,
                 capture_renderer="supersampled-2x")
    report = fit_image_pyramid(
        dataset_dir, tmp_path / "pyramid-fit", factors=(2, 1), bands=(1, 2),
        stride=8, max_nfev=8, initial_intrinsics=[282.0, 249.0, 171.5, 82.0],
        training_poses=(1, 2), evaluate_holdout_local=False)

    assert report["strategy"] == "image-pyramid"
    assert [stage["factor"] for stage in report["imagePyramid"]["stages"]] == [2, 1]
    assert report["imagePyramid"]["stages"][0]["cameraImageSize"] == [160, 90]
    assert [stage["bands"] for stage in report["imagePyramid"]["stages"]] == [[1], [1, 2]]
    assert (report["pipelineInitialOverlayGridError"]["pooledRmsPx"] >
            report["finalOverlayGridError"]["pooledRmsPx"])
    assert report["finalOverlayGridError"]["pooledRmsPx"] < 0.5

    from tools.serve_monitor_alignment_viewer import Review
    review = Review(dataset_dir, tmp_path / "pyramid-fit" / "fit.json")
    assert [item["stage"] for item in review.iterations if item["stage"].startswith("image ")]
    final = review.iterations[-1]["cameraParameters"]
    assert np.allclose(final, report["fittedCameraParameters"], rtol=0, atol=1e-8)
    assert "imagePyramid" in review.state()["fitSummary"]


@pytest.mark.parametrize("frame_noise_sigma,frames", [(0, 2), (2, 8)])
def test_native_ceres_backend_refines_curved_monitor_intrinsics(
        tmp_path, frame_noise_sigma, frames):
    from tools.monitor_direct_cpp.backend import load_native_backend

    try:
        load_native_backend()
    except RuntimeError as error:
        pytest.skip(str(error))
    dataset_dir = tmp_path / "native-dataset"
    make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                 positions=4, frames=frames, frame_noise_sigma=frame_noise_sigma,
                 capture_renderer="supersampled-2x")
    requested_backend = "auto" if frame_noise_sigma == 0 else "cpp"
    local_validation = frame_noise_sigma == 0
    report = fit(dataset_dir, tmp_path / "native-fit", bands=(1, 2), stride=16,
                 max_nfev=12, initial_override=[278.0, 262.0, 166.5, 85.0],
                 training_poses=(1, 2, 3) if local_validation else None,
                 evaluate_holdout_local=local_validation,
                 optimizer_backend=requested_backend,
                 num_threads=2)

    assert report["optimizerBackend"] == "cpp"
    assert report["optimizerBackendRequested"] == requested_backend
    assert report["nativeOptimizer"]["usable"]
    assert report["nativeOptimizer"]["numThreads"] == 2
    assert report["nativeOptimizer"]["numResidualEvaluations"] > 0
    if local_validation:
        assert len(report["heldOutPoseLocalRefinements"]) == 1
    assert len(report["history"]) > 2
    assert any("optimizerIteration" in row for row in report["history"])
    assert report["initialOverlayGridError"]["pooledRmsPx"] > 3.0
    assert report["finalOverlayGridError"]["pooledRmsPx"] < 0.5

    from tools.serve_monitor_alignment_viewer import Review
    review = Review(dataset_dir, tmp_path / "native-fit" / "fit.json")
    assert len(review.iterations) == len(report["history"])
    assert np.allclose(review.iterations[-1]["cameraParameters"],
                       report["fittedCameraParameters"], rtol=0, atol=1e-8)


def test_native_ceres_radius_prior_moves_offset_start_toward_known_radius(tmp_path):
    dataset_dir = tmp_path / "radius-prior-dataset"
    dataset = make_dataset(
        dataset_dir, display_size=(480, 200), camera_size=(320, 180),
        positions=4, frames=2, frame_noise_sigma=0,
        capture_renderer="supersampled-2x", camera_error_scale=0.1)
    true_radius = float(dataset["display"]["radiusMm"])
    initial_radius = 3200.0
    prior_mean = 3800.0
    report = fit(
        dataset_dir, tmp_path / "radius-prior-fit", bands=(1, 2), stride=8,
        max_nfev=12, training_poses=(1, 2, 3), evaluate_holdout_local=False,
        optimizer_backend="cpp", num_threads=2,
        initial_radius_mm=initial_radius,
        radius_prior_mean_mm=prior_mean, radius_prior_sigma_mm=150.0,
        radius_prior_weight_code=2.0)

    prior = report["monitorRadiusPrior"]
    assert report["optimizerBackend"] == "cpp"
    assert report["initialDisplayRadiusMm"] == initial_radius
    assert abs(report["fittedDisplayRadiusMm"] - true_radius) < \
        abs(initial_radius - true_radius)
    assert prior["meanMm"] == prior_mean
    assert prior["fittedRadiusMm"] == report["fittedDisplayRadiusMm"]
    assert prior["standardizedResidual"] == pytest.approx(
        (report["fittedDisplayRadiusMm"] - prior_mean) / 150.0)
    assert all("radiusMm" in row
               for row in report["nativeOptimizer"]["iterationHistory"])


def test_native_ceres_backend_uses_screen_boundary_residual(tmp_path):
    from tools.monitor_direct_cpp.backend import load_native_backend

    try:
        load_native_backend()
    except RuntimeError as error:
        pytest.skip(str(error))
    dataset_dir = tmp_path / "native-boundary-dataset"
    make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                 positions=4, frames=4, frame_noise_sigma=1.5,
                 pose_error_scale=1.0, camera_error_scale=0.1,
                 capture_renderer="supersampled-2x", seed=20261204,
                 include_boundary_patterns=True)
    report = fit(dataset_dir, tmp_path / "native-boundary-fit", bands=(1, 2),
                 stride=16, max_nfev=8, training_poses=(1, 2, 3),
                 evaluate_holdout_local=False,
                 screen_boundary_weight_code_per_px=0.5,
                 optimizer_backend="cpp", num_threads=2)

    assert report["screenBoundaryWeightCodePerPx"] == 0.5
    assert report["initialScreenBoundaryRmsPx"] > 0.5
    assert report["nativeOptimizer"]["usable"]
    assert report["screenBoundaryObservations"]["1"]["method"] == \
        "projected-normal-black-white-difference"
    expected_initial_cost = (0.5 * report["scoredSamples"] *
                             report["history"][0]["objectiveRmsCode"] ** 2)
    assert report["nativeOptimizer"]["initialCost"] == pytest.approx(
        expected_initial_cost, rel=1e-4)
    assert report["nativeOptimizer"]["finalCost"] < report["nativeOptimizer"]["initialCost"]
    assert len(report["history"]) > 2


def test_native_quantized_ggd_likelihood_matches_reference():
    from tools.monitor_direct_cpp.backend import load_native_backend
    from tools.monitor_photometric_models import quantized_ggd_nll

    try:
        native = load_native_backend()
    except RuntimeError as error:
        pytest.skip(str(error))
    residuals = np.linspace(-45.0, 45.0, 1801, dtype=np.float64)
    mu = np.resize(np.array([-1.25, 0.0, 2.5]), residuals.shape)
    alpha = np.resize(np.array([0.35, 0.8, 2.0, 7.0]), residuals.shape)
    beta = np.resize(np.array([0.5, 1.0, 1.7, 2.0, 4.0, 8.0]), residuals.shape)
    expected = quantized_ggd_nll(residuals, mu, alpha, beta,
                                 quantization_step=1.0, reduction="none")
    actual = native.quantized_ggd_nll(residuals, mu, alpha, beta, 1.0)
    assert np.isfinite(actual).all()
    assert np.allclose(actual, expected, rtol=2e-7, atol=2e-8)


def test_native_conditional_noise_table_matches_python_interpolation_and_fallback():
    from tools.monitor_direct_cpp.backend import load_native_backend
    from tools.monitor_photometric_models import evaluate_noise_model_arrays

    try:
        native = load_native_backend()
    except RuntimeError as error:
        pytest.skip(str(error))
    rng = np.random.default_rng(20261204)
    table = np.empty((7, 3, 3, 3), dtype=np.float64)
    table[..., 0] = rng.normal(0.0, 0.7, table.shape[:-1])
    table[..., 1] = np.exp(rng.uniform(np.log(0.15), np.log(8.0), table.shape[:-1]))
    table[..., 2] = np.exp(rng.uniform(np.log(0.45), np.log(5.0), table.shape[:-1]))
    table[rng.random(table.shape[:-1]) < 0.64] = np.nan
    model = {"conditioning": {"intensityBins": 7,
                               "gradientBinEdgesNormalized": [-0.035, 0.045]},
             "parameters": {"values": table.tolist()}}
    features = np.column_stack((
        np.r_[np.linspace(-3.0, 258.0, 1200), [0, 255, 31, 127]],
        np.r_[rng.uniform(-1.2, 1.2, 1200), [-0.035, 0.045, -1, 1]],
        np.r_[rng.uniform(-1.2, 1.2, 1200), [0.045, -0.035, 1, -1]]))
    expected = np.column_stack(evaluate_noise_model_arrays(
        model, features[:, 0], features[:, 1], features[:, 2]))
    actual = native.noise_model_parameters(
        features, table, [-0.035, 0.045])
    assert np.isfinite(actual).all()
    assert np.all(actual[:, 1:] > 0)
    assert np.allclose(actual, expected, rtol=2e-12, atol=2e-12)


def test_sparse_supersampled_render_matches_dense_photometric_prediction():
    camera_size = (320, 180)
    render_factor = 2
    render_size = tuple(value * render_factor for value in camera_size)
    display_size = (680, 280)
    display_mm = (798.0, 335.0)
    radius_mm = 3800.0
    camera = np.array([[275.0, 0.0, 160.2], [0.0, 278.0, 89.7],
                       [0.0, 0.0, 1.0]], dtype=np.float64)
    distortion = np.array([-.035, .008, .0002, -.00015, 0.0], dtype=np.float64)
    rotation, translation = look_at(np.array([75.0, 25.0, -520.0]), np.zeros(3))
    yy, xx = np.mgrid[:display_size[1], :display_size[0]]
    source = np.where(((xx // 13 + yy // 11) % 2) == 0, 210, 38).astype(np.uint8)
    source[(xx > 240) & (xx < 390)] = 128
    photometric = {
        "levels": [64, 128, 192, 240],
        "response": {"64": 31.0, "128": 96.0, "192": 177.0, "240": 234.0},
        "screenMap": (1.0 + np.linspace(-.08, .08, 11 * 21, dtype=np.float32)
                      .reshape(11, 21)).tolist(),
        "cameraMap": (1.0 + np.linspace(-.05, .06, 9 * 16, dtype=np.float32)
                      .reshape(9, 16)).tolist(),
        "blackCode": 6.0,
    }
    sigma = 0.37
    stride = 8
    plan = sparse_render_plan(camera_size, stride, render_factor, sigma)
    render_source, camera_gain, black_code = _prepare_sparse_render_source(
        source, camera_size, render_size, photometric)
    parameters = [camera[0, 0], camera[1, 1], camera[0, 2], camera[1, 2]]
    sparse_map_x, sparse_map_y, _ = _sparse_camera_map(
        plan, parameters, distortion, np.r_[rotation, translation], render_size,
        display_size, display_mm, radius_mm)
    sparse = _render_monitor_target_sparse_mapped(
        render_source, camera_gain, black_code, plan, sparse_map_x, sparse_map_y)

    scaled_camera = _supersampled_camera_matrix(camera, render_factor)
    dense_map_x, dense_map_y, _ = camera_to_display_map(
        scaled_camera, distortion, rotation, translation, render_size,
        display_size, display_mm, radius_mm)
    dense = render_monitor_target(source, dense_map_x, dense_map_y, render_size,
                                 sigma_px=sigma * render_factor,
                                 photometric_model=photometric)
    expected = _downsample_capture_prediction(dense, camera_size, render_factor)
    expected = expected[::stride, ::stride]

    assert sparse.shape == expected.shape
    assert np.max(np.abs(sparse - expected)) < 1e-4


@pytest.mark.parametrize("frame_noise_sigma,frames", [(0, 2), (2, 8)])
def test_coarse_to_joint_recovers_wide_start_on_supersampled_capture(
        tmp_path, frame_noise_sigma, frames):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=3, frames=frames, frame_noise_sigma=frame_noise_sigma,
                           capture_renderer="supersampled-2x")
    if frame_noise_sigma == 0:
        assert dataset["imageFormation"]["measurementDtype"] == "float32"
        assert max(row["truthNoiseRmsCode"] for row in dataset["captures"]) == 0
    else:
        assert dataset["imageFormation"]["measurementDtype"] == "uint8"
        assert 0.5 < np.mean([row["truthNoiseRmsCode"] for row in dataset["captures"]]) < 1.5

    initial = [282.0, 249.0, 171.5, 82.0]
    coarse = fit(dataset_dir, tmp_path / "coarse", bands=(1,), max_nfev=30,
                 initial_override=initial, stride=8)
    joint = fit(dataset_dir, tmp_path / "joint", max_nfev=30,
                initial_override=coarse["fittedCameraParameters"], stride=8)

    assert coarse["initialOverlayGridError"]["pooledRmsPx"] > 10
    assert coarse["finalOverlayGridError"]["pooledRmsPx"] < 0.25
    assert joint["finalOverlayGridError"]["pooledRmsPx"] < 0.10
    assert joint["finalHeldOutRmsCode"] < 6.0
    assert joint["finalHeldOutRmsCode"] < coarse["finalHeldOutRmsCode"]
    if frame_noise_sigma == 0:
        # A center-sampled prediction leaves a strong rectangle around the
        # supersampled capture boundary even after geometry has converged.
        # Exact synthetic captures should now match through that edge too.
        assert joint["finalHeldOutRmsCode"] < 0.01


def test_conditional_ggd_likelihood_runs_on_original_synthetic_burst_frames(tmp_path):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=2, frames=3, frame_noise_sigma=2,
                           capture_renderer="supersampled-2x")
    values = np.empty((6, 3, 3, 3), dtype=np.float64)
    for intensity in range(6):
        for gx in range(3):
            for gy in range(3):
                values[intensity, gx, gy] = (0.0, 1.7 + 0.08 * intensity + 0.05 * gx + 0.03 * gy,
                                              1.6 + 0.08 * gx + 0.04 * gy)
    for capture in dataset["captures"]:
        capture["processingProfileId"] = "synthetic-conditional-ggd"
    dataset["noiseModelsByProfile"] = {
        "synthetic-conditional-ggd": {
            "status": "estimated",
            "conditioning": {"intensityBins": 6,
                             "gradientBinEdgesNormalized": [-0.02, 0.02]},
            "parameters": {"values": values.tolist()},
        }
    }
    (dataset_dir / "dataset.json").write_text(json.dumps(dataset, indent=2) + "\n")
    result = fit(dataset_dir, tmp_path / "fit", bands=(1,), stride=16, max_nfev=3,
                 initial_override=[263.0, 267.0, 159.8, 89.2], loss_model="ggd",
                 evaluate_holdout_local=False, optimizer_backend="auto",
                 ggd_likelihood_backend="cpp")
    assert result["lossModel"] == "ggd"
    assert result["optimizerBackendRequested"] == "auto"
    assert result["optimizerBackend"] == "cpp"
    assert result["nativeOptimizer"]["usable"]
    assert result["ggdLikelihoodBackend"] == "cpp"
    assert result["noiseModelsAppliedByProfile"] == {"synthetic-conditional-ggd": "estimated"}
    assert np.isfinite(result["initialTrainingNllNatsPerFrameObservation"])
    assert np.isfinite(result["finalTrainingNllNatsPerFrameObservation"])
    assert result["finalTrainingNllNatsPerFrameObservation"] <= \
        result["initialTrainingNllNatsPerFrameObservation"] + 1e-8
    assert result["initialHeldOutNllNatsPerFrameObservation"] > \
        result["finalHeldOutNllNatsPerFrameObservation"] * 2
    assert np.isfinite(result["finalHeldOutNllNatsPerFrameObservation"])
    assert result["finalOverlayGridError"]["pooledRmsPx"] < 0.1
    assert result["nativeOptimizer"]["numThreads"] > 1
    assert (result["nativeOptimizer"]["finalCost"] /
            result["nativeOptimizer"]["numLikelihoodObservations"] ==
            pytest.approx(result["finalTrainingNllNatsPerFrameObservation"], abs=0.005))
    from tools.serve_monitor_alignment_viewer import Review
    native_review = Review(dataset_dir, tmp_path / "fit" / "fit.json")
    assert len(native_review.iterations) == len(result["history"])
    assert all("rmsCode" in row and "nllNatsPerFrameObservation" in row
               for row in result["history"] if "optimizerIteration" in row)

    python_result = fit(
        dataset_dir, tmp_path / "fit-python-likelihood", bands=(1,), stride=16,
        max_nfev=3, initial_override=[263.0, 267.0, 159.8, 89.2],
        loss_model="ggd", evaluate_holdout_local=False,
        ggd_likelihood_backend="python")
    assert python_result["ggdLikelihoodBackend"] == "python"
    assert max(np.abs(np.asarray(result["fittedCameraParameters"]) -
                      np.asarray(python_result["fittedCameraParameters"]))) < 0.2
    assert abs(result["finalTrainingNllNatsPerFrameObservation"] -
               python_result["finalTrainingNllNatsPerFrameObservation"]) < 0.01
    assert python_result["finalHeldOutNllNatsPerFrameObservation"] < \
        python_result["initialHeldOutNllNatsPerFrameObservation"] * 0.5

    pose_result = fit(dataset_dir, tmp_path / "pose-fit", bands=(1,), stride=16,
                      max_nfev=2, initial_override=[263.0, 267.0, 159.8, 89.2],
                      fit_poses=True, training_poses=(1,), evaluate_holdout_local=False,
                      loss_model="ggd", pose_prior_sigma=[0.01, 0.01, 0.01, 10, 10, 10],
                      pose_prior_weight_code=0.25, optimizer_backend="cpp",
                      ggd_likelihood_backend="cpp")
    assert pose_result["fitPoses"] is True
    assert pose_result["optimizerBackend"] == "cpp"
    assert pose_result["nativeOptimizer"]["usable"]
    assert set(pose_result["fittedPoseParameters"]) == {"1", "2"}
    assert np.isfinite(pose_result["finalTrainingNllNatsPerFrameObservation"])
    assert pose_result["posePrior"]["weightCode"] == 0.25
    assert len(pose_result["posePrior"]["sigma"]) == 6
    assert set(pose_result["posePrior"]["center"]) == {"1", "2"}


def test_pose_fit_with_marker_intrinsics_prior_reduces_overlay_error(tmp_path):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=4, frames=2, frame_noise_sigma=0,
                           capture_renderer="supersampled-2x", pose_error_scale=1,
                           camera_error_scale=0.1)
    assert dataset["scoringMaskSource"] == "eroded-initial-projection-9x9"
    prior_sigma = [0.8, 0.8, 0.3, 0.3]
    coarse = fit(dataset_dir, tmp_path / "coarse", bands=(1,), stride=8,
                 max_nfev=18,
                 fit_poses=True, intrinsics_prior_sigma=prior_sigma,
                 intrinsics_prior_weight_code=1, training_poses=(1, 2, 3),
                 optimizer_backend="cpp", num_threads=4)
    joint = fit(dataset_dir, tmp_path / "joint", stride=8, max_nfev=18,
                fit_poses=True,
                initial_override=coarse["fittedCameraParameters"],
                initial_pose_override=coarse["fittedPoseParameters"],
                intrinsics_prior_sigma=prior_sigma, intrinsics_prior_weight_code=1,
                training_poses=(1, 2, 3), optimizer_backend="cpp", num_threads=4)

    assert coarse["initialOverlayGridError"]["pooledRmsPx"] > 0.5
    assert joint["finalOverlayGridError"]["pooledRmsPx"] < 0.4
    assert joint["finalIntrinsicsOnlyOverlayGridError"]["pooledRmsPx"] < 0.5
    assert joint["finalHeldOutRmsCode"] < 6.0
    assert joint["finalHeldOutRmsCode"] < coarse["finalHeldOutRmsCode"]
    assert joint["heldOutPoses"] == [4]
    assert joint["heldOutPoseCaptures"] == 30
    assert joint["fittedPoseParameters"]["4"] == joint["initialPoseParameters"]["4"]
    assert np.isfinite(joint["finalHeldOutPoseRmsCode"])
    assert np.isfinite(joint["finalHeldOutPoseTruthPoseRmsCode"])
    local = joint["heldOutPoseLocalRefinements"][0]
    assert local["metrics"]["smooth"]["afterRmsCode"] < local["metrics"]["smooth"]["beforeRmsCode"]
    assert local["overlayAfterRmsPx"] < local["overlayBeforeRmsPx"]

    from tools.serve_monitor_alignment_viewer import Review
    from tools.synthetic_monitor_geometry import camera_to_display_map

    review = Review(dataset_dir, tmp_path / "joint" / "fit.json")
    iteration = len(review.iterations) - 1
    expected_initial_pose = joint["initialPoseParameters"]["4"]
    expected_maps = camera_to_display_map(
        np.array([[joint["fittedCameraParameters"][0], 0, joint["fittedCameraParameters"][2]],
                  [0, joint["fittedCameraParameters"][1], joint["fittedCameraParameters"][3]],
                  [0, 0, 1]], dtype=np.float64),
        dataset["camera"]["distortionOpenCV"], expected_initial_pose["rotationVector"],
        expected_initial_pose["translationVector"], dataset["camera"]["imageSize"],
        dataset["display"]["pixels"], dataset["display"]["physicalSizeMm"],
        dataset["display"]["radiusMm"])
    actual_maps = review._map(4, iteration)
    assert np.allclose(actual_maps[0], expected_maps[0])
    assert np.allclose(actual_maps[1], expected_maps[1])
    local_pose = joint["heldOutPoseLocalRefinements"][0]["refinedPose"]
    expected_local_maps = camera_to_display_map(
        np.array([[joint["fittedCameraParameters"][0], 0, joint["fittedCameraParameters"][2]],
                  [0, joint["fittedCameraParameters"][1], joint["fittedCameraParameters"][3]],
                  [0, 0, 1]], dtype=np.float64),
        dataset["camera"]["distortionOpenCV"], local_pose["rotationVector"],
        local_pose["translationVector"], dataset["camera"]["imageSize"],
        dataset["display"]["pixels"], dataset["display"]["physicalSizeMm"],
        dataset["display"]["radiusMm"])
    direct_maps = review._map(4, iteration, "local")
    assert np.allclose(direct_maps[0], expected_local_maps[0])
    assert np.allclose(direct_maps[1], expected_local_maps[1])
    pattern = next(row["patternId"] for row in dataset["captures"] if row["pose"] == 4)
    diagnostics = review.metrics(4, pattern, iteration)
    direct_diagnostics = review.metrics(4, pattern, iteration, "local")
    assert direct_diagnostics["rmsCode"] < diagnostics["rmsCode"]
    assert diagnostics["edgeRmsCode"] is not None
    assert diagnostics["edge4To8RmsCode"] is not None
    assert diagnostics["edge0To8RmsCode"] is not None
    assert diagnostics["coreRmsCode"] is not None
    assert diagnostics["core8PlusRmsCode"] is not None
    assert diagnostics["outsideEdgeRmsCode"] is not None
    assert diagnostics["boundaryRmsPx"] >= 0
    assert 0 < diagnostics["silhouetteIou"] <= 1


def test_heldout_pose_affine_photometry_stays_near_identity_on_synthetic_data(tmp_path):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=2, frames=2, frame_noise_sigma=0.5,
                           capture_renderer="supersampled-2x", seed=20261204)
    report = fit(dataset_dir, tmp_path / "fit", bands=(1,), stride=16, max_nfev=2,
                 fit_poses=True, training_poses=(1,))
    local = report["heldOutPoseLocalRefinements"][0]
    affine = local["photometricAffine"]
    assert affine["trainingPixels"] > 0
    assert affine["trainingPatterns"]
    assert affine["gain"] == pytest.approx(1.0, abs=0.02)
    assert affine["offsetCode"] == pytest.approx(0.0, abs=1.0)
    assert local["metrics"]["smooth"]["afterPhotometricRmsCode"] <= \
        local["metrics"]["smooth"]["afterRmsCode"] + 1e-5

    from tools.serve_monitor_alignment_viewer import Review
    review = Review(dataset_dir, tmp_path / "fit" / "fit.json")
    heldout_texture = next(row["patternId"] for row in dataset["captures"]
                           if row["pose"] == 2 and row["patternId"].endswith("texture-03"))
    metrics = review.metrics(2, heldout_texture, len(review.iterations) - 1,
                             pose_fit="local")
    assert metrics["localPhotometricGain"] == pytest.approx(affine["gain"])


def test_shared_view_response_uses_monitor_front_normal_and_normalized_angle():
    assert center_view_cosine([0, 0, 0], [0, 0, 500]) == pytest.approx(1.0)
    assert center_view_cosine([0, 0, 0], [500, 0, 500]) == pytest.approx(1 / np.sqrt(2))
    model = {"viewCosineCenter": 0.8, "viewCosineScale": 0.1,
             "gainPolynomialLowToHigh": [0.6],
             "offsetPolynomialLowToHigh": [70.0, 5.0]}
    gain, offset = response_affine(model, [0, 0, 0], [0, 0, 500])
    assert gain == pytest.approx(0.6)
    assert offset == pytest.approx(80.0)


def test_shared_view_response_model_fits_synthetic_captures_end_to_end(tmp_path):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=2, frames=2, frame_noise_sigma=0.25,
                           capture_renderer="supersampled-2x", pose_error_scale=0,
                           camera_error_scale=0, seed=20261205)
    known_model = {"name": "synthetic-known-response", "sourcePath": "synthetic-truth",
                   "viewCosineCenter": 0.8, "viewCosineScale": 0.1,
                   "gainPolynomialLowToHigh": [0.7],
                   "offsetPolynomialLowToHigh": [25.0]}
    for row in dataset["captures"]:
        pose_dir = dataset_dir / Path(row["burstPath"]).parent
        mask = cv2.imread(str(pose_dir / "scoring-mask.png"), cv2.IMREAD_GRAYSCALE) > 0
        burst_path = dataset_dir / row["burstPath"]
        with np.load(burst_path) as data:
            frames = data["frames"].copy()
        frames[:, mask] = np.clip(np.rint(0.7 * frames[:, mask].astype(np.float32) + 25.0),
                                  0, 255).astype(np.uint8)
        np.savez_compressed(burst_path, frames=frames)
        mean = frames.astype(np.float32).mean(axis=0)
        cv2.imwrite(str(dataset_dir / row["measurementPath"]), np.rint(mean).astype(np.uint8))

    report = fit(dataset_dir, tmp_path / "fit", bands=(1,), stride=16, max_nfev=2,
                 fit_poses=True, training_poses=(1,), view_response_model=known_model)
    assert report["viewResponseModel"]["name"] == "synthetic-known-response"
    assert report["finalRmsCode"] < 1.0
    assert report["finalHeldOutPoseRmsCode"] < 1.0

    from tools.serve_monitor_alignment_viewer import Review
    review = Review(dataset_dir, tmp_path / "fit" / "fit.json")
    heldout = next(row for row in dataset["captures"] if row["pose"] == 2)
    metrics = review.metrics(2, heldout["patternId"], len(review.iterations) - 1,
                             include_likelihood=False)
    assert metrics["rmsCode"] < 1.0
    assert metrics["sharedViewResponseGain"] == pytest.approx(0.7)
    assert metrics["sharedViewResponseOffsetCode"] == pytest.approx(25.0)


def test_image_derived_monitor_boundary_tracks_known_curved_outline(tmp_path):
    from tools.synthetic_monitor_geometry import camera_to_display_map

    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=3, frames=2, frame_noise_sigma=0,
                           capture_renderer="supersampled-2x", pose_error_scale=1)
    selected = [row for row in dataset["captures"]
                if row["pose"] == 3 and row["family"] == "smooth"
                and row["patternId"].endswith(("texture-01", "texture-02"))]
    records = []
    for row in selected:
        frames = np.load(dataset_dir / row["burstPath"])["frames"]
        records.append({"row": row, "measurement": frames.astype(np.float32).mean(axis=0)})

    signed_distance, summary = observed_screen_signed_distance(records)
    display = dataset["display"]
    outline = display_outline_points(display)
    camera = dataset["camera"]
    matrix = camera["cameraMatrix"]
    true_parameters = [matrix[0][0], matrix[1][1], matrix[0][2], matrix[1][2]]
    true_pose = dataset["poses"][2]
    predicted_mask = signed_distance > 0
    _, _, true_mask = camera_to_display_map(
        matrix, camera["distortionOpenCV"], true_pose["truthRotationVector"],
        true_pose["truthTranslationVector"], camera["imageSize"], display["pixels"],
        display["physicalSizeMm"], display["radiusMm"])
    intersection = np.count_nonzero(predicted_mask & true_mask)
    union = np.count_nonzero(predicted_mask | true_mask)
    assert intersection / union > 0.90
    assert summary["sourceCaptures"] == 12

    truth_values = np.r_[true_pose["truthRotationVector"], true_pose["truthTranslationVector"]]
    initial_values = np.r_[true_pose["initialRotationVector"], true_pose["initialTranslationVector"]]
    truth_residual = projected_boundary_residual(
        truth_values, true_parameters, camera["distortionOpenCV"], outline, signed_distance, 1.0)
    initial_residual = projected_boundary_residual(
        initial_values, true_parameters, camera["distortionOpenCV"], outline, signed_distance, 1.0)
    assert np.sqrt(np.mean(truth_residual ** 2)) < np.sqrt(np.mean(initial_residual ** 2))


def test_projected_edge_gradient_rejects_texture_contours_and_tracks_pose():
    display = {"pixels": [680, 280], "physicalSizeMm": [798.0, 335.0],
               "radiusMm": 3800.0}
    camera = np.array([[275.0, 0.0, 160.2], [0.0, 278.0, 89.7],
                       [0.0, 0.0, 1.0]], dtype=np.float64)
    distortion = np.array([-.035, .008, .0002, -.00015, 0.0], dtype=np.float64)
    truth_rotation, truth_translation = look_at(np.array([60.0, 24.0, -850.0]),
                                                np.zeros(3))
    truth_rotation = np.asarray(truth_rotation).reshape(3)
    truth_translation = np.asarray(truth_translation).reshape(3)
    initial_rotation = truth_rotation + np.array([0.001, -0.003, 0.001])
    initial_translation = truth_translation + np.array([3.0, -2.0, 0.0])
    size = (320, 180)
    _, _, truth_mask = camera_to_display_map(
        camera, distortion, truth_rotation, truth_translation, size,
        display["pixels"], display["physicalSizeMm"], display["radiusMm"])
    _, _, expected_mask = camera_to_display_map(
        camera, distortion, initial_rotation, initial_translation, size,
        display["pixels"], display["physicalSizeMm"], display["radiusMm"])
    rng = np.random.default_rng(23)
    rows = []
    for _ in range(6):
        image = np.full((size[1], size[0]), 18, dtype=np.float32)
        image[truth_mask] = 224
        # Add high contrast texture reaching close to the bezel. The screen
        # silhouette must remain tied to the coherent outer transition.
        texture = rng.random(image.shape) < 0.12
        image[truth_mask & texture] = 24
        rows.append({"measurement": image})
    outline = display_outline_points(display)
    initial_pose = np.r_[initial_rotation, initial_translation]
    truth_pose = np.r_[truth_rotation, truth_translation]
    initial_projected = cv2.projectPoints(
        outline, initial_rotation, initial_translation, camera, distortion)[0].reshape(-1, 2)
    observation, summary = observed_screen_edge_points(rows, initial_projected, expected_mask)
    assert observation is not None, summary
    assert summary["edgeSampleCoverage"] > 0.9
    assert summary["medianInwardContrastCodePerPx"] > 20
    initial_residual = projected_edge_point_residual(
        initial_pose, [camera[0, 0], camera[1, 1], camera[0, 2], camera[1, 2]],
        distortion, outline, observation)
    truth_residual = projected_edge_point_residual(
        truth_pose, [camera[0, 0], camera[1, 1], camera[0, 2], camera[1, 2]],
        distortion, outline, observation)
    assert np.sqrt(np.mean(truth_residual ** 2)) < \
        0.5 * np.sqrt(np.mean(initial_residual ** 2))


def test_boundary_pair_difference_cancels_static_background_and_recovers_outline():
    display = {"pixels": [680, 280], "physicalSizeMm": [798.0, 335.0],
               "radiusMm": 3800.0}
    camera = np.array([[275.0, 0.0, 160.2], [0.0, 278.0, 89.7],
                       [0.0, 0.0, 1.0]], dtype=np.float64)
    distortion = np.array([-.035, .008, .0002, -.00015, 0.0], dtype=np.float64)
    truth_rotation, truth_translation = look_at(np.array([35.0, -18.0, -850.0]), np.zeros(3))
    truth_rotation = np.asarray(truth_rotation).reshape(3)
    truth_translation = np.asarray(truth_translation).reshape(3)
    initial_rotation = truth_rotation + np.array([0.001, -0.002, 0.0005])
    initial_translation = truth_translation + np.array([2.0, -1.5, 0.0])
    size = (320, 180)
    _, _, truth_mask = camera_to_display_map(
        camera, distortion, truth_rotation, truth_translation, size,
        display["pixels"], display["physicalSizeMm"], display["radiusMm"])
    _, _, expected_mask = camera_to_display_map(
        camera, distortion, initial_rotation, initial_translation, size,
        display["pixels"], display["physicalSizeMm"], display["radiusMm"])
    yy, xx = np.mgrid[:size[1], :size[0]]
    ambient = (22.0 + 0.04 * xx + 0.03 * yy).astype(np.float32)
    rows = []
    for kind, screen_code, offset in (("black-field", 16.0, 5.0),
                                      ("white-field", 240.0, 21.0)):
        image = ambient.copy()
        image[truth_mask] = screen_code
        image = cv2.GaussianBlur(image, (0, 0), 0.8)
        image += offset
        rows.append({"measurement": image, "boundaryPattern": kind})
    outline = display_outline_points(display)
    initial_projected = cv2.projectPoints(
        outline, initial_rotation, initial_translation, camera, distortion)[0].reshape(-1, 2)
    observation, summary = observed_screen_edge_points(rows, initial_projected, expected_mask)
    assert observation is not None, summary
    assert summary["method"] == "projected-normal-black-white-difference"
    assert summary["edgeSampleCoverage"] > 0.9
    initial_residual = projected_edge_point_residual(
        np.r_[initial_rotation, initial_translation],
        [camera[0, 0], camera[1, 1], camera[0, 2], camera[1, 2]],
        distortion, outline, observation)
    truth_residual = projected_edge_point_residual(
        np.r_[truth_rotation, truth_translation],
        [camera[0, 0], camera[1, 1], camera[0, 2], camera[1, 2]],
        distortion, outline, observation)
    assert np.sqrt(np.mean(truth_residual ** 2)) < \
        0.6 * np.sqrt(np.mean(initial_residual ** 2))


def test_direct_fit_can_use_gradient_boundary_samples(tmp_path):
    dataset_dir = tmp_path / "dataset"
    make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                 positions=2, frames=2, frame_noise_sigma=0,
                 capture_renderer="supersampled-2x")
    result = fit(dataset_dir, tmp_path / "fit", bands=(1,), stride=16, max_nfev=2,
                 fit_poses=True, training_poses=(1,),
                 screen_boundary_weight_code_per_px=1.0,
                 evaluate_holdout_local=False)
    assert result["screenBoundaryObservations"]["1"]["method"] == \
        "projected-normal-brightness-gradient"
    assert result["renderSigmaPx"] == pytest.approx(0.8)
    assert result["renderFwhmPx"] == pytest.approx(2.35482 * 0.8, abs=1e-5)
    assert result["finalScreenBoundaryRmsByPosePx"]["1"] < \
        result["initialScreenBoundaryRmsByPosePx"]["1"]
    assert len(result["screenBoundaryEdgePointsByPose"]["1"]["points"]) > 300


def test_edge_spread_sigma_recovers_known_synthetic_blur():
    display = {"pixels": [680, 280], "physicalSizeMm": [798.0, 335.0],
               "radiusMm": 3800.0}
    camera = np.array([[275.0, 0.0, 160.2], [0.0, 278.0, 89.7],
                       [0.0, 0.0, 1.0]], dtype=np.float64)
    distortion = np.array([-.035, .008, .0002, -.00015, 0.0], dtype=np.float64)
    rotation, translation = look_at(np.array([0.0, 0.0, -850.0]), np.zeros(3))
    rotation = np.asarray(rotation).reshape(3)
    translation = np.asarray(translation).reshape(3)
    size = (320, 180)
    _, _, mask = camera_to_display_map(
        camera, distortion, rotation, translation, size,
        display["pixels"], display["physicalSizeMm"], display["radiusMm"])
    true_sigma = 1.25
    rng = np.random.default_rng(42)
    rows = []
    for _ in range(5):
        image = np.full((size[1], size[0]), 15.0, dtype=np.float32)
        image[mask] = 220.0
        image = cv2.GaussianBlur(image, (0, 0), true_sigma)
        image += rng.normal(0.0, 1.5, image.shape).astype(np.float32)
        rows.append({"measurement": image})
    outline = display_outline_points(display)
    projected = cv2.projectPoints(outline, rotation, translation,
                                  camera, distortion)[0].reshape(-1, 2)
    observation, edge_summary = observed_screen_edge_points(rows, projected, mask)
    assert observation is not None, edge_summary
    blur = estimate_screen_edge_blur_sigma(rows, observation)
    assert blur["status"] == "estimated"
    assert abs(blur["sigmaPx"] - true_sigma) < 0.15
    assert abs(blur["fwhmPx"] - 2.35482 * true_sigma) < 0.36
    assert blur["profileRmsNormalized"] < 0.01


def test_dataset_edge_blur_corrects_for_supersample_rendering(tmp_path):
    from tools.estimate_monitor_edge_blur import estimate_dataset

    dataset_dir = tmp_path / "dataset"
    make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                 positions=3, frames=4, frame_noise_sigma=0,
                 capture_renderer="supersampled-2x", sigma_px=0.8)
    report = estimate_dataset(dataset_dir)
    assert report["aggregate"]["poseCount"] == 3
    assert abs(report["aggregate"]["samplingBaselineCorrectedSigmaPx"] - 0.8) < 0.1
    assert report["aggregate"]["qualityFilteredPoseCount"] == 3


def test_screen_outline_uses_pattern_variation_under_bright_background_gradient(tmp_path):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=3, frames=2, frame_noise_sigma=0,
                           capture_renderer="supersampled-2x")
    selected = [row for row in dataset["captures"]
                if row["pose"] == 3 and row["family"] == "smooth"
                and row["patternId"].endswith(("texture-01", "texture-02"))]
    pose = dataset["poses"][2]
    camera = dataset["camera"]
    display = dataset["display"]
    _, _, truth_mask = camera_to_display_map(
        camera["cameraMatrix"], camera["distortionOpenCV"],
        pose["truthRotationVector"], pose["truthTranslationVector"],
        camera["imageSize"], display["pixels"], display["physicalSizeMm"],
        display["radiusMm"])
    yy, xx = np.mgrid[:camera["imageSize"][1], :camera["imageSize"][0]]
    ambient = 20 + 95 * xx / (camera["imageSize"][0] - 1)
    observations = []
    illumination_shifts = (-12, 9, -6, 12, -9, 6, -3, 10, -10, 5, -5, 8)
    for row, shift in zip(selected, illumination_shifts):
        frames = np.load(dataset_dir / row["burstPath"])["frames"]
        measurement = frames.astype(np.float32).mean(axis=0)
        measurement = np.where(truth_mask, 12 + 0.28 * measurement + 0.2 * shift,
                               ambient + shift)
        observations.append({"measurement": measurement.astype(np.float32)})

    signed_distance, summary = observed_screen_signed_distance(
        observations, expected_aspect=display["physicalSizeMm"][0] /
        display["physicalSizeMm"][1], expected_screen_mask=truth_mask)
    detected = signed_distance > 0
    iou = np.count_nonzero(detected & truth_mask) / np.count_nonzero(detected | truth_mask)
    assert summary["sourceSignal"] == "across-pattern-variation"
    assert summary["aspectSimilarity"] > 0.45
    assert iou > 0.95


def test_shared_fit_can_use_observed_outline_as_an_independent_term(tmp_path):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=4, frames=4, frame_noise_sigma=1.5,
                           capture_renderer="supersampled-2x", pose_error_scale=1,
                           camera_error_scale=0.1, seed=20261204)
    report = fit(dataset_dir, tmp_path / "boundary-fit", bands=(1, 2, 3),
                 stride=8, max_nfev=3, fit_poses=True, training_poses=(1, 2, 3),
                 evaluate_holdout_local=False,
                 screen_boundary_weight_code_per_px=0.5,
                 optimizer_backend="cpp", num_threads=4)

    assert report["screenBoundaryWeightCodePerPx"] == 0.5
    assert report["initialScreenBoundaryRmsPx"] > 0.5
    assert report["finalScreenBoundaryRmsPx"] < report["initialScreenBoundaryRmsPx"]
    assert np.isfinite(report["finalHeldOutRmsCode"])
    baseline = fit(dataset_dir, tmp_path / "image-only", bands=(1, 2, 3),
                   stride=8, max_nfev=3, fit_poses=True,
                   training_poses=(1, 2, 3), evaluate_holdout_local=False,
                   optimizer_backend="cpp", num_threads=4)
    assert report["finalHeldOutRmsCode"] <= baseline["finalHeldOutRmsCode"] + 0.1
    assert report["finalOverlayGridError"]["pooledRmsPx"] <= baseline["finalOverlayGridError"]["pooledRmsPx"] + 0.15
    assert set(report["finalScreenBoundaryRmsByPosePx"]) == {"1", "2", "3"}
    from tools.serve_monitor_alignment_viewer import Review
    edge_rms = []
    for folder in ("boundary-fit", "image-only"):
        review = Review(dataset_dir, tmp_path / folder / "fit.json")
        values = []
        for pose in (1, 2, 3):
            row = next(item for item in dataset["captures"] if item["pose"] == pose)
            values.append(review.metrics(pose, row["patternId"],
                                         len(review.iterations) - 1)["boundaryRmsPx"])
        edge_rms.append(float(np.mean(values)))
    assert edge_rms[0] < edge_rms[1]


def test_direct_fit_and_viewer_reuse_calibrated_flat_field_forward_model(tmp_path):
    model = {"status": "estimated", "levels": [16, 64, 128, 192, 232],
             "response": {"16": 4, "64": 18, "128": 55, "192": 121, "232": 176},
             "blackCode": 6,
             "screenMap": np.linspace(0.82, 1.18, 64 * 36).reshape(36, 64).tolist(),
             "cameraMap": np.linspace(0.9, 1.1, 64 * 36).reshape(36, 64).tolist()}
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=3, frames=2, frame_noise_sigma=0, sigma_px=0.6,
                           photometric_model=model, camera_error_scale=0.1,
                           pose_error_scale=0.6)
    report = fit(dataset_dir, tmp_path / "fit", bands=(1, 2, 3), max_nfev=18,
                 fit_poses=True, evaluate_holdout_local=False)
    assert dataset["photometricModelsByProfile"]["synthetic-fixed"] == model
    assert report["photometricModelsAppliedByProfile"] == {"synthetic-fixed": "estimated"}
    assert report["initialRmsCode"] > 3.0
    assert report["finalRmsCode"] < 0.1
    assert report["finalOverlayGridError"]["pooledRmsPx"] < 0.02
    # Keep camera settings attached to each pattern so the viewer can filter
    # captures by actual exposure/ISO when a combined dataset has brackets.
    for index, capture in enumerate(dataset["captures"]):
        capture["exposureTimeNs"] = 4_000_000 if index % 2 else 8_000_000
        capture["iso"] = 400 if index % 2 else 800
    (dataset_dir / "dataset.json").write_text(json.dumps(dataset, indent=2) + "\n")
    from tools.serve_monitor_alignment_viewer import Review
    review = Review(dataset_dir, tmp_path / "fit" / "fit.json")
    review_records = review.state()["records"]
    assert {(row["exposureTimeNs"], row["iso"]) for row in review_records} == {
        (4_000_000, 400), (8_000_000, 800)}
    row = next(item for item in dataset["captures"] if item["pose"] == 1)
    metrics = review.metrics(1, row["patternId"], len(review.iterations) - 1)
    assert metrics["rmsCode"] < 0.1
    objective_slice = review.objective_slice(
        1, row["patternId"], len(review.iterations) - 1,
        axes=("fx", "cx"), grid_size=5)
    assert objective_slice["schema"] == "monitor-photometric-objective-slice/v1"
    assert objective_slice["axes"] == ["fx", "cx"]
    assert np.asarray(objective_slice["rmsCode"]).shape == (5, 5)
    assert objective_slice["scoredPixels"] > 0
    assert objective_slice["minimumRmsCode"] <= objective_slice["centerRmsCode"]
    assert "all other camera, pose" in objective_slice["objectiveDefinition"]


def test_shared_backward_flow_warps_prediction_toward_measurement():
    import cv2

    from tools.monitor_shared_flow import estimate_shared_backward_flow, warp_with_backward_flow

    rng = np.random.default_rng(82)
    predicted = cv2.GaussianBlur(rng.integers(0, 256, (96, 128), dtype=np.uint8),
                                 (0, 0), sigmaX=1.2)
    measured = cv2.warpAffine(predicted, np.float32([[1, 0, 2], [0, 1, -1]]),
                              (predicted.shape[1], predicted.shape[0]),
                              flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    mask = np.zeros_like(predicted, dtype=bool)
    mask[12:-12, 12:-12] = True
    flow, spread, flow_stats = estimate_shared_backward_flow(
        [measured], [predicted], mask, smooth_sigma=2.0, winsize=25)
    corrected = warp_with_backward_flow(predicted, flow)
    before = np.sqrt(np.mean((measured[mask].astype(np.float32) -
                              predicted[mask].astype(np.float32)) ** 2))
    after = np.sqrt(np.mean((measured[mask].astype(np.float32) -
                             corrected[mask].astype(np.float32)) ** 2))
    assert before > 10
    assert after < before * 0.25
    assert np.median(flow[30:-30, 30:-30, 0]) < -1
    assert np.median(flow[30:-30, 30:-30, 1]) > 0.4
    assert np.isfinite(spread).all()
    assert flow_stats["patterns"] == 1
    assert flow_stats["medianPatternSpreadPx"] is None
    assert flow_stats["p95PatternSpreadPx"] is None


def test_real_capture_adapter_builds_marker_referenced_fit_dataset(tmp_path):
    display = {"name": "synthetic curved monitor", "geometry": [240, 100, 0, 0],
               "mm": [400.0, 170.0], "radiusMm": 1500.0}
    camera = np.asarray([[150.0, 0.0, 79.5], [0.0, 152.0, 44.5], [0.0, 0.0, 1.0]])
    distortion = np.zeros(5, dtype=np.float64)
    image_size = (160, 90)
    display_pixels = tuple(display["geometry"][:2])
    display_mm = tuple(display["mm"])
    source_root = tmp_path / "source"
    target_root = source_root / "targets"
    target_root.mkdir(parents=True)
    sequences = []
    point_pixels = np.asarray([[15, 15], [60, 12], [120, 14], [220, 18],
                               [22, 50], [80, 52], [150, 48], [218, 75],
                               [35, 88], [110, 86], [190, 90]], dtype=np.float64)
    objects = surface_points(point_pixels, display_pixels, display_mm,
                             display["radiusMm"]).astype(np.float64)
    pose_specs = ((np.asarray([0.0, 0.0, 0.0]), np.asarray([0.0, 0.0, 430.0])),
                  (np.asarray([0.0, -0.07, 0.0]), np.asarray([-10.0, 0.0, 450.0])),
                  (np.asarray([0.04, 0.02, 0.0]), np.asarray([8.0, -5.0, 470.0])))
    for pose_id, (rvec, tvec) in enumerate(pose_specs, start=1):
        folder = source_root / f"position-{pose_id:02d}-capture-{pose_id:02d}"
        folder.mkdir(parents=True)
        image_points = cv2.projectPoints(objects, rvec, tvec, camera, distortion)[0].reshape(-1, 2)
        np.savez_compressed(folder / "720p240-points.npz", object=objects.astype(np.float32),
                            image=image_points.astype(np.float32), size=np.asarray(image_size),
                            pose=np.asarray([pose_id]))
        map_x, map_y, _ = camera_to_display_map(camera, distortion, rvec, tvec, image_size,
                                                 display_pixels, display_mm, display["radiusMm"])
        pose_captures = []
        for variant in (1, 2, 3):
            rng = np.random.default_rng(pose_id * 100 + variant)
            target = np.clip(128 + cv2.GaussianBlur(
                rng.normal(0, 55, (display_pixels[1], display_pixels[0])).astype(np.float32),
                (0, 0), sigmaX=2.0), 24, 232).astype(np.uint8)
            target_path = target_root / f"pose-{pose_id:02d}-texture-{variant:02d}.png"
            assert cv2.imwrite(str(target_path), target)
            predicted = cv2.remap(target, map_x, map_y, cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            video_path = folder / f"direct-{pose_id:02d}-texture-{variant:02d}.mp4"
            writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"mp4v"),
                                     30.0, image_size, True)
            if not writer.isOpened():
                pytest.skip("OpenCV does not provide an MP4V encoder in this environment.")
            for frame_index in range(24):
                frame = predicted if frame_index >= 3 else np.zeros_like(predicted)
                writer.write(cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR))
            writer.release()
            pose_captures.append({
                "id": f"band-01-texture-{variant:02d}",
                "target": f"band-01-texture-{variant:02d}",
                "band": 1, "family": "smooth", "variant": variant,
                "targetPath": str(target_path.resolve()),
                "targetSha256": hashlib.sha256(target_path.read_bytes()).hexdigest(),
                "videoPath": str(video_path.resolve()),
                "profile": {"exposureTimeNs": 8_000_000, "iso": 400},
            })
        if pose_id == 1:
            repeated = dict(pose_captures[0])
            repeated["profile"] = {"exposureTimeNs": 4_000_000, "iso": 800}
            pose_captures.append(repeated)
        sequences.append({"pose": pose_id, "captures": pose_captures})
    calibration = {"display": display,
                   "modes": {"720p240": {"solution": {
                       "cameraMatrix": camera.tolist(),
                       "distortionOpenCV": distortion.tolist(),
                       "imageSize": list(image_size)},
                       "directAlignmentCaptureSequences": sequences}}}
    from tools.monitor_photometric_models import _processing_profile_id
    model_profile = _processing_profile_id("high-speed-h264", sequences[0]["captures"][0])
    flat_field_model = {"status": "estimated", "captureProfile": model_profile,
                        "levels": [16, 64, 128, 192, 232],
                        "response": {"16": 4, "64": 18, "128": 55, "192": 121, "232": 176},
                        "blackCode": 6, "screenMap": [[1.0, 1.0], [1.0, 1.0]],
                        "cameraMap": [[1.0, 1.0], [1.0, 1.0]]}
    expected_flat_field_model = json.loads(json.dumps(flat_field_model))
    calibration["modes"]["720p240"]["shadingCalibration"] = {
        "status": "separate-profiles",
        "byProcessingProfile": {model_profile: flat_field_model,
                                 "high-speed-h264|different-exposure": dict(flat_field_model)},
    }
    noise_values = np.zeros((6, 3, 3, 3), dtype=np.float64)
    noise_values[..., 1] = 2.0
    noise_values[..., 2] = 2.0
    conditional_noise_model = {
        "status": "estimated", "captureProfile": model_profile,
        "conditioning": {"intensityBins": 6,
                         "gradientBinEdgesNormalized": [-0.02, 0.02]},
        "parameters": {"values": noise_values.tolist()},
    }
    calibration["modes"]["720p240"]["noiseModel"] = {
        "status": "separate-profiles",
        "byProcessingProfile": {model_profile: conditional_noise_model,
                                 "high-speed-h264|different-exposure": dict(conditional_noise_model)},
    }
    from tools.monitor_camera_calibration import externalize_calibration_model_sidecars
    externalize_calibration_model_sidecars(calibration, tmp_path)
    calibration_path = tmp_path / "calibration.json"
    calibration_path.write_text(json.dumps(calibration))
    dataset_dir = tmp_path / "direct-dataset"
    report = prepare(calibration_path, dataset_dir, max_frames=6,
                     start_fraction=0.15, end_fraction=0.85, scoring_erosion_px=2)
    dataset = json.loads((dataset_dir / "dataset.json").read_text())
    assert report["poses"] == 3 and report["captures"] == 10
    assert report["h264FallbackCaptures"] == 10
    assert dataset["captureSourceProfile"] == "opencv-h264-fallback"
    assert "not eligible for every direct-alignment target" in dataset["losslessYuvFallbackReason"]
    assert all(row["processingProfileId"].startswith("high-speed-h264|")
               for row in dataset["captures"])
    assert dataset["poseReferenceType"] == "accepted-keypoint-marker-PnP"
    repeated = [row for row in dataset["captures"]
                if row["pose"] == 1 and
                row.get("targetPatternId") == "band-01-texture-01"]
    assert len(repeated) == 2
    assert len({row["patternId"] for row in repeated}) == 2
    assert len({row["captureId"] for row in repeated}) == 2
    assert {row["exposureTimeNs"] for row in repeated} == {4_000_000, 8_000_000}
    assert dataset["photometricModelsByProfile"][model_profile] == expected_flat_field_model
    assert "high-speed-h264|different-exposure" not in dataset["photometricModelsByProfile"]
    assert dataset["noiseModelsByProfile"][model_profile] == conditional_noise_model
    assert "high-speed-h264|different-exposure" not in dataset["noiseModelsByProfile"]
    assert "truthRotationVector" not in dataset["poses"][0]
    assert dataset["poses"][0]["referenceMarkerRmsPx"] < 0.1
    marker_baseline = dataset["markerGeometryBaseline"]
    assert marker_baseline["pooledReprojectionRmsPx"] < 0.1
    assert marker_baseline["worstPoseReprojectionRmsPx"] < 0.1
    row = dataset["captures"][0]
    with np.load(dataset_dir / row["burstPath"]) as burst:
        assert burst["frames"].shape == (6, image_size[1], image_size[0])
        assert burst["robustMean"].shape == image_size[::-1]
    assert cv2.imread(str(dataset_dir / row["scoringMaskPath"]), 0).shape == image_size[::-1]
    assert cv2.imread(str(dataset_dir / row["observedScreenMaskPath"]), 0).shape == image_size[::-1]
    fitted = fit(dataset_dir, tmp_path / "fit", max_nfev=3, stride=4,
                 training_poses=(1, 2, 3))
    assert fitted["geometryReferenceLabel"] == "marker PnP reference; not ground truth"
    assert fitted["schema"] == "monitor-direct-fit/v1"
    assert "truthPoseParameters" not in fitted
    assert fitted["markerGeometryBaseline"] == marker_baseline
    assert np.isfinite(fitted["finalRmsCode"])
    from tools.serve_monitor_alignment_viewer import Review
    review = Review(dataset_dir, tmp_path / "fit" / "fit.json")
    viewer_state = review.state()
    assert len(viewer_state["records"]) == 10
    viewer_repeats = [row for row in viewer_state["records"]
                      if row["pose"] == 1 and
                      row["targetPatternId"] == "band-01-texture-01"]
    assert len(viewer_repeats) == 2
    assert len({row["patternId"] for row in viewer_repeats}) == 2
    assert all("edgeRmsCode" in item and "edge4To8RmsCode" in item and
               "edge0To8RmsCode" in item and "core8PlusRmsCode" in item and
               "boundaryRmsPx" in item
               for item in viewer_state["records"])
    assert viewer_state["fitSummary"]["markerGeometryBaseline"] == marker_baseline
    pattern = dataset["captures"][0]["patternId"]
    assert "conditionalGgdNllNatsPerFrameObservation" not in review.final_metrics[(1, pattern)]
    metrics = review.metrics(1, pattern,
                             len(review.iterations) - 1)
    assert metrics["excludedPixels"] == int((~review._mask(1)).sum())
    histogram = metrics["residualHistogram"]
    assert sum(histogram["counts"]) + histogram["underflow"] + histogram["overflow"] == metrics["scoredPixels"]
    assert histogram["samples"] == metrics["scoredPixels"]
    assert np.isfinite(metrics["excludedRmsCode"])
    assert np.isfinite(metrics["conditionalGgdNllNatsPerFrameObservation"])
    assert metrics["edgeReference"] == "image-derived screen footprint"
    assert metrics["boundarySourceSignal"] in ("mean-intensity", "across-pattern-variation")
    assert metrics["boundarySeparationScore"] > 0
    boundary_image = cv2.imdecode(np.frombuffer(
        review.image(1, dataset["captures"][0]["patternId"], len(review.iterations) - 1,
                     "boundary", "crop"), np.uint8), cv2.IMREAD_COLOR)
    assert boundary_image.ndim == 3 and boundary_image.shape[2] == 3
    unwrapped_image = cv2.imdecode(np.frombuffer(
        review.image(1, pattern, len(review.iterations) - 1,
                     "measured", "unwrapped"), np.uint8), cv2.IMREAD_GRAYSCALE)
    display_width, display_height = dataset["display"]["pixels"]
    assert unwrapped_image.shape == (display_height, display_width)
    assert np.isfinite(review._unwrapped_map(1, len(review.iterations) - 1)[0]).all()
    edge_residual_image = cv2.imdecode(np.frombuffer(
        review.image(1, dataset["captures"][0]["patternId"], len(review.iterations) - 1,
                     "edge-residual", "crop"), np.uint8), cv2.IMREAD_COLOR)
    assert edge_residual_image.ndim == 3 and edge_residual_image.shape[2] == 3
    assert np.any(np.all(edge_residual_image == 128, axis=2))
    for layer, neutral_region in (("scored-residual", ~review._mask(1)),
                                  ("excluded-residual", review._mask(1))):
        split_residual = cv2.imdecode(np.frombuffer(
            review.image(1, pattern, len(review.iterations) - 1, layer, "native"),
            np.uint8), cv2.IMREAD_COLOR)
        assert split_residual.shape == (*image_size[::-1], 3)
        assert np.all(split_residual[neutral_region] == 128)

    lossless_calibration = json.loads(json.dumps(calibration))
    y_plane = np.full((image_size[1], image_size[0]), 128, np.uint8).tobytes()
    chroma = np.full((image_size[1] // 2, image_size[0] // 2), 128, np.uint8).tobytes()
    yuv_planes = ((image_size[0], 1, y_plane),
                  (image_size[0] // 2, 1, chroma),
                  (image_size[0] // 2, 1, chroma))
    for sequence in lossless_calibration["modes"]["720p240"]["directAlignmentCaptureSequences"]:
        for item in sequence["captures"]:
            yuv_path = Path(item["videoPath"]).with_suffix(".yuv420.zlib")
            raw = bytearray(struct.pack(">III", 0x59555631, image_size[0], image_size[1]))
            for frame_index in range(10):
                raw += struct.pack(">QI", 9_000_000 + frame_index, 3)
                for row_stride, pixel_stride, plane_data in yuv_planes:
                    raw += struct.pack(">III", row_stride, pixel_stride, len(plane_data))
                    raw += plane_data
            yuv_path.write_bytes(zlib.compress(raw))
            item["losslessYuvEligibility"] = "eligible"
            item["losslessYuvPath"] = str(yuv_path.resolve())
            item["diagnosticProfile"] = {"exposureTimeNs": 8_000_000, "iso": 400}
    lossless_calibration_path = tmp_path / "lossless-calibration.json"
    lossless_calibration_path.write_text(json.dumps(lossless_calibration))
    lossless_report = prepare(lossless_calibration_path, tmp_path / "lossless-dataset",
                              max_frames=6, scoring_erosion_px=2)
    lossless_dataset = json.loads((tmp_path / "lossless-dataset" / "dataset.json").read_text())
    assert lossless_report["losslessYuvCaptures"] == 10
    assert lossless_report["h264FallbackCaptures"] == 0
    assert lossless_dataset["captureSourceProfile"] == "lossless-camera2-yuv420"
    assert all(row["processingProfileId"].startswith("lossless-yuv420-diagnostic|")
               for row in lossless_dataset["captures"])
    assert {row["profile"]["exposureTimeNs"] for row in lossless_dataset["captures"]} == {8_000_000}
    assert {row["profile"]["iso"] for row in lossless_dataset["captures"]} == {400}
    assert all(not row["observedScreenMaskAvailable"]
               for row in lossless_dataset["captures"])


def test_direct_alignment_adapter_prefers_eligible_lossless_yuv_and_falls_back_on_mismatch(
        tmp_path, monkeypatch):
    width = height = 4
    planes = ((4, 1, bytes(range(16))),
              (2, 1, bytes([80, 81, 82, 83])),
              (2, 1, bytes([90, 91, 92, 93])))
    raw = bytearray(struct.pack(">III", 0x59555631, width, height))
    for frame_index in range(10):
        raw += struct.pack(">QI", 1_000_000 + frame_index, 3)
        for row_stride, pixel_stride, plane_data in planes:
            raw += struct.pack(">III", row_stride, pixel_stride, len(plane_data))
            raw += plane_data
    path = tmp_path / "direct.yuv420.zlib"
    path.write_bytes(zlib.compress(raw))
    decoded, frames = _stable_luma({"losslessYuvEligibility": "eligible",
                                    "losslessYuvPath": str(path)},
                                   max_frames=6, start_fraction=.15, end_fraction=.85)
    assert decoded["decoder"] == "lossless-camera2-yuv420"
    assert frames.shape == (6, 4, 4)
    np.testing.assert_array_equal(frames[0], np.arange(16, dtype=np.uint8).reshape(4, 4))
    monkeypatch.setattr(direct_adapter, "_decode_video_window",
                        lambda *args: {"width": 6, "height": 4, "frameCount": 1,
                                       "fps": 30.0, "selection": [0, 0],
                                       "frames": [{"frameIndex": 0, "timestampNs": 0,
                                                   "y": np.full((4, 6), 120, np.uint8)}]})
    fallback, fallback_frames = _stable_luma(
        {"losslessYuvEligibility": "eligible", "losslessYuvPath": str(path),
         "videoPath": "unused-fallback.mp4"}, max_frames=1, start_fraction=.15,
        end_fraction=.85, expected_size=(6, 4))
    assert fallback["decoder"] == "opencv-h264-fallback"
    assert "does not match calibrated mode size" in fallback["losslessYuvFallbackReason"]
    assert fallback_frames.shape == (1, 4, 6)
