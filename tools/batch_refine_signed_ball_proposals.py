"""Fit a joint bright/dark swept-ball silhouette throughout all shot windows."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np

from tools.refine_signed_ball_silhouette import refine
from tools.temporal_background import LinearBackground


def top(frame):
    visible=[p for p in frame['candidates'] if 'alternativeTo' not in p]
    positive=[p for p in visible if p['polarity']>0]
    return max(positive or visible,key=lambda p:p['score'],default=None)


def position(p):
    return np.array([p['x'],p['y']])


def swept_overlap(a, b):
    """Fraction of the smaller swept disk covered by the other proposal."""
    def extent(p):
        return p['diameter']/2 + p['blur']/2

    if np.hypot(a['x']-b['x'], a['y']-b['y']) >= extent(a)+extent(b):
        return 0.
    x0 = int(np.floor(min(p['x']-extent(p) for p in (a,b))))
    x1 = int(np.ceil(max(p['x']+extent(p) for p in (a,b))))
    y0 = int(np.floor(min(p['y']-extent(p) for p in (a,b))))
    y1 = int(np.ceil(max(p['y']+extent(p) for p in (a,b))))
    y,x = np.mgrid[y0:y1+1,x0:x1+1]

    def footprint(p):
        dx,dy = x-p['x'],y-p['y']
        c,s = np.cos(p['angle']),np.sin(p['angle'])
        along,across = c*dx+s*dy,-s*dx+c*dy
        return np.hypot(np.maximum(abs(along)-p['blur']/2,0),across) <= p['diameter']/2

    left,right = footprint(a),footprint(b)
    return np.count_nonzero(left & right)/max(1,min(left.sum(),right.sum()))


def group_converged_proposals(candidates):
    """Keep one final proposal when separate seeds converge to the same ball."""
    eligible = [p for p in candidates if 'alternativeTo' not in p]
    leaders = []
    for p in sorted(eligible, key=lambda b: b['score'], reverse=True):
        for leader in leaders:
            dx, dy = p['x']-leader['x'], p['y']-leader['y']
            close = np.hypot(dx, dy) <= max(2., .45*min(p['diameter'],leader['diameter']))
            similar_size = min(p['diameter'],leader['diameter']) >= .6*max(p['diameter'],leader['diameter'])
            both_refined = all(b.get('seedSource','').startswith('joint signed silhouette') for b in (p,leader))
            if both_refined and ((close and similar_size) or swept_overlap(p,leader) >= .65):
                p['alternativeTo'] = 'converged duplicate'
                break
        else:
            leaders.append(p)


def run(task):
    shot,source,tracking,output=task
    cv2.setNumThreads(1)
    name=shot['shot']
    root=tracking/name
    folder=output/name
    folder.mkdir()
    model=LinearBackground.load(root/'background-analysis/background.npz')
    fit=json.loads((root/'physics-fit-audio/physics-fit.json').read_text())
    cfg=json.loads(Path(fit['configurationSource']).read_text())
    focal=np.sqrt(cfg['camera']['fx']*cfg['camera']['fy'])
    diameter=cfg['calibration']['physics']['ballDiameterM']
    exposure=cfg['capture']['exposureTimeSec']
    cap=cv2.VideoCapture(str(next(root.glob('*.mp4'))))
    frames=shot['frames']
    cap.set(cv2.CAP_PROP_POS_FRAMES,frames[0]['frame'])
    anchors=[top(f) for f in frames]
    try:
        for i,frame in enumerate(frames):
            ok,bgr=cap.read()
            if not ok:raise RuntimeError(f'{name}: missing source frame {frame["frame"]}')
            prefix=str(frame['frame'])
            for asset in (source/name).glob(prefix+'-*.jpg'):
                (folder/asset.name).symlink_to(asset.resolve())
            primary=anchors[i]
            before=anchors[i-1] if i else None
            after=anchors[i+1] if i+1<len(frames) else None
            interpolated=None
            if before and after:
                dt=frames[i+1]['seconds']-frames[i-1]['seconds']
                step=position(after)-position(before)
                if 3<=np.linalg.norm(step)<=65:
                    motion=step*exposure/dt
                    fraction=(frame['seconds']-frames[i-1]['seconds'])/dt
                    interpolated=position(before)+fraction*step
            if not primary and interpolated is None:
                continue
            candidates=[p for p in frame['candidates'] if 'alternativeTo' not in p]
            if not candidates:candidates=[None]
            bg,var,valid=model.predict(frame['seconds'])
            gray=cv2.cvtColor(bgr,cv2.COLOR_BGR2GRAY)
            accepted=[]
            for old in candidates:
                anchor=old or before
                near,far=anchor['rangeM']
                # Range is a broad calibration cue. Include a small tolerance
                # for distortion and imperfect radius/blur separation.
                lo=max(4.,.85*diameter*focal/far)
                hi=min(50.,1.18*diameter*focal/near)
                if hi<=lo:continue
                seed=position(old) if old else interpolated
                if interpolated is not None and np.linalg.norm(seed-interpolated)<22:
                    trial_motion=motion
                else:
                    trial_motion=np.array([np.cos(anchor['angle']),np.sin(anchor['angle'])])*anchor['blur']
                paired_seed=None
                if old:
                    opposite=[p for p in frame['candidates']
                              if p.get('polarity') == -old['polarity']
                              and 3 <= np.linalg.norm(position(p)-seed) <= 1.3*old['diameter']]
                    if opposite:
                        partner=max(opposite,key=lambda p:p['score'])
                        midpoint=(seed+position(partner))/2
                        size=max(old['diameter'],np.linalg.norm(seed-position(partner))+min(old['diameter'],partner['diameter'])/2)
                        paired_seed=(*midpoint,size)
                new=refine(gray,bg,var,valid,seed,(lo,hi),trial_motion,baseline=old,fast=True,paired_seed=paired_seed)
                if new is None or new['score']<100:
                    continue
                if old and new['fitCost'] >= new['baselineCost']-max(10,.015*new['baselineCost']):
                    continue
                if old:
                    old['alternativeTo']='joint fit'
                else:
                    new['seedSource']='joint signed silhouette · motion bridge'
                new['rangeM']=anchor['rangeM']
                new['polarity']=anchor['polarity']
                accepted.append(new)
            frame['candidates'].extend(accepted)
            group_converged_proposals(frame['candidates'])
    finally:
        cap.release()
    (folder/'frames.json').write_text(json.dumps(shot))
    print(name,sum(p['seedSource'].startswith('joint signed silhouette') for f in frames for p in f['candidates']),flush=True)
    return shot


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    args.output.mkdir(parents=True,exist_ok=False)
    data=json.loads((args.source/'candidates.json').read_text())
    with concurrent.futures.ProcessPoolExecutor(max_workers=6) as pool:
        data=list(pool.map(run,[(s,args.source,args.tracking,args.output) for s in data]))
    (args.output/'candidates.json').write_text(json.dumps(data))
    source_page=(args.source/'index.html').read_text()
    start=source_page.index('const data=')+len('const data=')
    end=source_page.index(', palette=',start)
    page=source_page[:start]+json.dumps(data)+source_page[end:]
    page=page.replace('const c=palette[Math.round(255*Math.min(1,b.score/8000))];',
        'const c=b.seedSource.startsWith("joint signed silhouette")?"#57efff":palette[Math.round(255*Math.min(1,b.score/8000))];')
    page=page.replace('Final outlines are colored by swept-ball evidence score.',
        'Cyan outlines mark accepted joint bright/dark fits. Show overlapping alternatives to compare the previous proposals.')
    page=page.replace('const newSeeds=final.filter(p=>p.seedSource==="smoothed evidence").length;',
        'const newSeeds=final.filter(p=>p.seedSource.startsWith("joint signed silhouette")).length;')
    page=page.replace('from smoothed evidence','joint fits')
    (args.output/'index.html').write_text(page)


if __name__=='__main__':
    main()
