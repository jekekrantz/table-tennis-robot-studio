#!/usr/bin/env python3
"""Paired per-frame onset diagnostics, not a physical trajectory refit."""
import argparse,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import cv2,numpy as np
from scipy.optimize import least_squares
from tools.area_light_ball_model import render_ray_bases,camera_geometry
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.render_background_diagnostics import gray,signed_color,tile,write_image

MODES={'position':[0,1],'depth':[0,1,2],'exposure':[0,1,3],'psf':[0,1,4],'radiance':[0,1,5,6],'geometry':[0,1,2,3,4],'psf-order':[0,1,4]}
STEPS=np.array([.02,.02,.002,.002,.01,.002,.1])

def predict(c,v,mode):
    dx,dy,depth_scale,exposure_scale,psf,gain,bias=v;p=c['patch'].copy();p['projected']=p['projected'].copy();p['projected'][:,3]*=depth_scale;p['projected'][:,2]/=depth_scale;p['exposureSeconds']=float(p['exposureSeconds'])*exposure_scale
    b=render_ray_bases(p,c['offset']+np.array([dx,dy]),c['camera'],c['q'][:2],*c['scan'],samples=64,psf=0 if mode=='psf-order' else psf,disk_hypotheses=[(1.52,.185)],light_samples=48,ambient_normals=True)
    q=c['q'];ball=100*(q[2]*b[...,3]+q[3]*b[...,0]+b[...,4:7]@q[4:7]);bg=p['backgroundY'];signal=gain*ball+bias*b[...,0]-bg*b[...,0]
    if mode=='psf-order':signal=cv2.GaussianBlur(signal,(0,0),float(psf),borderType=cv2.BORDER_CONSTANT)
    return bg+signal,b


def job(task):
    c,mode,output=task;folder=Path(output)/f"frame-{c['frame']:06d}"/mode;folder.mkdir(parents=True,exist_ok=True);initial=np.array([0.,0.,1.,1.,.65,1.,0.]);free=MODES[mode];low=np.array([-3,-3,.75,.5,.08,.65,-35.]);high=np.array([3,3,1.25,1.5,2.5,1.35,35.]);cache={};mask=c['mask'];obs=c['patch']['observedY'];start=time.perf_counter()
    def full(x):v=initial.copy();v[free]=x;return v
    def values(x):
        key=tuple(x)
        if key not in cache:
            pred,b=predict(c,full(x),mode);cache[key]=(pred,b,(pred-obs)[mask])
            if len(cache)>20:cache.pop(next(iter(cache)))
        return cache[key]
    def fun(x):return values(x)[2]
    def jac(x):
        columns=[]
        for i,j in enumerate(free):
            a=x.copy();b=x.copy();a[i]=min(high[j],x[i]+STEPS[j]);b[i]=max(low[j],x[i]-STEPS[j]);columns.append((fun(a)-fun(b))/(a[i]-b[i]))
        return np.column_stack(columns)
    fit=least_squares(fun,initial[free],jac=jac,bounds=(low[free],high[free]),loss='soft_l1',f_scale=.5,max_nfev=25,ftol=2e-6,xtol=2e-5,gtol=1e-4)
    pred,basis,_=values(fit.x);res=obs-pred;sad=float(abs(res[mask]).sum());baseline=c['baseline'];r0=obs-baseline
    np.savez_compressed(folder/'patches.npz',observedY=obs,backgroundY=c['patch']['backgroundY'],foregroundY=obs-c['patch']['backgroundY'],predictionY=pred,residualY=res,initialPredictionY=baseline,initialResidualY=r0,coverage=basis[...,0],mask=mask)
    panels=[(gray(obs),'Observed'),(gray(baseline),'Alternating-fit baseline'),(gray(pred),mode+' fit'),(signed_color(np.where(mask,r0,0)),'Baseline residual'),(signed_color(np.where(mask,res,0)),'Diagnostic residual'),(gray(basis[...,0]*255),'Exposure coverage')];write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=420,height=280) for x in panels[i:i+3]]) for i in [0,3]]))
    out={'frame':c['frame'],'mode':mode,'baselineRatio':c['baselineSAD']/c['noise'],'ratio':sad/c['noise'],'sumAbsY':sad,'noiseSumAbsY':c['noise'],'parameters':full(fit.x).tolist(),'activeBounds':fit.active_mask.tolist(),'nfev':fit.nfev,'success':bool(fit.success),'seconds':time.perf_counter()-start};(folder/'metrics.json').write_text(json.dumps(out,indent=2)+'\n');return out


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--study',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=24);p.add_argument('--frames',nargs='+',type=int,default=[782,783,784,785,786,787,788,789,790,802,812,822,832,838,846,852]);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    d=json.loads((a.run/'results.json').read_text());s=json.loads((a.study/'results.json').read_text());r=json.loads((Path(s['reference'])/'results.json').read_text());m=json.loads((Path(r['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in m['entries']};stage=d['stages'][-1];rows={r['frame']:r for r in stage['records']};cases=[]
    for f in a.frames:
        e=entries[d['dataset'],f];source=json.loads(Path(e['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text())
        with np.load(a.run/stage['name']/f'frame-{f:06d}'/'patches.npz') as z:mask=z['mask'].copy();baseline=z['predictionY'].copy()
        row=rows[f];cases.append({'frame':f,'patch':load_patch(e['path']),'offset':np.array(row['offsetPx']),'camera':camera_geometry(Projector(config['camera'],1)),'scan':SCANS[r['model'].split('-')[0]],'q':np.array(stage['parameters']),'mask':mask,'baseline':baseline,'baselineSAD':row['sumAbsY'],'noise':row['noiseSumAbsY']})
    records=[]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for i,result in enumerate(pool.map(job,[(c,mode,str(a.output)) for mode in MODES for c in cases])):
            records.append(result)
            if (i+1)%16==0:
                (a.output/'progress.json').write_text(json.dumps(records,indent=2)+'\n');print('Diagnostics',i+1,'/',len(cases)*len(MODES),flush=True)
    out={'records':records,'parameterOrder':['deltaXpx','deltaYpx','depthScale','exposureScale','psfSigmaPx','radianceGain','radianceBiasY'],'sourceRun':str(a.run.resolve()),'sourceStudy':str(a.study.resolve()),'notes':['All are per-frame diagnostic fits, not held-out accuracy or a physically consistent trajectory refit.','Depth varies distance along viewing ray, retaining40mm ball; exposure/PSF changes are hypotheses, not corrected metadata.','Shared lighting and cached background/masks fixed. No corrections promoted to source reference.','PSF-order filters the occlusion/ball contrast before adding the background; observed background is a proxy for latent sharp background.']};(a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print('Complete',len(records),flush=True)
if __name__=='__main__':main()
