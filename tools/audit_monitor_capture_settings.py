#!/usr/bin/env python3
"""Audit sampled Camera2 settings against saved monitor target frame windows.

Each target points into a shared high-speed MP4.  Camera2 result samples are
timestamped separately from MP4 PTS, so this audit maps their elapsed spans
linearly and records the sampling count and inferred per-target settings.  The
mapping is diagnostic (typically 1-3 results per 10-frame target window), not
a claim that every video frame has a Camera2 result attached.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def _read_sidecar(video_path: Path) -> dict[str, Any]:
    sidecar_path = video_path.with_suffix(".json")
    if not sidecar_path.is_file():
        raise FileNotFoundError(f"Missing Camera2/video metadata sidecar: {sidecar_path}")
    sidecar = json.loads(sidecar_path.read_text())
    metadata = sidecar.get("frameMetadata") or {}
    layout = metadata.get("layout") or []
    frames = metadata.get("frames") or []
    video_times = (sidecar.get("videoMetadata") or {}).get("frameTimestampsSeconds") or []
    if not layout or not frames or not video_times:
        raise ValueError(f"Sidecar lacks sampled frame or MP4 timestamp metadata: {sidecar_path}")
    return {"path": sidecar_path, "layout": layout, "frames": frames,
            "videoTimes": video_times}


def _target_settings(capture: dict[str, Any], sidecar: dict[str, Any]) -> dict[str, Any]:
    layout, frames, video_times = (sidecar["layout"], sidecar["frames"],
                                   sidecar["videoTimes"])
    index = {name: layout.index(name) for name in (
        "sensorTimestampNs", "exposureTimeNs", "iso", "aeLock", "awbLock",
        "redGain", "greenEvenGain", "greenOddGain", "blueGain") if name in layout}
    required = {"sensorTimestampNs", "exposureTimeNs", "iso", "aeLock", "awbLock"}
    if not required.issubset(index):
        raise ValueError(f"Camera2 metadata is missing fields: {sorted(required-set(index))}")

    sensor_times = [int(row[index["sensorTimestampNs"]]) for row in frames]
    sensor_start, sensor_end = sensor_times[0], sensor_times[-1]
    video_start, video_end = float(video_times[0]), float(video_times[-1])
    if sensor_end <= sensor_start or video_end <= video_start:
        raise ValueError("Camera2/MP4 timestamp ranges are not increasing.")
    mapped_times = [video_start + (timestamp-sensor_start) *
                    (video_end-video_start) / (sensor_end-sensor_start)
                    for timestamp in sensor_times]

    first, end = map(int, capture["frameWindow"])
    if first < 0 or end <= first or end > len(video_times):
        raise ValueError(f"Invalid target frame window {capture['frameWindow']}.")
    target_start, target_end = float(video_times[first]), float(video_times[end-1])
    selected = [i for i, timestamp in enumerate(mapped_times)
                if target_start <= timestamp <= target_end]
    fallback = False
    if not selected:
        center = (target_start + target_end) / 2.0
        selected = [min(range(len(mapped_times)),
                         key=lambda i: abs(mapped_times[i]-center))]
        fallback = True

    def values(field: str) -> list[Any]:
        if field not in index:
            return []
        return sorted({frames[i][index[field]] for i in selected
                       if frames[i][index[field]] is not None})

    gains = []
    if all(field in index for field in ("redGain", "greenEvenGain", "greenOddGain", "blueGain")):
        gains = sorted({tuple(float(frames[i][index[field]]) for field in
                              ("redGain", "greenEvenGain", "greenOddGain", "blueGain"))
                        for i in selected
                        if all(frames[i][index[field]] is not None for field in
                               ("redGain", "greenEvenGain", "greenOddGain", "blueGain"))})
    profile = capture.get("profile") or {}
    sweep_config = profile.get("sweepConfiguration") or {}
    return {
        "captureId": capture.get("id"), "target": capture.get("target"),
        "pose": capture.get("pose"), "frameWindow": [first, end],
        "metadataSampleCount": len(selected), "nearestSampleFallback": fallback,
        "exposureTimeNs": values("exposureTimeNs"), "iso": values("iso"),
        "aeLock": values("aeLock"), "awbLock": values("awbLock"),
        "awbLockRequested": bool(sweep_config.get("lockWhiteBalance", False)),
        "awbLockAvailable": profile.get("awbLockAvailable"),
        "colorCorrectionGainsRGGB": [list(value) for value in gains],
        "stableExposureIso": len(values("exposureTimeNs")) == 1 and len(values("iso")) == 1,
        "stableColorCorrectionGains": len(gains) <= 1,
        "metadataSidecar": str(sidecar["path"]),
    }


def audit(calibration_path: Path, mode_name: str = "720p240") -> dict[str, Any]:
    calibration_path = Path(calibration_path).resolve()
    calibration = json.loads(calibration_path.read_text())
    mode = calibration.get("modes", {}).get(mode_name)
    if mode is None:
        raise ValueError(f"Calibration has no camera mode {mode_name!r}.")
    results, errors = [], []
    cache: dict[Path, dict[str, Any]] = {}
    for sequence in mode.get("directAlignmentCaptureSequences", []):
        for capture in sequence.get("captures", []):
            video_path = Path(capture["videoPath"]).resolve()
            try:
                if video_path not in cache:
                    cache[video_path] = _read_sidecar(video_path)
                sidecar = cache[video_path]
                results.append(_target_settings(capture, sidecar))
            except (OSError, ValueError, KeyError, TypeError) as error:
                errors.append({"pose": sequence.get("pose"),
                               "target": capture.get("target"),
                               "videoPath": str(video_path), "error": str(error)})

    def distribution(field: str) -> dict[str, int]:
        return {key: count for key, count in sorted(Counter(
            json.dumps(row[field], sort_keys=True) for row in results).items())}

    gain_states_by_pose: dict[Any, set[tuple[tuple[float, ...], ...]]] = {}
    for row in results:
        gain_states_by_pose.setdefault(row["pose"], set()).add(
            tuple(tuple(gain) for gain in row["colorCorrectionGainsRGGB"]))

    return {
        "schema": "monitor-capture-settings-window-audit/v1",
        "calibration": str(calibration_path), "mode": mode_name,
        "settingsWindowMapping": "Linear endpoint alignment of sampled Camera2 sensor timestamps to MP4 PTS; diagnostic due sparse metadata sampling.",
        "targetCount": len(results), "captureErrors": errors,
        "summary": {
            "stableExposureIsoTargets": sum(row["stableExposureIso"] for row in results),
            "stableColorCorrectionTargets": sum(row["stableColorCorrectionGains"] for row in results),
            "targetsWithAwbLocked": sum(row["awbLock"] == [True] for row in results),
            "targetsWithAwbLockRequested": sum(row["awbLockRequested"] for row in results),
            "targetsWithAwbLockAvailable": sum(row["awbLockAvailable"] is True for row in results),
            "targetsWithAeLocked": sum(row["aeLock"] == [True] for row in results),
            "exposureTimeNsDistribution": distribution("exposureTimeNs"),
            "isoDistribution": distribution("iso"),
            "awbLockDistribution": distribution("awbLock"),
            "aeLockDistribution": distribution("aeLock"),
            "colorCorrectionGainStateCount": len({tuple(gain)
                for row in results for gain in row["colorCorrectionGainsRGGB"]}),
            "posesWithMultipleGainStates": sorted(
                pose for pose, states in gain_states_by_pose.items() if len(states) > 1),
        },
        "targets": results,
        "limitations": [
            "Camera2 results are sampled rather than attached to every MP4 frame.",
            "Endpoint time alignment can be off by a metadata sampling interval.",
            "Use this audit to find settings drift; do not treat it as a per-pixel exposure correction.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calibration", type=Path,
                        help="Capture-session calibration.json with direct target frame windows")
    parser.add_argument("--mode", default="720p240")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.calibration, args.mode)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"output": str(args.output.resolve()),
                      "targets": report["targetCount"],
                      "summary": report["summary"],
                      "captureErrors": len(report["captureErrors"])}, indent=2))


if __name__ == "__main__":
    main()
