#!/usr/bin/env python3
"""Summarize matched direct-fit exposure holdout runs and plot their KPIs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def summarize(no_angle_fit: Path, angle_fit: Path, dataset_path: Path, output_prefix: Path):
    no_angle_fit, angle_fit, dataset_path, output_prefix = map(
        lambda value: Path(value).resolve(),
        (no_angle_fit, angle_fit, dataset_path, output_prefix))
    fits = {"withoutLocalAngle": json.loads(no_angle_fit.read_text()),
            "withLocalAngle": json.loads(angle_fit.read_text())}
    dataset = json.loads(dataset_path.read_text())
    split = {key: fits["withoutLocalAngle"].get(key)
             for key in ("trainingPoses", "heldOutPoses")}
    if any(fits["withLocalAngle"].get(key) != value for key, value in split.items()):
        raise ValueError("The two optimizer fits use different pose splits.")
    exposure = dataset["exposureHoldoutCapturePreparation"]
    rows = {}
    for label, fit in fits.items():
        held = fit.get("heldOutExposureIso")
        if not held or held.get("captureCount") != len(exposure["selectedTrainingPoses"]):
            raise ValueError(f"{label} does not contain the expected exposure holdout rows.")
        rows[label] = {
            "trainingImageRmsCodes": fit["finalRmsCode"],
            "wholePoseHeldOutImageRmsCodes": fit["finalHeldOutPoseRmsCode"],
            "exposureHeldOutRmsCodes": held["finalRmsCode"],
            "exposureHeldOutBiasCodes": held["finalBiasCode"],
            "exposureHeldOutCaptureCount": held["captureCount"],
            "trainingGridPooledRmsPx": fit["finalTrainingOverlayGridError"]["pooledRmsPx"],
            "trainingGridWorstPoseRmsPx": fit["finalTrainingOverlayGridError"]["worstPoseRmsPx"],
            "wholePoseGridPooledRmsPx": fit["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"],
            "wholePoseGridWorstPoseRmsPx": fit["finalHeldOutPoseOverlayGridError"]["worstPoseRmsPx"],
            "elapsedSeconds": fit["elapsedSeconds"],
            "optimizerStatus": fit["optimizerStatus"],
            "intrinsics": fit["fittedCameraParameters"],
        }
    report = {
        "schema": "monitor-direct-matched-exposure-holdout-comparison/v1",
        "dataset": str(dataset_path),
        "noAngleFit": str(no_angle_fit),
        "angleFit": str(angle_fit),
        "trainingPoses": split["trainingPoses"],
        "heldOutPoses": split["heldOutPoses"],
        "exposureHoldout": exposure,
        "results": rows,
        "limitations": [
            "The exposure holdout contains one center H.264 frame per pose and is not noise-model data.",
            "The held-out profile reuses the trained photometric response because exposureTimeNs * ISO matches the training profile.",
            "Marker grid error is relative to marker-derived reference poses, not independent physical truth.",
            "The Ceres runs reached the configured iteration limit and report NO_CONVERGENCE.",
        ],
    }
    output_prefix.parent.mkdir(parents=True, exist_ok=True)
    report_path = output_prefix.with_suffix(".json")
    plot_path = output_prefix.with_suffix(".png")
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    _plot(report, plot_path)
    return report_path, plot_path, report


def _plot(report, output_path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    values = report["results"]
    labels = [("Without angle", "withoutLocalAngle", "#64748b"),
              ("With local angle", "withLocalAngle", "#0f766e")]
    fig, axes = plt.subplots(1, 3, figsize=(12, 4.2))
    x = range(2)
    for label, key, color in labels:
        row = values[key]
        axes[0].bar([i + (-.18 if key == "withoutLocalAngle" else .18) for i in x],
                    [row["exposureHeldOutRmsCodes"],
                     row["wholePoseHeldOutImageRmsCodes"]],
                    width=.34, color=color, label=label)
    axes[0].set_xticks(list(x), ["2 ms / ISO 2000\nheld-out", "Held-out poses"])
    axes[0].set_ylabel("Luma RMS (codes)")
    axes[0].set_title("Image agreement")
    axes[0].legend(frameon=False, fontsize=8)

    metric_names = [("pooled", "wholePoseGridPooledRmsPx"),
                    ("worst pose", "wholePoseGridWorstPoseRmsPx")]
    for label, key, color in labels:
        row = values[key]
        axes[1].bar([i + (-.18 if key == "withoutLocalAngle" else .18)
                     for i in range(2)],
                    [row[name] for _, name in metric_names], width=.34,
                    color=color, label=label)
    axes[1].set_xticks([0, 1], [name for name, _ in metric_names])
    axes[1].set_ylabel("Grid RMS (px)")
    axes[1].set_title("Marker-relative geometry")

    for label, key, color in labels:
        axes[2].bar(label, values[key]["elapsedSeconds"], color=color)
    axes[2].set_ylabel("Seconds")
    axes[2].set_title("Ceres runtime")
    for axis in axes:
        axis.grid(axis="y", alpha=.22)
        axis.set_axisbelow(True)
    fig.suptitle("Direct fit: matched exposure-product holdout")
    fig.text(.5, .01, "11 training poses; 6 whole-pose holdouts; 11 exposure holdouts; 4 ms × ISO 1000 = 2 ms × ISO 2000",
             ha="center", fontsize=8)
    fig.tight_layout(rect=(0, .06, 1, .94))
    fig.savefig(output_path, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("no_angle_fit", type=Path)
    parser.add_argument("angle_fit", type=Path)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report_path, plot_path, report = summarize(
        args.no_angle_fit, args.angle_fit, args.dataset, args.output)
    print(json.dumps({
        "report": str(report_path), "plot": str(plot_path),
        "withoutLocalAngle": report["results"]["withoutLocalAngle"],
        "withLocalAngle": report["results"]["withLocalAngle"],
    }, indent=2))


if __name__ == "__main__":
    main()
