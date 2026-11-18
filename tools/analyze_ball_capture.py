#!/usr/bin/env python3
"""Track a white table-tennis ball in a tripod video and align raw-mic impacts.

This is a development/offline implementation for captured Android MP4 + audio
diagnostics.  It deliberately uses a static-background, semi-dense detector so
the algorithm remains inspectable before it is ported to the phone runtime.

Dependencies: numpy and opencv-python.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np


@dataclass(frozen=True)
class Candidate:
    frame: int
    x: float
    y: float
    width: int
    height: int
    area: int
    difference: float
    brightness: float

    @property
    def quality(self) -> float:
        shape = min(self.width, self.height) / max(1, max(self.width, self.height))
        return self.difference + 0.08 * self.brightness + 0.025 * min(600, self.area) + 8 * shape


def distance(a: Candidate, b: Candidate) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def load_video(path: Path, work_width: int) -> tuple[list[np.ndarray], list[np.ndarray], float]:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"Could not open {path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 30.0)
    full_frames: list[np.ndarray] = []
    work_frames: list[np.ndarray] = []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        full_frames.append(frame)
        scale = min(1.0, work_width / frame.shape[1])
        size = (round(frame.shape[1] * scale), round(frame.shape[0] * scale))
        work_frames.append(cv2.resize(frame, size, interpolation=cv2.INTER_AREA))
    capture.release()
    if not full_frames:
        raise RuntimeError(f"No frames decoded from {path}")
    return full_frames, work_frames, fps


def static_background(frames: list[np.ndarray], fps: float) -> np.ndarray:
    # A pilot capture has roughly two seconds of pre-roll. Limit the background
    # window so a long ball flight cannot become part of the median model.
    count = min(len(frames), max(12, round(1.7 * fps)))
    samples = frames[:count:2]
    return np.median(np.stack(samples), axis=0).astype(np.uint8)


def extract_candidates(frames: list[np.ndarray], background: np.ndarray) -> list[list[Candidate]]:
    kernel = np.ones((3, 3), np.uint8)
    result: list[list[Candidate]] = []
    for frame_index, frame in enumerate(frames):
        delta = cv2.absdiff(frame, background)
        delta_max = np.max(delta, axis=2)
        mask = (delta_max > 12).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        frame_candidates: list[Candidate] = []
        for label in range(1, count):
            x, y, width, height, area = (int(value) for value in stats[label])
            if not (8 <= area <= 1800 and 3 <= width <= 80 and 3 <= height <= 80):
                continue
            component = labels[y : y + height, x : x + width] == label
            difference = float(delta_max[y : y + height, x : x + width][component].mean())
            brightness = float(gray[y : y + height, x : x + width][component].mean())
            if difference < 17:
                continue
            frame_candidates.append(Candidate(
                frame_index,
                x + width / 2,
                y + height / 2,
                width,
                height,
                area,
                difference,
                brightness,
            ))
        result.append(frame_candidates)
    return result


def extend_track(seed_a: Candidate, seed_b: Candidate, candidates: list[list[Candidate]]) -> list[Candidate]:
    track = [seed_a, seed_b]
    missed = 0
    for frame_index in range(seed_b.frame + 1, len(candidates)):
        previous = track[-1]
        before = track[-2]
        frame_delta = max(1, previous.frame - before.frame)
        vx = (previous.x - before.x) / frame_delta
        vy = (previous.y - before.y) / frame_delta
        prediction_steps = frame_index - previous.frame
        predicted_x = previous.x + vx * prediction_steps
        predicted_y = previous.y + vy * prediction_steps
        speed = math.hypot(vx, vy)
        # At 30 fps the ball can cross a large image distance between samples,
        # and a table bounce can reverse vertical velocity inside one missed
        # frame. Expand the gate aggressively only after a miss so ordinary
        # frames retain a selective constant-velocity match.
        # A 20 ms exposure turns the fastest 1080p/30 ball into a long capsule,
        # so its centroid can jump farther than the round-ball gate suggested.
        radius = min(320.0, max(45.0, 0.85 * speed + 65.0 + 65.0 * missed))
        options = []
        for candidate in candidates[frame_index]:
            prediction_error = math.hypot(candidate.x - predicted_x, candidate.y - predicted_y)
            if prediction_error > radius:
                continue
            size_change = abs(math.log(max(1, candidate.area) / max(1, previous.area)))
            # Low cost favours constant velocity while allowing perspective-driven
            # size changes and one or two frames of weak/occluded detection.
            cost = prediction_error + 7.0 * size_change - 0.12 * candidate.quality
            options.append((cost, candidate))
        if options:
            track.append(min(options, key=lambda item: item[0])[1])
            missed = 0
        else:
            missed += 1
            if missed > 3:
                break
    return track


def choose_track(candidates: list[list[Candidate]], fps: float, image_width: int) -> list[Candidate]:
    tracks: list[tuple[float, list[Candidate]]] = []
    first_frame = max(0, round(0.5 * fps))
    for frame_index in range(first_frame, len(candidates) - 1):
        for first in candidates[frame_index]:
            if first.area < 30 or first.difference < 20 or min(first.width, first.height) < 4:
                continue
            for second in candidates[frame_index + 1]:
                step = distance(first, second)
                if not (7 <= step <= 280):
                    continue
                track = extend_track(first, second, candidates)
                # Fast, oblique shots can provide only three usable 30 fps
                # centroids before the net/catch structure occludes them.  A
                # large displacement still rejects stationary background
                # changes; the physical direct fit decides whether this short
                # initialization is consistent enough to report.
                if len(track) < 3:
                    continue
                displacement = math.hypot(track[-1].x - track[0].x, track[-1].y - track[0].y)
                path = sum(distance(a, b) for a, b in zip(track, track[1:]))
                coverage = len(track) / max(1, track[-1].frame - track[0].frame + 1)
                if displacement < 0.08 * image_width:
                    continue
                score = len(track) + 0.025 * displacement + 0.006 * path + 4 * coverage
                tracks.append((score, track))
    if not tracks:
        raise RuntimeError("No coherent moving-ball track was found")
    return max(tracks, key=lambda item: item[0])[1]


def find_bounces(track: list[Candidate], fps: float) -> list[dict]:
    bounces: list[dict] = []
    # A table bounce is a sharp local maximum in image y: downward motion before,
    # upward motion after. Use a short window rather than differentiating noisy
    # 30 fps measurements point-by-point.
    for index in range(2, len(track) - 2):
        point = track[index]
        before = track[max(0, index - 4) : index]
        after = track[index + 1 : min(len(track), index + 5)]
        if not before or not after:
            continue
        if point.y < max(item.y for item in before + after):
            continue
        descent = point.y - min(item.y for item in before)
        rebound = point.y - min(item.y for item in after)
        if descent < 8 or rebound < 8:
            continue
        if any(abs(point.frame - event["frame"]) < round(0.2 * fps) for event in bounces):
            continue
        bounces.append({
            "frame": point.frame,
            "timeSeconds": point.frame / fps,
            "x": point.x,
            "y": point.y,
            "visualDescentPixels": descent,
            "visualReboundPixels": rebound,
        })
    return bounces


def load_audio_events(path: Path | None) -> list[dict]:
    if path is None:
        return []
    metadata = json.loads(path.read_text())
    start = metadata.get("startElapsedRealtimeNs")
    events = []
    for item in metadata.get("acousticImpactCandidates", []):
        absolute = item.get("timeElapsedRealtimeNs", item.get("timeMonotonicNs"))
        relative = (absolute - start) / 1e9 if absolute is not None and start is not None else None
        events.append({**item, "videoRelativeTimeSeconds": relative, "classification": "unclassified"})
    return events


def associate_audio(track: list[Candidate], bounces: list[dict], audio_events: list[dict], fps: float) -> None:
    targets = [("launch", track[0].frame / fps)] + [
        (f"bounce-{index + 1}", bounce["timeSeconds"]) for index, bounce in enumerate(bounces)
    ]
    used: set[int] = set()
    for label, target_time in targets:
        options = [
            (abs(event["videoRelativeTimeSeconds"] - target_time), index)
            for index, event in enumerate(audio_events)
            if index not in used and event.get("videoRelativeTimeSeconds") is not None
        ]
        if not options:
            continue
        error, event_index = min(options)
        if error <= 0.12:
            audio_events[event_index]["classification"] = label
            audio_events[event_index]["visualTimingErrorMs"] = round(error * 1000, 2)
            used.add(event_index)


def scaled_point(point: Candidate, scale_x: float, scale_y: float) -> tuple[int, int]:
    return round(point.x * scale_x), round(point.y * scale_y)


def write_overlay(
    output: Path,
    frames: list[np.ndarray],
    track: list[Candidate],
    bounces: list[dict],
    audio_events: list[dict],
    fps: float,
    work_shape: tuple[int, int],
) -> None:
    height, width = frames[0].shape[:2]
    scale_x, scale_y = width / work_shape[1], height / work_shape[0]
    writer = cv2.VideoWriter(str(output), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    by_frame = {point.frame: point for point in track}
    bounce_frames = {event["frame"]: event for event in bounces}
    history: list[tuple[int, int]] = []
    for frame_index, source in enumerate(frames):
        frame = source.copy()
        point = by_frame.get(frame_index)
        if point is not None:
            center = scaled_point(point, scale_x, scale_y)
            history.append(center)
            cv2.circle(frame, center, max(8, round(max(point.width * scale_x, point.height * scale_y) / 2)), (0, 220, 255), 3)
            cv2.drawMarker(frame, center, (255, 255, 255), cv2.MARKER_CROSS, 18, 2)
        tail = history[-30:]
        for start, end in zip(tail, tail[1:]):
            cv2.line(frame, start, end, (0, 220, 255), 3, cv2.LINE_AA)
        for bounce in bounces:
            bx, by = round(bounce["x"] * scale_x), round(bounce["y"] * scale_y)
            if frame_index >= bounce["frame"]:
                cv2.circle(frame, (bx, by), 18, (0, 80, 255), 3)
                cv2.putText(frame, f"BOUNCE {bounce['timeSeconds']:.3f}s", (bx + 22, by - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 80, 255), 2, cv2.LINE_AA)
        current_time = frame_index / fps
        nearby = [event for event in audio_events if event.get("videoRelativeTimeSeconds") is not None and abs(event["videoRelativeTimeSeconds"] - current_time) <= 0.5 / fps]
        for event in nearby:
            label = event.get("classification", "unclassified")
            cv2.putText(frame, f"AUDIO {label} {event['videoRelativeTimeSeconds']:.3f}s", (30, height - 36), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 180, 0), 2, cv2.LINE_AA)
        cv2.putText(frame, f"{current_time:.3f}s", (30, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        writer.write(frame)
    writer.release()


def write_contact_sheet(output: Path, frames: list[np.ndarray], track: list[Candidate], bounces: list[dict], fps: float, work_shape: tuple[int, int]) -> None:
    selected = sorted(set(np.linspace(track[0].frame, track[-1].frame, 12).round().astype(int).tolist() + [event["frame"] for event in bounces]))
    tiles = []
    scale_x = frames[0].shape[1] / work_shape[1]
    scale_y = frames[0].shape[0] / work_shape[0]
    by_frame = {point.frame: point for point in track}
    for frame_index in selected:
        tile = cv2.resize(frames[frame_index], (480, 270), interpolation=cv2.INTER_AREA)
        point = by_frame.get(frame_index)
        if point is not None:
            full_x, full_y = scaled_point(point, scale_x, scale_y)
            cv2.circle(tile, (round(full_x * 480 / frames[0].shape[1]), round(full_y * 270 / frames[0].shape[0])), 9, (0, 220, 255), 2)
        cv2.putText(tile, f"f{frame_index}  {frame_index / fps:.3f}s", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
        tiles.append(tile)
    columns = 4
    rows = math.ceil(len(tiles) / columns)
    blank = np.zeros_like(tiles[0])
    tiles.extend([blank] * (rows * columns - len(tiles)))
    sheet = np.vstack([np.hstack(tiles[row * columns : (row + 1) * columns]) for row in range(rows)])
    cv2.imwrite(str(output), sheet)


def write_csv(path: Path, track: Iterable[Candidate], fps: float, scale_x: float, scale_y: float) -> None:
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["frame", "time_seconds", "x_px", "y_px", "width_px", "height_px", "area_px", "difference", "brightness"])
        writer.writeheader()
        for point in track:
            writer.writerow({
                "frame": point.frame,
                "time_seconds": f"{point.frame / fps:.6f}",
                "x_px": f"{point.x * scale_x:.3f}",
                "y_px": f"{point.y * scale_y:.3f}",
                "width_px": f"{point.width * scale_x:.3f}",
                "height_px": f"{point.height * scale_y:.3f}",
                "area_px": f"{point.area * scale_x * scale_y:.3f}",
                "difference": f"{point.difference:.3f}",
                "brightness": f"{point.brightness:.3f}",
            })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--audio-json", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--work-width", type=int, default=960)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    full_frames, work_frames, fps = load_video(args.video, args.work_width)
    background = static_background(work_frames, fps)
    candidates = extract_candidates(work_frames, background)
    track = choose_track(candidates, fps, work_frames[0].shape[1])
    bounces = find_bounces(track, fps)
    audio_events = load_audio_events(args.audio_json)
    associate_audio(track, bounces, audio_events, fps)

    scale_x = full_frames[0].shape[1] / work_frames[0].shape[1]
    scale_y = full_frames[0].shape[0] / work_frames[0].shape[0]
    for bounce in bounces:
        bounce["x"] *= scale_x
        bounce["y"] *= scale_y
    # Overlay works in work coordinates, so give it an unscaled copy.
    overlay_bounces = [{**event, "x": event["x"] / scale_x, "y": event["y"] / scale_y} for event in bounces]
    write_csv(args.output_dir / "trajectory.csv", track, fps, scale_x, scale_y)
    write_overlay(args.output_dir / "trajectory-overlay.mp4", full_frames, track, overlay_bounces, audio_events, fps, work_frames[0].shape[:2])
    write_contact_sheet(args.output_dir / "trajectory-contact-sheet.jpg", full_frames, track, overlay_bounces, fps, work_frames[0].shape[:2])
    cv2.imwrite(str(args.output_dir / "static-background.jpg"), background)

    report = {
        "schema": "table-tennis-robot-studio/ball-capture-analysis/v1",
        "video": str(args.video),
        "audioDiagnostics": str(args.audio_json) if args.audio_json else None,
        "frameRate": fps,
        "frameSize": {"width": full_frames[0].shape[1], "height": full_frames[0].shape[0]},
        "workSize": {"width": work_frames[0].shape[1], "height": work_frames[0].shape[0]},
        "track": {
            "firstFrame": track[0].frame,
            "lastFrame": track[-1].frame,
            "pointCount": len(track),
            "coverage": len(track) / (track[-1].frame - track[0].frame + 1),
            "firstTimeSeconds": track[0].frame / fps,
            "lastTimeSeconds": track[-1].frame / fps,
        },
        "visualBounces": bounces,
        "audioImpactCandidates": audio_events,
        "method": {
            "detector": "static median background plus semi-dense connected components",
            "tracker": "constant-velocity gated candidate search",
            "bounceDetector": "local image-y direction reversal",
            "audioAssociationWindowMs": 120,
        },
    }
    (args.output_dir / "analysis.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
