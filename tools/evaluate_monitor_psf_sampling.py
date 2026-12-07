#!/usr/bin/env python3
"""Calibrate marker-patch PSF readings against the 720p240 renderer sampling path."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import os
import sys

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import combine_monitor_calibrations as combine  # noqa: E402
import monitor_camera_calibration as calibration  # noqa: E402
from monitor_photometric_models import render_monitor_target  # noqa: E402
from synthetic_monitor_geometry import camera_to_display_map  # noqa: E402


@contextmanager
def _mock_capture_image(image):
    original = calibration._calibration_video_median
    calibration._calibration_video_median = lambda *_args, **_kwargs: image
    try:
        yield
    finally:
        calibration._calibration_video_median = original


def _renderer_blur_curve(view, solution, display, sigmas_px):
    camera = solution["cameraMatrix"]
    distortion = np.asarray(solution["distortionOpenCV"], dtype=np.float64)
    image_size = tuple(map(int, solution["imageSize"]))
    target = cv2.imread(view["targetPath"], cv2.IMREAD_GRAYSCALE)
    if target is None:
        raise OSError(f"Could not read marker target {view['targetPath']}.")
    ok, rotation, translation = cv2.solvePnP(
        view["object"], view["image"], np.asarray(camera, dtype=np.float64),
        distortion, flags=cv2.SOLVEPNP_ITERATIVE)
    if not ok:
        raise ValueError(f"Could not recover a marker pose for pose {view['pose']}.")
    rotation, translation = cv2.solvePnPRefineLM(
        view["object"], view["image"], np.asarray(camera, dtype=np.float64),
        distortion, rotation, translation)
    projected = cv2.projectPoints(
        view["object"], rotation, translation,
        np.asarray(camera, dtype=np.float64), distortion)[0].reshape(-1, 2)
    pose_rms = float(np.sqrt(np.mean(np.sum((projected - view["image"]) ** 2, axis=1))))
    map_x, map_y, valid = camera_to_display_map(
        camera, distortion, rotation, translation, image_size,
        display["geometry"][:2], display["mm"], display["radiusMm"])

    curve = []
    for sigma_px in sigmas_px:
        rendered = render_monitor_target(
            target, map_x, map_y, image_size, sigma_px=float(sigma_px))
        # The production PSF estimator receives undistorted decoded frames.
        rendered = cv2.undistort(rendered, np.asarray(camera, dtype=np.float64), distortion)
        rendered = np.clip(np.rint(rendered), 0, 255).astype(np.uint8)
        bgr = cv2.cvtColor(rendered, cv2.COLOR_GRAY2BGR)
        with _mock_capture_image(bgr):
            estimate = calibration.estimate_effective_psf(
                [view], solution, max_features_per_view=24)
        curve.append({
            "rendererSigmaPx": float(sigma_px),
            "measuredSigmaPx": estimate.get("sigmaPx"),
            "featureCount": estimate.get("features", 0),
            "medianFeatureFitResidualFraction": estimate.get(
                "medianFeatureFitResidualFraction"),
            "status": estimate.get("status"),
        })
    return {"pose": int(view["pose"]), "targetPath": view["targetPath"],
            "poseReprojectionRmsPx": pose_rms,
            "syntheticScreenCoverage": float(np.mean(valid)),
            "rendererBlurCurve": curve}


def _invert_curve(curve, observed_sigma):
    rows = [row for row in curve if row.get("status") == "estimated"
            and row.get("measuredSigmaPx") is not None]
    raw_x = np.asarray([row["measuredSigmaPx"] for row in rows], dtype=np.float64)
    y = np.asarray([row["rendererSigmaPx"] for row in rows], dtype=np.float64)
    order = np.argsort(y)
    raw_x, y = raw_x[order], y[order]
    if len(raw_x) < 3 or np.any(np.diff(y) <= 0):
        return {"status": "unavailable", "reason": "Sampling response curve is not invertible."}
    # Blur response is physically monotone; small reversals come from marker
    # corner quantization and robust patch fitting. Pool only those noisy
    # reversals and reject a curve needing a large correction.
    blocks = []
    for value in raw_x:
        blocks.append([float(value), 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            left, right = blocks[-2:]
            count = left[1] + right[1]
            mean = (left[0] * left[1] + right[0] * right[1]) / count
            blocks[-2:] = [[mean, count]]
    monotone_x = np.asarray([
        value for mean, count in blocks for value in [mean] * count
    ], dtype=np.float64)
    max_adjustment = float(np.max(np.abs(monotone_x - raw_x)))
    if max_adjustment > .05:
        return {"status": "unavailable",
                "reason": "Sampling response curve needs more than 0.05 px isotonic correction.",
                "isotonicCorrectionMaxPx": max_adjustment}
    unique_x, first, counts = np.unique(monotone_x, return_index=True,
                                        return_counts=True)
    unique_y = np.asarray([np.mean(y[index:index + count])
                           for index, count in zip(first, counts)], dtype=np.float64)
    if len(unique_x) < 3 or unique_x[-1] - unique_x[0] < .25:
        return {"status": "unavailable",
                "reason": "Sampling response curve has insufficient measured spread.",
                "isotonicCorrectionMaxPx": max_adjustment}
    value = float(observed_sigma)
    return {"status": "estimated",
            "rendererEquivalentSigmaPx": float(np.interp(value, unique_x, unique_y)),
            "outsideCalibratedRange": bool(value < unique_x[0] or value > unique_x[-1]),
            "calibratedMeasuredSigmaRangePx": [float(unique_x[0]), float(unique_x[-1])],
            "isotonicCorrectionMaxPx": max_adjustment,
            "isotonicMeasuredSigmaCurvePx": monotone_x.tolist()}


def evaluate(session: Path, psf_report: Path, output: Path, sigmas_px) -> dict:
    session = session.expanduser().resolve()
    psf_report = psf_report.expanduser().resolve()
    output = output.expanduser().resolve()
    report_path = session / "calibration.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"No calibration.json was found in {session}.")
    report = combine.read_json(report_path)
    mode_report = report.get("modes", {}).get("720p240", {})
    solution = mode_report.get("solution") or {}
    if "cameraMatrix" not in solution:
        raise ValueError("The session has no fitted 720p240 camera model.")
    display = report.get("display") or {}
    if not all(key in display for key in ("geometry", "mm", "radiusMm")):
        raise ValueError("The session display geometry is incomplete.")
    measured = combine.read_json(psf_report)
    views = combine.load_dataset(session, report, 0).get("720p240", [])
    measured_by_pose = {
        int(item["pose"]): item["sigmaPx"]
        for item in measured.get("poseEstimates", [])
        if item.get("sigmaPx") is not None
    }
    first_view_by_pose = {}
    for view in views:
        first_view_by_pose.setdefault(int(view["pose"]), view)
    results = []
    for pose, view in sorted(first_view_by_pose.items()):
        if pose not in measured_by_pose:
            continue
        print(json.dumps({"event": "pose-start", "pose": pose,
                          "totalPoses": len(first_view_by_pose)}), flush=True)
        try:
            result = _renderer_blur_curve(view, solution, display, sigmas_px)
            result["measuredCaptureChainSigmaPx"] = measured_by_pose[pose]
            result["rendererEquivalent"] = _invert_curve(
                result["rendererBlurCurve"], measured_by_pose[pose])
        except (OSError, ValueError, KeyError, cv2.error) as error:
            result = {"pose": pose, "status": "unavailable", "reason": str(error)}
        results.append(result)
        print(json.dumps({"event": "pose-complete", "pose": pose,
                          "rendererEquivalent": result.get("rendererEquivalent")}), flush=True)
        partial = _report(session, report, measured, sigmas_px, results)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(partial, indent=2) + "\n")
    final = _report(session, report, measured, sigmas_px, results)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(final, indent=2) + "\n")
    _plot(final, output.with_suffix(".png"))
    return final


def _report(session, report, psf_report, sigmas_px, results):
    converted = [row["rendererEquivalent"]["rendererEquivalentSigmaPx"]
                 for row in results
                 if row.get("rendererEquivalent", {}).get("status") == "estimated"
                 and not row["rendererEquivalent"].get("outsideCalibratedRange")]
    if len(converted) >= 2:
        rng = np.random.default_rng(20261204)
        values = np.asarray(converted, dtype=np.float64)
        boot = np.median(rng.choice(values, size=(5000, len(values)), replace=True), axis=1)
        interval = np.quantile(boot, [.025, .975]).tolist()
    else:
        interval = None
    return {
        "schema": "monitor-psf-renderer-sampling-calibration/v1",
        "sourceSession": str(session),
        "sourceCalibration": str(session / "calibration.json"),
        "sourcePsfReport": str(psf_report),
        "mode": "720p240 H.264 marker clips",
        "displayResolutionPx": report["display"]["geometry"][:2],
        "cameraImageSizePx": report["modes"]["720p240"]["imageSize"],
        "rendererSigmaGridPx": list(map(float, sigmas_px)),
        "physicalPoseCount": len({row.get("pose") for row in results}),
        "rendererEquivalentPoseCount": len(converted),
        "rendererEquivalentSigmaMedianPx": (
            float(np.median(converted)) if converted else None),
        "rendererEquivalentSigmaPoseBootstrap95PercentIntervalPx": interval,
        "method": "Per pose, solvePnP from saved marker corners, render the exact target through the calibrated curved-screen camera mapping at known Gaussian sigma values, run the production marker-patch estimator on each synthetic image, isotonic-correct small quantization reversals, then invert that pose-specific measured-sigma response curve for the real pose median.",
        "limitations": [
            "The sampling calibration uses one target capture per physical pose; repeated target layouts at that pose can have a different response curve.",
            "Synthetic images omit physical display pixel response, ISP, temporal video sampling and H.264 compression. The inverted residual therefore includes those unmodeled sources as effective renderer blur.",
            "Pose and intrinsics are conditioned on the marker calibration; this does not isolate a lens-only PSF.",
            "Values outside the simulated response range are excluded from the aggregate and marked per pose.",
        ],
        "poses": results,
    }


def _plot(report, path):
    cache_dir = path.parent / ".mpl-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_dir))
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    rows = [row for row in report["poses"]
            if row.get("rendererEquivalent", {}).get("status") == "estimated"]
    if not rows:
        return
    x = [row["measuredCaptureChainSigmaPx"] for row in rows]
    y = [row["rendererEquivalent"]["rendererEquivalentSigmaPx"] for row in rows]
    colors = [row.get("poseReprojectionRmsPx", 0.) for row in rows]
    fig, axis = plt.subplots(figsize=(8.5, 6), constrained_layout=True)
    points = axis.scatter(x, y, c=colors, cmap="viridis", s=55, edgecolors="white")
    axis.set(title="720p240 marker PSF after pose-specific sampling calibration",
             xlabel="Raw marker-patch sigma (px)",
             ylabel="Renderer-equivalent effective sigma (px)")
    axis.grid(True, alpha=.25)
    fig.colorbar(points, ax=axis, label="Marker pose reprojection RMS (px)")
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("psf_report", type=Path,
                        help="Pose-balanced output from estimate_monitor_psf.py.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sigmas-px", type=float, nargs="+",
                        default=(0.0, .3, .6, .9, 1.2))
    parser.add_argument("--reuse-curves-from", type=Path,
                        help="Reinvert a completed raw response-curve report without rerendering it.")
    args = parser.parse_args()
    if len(args.sigmas_px) < 3 or any(not np.isfinite(x) or x < 0 for x in args.sigmas_px):
        parser.error("At least three finite, nonnegative sigma samples are required.")
    try:
        if args.reuse_curves_from:
            source_report = json.loads(args.reuse_curves_from.read_text())
            for row in source_report["poses"]:
                if row.get("rendererBlurCurve"):
                    row["rendererEquivalent"] = _invert_curve(
                        row["rendererBlurCurve"], row["measuredCaptureChainSigmaPx"])
            result = _report(
                args.session.expanduser().resolve(),
                combine.read_json(args.session.expanduser().resolve() / "calibration.json"),
                combine.read_json(args.psf_report.expanduser().resolve()),
                args.sigmas_px, source_report["poses"])
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            _plot(result, args.output.with_suffix(".png"))
        else:
            result = evaluate(args.session, args.psf_report, args.output, args.sigmas_px)
    except (OSError, ValueError, KeyError, cv2.error) as error:
        parser.error(str(error))
    print(json.dumps({
        "output": str(args.output.resolve()),
        "plot": str(args.output.with_suffix('.png').resolve()),
        "rendererEquivalentPoseCount": result["rendererEquivalentPoseCount"],
        "rendererEquivalentSigmaMedianPx": result["rendererEquivalentSigmaMedianPx"],
        "rendererEquivalentSigmaPoseBootstrap95PercentIntervalPx": result[
            "rendererEquivalentSigmaPoseBootstrap95PercentIntervalPx"],
    }, indent=2))


if __name__ == "__main__":
    main()
