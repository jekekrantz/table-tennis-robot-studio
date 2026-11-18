#!/usr/bin/env python3
"""Read video timing and display metadata without decoding frames into RAM.

Requires ffprobe from FFmpeg. Timestamps remain integer nanoseconds in JSON;
uncertain or missing encoder-to-sensor associations are explicitly null.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class FrameTiming:
    encoded_index: int
    pts_ns: int | None
    duration_ns: int | None
    sensor_timestamp_ns: int | None = None
    exposure_ns: int | None = None
    rolling_skew_ns: int | None = None
    timestamp_base: str = "container_pts"
    matching_confidence: float = 0.0
    interpolation: bool = False
    timing_sigma_ns: int | None = None


def _int_ns(value: Any, time_base: Any) -> int | None:
    if value in (None, "N/A", "") or not time_base:
        return None
    numerator, denominator = (int(part) for part in str(time_base).split("/", 1))
    return (int(value) * numerator * 1_000_000_000) // denominator


def _rotation(stream: dict[str, Any]) -> int:
    for side in stream.get("side_data_list", []):
        if "rotation" in side:
            # ffprobe's display-matrix angle is counterclockwise; our pixel
            # transforms explicitly take clockwise degrees.
            return (-int(round(float(side["rotation"])))) % 360
    try:
        return int(round(float(stream.get("tags", {}).get("rotate", 0)))) % 360
    except (TypeError, ValueError):
        return 0


def encoded_to_display(x: float, y: float, width: int, height: int, rotation_deg: int) -> tuple[float, float]:
    """Map encoded pixel-center coordinates through container display rotation."""
    rotation = rotation_deg % 360
    if rotation == 0:
        return x, y
    if rotation == 90:
        return height - 1 - y, x
    if rotation == 180:
        return width - 1 - x, height - 1 - y
    if rotation == 270:
        return y, width - 1 - x
    raise ValueError("rotation must be a multiple of 90 degrees")


def display_to_encoded(x: float, y: float, width: int, height: int, rotation_deg: int) -> tuple[float, float]:
    rotation = rotation_deg % 360
    if rotation == 0:
        return x, y
    if rotation == 90:
        return y, height - 1 - x
    if rotation == 180:
        return width - 1 - x, height - 1 - y
    if rotation == 270:
        return width - 1 - y, x
    raise ValueError("rotation must be a multiple of 90 degrees")


def encoded_to_sensor(x: float, y: float, crop: tuple[float, float, float, float], size: tuple[int, int]) -> tuple[float, float]:
    """Map encoded pixels into the sensor crop (left, top, width, height)."""
    left, top, crop_width, crop_height = crop
    width, height = size
    return left + (x + .5) * crop_width / width - .5, top + (y + .5) * crop_height / height - .5


def sensor_to_encoded(x: float, y: float, crop: tuple[float, float, float, float], size: tuple[int, int]) -> tuple[float, float]:
    left, top, crop_width, crop_height = crop
    width, height = size
    return (x - left + .5) * width / crop_width - .5, (y - top + .5) * height / crop_height - .5


def normalize_luma(value: float, pixel_range: str, bit_depth: int = 8) -> float:
    """Normalize one decoded Y code to [0,1] using declared video range."""
    scale = 1 << (bit_depth - 8)
    if pixel_range == "limited":
        low, high = 16 * scale, 235 * scale
    elif pixel_range == "full":
        low, high = 0, (1 << bit_depth) - 1
    else:
        raise ValueError("pixel range must be explicitly limited or full")
    return min(1.0, max(0.0, (float(value) - low) / (high - low)))


def inspect_video(path: Path, ffprobe: str = "ffprobe") -> dict[str, Any]:
    stream_command = [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", str(path)]
    frame_command = [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_frames", "-show_entries",
                     "frame=best_effort_timestamp,pkt_pts,pkt_duration,pkt_duration_time,best_effort_timestamp_time", "-of", "json", str(path)]
    stream_payload = json.loads(subprocess.run(stream_command, check=True, capture_output=True, text=True).stdout)
    frame_payload = json.loads(subprocess.run(frame_command, check=True, capture_output=True, text=True).stdout)
    streams = stream_payload.get("streams", [])
    if not streams:
        raise ValueError(f"No video stream found in {path}")
    stream = streams[0]
    time_base = stream.get("time_base")
    frames: list[FrameTiming] = []
    for index, frame in enumerate(frame_payload.get("frames", [])):
        pts = frame.get("best_effort_timestamp", frame.get("pkt_pts"))
        duration = frame.get("pkt_duration")
        pts_ns = _int_ns(pts, time_base)
        duration_ns = _int_ns(duration, time_base)
        if duration_ns is None and frame.get("pkt_duration_time") not in (None, "N/A"):
            duration_ns = round(float(frame["pkt_duration_time"]) * 1e9)
        frames.append(FrameTiming(index, pts_ns, duration_ns))
    pixel_range = stream.get("color_range") or "unspecified"
    if pixel_range == "tv":
        pixel_range = "limited"
    elif pixel_range == "pc":
        pixel_range = "full"
    rotation = _rotation(stream)
    width, height = int(stream["width"]), int(stream["height"])
    display_width, display_height = (height, width) if rotation in (90, 270) else (width, height)
    return {
        "schema": "table-tennis-robot-studio/frame-timing/v1",
        "source": str(path.resolve()),
        "stream": {"codec": stream.get("codec_name"), "width": width, "height": height,
                   "pixelFormat": stream.get("pix_fmt"), "pixelRange": pixel_range,
                   "colorSpace": stream.get("color_space"), "transfer": stream.get("color_transfer"),
                   "primaries": stream.get("color_primaries"), "sampleAspectRatio": stream.get("sample_aspect_ratio"),
                   "timeBase": time_base, "rotationDeg": rotation,
                   "displayWidth": display_width, "displayHeight": display_height,
                   "orientationTransform": f"rotate-{rotation}-clockwise"},
        "frames": [asdict(frame) for frame in frames],
        "summary": summarize(frames),
    }


def summarize(frames: list[FrameTiming]) -> dict[str, Any]:
    pts = [frame.pts_ns for frame in frames if frame.pts_ns is not None]
    intervals = [b - a for a, b in zip(pts, pts[1:])]
    positive = sorted(delta for delta in intervals if delta > 0)
    median = positive[len(positive) // 2] if positive else None
    estimated_dropped = sum(max(0, round(delta / median) - 1) for delta in intervals if median and delta > median * 1.5)
    return {"frameCount": len(frames), "ptsCount": len(pts),
            "firstPtsNs": pts[0] if pts else None,
            "lastPtsNs": pts[-1] if pts else None,
            "nonIncreasingIntervals": sum(delta <= 0 for delta in intervals),
            "estimatedDroppedFrames": estimated_dropped,
            "dropEstimateMethod": "interval multiples of median positive PTS interval; variable cadence can create false positives",
            "missingPts": len(frames) - len(pts),
            "intervalCount": len(intervals),
            "medianPositiveIntervalNs": median,
            "positiveIntervalMinNs": positive[0] if positive else None,
            "positiveIntervalMaxNs": positive[-1] if positive else None,
            "estimatedFps": 1e9 / median if median else None,
            "ptsAreContainerTimes": True,
            "sensorMatching": "unavailable"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = inspect_video(args.video, args.ffprobe)
    rendered = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
