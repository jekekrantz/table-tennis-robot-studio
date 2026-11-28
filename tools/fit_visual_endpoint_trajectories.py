"""Create sound-free trajectory inputs from detected image motion and geometric endpoints."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from tools.fit_joint_impact_trajectories import ShotFit, incoming_matches
from tools.fit_observed_impact_trajectories import fit_shot
from tools.fit_shared_table_rebound import PRIOR, associate, settings
from tools.recover_trajectory_detections import run as recover
from tools.refine_incoming_ball_images import Flight, read, write


def visual_impact(shot):
    choices=[(row,max(keep,key=lambda c:c['score'])) for row in shot['frames']
             if (keep:=[p for p in row['candidates'] if 'alternativeTo' not in p
                        and not p.get('rejectedShadow')])]
    times=np.array([row['seconds'] for row,_ in choices])
    xy=np.array([[p['x'],p['y']] for _,p in choices])
    candidates=[]
    # Scan the exported visual interval. A kink must win against a smooth
    # flight on exactly the same local data, with observations on both sides.
    for index,t in enumerate(times):
        window=np.flatnonzero(abs(times-t)<=.064)
        left=np.count_nonzero(times[window]<t)
        if min(left,len(window)-left)<5:
            continue
        local=times[window]-t
        pixels=xy[window]
        def fit(design):
            w=np.ones(len(local))
            for _ in range(5):
                scale=np.sqrt(w)
                beta=np.linalg.lstsq(design*scale[:,None],pixels*scale[:,None],rcond=None)[0]
                error=np.linalg.norm(design@beta-pixels,axis=1)
                w=np.minimum(1.,2./np.maximum(error,1e-9))
            return beta,float(np.minimum(error**2,4*error+1).mean()),error
        smooth=np.column_stack([np.ones(len(local)),local*100,(local*100)**2])
        _,null,_=fit(smooth)
        for offset in np.linspace(-.002,.002,9):
            dt=(local-offset)*100
            beta,cost,error=fit(np.column_stack([np.ones(len(dt)),dt,np.maximum(0,dt)]))
            v0,v1=100*beta[1],100*(beta[1]+beta[2])
            # In this camera view, tracked shots travel left and the bounce
            # reverses the projected vertical motion.
            if max(v0[0],v1[0])>=-130 or v0[1]<=90 or v1[1]>=-60:
                continue
            if min(np.linalg.norm(v0),np.linalg.norm(v1))<300 or np.median(error)>4:
                continue
            event=t+offset
            score=(null-cost)*min(left,len(window)-left)**.5/(1+cost)
            candidates.append((score,event,beta[0],float(np.median(error)),len(window),index))
    if not candidates:
        raise ValueError(shot['shot']+': no visually supported bounce')
    score,t,point,error,n,index=max(candidates,key=lambda item:item[0])
    return dict(status='estimated',seconds=float(t),x=float(point[0]),y=float(point[1]),
                nearestFrame=choices[index][0]['frame'],medianImageErrorPx=error,
                observations=n,visualKinkScore=float(score))


def seed_one(task):
    shot,camera,gravity,calibration,dest=task
    name=shot['shot']
    event=visual_impact(shot)
    folder=dest/'incoming'/name
    folder.mkdir(parents=True,exist_ok=True)
    fit_shot((shot,event,camera,gravity,calibration,folder))
    original=read(folder/'robust-incoming-trajectory.json')
    flight=Flight(camera,gravity,calibration,original)
    try:
        outgoing=associate(shot,flight)
        incoming=incoming_matches(shot,original)
        if len(incoming)<12 or len(outgoing)<5:
            raise ValueError(f'{name}: {len(incoming)} incoming, {len(outgoing)} outgoing')
        case=ShotFit(flight,original,incoming,outgoing)
        case.optimize(PRIOR)
        # Initialize an image search beyond the original export with the
        # one-bounce model from the visual kink and nominal bounce settings.
        write(dest/'seed'/f'{name}.json',case.export(PRIOR,{}))
    finally:
        flight.bridge.close()
    return name,event


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--seeds-only',action='store_true')
    args=parser.parse_args()
    root=args.dataset
    dest=root/'visual-endpoint-fit-720p240'
    for path in (dest/'seed',dest/'extended'):
        path.mkdir(parents=True,exist_ok=True)
    inspector=root/'ball-detection-paired-shadow-720p240'
    shots=read(inspector/'candidates.json')
    camera=read(root/'recalibration/camera-720p240.json')['camera']
    up=read(root/'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    saved=read(root/'shot-plan.json')['calibration']
    config={key:saved[key] for key in ('physics','gravity')}
    with ProcessPoolExecutor(max_workers=6) as pool:
        events=dict(pool.map(seed_one,[(shot,camera,up,config,dest) for shot in shots]))
        write(dest/'visual-impacts.json',events)
        if args.seeds_only:
            return
        runs=[(shot,root/'tracking-720p240'/shot['shot'],dest/'seed'/f"{shot['shot']}.json",
               dest/'extended',camera,up,config,settings(PRIOR),False,True) for shot in shots]
        recovered=dict(pool.map(recover,runs))
    write(dest/'extended'/'summary.json',recovered)


if __name__=='__main__':
    main()
