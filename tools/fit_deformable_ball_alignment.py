#!/usr/bin/env python3
"""Bounded scale/ellipse direct fit, per exposure sample, not blurred-image warp."""
import argparse,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from scipy.linalg import expm
from scipy.optimize import least_squares
from tools.area_light_ball_model import render_ray_bases,camera_geometry
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.alternate_illumination_alignment import costs,pyramid,safe_footprint
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def shape_matrix(v):return expm(np.array([[v[0]+v[1],v[2]],[v[2],v[0]-v[1]]]))

def predict(c,v,light_samples=48):
    a=shape_matrix(v[2:]);b=render_ray_bases(c['patch'],np.array(c['offset'])+v[:2],c['camera'],c['q'][:2],*c['scan'],samples=64,disk_hypotheses=[(1.52,.185)],light_samples=light_samples,ambient_normals=True,image_shape_matrix=a)
    q=c['q'];pred=c['patch']['backgroundY']*(1-b[...,0])+100*(q[2]*b[...,3]+q[3]*b[...,0]+b[...,4:7]@q[4:7]);return pred,b


def job(task):
    c,mode,output=task;folder=Path(output)/f"frame-{c['frame']:06d}"/mode;folder.mkdir(parents=True,exist_ok=True);free=[0,1] if mode=='center' else [0,1,2] if mode=='scale' else list(range(5));v=np.array(c.get('startParameters',np.zeros(5)),dtype=float);low=np.array([-3,-3,-np.log(1.1),-.06,-.06]);high=-low;steps=np.array([.02,.02,.002,.002,.002]);obs=c['patch']['observedY'];mask=c['mask'];history=[];cache={}
    if 'sourceAnchor' in c:
        low[:2]=np.array(c['sourceAnchor'])-c['offset']-3;high[:2]=np.array(c['sourceAnchor'])-c['offset']+3
    opt_samples=c.get('optimizationLightSamples',48)
    def values(x):
        key=tuple(x)
        if key not in cache:
            vv=np.zeros(5);vv[free]=x;cache[key]=predict(c,vv,opt_samples)
            if len(cache)>16:cache.pop(next(iter(cache)))
        return cache[key]
    for factor in [.5,1.]:
        target,sm=pyramid(obs,mask,factor)
        def fun(x):return (pyramid(values(x)[0],mask,factor)[0]-target)[sm]
        def jac(x):
            cols=[]
            for i,j in enumerate(free):
                a=x.copy();b=x.copy();a[i]=min(high[j],a[i]+steps[j]);b[i]=max(low[j],b[i]-steps[j]);cols.append((fun(a)-fun(b))/(a[i]-b[i]))
            return np.column_stack(cols)
        initial=v[free].copy();before=predict(c,v)[0];fit=least_squares(fun,initial,jac=jac,bounds=(low[free],high[free]),loss='soft_l1',f_scale=.5,max_nfev=22,ftol=2e-6,xtol=2e-5,gtol=1e-4);candidate=v.copy();candidate[free]=fit.x;pred,basis=predict(c,candidate);b0=costs(before-obs,mask);b1=costs(pred-obs,mask);safe=safe_footprint(basis,c);accepted=safe and b1['sumAbsY']<=b0['sumAbsY']+1e-7 and b1['robustSumY']<=b0['robustSumY']+1e-7
        if accepted:v[free]=fit.x
        accepted_pred,_=predict(c,v);lp=pyramid(accepted_pred,mask,factor)[0];lb=pyramid(before,mask,factor)[0];name='half' if factor==.5 else 'full';np.savez_compressed(folder/(name+'-patches.npz'),observedY=target,predictionBeforeY=lb,predictionAfterY=lp,residualBeforeY=target-lb,residualAfterY=target-lp,mask=sm)
        history.append({'level':name,'resolution':list(target.shape[::-1]),'parameters':v.tolist(),'candidate':fit.x.tolist(),'accepted':bool(accepted),'safe':safe,'before':b0,'candidateCosts':b1,'nfev':fit.nfev,'optimizerDiskSamples':opt_samples,'validationDiskSamples':48})
    pred,basis=predict(c,v);r=obs-pred;a=shape_matrix(v[2:]);e,axes=np.linalg.eigh(a);angle=float(np.degrees(np.arctan2(axes[1,-1],axes[0,-1])))
    np.savez_compressed(folder/'patches.npz',observedY=obs,backgroundY=c['patch']['backgroundY'],foregroundY=obs-c['patch']['backgroundY'],predictionY=pred,residualY=r,initialPredictionY=c['baseline'],initialResidualY=obs-c['baseline'],mask=mask,coverage=basis[...,0])
    panels=[(gray(obs),'Observed'),(gray(c['baseline']),'Previous shared light/position'),(gray(pred),mode+' alignment'),(signed_color(np.where(mask,obs-c['baseline'],0)),'Baseline residual'),(signed_color(np.where(mask,r,0)),'Aligned residual'),(gray(basis[...,0]*255),'Deformed exposure coverage')];write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=420,height=280) for x in panels[i:i+3]]) for i in [0,3]]))
    sad=float(abs(r[mask]).sum());out={'frame':c['frame'],'mode':mode,'parameters':v.tolist(),'matrix':a.tolist(),'axisScales':e.tolist(),'axisRatio':float(e[-1]/e[0]),'majorAxisImageAngleDeg':angle,'isotropicScale':float(np.exp(v[2])),'baselineRatio':c['baselineSAD']/c['noise'],'ratio':sad/c['noise'],'sumAbsY':sad,'noiseSumAbsY':c['noise'],'history':history};(folder/'metrics.json').write_text(json.dumps(out,indent=2)+'\n');return out


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--study',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=8);p.add_argument('--frames',type=int,nargs='+',default=[783,784,785,786,787,788,790,802,812,822,832,838,846,852]);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    d=json.loads((a.run/'results.json').read_text());s=json.loads((a.study/'results.json').read_text());r=json.loads((Path(s['reference'])/'results.json').read_text());m=json.loads((Path(r['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in m['entries']};stage=d['stages'][-1];rows={r['frame']:r for r in stage['records']};cases=[]
    for f in a.frames:
        e=entries[d['dataset'],f];source=json.loads(Path(e['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text());row=rows[f]
        with np.load(a.run/stage['name']/f'frame-{f:06d}'/'patches.npz') as z:mask=z['mask'].copy();baseline=z['predictionY'].copy()
        cases.append({'frame':f,'patch':load_patch(e['path']),'offset':row['offsetPx'],'camera':camera_geometry(Projector(config['camera'],1)),'scan':SCANS[r['model'].split('-')[0]],'q':np.array(stage['parameters']),'mask':mask,'baseline':baseline,'baselineSAD':row['sumAbsY'],'noise':row['noiseSumAbsY']})
    results=[]
    with ProcessPoolExecutor(max_workers=min(24,a.workers)) as pool:
        for out in pool.map(job,[(c,mode,str(a.output)) for mode in ['center','scale','ellipse'] for c in cases]):
            results.append(out);print(out['frame'],out['mode'],round(out['ratio'],3),flush=True)
    (a.output/'results.json').write_text(json.dumps({'records':results,'parameterOrder':['dxPx','dyPx','logScale','logAnisotropy','logShear'],'sourceRun':str(a.run.resolve()),'notes':['Image-space shape correction inside every exposure sample; actual sensor-row timing/trajectory unchanged.','Background never warped. Fixed light, PSF/exposure and scoring masks.','Overall scale within1/1.1..1.1, axis ratio<=1.185; positive symmetric matrix prevents reflection/rotation degeneracy at a circle.','Shape maps sphere shading coordinates; not a physical ellipsoid BRDF or a physical trajectory correction.','Per-frame fitted appearance scores do not distinguish ball deformation from lens projection/ISP errors.']},indent=2)+'\n')
if __name__=='__main__':main()
