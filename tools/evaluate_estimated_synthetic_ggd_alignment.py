#!/usr/bin/env python3
"""Estimate a conditional GGD table from synthetic training bursts, then align."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import cv2
import numpy as np

from fit_synthetic_monitor_alignment import fit
from monitor_photometric_models import (
    _fit_ggd_cells,
    noise_feature_bins,
    quantized_ggd_nll,
)


def _safe_table(table: np.ndarray):
    return [[[
        [float(value) for value in table[i, gx, gy]]
        if np.isfinite(table[i, gx, gy]).all() else [None, None, None]
        for gy in range(3)] for gx in range(3)] for i in range(table.shape[0])]


def _training_pattern(row):
    return row["patternId"].endswith(("texture-01", "texture-02"))


def _expected_image(dataset_dir: Path, row):
    truth_path = row.get("truthImagePath")
    if truth_path:
        return np.load(dataset_dir / truth_path, allow_pickle=False).astype(np.float32), "float32-truth"
    expected = cv2.imread(str(dataset_dir / row["measurementPath"]),
                          cv2.IMREAD_GRAYSCALE)
    if expected is None:
        raise FileNotFoundError(f"Missing synthetic reference for {row['patternId']}")
    return expected.astype(np.float32), "rounded-measurement-fallback"


def _estimate_table(dataset_dir: Path, *, training_poses: set[int],
                    max_per_cell: int, seed: int):
    manifest_path = dataset_dir / "dataset.json"
    manifest = json.loads(manifest_path.read_text())
    profile_ids = sorted({row.get("processingProfileId") for row in manifest["captures"]})
    if len(profile_ids) != 1 or None in profile_ids:
        raise ValueError(f"Expected one explicit processing profile, got {profile_ids}")
    profile = profile_ids[0]
    table_features, residual_parts = [], []
    training_rows = []
    reference_kinds = set()
    intensity_gradient_edges = [-0.02, 0.02]
    for row in manifest["captures"]:
        if int(row["pose"]) not in training_poses or not _training_pattern(row):
            continue
        expected, reference_kind = _expected_image(dataset_dir, row)
        reference_kinds.add(reference_kind)
        mask = cv2.imread(str(dataset_dir / row["scoringMaskPath"]),
                          cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise FileNotFoundError(f"Missing synthetic reference or mask for {row['patternId']}")
        gx = cv2.Sobel(expected, cv2.CV_32F, 1, 0, ksize=3, scale=1. / 8.) / 255.
        gy = cv2.Sobel(expected, cv2.CV_32F, 0, 1, ksize=3, scale=1. / 8.) / 255.
        features = noise_feature_bins(expected, gx, gy, intensity_bins=6,
                                      gradient_edges=tuple(intensity_gradient_edges))
        sampled_mask = ((mask > 0) & (expected > 4.) & (expected < 250.))[::2, ::2]
        expected = expected[::2, ::2]
        features = features[::2, ::2]
        if not np.any(sampled_mask):
            continue
        with np.load(dataset_dir / row["burstPath"]) as archive:
            frames = archive["frames"].astype(np.float32)[:, ::2, ::2]
        for frame in frames:
            valid = sampled_mask & (frame > 0.) & (frame < 255.)
            if not np.any(valid):
                continue
            table_features.append(features[valid])
            residual_parts.append(frame[valid] - expected[valid])
        training_rows.append(row)
    if not table_features:
        raise ValueError("No valid training residuals remain for GGD table estimation.")
    features = np.concatenate(table_features).astype(np.int32, copy=False)
    residuals = np.concatenate(residual_parts).astype(np.float64, copy=False)
    flat = np.ravel_multi_index(features.T, (6, 3, 3))
    counts = np.bincount(flat, minlength=6 * 3 * 3).reshape(6, 3, 3)
    rng = np.random.default_rng(seed)
    keep = np.zeros(len(flat), dtype=bool)
    ordered = np.argsort(flat, kind="stable")
    starts = np.concatenate(([0], np.cumsum(counts.reshape(-1))))
    for cell in range(len(starts) - 1):
        indexes = ordered[starts[cell]:starts[cell + 1]]
        if len(indexes) > max_per_cell:
            indexes = np.sort(rng.choice(indexes, size=max_per_cell, replace=False))
        keep[indexes] = True
    fitted = _fit_ggd_cells(features[keep], residuals[keep], minimum=500,
                            quantization_step=1.0)
    oracle = np.asarray(manifest["noiseModelsByProfile"][profile]["parameters"]["values"],
                        dtype=np.float64)
    populated = np.isfinite(fitted[..., 1]) & (counts >= 500)
    if not np.any(populated):
        raise ValueError("No conditional GGD cells passed the 500-sample minimum.")
    weights = counts[populated].astype(np.float64)
    errors = {}
    for index, name in ((0, "mu"), (1, "alpha"), (2, "beta")):
        difference = fitted[..., index][populated] - oracle[..., index][populated]
        errors[name] = {
            "weightedMeanAbsoluteError": float(np.average(np.abs(difference), weights=weights)),
            "weightedP95AbsoluteError": float(np.quantile(np.abs(difference), .95)),
            "weightedBias": float(np.average(difference, weights=weights)),
        }
    model = {
        "status": "estimated",
        "model": "synthetic-fit-quantized-binned-conditional-ggd",
        "units": "8-bit camera codes",
        "conditioning": {"intensityBins": 6,
                         "gradientBinEdgesNormalized": intensity_gradient_edges},
        "parameters": {"values": _safe_table(fitted)},
    }
    return model, {
        "trainingPoses": sorted(training_poses),
        "trainingCaptureCount": len(training_rows),
        "trainingCaptureIds": [row["patternId"] for row in training_rows],
        "expectedImageReferenceKinds": sorted(reference_kinds),
        "perCellSampleCounts": counts.tolist(),
        "populatedCells": int(populated.sum()),
        "totalSampleCount": int(len(features)),
        "fitSampleCountAfterPerCellCap": int(keep.sum()),
        "minimumSamplesPerCell": 500,
        "maximumSamplesPerCell": max_per_cell,
        "parameterErrorsAgainstKnownTable": errors,
    }, profile


def _score_binned_table(table, dataset_dir: Path, *, training_poses: set[int]):
    manifest = json.loads((dataset_dir / "dataset.json").read_text())
    result = {}
    for split_name, predicate in (
            ("heldOutPatternsAtTrainingPoses",
             lambda row: int(row["pose"]) in training_poses and not _training_pattern(row)),
            ("wholeHeldOutPoses", lambda row: int(row["pose"]) not in training_poses)):
        loss_sum = 0.0
        observations = 0
        support = 0
        total = 0
        rows = [row for row in manifest["captures"] if predicate(row)]
        for row in rows:
            expected, _ = _expected_image(dataset_dir, row)
            mask = cv2.imread(str(dataset_dir / row["scoringMaskPath"]),
                              cv2.IMREAD_GRAYSCALE) > 0
            gx = cv2.Sobel(expected, cv2.CV_32F, 1, 0, ksize=3, scale=1. / 8.) / 255.
            gy = cv2.Sobel(expected, cv2.CV_32F, 0, 1, ksize=3, scale=1. / 8.) / 255.
            features = noise_feature_bins(expected, gx, gy, intensity_bins=6,
                                          gradient_edges=(-.02, .02))
            parameters = table[features[..., 0], features[..., 1], features[..., 2]]
            valid = (mask & (expected > 4.) & (expected < 250.) &
                     np.isfinite(parameters).all(axis=-1))
            with np.load(dataset_dir / row["burstPath"]) as archive:
                frames = archive["frames"].astype(np.float32)
            selected = frames[:, valid]
            valid_observations = (selected > 0.) & (selected < 255.)
            if not np.any(valid_observations):
                continue
            residual = selected - expected[valid][None, :]
            loss = quantized_ggd_nll(
                residual, parameters[valid, 0][None, :], parameters[valid, 1][None, :],
                parameters[valid, 2][None, :], quantization_step=1.0, reduction="none")
            loss_sum += float(np.sum(loss[valid_observations]))
            observations += int(valid_observations.sum())
            support += int(valid.sum())
            total += int(mask.sum())
        result[split_name] = {
            "captureCount": len(rows),
            "meanNllNatsPerObservation": loss_sum / observations if observations else None,
            "validObservationCount": observations,
            "conditionalPixelCoverage": support / total if total else None,
        }
    return result


def evaluate(source_dataset: Path, output: Path, *, training_poses=(1, 2, 3, 4),
             max_per_cell=10000, seed=20261210, threads=8, max_iterations=10):
    source_dataset = source_dataset.expanduser().resolve()
    output = output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=False)
    model, estimation, profile = _estimate_table(
        source_dataset, training_poses=set(map(int, training_poses)),
        max_per_cell=int(max_per_cell), seed=int(seed))
    estimated_dataset = output / "dataset-estimated"
    shutil.copytree(source_dataset, estimated_dataset)
    manifest_path = estimated_dataset / "dataset.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["noiseModelsByProfile"][profile] = model
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    model_path = output / "estimated-noise-model.json"
    model_path.write_text(json.dumps({"profileId": profile, "model": model,
                                      "estimation": estimation}, indent=2) + "\n")
    fit_dir = output / "ggd-estimated"
    fit_report = fit(
        estimated_dataset, fit_dir, bands=(1, 2, 3, 4, 5, 6), stride=16,
        max_nfev=max_iterations, fit_poses=True,
        training_poses=list(map(int, training_poses)), include_sharp=False,
        evaluate_holdout_local=False, loss_model="ggd",
        ggd_likelihood_backend="cpp", optimizer_backend="cpp", num_threads=threads)
    learned_table = np.asarray(model["parameters"]["values"], dtype=np.float64)
    oracle_table = np.asarray(json.loads((source_dataset / "dataset.json").read_text())
                              ["noiseModelsByProfile"][profile]["parameters"]["values"],
                              dtype=np.float64)
    result = {
        "schema": "estimated-synthetic-ggd-alignment/v1",
        "sourceDataset": str(source_dataset),
        "estimatedDataset": str(estimated_dataset),
        "estimatedNoiseModelPath": str(model_path),
        "fitPath": str((fit_dir / "fit.json").resolve()),
        "estimation": estimation,
        "trainingObservationValidation": {
            "estimatedTable": _score_binned_table(
                learned_table, source_dataset,
                training_poses=set(map(int, training_poses))),
            "oracleTable": _score_binned_table(
                oracle_table, source_dataset,
                training_poses=set(map(int, training_poses))),
        },
        "fit": {
            "optimizerBackend": fit_report["optimizerBackend"],
            "optimizerThreads": (fit_report.get("nativeOptimizer") or {}).get("numThreads"),
            "elapsedSeconds": fit_report["elapsedSeconds"],
            "iterations": (fit_report.get("nativeOptimizer") or {}).get("iterations"),
            "trainingPhotometricRmsCode": fit_report["finalRmsCode"],
            "heldOutPatternRmsCode": fit_report["finalHeldOutRmsCode"],
            "heldOutNllUsingEstimatedTable": fit_report.get(
                "finalHeldOutNllNatsPerFrameObservation"),
            "trainingTruthGridError": fit_report["finalTrainingOverlayGridError"],
            "heldOutPoseTruthGridError": fit_report["finalHeldOutPoseOverlayGridError"],
        },
        "limitations": [
            "When available, the expected image for table estimation is the exact float32 truth render; legacy datasets fall back to their rounded measurement PNG.",
            "Only texture-01 and texture-02 captures in training poses estimate the table; all other patterns and whole held-out poses are excluded.",
            "The fitted table is evaluated under known truth-conditioned pixel bins for model diagnostics; the optimizer interpolates the table from its current predicted image and gradients.",
            "The independent-pixel GGD and single synthetic seed do not model spatial/temporal camera noise correlation or physical ISP effects.",
        ],
    }
    (output / "evaluation.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--training-poses", type=int, nargs="+", default=(1, 2, 3, 4))
    parser.add_argument("--max-per-cell", type=int, default=10000)
    parser.add_argument("--seed", type=int, default=20261210)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--max-iterations", type=int, default=10)
    args = parser.parse_args()
    if args.max_per_cell < 500 or args.threads < 1 or args.max_iterations < 1:
        parser.error("Require at least 500 samples per cell and positive threads/iterations.")
    result = evaluate(args.dataset, args.output, training_poses=args.training_poses,
                      max_per_cell=args.max_per_cell, seed=args.seed,
                      threads=args.threads, max_iterations=args.max_iterations)
    print(json.dumps({"output": str((args.output.resolve() / "evaluation.json")),
                      "estimation": result["estimation"], "fit": result["fit"]}, indent=2))


if __name__ == "__main__":
    main()
