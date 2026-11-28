"""Use verified image detections to extend fitted rebounds in native recordings."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from tools.analyze_drill_dataset import load_recording, scan
from tools.drill_ball_background import predict_patch
from tools.drill_workspace import read_json, write_json
from tools.fit_drill_geometry import Camera
from tools.fit_drill_trajectories import ROOT, flight
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.recover_trajectory_detections import recover


MIN_CONFIRMED_FRAMES = 3
MAX_CONSECUTIVE_MISSES = 5


def projected_tail(fit, camera, config, bridge, seconds, parameters, event):
    impact = fit["impact"]
    radius = config["physics"]["ballDiameterM"] / 2
    time = impact["seconds"]
    last = (fit.get("reboundExtensionSamples") or fit["fitSamples"])[-1]
    lo = last[0] + 1
    hi = min(len(seconds) - 4, int(np.searchsorted(seconds, event + .97, side="right")))
    if lo >= hi:
        return {}
    frames = np.arange(lo, hi)
    exposure = parameters[frames, 0] * 1e-9
    middle = seconds[frames] + .5e-9 * np.nan_to_num(parameters[frames, :2]).sum(axis=1)
    valid = np.isfinite(exposure) & (exposure > 0)
    samples = middle[:, None] + np.where(valid, exposure, 0.)[:, None] * [-.5, 0., .5]
    world = flight(bridge, config, time, impact["positionM"], impact["outgoingMps"],
                   fit["reboundSpinPriorRadPerSec"], samples.ravel()).reshape(-1, 3, 3)
    uv = camera.project(world)
    centers = world[:, 1]
    depth = (centers @ camera.r.T + camera.t)[:, 2]
    horizontal = camera.project(centers + radius * camera.r[0]) - uv[:, 1]
    vertical = camera.project(centers + radius * camera.r[1]) - uv[:, 1]
    diameters = 2 * np.sqrt(np.linalg.norm(horizontal, axis=1) * np.linalg.norm(vertical, axis=1))
    candidates = {}
    for index, (frame, point, positions, diameter) in enumerate(zip(frames, world, uv, diameters)):
        x, y = positions[1]
        if (point[:, 2].min() < radius - .003 or depth[index] <= .1 or
                not (0 <= x < 1280 and 0 <= y < 720 and 3 <= diameter <= 50) or
                samples[index, 0] <= time):
            break
        if valid[index]:
            candidates[int(frame)] = (
                float(middle[index]), point[1], positions[1], float(diameter),
                (positions[2] - positions[0]) / exposure[index], float(exposure[index]),
            )
    return candidates


def stripe_samples(camera):
    x = np.linspace(.08, 2.66, 192)
    uv = camera.project(np.concatenate([
        np.column_stack((x, np.full_like(x, y), np.zeros_like(x))) for y in (-.7525, .7525)
    ]))
    uv = np.rint(uv[np.isfinite(uv).all(axis=1)]).astype(int)
    return uv[(uv[:, 0] >= 0) & (uv[:, 0] < 1280) & (uv[:, 1] >= 0) & (uv[:, 1] < 720)]


def evaluate_frame(frame, recent, background, seconds, hypothesis, stripe):
    middle, world, center, diameter, velocity, exposure = hypothesis
    x, y = center
    motion = velocity * exposure
    margin = int(max(31, np.ceil((diameter + np.linalg.norm(motion)) / 2 + 13)))
    height, width = recent[4].shape
    x0, x1 = max(0, int(x) - margin), min(width, int(x) + margin + 1)
    y0, y1 = max(0, int(y) - margin), min(height, int(y) + margin + 1)
    crop = np.s_[y0:y1, x0:x1]
    measured = recent[4][crop]
    offsets = seconds[frame + np.array([-4, -3, 3, 4])] - seconds[frame]
    seed = center - [x0, y0]
    neighbors = np.stack([recent[i][crop] for i in (0, 1, 7, 8)])
    _, corrected, variance, gain, offset = predict_patch(
        background[crop], measured, neighbors, offsets, seed, velocity, diameter / 2
    )
    result, metrics, reason = recover(
        measured, corrected, variance, np.ones(corrected.shape, dtype=bool), seed, motion, diameter,
        None if stripe is None else float(np.clip(gain * stripe + offset, 0., 255.))
    )
    entry = {"frame": frame, "predictedPx": center.tolist(), "reason": reason, "metrics": metrics}
    if reason is not None:
        return entry, None
    result["x"] += x0
    result["y"] += y0
    result.update(
        crop=[x0, y0, x1-x0, y1-y0], readoutPerRow=0., motionPriorPx=motion.tolist(),
        backgroundGain=gain, backgroundOffset=offset,
        backgroundPatch={"seed": seed.tolist(), "velocityPxPerSec": velocity.tolist(), "radiusPx": diameter / 2},
    )
    observation = [frame, result["x"], result["y"], result["diameter"],
                   result["diameter"] + result["blur"], 0, 0.]
    sample = [frame, middle, *world.tolist(), *center.tolist()]
    return entry, (observation, sample, result)


def run(task):
    source, folder = task
    recording = load_recording(source)
    seconds, parameters = recording.seconds, recording.frame_parameters()
    camera = Camera(read_json(folder / "camera.json"))
    observations = read_json(folder / "observations.json")
    trajectories = read_json(folder / "trajectories.json")
    models_path = folder / "detection-refinement.json"
    models = read_json(models_path) if models_path.is_file() else {}
    rejected_path = folder / "rejected-detections.json"
    rejected = read_json(rejected_path) if rejected_path.is_file() else {}
    fits = trajectories["shots"]
    shot_rows = observations["shots"]
    predictions = {}
    bridge = ModelBridge(ROOT)
    try:
        for index, (fit, shot) in enumerate(zip(fits, shot_rows, strict=True)):
            if fit["number"] != shot["number"] or shot["number"] != recording.shots[index]["number"]:
                raise ValueError(f"Shot numbering differs in {source.name}")
            if fit["status"] == "table_bounce" and "reboundRecovery" not in fit:
                points = projected_tail(fit, camera, trajectories["physics"], bridge, seconds,
                                        parameters, shot["robotEventSeconds"])
                if points:
                    predictions[index] = points
    finally:
        bridge.close()
    if not predictions:
        return source.name, {}
    attempts = {i: [] for i in predictions}
    accepted = {i: [] for i in predictions}
    misses = Counter()
    last_supported = {
        i: (fits[i].get("reboundExtensionSamples") or fits[i]["fitSamples"])[-1][1]
        for i in predictions
    }
    stripe = {}
    stripes = stripe_samples(camera)

    def save_background(index, background):
        white = background[stripes[:, 1], stripes[:, 0]]
        white = white[white >= 150]
        if len(white) >= 40:
            stripe[index] = float(np.median(white))

    def examine(index, frame, recent, background):
        hypothesis = predictions.get(index, {}).get(frame)
        if hypothesis is None or misses[index] >= MAX_CONSECUTIVE_MISSES:
            return
        if hypothesis[0] - last_supported[index] > .040:
            return
        attempt, detection = evaluate_frame(frame, recent, background, seconds, hypothesis, stripe.get(index))
        attempts[index].append(attempt)
        if detection is None:
            misses[index] += 1
        else:
            misses[index] = 0
            last_supported[index] = hypothesis[0]
            accepted[index].append(detection)

    scan(recording, None, background_sink=save_background, detect=False, frame_sink=examine)
    counts = Counter()
    for index, rows in accepted.items():
        fit, shot = fits[index], shot_rows[index]
        number = str(fit["number"])
        counts["testedFrames"] += len(attempts[index])
        kept = len(rows) >= MIN_CONFIRMED_FRAMES
        fit["reboundRecovery"] = {
            "attemptedFrames": len(attempts[index]), "imageSupportedFrames": len(rows),
            "addedFrames": len(rows) if kept else 0,
        }
        if not kept:
            continue
        track = {row[0]: row for row in shot["observations"]}
        refined = models.setdefault(number, {})
        for observation, sample, model in rows:
            frame = observation[0]
            track[frame] = observation
            refined[str(frame)] = model
            rejected.get(number, {}).pop(str(frame), None)
            fit.setdefault("reboundExtensionSamples", []).append(sample)
        shot["observations"] = [track[f] for f in sorted(track)]
        counts["extendedShots"] += 1
        counts["addedFrames"] += len(rows)
        fit["reboundEndReason"] = ("Image evidence failed on five consecutive frames"
                                   if misses[index] >= MAX_CONSECUTIVE_MISSES
                                   else "End of usable rebound projection")
    write_json(folder / "rebound-recovery.json", {
        "counts": dict(counts), "shots": {str(fits[i]["number"]): rows for i, rows in attempts.items()}
    })
    write_json(models_path, models)
    if rejected_path.is_file():
        write_json(rejected_path, rejected)
    write_json(folder / "observations.json", observations)
    write_json(folder / "trajectories.json", trajectories)
    return source.name, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("--workers", type=int, default=4, choices=range(1, 13))
    parser.add_argument("--run", action="append", help="Recording timestamp token to process")
    args = parser.parse_args()
    tasks = [(source, args.analysis / source.name) for source in sorted(args.dataset.glob("drill-run-*"))
             if source.is_dir() and (not args.run or source.name.split("-")[2] in args.run)]
    if not tasks:
        parser.error("No recordings selected")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for name, counts in pool.map(run, tasks):
            print(name, counts, flush=True)


if __name__ == "__main__":
    main()
