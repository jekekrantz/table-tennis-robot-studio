#!/usr/bin/env python3
"""Measure whether smooth per-pose flow transfers to unseen monitor textures."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

try:
    from .monitor_shared_flow import estimate_shared_backward_flow, flow_visualization, warp_with_backward_flow
    from .serve_monitor_alignment_viewer import Review
except ImportError:
    from monitor_shared_flow import estimate_shared_backward_flow, flow_visualization, warp_with_backward_flow
    from serve_monitor_alignment_viewer import Review


def _rms(values):
    values = np.asarray(values, dtype=np.float64)
    return float(np.sqrt(np.mean(values * values))) if values.size else float("nan")


def analyze(dataset_dir: Path, fit_path: Path, output_dir: Path, *, iteration=None,
            smooth_sigma=6.0, winsize=25):
    # The fit may use a pattern subset while the analysis dataset contains the
    # matching same-pose held-out captures. Review verifies that camera,
    # display, pose and imaging-model metadata are identical before allowing
    # this alternate capture list.
    review = Review(dataset_dir, fit_path, allow_dataset_override=True,
                    compute_all_metrics=False)
    split = review.fit.get("withinPosePatternSplit", {})
    training_ids_by_pose = {
        int(pose): set(pattern_ids)
        for pose, pattern_ids in split.get("trainingPatternIdsByPose", {}).items()
    }
    if not training_ids_by_pose:
        raise ValueError(
            "The fit report does not list trainingPatternIdsByPose; refusing to "
            "guess which patterns are held out for shared-flow evaluation.")
    selected_iteration = len(review.iterations) - 1 if iteration is None else int(iteration)
    if not 0 <= selected_iteration < len(review.iterations):
        raise ValueError(f"Iteration must be in [0, {len(review.iterations) - 1}].")
    output_dir.mkdir(parents=True, exist_ok=True)
    per_pose = []
    all_family_errors = {family: {"beforeSquared": 0.0, "afterSquared": 0.0,
                                  "pixels": 0} for family in ("smooth", "sharp")}
    for pose in sorted({key[0] for key in review.rows}):
        # Use the fit report as the authority for which patterns influenced
        # optimization. Older code inferred this from names and accidentally
        # used every texture when a dataset only contained texture-01/02.
        training_ids = training_ids_by_pose.get(pose, set())
        local_rows = [(pattern, row) for (pose_id, pattern), row in review.rows.items()
                      if pose_id == pose and pattern in training_ids
                      and row.get("family", "smooth") == "smooth"]
        if not local_rows:
            continue
        measurements, predictions = [], []
        for pattern, _ in local_rows:
            measurements.append(review._measurement(pose, pattern))
            predictions.append(review.prediction(pose, pattern, selected_iteration))
        mask = review._mask(pose)
        flow, spread, flow_stats = estimate_shared_backward_flow(
            measurements, predictions, mask, smooth_sigma=smooth_sigma, winsize=winsize)
        mask_path = output_dir / f"pose-{pose:02d}-shared-flow.npz"
        np.savez_compressed(mask_path, flow=flow, pattern_spread=spread,
                            mask=mask.astype(np.uint8))
        vis = flow_visualization(flow, mask)
        cv2.imwrite(str(output_dir / f"pose-{pose:02d}-shared-flow.png"), vis)

        used_ids = {pattern for pattern, _ in local_rows}
        metrics = {"smooth": {"beforeSquared": 0.0, "afterSquared": 0.0, "pixels": 0},
                   "sharp": {"beforeSquared": 0.0, "afterSquared": 0.0, "pixels": 0}}
        capture_metrics = []
        for (pose_id, pattern), row in review.rows.items():
            if pose_id != pose or pattern in used_ids:
                continue
            measured = review._measurement(pose, pattern)
            predicted = review.prediction(pose, pattern, selected_iteration)
            corrected = warp_with_backward_flow(predicted, flow)
            family = "sharp" if row.get("family") == "sharp" else "smooth"
            before = (measured - predicted)[mask]
            after = (measured - corrected)[mask]
            metrics[family]["beforeSquared"] += float(np.square(before, dtype=np.float64).sum())
            metrics[family]["afterSquared"] += float(np.square(after, dtype=np.float64).sum())
            metrics[family]["pixels"] += int(mask.sum())
            all_family_errors[family]["beforeSquared"] += float(np.square(before, dtype=np.float64).sum())
            all_family_errors[family]["afterSquared"] += float(np.square(after, dtype=np.float64).sum())
            all_family_errors[family]["pixels"] += int(mask.sum())
            capture_metrics.append({"patternId": pattern, "family": family,
                                    "beforeRmsCode": _rms(before),
                                    "afterRmsCode": _rms(after)})
        metrics = {family: {
            "captures": sum(item["family"] == family for item in capture_metrics),
            "beforeRmsCode": (float(np.sqrt(np.mean(np.square([
                item["beforeRmsCode"] for item in capture_metrics
                if item["family"] == family]))))
                if any(item["family"] == family for item in capture_metrics) else None),
            "afterRmsCode": (float(np.sqrt(np.mean(np.square([
                item["afterRmsCode"] for item in capture_metrics
                if item["family"] == family]))))
                if any(item["family"] == family for item in capture_metrics) else None),
            "pooledBeforeRmsCode": (float(np.sqrt(metrics[family]["beforeSquared"] /
                                                   metrics[family]["pixels"]))
                                     if metrics[family]["pixels"] else None),
            "pooledAfterRmsCode": (float(np.sqrt(metrics[family]["afterSquared"] /
                                                  metrics[family]["pixels"]))
                                    if metrics[family]["pixels"] else None)
        } for family in metrics}
        result = {"pose": pose, "trainingPatterns": len(local_rows),
                  "evaluatedCaptures": len(capture_metrics), "flow": flow_stats,
                  "heldOutTextures": metrics, "captures": capture_metrics,
                  "flowPath": mask_path.name,
                  "flowPreviewPath": f"pose-{pose:02d}-shared-flow.png"}
        per_pose.append(result)
        print(json.dumps({"pose": pose,
                          "smoothBefore": metrics["smooth"]["pooledBeforeRmsCode"],
                          "smoothAfter": metrics["smooth"]["pooledAfterRmsCode"],
                          "sharpBefore": metrics["sharp"]["pooledBeforeRmsCode"],
                          "sharpAfter": metrics["sharp"]["pooledAfterRmsCode"],
                          "medianFlowPx": flow_stats["medianMagnitudePx"],
                          "p95PatternSpreadPx": flow_stats["p95PatternSpreadPx"]}), flush=True)

    heldout_capture_count = sum(item["evaluatedCaptures"] for item in per_pose)
    if heldout_capture_count == 0:
        raise ValueError(
            "No same-pose captures were excluded from the fit and available "
            "for transfer evaluation.")

    overall = {}
    for family, values in all_family_errors.items():
        overall[family] = {
            "beforeRmsCode": (float(np.sqrt(values["beforeSquared"] / values["pixels"]))
                              if values["pixels"] else None),
            "afterSharedFlowRmsCode": (float(np.sqrt(values["afterSquared"] / values["pixels"]))
                                       if values["pixels"] else None),
            "samples": values["pixels"]}
    report = {"schema": "monitor-shared-flow-evaluation/v1",
              "dataset": str(Path(dataset_dir).resolve()),
              "fit": str(Path(fit_path).resolve()),
              "iteration": selected_iteration,
              "flowMethod": {"algorithm": "Farneback backward flow + component median + masked Gaussian smoothing",
                             "smoothSigmaPx": float(smooth_sigma), "winsize": int(winsize),
                             "trainingPatternPolicy": "patterns listed in fit.withinPosePatternSplit.trainingPatternIdsByPose, restricted to smooth captures",
                             "application": "backward remap to unseen captures at the same pose"},
              "overallHeldOutTextures": overall,
              "poses": per_pose}
    (output_dir / "shared-flow-report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--iteration", type=int)
    parser.add_argument("--smooth-sigma", type=float, default=6.0)
    parser.add_argument("--winsize", type=int, default=25)
    args = parser.parse_args()
    if args.smooth_sigma < 0 or args.winsize < 5:
        parser.error("smooth sigma must be nonnegative and winsize at least 5")
    report = analyze(args.dataset, args.fit, args.output_dir,
                     iteration=args.iteration, smooth_sigma=args.smooth_sigma,
                     winsize=args.winsize)
    print(json.dumps({"output": str((args.output_dir / "shared-flow-report.json").resolve()),
                      "heldOutTextures": report["overallHeldOutTextures"]}))


if __name__ == "__main__":
    main()
