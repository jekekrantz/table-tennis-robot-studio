"""Reject dark-only ball proposals that conflict with a white stripe brightness reference."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np

from tools.fit_physics_ball_trajectory import Projector
from tools.batch_refine_signed_ball_proposals import group_converged_proposals
from tools.temporal_background import LinearBackground


def stripe_pixels(camera, table, shape):
    length,width=table['length'],table['width']
    spots=[]
    # Stay between the inner and outer edges, away from the net seam.
    for y in (-width/2+.010,width/2-.010):
        for x in np.linspace(.04,length-.04,400):
            if abs(x-length/2)>.10:
                spots.append((x,y))
    for x in (.010,length-.010):
        spots.extend((x,y) for y in np.linspace(-width/2+.04,width/2-.04,200))
    pixels=[]
    for x,y in spots:
        p=camera.project(dict(x=x,y=y,z=0))
        if p:
            u,v=round(p[0]),round(p[1])
            if 1<=u<shape[1]-1 and 1<=v<shape[0]-1:
                pixels.append((u,v))
    if not pixels:
        return np.empty(0,int),np.empty(0,int)
    return np.unique(np.array(pixels),axis=0).T


def illumination(predicted, measured):
    predicted=predicted.astype(float)
    measured=measured.astype(float)
    if len(predicted)<40:
        return None
    gain,offset=1.,float(np.median(measured-predicted))
    if np.ptp(np.quantile(predicted,[.1,.9]))>=14:
        matrix=np.column_stack([predicted,np.ones_like(predicted)])
        for _ in range(5):
            residual=measured-(gain*predicted+offset)
            sigma=max(2.,1.4826*np.median(np.abs(residual-np.median(residual))))
            weights=np.sqrt(np.minimum(1.,1.5*sigma/np.maximum(abs(residual),1e-5)))
            gain=float(np.clip(np.linalg.lstsq(matrix*weights[:,None],measured*weights,rcond=None)[0][0],.75,1.25))
            offset=float(np.median(measured-gain*predicted))
    return gain,offset


def shadow_test(proposal, gray, bg, variance, valid, gain, offset, stripe):
    x,y=proposal['x'],proposal['y']
    radius=proposal['diameter']/2
    blur=proposal['blur']
    extent=int(np.ceil(radius+blur/2+2))
    x0,y0=max(0,round(x)-extent),max(0,round(y)-extent)
    x1,y1=min(gray.shape[1],round(x)+extent+1),min(gray.shape[0],round(y)+extent+1)
    area=np.s_[y0:y1,x0:x1]
    yy,xx=np.mgrid[y0:y1,x0:x1]
    c,s=np.cos(proposal['angle']),np.sin(proposal['angle'])
    u=(xx-x)*c+(yy-y)*s
    v=(yy-y)*c-(xx-x)*s
    core=(np.hypot(np.maximum(abs(u)-blur*.25,0),v)<=max(2.,radius*.72)) & valid[area]
    if np.count_nonzero(core)<12:
        return None
    expected=np.clip(gain*bg[area][core]+offset,0,255)
    observed=gray[area][core].astype(float)
    noise=np.sqrt(np.maximum(4,variance[area][core]*gain**2))
    z=(observed-expected)/noise
    # Diffuse ball brightness will generally differ from a flat white line.
    # Only reject where even a conservative dark-ball level is brighter.
    average=float(np.clip(gain*.82*stripe+offset,0,255))
    dark_limit=float(np.clip(gain*.65*stripe+offset,0,255))
    should_brighten=(dark_limit-expected)>=np.maximum(9.,3*noise)
    dark_only=(z < -2.5)&should_brighten
    measurable_bright=z>2.5
    reject=(np.mean(should_brighten)>=.65 and np.mean(dark_only)>=.12
            and np.mean(measurable_bright)<=.06
            and np.median(z)<-.7 and np.median(observed)<dark_limit)
    return dict(rejected=bool(reject),expectedBallGray=average,lowerBallGray=dark_limit,
                backgroundGray=float(np.median(expected)),observedGray=float(np.median(observed)),
                medianNormalizedResidual=float(np.median(z)),darkFraction=float(np.mean(dark_only)),brightFraction=float(np.mean(measurable_bright)))


def filter_shot(shot, src, tracking, output):
    name=shot['shot']
    d=tracking/name
    folder=output/name
    folder.mkdir()
    for jpg in (src/name).glob('*.jpg'):
        (folder/jpg.name).symlink_to(jpg.resolve())
    model=LinearBackground.load(d/'background-analysis/background.npz')
    fit=json.loads((d/'physics-fit-audio/physics-fit.json').read_text())
    cfg=json.loads(Path(fit['configurationSource']).read_text())
    u,v=stripe_pixels(Projector(cfg['camera'],1),cfg['calibration']['table'],model.intercept.shape)
    if len(u):
        reference=model.intercept[v,u]
        # Misprojected samples can land on the dark rim. Use the brighter
        # line population and ignore saturated pixels for the transform fit.
        good=(reference>=np.quantile(reference,.55))&(reference<250)
        u,v=u[good],v[good]
    cap=cv2.VideoCapture(str(next(d.glob('*.mp4'))))
    cap.set(cv2.CAP_PROP_POS_FRAMES,shot['frames'][0]['frame'])
    try:
        for f in shot['frames']:
            ok,image=cap.read()
            if not ok:raise RuntimeError(f'{name}: missing frame {f["frame"]}')
            if len(u)<40 or not f['candidates']:
                continue
            gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
            bg,var,valid=model.predict(f['seconds'])
            eligible=valid[v,u]&(gray[v,u]>4)&(gray[v,u]<251)
            pair=illumination(bg[v[eligible],u[eligible]],gray[v[eligible],u[eligible]])
            if pair is None:
                continue
            gain,offset=pair
            stripe=float(np.median(bg[v[eligible],u[eligible]]))
            f['stripeCalibration']=dict(gain=gain,offset=offset,referenceGray=stripe)
            for p in f['candidates']:
                if p.get('alternativeTo') == 'converged duplicate':
                    p.pop('alternativeTo')
                if 'alternativeTo' in p:continue
                test=shadow_test(p,gray,bg,var,valid,gain,offset,stripe)
                if test:
                    p['shadowCheck']=test
                    if test['rejected']:
                        p['alternativeTo']='likely shadow'
                        p['rejectedShadow']=True
            group_converged_proposals(f['candidates'])
    finally:
        cap.release()
    (folder/'frames.json').write_text(json.dumps(shot))
    return shot


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    cv2.setNumThreads(1)
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    data=json.loads((args.source/'candidates.json').read_text())
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        data=list(pool.map(lambda s:filter_shot(s,args.source,args.tracking,args.output),data))
    (args.output/'candidates.json').write_text(json.dumps(data))
    page=(args.source/'index.html').read_text()
    start=page.index('const data=')+len('const data=')
    end=page.index(', palette=',start)
    page=page[:start]+json.dumps(data)+page[end:]
    page=page.replace('<label><input id="alternatives" type="checkbox"> Overlapping alternatives</label>',
        '<label><input id="alternatives" type="checkbox"> Overlapping alternatives</label>\n<label><input id="shadows" type="checkbox"> Rejected shadows</label>')
    page=page.replace('$("alternatives").checked||!("alternativeTo" in b)',
        'b.rejectedShadow ? $("shadows").checked : $("alternatives").checked||!("alternativeTo" in b)')
    page=page.replace('const c=b.seedSource.startsWith', 'const c=b.rejectedShadow?"#ff82c7":b.seedSource.startsWith')
    page=page.replace('$("outlines").onchange=$("alternatives").onchange=marks;',
                      '$("outlines").onchange=$("alternatives").onchange=$("shadows").onchange=marks;')
    page=page.replace('Show overlapping alternatives to compare the previous proposals.',
        'Toggle Rejected shadows to show dark-only proposals in pink.')
    page=page.replace('if(follow)followProposal();','''const rejected=f.candidates.filter(b=>b.rejectedShadow).length;
 if(rejected)$("status").textContent+=` · ${rejected} rejected as shadow`;
 if(follow)followProposal();''')
    (args.output/'index.html').write_text(page)
    rejected=[(s['shot'],f['frame']) for s in data for f in s['frames'] for p in f['candidates'] if p.get('rejectedShadow')]
    print(len(rejected),len(set(s for s,_ in rejected)),rejected[:15],flush=True)


if __name__=='__main__':
    main()
