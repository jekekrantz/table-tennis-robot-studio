#!/usr/bin/env python3
"""Measure repeated marker-corner detections in saved 720p240 tracking clips."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import time

import cv2
import numpy as np

try:
    from .monitor_camera_calibration import Pattern
except ImportError:
    from monitor_camera_calibration import Pattern


def sample_indices(total):
    """Use exactly the frame selection in monitor_camera_calibration.video_frames."""
    if total < 2:
        return []
    return sorted(set(np.linspace(total * .25, total * .85, 7).astype(int).tolist()))


def summarize_frames(frames, pattern_corners):
    """Summarize ID-keyed corner observations after removing global translation.

    Global shifts are estimated from all common corners, via a median relative
    to each corner's across-frame median. This removes translation only. The
    remaining covariance can still include rotation, deformation, lighting,
    coding artifacts, and the detector's errors; it is not pure sensor noise.
    """
    observations = {}
    for frame_index, markers in enumerate(frames):
        for marker_id, points in markers.items():
            if marker_id not in pattern_corners:
                continue
            for corner_index, xy in enumerate(np.asarray(points).reshape(4, 2)):
                if np.isfinite(xy).all():
                    observations.setdefault((int(marker_id), corner_index), []).append(
                        (frame_index, np.asarray(xy, dtype=float)))
    centers = {key: np.median(np.asarray([xy for _, xy in rows]), axis=0)
               for key, rows in observations.items() if len(rows) >= 2}
    shifts = []
    supports = []
    for frame_index in range(len(frames)):
        differences = [xy - centers[key] for key, rows in observations.items()
                       if key in centers for idx, xy in rows if idx == frame_index]
        supports.append(len(differences))
        shifts.append(np.median(differences, axis=0) if differences else np.array([np.nan, np.nan]))
    corrected_scatter = np.zeros((2, 2), dtype=float)
    raw_scatter = np.zeros((2, 2), dtype=float)
    dof = 0
    pair_count = 0
    corners = []
    for (marker_id, corner_index), rows in sorted(observations.items()):
        rows = [(idx, xy) for idx, xy in rows if np.isfinite(shifts[idx]).all()]
        if len(rows) < 2:
            continue
        indices = [idx for idx, _ in rows]
        raw = np.stack([xy for _, xy in rows])
        corrected = raw - np.stack([shifts[idx] for idx in indices])
        raw_delta = raw - raw.mean(axis=0)
        centered = corrected - corrected.mean(axis=0)
        raw_cov = raw_delta.T @ raw_delta / (len(rows)-1)
        cov = centered.T @ centered / (len(rows)-1)
        raw_scatter += raw_cov * (len(rows)-1)
        corrected_scatter += cov * (len(rows)-1)
        dof += len(rows)-1
        pairs = len(rows)*(len(rows)-1)//2
        pair_count += pairs
        corners.append({"markerId": marker_id, "cornerIndex": corner_index,
                        "objectPointMm": np.asarray(pattern_corners[marker_id][corner_index], dtype=float).tolist(),
                        "sampleCount": len(rows), "pairCount": pairs, "frameSlots": indices,
                        "observationsImagePx": raw.tolist(),
                        "meanImagePx": raw.mean(axis=0).tolist(),
                        "covarianceRawPx2": raw_cov.tolist(),
                        "covarianceTranslationRemovedPx2": cov.tolist()})
    return {"frames": [{"globalTranslationPx": shift.tolist() if np.isfinite(shift).all() else None,
                        "commonCornerCount": count} for shift, count in zip(shifts, supports)],
            "corners": corners, "cornerCount": len(corners), "pairCount": pair_count,
            "degreesOfFreedom": dof,
            "rawCovariancePx2": (raw_scatter / dof).tolist() if dof else None,
            "translationRemovedCovariancePx2": (corrected_scatter / dof).tolist() if dof else None}


def analyze(session, output):
    session = Path(session).resolve()
    calibration = json.loads((session / "calibration.json").read_text())
    display = calibration["display"]
    pattern = Pattern(tuple(display["geometry"][:2]), tuple(display["mm"]),
                      float(display["radiusMm"]), 0)
    archives = sorted(session.glob("position-*-capture-*/720p240-points.npz"))
    if not archives:
        raise ValueError("No accepted 720p240 point archives were found.")
    total_scatter = np.zeros((2, 2), dtype=float)
    total_raw = np.zeros((2, 2), dtype=float)
    dof = pair_count = 0
    clips = []
    validated_targets = {}
    start = time.monotonic()
    for archive in archives:
        folder = archive.parent
        with np.load(archive, allow_pickle=False) as data:
            pose = int(np.asarray(data["pose"]).reshape(-1)[0])
        capture_number = int(folder.name.rsplit("capture-", 1)[1])
        target = session / f"target-{capture_number:02d}.png"
        target_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        if target_hash not in validated_targets:
            image = cv2.imread(str(target), cv2.IMREAD_GRAYSCALE)
            if image is None or not np.array_equal(image, pattern.image):
                raise ValueError(f"Target differs from generated variant 0: {target}")
            validated_targets[target_hash] = str(target)
        videos = sorted(folder.glob("*-720p240.mp4"))
        if len(videos) != 1:
            raise ValueError(f"Expected exactly one 720p240 clip in {folder}, got {len(videos)}")
        video = videos[0]
        sidecar = video.with_suffix(".json")
        metadata = json.loads(sidecar.read_text())
        cap = cv2.VideoCapture(str(video))
        cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        if not 228 <= fps <= 252:
            raise ValueError(f"Expected 240 fps, got {fps} for {video}")
        indices = sample_indices(total)
        timestamps = metadata.get("videoMetadata", {}).get("frameTimestampsSeconds", [])
        if not indices or len(timestamps) != total:
            raise ValueError(f"Frame timestamps missing or inconsistent for {video}")
        frames = []
        try:
            for index in range(indices[-1] + 1):
                if not cap.grab():
                    raise ValueError(f"Failed decoding frame {index}: {video}")
                if index in indices:
                    ok, frame = cap.retrieve()
                    if not ok or frame.shape[:2] != (720, 1280):
                        raise ValueError(f"Invalid frame {index}: {video}")
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    frames.append(pattern.detect(gray))
        finally:
            cap.release()
        result = summarize_frames(frames, pattern.corners)
        for slot, frame in enumerate(result["frames"]):
            frame.update({"frameIndex": indices[slot], "presentationTimeSeconds": timestamps[indices[slot]],
                          "detectedMarkerCount": len(frames[slot])})
        supported_frames = [frame for frame in result["frames"]
                            if frame["globalTranslationPx"] is not None]
        if len(supported_frames) >= 2:
            shift_values = np.asarray([frame["globalTranslationPx"] for frame in supported_frames])
            frame_times = np.asarray([frame["presentationTimeSeconds"] for frame in supported_frames])
            centered_times = frame_times - frame_times.mean()
            time_variance = float(centered_times @ centered_times)
            drift = ((centered_times[:, None] * shift_values).sum(axis=0) / time_variance
                     if time_variance > 0 else None)
            result["globalMotion"] = {
                "supportedFrames": len(supported_frames),
                "timeSpanSeconds": float(np.ptp(frame_times)),
                "translationRangePerAxisPx": np.ptp(shift_values, axis=0).tolist(),
                "maxTranslationNormPx": float(np.linalg.norm(shift_values, axis=1).max()),
                "linearDriftPerAxisPxPerSecond": drift.tolist() if drift is not None else None,
            }
        else:
            result["globalMotion"] = None
        count = result["degreesOfFreedom"]
        if count:
            total_scatter += np.asarray(result["translationRemovedCovariancePx2"]) * count
            total_raw += np.asarray(result["rawCovariancePx2"]) * count
            dof += count
        pair_count += result["pairCount"]
        result.update({"pose": pose, "capture": capture_number, "videoPath": str(video),
                       "sidecarPath": str(sidecar), "pointArchivePath": str(archive),
                       "targetPath": str(target), "targetSha256": target_hash,
                       "frameCount": total, "nominalFps": fps})
        clips.append(result)
        print(f"Analyzed {len(clips)}/{len(archives)} clips in {time.monotonic()-start:.1f}s", flush=True)
    if not dof:
        raise ValueError("No repeat corner observations available.")
    cov = total_scatter / dof
    raw_cov = total_raw / dof
    report = {"schema": "monitor-marker-repeatability/v1", "sourceSession": str(session),
              "calibrationPath": str(session / "calibration.json"),
              "pattern": {"variant": 0, "markerCount": len(pattern.corners),
                          "displayPixels": list(pattern.size), "displayMm": display["mm"],
                          "radiusMm": float(display["radiusMm"]), "targetHashes": validated_targets},
              "method": {"frameSelection": "seven equally spaced indices from 25% to 85% of frame count, matching video_frames",
                         "timestamps": "container presentation timestamps from clip sidecar; no sensor timestamp mapping asserted",
                         "globalMotion": "per-frame median corner translation relative to per-corner temporal median",
                         "covariance": "within-clip sample covariance, pooled with n-1 degrees of freedom after removing global translation",
                         "limitations": ["Global translation estimated from the same observations slightly reduces apparent repeat variance.",
                           "Rotation, local motion, display timing, illumination changes and H.264 correlation remain in the residual.",
                           "Temporal samples are not necessarily independent; no uncertainty of the mean is inferred.",
                           "Repeat covariance does not measure persistent detector bias or prove geometric accuracy."]},
              "summary": {"clips": len(clips), "repeatCornerCount": sum(c["cornerCount"] for c in clips),
                          "cornerFramePairCount": pair_count, "degreesOfFreedom": dof,
                          "rawCovariancePx2": raw_cov.tolist(),
                          "translationRemovedCovariancePx2": cov.tolist(),
                          "rawPerAxisSigmaPx": np.sqrt(np.diag(raw_cov)).tolist(),
                          "translationRemovedPerAxisSigmaPx": np.sqrt(np.diag(cov)).tolist()},
              "clips": clips}
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = analyze(args.session, args.output)
    print(json.dumps(result["summary"], indent=2), flush=True)


if __name__ == "__main__":
    main()
