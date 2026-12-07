#!/usr/bin/env python3
"""Score existing synthetic alignment fits under one common GGD model."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import tempfile

import numpy as np

from serve_monitor_alignment_viewer import Review


def _score_split(review, keys, iteration):
    residual_parts = []
    nll_sum = 0.0
    nll_count = 0
    capture_nll = []
    for pose, pattern in keys:
        measured = review._measurement(pose, pattern)
        predicted = review.prediction(pose, pattern, iteration)
        mask = review._mask(pose)
        residual_parts.append((measured - predicted)[mask].astype(np.float32))
        metrics = review.metrics(pose, pattern, iteration, include_likelihood=True)
        nll = metrics.get("conditionalGgdNllNatsPerFrameObservation")
        count = int(metrics.get("conditionalGgdObservations") or 0)
        if nll is not None and count:
            nll_sum += float(nll) * count
            nll_count += count
            capture_nll.append((float(nll), count))
    residual = np.concatenate(residual_parts) if residual_parts else np.empty(0)
    if not residual.size:
        return {"captureCount": 0, "scoredPixelCount": 0}
    return {
        "captureCount": len(keys),
        "scoredPixelCount": int(residual.size),
        "imageRmsCode": float(np.sqrt(np.mean(residual.astype(np.float64) ** 2))),
        "imageBiasCode": float(np.mean(residual)),
        "absoluteResidualP95Code": float(np.quantile(np.abs(residual), .95)),
        "absoluteResidualP99Code": float(np.quantile(np.abs(residual), .99)),
        "ggdNllNatsPerFrameObservation": nll_sum / nll_count if nll_count else None,
        "ggdObservationCount": nll_count,
        "captureMeanGgdNllP10P90": (
            np.quantile([value for value, _ in capture_nll], [.1, .9]).tolist()
            if capture_nll else None),
    }


def _review_for_likelihood_dataset(dataset_dir: Path, fit_path: Path):
    fit_data = json.loads(fit_path.read_text())
    source_dir = Path(fit_data["sourceDataset"]).expanduser().resolve()
    if source_dir == dataset_dir.resolve():
        return Review(dataset_dir, fit_path)
    source_manifest_path = source_dir / "dataset.json"
    scoring_manifest_path = dataset_dir / "dataset.json"
    if not source_manifest_path.is_file() or not scoring_manifest_path.is_file():
        raise ValueError("Cannot verify the source and scoring datasets for likelihood override.")
    source_manifest = json.loads(source_manifest_path.read_text())
    scoring_manifest = json.loads(scoring_manifest_path.read_text())
    source_truth_paths = {
        row.get("captureId"): row.get("truthImagePath")
        for row in source_manifest.get("captures", [])}
    # Allow alternate likelihood tables only when all capture/geometry metadata
    # matches exactly. A synthetic exact-truth reference may be added to an
    # older dataset without changing its observations; captured pixels,
    # targets, masks and measurement images are byte-compared below.
    source_manifest.pop("noiseModelsByProfile", None)
    scoring_manifest.pop("noiseModelsByProfile", None)
    for manifest in (source_manifest, scoring_manifest):
        for row in manifest.get("captures", []):
            row.pop("truthImagePath", None)
    if source_manifest != scoring_manifest:
        raise ValueError(
            "Likelihood override datasets differ beyond noiseModelsByProfile "
            "or the optional exact-truth reference.")
    source_rows = {row.get("captureId"): row for row in source_manifest["captures"]}
    scoring_rows = {row.get("captureId"): row for row in scoring_manifest["captures"]}
    for row in source_manifest["captures"]:
        for key in ("targetPath", "burstPath", "measurementPath", "scoringMaskPath"):
            relative = row.get(key)
            if not relative:
                continue
            original = source_dir / relative
            candidate = dataset_dir / relative
            if (not original.is_file() or not candidate.is_file() or
                    original.stat().st_size != candidate.stat().st_size or
                    original.read_bytes() != candidate.read_bytes()):
                raise ValueError(f"Likelihood override data mismatch for {relative}.")
    for capture_id, row in scoring_rows.items():
        truth_path = row.get("truthImagePath")
        if not truth_path:
            continue
        candidate = dataset_dir / truth_path
        if not candidate.is_file():
            raise ValueError(f"Likelihood override exact-truth reference is missing: {truth_path}.")
        original_truth_path = source_truth_paths.get(capture_id)
        if original_truth_path:
            original = source_dir / original_truth_path
            if (not original.is_file() or
                    original.stat().st_size != candidate.stat().st_size or
                    original.read_bytes() != candidate.read_bytes()):
                raise ValueError(f"Likelihood override exact-truth reference mismatch for {truth_path}.")
    fit_data = copy.deepcopy(fit_data)
    fit_data["sourceDataset"] = str(dataset_dir.resolve())
    with tempfile.TemporaryDirectory(prefix="monitor-ggd-score-") as temp_dir:
        temporary_fit = Path(temp_dir) / "fit.json"
        temporary_fit.write_text(json.dumps(fit_data))
        # Review reads the fit eagerly; it does not retain temporary-file paths.
        return Review(dataset_dir, temporary_fit)


def score(output_dir: Path, *, dataset_dir: Path | None = None,
          output_path: Path | None = None):
    output_dir = output_dir.expanduser().resolve()
    dataset_dir = (output_dir / "dataset" if dataset_dir is None else
                   dataset_dir.expanduser().resolve())
    fits = {}
    fit_paths = sorted(
        (path for path in output_dir.glob("*/fit.json") if path.parent.name != "dataset"),
        key=lambda path: path.parent.name,
    )
    if not fit_paths:
        raise FileNotFoundError(f"No immediate fit.json files found under {output_dir}")
    for fit_path in fit_paths:
        name = fit_path.parent.name
        review = _review_for_likelihood_dataset(dataset_dir, fit_path)
        iteration = len(review.iterations) - 1
        split = review.fit["withinPosePatternSplit"]
        texture_keys = sorted(
            (int(pose), pattern)
            for pose, patterns in split["heldOutPatternIdsByPose"].items()
            for pattern in patterns
        )
        pose_keys = sorted(
            (int(row["pose"]), row["patternId"])
            for row in review.dataset["captures"]
            if int(row["pose"]) in set(review.fit["heldOutPoses"])
        )
        fits[name] = {
            "fitPath": str(fit_path),
            "samePoseHeldOutPatterns": _score_split(review, texture_keys, iteration),
            "wholeHeldOutPoses": _score_split(review, pose_keys, iteration),
        }
    result = {
        "schema": "synthetic-ggd-alignment-common-score/v1",
        "datasetPath": str(dataset_dir),
        "likelihood": ("The selected dataset's conditional GGD table is applied to every fit; "
                       "per-frame GGD NLL is computed on unsaturated scored pixels."),
        "fits": fits,
        "notes": [
            "Same-pose held-out patterns test transfer across unseen textures while training poses are refined.",
            "Whole held-out poses retain marker-start extrinsics; their truth-grid displacement includes the intentionally injected marker-pose error.",
        ],
    }
    path = (output_dir / "common-likelihood-score.json" if output_path is None else
            output_path.expanduser().resolve())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--dataset-dir", type=Path,
                        help="Use this dataset's likelihood table and pixels for common scoring.")
    parser.add_argument("--output", type=Path,
                        help="Write the score JSON here instead of common-likelihood-score.json.")
    args = parser.parse_args()
    result = score(args.output_dir, dataset_dir=args.dataset_dir, output_path=args.output)
    default_path = args.output_dir.resolve() / "common-likelihood-score.json"
    print(json.dumps({"output": str(default_path if args.output is None else args.output.resolve()),
                      "fits": result["fits"]}, indent=2))


if __name__ == "__main__":
    main()
