#!/usr/bin/env python3
"""Cached patch experiments: row timing -> per-frame positions -> overhead light."""
import argparse,json,time,os,hashlib,inspect
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import cv2,numpy as np
from scipy.optimize import minimize
from tools.rolling_shutter_model import render_basis,prediction,LIGHT_CHANNELS

SCANS={'R0':(0.,'y'),'Ry':(.003413975,'y'),'RyCrop':(.00256048125,'y'),'RyReverse':(-.003413975,'y'),'Rx':(.003413975,'x'),'RxReverse':(-.003413975,'x')}


def geometry_signature(cache):
    material=(Path(cache)/'manifest.json').read_bytes()+Path(__file__).with_name('rolling_shutter_model.py').read_bytes()+inspect.getsource(optimize_center).encode()+json.dumps(SCANS,sort_keys=True).encode()
    return {'schema':'geometry-cache-signature/v1','cache':str(Path(cache).resolve()),'sha256':hashlib.sha256(material).hexdigest()}


def verify_geometry_cache(output,cache):
    signature=geometry_signature(cache);file=Path(output)/'geometry-cache-signature.json'
    if file.exists() and json.loads(file.read_text())!=signature:raise ValueError('Geometry cache/source changed; use a fresh experiment output directory')
    if not file.exists():
        if any(Path(output).glob('*/frame-*/*.npz')):raise ValueError('Existing geometry has no signature; use fresh output rather than silently reusing it')
        file.write_text(json.dumps(signature,indent=2)+'\n')


def load_patch(path):
    with np.load(Path(path)/'patch.npz',allow_pickle=False) as saved:return {k:saved[k] for k in saved.files}


def basis_at(p,scan,offset=(0,0),samples=32):
    skew,axis=SCANS[scan]
    return render_basis(p['relativeTimes'],p['projected'],p['roi'],p['imageShape'],float(p['exposureSeconds']),p['normalZ'],skew,axis,offset,samples)


def optimize_center(p,scan,light,coefficients,start=(0.,0.),full_search=True):
    mask=p['searchMask'];image=p['observedY'];bg=p['backgroundY'];raw=basis_at(p,scan)
    original=float(abs(prediction(bg,raw,light,coefficients)-image)[mask].sum())
    coarse=[]
    if full_search:
        small=cv2.resize(raw,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
        small_bg=cv2.resize(bg,(small.shape[1],small.shape[0]),interpolation=cv2.INTER_AREA)
        small_image=cv2.resize(image,(small.shape[1],small.shape[0]),interpolation=cv2.INTER_AREA)
        small_mask=cv2.resize(mask.astype(np.uint8),(small.shape[1],small.shape[0]),interpolation=cv2.INTER_NEAREST)>0
        for dy in range(-16,17,2):
            for dx in range(-16,17,2):
                if dx*dx+dy*dy>16**2:continue
                translated=cv2.warpAffine(small,np.float32([[1,0,dx/2],[0,1,dy/2]]),(small.shape[1],small.shape[0]))
                value=float(abs(prediction(small_bg,translated,light,coefficients)-small_image)[small_mask].sum()*4)
                coarse.append((value,dx,dy))
        seeds=[]
        for value,dx,dy in sorted(coarse):
            if all(np.linalg.norm(np.array([dx,dy])-np.array(seed))>=4 for seed in seeds):seeds.append((dx,dy))
            if len(seeds)==3:break
    else:seeds=[tuple(start)]
    exact_cache={}
    def objective(offset):
        if np.linalg.norm(offset)>16:return original+1e5*(np.linalg.norm(offset)-16)**2+1e4
        key=tuple(np.round(offset,6))
        if key not in exact_cache:
            b=basis_at(p,scan,offset);r=(prediction(bg,b,light,coefficients)-image)[mask]
            exact_cache[key]=(float(np.sqrt(r*r+.5**2).sum()),float(abs(r).sum()),b)
        return exact_cache[key][0]
    candidates=[(original,np.zeros(2),raw)]
    for seed in seeds:
        if np.linalg.norm(seed)<=16:
            objective(np.array(seed));value=exact_cache[tuple(np.round(seed,6))]
            candidates.append((value[1],np.array(seed,float),value[2]))
        fit=minimize(objective,np.array(seed,float),method='Powell',bounds=[(-16,16),(-16,16)],options={'maxfev':75,'xtol':.03,'ftol':1e-5})
        if np.linalg.norm(fit.x)<=16:
            objective(fit.x);value=exact_cache[tuple(np.round(fit.x,6))]
            candidates.append((value[1],fit.x,value[2]))
    cost,offset,best=min(candidates,key=lambda c:c[0])
    return raw,best,{'offsetPx':offset.tolist(),'rawSumAbsY':original,'correctedSumAbsY':cost,'boundaryHit':bool(np.linalg.norm(offset)>15.5),
                     'coarseCandidates':coarse,'fullResolutionEvaluations':len(exact_cache),'light':light,'coefficients':list(map(float,coefficients))}


def geometry_job(task):
    entry,output=task;p=load_patch(entry['path']);folder=Path(output)/entry['dataset']/f"frame-{entry['frame']:06d}";folder.mkdir(parents=True,exist_ok=True)
    results={}
    for scan in SCANS:
        target=folder/(scan+'.npz');meta=folder/(scan+'.json')
        if target.exists() and meta.exists():results[scan]=json.loads(meta.read_text());continue
        raw,corrected,result=optimize_center(p,scan,'L0',entry['radianceL0'])
        np.savez(target,rawBasis=raw,correctedBasis=corrected)
        meta.write_text(json.dumps(result)+'\n');results[scan]=result
    return {'dataset':entry['dataset'],'frame':entry['frame'],'split':entry['split'],'models':results}


def fit_light(entries,output,scan,light,refined=False):
    channels=LIGHT_CHANNELS[light];a=[];targets=[];noise=[]
    for entry in entries:
        if entry['split']!='train':continue
        p=load_patch(entry['path']);folder=Path(output)/entry['dataset']/f"frame-{entry['frame']:06d}"
        source=folder/(scan+'-'+light+'.npz') if refined and (folder/(scan+'-'+light+'.npz')).exists() else folder/(scan+'.npz')
        with np.load(source) as saved:b=saved['correctedBasis']
        mask=(b[...,0]>.01)&p['valid'];a.append(b[...,channels][mask]);targets.append((p['observedY']-p['backgroundY']*(1-b[...,0]))[mask]);noise.append(np.sqrt(p['varianceY2'][mask]))
    design=np.vstack(a).astype(float);target=np.concatenate(targets);sigma=np.concatenate(noise)
    def objective(c):
        r=(design@c-target)/sigma;value=np.sqrt(r*r+.5**2)
        return float(value.mean()),design.T@(r/value/sigma)/len(r)
    initial=np.array([90.]+[50.]*(len(channels)-1))
    fit=minimize(objective,initial,jac=True,method='SLSQP',bounds=[(0,255)]*len(channels),constraints=[{'type':'ineq','fun':lambda c:255-c.sum(),'jac':lambda c:-np.ones_like(c)}],options={'maxiter':120,'ftol':1e-8})
    if not fit.success:raise RuntimeError('Light fit failed: '+fit.message)
    return fit.x.tolist()


def lighting_job(task):
    entry,output,scan,coefficients=task;p=load_patch(entry['path']);folder=Path(output)/entry['dataset']/f"frame-{entry['frame']:06d}"
    original=json.loads((folder/(scan+'.json')).read_text());result={}
    for light,values in coefficients.items():
        prior=folder/(scan+'-'+light+'.json')
        initial=json.loads(prior.read_text())['offsetPx'] if prior.exists() else original['offsetPx']
        raw,corrected,info=optimize_center(p,scan,light,values,start=initial,full_search=False)
        np.savez(folder/(scan+'-'+light+'.npz'),rawBasis=raw,correctedBasis=corrected)
        (folder/(scan+'-'+light+'.json')).write_text(json.dumps(info)+'\n');result[light]=info
    return {'dataset':entry['dataset'],'frame':entry['frame'],'split':entry['split'],'scan':scan,'models':result}


def pool_jobs(function,tasks,workers,label):
    output=[];start=time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(function,t) for t in tasks]
        for future in as_completed(futures):
            output.append(future.result())
            if len(output)%20==0:print(f'{label}: {len(output)}/{len(tasks)} patches ({time.perf_counter()-start:.1f}s)',flush=True)
    return output


def main():
    p=argparse.ArgumentParser();p.add_argument('--cache',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=12);p.add_argument('--limit',type=int);a=p.parse_args()
    if not 1<=a.workers<=24:raise ValueError('Use1..24 workers')
    a.output.mkdir(parents=True,exist_ok=True);cache=json.loads((a.cache/'manifest.json').read_text());entries=cache['entries'][:a.limit] if a.limit else cache['entries']
    verify_geometry_cache(a.output,a.cache)
    start=time.perf_counter();geometry=pool_jobs(geometry_job,[(e,str(a.output)) for e in entries],a.workers,'Row models + position correction')
    by_key={(r['dataset'],r['frame']):r for r in geometry};light_coeff={};scan_scores={};datasets=list(dict.fromkeys(e['dataset'] for e in entries))
    # Refitted L0 amplitudes at corrected positions make timing comparisons less
    # dependent on the old renderer's brightness fit. Selection uses train only.
    for dataset in datasets:
        subset=[e for e in entries if e['dataset']==dataset]
        if not any(e['split']=='train' for e in subset):continue
        light_coeff[dataset]={};scan_scores[dataset]={}
        for scan in SCANS:
            c=fit_light(subset,a.output,scan,'L0');light_coeff[dataset][scan]=c;totals={'train':0.,'test':0.}
            for e in subset:
                if e['split'] not in totals:continue
                patch=load_patch(e['path']);folder=a.output/dataset/f"frame-{e['frame']:06d}"
                with np.load(folder/(scan+'.npz')) as saved:b=saved['correctedBasis']
                totals[e['split']]+=float(abs(prediction(patch['backgroundY'],b,'L0',c)-patch['observedY'])[patch['searchMask']].sum())
            scan_scores[dataset][scan]=totals
    scan_total={s:sum(d[s]['train'] for d in scan_scores.values()) for s in SCANS};chosen=min(scan_total,key=scan_total.get)
    print('Development-set scan selection',chosen,scan_total,flush=True)
    lighting_coeff={};tasks=[]
    for dataset in datasets:
        subset=[e for e in entries if e['dataset']==dataset]
        if dataset not in scan_scores:continue
        lighting_coeff[dataset]={l:fit_light(subset,a.output,chosen,l) for l in ['L0','L1','L2','L3']}
        tasks.extend((e,str(a.output),chosen,lighting_coeff[dataset]) for e in subset)
    lighting=pool_jobs(lighting_job,tasks,a.workers,'Overhead lighting + position correction')
    result={'cache':str(a.cache.resolve()),'entries':entries,'scans':SCANS,'geometry':geometry,'scanCoefficientsL0':light_coeff,'scanScores':scan_scores,'selectedScan':chosen,
            'lightingCoefficients':lighting_coeff,'lighting':lighting,'elapsedSeconds':time.perf_counter()-start,'workers':a.workers,
            'notes':['Position corrections fit each evaluated image; global light and scan choices use train blocks only','Scan/crop hypotheses are empirical tests, not validated readout calibration','PSF0.65px;32 integration samples, checked separately against64/128','Common search/inpainting mask44px; final12px mask must be shared across models for final KPI']}
    (a.output/'results.json').write_text(json.dumps(result,indent=2)+'\n');print(f'Completed in{result["elapsedSeconds"]:.1f}s',flush=True)


if __name__=='__main__':main()
