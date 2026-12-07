"""Tests for adapting historical real marker-capture stills to direct-fit data."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

from tools.monitor_camera_calibration import surface_points
from tools.prepare_monitor_marker_alignment_dataset import prepare
from tools.synthetic_monitor_geometry import look_at


def test_marker_capture_adapter_groups_stationary_targets_and_filters_exposure(tmp_path):
    source = tmp_path / "session"
    source.mkdir()
    display_size = (128, 64)
    display_mm = (500.0, 250.0)
    camera = np.array([[520.0, 0.0, 319.5], [0.0, 515.0, 239.5], [0.0, 0.0, 1.0]])
    distortion = np.zeros(5)
    rotation, translation = look_at(np.array([0.0, 0.0, -850.0]), np.zeros(3))
    pixels = np.array([[x, y] for y in (8, 24, 40, 56) for x in (8, 30, 52, 74, 96, 120)],
                      dtype=np.float64)
    objects = surface_points(pixels, display_size, display_mm, 3500.0).astype(np.float64)
    images = cv2.projectPoints(objects, rotation, translation, camera, distortion)[0].reshape(-1, 2)
    full_size = (640, 480)
    captures = []
    for pose in (0, 1):
        for within_pose in (0, 1):
            capture_id = pose * 2 + within_pose + 1
            folder = source / f"position-{pose + 1:02d}-capture-{capture_id:02d}"
            folder.mkdir()
            np.savez_compressed(folder / "full-res-points.npz", object=objects,
                                image=images, pose=np.asarray([pose]))
            operations = []
            for frame_index in range(2):
                path = folder / f"monitor-test-full-res-{frame_index}.jpg"
                frame = np.full((full_size[1], full_size[0]), 64 + capture_id, np.uint8)
                assert cv2.imwrite(str(path), frame)
                operations.append({"appliedSettings": {"exposureTimeNs": 33_334_000,
                                                       "iso": 100}})
            # A third still at a different exposure must not enter this dataset.
            rejected = folder / "monitor-test-full-res-2.jpg"
            assert cv2.imwrite(str(rejected), np.full((full_size[1], full_size[0]), 90, np.uint8))
            operations.append({"appliedSettings": {"exposureTimeNs": 16_667_000, "iso": 100}})
            (folder / "still-operation.json").write_text(json.dumps(operations))
            target = np.full((display_size[1], display_size[0]), 180, np.uint8)
            target[12:52, 20:108] = (capture_id % 2) * 220 + 20
            assert cv2.imwrite(str(source / f"target-{capture_id:02d}.png"), target)
            captures.append(capture_id)
    calibration = {
        "display": {"geometry": [*display_size, 1], "mm": list(display_mm), "radiusMm": 3500.0},
        "modes": {"full-res": {"solution": {"cameraMatrix": camera.tolist(),
                                                 "distortionOpenCV": distortion.tolist(),
                                                 "imageSize": list(full_size),
                                                 "reprojectionRmsPx": 0.25}}},
    }
    calibration_path = source / "calibration.json"
    calibration_path.write_text(json.dumps(calibration))

    output = tmp_path / "prepared"
    report = prepare(calibration_path, output, exposure_time_ns=33_334_000,
                     iso=100, scale=.5, sigma_fullres_px=1.6)
    manifest = json.loads((output / "dataset.json").read_text())
    assert report["poses"] == 2
    assert report["captures"] == 4
    assert report["frames"] == 8
    assert report["heldOutPatternCaptures"] == 2
    assert report["trainingPatternCaptures"] == 2
    assert manifest["poseReferenceType"] == "accepted-keypoint-marker-PnP"
    assert manifest["camera"]["imageSize"] == [320, 240]
    assert manifest["imageFormation"]["sigmaPx"] == .8
    assert manifest["markerGeometryBaseline"]["pooledReprojectionRmsPx"] < 1e-4
    assert all(row["exposureTimeNs"] == 33_334_000 and row["iso"] == 100
               for row in manifest["captures"])
    with np.load(output / manifest["captures"][0]["burstPath"]) as burst:
        assert burst["frames"].shape == (2, 240, 320)
