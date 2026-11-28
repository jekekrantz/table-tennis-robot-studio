"""Expose the 2026-11-18 forty-shot experiment in the estimation workspace.

This adapter wraps the archived single-shot camera files in the recording schema
used by the current workspace. Video and audio are hard-linked, not re-encoded.
Analysis comes from the calibrated RANSAC replay outputs already on disk.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import cv2
import numpy as np

from tools.drill_workspace import Workspace, write_json
from tools.video_timing import inspect_video

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "artifacts/camera-pipeline/matched-randomized-40-20261118"
ANALYSIS = SOURCE / "best-pipeline-ransac-calibrated-720p240"
RUN_BASE = ANALYSIS / "drill-run-1795030000000-capture-single-shots"
RUN_HELD = ANALYSIS / "drill-run-1795030000001-capture-single-shots"
DEST = ROOT / "artifacts/drill-datasets/2026-11-18-40-ball-workspace"


def read(path):
    return json.loads(path.read_text())


def dump_csv(path, headers, rows):
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def link_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    try:
        destination.hardlink_to(source)
    except OSError:
        shutil.copy2(source, destination)


def legacy_files(shot):
    folder = SOURCE / "720p240" / f"shot-{shot:02d}"
    manifest = read(folder / "manifest.json")
    prefix = manifest["requestedCapture"]["captureId"]
    return folder, manifest, folder / f"{prefix}.mp4", folder / f"{prefix}.wav", folder / f"{prefix}.json"


def calibrated_fit_rows():
    rows = {}
    for run in (RUN_BASE, RUN_HELD):
        observations = read(run / "observations.json")["shots"]
        trajectories = read(run / "trajectories.json")["shots"]
        for observation, trajectory in zip(observations, trajectories, strict=True):
            if observation["number"] != trajectory["number"]:
                raise ValueError("Calibrated observation and trajectory shot order differs")
            rows[observation["number"]] = observation, trajectory
    if set(rows) != set(range(1, 41)):
        raise ValueError("Expected calibrated RANSAC replay outputs for shots 1 through 40")
    return rows


def create_recording(shot, out, fit_row, timestamp):
    folder, legacy, video, wav, camera_metadata_path = legacy_files(shot)
    run = f"drill-run-{timestamp}-capture-legacy40"
    directory = out / run
    directory.mkdir(parents=True, exist_ok=True)
    link_file(video, directory / f"{run}.mp4")
    link_file(wav, directory / f"{run}.wav")

    timing = inspect_video(video)
    if (timing["stream"]["width"], timing["stream"]["height"]) != (1280, 720):
        raise ValueError(f"Unexpected video dimensions for shot {shot}")
    frames = timing["frames"]
    pts_ns = np.array([int(row["pts_ns"]) for row in frames], dtype=np.int64)
    if len(pts_ns) < 2 or np.any(np.diff(pts_ns) <= 0):
        raise ValueError(f"Invalid frame timing for shot {shot}")
    sensor_start = 1_000_000_000_000 + shot * 10_000_000_000
    sensor_ns = sensor_start + pts_ns - pts_ns[0]
    elapsed_start = sensor_start
    epoch_ms = 1795030000000 + shot * 10000
    duration_ms = int(round((pts_ns[-1] - pts_ns[0]) / 1e6))

    dump_csv(directory / f"{run}-video-timestamps.csv",
             ["sample_index", "presentation_time_us"],
             [(i, int(round(int(row["pts_ns"]) / 1000))) for i, row in enumerate(frames)])
    dump_csv(directory / f"{run}-frame-alignment.csv",
             ["sample_index", "camera_result_index", "sensor_timestamp_ns"],
             [(i, i, int(ns)) for i, ns in enumerate(sensor_ns)])

    metadata = read(camera_metadata_path)["frameMetadata"]
    layout = metadata["layout"]
    values = metadata["frames"]
    def median(key, default):
        column = layout.index(key)
        finite = [float(row[column]) for row in values if row[column] is not None]
        return int(round(float(np.median(finite)))) if finite else default
    exposure = median("exposureTimeNs", 4_000_000)
    iso = median("iso", 1000)
    skew = median("rollingShutterSkewNs", 0)
    focus = median("focusDistanceDiopters", 1.2)
    camera_layout = ["sensorTimestampNs", "receivedElapsedRealtimeNs", "receivedEpochMs",
                     "frameNumber", "exposureTimeNs", "iso", "frameDurationNs",
                     "rollingShutterSkewNs", "focusDistanceDiopters"]
    camera_rows = []
    for index, ns in enumerate(sensor_ns):
        camera_rows.append([int(ns), int(ns + 50_000_000), int(epoch_ms + (ns - sensor_start) / 1e6),
                            index, exposure, iso, int(np.median(np.diff(pts_ns))) if len(pts_ns) > 1 else 4_166_667,
                            skew, focus])
    (directory / f"{run}-camera-frames.jsonl").write_text(
        json.dumps({"droppedFrames": 0, "captureResultSamplingStride": 1,
                    "layout": camera_layout, "frames": camera_rows}, separators=(",", ":")) + "\n")

    command = legacy["shot"]["params"]
    fire = float(fit_row[0]["robotEventSeconds"])
    event = {"type": "robot-ball-event", "monotonicMs": fire * 1000,
             "epochMs": epoch_ms + fire * 1000,
             "detail": {"raw": {"receivedAt": fire * 1000},
                        "expectedShot": {"params": command,
                                         "wheelA": legacy["shot"]["shot"]["wheelA"],
                                         "wheelB": legacy["shot"]["shot"]["wheelB"],
                                         "label": f"Shot {shot:02d}"}}}
    (directory / f"{run}-shot-events.jsonl").write_text(json.dumps(event, separators=(",", ":")) + "\n")

    capture = {
        "schema": "table-tennis-robot-studio/drill-run/v1", "id": run, "status": "complete",
        "startedAt": legacy.get("requestedAt", "2026-11-18T00:00:00Z"),
        "clockStart": {"performanceMs": 0, "elapsedRealtimeNs": elapsed_start},
        "clockEnd": {"performanceMs": duration_ms, "elapsedRealtimeNs": elapsed_start + duration_ms * 1_000_000},
        "camera": {"timestampSource": "realtime", "width": 1280, "height": 720,
                   "fps": 240, "exposureTimeNs": exposure, "iso": iso},
        "videoFrameCoverage": {"encodedSamples": len(frames)}, "servedBallEvents": 1,
        "drill": {"name": "40 ball dataset · calibrated RANSAC replay",
                  "nodes": [{"type": "shot", "params": command}]},
        "legacyShot": shot,
    }
    write_json(directory / f"{run}-manifest.json", capture)

    observation, trajectory = fit_row
    observation = {**observation, "number": 1}
    trajectory = {**trajectory, "number": 1}
    estimate = None
    return run, capture, observation, trajectory


def build(args):
    runs_root = DEST / "recordings"
    estimate_root = DEST / "analysis"
    ready = (runs_root.is_dir() and estimate_root.is_dir()
             and len(list(runs_root.glob("drill-run-*"))) == 40
             and len(list(estimate_root.glob("drill-run-*"))) == 40)
    if not ready:
        if DEST.exists():
            shutil.rmtree(DEST)
        runs_root.mkdir(parents=True)
        estimate_root.mkdir(parents=True)
        fit_rows = calibrated_fit_rows()
        camera = read(ANALYSIS / "camera.json")
        for shot in range(1, 41):
            name, manifest, observation, trajectory = create_recording(
                shot, runs_root, fit_rows[shot], 1796000000000 + shot)
            out = estimate_root / name
            out.mkdir()
            write_json(out / "camera.json", camera)
            write_json(out / "observations.json", {
                "frames": manifest["videoFrameCoverage"]["encodedSamples"],
                "medianExposureMs": manifest["camera"]["exposureTimeNs"] / 1e6,
                "shots": [observation]})
            write_json(out / "trajectories.json", {
                "physics": read(ANALYSIS / RUN_BASE.name / "trajectories.json")["physics"],
                "shots": [trajectory]})
            cap = runs_root / name
            source_video = next(cap.glob("*.mp4"))
            image = cv2.VideoCapture(str(source_video))
            ok, frame = image.read()
            image.release()
            if not ok:
                raise ValueError(f"Could not decode shot {shot} video")
            cv2.imwrite(str(out / "reference.png"), frame)

        write_json(estimate_root / "source.json", {
            "sourceDataset": str(SOURCE),
            "pipeline": "Calibrated monitor intrinsics + distortion; paired-shadow proposals; calibrated RANSAC association; physics trajectory fit",
            "camera": str(ANALYSIS / "camera.json"),
            "detector": str(SOURCE / "ball-detection-paired-shadow-720p240/candidates.json"),
            "ransac": str(ANALYSIS / "ransac-trajectories.json"),
            "note": "This viewer adapter reuses archived fit outputs; it does not claim a fresh detector or trajectory run."})
    joint = SOURCE / "joint-trajectories-3d"
    if not (joint / "index.html").is_file():
        raise ValueError(f"Missing existing joint trajectory viewer: {joint}")

    workspace = Workspace(args.workspace)
    workspace.create()
    # Keep the catalog IDs stable when the adapter is re-run.
    dataset_id = "drill-" + hashlib.sha256("\n".join(
        path.name for path in sorted(runs_root.glob("drill-run-*"))).encode()).hexdigest()[:20]
    if (workspace.folder("datasets", dataset_id) / "manifest.json").is_file():
        _, dataset = workspace.entry("datasets", dataset_id)
    else:
        dataset = workspace.import_dataset(str(runs_root), "40 ball dataset · 720p 240 fps · 4 ms")
    estimate = workspace.import_estimate([dataset["id"]], str(estimate_root),
        "Calibrated RANSAC + physics trajectory fits · archived best pipeline",
        joint_review=str(joint))
    print(json.dumps({"dataset": dataset["id"], "estimate": estimate["id"],
                      "workspace": str(workspace.root), "recordings": 40,
                      "estimateSource": str(estimate_root)}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path,
                        default=ROOT / "table-tennis-data")
    args = parser.parse_args()
    build(args)


if __name__ == "__main__":
    main()
