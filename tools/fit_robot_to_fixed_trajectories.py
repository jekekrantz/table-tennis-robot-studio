"""Estimate a Nova installation and command response from fixed shot trajectories."""
import argparse
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

from tools.fit_physics_ball_trajectory import camera_basis, ModelBridge
from tools.fit_observed_impact_trajectories import xyz
from tools.refine_incoming_ball_images import read, write

ROOT=Path(__file__).resolve().parents[1]
COMMANDS=('speedMps','spinRps','elevationDeg','aimDeg')
LABELS=('baseX','baseY','baseZ','yawDeg','speedGain','speedBiasMps',
        'elevationGain','elevationBiasDeg','aimGain','spinGain','spinBiasRps')
DEFAULT=np.array([0.,0.,0.,0.,1.,0.,1.,0.,1.,1.,0.])
PRIOR_SIGMA=np.array([.16,.15,.09,9.,.23,.8,.25,4.,.25,.45,8.])
BOUND=np.array([.6,.45,.3,30.,.65,3.,.65,14.,.65,.9,25.])
GRID=np.linspace(-.25,0.,126)


def vector(obj):
    return np.array([obj[key] for key in 'xyz'])


def model_data(dataset, bridge):
    camera=read(dataset/'recalibration/camera-720p240.json')['camera']
    camera_position, forward, right, up=camera_basis(camera['pose'])
    gravity=np.array(read(dataset/'recalibration/fit/report.json')['gravityPrior']['tableUpCamera'])
    gravity/=np.linalg.norm(gravity)
    gravity_right=np.array([1.,0,0])-gravity*gravity[0]
    gravity_right/=np.linalg.norm(gravity_right)
    basis=np.stack([gravity_right,np.cross(gravity,gravity_right),gravity],axis=1)
    rotation=basis.T @ np.stack([right,-up,forward])
    if not np.isclose(np.linalg.det(rotation),1):
        raise ValueError('Camera and trajectory frames must both be right-handed')
    stored=read(dataset/'shot-plan.json')['calibration']
    calibration={k:stored[k] for k in ('physics','gravity')}
    tracks=dataset/'extended-rebound-720p240'
    names, commands, positions, velocities, spin, first_times, fire_times=[],[],[],[],[],[],[]
    fired={s['shot']:s['fire'] for s in read(dataset/'ball-detection-paired-shadow-720p240/candidates.json')}
    for path in sorted(tracks.glob('shot-*.json')):
        fit=read(path)
        first=fit['path'][0]
        times=first['seconds']+GRID
        impact=fit['path'][-1]
        samples=bridge.request(dict(type='flightFromImpact',times=times[::-1].tolist(),
            calibration=calibration,impact=dict(t=impact['seconds'],position=xyz(impact['positionM']),
                velocity=xyz(impact['velocityMps']),omega=xyz(np.array(fit['spinRps'])*2*np.pi))))['samples'][::-1]
        source=dataset/'tracking-720p240'/path.stem/'manifest.json'
        params=read(source)['shot']['params']
        names.append(path.stem)
        commands.append([params[k] for k in COMMANDS])
        positions.append([vector(s['position']) for s in samples])
        velocities.append([vector(s['velocity']) for s in samples])
        spin.append(np.array(fit['spinRps']))
        first_times.append(first['seconds'])
        fire_times.append(fired[path.stem])
    return (names,np.array(commands),np.array(positions),np.array(velocities),np.array(spin),
            np.array(first_times),np.array(fire_times),rotation,camera_position,calibration)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    args=parser.parse_args()
    bridge=ModelBridge(ROOT)
    try:
        names,commands,p,v,w,first,fire,rotation,camera,calibration=model_data(args.dataset,bridge)
        held=np.array([int(n[-2:])%4==0 for n in names])
        ids=np.arange(len(names))

        def errors(q):
            x,y,z,yaw,sg,sb,eg,eb,ag,wg,wb=q
            corrected=commands * [sg,wg,eg,ag] + [sb,wb,eb,0]
            states=bridge.request(dict(type='robotLaunchStates',robotPose=dict(x=x,y=y,z=z,yawDeg=yaw),
                shots=[dict(zip(COMMANDS,row)) for row in corrected]))['states']
            release=(np.array([vector(s['position']) for s in states])-camera)@rotation.T
            launch=np.array([vector(s['velocity']) for s in states])@rotation.T
            omega=np.array([vector(s['omega']) for s in states])@rotation.T/(2*np.pi)
            # Closest point on each frozen flight, interpolated within the
            # adjacent samples. Use position alone to infer the launch instant.
            segment=p[:,1:]-p[:,:-1]
            t=np.clip(np.sum((release[:,None]-p[:,:-1])*segment,axis=-1) /
                      np.sum(segment**2,axis=-1),0,1)
            closest=p[:,:-1]+t[...,None]*segment
            j=np.argmin(np.sum((closest-release[:,None])**2,axis=-1),axis=1)
            a=t[ids,j]
            observed_v=v[ids,j]+a[:,None]*(v[ids,j+1]-v[ids,j])
            launch_times=first+GRID[j]+a*(GRID[j+1]-GRID[j])
            return release-closest[ids,j],launch-observed_v,omega-w,launch,observed_v,launch_times-fire,release,omega

        def optimize(start,free,base_x_limit=None):
            bound=BOUND[:free].copy()
            if base_x_limit is not None:
                bound[0]=base_x_limit
            def residual(part):
                q=start.copy()
                q[:free]=part
                dp,dv,dw,*_=errors(q)
                return np.r_[(dp[~held]/.035).ravel(),(dv[~held]/.40).ravel(),
                             (dw[~held]/25).ravel(),(q[:free]-DEFAULT[:free])/PRIOR_SIGMA[:free]]
            result=least_squares(residual,start[:free],bounds=(DEFAULT[:free]-bound,
                DEFAULT[:free]+bound),x_scale=PRIOR_SIGMA[:free],loss='soft_l1',f_scale=2,
                diff_step=1e-4,max_nfev=140)
            q=start.copy()
            q[:free]=result.x
            return q

        def report(q):
            dp,dv,dw,launch,observed,dt,release,omega=errors(q)
            den=np.linalg.norm(launch,axis=1)*np.linalg.norm(observed,axis=1)
            angle=np.rad2deg(np.arccos(np.clip(np.sum(launch*observed,axis=1)/den,-1,1)))
            speed=abs(np.linalg.norm(launch,axis=1)-np.linalg.norm(observed,axis=1))
            values=np.column_stack([1000*np.linalg.norm(dp,axis=1),speed,angle,np.linalg.norm(dw,axis=1),1000*dt])
            visible_errors=[]
            for i,name in enumerate(names):
                track=read(args.dataset/'extended-rebound-720p240'/f'{name}.json')['path']
                visible=[track[j] for j in sorted({0,len(track)//2,len(track)-2})]
                predicted=bridge.request(dict(type='flightFromImpact',output='positions',
                    times=[point['seconds'] for point in visible],calibration=calibration,
                    impact=dict(t=float(fire[i]+dt[i]),position=xyz(release[i]),
                                velocity=xyz(launch[i]),omega=xyz(2*np.pi*omega[i]))))['positions']
                delta=np.asarray(predicted)-np.asarray([point['positionM'] for point in visible])
                visible_errors.append(1000*np.sqrt(np.mean(np.sum(delta**2,axis=1))))
            values=np.column_stack([values,visible_errors])
            keys=('releaseDistanceMm','speedErrorMps','directionErrorDeg','spinVectorErrorRps','launchAfterCommandMs','visibleTrajectoryRmsMm')
            return dict(parameters=dict(zip(LABELS,q.tolist())),
                        trainMedian=dict(zip(keys,np.median(values[~held],axis=0).tolist())),
                        heldOutMedian=dict(zip(keys,np.median(values[held],axis=0).tolist())),
                        shots={n:dict(heldOut=bool(h),**dict(zip(keys,row.tolist())))
                               for n,h,row in zip(names,held,values)})

        pose=optimize(DEFAULT,4)
        motion=optimize(pose,9)
        full=optimize(motion,11)
        constrained=optimize(pose,11,base_x_limit=.08)
        result={name:report(q) for name,q in
                [('default',DEFAULT),('pose',pose),('poseAndMotion',motion),
                 ('poseMotionAndSpin',full),('nearNominalBase',constrained)]}
        result['coordinateReference']='Table coordinates from recalibration/camera-720p240.json'
        result['constraints']='Level base; yaw absorbs aim zero; elevation bias absorbs pitch'
        output=args.dataset/'robot-fit-fixed-trajectories.json'
        write(output,result)
        for name in ('default','pose','poseAndMotion','poseMotionAndSpin','nearNominalBase'):
            print(name,result[name]['parameters'],result[name]['heldOutMedian'])
    finally:
        bridge.close()


if __name__=='__main__':
    main()
