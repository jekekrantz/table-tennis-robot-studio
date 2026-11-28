"""Compare a ranked fit with an unweighted fit to every retained detection."""
import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

from tools.ransac_ball_trajectories import BallFit, TIME_SCALE


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trajectories',type=Path)
    parser.add_argument('camera',type=Path)
    parser.add_argument('shot_plan',type=Path)
    parser.add_argument('shot')
    parser.add_argument('output',type=Path)
    parser.add_argument('--before-impact', type=float, help='Exclude detections at or after this video timestamp')
    parser.add_argument('--audio-fit', type=Path, help='Fit report with associated audio peak and timing uncertainty')
    parser.add_argument('--pin-audio-impact', action='store_true',
                        help='Force contact time to match the associated audio arrival')
    args=parser.parse_args()
    if args.pin_audio_impact and not args.audio_fit:
        parser.error('--pin-audio-impact requires --audio-fit')
    if args.audio_fit and args.before_impact is None:
        parser.error('--audio-fit requires --before-impact')
    audio = json.loads(args.audio_fit.read_text())['audioBounceConstraint'] if args.audio_fit else None
    dataset=json.loads(args.trajectories.read_text())
    shot=next(s for s in dataset if s['shot']==args.shot)
    robust=shot['trajectories'][0]
    camera=json.loads(args.camera.read_text())['camera']
    cal=json.loads(args.shot_plan.read_text())['calibration']
    model=BallFit(camera,cal['table'],cal['physics']['ballDiameterM']/2,shot['frames'])
    i,j=np.where(model.valid)
    if args.before_impact is not None:
        keep=model.times[i]<args.before_impact
        i,j=i[keep],j[keep]
    observed=model.xy[i,j]
    seed=np.r_[robust['bouncePositionM'][:2],
               np.array(robust['preBounceVelocityMps'])*TIME_SCALE,
               np.array(robust['postBounceVelocityMps'])*TIME_SCALE,
               robust['bounceSeconds']]
    low=np.array([0,-model.width/2,-4.4,-4.4,-4.4,-4.4,-4.4,.015,model.times[4]])
    high=np.array([model.length,model.width/2,4.4,4.4,-.02,4.4,4.4,4.4,model.times[-5]])

    if args.before_impact is not None:
        # Fit the incoming arc in free space. Its fitted z=radius crossing
        # defines the predicted impact without a post-bounce segment.
        t0=float(model.times[i[0]])
        v=seed[2:5]/TIME_SCALE
        offset=t0-seed[8]
        pos=np.r_[seed[:2],model.radius]+v*offset
        pos[2]-=.5*9.81*offset**2
        v[2]-=9.81*offset

        def incoming(q, indices):
            t=model.times[indices]-t0
            points=q[:3]+t[:,None]*q[3:]
            points[:,2]-=.5*9.81*t**2
            return points

        def contact(q):
            discriminant=q[5]**2+2*9.81*(q[2]-model.radius)
            if discriminant<0:
                return None,None
            elapsed=(q[5]+np.sqrt(discriminant))/9.81
            return elapsed,np.r_[q[:2]+elapsed*q[3:5],model.radius]

        def audio_residual(q):
            elapsed,point=contact(q)
            if point is None:
                return 100.
            delay=np.linalg.norm(point-model.camera.position)/audio['assumedSoundSpeedMps']
            return (t0+elapsed+delay-audio['association']['arrivalVideoTimeSeconds'])/audio['timingSigmaSeconds']

        def incoming_error(q):
            image=(model.project(incoming(q,i))[0]-observed).ravel()
            # Equal image weights, with an effective coordinate sigma of 1 px.
            return np.r_[image,audio_residual(q)] if audio else image

        if args.pin_audio_impact:
            def from_contact(parameters):
                point=np.r_[parameters[:2],model.radius]
                delay=np.linalg.norm(point-model.camera.position)/audio['assumedSoundSpeedMps']
                contact_dt=audio['association']['arrivalVideoTimeSeconds']-delay-t0
                velocity=parameters[2:]
                origin=point-contact_dt*velocity
                origin[2]-=.5*9.81*contact_dt**2
                initial_velocity=velocity+np.array([0,0,9.81*contact_dt])
                return np.r_[origin,initial_velocity]

            fit=least_squares(lambda parameters:incoming_error(from_contact(parameters))[:-1],
                              np.r_[seed[:2],seed[2:5]/TIME_SCALE],
                              bounds=([0,-model.width/2,-22,-22,-22],
                                      [model.length,model.width/2,22,22,-.01]),max_nfev=200)
            q=from_contact(fit.x)
        else:
            fit=least_squares(incoming_error,np.r_[pos,v],max_nfev=200)
            q=fit.x
        if not fit.success:
            raise RuntimeError(fit.message)
        support=np.arange(i.min(),i.max()+1)
        positions=incoming(q,support)
        pixels,depth=model.project(positions)
        if np.any(depth<=0):
            raise RuntimeError('Incoming fit projects behind camera')
        impact,bounce=contact(q)
        before=np.linalg.norm(model.project(model.state(seed[:8],seed[8],model.times[i]))[0]-observed,axis=1)
        after=np.linalg.norm(model.project(incoming(q,i))[0]-observed,axis=1)
        rms=lambda err:float(np.sqrt(np.mean(err**2)))
        frames=shot['frames']
        report=dict(kind=('Audio-anchored contact diagnostic' if args.pin_audio_impact else
                         'Pre-impact + audio diagnostic' if audio else 'Pre-impact diagnostic'),inliers=len(i),rmsPx=rms(after),
                    robustAllDetectionRmsPx=rms(before),cutoffSeconds=args.before_impact,
                    bounceSeconds=t0+impact if impact is not None else None,
                    bouncePositionM=bounce.tolist() if bounce is not None else None,
                    incomingVelocityMps=(q[3:]-np.array([0,0,9.81*impact])).tolist() if impact is not None else None,
                    audioTiming=dict(residualMs=1000*audio_residual(q)*audio['timingSigmaSeconds'],
                                     sigmaMs=1000*audio['timingSigmaSeconds']) if audio else None,
                    path=[dict(frame=frames[k]['frame'],x=float(pixel[0]),y=float(pixel[1]),
                               positionM=point.tolist()) for k,pixel,point in zip(support,pixels,positions)],
                    matches=[dict(frame=frames[k]['frame'],candidate=model.ids[k][l],
                                  errorPx=float(a),robustErrorPx=float(b))
                             for k,l,a,b in zip(i,j,after,before)])
        args.output.write_text(json.dumps(report,indent=2)+'\n')
        print(len(i),rms(before),rms(after),report['bounceSeconds'])
        return

    def project(p,indices):
        return model.project(model.state(p[:8],p[8],model.times[indices]))[0]

    def residual(p):
        return (project(p,i)-observed).ravel()

    fit=least_squares(residual,np.clip(seed,low+1e-8,high-1e-8),bounds=(low,high),
                      loss='linear',max_nfev=200)
    if not fit.success or not model.physically_valid(fit.x[None,:8])[0]:
        raise RuntimeError(f'Unweighted fit did not produce a valid bounce: {fit.message}')
    p=fit.x
    positions=model.state(p[:8],p[8],model.times)
    pixels,depth=model.project(positions)
    if (depth[i]<=0).any():
        raise RuntimeError('Fit projects a detection from behind the camera')
    before=np.linalg.norm(residual(seed).reshape(-1,2),axis=1)
    after=np.linalg.norm(fit.fun.reshape(-1,2),axis=1)
    rms=lambda values:float(np.sqrt(np.mean(values**2)))
    frames=shot['frames']
    report=dict(kind='even-weight diagnostic',inliers=len(i),rmsPx=rms(after),
                robustAllDetectionRmsPx=rms(before),bounceSeconds=float(p[8]),
                bouncePositionM=[*p[:2],model.radius],
                preBounceVelocityMps=(p[2:5]/TIME_SCALE).tolist(),
                postBounceVelocityMps=(p[5:8]/TIME_SCALE).tolist(),
                path=[dict(frame=frames[k]['frame'],x=float(pixels[k,0]),y=float(pixels[k,1]),
                           positionM=positions[k].tolist()) for k in range(i.min(),i.max()+1)],
                matches=[dict(frame=frames[k]['frame'],candidate=model.ids[k][l],
                              errorPx=float(a),robustErrorPx=float(b))
                         for k,l,a,b in zip(i,j,after,before)])
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print('detections:',len(i),'robust RMS:',rms(before),'even RMS:',rms(after))
    for band in np.array_split(np.arange(len(i)),4):
        print(frames[i[band[0]]]['frame'],frames[i[band[-1]]]['frame'],
              'rms',rms(before[band]),rms(after[band]))
    print('gate',robust['inlierGatePx'],'inside even',sum(after<robust['inlierGatePx']),
          'max:',max(before),max(after),'bounce',p[8])


if __name__=='__main__':
    main()
