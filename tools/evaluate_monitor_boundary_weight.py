#!/usr/bin/env python3
"""Sweep image-derived monitor-boundary weights against held-out captures."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

try:
    from .fit_synthetic_monitor_alignment import (
        camera_matrix,
        boundary_observation_confidence,
        display_outline_points,
        observed_screen_signed_distance,
        overlay_grid_error,
        projected_boundary_residual,
        projected_boundary_visibility,
    )
    from .serve_monitor_alignment_viewer import Review
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:
    from fit_synthetic_monitor_alignment import (
        camera_matrix,
        boundary_observation_confidence,
        display_outline_points,
        observed_screen_signed_distance,
        overlay_grid_error,
        projected_boundary_residual,
        projected_boundary_visibility,
    )
    from serve_monitor_alignment_viewer import Review
    from synthetic_monitor_geometry import camera_to_display_map


def evaluate(dataset_dir: Path, fit_path: Path, weights, max_nfev=24):
    review = Review(dataset_dir, fit_path)
    fit = review.fit
    dataset = review.dataset
    camera = dataset["camera"]
    display = dataset["display"]
    distortion = np.asarray(camera["distortionOpenCV"], dtype=np.float64)
    camera_parameters = fit["fittedCameraParameters"]
    matrix = camera_matrix(camera_parameters)
    image_size = tuple(camera["imageSize"])
    stride = int(fit.get("sampleStride", 1))
    sigma = float(dataset["imageFormation"]["sigmaPx"])
    outline = display_outline_points(display)
    reference_parameters = fit.get("truthCameraParameters", fit.get(
        "referenceCameraParameters", fit["initialCameraParameters"]))
    results = []

    for pose in fit["heldOutPoses"]:
        scoring_mask = review._mask(pose)[::stride, ::stride]
        sample = (slice(None, None, stride), slice(None, None, stride))
        pose_rows = [(pattern, row) for (pose_id, pattern), row in review.rows.items()
                     if pose_id == pose]
        local_ids = {pattern for pattern, row in pose_rows
                     if row["family"] == "smooth"
                     and pattern.endswith(("texture-01", "texture-02"))}
        local_training = [
            {"pattern": pattern, "source": review._source(pose, pattern),
             "measurement": review._measurement(pose, pattern), "mask": scoring_mask,
             "sample": sample}
            for pattern, _ in pose_rows if pattern in local_ids]
        unseen = [
            {"pattern": pattern, "source": review._source(pose, pattern),
             "measurement": review._measurement(pose, pattern), "mask": scoring_mask,
             "sample": sample}
            for pattern, _ in pose_rows if pattern not in local_ids]
        start = fit["initialPoseParameters"][str(pose)]
        initial = np.r_[start["rotationVector"], start["translationVector"]]
        _, _, expected_mask = camera_to_display_map(
            matrix, distortion, initial[:3], initial[3:], image_size,
            display["pixels"], display["physicalSizeMm"], display["radiusMm"])
        signed_distance, observation = observed_screen_signed_distance(
            local_training, expected_aspect=display["physicalSizeMm"][0] /
            display["physicalSizeMm"][1], expected_screen_mask=expected_mask)
        visible = (projected_boundary_visibility(initial, camera_parameters, distortion,
                                                 outline, image_size)
                   if signed_distance is not None else np.zeros(len(outline), dtype=bool))
        confidence = boundary_observation_confidence(observation)
        observation["fitConfidence"] = confidence
        observation["fitVisibleOutlineSamples"] = int(visible.sum())
        finite_steps = np.array([0.0002, 0.0002, 0.0002, 0.12, 0.12, 0.12])

        def image_residual(pose_values, records):
            map_x, map_y, _ = camera_to_display_map(
                matrix, distortion, pose_values[:3], pose_values[3:], image_size,
                display["pixels"], display["physicalSizeMm"], display["radiusMm"])
            pieces = []
            for record in records:
                predicted = cv2.remap(record["source"], map_x, map_y, cv2.INTER_LINEAR,
                                      borderMode=cv2.BORDER_CONSTANT, borderValue=0)
                if sigma > 0:
                    predicted = cv2.GaussianBlur(predicted, (0, 0), sigmaX=sigma)
                difference = predicted[record["sample"]].astype(np.float32) - record["measurement"][record["sample"]]
                pieces.append(difference[record["mask"]])
            return (np.concatenate(pieces).astype(np.float64) if pieces else
                    np.empty(0, dtype=np.float64))

        for weight in weights:
            def residual(pose_values):
                image = image_residual(pose_values, local_training)
                if weight == 0 or signed_distance is None or confidence <= 0 or not visible.any():
                    return image
                boundary = projected_boundary_residual(
                    pose_values, camera_parameters, distortion, outline, signed_distance,
                    weight * confidence, visible)
                return np.r_[image, boundary]

            def jacobian(pose_values):
                baseline = residual(pose_values)
                columns = []
                for index, step in enumerate(finite_steps):
                    shifted = pose_values.copy()
                    shifted[index] += step
                    columns.append((residual(shifted) - baseline) / step)
                return np.column_stack(columns)

            started = time.perf_counter()
            optimized = least_squares(
                residual, initial, jac=jacobian,
                x_scale=[0.01, 0.01, 0.01, 10, 10, 10], max_nfev=max_nfev,
                ftol=1e-7, xtol=1e-7, gtol=1e-7)
            unseen_residual = image_residual(optimized.x, unseen)
            boundary_residual = (projected_boundary_residual(
                optimized.x, camera_parameters, distortion, outline, signed_distance,
                1.0, visible) if signed_distance is not None and visible.any() else
                np.empty(0, dtype=np.float64))
            reference = fit.get("truthPoseParameters", fit.get("referencePoseParameters",
                                                                fit["initialPoseParameters"]))[str(pose)]
            grid = overlay_grid_error(
                camera_parameters, reference_parameters,
                {pose: (optimized.x[:3], optimized.x[3:])}, distortion, image_size,
                display, {pose: (np.asarray(reference["rotationVector"], dtype=np.float64),
                                 np.asarray(reference["translationVector"], dtype=np.float64))})
            marker_start_grid = overlay_grid_error(
                reference_parameters, reference_parameters,
                {pose: (initial[:3], initial[3:])}, distortion, image_size,
                display, {pose: (np.asarray(reference["rotationVector"], dtype=np.float64),
                                 np.asarray(reference["translationVector"], dtype=np.float64))})
            result = {
                "pose": pose,
                "weightCodePerPx": float(weight),
                "unseenRmsCode": (float(np.sqrt(np.mean(unseen_residual ** 2)))
                                  if unseen_residual.size else None),
                "boundaryRmsPx": (float(np.sqrt(np.mean(boundary_residual ** 2)))
                                  if boundary_residual.size else None),
                "markerGridRmsBeforePx": marker_start_grid["pooledRmsPx"],
                "markerGridRmsAfterPx": grid["pooledRmsPx"],
                "evaluations": int(optimized.nfev),
                "runtimeSeconds": time.perf_counter() - started,
                "optimizerStatus": optimized.message,
                "observation": observation,
                "refinedPose": {"rotationVector": optimized.x[:3].tolist(),
                                "translationVector": optimized.x[3:].tolist()},
            }
            results.append(result)
            print(json.dumps(result), flush=True)

    grouped = {}
    for weight in weights:
        rows = [row for row in results if row["weightCodePerPx"] == weight]
        unseen = [row["unseenRmsCode"] for row in rows if row["unseenRmsCode"] is not None]
        boundary = [row["boundaryRmsPx"] for row in rows if row["boundaryRmsPx"] is not None]
        grouped[str(weight)] = {
            "poses": len(rows),
            "meanUnseenRmsCode": float(np.mean(unseen)) if unseen else None,
            "meanBoundaryRmsPx": float(np.mean(boundary)) if boundary else None,
            "meanMarkerGridRmsBeforePx": float(np.mean(
                [row["markerGridRmsBeforePx"] for row in rows])),
            "meanMarkerGridRmsAfterPx": float(np.mean(
                [row["markerGridRmsAfterPx"] for row in rows])),
            "meanRuntimeSeconds": float(np.mean([row["runtimeSeconds"] for row in rows])),
        }
    return {"schema": "monitor-boundary-weight-evaluation/v1",
            "dataset": str(Path(dataset_dir).resolve()),
            "fit": str(Path(fit_path).resolve()),
            "cameraParameters": camera_parameters,
            "weightsCodePerPx": list(map(float, weights)),
            "summary": grouped,
            "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--weights", type=float, nargs="+", default=[0, 8, 24, 64])
    parser.add_argument("--max-nfev", type=int, default=24)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.max_nfev < 1 or any(not np.isfinite(weight) or weight < 0 for weight in args.weights):
        parser.error("Weights must be finite and nonnegative, and max-nfev must be positive.")
    report = evaluate(args.dataset, args.fit, args.weights, args.max_nfev)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"output": str(args.output.resolve()), "summary": report["summary"]}))


if __name__ == "__main__":
    main()
