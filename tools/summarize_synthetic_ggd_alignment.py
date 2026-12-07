#!/usr/bin/env python3
"""Aggregate matched least-squares/GGD synthetic alignment seed runs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np


def _read(path: Path):
    validation = json.loads((path / "validation.json").read_text())
    score = json.loads((path / "common-likelihood-score.json").read_text())
    ls = validation["results"]["least-squares"]
    ggd = validation["results"]["ggd"]
    ls_pattern = score["fits"]["least-squares"]["samePoseHeldOutPatterns"]
    ggd_pattern = score["fits"]["ggd"]["samePoseHeldOutPatterns"]
    ls_pose = score["fits"]["least-squares"]["wholeHeldOutPoses"]
    ggd_pose = score["fits"]["ggd"]["wholeHeldOutPoses"]
    return {
        "seed": validation["knownNoise"]["seed"],
        "noiseMode": validation["knownNoise"]["mode"],
        "alphaP05P50P95": validation["knownNoise"]["alphaP05P50P95"],
        "betaP05P50P95": validation["knownNoise"]["betaP05P50P95"],
        "samePoseHeldOutPatterns": {
            "leastSquaresRmsCode": ls_pattern["imageRmsCode"],
            "ggdRmsCode": ggd_pattern["imageRmsCode"],
            "rmsDeltaGgdMinusLeastSquaresCode": (
                ggd_pattern["imageRmsCode"] - ls_pattern["imageRmsCode"]),
            "leastSquaresNll": ls_pattern["ggdNllNatsPerFrameObservation"],
            "ggdNll": ggd_pattern["ggdNllNatsPerFrameObservation"],
            "nllDeltaGgdMinusLeastSquares": (
                ggd_pattern["ggdNllNatsPerFrameObservation"] -
                ls_pattern["ggdNllNatsPerFrameObservation"]),
            "leastSquaresBiasCode": ls_pattern["imageBiasCode"],
            "ggdBiasCode": ggd_pattern["imageBiasCode"],
            "leastSquaresAbsP95Code": ls_pattern["absoluteResidualP95Code"],
            "ggdAbsP95Code": ggd_pattern["absoluteResidualP95Code"],
        },
        "wholeHeldOutPoses": {
            "leastSquaresNll": ls_pose["ggdNllNatsPerFrameObservation"],
            "ggdNll": ggd_pose["ggdNllNatsPerFrameObservation"],
            "nllDeltaGgdMinusLeastSquares": (
                ggd_pose["ggdNllNatsPerFrameObservation"] -
                ls_pose["ggdNllNatsPerFrameObservation"]),
            "leastSquaresTruthGridRmsPx": ls["heldOutTruthGridError"]["pooledRmsPx"],
            "ggdTruthGridRmsPx": ggd["heldOutTruthGridError"]["pooledRmsPx"],
            "truthGridDeltaGgdMinusLeastSquaresPx": (
                ggd["heldOutTruthGridError"]["pooledRmsPx"] -
                ls["heldOutTruthGridError"]["pooledRmsPx"]),
        },
        "trainingTruthGrid": {
            "leastSquaresPooledRmsPx": ls["trainingTruthGridError"]["pooledRmsPx"],
            "ggdPooledRmsPx": ggd["trainingTruthGridError"]["pooledRmsPx"],
        },
        "runtime": {
            "leastSquaresSeconds": ls["elapsedSeconds"],
            "ggdSeconds": ggd["elapsedSeconds"],
            "ggdToLeastSquaresRatio": ggd["elapsedSeconds"] / ls["elapsedSeconds"],
            "threads": validation["capture"]["optimizerThreads"],
            "iterations": validation["capture"]["configuredMaxIterations"],
        },
        "source": str(path.resolve()),
    }


def summarize(directories: list[Path]):
    rows = [_read(path.expanduser().resolve()) for path in directories]
    nll_delta = np.asarray([
        row["samePoseHeldOutPatterns"]["nllDeltaGgdMinusLeastSquares"]
        for row in rows], dtype=np.float64)
    rms_delta = np.asarray([
        row["samePoseHeldOutPatterns"]["rmsDeltaGgdMinusLeastSquaresCode"]
        for row in rows], dtype=np.float64)
    return {
        "schema": "synthetic-ggd-alignment-seed-summary/v1",
        "direction": "Negative GGD-minus-least-squares deltas favor GGD.",
        "seedCount": len(rows),
        "seeds": rows,
        "aggregate": {
            "samePoseHeldOutNllDeltaMean": float(np.mean(nll_delta)),
            "samePoseHeldOutNllDeltaMedian": float(np.median(nll_delta)),
            "samePoseHeldOutNllWins": int(np.count_nonzero(nll_delta < 0)),
            "samePoseHeldOutRmsDeltaCodeMean": float(np.mean(rms_delta)),
            "samePoseHeldOutRmsWins": int(np.count_nonzero(rms_delta < 0)),
            "ggdRuntimeRatioMean": float(np.mean([
                row["runtime"]["ggdToLeastSquaresRatio"] for row in rows])),
        },
        "limitations": [
            "The GGD objective receives the exact synthetic conditional table; this is not noise-model estimation.",
            "The table varies alpha and beta with intensity, signed X/Y gradients, and their interaction.",
            "Whole held-out poses keep intentionally perturbed starting extrinsics and are not locally refined.",
            "The synthetic likelihood treats pixel-frame observations as independent; physical residual correlation is not modeled.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+",
                        help="Fit output directories with validation.json and common-likelihood-score.json.")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = summarize(args.directories)
    output = args.output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"output": str(output), "aggregate": result["aggregate"]}, indent=2))


if __name__ == "__main__":
    main()
