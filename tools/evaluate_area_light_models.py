#!/usr/bin/env python3
"""Separate occupancy geometry, transfer and finite overhead illumination tests."""
import argparse,json,time,csv
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import cv2,numpy as np
from scipy.optimize import minimize
from tools.fit_physics_ball_trajectory import Projector
from tools.build_trajectory_context_viewer import unproject
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.area_light_ball_model import render_ray_bases,camera_geometry,compose,to_linear_y,from_linear_y,DISKS
from tools.render_background_diagnostics import gray,signed_color,tile,write_image

MODELS={'circleEncoded':('circle',[0,2,1],'encoded'),'circle709':('circle',[0,2,1],'linear709'),
        'rayEncoded':('ray',[0,2,1],'encoded'),'ray709':('ray',[0,2,1],'linear709')}
for j,label in enumerate(['075','125','175']):
    for transfer,suffix in [('encoded','Encoded'),('linear709','709')]:MODELS['disk'+label+suffix]=('ray',[0,3+j,1],transfer)


def ray_job(task):
    entry,row,source,output,camera,lamp,scan=task;patch=load_patch(entry['path']);skew,axis=SCANS[scan]
    folder=Path(output)/entry['dataset']/f"frame-{entry['frame']:06d}";folder.mkdir(parents=True,exist_ok=True)
    target=folder/'ray-basis.npz'
    if not target.exists():
        b=render_ray_bases(patch,row['offsetPx'],camera,lamp,skew,axis,samples=64)
        np.savez(target,basis=b)
    return True


def load_case(entry,row,source,output):
    with np.load(Path(source)/entry['dataset']/f"frame-{entry['frame']:06d}"/'patches.npz') as saved:
        image=saved['observedY'];bg=saved['backgroundY'];circle=saved['basisAfter'];mask=saved['comparisonMask']
    with np.load(Path(output)/entry['dataset']/f"frame-{entry['frame']:06d}"/'ray-basis.npz') as saved:ray=saved['basis']
    return image,bg,mask,{'circle':circle,'ray':ray}


def fit_coefficients(cases,model):
    geometry,channels,transfer=MODELS[model];design=[];background=[];observed=[]
    for image,bg,mask,bases in cases:
        b=bases[geometry][...,channels];active=mask&(b[...,0]>.0001)
        design.append(b[active]);background.append(bg[active]);observed.append(image[active])
    design=np.vstack(design).astype(float);bg=np.concatenate(background);image=np.concatenate(observed)
    fixed=(to_linear_y(bg) if transfer=='linear709' else bg)*(1-design[:,0])
    def objective(c):
        linear=fixed+design@c
        pred=from_linear_y(linear) if transfer=='linear709' else linear
        r=pred-image;h=np.sqrt(r*r+.5**2);derivative=from_linear_y(linear,derivative=True) if transfer=='linear709' else 1
        return float(h.mean()),design.T@(r/h*derivative)/len(r)
    initial=[50,20,50] if transfer=='linear709' else [95,25,70]
    fitted=minimize(objective,initial,jac=True,method='SLSQP',bounds=[(0,255)]*3,
        constraints=[{'type':'ineq','fun':lambda c:255-c.sum(),'jac':lambda c:-np.ones(3)}],options={'ftol':1e-8,'maxiter':120})
    if not fitted.success:raise RuntimeError(f'{model}: {fitted.message}')
    return fitted.x.tolist()


def export_job(task):
    entry,row,source,output,profiles,legacy,selected=task;folder=Path(output)/entry['dataset']/f"frame-{entry['frame']:06d}"
    image,bg,mask,bases=load_case(entry,row,source,output);noise=row['matchedNoiseSumAbsY'];metrics={};arrays={'observedY':image,'backgroundY':bg,'comparisonMask':mask}
    variants={'legacy':compose(bg,bases['circle'][...,[0,2,1]],legacy,'encoded')}
    for name,(geometry,channels,transfer) in MODELS.items():variants[name]=compose(bg,bases[geometry][...,channels],profiles[name],transfer)
    for name,pred in variants.items():
        residual=image-pred;sad=float(abs(residual[mask]).sum());metrics[name]={'sumAbsY':sad,'ratioToNoise':sad/noise,'noiseSumAbsY':noise}
        arrays[name+'PredictionY']=pred;arrays[name+'ResidualY']=residual
        if name in ['legacy','circle709','ray709',selected]:
            panels=[(gray(image),'Observed patch'),(gray(pred),name+' prediction'),(signed_color(np.where(mask,residual,0)),'Observed - prediction (+/-60 Y)')]
            montage=np.hstack([tile(*p,width=420,height=300) for p in panels]);header=np.full((50,montage.shape[1],3),245,np.uint8)
            cv2.putText(header,f"{entry['dataset']} frame {entry['frame']} | {name} | {entry['split']} | SAD {sad:.1f} | {sad/noise:.3f}x noise",(8,22),cv2.FONT_HERSHEY_SIMPLEX,.48,(10,10,10),1)
            cv2.putText(header,'Positions and comparison mask frozen across all models',(8,43),cv2.FONT_HERSHEY_SIMPLEX,.42,(10,10,10),1)
            write_image(folder/(name+'-comparison.jpg'),np.vstack([header,montage]))
    arrays['circleCoverage']=bases['circle'][...,0];arrays['rayCoverage']=bases['ray'][...,0]
    np.savez_compressed(folder/'comparisons.npz',**arrays)
    record={'dataset':entry['dataset'],'frame':entry['frame'],'timeSeconds':entry['timeSeconds'],'split':entry['split'],'status':row['status'],'metrics':metrics}
    (folder/'metrics.json').write_text(json.dumps(record,indent=2)+'\n');return record


def main():
    p=argparse.ArgumentParser();p.add_argument('--reference',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=12);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    ref=json.loads((a.reference/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());lookup={(e['dataset'],e['frame']):e for e in models['entries']}
    rows=ref['frames'];ds_names=list(dict.fromkeys(r['dataset'] for r in rows));cameras={};first_positions=[]
    for ds in ds_names:
        entry=next(e for e in models['entries'] if e['dataset']==ds);fit=json.loads(Path(entry['fit']).read_text());config=json.loads(Path(fit['configurationSource']).read_text());projector=Projector(config['camera'],1);cameras[ds]=camera_geometry(projector)
        for row in [r for r in rows if r['dataset']==ds][:5]:
            patch=load_patch(lookup[(ds,row['frame'])]['path']);point=[np.interp(0,patch['relativeTimes'],patch['projected'][:,j]) for j in range(4)];first_positions.append(unproject(point,projector))
    lamp=np.median(np.array(first_positions)[:,:2],axis=0).tolist();scan,light=ref['model'].split('-');start=time.perf_counter()
    tasks=[(lookup[(r['dataset'],r['frame'])],r,str(a.reference),str(a.output),cameras[r['dataset']],lamp,scan) for r in rows]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for i,future in enumerate(as_completed([pool.submit(ray_job,t) for t in tasks])):
            future.result()
            if (i+1)%80==0:print('Ray/disk bases',i+1,'/',len(tasks),flush=True)
    profiles={};selection_scores={};legacy={}
    for ds in ds_names:
        selected_rows=[r for r in rows if r['dataset']==ds and r['split']=='train']
        cases=[load_case(lookup[(ds,r['frame'])],r,a.reference,a.output) for r in selected_rows]
        profiles[ds]={m:fit_coefficients(cases,m) for m in MODELS};selection_scores[ds]={}
        legacy[ds]=models['finalLightingProfiles'][scan][ds]['L2']
        for name,(geometry,channels,transfer) in MODELS.items():
            selection_scores[ds][name]=sum(float(abs(compose(bg,bases[geometry][...,channels],profiles[ds][name],transfer)-image)[mask].sum()) for image,bg,mask,bases in cases)
        print(ds,'light/transfer fits complete',flush=True)
    scores={m:sum(s[m] for s in selection_scores.values()) for m in MODELS};selected=min(scores,key=scores.get);print('Selected on training',selected,scores,flush=True)
    tasks=[(lookup[(r['dataset'],r['frame'])],r,str(a.reference),str(a.output),profiles[r['dataset']],legacy[r['dataset']],selected) for r in rows]
    records=[]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for future in as_completed([pool.submit(export_job,t) for t in tasks]):records.append(future.result())
    output={'reference':str(a.reference.resolve()),'records':records,'profiles':profiles,'models':MODELS,'selected':selected,'trainingScores':scores,
        'lampXYHypothesisM':lamp,'diskHeightRadiusHypothesesM':DISKS,'seconds':time.perf_counter()-start,
        'notes':['No opacity parameter: alpha is exposure-integrated visibility','Disk dimensions/position are hypotheses anchored above early source-fit positions, not measured lamp geometry',
                 'Transfer tags: limited-range BT709. Applying an inverse transfer to Y is an approximation to linear RGB/ISP, not exact camera radiometry','Positions are frozen for isolating light/geometry tests']}
    (a.output/'results.json').write_text(json.dumps(output,indent=2)+'\n');print('Complete',output['seconds'],'seconds',flush=True)


if __name__=='__main__':main()
