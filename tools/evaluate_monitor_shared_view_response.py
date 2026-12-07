#!/usr/bin/env python3
"""Cross-validate a shared view-angle photometric response on monitor captures."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np

try:
    from .serve_monitor_alignment_viewer import Review
    from .monitor_view_response import center_view_cosine
except ImportError:
    from serve_monitor_alignment_viewer import Review
    from monitor_view_response import center_view_cosine


def _view_cosine(review: Review, pose: int) -> float:
    parameters = review.fit["fittedPoseParameters"].get(str(pose))
    if parameters is None:
        parameters = review.fit["initialPoseParameters"][str(pose)]
    return center_view_cosine(parameters["rotationVector"],
                              parameters["translationVector"])


def _fit_affine(review: Review, pose: int, patterns, iteration: int):
    sources, targets = [], []
    for (row_pose, pattern), row in review.rows.items():
        if row_pose != pose or pattern not in patterns:
            continue
        expected = review.prediction(pose, pattern, iteration, "global").astype(np.float64)
        observed = review._measurement(pose, pattern).astype(np.float64)
        support = review._mask(pose)
        valid = support & (expected > 4) & (expected < 251) & (observed > 4) & (observed < 251)
        if np.any(valid):
            sources.append(expected[valid])
            targets.append(observed[valid])
    if not sources:
        return None
    x, y = np.concatenate(sources), np.concatenate(targets)
    design = np.column_stack((x, np.ones_like(x)))
    gain, offset = np.linalg.lstsq(design, y, rcond=None)[0]
    return {"gain": float(np.clip(gain, 0.1, 3.0)),
            "offsetCode": float(np.clip(offset, -128.0, 128.0)),
            "pixels": int(len(x)), "patterns": list(patterns)}


def _normalized_polyfit(cosines, values, degree):
    center = float(np.mean(cosines))
    scale = float(np.std(cosines))
    if scale < 1e-6:
        scale = 1.0
    normalized = (np.asarray(cosines) - center) / scale
    degree = min(int(degree), len(normalized) - 1)
    coefficients = np.polynomial.polynomial.polyfit(normalized, values, degree)
    return coefficients, center, scale


def _loo_error(cosines, values, degree):
    errors = []
    for index in range(len(cosines)):
        keep = np.arange(len(cosines)) != index
        coefficients, center, scale = _normalized_polyfit(
            cosines[keep], values[keep], degree)
        prediction = np.polynomial.polynomial.polyval(
            (cosines[index] - center) / scale, coefficients)
        errors.append(float(prediction - values[index]))
    return float(np.sqrt(np.mean(np.square(errors))))


def evaluate(dataset_path: Path, fit_path: Path, maximum_degree=2):
    review = Review(dataset_path, fit_path)
    # The report's local per-pose affine terms are the within-pose reference.
    # Clear them so this evaluation compares raw predictions before applying a
    # response model inferred only from the training physical poses.
    review.local_photometric_by_pose.clear()
    iteration = len(review.iterations) - 1
    training_poses = list(map(int, review.fit["trainingPoses"]))
    heldout_poses = list(map(int, review.fit["heldOutPoses"]))
    training_coefficients = {}
    for pose in training_poses:
        training_ids = [pattern for (row_pose, pattern) in review.rows
                        if row_pose == pose and pattern.endswith(("texture-01", "texture-02"))]
        affine = _fit_affine(review, pose, training_ids, iteration)
        if affine is not None:
            affine["viewCosine"] = _view_cosine(review, pose)
            training_coefficients[str(pose)] = affine
    if len(training_coefficients) < 3:
        raise ValueError("Need at least three training poses with usable texture captures.")

    training_rows = [(int(pose), row) for pose, row in training_coefficients.items()]
    cosines = np.asarray([row["viewCosine"] for _, row in training_rows])
    gains = np.asarray([row["gain"] for _, row in training_rows])
    offsets = np.asarray([row["offsetCode"] for _, row in training_rows])
    shared = {}
    for gain_degree in range(maximum_degree + 1):
        gain_coefficients, angle_center, angle_scale = _normalized_polyfit(
            cosines, gains, gain_degree)
        for offset_degree in range(maximum_degree + 1):
            offset_coefficients, _, _ = _normalized_polyfit(
                cosines, offsets, offset_degree)
            name = f"gain{gain_degree}_offset{offset_degree}"
            shared[name] = {
                "gainDegree": gain_degree, "offsetDegree": offset_degree,
                "gainPolynomialLowToHigh": gain_coefficients.tolist(),
                "offsetPolynomialLowToHigh": offset_coefficients.tolist(),
                "viewCosineCenter": angle_center,
                "viewCosineScale": angle_scale,
                "trainingLeaveOnePoseOutGainRmse": _loo_error(cosines, gains, gain_degree),
                "trainingLeaveOnePoseOutOffsetRmseCode": _loo_error(cosines, offsets, offset_degree),
                "heldOutPoses": {},
            }

    pooled = {name: {"sumSquaredRaw": 0.0, "sumSquaredCorrected": 0.0,
                     "sumRaw": 0.0, "sumCorrected": 0.0, "pixels": 0}
              for name in shared}
    for pose in heldout_poses:
        cosine = _view_cosine(review, pose)
        local = next((item for item in review.fit.get("heldOutPoseLocalRefinements", [])
                      if int(item["pose"]) == pose), None)
        local_affine = local.get("photometricAffine") if local else None
        pose_rows = [(pattern, row) for (row_pose, pattern), row in review.rows.items()
                     if row_pose == pose]
        for degree, model in shared.items():
            normalized_cosine = ((cosine - model["viewCosineCenter"]) /
                                 model["viewCosineScale"])
            gain = float(np.clip(np.polynomial.polynomial.polyval(
                normalized_cosine, model["gainPolynomialLowToHigh"]), 0.1, 3.0))
            offset = float(np.clip(np.polynomial.polynomial.polyval(
                normalized_cosine, model["offsetPolynomialLowToHigh"]), -128.0, 128.0))
            per_pose = {"viewCosine": cosine, "gain": gain, "offsetCode": offset,
                        "patterns": {}}
            for pattern, _row in pose_rows:
                expected = review.prediction(pose, pattern, iteration, "global").astype(np.float64)
                observed = review._measurement(pose, pattern).astype(np.float64)
                support = review._mask(pose)
                valid = support & (expected > 4) & (expected < 251) & (observed > 4) & (observed < 251)
                if not np.any(valid):
                    continue
                raw = observed[valid] - expected[valid]
                corrected = observed[valid] - np.clip(gain * expected[valid] + offset, 0, 255)
                metrics = {"pixels": int(valid.sum()),
                           "rawRmsCode": float(np.sqrt(np.mean(raw * raw))),
                           "sharedResponseRmsCode": float(np.sqrt(np.mean(corrected * corrected))),
                           "rawBiasCode": float(np.mean(raw)),
                           "sharedResponseBiasCode": float(np.mean(corrected))}
                if local_affine:
                    local_predicted = np.clip(
                        local_affine["gain"] * expected + local_affine["offsetCode"], 0, 255)
                    local_residual = observed[valid] - local_predicted[valid]
                    metrics["withinPoseAffineRmsCode"] = float(
                        np.sqrt(np.mean(local_residual * local_residual)))
                per_pose["patterns"][pattern] = metrics
                aggregate = pooled[degree]
                aggregate["sumSquaredRaw"] += float(np.sum(raw * raw))
                aggregate["sumSquaredCorrected"] += float(np.sum(corrected * corrected))
                aggregate["sumRaw"] += float(np.sum(raw))
                aggregate["sumCorrected"] += float(np.sum(corrected))
                aggregate["pixels"] += int(raw.size)
            model["heldOutPoses"][str(pose)] = per_pose

    for name, aggregate in pooled.items():
        count = aggregate.pop("pixels")
        model = shared[name]
        model["pooledHeldOut"] = {
            "pixels": count,
            "rawRmsCode": float(np.sqrt(aggregate.pop("sumSquaredRaw") / count)),
            "sharedResponseRmsCode": float(np.sqrt(aggregate.pop("sumSquaredCorrected") / count)),
            "rawBiasCode": aggregate.pop("sumRaw") / count,
            "sharedResponseBiasCode": aggregate.pop("sumCorrected") / count,
        }

    exposure_profiles = sorted({row.get("processingProfileId") for row in review.dataset["captures"]})
    return {"schema": "monitor-shared-view-response-evaluation/v1",
            "dataset": str(dataset_path.resolve()), "fit": str(fit_path.resolve()),
            "trainingPoses": training_poses, "heldOutPoses": heldout_poses,
            "exposureProfiles": exposure_profiles,
            "exposureNote": ("Only one exposure/ISO profile is present; exposure dependence is not testable."
                             if len(exposure_profiles) == 1 else None),
            "trainingAffineByPose": training_coefficients,
            "sharedResponseModels": shared}


def save_plot(report, plot_path: Path):
    cache_dir = Path("/tmp/monitor-calibration-matplotlib")
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_dir))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    training = report["trainingAffineByPose"]
    x_train = np.asarray([item["viewCosine"] for item in training.values()])
    gain_train = np.asarray([item["gain"] for item in training.values()])
    offset_train = np.asarray([item["offsetCode"] for item in training.values()])
    local_fit = {int(item["pose"]): item for item in
                 json.loads(Path(report["fit"]).read_text()).get(
                     "heldOutPoseLocalRefinements", [])}
    heldout = report["sharedResponseModels"]["gain0_offset1"]["heldOutPoses"]
    x_line = np.linspace(min(x_train.min(), min(item["viewCosine"] for item in heldout.values())) - 0.01,
                         max(x_train.max(), max(item["viewCosine"] for item in heldout.values())) + 0.01, 200)
    model = report["sharedResponseModels"]["gain0_offset1"]
    normalized_line = (x_line - model["viewCosineCenter"]) / model["viewCosineScale"]
    gain_line = np.polynomial.polynomial.polyval(
        normalized_line, model["gainPolynomialLowToHigh"])
    offset_line = np.polynomial.polynomial.polyval(
        normalized_line, model["offsetPolynomialLowToHigh"])

    figure, axes = plt.subplots(2, 1, figsize=(9, 7), sharex=True, constrained_layout=True)
    axes[0].scatter(x_train, gain_train, color="#1769aa", label="Training pose fits")
    axes[0].plot(x_line, gain_line, color="#1769aa", label="Shared constant gain")
    axes[1].scatter(x_train, offset_train, color="#1769aa", label="Training pose fits")
    axes[1].plot(x_line, offset_line, color="#1769aa", label="Shared linear black offset")
    for pose, local in local_fit.items():
        item = local.get("photometricAffine")
        if item is None:
            continue
        cosine = heldout[str(pose)]["viewCosine"]
        axes[0].scatter(cosine, item["gain"], facecolors="none", edgecolors="#d97706",
                        marker="o", s=70, label="Held-out pose fit" if pose == min(local_fit) else None)
        axes[1].scatter(cosine, item["offsetCode"], facecolors="none", edgecolors="#d97706",
                        marker="o", s=70, label=None)
        axes[0].annotate(f"P{pose}", (cosine, item["gain"]), xytext=(4, 4),
                         textcoords="offset points", fontsize=8)
        axes[1].annotate(f"P{pose}", (cosine, item["offsetCode"]), xytext=(4, 4),
                         textcoords="offset points", fontsize=8)
    axes[0].set_ylabel("Affine gain")
    axes[1].set_ylabel("Black offset (codes)")
    axes[1].set_xlabel("Center-screen incidence cosine")
    axes[0].legend(loc="best")
    axes[1].legend(loc="best")
    axes[0].grid(alpha=0.25)
    axes[1].grid(alpha=0.25)
    figure.suptitle("Cross-pose photometric response · texture-held-out fits")
    plot_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(plot_path, dpi=150)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--max-degree", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plot", type=Path)
    args = parser.parse_args()
    if args.max_degree < 0 or args.max_degree > 4:
        parser.error("--max-degree must be between 0 and 4")
    report = evaluate(args.dataset, args.fit, args.max_degree)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    if args.plot:
        save_plot(report, args.plot)
    print(json.dumps({"output": str(args.output.resolve()),
                      "heldOut": {degree: model["pooledHeldOut"]
                                  for degree, model in report["sharedResponseModels"].items()},
                      "trainingLOO": {degree: {"gainRmse": model["trainingLeaveOnePoseOutGainRmse"],
                                               "offsetRmseCode": model["trainingLeaveOnePoseOutOffsetRmseCode"]}
                                      for degree, model in report["sharedResponseModels"].items()}}))


if __name__ == "__main__":
    main()
