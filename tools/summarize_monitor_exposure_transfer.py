#!/usr/bin/env python3
"""Summarize measured per-level response across recorded exposure/ISO pairs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np


def summarize(report_paths, output_prefix):
    inputs = [json.loads(Path(path).read_text()) for path in report_paths]
    if not inputs:
        raise ValueError("At least one exposure transfer report is required.")
    pose_sets = [{int(row["pose"]) for row in report["perPose"]} for report in inputs]
    if any(poses != pose_sets[0] for poses in pose_sets[1:]):
        raise ValueError("Exposure transfer reports do not cover the same physical poses.")
    report_rows = []
    for report in inputs:
        train = report["trainingExposureIso"]
        heldout = report["heldOutExposureIso"]
        pair = {
            "label": f"{train['exposureTimeNs']/1e6:g} ms / ISO {train['iso']} → "
                     f"{heldout['exposureTimeNs']/1e6:g} ms / ISO {heldout['iso']}",
            "trainingExposureIso": train,
            "heldOutExposureIso": heldout,
            "matchedExposureProduct": report["matchedExposureProduct"],
            "poseCount": report["poseCount"],
            "summary": report["summary"],
            "perPose": report["perPose"],
        }
        report_rows.append(pair)
    code_levels = ["0", "128", "235", "255"]
    report = {
        "schema": "monitor-exposure-transfer-multisetting-summary/v1",
        "poseIds": sorted(pose_sets[0]),
        "sourceReports": [str(Path(path).resolve()) for path in report_paths],
        "exposurePairs": report_rows,
        "method": "Per-pose medians over common sensor pixels whose exact target images both contain each displayed code.",
        "limitations": [
            "Each setting uses one center H.264 frame per pose; the result does not estimate temporal noise.",
            "The exposure/ISO values come from the capture manifest, while AE and AWB are unlocked.",
            "Black and clipped white code supports fewer distinct marker shapes than gray and near-white; support counts are reported by target code.",
        ],
    }
    output_prefix = Path(output_prefix).resolve()
    output_prefix.parent.mkdir(parents=True, exist_ok=True)
    json_path, png_path = output_prefix.with_suffix(".json"), output_prefix.with_suffix(".png")
    json_path.write_text(json.dumps(report, indent=2) + "\n")
    _plot(report, code_levels, png_path)
    return json_path, png_path, report


def _plot(report, code_levels, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    pairs = report["exposurePairs"]
    colors = ["#64748b", "#0f766e", "#7c3aed", "#d97706"]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    for index, pair in enumerate(pairs):
        summary = pair["summary"]["byTargetCode"]
        x, y, low, high = [], [], [], []
        for code in code_levels:
            point = summary[code]
            if point["medianLumaDifferenceCodes"] is None:
                continue
            x.append(int(code))
            y.append(point["medianLumaDifferenceCodes"])
            low.append(point["p10P90LumaDifferenceCodes"][0])
            high.append(point["p10P90LumaDifferenceCodes"][1])
        axes[0].errorbar(x, y, yerr=[np.asarray(y)-low, np.asarray(high)-y],
                         marker="o", capsize=3, color=colors[index % len(colors)],
                         label=pair["label"])
    axes[0].axhline(0, color="#555", lw=1)
    axes[0].set(xlabel="Displayed target code", ylabel="Held-out − training luma (codes)",
                title="Exposure transfer by intensity")
    axes[0].legend(frameon=False, fontsize=8)

    channel_names = ["B", "G", "R"]
    offsets = np.linspace(-.24, .24, max(1, len(pairs)))
    for index, (pair, offset) in enumerate(zip(pairs, offsets)):
        med = np.asarray(pair["summary"]["byTargetCode"]["128"]["medianBGRRatio"])
        positions = np.arange(3) + offset
        axes[1].bar(positions, med, width=min(.7/len(pairs), .23),
                    color=colors[index % len(colors)], label=pair["label"])
    axes[1].axhline(1, color="#555", lw=1)
    axes[1].set_xticks(np.arange(3), channel_names)
    axes[1].set(xlabel="Camera channel", ylabel="Held-out / training median at code 128",
                title="Mid-gray channel transfer")
    axes[1].legend(frameon=False, fontsize=8)
    for axis in axes:
        axis.grid(axis="y", alpha=.22)
        axis.set_axisbelow(True)
    pose_ids = ", ".join(map(str, report["poseIds"]))
    fig.suptitle("Recorded fast-exposure response across paired settings")
    fig.text(.5, .01, f"17 physical poses ({pose_ids}); bands show 10th–90th percentile across pose medians",
             ha="center", fontsize=8)
    fig.tight_layout(rect=(0, .06, 1, .94))
    fig.savefig(path, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    json_path, png_path, report = summarize(args.reports, args.output)
    print(json.dumps({
        "report": str(json_path), "plot": str(png_path),
        "pairs": [{"label": row["label"],
                   "byTargetCode": row["summary"]["byTargetCode"]}
                  for row in report["exposurePairs"]],
    }, indent=2))


if __name__ == "__main__":
    main()
