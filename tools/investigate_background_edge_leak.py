#!/usr/bin/env python3
"""Small, background-selected frozen-cache occlusion experiment; no physical refit.

Select independently of observed residuals; fit shared clip parameters on train
frames only. Texture and occupancy variants are diagnostic, not physical models.
"""
import argparse
import html
import json
import os
import time
from pathlib import Path

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter, shift, binary_erosion
from scipy.optimize import least_squares

from tools.evaluate_cached_gamma_compositing import compose
from tools.render_background_diagnostics import gray, signed_color, tile, write_image

MODES = {
    'encoded': ([1., 0.], [.65, -35], [1.35, 35]),
    'gamma': ([1., 0., 1.], [.65, -35, .5], [1.35, 35, 3.]),
    'occupancy': ([1., 0., 1.], [.65, -35, .5], [1.35, 35, 2.]),
    'texture': ([1., 0., 0.], [.65, -35, -1.], [1.35, 35, 1.]),
    'gamma-texture': ([1., 0., 1., 0.], [.65, -35, .5, -1.], [1.35, 35, 3., 1.]),
    'background-shift': ([1., 0., 0., 0.], [.65, -35, -1., -1.], [1.35, 35, 1., 1.]),
    'signal-blur': ([1., 0., .4], [.65, -35, .03], [1.35, 35, 1.5]),
}
for _mode in ['gamma','occupancy','texture','gamma-texture','background-shift','signal-blur']:
    MODES[_mode+'-locked']=MODES[_mode]
MODES['texture-blur-locked']=([1.,0.,.5,2.],[.65,-35,0.,.35],[1.35,35,1.,6.])


def prepare(row, run, margin):
    folder = run/'final'/row['dataset']/f"frame-{row['frame']:06d}"
    with np.load(folder/'patches.npz') as z:
        b=z['backgroundY'].astype(float); a=z['coverage'].astype(float)
        pred=z['predictionY'].astype(float); obs=z['observedY'].astype(float)
    n=a.size; raw=(run/margin['path']).read_bytes()
    dist=np.frombuffer(raw, '<f4', n, n*8).reshape(a.shape)
    valid=np.frombuffer(raw, 'u1', n, n*12).reshape(a.shape).astype(bool)
    mask=(dist<=2+1e-6)&valid
    gy,gx=np.gradient(b); grad=np.hypot(gx,gy)
    edge=(grad>=10)&(a>.1)&(a<.95)&binary_erosion(valid, iterations=2)
    ball=np.divide(pred-(1-a)*b,a,out=b.copy(),where=a>1e-8)
    return dict(dataset=row['dataset'],frame=row['frame'],split=row['split'],
                sourceValid=row['sourceValid'],background=b,coverage=a,
                base=pred,observed=obs,ball=ball,mask=mask,edge=edge,
                texture=b-gaussian_filter(b,2.),
                noise=margin['scores']['2']['noiseSumAbsY'],
                selectionScore=float(np.sum(grad[edge])),edgePixels=int(edge.sum()))


def predict(c, mode, x):
    mode=mode.removesuffix('-locked')
    b=c['background']; a=c['coverage']; ball=x[0]*c['ball']+x[1]
    if mode in ('gamma','gamma-texture'):
        pred=compose(c,[x[2],x[0],x[1]],'power')
    else:
        if mode=='occupancy': a=1-np.maximum(1-a,0)**x[2]
        if mode=='background-shift':
            # Only background visible through ball changes. Annulus remains fixed.
            moved=shift(b,[x[3],x[2]],order=1,mode='nearest',prefilter=False)
            b=b+a*(moved-b)
        pred=(1-a)*b+a*ball
    if mode in ('texture','gamma-texture'):
        k=x[-1]; pred=pred-k*a*(1-a)*c['texture']
    if mode=='texture-blur':
        pred-=x[2]*a*(1-a)*(b-gaussian_filter(b,x[3]))
    if mode=='signal-blur' and x[2]>.01:
        pred=b+gaussian_filter(pred-b,x[2],mode='constant')
    return pred


def fit(cases,mode):
    x,lo,hi=map(np.array,MODES[mode])
    free=list(range(2,len(x))) if mode.endswith('-locked') else list(range(len(x)))
    def expand(v):
        result=x.copy();result[free]=v;return result
    # Keep all 2px KPI pixels; emphasize texture locations to make diagnostic
    # parameters sensitive to the reported edge leak rather than mean intensity.
    def residual(v):
        return np.concatenate([((predict(c,mode,expand(v))-c['observed'])*np.sqrt(1+3*c['edge']))[c['mask']] for c in cases])
    def jac(v):
        cols=[]
        for i in range(len(v)):
            j=free[i];h=.01 if j==1 else .002
            l=v.copy();r=v.copy();l[i]=max(lo[j],v[i]-h);r[i]=min(hi[j],v[i]+h)
            cols.append((residual(r)-residual(l))/(r[i]-l[i]))
        return np.column_stack(cols)
    result=least_squares(residual,x[free],jac=jac,bounds=(lo[free],hi[free]),loss='soft_l1',f_scale=3,
                         max_nfev=45,ftol=1e-6,xtol=1e-6,gtol=1e-5)
    return dict(parameters=expand(result.x).tolist(),success=bool(result.success),
                nfev=result.nfev,activeBounds=result.active_mask.tolist())


def score(c,p):
    r=c['observed']-p; e=c['edge']; m=c['mask']
    # Adjacent-pixel gradient residual, only where both endpoints are selected.
    values=[]
    for axis in [0,1]:
        pair=np.take(e,range(e.shape[axis]-1),axis=axis)&np.take(e,range(1,e.shape[axis]),axis=axis)
        values.extend(abs(np.diff(r,axis=axis))[pair])
    return dict(sumAbsY=float(abs(r[m]).sum()),edgeSumAbsY=float(abs(r[e]).sum()),
                edgePixels=int(e.sum()),edgeGradientSumAbsY=float(np.sum(values)),
                edgeGradientPairs=len(values),pixels=int(m.sum()))


def select(cases,count):
    selected=[]
    for ds in sorted({c['dataset'] for c in cases}):
        for split in ['train','test']:
            candidates=sorted([c for c in cases if c['dataset']==ds and c['split']==split and c['sourceValid'] and c['edgePixels']>=15],key=lambda c:-c['selectionScore'])
            chosen=[]
            for c in candidates:
                if all(abs(c['frame']-p['frame'])>=3 for p in chosen):chosen.append(c)
                if len(chosen)==count:break
            selected.extend(chosen)
    anchor=next(c for c in cases if c['dataset']=='fast4ms' and c['frame']==801)
    if not any(c['dataset']==anchor['dataset'] and c['frame']==801 for c in selected):selected.append(anchor)
    return selected


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--run',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--per-split',type=int,default=4);args=parser.parse_args()
    start=time.perf_counter();args.output.mkdir(parents=True,exist_ok=False)
    run=json.loads((args.run/'results.json').read_text());margins=json.loads((args.run/'residual-margin-data.json').read_text());mr={(r['dataset'],r['frame']):r for r in margins['frames']}
    candidates=[prepare(r,args.run,mr[r['dataset'],r['frame']]) for r in run['frames']]
    cases=select(candidates,args.per_split);del candidates
    profiles={}
    for ds in sorted({c['dataset'] for c in cases}):
        train=[c for c in cases if c['dataset']==ds and c['split']=='train']
        profiles[ds]={}
        for mode in MODES:
            profiles[ds][mode]=fit(train,mode)
        print(ds,profiles[ds],flush=True)
    records=[]
    for c in cases:
        folder=args.output/c['dataset']/f"frame-{c['frame']:06d}";folder.mkdir(parents=True)
        variants={'baseline':c['base'],**{mode:predict(c,mode,profiles[c['dataset']][mode]['parameters']) for mode in MODES}}
        scores={m:score(c,p) for m,p in variants.items()}
        record={k:c[k] for k in ['dataset','frame','split','selectionScore','edgePixels','noise']};record['scores']=scores
        arrays=dict(observedY=c['observed'],backgroundY=c['background'],coverage=c['coverage'],edgeMask=c['edge'],mask=c['mask'])
        for mode,pred in variants.items():
            arrays[mode+'PredictionY']=pred;arrays[mode+'ResidualY']=c['observed']-pred
            write_image(folder/(mode+'.png'),gray(pred));write_image(folder/(mode+'-residual.png'),signed_color(c['observed']-pred,30))
        # Highest-contrast supported horizontal edge, chosen from background only.
        pair=c['edge'][:,:-1]&c['edge'][:,1:];g=np.diff(c['background'],axis=1)
        col=int(np.argmax((abs(g)*pair).sum(axis=0)));rows=pair[:,col]
        record['edgeProfile']={'column':col,'rows':np.flatnonzero(rows).tolist(),'backgroundSignedContrastY':float(g[rows,col].mean()) if rows.any() else None,
                              **{m+'SignedContrastY':float(np.diff(p,axis=1)[rows,col].mean()) if rows.any() else None for m,p in {'observed':c['observed'],**variants}.items()}}
        np.savez_compressed(folder/'patches.npz',**arrays)
        # Ball-local crop keeps the selected strong edges and entire ball.
        yy,xx=np.nonzero(c['coverage']>.005);bounds=[max(0,xx.min()-5),max(0,yy.min()-5),min(c['coverage'].shape[1],xx.max()+6),min(c['coverage'].shape[0],yy.max()+6)]
        x0,y0,x1,y1=bounds; panels=[(gray(c['background']),'Background'),(gray(c['observed']),'Observed')]+[(gray(variants[m]),m) for m in variants]
        while len(panels)%5:panels.append((np.full_like(gray(c['background']),255),''))
        image=np.vstack([np.hstack([tile(im[y0:y1,x0:x1],title,320,240) for im,title in panels[i:i+5]]) for i in range(0,len(panels),5)])
        write_image(folder/'comparison.jpg',image);record['directory']=str(folder.relative_to(args.output));records.append(record)
    aggregates={}
    for split in ['train','test','diagnostic','guard']:
        rows=[r for r in records if r['split']==split]
        if not rows:continue
        aggregates[split]={}
        for mode in records[0]['scores']:
            sad=sum(r['scores'][mode]['sumAbsY'] for r in rows);noise=sum(r['noise'] for r in rows)
            edge=sum(r['scores'][mode]['edgeSumAbsY'] for r in rows);npix=sum(r['edgePixels'] for r in rows)
            grad=sum(r['scores'][mode]['edgeGradientSumAbsY'] for r in rows);pairs=sum(r['scores'][mode]['edgeGradientPairs'] for r in rows)
            aggregates[split][mode]=dict(frames=len(rows),ratioToNoise=sad/noise,edgeMAEY=edge/npix,edgeGradientMAEY=grad/pairs)
    out=dict(profiles=profiles,summary=aggregates,records=records,seconds=time.perf_counter()-start,
             selection='Top background gradient sum in 0.1<coverage<0.95, |gradient B|>=10Y/pixel, >=15 edge pixels. Up to4 separated frames per clip/split, minimum3-frame separation. Plus user frame801. Selection never uses observed residual.',
             notes=['Frozen geometry/light/background; only shared clip parameters fit to selected train frames; test frames do not fit parameters. Existing per-frame geometry/light references were already image-fitted.',
                    'All methods fit gain/bias with 4x squared edge weighting and robust loss; evaluate unweighted fixed2px SAD and high-contrast pixel/gradient MAE.',
                    'Occupancy power and texture subtraction are diagnostics, not validated physics. Gamma uses mean radiance Y, not per-sample linear RGB. Background shift applies only inside the footprint; signal blur adds extra PSF to the existing model.',
                    'No corrections promoted. Local contrast includes coverage/shading gradients and is not a direct opacity measurement.'])
    (args.output/'results.json').write_text(json.dumps(out,indent=2)+'\n')
    data=json.dumps(out).replace('</','<\\/')
    page='''<!doctype html><meta charset="utf-8"><title>Background edge leakage investigation</title><style>body{font:15px system-ui;margin:18px;background:#eee}img{max-width:100%}pre{white-space:pre-wrap}button,select{padding:8px} .patches{display:flex;gap:12px}.patches img{width:32%;object-fit:contain;image-rendering:pixelated}</style><h1>High-contrast background / ball investigation</h1><p>Background-selected samples; shared coefficients fit on train frames only. Comparison images show ball-local crops. Residual: observed − prediction, red positive / blue negative, ±30Y.</p><button id="prev">Previous</button><select id="frame"></select><button id="next">Next</button><select id="model"></select><p id="status"></p><img id="comparison"><div class="patches"><img id="observed"><img id="prediction"><img id="residual"></div><pre id="metrics"></pre><details><summary>Summary, parameters and limitations</summary><pre id="summary"></pre></details><script>const d=DATA;const f=document.querySelector('#frame'),m=document.querySelector('#model');d.records.forEach((r,i)=>f.add(new Option(`${r.dataset} / ${r.frame} / ${r.split}`,i)));Object.keys(d.records[0].scores).forEach(k=>m.add(new Option(k,k)));function show(){const r=d.records[+f.value],p=r.directory+'/';document.querySelector('#comparison').src=p+'comparison.jpg';document.querySelector('#observed').src=p+'observed.png';document.querySelector('#prediction').src=p+m.value+'.png';document.querySelector('#residual').src=p+m.value+'-residual.png';document.querySelector('#status').textContent=`${+f.value+1}/${d.records.length} | ${r.dataset} ${r.frame} ${r.split}`;document.querySelector('#metrics').textContent=JSON.stringify({scores:r.scores[m.value],baseline:r.scores.baseline,edgeProfile:r.edgeProfile},null,2);location.hash=r.dataset+'/'+r.frame}function move(n){f.value=Math.max(0,Math.min(d.records.length-1,+f.value+n));show()}document.querySelector('#prev').onclick=()=>move(-1);document.querySelector('#next').onclick=()=>move(1);f.onchange=m.onchange=show;document.onkeydown=e=>{if(e.target.tagName==='SELECT')return;if(e.key==='ArrowRight')move(1);if(e.key==='ArrowLeft')move(-1)};document.querySelector('#summary').textContent=JSON.stringify({summary:d.summary,profiles:d.profiles,selection:d.selection,notes:d.notes},null,2);const i=d.records.findIndex(r=>r.dataset+'/'+r.frame===location.hash.slice(1));f.value=i<0?0:i;show();</script>'''
    for c in cases:
        write_image(args.output/c['dataset']/f"frame-{c['frame']:06d}"/'observed.png',gray(c['observed']))
    (args.output/'index.html').write_text(page.replace('DATA',data));print(json.dumps(aggregates),flush=True)


if __name__=='__main__':
    os.nice(10);os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:8]));cv2.setNumThreads(1);main()
