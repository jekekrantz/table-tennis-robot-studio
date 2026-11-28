"""RANSAC and annealed Laplacian refinement on incoming 3D ball tracks."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.ransac_ball_trajectories import (
    BallFit, BASE_VOTE, FULL_WEIGHT_SIGMAS, GRAVITY, LAPLACE_TAIL_SCALE, MIN_SIGMA_PX, OUTLIER_SIGMAS, QUALITY_BONUS,
    REFINEMENT_PASSES, TIME_SCALE, annealed_sigma,
)


def run(shot, camera, calibration, tracking, inspector):
    cv2.setNumThreads(1)
    name = shot['shot']
    folder = inspector/name
    cutoff = shot['incomingCutoffSeconds']
    frames = [f for f in shot['frames'] if f['seconds'] < cutoff]
    model = BallFit(camera, calibration['table'],
                    calibration['physics']['ballDiameterM']/2, frames)
    audio = json.loads((tracking/name/'physics-fit-audio/physics-fit.json').read_text())['audioBounceConstraint']
    t0 = model.times[0]
    dt = model.times-t0
    gravity = np.zeros((len(dt),3))
    gravity[:,2] = -.5*GRAVITY*dt**2

    def positions(q):
        return q[...,None,:3]+q[...,None,3:]*((dt/TIME_SCALE)[:,None])+gravity

    def contact(q):
        vz = q[...,5]/TIME_SCALE
        discriminant = vz**2+2*GRAVITY*(q[...,2]-model.radius)
        t = (vz+np.sqrt(np.maximum(0.,discriminant)))/GRAVITY
        xy = q[...,:2]+t[...,None]*q[...,3:5]/TIME_SCALE
        point=np.concatenate([xy,np.full(xy.shape[:-1]+(1,),model.radius)],axis=-1)
        valid = ((discriminant>=0)&(t>0)&(t<dt[-1]+.15)
                 &(point[...,0]>=0)&(point[...,0]<=model.length)
                 &(abs(point[...,1])<=model.width/2)
                 &(np.linalg.norm(q[...,3:],axis=-1)<22*TIME_SCALE))
        return t,point,valid

    def audio_error(q):
        t,point,_ = contact(q)
        delay=np.linalg.norm(point-model.camera.position,axis=-1)/audio['assumedSoundSpeedMps']
        return (t0+t+delay-audio['association']['arrivalVideoTimeSeconds'])/audio['timingSigmaSeconds']

    def measure(q,sigma):
        p=positions(q)
        pixels,depth=model.project(p)
        visible=(depth>.1)&(p[...,2]>=model.radius-.008)
        errors=np.linalg.norm(pixels[...,None,:]-model.xy,axis=-1)
        errors=np.where(visible[...,None]&model.valid,errors,np.inf)
        votes=(BASE_VOTE+QUALITY_BONUS*model.quality)*model.likelihood(errors,sigma)
        j=np.argmax(votes,axis=-1)
        winner=np.take_along_axis(votes,j[...,None],axis=-1)[...,0]
        e=np.take_along_axis(errors,j[...,None],axis=-1)[...,0]
        score=winner.sum(axis=-1)-.5*np.minimum(audio_error(q)**2,25)
        return np.where((winner>0).sum(axis=-1)>=8,score,-np.inf),j,e

    rng=np.random.default_rng(61)
    supported=np.flatnonzero(model.valid.any(axis=1))
    groups=np.array_split(supported,3)
    indices=np.column_stack([rng.choice(g,800) for g in groups])
    j=np.floor(rng.random(indices.shape)*model.valid.sum(axis=1)[indices]).astype(int)
    a=model.ray_equations[indices,j]
    m=np.concatenate((a,a*(dt[indices]/TIME_SCALE)[...,None,None]),axis=-1).reshape(-1,6,6)
    rhs=(a*(model.camera.position-gravity[indices])[:,:,None,:]).sum(axis=-1).reshape(-1,6)
    valid=abs(np.linalg.det(m))>1e-9
    hypotheses=np.linalg.solve(m[valid],rhs[valid,:,None])[...,0]
    # Add audio-anchored seeds for shallow views where three image rays alone
    # poorly constrain depth. Audio provides one height equation at contact.
    t_audio=audio['estimatedImpactVideoTimeSeconds']-t0
    height=np.array([0,0,1,0,0,t_audio/TIME_SCALE])
    matrix=np.concatenate([m,np.broadcast_to(height,(len(m),1,6))],axis=1)
    target=np.column_stack([rhs,np.full(len(m),model.radius+.5*GRAVITY*t_audio**2)])
    normal=matrix.transpose(0,2,1)
    gram=normal@matrix
    good=abs(np.linalg.det(gram))>1e-11
    audio_seeds=np.linalg.solve(gram[good],(normal@target[...,None])[good])[...,0]
    hypotheses=np.concatenate([hypotheses,audio_seeds])
    hypotheses=hypotheses[contact(hypotheses)[2]]
    if not len(hypotheses):
        raise RuntimeError(f'{name}: no valid incoming hypothesis')
    initial,_,_=measure(hypotheses,2.)
    nine=np.argsort(initial)[-12:][::-1]
    seeds=hypotheses[nine[np.isfinite(initial[nine])]]
    if not len(seeds):
        raise RuntimeError(f'{name}: insufficient incoming consensus')

    def update(q,j,e,sigma):
        ids=np.flatnonzero(e<OUTLIER_SIGMAS*sigma)
        observed=model.xy[ids,j[ids]]
        weights=np.sqrt((BASE_VOTE+QUALITY_BONUS*model.quality[ids,j[ids]])
                        *model.likelihood(e[ids],sigma))[:,None]
        def residual(p):
            pixels,_=model.project(positions(p)[ids])
            # IRLS image residuals and one soft audio timestamp residual.
            return np.r_[((pixels-observed)*weights).ravel(),audio_error(p)]
        fit=least_squares(residual,q,max_nfev=30)
        new,_,_=measure(fit.x,sigma)
        old,_,_=measure(q,sigma)
        return fit.x if contact(fit.x)[2] and new>=old else q

    bootstrap=seeds[0]
    for _ in range(8):
        _,j,e=measure(bootstrap,2.)
        bootstrap=update(bootstrap,j,e,2.)
    _,j,e=measure(bootstrap,2.)
    ids=np.flatnonzero(e<6)
    pixels,_=model.project(positions(bootstrap))
    residual=model.xy[ids,j[ids]]-pixels[ids]
    sigma_mad=max(MIN_SIGMA_PX,np.sqrt(2)/np.log(2)*np.median(abs(residual-np.median(residual,axis=0))))
    final_sigma=annealed_sigma(sigma_mad,REFINEMENT_PASSES-1)
    best=None
    for seed in [bootstrap,*seeds]:
        q=seed
        trace=[]
        for i in range(REFINEMENT_PASSES):
            sigma=annealed_sigma(sigma_mad,i)
            score,j,e=measure(q,sigma)
            if np.isfinite(score):
                q=update(q,j,e,sigma)
                score,j,e=measure(q,sigma)
            trace.append((i,sigma,q.copy()))
            rank,_,_=measure(q,final_sigma)
            if np.isfinite(rank) and (best is None or rank>best[0]):
                best=(float(rank),q.copy(),trace)
        # Keep references to the full history, including later passes.
    if best is None:
        raise RuntimeError(f'{name}: no solution under final MAD gate')

    def snapshot(q,sigma,i=None):
        score,j,e=measure(q,sigma)
        ids=np.flatnonzero(e<OUTLIER_SIGMAS*sigma)
        p=positions(q)
        pixels,depth=model.project(p)
        visible=(depth>.1)&(p[:,2]>=model.radius-.008)
        t,point,_=contact(q)
        return dict(iteration=i,sigmaPx=float(sigma),inlierGatePx=float(OUTLIER_SIGMAS*sigma),
                    fullWeightSigmas=FULL_WEIGHT_SIGMAS,laplaceTailScale=LAPLACE_TAIL_SCALE,
                    score=float(score) if np.isfinite(score) else None,inliers=len(ids),
                    rmsPx=float(np.sqrt(np.mean(e[ids]**2))) if len(ids) else None,
                    bounceSeconds=float(t+t0),bouncePositionM=point.tolist(),
                    incomingVelocityMps=(q[3:]/TIME_SCALE-np.array([0,0,GRAVITY*t])).tolist(),
                    path=[dict(frame=f['frame'],x=float(x),y=float(y),positionM=xyz.tolist())
                          for f,(x,y),xyz,ok in zip(frames,pixels,p,visible) if ok])
    _,q,trace=best
    result=snapshot(q,final_sigma)
    result.update(kind='Robust incoming-only fit',cutoffSeconds=cutoff,
                  sigmaMadPx=float(sigma_mad),iterations=[snapshot(p,s,i) for i,s,p in trace],
                  audioTiming=dict(residualMs=float(1000*audio_error(q)*audio['timingSigmaSeconds']),
                                   sigmaMs=1000*audio['timingSigmaSeconds']))
    (folder/'robust-incoming-trajectory.json').write_text(json.dumps(result,indent=2)+'\n')
    return dict(shot=name,inliers=result['inliers'],rmsPx=result['rmsPx'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inspector',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('camera',type=Path)
    parser.add_argument('shot_plan',type=Path)
    parser.add_argument("--shot", action="append", help="Limit rerun to specific shot IDs")
    args=parser.parse_args()
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    shots=json.loads((args.inspector/'candidates.json').read_text())
    cutoffs=json.loads((args.inspector/'incoming-cutoffs.json').read_text())
    for shot in shots:
        shot['incomingCutoffSeconds']=cutoffs[shot['shot']]
    if args.shot:
        shots=[s for s in shots if s['shot'] in args.shot]
    camera=json.loads(args.camera.read_text())['camera']
    cal=json.loads(args.shot_plan.read_text())['calibration']
    failures=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        jobs={pool.submit(run,s,camera,cal,args.tracking,args.inspector):s['shot'] for s in shots}
        for job in concurrent.futures.as_completed(jobs):
            try:print(job.result(),flush=True)
            except RuntimeError as e: failures.append(str(e))
    print('Failures:',failures,flush=True)


if __name__=='__main__':
    main()
