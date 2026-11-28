"""Estimate impact from image motion and audio, without a table plane."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def fit_event(shot, cue, camera):
    anchor=cue['estimatedImpactVideoTimeSeconds']
    frames=[f for f in shot['frames'] if abs(f['seconds']-anchor)<.076]
    choices=[]
    for f in frames:
        keep=[b for b in f['candidates'] if 'alternativeTo' not in b]
        if keep:
            choices.append((f,max(keep,key=lambda b:b['score'])))
    times=np.array([f['seconds'] for f,b in choices])
    pixels=np.array([[b['x'],b['y']] for f,b in choices])
    if len(times)<12:
        return dict(status='insufficient observations')
    arrival=cue['association']['arrivalVideoTimeSeconds']
    focal=np.sqrt(camera['fx']*camera['fy'])
    intrinsic=np.array([[camera['fx'],0,camera['cx']],[0,camera['fy'],camera['cy']],[0,0,1.]])
    best=None
    for event in np.arange(anchor-.045,anchor+.045,.00025):
        t=(times-event)*100
        before=t<0
        if min(before.sum(),(~before).sum())<5:
            continue
        design=np.column_stack([np.ones(len(t)),t,np.maximum(0,t)])
        weights=np.ones(len(t))
        for _ in range(6):
            w=np.sqrt(weights)
            coeff=np.linalg.lstsq(design*w[:,None],pixels*w[:,None],rcond=None)[0]
            error=np.linalg.norm(design@coeff-pixels,axis=1)
            weights=np.minimum(1.,2/np.maximum(error,1e-6))
        sizes=[b['diameter'] for f,b in choices if abs(f['seconds']-event)<.022 and b['diameter']>4]
        if not sizes:
            continue
        ray=cv2.undistortPoints(coeff[0].reshape(1,1,2),intrinsic,np.array(camera['distortion']))[0,0]
        distance=.04*focal/np.median(sizes)*np.linalg.norm([*ray,1])
        delay=distance/cue['assumedSoundSpeedMps']
        audio_error=(event+delay-arrival)/cue['timingSigmaSeconds']
        image_cost=np.where(error<=2,.5*error**2,2*(error-1)).sum()/4
        cost=image_cost+.5*audio_error**2
        if best is None or cost<best[0]:
            best=cost,event,coeff,error,delay
    if best is None:
        return dict(status='no supported change point')
    _,event,coeff,error,delay=best
    delta=np.linalg.norm(coeff[2])*100
    nearest=min(shot['frames'],key=lambda f:abs(f['seconds']-event))
    return dict(status='estimated',seconds=float(event),nearestFrame=nearest['frame'],
                x=float(coeff[0,0]),y=float(coeff[0,1]),medianImageErrorPx=float(np.median(error)),
                imageVelocityChangePxPerSec=float(delta),soundTravelMs=float(delay*1000),
                audioResidualMs=float((event+delay-arrival)*1000),observations=len(times))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inspector',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('camera',type=Path)
    args=parser.parse_args()
    camera=json.loads(args.camera.read_text())['camera']
    shots=json.loads((args.inspector/'candidates.json').read_text())
    result={}
    for shot in shots:
        report=args.tracking/shot['shot']/'physics-fit-audio/physics-fit.json'
        cue=json.loads(report.read_text())['audioBounceConstraint']
        result[shot['shot']]=fit_event(shot,cue,camera)
    (args.inspector/'image-audio-impacts.json').write_text(json.dumps(result,indent=2)+'\n')
    print(sum(f['status']=='estimated' for f in result.values()),result['shot-16'])


if __name__=='__main__':
    main()
