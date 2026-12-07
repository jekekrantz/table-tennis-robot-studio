#!/usr/bin/env python3
"""Append matched fast-exposure observations to a prepared direct-fit dataset.

This focused adapter keeps existing direct texture bursts by absolute path and
stores one center frame from each selected fast-exposure window. It is intended
for least-squares exposure transfer checks; the added single-frame samples are
not suitable for estimating temporal noise.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

try:
    from .monitor_photometric_models import _processing_profile_id
except ImportError:  # pragma: no cover
    from monitor_photometric_models import _processing_profile_id


def _read_frame(video_path: Path, frame_window):
    start, end = map(int, frame_window)
    if start < 0 or end <= start:
        raise ValueError(f"Invalid half-open frame window {frame_window} in {video_path}.")
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise ValueError(f"Could not open fast-exposure clip {video_path}.")
    try:
        capture.set(cv2.CAP_PROP_POS_FRAMES, (start + end - 1) // 2)
        ok, frame = capture.read()
    finally:
        capture.release()
    if not ok or frame is None:
        raise ValueError(f"Could not decode center frame from {video_path} at {frame_window}.")
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def prepare(base_dataset: Path, calibration_path: Path, output_dir: Path,
            training_poses, train_pair=(4_000_000, 1_000), heldout_pair=(2_000_000, 2_000)):
    base_dataset, calibration_path, output_dir = map(
        lambda value: Path(value).resolve(), (base_dataset, calibration_path, output_dir))
    dataset = json.loads((base_dataset / "dataset.json").read_text())
    calibration = json.loads(calibration_path.read_text())
    mode = calibration.get("modes", {}).get(dataset.get("cameraMode", "720p240"), {})
    pose_ids = sorted(set(map(int, training_poses)))
    valid_poses = {int(row["id"]) for row in dataset["poses"]}
    if not pose_ids or not set(pose_ids).issubset(valid_poses):
        raise ValueError(f"Training poses must be present in the base dataset: {pose_ids}.")
    sequences = {int(row["pose"]): row
                 for row in mode.get("fastExposureCaptureSequences", [])}
    output_dir.mkdir(parents=True, exist_ok=True)
    burst_dir = output_dir / "bursts"
    burst_dir.mkdir(exist_ok=True)
    captures = []
    for row in dataset["captures"]:
        copy = dict(row)
        for key in ("targetPath", "burstPath", "scoringMaskPath"):
            copy[key] = str((base_dataset / row[key]).resolve())
        captures.append(copy)

    pose_records = {int(row["id"]): row for row in dataset["poses"]}
    mask_by_pose = {}
    for row in dataset["captures"]:
        mask_by_pose.setdefault(int(row["pose"]), row["scoringMaskPath"])
    additions = []
    exposure_settings = (tuple(map(int, train_pair)), tuple(map(int, heldout_pair)))
    for pose in pose_ids:
        sequence = sequences.get(pose)
        if sequence is None:
            raise ValueError(f"No fast-exposure sequence exists for training pose {pose}.")
        selected = []
        for capture in sequence.get("captures", []):
            settings = capture.get("appliedSettings") or {}
            pair = (int(settings.get("exposureTimeNs") or 0), int(settings.get("iso") or 0))
            if pair in exposure_settings:
                selected.append((capture, pair, settings))
        found = {pair for _, pair, _ in selected}
        if found != set(exposure_settings):
            raise ValueError(f"Pose {pose} has matched-pair captures {sorted(found)}, "
                             f"expected {sorted(exposure_settings)}.")
        for capture, pair, settings in selected:
            target_path = Path(capture["targetPath"]).resolve()
            video_path = Path(capture["videoPath"]).resolve()
            if not target_path.is_file() or not video_path.is_file():
                raise FileNotFoundError(f"Missing fast-exposure target or video: {capture}.")
            actual_hash = hashlib.sha256(target_path.read_bytes()).hexdigest()
            if capture.get("targetSha256") and capture["targetSha256"] != actual_hash:
                raise ValueError(f"Target hash mismatch: {target_path}.")
            frame = _read_frame(video_path, capture["frameWindow"])
            if tuple(frame.shape[::-1]) != tuple(map(int, dataset["camera"]["imageSize"])):
                raise ValueError(f"Unexpected frame size {frame.shape[::-1]} in {video_path}.")
            exposure_us = int(capture.get("requestedExposureUs", pair[0] // 1000))
            iso = int(capture.get("requestedIso", pair[1]))
            variant = "01" if pair == exposure_settings[0] else "03"
            name = f"fast-exposure-{exposure_us}us-iso-{iso}"
            pattern = f"{name}-texture-{variant}"
            capture_id = f"fast-{pose:03d}-{exposure_us}-{iso}"
            burst_path = burst_dir / f"pose-{pose:03d}-{exposure_us}-{iso}.npz"
            # The saved image is a single decoded frame. Keep the one-frame
            # array for the dataset loader, and flag it so noise fitting can
            # distinguish it from a multi-frame burst.
            np.savez_compressed(
                burst_path, frames=frame[None, ...], robustMean=frame.astype(np.float32),
                frameIndices=np.asarray([(sum(capture["frameWindow"]) - 1) // 2], np.int32),
                timestampsNs=np.asarray([-1], np.int64))
            profile_row = dict(capture)
            profile_row["profile"] = settings
            profile_id = _processing_profile_id("high-speed-h264", profile_row)
            additions.append({
                "pose": pose,
                "patternId": f"{capture_id}::{pattern}",
                "targetPatternId": pattern,
                "captureId": capture_id,
                "band": 1,
                "family": "smooth",
                "stage": "fast-exposure-transfer",
                "variant": 1 if variant == "01" else 3,
                "boundaryPattern": None,
                "inverted": False,
                "targetPath": str(target_path),
                "targetSha256": actual_hash,
                "burstPath": str(burst_path.resolve()),
                "scoringMaskPath": str((base_dataset / mask_by_pose[pose]).resolve()),
                "rawVideoPath": str(video_path),
                "losslessYuvPath": None,
                "losslessYuvEligibility": None,
                "frameCount": 1,
                "selectedFrameIndices": [(sum(capture["frameWindow"]) - 1) // 2],
                "decoder": "opencv-h264-fallback",
                "losslessYuvFallbackCause": "fast-exposure sequence is H.264",
                "profile": settings,
                "videoProcessingProfile": "camera-settings-sweep",
                "processingProfileId": profile_id,
                "markerPoseRmsPx": pose_records[pose].get("referenceMarkerRmsPx"),
                "sourceFolder": str(video_path.parent),
                "exposureTimeNs": pair[0],
                "iso": pair[1],
                "requestedExposureUs": exposure_us,
                "requestedIso": iso,
                "rawFrameStatisticsAvailable": False,
            })

    # Avoid silently constructing an exposure holdout that trains on the same
    # requested profile under a different reported applied setting.
    captures.extend(additions)
    dataset["captures"] = captures
    model_alias = None
    if exposure_settings[0][0] * exposure_settings[0][1] == \
            exposure_settings[1][0] * exposure_settings[1][1]:
        profiles = dataset.setdefault("photometricModelsByProfile", {})
        training_profile = next((row["processingProfileId"] for row in additions
                                 if (row["exposureTimeNs"], row["iso"]) == exposure_settings[0]), None)
        heldout_profile = next((row["processingProfileId"] for row in additions
                                if (row["exposureTimeNs"], row["iso"]) == exposure_settings[1]), None)
        if training_profile in profiles and heldout_profile:
            profiles[heldout_profile] = profiles[training_profile]
            model_alias = {"fromProcessingProfile": training_profile,
                           "toProcessingProfile": heldout_profile,
                           "basis": "matched exposureTimeNs * ISO product"}
    dataset["exposureHoldoutCapturePreparation"] = {
        "sourceCalibration": str(calibration_path),
        "selectedTrainingPoses": pose_ids,
        "trainingExposureIso": {"exposureTimeNs": exposure_settings[0][0],
                                 "iso": exposure_settings[0][1]},
        "heldOutExposureIso": {"exposureTimeNs": exposure_settings[1][0],
                                "iso": exposure_settings[1][1]},
        "addedCaptureCount": len(additions),
        "photometricModelAliasForMatchedExposureProduct": model_alias,
        "framePolicy": "one center H.264 frame per exposure capture; not noise-model data",
        "rawFrameStatisticsAvailable": False,
    }
    (output_dir / "dataset.json").write_text(json.dumps(dataset, indent=2) + "\n")
    return {"dataset": str(output_dir / "dataset.json"), "addedCaptureCount": len(additions),
            "addedProfiles": sorted({row["processingProfileId"] for row in additions}),
            "exposureHoldoutCapturePreparation": dataset["exposureHoldoutCapturePreparation"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_dataset", type=Path)
    parser.add_argument("calibration", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--train-poses", type=int, nargs="+", required=True)
    args = parser.parse_args()
    result = prepare(args.base_dataset, args.calibration, args.output, args.train_poses)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
