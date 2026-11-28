"""Refit shortlisted RANSAC hypotheses with the app's flight and table-impact models."""
import argparse
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

from tools.analyze_drill_dataset import load_recording
from tools.drill_workspace import read_json, write_json
from tools.fit_drill_geometry import Camera
from tools.fit_drill_trajectories import ModelBridge, ROOT, flight
from tools.ransac_ball_trajectories import temporal_gap_penalty


def refit_spin(recording, analysis, report, *, variant="Shared lighting", bridge=None):
    camera = Camera(read_json(analysis / "camera.json"))
    config = read_json(analysis / "trajectories.json")["physics"]
    radius = config["physics"]["ballDiameterM"] / 2
    groups = [[d, *d.get("alternatives", [])] for d in report["detections"]]
    frames = np.array([g[0]["frame"] for g in groups])
    times = recording.seconds[frames] + .5e-9 * np.nan_to_num(
        recording.frame_parameters()[frames, :2]).sum(axis=1)
    held = np.isin(frames, report["heldOutFrames"])
    width = max(map(len, groups))
    observed = np.zeros((len(frames), width, 3))
    whiten = np.zeros((len(frames), width, 3, 3))
    quality = np.full((len(frames), width), -1.)
    for i, group in enumerate(groups):
        for j, detection in enumerate(group):
            observed[i, j] = [detection[k] for k in ("x", "y", "diameter")]
            whiten[i, j] = np.linalg.inv(np.linalg.cholesky(detection["covariance"]))
            quality[i, j] = np.log1p(np.clip(detection["score"], 0, 8000) / 100) / np.log(81)

    defaults = report["defaults"]
    sigma, gate = defaults["sigma"], defaults["gate"]
    plateau, tail = report["weightShape"]
    light_bonus = report.get("lighting", {}).get("maxBonusPerDetection",0.)
    focal = np.sqrt(camera.k[0, 0] * camera.k[1, 1])
    owns_bridge = bridge is None
    if owns_bridge:
        bridge = ModelBridge(ROOT)

    audio_path = analysis / "audio-impact-proposals.json"
    report_audio = read_json(audio_path) if audio_path.is_file() else {}
    audio = next((row for row in report_audio.get("shots", []) if row["number"] == report["shot"]), None)
    audio_sigma = np.hypot(report_audio.get("clockSigmaMs", 5.), 4.) * .001
    cues = [(audio["windowWavZeroCameraSeconds"] + cue["microphone_time_ms"] * .001 *
             report_audio["wavSecondsScale"], cue["cnn_impact_score"])
            for cue in audio["initial"]] if audio else []

    def audio_support(impact, xy):
        arrival = impact + np.linalg.norm(np.r_[xy, 0.] - camera.center) / 343.
        return max((strength * np.exp(-.5 * ((stamp - arrival) / audio_sigma) ** 2)
                    for stamp, strength in cues), default=0.)

    def bounce_options(q):
        return {"restitutionOffset": float(q[9]), "friction": float(q[10])}

    def project(q, ids, instant):
        instant += q[8]
        p, spin = np.r_[q[:2], radius], q[5:8]
        before = times[ids] < instant
        world = np.empty((len(ids), 3))
        if before.any():
            world[before] = flight(bridge, config, instant, p, q[2:5], spin, times[ids[before]])
        if (~before).any():
            world[~before] = flight(bridge, config, instant, p, q[2:5], spin,
                                    times[ids[~before]], rebound=bounce_options(q))
        depth = (world @ camera.r.T + camera.t)[:, 2]
        return world, np.column_stack((camera.project(world), 2 * radius * focal / np.maximum(depth, .1))), depth

    def evaluate(q, instant, agreement):
        world, image, depth = project(q, np.arange(len(frames)), instant)
        residual = image[:, None] - observed
        px = np.linalg.norm(residual[:, :, :2], axis=-1)
        errors = np.einsum("nmij,nmj->nmi", whiten, residual)
        center = np.linalg.norm(errors[:, :, :2], axis=-1)
        joint = np.linalg.norm(errors, axis=-1)
        valid = (depth > .1) & (world[:, 2] >= radius - .008) & (world[:, 2] < 2.2)
        diameter_error = abs(errors[:, :, 2])
        match_error = np.hypot(px, np.minimum(.25 * diameter_error, sigma))
        votes = np.where(valid[:, None] & (quality >= 0) & (px < sigma * gate),
                         (1 + quality + agreement) * np.exp(
                             -np.sqrt(2) * np.maximum(0, match_error / sigma - plateau) / tail), 0.)
        slots = votes.argmax(axis=1)
        vote = votes[np.arange(len(frames)), slots]
        used = (vote > 0) & ~held
        before = times < instant + q[8]
        score = -1.
        if min(sum(used & before), sum(used & ~before)) >= 5:
            gap_penalty = temporal_gap_penalty(times,used,~held)
            score = (vote[used].sum() + defaults["audio"] * audio_support(instant + q[8], q[:2])
                     - gap_penalty)
        return score, used, slots, valid, world, image, np.stack((px, center, joint), axis=-1)

    def refit(candidate):
        instant = candidate["impactSeconds"]
        sample = np.asarray([r[:6] for r in candidate["samples"]])
        dt = np.interp(sample[:, 0], frames, times) - instant
        # Initialize the incoming impact velocity from the saved ballistic seed.
        gravity = np.array([0., 0., -config["gravity"] / 2])
        position = sample[np.argmin(abs(dt)), 3:6].copy()
        position[2] = radius
        near = np.flatnonzero(dt < 0)[-12:]
        if len(near) < 2:
            return None
        velocity = np.linalg.lstsq(np.c_[np.ones(len(near)), dt[near]],
                                   sample[near, 3:6] - dt[near, None] ** 2 * gravity,
                                   rcond=None)[0][1]
        low = np.array([.02, -.757, -22, -10, -16, -160, -160, -160, max(-.012, times[4] - instant), -.25, 0.])
        high = np.array([2.72, .757, 22, 10, -.05, 160, 160, 160, min(.012, times[-5] - instant), .2, .65])
        q = np.clip(np.r_[position[:2], velocity, np.zeros(5), .25], low + 1e-6, high - 1e-6)
        agreement = np.zeros_like(quality)
        for i, frame in enumerate(frames):
            scores = candidate.get("lightingVotes", {}).get(str(frame), [])
            agreement[i, :len(scores)] = light_bonus * np.asarray(scores)
        def solve(start, ids, slots):
            def residual(p):
                delta = project(p, ids, instant)[1] - observed[ids, slots]
                weighted = np.einsum("nij,nj->ni", whiten[ids, slots], delta)
                weighted[:, 2] = sigma * np.tanh(.25 * weighted[:, 2] / sigma)
                weighted[:, :2] = delta[:, :2]
                weighted *= np.sqrt(1 + quality[ids, slots] + agreement[ids, slots])[:, None]
                return np.r_[weighted.ravel(), p[5:8] / 75., p[8] / .006,
                             p[9] / .08, (p[10] - .25) / .15]

            return least_squares(residual, start, bounds=(low, high), loss="soft_l1",
                                 f_scale=sigma, x_scale="jac", max_nfev=100).x

        # Start from the ballistic hypothesis's matches on both sides. A poor
        # initial bounce should not exclude the rebound evidence needed to fix it.
        seed_ids, seed_slots = [], []
        for row in candidate["samples"]:
            i = np.searchsorted(frames, row[0])
            if held[i]:
                continue
            px, center, total = np.asarray([row[6:9], *(row[9] if len(row) > 9 else [])]).T
            diameter = np.sqrt(np.maximum(0., total**2-center**2))
            errors = np.hypot(px, np.minimum(.25*diameter, sigma))
            weights = (1 + quality[i, :len(errors)] + agreement[i, :len(errors)])
            votes = weights * np.exp(-np.sqrt(2) * np.maximum(0, errors / sigma - plateau) / tail)
            slot = int(np.argmax(np.where(px < sigma * gate, votes, 0.)))
            if px[slot] < sigma * gate:
                seed_ids.append(i)
                seed_slots.append(slot)
        if not seed_ids:
            return None
        seed_ids, seed_slots = np.asarray(seed_ids), np.asarray(seed_slots)
        warm = solve(q, seed_ids, seed_slots)
        score = evaluate(q, instant, agreement)[0]
        warm_score = evaluate(warm, instant, agreement)[0]
        accepted = warm_score >= max(0., score)
        passes = [{"inliers": frames[seed_ids].tolist(), "accepted": bool(accepted)}]
        if accepted:
            q = warm
        for _ in range(5):
            score, used, slots, *_ = evaluate(q, instant, agreement)
            if score < 0:
                break
            ids = np.flatnonzero(used)
            trial = solve(q, ids, slots[ids])
            fit_score = evaluate(trial, instant, agreement)[0]
            accepted = fit_score >= score
            passes.append({"inliers": frames[ids].tolist(), "accepted": bool(accepted)})
            if not accepted:
                break
            if np.allclose(trial, q, rtol=1e-5, atol=1e-7):
                q = trial
                break
            q = trial
        if not any(step["accepted"] for step in passes):
            return None
        _, _, _, valid, world, image, errors = evaluate(q, instant, agreement)
        kept_seed_frames, kept_seed_slots, rejected_seed_samples = [], [], list(
            candidate.get("rejectedSeedSamples", []))
        for frame, slot in zip(candidate.get("seedFrames", []),
                               candidate.get("seedSlots", []), strict=True):
            i = int(np.searchsorted(frames, frame))
            error = float(errors[i, slot, 0]) if i < len(frames) else float("inf")
            if i < len(frames) and frames[i] == frame and valid[i] and error < sigma * gate:
                kept_seed_frames.append(int(frame))
                kept_seed_slots.append(int(slot))
            else:
                rejected_seed_samples.append({
                    "frame": int(frame), "slot": int(slot),
                    "centerResidualPx": None if not np.isfinite(error) else round(error, 3),
                    "reason": "outside visible-flight support" if i >= len(frames) or not valid[i]
                             else "outside refined RANSAC inlier gate",
                })
        rows = []
        for i in np.flatnonzero(valid):
            row = [int(frames[i]), *image[i, :2].round(3), *world[i].round(5), *errors[i, 0].round(3)]
            if len(groups[i]) > 1:
                row.append(errors[i, 1:len(groups[i])].round(3).tolist())
            rows.append(row)
        impact = instant + q[8]
        support = audio_support(impact, q[:2])
        supported=np.any(valid[:,None] & (errors[:,:,0] < sigma*gate),axis=1)
        impact_index=int(np.searchsorted(times,impact))
        last_supported=None
        misses=0
        stopped=False
        for i in range(impact_index,len(frames)):
            if supported[i]:
                last_supported=int(frames[i]); misses=0
            elif last_supported is not None:
                misses+=1
                if misses>=4:
                    stopped=True
                    break
        display_end=(last_supported if last_supported is not None else int(frames[seed_ids].max()))
        contact = flight(bridge, config, impact, np.r_[q[:2], radius], q[2:5],
                         q[5:8], [impact], states=True, rebound=bounce_options(q))[0]
        return {**candidate, "seedFrames": kept_seed_frames, "seedSlots": kept_seed_slots,
                "rejectedSeedSamples": rejected_seed_samples,
                "displayEndFrame": display_end,
                "displayEndReason": "Four consecutive frames outside the inlier gate" if stopped else "Last supported flight frame",
                "impactSeconds": impact, "audioSupport": float(support),
                "impactFrame": int(frames[np.argmin(abs(times - impact))]),
                "firstReboundFrame": int(frames[np.searchsorted(times, impact)]), "samples": rows, "passes": [*candidate["passes"], *passes],
                "centerGate": True, "spinRps": (q[5:8] / (2 * np.pi)).tolist(),
                "impactPositionM": [*q[:2], radius],
                "impactVelocityMps": q[2:5].tolist(),
                "tableBounce": bounce_options(q), "effectiveRestitution": float(np.clip(.98 + .02*q[4] + q[9], 0., 1.)),
                "reboundVelocityMps": [contact["velocity"][axis] for axis in "xyz"],
                "reboundSpinRps": [contact["omega"][axis] / (2 * np.pi) for axis in "xyz"]}

    try:
        return [item for candidate in report["variants"][variant]
                if (item := refit(candidate)) is not None]
    finally:
        if owns_bridge:
            bridge.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("review", type=Path)
    args = parser.parse_args()
    report = read_json(args.review)
    variants = refit_spin(load_recording(args.recording), args.analysis, report)
    if not variants:
        raise ValueError("No shortlisted hypotheses could be refit with spin")
    report["variants"]["Shared lighting + spin"] = variants
    write_json(args.review, report)
    print(f"Saved {len(variants)} spin hypotheses", flush=True)


if __name__ == "__main__":
    main()
