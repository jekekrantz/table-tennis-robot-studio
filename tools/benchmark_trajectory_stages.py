"""Ablate historical trajectory stages on one frozen 720p single-shot dataset."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from copy import copy, deepcopy
import json
import os
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

# Set before importing NumPy or the audio model in worker processes.
for thread_setting in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[thread_setting] = "1"

import cv2
import numpy as np

from tools.analyze_drill_dataset import link
from tools.build_bounce_residual_viewer import estimate_illumination
from tools.fit_drill_geometry import Camera
from tools.fit_drill_trajectories import ROOT, fit_shot, flight, write_json
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.ransac_ball_trajectories import solve as ransac
from tools.recover_trajectory_detections import GATE, recover
from tools.refine_incoming_ball_images import Alignment, Flight, patches
from tools.replay_single_shots_as_drill import Clip, get_camera
from tools.temporal_background import LinearBackground
from tools.trajectory_impact_audio import RecordingAudio


VARIANTS = {
    "baseline": (),
    "ransac-association": ("association",),
    "ransac-impact-seed": ("impact",),
    "image-recovery": ("recovery",),
    "direct-alignment": ("direct",),
    "ransac-association-and-impact": ("association", "impact"),
    "ransac-and-recovery": ("association", "impact", "recovery"),
    "all": ("association", "impact", "recovery", "direct"),
}
HOLDOUT_REMAINDER = 1  # The physics solver already uses remainder 0 for acceptance.


def frame_is_test(frame):
    return frame % 5 == HOLDOUT_REMAINDER


def fresh_audio(audio):
    clone = copy(audio)
    if clone is not None:
        clone.result = deepcopy(audio.result)
    return clone


def observation(candidate):
    diameter = candidate.get("diameter", 12.)
    return [candidate["x"], candidate["y"], candidate.get("width", diameter),
            candidate.get("height", diameter), max(1., candidate.get("area") or np.pi * (diameter / 2) ** 2),
            candidate.get("strength") or candidate.get("score") or 0.]


def native_projection(camera):
    return SimpleNamespace(
        fx=camera.k[0, 0], fy=camera.k[1, 1], cx=camera.k[0, 2], cy=camera.k[1, 2],
        position=camera.center, right=camera.r[0], up=-camera.r[1], forward=camera.r[2],
        distortion=camera.distortion,
    )


class BounceFlight:
    """Replay the two independently fitted arcs through the app flight bridge."""

    def __init__(self, fit, camera, config, bridge):
        impact = fit["impact"]
        self.impact_time = impact["seconds"]
        self.point = np.asarray(impact["positionM"])
        self.incoming = np.asarray(impact["incomingMps"])
        self.outgoing = np.asarray(impact["outgoingMps"])
        self.spin = np.asarray(fit["spinPriorRadPerSec"])
        self.rebound = np.asarray(fit.get("reboundSpinPriorRadPerSec", self.spin))
        self.camera, self.config, self.bridge = camera, config, bridge

    def world(self, times):
        times = np.asarray(times)
        positions = np.empty((len(times), 3))
        for post in (False, True):
            ids = np.flatnonzero((times >= self.impact_time) == post)
            if not len(ids):
                continue
            velocity, spin = (self.outgoing, self.rebound) if post else (self.incoming, self.spin)
            positions[ids] = flight(self.bridge, self.config, self.impact_time, self.point,
                                    velocity, spin, times[ids])
        return positions

    def project(self, times):
        return self.camera.project(self.world(times))


class DirectFlight(Flight):
    """Use the calibrated fitter's world frame with the historical image renderer."""

    def __init__(self, motion):
        self.motion = motion
        self.impact_time = motion.impact_time
        self.initial = np.r_[(motion.point - motion.camera.center) @ motion.camera.r[2],
                             motion.incoming, motion.spin / (2 * np.pi)]
        self.ray_origin = motion.camera.center
        self.ray = (motion.point - self.ray_origin) / self.initial[0]
        self.normal_up = motion.camera.r[:, 2] * [1, -1, -1]
        self.diameter = motion.config["physics"]["ballDiameterM"]

    def request(self, parameters, times):
        return flight(self.motion.bridge, self.motion.config, self.impact_time,
                      self.point_at_depth(parameters[0]), parameters[1:4],
                      parameters[4:] * (2 * np.pi), times)

    def project(self, world):
        camera = self.motion.camera
        center = camera.project(world)
        half = self.diameter / 2
        horizontal = camera.project(world + camera.r[0] * half) - center
        vertical = camera.project(world + camera.r[1] * half) - center
        diameter = 2 * np.sqrt(np.linalg.norm(horizontal, axis=1) * np.linalg.norm(vertical, axis=1))
        depth = (world @ camera.r.T + camera.t)[:, 2]
        return np.column_stack((center, diameter, depth))


def recover_track(source, motion, fit, track, times, exposure, stripe):
    samples = fit["fitSamples"]
    lo = samples[0][0]
    hi = min(len(times) - 1, int(np.searchsorted(times, samples[-1][1] + .10)))
    frames = np.array([f for f in range(lo, hi + 1) if not frame_is_test(f)])
    if not len(frames):
        return track, []
    timing = times[frames, None] + exposure * np.array([-.5, 0., .5])
    world = motion.world(timing.ravel())
    shape_model = DirectFlight(motion)
    prediction = shape_model.project(world).reshape(-1, 3, 4)
    by_frame = {row[0]: row for row in track}
    background = LinearBackground.load(source / "background-analysis/background.npz")
    height, width = background.intercept.shape
    options = [cv2.CAP_PROP_N_THREADS, 1] if hasattr(cv2, "CAP_PROP_N_THREADS") else []
    player = cv2.VideoCapture(str(next(source.glob("*.mp4"))), cv2.CAP_FFMPEG, options)
    attempts = []
    failures = 0
    try:
        next_frame = lo
        player.set(cv2.CAP_PROP_POS_FRAMES, lo)
        for frame, uv, points in zip(frames, prediction, world.reshape(-1, 3, 3)):
            x, y, diameter, depth = uv[1]
            tail = frame > samples[-1][0]
            if tail and (points[:, 2].min() < shape_model.diameter / 2 or failures >= 5):
                break
            if not (depth > .1 and 0 <= x < width and 0 <= y < height and 3 <= diameter <= 50):
                if tail:
                    break
                continue
            if abs(times[frame] - motion.impact_time) <= exposure / 2:
                continue
            existing = by_frame.get(frame)
            if existing and np.linalg.norm(np.array(existing[1:3]) - [x, y]) <= GATE:
                failures = 0
                continue
            while next_frame < frame:
                if not player.grab():
                    raise RuntimeError(f"Cannot skip to frame {frame} in {source}")
                next_frame += 1
            ok, image = player.read()
            if not ok:
                raise RuntimeError(f"Cannot decode frame {frame} in {source}")
            next_frame = frame + 1
            streak = uv[2, :2] - uv[0, :2]
            margin = int(max(31, np.ceil((diameter + np.linalg.norm(streak)) / 2 + 13)))
            x0, x1 = max(0, int(x) - margin), min(width, int(x) + margin + 1)
            y0, y1 = max(0, int(y) - margin), min(height, int(y) + margin + 1)
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            expected, variance, valid = background.predict(times[frame])
            gain, offset, _ = estimate_illumination(
                expected, gray, valid, (x0, y0, x1 - x0, y1 - y0),
                np.ones(expected[::8, ::8].shape, dtype=bool),
            )
            roi = np.s_[y0:y1, x0:x1]
            candidate, metrics, reason = recover(
                gray[roi], np.clip(gain * expected[roi] + offset, 0, 255),
                gain ** 2 * variance[roi], valid[roi], np.array([x - x0, y - y0]),
                streak, diameter, None if stripe is None else gain * stripe + offset,
            )
            attempts.append(dict(frame=int(frame), replacing=existing is not None,
                                 predicted=[float(x), float(y)], rejected=reason, metrics=metrics))
            failures = failures + 1 if reason else 0
            if reason is None:
                candidate.update(x=candidate["x"] + x0, y=candidate["y"] + y0)
                by_frame[frame] = [int(frame), *observation(candidate)]
                attempts[-1]["center"] = by_frame[frame][1:3]
    finally:
        player.release()
    return [by_frame[f] for f in sorted(by_frame)], attempts


def direct_fit(source, motion, fit, times, exposure, budget):
    first = fit["fitSamples"][0][0]
    last = np.searchsorted(times, motion.impact_time)
    timeline = [dict(frame=f, timeSeconds=times[f]) for f in range(first, last)
                if not frame_is_test(f)]
    initial = {"path": [{"frame": first}]}
    direct = DirectFlight(motion)
    try:
        grid, items = patches(source, direct, initial, timeline, exposure, 0.)
    except ValueError as error:
        return {"accepted": False, "reason": str(error)}
    alignment = Alignment(direct, items, grid, exposure, 0., initial)
    parameters, stages, accepted, _ = alignment.fit(budget, source, export_images=False)
    if accepted:
        motion.point = direct.point_at_depth(parameters[0])
        motion.incoming = parameters[1:4]
        motion.spin = parameters[4:] * (2 * np.pi)
    return dict(accepted=accepted, stages=stages, frames=len(items),
                impactPositionM=motion.point.tolist(), incomingMps=motion.incoming.tolist(),
                spinRadPerSec=motion.spin.tolist(),
                centerToTableErrorMm=float(1000 * (motion.point[2] - direct.diameter / 2)))


def score_fit(fit, motion, reference, times, camera):
    if not fit.get("fitSamples"):
        return {}
    samples = fit["fitSamples"]
    lo, hi = samples[0][0], samples[-1][0]
    if fit.get("reboundExtensionSamples"):
        hi = max(hi, fit["reboundExtensionSamples"][-1][0])
    frames = sorted(f for f in reference if lo <= f <= hi)
    if not frames:
        return {}
    if motion:
        projected = motion.project(times[frames])
    else:
        # No exported velocity for the flight-only fallback. Interpolate its
        # dense fitted samples only within the supported interval.
        sample = np.asarray(samples)
        projected = np.column_stack([np.interp(times[frames], sample[:, 1], sample[:, k])
                                     for k in (5, 6)])
    return {str(f): {"errorPx": float(np.linalg.norm(point - reference[f])),
                     "projection": point.tolist(), "seconds": float(times[f])}
            for f, point in zip(frames, projected) if np.isfinite(point).all()}


def run_shot(task):
    dataset, row, geo, config, radius, variants, budget, use_audio = task
    cv2.setNumThreads(1)
    name = row["shot"]
    source = dataset / "tracking-720p240" / name
    clip = Clip(dataset / "720p240" / name, row["fire"])
    params = clip.parameters()
    times = clip.seconds + .5e-9 * params.sum(axis=1)
    camera = Camera(geo)
    clean = []
    reference = {}
    stripe_values = []
    for frame in row["frames"]:
        f = frame["frame"]
        candidates = [c for c in frame["candidates"]
                      if "alternativeTo" not in c and not c.get("rejectedShadow")]
        if not candidates:
            continue
        if frame_is_test(f):
            if len(candidates) == 1 and 8 < candidates[0]["x"] < 1263:
                reference[f] = observation(candidates[0])[:2]
        else:
            clean.append(dict(frame=f, seconds=float(times[f]), candidates=candidates))
            if "stripeCalibration" in frame:
                stripe_values.append(frame["stripeCalibration"]["referenceGray"])
    stripe = float(np.median(stripe_values)) if stripe_values else None
    baseline = link([(f["frame"], [observation(c) for c in f["candidates"]]) for f in clean],
                    clip.seconds, row["fire"])

    audio = None
    if use_audio:
        import torch
        torch.set_num_threads(1)
        recorder = RecordingAudio.from_legacy(clip.path)
        audio = recorder.infer((row["fire"] - .15, min(clip.seconds[-1], row["exit"] + .12)))

    ransac_start = perf_counter()
    hypotheses = []
    if len(clean) > 21 and any({"impact", "association"}.intersection(v) for v in variants.values()):
        table = {"length": 2.74, "width": 1.525}
        shot = dict(shot=name, frames=clean)
        # Supply the same calibrated pose and image clock to both fitters.
        hypotheses = ransac((shot, native_projection(camera), table, radius),
                            audio=fresh_audio(audio))["trajectories"]
    ransac_seconds = perf_counter() - ransac_start
    lookup = {f["frame"]: f["candidates"] for f in clean}
    selected = [[m["frame"], *observation(lookup[m["frame"]][m["candidate"]])]
                for m in (hypotheses[0]["matches"] if hypotheses else [])]

    outputs, cache = {}, {}
    bridge = ModelBridge(ROOT)
    try:
        for label, stages in variants.items():
            started = perf_counter()
            key = ("association" in stages, "impact" in stages)
            track = selected if key[0] and selected else baseline
            seeds = hypotheses if key[1] else ()

            def fit_track(observations):
                shot = dict(clip.shots[0], observations=observations)
                return fit_shot(bridge, camera, config, clip.seconds, params, shot,
                                audio=fresh_audio(audio), impact_seeds=seeds)

            if key not in cache:
                tick = perf_counter()
                cache[key] = fit_track(track), perf_counter() - tick
            fit, fit_seconds = cache[key]
            setup_seconds = perf_counter() - started
            motion = BounceFlight(fit, camera, config, bridge) if fit["status"] == "table_bounce" else None
            attempts, direct, recovery_refit_used = [], None, False
            if motion and "recovery" in stages:
                updated, attempts = recover_track(source, motion, fit, track, times, params[0, 0] * 1e-9, stripe)
                if any("center" in attempt for attempt in attempts):
                    recovered = fit_track(updated)
                    if recovered["status"] == "table_bounce":
                        fit = recovered
                        motion = BounceFlight(fit, camera, config, bridge)
                        recovery_refit_used = True
            if motion and "direct" in stages:
                direct = direct_fit(source, motion, fit, times, params[0, 0] * 1e-9, budget)
            scores = score_fit(fit, motion, reference, times, camera)
            outputs[label] = dict(
                status=fit["status"], observations=len(track), test=scores, recovery=attempts,
                recoveryRefitUsed=recovery_refit_used, direct=direct, impact=fit.get("impact"),
                ransacImpactSeedSeconds=fit.get("ransacImpactSeedSeconds"),
                fitSamples=fit.get("fitSamples"), reboundExtensionSamples=fit.get("reboundExtensionSamples"),
                reboundExtensionFrames=len(fit.get("reboundExtensionSamples", [])),
                seconds=fit_seconds + perf_counter() - started - setup_seconds
                + (ransac_seconds if any(key) else 0.),
            )
    finally:
        bridge.close()
    print(name, {key: value["status"] for key, value in outputs.items()}, flush=True)
    return dict(shot=name, reference=reference, ransacHypotheses=[
        {k: v for k, v in h.items() if k not in ("iterations", "path")} for h in hypotheses],
        variants=outputs)


def summary(results, variants):
    def rms(errors):
        return float(np.sqrt(np.mean(np.square(errors)))) if errors else None

    output = {}
    for label in variants:
        fits = [r["variants"][label] for r in results]
        phases = {"incoming": [], "rebound": []}
        for shot in results:
            base = shot["variants"]["baseline"]
            new = shot["variants"][label]
            if base["status"] != "table_bounce" or new["status"] != "table_bounce":
                continue
            for frame in base["test"].keys() & new["test"].keys():
                reference = base["test"][frame]
                phase = "incoming" if reference["seconds"] < base["impact"]["seconds"] else "rebound"
                phases[phase].append((new["test"][frame]["errorPx"], reference["errorPx"]))
        pairs = phases["incoming"] + phases["rebound"]
        def matched(errors):
            return dict(frames=len(errors), rmsPx=rms([a for a, _ in errors]),
                        baselineRmsPx=rms([b for _, b in errors]))
        output[label] = dict(
            fullBounces=sum(f["status"] == "table_bounce" for f in fits),
            shortBounces=sum(f["status"] == "table_bounce_short_rebound" for f in fits),
            matched=matched(pairs), incoming=matched(phases["incoming"]), rebound=matched(phases["rebound"]),
            scoredTestFrames=sum(len(f["test"]) for f in fits),
            recoveredCenters=sum("center" in a for f in fits for a in f["recovery"]),
            recoveryRefitsUsed=sum(f["recoveryRefitUsed"] for f in fits),
            ransacSeedsUsed=sum(f["ransacImpactSeedSeconds"] is not None for f in fits),
            directAccepted=sum(bool(f["direct"] and f["direct"]["accepted"]) for f in fits),
            reboundExtensionFrames=sum(f["reboundExtensionFrames"] for f in fits),
            processingSeconds=sum(f["seconds"] for f in fits),
        )
    return output


def main():
    os.environ.setdefault("DRILL_FRAME_HOLDOUT", "5")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--shots", nargs="+", type=int)
    parser.add_argument("--workers", type=int, default=6, choices=range(1, 13))
    parser.add_argument("--direct-evaluations", type=int, default=18)
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    parser.add_argument("--no-audio", action="store_true")
    args = parser.parse_args()
    cv2.setNumThreads(1)
    started = perf_counter()
    args.output.mkdir(parents=True, exist_ok=False)
    camera = get_camera(args.dataset, args.output)
    plan = json.loads((args.dataset / "shot-plan.json").read_text())["calibration"]
    config = {key: plan[key] for key in ("physics", "gravity")}
    proposals = args.dataset / "ball-detection-paired-shadow-720p240" / "candidates.json"
    data = json.loads(proposals.read_text())
    chosen = set(args.shots or [int(row["shot"].split("-")[-1]) for row in data])
    rows = [row for row in data if int(row["shot"].split("-")[-1]) in chosen]
    if len(rows) != len(chosen):
        parser.error("One or more requested shots are missing")
    variants = {key: VARIANTS[key] for key in dict.fromkeys(["baseline", *args.variants])}
    tasks = [(args.dataset, row, camera, config, config["physics"]["ballDiameterM"] / 2,
              variants, args.direct_evaluations, not args.no_audio) for row in rows]
    results = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for future in as_completed([pool.submit(run_shot, task) for task in tasks]):
            shot = future.result()
            results.append(shot)
            write_json(args.output / (shot["shot"] + ".json"), shot)
    results.sort(key=lambda shot: shot["shot"])
    report = dict(shots=len(results), seconds=perf_counter() - started,
                  camera=camera, candidates=str(proposals.resolve()), audio=not args.no_audio,
                  testFold=f"frame % 5 == {HOLDOUT_REMAINDER}, unique retained candidates",
                  directEvaluationsPerLevel=args.direct_evaluations, variants=summary(results, variants))
    write_json(args.output / "summary.json", report)
    print(json.dumps(report["variants"], indent=2))


if __name__ == "__main__":
    main()
