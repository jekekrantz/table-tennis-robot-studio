#!/usr/bin/env python3
"""Refit shared physics to corrected image centers, preserving the audio factor."""
import argparse,json
from pathlib import Path
import numpy as np
from scipy.optimize import least_squares
from tools.fit_physics_ball_trajectory import Fitter,ModelBridge,Projector,Observation,over_table
from tools.evaluate_ball_rendering_models import load_patch,basis_at

ROOT=Path(__file__).resolve().parent.parent
ORDER=['launchTimeSec','speedMps','elevationDeg','aimDeg','spinRps']


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);a=p.parse_args();root=a.directory
    data=json.loads((root/'results.json').read_text());scan,light=data['selectedFinalModel'].split('-');reports={};bridge=ModelBridge(ROOT)
    try:
        for dataset in dict.fromkeys(e['dataset'] for e in data['entries']):
            entries=[e for e in data['entries'] if e['dataset']==dataset];original=json.loads(Path(entries[0]['fit']).read_text());config=json.loads(Path(original['configurationSource']).read_text());projector=Projector(config['camera'],1)
            observations=[];corrected_targets={}
            for entry in entries:
                patch=load_patch(entry['path']);folder=root/dataset/f"frame-{entry['frame']:06d}";meta=json.loads((folder/(scan+'-'+light+'.json')).read_text())
                projected=np.array([np.interp(0,patch['relativeTimes'],patch['projected'][:,j]) for j in range(4)])
                target=projected[:2]+np.array(meta['offsetPx']);corrected_targets[entry['frame']]=target
                if entry['split']=='train' and not meta['boundaryHit']:
                    observations.append(Observation(entry['frame'],entry['timeSeconds'],*target,projected[2],2.,10.))
            if len(observations)<12:raise ValueError('Insufficient unconstrained corrected-center training measurements')
            fitter=Fitter(bridge,config,observations,{},projector);initial=np.array([original['directFit']['parameters'][k] for k in ORDER])
            fitted=least_squares(fitter.observation_residuals,initial,bounds=(fitter.bounds_low,fitter.bounds_high),loss='soft_l1',f_scale=2.,max_nfev=200,x_scale=[.05,1.5,5,5,20])
            parameters=dict(zip(ORDER,map(float,fitted.x)));all_times=[]
            for entry in entries:
                patch=load_patch(entry['path']);all_times.extend((entry['timeSeconds']+patch['relativeTimes']).tolist())
            common={'type':'simulateRobotShot','calibration':config['calibration'],'robotPose':config['robotPose'],'shot':parameters,'launchTimeSec':parameters['launchTimeSec'],'maxBounces':3}
            center_sim=bridge.request({**common,'times':[e['timeSeconds'] for e in entries]})
            report={'parameters':parameters,'initialParameters':original['directFit']['parameters'],'trainingFrames':[o.frame for o in observations],
                'success':bool(fitted.success),'optimizerMessage':fitted.message,'centerSigmaPx':2.,'diameterSigmaLog':10.,'priorNote':'existing weak command/audio priors retained; fixed camera and robot extrinsics',
                'model':scan+'-'+light,'frames':[],'imageAccuracyOnly':True}
            for j in range(0,len(entries),16):
                group=entries[j:j+16];grids=[load_patch(e['path'])['relativeTimes'] for e in group]
                sim=bridge.request({**common,'times':[float(e['timeSeconds']+dt) for e,g in zip(group,grids) for dt in g]})
                cursor=0
                for e,grid in zip(group,grids):
                    states=sim['samples'][cursor:cursor+len(grid)];cursor+=len(grid)
                    if any(s is None for s in states):continue
                    patch=load_patch(e['path']);patch['projected']=np.array([projector.project(s['position']) for s in states])
                    basis=basis_at(patch,scan,samples=32);folder=root/dataset/f"frame-{e['frame']:06d}";np.savez(folder/'physical-refit.npz',basis=basis,projected=patch['projected'])
            for entry,sample in zip(entries,center_sim['samples']):
                point=projector.project(sample['position']);error=float(np.linalg.norm(np.array(point[:2])-corrected_targets[entry['frame']]))
                report['frames'].append({'frame':entry['frame'],'split':entry['split'],'centerResidualPx':error,'overTable':over_table(sample['position'],config['calibration']['table'])})
            reports[dataset]=report;print(dataset,'physical refit test-center median',np.median([f['centerResidualPx'] for f in report['frames'] if f['split']=='test']),flush=True)
    finally:bridge.close()
    data['physicalRefits']=reports;(root/'results.json').write_text(json.dumps(data,indent=2)+'\n')


if __name__=='__main__':main()
