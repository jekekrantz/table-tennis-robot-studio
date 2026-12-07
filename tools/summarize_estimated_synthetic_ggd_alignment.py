#!/usr/bin/env python3
"""Summarize estimated-table GGD versus least-squares synthetic alignment."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np


def _read_pair(baseline_dir: Path, estimated_dir: Path):
    baseline = json.loads((baseline_dir / "validation.json").read_text())
    estimated = json.loads((estimated_dir / "evaluation.json").read_text())
    score = json.loads((estimated_dir / "estimated-likelihood-common-score.json").read_text())
    ls = score["fits"]["least-squares"]["samePoseHeldOutPatterns"]
    ggd = score["fits"]["ggd-estimated"]["samePoseHeldOutPatterns"]
    ls_pose = score["fits"]["least-squares"]["wholeHeldOutPoses"]
    ggd_pose = score["fits"]["ggd-estimated"]["wholeHeldOutPoses"]
    ls_runtime = baseline["results"]["least-squares"]["elapsedSeconds"]
    ggd_runtime = estimated["fit"]["elapsedSeconds"]
    errors = estimated["estimation"]["parameterErrorsAgainstKnownTable"]
    return {
        "seed": baseline["knownNoise"]["seed"],
        "samePoseHeldOutPatterns": {
            "leastSquaresRmsCode": ls["imageRmsCode"],
            "ggdRmsCode": ggd["imageRmsCode"],
            "rmsDeltaGgdMinusLeastSquaresCode": ggd["imageRmsCode"] - ls["imageRmsCode"],
            "leastSquaresNll": ls["ggdNllNatsPerFrameObservation"],
            "ggdNll": ggd["ggdNllNatsPerFrameObservation"],
            "nllDeltaGgdMinusLeastSquares": (
                ggd["ggdNllNatsPerFrameObservation"] -
                ls["ggdNllNatsPerFrameObservation"]),
            "leastSquaresBiasCode": ls["imageBiasCode"],
            "ggdBiasCode": ggd["imageBiasCode"],
            "leastSquaresAbsP95Code": ls["absoluteResidualP95Code"],
            "ggdAbsP95Code": ggd["absoluteResidualP95Code"],
        },
        "wholeHeldOutPoses": {
            "leastSquaresNll": ls_pose["ggdNllNatsPerFrameObservation"],
            "ggdNll": ggd_pose["ggdNllNatsPerFrameObservation"],
            "nllDeltaGgdMinusLeastSquares": (
                ggd_pose["ggdNllNatsPerFrameObservation"] -
                ls_pose["ggdNllNatsPerFrameObservation"]),
            "leastSquaresTruthGridRmsPx": (
                baseline["results"]["least-squares"]["heldOutTruthGridError"]["pooledRmsPx"]),
            "ggdTruthGridRmsPx": estimated["fit"]["heldOutPoseTruthGridError"]["pooledRmsPx"],
        },
        "noiseTableRecovery": {
            "weightedAlphaMaeCode": errors["alpha"]["weightedMeanAbsoluteError"],
            "weightedAlphaBiasCode": errors["alpha"]["weightedBias"],
            "weightedBetaMae": errors["beta"]["weightedMeanAbsoluteError"],
            "weightedBetaBias": errors["beta"]["weightedBias"],
            "populatedCells": estimated["estimation"]["populatedCells"],
            "expectedImageReferenceKinds": estimated["estimation"]["expectedImageReferenceKinds"],
        },
        "runtime": {
            "leastSquaresSeconds": ls_runtime,
            "ggdSeconds": ggd_runtime,
            "ggdToLeastSquaresRatio": ggd_runtime / ls_runtime,
            "threads": estimated["fit"]["optimizerThreads"],
            "iterations": estimated["fit"]["iterations"],
        },
        "source": {"baseline": str(baseline_dir.resolve()),
                   "estimated": str(estimated_dir.resolve())},
    }


def summarize(pairs):
    rows = [_read_pair(Path(base).expanduser().resolve(),
                       Path(estimated).expanduser().resolve())
            for base, estimated in pairs]
    rms = np.asarray([row["samePoseHeldOutPatterns"]["rmsDeltaGgdMinusLeastSquaresCode"]
                      for row in rows], dtype=np.float64)
    nll = np.asarray([row["samePoseHeldOutPatterns"]["nllDeltaGgdMinusLeastSquares"]
                      for row in rows], dtype=np.float64)
    return {
        "schema": "estimated-synthetic-ggd-alignment-summary/v1",
        "direction": "Negative GGD-minus-least-squares deltas favor estimated GGD.",
        "seedCount": len(rows),
        "seeds": rows,
        "aggregate": {
            "samePoseHeldOutRmsDeltaMeanCode": float(np.mean(rms)),
            "samePoseHeldOutRmsDeltaMedianCode": float(np.median(rms)),
            "samePoseHeldOutRmsWins": int(np.count_nonzero(rms < 0)),
            "samePoseHeldOutNllDeltaMean": float(np.mean(nll)),
            "samePoseHeldOutNllDeltaMedian": float(np.median(nll)),
            "samePoseHeldOutNllWins": int(np.count_nonzero(nll < 0)),
            "meanNoiseAlphaMaeCode": float(np.mean([
                row["noiseTableRecovery"]["weightedAlphaMaeCode"] for row in rows])),
            "meanNoiseBetaMae": float(np.mean([
                row["noiseTableRecovery"]["weightedBetaMae"] for row in rows])),
            "meanGgdRuntimeRatio": float(np.mean([
                row["runtime"]["ggdToLeastSquaresRatio"] for row in rows])),
        },
        "limitations": [
            "These are three synthetic seeds with known conditional intensity and signed-X/Y-gradient GGD noise.",
            "Whole held-out poses keep intentionally perturbed starting extrinsics and do not independently validate geometric accuracy.",
            "The learned noise table uses four training poses and two textures per band; held-out textures and poses do not estimate the table.",
            "The independent-pixel likelihood omits spatial and temporal noise correlation and physical camera ISP effects.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", nargs=2, action="append", required=True,
                        metavar=("BASELINE_DIR", "ESTIMATED_DIR"),
                        help="Matched oracle/baseline run and exact-truth estimated-table run.")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = summarize(args.pair)
    output = args.output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"output": str(output), "aggregate": result["aggregate"]}, indent=2))


if __name__ == "__main__":
    main()
