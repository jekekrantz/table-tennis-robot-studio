#!/usr/bin/env python3
"""Evaluate fixed curved-monitor radius hypotheses with grouped held-out poses."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

try:
    from .fit_synthetic_monitor_alignment import fit
    from .monitor_view_response import load_response_model
except ImportError:  # pragma: no cover - command-line entry point
    from fit_synthetic_monitor_alignment import fit
    from monitor_view_response import load_response_model


def _stage_radius_dataset(source: Path, destination: Path, radius_mm: float,
                          physical_size_mm=None):
    destination.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((source / "dataset.json").read_text())
    manifest["display"]["radiusMm"] = float(radius_mm)
    if physical_size_mm is not None:
        manifest["display"]["physicalSizeMm"] = list(map(float, physical_size_mm))
    manifest["monitorGeometryPriorExperiment"] = {
        "sourceDataset": str(source.resolve()), "radiusMm": float(radius_mm),
        "physicalSizeMm": (list(map(float, physical_size_mm))
                           if physical_size_mm is not None else
                           manifest["display"]["physicalSizeMm"])}
    (destination / "dataset.json").write_text(json.dumps(manifest, indent=2) + "\n")
    source_dirs = {Path(row[key]).parts[0]
                   for row in manifest["captures"]
                   for key in ("targetPath", "burstPath", "scoringMaskPath")}
    for dirname in sorted(source_dirs):
        path = source / dirname
        if not path.is_dir():
            raise FileNotFoundError(f"Dataset capture directory is missing: {path}")
        (destination / dirname).symlink_to(path.resolve(), target_is_directory=True)


def _metrics(report):
    def overlay(key):
        value = report.get(key) or {}
        return {name: value.get(name) for name in ("pooledRmsPx", "worstPoseRmsPx")}
    native = report.get("nativeOptimizer") or {}
    return {
        "trainingPhotometricRmsCode": report.get("finalRmsCode"),
        "heldOutPatternPhotometricRmsCode": report.get("finalHeldOutSmoothRmsCode"),
        "heldOutPosePhotometricRmsCode": report.get("finalHeldOutPoseRmsCode"),
        "trainingOverlayGridRmsPx": overlay("finalTrainingOverlayGridError"),
        "heldOutPoseOverlayGridRmsPx": overlay("finalHeldOutPoseOverlayGridError"),
        "optimizerBackend": report.get("optimizerBackend"),
        "optimizerThreads": native.get("numThreads"),
        "iterations": native.get("iterations"),
        "elapsedSeconds": report.get("elapsedSeconds"),
    }


def evaluate(source, output, radii, *, prior_mean, prior_sigma, response_model,
             stride, max_nfev, training_poses, optimizer_threads,
             display_sizes_mm=()):
    source, output = Path(source).resolve(), Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    base = json.loads((source / "dataset.json").read_text())
    if base.get("datasetKind") != "real-marker-calibration-direct-alignment":
        raise ValueError("Expected a real marker-derived direct-alignment dataset.")
    width = float(base["display"]["physicalSizeMm"][0])
    if any(radius <= width / 3.141592653589793 for radius in radii):
        raise ValueError("Every candidate radius must exceed screen width / pi.")
    all_pose_ids = sorted(int(pose["id"]) for pose in base["poses"])
    held_out = sorted(set(all_pose_ids) - set(training_poses))
    if not held_out:
        raise ValueError("At least one complete pose must be held out.")
    candidate_results = []
    started = time.perf_counter()
    for radius in radii:
        candidate_name = f"radius-{radius:g}mm"
        print(json.dumps({"event": "candidate-start", "radiusMm": radius}), flush=True)
        candidate_dir = output / candidate_name
        dataset_dir = candidate_dir / "dataset"
        _stage_radius_dataset(source, dataset_dir, radius)
        report = fit(
            dataset_dir, candidate_dir / "fit", bands=(1, 2, 3, 4, 5, 6),
            stride=stride, max_nfev=max_nfev, training_poses=training_poses,
            include_sharp=False, evaluate_holdout_local=False,
            view_response_model=response_model, optimizer_backend="cpp",
            num_threads=optimizer_threads)
        z = (radius - prior_mean) / prior_sigma
        candidate = {
            "radiusMm": float(radius), "priorZScore": float(z),
            "priorPenaltyHalfZSquared": float(0.5 * z * z),
            "trainingPoses": training_poses, "heldOutPoses": held_out,
            "fitPath": str((candidate_dir / "fit" / "fit.json").resolve()),
            "metrics": _metrics(report),
        }
        candidate_results.append(candidate)
        print(json.dumps({"event": "candidate-complete", **candidate}), flush=True)
    size_candidate_results = []
    for physical_size_mm in display_sizes_mm:
        width_mm, height_mm = map(float, physical_size_mm)
        if width_mm <= 0 or height_mm <= 0:
            raise ValueError("Every candidate display dimension must be positive.")
        candidate_name = f"size-{width_mm:g}x{height_mm:g}mm"
        print(json.dumps({"event": "candidate-start",
                          "physicalSizeMm": [width_mm, height_mm],
                          "radiusMm": prior_mean}), flush=True)
        candidate_dir = output / candidate_name
        dataset_dir = candidate_dir / "dataset"
        _stage_radius_dataset(source, dataset_dir, prior_mean,
                              (width_mm, height_mm))
        report = fit(
            dataset_dir, candidate_dir / "fit", bands=(1, 2, 3, 4, 5, 6),
            stride=stride, max_nfev=max_nfev, training_poses=training_poses,
            include_sharp=False, evaluate_holdout_local=False,
            view_response_model=response_model, optimizer_backend="cpp",
            num_threads=optimizer_threads)
        candidate = {
            "physicalSizeMm": [width_mm, height_mm],
            "radiusMm": float(prior_mean),
            "pixelPitchMm": [width_mm / base["display"]["pixels"][0],
                             height_mm / base["display"]["pixels"][1]],
            "horizontalPixelPitchPriorZScore": (
                width_mm / base["display"]["pixels"][0] - 0.2325) / 0.001,
            "verticalPixelPitchPriorZScore": (
                height_mm / base["display"]["pixels"][1] - 0.2325) / 0.001,
            "trainingPoses": training_poses, "heldOutPoses": held_out,
            "fitPath": str((candidate_dir / "fit" / "fit.json").resolve()),
            "metrics": _metrics(report),
        }
        size_candidate_results.append(candidate)
        print(json.dumps({"event": "candidate-complete", **candidate}), flush=True)
    result = {
        "schema": "monitor-geometry-prior-evaluation/v1",
        "sourceDataset": str(source), "sourceCalibration": base.get("sourceCalibration"),
        "displayResolutionPx": base["display"]["pixels"],
        "sourceGeometryMm": base["display"]["physicalSizeMm"],
        "prior": {"radiusMeanMm": prior_mean, "radiusSigmaMm": prior_sigma,
                  "pixelPitchMeanMm": 0.2325, "pixelPitchSigmaMm": 0.001,
                  "screenSizePriorDerivedMm": [3440 * 0.2325, 1440 * 0.2325],
                  "screenSizePriorSigmaMm": [3440 * 0.001, 1440 * 0.001],
                  "screenWidthHeightScaleCorrelation": 1.0},
        "viewResponseModel": response_model,
        "optimizer": {"backend": "cpp", "threads": optimizer_threads,
                      "stride": stride, "maxCeresIterations": max_nfev},
        "candidates": candidate_results,
        "displaySizeCandidates": size_candidate_results,
        "elapsedSeconds": time.perf_counter() - started,
        "selectionPolicy": "Inspect held-out photometric and geometric metrics separately; the radius prior is not added to image loss and does not replace grouped validation.",
    }
    (output / "prior-evaluation.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--radii-mm", type=float, nargs="+", default=(3500.0, 3800.0, 4100.0))
    parser.add_argument("--display-size-mm", type=float, nargs=2, action="append",
                        metavar=("WIDTH", "HEIGHT"), default=[],
                        help="Additional fixed display width and height candidates in mm.")
    parser.add_argument("--prior-mean-mm", type=float, default=3800.0)
    parser.add_argument("--prior-sigma-mm", type=float, default=150.0)
    parser.add_argument("--response-model", type=Path, required=True)
    parser.add_argument("--stride", type=int, default=16)
    parser.add_argument("--max-nfev", type=int, default=8)
    parser.add_argument("--train-poses", type=int, nargs="+", default=list(range(1, 12)))
    parser.add_argument("--optimizer-threads", type=int, default=4)
    args = parser.parse_args()
    if (args.prior_sigma_mm <= 0 or args.stride < 1 or args.max_nfev < 1 or
            args.optimizer_threads < 1):
        parser.error("Prior sigma, stride, max iterations and thread count must be positive.")
    try:
        model = load_response_model(args.response_model)
        evaluate(args.dataset, args.output, args.radii_mm,
                 prior_mean=args.prior_mean_mm, prior_sigma=args.prior_sigma_mm,
                 response_model=model, stride=args.stride, max_nfev=args.max_nfev,
                 training_poses=args.train_poses,
                 optimizer_threads=args.optimizer_threads,
                 display_sizes_mm=args.display_size_mm)
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
