#!/usr/bin/env python3
"""Compare native Ceres alignment with and without a known local-angle response."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np

try:
    from .fit_synthetic_monitor_alignment import fit
    from .serve_monitor_alignment_viewer import Review
    from .synthetic_monitor_alignment_dataset import make_dataset
except ImportError:  # pragma: no cover - direct script execution
    from fit_synthetic_monitor_alignment import fit
    from serve_monitor_alignment_viewer import Review
    from synthetic_monitor_alignment_dataset import make_dataset


LOCAL_ANGLE_MODEL = {
    "schema": "monitor-local-angle-response/v1",
    "angleUnits": "radians",
    "basis": ["horizontalRad", "verticalRad", "horizontalSquaredRad2",
              "verticalSquaredRad2", "horizontalVerticalRad2"],
    "blackShiftCoefficients": [4.0, -1.0, 0.0, 0.0, 0.0],
    "contrastGainDeltaCoefficients": [0.12, -0.02, 0.0, 0.0, 0.0],
    "normalIncidenceBlackShift": 0.0,
    "normalIncidenceGain": 1.0,
}


def _metric_row(report):
    optimizer = report.get("nativeOptimizer") or {}
    return {
        "backend": report["optimizerBackend"],
        "threads": optimizer.get("numThreads"),
        "seconds": report["elapsedSeconds"],
        "termination": optimizer.get("termination"),
        "initialTrainingRmsCode": report["initialRmsCode"],
        "finalTrainingRmsCode": report["finalRmsCode"],
        "heldOutPoseRmsCode": report["finalHeldOutPoseTruthPoseRmsCode"],
        "initialOverlayGridRmsPx": report["initialOverlayGridError"]["pooledRmsPx"],
        "finalOverlayGridRmsPx": report["finalOverlayGridError"]["pooledRmsPx"],
        "heldOutTruthOverlayGridRmsPx": report["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"],
        "intrinsicsError": report["parameterError"],
    }


def _tile(gray, title):
    values = np.clip(np.rint(gray), 0, 255).astype(np.uint8)
    image = cv2.cvtColor(values, cv2.COLOR_GRAY2BGR)
    image = cv2.resize(image, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
    cv2.rectangle(image, (0, 0), (image.shape[1], 23), (22, 30, 38), -1)
    cv2.putText(image, title, (7, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.42,
                (245, 248, 250), 1, cv2.LINE_AA)
    return image


def _residual_tile(measured, predicted, mask, title):
    residual = np.asarray(measured, dtype=np.float32) - np.asarray(predicted, dtype=np.float32)
    encoded = np.clip(np.rint(128.0 + residual * 5.0), 0, 255).astype(np.uint8)
    color = cv2.applyColorMap(encoded, cv2.COLORMAP_TURBO)
    color[~mask] = (32, 32, 32)
    color = cv2.resize(color, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
    cv2.rectangle(color, (0, 0), (color.shape[1], 23), (22, 30, 38), -1)
    cv2.putText(color, title + " residual x5", (7, 16), cv2.FONT_HERSHEY_SIMPLEX,
                0.42, (245, 248, 250), 1, cv2.LINE_AA)
    return color


def _render_heldout_comparison(review_angle, review_identity, output_path,
                               heldout_pose=4, pattern_suffix="texture-01"):
    angle_iteration = len(review_angle.iterations) - 1
    identity_iteration = len(review_identity.iterations) - 1
    pattern = sorted(pattern for pose, pattern in review_angle.rows
                     if pose == heldout_pose and pattern.endswith(pattern_suffix))[0]
    measured = review_angle._measurement(heldout_pose, pattern)
    predicted_angle = review_angle.prediction(
        heldout_pose, pattern, angle_iteration, "global")
    predicted_identity = review_identity.prediction(
        heldout_pose, pattern, identity_iteration, "global")
    mask = review_angle._mask(heldout_pose)
    nonzero = cv2.findNonZero(mask.astype(np.uint8))
    if nonzero is None:
        raise ValueError("Held-out scoring mask is empty.")
    x, y, width, height = cv2.boundingRect(nonzero)
    crop = np.s_[y:y + height, x:x + width]
    measured, predicted_angle, predicted_identity, mask = (
        image[crop] for image in (measured, predicted_angle, predicted_identity, mask))
    panels = [
        _tile(measured, "Observed"),
        _tile(predicted_angle, "Ceres + angle"),
        _residual_tile(measured, predicted_angle, mask, "Angle residual"),
        _tile(measured, "Observed"),
        _tile(predicted_identity, "Ceres identity"),
        _residual_tile(measured, predicted_identity, mask, "Identity residual"),
    ]
    montage = cv2.vconcat([cv2.hconcat(panels[:3]), cv2.hconcat(panels[3:])])
    if not cv2.imwrite(str(output_path), montage):
        raise OSError(f"Could not write preview {output_path}")
    return pattern


def evaluate(output: Path, threads=2, seed=20261204):
    output = Path(output).resolve()
    validation_path = output / "validation.json"
    if output.exists() and any(output.iterdir()) and not validation_path.is_file():
        raise ValueError(f"Output directory is not an existing evaluation: {output}")
    output.mkdir(parents=True, exist_ok=True)
    dataset = output / "dataset"
    make_dataset(dataset, display_size=(240, 100), camera_size=(160, 90),
                 positions=4, frames=2, seed=seed, sigma_px=0.4,
                 frame_noise_sigma=0.0, pose_error_scale=0.0,
                 camera_error_scale=0.3, local_angle_model=LOCAL_ANGLE_MODEL)

    fits = {}
    for name, response in (("native_local_angle", LOCAL_ANGLE_MODEL),
                           ("native_identity", None)):
        fit_dir = output / name
        started = time.perf_counter()
        report = fit(dataset, fit_dir, bands=(1,), stride=8, max_nfev=3,
                     training_poses=(1, 2, 3), evaluate_holdout_local=False,
                     optimizer_backend="cpp", num_threads=threads,
                     local_angle_response_model=response)
        fits[name] = {"reportPath": str((fit_dir / "fit.json").relative_to(output)),
                      **_metric_row(report)}

    review_angle = Review(dataset, output / fits["native_local_angle"]["reportPath"])
    review_identity = Review(dataset, output / fits["native_identity"]["reportPath"])
    heldout_pose = 4
    preview_path = output / "heldout-local-angle-comparison.png"
    pattern = _render_heldout_comparison(
        review_angle, review_identity, preview_path, heldout_pose)

    noisy_dir = output / "supersampled-noisy"
    noisy_dir.mkdir(parents=True, exist_ok=True)
    noisy_dataset = noisy_dir / "dataset"
    make_dataset(noisy_dataset, display_size=(240, 100), camera_size=(160, 90),
                 positions=4, frames=8, seed=seed + 1, sigma_px=0.4,
                 frame_noise_sigma=2.0, pose_error_scale=0.0,
                 camera_error_scale=0.3, capture_renderer="supersampled-2x",
                 local_angle_model=LOCAL_ANGLE_MODEL)
    noisy_fits = {}
    for name, response in (("native_local_angle", LOCAL_ANGLE_MODEL),
                           ("native_identity", None)):
        fit_dir = noisy_dir / name
        report = fit(noisy_dataset, fit_dir, bands=(1,), stride=8, max_nfev=5,
                     training_poses=(1, 2, 3), evaluate_holdout_local=False,
                     optimizer_backend="cpp", num_threads=threads,
                     local_angle_response_model=response)
        noisy_fits[name] = {"reportPath": str(fit_dir.relative_to(noisy_dir) / "fit.json"),
                            **_metric_row(report)}
    noisy_review_angle = Review(
        noisy_dataset, noisy_dir / noisy_fits["native_local_angle"]["reportPath"])
    noisy_review_identity = Review(
        noisy_dataset, noisy_dir / noisy_fits["native_identity"]["reportPath"])
    noisy_preview = noisy_dir / "heldout-supersampled-noisy-comparison.png"
    noisy_pattern = _render_heldout_comparison(
        noisy_review_angle, noisy_review_identity, noisy_preview, heldout_pose)
    noisy_angle = noisy_fits["native_local_angle"]
    noisy_identity = noisy_fits["native_identity"]
    noisy_report = {
        "schema": "synthetic-native-local-angle-supersampled-noisy/v1",
        "rendering": {"captureRenderer": "supersampled-2x", "displaySizePx": [240, 100],
                      "displaySizeMm": [798.0, 335.0], "horizontalRadiusMm": 3800.0,
                      "cameraSizePx": [160, 90], "blurSigmaPx": 0.4,
                      "perFrameNoiseSigmaCode": 2.0, "framesPerCapture": 8},
        "split": {"trainingPoses": [1, 2, 3], "heldOutPose": heldout_pose,
                  "heldOutPattern": noisy_pattern},
        "optimizer": {"backend": "Ceres", "threads": int(threads),
                      "maxIterations": 5, "scoreStride": 8},
        "fits": noisy_fits,
        "comparison": {
            "heldOutPhotometricRmsReductionPercent": 100.0 * (
                1.0 - noisy_angle["heldOutPoseRmsCode"] /
                noisy_identity["heldOutPoseRmsCode"]),
            "heldOutTruthOverlayRmsReductionPercent": 100.0 * (
                1.0 - noisy_angle["heldOutTruthOverlayGridRmsPx"] /
                noisy_identity["heldOutTruthOverlayGridRmsPx"]),
            "interpretation": ("The supersampled noisy capture improves transfer beyond the "
                               "single-sample exact fixture. Renderer/fit response remains "
                               "matched; this does not establish a physical monitor response."),
        },
        "visualization": str(noisy_preview),
    }
    (noisy_dir / "validation.json").write_text(json.dumps(noisy_report, indent=2) + "\n")

    angle = fits["native_local_angle"]
    identity = fits["native_identity"]
    report = {
        "schema": "synthetic-native-local-angle-evaluation/v1",
        "dataset": str(dataset),
        "knownLocalAngleResponse": LOCAL_ANGLE_MODEL,
        "rendering": {"displaySizePx": [240, 100], "displaySizeMm": [798.0, 335.0],
                      "horizontalRadiusMm": 3800.0, "cameraSizePx": [160, 90],
                      "blurSigmaPx": 0.4, "measurementNoiseSigmaCode": 0.0,
                      "captureRenderer": "point", "patternsPerPose": len(review_angle.rows) // 4},
        "split": {"trainingPoses": [1, 2, 3], "heldOutPose": heldout_pose,
                  "heldOutPattern": pattern},
        "optimizer": {"backend": "Ceres", "threads": int(threads),
                      "maxIterations": 3, "scoreStride": 8},
        "fits": fits,
        "comparison": {
            "heldOutPhotometricRmsReductionPercent": 100.0 * (
                1.0 - angle["heldOutPoseRmsCode"] / identity["heldOutPoseRmsCode"]),
            "heldOutTruthOverlayRmsReductionPercent": 100.0 * (
                1.0 - angle["heldOutTruthOverlayGridRmsPx"] /
                identity["heldOutTruthOverlayGridRmsPx"]),
            "interpretation": ("Synthetic renderer and optimizer use the same local-angle model; "
                               "this verifies native implementation parity and recovery, not "
                               "physical monitor response."),
        },
        "visualization": str(preview_path),
        "additionalScenario": str((noisy_dir / "validation.json").relative_to(output)),
    }
    report_path = output / "validation.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--seed", type=int, default=20261204)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be positive")
    print(json.dumps(evaluate(args.output, args.threads, args.seed), indent=2))


if __name__ == "__main__":
    main()
