#!/usr/bin/env python3
"""Cross-validate gamma response using texture- and pose-held-out captures."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np

try:
    from .evaluate_monitor_shared_view_response import _normalized_polyfit
    from .monitor_view_response import center_view_cosine
    from .serve_monitor_alignment_viewer import Review
except ImportError:
    from evaluate_monitor_shared_view_response import _normalized_polyfit
    from monitor_view_response import center_view_cosine
    from serve_monitor_alignment_viewer import Review


def _curve(image, gamma):
    return 255.0 * np.power(np.clip(image.astype(np.float64), 0.0, 255.0) / 255.0,
                            float(gamma))


def _fit_pose_affine(expected, observed, support, gamma):
    transformed = _curve(expected, gamma)
    valid = (support & (expected > 4) & (expected < 251) &
             (observed > 4) & (observed < 251))
    if np.count_nonzero(valid) < 16:
        return None
    x, y = transformed[valid], observed[valid]
    design = np.column_stack((x, np.ones_like(x)))
    gain, offset = np.linalg.lstsq(design, y, rcond=None)[0]
    return {"gain": float(np.clip(gain, 0.1, 3.0)),
            "offsetCode": float(np.clip(offset, -128.0, 128.0)),
            "pixels": int(valid.sum())}


def _aggregate(capture_keys, predictions, observations, masks,
               gains_by_pose, offsets_by_pose, gamma):
    sum_squared, sum_residual, count = 0.0, 0.0, 0
    per_pose = {}
    for pose, pattern in capture_keys:
        expected = predictions[(pose, pattern)]
        observed = observations[(pose, pattern)]
        support = masks[pose]
        valid = support & (expected > 4) & (expected < 251) & (observed > 4) & (observed < 251)
        if not np.any(valid):
            continue
        transformed = _curve(expected[valid], gamma)
        residual = observed[valid] - np.clip(
            gains_by_pose[str(pose)] * transformed + offsets_by_pose[str(pose)], 0, 255)
        sum_squared += float(np.sum(residual * residual))
        sum_residual += float(np.sum(residual))
        count += int(valid.sum())
        item = per_pose.setdefault(str(pose), {"sumSquared": 0.0, "sumResidual": 0.0,
                                               "pixels": 0, "captures": 0})
        item["sumSquared"] += float(np.sum(residual * residual))
        item["sumResidual"] += float(np.sum(residual))
        item["pixels"] += int(valid.sum())
        item["captures"] += 1
    return {"pixels": count,
            "rmsCode": float(np.sqrt(sum_squared / count)) if count else None,
            "biasCode": sum_residual / count if count else None,
            "poses": {pose: {"pixels": item["pixels"], "captures": item["captures"],
                             "rmsCode": float(np.sqrt(item["sumSquared"] / item["pixels"])),
                             "biasCode": item["sumResidual"] / item["pixels"]}
                      for pose, item in per_pose.items()}}


def evaluate(dataset_path: Path, fit_path: Path, gamma_values):
    review = Review(dataset_path, fit_path)
    # This candidate search starts from the uncorrected shared fit. Existing
    # local affine results must not leak into either fold.
    review.local_photometric_by_pose.clear()
    review.view_response_model = None
    iteration = len(review.iterations) - 1
    predictions = {key: review.prediction(key[0], key[1], iteration, "global").astype(np.float64)
                   for key in review.rows}
    records = {key: review._measurement(*key).astype(np.float64) for key in review.rows}
    masks = {pose: review._mask(pose) for pose in {key[0] for key in review.rows}}
    training_poses = list(map(int, review.fit["trainingPoses"]))
    heldout_poses = list(map(int, review.fit["heldOutPoses"]))
    train_targets = [(pose, pattern) for pose, pattern in review.rows
                     if pose in training_poses and pattern.endswith("texture-01")]
    texture_validation = [(pose, pattern) for pose, pattern in review.rows
                          if pose in training_poses and pattern.endswith("texture-03")]
    physical_validation = [(pose, pattern) for pose, pattern in review.rows
                           if pose in heldout_poses]
    pose_parameters = review.fit["fittedPoseParameters"]
    cosine_by_pose = {pose: center_view_cosine(
        pose_parameters[str(pose)]["rotationVector"],
        pose_parameters[str(pose)]["translationVector"])
        for pose in training_poses + heldout_poses}
    results = {}
    for gamma in gamma_values:
        affine_by_pose = {}
        for pose in training_poses:
            target = next((key for key in train_targets if key[0] == pose), None)
            if target is None:
                continue
            affine = _fit_pose_affine(predictions[target], records[target], masks[pose], gamma)
            if affine is not None:
                affine["viewCosine"] = cosine_by_pose[pose]
                affine["trainingPattern"] = target[1]
                affine_by_pose[str(pose)] = affine
        if len(affine_by_pose) < 3:
            raise ValueError("Too few training poses have usable texture-01 captures.")
        fit_poses = [int(pose) for pose in affine_by_pose]
        cosines = np.asarray([affine_by_pose[str(pose)]["viewCosine"] for pose in fit_poses])
        gains = np.asarray([affine_by_pose[str(pose)]["gain"] for pose in fit_poses])
        offsets = np.asarray([affine_by_pose[str(pose)]["offsetCode"] for pose in fit_poses])
        gain_coef, center, scale = _normalized_polyfit(cosines, gains, 0)
        offset_coef, _, _ = _normalized_polyfit(cosines, offsets, 1)
        eval_gain, eval_offset = {}, {}
        for pose in training_poses + heldout_poses:
            normalized = (cosine_by_pose[pose] - center) / scale
            eval_gain[str(pose)] = float(np.clip(
                np.polynomial.polynomial.polyval(normalized, gain_coef), 0.1, 3.0))
            eval_offset[str(pose)] = float(np.clip(
                np.polynomial.polynomial.polyval(normalized, offset_coef), -128.0, 128.0))
        results[str(float(gamma))] = {
            "gamma": float(gamma),
            "gainPolynomialLowToHigh": gain_coef.tolist(),
            "offsetPolynomialLowToHigh": offset_coef.tolist(),
            "viewCosineCenter": center, "viewCosineScale": scale,
            "trainingAffineByPose": affine_by_pose,
            "trainingTextureHoldout": _aggregate(
                texture_validation, predictions, records, masks, eval_gain, eval_offset, gamma),
            "physicalPoseHoldout": _aggregate(
                physical_validation, predictions, records, masks, eval_gain, eval_offset, gamma),
            "gainByPose": eval_gain, "offsetByPose": eval_offset,
        }
    selected_gamma = min(results, key=lambda key: results[key]["trainingTextureHoldout"]["rmsCode"])
    exposure_profiles = sorted({row.get("processingProfileId") for row in review.dataset["captures"]})
    return {"schema": "monitor-nonlinear-view-response-evaluation/v1",
            "dataset": str(dataset_path.resolve()), "fit": str(fit_path.resolve()),
            "trainingPoses": training_poses, "heldOutPoses": heldout_poses,
            "trainingResponsePatterns": ["texture-01"],
            "trainingPoseHeldOutPatterns": ["texture-03"],
            "physicalPoseHoldoutPatterns": "all available captures",
            "exposureProfiles": exposure_profiles,
            "exposureNote": ("Only one exposure/ISO profile is present; exposure dependence is not testable."
                             if len(exposure_profiles) == 1 else None),
            "selectedGammaByTrainingTextureHoldout": float(selected_gamma),
            "gammaSweep": results}


def save_plot(report, plot_path: Path):
    cache_dir = Path("/tmp/monitor-calibration-matplotlib")
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_dir))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = sorted(report["gammaSweep"].values(), key=lambda item: item["gamma"])
    gamma = [row["gamma"] for row in rows]
    texture = [row["trainingTextureHoldout"]["rmsCode"] for row in rows]
    physical = [row["physicalPoseHoldout"]["rmsCode"] for row in rows]
    figure, axis = plt.subplots(figsize=(8, 4.5), constrained_layout=True)
    axis.plot(gamma, texture, "o-", label="Training poses · held-out texture")
    axis.plot(gamma, physical, "s-", label="Held-out physical poses")
    selected = report["selectedGammaByTrainingTextureHoldout"]
    axis.axvline(selected, color="#1769aa", linestyle="--",
                 label=f"Selected from training texture holdout: γ={selected:g}")
    axis.set_xlabel("Shared camera-response gamma")
    axis.set_ylabel("Pooled scored RMS (codes)")
    axis.set_title("Nonlinear response sweep · separate texture and pose holdouts")
    axis.grid(alpha=0.25)
    axis.legend(loc="best")
    plot_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(plot_path, dpi=150)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--gammas", type=float, nargs="+",
                        default=[0.6, 0.75, 0.9, 1.0, 1.1, 1.25, 1.4, 1.6])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plot", type=Path)
    args = parser.parse_args()
    if (not args.gammas or any(not np.isfinite(value) or value <= 0 for value in args.gammas)):
        parser.error("Gamma values must be finite and positive.")
    report = evaluate(args.dataset, args.fit, args.gammas)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    if args.plot:
        save_plot(report, args.plot)
    print(json.dumps({"output": str(args.output.resolve()),
                      "selectedGamma": report["selectedGammaByTrainingTextureHoldout"],
                      "gammaSweep": {gamma: {
                          "trainTextureRms": item["trainingTextureHoldout"]["rmsCode"],
                          "heldOutPoseRms": item["physicalPoseHoldout"]["rmsCode"]}
                          for gamma, item in report["gammaSweep"].items()}}))


if __name__ == "__main__":
    main()
