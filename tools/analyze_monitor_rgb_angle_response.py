#!/usr/bin/env python3
"""Measure channel-dependent color shifts in captured curved-monitor RGB targets."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np

try:
    from .fit_synthetic_monitor_alignment import camera_matrix
    from .monitor_view_response import local_surface_view_angles
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:  # pragma: no cover
    from fit_synthetic_monitor_alignment import camera_matrix
    from monitor_view_response import local_surface_view_angles
    from synthetic_monitor_geometry import camera_to_display_map


ANGLE_EDGES_DEG = (0, 10, 20, 30, 40, 50, 60, 75, 90.01)
RGB_PATCHES_BGR = {
    "gray128": (128, 128, 128),
    "red": (24, 24, 240),
    "green": (24, 240, 24),
    "blue": (240, 24, 24),
}


def _read_median_frames(path: Path, frame_window, frame_count: int):
    first, end = map(int, frame_window)
    if first < 0 or end <= first:
        raise ValueError(f"Invalid half-open frame window {frame_window}.")
    indices = np.unique(np.linspace(first, end - 1, min(frame_count, end-first))
                        .round().astype(int))
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError(f"Could not open RGB capture clip: {path}")
    frames = []
    try:
        for index in indices:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(index))
            ok, frame = capture.read()
            if ok:
                frames.append(frame)
    finally:
        capture.release()
    if not frames:
        raise ValueError(f"No decodable frames in {path} at {frame_window}.")
    return np.median(np.stack(frames, axis=0), axis=0).astype(np.float32), indices.tolist()


def _combined_view_angle_degrees(angle_x, angle_y):
    # Recover the total off-normal angle from the two signed tangent-plane
    # components returned by local_surface_view_angles.
    tx = np.tan(np.asarray(angle_x, dtype=np.float64))
    ty = np.tan(np.asarray(angle_y, dtype=np.float64)) * np.sqrt(1.0 + tx*tx)
    return np.degrees(np.arctan(np.hypot(tx, ty)))


def _target_masks(target):
    masks = {}
    for label, color in RGB_PATCHES_BGR.items():
        matches = np.all(target == np.asarray(color, dtype=np.uint8), axis=2)
        # Ignore codec-mixed target edges after the camera-to-display remap.
        masks[label] = cv2.erode(matches.astype(np.uint8),
                                 np.ones((13, 13), np.uint8)) > 0
    return masks


def _pose_parameters(fit_report, pose, pose_row):
    fitted = fit_report.get("fittedPoseParameters", {}).get(str(pose))
    initial = fit_report.get("initialPoseParameters", {}).get(str(pose))
    value = fitted or initial
    if value is not None:
        return (np.asarray(value["rotationVector"], dtype=np.float64),
                np.asarray(value["translationVector"], dtype=np.float64))
    return (np.asarray(pose_row["initialRotationVector"], dtype=np.float64),
            np.asarray(pose_row["initialTranslationVector"], dtype=np.float64))


def _fit_heldout_chromatic_ratios(per_pose, fit_report):
    """Fit low-order gray-field channel ratios, with entire poses held out."""
    training = set(map(int, fit_report.get("trainingPoses", [])))
    heldout = set(map(int, fit_report.get("heldOutPoses", [])))
    if not training or not heldout or training & heldout:
        return {"status": "unavailable", "reason": "The direct fit has no complete pose split."}
    points = {"blueGreen": [], "redGreen": []}
    center_angle_deg = 5.0
    for pose_item in per_pose:
        rows = pose_item["patches"]["gray128"]
        center = next((row for row in rows
                       if row["angleRangeDeg"][0] == 0 and row["medianBGR"] is not None), None)
        if center is None or center["medianBlueGreen"] is None or center["medianRedGreen"] is None:
            continue
        for row in rows:
            low, high = row["angleRangeDeg"]
            if low == 0 or row["medianBlueGreen"] is None or row["medianRedGreen"] is None:
                continue
            angle = 0.5 * (low + high)
            sample = {"pose": pose_item["pose"], "angleDeg": angle,
                      "deltaAngleDeg": angle-center_angle_deg,
                      "sampleCount": row["sampleCount"],
                      "blueGreen": row["medianBlueGreen"] / center["medianBlueGreen"],
                      "redGreen": row["medianRedGreen"] / center["medianRedGreen"]}
            for name in points:
                points[name].append(sample)

    design = lambda values: np.asarray([[row["deltaAngleDeg"],
                                         row["deltaAngleDeg"]**2]
                                        for row in values], dtype=np.float64)
    result = {"status": "estimated", "trainingPoses": sorted(training),
              "heldOutPoses": sorted(heldout), "normalizationAngleDeg": center_angle_deg,
              "model": "relative channel ratio = 1 + c1 * deltaAngleDeg + c2 * deltaAngleDeg^2",
              "channels": {}}
    for name in points:
        samples = points[name]
        train = [row for row in samples if row["pose"] in training]
        test = [row for row in samples if row["pose"] in heldout]
        if len(train) < 6 or not test:
            result["channels"][name] = {"status": "unavailable",
                                        "trainingSamples": len(train),
                                        "heldOutSamples": len(test)}
            result["status"] = "provisional"
            continue
        x_train = design(train)
        y_train = np.asarray([row[name]-1.0 for row in train], dtype=np.float64)
        coefficients, *_ = np.linalg.lstsq(x_train, y_train, rcond=None)
        x_test = design(test)
        y_test = np.asarray([row[name] for row in test], dtype=np.float64)
        predicted = 1.0 + x_test @ coefficients
        constant_rms = float(np.sqrt(np.mean(np.square(y_test-1.0))))
        fitted_rms = float(np.sqrt(np.mean(np.square(y_test-predicted))))
        result["channels"][name] = {
            "trainingSamples": len(train), "heldOutSamples": len(test),
            "heldOutPoseCount": len({row["pose"] for row in test}),
            "coefficientsPerDegree": coefficients.tolist(),
            "constantHeldOutRmsRatio": constant_rms,
            "angleFitHeldOutRmsRatio": fitted_rms,
            "relativeChange": fitted_rms/constant_rms-1.0 if constant_rms else None,
            "heldOutMedianAbsoluteErrorConstant": float(np.median(np.abs(y_test-1.0))),
            "heldOutMedianAbsoluteErrorAngleFit": float(np.median(np.abs(y_test-predicted))),
            "samplesByPose": {str(pose): sum(row["pose"] == pose for row in test)
                              for pose in sorted({row["pose"] for row in test})}}
    return result


def analyze(dataset_dir: Path, fit_path: Path, output_prefix: Path, *,
            frame_count=3, sample_stride=2, minimum_pixels=1000):
    started = time.monotonic()
    dataset_dir, fit_path = dataset_dir.resolve(), fit_path.resolve()
    dataset = json.loads((dataset_dir / "dataset.json").read_text())
    fit_report = json.loads(fit_path.read_text())
    subset = json.loads(Path(dataset["sourceCalibration"]).read_text())
    source_ids = subset.get("sourceDatasetIds") or []
    if not source_ids:
        raise ValueError("Source calibration does not list its source capture session.")
    session_root = Path(source_ids[0]).resolve()
    calibration = json.loads((session_root / "calibration.json").read_text())
    mode = calibration["modes"][dataset.get("cameraMode", "720p240")]
    sequences = {int(row["pose"]): row
                 for row in mode.get("directAlignmentCaptureSequences", [])}
    camera_parameters = np.asarray(fit_report["fittedCameraParameters"], dtype=np.float64)
    camera = camera_matrix(camera_parameters)
    distortion = np.asarray(dataset["camera"]["distortionOpenCV"], dtype=np.float64)
    camera_size = tuple(map(int, dataset["camera"]["imageSize"]))
    display = dataset["display"]
    target_palette = {name: np.asarray(value, dtype=np.float64)
                      for name, value in RGB_PATCHES_BGR.items()}
    poses = {int(row["id"]): row for row in dataset["poses"]}
    per_pose = []
    capture_errors = []

    for pose in sorted(poses):
        sequence = sequences.get(pose)
        if sequence is None:
            capture_errors.append({"pose": pose, "reason": "missing direct-alignment sequence"})
            continue
        capture = next((item for item in sequence.get("captures", [])
                        if item.get("target") == "boundary-rgb-perimeter"), None)
        if capture is None:
            capture_errors.append({"pose": pose, "reason": "missing RGB perimeter target"})
            continue
        target_path = Path(capture["targetPath"])
        video_path = Path(capture["videoPath"])
        if not target_path.is_file() or not video_path.is_file():
            capture_errors.append({"pose": pose, "reason": "target or video file is missing"})
            continue
        target = cv2.imread(str(target_path), cv2.IMREAD_COLOR)
        if target is None:
            capture_errors.append({"pose": pose, "reason": "RGB target image could not be decoded"})
            continue
        rotation, translation = _pose_parameters(fit_report, pose, poses[pose])
        map_x, map_y, camera_valid = camera_to_display_map(
            camera, distortion, rotation, translation, camera_size,
            display["pixels"], display["physicalSizeMm"], display["radiusMm"])
        angle_x, angle_y, angle_valid = local_surface_view_angles(
            map_x, map_y, rotation, translation, display["pixels"],
            display["physicalSizeMm"], display["radiusMm"])
        view_angle = _combined_view_angle_degrees(angle_x, angle_y)
        observed, frame_indices = _read_median_frames(
            video_path, capture["frameWindow"], frame_count)
        if observed.shape[:2] != (camera_size[1], camera_size[0]):
            capture_errors.append({"pose": pose, "reason": "capture size does not match calibrated mode"})
            continue

        # Resample the pattern labels into camera space, then sample the
        # observed BGR frame at native camera pixels without warping it.
        masks = _target_masks(target)
        view = {}
        flat_angle = view_angle[::sample_stride, ::sample_stride]
        base_valid = (camera_valid & angle_valid)[::sample_stride, ::sample_stride]
        pixels = observed[::sample_stride, ::sample_stride]
        for name, screen_mask in masks.items():
            camera_mask = cv2.remap(screen_mask.astype(np.uint8), map_x, map_y,
                                    cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT,
                                    borderValue=0)[::sample_stride, ::sample_stride] > 0
            support = base_valid & camera_mask
            bins = []
            for low, high in zip(ANGLE_EDGES_DEG[:-1], ANGLE_EDGES_DEG[1:]):
                selected = support & (flat_angle >= low) & (flat_angle < high)
                count = int(selected.sum())
                if count < minimum_pixels:
                    bins.append({"angleRangeDeg": [low, high], "sampleCount": count,
                                 "medianBGR": None, "medianBlueGreen": None,
                                 "medianRedGreen": None})
                    continue
                med = np.median(pixels[selected], axis=0).astype(np.float64)
                b, g, r = med
                bins.append({"angleRangeDeg": [low, high], "sampleCount": count,
                             "medianBGR": med.tolist(),
                             "medianBlueGreen": float(b/g) if g > 1 else None,
                             "medianRedGreen": float(r/g) if g > 1 else None})
            view[name] = bins

        profile = capture.get("profile", {})
        per_pose.append({"pose": pose, "targetPath": str(target_path),
                         "videoPath": str(video_path), "frameWindow": capture["frameWindow"],
                         "sampledFrameIndices": frame_indices,
                         "awbMode": profile.get("awbMode"),
                         "awbLock": profile.get("awbLock"),
                         "colorCorrectionGains": profile.get("colorCorrectionGains"),
                         "patches": view})
        print(json.dumps({"pose": pose,
                          "grayPixels": sum(row["sampleCount"] for row in view["gray128"]),
                          "grayBins": sum(row["medianBGR"] is not None for row in view["gray128"]),
                          "sampledFrames": frame_indices}), flush=True)

    pose_lookup = {item["pose"]: item for item in per_pose}
    gray_center = {}
    for pose_item in per_pose:
        center = next((row for row in pose_item["patches"]["gray128"]
                       if row["angleRangeDeg"][0] == 0 and row["medianBGR"] is not None), None)
        if center is not None:
            gray_center[pose_item["pose"]] = center

    angle_summary = []
    for bin_index, (low, high) in enumerate(zip(ANGLE_EDGES_DEG[:-1], ANGLE_EDGES_DEG[1:])):
        paired = []
        for pose_item in per_pose:
            pose = pose_item["pose"]
            center = gray_center.get(pose)
            current = pose_item["patches"]["gray128"][bin_index]
            if center is None or current["medianBGR"] is None:
                continue
            b0, g0, r0 = center["medianBGR"]
            b1, g1, r1 = current["medianBGR"]
            paired.append({"pose": pose, "sampleCount": current["sampleCount"],
                           "relativeBGR": [b1/b0, g1/g0, r1/r0],
                           "relativeBlueGreen": (b1/g1)/(b0/g0),
                           "relativeRedGreen": (r1/g1)/(r0/g0)})
        if paired:
            values = np.asarray([item["relativeBGR"] for item in paired], dtype=np.float64)
            blue_green = np.asarray([item["relativeBlueGreen"] for item in paired])
            red_green = np.asarray([item["relativeRedGreen"] for item in paired])
            angle_summary.append({"angleRangeDeg": [low, high], "pairedPoseCount": len(paired),
                                  "medianRelativeBGR": np.median(values, axis=0).tolist(),
                                  "relativeBGRIqr": [np.quantile(values, .25, axis=0).tolist(),
                                                     np.quantile(values, .75, axis=0).tolist()],
                                  "medianBlueGreenRelative": float(np.median(blue_green)),
                                  "blueGreenIqr": [float(np.quantile(blue_green,.25)),
                                                   float(np.quantile(blue_green,.75))],
                                  "medianRedGreenRelative": float(np.median(red_green)),
                                  "redGreenIqr": [float(np.quantile(red_green,.25)),
                                                  float(np.quantile(red_green,.75))],
                                  "poses": paired})
        else:
            angle_summary.append({"angleRangeDeg": [low, high], "pairedPoseCount": 0,
                                  "medianRelativeBGR": None, "relativeBGRIqr": None,
                                  "medianBlueGreenRelative": None, "blueGreenIqr": None,
                                  "medianRedGreenRelative": None, "redGreenIqr": None,
                                  "poses": []})

    report = {"schema": "monitor-rgb-local-angle-response/v1",
              "dataset": str(dataset_dir), "fit": str(fit_path),
              "sourceCaptureSession": str(session_root),
              "poseCount": len(per_pose), "target": "boundary-rgb-perimeter",
              "rgbGrayReference": "128/128/128 interior region of the same captured color-coded perimeter target",
              "angleBinsDeg": list(ANGLE_EDGES_DEG), "patchColorsBGR": RGB_PATCHES_BGR,
              "perPose": per_pose, "grayAngleSummary": angle_summary,
              "heldOutChromaticRatioFit": _fit_heldout_chromatic_ratios(
                  per_pose, fit_report),
              "captureErrors": capture_errors,
              "elapsedSeconds": time.monotonic()-started,
              "limitations": [
                  "Per-pose gray normalization cancels global exposure and white-balance scale but not camera or screen spatial shading.",
                  "The diagnostic measures the H.264 and camera ISP output, not display-primary spectra or linear RAW response.",
                  "Color-coded patches are reported by angle but are not yet used to fit a cross-channel renderer model.",
                  "Camera poses come from marker-derived geometry; uncertainty in those rays affects angle bin assignment."]}
    output_prefix.parent.mkdir(parents=True, exist_ok=True)
    report_path = output_prefix.with_suffix(".json")
    report_path.write_text(json.dumps(report, indent=2)+"\n")
    return report_path, report


def plot_report(report, path: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    summary = report["grayAngleSummary"]
    mids = [np.mean(item["angleRangeDeg"]) for item in summary]
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    colors = [("B", 0, "#3b82f6"), ("G", 1, "#16a34a"), ("R", 2, "#ef4444")]
    for label, channel, color in colors:
        med = np.array([item["medianRelativeBGR"][channel]
                        if item["medianRelativeBGR"] is not None else np.nan
                        for item in summary])
        low = np.array([item["relativeBGRIqr"][0][channel]
                        if item["relativeBGRIqr"] is not None else np.nan
                        for item in summary])
        high = np.array([item["relativeBGRIqr"][1][channel]
                         if item["relativeBGRIqr"] is not None else np.nan
                         for item in summary])
        axes[0].plot(mids, med, "o-", label=label, color=color)
        axes[0].fill_between(mids, low, high, color=color, alpha=.12)
    axes[0].axhline(1, color="#555", lw=1)
    axes[0].set(xlabel="Local surface view angle (degrees)", ylabel="Gray channel median / same-pose 0–10° median", title="Per-channel gray response")
    axes[0].legend(frameon=False)
    for label, key, color in [("B/G", "medianBlueGreenRelative", "#2563eb"),
                              ("R/G", "medianRedGreenRelative", "#dc2626")]:
        med = np.array([item[key] if item[key] is not None else np.nan for item in summary])
        q = "blueGreenIqr" if label == "B/G" else "redGreenIqr"
        low = np.array([item[q][0] if item[q] is not None else np.nan for item in summary])
        high = np.array([item[q][1] if item[q] is not None else np.nan for item in summary])
        axes[1].plot(mids, med, "o-", label=label, color=color)
        axes[1].fill_between(mids, low, high, color=color, alpha=.12)
        fit_result = report.get("heldOutChromaticRatioFit", {}).get("channels", {}).get(
            "blueGreen" if label == "B/G" else "redGreen", {})
        coefficients = fit_result.get("coefficientsPerDegree")
        if coefficients is not None:
            angle_grid = np.linspace(5, 65, 121)
            delta = angle_grid - report["heldOutChromaticRatioFit"]["normalizationAngleDeg"]
            fitted = 1 + coefficients[0]*delta + coefficients[1]*delta**2
            axes[1].plot(angle_grid, fitted, "--", color=color, alpha=.8,
                         label=f"{label} train-pose fit")
    axes[1].axhline(1, color="#555", lw=1)
    axes[1].set(xlabel="Local surface view angle (degrees)", ylabel="Channel ratio / same-pose 0–10° ratio", title="Chromaticity change on gray field")
    axes[1].legend(frameon=False)
    for axis in axes:
        axis.grid(alpha=.22)
    fig.suptitle("Recorded RGB perimeter calibration captures")
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--output", type=Path, required=True,
                        help="Output path prefix; writes JSON and PNG side by side")
    parser.add_argument("--frames", type=int, default=3)
    parser.add_argument("--sample-stride", type=int, default=2)
    parser.add_argument("--minimum-pixels", type=int, default=1000)
    args = parser.parse_args()
    if min(args.frames, args.sample_stride, args.minimum_pixels) < 1:
        parser.error("frames, sample-stride and minimum-pixels must be positive")
    output_path, report = analyze(args.dataset, args.fit, args.output,
                                  frame_count=args.frames,
                                  sample_stride=args.sample_stride,
                                  minimum_pixels=args.minimum_pixels)
    plot_report(report, output_path.with_suffix(".png"))
    print(json.dumps({"report": str(output_path.resolve()),
                      "plot": str(output_path.with_suffix('.png').resolve()),
                      "poses": report["poseCount"],
                      "elapsedSeconds": report["elapsedSeconds"]}, indent=2))


if __name__ == "__main__":
    main()
