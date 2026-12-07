#!/usr/bin/env python3
"""Summarize matched direct-alignment fits across fixed renderer blur values."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_reports(paths):
    rows = []
    for path in paths:
        path = Path(path).expanduser().resolve()
        report = json.loads(path.read_text())
        if report.get("renderSigmaPx") is None:
            raise ValueError(f"Fit has no fixed renderer blur sigma: {path}")
        response_model = report.get("viewResponseModel") or {}
        rows.append({
            "fitPath": str(path),
            "sourceDataset": report.get("sourceDataset"),
            "renderSigmaPx": float(report["renderSigmaPx"]),
            "renderFwhmPx": float(report["renderFwhmPx"]),
            "trainingPoses": report["trainingPoses"],
            "heldOutPoses": report["heldOutPoses"],
            "selectedBands": report.get("selectedBands"),
            "sampleStride": report.get("sampleStride"),
            "fitPoses": report.get("fitPoses"),
            "viewResponseModelName": response_model.get("name"),
            "optimizerBackend": report.get("optimizerBackend"),
            "optimizerThreads": (report.get("nativeOptimizer") or {}).get("numThreads"),
            "iterations": (report.get("nativeOptimizer") or {}).get("iterations"),
            "elapsedSeconds": report["elapsedSeconds"],
            "trainingPhotometricRmsCode": report["finalRmsCode"],
            "heldOutPatternRmsCode": report["finalHeldOutSmoothRmsCode"],
            "heldOutPoseRmsCode": report["finalHeldOutPoseRmsCode"],
            "trainingGridPooledRmsPx": report["finalTrainingOverlayGridError"]["pooledRmsPx"],
            "trainingGridWorstPoseRmsPx": report["finalTrainingOverlayGridError"]["worstPoseRmsPx"],
            "heldOutGridPooledRmsPx": report["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"],
            "heldOutGridWorstPoseRmsPx": report["finalHeldOutPoseOverlayGridError"]["worstPoseRmsPx"],
        })
    rows.sort(key=lambda row: row["renderSigmaPx"])
    if not rows:
        raise ValueError("At least one fit report is required.")
    reference = rows[0]
    for row in rows[1:]:
        for key in ("sourceDataset", "trainingPoses", "heldOutPoses", "selectedBands",
                    "sampleStride", "fitPoses", "viewResponseModelName",
                    "optimizerBackend", "optimizerThreads"):
            if row[key] != reference[key]:
                raise ValueError(f"Fit reports differ in {key}: {reference['fitPath']} vs {row['fitPath']}")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fits", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = load_reports(args.fits)
    args.output = args.output.expanduser().resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "monitor-render-blur-sweep/v1",
        "rows": rows,
        "validation": {
            "trainingPoses": rows[0]["trainingPoses"],
            "heldOutPoses": rows[0]["heldOutPoses"],
            "optimizerBackend": rows[0]["optimizerBackend"],
            "optimizerThreads": rows[0]["optimizerThreads"],
            "fixedAcrossRuns": ["source dataset", "view-response model", "selected bands",
                                "sample stride", "fit pose mode", "optimizer backend",
                                "thread count", "pose split"],
            "configuredMaxCeresIterations": 8,
            "note": "The 0.776 px case is a cross-mode transfer diagnostic from 720p240; the direct dataset is resized full-resolution still capture.",
        },
    }
    json_path = args.output.with_suffix(".json")
    json_path.write_text(json.dumps(payload, indent=2) + "\n")

    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    x = [row["renderSigmaPx"] for row in rows]
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.7), constrained_layout=True)
    for key, label in (("trainingPhotometricRmsCode", "Training"),
                       ("heldOutPatternRmsCode", "Held-out pattern"),
                       ("heldOutPoseRmsCode", "Held-out pose")):
        axes[0].plot(x, [row[key] for row in rows], marker="o", label=label)
    axes[0].set(title="Image residual RMS", xlabel="Renderer sigma (px)", ylabel="RMS (camera codes)")
    axes[0].legend(frameon=False)
    for key, label in (("heldOutGridPooledRmsPx", "Pooled"),
                       ("heldOutGridWorstPoseRmsPx", "Worst pose")):
        axes[1].plot(x, [row[key] for row in rows], marker="o", label=label)
    axes[1].set(title="Held-out marker-grid displacement", xlabel="Renderer sigma (px)", ylabel="RMS (px)")
    axes[1].legend(frameon=False)
    axes[2].plot(x, [row["elapsedSeconds"] for row in rows], marker="o", color="#a44a3f")
    axes[2].set(title="Optimization runtime", xlabel="Renderer sigma (px)", ylabel="Wall time (s)")
    for axis in axes:
        axis.grid(True, alpha=.25)
    fig.suptitle("Matched Ceres blur sweep · 11 training poses, 4 held-out poses · 4 threads")
    fig.savefig(args.output, dpi=160)
    plt.close(fig)
    print(json.dumps({"plot": str(args.output), "summary": str(json_path),
                      "runCount": len(rows)}, indent=2))


if __name__ == "__main__":
    main()
