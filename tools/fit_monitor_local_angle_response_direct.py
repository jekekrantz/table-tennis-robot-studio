#!/usr/bin/env python3
"""Fit and pose-hold out local monitor angle response from direct captures.

This adapter reuses the saved multiscale targets and their exact stable frame
windows.  It bins known displayed luma values, then fits the existing shared
screen-shading, camera-shading, black-shift and local-angle model.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np

try:
    from .monitor_photometric_models import (_angle_holdout_summary,
                                             _fit_angle_and_shading_records)
    from .monitor_view_response import local_surface_view_angles
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:  # pragma: no cover
    from monitor_photometric_models import (_angle_holdout_summary,
                                             _fit_angle_and_shading_records)
    from monitor_view_response import local_surface_view_angles
    from synthetic_monitor_geometry import camera_to_display_map


def _read_stable_luma(path: Path, frame_window, frame_count: int):
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError(f"Could not open source video: {path}")
    try:
        first, end = map(int, frame_window)
        if first < 0 or end <= first:
            raise ValueError(f"Invalid half-open stable frame window: {frame_window}")
        indices = np.unique(np.linspace(first, end - 1,
                                        min(frame_count, end - first)).round().astype(int))
        samples = []
        for index in indices:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(index))
            ok, frame = capture.read()
            if ok:
                samples.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        if not samples:
            raise ValueError(f"No decodable frames in stable window {frame_window}: {path}")
        return np.median(np.stack(samples), axis=0).astype(np.float32), indices.tolist()
    finally:
        capture.release()


def _is_heldout_target_group(target_group, requested_group):
    if requested_group is None:
        return False
    if requested_group == "texture":
        return target_group.startswith("texture")
    return target_group == requested_group


def _pose_parameters(fit_report, pose):
    # Marker poses remain the reference for held-out views.  If a future run
    # jointly fits pose, use that result only for poses present in the solve.
    fitted = fit_report.get("fittedPoseParameters", {}).get(str(pose))
    initial = fit_report.get("initialPoseParameters", {}).get(str(pose))
    value = fitted or initial
    if value is None:
        raise ValueError(f"No marker-derived pose is saved for pose {pose}.")
    return (np.asarray(value["rotationVector"], dtype=np.float64),
            np.asarray(value["translationVector"], dtype=np.float64))


def _records_for_capture(capture, pose, video_root, target_size, camera, distortion,
                         display, rotation, translation, step, frame_count,
                         max_gradient_code_per_pixel=None):
    target_path = Path(capture["targetPath"])
    video_path = Path(capture["videoPath"])
    if not target_path.is_file():
        raise FileNotFoundError(f"Missing displayed target: {target_path}")
    if not video_path.is_file() and not video_path.is_absolute():
        video_path = video_root / video_path
    if not video_path.is_file():
        raise FileNotFoundError(f"Missing captured clip: {video_path}")
    target = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
    if target is None:
        raise ValueError(f"Could not decode displayed target: {target_path}")
    observed, frame_indices = _read_stable_luma(video_path, capture["frameWindow"], frame_count)
    if observed.shape != tuple(target_size[::-1]):
        raise ValueError(f"Captured image {observed.shape[::-1]} does not match {target_size}.")

    map_x, map_y, valid = camera_to_display_map(
        camera, distortion, rotation, translation, target_size,
        display["pixels"], display["physicalSizeMm"], display["radiusMm"])
    h, w = observed.shape
    yy, xx = np.mgrid[0:h:step, 0:w:step]
    use = valid[::step, ::step]
    sx = map_x[::step, ::step][use]
    sy = map_y[::step, ::step][use]
    cx, cy = xx[use], yy[use]
    if len(sx) < 500:
        raise ValueError("Fewer than 500 valid screen-to-camera samples.")

    angle_x, angle_y, angle_valid = local_surface_view_angles(
        sx, sy, rotation, translation, display["pixels"],
        display["physicalSizeMm"], display["radiusMm"])
    target_camera = cv2.remap(target, map_x, map_y, cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_CONSTANT, borderValue=16).astype(np.float32)
    target_gx = cv2.Sobel(target_camera, cv2.CV_32F, 1, 0, ksize=3, scale=1/8)
    target_gy = cv2.Sobel(target_camera, cv2.CV_32F, 0, 1, ksize=3, scale=1/8)
    target_gradient = np.hypot(target_gx, target_gy)
    sampled_observed = observed[::step, ::step][use]
    if not np.all(angle_valid):
        keep = np.asarray(angle_valid, dtype=bool)
        sx, sy, cx, cy = sx[keep], sy[keep], cx[keep], cy[keep]
        sampled_observed = sampled_observed[keep]
        angle_x, angle_y = angle_x[keep], angle_y[keep]
    # Discard mixed display pixels and target edges.  Quantized bins let the
    # response fit use texture patches in addition to the three uniform fields.
    quantized = np.minimum(255, ((target.astype(np.int16) + 8) // 16) * 16).astype(np.uint8)
    levels, counts = np.unique(quantized, return_counts=True)
    screen_bin_x = np.minimum(63, np.maximum(0,
        (sx / float(display["pixels"][0]) * 64).astype(np.int32)))
    screen_bin_y = np.minimum(35, np.maximum(0,
        (sy / float(display["pixels"][1]) * 36).astype(np.int32)))
    camera_bin_x = np.minimum(63, cx * 64 // w)
    camera_bin_y = np.minimum(35, cy * 36 // h)
    screen_bins = screen_bin_y * 64 + screen_bin_x
    camera_bins = camera_bin_y * 64 + camera_bin_x
    records = []
    target_name = str(capture.get("target", capture.get("id", "")))
    if not target_name.startswith("band-"):
        target_group = "boundary"
    elif target_name.endswith("texture-02"):
        target_group = "texture-02"
    else:
        target_group = "texture"
    for level, count in zip(levels.tolist(), counts.tolist()):
        if count < 5000:
            continue
        level_mask = (quantized == level).astype(np.uint8) * 255
        level_mask = cv2.erode(level_mask, np.ones((5, 5), np.uint8))
        sampled_mask = cv2.remap(level_mask, map_x, map_y, cv2.INTER_NEAREST,
                                 borderMode=cv2.BORDER_CONSTANT)[::step, ::step][use] > 0
        if max_gradient_code_per_pixel is not None:
            low_gradient = target_gradient[::step, ::step][use] <= max_gradient_code_per_pixel
            sampled_mask &= low_gradient
        if not np.all(angle_valid):
            sampled_mask = sampled_mask[angle_valid]
        if int(sampled_mask.sum()) < 50:
            continue
        records.append({
            "level": int(level),
            "y": sampled_observed[sampled_mask].astype(np.float32),
            "screenBin": screen_bins[sampled_mask],
            "cameraBin": camera_bins[sampled_mask],
            "pose": int(pose),
            "angleX": np.asarray(angle_x[sampled_mask], dtype=np.float32),
            "angleY": np.asarray(angle_y[sampled_mask], dtype=np.float32),
            "timestampNs": 0,
            "capture": f"{capture.get('id', capture.get('target', 'target'))}-code-{level}",
            "targetGroup": target_group,
            "sourceClipPath": str(video_path.resolve()),
            "sourceDatasetId": str(video_root.resolve()),
            "sampledFrameIndices": frame_indices,
        })
    return records


def fit(dataset_dir: Path, fit_path: Path, output_dir: Path, *, step=16,
        frame_count=3, capture_limit=0, capture_suffix=None, iterations=2,
        shading_iterations=70, heldout_target_group=None, max_band=None,
        max_gradient_code_per_pixel=None):
    total_start = time.monotonic()
    dataset_dir, fit_path, output_dir = map(Path, (dataset_dir, fit_path, output_dir))
    dataset = json.loads((dataset_dir / "dataset.json").read_text())
    fit_report = json.loads(fit_path.read_text())
    subset_calibration = Path(dataset["sourceCalibration"])
    subset = json.loads(subset_calibration.read_text())
    source_ids = subset.get("sourceDatasetIds") or []
    if not source_ids:
        raise ValueError("Subset calibration does not list its source capture session.")
    session_root = Path(source_ids[0]).resolve()
    source_report = json.loads((session_root / "calibration.json").read_text())
    mode = source_report["modes"][dataset.get("cameraMode", "720p240")]
    sequences = {int(row["pose"]): row for row in mode.get("directAlignmentCaptureSequences", [])}
    poses = sorted(int(row["id"]) for row in dataset["poses"])
    training = set(map(int, fit_report["trainingPoses"]))
    heldout = set(map(int, fit_report["heldOutPoses"]))
    if training & heldout or training | heldout != set(poses):
        raise ValueError("Fit train/held-out pose split must cover the prepared dataset exactly.")
    if heldout_target_group not in (None, "texture", "texture-02", "boundary"):
        raise ValueError("heldout_target_group must be None, 'texture', 'texture-02', or 'boundary'.")
    camera_parameters = np.asarray(fit_report["fittedCameraParameters"], dtype=np.float64)
    camera = np.asarray([[camera_parameters[0], 0., camera_parameters[2]],
                         [0., camera_parameters[1], camera_parameters[3]],
                         [0., 0., 1.]], dtype=np.float64)
    distortion = np.asarray(dataset["camera"]["distortionOpenCV"], dtype=np.float64)
    target_size = tuple(map(int, dataset["camera"]["imageSize"]))
    display = dataset["display"]
    records = []
    skipped = []
    pose_angles = []
    for pose in poses:
        if pose not in sequences:
            skipped.append({"pose": pose, "reason": "no direct-alignment capture sequence"})
            continue
        rotation, translation = _pose_parameters(fit_report, pose)
        captures = sequences[pose].get("captures", [])
        # Include every captured band and the explicit black, white, and RGB
        # boundary targets.  Ignore unrelated future capture procedures.
        selected = [capture for capture in captures if (
            str(capture.get("target", "")).startswith("band-") or
            capture.get("target") in ("boundary-black-field", "boundary-white-field",
                                       "boundary-rgb-perimeter"))]
        if max_band is not None:
            selected = [capture for capture in selected
                        if not str(capture.get("target", "")).startswith("band-") or
                        int(capture.get("band", 0)) <= int(max_band)]
        if capture_suffix:
            selected = [capture for capture in selected
                        if (str(capture.get("target", "")).startswith("band-") and
                            str(capture.get("target", "")).endswith(capture_suffix)) or
                           capture.get("target") in ("boundary-black-field", "boundary-white-field",
                                                      "boundary-rgb-perimeter")]
        if capture_limit:
            selected = selected[:capture_limit]
        before = len(records)
        for capture in selected:
            try:
                records.extend(_records_for_capture(
                    capture, pose, session_root, target_size, camera, distortion,
                    display, rotation, translation, step, frame_count,
                    max_gradient_code_per_pixel))
            except (ValueError, OSError, KeyError, cv2.error) as error:
                skipped.append({"pose": pose, "target": capture.get("target"),
                                "reason": str(error)})
        pose_angles.append({"pose": pose, "captures": len(selected),
                            "records": len(records) - before,
                            "fold": "training" if pose in training else "held-out"})
        print(f"Prepared angle samples for pose {pose}: {len(records)-before} code levels",
              flush=True)

    train_records = [record for record in records
                     if int(record["pose"]) in training and
                     not _is_heldout_target_group(record.get("targetGroup"),
                                                  heldout_target_group)]
    held_records = [record for record in records
                    if int(record["pose"]) in heldout or
                    (heldout_target_group and int(record["pose"]) in training and
                     _is_heldout_target_group(record.get("targetGroup"),
                                              heldout_target_group))]
    if not train_records or not held_records:
        raise ValueError("The direct-response split must leave nonempty training and evaluation records.")
    train_levels = sorted({int(record["level"]) for record in train_records})
    black_level = min(train_levels)
    if len([level for level in train_levels if level > black_level]) < 4:
        raise ValueError(f"Need a black anchor and at least four brighter training levels; found {train_levels}.")
    shading_black_level = black_level
    angle_fit_start = time.monotonic()
    angle, shading = _fit_angle_and_shading_records(
        train_records, iterations=iterations, iteration_limit=shading_iterations)
    baseline = _angle_holdout_summary(held_records, shading)
    corrected = _angle_holdout_summary(held_records, shading, angle)
    heldout_by_pose = []
    for pose in sorted({int(record["pose"]) for record in held_records}):
        pose_records = [record for record in held_records if int(record["pose"]) == pose]
        heldout_by_pose.append({
            "pose": pose,
            "evaluationSplit": ("within-pose target holdout" if pose in training
                                else "whole-pose holdout"),
            "baseline": _angle_holdout_summary(pose_records, shading),
            "localAngle": _angle_holdout_summary(pose_records, shading, angle),
        })
    heldout_groups = {}
    for split_name in ("within-pose target holdout", "whole-pose holdout"):
        rows = [item for item in heldout_by_pose if item["evaluationSplit"] == split_name]
        for model_name in ("baseline", "localAngle"):
            count = sum(item[model_name]["samples"] for item in rows)
            squared = sum(item[model_name]["rmsCode"] ** 2 * item[model_name]["samples"]
                          for item in rows if item[model_name]["rmsCode"] is not None)
            bias = sum(item[model_name]["biasCode"] * item[model_name]["samples"]
                       for item in rows if item[model_name]["biasCode"] is not None)
            heldout_groups.setdefault(split_name, {})[model_name] = {
                "samples": int(count),
                "rmsCode": float(np.sqrt(squared / count)) if count else None,
                "biasCode": float(bias / count) if count else None,
            }
    status = "estimated" if corrected["rmsCode"] < baseline["rmsCode"] else "provisional"
    angle.update({"status": status,
                  "model": "anchored-local-black-shift-and-contrast-gain-from-direct-captures",
                  "captureSource": "constrained-high-speed 1280x720 H.264 direct texture and boundary targets",
                  "trainingPoses": sorted(training), "heldOutPoses": sorted(heldout),
                  "heldOutTargetGroup": heldout_target_group,
                  "blackFieldInputLevel": shading_black_level,
                  "capturedLevels": train_levels,
                  "trainingSampleCount": int(sum(len(row["y"]) for row in train_records)),
                  "heldOutSampleCount": int(sum(len(row["y"]) for row in held_records)),
                  "sourceClipCount": len({row["sourceClipPath"] for row in records})})
    angle.pop("status", None)
    angle["status"] = status
    # Store only JSON-native scalar/list values.  The fit routine returns map
    # arrays as ndarrays, so put those in a compact sidecar.
    output_dir.mkdir(parents=True, exist_ok=True)
    sidecar_path = output_dir / "shading-maps.npz"
    np.savez_compressed(sidecar_path,
                        screenMap=np.asarray(shading["screenMap"], dtype=np.float32),
                        cameraMap=np.asarray(shading["cameraMap"], dtype=np.float32))
    shading_report = {key: value for key, value in shading.items()
                      if key not in ("screenMap", "cameraMap") and
                      isinstance(value, (str, int, float, bool, list, dict, type(None)))}
    shading_report["mapSidecar"] = {"path": sidecar_path.name,
                                    "arrays": {"screenMap": "screenMap", "cameraMap": "cameraMap"}}
    angle_report = dict(angle)
    report = {
        "schema": "monitor-local-angle-direct-validation/v1",
        "dataset": str(dataset_dir.resolve()), "fit": str(fit_path.resolve()),
        "sourceCaptureSession": str(session_root), "trainingPoses": sorted(training),
        "heldOutPoses": sorted(heldout), "levels": train_levels,
        "captureSuffixFilter": capture_suffix,
        "targetHoldoutGroup": heldout_target_group,
        "maximumTextureBand": int(max_band) if max_band is not None else None,
        "maximumTargetGradientCodePerPixel": (float(max_gradient_code_per_pixel)
                                                if max_gradient_code_per_pixel is not None else None),
        "splitUnit": ("within-pose target group" if heldout_target_group else "pose"),
        "captureCount": len({row["sourceClipPath"] for row in records}),
        "recordCount": len(records), "sampleCount": int(sum(len(row["y"]) for row in records)),
        "trainingSampleCount": int(sum(len(row["y"]) for row in train_records)),
        "heldOutSampleCount": int(sum(len(row["y"]) for row in held_records)),
        "baselineHeldOut": baseline, "localAngleHeldOut": corrected,
        "heldOutEvaluationBySplit": heldout_groups,
        "heldOutEvaluationByPose": heldout_by_pose,
        "relativeHeldOutRmsChange": (corrected["rmsCode"] / baseline["rmsCode"] - 1.)
                                     if baseline["rmsCode"] else None,
        "designConditionNumber": angle.get("designConditionNumber"),
        "fitDiagnostics": angle.get("fitDiagnostics"),
        "angleModel": angle_report, "shadingCalibration": shading_report,
        "poseCaptureSummary": pose_angles, "captureErrors": skipped,
        "optimizationSeconds": time.monotonic() - angle_fit_start,
        "elapsedSeconds": time.monotonic() - total_start,
        "limitations": ["Scalar-luma fit; channel-specific chromatic response is not yet estimated.",
                        "Geometry uses marker-derived poses; target-group holdouts share those poses.",
                        "The effective response includes display, camera ISP and H.264 behavior."]}
    (output_dir / "local-angle-response.json").write_text(json.dumps(angle_report, indent=2) + "\n")
    (output_dir / "shading-calibration.json").write_text(json.dumps(shading_report, indent=2) + "\n")
    (output_dir / "validation.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"output": str(output_dir.resolve()), "levels": train_levels,
                      "baselineHeldOutRmsCode": baseline["rmsCode"],
                      "localAngleHeldOutRmsCode": corrected["rmsCode"],
                      "status": status,
                      "elapsedSeconds": report["elapsedSeconds"]}, indent=2), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="Prepared monitor direct-alignment dataset")
    parser.add_argument("fit", type=Path, help="No-angle direct fit used for camera geometry")
    parser.add_argument("output", type=Path)
    parser.add_argument("--step", type=int, default=16)
    parser.add_argument("--frames", type=int, default=3,
                        help="Central stable frames to average from each tagged target window")
    parser.add_argument("--capture-limit", type=int, default=0,
                        help="Limit captures per pose (0 uses every texture and boundary target)")
    parser.add_argument("--capture-suffix", default=None,
                        help="Keep only targets ending in this string (for example texture-01)")
    parser.add_argument("--heldout-target-group", choices=("texture", "texture-02", "boundary"),
                        help="Hold out this capture group within each training pose. Useful when all poses are used for fitting.")
    parser.add_argument("--max-band", type=int,
                        help="Restrict texture captures to this highest spatial-frequency band; flat boundary fields remain included.")
    parser.add_argument("--max-gradient-code-per-pixel", type=float,
                        help="Mask target pixels whose remapped grayscale gradient magnitude exceeds this camera-space code/pixel threshold.")
    parser.add_argument("--iterations", type=int, default=2)
    parser.add_argument("--shading-iterations", type=int, default=70)
    args = parser.parse_args()
    if min(args.step, args.frames, args.iterations, args.shading_iterations) < 1:
        parser.error("step, frames, iterations and shading-iterations must be positive")
    if args.max_band is not None and args.max_band < 1:
        parser.error("max-band must be positive")
    if (args.max_gradient_code_per_pixel is not None and
            (not np.isfinite(args.max_gradient_code_per_pixel) or args.max_gradient_code_per_pixel <= 0)):
        parser.error("max-gradient-code-per-pixel must be positive and finite")
    fit(args.dataset, args.fit, args.output, step=args.step, frame_count=args.frames,
        capture_limit=args.capture_limit, capture_suffix=args.capture_suffix,
        iterations=args.iterations,
        shading_iterations=args.shading_iterations,
        heldout_target_group=args.heldout_target_group,
        max_band=args.max_band,
        max_gradient_code_per_pixel=args.max_gradient_code_per_pixel)


if __name__ == "__main__":
    main()
