#!/usr/bin/env python3
"""Build immutable patch/time/background cache; later experiments need no video."""
import argparse,json,hashlib,time
from pathlib import Path
import cv2,numpy as np
from tools.robust_background import Background
from tools.local_background_inpainting import predict
from tools.ball_image_model import render
from tools.fit_physics_ball_trajectory import ModelBridge,Projector

ROOT=Path(__file__).resolve().parent.parent


def main():
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,default=ROOT/'artifacts/camera-pipeline/background-verification-20261117')
    p.add_argument('--kpi',type=Path,default=ROOT/'artifacts/camera-pipeline/fitted-trajectory-residual-kpi-20261117');p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False);old=json.loads((a.kpi/'results.json').read_text());entries=[];bridge=ModelBridge(ROOT);start=time.perf_counter()
    try:
        for dataset in old['provenance']:
            frames=[r for r in old['frames'] if r['dataset']==dataset];frame_dir=a.source/'per-frame'/dataset
            manifest=json.loads((frame_dir/'manifest.json').read_text());report=json.loads((Path(manifest['evaluation'])/'summary.json').read_text())
            fit=json.loads(Path(manifest['fit']).read_text());config=json.loads(Path(fit['configurationSource']).read_text());projector=Projector(config['camera'],1)
            model=Background.load(Path(manifest['evaluation'])/'background-model.npz');controls={i:cv2.imread(str(frame_dir/f'frame-{i:06d}'/'observed.png'),0) for i in report['emptyTestFrames']}
            times=np.array([json.loads(s)['timeSeconds'] for s in (Path(manifest['fit']).parent/'review-final/frame-states.jsonl').read_text().splitlines()])
            exposure=report['exposureMs']/1000.;grid=np.arange(-.006,.0060001,.00003125);trajectory={}
            for j in range(0,len(frames),16):
                group=frames[j:j+16];query=[float(r['timeSeconds']+dt) for r in group for dt in grid]
                sim=bridge.request({'type':'simulateRobotShot','calibration':config['calibration'],'robotPose':config['robotPose'],
                     'shot':fit['directFit']['parameters'],'launchTimeSec':fit['directFit']['parameters']['launchTimeSec'],'times':query,'maxBounces':3})
                for k,r in enumerate(group):
                    samples=sim['samples'][k*len(grid):(k+1)*len(grid)]
                    if any(s is None for s in samples):raise ValueError('Invalid cached trajectory interval')
                    trajectory[r['frame']]=np.array([projector.project(s['position']) for s in samples])
            eligible=[r['frame'] for r in frames if r['mainEvaluation']];rank={f:i for i,f in enumerate(eligible)}
            for r in frames:
                i=r['frame'];points=trajectory[i];selected=abs(grid)<=exposure/2
                ext=points[selected];rad=ext[:,2]/2
                # Inpainting/search region covers16px translations, mode skew,
                # PSF and the final12px scoring halo. This region never changes.
                padding=64;x0=max(0,int(np.floor(min(ext[:,0]-rad)))-padding);x1=min(1280,int(np.ceil(max(ext[:,0]+rad)))+padding+1)
                y0=max(0,int(np.floor(min(ext[:,1]-rad)))-padding);y1=min(720,int(np.ceil(max(ext[:,1]+rad)))+padding+1);roi=(x0,y0,x1,y1)
                image=cv2.imread(str(frame_dir/f'frame-{i:06d}'/'observed.png'),0)[y0:y1,x0:x1].astype(np.float32)
                bg,var,valid=model.predict(r['timeSeconds'],roi);alpha,_=render(ext,roi)
                correction=predict(image,bg,var,valid,alpha>.005,margin_px=44,ring_px=12)
                mask=correction.hole&valid
                empty=np.empty((2,len(controls),y1-y0,x1-x0),np.float32)
                for j,(f,im) in enumerate(controls.items()):
                    measured=im[y0:y1,x0:x1].astype(float);b,v,good=model.predict(times[f],roi)
                    c=predict(measured,b,v,good,alpha>.005,margin_px=44,ring_px=12)
                    empty[0,j]=measured-b;empty[1,j]=measured-c.backgrounds[c.selected]
                folder=a.output/dataset/f'frame-{i:06d}';folder.mkdir(parents=True)
                np.savez(folder/'patch.npz',observedY=image,temporalBackgroundY=bg.astype(np.float32),backgroundY=correction.backgrounds[correction.selected].astype(np.float32),
                    observedMinusTemporalY=(image-bg).astype(np.float32),observedMinusBackgroundY=(image-correction.backgrounds[correction.selected]).astype(np.float32),
                    varianceY2=var,valid=valid,searchMask=mask,annulus=correction.ring,roi=np.array(roi),relativeTimes=grid,projected=points.astype(np.float32),
                    normalZ=np.array([projector.right[2],projector.up[2],-projector.forward[2]]),exposureSeconds=exposure,imageShape=np.array([720,1280]))
                np.save(folder/'emptyObservedMinusBackground.npy',empty)
                clipped=bool((x0==0 and mask[:,0].any()) or (y0==0 and mask[0,:].any()) or (x1==1280 and mask[:,-1].any()) or (y1==720 and mask[-1,:].any()))
                q=rank.get(i,-1);split='diagnostic' if q<0 or clipped else ('guard' if q%8 in [0,7] else ('test' if (q//8)%3==2 else 'train'))
                entry={'dataset':dataset,'frame':i,'timeSeconds':r['timeSeconds'],'path':str(folder.resolve()),'split':split,'originalMain':r['mainEvaluation'],
                    'searchMaskClipped':clipped,'radianceL0':report['radiance']['blur'],'fit':manifest['fit'],'fittedParameters':fit['directFit']['parameters'],
                    'exposureMs':report['exposureMs'],'correction':correction.selected,'emptyFrames':list(controls),'sensorSkewMs':3.413975,
                    'timingReference':'existing fitted PTS midpoint; scan centered at encoded viewport center; absolute AV unverified'}
                (folder/'metadata.json').write_text(json.dumps(entry,indent=2)+'\n');entries.append(entry)
            print(f'{dataset}: cached{len(frames)} patches and matched empty residual stacks',flush=True)
    finally:bridge.close()
    manifest={'schema':'ball-rendering-cache/v1','entries':entries,'buildSeconds':time.perf_counter()-start,'sourceKpi':str(a.kpi.resolve()),
        'searchMarginPx':44,'fitRadiusPx':16,'finalMarginPx':12,'trajectorySource':'retained image+audio directFit.parameters',
        'arrays':'decoded Y; signed residuals observed-minus-background; empty stack [temporal/corrected, timestamp,y,x]',
        'parametersHash':hashlib.sha256(json.dumps([e['fittedParameters'] for e in entries],sort_keys=True).encode()).hexdigest()}
    (a.output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print(f'Completed {len(entries)} patches in {manifest["buildSeconds"]:.1f}s',flush=True)


if __name__=='__main__':main()
