#!/usr/bin/env python3
"""Alternate global illumination and per-frame centers; include R0 interaction."""
import argparse,json,time
from pathlib import Path
import numpy as np
from tools.evaluate_ball_rendering_models import fit_light,pool_jobs,lighting_job,load_patch,verify_geometry_cache
from tools.rolling_shutter_model import prediction


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);p.add_argument('--workers',type=int,default=12);a=p.parse_args()
    root=a.directory;data=json.loads((root/'results.json').read_text());entries=data['entries'];scans=list(dict.fromkeys(['R0',data['selectedScan']]))
    verify_geometry_cache(root,data['cache'])
    profiles={};history=[];start=time.perf_counter()
    for iteration in range(2):
        tasks=[];profiles={}
        for scan in scans:
            profiles[scan]={}
            for dataset in dict.fromkeys(e['dataset'] for e in entries):
                subset=[e for e in entries if e['dataset']==dataset]
                if not any(e['split']=='train' for e in subset):continue
                profiles[scan][dataset]={light:fit_light(subset,root,scan,light,refined=True) for light in ['L0','L1','L2','L3']}
                tasks.extend((e,str(root),scan,profiles[scan][dataset]) for e in subset)
        result=pool_jobs(lighting_job,tasks,a.workers,f'Appearance/center alternation{iteration+1}')
        history.append({'iteration':iteration+1,'profiles':profiles,'frames':result})
    # Final convex appearance fit at the final centers; no evaluation frames fit
    # these amplitudes. All final costs are reconstructed from these coefficients.
    for scan in scans:
        for dataset in profiles[scan]:
            subset=[e for e in entries if e['dataset']==dataset]
            profiles[scan][dataset]={light:fit_light(subset,root,scan,light,refined=True) for light in ['L0','L1','L2','L3']}
    scores={}
    for scan in scans:
        for light in ['L0','L1','L2','L3']:
            scores[scan+'-'+light]={'train':0.,'test':0.}
            for entry in entries:
                if entry['split'] not in ['train','test']:continue
                p=load_patch(entry['path']);file=root/entry['dataset']/f"frame-{entry['frame']:06d}"/(scan+'-'+light+'.npz')
                with np.load(file) as saved:b=saved['correctedBasis']
                cost=float(abs(prediction(p['backgroundY'],b,light,profiles[scan][entry['dataset']][light])-p['observedY'])[p['searchMask']].sum())
                scores[scan+'-'+light][entry['split']]+=cost
    data['finalLightingProfiles']=profiles;data['lightingAlternationHistory']=history;data['finalModelScores']=scores
    data['selectedFinalModel']=min(scores,key=lambda k:scores[k]['train']);data['refinementSeconds']=time.perf_counter()-start
    (root/'results.json').write_text(json.dumps(data,indent=2)+'\n');print('Final development selection',data['selectedFinalModel'],scores,flush=True)


if __name__=='__main__':main()
