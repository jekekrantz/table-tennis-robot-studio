"""Detect a moving bright ball near impact from signed tabletop residuals."""
import argparse
import csv
import json
from pathlib import Path

import cv2
import numpy as np

from tools.temporal_background import LinearBackground


def blobs(residual, sigma, valid):
    whitened = residual / sigma
    seeds = valid & (residual >= 8) & (whitened >= 4)
    mask = valid & (residual >= 5) & (whitened >= 2.5)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    results = []
    for label in range(1, count):
        x, y, w, h, area = map(int, stats[label])
        if not (6 <= area <= 1100 and 2 <= w <= 75 and 2 <= h <= 50):
            continue
        inside = labels[y:y+h, x:x+w] == label
        if np.count_nonzero(seeds[y:y+h, x:x+w] & inside) < 3:
            continue
        if area < .14*w*h or max(w/h, h/w) > 8:
            continue
        signal = residual[y:y+h, x:x+w]
        weights = np.where(inside, signal, 0)
        cy, cx = np.indices(weights.shape)
        strength = float(np.percentile(whitened[y:y+h, x:x+w][inside], 80))
        results.append(dict(x=x+float((weights*cx).sum()/weights.sum()),
                            y=y+float((weights*cy).sum()/weights.sum()),
                            width=w, height=h, area=area, strength=strength))
    return sorted(results, key=lambda b: b['strength'], reverse=True)[:20]


def link(frames, bounce_index):
    """Join moving components across up to two missed frames in either direction."""
    best_track, best_score = [], -np.inf
    for sign in (-1, 1):
        active = []
        for i, components in enumerate(frames):
            active = [node for node in active if i-node[0][-1][0] <= 3]
            additions = []
            for b in components:
                weight = 1. + min(b['strength'], 20)/20
                track, score = [(i, b)], weight
                for path, old_score in active:
                    j, a = path[-1]
                    gap = i-j
                    dx, dy = (b['x']-a['x'])/gap, (b['y']-a['y'])/gap
                    if not (2 <= sign*dx <= 38 and abs(dy) <= 23):
                        continue
                    penalty = .5*(gap-1) + .25*abs(np.log(b['area']/a['area']))
                    if len(path) >= 2:
                        k, earlier = path[-2]
                        previous_dx = (a['x']-earlier['x'])/(j-k)
                        penalty += .14*abs(dx-previous_dx)
                    candidate = old_score + weight - penalty
                    if candidate > score:
                        track, score = path+[(i,b)], candidate
                additions.append((track, score))
                if (len(track)>=5 and abs(track[-1][1]['x']-track[0][1]['x'])>=25
                        and min(abs(k-bounce_index) for k,_ in track)<=6
                        and score > best_score):
                    best_track, best_score = track, score
            active.extend(additions)
    return dict(best_track)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('residual_viewer', type=Path)
    parser.add_argument('tracking', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    args.output.mkdir(parents=True,exist_ok=False)
    data = json.loads((args.residual_viewer/'data.json').read_text())
    summary = []
    for shot in data:
        name=shot['shot']
        residual_dir=args.residual_viewer/name
        (args.output/name).symlink_to(residual_dir.resolve(),target_is_directory=True)
        frame_data=shot['frames']
        x,y,w,h=shot['crop']
        model=LinearBackground.load(args.tracking/name/'background-analysis/background.npz')
        raw=np.stack([cv2.imread(str(residual_dir/f"{f['frame']}-signed.png"),cv2.IMREAD_UNCHANGED) for f in frame_data])
        valid=raw != 65535
        signed=raw.astype(np.float32)-255
        # The ball moves through the crop. The temporal median removes
        # persistent residuals from table texture and local illumination.
        pedestal=np.median(np.where(valid,signed,0),axis=0)
        options=[]
        for i,f in enumerate(frame_data):
            _, variance, _=model.predict(f['seconds'],(x,y,x+w,y+h))
            sigma=np.sqrt(np.maximum(variance,4))
            options.append(blobs(signed[i]-pedestal,sigma,valid[i]))
        bounce_index=min(range(len(frame_data)),key=lambda i:abs(frame_data[i]['seconds']-shot['imageBounceSeconds']))
        tracking=link(options,bounce_index)
        source=args.tracking/name
        old=source/'trajectory-launch-gated.csv' if name=='shot-08' else source/'background-analysis/trajectory.csv'
        with old.open() as handle:
            reference={int(r['frame']):(float(r['x_px']),float(r['y_px'])) for r in csv.DictReader(handle)}
        errors=[]
        for i,f in enumerate(frame_data):
            b=tracking.get(i)
            f['detection']=b
            if b and f['frame'] in reference:
                u,v=reference[f['frame']]
                errors.append(float(np.hypot(x+b['x']-u,y+b['y']-v)))
        summary.append(dict(shot=name,detected=len(tracking),nearBounce=any(abs(i-bounce_index)<=2 for i in tracking),
                            overlaps=len(errors),errorsPx=errors))
    template=Path(__file__).with_name('bounce_residual_viewer.html').read_text()
    (args.output/'index.html').write_text(template.replace('__DATA__',json.dumps(data)))
    (args.output/'data.json').write_text(json.dumps(data))
    (args.output/'detection-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    errors=[x for row in summary for x in row['errorsPx']]
    print(len(summary),sum(row['nearBounce'] for row in summary),sum(row['detected'] for row in summary),
          len(errors),np.quantile(errors,[.5,.9,.95]).tolist() if errors else None)


if __name__=='__main__':
    main()
