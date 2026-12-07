#!/usr/bin/env python3
"""Create a lightweight manifest for direct BGR fitting from saved RGB captures.

Targets, scoring masks, and video clips are referenced in place. The fitter
decodes the three selected camera frames on demand and expands each physical
capture into three scalar B/G/R residual blocks with shared geometry.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


CHANNELS = ((0, "blue"), (1, "green"), (2, "red"))


def prepare(source_dataset: Path, rgb_report: Path, output: Path) -> dict:
    source_dataset = Path(source_dataset).resolve()
    rgb_report = Path(rgb_report).resolve()
    output = Path(output).resolve()
    base = json.loads((source_dataset / "dataset.json").read_text())
    diagnostic = json.loads(rgb_report.read_text())
    pose_records = {int(row["pose"]): row for row in diagnostic["perPose"]}
    source_poses = {int(row["id"]): row for row in base["poses"]}
    source_profile = next((row.get("processingProfileId") for row in base["captures"]
                           if row.get("processingProfileId")), None)
    missing = sorted(set(source_poses) - set(pose_records))
    if missing:
        raise ValueError(f"RGB diagnostic has no captures for poses: {missing}")

    captures = []
    for pose in sorted(source_poses):
        color = pose_records[pose]
        target = Path(color["targetPath"]).resolve()
        video = Path(color["videoPath"]).resolve()
        frames = [int(value) for value in color["sampledFrameIndices"]]
        if not target.is_file() or not video.is_file() or not frames:
            raise FileNotFoundError(f"RGB source files are unavailable for pose {pose}.")
        source_row = next(row for row in base["captures"] if int(row["pose"]) == pose)
        mask = (source_dataset / source_row["scoringMaskPath"]).resolve()
        for channel, name in CHANNELS:
            captures.append({
                "pose": pose,
                "patternId": f"pose-{pose:03d}::rgb-perimeter-texture-01",
                "captureId": f"pose-{pose:03d}::rgb-perimeter",
                "targetPath": str(target),
                "scoringMaskPath": str(mask),
                "directVideoPath": str(video),
                "directFrameIndices": frames,
                "colorChannelIndex": channel,
                "colorChannelName": name,
                "band": 1,
                "family": "smooth",
                "stage": "direct-rgb",
                "variant": "rgb-perimeter",
                "inverted": False,
                "processingProfileId": source_profile,
                "frameCount": len(frames),
            })

    manifest = {
        "schema": "monitor-rgb-direct-dataset/v1",
        "sourceDataset": str(source_dataset),
        "sourceRgbDiagnostic": str(rgb_report),
        "camera": base["camera"],
        "display": base["display"],
        "imageFormation": base["imageFormation"],
        "poses": base["poses"],
        "captures": captures,
        "geometryReferenceLabel": base.get("geometryReferenceLabel", "marker PnP reference"),
        "poseReferenceType": base.get("poseReferenceType", "accepted-keypoint-marker-PnP"),
        "photometricModelsByProfile": base.get("photometricModelsByProfile", {}),
        "noiseModelsByProfile": {},
        "rgbCaptureInformation": {
            "channelOrder": "OpenCV BGR",
            "perPoseFrameMedian": "median of the three diagnostic sampled frames",
            "sharedGeometry": True,
            "note": "Three color channels become independent scalar residual rows sharing camera and pose parameters.",
        },
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "dataset.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dataset", type=Path)
    parser.add_argument("rgb_report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    manifest = prepare(args.source_dataset, args.rgb_report, args.output)
    print(json.dumps({"dataset": str(args.output.resolve() / "dataset.json"),
                      "poseCount": len(manifest["poses"]),
                      "rgbCaptureCount": len(manifest["captures"]),
                      "channelOrder": "BGR"}, indent=2))


if __name__ == "__main__":
    main()
