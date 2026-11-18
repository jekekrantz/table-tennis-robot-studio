#!/usr/bin/env python3
"""Alternate per-frame center alignment and shared finite-disk illumination."""
import argparse,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import cv2,numpy as np
from scipy.optimize import least_squares
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.area_light_ball_model import render_ray_bases,camera_geometry,compose
from tools.evaluate_area_light_models import MODELS,fit_coefficients,load_case
from tools.fit_physics_ball_trajectory import Projector
from tools.local_background_inpainting import protected_masks
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def job(task):
    entry,row,root_string,reference_string,model,coeff,camera,lamp,scan=task;root=Path(root_string);folder=root/entry['dataset']/f"frame-{entry['frame']:06d}";patch=load_patch(entry['path'])
    _,channels,transfer=MODELS[model];disk_index=channels[1]-3;skew,axis=SCANS[scan]
    meta_path=folder/'disk-refined.json';initial=np.array(json.loads(meta_path.read_text())['offsetPx'] if meta_path.exists() else row['offsetPx'])
    # Total displacement is bounded about the existing direct reference; a later
    # alternation does not silently enlarge the permitted search region.
    anchor=np.array(row['offsetPx']);low=anchor-3;high=anchor+3;cache={}
    def values(offset):
        key=tuple(np.round(offset,7))
        if key not in cache:
            basis=render_ray_bases(patch,offset,camera,lamp,skew,axis,samples=64,disk_indices=[disk_index])
            pred=compose(patch['backgroundY'],basis[...,channels],coeff,transfer);res=patch['observedY']-pred
            cache[key]=(basis,res,float(abs(res[patch['searchMask']]).sum()))
            if len(cache)>16:cache.pop(next(iter(cache)))
        return cache[key]
    def residual(offset):return values(offset)[1][patch['searchMask']]
    def jacobian(offset):
        cols=[]
        for j in range(2):
            a=offset.copy();b=offset.copy();a[j]+=.025;b[j]-=.025;cols.append((residual(a)-residual(b))/.05)
        return np.column_stack(cols)
    before=values(initial);fit=least_squares(residual,initial,jac=jacobian,bounds=(low,high),loss='soft_l1',f_scale=.2,max_nfev=25,ftol=1e-7,xtol=1e-6,gtol=1e-4)
    candidate=values(fit.x);window,_=protected_masks(candidate[0][...,0]>.005,margin_px=12)
    accepted=bool(candidate[2]<before[2] and not np.any(window&patch['valid']&~patch['searchMask']))
    offset=fit.x if accepted else initial;basis=values(offset)[0]
    np.savez(folder/'disk-refined.npz',basis=basis)
    meta={'offsetPx':offset.tolist(),'referenceOffsetPx':row['offsetPx'],'accepted':accepted,'nfev':fit.nfev,'beforeSearchSumAbsY':before[2],'afterSearchSumAbsY':values(offset)[2]}
    meta_path.write_text(json.dumps(meta)+'\n');return meta


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);p.add_argument('--workers',type=int,default=12);a=p.parse_args();root=a.directory
    d=json.loads((root/'results.json').read_text());model=d['selected'];_,channels,transfer=MODELS[model]
    if not model.startswith('disk'):raise ValueError('No disk model selected; retain fixed-position comparisons')
    reference=Path(d['reference']);refs=json.loads((reference/'results.json').read_text());models=json.loads((Path(refs['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};scan=refs['model'].split('-')[0]
    cameras={};profiles={ds:d['profiles'][ds][model] for ds in d['profiles']};history=[];start=time.perf_counter()
    for ds in profiles:
        e=next(e for e in models['entries'] if e['dataset']==ds);fit=json.loads(Path(e['fit']).read_text());config=json.loads(Path(fit['configurationSource']).read_text());cameras[ds]=camera_geometry(Projector(config['camera'],1))
    for iteration in range(2):
        tasks=[(entries[(r['dataset'],r['frame'])],r,str(root),str(reference),model,profiles[r['dataset']],cameras[r['dataset']],d['lampXYHypothesisM'],scan) for r in refs['frames']]
        with ProcessPoolExecutor(max_workers=a.workers) as pool:
            futures=[pool.submit(job,t) for t in tasks]
            for i,future in enumerate(as_completed(futures)):
                future.result()
                if (i+1)%80==0:print('Disk center alignment',iteration+1,i+1,'/',len(tasks),flush=True)
        for ds in profiles:
            cases=[]
            for row in refs['frames']:
                if row['dataset']!=ds or row['split']!='train':continue
                case=load_case(entries[(ds,row['frame'])],row,reference,root)
                with np.load(root/ds/f"frame-{row['frame']:06d}"/'disk-refined.npz') as saved:b=saved['basis']
                cases.append((case[0],case[1],case[2],{'ray':b}))
            profiles[ds]=fit_coefficients(cases,model)
        history.append(json.loads(json.dumps(profiles)))
    records=[]
    for row in refs['frames']:
        ds=row['dataset'];folder=root/ds/f"frame-{row['frame']:06d}"
        with np.load(reference/ds/f"frame-{row['frame']:06d}"/'patches.npz') as old:image=old['observedY'];bg=old['backgroundY'];mask=old['comparisonMask'];old_pred=bg+old['expectedBallSignalAfterY'];old_residual=old['residualAfterY']
        with np.load(folder/'disk-refined.npz') as saved:basis=saved['basis']
        pred=compose(bg,basis[...,channels],profiles[ds],transfer);residual=image-pred;meta=json.loads((folder/'disk-refined.json').read_text())
        record={'dataset':ds,'frame':row['frame'],'split':row['split'],'offsetPx':meta['offsetPx'],'sumAbsY':float(abs(residual[mask]).sum()),'noiseSumAbsY':row['matchedNoiseSumAbsY']}
        record['ratioToNoise']=record['sumAbsY']/record['noiseSumAbsY'];records.append(record)
        np.savez_compressed(folder/'disk-refined-patches.npz',observedY=image,backgroundY=bg,predictionY=pred,residualY=residual,basis=basis,mask=mask)
        panels=[(gray(image),'Observed'),(gray(old_pred),'Old uniform overhead/front model'),(gray(pred),'Finite circular overhead light + position fit'),
                (signed_color(np.where(mask,old_residual,0)),'Residual: old model'),(signed_color(np.where(mask,residual,0)),'Residual: finite light model'),(gray(basis[...,0]*255),'Exposure-time occlusion fraction')]
        montage=np.vstack([np.hstack([tile(*p,width=420,height=270) for p in panels[k:k+3]]) for k in [0,3]])
        header=np.full((45,montage.shape[1],3),245,np.uint8);cv2.putText(header,f"{ds} frame {row['frame']} | {row['split']} | ratio {row['afterFinalRatio']:.3f} -> {record['ratioToNoise']:.3f}",(8,23),cv2.FONT_HERSHEY_SIMPLEX,.48,(10,10,10),1)
        write_image(folder/'disk-refined-comparison.jpg',np.vstack([header,montage]))
    d['refinedDiskProfiles']=profiles;d['diskAlternationHistory']=history;d['refinedDiskRecords']=records;d['diskRefinementSeconds']=time.perf_counter()-start
    (root/'results.json').write_text(json.dumps(d,indent=2)+'\n');print('Complete disk refinement',d['diskRefinementSeconds'],flush=True)


if __name__=='__main__':main()
