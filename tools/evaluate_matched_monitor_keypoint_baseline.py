#!/usr/bin/env python3
"""Refit and score the marker-only camera baseline on a direct-fit pose split."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np

try:
    from .monitor_camera_calibration import fit as fit_marker_camera
except ImportError:
    from monitor_camera_calibration import fit as fit_marker_camera


def load_matched_views(dataset_root):
    """Load exactly the saved marker views represented by this direct dataset."""
    dataset_root = Path(dataset_root).resolve()
    dataset = json.loads((dataset_root / "dataset.json").read_text())
    camera = dataset["camera"]
    size = tuple(map(int, camera["imageSize"]))
    source_capture_session = dataset.get("sourceCaptureSession")
    source_calibration_path = dataset.get("sourceCalibration")
    calibration = None
    if source_capture_session is None:
        # Prepared direct-alignment datasets can point to a calibration
        # manifest instead of copying its source capture session field.
        if source_calibration_path is None:
            raise KeyError("Dataset has neither sourceCaptureSession nor sourceCalibration.")
        calibration = json.loads(Path(source_calibration_path).read_text())
        mode = calibration.get("modes", {}).get(dataset.get("cameraMode", "720p240"), {})
        source_ids = mode.get("sourceDatasetIds") or calibration.get("sourceDatasetIds") or []
        if len(source_ids) != 1:
            raise ValueError(
                "Matched marker baseline requires one source capture session; "
                f"found {len(source_ids)} in {source_calibration_path}.")
        source_capture_session = source_ids[0]
    source_root = Path(source_capture_session).resolve()
    direct_pose_ids = {int(row["id"]) for row in dataset["poses"]}
    expected_counts = {int(row["pose"]): int(row["markerPoints"])
                       for row in dataset["markerGeometryBaseline"]["poses"]}
    if calibration is not None:
        mode = calibration.get("modes", {}).get(dataset.get("cameraMode", "720p240"), {})
        sequences = mode.get("directAlignmentCaptureSequences", [])
        sequence_pose_ids = {int(row["pose"]) for row in sequences}
        if sequence_pose_ids and sequence_pose_ids != direct_pose_ids:
            raise ValueError("Direct-alignment sequence poses do not match dataset pose IDs.")
    points_name = "full-res-points.npz"
    candidates = sorted(source_root.glob(f"position-*-capture-*/{points_name}"))
    if not candidates:
        # The 720p240 calibration session stores its marker observations in
        # profile-sized archives, which already match the direct image size.
        points_name = "720p240-points.npz"
        candidates = sorted(source_root.glob(f"position-*-capture-*/{points_name}"))
    if not candidates:
        raise FileNotFoundError(f"No marker point archives found under {source_root}.")
    indexed = {}
    for path in candidates:
        with np.load(path, allow_pickle=False) as archive:
            pose = int(np.asarray(archive["pose"]).reshape(-1)[0])
        if pose in direct_pose_ids:
            indexed.setdefault(pose, []).append(path)
    views = []
    for direct_pose in sorted(direct_pose_ids):
        matches = indexed.get(direct_pose, [])
        if not matches:
            raise FileNotFoundError(f"No {points_name} archive found for pose {direct_pose}.")
        observed_count = 0
        for path in matches:
            with np.load(path, allow_pickle=False) as archive:
                object_points = np.asarray(archive["object"], dtype=np.float64).reshape(-1, 3)
                image_points = np.asarray(archive["image"], dtype=np.float64).reshape(-1, 2)
                point_size = tuple(map(int, archive["size"].reshape(-1)))
                stored_pose = int(np.asarray(archive["pose"]).reshape(-1)[0])
            if stored_pose != direct_pose:
                raise ValueError(f"Archive {path} stores pose {stored_pose}; expected {direct_pose}.")
            scale_x, scale_y = size[0] / point_size[0], size[1] / point_size[1]
            if not np.isclose(scale_x, scale_y, rtol=0, atol=1e-8):
                raise ValueError(f"Anisotropic marker-point scaling is unsupported: {scale_x}, {scale_y}.")
            # Match OpenCV resize's pixel-center convention used for camera K.
            image_points[:, 0] = (image_points[:, 0] + 0.5) * scale_x - 0.5
            image_points[:, 1] = (image_points[:, 1] + 0.5) * scale_y - 0.5
            observed_count += len(object_points)
            try:
                capture_id = int(path.parent.name.rsplit("capture-", 1)[1])
            except (IndexError, ValueError):
                capture_id = len(views) + 1
            views.append({"object": object_points, "image": image_points,
                          "size": np.asarray(size, dtype=np.int32),
                          "pose": direct_pose, "sourcePoseId": stored_pose,
                          "capture": capture_id, "path": str(path)})
        if observed_count != expected_counts.get(direct_pose):
            raise ValueError(
                f"Pose {direct_pose} has {observed_count} archived points; "
                f"dataset baseline records {expected_counts.get(direct_pose)}.")
    return dataset, views


def _holdout_errors(views, camera, distortion):
    """Estimate each view pose from alternating marker quads, score the rest."""
    by_pose = {}
    for view in views:
        object_points = np.asarray(view["object"], dtype=np.float64)
        image_points = np.asarray(view["image"], dtype=np.float64)
        # Corners arrive in groups of four per marker. Keep complete markers
        # on each side so this matches the calibration quality() holdout rule.
        fit_markers = (np.arange(len(object_points)) // 4) % 2 == 0
        ok, rotation, translation = cv2.solvePnP(
            object_points[fit_markers], image_points[fit_markers], camera, distortion,
            flags=cv2.SOLVEPNP_SQPNP)
        if not ok:
            raise ValueError(f"Held-out pose estimation failed for capture {view['capture']}.")
        try:
            rotation, translation = cv2.solvePnPRefineLM(
                object_points[fit_markers], image_points[fit_markers], camera, distortion,
                rotation, translation)
        except cv2.error:
            pass
        predicted = cv2.projectPoints(object_points[~fit_markers], rotation, translation,
                                      camera, distortion)[0].reshape(-1, 2)
        errors = np.linalg.norm(predicted - image_points[~fit_markers], axis=1)
        by_pose.setdefault(int(view["pose"]), []).append(
            {"capture": int(view["capture"]), "errors": errors})
    pose_rows = []
    all_errors = []
    for pose, captures in sorted(by_pose.items()):
        pose_errors = np.concatenate([capture["errors"] for capture in captures])
        all_errors.append(pose_errors)
        pose_rows.append({"pose": pose, "captures": len(captures),
                          "scoredCorners": int(pose_errors.size),
                          "rmsPx": float(np.sqrt(np.mean(pose_errors ** 2))),
                          "captureRmsPx": [
                              {"capture": row["capture"],
                               "rmsPx": float(np.sqrt(np.mean(row["errors"] ** 2)))}
                              for row in captures]})
    pooled = np.concatenate(all_errors) if all_errors else np.empty(0)
    return {"pooledRmsPx": (float(np.sqrt(np.mean(pooled ** 2))) if pooled.size else None),
            "worstPoseRmsPx": max((row["rmsPx"] for row in pose_rows), default=None),
            "scoredCorners": int(pooled.size), "poses": pose_rows}


def evaluate(dataset_root, output_path, training_poses):
    started = time.perf_counter()
    dataset, views = load_matched_views(dataset_root)
    all_pose_ids = sorted({int(view["pose"]) for view in views})
    training_poses = sorted(set(map(int, training_poses)))
    unknown = sorted(set(training_poses) - set(all_pose_ids))
    heldout_poses = [pose for pose in all_pose_ids if pose not in training_poses]
    if unknown or len(training_poses) < 3 or len(heldout_poses) < 1:
        raise ValueError(f"Invalid split; unknown={unknown}, train={training_poses}, heldout={heldout_poses}.")
    training = [view for view in views if view["pose"] in training_poses]
    heldout = [view for view in views if view["pose"] in heldout_poses]
    accepted_camera = np.asarray(dataset["camera"]["cameraMatrix"], dtype=np.float64)
    accepted_distortion = np.asarray(dataset["camera"]["distortionOpenCV"], dtype=np.float64)
    marker_baseline = {
        "training": _holdout_errors(training, accepted_camera, accepted_distortion),
        "heldOut": _holdout_errors(heldout, accepted_camera, accepted_distortion),
    }
    calibration_views = [dict(view,
                              object=np.asarray(view["object"], dtype=np.float32),
                              image=np.asarray(view["image"], dtype=np.float32))
                         for view in training]
    fit_rms, fitted_camera, fitted_distortion, _ = fit_marker_camera(
        calibration_views, accepted_camera)
    refit_metrics = _holdout_errors(heldout, fitted_camera, fitted_distortion)
    report = {
        "schema": "matched-monitor-keypoint-baseline/v1",
        "dataset": str(Path(dataset_root).resolve()),
        "sourceCaptureSession": str(Path(views[0]["path"]).parents[1]) if views else None,
        "cameraImageSize": list(map(int, dataset["camera"]["imageSize"])),
        "sourcePoseIdsByDirectPose": {str(pose): int(pose)
                                       for pose in sorted({int(view["pose"]) for view in views})},
        "trainingPoses": training_poses, "heldOutPoses": heldout_poses,
        "trainingViews": len(training), "heldOutViews": len(heldout),
        "method": "OpenCV calibrateCamera; k3 fixed; camera fitted on training pose captures only; held-out pose estimated from alternating complete marker quads, scored on remaining quads",
        "acceptedKeypointBaseline": marker_baseline,
        "refittedKeypointModel": {
            "trainingCalibrationRmsPx": float(fit_rms),
            "cameraMatrix": fitted_camera.tolist(),
            "distortionOpenCV": fitted_distortion.reshape(-1).tolist(),
            "heldOut": refit_metrics,
        },
        "elapsedSeconds": time.perf_counter() - started,
    }
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--train-poses", type=int, nargs="+", default=list(range(1, 12)))
    args = parser.parse_args()
    try:
        report = evaluate(args.dataset, args.output, args.train_poses)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, cv2.error) as error:
        parser.error(str(error))
    print(json.dumps({
        "reportPath": str(args.output.resolve()),
        "acceptedKeypointHeldOut": report["acceptedKeypointBaseline"]["heldOut"],
        "refittedKeypointHeldOut": report["refittedKeypointModel"]["heldOut"],
        "refitTrainingRmsPx": report["refittedKeypointModel"]["trainingCalibrationRmsPx"],
        "elapsedSeconds": report["elapsedSeconds"],
    }))


if __name__ == "__main__":
    main()
