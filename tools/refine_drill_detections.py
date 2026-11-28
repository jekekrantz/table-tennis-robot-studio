"""Refine native drill observations with the signed, shaded exposure model."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from tools.analyze_drill_dataset import load_recording, scan
from tools.build_ball_evidence_inspector import evidence_maps
from tools.fit_drill_geometry import Camera
from tools.generate_physical_ball_candidates import depth_bounds
from tools.drill_workspace import read_json, write_json
from tools.drill_ball_background import predict_patch
from tools.filter_ball_shadow_proposals import illumination, shadow_test
from tools.refine_signed_ball_silhouette import refine
from tools.score_ball_proposal_images import score


def refine_run(task):
    source, analysis = task
    recording = load_recording(source)
    report_path = analysis / "observations.json"
    raw_path = analysis / "observations-initial.json"
    if not raw_path.exists():
        raw_path.write_bytes(report_path.read_bytes())
    report = read_json(raw_path)
    parameters = recording.frame_parameters()
    folder = analysis / "diagnostic-backgrounds"
    folder.mkdir(exist_ok=True)
    tracks = [{row[0]: row for row in shot["observations"]} for shot in report["shots"]]
    neighbors = []
    for track in tracks:
        frames = list(track)
        neighbors.append({frame: (frames[max(0, i-1)], frames[min(len(frames)-1, i+1)])
                          for i, frame in enumerate(frames)})
    fits = [{} for _ in tracks]
    rejected = [{} for _ in tracks]
    camera_path = analysis / "camera.json"
    camera = Camera(read_json(camera_path)) if camera_path.is_file() else None
    stripes = None
    if camera:
        along = np.linspace(.08,2.66,192)
        stripes = np.rint(camera.project(np.concatenate([
            np.column_stack((along,np.full_like(along,edge),np.zeros_like(along)))
            for edge in (-.7525,.7525)
        ]))).astype(int)
        stripes = stripes[(stripes[:,0]>=0)&(stripes[:,0]<1280)&(stripes[:,1]>=0)&(stripes[:,1]<720)]
    stripe_refs = {}

    def save(index, background):
        path = folder / f"{index+1}.png"
        if not cv2.imwrite(str(path), background):
            raise OSError(f"Could not save {path}")
        if stripes is not None and len(stripes)>=40:
            levels = background[stripes[:,1],stripes[:,0]]
            white = levels[levels>=150]
            if len(white)>=40:
                stripe_refs[index] = float(np.median(white))

    def fit(index, frame, recent, background):
        track = tracks[index]
        if frame not in track:
            return
        _, x, y, width, height, *_ = track[frame]
        observed = recent[4]
        x0, y0 = max(0, round(x)-52), max(0, round(y)-52)
        roi = np.s_[y0:round(y)+53, x0:round(x)+53]
        measured = observed[roi]
        bg = background[roi].astype(float)
        seed = (x-x0, y-y0)
        yy, xx = np.indices(bg.shape)
        distance = np.hypot(xx-seed[0], yy-seed[1])
        radius = max(20, max(width, height)/2+8)
        ring = distance > radius
        gain, offset = illumination(bg[ring], measured[ring]) or (1., 0.)
        bg = np.clip(gain*bg+offset, 0, 255)
        temporal = np.stack([recent[i][roi].astype(float) for i in (0, 1, 7, 8)])
        deviations = np.abs(temporal - np.median(temporal, axis=0))
        variance = np.maximum(9., (1.4826*np.median(deviations, axis=0))**2)
        valid = np.ones(bg.shape, dtype=bool)
        a, b = neighbors[index][frame]
        exposure = parameters[frame, 0]*1e-9
        velocity = np.zeros(2)
        if a != b and np.isfinite(exposure) and exposure > 0:
            velocity = ((np.array(track[b][1:3])-track[a][1:3])/
                        (recording.seconds[b]-recording.seconds[a]))
        motion = velocity*exposure if np.isfinite(exposure) and exposure>0 else np.zeros(2)
        motion *= min(1., 35/max(1., np.linalg.norm(motion)))
        raw_background = background[roi]
        patch_model = {}
        if report.get("proposalMode")=="paired-signed-v2":
            offsets = recording.seconds[frame+np.array([-4,-3,3,4])] - recording.seconds[frame]
            ball_radius = max(5.,.5*max(width,height))
            raw_background,bg,variance,gain,offset = predict_patch(
                raw_background,measured,temporal,offsets,seed,velocity,ball_radius)
            patch_model = {"backgroundPatch":{"seed":list(seed),"velocityPxPerSec":velocity.tolist(),
                                               "radiusPx":ball_radius}}
        # Broad scale bounds for this local proposal. The trajectory fit supplies metric support.
        diameter = max(5., min(42., min(width, height)))
        lo, hi = max(4., .65*diameter), min(50., 1.65*diameter+3.)
        focal = float(np.sqrt(camera.k[0,0]*camera.k[1,1])) if camera else 900.
        if camera and report.get("proposalMode")=="paired-signed-v2":
            near,far,possible = depth_bounds(camera.rays(np.array([[x,y]])),camera.center,
                                             [-.45,-.92,.006],[2.89,.92,1.2])
            if possible[0]:
                physical_lo = max(4., .85*.04*focal/far[0])
                physical_hi = min(50., 1.20*.04*focal/near[0])
                lo,hi = (max(lo,physical_lo),min(hi,physical_hi))
                if hi-lo < .5:
                    lo,hi = physical_lo,physical_hi
                if hi-lo < .5:
                    return
        if report.get("proposalMode") == "paired-signed-v2":
            _, _, _, smooth = evidence_maps(measured,bg,variance,valid)
            # The continuous shaded fit compares whole blurred spheres at
            # the geometric seed and the best nearby region of support.
            nearby = np.where(distance<=min(8.,diameter*.6),smooth,-np.inf)
            py,px = np.unravel_index(np.argmax(nearby),nearby.shape)
            paired_seed = (float(px),float(py),diameter) if nearby[py,px]>.6 else None
        else:
            proposal = dict(x=seed[0], y=seed[1], width=width, height=height,
                            polarity=1, rangeM=(.04*focal/hi, .04*focal/lo))
            proposal = max((score({**proposal, "polarity": sign}, measured, bg, variance, valid, focal, shaded=True)
                            for sign in (-1, 1)), key=lambda item: item["score"])
            paired_seed = (proposal["x"],proposal["y"],proposal["diameter"])
        skew = parameters[frame, 1]*1e-9
        phase_per_row = skew/(exposure*observed.shape[0]) if exposure > 0 and np.isfinite(skew) else 0.
        result = refine(measured, bg, variance, valid, seed, (lo, hi), motion, fast=True,
                        paired_seed=paired_seed,
                        sparse=report.get("proposalMode")=="paired-signed-v2",
                        readout_ratio=phase_per_row,
                        motion_sigma_px=(.65+.07*np.linalg.norm(motion))
                            if report.get("proposalMode")=="paired-signed-v2" and a<frame<b
                            and b-a<=6 and exposure>0 else None)
        if result is None or result["score"] < 30 or np.hypot(result["x"]-seed[0], result["y"]-seed[1]) > 8:
            return
        if index in stripe_refs and report.get("proposalMode") == "paired-signed-v2":
            shadow = shadow_test(result, measured, raw_background, variance, valid, gain, offset,
                                 stripe_refs[index])
            if shadow and shadow["rejected"]:
                rejected[index][frame] = {"reason":"shadow", "center":[x,y], **shadow}
                return
        result["x"] += x0
        result["y"] += y0
        result.update(backgroundGain=gain, backgroundOffset=offset, readoutPerRow=phase_per_row,
                      motionPriorPx=motion.tolist(),
                      crop=[x0, y0, measured.shape[1], measured.shape[0]], **patch_model)
        fits[index][frame] = result

    scan(recording, None, background_sink=save, detect=False, frame_sink=fit)
    for shot, track, models, discarded in zip(report["shots"], tracks, fits, rejected, strict=True):
        shot["observations"] = [
            [frame, models[frame]["x"], models[frame]["y"],
             models[frame]["diameter"], models[frame]["diameter"]+models[frame]["blur"], *row[5:]]
            if frame in models and report.get("proposalMode")=="paired-signed-v2" else
            [frame, models[frame]["x"], models[frame]["y"], *row[3:]] if frame in models else row
            for frame, row in track.items() if frame not in discarded
        ]
    write_json(analysis / "detection-refinement.json", {str(i+1): model for i, model in enumerate(fits)})
    write_json(report_path, report)
    write_json(analysis / "rejected-detections.json",
               {str(i+1): rows for i,rows in enumerate(rejected) if rows})
    return source.name, sum(map(len, fits)), sum(map(len, tracks))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    tasks = [(path, args.analysis / path.name) for path in sorted(args.dataset.glob("drill-run-*"))
             if path.is_dir()]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for run, refined, total in pool.map(refine_run, tasks):
            print(f"{run}: {refined}/{total} observations refined", flush=True)


if __name__ == "__main__":
    main()
