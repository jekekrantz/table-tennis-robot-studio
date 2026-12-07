"""Compare a tensor-spline conditional GGD candidate with the binned baseline."""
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
    _fit_smooth_ggd_table,
    compare_noise_conditioning_models,
)


def evaluate(output: Path) -> dict:
    started = perf_counter()
    rng = np.random.default_rng(20261205)
    intensity_bins = (0, 2, 4, 5)
    gradient_values = (-0.5, 0.0, 0.5)
    features, gx_values, gy_values, residuals, poses = [], [], [], [], []
    truth = {}
    for intensity in intensity_bins:
        for gx_bin, gx in enumerate(gradient_values):
            for gy_bin, gy in enumerate(gradient_values):
                alpha = 1.0 + 0.6 * intensity + 0.6 * abs(gx) + 0.4 * abs(gy) + 0.4 * gx * gy
                beta = 0.9 + 0.18 * intensity + 0.35 * gx - 0.25 * gy + 0.25 * gx * gy
                truth[(intensity, gx_bin, gy_bin)] = (alpha, beta)
                for pose in range(4):
                    samples = gennorm.rvs(beta, loc=0.1, scale=alpha, size=300,
                                          random_state=rng)
                    features.extend([[intensity, gx_bin, gy_bin]] * len(samples))
                    gx_values.extend([gx] * len(samples))
                    gy_values.extend([gy] * len(samples))
                    residuals.extend(samples)
                    poses.extend([pose] * len(samples))

    features = np.asarray(features, dtype=np.int32)
    gx_values = np.asarray(gx_values, dtype=np.float64)
    gy_values = np.asarray(gy_values, dtype=np.float64)
    residuals = np.asarray(residuals, dtype=np.float64)
    poses = np.asarray(poses, dtype=np.int32)
    comparison = compare_noise_conditioning_models(
        features, gx_values, gy_values, residuals, poses, minimum=100)
    grid = _fit_ggd_cells(features, residuals, minimum=500, quantization_step=1.0)
    counts = np.zeros(grid.shape[:3], dtype=np.int64)
    np.add.at(counts, tuple(features.T), 1)
    smooth = _fit_smooth_ggd_table(grid, counts, smoothness=0.05)
    cell_keys = np.asarray(list(truth), dtype=np.int32)
    cell_intensity = (cell_keys[:, 0] + 0.5) * 256.0 / grid.shape[0]
    cell_gx = np.asarray(gradient_values)[cell_keys[:, 1]]
    cell_gy = np.asarray(gradient_values)[cell_keys[:, 2]]
    _, smooth_alpha, smooth_beta = _evaluate_smooth_ggd_table(
        smooth, cell_intensity, cell_gx, cell_gy)
    binned_alpha = np.asarray([grid[tuple(cell)][1] for cell in cell_keys])
    binned_beta = np.asarray([grid[tuple(cell)][2] for cell in cell_keys])
    true_alpha = np.asarray([truth[tuple(cell)][0] for cell in cell_keys])
    true_beta = np.asarray([truth[tuple(cell)][1] for cell in cell_keys])

    def errors(estimate, expected):
        absolute = np.abs(np.asarray(estimate) - np.asarray(expected))
        return {"medianAbsoluteError": float(np.median(absolute)),
                "p95AbsoluteError": float(np.quantile(absolute, 0.95)),
                "maximumAbsoluteError": float(np.max(absolute))}

    models = comparison["models"]
    report = {
        "schema": "monitor-smooth-ggd-synthetic-validation/v1",
        "date": "2026-12-05",
        "sourceTest": "tools/test_monitor_photometric_models.py::test_conditional_ggd_recovers_intensity_and_signed_xy_gradient_scale_and_shape",
        "command": "tools/project-env run python tools/evaluate_smooth_monitor_ggd.py",
        "fixture": {"seed": 20261205, "poses": 4, "intensityBins": list(intensity_bins),
                    "signedGradientValues": list(gradient_values), "samplesPerPoseCell": 300,
                    "totalSamples": int(len(residuals)),
                    "locationCode": 0.1,
                    "alphaFormula": "1 + 0.6*Ibin + 0.6*abs(gx) + 0.4*abs(gy) + 0.4*gx*gy",
                    "betaFormula": "0.9 + 0.18*Ibin + 0.35*gx - 0.25*gy + 0.25*gx*gy"},
        "smoothCandidate": {"representation": smooth["representation"],
                            "fitMethod": smooth["fitDiagnostics"]["method"],
                            "smoothness": smooth["fitDiagnostics"]["smoothness"],
                            "basisCounts": smooth["basis"]["counts"],
                            "basisDegrees": smooth["basis"]["degrees"],
                            "coefficientCountPerParameter": int(np.prod(smooth["basis"]["counts"]))},
        "fullDataParameterRecovery": {
            "binned": {"alpha": errors(binned_alpha, true_alpha),
                       "beta": errors(binned_beta, true_beta)},
            "smoothSpline": {"alpha": errors(smooth_alpha, true_alpha),
                             "beta": errors(smooth_beta, true_beta)}},
        "heldOutPoseModelComparison": {
            "split": comparison["split"],
            "sharedSupportSamples": comparison["sharedHeldOutSupport"]["samples"],
            "candidateSamples": comparison["sharedHeldOutSupport"]["candidateSamples"],
            "sharedSupportFraction": comparison["sharedHeldOutSupport"]["fraction"],
            "binnedConditionalGgd": models["conditional-signed-gradient-GGD"],
            "smoothTensorSplineGgd": models["smooth-tensor-spline-GGD"],
            "intensityOnlyGgd": models["intensity-only-GGD"],
            "folds": comparison["poseFolds"]},
        "runtimeSeconds": float(perf_counter() - started),
        "interpretation": "Synthetic software experiment only. The spline covers all held-out predictors but is slightly worse than the full conditional binned table on common support; it still beats the intensity-only GGD. Keep the table as production default until more data or a better regularizer improves held-out NLL.",
        "limitations": ["No physical photometric clips or camera capture are used.",
                        "Cell likelihoods are full normalized quantized GGD fits; the spline is a weighted smooth projection of cell MLEs, not a joint penalized sample-level maximum-likelihood fit.",
                        "Only four synthetic poses and one fixed smoothness value are evaluated; no clip-level bootstrap is available."],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(
        "artifacts/monitor-calibration/synthetic-smooth-ggd-20261205/validation.json"))
    args = parser.parse_args()
    report = evaluate(args.output)
    print(json.dumps({"output": str(args.output),
                      "heldOutNll": report["heldOutPoseModelComparison"],
                      "runtimeSeconds": report["runtimeSeconds"]}, indent=2))


if __name__ == "__main__":
    main()
