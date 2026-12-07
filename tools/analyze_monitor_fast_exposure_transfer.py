#!/usr/bin/env python3
"""Measure same-pose gray-field transfer for matched exposure/ISO pairs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np

try:
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:  # pragma: no cover
    from synthetic_monitor_geometry import camera_to_display_map


def _read_frame(path, window):
    start, end = map(int, window)
    index = (start + end - 1) // 2
    video = cv2.VideoCapture(str(path))
    if not video.isOpened():
        raise ValueError(f"Could not open video {path}.")
    try:
        video.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, bgr = video.read()
    finally:
        video.release()
    if not ok or bgr is None:
        raise ValueError(f"Could not decode frame {index} from {path}.")
    return bgr, index


def analyze(dataset_path: Path, calibration_path: Path, output_prefix: Path, *,
            train_pair=(4_000_000, 1_000), heldout_pair=(2_000_000, 2_000),
            poses=None):
    started = time.monotonic()
    dataset_path, calibration_path, output_prefix = map(
        lambda value: Path(value).resolve(), (dataset_path, calibration_path, output_prefix))
    dataset = json.loads((dataset_path / "dataset.json").read_text())
    calibration = json.loads(calibration_path.read_text())
    mode = calibration["modes"][dataset.get("cameraMode", "720p240")]
    session_root = Path((mode.get("sourceDatasetIds") or calibration.get("sourceDatasetIds"))[0])
    sequences = {int(row["pose"]): row for row in mode["fastExposureCaptureSequences"]}
    pose_rows = {int(row["id"]): row for row in dataset["poses"]}
    selected_poses = sorted(set(map(int, poses if poses is not None else
                                    dataset.get("exposureHoldoutCapturePreparation", {})
                                    .get("selectedTrainingPoses", []))))
    if not selected_poses:
        selected_poses = sorted(pose_rows)
    camera = np.asarray(dataset["camera"]["cameraMatrix"], dtype=np.float64)
    distortion = np.asarray(dataset["camera"]["distortionOpenCV"], dtype=np.float64)
    image_size = tuple(map(int, dataset["camera"]["imageSize"]))
    display = dataset["display"]
    display_pixels = tuple(map(int, display["pixels"]))
    display_mm = tuple(map(float, display["physicalSizeMm"]))
    radius_mm = float(display["radiusMm"])
    rows = []
    failures = []
    diagnostic = None
    largest_pair_rms = -1.0

    for pose in selected_poses:
        if pose not in pose_rows or pose not in sequences:
            failures.append({"pose": pose, "reason": "pose metadata or fast-exposure sequence missing"})
            continue
        sequence = sequences[pose]
        captures_by_pair = {}
        for capture in sequence.get("captures", []):
            settings = capture.get("appliedSettings") or {}
            pair = (int(settings.get("exposureTimeNs") or 0), int(settings.get("iso") or 0))
            if pair in (tuple(train_pair), tuple(heldout_pair)):
                captures_by_pair[pair] = capture
        if tuple(train_pair) not in captures_by_pair or tuple(heldout_pair) not in captures_by_pair:
            failures.append({"pose": pose, "reason": "one matched exposure capture missing"})
            continue

        pose_row = pose_rows[pose]
        rvec = np.asarray(pose_row["referenceRotationVector"], dtype=np.float64)
        tvec = np.asarray(pose_row["referenceTranslationVector"], dtype=np.float64)
        map_x, map_y, valid = camera_to_display_map(
            camera, distortion, rvec, tvec, image_size,
            display_pixels, display_mm, radius_mm)
        center = ((map_x >= .35 * display_pixels[0]) & (map_x <= .65 * display_pixels[0]) &
                  (map_y >= .35 * display_pixels[1]) & (map_y <= .65 * display_pixels[1]))
        mask = valid & center
        pair_stats = {}
        frames = {}
        expected_by_label = {}
        for label, pair in (("training", tuple(train_pair)), ("heldOut", tuple(heldout_pair))):
            capture = captures_by_pair[pair]
            target_path = Path(capture["targetPath"]).resolve()
            target = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
            if target is None:
                raise ValueError(f"Could not read target {target_path}.")
            expected = cv2.remap(target, map_x.astype(np.float32), map_y.astype(np.float32),
                                 cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT,
                                 borderValue=0)
            expected_by_label[label] = expected
            gray_mask = mask & (expected == 128)
            bgr, frame_index = _read_frame(capture["videoPath"], capture["frameWindow"])
            if tuple(bgr.shape[1::-1]) != image_size:
                raise ValueError(f"Unexpected frame size in {capture['videoPath']}.")
            frames[label] = bgr
            pixels = bgr[gray_mask].astype(np.float64)
            if len(pixels) < 100:
                failures.append({"pose": pose, "reason": f"only {len(pixels)} gray pixels in {label} ROI"})
                pair_stats[label] = None
                continue
            luma = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)[gray_mask].astype(np.float64)
            pair_stats[label] = {
                "exposureTimeNs": pair[0], "iso": pair[1],
                "frameIndex": frame_index, "sampleCount": int(len(pixels)),
                "targetCode": 128,
                "medianBGR": np.median(pixels, axis=0).tolist(),
                "meanBGR": np.mean(pixels, axis=0).tolist(),
                "lumaMedian": float(np.median(luma)),
                "lumaMean": float(np.mean(luma)),
                "lumaP10P90": [float(np.quantile(luma, .1)),
                               float(np.quantile(luma, .9))],
                "aeLock": capture["appliedSettings"].get("aeLock"),
                "awbLock": capture["appliedSettings"].get("awbLock"),
                "colorCorrectionGains": capture["appliedSettings"].get("colorCorrectionGains"),
            }
        common_gray_mask = (mask & (expected_by_label["training"] == 128) &
                            (expected_by_label["heldOut"] == 128))
        if int(common_gray_mask.sum()) < 100:
            failures.append({"pose": pose, "reason": "fewer than 100 common gray sensor pixels"})
            continue
        for label in ("training", "heldOut"):
            pixels = frames[label][common_gray_mask].astype(np.float64)
            luma = cv2.cvtColor(frames[label], cv2.COLOR_BGR2GRAY)[common_gray_mask].astype(np.float64)
            pair_stats[label].update({
                "sampleCount": int(len(pixels)),
                "medianBGR": np.median(pixels, axis=0).tolist(),
                "meanBGR": np.mean(pixels, axis=0).tolist(),
                "lumaMedian": float(np.median(luma)),
                "lumaMean": float(np.mean(luma)),
                "lumaP10P90": [float(np.quantile(luma, .1)),
                               float(np.quantile(luma, .9))],
            })
        levels = {}
        for code in (0, 128, 235, 255):
            code_mask = (mask & (expected_by_label["training"] == code) &
                         (expected_by_label["heldOut"] == code))
            code_mask = cv2.erode(code_mask.astype(np.uint8),
                                  np.ones((5, 5), np.uint8)) > 0
            sample_count = int(code_mask.sum())
            if sample_count < 100:
                levels[str(code)] = {"sampleCount": sample_count, "status": "insufficient"}
                continue
            luma_by_capture = {}
            for label in ("training", "heldOut"):
                bgr_values = frames[label][code_mask].astype(np.float64)
                luma_values = cv2.cvtColor(frames[label], cv2.COLOR_BGR2GRAY)[code_mask].astype(np.float64)
                luma_by_capture[label] = luma_values
                pair_stats[label].setdefault("levels", {})[str(code)] = {
                    "sampleCount": sample_count,
                    "medianBGR": np.median(bgr_values, axis=0).tolist(),
                    "lumaMedian": float(np.median(luma_values)),
                }
            levels[str(code)] = {
                "sampleCount": sample_count,
                "trainingLumaMedian": pair_stats["training"]["levels"][str(code)]["lumaMedian"],
                "heldOutLumaMedian": pair_stats["heldOut"]["levels"][str(code)]["lumaMedian"],
                "lumaDifferenceCodes": float(
                    pair_stats["heldOut"]["levels"][str(code)]["lumaMedian"] -
                    pair_stats["training"]["levels"][str(code)]["lumaMedian"]),
                "heldOutToTrainingMedianBGRRatio": (
                    np.asarray(pair_stats["heldOut"]["levels"][str(code)]["medianBGR"]) /
                    np.maximum(np.asarray(pair_stats["training"]["levels"][str(code)]["medianBGR"]), 1e-6)
                ).tolist(),
                "pixelDifferenceRmsCodes": float(np.sqrt(np.mean(np.square(
                    luma_by_capture["heldOut"] - luma_by_capture["training"])))),
            }
        train = frames["training"][common_gray_mask].astype(np.float64)
        held = frames["heldOut"][common_gray_mask].astype(np.float64)
        difference_luma = (
            cv2.cvtColor(frames["heldOut"], cv2.COLOR_BGR2GRAY)[common_gray_mask].astype(np.float64) -
            cv2.cvtColor(frames["training"], cv2.COLOR_BGR2GRAY)[common_gray_mask].astype(np.float64))
        med_train = np.asarray(pair_stats["training"]["medianBGR"])
        med_held = np.asarray(pair_stats["heldOut"]["medianBGR"])
        pair_rms = float(np.sqrt(np.mean(difference_luma ** 2)))
        rows.append({
            "pose": pose,
            "referenceMarkerRmsPx": pose_row.get("referenceMarkerRmsPx"),
            "grayRegionPixels": int(center.sum()),
            "targetGrayPixels": int(common_gray_mask.sum()),
            "training": pair_stats["training"],
            "heldOut": pair_stats["heldOut"],
            "heldOutToTrainingMedianBGRRatio": (med_held / np.maximum(med_train, 1e-6)).tolist(),
            "codeLevelTransfer": levels,
            "medianLumaDifferenceCodes": float(np.median(difference_luma)),
            "rmsLumaDifferenceCodes": pair_rms,
            "medianAbsolutePerPixelLumaDifferenceCodes": float(np.median(np.abs(difference_luma))),
        })
        if pair_rms > largest_pair_rms:
            largest_pair_rms = pair_rms
            diagnostic = {
                "pose": pose,
                "training": cv2.cvtColor(frames["training"], cv2.COLOR_BGR2GRAY),
                "heldOut": cv2.cvtColor(frames["heldOut"], cv2.COLOR_BGR2GRAY),
                "mask": common_gray_mask,
            }

    ratios = np.asarray([row["heldOutToTrainingMedianBGRRatio"] for row in rows], dtype=np.float64)
    luma_delta = np.asarray([row["heldOut"]["lumaMedian"] - row["training"]["lumaMedian"]
                             for row in rows], dtype=np.float64)
    level_summaries = {}
    for code in (0, 128, 235, 255):
        supported = [row["codeLevelTransfer"][str(code)] for row in rows
                     if row["codeLevelTransfer"][str(code)].get("status") != "insufficient"]
        deltas = np.asarray([row["lumaDifferenceCodes"] for row in supported], dtype=np.float64)
        level_ratios = np.asarray([row["heldOutToTrainingMedianBGRRatio"] for row in supported], dtype=np.float64)
        level_summaries[str(code)] = {
            "poseCount": len(supported),
            "medianLumaDifferenceCodes": float(np.median(deltas)) if len(deltas) else None,
            "p10P90LumaDifferenceCodes": ([float(np.quantile(deltas, .1)),
                                           float(np.quantile(deltas, .9))]
                                          if len(deltas) else None),
            "medianBGRRatio": np.median(level_ratios, axis=0).tolist() if len(level_ratios) else None,
        }
    report = {
        "schema": "monitor-fast-exposure-transfer-diagnostic/v1",
        "dataset": str(dataset_path), "sourceCalibration": str(calibration_path),
        "trainingExposureIso": {"exposureTimeNs": int(train_pair[0]), "iso": int(train_pair[1])},
        "heldOutExposureIso": {"exposureTimeNs": int(heldout_pair[0]), "iso": int(heldout_pair[1])},
        "matchedExposureProduct": int(train_pair[0]) * int(train_pair[1]) ==
                                  int(heldout_pair[0]) * int(heldout_pair[1]),
        "poseCount": len(rows), "perPose": rows, "captureErrors": failures,
        "highestResidualPose": (diagnostic["pose"] if diagnostic else None),
        "summary": {
            "medianOfPoseMedianBGRRatio": np.median(ratios, axis=0).tolist() if len(rows) else None,
            "p10P90PoseBGRRatio": ([np.quantile(ratios, .1, axis=0).tolist(),
                                    np.quantile(ratios, .9, axis=0).tolist()]
                                   if len(rows) else None),
            "medianPoseLumaDifferenceCodes": float(np.median(luma_delta)) if len(rows) else None,
            "p10P90PoseLumaDifferenceCodes": ([float(np.quantile(luma_delta, .1)),
                                               float(np.quantile(luma_delta, .9))]
                                              if len(rows) else None),
            "medianPosePixelDifferenceRmsCodes": float(np.median(
                [row["rmsLumaDifferenceCodes"] for row in rows])) if len(rows) else None,
            "byTargetCode": level_summaries,
        },
        "method": "Compare same sensor pixels in the projected center 30% of the curved monitor, restricted to pixels whose exact targets both show code 128.",
        "limitations": [
            "One center H.264 frame is sampled per exposure capture; this is not a temporal noise estimate.",
            "AE and AWB lock are read from the capture metadata and may remain unlocked.",
            "The comparison is limited to a neutral gray region and does not establish exposure transfer for saturated colors or clipped levels.",
            "Marker-derived poses and fitted intrinsics define the ROI; this is a same-pose response check, not independent geometry validation.",
        ],
        "elapsedSeconds": time.monotonic() - started,
    }
    output_prefix.parent.mkdir(parents=True, exist_ok=True)
    json_path = output_prefix.with_suffix(".json")
    png_path = output_prefix.with_suffix(".png")
    frame_png_path = output_prefix.with_name(output_prefix.name + "-paired-roi.png")
    json_path.write_text(json.dumps(report, indent=2) + "\n")
    _plot(report, png_path)
    if diagnostic is not None:
        _plot_frame_diagnostic(diagnostic, frame_png_path)
        report["pairedFrameDiagnostic"] = str(frame_png_path)
        json_path.write_text(json.dumps(report, indent=2) + "\n")
    return json_path, png_path, frame_png_path, report


def _plot(report, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = report["perPose"]
    poses = [row["pose"] for row in rows]
    ratio = np.asarray([row["heldOutToTrainingMedianBGRRatio"] for row in rows])
    delta = [row["medianLumaDifferenceCodes"] for row in rows]
    fig, axes = plt.subplots(1, 3, figsize=(14, 4))
    for index, (channel, color) in enumerate((("B", "#2563eb"), ("G", "#16a34a"), ("R", "#dc2626"))):
        axes[0].plot(poses, ratio[:, index], "o-", label=channel, color=color)
    axes[0].axhline(1, color="#555", lw=1)
    axes[0].set(xlabel="Pose", ylabel="Held-out / training median", title="Gray-field channel transfer")
    axes[0].legend(frameon=False)
    axes[1].bar(poses, delta, color=["#0f766e" if value >= 0 else "#ea580c" for value in delta])
    axes[1].axhline(0, color="#555", lw=1)
    axes[1].set(xlabel="Pose", ylabel="Luma median difference (codes)", title="Same-pose gray shift")
    code_x, code_y = [], []
    code_low, code_high = [], []
    for code in (0, 128, 235, 255):
        summary = report["summary"]["byTargetCode"][str(code)]
        if summary["medianLumaDifferenceCodes"] is None:
            continue
        code_x.append(code)
        code_y.append(summary["medianLumaDifferenceCodes"])
        code_low.append(summary["p10P90LumaDifferenceCodes"][0])
        code_high.append(summary["p10P90LumaDifferenceCodes"][1])
    if code_x:
        axes[2].errorbar(code_x, code_y,
                         yerr=[np.asarray(code_y)-np.asarray(code_low),
                               np.asarray(code_high)-np.asarray(code_y)],
                         fmt="o-", color="#7c3aed", capsize=3)
    axes[2].axhline(0, color="#555", lw=1)
    axes[2].set(xlabel="Displayed target code", ylabel="Held-out − training luma (codes)",
                title="Transfer by gray level")
    for axis in axes:
        axis.grid(axis="y", alpha=.22)
    train = report["trainingExposureIso"]
    heldout = report["heldOutExposureIso"]
    fig.suptitle(f"Recorded {train['exposureTimeNs']/1e6:g} ms / ISO {train['iso']} → "
                 f"{heldout['exposureTimeNs']/1e6:g} ms / ISO {heldout['iso']}")
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def _plot_frame_diagnostic(diagnostic, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    mask = diagnostic["mask"]
    ys, xs = np.where(mask)
    pad = 8
    x0, x1 = max(0, xs.min() - pad), min(mask.shape[1], xs.max() + pad + 1)
    y0, y1 = max(0, ys.min() - pad), min(mask.shape[0], ys.max() + pad + 1)
    cropped_mask = mask[y0:y1, x0:x1]
    first = diagnostic["training"][y0:y1, x0:x1].astype(np.float32)
    second = diagnostic["heldOut"][y0:y1, x0:x1].astype(np.float32)
    difference = second - first
    masked_first = np.ma.masked_where(~cropped_mask, first)
    masked_second = np.ma.masked_where(~cropped_mask, second)
    masked_difference = np.ma.masked_where(~cropped_mask, difference)
    fig, axes = plt.subplots(1, 3, figsize=(12, 4))
    axes[0].imshow(masked_first, cmap="gray", vmin=0, vmax=255)
    axes[1].imshow(masked_second, cmap="gray", vmin=0, vmax=255)
    axes[2].imshow(masked_difference, cmap="RdBu_r", vmin=-64, vmax=64)
    titles = ["4 ms / ISO 1000", "2 ms / ISO 2000", "Held-out − training"]
    for axis, title in zip(axes, titles):
        axis.set_title(title)
        axis.axis("off")
    fig.suptitle(f"Central gray ROI, largest paired residual: pose {diagnostic['pose']}")
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("calibration", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--poses", type=int, nargs="+")
    parser.add_argument("--training-exposure-ns", type=int, default=4_000_000)
    parser.add_argument("--training-iso", type=int, default=1_000)
    parser.add_argument("--heldout-exposure-ns", type=int, default=2_000_000)
    parser.add_argument("--heldout-iso", type=int, default=2_000)
    args = parser.parse_args()
    json_path, png_path, frame_png_path, report = analyze(
        args.dataset, args.calibration, args.output,
        train_pair=(args.training_exposure_ns, args.training_iso),
        heldout_pair=(args.heldout_exposure_ns, args.heldout_iso), poses=args.poses)
    print(json.dumps({"report": str(json_path), "plot": str(png_path),
                      "pairedFrameDiagnostic": str(frame_png_path),
                      "summary": report["summary"], "poseCount": report["poseCount"],
                      "captureErrors": report["captureErrors"]}, indent=2))


if __name__ == "__main__":
    main()
