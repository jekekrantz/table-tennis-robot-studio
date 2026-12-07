#!/usr/bin/env python3
"""Cross-validate a shared distance-to-screen-edge photometric correction."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from serve_monitor_alignment_viewer import Review
from monitor_edge_response import apply_edge_response, distance_inside_mask, load_edge_response_model


BIN_EDGES_PX = np.asarray([0.0, 2.0, 4.0, 8.0, 16.0, 32.0])
MIN_BIN_SAMPLES = 200


def _fit_bin(predicted: np.ndarray, measured: np.ndarray) -> dict:
    if predicted.size < MIN_BIN_SAMPLES:
        return {"gain": 1.0, "offsetCode": 0.0,
                "samples": int(predicted.size), "fitStatus": "insufficient-support"}
    design = np.column_stack((predicted, np.ones_like(predicted)))
    gain, offset = np.linalg.lstsq(design, measured, rcond=None)[0]
    return {"gain": float(gain), "offsetCode": float(offset),
            "samples": int(predicted.size), "fitStatus": "fitted"}


def _apply_edge_model(predicted: np.ndarray, distance: np.ndarray,
                      bins: list[dict]) -> np.ndarray:
    model = {"schema": "monitor-edge-response/v1",
             "distanceBinEdgesPx": BIN_EDGES_PX.tolist(), "bins": bins}
    return apply_edge_response(predicted, distance, model)


def _capture_distance(review: Review, pose: int, iteration: int) -> np.ndarray:
    valid = review._map(pose, iteration)[2] > 0
    return distance_inside_mask(valid)


def _groups(review: Review):
    training_poses = set(map(int, review.fit.get("trainingPoses", [])))
    heldout_poses = set(map(int, review.fit.get("heldOutPoses", [])))
    records = {"trainingTexture01": [], "heldoutTexture": [], "heldoutPose": []}
    for (pose, pattern), row in review.rows.items():
        if pose in training_poses and pattern.endswith("texture-01"):
            records["trainingTexture01"].append((pose, pattern))
        if pose in training_poses and pattern.endswith(("texture-03", "-inverted")):
            records["heldoutTexture"].append((pose, pattern))
        if pose in heldout_poses:
            records["heldoutPose"].append((pose, pattern))
    return records


def evaluate(dataset: Path, fit: Path, *, sampling_stride: int = 4) -> dict:
    if sampling_stride < 1:
        raise ValueError("sampling_stride must be positive.")
    review = Review(dataset, fit)
    iteration = len(review.iterations) - 1
    groups = _groups(review)
    if not groups["trainingTexture01"] or not groups["heldoutTexture"] or not groups["heldoutPose"]:
        raise ValueError("The fit must provide training poses, held-out textures, and held-out poses.")

    prediction_cache = {}
    distance_cache = {}
    for key in review.rows:
        prediction_cache[key] = review.prediction(*key, iteration)
        pose = key[0]
        if pose not in distance_cache:
            distance_cache[pose] = _capture_distance(review, pose, iteration)

    coefficient_bins = []
    for lower, upper in zip(BIN_EDGES_PX[:-1], BIN_EDGES_PX[1:]):
        predicted_samples, measured_samples = [], []
        for key in groups["trainingTexture01"]:
            pose, _ = key
            predicted = prediction_cache[key].astype(np.float32)
            measured = review._measurement(*key)
            distance = distance_cache[pose]
            support = (review._mask(pose) & (distance >= lower) & (distance < upper) &
                       (predicted > 4) & (predicted < 251) &
                       (measured > 4) & (measured < 251))
            # Keep deterministic image-plane sampling while retaining every edge row.
            sampled = np.zeros_like(support)
            sampled[::sampling_stride, ::sampling_stride] = support[::sampling_stride,
                                                                      ::sampling_stride]
            support = sampled
            if np.any(support):
                predicted_samples.append(predicted[support])
                measured_samples.append(measured[support])
        if predicted_samples:
            x = np.concatenate(predicted_samples).astype(np.float64)
            y = np.concatenate(measured_samples).astype(np.float64)
            coefficient_bins.append(_fit_bin(x, y))
        else:
            coefficient_bins.append({"gain": 1.0, "offsetCode": 0.0, "samples": 0,
                                     "fitStatus": "insufficient-support"})

    def summarize(keys):
        totals = {name: {"squared": 0.0, "pixels": 0}
                  for name in ("all", "edge0To8", "edge8Plus")}
        per_pose = {}
        distance_edges = np.asarray([0, 2, 4, 8, 16, 32, np.inf], dtype=np.float64)
        distance_residuals = {"before": [[] for _ in range(len(distance_edges) - 1)],
                              "after": [[] for _ in range(len(distance_edges) - 1)]}
        for key in keys:
            pose, _ = key
            measured = review._measurement(*key)
            predicted = prediction_cache[key].astype(np.float32)
            distance = distance_cache[pose]
            corrected = _apply_edge_model(predicted, distance, coefficient_bins)
            support = review._mask(pose)
            residuals = {"before": measured - predicted, "after": measured - corrected}
            before_sse = float(np.sum(np.square(residuals["before"][support], dtype=np.float64)))
            after_sse = float(np.sum(np.square(residuals["after"][support], dtype=np.float64)))
            count = int(support.sum())
            pose_item = per_pose.setdefault(str(pose), {"beforeSquared": 0.0,
                                                         "afterSquared": 0.0,
                                                         "pixels": 0})
            pose_item["beforeSquared"] += before_sse
            pose_item["afterSquared"] += after_sse
            pose_item["pixels"] += count
            for name, region in (("all", support),
                                 ("edge0To8", support & (distance <= 8.0)),
                                 ("edge8Plus", support & (distance > 8.0))):
                totals[name]["squared"] += float(np.sum(
                    np.square(residuals["before"][region], dtype=np.float64)))
                totals[name]["pixels"] += int(region.sum())
                totals[name]["squaredAfter"] = totals[name].get("squaredAfter", 0.0) + float(
                    np.sum(np.square(residuals["after"][region], dtype=np.float64)))
            for index, (lower, upper) in enumerate(zip(distance_edges[:-1], distance_edges[1:])):
                band = support & (distance >= lower) & (distance < upper)
                if np.any(band):
                    for kind in ("before", "after"):
                        distance_residuals[kind][index].append(
                            np.square(residuals[kind][band], dtype=np.float64))
        metrics = {}
        for name, item in totals.items():
            count = item["pixels"]
            metrics[name] = {"pixels": count,
                             "rmsBeforeCode": float(np.sqrt(item["squared"] / count)) if count else None,
                             "rmsAfterCode": float(np.sqrt(item.get("squaredAfter", 0.0) / count)) if count else None}
        for pose, item in per_pose.items():
            pixels = item["pixels"]
            item["rmsBeforeCode"] = float(np.sqrt(item.pop("beforeSquared") / pixels))
            item["rmsAfterCode"] = float(np.sqrt(item.pop("afterSquared") / pixels))
        profile = []
        for index, (lower, upper) in enumerate(zip(distance_edges[:-1], distance_edges[1:])):
            row = {"distanceLowerPx": float(lower),
                   "distanceUpperPx": None if not np.isfinite(upper) else float(upper)}
            for kind in ("before", "after"):
                chunks = distance_residuals[kind][index]
                row[kind + "RmsCode"] = (float(np.sqrt(np.sum(np.concatenate(chunks)) /
                                                      sum(len(chunk) for chunk in chunks)))
                                          if chunks else None)
            profile.append(row)
        return {"metrics": metrics, "perPose": per_pose, "distanceProfile": profile}

    result_groups = {name: summarize(keys) for name, keys in groups.items()}
    report = {"schema": "monitor-shared-edge-response-evaluation/v1",
            "dataset": str(dataset.resolve()), "fit": str(fit.resolve()),
            "cameraImageSize": list(review.dataset["camera"]["imageSize"]),
            "trainingCaptures": [list(key) for key in groups["trainingTexture01"]],
            "heldOutTextureCaptures": [list(key) for key in groups["heldoutTexture"]],
            "heldOutPoseCaptures": [list(key) for key in groups["heldoutPose"]],
            "fitDistanceBinsPx": list(map(float, BIN_EDGES_PX)),
            "minimumSamplesPerBin": MIN_BIN_SAMPLES,
            "fitSamplingStridePx": int(sampling_stride),
            "edgeResponseBins": coefficient_bins,
            "results": result_groups,
            "interpretation": "Exploratory shared affine correction versus distance inside the projected screen edge. Geometry and shared view response are frozen; texture-03 and whole poses are held out from fitting."}
    report["edgeResponseModel"] = load_edge_response_model(report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--sampling-stride", type=int, default=4)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = evaluate(args.dataset, args.fit, sampling_stride=args.sampling_stride)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    brief = {name: result["metrics"] for name, result in report["results"].items()}
    print(json.dumps({"output": str(args.output.resolve()), "groups": brief,
                      "edgeResponseBins": report["edgeResponseBins"]}, indent=2))


if __name__ == "__main__":
    main()
