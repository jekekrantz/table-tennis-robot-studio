#!/usr/bin/env python3
"""Bootstrap marker-corner uncertainty on a matched monitor-camera pose split."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np

try:
    from .evaluate_matched_monitor_keypoint_baseline import load_matched_views
    from .monitor_camera_calibration import fit as fit_marker_camera
except ImportError:
    from evaluate_matched_monitor_keypoint_baseline import load_matched_views
    from monitor_camera_calibration import fit as fit_marker_camera


def _sample_markers(view, rng):
    objects = np.asarray(view["object"], dtype=np.float32).reshape(-1, 4, 3)
    images = np.asarray(view["image"], dtype=np.float32).reshape(-1, 4, 2)
    selection = rng.integers(0, len(objects), size=len(objects))
    return dict(view, object=objects[selection].reshape(-1, 3),
                image=images[selection].reshape(-1, 2))


def _fit_pose(view, camera, distortion, rng=None):
    object_points = np.asarray(view["object"], dtype=np.float64)
    image_points = np.asarray(view["image"], dtype=np.float64)
    if rng is not None:
        object_markers = object_points.reshape(-1, 4, 3)
        image_markers = image_points.reshape(-1, 4, 2)
        select = rng.integers(0, len(object_markers), size=len(object_markers))
        object_points = object_markers[select].reshape(-1, 3)
        image_points = image_markers[select].reshape(-1, 2)
    ok, rotation, translation = cv2.solvePnP(
        object_points, image_points, camera, distortion, flags=cv2.SOLVEPNP_SQPNP)
    if not ok:
        raise ValueError(f"PnP failed for source capture {view['capture']}.")
    try:
        rotation, translation = cv2.solvePnPRefineLM(
            object_points, image_points, camera, distortion, rotation, translation)
    except cv2.error:
        pass
    return rotation.reshape(3), translation.reshape(3)


def _rotation_difference(rotation, reference):
    matrix, _ = cv2.Rodrigues(np.asarray(rotation, dtype=np.float64))
    reference_matrix, _ = cv2.Rodrigues(np.asarray(reference, dtype=np.float64))
    local, _ = cv2.Rodrigues(matrix @ reference_matrix.T)
    return local.reshape(3)


def _robust_sigma(samples):
    values = np.asarray(samples, dtype=np.float64)
    median = np.median(values, axis=0)
    mad = np.median(np.abs(values - median), axis=0)
    return (1.4826 * mad).tolist()


def estimate(dataset_root, output_path, training_poses, replicates=100, seed=20261204,
             progress=None):
    if isinstance(replicates, bool) or int(replicates) != replicates or replicates < 20:
        raise ValueError("Use at least 20 integer bootstrap replicates.")
    started = time.perf_counter()
    dataset, views = load_matched_views(dataset_root)
    all_pose_ids = sorted({int(view["pose"]) for view in views})
    training_poses = sorted(set(map(int, training_poses)))
    unknown = sorted(set(training_poses) - set(all_pose_ids))
    if unknown or len(training_poses) < 3:
        raise ValueError(f"Invalid training pose split; unknown pose IDs: {unknown}.")
    training_views = [view for view in views if int(view["pose"]) in training_poses]
    rng = np.random.default_rng(seed)
    accepted_camera = np.asarray(dataset["camera"]["cameraMatrix"], dtype=np.float64)
    accepted_distortion = np.asarray(dataset["camera"]["distortionOpenCV"], dtype=np.float64)
    refit_path = Path(output_path).with_name("keypoint-baseline-matched-split.json")
    if refit_path.is_file():
        refit = json.loads(refit_path.read_text())
        reference_camera = np.asarray(
            refit["refittedKeypointModel"]["cameraMatrix"], dtype=np.float64)
    else:
        reference_camera = accepted_camera

    camera_samples = []
    calibration_rms = []
    failures = []
    for replicate in range(int(replicates)):
        sampled_views = [_sample_markers(view, rng) for view in training_views]
        try:
            rms, camera, distortion, _ = fit_marker_camera(sampled_views, reference_camera)
            camera_samples.append(np.r_[camera[0, 0], camera[1, 1],
                                        camera[0, 2], camera[1, 2],
                                        np.asarray(distortion).reshape(-1)])
            calibration_rms.append(float(rms))
        except (cv2.error, ValueError, FloatingPointError) as error:
            failures.append({"replicate": replicate, "reason": str(error)})
        if progress and ((replicate + 1) % 10 == 0 or replicate + 1 == replicates):
            progress(replicate + 1, int(replicates), len(failures),
                     time.perf_counter() - started)
    if len(camera_samples) < max(20, int(replicates) // 2):
        raise ValueError(f"Only {len(camera_samples)} of {replicates} camera bootstraps converged.")
    camera_samples = np.asarray(camera_samples, dtype=np.float64)
    camera_robust_sigma = np.asarray(_robust_sigma(camera_samples), dtype=np.float64)
    camera_std = np.std(camera_samples, axis=0, ddof=1)
    parameter_names = ["fx", "fy", "cx", "cy", "k1", "k2", "p1", "p2", "k3"]
    camera_parameter_samples = {
        name: camera_samples[:, index].tolist()
        for index, name in enumerate(parameter_names[:camera_samples.shape[1]])
    }

    poses_by_id = {int(row["id"]): row for row in dataset["poses"]}
    pose_rows = []
    training_pose_sigma = []
    views_by_pose = {pose: [view for view in views if int(view["pose"]) == pose]
                     for pose in all_pose_ids}
    for pose in all_pose_ids:
        pose_views = sorted(views_by_pose[pose], key=lambda view: int(view["capture"]))
        pose_row = poses_by_id[pose]
        center_rotation = np.asarray(pose_row["initialRotationVector"], dtype=np.float64)
        center_translation = np.asarray(pose_row["initialTranslationVector"], dtype=np.float64)
        bootstrap_deltas = []
        first_view = pose_views[0]
        pose_rng = np.random.default_rng(seed + 100_003 * pose)
        for _ in range(int(replicates)):
            rotation, translation = _fit_pose(
                first_view, accepted_camera, accepted_distortion, pose_rng)
            bootstrap_deltas.append(np.r_[
                _rotation_difference(rotation, center_rotation),
                translation - center_translation])
        bootstrap_deltas = np.asarray(bootstrap_deltas, dtype=np.float64)
        marker_sigma = np.asarray(_robust_sigma(bootstrap_deltas), dtype=np.float64)

        capture_deltas = []
        for view in pose_views:
            rotation, translation = _fit_pose(view, accepted_camera, accepted_distortion)
            capture_deltas.append(np.r_[
                _rotation_difference(rotation, center_rotation),
                translation - center_translation])
        capture_deltas = np.asarray(capture_deltas, dtype=np.float64)
        repeat_sigma = (np.std(capture_deltas, axis=0, ddof=1)
                        if len(capture_deltas) > 1 else np.zeros(6, dtype=np.float64))
        combined_sigma = np.sqrt(marker_sigma ** 2 + repeat_sigma ** 2)
        pose_rows.append({
            "pose": pose,
            "sourcePoseId": int(pose_row["sourcePoseId"]),
            "training": pose in training_poses,
            "markerBootstrapSigma": marker_sigma.tolist(),
            "repeatViewDispersionSigma": repeat_sigma.tolist(),
            "combinedSigma": combined_sigma.tolist(),
            "repeatCaptureCount": len(pose_views),
            "repeatViewOffsetsFromSavedPose": capture_deltas.tolist(),
        })
        if pose in training_poses:
            training_pose_sigma.append(combined_sigma)

    training_pose_sigma = np.asarray(training_pose_sigma, dtype=np.float64)
    recommended_pose_sigma = np.quantile(training_pose_sigma, 0.75, axis=0)
    report = {
        "schema": "matched-monitor-calibration-uncertainty/v1",
        "dataset": str(Path(dataset_root).resolve()),
        "sourceCaptureSession": dataset.get("sourceCaptureSession"),
        "cameraImageSize": list(map(int, dataset["camera"]["imageSize"])),
        "trainingPoses": training_poses,
        "heldOutPoses": [pose for pose in all_pose_ids if pose not in training_poses],
        "bootstrap": {"seed": int(seed), "requestedReplicates": int(replicates),
                      "successfulReplicates": int(camera_samples.shape[0]),
                      "failedReplicates": failures,
                      "groupUnit": "four corners per ArUco marker, resampled within each training capture",
                      "cameraModel": "OpenCV calibrateCamera; k3 fixed; training captures only",
                      "calibrationRmsPxMedian": float(np.median(calibration_rms)),
                      "calibrationRmsPxP95": float(np.quantile(calibration_rms, .95))},
        "cameraParameterNames": parameter_names[:camera_samples.shape[1]],
        "cameraParameterBootstrapMedian": np.median(camera_samples, axis=0).tolist(),
        "cameraParameterBootstrapStd": camera_std.tolist(),
        "cameraParameterBootstrapRobustSigma": camera_robust_sigma.tolist(),
        "cameraParameterSamples": camera_parameter_samples,
        "poseUncertainty": {
            "rotationVectorUnits": "radians", "translationUnits": "millimeters",
            "perPose": pose_rows,
            "recommendedGlobalPosePriorSigmaP75": recommended_pose_sigma.tolist(),
            "recommendationMethod": "75th percentile across training poses of quadrature-combined marker bootstrap and repeated-view dispersion per axis",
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
    parser.add_argument("--replicates", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261204)
    args = parser.parse_args()

    def report_progress(current, total, failures, elapsed):
        print(json.dumps({"bootstrapReplicate": current, "replicatesTotal": total,
                          "failedFits": failures, "elapsedSeconds": elapsed}), flush=True)

    try:
        report = estimate(args.dataset, args.output, args.train_poses,
                          args.replicates, args.seed, report_progress)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, cv2.error) as error:
        parser.error(str(error))
    print(json.dumps({"reportPath": str(args.output.resolve()),
                      "intrinsicsRobustSigma": report["cameraParameterBootstrapRobustSigma"][:4],
                      "recommendedPosePriorSigma":
                          report["poseUncertainty"]["recommendedGlobalPosePriorSigmaP75"],
                      "bootstrapFits": report["bootstrap"]["successfulReplicates"],
                      "elapsedSeconds": report["elapsedSeconds"]}))


if __name__ == "__main__":
    main()
