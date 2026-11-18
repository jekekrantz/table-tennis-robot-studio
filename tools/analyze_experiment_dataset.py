#!/usr/bin/env python3
"""Split and analyze every commanded shot in a retained experiment capture.

The shot timeline provides the Camera2-aligned video time of each robot ball
event.  Each extracted clip retains enough quiet pre-roll for the static
background estimator, and its audio metadata is rebased to the clip origin.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("timeline_csv", type=Path)
    parser.add_argument("audio_json", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--pre-roll", type=float, default=0.75)
    parser.add_argument("--post-roll", type=float, default=0.75)
    parser.add_argument("--work-width", type=int, default=960)
    return parser.parse_args()


def run(command: list[str]) -> None:
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def rebase_audio(source: dict, start_seconds: float, duration_seconds: float) -> dict:
    result = dict(source)
    source_start = int(source["startElapsedRealtimeNs"])
    clip_start = source_start + round(start_seconds * 1e9)
    clip_stop = clip_start + round(duration_seconds * 1e9)
    result["startElapsedRealtimeNs"] = clip_start
    result["startEpochMs"] = int(source["startEpochMs"]) + round(start_seconds * 1000)
    result["stopElapsedRealtimeNs"] = clip_stop
    result["sourceClipOffsetSeconds"] = start_seconds
    result["sourceCaptureStartElapsedRealtimeNs"] = source_start
    result["acousticImpactCandidates"] = [
        item for item in source.get("acousticImpactCandidates", [])
        if clip_start <= int(item.get("timeElapsedRealtimeNs", item.get("timeMonotonicNs", -1))) <= clip_stop
    ]
    return result


def main() -> None:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    audio = json.loads(args.audio_json.read_text())
    rows = list(csv.DictReader(args.timeline_csv.open(newline="")))
    summary: list[dict] = []
    analyzer = Path(__file__).with_name("analyze_ball_capture.py")

    for row in rows:
        index = int(row["sample_index"])
        event_time = float(row["robot_ball_video_time_s"])
        start = max(0.0, event_time - args.pre_roll)
        duration = args.pre_roll + args.post_roll
        shot_dir = args.output_dir / f"shot-{index:02d}-{row['condition_id']}"
        shot_dir.mkdir(parents=True, exist_ok=True)
        clip = shot_dir / "source.mp4"
        clip_audio = shot_dir / "audio.json"
        run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{start:.6f}", "-i", str(args.video), "-t", f"{duration:.6f}",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(clip),
        ])
        clip_audio.write_text(json.dumps(rebase_audio(audio, start, duration), indent=2) + "\n")
        result = {
            "sample_index": index,
            "condition_id": row["condition_id"],
            "repetition": int(row["repetition"]),
            "command_speed_mps": float(row["speed_mps"]),
            "command_spin_rps": float(row["spin_rps"]),
            "command_elevation_deg": float(row["elevation_deg"]),
            "command_aim_deg": float(row["aim_deg"]),
            "status": "failed",
        }
        try:
            completed = subprocess.run([
                sys.executable, str(analyzer), str(clip), "--audio-json", str(clip_audio),
                "--output-dir", str(shot_dir / "tracking"), "--work-width", str(args.work_width),
            ], check=True, capture_output=True, text=True)
            analysis = json.loads(completed.stdout)
            result.update({
                "status": "tracked",
                "observation_count": analysis.get("track", {}).get("pointCount"),
                "coverage": analysis.get("track", {}).get("coverage"),
                "visual_bounce_count": len(analysis.get("visualBounces", [])),
                "first_visual_bounce_s": (
                    analysis["visualBounces"][0]["timeSeconds"] if analysis.get("visualBounces") else None
                ),
            })
        except subprocess.CalledProcessError as error:
            result["error"] = (error.stderr or error.stdout or str(error)).strip()[-500:]
        summary.append(result)
        print(f"[{index:02d}/{len(rows):02d}] {row['condition_id']}: {result['status']}", flush=True)

    fields = list(summary[0].keys())
    for item in summary:
        for key in item:
            if key not in fields:
                fields.append(key)
    with (args.output_dir / "tracking-summary.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(summary)
    payload = {
        "schema": "table-tennis-robot-studio/experiment-tracking-summary/v1",
        "shots": summary,
        "tracked": sum(item["status"] == "tracked" for item in summary),
        "failed": sum(item["status"] != "tracked" for item in summary),
    }
    (args.output_dir / "tracking-summary.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(json.dumps({"tracked": payload["tracked"], "failed": payload["failed"]}, indent=2))


if __name__ == "__main__":
    main()
