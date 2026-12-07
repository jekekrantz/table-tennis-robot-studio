#!/usr/bin/env python3
"""Compare direct Ceres geometry refinement on real held-out BGR captures."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

try:
    from .fit_synthetic_monitor_alignment import (
        _prepare_sparse_render_source, _render_monitor_target_sparse_mapped,
        _sparse_camera_map, fit, load_dataset, sparse_render_plan,
    )
    from .monitor_view_response import local_surface_view_angles
except ImportError:  # pragma: no cover
    from fit_synthetic_monitor_alignment import (
        _prepare_sparse_render_source, _render_monitor_target_sparse_mapped,
        _sparse_camera_map, fit, load_dataset, sparse_render_plan,
    )
    from monitor_view_response import local_surface_view_angles


def _channel_metrics(dataset: Path, fit_report: dict, angle_model: dict | None,
                     stride: int, sigma: float) -> dict:
    manifest, records = load_dataset(dataset, stride)
    size = tuple(map(int, manifest["camera"]["imageSize"]))
    factor = 1
    render_size = size
    plan = sparse_render_plan(size, stride, factor, sigma)
    distortion = np.asarray(manifest["camera"]["distortionOpenCV"], dtype=np.float64)
    display = manifest["display"]
    photometric_models = manifest.get("photometricModelsByProfile", {})
    poses = fit_report["initialPoseParameters"]
    groups: dict[str, dict[str, list[float]]] = {}
    per_pose = {}
    for record in records:
        row = record["row"]
        pose = int(row["pose"])
        pose_row = poses[str(pose)]
        pose_values = np.asarray(pose_row["rotationVector"] + pose_row["translationVector"],
                                  dtype=np.float64)
        map_x, map_y, _ = _sparse_camera_map(
            plan, fit_report["fittedCameraParameters"], distortion, pose_values,
            render_size, tuple(display["pixels"]), display["physicalSizeMm"],
            display["radiusMm"], None)
        angle_map = local_surface_view_angles(
            map_x, map_y, pose_values[:3], pose_values[3:], tuple(display["pixels"]),
            display["physicalSizeMm"], display["radiusMm"]) if angle_model else None
        profile = row.get("processingProfileId")
        source, camera_gain, black_code = _prepare_sparse_render_source(
            record["source"], size, render_size, photometric_models.get(profile))
        predicted = _render_monitor_target_sparse_mapped(
            source, camera_gain, black_code, plan, map_x, map_y,
            local_angle_model=angle_model, local_angles=angle_map)
        selected = np.asarray(record["mask"], dtype=bool)
        residual = predicted[selected] - record["measurement"][record["sample"]][selected]
        channel = row["colorChannelName"]
        split = "training" if pose in fit_report["trainingPoses"] else "heldOut"
        key = f"{split}:{channel}"
        groups.setdefault(key, {"residual": [], "poses": []})
        groups[key]["residual"].extend(residual.astype(np.float64).tolist())
        groups[key]["poses"].append(pose)
        per_pose.setdefault(str(pose), {})[channel] = {
            "samples": int(residual.size),
            "rmsCodes": float(np.sqrt(np.mean(residual * residual))) if residual.size else None,
            "biasCodes": float(np.mean(residual)) if residual.size else None,
            "p95AbsoluteCodes": float(np.quantile(np.abs(residual), 0.95)) if residual.size else None,
        }
    summary = {}
    for key, group in groups.items():
        residual = np.asarray(group["residual"], dtype=np.float64)
        summary[key] = {
            "samples": int(residual.size),
            "poseCount": len(set(group["poses"])),
            "rmsCodes": float(np.sqrt(np.mean(residual ** 2))),
            "biasCodes": float(np.mean(residual)),
            "p95AbsoluteCodes": float(np.quantile(np.abs(residual), 0.95)),
        }
    return {"bySplitAndChannel": summary, "byPoseAndChannel": per_pose}


def run(dataset: Path, angle_fit_path: Path, output: Path, *, stride=16,
        max_iterations=5, threads=4):
    dataset, angle_fit_path, output = map(Path, (dataset, angle_fit_path, output))
    manifest = json.loads((dataset / "dataset.json").read_text())
    angle_fit = json.loads(angle_fit_path.read_text())
    angle_model = angle_fit.get("localAngleResponseModel")
    if not angle_model:
        raise ValueError(f"No local-angle response model in {angle_fit_path}.")
    train_poses = tuple(map(int, angle_model["trainingPoses"]))
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, response in (("identity", None), ("local-angle", angle_model)):
        fit_dir = output / name
        fit_path = fit_dir / "fit.json"
        started = time.monotonic()
        if fit_path.is_file():
            report = json.loads(fit_path.read_text())
            fit_wall_seconds = float(report.get("elapsedSeconds", 0.0))
        else:
            report = fit(
                dataset, fit_dir, bands=(1,), stride=stride, max_nfev=max_iterations,
                training_poses=train_poses, fit_poses=False,
                evaluate_holdout_local=False, optimizer_backend="cpp",
                num_threads=threads, local_angle_response_model=response,
                sigma_override=float(manifest["imageFormation"]["sigmaPx"]))
            fit_wall_seconds = time.monotonic() - started
        results[name] = {
            "fitReport": str((fit_dir / "fit.json").resolve()),
            "preview": str((fit_dir / "fit-preview.png").resolve()),
            "elapsedSeconds": fit_wall_seconds,
            "optimizerStatus": report["optimizerStatus"],
            "initialCameraParameters": report["initialCameraParameters"],
            "fittedCameraParameters": report["fittedCameraParameters"],
            "initialHeldOutPoseImageRmsCodes": report["initialHeldOutPoseRmsCode"],
            "finalHeldOutPoseImageRmsCodes": report["finalHeldOutPoseRmsCode"],
            "finalHeldOutGridPooledRmsPx": report["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"],
            "finalHeldOutGridWorstPoseRmsPx": report["finalHeldOutPoseOverlayGridError"]["worstPoseRmsPx"],
            "heldOutChannelMetrics": _channel_metrics(
                dataset, report, response, stride,
                float(manifest["imageFormation"]["sigmaPx"])),
            "ceresThreads": threads,
        }
    identity = results["identity"]
    angle = results["local-angle"]
    report = {
        "schema": "monitor-rgb-direct-optimizer-comparison/v1",
        "dataset": str(dataset.resolve()),
        "angleModelSource": str(angle_fit_path.resolve()),
        "trainingPoses": list(train_poses),
        "heldOutPoses": sorted(int(pose["id"]) for pose in manifest["poses"]
                                if int(pose["id"]) not in train_poses),
        "stride": stride,
        "maxIterations": max_iterations,
        "results": results,
        "relativeAngleChanges": {
            "heldOutImageRms": angle["finalHeldOutPoseImageRmsCodes"] /
                identity["finalHeldOutPoseImageRmsCodes"] - 1.0,
            "heldOutGridRms": angle["finalHeldOutGridPooledRmsPx"] /
                identity["finalHeldOutGridPooledRmsPx"] - 1.0,
        },
        "limitations": [
            "All three BGR channels share geometry but use the same scalar local-angle response model in this comparison.",
            "The RGB perimeter has large flat color patches and is less geometrically informative than the multiscale textures.",
            "RGB frames are the recorded H.264 and camera ISP output; this is not RAW sensor response.",
            "Held-out geometry is measured relative to marker-derived pose references, not independent truth.",
        ],
    }
    path = output / "comparison.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("angle_fit", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--stride", type=int, default=16)
    parser.add_argument("--max-iterations", type=int, default=5)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    report = run(args.dataset, args.angle_fit, args.output, stride=args.stride,
                 max_iterations=args.max_iterations, threads=args.threads)
    print(json.dumps({"report": str((args.output.resolve() / "comparison.json")),
                      "results": report["results"],
                      "relativeAngleChanges": report["relativeAngleChanges"]}, indent=2))


if __name__ == "__main__":
    main()
