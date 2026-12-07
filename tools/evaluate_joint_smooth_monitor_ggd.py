"""Evaluate continuous and quantized sample-level smooth-GGD fitting."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from time import perf_counter

import numpy as np
from scipy.stats import gennorm

from monitor_photometric_models import (
    _evaluate_smooth_ggd_table,
    _fit_ggd_cells,
    _fit_joint_smooth_ggd_table,
    _fit_smooth_ggd_table,
    compare_noise_conditioning_models,
    noise_feature_bins,
)


def _absolute_error(estimate, truth):
    errors = np.abs(np.asarray(estimate, dtype=np.float64) - truth)
    return {"median": float(np.median(errors)),
            "p95": float(np.quantile(errors, .95)),
            "maximum": float(np.max(errors))}


def evaluate(output: Path, samples_per_pose: int = 20_000, *, seed: int = 20261206,
             quantization_step: float = 0.) -> dict:
    started = perf_counter()
    if not np.isfinite(quantization_step) or quantization_step < 0:
        raise ValueError("Quantization step must be finite and nonnegative.")
    rng = np.random.default_rng(seed)
    intensities, gx_values, gy_values, residuals, pose_ids = [], [], [], [], []
    for pose in range(4):
        intensity = rng.uniform(2., 253., size=samples_per_pose)
        gx = rng.uniform(-.55, .55, size=samples_per_pose)
        gy = rng.uniform(-.55, .55, size=samples_per_pose)
        normalized_intensity = intensity / 255.
        alpha = (0.9 + 1.4 * normalized_intensity + .4 * np.abs(gx) +
                 .3 * np.abs(gy) + .3 * gx * gy)
        beta = (.8 + .4 * normalized_intensity + .18 * gx - .12 * gy +
                .15 * gx * gy)
        mu = .05 + .08 * gx - .03 * gy
        residual = gennorm.rvs(beta, loc=mu, scale=alpha,
                               random_state=rng)
        if quantization_step > 0:
            residual = np.floor(residual / quantization_step + .5) * quantization_step
        intensities.append(intensity)
        gx_values.append(gx)
        gy_values.append(gy)
        residuals.append(residual)
        pose_ids.append(np.full(samples_per_pose, pose, dtype=np.int32))

    intensity = np.concatenate(intensities)
    gx = np.concatenate(gx_values)
    gy = np.concatenate(gy_values)
    residual = np.concatenate(residuals)
    poses = np.concatenate(pose_ids)
    features = noise_feature_bins(intensity, gx, gy)
    comparison = compare_noise_conditioning_models(
        features, gx, gy, residual, poses, minimum=150,
        quantization_step=(quantization_step if quantization_step > 0 else None),
        expected_intensity=intensity, max_joint_fit_samples=50_000)

    # Full-data parameter recovery is diagnostic only; model selection above
    # uses leave-one-complete-pose-out scores.
    grid = _fit_ggd_cells(features, residual, minimum=150,
                          quantization_step=(quantization_step if quantization_step > 0 else None))
    counts = np.zeros(grid.shape[:3], dtype=np.int64)
    np.add.at(counts, tuple(features.T), 1)
    projected = _fit_smooth_ggd_table(grid, counts, smoothness=.05)
    joint = _fit_joint_smooth_ggd_table(
        intensity, gx, gy, residual, projected, smoothness=.005,
        max_fit_samples=50_000,
        quantization_step=(quantization_step if quantization_step > 0 else None))
    true_alpha = (0.9 + 1.4 * intensity / 255. + .4 * np.abs(gx) +
                  .3 * np.abs(gy) + .3 * gx * gy)
    true_beta = (.8 + .4 * intensity / 255. + .18 * gx - .12 * gy +
                 .15 * gx * gy)
    _, projected_alpha, projected_beta = _evaluate_smooth_ggd_table(
        projected, intensity, gx, gy)
    _, joint_alpha, joint_beta = _evaluate_smooth_ggd_table(
        joint, intensity, gx, gy)

    models = comparison["models"]
    report = {
        "schema": "monitor-joint-smooth-ggd-synthetic-validation/v1",
        "seed": int(seed),
        "fixture": {
            "poses": 4,
            "samplesPerPose": samples_per_pose,
            "totalSamples": int(len(residual)),
            "continuousPredictors": True,
            "intensityRangeCode": [2., 253.],
            "signedGradientRangeNormalized": [-.55, .55],
            "alphaTruth": "0.9 + 1.4*(I/255) + 0.4*abs(gx) + 0.3*abs(gy) + 0.3*gx*gy",
            "betaTruth": "0.8 + 0.4*(I/255) + 0.18*gx - 0.12*gy + 0.15*gx*gy",
            "locationTruth": "0.05 + 0.08*gx - 0.03*gy",
            "residualGeneration": ("continuous generalized Gaussian, rounded to code steps"
                                   if quantization_step > 0 else
                                   "continuous generalized Gaussian; no code rounding"),
            "residualQuantizationStep": float(quantization_step),
        },
        "heldOutPoseComparison": {
            "split": comparison["split"],
            "sharedHeldOutSupport": comparison["sharedHeldOutSupport"],
            "bestModel": comparison["bestMeanHeldOutNllModel"],
            "conditionalBinnedGgd": models["conditional-signed-gradient-GGD"],
            "projectedSmoothSplineGgd": models["smooth-tensor-spline-GGD"],
            "jointSmoothSplineGgd": models["joint-smooth-tensor-spline-GGD"],
            "intensityOnlyGgd": models["intensity-only-GGD"],
            "folds": comparison["poseFolds"],
        },
        "fullDataParameterRecovery": {
            "projectedSmoothSpline": {
                "alpha": _absolute_error(projected_alpha, true_alpha),
                "beta": _absolute_error(projected_beta, true_beta),
            },
            "jointSmoothSpline": {
                "alpha": _absolute_error(joint_alpha, true_alpha),
                "beta": _absolute_error(joint_beta, true_beta),
            },
            "jointFitDiagnostics": joint["fitDiagnostics"],
        },
        "runtimeSeconds": float(perf_counter() - started),
        "interpretation": (
            "Synthetic method comparison only. The scored models are selected by "
            "whole-pose held-out GGD NLL with the configured continuous or quantized objective. "
            "Full-data parameter errors "
            "are descriptive and are not used to select the model."),
        "limitations": [
            "Synthetic predictors and residuals do not establish physical camera performance.",
            ("The optimizer and held-out metric both use the probability integrated "
             "over each quantized code bin."
             if quantization_step > 0 else
             "The residuals and held-out NLL use a continuous GGD density."),
            "Only four synthetic poses and one joint-spline smoothness value are evaluated.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(
        "artifacts/monitor-calibration/synthetic-joint-smooth-ggd-20261206/validation.json"))
    parser.add_argument("--samples-per-pose", type=int, default=20_000)
    parser.add_argument("--seed", type=int, default=20261206)
    parser.add_argument("--quantize-step", type=float, default=0.)
    args = parser.parse_args()
    if args.samples_per_pose < 1000:
        parser.error("At least 1000 samples per pose are required.")
    report = evaluate(args.output, args.samples_per_pose, seed=args.seed,
                      quantization_step=args.quantize_step)
    scores = report["heldOutPoseComparison"]
    print(json.dumps({"output": str(args.output),
                      "heldOutNll": {name: scores[key]["meanNllNatsPerPixel"]
                                     for name, key in (
                                         ("binned", "conditionalBinnedGgd"),
                                         ("projected", "projectedSmoothSplineGgd"),
                                         ("joint", "jointSmoothSplineGgd"),
                                         ("intensityOnly", "intensityOnlyGgd"))},
                      "runtimeSeconds": report["runtimeSeconds"]}, indent=2))


if __name__ == "__main__":
    main()
