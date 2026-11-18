#!/usr/bin/env python3
"""Counterfactual geometry sensitivity, not a calibrated trajectory replacement.

Refit pose against synthetic OLD projected table boundaries to separate a camera
coordinate change from lens curvature. Does not pretend these are new table GT.
"""
import argparse,json,os
from pathlib import Path
import cv2,numpy as np
from scipy.optimize import least_squares
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from tools.fit_physics_ball_trajectory import Projector,ModelBridge


def project(points,K,D,R,C):
    return cv2.projectPoints(np.asarray(points,float),cv2.Rodrigues(R)[0],-R@C,K,D)[0].reshape(-1,2)


def pose_fit(points,pixels,K,D,R,C):
    initial=np.r_[cv2.Rodrigues(R)[0].ravel(),C]
    def residual(v):return (project(points,K,D,cv2.Rodrigues(v[:3])[0],v[3:])-pixels).ravel()
    fit=least_squares(residual,initial,max_nfev=120,xtol=1e-11,ftol=1e-11,gtol=1e-9)
    assert fit.success
    return cv2.Rodrigues(fit.x[:3])[0],fit.x[3:],float(np.sqrt(np.mean(residual(fit.x)**2)))


def stats(x):
    x=np.asarray(x);return dict(min=float(x.min()),median=float(np.median(x)),p95=float(np.percentile(x,95)),max=float(x.max()))


def distort_jacobian(normalized,K,D):
    h=1e-5;p=np.r_[normalized,1.];jac=[]
    for i in range(2):
        plus=p.copy();minus=p.copy();plus[i]+=h;minus[i]-=h
        jac.append((project([plus],K,D,np.eye(3),np.zeros(3))[0]-project([minus],K,D,np.eye(3),np.zeros(3))[0])/(2*h))
    return np.column_stack(jac)


def inverse_at_height(pixels,height,K,D,R,C):
    n=cv2.undistortPoints(np.asarray(pixels,float)[:,None,:],K,D).reshape(-1,2)
    rays=np.c_[n,np.ones(len(n))]@R
    t=(height-C[2])/rays[:,2]
    return C+t[:,None]*rays


def simulate(bridge,config,parameters,times):
    return bridge.request({'type':'simulateRobotShot','calibration':config['calibration'],'robotPose':config['robotPose'],
        'launchTimeSec':float(parameters[0]),'shot':dict(zip(['speedMps','elevationDeg','aimDeg','spinRps'],map(float,parameters[1:]))),'times':list(map(float,times)),'maxBounces':3})


def physical_sensitivity(bridge,config,fit,times,K,D,R,C):
    names=['launchTimeSec','speedMps','elevationDeg','aimDeg','spinRps'];initial=np.array([fit['observationFit']['parameters'][n] for n in names])
    original=simulate(bridge,config,initial,times);valid=np.array([s is not None for s in original['samples']]);times=times[valid];world=np.array([[s['position'][k] for k in ['x','y','z']] for s in original['samples'] if s is not None])
    old=Projector(config['camera'],1);target=np.array([old.project(dict(zip(['x','y','z'],p)))[:2] for p in world]);bounce=original['bounces'][0]['t']
    def residual(v):
        data=simulate(bridge,config,v,times);xyz=np.array([[s['position'][k] for k in ['x','y','z']] if s is not None else [0,0,-10] for s in data['samples']]);image=project(xyz,K,D,R,C)
        bt=data['bounces'][0]['t'] if data['bounces'] else bounce+.1
        return np.r_[(image-target).ravel(),(bt-bounce)/.02,(v-initial)/np.array([.1,2,8,12,30])]
    low=initial-np.array([.05,2,10,10,30]);high=initial+np.array([.05,2,10,10,30]);low[1]=max(2,low[1]);low[4]=max(-60,low[4]);high[4]=min(60,high[4])
    fitted=least_squares(residual,initial,bounds=(low,high),x_scale=[.01,1,3,3,10],max_nfev=80,ftol=1e-7,xtol=1e-7,gtol=1e-6)
    new=simulate(bridge,config,fitted.x,times);positions=np.array([[s['position'][k] for k in ['x','y','z']] for s in new['samples']]);error=positions-world
    return dict(parameterOrder=names,baseline=initial.tolist(),counterfactual=fitted.x.tolist(),delta=(fitted.x-initial).tolist(),success=bool(fitted.success),evaluations=fitted.nfev,
                positionChangeMm=stats(np.linalg.norm(error,axis=1)*1000),bounceChangeMs=(new['bounces'][0]['t']-bounce)*1000,
                landingChangeMm=float(np.linalg.norm(np.array(list(new['bounces'][0]['position'].values()))-np.array(list(original['bounces'][0]['position'].values())))*1000),
                imageRmsPx=float(np.sqrt(np.mean(residual(fitted.x)[:2*len(times)]**2))))


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--calibration',type=Path,required=True);parser.add_argument('--run',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);a=parser.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    calibration=json.loads(a.calibration.read_text());mode=calibration['modes']['720p240'];K=np.array(mode['solution']['cameraMatrix']);D=np.array(mode['solution']['distortionOpenCV'])
    run=json.loads((a.run/'results.json').read_text());ref=json.loads((Path(run['reference'])/'results.json').read_text());source=json.loads((Path(ref['source'])/'results.json').read_text());context=json.loads((a.run/'trajectory-context.json').read_text());reports=[]
    bridge=ModelBridge(Path.cwd())
    try:
        for ds in run['profiles']:
            entry=next(e for e in source['entries'] if e['dataset']==ds);fit=json.loads(Path(entry['fit']).read_text());cfgpath=Path(fit['configurationSource']);config=json.loads(cfgpath.read_text());old=Projector(config['camera'],1);R=np.stack([old.right,-old.up,old.forward]);C=old.position;oldK=np.array([[old.fx,0,old.cx],[0,old.fy,old.cy],[0,0,1.]])
            capture_path=next(p for p in cfgpath.parent.glob('single-tracking-*.json') if not p.stem.endswith(('-audio','-timing')));metadata=json.loads(capture_path.read_text())['recordingState']['appliedSettings']
            fields=['cameraId','physicalCameraId','sessionType','sensorOrientationDeg','focusDistanceDiopters','focalLengthMm','cropRegion','zoomRatio','videoStabilizationMode','opticalStabilizationMode','distortionCorrectionMode','recordingSize']
            profile={k:{'recorded':metadata.get(k),'calibrated':mode['profile'].get(k),'matches':metadata.get(k)==mode['profile'].get(k)} for k in fields}
            # Match synthetic old perimeter/stripe locations, not a dense plane
            # which would give undue weight to the table's empty interior.
            table=[]
            for y in [-.7625,-.7425,0,.7425,.7625]:table.extend([[x,y,0] for x in np.linspace(0,2.74,80)])
            for x in [0,.02,1.37,2.72,2.74]:table.extend([[x,y,0] for y in np.linspace(-.7625,.7625,50)])
            table=np.array(table);tp=project(table,oldK,np.zeros(5),R,C);valid=(tp[:,0]>=0)&(tp[:,0]<1280)&(tp[:,1]>=0)&(tp[:,1]<720)
            table=table[valid];tp=tp[valid];Rn,Cn,planeRms=pose_fit(table,tp,K,D,R,C)
            frames=next(d['frames'] for d in context['datasets'] if d['name']==ds);frames=[f for f in frames if f.get('worldPositionM') and f['valid']]
            world=np.array([f['worldPositionM'] for f in frames]);times=np.array([f['timeSeconds'] for f in frames]);oldpixels=project(world,oldK,np.zeros(5),R,C)
            fixed=project(world,K,D,R,C);compensated=project(world,K,D,Rn,Cn);pure=project(world,K,np.zeros(5),R,C)
            undistorted=cv2.undistortPoints(oldpixels[:,None,:],K,D,P=K).reshape(-1,2)
            atHeight=inverse_at_height(oldpixels,world[:,2],K,D,Rn,Cn)
            distortion_axes=[]
            for pixel in oldpixels:
                normalized=cv2.undistortPoints(pixel[None,None,:],K,D).ravel();J=distort_jacobian(normalized,K,D)@np.diag([1/K[0,0],1/K[1,1]])
                distortion_axes.append(np.linalg.svd(J,compute_uv=False))
            distortion_axes=np.array(distortion_axes)
            used=set(fit['supportSelection'].get('usedFrames',[]));supportedTimes=np.array([f['timeSeconds'] for f in frames if f['frame'] in used])
            sens=physical_sensitivity(bridge,config,fit,supportedTimes,K,D,Rn,Cn)
            record=dict(dataset=ds,configuration=str(cfgpath),profileComparison=profile,oldK=oldK.tolist(),newK=K.tolist(),distortion=D.tolist(),
                        focalChangePercent=[100*(K[0,0]/old.fx-1),100*(K[1,1]/old.fy-1)],principalPointChangePx=[K[0,2]-old.cx,K[1,2]-old.cy],
                        syntheticTablePoints=len(table),syntheticTableRmsPerCoordinatePx=planeRms,posePositionChangeMm=((Cn-C)*1000).tolist(),
                        poseRotationChangeDeg=float(np.degrees(np.arccos(np.clip((np.trace(Rn@R.T)-1)/2,-1,1)))),
                        projectionChangeFixedPosePx=stats(np.linalg.norm(fixed-oldpixels,axis=1)),projectionChangeCompensatedPosePx=stats(np.linalg.norm(compensated-oldpixels,axis=1)),
                        distortionOnlyUndistortShiftPx=stats(np.linalg.norm(undistorted-oldpixels,axis=1)),sameHeightPositionSensitivityMm=stats(np.linalg.norm(atHeight-world,axis=1)*1000),
                        distortionLocalAxisScalePercent=stats((distortion_axes-1).ravel()*100),distortionAnisotropyPercent=stats((distortion_axes[:,0]/distortion_axes[:,1]-1)*100),
                        syntheticPhysicalRefit=sens)
            np.savez_compressed(a.output/(ds+'-sensitivity.npz'),world=world,times=times,oldPixels=oldpixels,newFixedPosePixels=fixed,newPosePixels=compensated,pureIntrinsicsPixels=pure,undistortedPixels=undistorted,sameHeightPositions=atHeight,newRotation=Rn,newPosition=Cn,table=table,tablePixels=tp)
            reports.append(record);print(json.dumps(record),flush=True)
    finally:bridge.close()
    out=dict(calibrationSource=str(a.calibration.resolve()),calibrationSolution=mode['solution'],recordingModeProfile=mode['profile'],datasets=reports,
             notes=['Focus mismatch: calibration2.542diopters vs recorded1.2067. All old-video replacements are counterfactual sensitivity tests, not accepted calibration transfer.','Pose compensation fits new intrinsics against synthetic old projected table lines, not fresh measured table annotations; its residual measures incompatibility/curvature, not table calibration accuracy.','Same-height inversion assumes old trajectory heights are known and fixed; it is not a new 3D reconstruction.','Physical counterfactual uses existing shared drag/Magnus/bounce model and five shot parameters, fitting synthetic old image projections at supported timestamps.20ms old bounce-time constraint and weak parameter priors retained; camera/robot otherwise fixed. Numbers are model sensitivity, not corrected speed/spin estimates.','Actual source projector ignores distortion; ray/sphere renderer also assumes pinhole. New coefficients require consistent projection/unprojection/renderer and table extrinsic refit.','Held-out calibration RMS/stability are internal checkerboard validation, not table/ball trajectory ground truth. No original files modified.'])
    (a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n')
    fig,axes=plt.subplots(2,2,figsize=(12,8),layout='constrained')
    for r in reports:
        z=np.load(a.output/(r['dataset']+'-sensitivity.npz'));t=z['times']-z['times'][0]
        axes[0,0].plot(t,np.linalg.norm(z['newFixedPosePixels']-z['oldPixels'],axis=1),label=r['dataset'])
        axes[0,1].plot(t,np.linalg.norm(z['newPosePixels']-z['oldPixels'],axis=1),label=r['dataset'])
        axes[1,0].plot(t,np.linalg.norm(z['undistortedPixels']-z['oldPixels'],axis=1),label=r['dataset'])
        axes[1,1].plot(t,np.linalg.norm(z['sameHeightPositions']-z['world'],axis=1)*1000,label=r['dataset'])
    for ax,title,unit in zip(axes.ravel(),['New K/distortion, old pose','After synthetic table-pose compensation','Distortion correction alone','Same-height inverse-ray sensitivity'],['Projection change (pixels)','Projection change (pixels)','Pixel correction (pixels)','Position change (mm)']):ax.set(title=title,xlabel='Time from first supported image (s)',ylabel=unit);ax.legend(fontsize=8);ax.grid(alpha=.2)
    fig.suptitle('Calibration sensitivity — different focus, not a replacement trajectory fit');fig.savefig(a.output/'sensitivity.png',dpi=140);plt.close(fig)
    page='<!doctype html><meta charset="utf-8"><title>Calibration trajectory sensitivity</title><style>body{font:15px system-ui;margin:20px}img{max-width:100%}pre{white-space:pre-wrap}</style><h1>Calibration trajectory sensitivity</h1><p>New calibration focus differs from historical shots. These are counterfactual sensitivity calculations, not corrected trajectory estimates.</p><img src="sensitivity.png"><pre>'+json.dumps(out,indent=2).replace('&','&amp;').replace('<','&lt;')+'</pre>'
    (a.output/'index.html').write_text(page)


if __name__=='__main__':
    os.nice(10);os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:8]));cv2.setNumThreads(1);main()
