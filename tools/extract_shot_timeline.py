#!/usr/bin/env python3
"""Create an analysis-friendly commanded-shot timeline from a capture log."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import statistics


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("log", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    document = json.loads(args.log.read_text(encoding="utf-8"))
    accepted = [event for event in document["events"] if event["type"] == "shot-command-accepted"]
    balls = [event for event in document["events"] if event["type"] == "robot-ball-event"]
    if accepted and len(accepted) != len(balls):
        raise RuntimeError(f"Command/ball count mismatch: {len(accepted)} accepted, {len(balls)} ball events")
    commands = accepted if accepted else [None] * len(balls)
    metadata = document.get("nativeFrameMetadata") or {}
    layout = metadata.get("layout") or []
    frames = [frame for batch in metadata.get("batches") or [] for frame in batch.get("frames") or []]
    video_epoch_offset_ms = None
    first_sensor_timestamp_ns = None
    if frames and "sensorTimestampNs" in layout and "receivedEpochMs" in layout:
        sensor_index = layout.index("sensorTimestampNs")
        epoch_index = layout.index("receivedEpochMs")
        offsets = [frame[epoch_index] - frame[sensor_index] / 1e6 for frame in frames
                   if frame[epoch_index] is not None and frame[sensor_index] is not None]
        if offsets:
            video_epoch_offset_ms = statistics.median(offsets)
            first_sensor_timestamp_ns = frames[0][sensor_index]

    fields = [
        "sample_index", "repetition", "condition_id", "label",
        "speed_mps", "spin_rps", "elevation_deg", "aim_deg", "wheel_a", "wheel_b",
        "modeled_landing_x_m", "modeled_landing_y_m", "modeled_flight_time_s", "modeled_net_clearance_m",
        "transport", "command_accepted_epoch_ms", "command_round_trip_ms",
        "robot_ball_event_epoch_ms", "robot_ball_video_time_s", "command_to_ball_event_ms",
        "robot_event_number", "robot_ball_counter",
    ]
    rows = []
    for command, ball in zip(commands, balls):
        observed = ball["detail"]
        ball_expected = observed.get("expectedShot") or {}
        expected = command["detail"]["expectedShot"] if command else ball_expected
        if command and expected.get("label") != ball_expected.get("label"):
            raise RuntimeError(f"Command/ball label mismatch: {expected.get('label')} vs {ball_expected.get('label')}")
        sample = observed.get("datasetSample") or {}
        params = expected.get("params") or {}
        modeled = expected.get("modeled") or {}
        landing = modeled.get("landing") or {}
        raw = observed.get("raw") or {}
        ball_video_time_s = None
        if video_epoch_offset_ms is not None and first_sensor_timestamp_ns is not None:
            estimated_sensor_ns = (ball["epochMs"] - video_epoch_offset_ms) * 1e6
            ball_video_time_s = round((estimated_sensor_ns - first_sensor_timestamp_ns) / 1e9, 6)
        rows.append({
            "sample_index": sample.get("sampleIndex"),
            "repetition": sample.get("repetition"),
            "condition_id": sample.get("conditionId"),
            "label": sample.get("label") or expected.get("label"),
            "speed_mps": params.get("speedMps"), "spin_rps": params.get("spinRps"),
            "elevation_deg": params.get("elevationDeg"), "aim_deg": params.get("aimDeg"),
            "wheel_a": expected.get("wheelA"), "wheel_b": expected.get("wheelB"),
            "modeled_landing_x_m": landing.get("x"), "modeled_landing_y_m": landing.get("y"),
            "modeled_flight_time_s": landing.get("t"), "modeled_net_clearance_m": modeled.get("netClearanceM"),
            "transport": command["detail"].get("transport") if command else "robot-ball-event-only",
            "command_accepted_epoch_ms": command.get("epochMs") if command else None,
            "command_round_trip_ms": command["detail"].get("commandRoundTripMs") if command else None,
            "robot_ball_event_epoch_ms": ball.get("epochMs"),
            "robot_ball_video_time_s": ball_video_time_s,
            "command_to_ball_event_ms": round(ball["epochMs"] - command["epochMs"], 3) if command else None,
            "robot_event_number": raw.get("eventNumber"), "robot_ball_counter": raw.get("counter"),
        })

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} commanded shots to {args.output}")


if __name__ == "__main__":
    main()
