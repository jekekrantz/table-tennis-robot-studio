"""Fit incoming flight and spin in an IMU gravity frame with image/audio contact."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.fit_physics_ball_trajectory import ModelBridge
from tools.ransac_ball_trajectories import BallFit, MIN_SIGMA_PX, REFINEMENT_PASSES, annealed_sigma


def xyz(v):
    return dict(zip('xyz',map(float,v)))


def fit_shot(task, initial_fit=None):
    shot, impact, camera, gravity_up, calibration, folder = task
    cv2.setNumThreads(1)
    # Axes are camera-relative: Z from IMU, X from image right,
    # and Y completing a right-handed gravity frame.
    up=np.array(gravity_up,dtype=float)
    up/=np.linalg.norm(up)
    right=np.array([1.,0,0])-up*up[0]
    right/=np.linalg.norm(right)
    basis=np.stack([right,np.cross(up,right),up],axis=1)
    K=np.array([[camera['fx'],0,camera['cx']],[0,camera['fy'],camera['cy']],[0,0,1.]])
    distortion=np.array(camera['distortion'])
    observed_impact=np.array([impact['x'],impact['y']],dtype=float)
    ray=basis.T@np.r_[cv2.undistortPoints(observed_impact.reshape(1,1,2),K,distortion)[0,0],1.]
    t=impact['seconds']
    frames=[f for f in reversed(shot['frames']) if f['seconds']<t and any('alternativeTo' not in b for b in f['candidates'])]
    candidates=[[b for b in f['candidates'] if 'alternativeTo' not in b] for f in frames]
    if len(frames)<8:
        raise ValueError(shot['shot']+': too few incoming detections')
    times=np.array([f['seconds'] for f in frames])
    fmean=np.sqrt(camera['fx']*camera['fy'])
    diameter=calibration['physics']['ballDiameterM']
    depth0=float(np.clip(diameter*fmean/np.median([max(c,key=lambda b:b['score'])['diameter'] for c in candidates[:12]]),.8,6))
    pixels=np.full((len(frames),max(map(len,candidates)),2),np.nan)
    sizes=np.full(pixels.shape[:2],np.nan)
    for i,group in enumerate(candidates):
        for j,b in enumerate(group):
            pixels[i,j]=b['x'],b['y']
            sizes[i,j]=b['diameter']
    initial_px=np.array([[max(group,key=lambda b:b['score'])[k] for k in ('x','y')] for group in candidates])
    rays=np.column_stack([cv2.undistortPoints(initial_px.reshape(-1,1,2),K,distortion).reshape(-1,2),np.ones(len(times))])@basis
    v0=np.median((depth0*rays-depth0*ray)/(times-t)[:,None],axis=0)
    lo=[.55,-22,-22,-18,-60,-60,-60]
    hi=[9.,22,22,-.05,60,60,60]
    q=np.clip(np.r_[depth0,v0,0.,0.,0.],np.array(lo)+1e-6,np.array(hi)-1e-6)
    if initial_fit is not None:
        contact=initial_fit['rebound']['incomingExtension'][-1]
        depth=(basis @ contact['positionM'])[2]
        q=np.clip(np.r_[depth,contact['velocityMps'],contact['spinRps']],lo,hi)
    bridge=ModelBridge(Path(__file__).resolve().parent.parent)

    def request(p,timeline,rebound=False):
        return bridge.request(dict(type='flightFromImpact',times=list(map(float,timeline)),rebound=rebound,
            calibration=calibration,impact=dict(t=t,position=xyz(p[0]*ray),
            velocity=xyz(p[1:4]),omega=xyz(p[4:]*2*np.pi))))['samples']

    def projected(samples):
        world=np.array([[sample['position'][k] for k in 'xyz'] for sample in samples])
        cam=world@basis.T
        uv=cv2.projectPoints(cam,np.zeros(3),np.zeros(3),K,distortion)[0].reshape(-1,2)
        return world,cam,uv

    def match(p, timeline):
        samples=request(p,timeline)
        world,cam,uv=projected(samples)
        e=np.linalg.norm(uv[:,None]-pixels,axis=-1)
        e=np.where(np.isfinite(e)&(cam[:,2:3]>.1),e,np.inf)
        return samples,world,cam,uv,e

    def point(sample,world,uv,time,frame,p):
        return dict(frame=frame,seconds=float(time),x=float(uv[0]),y=float(uv[1]),
            positionM=world.tolist(),clearanceMm=float(1000*(world[2]-p[0]*ray[2])),
            velocityMps=[sample['velocity'][k] for k in 'xyz'],
            spinRps=[sample['omega'][k]/(2*np.pi) for k in 'xyz'],cameraRelative=True)

    def snapshot(p,sigma,iteration):
        samples,world,cam,uv,e=match(p,times)
        error=e.min(axis=1)
        inliers=error<3*sigma
        path=[point(sample,w,u,time,f['frame'],p) for sample,w,u,time,f in
              zip(samples,world,uv,times,frames)][::-1]
        future={float(f['seconds']):f['frame'] for f in shot['frames'] if f['seconds']>=t}
        timeline=sorted({t,*future,*map(float,np.arange(t+.004,t+.7,.004))})
        rebound=request(p,timeline,True)
        world,cam,uv=projected(rebound)
        path_out=[]
        for sample,w,u,time,c in zip(rebound,world,uv,timeline,cam):
            if w[2]<p[0]*ray[2]-1e-8 or c[2]<.1:
                break
            path_out.append(point(sample,w,u,time,future.get(time),p))
        contact=dict(path_out[0],x=impact['x'],y=impact['y']) if path_out else None
        extension=[]
        if contact:
            path_out[0]=contact
            between=np.arange(t,times[0],-.002)
            samples0=request(p,between)
            w0,_,uv0=projected(samples0)
            extension=[path[-1],*[point(s,w,u,a,None,p) for s,w,u,a in
                         zip(samples0,w0,uv0,between)][::-1]]
            extension[-1]=dict(extension[-1],x=impact['x'],y=impact['y'])
        return dict(kind='Image + audio anchored fit',iteration=iteration,sigmaPx=float(sigma),
            inlierGatePx=float(3*sigma),fullWeightSigmas=1.5,laplaceTailScale=1.5,
            inliers=int(inliers.sum()),rmsPx=float(np.sqrt(np.mean(error[inliers]**2))) if inliers.any() else None,
            score=float(BallFit.likelihood(None,error,sigma).sum()),path=path,
            bounceSeconds=t,bounceImagePx=observed_impact.tolist(),spinRps=p[4:].tolist(),
            rebound=dict(path=path_out,incomingExtension=extension,spinSource='incoming image fit'))

    try:
        trace=[]
        sigma_mad=MIN_SIGMA_PX
        for i in range(REFINEMENT_PASSES if initial_fit is None else 1):
            sigma=annealed_sigma(sigma_mad,i) if initial_fit is None else max(MIN_SIGMA_PX,initial_fit['sigmaPx'])
            _,_,_,_,e=match(q,times)
            j=np.argmin(e,axis=1)
            errors=e[np.arange(len(j)),j]
            ids=np.flatnonzero(errors<3*sigma)
            if len(ids)>=8:
                obs=pixels[ids,j[ids]]
                diameter_px=sizes[ids,j[ids]]
                w=np.sqrt(BallFit.likelihood(None,errors[ids],sigma))
                def residual(p):
                    _,cam,uv=projected(request(p,times[ids]))
                    apparent=np.log(np.maximum(.1,diameter*fmean/np.maximum(cam[:,2],.1))/diameter_px)
                    return np.r_[((uv-obs)*w[:,None]).ravel(),apparent*w*3,
                                 (p[0]-depth0)/.65,p[4:]/22]
                q=least_squares(residual,q,bounds=(lo,hi),loss='soft_l1',f_scale=3,max_nfev=12).x
            if i==4:
                _,_,_,_,e=match(q,times)
                sigma_mad=max(MIN_SIGMA_PX,float(np.median(np.min(e,axis=1)))/1.1774)
            trace.append(snapshot(q,sigma,i))
        result={**trace[-1],'iteration':None,'iterations':trace}
        if initial_fit is not None:
            result['kind']='Detection fit after recovery'
            result['iterations']=[]
        (folder/'robust-incoming-trajectory.json').write_text(json.dumps(result,separators=(',',':'))+'\n')
        print(shot['shot'],result['inliers'],flush=True)
    finally:
        bridge.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inspector',type=Path)
    parser.add_argument('camera',type=Path)
    parser.add_argument('gravity_report',type=Path)
    parser.add_argument('shot_plan',type=Path)
    args=parser.parse_args()
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    camera=json.loads(args.camera.read_text())['camera']
    gravity=json.loads(args.gravity_report.read_text())['gravityPrior']['tableUpCamera']
    stored=json.loads(args.shot_plan.read_text())['calibration']
    calibration={k:stored[k] for k in ('physics','gravity')}
    shots=json.loads((args.inspector/'candidates.json').read_text())
    impacts=json.loads((args.inspector/'image-audio-impacts.json').read_text())
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(fit_shot,[(s,impacts[s['shot']],camera,gravity,calibration,args.inspector/s['shot']) for s in shots]))


if __name__=='__main__':
    main()
