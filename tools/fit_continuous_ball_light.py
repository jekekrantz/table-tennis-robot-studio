#!/usr/bin/env python3
"""Continuous horizontal diffuse disk light fit; one or many fixed-center frames.

One shared (x,y,height,radius,ambient,disk,front-fill) vector per shot.
Geometry/timing/background/masks/2D offsets remain fixed. Numerical derivatives
use explicit physical steps to avoid float32 finite-difference cancellation.
"""
import argparse,json,time
from pathlib import Path
import numpy as np
from scipy.optimize import least_squares
from tools.area_light_ball_model import render_ray_bases,camera_geometry,compose
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.render_background_diagnostics import gray,signed_color,tile,write_image

NAMES=['lampXM','lampYM','heightAboveTableM','radiusM','ambientY','diskStrengthY','frontFillY']
STEPS=np.array([.001,.001,.001,.001,.01,.01,.01])

def render(case,parameters,light_samples=48):
    x,y,h,r,ambient,disk,front=parameters
    basis=render_ray_bases(case['patch'],case['offset'],case['camera'],[x,y],*case['scan'],samples=64,
        disk_hypotheses=[(h,r)],light_samples=light_samples)
    pred=compose(case['patch']['backgroundY'],basis[...,[0,3,1]],[ambient,disk,front],'encoded')
    return pred,basis

def fit(cases,initial,low,high,max_nfev=80,light_samples=48):
    history=[];started=time.perf_counter();cache={}
    def residual(v):
        key=tuple(v)
        if key not in cache:
            cache[key]=np.concatenate([(render(c,v,light_samples)[0]-c['patch']['observedY'])[c['mask']] for c in cases])
            if len(cache)>20:cache.pop(next(iter(cache)))
            history.append({'seconds':time.perf_counter()-started,'parameters':v.tolist(),'sumAbsY':float(abs(cache[key]).sum())})
        return cache[key]
    def jac(v):
        columns=[]
        for j,step in enumerate(STEPS):
            a=v.copy();b=v.copy();a[j]=min(high[j],v[j]+step);b[j]=max(low[j],v[j]-step)
            columns.append((residual(a)-residual(b))/(a[j]-b[j]))
        return np.column_stack(columns)
    result=least_squares(residual,initial,jac=jac,bounds=(low,high),x_scale=[1,1,1,.4,100,100,100],
        loss='soft_l1',f_scale=.5,max_nfev=max_nfev,ftol=1e-7,xtol=1e-6,gtol=1e-4)
    return result,history,time.perf_counter()-started

def fit_measured(cases,initial,low,high,max_nfev=80,light_samples=48):
    """Analytic image Jacobian for free x/y/ambient/disk/front, fixed h/r."""
    free=np.array([0,1,4,5,6]);history=[];cache={};started=time.perf_counter()
    def evaluate(q):
        key=tuple(q)
        if key not in cache:
            v=initial.copy();v[free]=q;residuals=[];jacobians=[]
            for c in cases:
                basis,gx,gy=render_ray_bases(c['patch'],c['offset'],c['camera'],v[:2],*c['scan'],samples=64,
                    disk_hypotheses=[(v[2],v[3])],light_samples=light_samples,light_xy_gradients=True)
                b=basis[...,[0,3,1]].astype(float);pred=compose(c['patch']['backgroundY'],b,v[4:],'encoded');mask=c['mask']
                residuals.append((pred-c['patch']['observedY'])[mask]);jacobians.append(np.column_stack([gx[...,3][mask]*v[5],gy[...,3][mask]*v[5],b[mask]]))
            cache[key]=(np.concatenate(residuals),np.vstack(jacobians))
            if len(cache)>3:cache.pop(next(iter(cache)))
            history.append({'seconds':time.perf_counter()-started,'parameters':v.tolist(),'sumAbsY':float(abs(cache[key][0]).sum())})
        return cache[key]
    result=least_squares(lambda q:evaluate(q)[0],initial[free],jac=lambda q:evaluate(q)[1],bounds=(low[free],high[free]),x_scale=[1,1,100,100,100],loss='soft_l1',f_scale=.5,max_nfev=max_nfev,ftol=1e-7,xtol=1e-6,gtol=1e-4)
    result.free_indices=free;result.free_jac=result.jac.copy();v=initial.copy();v[free]=result.x;result.x=v
    full_jac=np.zeros((result.jac.shape[0],7));full_jac[:,free]=result.jac;result.jac=full_jac
    active=np.zeros(7,dtype=int);active[free]=result.active_mask;result.active_mask=active
    return result,history,time.perf_counter()-started

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--study',type=Path,required=True);p.add_argument('--dataset',default='fast4ms');p.add_argument('--frames',type=int,nargs='+',default=[785]);p.add_argument('--output',type=Path,required=True);p.add_argument('--max-nfev',type=int,default=80);p.add_argument('--lamp-height-floor-m',type=float);p.add_argument('--table-height-floor-m',type=float,default=.76);p.add_argument('--lamp-diameter-m',type=float);a=p.parse_args()
    if (a.lamp_height_floor_m is None)!=(a.lamp_diameter_m is None):p.error('Provide both measured lamp height and diameter')
    if a.lamp_diameter_m is not None and (a.lamp_diameter_m<=0 or a.lamp_height_floor_m<=a.table_height_floor_m):p.error('Invalid measured lamp dimensions')
    a.output.mkdir(parents=True,exist_ok=False);study=json.loads((a.study/'results.json').read_text());reference=Path(study['reference']);ref=json.loads((reference/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text())
    entries={(e['dataset'],e['frame']):e for e in models['entries']};rows={(r['dataset'],r['frame']):r for r in study['refinedDiskRecords']};cases=[]
    for frame in a.frames:
        e=entries[a.dataset,frame];row=rows[a.dataset,frame];source=json.loads(Path(e['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text())
        patch=load_patch(e['path'])
        with np.load(reference/a.dataset/f'frame-{frame:06d}'/'patches.npz') as z:mask=z['comparisonMask'].copy()
        cases.append({'frame':frame,'patch':patch,'mask':mask,'offset':row['offsetPx'],'noise':row['noiseSumAbsY'],
            'camera':camera_geometry(Projector(config['camera'],1)),'scan':SCANS[ref['model'].split('-')[0]]})
    light=study['refinedDiskProfiles'][a.dataset];initial=np.array([*study['lampXYHypothesisM'],1.25,.40,*light]);low=np.array([initial[0]-2,initial[1]-2,.35,.03,0,0,0]);high=np.array([initial[0]+2,initial[1]+2,4,1.2,255,255,255])
    measured=a.lamp_diameter_m is not None
    if measured:initial[2]=a.lamp_height_floor_m-a.table_height_floor_m;initial[3]=a.lamp_diameter_m/2
    print('Fitting',a.dataset,a.frames,'initial',initial.tolist(),flush=True)
    result,history,seconds=(fit_measured if measured else fit)(cases,initial,low,high,a.max_nfev)
    records=[]
    for c in cases:
        before,_=render(c,initial);after,basis=render(c,result.x);check,_=render(c,result.x,96);obs=c['patch']['observedY'];mask=c['mask'];noise=c['noise'];r0=obs-before;r1=obs-after
        folder=a.output/f"frame-{c['frame']:06d}";folder.mkdir();np.savez_compressed(folder/'patches.npz',observedY=obs,backgroundY=c['patch']['backgroundY'],observedMinusBackgroundY=obs-c['patch']['backgroundY'],predictionBeforeY=before,predictionAfterY=after,residualBeforeY=r0,residualAfterY=r1,mask=mask,basisAfter=basis,prediction96SamplesY=check)
        for name,image in [('observed',gray(obs)),('background',gray(c['patch']['backgroundY'])),('observed-minus-background',signed_color(obs-c['patch']['backgroundY'])),('prediction-before',gray(before)),('prediction-after',gray(after)),('residual-before',signed_color(np.where(mask,r0,0))),('residual-after',signed_color(np.where(mask,r1,0))),('coverage',gray(basis[...,0]*255))]:
            write_image(folder/(name+'.png'),image)
        panels=[(gray(obs),'Observed'),(gray(before),'Fixed lamp geometry'),(gray(after),'Continuous lamp fit'),(signed_color(np.where(mask,r0,0)),'Residual before'),(signed_color(np.where(mask,r1,0)),'Residual after'),(gray(basis[...,0]*255),'Exposure occlusion')]
        image=np.vstack([np.hstack([tile(*q,width=420,height=280) for q in panels[i:i+3]]) for i in [0,3]]);write_image(folder/'comparison.jpg',image)
        records.append({'frame':c['frame'],'beforeSumAbsY':float(abs(r0[mask]).sum()),'afterSumAbsY':float(abs(r1[mask]).sum()),'noiseSumAbsY':noise,'beforeRatio':float(abs(r0[mask]).sum()/noise),'afterRatio':float(abs(r1[mask]).sum()/noise),'quadrature96Ratio':float(abs((obs-check)[mask]).sum()/noise),'quadratureDifferenceMAEY':float(abs((after-check)[mask]).mean()),'fixedOffsetPx':c['offset']})
    # Scaling exposes geometric/light tradeoffs without mixing metres and Y units.
    free=getattr(result,'free_indices',np.arange(7))
    _,sv,vectors=np.linalg.svd(result.jac[:,free]*np.array([1,1,1,.4,100,100,100])[free],full_matrices=False)
    report={'conditioningParameterOrder':[NAMES[j] for j in free],'derivatives':'analytic light XY and coefficients' if measured else 'central finite differences','fixedParameters':['heightAboveTableM','radiusM'] if measured else [],'measuredLampHeightFloorM':a.lamp_height_floor_m,'tableHeightFloorM':a.table_height_floor_m,'measuredLampDiameterM':a.lamp_diameter_m,'dataset':a.dataset,'frames':a.frames,'initial':dict(zip(NAMES,initial)),'fitted':dict(zip(NAMES,result.x)),'bounds':dict(zip(NAMES,zip(low.tolist(),high.tolist()))),'activeBounds':result.active_mask.tolist(),'success':bool(result.success),'message':result.message,'nfev':result.nfev,'seconds':seconds,'scaledJacobianSingularValues':sv.tolist(),'scaledJacobianRightSingularVectors':vectors.tolist(),'records':records,'history':history,'sourceStudy':str(a.study.resolve()),'notes':['Horizontal downward diffuse disk; no tilt/specular parameters.','Ambient, disk strength and camera-facing diffuse fill are shared by all selected frames.','Fixed per-frame2D centers, background, masks, timing and ball radius.','Single-frame lamp distance/size/intensity are weakly identifiable; fitted geometry is not a fixture measurement.','Output luma compositing retained from baseline; no calibrated radiometric intensity claim.']}
    (a.output/'results.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({k:report[k] for k in ['fitted','activeBounds','seconds','records','scaledJacobianSingularValues']}),flush=True)
if __name__=='__main__':main()
