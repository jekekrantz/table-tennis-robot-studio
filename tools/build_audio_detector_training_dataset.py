"""Build detector training tensors from vision-labeled November drill captures.

The output tensors mirror the current ``vendor/table_tennis_audio`` inference
contract: 23 proposal features and log-STFT patches shaped (257, 32). Labels
come only from vision-derived table-contact times. Audio is used to extract
candidate inputs, never to decide which contacts are labels.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import subprocess
import sys
import tempfile
import types
import wave
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import signal

ROOT = Path(__file__).resolve().parents[1]

# The package initializer imports deployment inference (and soundfile/Torch),
# while data preparation needs only its NumPy/SciPy proposal implementation.
_ttaudio_dir = ROOT / "vendor/table_tennis_audio/ttaudio"
_ttaudio_pkg = types.ModuleType("vendor.table_tennis_audio.ttaudio")
_ttaudio_pkg.__path__ = [str(_ttaudio_dir)]
sys.modules.setdefault("vendor.table_tennis_audio.ttaudio", _ttaudio_pkg)
from vendor.table_tennis_audio.ttaudio.generator import propose
NOV24_RAW = ROOT / "artifacts/drill-datasets/2026-11-24"
NOV24_FITS = ROOT / "artifacts/drill-datasets/2026-11-24-analysis"
NOV25_RAW = ROOT / "artifacts/drill-datasets/2026-11-25"
NOV25_DETECTIONS = ROOT / "artifacts/drill-datasets/2026-11-25-center-gated"
OUTPUT_DEFAULT = ROOT / "artifacts/audio-detector-training/2026-11-24-25-vision-v1"

SAMPLE_RATE = 48_000
SOUND_SPEED = 343.0
POSITIVE_TOLERANCE_MS = 20.0
NEGATIVE_EXCLUSION_MS = 45.0
MIN_VISUAL_KINK = 0.75
MAX_WITHHELD_RMS_PX = 3.5
MAX_WITHHELD_P90_PX = 6.0
NOV25_MIN_KINK = 0.75
NOV25_MAX_LOCAL_MEDIAN_ERROR_PX = 4.5


def read_json(path: Path):
    return json.loads(path.read_text())


def audio_clock(metadata):
    count = metadata["lastAudioFramePosition"] - metadata["firstAudioFramePosition"]
    duration = metadata["lastAudioFrameMonotonicNs"] - metadata["firstAudioFrameMonotonicNs"]
    if count <= 0 or duration <= 0:
        raise ValueError("Missing audio hardware timestamp span")
    rate = count * 1e9 / duration
    zero_ns = metadata["firstAudioFrameMonotonicNs"] - metadata["firstAudioFramePosition"] * 1e9 / rate
    return float(rate), float(zero_ns)


def frame_alignment(path: Path):
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    indices = np.asarray([int(row["sample_index"]) for row in rows], dtype=np.int64)
    sensor_ns = np.asarray([int(row["sensor_timestamp_ns"]) for row in rows], dtype=np.int64)
    if len(indices) < 2 or not np.array_equal(indices, np.arange(len(indices))):
        raise ValueError(f"Unexpected frame alignment: {path}")
    return sensor_ns


def load_audio(path: Path):
    with wave.open(str(path), "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
            raise ValueError(f"Expected mono PCM16 WAV: {path}")
        rate = wav.getframerate()
        x = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if rate != SAMPLE_RATE:
        divisor = math.gcd(rate, SAMPLE_RATE)
        x = signal.resample_poly(x, SAMPLE_RATE // divisor, rate // divisor).astype(np.float32)
    return x


def expected_audio_ms(vision_seconds, position_m, camera_center_m, wav_zero_camera_s, scale):
    distance = float(np.linalg.norm(np.asarray(position_m, dtype=float) - camera_center_m))
    microphone_arrival_camera_s = float(vision_seconds) + distance / SOUND_SPEED
    return (microphone_arrival_camera_s - wav_zero_camera_s) / scale * 1000.0


def nov24_events():
    events, all_visual = [], {}
    split_by_run = {
        "1795553273904": "validation",
        "1795553953929": "test",
    }
    for trajectory_path in sorted(NOV24_FITS.glob("*/trajectories.json")):
        run_id = trajectory_path.parent.name
        token = run_id.split("-")[2]
        raw_dir = NOV24_RAW / run_id
        prefix = run_id
        audio_meta = read_json(raw_dir / f"{prefix}-audio.json")
        audio_rate, audio_zero_ns = audio_clock(audio_meta)
        frames_ns = frame_alignment(raw_dir / f"{prefix}-frame-alignment.csv")
        video_zero_ns = int(frames_ns[0])
        wav_zero_s = (audio_zero_ns - video_zero_ns) * 1e-9
        scale = float(audio_meta["sampleRateHz"]) / audio_rate
        camera = read_json(trajectory_path.parent / "camera.json")
        camera_center = np.asarray(camera.get("cameraCenterM", camera.get("centerM")), dtype=float)
        if camera_center.shape != (3,):
            raise ValueError(f"Missing camera center in {trajectory_path.parent / 'camera.json'}")
        trajectories = read_json(trajectory_path)["shots"]
        observations = read_json(trajectory_path.parent / "observations.json")["shots"]
        fire_by_shot = {int(row["number"]): float(row["robotEventSeconds"]) for row in observations}
        run_all, run_selected = [], []
        for shot in trajectories:
            impact = shot.get("impact")
            if not isinstance(impact, dict) or not isinstance(impact.get("seconds"), (int, float)):
                continue
            arrival_ms = expected_audio_ms(impact["seconds"], impact["positionM"], camera_center,
                                           wav_zero_s, scale)
            event_id = f"nov24-{token}-shot-{int(shot['number']):03d}"
            frame_index = int(np.argmin(np.abs((frames_ns - video_zero_ns) * 1e-9 - impact["seconds"])))
            common = dict(
                event_id=event_id, source_date="2026-11-24", run_id=run_id,
                shot=int(shot["number"]), status=shot.get("status"),
                vision_time_s=float(impact["seconds"]), vision_position_m=impact["positionM"],
                vision_pixel=impact.get("imagePx"), frame_index=frame_index,
                expected_audio_ms=float(arrival_ms), visual_kink_score=float(impact.get("initialKinkScore", 0.0)),
                robot_event_seconds=fire_by_shot.get(int(shot["number"])),
                heldout_rms_px=shot.get("fitQuality", {}).get("withheldFrames", {}).get("rmsPx"),
                heldout_p90_px=shot.get("fitQuality", {}).get("withheldFrames", {}).get("p90Px"),
                capture_clock_sigma_ms=None,
                audio_path=str(raw_dir / f"{prefix}.wav"),
                audio_sample_rate_hz=int(audio_meta["sampleRateHz"]),
                split=split_by_run.get(token, "train"),
                source_label="vision-only fitted bounce; table_bounce status",
            )
            run_all.append(common)
            q = common["heldout_rms_px"], common["heldout_p90_px"]
            if (shot.get("status") == "table_bounce" and common["visual_kink_score"] >= MIN_VISUAL_KINK
                    and q[0] is not None and q[1] is not None
                    and q[0] <= MAX_WITHHELD_RMS_PX and q[1] <= MAX_WITHHELD_P90_PX):
                run_selected.append(common)
        all_visual[run_id] = run_all
        events.extend(run_selected)
    return events, all_visual


def undistorted_rays(pixels, camera):
    k = np.asarray(camera["matrix"], dtype=float)
    r = np.asarray(camera["rotation"], dtype=float)
    t = np.asarray(camera["translation"], dtype=float)
    distortion = np.asarray(camera.get("distortionOpenCV", [0, 0, 0, 0, 0]), dtype=float)
    distorted = np.column_stack((pixels, np.ones(len(pixels)))) @ np.linalg.inv(k).T
    xd, yd = distorted[:, 0].copy(), distorted[:, 1].copy()
    x, y = xd.copy(), yd.copy()
    k1, k2, p1, p2, k3 = distortion
    for _ in range(12):
        radius2 = x*x + y*y
        radial = 1 + radius2 * (k1 + radius2 * (k2 + radius2*k3))
        dx = 2*p1*x*y + p2*(radius2 + 2*x*x)
        dy = p1*(radius2 + 2*y*y) + 2*p2*x*y
        x = (xd - dx) / radial
        y = (yd - dy) / radial
    center = -r.T @ t
    return np.column_stack((x, y, np.ones(len(x)))) @ r, center


def contact_candidates(time, pixels, camera, frames):
    rays, center = undistorted_rays(pixels, camera)
    camera_center = center
    selected = []
    for j, instant in enumerate(time):
        local = time - instant
        use = np.flatnonzero((np.abs(local) <= .043) & (np.abs(local) > .002))
        if np.count_nonzero(local[use] < 0) < 6 or np.count_nonzero(local[use] > 0) < 6:
            continue
        dt = local[use] * 100.0
        observed = pixels[use]
        smooth_design = np.column_stack((np.ones(len(dt)), dt, dt*dt))
        hinge_design = np.column_stack((np.ones(len(dt)), dt, np.maximum(dt, 0)))
        smooth = smooth_design @ np.linalg.lstsq(smooth_design, observed, rcond=None)[0]
        beta = np.linalg.lstsq(hinge_design, observed, rcond=None)[0]
        error = np.linalg.norm(hinge_design @ beta - observed, axis=1)
        velocity_change = beta[2] * 100.0
        gain = float(np.median(np.linalg.norm(smooth - observed, axis=1)) - np.median(error))
        median_error = float(np.median(error))
        if gain < .23 or velocity_change[1] > -110 or median_error > NOV25_MAX_LOCAL_MEDIAN_ERROR_PX:
            continue
        if max(beta[1, 0], beta[1, 0] + beta[2, 0]) > -.7:
            continue
        # Project the detected image kink to the ball-center height above the table.
        contact_ray, _ = undistorted_rays(beta[0][None, :], camera)
        image_ray = contact_ray[0]
        if abs(image_ray[2]) < 1e-8:
            continue
        location = camera_center + image_ray * ((.02 - camera_center[2]) / image_ray[2])
        if not (.025 < location[0] < 2.73 and abs(location[1]) < .7525):
            continue
        score = gain / (.5 + median_error)
        selected.append(dict(time_s=float(instant), pixel=beta[0].tolist(), position_m=location.tolist(),
                             score=float(score), gain_px=float(gain), median_error_px=median_error,
                             frame_index=int(frames[j])))
    # Keep the best point in each local kink, matching the fitter's 34ms clustering.
    clustered = []
    for candidate in sorted(selected, key=lambda row: -row["score"]):
        if all(abs(candidate["time_s"] - other["time_s"]) > .034 for other in clustered):
            clustered.append(candidate)
    return clustered[:4]


def nov25_events():
    observations_path = next(NOV25_DETECTIONS.glob("*/observations.json"))
    camera_path = next(NOV25_DETECTIONS.glob("*/camera.json"))
    run_id = read_json(observations_path)["run"]
    token = run_id.split("-")[2]
    raw_dir = NOV25_RAW / run_id
    prefix = run_id
    audio_meta = read_json(raw_dir / f"{prefix}-audio.json")
    audio_rate, audio_zero_ns = audio_clock(audio_meta)
    frames_ns = frame_alignment(raw_dir / f"{prefix}-frame-alignment.csv")
    video_zero_ns = int(frames_ns[0])
    camera = read_json(camera_path)
    camera_center = np.asarray(camera["cameraCenterM"], dtype=float)
    scale = float(audio_meta["sampleRateHz"]) / audio_rate
    payload = read_json(observations_path)
    events, all_visual = [], []
    for shot in payload["shots"]:
        obs = np.asarray(shot["observations"], dtype=float)
        if len(obs) < 20:
            continue
        indices = np.rint(obs[:, 0]).astype(int)
        valid = (indices >= 0) & (indices < len(frames_ns))
        obs, indices = obs[valid], indices[valid]
        if len(obs) < 20:
            continue
        times = (frames_ns[indices] - video_zero_ns) * 1e-9
        order = np.argsort(times)
        obs, indices, times = obs[order], indices[order], times[order]
        detections = contact_candidates(times, obs[:, 1:3], camera, indices)
        if not detections:
            continue
        # Best visual contact per shot. Lower-score contacts remain an exclusion
        # region so a discarded weak fit cannot become a false-negative label.
        for rank, detection in enumerate(detections):
            event_id = f"nov25-{token}-shot-{int(shot['number']):03d}-kink-{rank+1}"
            arrival_ms = expected_audio_ms(detection["time_s"], detection["position_m"], camera_center,
                                           (audio_zero_ns - video_zero_ns) * 1e-9, scale)
            common = dict(
                event_id=event_id, source_date="2026-11-25", run_id=run_id,
                shot=int(shot["number"]), status="vision_kink_candidate",
                vision_time_s=detection["time_s"], vision_position_m=detection["position_m"],
                vision_pixel=detection["pixel"], frame_index=detection["frame_index"],
                expected_audio_ms=float(arrival_ms), visual_kink_score=detection["score"],
                robot_event_seconds=float(shot["robotEventSeconds"]),
                local_kink_gain_px=detection["gain_px"],
                local_median_error_px=detection["median_error_px"],
                heldout_rms_px=None, heldout_p90_px=None,
                audio_path=str(raw_dir / f"{prefix}.wav"),
                audio_sample_rate_hz=int(audio_meta["sampleRateHz"]),
                split="train",
                source_label="vision-only local trajectory kink projected to table contact",
            )
            all_visual.append(common)
            if (rank == 0 and detection["score"] >= NOV25_MIN_KINK
                    and detection["median_error_px"] <= NOV25_MAX_LOCAL_MEDIAN_ERROR_PX):
                events.append(common)
    return events, {run_id: all_visual}


def read_audio_events(events):
    by_path = {}
    for event in events:
        by_path.setdefault(event["audio_path"], []).append(event)
    rows, patches, labels, weights, metadata = [], [], [], [], []
    proposal_recall = {}
    ignored_ambiguous = 0
    for audio_name, selected in sorted(by_path.items()):
        audio_path = Path(audio_name)
        wav = load_audio(audio_path)
        raw_dir = audio_path.parent
        audio_meta = read_json(next(raw_dir.glob("*-audio.json")))
        audio_rate, audio_zero_ns = audio_clock(audio_meta)
        video_zero_ns = int(frame_alignment(next(raw_dir.glob("*-frame-alignment.csv")))[0])
        wav_zero_camera_s = (audio_zero_ns - video_zero_ns) * 1e-9
        wav_seconds_scale = float(audio_meta["sampleRateHz"]) / audio_rate
        truth_ms = np.asarray([row["expected_audio_ms"] for row in selected], dtype=float)
        # Centers from every usable vision fit are protected from becoming negatives.
        all_truth_ms = np.asarray([
            value["expected_audio_ms"] for value in ALL_VISUAL_EVENTS
            if value["audio_path"] == audio_name
        ], dtype=float)
        candidates = {}
        positive_events = set()
        for event in selected:
            # Match AudioImpactSystem's actual per-shot inference crop around
            # the robot fire event; no visual contact time chooses the window.
            window_start_camera_s = event["robot_event_seconds"] - .27
            window_stop_camera_s = event["robot_event_seconds"] + .97
            start_sample = max(0, int(round((window_start_camera_s - wav_zero_camera_s)
                                            / wav_seconds_scale * SAMPLE_RATE)))
            stop_sample = min(len(wav), int(round((window_stop_camera_s - wav_zero_camera_s)
                                                  / wav_seconds_scale * SAMPLE_RATE)))
            crop = wav[start_sample:stop_sample]
            if len(crop) < SAMPLE_RATE // 5:
                continue
            proposal_rows, feature_matrix, _ = propose(crop)
            local_times = [row["microphone_time_ms"] for row in proposal_rows]
            if not proposal_rows:
                continue
            patch_batch = stft_patches(crop, local_times)
            for proposal, feature, patch in zip(proposal_rows, feature_matrix, patch_batch):
                local_ms = float(proposal["microphone_time_ms"])
                if local_ms < 45.0 or local_ms > len(crop) * 1000.0 / SAMPLE_RATE - 45.0:
                    continue
                global_ms = (start_sample / SAMPLE_RATE) * 1000.0 + local_ms
                key = int(round(global_ms * SAMPLE_RATE / 1000.0))
                nearest_selected = int(np.argmin(np.abs(truth_ms - global_ms)))
                d_selected = float(abs(truth_ms[nearest_selected] - global_ms))
                d_all = float(np.min(np.abs(all_truth_ms - global_ms))) if len(all_truth_ms) else float("inf")
                if d_selected <= POSITIVE_TOLERANCE_MS:
                    label = 1
                    positive_events.add(selected[nearest_selected]["event_id"])
                    label_event = selected[nearest_selected]
                elif d_all >= NEGATIVE_EXCLUSION_MS:
                    label = 0
                    label_event = selected[nearest_selected]
                else:
                    ignored_ambiguous += 1
                    continue
                previous = candidates.get(key)
                if previous is not None:
                    # Positive association wins only if it is inside the tight band.
                    if previous["label"] == 1 and label == 0:
                        continue
                candidates[key] = dict(feature=feature, patch=patch, label=label,
                    event=label_event, candidate_ms=global_ms,
                    target_delta_ms=float(global_ms - label_event["expected_audio_ms"]),
                    wavefront=bool(proposal["wavefront_proposal"]),
                    energy=bool(proposal["energy_proposal"]))
        proposal_recall[audio_name] = dict(vision_events=len(selected),events_with_positive_proposal=len(positive_events))
        for candidate_ms, item in sorted(((row["candidate_ms"], row) for row in candidates.values()),
                                         key=lambda pair: pair[0]):
            rows.append(item["feature"])
            patches.append(item["patch"])
            labels.append(item["label"])
            # Wider clock uncertainty makes event association less certain; keep
            # the weight explicit so trainers can down-weight weak labels.
            weights.append(.5 if item["event"]["source_date"] == "2026-11-24" else .65)
            metadata.append(dict(
                source=item["event"]["source_date"], run_id=item["event"]["run_id"],
                split=item["event"]["split"], event_id=item["event"]["event_id"],
                audio_path=str(audio_path), candidate_time_ms=float(candidate_ms),
                label=int(item["label"]), target_delta_ms=item["target_delta_ms"],
                vision_time_s=item["event"]["vision_time_s"],
                vision_image=item["event"]["image_path"],
                wavefront_proposal=item["wavefront"], energy_proposal=item["energy"],
                label_source="vision impact time plus sound propagation correction",
            ))
    if not rows:
        raise ValueError("No training proposals were generated")
    return (np.asarray(rows, dtype=np.float32), np.asarray(patches, dtype=np.float32),
            np.asarray(labels, dtype=np.int8), np.asarray(weights, dtype=np.float32),
            metadata, proposal_recall, ignored_ambiguous)


def stft_patches(wav, times_ms):
    """The same patch convention used by vendor/table_tennis_audio/network.py."""
    if not times_ms:
        return np.zeros((0, 257, 32), dtype=np.float32)
    _, _, z = signal.stft(wav, fs=SAMPLE_RATE, window="hann", nperseg=512,
                          noverlap=320, nfft=512, boundary="zeros", padded=True)
    spec = np.log1p(np.abs(z).astype(np.float32) * 1e4)
    med = np.median(spec, axis=0, keepdims=True)
    spec = np.clip((spec - med) * .8, -4, 4)
    result = np.zeros((len(times_ms), 257, 32), dtype=np.float32)
    for j, ms in enumerate(times_ms):
        center = int(round(ms / 4.0))
        start, stop = center - 8, center + 24
        left, right = max(start, 0), min(stop, spec.shape[1])
        if right > left:
            result[j, :, left-start:right-start] = spec[:, left:right]
    return result


def extract_vision_images(events, output):
    grouped = {}
    for event in events:
        video = Path(event["video_path"])
        grouped.setdefault(video, []).append(event)
    for video_path, group in grouped.items():
        group.sort(key=lambda row: (row["frame_index"], row["event_id"]))
        unique_frames = sorted({int(row["frame_index"]) for row in group})
        expression = "+".join(f"eq(n\\,{frame})" for frame in unique_frames)
        with tempfile.TemporaryDirectory(prefix="tt-audio-frames-") as tmp_name:
            tmp = Path(tmp_name)
            pattern = tmp / "frame-%06d.jpg"
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video_path),
                   "-vf", f"select='{expression}'", "-vsync", "0", "-q:v", "2", str(pattern)]
            subprocess.run(cmd, check=True)
            extracted = sorted(tmp.glob("frame-*.jpg"))
            if len(extracted) != len(unique_frames):
                raise ValueError(f"Frame extraction mismatch for {video_path}: {len(extracted)} of {len(unique_frames)}")
            by_index = dict(zip(unique_frames, extracted))
            for event in group:
                frame_path = by_index[int(event["frame_index"])]
                image = Image.open(frame_path).convert("RGB")
                x, y = event["vision_pixel"]
                half = 112
                left, top = max(0, int(round(x))-half), max(0, int(round(y))-half)
                right, bottom = min(image.width, int(round(x))+half), min(image.height, int(round(y))+half)
                crop = image.crop((left, top, right, bottom))
                dest = output / "vision_frames" / f"{event['event_id']}.jpg"
                dest.parent.mkdir(parents=True, exist_ok=True)
                crop.save(dest, quality=90, optimize=True)
                event["image_path"] = str(dest.relative_to(output))
                event["image_frame_index"] = int(event["frame_index"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT_DEFAULT)
    parser.add_argument("--skip-images", action="store_true")
    args = parser.parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=True)

    events24, all24 = nov24_events()
    events25, all25 = nov25_events()
    events = events24 + events25
    global ALL_VISUAL_EVENTS
    ALL_VISUAL_EVENTS = [row for group in all24.values() for row in group] + [row for group in all25.values() for row in group]
    videos = {}
    for event in events:
        raw_dir = Path(event["audio_path"]).parent
        event["video_path"] = str(next(raw_dir.glob("*.mp4")))
        meta_file = next(raw_dir.glob("*-audio.json"))
        meta = read_json(meta_file)
        rate, _ = audio_clock(meta)
        event["audio_rate_error_ppm"] = float((rate / meta["sampleRateHz"] - 1) * 1e6)
        event["clock_offset_verified"] = False
        event["clock_uncertainty_note"] = "Device clocks used; absolute AV offset remains provisional."
        videos[event["run_id"]] = event["video_path"]
    if not args.skip_images:
        extract_vision_images(events, output)
    else:
        for event in events:
            event["image_path"] = None

    x, patches, y, weights, sample_meta, recall, ambiguous = read_audio_events(events)
    # The training split is recording-grouped: no samples from one WAV can leak
    # across train/validation/test. The sole Nov 25 capture stays training data.
    split_names = np.asarray([row["split"] for row in sample_meta], dtype="U10")
    sample_ids = np.asarray([row["event_id"] for row in sample_meta], dtype="U64")
    np.savez_compressed(output / "training-data.npz", prescore_features=x,
                        cnn_patches=patches, labels=y, sample_weights=weights,
                        split=split_names, event_ids=sample_ids)
    with (output / "samples.jsonl").open("w") as stream:
        for row in sample_meta:
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")
    with (output / "vision-events.jsonl").open("w") as stream:
        for event in events:
            stream.write(json.dumps(event, separators=(",", ":")) + "\n")

    labels = {"positive": int(np.sum(y == 1)), "negative": int(np.sum(y == 0))}
    def summarize_quality(rows, fields):
        result = {"count": len(rows)}
        for field in fields:
            values = [float(row[field]) for row in rows if isinstance(row.get(field), (float, int))]
            if values:
                result[field] = {"median": float(np.median(values)),
                                 "p90": float(np.quantile(values, .9)),
                                 "min": float(np.min(values)), "max": float(np.max(values))}
        return result
    quality = {
        "nov24": summarize_quality([e for e in events if e["source_date"] == "2026-11-24"],
                                    ["visual_kink_score", "heldout_rms_px", "heldout_p90_px"]),
        "nov25": summarize_quality([e for e in events if e["source_date"] == "2026-11-25"],
                                    ["visual_kink_score", "local_kink_gain_px", "local_median_error_px"]),
    }
    by_split = {}
    for split in ("train", "validation", "test"):
        mask = split_names == split
        by_split[split] = {"samples": int(mask.sum()), "positive": int(np.sum(y[mask] == 1)),
                           "negative": int(np.sum(y[mask] == 0)),
                           "recordings": sorted({r["run_id"] for r in sample_meta if r["split"] == split})}
    kpi = {
        "schema": "table-tennis-audio-ransac-training/v1",
        "library_contract": "vendor/table_tennis_audio: 23 prescore features and (257,32) CNN log-STFT patch",
        "label_source": "Vision-derived impact time only; no acoustic cue or model score used to choose labels.",
        "vision_event_counts": {"nov24_best": len(events24), "nov25_best": len(events25),
                                "total": len(events), "nov24_all_with_vision_time": sum(map(len, all24.values())),
                                "nov25_all_visual_kinks": sum(map(len, all25.values()))},
        "vision_quality": quality,
        "selection": {"nov24": {"status": "table_bounce", "initialKinkScoreMin": MIN_VISUAL_KINK,
                                  "withheldRmsPxMax": MAX_WITHHELD_RMS_PX,
                                  "withheldP90PxMax": MAX_WITHHELD_P90_PX},
                      "nov25": {"visionKinkScoreMin": NOV25_MIN_KINK,
                                  "localMedianErrorPxMax": NOV25_MAX_LOCAL_MEDIAN_ERROR_PX}},
        "detector_candidate_metrics": {"visual_events": recall,
                                       "events_with_positive_proposal": sum(v["events_with_positive_proposal"] for v in recall.values()),
                                       "proposal_recall": (sum(v["events_with_positive_proposal"] for v in recall.values()) /
                                                           max(1, sum(v["vision_events"] for v in recall.values()))),
                                       "ambiguous_candidates_omitted": ambiguous},
        "samples": labels, "splits": by_split,
        "tensor_shapes": {"prescore_features": list(x.shape), "cnn_patches": list(patches.shape),
                          "labels": list(y.shape)},
        "notes": [
            "One selected visual impact frame is saved per vision event for audit; images are not model inputs.",
            "Nov 24 validation and test are held out by complete capture recording. Nov 25 has one capture and remains train only.",
            "Candidate windows match inference in the RANSAC integration: robot fire time minus 270 ms through plus 970 ms. Vision event times label candidates but do not select the windows.",
            "Camera-to-audio offset is derived from device timestamps but remains provisional; labels use a 20 ms positive band, a 45 ms negative exclusion band, and omit ambiguous proposals.",
            "The included CNN patches use exactly the inference STFT settings. Features use the vendored proposal feature order.",
            "This is training data only; the existing packaged model weights are untouched.",
        ],
    }
    (output / "kpi-report.json").write_text(json.dumps(kpi, indent=2) + "\n")
    readme = f"""# November vision-labeled audio detector training set

This dataset is built for `vendor/table_tennis_audio`. It contains {len(events)} selected vision impact events ({len(events24)} from November 24 and {len(events25)} from November 25) and candidate-level training tensors.

## Training tensors

Load `training-data.npz` with NumPy. It contains:

- `prescore_features`: float32 array shaped `(N, 23)`, in the exact feature order used by `ttaudio/prescore_features.py`.
- `cnn_patches`: float32 array shaped `(N, 257, 32)`, using the STFT settings in `ttaudio/network.py`.
- `labels`: int8 binary labels (`1` impact proposal, `0` non-impact proposal).
- `sample_weights`: float32 weak-label weights.
- `split`: recording-grouped train, validation, or test label.
- `event_ids`: visual impact event identifier for each candidate.

`samples.jsonl` maps every tensor row to its candidate time, source recording, label and vision event. `vision-events.jsonl` lists selected visual events and their source quality metrics. `vision_frames/` contains a 224 px crop around each selected impact frame for audit; images are not model inputs.

## Selection and labels

November 24 events require a full `table_bounce` fit, a visual kink score of at least {MIN_VISUAL_KINK}, withheld-frame RMS at most {MAX_WITHHELD_RMS_PX} px, and withheld-frame p90 error at most {MAX_WITHHELD_P90_PX} px. November 25 has no saved full trajectory fit, so events come from a local vision-only two-arc kink fit constrained to the table; only the best candidate per shot with score at least {NOV25_MIN_KINK} and median local residual at most {NOV25_MAX_LOCAL_MEDIAN_ERROR_PX} px is kept.

The visual collision time is converted to expected microphone arrival using the camera-to-contact distance and 343 m/s sound speed. Candidates within ±{POSITIVE_TOLERANCE_MS:g} ms are positive; candidates at least {NEGATIVE_EXCLUSION_MS:g} ms from every visual contact are negative. The gap is ignored to avoid uncertain labels. The acoustic detector proposes tensor rows, but acoustic peaks and model scores do not set the target labels.

The WAV and camera hardware timestamps provide the time mapping. The absolute AV offset remains provisional, so these are weak labels; inspect `kpi-report.json` before training. The report also gives positive proposal recall, which bounds what the candidate ranker can learn without changing proposal generation.

## Rebuild

From the repository root, run:

```bash
python -m tools.build_audio_detector_training_dataset
```

The output is written to `artifacts/audio-detector-training/2026-11-24-25-vision-v1/`. Existing files in `vendor/table_tennis_audio/models/` are not modified.
"""
    (output / "README.md").write_text(readme)
    print(json.dumps(kpi, indent=2))


if __name__ == "__main__":
    main()
