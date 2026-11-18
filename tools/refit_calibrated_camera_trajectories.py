#!/usr/bin/env python3
"""Reuse frozen RANSAC correspondences and direct centers with new K/D.

No line detection, RANSAC search, illumination or transparency optimization.
New outputs only; uses the shared physical trajectory simulator and audio factor.
"""
import argparse,copy,csv,json,os,time
from pathlib import Path
import cv2,numpy as np
from scipy.optimize import least_squares
from tools.fit_physics_ball_trajectory import Projector,ModelBridge,Observation,Fitter,first_table_interval,covariance_from_fit

ORDER=['launchTimeSec','speedMps','elevationDeg','aimDeg','spinRps']


def camera_from_solution(mode):
    k=np.array(mode['solution']['cameraMatrix']);w,h=mode['imageSize']
    return dict(fx=float(k[0,0]),fy=float(k[1,1]),cx=float(k[0,2]),cy=float(k[1,2]),referenceWidth=w,referenceHeight=h,distortion=mode['solution']['distortionOpenCV'])


def rotation_pose(R,C,old):
    forward=R[2];right=R[0];heading=np.arctan2(forward[1],forward[0]);down=np.arcsin(-forward[2])
    base_right=np.array([np.sin(heading),-np.cos(heading),0]);base_up=np.array([np.sin(down)*np.cos(heading),np.sin(down)*np.sin(heading),np.cos(down)])
    roll=np.arctan2(right@base_up,right@base_right)
    return {**old,'alongM':float(C[0]-1.37),'distanceM':float(abs(C[1])-.7625),'heightAboveTableM':float(C[2]),'yawDeg':float(np.degrees(heading+np.pi/2)),'downDeg':float(np.degrees(down)),'rollDeg':float(np.degrees(roll)),'cameraSide':'right','coordinateVersion':3}


def refit_lines(calibration,monitor):
    ransac=calibration['ransac'];candidate=ransac['candidates'][0];camera=camera_from_solution(monitor['modes']['full-res']);scale=ransac['input']['width']/camera['referenceWidth']
    K=np.array([[camera['fx']*scale,0,(camera['cx']+.5)*scale-.5],[0,camera['fy']*scale,(camera['cy']+.5)*scale-.5],[0,0,1.]])
    D=np.array(camera['distortion']);oldpose={**calibration['pose'],'cameraSide':'right','coordinateVersion':3};old=Projector({**calibration['cameraIntrinsics'],'pose':oldpose},scale);R=np.stack([old.right,-old.up,old.forward]);C=old.position;rows=[]
    for oi,mi,error in candidate['matches']:
        model=ransac['modelLines'][mi];p=np.zeros((2,3));p[:,model['axis']]=[-model['extent'],model['extent']];p[:,1-model['axis']]=model['value'];p[:,2]=model['z']
        # Saved RANSAC frame was flipped180deg to select the right camera side.
        p[:,0]=1.37-p[:,0];p[:,1]*=-1
        ends=np.array(ransac['observedLines'][oi]);pixels=ends[0]+np.linspace(.05,.95,10)[:,None]*(ends[1]-ends[0]);uv=cv2.undistortPoints(pixels[:,None,:],K,D,P=K).reshape(-1,2)
        rows.append(dict(observation=oi,model=mi,group=model['group'],world=p,observed=pixels,ideal=uv,weight=.5 if model['group']=='net' else 1.))
    initial=np.r_[cv2.Rodrigues(R)[0].ravel(),C]
    def errors(v,weighted=True):
        rr=cv2.Rodrigues(v[:3])[0];values=[]
        for row in rows:
            uv=cv2.projectPoints(row['world'],v[:3],-rr@v[3:],K,np.zeros(5))[0].reshape(2,2);line=np.cross([*uv[0],1],[*uv[1],1]);line/=np.linalg.norm(line[:2]);values.extend((np.c_[row['ideal'],np.ones(10)]@line)*(row['weight'] if weighted else 1))
        return np.array(values)
    fit=least_squares(errors,initial,loss='soft_l1',f_scale=1.5,max_nfev=120)
    if not fit.success:raise ValueError('Line pose refit did not converge')
    R=cv2.Rodrigues(fit.x[:3])[0];C=fit.x[3:]
    if C[2]<=0 or C[1]<=.7625:raise ValueError('Refitted camera is on wrong table side')
    pose=rotation_pose(R,C,oldpose);check=Projector({**camera,'pose':pose},1);np.testing.assert_allclose(np.stack([check.right,-check.up,check.forward]),R,atol=1e-8)
    report=dict(success=bool(fit.success),pose=pose,positionM=C.tolist(),rotation=R.tolist(),inputWidth=ransac['input']['width'],inputHeight=ransac['input']['height'],matches=[list(x) for x in candidate['matches']],groups=[r['group'] for r in rows],
                residualBeforeWeightedRmsPx=float(np.sqrt(np.mean(errors(initial)**2))),residualAfterWeightedRmsPx=float(np.sqrt(np.mean(errors(fit.x)**2))),residualAfterUnweightedRmsPx=float(np.sqrt(np.mean(errors(fit.x,False)**2))),
                residualByMatch=[dict(observation=r['observation'],model=r['model'],group=r['group'],rmsPx=float(np.sqrt(np.mean(errors(fit.x,False)[i*10:i*10+10]**2)))) for i,r in enumerate(rows)],
                notes=['Fixed winning RANSAC assignments, no resampling or reassignment.10 points per original observed segment; Brown-undistort observations before ideal-line distance.','All13 matches retained; net-tape matches half weight due height/shape uncertainty; robust soft_l1 scale1.5px.6DOF pose; no synthetic old-table constraints.','Match coordinates belong to downsampled still image, so use independent full-res still calibration, then apply fitted physical pose with native720p240 intrinsics.','Focus calibration2.542138 vs recordings1.2067089; user-authorized provisional application.'])
    return pose,report


def frame_observations(frames,rows,original_frames,scan=-.003413975):
    observations=[];records=[]
    for f in frames:
        row=rows[f['frame']];current=f['finiteDisk'];x,y=current['displayCenterPx'];time=f['timeSeconds'];rowtime=time+scan*((y+.5)/720-.5)
        # Use measured exposure-row centers rather than old-camera nominal
        # centers, avoiding silently retaining an old velocity/timing correction.
        sigma=2.
        if np.max(abs(np.array(row['offsetPx'])-row['sourceAnchor']))>=2.99:sigma=4.
        diameter=current.get('shapeDiameterPx',12.)
        observation=Observation(f['frame'],rowtime,x,y,diameter,sigma,10.)
        record=dict(frame=f['frame'],timeSeconds=time,rowTimeSeconds=rowtime,xPx=x,yPx=y,sigmaPx=sigma,validSource=row['sourceValid'],originalSupport=f['frame'] in original_frames)
        records.append(record)
        if row['sourceValid'] and f['frame'] in original_frames:observations.append(observation)
    return observations,records


def fit_shot(bridge,config,observations,initial):
    projector=Projector(config['camera'],1);fitter=Fitter(bridge,config,observations,{},projector)
    result=least_squares(fitter.observation_residuals,initial,bounds=(fitter.bounds_low,fitter.bounds_high),loss='soft_l1',f_scale=2,max_nfev=220,x_scale=[.05,1.5,5,5,20])
    if not result.success:raise ValueError('Physics fit did not converge: '+result.message)
    return result,fitter


def center_errors(projector,observations,sim):
    return [float(np.linalg.norm(np.array(projector.project(s['position'])[:2])-[o.x,o.y])) if s and projector.project(s['position']) else None for o,s in zip(observations,sim['samples'])]


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--intrinsics',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--cores',type=int,default=12);a=p.parse_args();start=time.perf_counter();a.output.mkdir(parents=True,exist_ok=False)
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:min(12,max(1,a.cores))]));cv2.setNumThreads(1)
    run=json.loads((a.run/'results.json').read_text());ref=json.loads((Path(run['reference'])/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());context=json.loads((a.run/'trajectory-context.json').read_text());monitor=json.loads(a.intrinsics.read_text());results=[];bridge=ModelBridge(Path.cwd());poses={}
    canonical_manifest=next(Path(e['fit']).parent.parent/'manifest.json' for e in models['entries'] if e['dataset']=='fast4ms')
    canonical=json.loads(canonical_manifest.read_text())['developerSettings']['calibration']
    try:
        for ds in context['datasets']:
            name=ds['name'];entry=next(e for e in models['entries'] if e['dataset']==name);oldfit=json.loads(Path(entry['fit']).read_text());oldcfg=json.loads(Path(oldfit['configurationSource']).read_text());source=Path(oldfit['configurationSource']).parent;manifest=json.loads((source/'manifest.json').read_text());calibration=manifest.get('developerSettings',{}).get('calibration',canonical);key=json.dumps(calibration['ransac'],sort_keys=True)
            for field in ['alongM','distanceM','heightAboveTableM','yawDeg','downDeg','rollDeg']:
                if abs(oldcfg['camera']['pose'][field]-calibration['pose'][field])>1e-7:raise ValueError('Saved line matches belong to a different historical camera pose')
            if key not in poses:poses[key]=refit_lines(calibration,monitor)
            pose,pose_report=poses[key];root=a.output/name;root.mkdir();(root/'extrinsics.json').write_text(json.dumps(pose_report,indent=2)+'\n')
            # Separate mirrored dataset; source capture/video/audio symlinks stay
            # immutable and preserve original timing/metadata for review tooling.
            for filename in manifest['files']:
                original=source/filename
                if original.exists():(root/filename).symlink_to(original.resolve())
            (root/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
            config=copy.deepcopy(oldcfg);config['camera']={**camera_from_solution(monitor['modes']['720p240']),'pose':pose};config['calibrationValidity']={'camera':False,'robot':False};config['intrinsicCalibrationSource']=str(a.intrinsics.resolve());config['extrinsicCalibrationSource']=str((root/'extrinsics.json').resolve());config['calibrationTransferWarning']='Applied provisional different-focus intrinsics,2.542138 vs1.2067089diopters.'
            rows={r['frame']:r for r in run['frames'] if r['dataset']==name};original_frames=set(oldfit['supportSelection']['usedFrames']);observations,measurements=frame_observations(ds['frames'],rows,original_frames)
            initial=np.array([oldfit['directFit']['parameters'][k] for k in ORDER]);oldresult,oldfitter=fit_shot(bridge,oldcfg,observations,initial)
            fit,fitter=fit_shot(bridge,config,observations,oldresult.x)
            # Monotonic support trimming prevents catch-net/off-table motion
            # entering the refit. Never add new frames beyond original support.
            for iteration in range(6):
                selected,excluded=first_table_interval(observations,fitter.simulate(fit.x)['samples'],config['calibration']['table'],margin=.02)
                if len(selected)<12:raise ValueError('Insufficient supported direct centers')
                if len(selected)==len(observations):break
                observations=selected;fit,fitter=fit_shot(bridge,config,observations,fit.x)
            else:raise ValueError('Table support failed to stabilize')
            # Update only acoustic propagation using the same observed peak;
            # absolute AV calibration remains unverified and sigma unchanged.
            audio=config['capture'].get('audioAssociation') or {};arrival=(audio.get('association') or {}).get('arrivalVideoTimeSeconds')
            if arrival is not None:
                bounce=fitter.simulate(fit.x)['bounces'][0];distance=np.linalg.norm(np.array([bounce['position'][k] for k in 'xyz'])-fitter.projector.position);config['capture']['bounceAudioTimeSec']=arrival-distance/343.;config['capture']['audioAssociation']['estimatedImpactVideoTimeSeconds']=config['capture']['bounceAudioTimeSec'];config['capture']['audioAssociation']['estimatedPropagationSeconds']=distance/343.;fit,fitter=fit_shot(bridge,config,observations,fit.x)
            oldresult,oldfitter=fit_shot(bridge,oldcfg,observations,oldresult.x)
            final=fitter.simulate(fit.x);oldsim=oldfitter.simulate(oldresult.x);parameters=dict(zip(ORDER,map(float,fit.x)));supported=[o.frame for o in observations];support=dict(policy='first continuous table interval; original support and valid direct-center measurements only',usedFrames=supported,rawObservations=len(measurements),excludedFrames=[r['frame'] for r in measurements if r['frame'] not in set(supported)])
            newerrors=center_errors(fitter.projector,observations,final);oldsame=Fitter(bridge,oldcfg,observations,{},Projector(oldcfg['camera'],1));oldsim_same=oldsame.simulate(oldresult.x);olderrors=center_errors(oldsame.projector,observations,oldsim_same)
            report=copy.deepcopy(oldfit);report.update(configurationSource=str((root/'physics-config-audio.json').resolve()),modelBounces=final['bounces'],observationCount=len(observations),supportSelection=support,quality={'imageConsistencyAccepted':float(np.median(newerrors))<6,'parametersNearBounds':[],'reason':None},audioBounceConstraint=config['capture'].get('audioAssociation'))
            report['imageWorkWidth']=1280
            report['observationFit']=dict(parameters=parameters,cost=float(fit.cost),optimality=float(fit.optimality),evaluations=fit.nfev,covariance=covariance_from_fit(fit));report['observationFit']['covariance']['parameterOrder']=ORDER
            report['directFit']=dict(parameters=parameters,success=bool(fit.success),accepted=False,cost=float(fit.cost),message='Retained robust shared physics fit to saved direct-image-aligned centers plus audio; no new appearance optimization',evaluations=0)
            report['modelRequests']=fitter.requests;report['modelRequestsScope']='final audio/center fitter only; earlier initialization stages excluded';report['backgroundModel']='Reused saved direct-alignment reference; no background refit'
            report['reportedEstimate'].update(extrinsicsValidated=False,launchSpeedMps=None,launchSpeedReliable=False,launchSpeedCandidateMps=parameters['speedMps'],spinRps=None,spinObservable=False,spinCandidateRps=parameters['spinRps'],reason='Provisional different-focus intrinsics; fixed default robot extrinsics; conditional estimates only')
            report['calibrationRefit']=dict(intrinsicsSource=str(a.intrinsics.resolve()),extrinsicsSource=str((root/'extrinsics.json').resolve()),measurementSource=str(a.run.resolve()),rollingShutterSeconds=-.003413975,centerTimeConvention='observed row exposure midpoint; nominal PTS plus existing provisional reverse-y scan',newAppearanceOptimization=False,matchedBaselineParameters=dict(zip(ORDER,map(float,oldresult.x))),matchedOldMedianCenterResidualPx=float(np.median(olderrors)),newMedianCenterResidualPx=float(np.median(newerrors)),matchedOldRmsCenterResidualPx=float(np.sqrt(np.mean(np.square(olderrors)))),newRmsCenterResidualPx=float(np.sqrt(np.mean(np.square(newerrors)))))
            fitroot=root/'physics-fit-refit';fitroot.mkdir();(root/'physics-config-audio.json').write_text(json.dumps(config,indent=2)+'\n');(fitroot/'physics-fit.json').write_text(json.dumps(report,indent=2)+'\n');(fitroot/'support-selection.json').write_text(json.dumps(support,indent=2)+'\n');(root/'measurements.json').write_text(json.dumps(measurements,indent=2)+'\n');(fitroot/'trajectory-samples.json').write_text(json.dumps({'frames':supported,'times':[o.time for o in observations],**final},indent=2)+'\n')
            # Review's detection markers use the same saved directly aligned
            # image centers; no old geometric projection is called a detection.
            bg=root/'background-analysis';bg.mkdir()
            with (source/'background-analysis/trajectory.csv').open() as source_csv:
                detected={int(r['frame']):r for r in csv.DictReader(source_csv)}
            with (bg/'trajectory.csv').open('w') as stream:
                writer=csv.DictWriter(stream,fieldnames=['frame','time_seconds','x_px','y_px','width_px','height_px']);writer.writeheader()
                for m in measurements:
                    if m['validSource'] and m['frame'] in detected:
                        raw=detected[m['frame']]
                        writer.writerow(dict(frame=m['frame'],time_seconds=m['timeSeconds'],x_px=m['xPx'],y_px=m['yPx'],width_px=raw['width_px'],height_px=raw['height_px']))
            summary=dict(dataset=name,root=str(root.resolve()),sourceDataset=str(source.resolve()),sourceFit=entry['fit'],parameters=parameters,originalParameters=oldfit['directFit']['parameters'],matchedOldParameters=dict(zip(ORDER,map(float,oldresult.x))),camera=config['camera'],metrics=report['calibrationRefit'],supportedFrames=len(supported),newBounces=final['bounces'],oldBounces=oldsim['bounces']);results.append(summary);print(name,json.dumps({'parameters':parameters,'support':len(supported),'oldMedian':float(np.median(olderrors)),'newMedian':float(np.median(newerrors))}),flush=True)
            (a.output/'progress.json').write_text(json.dumps(results,indent=2)+'\n')
    finally:bridge.close()
    output=dict(schema='calibrated-camera-trajectory-refit/v1',intrinsics=str(a.intrinsics.resolve()),sourceRun=str(a.run.resolve()),coreCap=min(12,a.cores),actualAffinity=sorted(os.sched_getaffinity(0)),datasets=results,seconds=time.perf_counter()-start,notes=['User-authorized use of different-focus calibration; not independent physical accuracy validation.','Fixed saved line assignments, native still/high-speed intrinsic models. Physical estimates use measured centers from previous direct alignment, not robot-command projected points.','Existing robot extrinsics, physical model, audio peak and provisional rolling shutter/AV convention retained; no transparency/lighting fitting.'])
    (a.output/'results.json').write_text(json.dumps(output,indent=2)+'\n');print('DONE',output['seconds'],flush=True)


if __name__=='__main__':os.nice(10);main()
