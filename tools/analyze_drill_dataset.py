"""Decode native drill recordings and recover ball observations on the sensor clock."""
from __future__ import annotations

import argparse
import csv
import json
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import av
import cv2
import numpy as np

from tools.drill_signed_ball_proposals import signed_candidates


@dataclass
class Recording:
    path: Path
    manifest: dict
    pts: np.ndarray
    sensor_ns: np.ndarray
    result_index: np.ndarray
    shots: list[dict]

    def file(self, suffix):
        return self.path / (self.path.name + suffix)

    @property
    def seconds(self):
        return (self.sensor_ns - self.sensor_ns[0]) * 1e-9

    def frame_parameters(self):
        rows = []
        with self.file("-camera-frames.jsonl").open() as stream:
            for line in stream:
                chunk = json.loads(line)
                layout = chunk["layout"]
                ix = [layout.index(key) for key in (
                    "sensorTimestampNs", "exposureTimeNs", "rollingShutterSkewNs",
                    "iso", "focusDistanceDiopters")]
                rows.extend([row[i] if row[i] is not None else np.nan for i in ix]
                            for row in chunk["frames"])
        matched = np.asarray(rows)[self.result_index]
        if np.any(matched[:, 0] != self.sensor_ns):
            raise ValueError(f"Capture results disagree with frame alignment in {self.path.name}")
        return matched[:, 1:]


def csv_columns(path, *names):
    with path.open() as stream:
        return np.array([[int(row[name]) for name in names] for row in csv.DictReader(stream)])


def load_recording(path):
    def source(suffix):
        return path / (path.name + suffix)

    manifest = json.loads(source("-manifest.json").read_text())
    samples, pts = csv_columns(source("-video-timestamps.csv"), "sample_index", "presentation_time_us").T
    alignment, indices, sensor_ns = csv_columns(
        source("-frame-alignment.csv"), "sample_index", "camera_result_index", "sensor_timestamp_ns").T
    if (not np.array_equal(samples, np.arange(len(pts))) or not np.array_equal(alignment, samples)
            or len(pts) != manifest["videoFrameCoverage"]["encodedSamples"] or np.any(indices < 0)
            or np.any(np.diff(indices) <= 0) or np.any(np.diff(pts) <= 0)
            or np.any(np.diff(sensor_ns) <= 0)):
        raise ValueError(f"Incomplete or unordered timing for {path.name}")
    if manifest["camera"]["timestampSource"] != "realtime":
        raise ValueError(f"Sensor and elapsed realtime clocks differ for {path.name}")
    start, end = (manifest[key] for key in ("clockStart", "clockEnd"))
    ns_per_ms = ((end["elapsedRealtimeNs"] - start["elapsedRealtimeNs"])
                 / (end["performanceMs"] - start["performanceMs"]))
    shots = []
    with source("-shot-events.jsonl").open() as stream:
        for row in map(json.loads, stream):
            if row["type"] != "robot-ball-event":
                continue
            detail = row["detail"]
            event = detail["raw"]
            command = detail["expectedShot"]
            elapsed = start["elapsedRealtimeNs"] + (
                event.get("receivedAt", row["monotonicMs"]) - start["performanceMs"]) * ns_per_ms
            shots.append({
                "number": len(shots) + 1,
                "robotEventSeconds": float((elapsed - sensor_ns[0]) * 1e-9),
                "params": command["params"],
                "wheelA": command["wheelA"],
                "wheelB": command["wheelB"],
                "label": command["label"],
            })
    if (len(shots) != manifest["servedBallEvents"]
            or np.any(np.diff([shot["robotEventSeconds"] for shot in shots]) <= 0)):
        raise ValueError(f"Inconsistent ball events for {path.name}")
    return Recording(path, manifest, pts, sensor_ns, indices, shots)


def luma(frame):
    plane = frame.planes[0]
    return np.frombuffer(plane, np.uint8).reshape(plane.height, plane.line_size)[:, :frame.width].copy()


def proposal_mask(observed, background, before, after, signed=False):
    positive = cv2.subtract(observed, background)
    brighter = cv2.subtract(observed, cv2.min(before, after))
    mask = (positive > 13) & (brighter > 8)
    if signed:
        negative = cv2.subtract(background, observed)
        darker = cv2.subtract(cv2.max(before, after), observed)
        mask |= (negative > 13) & (darker > 8)
    return mask.astype(np.uint8)*255


def moving_blobs(recent, background, signed=False):
    # Ignore the unsupported bottom border, and keep high lob shots in view.
    top, bottom = 60, background.shape[0] - 4
    area = np.s_[top:bottom, :]
    y = recent[4][area]
    if signed:
        return signed_candidates(y, background[area], recent[0][area], recent[-1][area], top)
    residual = cv2.subtract(y, background[area])
    mask = proposal_mask(y, background[area], recent[0][area], recent[-1][area], signed)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (4 <= w <= 100 and 3 <= h <= 74 and max(w / h, h / w) <= 6):
            continue
        if cv2.contourArea(contour) < 9:
            continue
        patch = np.s_[y:y+h, x:x+w]
        selected = mask[patch] > 0
        signal = residual[patch]
        weight = np.where(selected, signal.astype(np.float32) - 8, 0)
        total = weight.sum()
        cx = x + (weight.sum(axis=0) @ np.arange(w)) / total
        cy = y + top + (weight.sum(axis=1) @ np.arange(h)) / total
        strength = np.percentile(signal[selected], 80)
        candidates.append([round(float(cx), 2), round(float(cy), 2), w, h,
                           int(selected.sum()), round(float(strength), 1)])
    return sorted(candidates, key=lambda ball: -ball[-1])[:35]


def scan(recording, reference_path, background_sink=None, detect=True, frame_sink=None, signed=False):
    """Stream the entire video, using robot notifications to gate association windows."""
    cv2.setNumThreads(1)
    cv2.setRNGSeed(42)
    windows = [[] for _ in recording.shots]
    seconds = recording.seconds
    fire = [shot["robotEventSeconds"] for shot in recording.shots]
    recent, seed = deque(maxlen=9), []
    shot_index = 0
    decoded = 0
    saved_shot = -1
    with av.open(str(recording.file(".mp4"))) as video:
        stream = video.streams.video[0]
        stream.codec_context.thread_count = 2
        for i, frame in enumerate(video.decode(stream)):
            if (i >= len(recording.pts) or frame.pts is None
                    or abs(round(frame.pts * frame.time_base * 1_000_000) - recording.pts[i]) > 1):
                raise ValueError(f"Decoded PTS disagrees at frame {i} in {recording.path.name}")
            decoded += 1
            if i == 0 and reference_path is not None and not cv2.imwrite(str(reference_path), frame.to_ndarray(format="bgr24")):
                raise OSError(f"Could not write {reference_path}")
            if shot_index == len(fire):
                continue
            image = luma(frame)
            if i < 24:
                seed.append(image)
                if i == 23:
                    background = np.median(seed, axis=0).astype(np.uint8)
                continue
            recent.append(image)
            if len(recent) < recent.maxlen:
                continue
            center = i - 4
            time = seconds[center]
            while shot_index < len(fire) and time > fire[shot_index] + .97:
                shot_index += 1
            if shot_index == len(fire):
                continue
            if time < fire[shot_index] - .27:
                if center % 11 == 0:
                    cv2.addWeighted(background, .88, recent[4], .12, 0, dst=background)
                continue
            if background_sink is not None and saved_shot != shot_index:
                background_sink(shot_index,background)
                saved_shot=shot_index
            if frame_sink is not None:
                frame_sink(shot_index, center, recent, background)
            if detect:
                balls = moving_blobs(recent, background, signed=signed)
                if balls:
                    windows[shot_index].append([center, balls])
    if decoded != len(seconds):
        raise ValueError(f"Decoded {decoded} of {len(seconds)} frames in {recording.path.name}")
    return windows


def link(window, seconds, fire):
    """Find the forward moving chain across gaps without locking to command predictions."""
    active = deque()
    best = None
    for frame, balls in window:
        if not fire - .14 <= seconds[frame] <= fire + .97:
            continue
        while active and seconds[frame] - seconds[active[0][0]] > .039:
            active.popleft()
        if not balls:
            continue
        candidates = np.asarray(balls)
        reward = 1.3 + np.minimum(candidates[:,5],110)/100
        start = np.where((candidates[:,0]>=180)&(seconds[frame]<=fire+.65),reward,-np.inf)
        score = start.copy()
        predecessor = np.full(len(balls),-1,dtype=int)
        if active:
            previous = list(active)
            parent_frames = np.array([node[0] for node in previous],dtype=int)
            gap = np.rint((seconds[frame]-seconds[parent_frames])*240).astype(int)
            safe_gap = np.maximum(1,gap)
            raw = np.asarray([node[1] for node in previous])
            dx = (candidates[:,None,0]-raw[:,0])/safe_gap
            dy = (candidates[:,None,1]-raw[:,1])/safe_gap
            v = np.array([node[3] if node[3] is not None else (np.nan,np.nan) for node in previous])
            acceleration = np.nan_to_num(np.hypot(dx-v[:,0],dy-v[:,1]))
            cost = (.24*acceleration+.45*(gap-1)
                    +.6*abs(np.log(candidates[:,None,4]/raw[:,4])))
            eligible = ((gap>0)&(dx>=-58)&(dx<=.4)&(abs(dy)<=38)
                        &((dx<=-.8)|(gap>=3))&(acceleration<=28))
            scores = np.where(eligible,np.asarray([node[2] for node in previous])+reward[:,None]-cost,-np.inf)
            parent = np.argmax(scores,axis=1)
            linked = scores[np.arange(len(balls)),parent]
            accept = linked>start
            score[accept],predecessor[accept] = linked[accept],parent[accept]
        adds = []
        for i,ball in enumerate(balls):
            if not np.isfinite(score[i]):
                continue
            j = predecessor[i]
            node = (frame,ball,score[i],None if j<0 else (dx[i,j],dy[i,j]),
                    None if j<0 else previous[j])
            adds.append(node)
            if best is None or score[i]>best[2]:
                best = node
        active.extend(adds)
    track = []
    while best is not None:
        frame, ball, _, _, best = best
        track.append([frame, *ball])
    if len(track) < 10 or track[-1][1] - track[0][1] < 100:
        return []
    return track[::-1]


def analyze_run(task):
    source, destination, signed = task
    recording = load_recording(source)
    seconds = recording.seconds
    parameters = recording.frame_parameters()
    destination.mkdir(parents=True, exist_ok=True)
    report_path = destination / "observations.json"
    windows = scan(recording, destination / "reference.png", signed=signed)
    shots = [{**shot, "observations": link(window, seconds, shot["robotEventSeconds"])}
             for shot, window in zip(recording.shots, windows, strict=True)]
    proposals = {
        "schema": "table-tennis-robot-studio/detector-proposals/v1",
        "run": source.name,
        "proposalMode": "paired-signed-v2" if signed else "positive",
        "shots": [
            {"number": shot["number"], "frames": [
                {"frame": int(frame), "candidates": [
                    {"xPx": x, "yPx": y, "widthPx": width, "heightPx": height,
                     "areaPx": area, "strength": strength}
                    for x, y, width, height, area, strength in candidates
                ]} for frame, candidates in window
            ]} for shot, window in zip(recording.shots, windows, strict=True)
        ],
    }
    (destination / "candidate-proposals.json").write_text(
        json.dumps(proposals, separators=(",", ":"), allow_nan=False) + "\n")
    frame_deltas = np.diff(seconds)
    report = {
        "schema": "table-tennis-robot-studio/drill-observations/v1",
        "run": source.name,
        "proposalMode": "paired-signed-v2" if signed else "positive",
        "frames": len(seconds),
        "medianFrameIntervalMs": float(np.median(frame_deltas) * 1e3),
        "maxFrameIntervalMs": float(np.max(frame_deltas) * 1e3),
        "maxPtsSensorDriftMs": float(np.max(abs((recording.pts - recording.pts[0]) / 1e6 - seconds)) * 1e3),
        "medianExposureMs": float(np.nanmedian(parameters[:, 0]) * 1e-6),
        "medianSkewMs": float(np.nanmedian(parameters[:, 1]) * 1e-6),
        "isoP10P90": np.nanpercentile(parameters[:, 2], [10, 90]).tolist(),
        "focusP10P90Diopters": np.nanpercentile(parameters[:, 3], [10, 90]).tolist(),
        "observationFields": ["frame", "xPx", "yPx", "widthPx", "heightPx", "areaPx2", "strengthY"],
        "shots": shots,
    }
    report_path.write_text(json.dumps(report, allow_nan=False) + "\n")
    return source.name, len(shots), sum(bool(s["observations"]) for s in shots)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--signed-proposals", action="store_true")
    parser.add_argument("--run", action="append", help="Run timestamp token to process")
    args = parser.parse_args()
    runs = sorted(path for path in args.dataset.glob("drill-run-*") if path.is_dir())
    if args.run:
        runs = [path for path in runs if path.name.split("-")[2] in args.run]
    if not runs:
        parser.error("No native drill recordings found")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for result in pool.map(analyze_run, [(path, args.output / path.name, args.signed_proposals) for path in runs]):
            print(*result, flush=True)


if __name__ == "__main__":
    main()
