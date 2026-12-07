#!/usr/bin/env python3
"""Fit and pose-hold out affine output-code transfer between camera profiles."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np


DEFAULT_TRAIN_POSES = (0, 5, 7, 14, 18, 21, 26, 34, 40, 54, 63)
CODE_LEVELS = (0, 128, 235, 255)


def _samples(report, training_poses, target_code, channel=None):
    result = []
    for row in report["perPose"]:
        code = row["codeLevelTransfer"].get(str(target_code))
        if not code or code.get("status") == "insufficient":
            continue
        train_stats = row["training"].get("levels", {}).get(str(target_code))
        held_stats = row["heldOut"].get("levels", {}).get(str(target_code))
        if not train_stats or not held_stats:
            continue
        field = "lumaMedian" if channel is None else None
        if channel is None:
            x, y = train_stats[field], held_stats[field]
        else:
            x = train_stats["medianBGR"][channel]
            y = held_stats["medianBGR"][channel]
        result.append({"pose": int(row["pose"]), "targetCode": target_code,
                       "sourceCode": float(x), "targetCodeObserved": float(y),
                       "sampleCount": int(code["sampleCount"])})
    return result


def _fit_affine(rows, train_poses):
    train = [row for row in rows if row["pose"] in train_poses]
    heldout = [row for row in rows if row["pose"] not in train_poses]
    if len(train) < 3 or not heldout:
        return {"status": "unavailable", "trainingSampleCount": len(train),
                "heldOutSampleCount": len(heldout)}
    x_train = np.asarray([row["sourceCode"] for row in train], dtype=np.float64)
    y_train = np.asarray([row["targetCodeObserved"] for row in train], dtype=np.float64)
    design = np.column_stack((x_train, np.ones_like(x_train)))
    gain, offset = np.linalg.lstsq(design, y_train, rcond=None)[0]
    prediction = gain * np.asarray([row["sourceCode"] for row in heldout]) + offset
    observed = np.asarray([row["targetCodeObserved"] for row in heldout])
    identity_prediction = np.asarray([row["sourceCode"] for row in heldout])
    residual = prediction - observed
    identity_residual = identity_prediction - observed
    per_code = {}
    for code in CODE_LEVELS:
        selected = [(estimate, actual) for row, estimate, actual in zip(heldout, prediction, observed)
                    if row["targetCode"] == code]
        values = np.asarray(selected, dtype=np.float64).reshape(-1, 2)
        if not len(values):
            per_code[str(code)] = {"poseCount": 0}
            continue
        code_residual = values[:, 0] - values[:, 1]
        per_code[str(code)] = {
            "poseCount": len(values),
            "affineRmsCodes": float(np.sqrt(np.mean(code_residual ** 2))),
            "affineBiasCodes": float(np.mean(code_residual)),
        }
    return {
        "status": "estimated",
        "model": "target-profile luma code = gain * source-profile luma code + offset",
        "gain": float(gain), "offsetCodes": float(offset),
        "trainingSampleCount": len(train), "heldOutSampleCount": len(heldout),
        "trainingPoseCount": len({row["pose"] for row in train}),
        "heldOutPoseCount": len({row["pose"] for row in heldout}),
        "heldOutAffineRmsCodes": float(np.sqrt(np.mean(residual ** 2))),
        "heldOutAffineBiasCodes": float(np.mean(residual)),
        "heldOutIdentityRmsCodes": float(np.sqrt(np.mean(identity_residual ** 2))),
        "heldOutIdentityBiasCodes": float(np.mean(identity_residual)),
        "heldOutRelativeRmsChange": (
            float(np.sqrt(np.mean(residual ** 2)) /
                  np.sqrt(np.mean(identity_residual ** 2)) - 1.0)
            if np.mean(identity_residual ** 2) > 0 else None),
        "heldOutByDisplayedCode": per_code,
        "predictedProfileLumaAtSourceCodes": {
            str(code): float(np.clip(gain * code + offset, 0, 255))
            for code in (0, 32, 64, 96, 128, 160, 192, 224, 235, 255)},
    }


def _fit_piecewise_transfer(rows, train_poses):
    train = [row for row in rows if row["pose"] in train_poses]
    heldout = [row for row in rows if row["pose"] not in train_poses]
    knots = []
    for code in CODE_LEVELS:
        code_rows = [row for row in train if row["targetCode"] == code]
        if not code_rows:
            continue
        knots.append((float(np.median([row["sourceCode"] for row in code_rows])),
                      float(np.median([row["targetCodeObserved"] for row in code_rows])),
                      code))
    knots.sort(key=lambda row: row[0])
    unique = []
    for knot in knots:
        if unique and np.isclose(knot[0], unique[-1][0], atol=1e-6):
            unique[-1] = ((unique[-1][0] + knot[0]) / 2,
                          (unique[-1][1] + knot[1]) / 2,
                          f"{unique[-1][2]}+{knot[2]}")
        else:
            unique.append(knot)
    if len(unique) < 2 or not heldout:
        return {"status": "unavailable", "knotCount": len(unique),
                "heldOutSampleCount": len(heldout)}
    x_knots = np.asarray([row[0] for row in unique], dtype=np.float64)
    y_knots = np.asarray([row[1] for row in unique], dtype=np.float64)
    if np.any(np.diff(x_knots) <= 0):
        return {"status": "unavailable", "reason": "source response knots are not strictly monotonic"}

    def predict(values):
        values = np.asarray(values, dtype=np.float64)
        output = np.interp(values, x_knots, y_knots)
        below, above = values < x_knots[0], values > x_knots[-1]
        output[below] = y_knots[0] + (values[below]-x_knots[0]) * \
            (y_knots[1]-y_knots[0]) / (x_knots[1]-x_knots[0])
        output[above] = y_knots[-1] + (values[above]-x_knots[-1]) * \
            (y_knots[-1]-y_knots[-2]) / (x_knots[-1]-x_knots[-2])
        return np.clip(output, 0, 255)

    source = np.asarray([row["sourceCode"] for row in heldout], dtype=np.float64)
    observed = np.asarray([row["targetCodeObserved"] for row in heldout], dtype=np.float64)
    predicted = predict(source)
    identity_residual = source - observed
    residual = predicted - observed
    per_code = {}
    for code in CODE_LEVELS:
        selected = [(estimate, actual) for row, estimate, actual in zip(heldout, predicted, observed)
                    if row["targetCode"] == code]
        values = np.asarray(selected, dtype=np.float64).reshape(-1, 2)
        if not len(values):
            per_code[str(code)] = {"poseCount": 0}
            continue
        code_residual = values[:, 0] - values[:, 1]
        per_code[str(code)] = {"poseCount": len(values),
                               "rmsCodes": float(np.sqrt(np.mean(code_residual ** 2))),
                               "biasCodes": float(np.mean(code_residual))}
    identity_rms = float(np.sqrt(np.mean(identity_residual ** 2)))
    fitted_rms = float(np.sqrt(np.mean(residual ** 2)))
    return {
        "status": "estimated",
        "model": "piecewise-linear source-profile output code to target-profile output code",
        "knotsSourceToTargetCodes": [
            {"displayedCode": row[2], "sourceMedian": row[0], "targetMedian": row[1]}
            for row in unique],
        "trainingSampleCount": len(train), "heldOutSampleCount": len(heldout),
        "trainingPoseCount": len({row["pose"] for row in train}),
        "heldOutPoseCount": len({row["pose"] for row in heldout}),
        "heldOutRmsCodes": fitted_rms,
        "heldOutBiasCodes": float(np.mean(residual)),
        "heldOutIdentityRmsCodes": identity_rms,
        "heldOutRelativeRmsChange": fitted_rms / identity_rms - 1.0 if identity_rms else None,
        "heldOutByDisplayedCode": per_code,
    }


def fit_transfer(report_paths, training_poses, output_path):
    reports = [json.loads(Path(path).read_text()) for path in report_paths]
    training_poses = set(map(int, training_poses))
    results = []
    for report in reports:
        all_poses = {int(row["pose"]) for row in report["perPose"]}
        if not training_poses.issubset(all_poses) or training_poses == all_poses:
            raise ValueError(f"Invalid pose split for report {report.get('dataset')}: "
                             f"train={sorted(training_poses)}, all={sorted(all_poses)}")
        exposure = report["trainingExposureIso"]
        heldout = report["heldOutExposureIso"]
        pair = {"trainingExposureIso": exposure, "heldOutExposureIso": heldout,
                "matchedExposureProduct": report["matchedExposureProduct"],
                "trainingPoses": sorted(training_poses),
                "heldOutPoses": sorted(all_poses-training_poses),
                "luma": None, "channelsBGR": {}}
        luma_rows = [sample for code in CODE_LEVELS
                     for sample in _samples(report, training_poses, code)]
        pair["luma"] = _fit_affine(luma_rows, training_poses)
        pair["luma"]["piecewiseLinear"] = _fit_piecewise_transfer(luma_rows, training_poses)
        for channel, label in enumerate(("blue", "green", "red")):
            channel_rows = [sample for code in CODE_LEVELS
                            for sample in _samples(report, training_poses, code, channel)]
            pair["channelsBGR"][label] = _fit_affine(channel_rows, training_poses)
            pair["channelsBGR"][label]["piecewiseLinear"] = _fit_piecewise_transfer(
                channel_rows, training_poses)
        results.append(pair)
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "schema": "monitor-exposure-profile-transfer-fit/v1",
        "sourceReports": [str(Path(path).resolve()) for path in report_paths],
        "poseSplitTrainingIds": sorted(training_poses),
        "results": results,
        "limitations": [
            "This is an affine output-code transfer from one captured camera profile to another, not a sensor-linear exposure model.",
            "Training uses only target-code medians and a single H.264 frame per pose; it is not noise calibration.",
            "The four displayed gray levels sparsely sample the camera response curve; intermediate values are interpolated only by the affine model.",
            "Exposure and white-balance lock were disabled in the source captures, so profile changes include ISP behavior.",
        ],
    }
    output_path.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--train-poses", type=int, nargs="+", default=DEFAULT_TRAIN_POSES)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = fit_transfer(args.reports, args.train_poses, args.output)
    print(json.dumps({
        "report": str(Path(args.output).resolve()),
        "results": [{"trainingExposureIso": row["trainingExposureIso"],
                     "heldOutExposureIso": row["heldOutExposureIso"],
                     "luma": row["luma"], "channelsBGR": row["channelsBGR"]}
                    for row in report["results"]],
    }, indent=2))


if __name__ == "__main__":
    main()
