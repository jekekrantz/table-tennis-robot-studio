#!/usr/bin/env python3
"""Estimate effective screen-to-camera blur from captured monitor boundaries."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fit_synthetic_monitor_alignment import (camera_matrix, display_outline_points,
                                             _capture_sampling_factor,
                                             _downsample_capture_prediction,
                                             _supersampled_camera_matrix,
                                             estimate_screen_edge_blur_sigma,
                                             observed_screen_edge_points)
from synthetic_monitor_geometry import camera_to_display_map, look_at
from monitor_photometric_models import render_monitor_target


def load_measurement(root: Path, capture: dict) -> np.ndarray:
    with np.load(root / capture["burstPath"]) as burst:
        if "robustMean" in burst:
            return burst["robustMean"].astype(np.float32)
        if "frames" in burst:
            return np.median(burst["frames"].astype(np.float32), axis=0)
    raise ValueError(f"Capture {capture.get('captureId')} has no robust mean or frames.")


def _pose_for_fit(dataset_pose: dict, fit: dict | None) -> tuple[np.ndarray, np.ndarray]:
    if fit is not None:
        fitted = fit.get("fittedPoseParameters", {}).get(str(dataset_pose["id"]))
        if fitted:
            return (np.asarray(fitted["rotationVector"], dtype=np.float64).reshape(3),
                    np.asarray(fitted["translationVector"], dtype=np.float64).reshape(3))
    rotation = dataset_pose.get("initialRotationVector", dataset_pose.get("truthRotationVector"))
    translation = dataset_pose.get("initialTranslationVector", dataset_pose.get("truthTranslationVector"))
    if rotation is None or translation is None:
        position = np.asarray(dataset_pose["positionMm"], dtype=np.float64)
        return tuple(np.asarray(value, dtype=np.float64).reshape(3)
                     for value in look_at(position, np.zeros(3)))
    return np.asarray(rotation, dtype=np.float64).reshape(3), \
        np.asarray(translation, dtype=np.float64).reshape(3)


def estimate_dataset(dataset_path: Path, fit_path: Path | None = None) -> dict:
    root = dataset_path.resolve()
    dataset = json.loads((root / "dataset.json").read_text())
    fit = json.loads(fit_path.read_text()) if fit_path else None
    camera = dataset["camera"]
    display = dataset["display"]
    matrix = camera_matrix(
        fit["fittedCameraParameters"] if fit else [
            camera["initialCameraMatrix"][0][0], camera["initialCameraMatrix"][1][1],
            camera["initialCameraMatrix"][0][2], camera["initialCameraMatrix"][1][2]])
    distortion = np.asarray(camera["distortionOpenCV"], dtype=np.float64)
    size = tuple(map(int, camera["imageSize"]))
    outline = display_outline_points(display)
    sampling_factor = _capture_sampling_factor(dataset)
    render_size = tuple(dimension * sampling_factor for dimension in size)
    render_matrix = _supersampled_camera_matrix(matrix, sampling_factor)
    white_target = np.full((int(display["pixels"][1]), int(display["pixels"][0])),
                           255, dtype=np.uint8)
    per_pose = []
    failures = []
    captures = {pose["id"]: [row for row in dataset["captures"]
                               if row["pose"] == pose["id"]]
                for pose in dataset["poses"]}
    for pose_row in dataset["poses"]:
        rows = []
        for capture in captures[pose_row["id"]]:
            try:
                rows.append({"row": capture, "measurement": load_measurement(root, capture)})
            except (OSError, ValueError, KeyError) as error:
                failures.append({"pose": pose_row["id"],
                                 "captureId": capture.get("captureId"),
                                 "reason": str(error)})
        if not rows:
            continue
        rotation, translation = _pose_for_fit(pose_row, fit)
        _, _, expected_mask = camera_to_display_map(
            matrix, distortion, rotation, translation, size,
            display["pixels"], display["physicalSizeMm"], display["radiusMm"],
            optical_layers=dataset.get("opticalLayers"))
        projected = cv2.projectPoints(outline, rotation, translation,
                                      matrix, distortion)[0].reshape(-1, 2)
        observation, edge_summary = observed_screen_edge_points(
            rows, projected, expected_mask)
        blur = estimate_screen_edge_blur_sigma(rows, observation) if observation else {
            "status": "unavailable", "reason": edge_summary.get("reason", "No edge samples.")}
        render_x, render_y, _ = camera_to_display_map(
            render_matrix, distortion, rotation, translation, render_size,
            display["pixels"], display["physicalSizeMm"], display["radiusMm"],
            optical_layers=dataset.get("opticalLayers"))
        unblurred = render_monitor_target(white_target, render_x, render_y, render_size)
        unblurred = _downsample_capture_prediction(unblurred, size, sampling_factor)
        baseline_observation, baseline_edge_summary = observed_screen_edge_points(
            [{"measurement": unblurred}], projected, expected_mask)
        baseline = (estimate_screen_edge_blur_sigma([{"measurement": unblurred}],
                                                     baseline_observation)
                    if baseline_observation else {"status": "unavailable"})
        if blur.get("status") == "estimated" and baseline.get("status") == "estimated":
            blur["samplingBaselineSigmaPx"] = baseline["sigmaPx"]
            blur["rendererEquivalentSigmaPx"] = float(np.sqrt(max(
                0.0, blur["sigmaPx"] ** 2 - baseline["sigmaPx"] ** 2)))
            blur["rendererEquivalentFwhmPx"] = float(
                2.0 * np.sqrt(2.0 * np.log(2.0)) * blur["rendererEquivalentSigmaPx"])
            blur["samplingBaselineProfileRmsNormalized"] = baseline["profileRmsNormalized"]
        else:
            blur["samplingBaselineStatus"] = baseline.get("status", "unavailable")
        per_pose.append({"pose": pose_row["id"], "captureCount": len(rows),
                         "edgeObservation": edge_summary, "blurEstimate": blur,
                         "samplingBaselineEdgeObservation": baseline_edge_summary,
                         "samplingBaseline": baseline})
    estimates = np.asarray([pose["blurEstimate"]["sigmaPx"] for pose in per_pose
                            if pose["blurEstimate"].get("status") == "estimated"],
                           dtype=np.float64)
    renderer_estimates = np.asarray([pose["blurEstimate"]["rendererEquivalentSigmaPx"]
                                     for pose in per_pose
                                     if pose["blurEstimate"].get("rendererEquivalentSigmaPx") is not None],
                                    dtype=np.float64)
    renderer_quality_estimates = np.asarray([
        pose["blurEstimate"]["rendererEquivalentSigmaPx"] for pose in per_pose
        if pose["blurEstimate"].get("rendererEquivalentSigmaPx") is not None
        and pose["blurEstimate"].get("profileRmsNormalized", np.inf) <= 0.03
        and pose["edgeObservation"].get("edgeSampleCoverage", 0.0) >= 0.9],
        dtype=np.float64)
    if estimates.size:
        rng = np.random.default_rng(20261204)
        bootstrap = np.median(rng.choice(estimates, size=(5000, len(estimates)), replace=True), axis=1)
        sigma = float(np.median(estimates))
        fwhm = float(2.0 * np.sqrt(2.0 * np.log(2.0)) * sigma)
        interval = np.quantile(bootstrap, [0.025, 0.975]).tolist()
    else:
        sigma = fwhm = None
        interval = None
    renderer_sigma = float(np.median(renderer_estimates)) if renderer_estimates.size else None
    renderer_fwhm = (float(2.0 * np.sqrt(2.0 * np.log(2.0)) * renderer_sigma)
                     if renderer_sigma is not None else None)
    renderer_quality_sigma = (float(np.median(renderer_quality_estimates))
                              if renderer_quality_estimates.size else None)
    if renderer_quality_estimates.size:
        rng = np.random.default_rng(20261205)
        quality_bootstrap = np.median(rng.choice(
            renderer_quality_estimates,
            size=(5000, len(renderer_quality_estimates)), replace=True), axis=1)
        renderer_quality_interval = np.quantile(quality_bootstrap, [0.025, 0.975]).tolist()
    else:
        renderer_quality_interval = None
    return {"schema": "monitor-effective-edge-blur/v1",
            "status": "estimated" if estimates.size else "unavailable",
            "sourceDataset": str(root), "fitSource": str(fit_path.resolve()) if fit_path else None,
            "coordinateDomain": "camera pixels at the saved capture resolution",
            "scope": "effective display-to-decoded-camera-image spread; includes monitor pixel response, sampling, lens, ISP, and image encoding",
            "model": "normal-edge-spread-fit-to-captured-screen-boundary",
            "aggregate": {"sigmaPx": sigma, "fwhmPx": fwhm,
                          "samplingBaselineCorrectedSigmaPx": renderer_sigma,
                          "samplingBaselineCorrectedFwhmPx": renderer_fwhm,
                          "samplingBaselineCorrectedPoseCount": int(renderer_estimates.size),
                          "qualityFilteredSamplingBaselineCorrectedSigmaPx": renderer_quality_sigma,
                          "qualityFilteredSamplingBaselineCorrectedFwhmPx": (
                              float(2.0 * np.sqrt(2.0 * np.log(2.0)) * renderer_quality_sigma)
                              if renderer_quality_sigma is not None else None),
                          "qualityFilteredPoseBootstrap95PercentIntervalSigmaPx": renderer_quality_interval,
                          "qualityFilteredPoseCount": int(renderer_quality_estimates.size),
                          "qualityFilter": {"profileRmsNormalizedMax": 0.03,
                                            "edgeSampleCoverageMin": 0.9},
                          "poseBootstrap95PercentIntervalSigmaPx": interval,
                          "poseCount": int(estimates.size),
                          "medianAbsolutePoseDeviationSigmaPx": (
                              float(np.median(np.abs(estimates - sigma))) if estimates.size else None)},
            "poses": per_pose, "captureErrors": failures,
            "limitations": ["This is an effective display-to-decoder spread, not a camera-only optical PSF.",
                            "The edge is the monitor active-area boundary; bezel and display subpixel structure can contribute.",
                            "The estimate is conditional on the supplied camera intrinsics, distortion, display curvature, and pose estimates."]}


def save_plot(report: dict, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    poses = report["poses"]
    ids = np.asarray([item["pose"] for item in poses], dtype=np.float64)
    effective = np.asarray([item["blurEstimate"].get("sigmaPx", np.nan) for item in poses])
    corrected = np.asarray([item["blurEstimate"].get("rendererEquivalentSigmaPx", np.nan)
                            for item in poses])
    fit_error = np.asarray([item["blurEstimate"].get("profileRmsNormalized", np.nan)
                            for item in poses])
    good = fit_error <= report["aggregate"]["qualityFilter"]["profileRmsNormalizedMax"]
    fig, axis = plt.subplots(figsize=(10.5, 5.2), constrained_layout=True)
    axis.plot(ids, effective, "o-", color="#4C78A8", label="Measured effective sigma")
    axis.plot(ids, corrected, "s-", color="#F58518", label="Sampling-baseline-corrected sigma")
    axis.scatter(ids[good], corrected[good], s=85, facecolors="none", edgecolors="#54A24B",
                 linewidths=1.6, label="Accepted edge-spread fits")
    aggregate = report["aggregate"]
    median = aggregate.get("qualityFilteredSamplingBaselineCorrectedSigmaPx")
    if median is not None:
        axis.axhline(median, color="#54A24B", linestyle="--",
                     label=f"Quality-filtered median {median:.3f} px")
    axis.set(title="Monitor edge-spread blur by pose",
             xlabel="Pose", ylabel="Gaussian sigma (camera pixels)")
    axis.set_xticks(ids)
    axis.grid(True, alpha=0.25)
    axis.legend(loc="best", frameon=False)
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="Dataset directory containing dataset.json and bursts")
    parser.add_argument("--fit", type=Path, help="Optional fit.json for refined camera and pose initialization")
    parser.add_argument("--output", type=Path, required=True, help="Output JSON report")
    args = parser.parse_args()
    report = estimate_dataset(args.dataset, args.fit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    plot_path = args.output.with_suffix(".png")
    os.environ.setdefault("MPLCONFIGDIR", str(args.output.parent / ".mpl-cache"))
    save_plot(report, plot_path)
    print(json.dumps({"output": str(args.output.resolve()),
                      "plot": str(plot_path.resolve()),
                      "status": report["status"],
                      "aggregate": report["aggregate"],
                      "poses": len(report["poses"]),
                      "failures": len(report["captureErrors"])}, indent=2))


if __name__ == "__main__":
    main()
