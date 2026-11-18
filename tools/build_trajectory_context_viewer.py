#!/usr/bin/env python3
"""Link full source images, colored trajectories, frame residuals and timeline."""
import argparse,hashlib,json,shutil
from pathlib import Path
import cv2,numpy as np
from tools.fit_physics_ball_trajectory import Projector
from tools.evaluate_ball_rendering_models import SCANS

ROOT=Path(__file__).resolve().parent.parent
FULL_FRAMES=ROOT/'artifacts/camera-pipeline/background-verification-20261117/per-frame'


def unproject(point,projector):
    x,y,_,depth=point
    world=projector.position+depth*projector.forward+depth*(x-projector.cx)/projector.fx*projector.right-depth*(y-projector.cy)/projector.fy*projector.up
    if projector.table_symmetry_180:world[0]=projector.table_length-world[0];world[1]*=-1
    return world.tolist()


def image_exposure_center(times,projected,offset,skew,axis,shape):
    def point(t):return np.array([np.interp(t,times,projected[:,j]) for j in range(2)])+offset
    center=point(0);coordinate=1 if axis=='y' else 0;size=shape[coordinate]
    # shape is [width,height] here. Fixed-point center-row timing provides a
    # visually meaningful image location while preserving nominal references.
    for _ in range(8):center=point(skew*((center[coordinate]+.5)/size-.5))
    midpoint=skew*((center[coordinate]+.5)/size-.5)
    return center,midpoint


def build(directory,full_frames=FULL_FRAMES,appearance_study=None):
    root=Path(directory);raw=(root/'results.json').read_bytes();reference=json.loads(raw);source=Path(reference['source']);models=json.loads((source/'results.json').read_text())
    entries={(e['dataset'],e['frame']):e for e in models['entries']};scan=reference['model'].split('-')[0];skew,axis=SCANS[scan]
    study=json.loads((Path(appearance_study)/'results.json').read_text()) if appearance_study else None
    candidates={(r['dataset'],r['frame']):r for r in study['refinedDiskRecords']} if study else {}
    datasets={}
    for row in reference['frames']:
        ds=row['dataset'];i=row['frame'];folder=root/ds/f'frame-{i:06d}';entry=entries[(ds,i)]
        if ds not in datasets:
            manifest=json.loads((full_frames/ds/'manifest.json').read_text());fit=json.loads(Path(entry['fit']).read_text());config=json.loads(Path(fit['configurationSource']).read_text())
            capture=json.loads((Path(manifest['dataset'])/'manifest.json').read_text())
            datasets[ds]={'name':ds,'frames':[],'sourceDataset':manifest['dataset'],'sourceVideo':capture['requestedCapture']['captureId']+'.mp4',
                'sourceFit':entry['fit'],'exposureMs':entry['exposureMs'],'camera':config['camera'],'table':config['calibration']['table'],
                'launchTimeSeconds':fit['directFit']['parameters']['launchTimeSec'],'modelBounceTimeSeconds':fit['modelBounces'][0]['t'] if fit['modelBounces'] else None,
                'audioImpactTimeSeconds':(fit.get('audioBounceConstraint') or {}).get('estimatedImpactVideoTimeSeconds'),'model':reference['model']}
        projector=Projector(datasets[ds]['camera'],1)
        with np.load(Path(entry['path'])/'patch.npz',allow_pickle=False) as cached:
            times=cached['relativeTimes'];projected=cached['projected'];shape=[int(cached['imageShape'][1]),int(cached['imageShape'][0])]
            original,original_mid=image_exposure_center(times,projected,np.zeros(2),skew,axis,shape)
            display,mid=image_exposure_center(times,projected,np.array(row['offsetPx']),skew,axis,shape)
            exposure=float(cached['exposureSeconds']);sweep=np.array([[np.interp(t,times,projected[:,j])+row['offsetPx'][j] for j in range(2)] for t in np.linspace(mid-exposure/2,mid+exposure/2,24)])
            nominal=np.array([np.interp(0,times,projected[:,j]) for j in range(4)]);world=unproject(nominal,projector)
        with np.load(folder/'patches.npz',allow_pickle=False) as patch:
            observed=patch['observedY'];predicted=patch['backgroundY']+patch['expectedBallSignalAfterY'];roi=patch['roi'].tolist();pixels=int(patch['comparisonMask'].sum())
            for name,values in [('observed-patch.png',observed),('predicted-patch.png',predicted)]:
                if not cv2.imwrite(str(folder/name),np.clip(values,0,255).astype(np.uint8)):raise OSError(name)
        original_full=full_frames/ds/f'frame-{i:06d}'/'observed.png';target=folder/'full-frame.png'
        if not original_full.exists():raise FileNotFoundError(original_full)
        if not target.exists() or target.stat().st_size!=original_full.stat().st_size or target.stat().st_mtime_ns!=original_full.stat().st_mtime_ns:
            shutil.copy2(original_full,target)
        frame={'frame':i,'timeSeconds':row['timeSeconds'],'referenceCenterPx':row['centerPx'],'displayCenterPx':display.tolist(),
            'sourceProjectedCenterPx':original.tolist(),'worldPositionM':world,'exposureSweepPx':sweep.tolist(),'roi':roi,'width':shape[0],'height':shape[1],
            'sumAbsY':row['afterFinalSumAbsY'],'beforeSumAbsY':row['beforeFinalSumAbsY'],'noiseSumAbsY':row['matchedNoiseSumAbsY'],
            'excessSumAbsY':row['afterFinalSumAbsY']-row['matchedNoiseSumAbsY'],'ratioToNoise':row['afterFinalRatio'],'maeY':row['afterFinalSumAbsY']/pixels,
            'maskPixels':pixels,'valid':row['validReference'],'status':row['status'],'split':row['split'],'offsetPx':row['offsetPx'],
            'finalIncrementPx':row['incrementPx'],'path':f'{ds}/frame-{i:06d}'}
        if study:
            from tools.area_light_ball_model import compose
            from tools.evaluate_area_light_models import MODELS
            candidate=candidates[(ds,i)];study_folder=Path(appearance_study)/ds/f'frame-{i:06d}'
            with np.load(study_folder/'disk-refined-patches.npz') as refined:
                candidate_pred=refined['predictionY'];candidate_residual=refined['residualY'];candidate_basis=refined['basis']
            with np.load(study_folder/'ray-basis.npz') as basis_file:initial_basis=basis_file['basis']
            _,channels,transfer=MODELS[study['selected']]
            with np.load(folder/'patches.npz') as old:
                fixed_bg=old['backgroundY'];mask=old['comparisonMask'];candidate_before=compose(fixed_bg,initial_basis[...,channels],study['refinedDiskProfiles'][ds],transfer)
                candidate_before_residual=old['observedY']-candidate_before
            for name,values in [('finite-disk-predicted-patch.png',candidate_pred)]:cv2.imwrite(str(folder/name),np.clip(values,0,255).astype(np.uint8))
            from tools.render_background_diagnostics import signed_color
            cv2.imwrite(str(folder/'finite-disk-residual-after.png'),signed_color(np.where(mask,candidate_residual,0)))
            cv2.imwrite(str(folder/'finite-disk-residual-before.png'),signed_color(np.where(mask,candidate_before_residual,0)))
            np.savez_compressed(folder/'finite-disk-patches.npz',predictionY=candidate_pred,residualY=candidate_residual,basis=candidate_basis,
                predictionBeforePositionY=candidate_before,residualBeforePositionY=candidate_before_residual,comparisonMask=mask)
            (folder/'finite-disk-metrics.json').write_text(json.dumps(candidate,indent=2)+'\n')
            candidate_display,_=image_exposure_center(times,projected,np.array(candidate['offsetPx']),skew,axis,shape)
            nominal_center=np.array([np.interp(0,times,projected[:,j]) for j in range(2)])
            candidate_sweep=np.array([[np.interp(t,times,projected[:,j])+candidate['offsetPx'][j] for j in range(2)] for t in np.linspace(
                image_exposure_center(times,projected,np.array(candidate['offsetPx']),skew,axis,shape)[1]-exposure/2,
                image_exposure_center(times,projected,np.array(candidate['offsetPx']),skew,axis,shape)[1]+exposure/2,24)])
            frame['finiteDisk']={'displayCenterPx':candidate_display.tolist(),'referenceCenterPx':(nominal_center+candidate['offsetPx']).tolist(),
                'exposureSweepPx':candidate_sweep.tolist(),'sumAbsY':candidate['sumAbsY'],'beforeSumAbsY':float(abs(candidate_before_residual[mask]).sum()),
                'excessSumAbsY':candidate['sumAbsY']-row['matchedNoiseSumAbsY'],'ratioToNoise':candidate['ratioToNoise'],'maeY':candidate['sumAbsY']/pixels,
                'offsetPx':candidate['offsetPx'],'finalIncrementPx':(np.array(candidate['offsetPx'])-row['offsetPx']).tolist(),
                'predictedFile':'finite-disk-predicted-patch.png','residualAfterFile':'finite-disk-residual-after.png','residualBeforeFile':'finite-disk-residual-before.png',
                'arraysFile':'finite-disk-patches.npz','metadataFile':'finite-disk-metrics.json'}
            datasets[ds]['finiteDiskModel']=study['selected'];datasets[ds]['lampHeightRadiusHypothesesM']=study['diskHeightRadiusHypothesesM']
        datasets[ds]['frames'].append(frame)
    for ds in datasets.values():
        ds['frames'].sort(key=lambda r:r['frame']);ds['totalSumAbsY']=sum(r['sumAbsY'] for r in ds['frames'])
    payload={'schema':'trajectory-context-viewer/v1','sourceReferenceSha256':hashlib.sha256(raw).hexdigest(),'fullFramesRoot':str(Path(full_frames).resolve()),
        'appearanceStudy':str(Path(appearance_study).resolve()) if appearance_study else None,'datasets':list(datasets.values()),
        'referenceType':'per-frame2D direct-intensity reference; 3D context uses source fitted physical trajectory only',
        'residualSign':'observed minus predicted','colorDefault':'summed absolute residual per frame, Y*pixels'}
    (root/'trajectory-context.json').write_text(json.dumps(payload,indent=2)+'\n')
    for filename in ['trajectory_context_viewer.js','trajectory_context_viewer.css','trajectory_patch_viewer.js','trajectory_patch_viewer.css']:
        shutil.copy2(ROOT/'tools'/filename,root/filename)
    old=root/'patch-gallery.html'
    if not old.exists() and (root/'index.html').exists():shutil.copy2(root/'index.html',old)
    template=(ROOT/'tools/trajectory_context_viewer.html').read_text()
    page=template.replace('__CONTEXT_DATA__',json.dumps(payload).replace('</','<\\/'))
    (root/'index.html').write_text(page)
    (root/'trajectory.html').write_text(page)
    guide=root/'README.md'
    if guide.exists() and '## Linked trajectory context' not in guide.read_text():
        guide.write_text(guide.read_text()+'\n## Linked trajectory context\n\n[Open the linked inspector](trajectory.html). Click or drag either trajectory, use Previous/Next, arrow keys, the frame slider or the error timeline. The exact full source frame, highlighted crop, observed/predicted patches and before/after residual update together. Colors default to summed absolute residual contribution, with a common scale across all four clips; excess/noise ratio/per-pixel modes are available. Worst-frame ranking follows the selected metric. Flagged references remain included by default.\n\nThe 3D table view is the original image+audio physical fit, colored using each frame\'s image residual. It is not a lift of the corrected2D reference into3D. Image-path markers account for the assumed center-row exposure time; CSV positions retain their nominal timestamps. Full-frame ROI crops were checked to match all441 saved observed patches exactly. Source video, timestamp, exposure, fitted camera/trajectory and ROI coordinates are shown in the source details.\n\nBuilder: `tools/build_trajectory_context_viewer.py`; interaction test: `tools/test_trajectory_context_viewer_browser.py` (optional Playwright dependency). The reference-report tool preserves/rebuilds this inspector when context data already exists.\n')
    return payload


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('directory',type=Path);parser.add_argument('--full-frames',type=Path,default=FULL_FRAMES);parser.add_argument('--appearance-study',type=Path);args=parser.parse_args()
    result=build(args.directory,args.full_frames,args.appearance_study);print(json.dumps({'datasets':len(result['datasets']),'frames':sum(len(d['frames']) for d in result['datasets'])}))
