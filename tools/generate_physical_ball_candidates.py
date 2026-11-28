"""Generate signed-residual candidates inside a calibrated ball-flight volume."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np

from tools.detect_tabletop_ball import blobs
from tools.fit_physics_ball_trajectory import Projector
from tools.initialize_tabletop_ball_tracks import BallGeometry
from tools.temporal_background import LinearBackground


MAX_SPEED_MPS = 22.
MAX_FRAME_GAP = 3


def depth_bounds(rays, origin, lower, upper):
    """Intersect camera rays with the plausible flight box."""
    parallel = abs(rays) < 1e-9
    safe = np.where(parallel, 1., rays)
    a, b = (lower-origin)/safe, (upper-origin)/safe
    lo = np.maximum(.02, np.max(np.where(parallel, -np.inf, np.minimum(a,b)), axis=-1))
    hi = np.min(np.where(parallel, np.inf, np.maximum(a,b)), axis=-1)
    outside = np.any(parallel & ((origin<lower)|(origin>upper)), axis=-1)
    return lo, hi, (hi>=lo)&~outside


def supported_candidates(frames):
    """Keep candidates that participate in a short, plausible motion chain."""
    forward, backward = {}, {}
    for i, first in enumerate(frames):
        for j in range(i+1,min(len(frames),i+MAX_FRAME_GAP+1)):
            second = frames[j]
            dt = second['seconds']-first['seconds']
            for a_idx,a in enumerate(first['proposals']):
                for b_idx,b in enumerate(second['proposals']):
                    dx = b['x']-a['x']
                    dy = b['y']-a['y']
                    # A stationary residual cannot seed flight. The 3D
                    # separation bound allows either candidate's full depth range.
                    if np.hypot(dx,dy) < 1.25*(j-i):
                        continue
                    ua,ub = np.asarray(a['unitRay']),np.asarray(b['unitRay'])
                    alo,ahi = a['rangeM']
                    blo,bhi = b['rangeM']
                    radial_gap = max(0.,alo-bhi,blo-ahi)
                    lower_distance_sq = radial_gap**2 + alo*blo*np.sum((ua-ub)**2)
                    if lower_distance_sq > (MAX_SPEED_MPS*dt+.014)**2:
                        continue
                    forward.setdefault((i,a_idx), []).append(((j,b_idx),dx/(j-i),dy/(j-i)))
                    backward.setdefault((j,b_idx), []).append(((i,a_idx),dx/(j-i),dy/(j-i)))
    linked = [set() for _ in frames]
    for node, inbound in backward.items():
        for previous, vx, vy in inbound:
            for following, wx, wy in forward.get(node, []):
                # Permit a vertical reversal at impact and smooth horizontal
                # deceleration, while rejecting jumps between nearby specks.
                if vx*wx+vy*wy < -6 or abs(vx-wx)>9 or abs(vy-wy)>18:
                    continue
                for frame_index, candidate_index in (previous,node,following):
                    linked[frame_index].add(candidate_index)
    for frame, indices in zip(frames,linked):
        raw=frame.pop('proposals')
        frame['proposalCount']=len(raw)
        frame['candidates']=[b for i,b in enumerate(raw) if i in indices]


def export_one(shot, basic, root, output):
    name=shot['shot']
    source=root/name
    report=json.loads((source/'physics-fit-audio/physics-fit.json').read_text())
    config=json.loads(Path(report['configurationSource']).read_text())
    p=Projector(config['camera'],1)
    table=config['calibration']['table']
    diameter=config['calibration']['physics']['ballDiameterM']
    geometry=BallGeometry(p,table,diameter)
    w,h=config['camera']['referenceWidth'],config['camera']['referenceHeight']
    # Include the launcher approach and allow a little overhang and bounce height.
    lower=np.array([-.45,-table['width']/2-.15,diameter/2])
    upper=np.array([table['length']+.15,table['width']/2+.15,.85])
    y,x=np.mgrid[:h,:w]
    rays=geometry.rays(np.stack((x,y),axis=-1)).reshape(h,w,3)
    _,_,possible=depth_bounds(rays,p.position,lower,upper)
    yy,xx=np.where(possible)
    x0,x1,y0,y1=int(xx.min()),int(xx.max()+1),int(yy.min()),int(yy.max()+1)
    roi=np.s_[y0:y1,x0:x1]
    video,=source.glob('*.mp4')
    cap=cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_FRAMES,shot['frames'][0]['frame'])
    model=LinearBackground.load(source/'background-analysis/background.npz')
    frames=[]
    try:
        for frame in shot['frames']:
            ok,image=cap.read()
            if not ok:raise RuntimeError(f'{name}: frame {frame["frame"]} unavailable')
            gray=cv2.cvtColor(image[roi],cv2.COLOR_BGR2GRAY)
            expected,variance,valid=model.predict(frame['seconds'],(x0,y0,x1,y1))
            residual=gray.astype(np.float32)-expected
            sigma=np.sqrt(np.maximum(variance,4))
            allowed=valid & possible[roi]
            proposals=[]
            for polarity,mask in ((1,allowed & (gray>=70)),(-1,allowed & (expected>=125)&(gray>=70))):
                for b in blobs(polarity*residual,sigma,mask):
                    b['x']+=x0
                    b['y']+=y0
                    b['polarity']=polarity
                    proposals.append(b)
            ball_rays=geometry.rays([(b['x'],b['y']) for b in proposals]) if proposals else np.empty((0,3))
            lo,hi,plausible=depth_bounds(ball_rays,p.position,lower,upper)
            fused=[]
            focal=min(p.fx,p.fy)
            for b,ray,d0,d1,valid_center in zip(proposals,ball_rays,lo,hi,plausible):
                if not valid_center:continue
                minor=min(b['width'],b['height'])
                if not (.20*diameter*focal/d1 <= minor <= 1.7*diameter*focal/d0):
                    continue
                norm=np.linalg.norm(ray)
                b.update(rangeM=[float(norm*d0),float(norm*d1)],unitRay=(ray/norm).tolist())
                fused.append(b)
            frames.append(dict(frame=frame['frame'],seconds=frame['seconds'],proposals=fused))
    finally:
        cap.release()
    supported_candidates(frames)
    folder=output/name
    folder.mkdir()
    for f in frames:
        asset=f"{f['frame']}.jpg"
        (folder/asset).symlink_to((basic/name/asset).resolve())
    result={**shot,'frames':frames}
    (folder/'candidates.json').write_text(json.dumps(result))
    print(name, sum(f['proposalCount'] for f in frames),
          sum(len(f['candidates']) for f in frames),flush=True)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('basic',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    cv2.setNumThreads(1)
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    args.output.mkdir(parents=True,exist_ok=False)
    initial=json.loads((args.basic/'candidates.json').read_text())
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda shot:export_one(shot,args.basic,args.tracking,args.output),initial))
    (args.output/'candidates.json').write_text(json.dumps(results))
    template=Path(__file__).with_name('full_frame_ball_candidates.html').read_text()
    template=template.replace('Yellow outlines mark raw detections from the saved background model.',
        'Outlines mark candidates that pass position, size and speed checks. Yellow: brighter than predicted. Cyan: darker.')
    template=template.replace('stroke="#ffde57"', 'stroke="${b.polarity===-1?"#65e6ff":"#ffde57"}"')
    (args.output/'index.html').write_text(template.replace('__DATA__',json.dumps(results)))


if __name__=='__main__':
    main()
