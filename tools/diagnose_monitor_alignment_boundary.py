#!/usr/bin/env python3
"""Measure direct-alignment residual energy near the projected monitor boundary."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

try:
    from .serve_monitor_alignment_viewer import Review
except ImportError:
    from serve_monitor_alignment_viewer import Review


REGIONS = ("outside-0-2", "outside-2-4", "outside-4-8", "outside-8-plus",
           "inside-0-2", "inside-2-4", "inside-4-8", "inside-8-16",
           "inside-16-plus")


def diagnose(dataset: Path, fit: Path):
    review = Review(dataset, fit)
    iteration = len(review.iterations) - 1
    totals = {name: {"pixels": 0, "squared": 0.0, "abs": 0.0,
                     "scoredPixels": 0, "scoredSquared": 0.0} for name in REGIONS}
    for (pose, pattern), row in review.rows.items():
        measured = review._measurement(pose, pattern)
        prediction = review.prediction(pose, pattern, iteration)
        squared = np.square(measured - prediction, dtype=np.float64)
        absolute = np.abs(measured - prediction)
        support = review._mask(pose)
        inside_distance = cv2.distanceTransform(support.astype(np.uint8), cv2.DIST_L2, 3)
        outside_distance = cv2.distanceTransform((~support).astype(np.uint8), cv2.DIST_L2, 3)
        regions = ((~support) & (outside_distance < 2),
                   (~support) & (outside_distance >= 2) & (outside_distance < 4),
                   (~support) & (outside_distance >= 4) & (outside_distance < 8),
                   (~support) & (outside_distance >= 8),
                   support & (inside_distance < 2),
                   support & (inside_distance >= 2) & (inside_distance < 4),
                   support & (inside_distance >= 4) & (inside_distance < 8),
                   support & (inside_distance >= 8) & (inside_distance < 16),
                   support & (inside_distance >= 16))
        for name, region in zip(REGIONS, regions):
            scored = region & support
            item = totals[name]
            item["pixels"] += int(region.sum())
            item["squared"] += float(squared[region].sum())
            item["abs"] += float(absolute[region].sum())
            item["scoredPixels"] += int(scored.sum())
            item["scoredSquared"] += float(squared[scored].sum())
    report = {"dataset": str(dataset), "fit": str(fit), "captures": len(review.rows),
              "scoringMaskSource": review.dataset.get("scoringMaskSource", "legacy-truth-intersection"),
              "regions": {name: {"pixels": item["pixels"],
                                 "rmsCode": float(np.sqrt(item["squared"] / item["pixels"]))
                                 if item["pixels"] else None,
                                 "meanAbsCode": item["abs"] / item["pixels"] if item["pixels"] else None,
                                 "scoredPixels": item["scoredPixels"],
                                 "scoredRmsCode": float(np.sqrt(item["scoredSquared"] /
                                                                 item["scoredPixels"]))
                                 if item["scoredPixels"] else None}
                          for name, item in totals.items()}}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = diagnose(args.dataset, args.fit)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
