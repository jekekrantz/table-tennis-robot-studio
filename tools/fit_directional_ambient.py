#!/usr/bin/env python3
"""Measured diffuse disk plus nonnegative first-order ambient irradiance.

E_ambient(n)=A+v dot n, A >= ||v||. Broad ceiling/wall/table imbalance;
not a reconstruction of individual walls or the fixture's dome geometry.
"""
import argparse,json,time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import numpy as np
from scipy.optimize import minimize
from tools.area_light_ball_model import render_ray_bases,camera_geometry
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def evaluate(case,q,model="directional"):
    x,y,disk,ambient,vx,vy,vz=q
    basis,gx,gy=render_ray_bases(case['patch'],case['offset'],case['camera'],[x,y],*case['scan'],samples=64,
        disk_hypotheses=[(1.52,.185)],light_samples=48,light_xy_gradients=True,ambient_normals=True,image_shape_matrix=case.get("shapeMatrix"))
    p=case['patch'];pred=p['backgroundY']*(1-basis[...,0])+100*(disk*basis[...,3]+ambient*basis[...,0]+basis[...,4:7]@np.array([vx,vy,vz]))
    if model=='uniform':
        pred=p['backgroundY']*(1-basis[...,0])+100*(disk*basis[...,3]+ambient*basis[...,0]+vx*basis[...,1])
    mask=case['mask'];jac=np.column_stack([100*disk*gx[...,3][mask],100*disk*gy[...,3][mask],100*basis[...,3][mask],100*basis[...,0][mask],100*basis[...,4:7][mask]])
    if model=="uniform":jac[:,4]=100*basis[...,1][mask];jac[:,5:7]=0
    return pred,basis,jac


def positivity(q):return q[3]-np.linalg.norm(q[4:7])
def positivity_jac(q):
    j=np.zeros(7);j[3]=1;n=np.linalg.norm(q[4:7]);j[4:7]=-q[4:7]/n if n>0 else 0;return j


_WORKER_CASES=None
def init_workers(cases):
    global _WORKER_CASES
    _WORKER_CASES=cases

def objective_part(task):
    index,q,model=task;c=_WORKER_CASES[index];pred,_,jac=evaluate(c,q,model);r=(pred-c['patch']['observedY'])[c['mask']];h=np.sqrt(r*r+.5**2)
    return float(h.sum()),jac.T@(r/h),len(r),float(abs(r).sum())

def fit(cases,initial,workers=1,model='directional',xy_bounds=None):
    cache={};history=[];start=time.perf_counter();free=np.arange(5 if model=='uniform' else 7)
    pool=ProcessPoolExecutor(max_workers=min(workers,len(cases)),initializer=init_workers,initargs=(cases,)) if workers>1 else None
    if pool is None:init_workers(cases)
    def objective(values):
        q=initial.copy();q[free]=values;key=tuple(q)
        if key not in cache:
            tasks=[(i,q,model) for i in range(len(cases))]
            parts=list(pool.map(objective_part,tasks)) if pool else list(map(objective_part,tasks));count=sum(x[2] for x in parts)
            cache[key]=(sum(x[0] for x in parts)/count,sum((x[1] for x in parts))/count)
            history.append({'seconds':time.perf_counter()-start,'parameters':q.tolist(),'sumAbsY':sum(x[3] for x in parts)})
            if len(cache)>3:cache.pop(next(iter(cache)))
            if len(history)%10==0:print(model,'evaluation',len(history),'SAD',history[-1]['sumAbsY'],flush=True)
        cost,jac=cache[key];return cost,jac[free]
    bounds=[(initial[0]-2,initial[0]+2),(initial[1]-2,initial[1]+2),(0,2.55),(0,2.55),(-2.55,2.55),(-2.55,2.55),(-2.55,2.55)]
    if xy_bounds is not None:bounds[:2]=xy_bounds
    if model=='uniform':bounds[4]=(0,2.55)
    constraints=[] if model=='uniform' else [{'type':'ineq','fun':positivity,'jac':positivity_jac}]
    try:
        result=minimize(objective,initial[free],jac=True,method='SLSQP',bounds=bounds[:len(free)],constraints=constraints,options={'maxiter':100,'ftol':1e-9})
    finally:
        if pool:pool.shutdown()
    q=initial.copy();q[free]=result.x;result.x=q
    return result,history,time.perf_counter()-start


def main():
    p=argparse.ArgumentParser();p.add_argument('--study',type=Path,required=True);p.add_argument('--baseline',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--dataset',default='fast4ms');p.add_argument('--frames',nargs='+',type=int,default=[785]);p.add_argument('--shot-split',action='store_true');p.add_argument('--workers',type=int,default=1);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    study=json.loads((a.study/'results.json').read_text());reference=Path(study['reference']);ref=json.loads((reference/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};rows={(r['dataset'],r['frame']):r for r in study['refinedDiskRecords']};baseline=json.loads((a.baseline/'results.json').read_text());v=baseline['fitted'];cases=[]
    if a.shot_split:a.frames=sorted(f for ds,f in rows if ds==a.dataset)
    for f in a.frames:
        entry=entries[a.dataset,f];source=json.loads(Path(entry['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text());patch=load_patch(entry['path'])
        with np.load(reference/a.dataset/f'frame-{f:06d}'/'patches.npz') as z:mask=z['comparisonMask'].copy()
        cases.append({'split':rows[a.dataset,f]['split'],'frame':f,'patch':patch,'mask':mask,'offset':rows[a.dataset,f]['offsetPx'],'noise':rows[a.dataset,f]['noiseSumAbsY'],'camera':camera_geometry(Projector(config['camera'],1)),'scan':SCANS[ref['model'].split('-')[0]]})
    # Start uniform ambient without a camera-facing light; fit real world axes.
    initial=np.array([v['lampXM'],v['lampYM'],v['diskStrengthY']/100,v['ambientY']/100,0,0,0]);print('Directional ambient fit',a.frames,flush=True)
    train=[c for c in cases if c['split']=='train'] if a.shot_split else cases
    joint_baseline=None;baseline_history=None
    if a.shot_split:
        seed=initial.copy();seed[4]=v['frontFillY']/100
        joint_baseline,baseline_history,_=fit(train,seed,a.workers,'uniform')
        initial=joint_baseline.x.copy();initial[4:]=0
    result,history,seconds=fit(train,initial,a.workers);records=[]
    from tools.fit_continuous_ball_light import render
    for c in cases:
        pred,basis,_=evaluate(c,result.x);before,_=render(c,np.array([v[k] for k in ['lampXM','lampYM','heightAboveTableM','radiusM','ambientY','diskStrengthY','frontFillY']]))
        if joint_baseline is not None:before,_,_=evaluate(c,joint_baseline.x,'uniform')
        p=c['patch'];obs=p['observedY'];mask=c['mask'];r=obs-pred;r0=obs-before;folder=a.output/f"frame-{c['frame']:06d}";folder.mkdir()
        np.savez_compressed(folder/'patches.npz',observedY=obs,backgroundY=p['backgroundY'],observedMinusBackgroundY=obs-p['backgroundY'],predictionBeforeY=before,predictionAfterY=pred,residualBeforeY=r0,residualAfterY=r,mask=mask,basisAfter=basis)
        panels=[(gray(obs),'Observed'),(gray(before),'Uniform ambient + camera fill'),(gray(pred),'Directional ambient + measured disk'),(signed_color(np.where(mask,r0,0)),'Residual before'),(signed_color(np.where(mask,r,0)),'Residual after'),(gray(basis[...,0]*255),'Exposure coverage')]
        write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=420,height=280) for x in panels[i:i+3]]) for i in [0,3]]))
        for name,img in [('observed',gray(obs)),('prediction-after',gray(pred)),('observed-minus-background',signed_color(obs-p['backgroundY'])),('residual-before',signed_color(np.where(mask,r0,0))),('residual-after',signed_color(np.where(mask,r,0)))]:write_image(folder/(name+'.png'),img)
        records.append({'split':c['split'],'frame':c['frame'],'beforeRatio':float(abs(r0[mask]).sum()/c['noise']),'afterRatio':float(abs(r[mask]).sum()/c['noise']),'beforeSumAbsY':float(abs(r0[mask]).sum()),'afterSumAbsY':float(abs(r[mask]).sum()),'noiseSumAbsY':c['noise']})
    q=result.x;report={'fitFrames':[c['frame'] for c in train],'baselineJointParameters':joint_baseline.x.tolist() if joint_baseline is not None else None,'baselineJointSuccess':bool(joint_baseline.success) if joint_baseline is not None else None,'baselineHistory':baseline_history,'workers':a.workers,'dataset':a.dataset,'frames':a.frames,'parameterOrder':['lampXM','lampYM','diskStrengthDiv100','ambientMeanDiv100','ambientXDiv100','ambientYDiv100','ambientZDiv100'],'parameters':q.tolist(),'ambientMeanY':100*q[3],'ambientDirectionalVectorY':(100*q[4:7]).tolist(),'ambientUpY':float(100*(q[3]+q[6])),'ambientDownY':float(100*(q[3]-q[6])),'minAmbientAnyNormalY':float(100*positivity(q)),'success':bool(result.success),'message':result.message,'seconds':seconds,'history':history,'records':records,'baseline':str(a.baseline.resolve()),'sourceStudy':str(a.study.resolve()),'fixedLamp':{'heightAboveTableM':1.52,'radiusM':.185},'notes':['Broad first-order irradiance in table/world coordinates; guaranteed nonnegative over all sphere normals.','No camera-facing fill in candidate; source3D and corrected2D reference remain unchanged.','Single-frame appearance fitting only, not independent validation of room lighting.']}
    (a.output/'results.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({k:report[k] for k in ['success','seconds','records','ambientUpY','ambientDownY','ambientDirectionalVectorY']}),flush=True)
if __name__=='__main__':main()
