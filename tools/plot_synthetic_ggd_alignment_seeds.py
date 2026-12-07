#!/usr/bin/env python3
"""Plot held-out conditional-GGD alignment changes across synthetic seeds."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np


def plot(summary_path: Path, output_path: Path):
    summary = json.loads(summary_path.read_text())
    rows = summary["seeds"]
    labels = [str(row["seed"]) for row in rows]
    x = np.arange(len(rows), dtype=np.float64)
    nll = np.asarray([
        row["samePoseHeldOutPatterns"]["nllDeltaGgdMinusLeastSquares"]
        for row in rows])
    rms = np.asarray([
        row["samePoseHeldOutPatterns"]["rmsDeltaGgdMinusLeastSquaresCode"]
        for row in rows])
    ls_time = np.asarray([row["runtime"]["leastSquaresSeconds"] for row in rows])
    ggd_time = np.asarray([row["runtime"]["ggdSeconds"] for row in rows])

    fig, axes = plt.subplots(1, 3, figsize=(13.2, 4.1), constrained_layout=True)
    comparisons = [
        (axes[0], nll, "Held-out pattern NLL", "GGD − least squares (nats / observation)"),
        (axes[1], rms, "Held-out pattern RMS", "GGD − least squares (8-bit codes)"),
    ]
    for axis, values, title, ylabel in comparisons:
        colors = np.where(values < 0, "#188977", "#c56842")
        axis.bar(x, values, color=colors, width=.62)
        axis.axhline(0., color="#333333", linewidth=1)
        axis.set_xticks(x, labels)
        axis.set_title(title)
        axis.set_ylabel(ylabel)
        axis.grid(axis="y", alpha=.22)
        axis.set_axisbelow(True)
    axes[0].text(.02, .97, "Lower favors GGD", transform=axes[0].transAxes,
                 va="top", fontsize=9, color="#444444")
    axes[1].text(.02, .97, "Lower favors GGD", transform=axes[1].transAxes,
                 va="top", fontsize=9, color="#444444")
    width = .34
    axes[2].bar(x - width / 2, ls_time, width, label="Least squares", color="#4c78a8")
    axes[2].bar(x + width / 2, ggd_time, width, label="Conditional GGD", color="#f2a541")
    axes[2].set_xticks(x, labels)
    axes[2].set_title("Fit runtime")
    axes[2].set_ylabel("Seconds (8 Ceres threads)")
    axes[2].grid(axis="y", alpha=.22)
    axes[2].set_axisbelow(True)
    axes[2].legend(frameon=False, fontsize=9)
    title = ("Estimated intensity and signed-gradient GGD noise"
             if summary.get("schema") == "estimated-synthetic-ggd-alignment-summary/v1"
             else "Known intensity and signed-gradient GGD noise")
    fig.suptitle(title, fontsize=13)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=160, facecolor="white")
    plt.close(fig)
    return output_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(plot(args.summary, args.output).resolve())


if __name__ == "__main__":
    main()
