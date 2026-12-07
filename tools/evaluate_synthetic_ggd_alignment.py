#!/usr/bin/env python3
"""Compare least-squares and conditional-GGD alignment on known heavy-tail data.

Image synthesis and report assembly are Python orchestration. Both camera fits
use the native Ceres optimizer and the native quantized-GGD likelihood kernel.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import cv2

from fit_synthetic_monitor_alignment import fit
from synthetic_monitor_alignment_dataset import make_dataset


def _conditional_model(values: np.ndarray):
    return {
        "status": "estimated",
        "model": "known-synthetic-conditional-ggd",
        "units": "8-bit camera codes",
        "conditioning": {
            "intensityBins": 6,
            "gradientBinEdgesNormalized": [-0.02, 0.02],
        },
        "parameters": {"values": values.tolist()},
    }


def _known_noise_table(mode: str, alpha: float, beta: float):
    values = np.zeros((6, 3, 3, 3), dtype=np.float64)
    if mode == "constant":
        values[..., 1] = alpha
        values[..., 2] = beta
        return values
    if mode != "intensity-gradient":
        raise ValueError(f"Unsupported synthetic noise mode: {mode}")
    intensity = ((np.arange(6, dtype=np.float64) + .5) * 256. / 6.) / 255.
    gradient = np.asarray([-.51, 0., .51], dtype=np.float64)
    for i, level in enumerate(intensity):
        for x, gx in enumerate(gradient):
            for y, gy in enumerate(gradient):
                # Both parameters depend on intensity and signed X/Y gradients,
                # including an X-by-Y interaction. The range is broad enough to
                # exercise table selection without producing near-deterministic
                # or implausibly unbounded noise.
                values[i, x, y] = [
                    0.0,
                    0.90 + 0.90 * level + 0.35 * gx + 0.20 * gy + 0.35 * gx * gy,
                    0.55 + 0.90 * level + 0.15 * gx - 0.18 * gy + 0.20 * gx * gy,
                ]
    values[..., 1] = np.maximum(values[..., 1], .5)
    values[..., 2] = np.maximum(values[..., 2], .45)
    return values


def _condition_features(image: np.ndarray):
    image = np.asarray(image, dtype=np.float32)
    gx = cv2.Sobel(image, cv2.CV_32F, 1, 0, ksize=3, scale=1. / 8.) / 255.
    gy = cv2.Sobel(image, cv2.CV_32F, 0, 1, ksize=3, scale=1. / 8.) / 255.
    intensity_bin = np.minimum(5, np.floor(np.clip(image, 0., 255.) / 256. * 6.)).astype(np.int32)
    gx_bin = np.digitize(np.clip(gx, -1., 1.), [-.02, .02]).astype(np.int32)
    gy_bin = np.digitize(np.clip(gy, -1., 1.), [-.02, .02]).astype(np.int32)
    return intensity_bin, gx_bin, gy_bin


def _inject_noise(dataset_dir: Path, *, alpha: float, beta: float, seed: int,
                  mode: str = "constant"):
    manifest_path = dataset_dir / "dataset.json"
    manifest = json.loads(manifest_path.read_text())
    rng = np.random.default_rng(seed)
    all_noise_samples = []
    noise_square_sum = 0.0
    noise_sample_count = 0
    alpha_samples = []
    beta_samples = []
    profile = "synthetic-known-ggd"
    table = _known_noise_table(mode, alpha, beta)
    for row in manifest["captures"]:
        row["processingProfileId"] = profile
        burst_path = dataset_dir / row["burstPath"]
        with np.load(burst_path) as archive:
            truth_frames = archive["frames"].astype(np.float64)
        if mode == "constant":
            alpha_map = np.full(truth_frames.shape[1:], alpha, dtype=np.float64)
            beta_map = np.full(truth_frames.shape[1:], beta, dtype=np.float64)
        else:
            feature_bins = _condition_features(np.mean(truth_frames, axis=0))
            parameters = table[feature_bins]
            alpha_map, beta_map = parameters[..., 1], parameters[..., 2]
        gamma_magnitude = rng.gamma(1.0 / beta_map[None, ...], 1.0,
                                   size=truth_frames.shape)
        signs = rng.choice(np.array([-1.0, 1.0]), size=truth_frames.shape)
        noise = alpha_map[None, ...] * signs * gamma_magnitude ** (1.0 / beta_map[None, ...])
        observed = np.clip(np.rint(truth_frames + noise), 0, 255).astype(np.uint8)
        np.savez_compressed(burst_path, frames=observed)
        flattened = noise.reshape(-1)
        noise_square_sum += float(np.sum(flattened * flattened, dtype=np.float64))
        noise_sample_count += int(flattened.size)
        all_noise_samples.append(flattened[::32])
        alpha_samples.append(alpha_map.reshape(-1)[::8])
        beta_samples.append(beta_map.reshape(-1)[::8])
    manifest["noiseModelsByProfile"] = {profile: _conditional_model(table)}
    manifest["imageFormation"]["noiseModel"] = {
        "distribution": "generalized-gaussian",
        "conditioning": mode,
        "alphaCode": alpha if mode == "constant" else None,
        "beta": beta if mode == "constant" else None,
        "seed": seed,
        "noiseIsIndependentPerPixelAndFrame": True,
        "noiseIsClippedAndQuantizedToUint8": True,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    raw_noise_sample = np.concatenate(all_noise_samples)
    sampled_alpha = np.concatenate(alpha_samples)
    sampled_beta = np.concatenate(beta_samples)
    return {
        "profileId": profile,
        "mode": mode,
        "alphaCode": alpha if mode == "constant" else None,
        "beta": beta if mode == "constant" else None,
        "alphaP05P50P95": np.quantile(sampled_alpha, [.05, .5, .95]).tolist(),
        "betaP05P50P95": np.quantile(sampled_beta, [.05, .5, .95]).tolist(),
        "seed": seed,
        "unclippedNoiseRmsCode": float(np.sqrt(noise_square_sum / noise_sample_count)),
        "unclippedNoiseP95AbsCode": float(np.quantile(np.abs(raw_noise_sample), .95)),
        "unclippedNoiseP99AbsCode": float(np.quantile(np.abs(raw_noise_sample), .99)),
        "pixelFrameSampleCount": noise_sample_count,
        "noiseQuantileSubsampleCount": int(raw_noise_sample.size),
    }


def _metrics(report):
    def pick(key):
        value = report.get(key) or {}
        return {name: value.get(name) for name in ("pooledRmsPx", "worstPoseRmsPx")}

    return {
        "lossModel": report["lossModel"],
        "optimizerBackend": report["optimizerBackend"],
        "ggdLikelihoodBackend": report.get("ggdLikelihoodBackend"),
        "optimizerThreads": (report.get("nativeOptimizer") or {}).get("numThreads"),
        "iterations": (report.get("nativeOptimizer") or {}).get("iterations"),
        "elapsedSeconds": report["elapsedSeconds"],
        "initialTrainingPhotometricRmsCode": report["initialRmsCode"],
        "trainingPhotometricRmsCode": report["finalRmsCode"],
        "initialHeldOutPatternRmsCode": report["initialHeldOutRmsCode"],
        "heldOutPatternRmsCode": report["finalHeldOutRmsCode"],
        "initialHeldOutPoseRmsCode": report["initialHeldOutPoseRmsCode"],
        "heldOutPoseRmsCode": report["finalHeldOutPoseRmsCode"],
        "initialTrainingNllNatsPerFrameObservation": report.get(
            "initialTrainingNllNatsPerFrameObservation"),
        "trainingNllNatsPerFrameObservation": report.get(
            "finalTrainingNllNatsPerFrameObservation"),
        "initialHeldOutNllNatsPerFrameObservation": report.get(
            "initialHeldOutNllNatsPerFrameObservation"),
        "heldOutNllNatsPerFrameObservation": report.get(
            "finalHeldOutNllNatsPerFrameObservation"),
        "initialTruthGridError": pick("initialOverlayGridError"),
        "trainingTruthGridError": pick("finalTrainingOverlayGridError"),
        "heldOutTruthGridError": pick("finalHeldOutPoseOverlayGridError"),
    }


def evaluate(output: Path, *, poses: int, frames: int, seed: int,
             alpha: float, beta: float, max_iterations: int, threads: int,
             noise_mode: str = "constant"):
    output = output.expanduser().resolve()
    dataset_dir, noise = generate_dataset(
        output, poses=poses, frames=frames, seed=seed, alpha=alpha, beta=beta,
        noise_mode=noise_mode)
    training_poses = list(range(1, poses - 1))
    held_out_poses = list(range(poses - 1, poses + 1))
    reports = {}
    for loss_model in ("least-squares", "ggd"):
        run_dir = output / loss_model
        print(json.dumps({"event": "fit-start", "lossModel": loss_model}), flush=True)
        report = fit(
            dataset_dir, run_dir, bands=(1, 2, 3, 4, 5, 6), stride=16,
            max_nfev=max_iterations, fit_poses=True,
            training_poses=training_poses, include_sharp=False,
            evaluate_holdout_local=False, loss_model=loss_model,
            ggd_likelihood_backend="cpp", optimizer_backend="cpp",
            num_threads=threads)
        reports[loss_model] = _metrics(report)
        print(json.dumps({"event": "fit-complete", "lossModel": loss_model,
                          **reports[loss_model]}), flush=True)
    result = {
        "schema": "synthetic-ggd-alignment-robustness/v1",
        "datasetPath": str(dataset_dir),
        "capture": {
            "renderer": "supersampled-2x",
            "displaySizePx": [480, 200],
            "cameraSizePx": [320, 180],
            "poseCount": poses,
            "framesPerCapture": frames,
            "patternBands": [1, 2, 3, 4, 5, 6],
            "trainingPoses": training_poses,
            "heldOutPoses": held_out_poses,
            "cameraErrorScale": .35,
            "poseErrorScale": 1.0,
            "optimizerBackend": "Ceres",
            "optimizerThreads": threads,
            "configuredMaxIterations": max_iterations,
        },
        "knownNoise": noise,
        "results": reports,
        "interpretation": (
            "Both optimizers see the same quantized burst data and marker-start geometry. "
            "The GGD fit receives the known intensity/signed-gradient conditional noise table; "
            "the least-squares fit does not. This tests whether the likelihood improves "
            "held-out image agreement and truth-grid accuracy under heavy-tailed noise, "
            "not physical-camera accuracy."
        ),
    }
    (output / "validation.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def generate_dataset(output: Path, *, poses: int, frames: int, seed: int,
                     alpha: float, beta: float, noise_mode: str = "constant"):
    """Generate a reproducible known-truth dataset without running alignment."""
    output = output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=False)
    dataset_dir = output / "dataset"
    make_dataset(
        dataset_dir, display_size=(480, 200), camera_size=(320, 180),
        positions=poses, frames=frames, seed=seed, sigma_px=.8,
        frame_noise_sigma=0, capture_renderer="supersampled-2x",
        pose_error_scale=1.0, camera_error_scale=.35)
    noise = _inject_noise(dataset_dir, alpha=alpha, beta=beta, seed=seed + 1,
                          mode=noise_mode)
    return dataset_dir, noise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--poses", type=int, default=6)
    parser.add_argument("--frames", type=int, default=6)
    parser.add_argument("--seed", type=int, default=20261205)
    parser.add_argument("--alpha", type=float, default=1.5)
    parser.add_argument("--beta", type=float, default=.8)
    parser.add_argument("--max-iterations", type=int, default=10)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--noise-mode", choices=("constant", "intensity-gradient"),
                        default="constant")
    parser.add_argument("--generate-only", action="store_true",
                        help="Write the exact-truth synthetic dataset and known noise table without fitting.")
    args = parser.parse_args()
    if args.poses < 4 or args.frames < 2 or args.alpha <= 0 or args.beta <= 0:
        parser.error("Require at least four poses, two frames, and positive GGD alpha/beta.")
    if args.generate_only:
        dataset_dir, noise = generate_dataset(
            args.output, poses=args.poses, frames=args.frames, seed=args.seed,
            alpha=args.alpha, beta=args.beta, noise_mode=args.noise_mode)
        print(json.dumps({"datasetPath": str(dataset_dir), "noise": noise}, indent=2))
        return
    result = evaluate(args.output, poses=args.poses, frames=args.frames,
                      seed=args.seed, alpha=args.alpha, beta=args.beta,
                      max_iterations=args.max_iterations, threads=args.threads,
                      noise_mode=args.noise_mode)
    print(json.dumps({"output": str(args.output.resolve()),
                      "results": result["results"]}, indent=2))


if __name__ == "__main__":
    main()
