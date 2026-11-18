#!/usr/bin/env python3
"""Block-coordinate shared illumination and bounded per-frame direct alignment.

Measured horizontal disk + directional ambient; Lambert material stays fixed.
Lighting fits development frames only. All frames fit their own2D centers:
lighting-evaluation frames are NOT independently held-out position tests.
"""
import argparse,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import cv2,numpy as np
from scipy.optimize import least_squares
from tools.fit_directional_ambient import fit as fit_light
from tools.area_light_ball_model import render_ray_bases,camera_geometry
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.local_background_inpainting import protected_masks
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def render(case,q,offset):
    b=render_ray_bases(case['patch'],offset,case['camera'],q[:2],*case['scan'],samples=64,disk_hypotheses=[(1.52,.185)],light_samples=48,ambient_normals=True)
    pred=case['patch']['backgroundY']*(1-b[...,0])+100*(q[2]*b[...,3]+q[3]*b[...,0]+b[...,4:7]@q[4:7])
    return pred,b


def costs(residual,mask):
    r=residual[mask];return {'sumAbsY':float(abs(r).sum()),'robustSumY':float(np.sqrt(r*r+.5**2).sum()),'pixels':int(mask.sum())}


def pyramid(values,mask,factor):
    if factor==1:return values,mask
    size=(max(1,values.shape[1]//2),max(1,values.shape[0]//2))
    return cv2.resize(values,size,interpolation=cv2.INTER_AREA),cv2.resize(mask.astype(float),size,interpolation=cv2.INTER_AREA)>1-1e-10


def safe_footprint(basis,case):
    # Retain fixed inpainting/masks; do not let the modeled ball touch annulus
    # pixels used for current-frame background correction, or escape valid ROI.
    footprint,_=protected_masks(basis[...,0]>.005,margin_px=2)
    p=case['patch']
    return bool(not np.any(footprint&p['annulus']) and not np.any(footprint&p['valid']&~p['searchMask']))


def acceptable(before,after,safe):
    return bool(safe and after['sumAbsY']<=before['sumAbsY']+1e-7 and after['robustSumY']<=before['robustSumY']+1e-7)


def align_job(task):
    c,q,output=task;folder=Path(output)/f"frame-{c['frame']:06d}";folder.mkdir(parents=True,exist_ok=True)
    patch=c['patch'];obs=patch['observedY'];mask=c['mask'];initial=np.array(c['offset']);anchor=np.array(c['anchor']);offset=initial.copy();lower=anchor-3;upper=anchor+3;stages=[]
    pred0,b0=render(c,q,offset);cost0=costs(pred0-obs,mask);cache={}
    def values(v):
        key=tuple(v)
        if key not in cache:
            cache[key]=render(c,q,v)
            if len(cache)>12:cache.pop(next(iter(cache)))
        return cache[key]
    for factor,label in [(.5,'half'),(1.,'full')]:
        start=offset.copy();before,basis=values(start);target,small_mask=pyramid(obs,mask,factor)
        def residual(v):return (pyramid(values(v)[0],mask,factor)[0]-target)[small_mask]
        def jac(v):
            cols=[]
            for j in range(2):
                a=v.copy();b=v.copy();a[j]+= .02;b[j]-= .02
                cols.append((residual(a)-residual(b))/.04)
            return np.column_stack(cols)
        fit=least_squares(residual,start,jac=jac,bounds=(lower,upper),loss='soft_l1',f_scale=.5,max_nfev=25,ftol=1e-7,xtol=1e-5,gtol=1e-4)
        candidate,cb=values(fit.x);before_cost=costs(before-obs,mask);after_cost=costs(candidate-obs,mask);safe=safe_footprint(cb,c);accept=acceptable(before_cost,after_cost,safe)
        if accept:offset=fit.x.copy()
        after,ab=values(offset);small_before,_=pyramid(before,mask,factor);small_after,_=pyramid(after,mask,factor)
        meta={'level':label,'factor':factor,'resolution':[target.shape[1],target.shape[0]],'startOffsetPx':start.tolist(),'proposedOffsetPx':fit.x.tolist(),'offsetPx':offset.tolist(),'accepted':accept,'safeFootprint':safe,'nfev':fit.nfev,'beforeFull':before_cost,'candidateFull':after_cost,'beforeLevel':costs(small_before-target,small_mask),'afterLevel':costs(small_after-target,small_mask)}
        stage=folder/label;stage.mkdir();np.savez_compressed(stage/'patches.npz',observedY=target,predictionBeforeY=small_before,predictionAfterY=small_after,residualBeforeY=target-small_before,residualAfterY=target-small_after,mask=small_mask)
        panels=[(gray(target),'Observed '+label),(gray(small_before),'Before alignment'),(gray(small_after),'After alignment'),(signed_color(np.where(small_mask,target-small_before,0)),'Residual before'),(signed_color(np.where(small_mask,target-small_after,0)),'Residual after')]
        for name,img in [('observed',gray(target)),('prediction-before',gray(small_before)),('prediction-after',gray(small_after)),('residual-before',signed_color(np.where(small_mask,target-small_before,0))),('residual-after',signed_color(np.where(small_mask,target-small_after,0)))]:write_image(stage/(name+'.png'),img)
        (stage/'metrics.json').write_text(json.dumps(meta,indent=2)+'\n');stages.append(meta)
    final,basis=values(offset);cost=costs(final-obs,mask)
    result={'frame':c['frame'],'split':c['split'],'offsetPx':offset.tolist(),'anchorPx':anchor.tolist(),'stepPx':(offset-initial).tolist(),'totalStepPx':(offset-anchor).tolist(),'before':cost0,'after':cost,'levels':stages,'boundary':bool(np.any(abs(offset-anchor)>2.99))}
    (folder/'alignment.json').write_text(json.dumps(result,indent=2)+'\n');return result


def snapshot_job(task):
    c,q,output,baseline=task;folder=Path(output)/f"frame-{c['frame']:06d}";folder.mkdir(parents=True,exist_ok=True);pred,b=render(c,q,c['offset']);obs=c['patch']['observedY'];mask=c['mask'];res=obs-pred;metrics=costs(res,mask)
    if baseline:
        with np.load(Path(baseline)/f"frame-{c['frame']:06d}"/'patches.npz') as z:before=z['predictionY'].copy()
    else:before=pred.copy()
    np.savez_compressed(folder/'patches.npz',observedY=obs,backgroundY=c['patch']['backgroundY'],observedMinusBackgroundY=obs-c['patch']['backgroundY'],predictionY=pred,residualY=res,mask=mask,coverage=b[...,0],predictionInitialY=before,residualInitialY=obs-before)
    panels=[(gray(obs),'Observed'),(gray(before),'Initial shared lighting + old center'),(gray(pred),'Current lighting + aligned center'),(signed_color(np.where(mask,obs-before,0)),'Initial residual'),(signed_color(np.where(mask,res,0)),'Current residual'),(gray(b[...,0]*255),'Exposure coverage')]
    write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=420,height=280) for x in panels[i:i+3]]) for i in [0,3]]))
    for name,img in [('observed-minus-background',signed_color(obs-c['patch']['backgroundY'])),('prediction',gray(pred)),('residual',signed_color(np.where(mask,res,0)))]:write_image(folder/(name+'.png'),img)
    metrics.update(frame=c['frame'],split=c['split'],offsetPx=list(c['offset']),noiseSumAbsY=c['noise'],ratio=metrics['sumAbsY']/c['noise'])
    (folder/'metrics.json').write_text(json.dumps(metrics,indent=2)+'\n');return metrics


def summary(records):
    result={}
    for split in ['train','test','guard','diagnostic']:
        group=[r for r in records if r['split']==split]
        if group:result[split]={'frames':len(group),'sumAbsY':sum(r['sumAbsY'] for r in group),'robustSumY':sum(r['robustSumY'] for r in group),'noiseSumAbsY':sum(r['noiseSumAbsY'] for r in group),'ratio':sum(r['sumAbsY'] for r in group)/sum(r['noiseSumAbsY'] for r in group)}
    return result


def main():
    p=argparse.ArgumentParser();p.add_argument('--light',type=Path,required=True);p.add_argument('--study',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=24);p.add_argument('--iterations',type=int,default=3);a=p.parse_args()
    if not 1<=a.workers<=24 or a.iterations<1:p.error('Workers1..24 and at least one iteration required')
    a.output.mkdir(parents=True,exist_ok=False);light=json.loads((a.light/'results.json').read_text());study=json.loads((a.study/'results.json').read_text());reference=Path(study['reference']);ref=json.loads((reference/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};rows={(r['dataset'],r['frame']):r for r in study['refinedDiskRecords']};q=np.array(light['parameters']);ds=light['dataset'];cases=[]
    for f in light['frames']:
        e=entries[ds,f];source=json.loads(Path(e['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text());row=rows[ds,f]
        with np.load(reference/ds/f'frame-{f:06d}'/'patches.npz') as z:mask=z['comparisonMask'].copy()
        cases.append({'frame':f,'split':row['split'],'patch':load_patch(e['path']),'camera':camera_geometry(Projector(config['camera'],1)),'scan':SCANS[ref['model'].split('-')[0]],'mask':mask,'offset':row['offsetPx'],'anchor':row['offsetPx'],'noise':row['noiseSumAbsY']})
    stages=[];start=time.perf_counter();baseline=a.output/'iteration-00-initial';bounds=[(q[0]-2,q[0]+2),(q[1]-2,q[1]+2)]
    def checkpoint(name,records,**extra):
        s={'name':name,'parameters':q.tolist(),'summary':summary(records),'records':records,**extra};stages.append(s)
        (a.output/'progress.json').write_text(json.dumps({'stages':stages,'seconds':time.perf_counter()-start},indent=2)+'\n');print(name,json.dumps(s['summary']),flush=True);return s
    def snapshot(pool,name):
        return list(pool.map(snapshot_job,[(c,q,a.output/name,None if name=='iteration-00-initial' else baseline) for c in cases]))
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        checkpoint('iteration-00-initial',snapshot(pool,'iteration-00-initial'))
        for iteration in range(1,a.iterations+1):
            name=f'iteration-{iteration:02d}';print(name,'aligning',len(cases),'frames',flush=True)
            alignments=list(pool.map(align_job,[(c,q,a.output/(name+'-alignment')) for c in cases]))
            for c,r in zip(cases,alignments):c['offset']=r['offsetPx']
            aligned=checkpoint(name+'-alignment',snapshot(pool,name+'-alignment'),alignment=alignments)
            training=[c for c in cases if c['frame'] in light['fitFrames']]
            candidate,history,seconds=fit_light(training,q,a.workers,xy_bounds=bounds);old_q=q.copy();q=candidate.x
            proposed=snapshot(pool,name+'-light-candidate');score=summary(proposed)['train'];before=aligned['summary']['train']
            accepted=bool(candidate.success and acceptable(before,score,True))
            if not accepted:q=old_q
            records=proposed if accepted else snapshot(pool,name+'-light-rejected-restored')
            name_final=name+'-light-candidate' if accepted else name+'-light-rejected-restored'
            final=checkpoint(name_final,records,lightAccepted=accepted,lightSuccess=bool(candidate.success),lightMessage=str(candidate.message),lightHistory=history,lightSeconds=seconds,proposedParameters=candidate.x.tolist())
            prior=stages[0 if iteration==1 else -3]['summary']['train']['sumAbsY'];gain=(prior-final['summary']['train']['sumAbsY'])/prior;motion=float(np.median([np.linalg.norm(r['stepPx']) for r in alignments]))
            if gain<.001 and motion<.02:print('Converged: train gain',gain,'median shift',motion,flush=True);break
    out={'dataset':ds,'sourceLight':str(a.light.resolve()),'sourceStudy':str(a.study.resolve()),'fitFrames':light['fitFrames'],'stages':stages,'finalStage':stages[-1]['name'],'seconds':time.perf_counter()-start,'workers':a.workers,'fixedLightGeometry':{'heightAboveTableM':1.52,'radiusM':.185},'centerBoundsAboutOriginalReferencePx':3,'notes':['Alternating measured disk/directional ambient and per-frame2D direct intensity alignment, Lambert material fixed.','Analytic shared-light gradients; explicit0.02px central-difference image alignment Jacobians.','Half/full-resolution image pyramids; masks/background/noise fixed across iterations.','Only development frames fit shared lighting; evaluation frames fit their own centers, NOT held-out position accuracy.','Accepted blocks cannot increase either full-resolution SAD or robust objective.','Old reference and source3D trajectories remain unchanged.']}
    (a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print('Completed',out['seconds'],'seconds',flush=True)
if __name__=='__main__':main()
