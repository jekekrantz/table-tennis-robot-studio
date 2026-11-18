#!/usr/bin/env python3
"""Full four-clip fixed-background, joint light/elliptical direct-alignment run."""
import argparse,json,time,hashlib
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import numpy as np
from tools.fit_deformable_ball_alignment import job,shape_matrix
from tools.fit_directional_ambient import fit as fit_light,evaluate
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.area_light_ball_model import camera_geometry
from tools.alternate_illumination_alignment import costs,summary


def score(c,q):
    pred,b,_=evaluate(c,q);co=costs(pred-c['patch']['observedY'],c['mask']);co.update(frame=c['frame'],dataset=c['dataset'],split=c['split'],noiseSumAbsY=c['noise'],ratio=co['sumAbsY']/c['noise'],offsetPx=list(c['offset']),shapeLog=c.get('shapeLog',[0,0,0]))
    return co


def score_job(task):return score(*task)

def main():
    p=argparse.ArgumentParser();p.add_argument('--study',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=8);p.add_argument('--rounds',type=int,default=2);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False);start=time.perf_counter()
    study=json.loads((a.study/'results.json').read_text());reference=Path(study['reference']);raw=(reference/'results.json').read_bytes();ref=json.loads(raw);models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};rows={(r['dataset'],r['frame']):r for r in study['refinedDiskRecords']};cases=[];profiles={};stages=[]
    for original in ref['frames']:
        ds=original['dataset'];f=original['frame'];entry=entries[ds,f];row=rows[ds,f];source=json.loads(Path(entry['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text())
        with np.load(reference/ds/f'frame-{f:06d}'/'patches.npz') as z:mask=z['comparisonMask'].copy()
        baseline_path=a.study/ds/f'frame-{f:06d}'/'disk-refined-patches.npz'
        with np.load(baseline_path) as z:baseline=z['predictionY'].copy()
        light=study['refinedDiskProfiles'][ds];profiles.setdefault(ds,np.array([*study['lampXYHypothesisM'],light[1]/100,light[0]/100,0,0,0]))
        cases.append({'dataset':ds,'frame':f,'split':row['split'],'patch':load_patch(entry['path']),'offset':np.array(row['offsetPx']),'sourceAnchor':row['offsetPx'],'shapeLog':[0.,0.,0.],'shapeMatrix':np.eye(2),'camera':camera_geometry(Projector(config['camera'],1)),'scan':SCANS[ref['model'].split('-')[0]],'mask':mask,'baseline':baseline,'baselineSAD':row['sumAbsY'],'noise':row['noiseSumAbsY'],'sourceStatus':original['status'],'sourceValid':original['validReference'],'optimizationLightSamples':16})
    bounds={ds:[(q[0]-2,q[0]+2),(q[1]-2,q[1]+2)] for ds,q in profiles.items()}
    def record(name,rows,extra=None):
        sums={ds:summary([r for r in rows if r['dataset']==ds]) for ds in profiles};s={'name':name,'profiles':{k:v.tolist() for k,v in profiles.items()},'records':rows,'summary':sums,'extra':extra};stages.append(s);(a.output/'progress.json').write_text(json.dumps({'stages':stages,'seconds':time.perf_counter()-start},indent=2)+'\n');print(name,json.dumps({ds:{sp:round(v['ratio'],3) for sp,v in splits.items()} for ds,splits in sums.items()}),flush=True)
    def scores():
        with ProcessPoolExecutor(max_workers=a.workers) as pool:return list(pool.map(score_job,[(c,profiles[c['dataset']]) for c in cases]))
    base=[]
    for c in cases:
        co=costs(c['baseline']-c['patch']['observedY'],c['mask']);co.update(dataset=c['dataset'],frame=c['frame'],split=c['split'],noiseSumAbsY=c['noise'],ratio=co['sumAbsY']/c['noise'],offsetPx=list(c['offset']),shapeLog=[0,0,0]);base.append(co)
    record('baseline',base)
    for round_index in range(a.rounds+1):
        # Train-only shared illumination, with currently fixed per-frame shape.
        fits={}
        for ds in profiles:
            train=[c for c in cases if c['dataset']==ds and c['split']=='train' and c['sourceValid']];initial=profiles[ds].copy();fitted,hist,secs=fit_light(train,initial,a.workers,xy_bounds=bounds[ds]);initial_cost=sum(h['sumAbsY'] for h in [score(c,initial) for c in train]);candidate_cost=sum(h['sumAbsY'] for h in [score(c,fitted.x) for c in train]);accepted=bool(fitted.success and candidate_cost<=initial_cost+1e-6)
            if accepted:profiles[ds]=fitted.x
            fits[ds]={'accepted':accepted,'success':bool(fitted.success),'message':str(fitted.message),'seconds':secs,'history':hist,'fitFrames':[c['frame'] for c in train]}
        record(f'round-{round_index:02d}-light',scores(),fits)
        if round_index==a.rounds:break
        tasks=[]
        for c in cases:
            c['q']=profiles[c['dataset']];c['startParameters']=[0,0,*c['shapeLog']];tasks.append((c,'ellipse',a.output/f'round-{round_index+1:02d}'/c['dataset']))
        print('Aligning',len(tasks),'frames, round',round_index+1,flush=True)
        with ProcessPoolExecutor(max_workers=a.workers) as pool:
            futures={pool.submit(job,t):t[0] for t in tasks}
            for i,future in enumerate(as_completed(futures)):
                c=futures[future];out=future.result();c['offset']=c['offset']+np.array(out['parameters'][:2]);c['shapeLog']=out['parameters'][2:];c['shapeMatrix']=shape_matrix(c['shapeLog'])
                if (i+1)%40==0:print('Aligned',i+1,'/',len(tasks),flush=True)
        record(f'round-{round_index+1:02d}-alignment',scores())
    # Export final arrays after the final shared light refit without another fit.
    export=[]
    for c in cases:
        pred,b,_=evaluate(c,profiles[c['dataset']]);folder=a.output/'final'/c['dataset']/f"frame-{c['frame']:06d}";folder.mkdir(parents=True);r=c['patch']['observedY']-pred
        np.savez_compressed(folder/'patches.npz',observedY=c['patch']['observedY'],backgroundY=c['patch']['backgroundY'],foregroundY=c['patch']['observedMinusBackgroundY'],predictionY=pred,residualY=r,predictionBeforeY=c['baseline'],residualBeforeY=c['patch']['observedY']-c['baseline'],mask=c['mask'],coverage=b[...,0])
        m=score(c,profiles[c['dataset']]);m.update(sourceStatus=c['sourceStatus'],sourceValid=c['sourceValid'],shapeMatrix=c['shapeMatrix'].tolist(),sourceAnchor=c['sourceAnchor']);(folder/'metrics.json').write_text(json.dumps(m,indent=2)+'\n');export.append(m)
    out={'schema':'combined-ball-analysis/v1','sourceStudy':str(a.study.resolve()),'reference':str(reference.resolve()),'referenceSha256':hashlib.sha256(raw).hexdigest(),'stages':stages,'frames':export,'rounds':a.rounds,'seconds':time.perf_counter()-start,'workers':a.workers,'profiles':{k:v.tolist() for k,v in profiles.items()},'notes':['Shared measured overhead disk + nonnegative directional ambient, train-only light fitting.','Bounded per-exposure ellipse and center alignment with half/full pyramids;16 disk integration points during search,48 for acceptance/final scoring;64 exposure samples.','Centers remain within3px of original anchors; shapes bounded. Backgrounds/masks/noise unchanged.','Per-frame positions/shapes fitted to own images, not held-out physical accuracy. Source3D trajectories remain contextual fits.','Reflection, residual distortion and absolute AV offset unresolved. Bad source references retained and flagged.','No extra blur/sharpening or free exposure; rough-diffuse additions not used because previous ablations did not help.']};(a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print('DONE',out['seconds'],flush=True)
if __name__=='__main__':main()
