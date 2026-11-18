#!/usr/bin/env python3
"""Compare shared COLMAP camera models on one fixed reconstruction."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pycolmap


MODELS = (
    "PINHOLE",
    "RADIAL",
    "OPENCV",
    "FULL_OPENCV",
    "FOV",
    "OPENCV_FISHEYE",
    "THIN_PRISM_FISHEYE",
)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reconstruction", type=Path, help="input COLMAP sparse model")
    parser.add_argument("output", type=Path, help="directory for models and comparison.json")
    parser.add_argument("--max-iterations", type=int, default=120)
    return parser.parse_args()


def initial_camera(model_name: str, baseline: pycolmap.Camera) -> pycolmap.Camera:
    fx, fy, cx, cy = np.asarray(baseline.params)[:4]
    focal = math.sqrt(fx * fy)
    camera = pycolmap.Camera.create_from_model_name(
        baseline.camera_id, model_name, focal, baseline.width, baseline.height
    )
    params = np.asarray(camera.params).copy()
    if model_name in {"PINHOLE", "OPENCV", "FULL_OPENCV", "FOV", "OPENCV_FISHEYE", "THIN_PRISM_FISHEYE"}:
        params[:4] = [fx, fy, cx, cy]
    elif model_name == "RADIAL":
        params[:3] = [focal, cx, cy]
    if model_name == "RADIAL":
        params[3:5] = np.asarray(baseline.params)[4:6]
    elif model_name in {"OPENCV", "FULL_OPENCV", "THIN_PRISM_FISHEYE"}:
        params[4:8] = np.asarray(baseline.params)[4:8]
    # A nearly pinhole start is appropriate for Samsung's already processed
    # ultra-wide JPEG.  BA remains free to find fisheye/FOV curvature.
    camera.params = params
    return camera


def observation_statistics(reconstruction: pycolmap.Reconstruction) -> dict:
    residuals = []
    detected_features = 0
    for image in reconstruction.images.values():
        detected_features += len(image.points2D)
        camera = reconstruction.cameras[image.camera_id]
        world_from_camera = image.cam_from_world()
        points2D = [point for point in image.points2D if point.has_point3D()]
        if not points2D:
            continue
        world = np.asarray([reconstruction.points3D[point.point3D_id].xyz for point in points2D])
        camera_points = world @ np.asarray(world_from_camera.rotation.matrix()).T + np.asarray(world_from_camera.translation)
        projected = np.asarray(camera.img_from_cam(camera_points, check_cheirality=False))
        observed = np.asarray([point.xy for point in points2D])
        residuals.extend(np.linalg.norm(projected - observed, axis=1))
    residuals = np.asarray(residuals)
    return {
        "detected_features_across_images": detected_features,
        "registered_3D_points": reconstruction.num_points3D(),
        "track_observations": len(residuals),
        "mean_track_length": reconstruction.compute_mean_track_length(),
        "residual_median_px": float(np.median(residuals)),
        "residual_p90_px": float(np.percentile(residuals, 90)),
        "residual_p99_px": float(np.percentile(residuals, 99)),
        "residual_over_2px": int(np.sum(residuals > 2.0)),
        "residual_over_4px": int(np.sum(residuals > 4.0)),
        "residual_over_2px_fraction": float(np.mean(residuals > 2.0)),
        "residual_over_4px_fraction": float(np.mean(residuals > 4.0)),
    }


def main():
    args = parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    baseline_reconstruction = pycolmap.Reconstruction(args.reconstruction)
    baseline_camera = next(iter(baseline_reconstruction.cameras.values()))
    reports = []
    for model_name in MODELS:
        reconstruction = pycolmap.Reconstruction(args.reconstruction)
        camera = next(iter(reconstruction.cameras.values()))
        replacement = initial_camera(model_name, baseline_camera)
        camera.model = replacement.model
        camera.params = replacement.params

        before = float(reconstruction.compute_mean_reprojection_error())
        options = pycolmap.BundleAdjustmentOptions()
        options.refine_focal_length = True
        options.refine_principal_point = True
        options.refine_extra_params = model_name != "PINHOLE"
        options.ceres.solver_options.max_num_iterations = args.max_iterations
        options.ceres.solver_options.minimizer_progress_to_stdout = False
        failed = None
        try:
            pycolmap.bundle_adjustment(reconstruction, options)
        except Exception as error:  # preserve other model results
            failed = f"{type(error).__name__}: {error}"

        camera = next(iter(reconstruction.cameras.values()))
        after = float(reconstruction.compute_mean_reprojection_error()) if failed is None else float("nan")
        model_dir = args.output / model_name.lower() / "sparse" / "0"
        model_dir.mkdir(parents=True, exist_ok=True)
        if failed is None:
            reconstruction.write(model_dir)
        reports.append({
            "model": model_name,
            "parameter_count": len(camera.params),
            "mean_reprojection_error_before_px": before,
            "mean_reprojection_error_after_px": after,
            "improvement_px": before - after,
            "camera_parameters": np.asarray(camera.params).tolist(),
            "parameters_info": camera.params_info,
            "has_bogus_parameters": bool(camera.has_bogus_params(0.1, 10.0, 1.0)),
            "failure": failed,
            "model_path": str(model_dir),
            "observation_statistics": observation_statistics(reconstruction) if failed is None else None,
        })
        print(json.dumps(reports[-1], indent=2), flush=True)

    successful = [report for report in reports if report["failure"] is None]
    successful.sort(key=lambda report: report["mean_reprojection_error_after_px"])
    output = {
        "input_model": str(args.reconstruction),
        "registered_images": baseline_reconstruction.num_reg_images(),
        "points3D": baseline_reconstruction.num_points3D(),
        "models_ranked_by_sparse_reprojection_error": successful,
        "selection_warning": (
            "Do not select on sparse reprojection error alone. Flexible models need a physical "
            "table-stripe overlay comparison and held-out views to detect overfitting."
        ),
    }
    (args.output / "comparison.json").write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
