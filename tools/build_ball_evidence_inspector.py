"""Export the photometric stages of full-frame ball detection."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np

from tools.fit_physics_ball_trajectory import Projector
from tools.generate_physical_ball_candidates import depth_bounds
from tools.initialize_tabletop_ball_tracks import BallGeometry
from tools.score_ball_proposal_images import group_shot, score
from tools.temporal_background import LinearBackground

BALL_GRAY_LEVELS = (65., 95., 125., 155., 185., 215., 245.)
APPEARANCE_WEIGHTS = (.04, .10, .17, .22, .23, .17, .07)
SMOOTH_SIGMA_PX = 2.5


def evidence_maps(gray, expected, variance, valid):
    noise = np.sqrt(np.maximum(variance, 4))
    z = (gray.astype(np.float32)-expected)/noise
    # Marginalize the alternative over plausible lit and shaded ball pixels.
    # Background-only stays a separate hypothesis with the same noise model.
    loss = lambda x: 2*4**2*(np.sqrt(1+(x/4)**2)-1)
    null_loss = loss(z)
    evidence = np.full_like(z, -np.inf)
    ambiguity = np.zeros_like(z)
    for brightness, weight in zip(BALL_GRAY_LEVELS, APPEARANCE_WEIGHTS):
        contrast = np.clip(.65*(brightness-expected)/noise, -12., 12.)
        improvement = .5*(null_loss-loss(z-contrast))
        evidence = np.logaddexp(evidence, np.log(weight)+improvement)
        ambiguity = np.maximum(ambiguity, np.exp(-.5*(contrast/1.5)**2))
    distinguishable = 1-ambiguity
    # A match to a plausible ball brightness weakens negative evidence.
    # A visible bright or dark contrast can still support the ball.
    evidence = np.where(evidence<0, evidence*distinguishable, evidence)
    evidence = np.where(valid, np.clip(evidence,-12,12),0).astype(np.float32)
    weights=cv2.GaussianBlur(valid.astype(np.float32),(0,0),SMOOTH_SIGMA_PX)
    smooth=cv2.GaussianBlur(evidence,(0,0),SMOOTH_SIGMA_PX)/np.maximum(weights,.15)
    return z, distinguishable, evidence, smooth


def signed_image(a, scale, valid):
    value=np.clip(a/scale,-1,1)
    colors=np.dstack((255*np.maximum(-value,0),60*np.abs(value),255*np.maximum(value,0)))
    colors[~valid]=20
    return colors.astype(np.uint8)


def seeds_from_map(smooth, valid):
    peaks=valid & (smooth>=.6) & (smooth>=cv2.dilate(smooth,np.ones((9,9),np.uint8)))
    y,x=np.where(peaks)
    order=np.argsort(smooth[y,x])[::-1][:12]
    return [(int(x[i]),int(y[i])) for i in order]


def run(shot, tracking, output):
    name=shot['shot']
    folder=output/name
    folder.mkdir()
    source=tracking/name
    f=json.loads((source/'physics-fit-audio/physics-fit.json').read_text())
    cfg=json.loads(Path(f['configurationSource']).read_text())
    projector=Projector(cfg['camera'],1)
    focal=np.sqrt(projector.fx*projector.fy)
    table=cfg['calibration']['table']
    diameter=cfg['calibration']['physics']['ballDiameterM']
    geometry=BallGeometry(projector,table,diameter)
    h,w=cfg['camera']['referenceHeight'],cfg['camera']['referenceWidth']
    y,x=np.mgrid[:h,:w]
    rays=geometry.rays(np.stack((x,y),axis=-1)).reshape(h,w,3)
    lower=np.array([-.45,-table['width']/2-.15,diameter/2])
    upper=np.array([table['length']+.15,table['width']/2+.15,.85])
    lo,hi,possible=depth_bounds(rays,projector.position,lower,upper)
    ray_length=np.linalg.norm(rays,axis=-1)
    model=LinearBackground.load(source/'background-analysis/background.npz')
    cap=cv2.VideoCapture(str(next(source.glob('*.mp4'))))
    cap.set(cv2.CAP_PROP_POS_FRAMES,shot['frames'][0]['frame'])
    try:
        for frame in shot['frames']:
            i=frame['frame']
            ok,observed=cap.read()
            if not ok:raise RuntimeError(f'{name}: frame {i}')
            gray=cv2.cvtColor(observed,cv2.COLOR_BGR2GRAY)
            bg,var,valid=model.predict(frame['seconds'])
            z,contrast,evidence,smooth=evidence_maps(gray,bg,var,valid)
            # Generate new candidates from smoothed evidence and retain the
            # previous motion-linked seeds for comparison/rescue on stripes.
            old=[p for p in frame['candidates'] if 'alternativeTo' not in p]
            proposals=[{**p,'seedSource':'previous motion proposals'} for p in old]
            for cx,cy in seeds_from_map(smooth,possible & valid):
                if any(np.hypot(cx-p['x'],cy-p['y'])<6 for p in proposals):
                    continue
                near,far=lo[cy,cx],hi[cy,cx]
                nominal=float(np.clip(diameter*focal/(.5*(near+far)),4,45))
                proposal=dict(x=cx,y=cy,width=nominal,height=nominal,
                              rangeM=[near*ray_length[cy,cx],far*ray_length[cy,cx]],
                              polarity=1 if z[cy,cx]>=0 else -1)
                candidate=score(proposal,gray,bg,var,valid,focal,shaded=True)
                if candidate['score']>=100:
                    proposals.append({**proposal,**candidate,'seedSource':'smoothed evidence'})
            kept=[]
            for p in proposals:
                cx,cy=int(round(p['x'])),int(round(p['y']))
                if not (0<=cx<w and 0<=cy<h and possible[cy,cx] and valid[cy,cx]):
                    continue
                radius=max(2,round(p['diameter']/3))
                patch=smooth[max(0,cy-radius):cy+radius+1,max(0,cx-radius):cx+radius+1]
                local=float(np.max(patch))
                if local>=.6:
                    p['localEvidence']=local
                    kept.append(p)
            frame['candidates']=kept
            images={'observed':observed,'background':np.clip(bg,0,255).astype(np.uint8),
                    'noise':np.clip(noise_image(var),0,255).astype(np.uint8),
                    'normalized':signed_image(z,8,valid),
                    'contrast':np.where(valid,contrast*255,0).astype(np.uint8),
                    'evidence':signed_image(evidence,12,valid),
                    'smoothed':signed_image(smooth,6,valid)}
            for key,image in images.items():
                # A 720p source supplies the zoomable observed detail. Maps
                # are stored at half scale for responsive multi-panel review.
                if key!='observed':image=cv2.resize(image,(640,360),interpolation=cv2.INTER_AREA)
                if not cv2.imwrite(str(folder/f'{i}-{key}.jpg'),image,[cv2.IMWRITE_JPEG_QUALITY,83]):
                    raise OSError(f'{name}: {i}-{key}')
    finally:
        cap.release()
    group_shot(shot['frames'])
    (folder/'frames.json').write_text(json.dumps(shot))
    print(name,sum(len(f['candidates']) for f in shot['frames']),flush=True)
    return shot


def noise_image(variance):
    return 255*np.sqrt(np.maximum(variance,4))/12


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    cv2.setNumThreads(1)
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    args.output.mkdir(parents=True,exist_ok=False)
    shots=json.loads((args.source/'candidates.json').read_text())
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda shot:run(shot,args.tracking,args.output),shots))
    (args.output/'candidates.json').write_text(json.dumps(results))
    template=Path(__file__).with_name('ball_evidence_inspector.html').read_text()
    palette=cv2.applyColorMap(np.arange(256,dtype=np.uint8),cv2.COLORMAP_TURBO).reshape(-1,3)
    colors=[f'#{r:02x}{g:02x}{b:02x}' for b,g,r in palette]
    (args.output/'index.html').write_text(template.replace('__DATA__',json.dumps(results)).replace('__PALETTE__',json.dumps(colors)))
    print(f'{len(results)} shots, {sum(len(s["frames"]) for s in results)} frames',flush=True)


if __name__=='__main__':
    main()
