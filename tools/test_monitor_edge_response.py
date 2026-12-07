import numpy as np
import pytest

from tools.monitor_edge_response import apply_edge_response, load_edge_response_model
from tools.evaluate_monitor_edge_response import _fit_bin
from tools.fit_synthetic_monitor_alignment import camera_matrix, display_outline_points
from tools.synthetic_monitor_geometry import camera_to_display_map, look_at
from tools.monitor_edge_response import projected_screen_mask
from tools.synthetic_monitor_alignment_dataset import make_dataset
from tools.fit_synthetic_monitor_alignment import fit


def test_edge_response_affine_fit_recovers_synthetic_coefficients():
    expected = np.linspace(8.0, 248.0, 1000)
    measured = 0.86 * expected + 17.0
    result = _fit_bin(expected, measured)
    assert result["fitStatus"] == "fitted"
    assert result["gain"] == pytest.approx(0.86, abs=1e-10)
    assert result["offsetCode"] == pytest.approx(17.0, abs=1e-8)


def test_under_supported_edge_bin_uses_identity():
    result = _fit_bin(np.arange(8.0), np.arange(8.0) * 2.0)
    assert result == {"gain": 1.0, "offsetCode": 0.0,
                      "samples": 8, "fitStatus": "insufficient-support"}


def test_edge_model_interpolates_and_returns_to_identity():
    report = {
        "schema": "monitor-shared-edge-response-evaluation/v1",
        "fitDistanceBinsPx": [0.0, 4.0, 8.0],
        "edgeResponseBins": [
            {"gain": 0.8, "offsetCode": 10.0, "samples": 500, "fitStatus": "fitted"},
            {"gain": 1.0, "offsetCode": 0.0, "samples": 500, "fitStatus": "fitted"},
        ],
    }
    model = load_edge_response_model(report)
    prediction = np.full((1, 4), 100.0, dtype=np.float32)
    distance = np.asarray([[0.0, 2.0, 6.0, 9.0]], dtype=np.float32)
    corrected = apply_edge_response(prediction, distance, model)
    assert corrected[0, 0] == pytest.approx(90.0)
    assert corrected[0, 1] == pytest.approx(90.0)
    assert corrected[0, 2] == pytest.approx(100.0)
    assert corrected[0, 3] == pytest.approx(100.0)


def test_projected_edge_mask_tracks_curved_ray_map():
    camera = {"imageSize": [320, 180]}
    display = {"pixels": [480, 200], "physicalSizeMm": [620.0, 260.0],
               "radiusMm": 950.0}
    matrix = camera_matrix([300.0, 300.0, 159.5, 89.5])
    distortion = np.zeros(8)
    rotation, translation = look_at(np.array([0.0, 0.0, 520.0]), np.zeros(3))
    outline = display_outline_points(display)
    _, _, ray_mask = camera_to_display_map(
        matrix, distortion, rotation, translation, camera["imageSize"],
        display["pixels"], display["physicalSizeMm"], display["radiusMm"])
    polygon_mask = projected_screen_mask(
        camera["imageSize"], matrix, distortion, rotation, translation,
        outline, display["pixels"])
    intersection = np.count_nonzero(ray_mask & polygon_mask)
    union = np.count_nonzero(ray_mask | polygon_mask)
    assert intersection / union > 0.985


def test_optimizer_and_viewer_apply_edge_response_on_synthetic_curved_monitor(tmp_path):
    dataset_dir = tmp_path / "dataset"
    dataset = make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                           positions=2, frames=2, frame_noise_sigma=0.25,
                           capture_renderer="supersampled-2x", seed=20261205)
    model = {"schema": "monitor-edge-response/v1",
             "cameraImageSize": [320, 180],
             "distanceBinEdgesPx": [0.0, 4.0, 8.0, 16.0],
             "bins": [{"gain": 0.98, "offsetCode": 2.0, "samples": 500},
                      {"gain": 0.95, "offsetCode": 4.0, "samples": 500},
                      {"gain": 0.92, "offsetCode": 5.0, "samples": 500}]}
    report = fit(dataset_dir, tmp_path / "fit", bands=(1,), stride=4, max_nfev=1,
                 training_poses=(1,), edge_response_model=model,
                 evaluate_holdout_local=True)
    assert report["edgeResponseModel"] == model
    assert "2" in report["screenBoundaryEdgePointsByPose"]
    assert report["screenBoundaryEdgePointsByPose"]["2"]["points"]
    from tools.serve_monitor_alignment_viewer import Review
    review = Review(dataset_dir, tmp_path / "fit" / "fit.json")
    assert review.edge_response_model["schema"] == "monitor-edge-response/v1"
    capture = next((pose, pattern) for pose, pattern in review.rows if pose == 2)
    metrics = review.metrics(*capture, len(review.iterations) - 1,
                             include_likelihood=False)
    assert np.isfinite(metrics["rmsCode"])
