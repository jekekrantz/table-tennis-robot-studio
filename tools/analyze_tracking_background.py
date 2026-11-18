#!/usr/bin/env python3
"""Streaming M5 foreground baseline with robust pre/post pixel backgrounds.

Uses exact container timestamps. Tracklets initialize the existing physical
fitter; these image detections are not independent 3-D ball positions.
"""
import argparse
import csv
import json
from pathlib import Path

import cv2
import numpy as np

if __package__:
    from .analyze_ball_capture import Candidate, choose_track
    from .temporal_background import fit
    from .video_timing import inspect_video
else:
    from analyze_ball_capture import Candidate, choose_track
    from temporal_background import fit
    from video_timing import inspect_video


def frames(path, width):
    cap = cv2.VideoCapture(str(path))
    cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            scale = min(1, width / frame.shape[1])
            yield cv2.resize(frame, (round(frame.shape[1]*scale), round(frame.shape[0]*scale))), frame.shape[:2]
    finally:
        cap.release()


def candidates(gray, expected, variance, valid, index):
    residual = gray.astype(np.float32) - expected
    mask = (valid & (gray >= 70) & (residual > np.maximum(12, 4*np.sqrt(variance)))).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    result = []
    for label in range(1, count):
        x, y, w, h, area = map(int, stats[label])
        if not (5 <= area <= 2500 and 2 <= w <= 90 and 2 <= h <= 90):
            continue
        pixels = labels[y:y+h, x:x+w] == label
        weights = np.where(pixels, np.maximum(0, residual[y:y+h, x:x+w]), 0)
        yy, xx = np.indices(weights.shape)
        cx = x + float((weights*xx).sum()/weights.sum())
        cy = y + float((weights*yy).sum()/weights.sum())
        result.append(Candidate(index, cx, cy, w, h, area,
                                float(residual[y:y+h, x:x+w][pixels].mean()),
                                float(gray[y:y+h, x:x+w][pixels].mean())))
    return sorted(result, key=lambda p:p.quality, reverse=True)[:12]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--width', type=int, default=960)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    timing = inspect_video(args.video)
    pts = np.array([v['pts_ns'] for v in timing['frames']], np.int64)
    times = (pts-pts[0])/1e9
    if len(times)<4 or np.any(np.diff(times)<=0):
        raise ValueError('At least four strictly increasing frame PTS required')
    selected = set(np.linspace(0, len(times)-1, min(96,len(times)), dtype=int))
    samples, sample_times = [], []
    for i, (frame, full_shape) in enumerate(frames(args.video, args.width)):
        if i in selected:
            samples.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY));sample_times.append(times[i])
    if i+1 != len(times):
        raise ValueError('Decoder/PTS counts disagree')
    model = fit(np.stack(samples), sample_times)
    model.save(args.output/'background.npz')
    all_candidates = []
    residual_metrics = []
    for i, (frame, _) in enumerate(frames(args.video, args.width)):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        expected, variance, valid = model.predict(times[i])
        all_candidates.append(candidates(gray, expected, variance, valid, i))
        if i in selected:
            residual_metrics.append(float(np.median(abs(gray.astype(float)-expected)[valid])))
    fps = float((len(times)-1)/(times[-1]-times[0]))
    try:
        track = choose_track(all_candidates, fps, samples[0].shape[1])
        rejection = None
    except RuntimeError as error:
        track = [];rejection = str(error)
    sx, sy = full_shape[1]/samples[0].shape[1], full_shape[0]/samples[0].shape[0]
    with (args.output/'trajectory.csv').open('w') as out:
        writer = csv.DictWriter(out, fieldnames=['frame','time_seconds','x_px','y_px','width_px','height_px','area_px','difference','brightness'])
        writer.writeheader()
        for p in track:
            writer.writerow(dict(frame=p.frame,time_seconds=times[p.frame],x_px=p.x*sx,y_px=p.y*sy,
                                 width_px=p.width*sx,height_px=p.height*sy,area_px=p.area*sx*sy,difference=p.difference,brightness=p.brightness))
    chosen = {p.frame:p for p in track[::max(1,len(track)//12)]}
    tiles = []
    for i, (frame, _) in enumerate(frames(args.video, args.width)):
        if i not in chosen:
            continue
        p = chosen[i];expected, variance, valid = model.predict(times[i])
        cv2.imwrite(str(args.output/f'expected-{i:05d}.jpg'),np.clip(expected,0,255).astype(np.uint8))
        cv2.circle(frame,(round(p.x),round(p.y)),max(3,round(max(p.width,p.height)/2)),(0,255,255),1,cv2.LINE_AA)
        cv2.putText(frame,f'{i}  {times[i]:.4f}s',(12,24),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,255,255),1)
        cv2.imwrite(str(args.output/f'detection-{i:05d}.jpg'),frame)
        tiles.append(cv2.resize(frame,(480,270)))
    if tiles:
        while len(tiles)%3:tiles.append(np.zeros_like(tiles[0]))
        cv2.imwrite(str(args.output/'contact-sheet.jpg'),np.vstack([np.hstack(tiles[i:i+3]) for i in range(0,len(tiles),3)]))
    report = dict(schema='tracking-background-baseline/v1',video=str(args.video),frames=len(times),fps=fps,
                  backgroundSamples=len(samples),medianBackgroundAbsoluteResidual=float(np.median(residual_metrics)),
                  candidateCount=sum(map(len,all_candidates)),trackPoints=len(track),rejection=rejection,
                  firstTrackFrame=track[0].frame if track else None,lastTrackFrame=track[-1].frame if track else None,
                  limitations=['Image tracklet only; physical model fit required','Audio/video absolute offset remains provisional',
                               'Linear illumination only; periodic and abrupt models remain M7'])
    (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))


if __name__ == '__main__':
    main()
