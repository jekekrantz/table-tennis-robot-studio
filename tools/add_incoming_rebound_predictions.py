"""Project a model-only rebound from each fitted incoming impact state."""
import argparse
import json
from pathlib import Path

import numpy as np

from tools.fit_physics_ball_trajectory import ModelBridge, Projector


def vector(values):
    return dict(zip('xyz', map(float,values)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inspector',type=Path)
    parser.add_argument('camera',type=Path)
    parser.add_argument('shot_plan',type=Path)
    args=parser.parse_args()
    camera=Projector(json.loads(args.camera.read_text())['camera'],1)
    stored=json.loads(args.shot_plan.read_text())['calibration']
    calibration={key:stored[key] for key in ('table','physics','gravity')}
    table=calibration['table']
    radius=calibration['physics']['ballDiameterM']/2
    shots=json.loads((args.inspector/'candidates.json').read_text())
    bridge=ModelBridge(Path(__file__).resolve().parent.parent)
    count=0
    try:
        for shot in shots:
            frames=shot['frames']
            for name in ('robust-incoming-trajectory.json',):
                file=args.inspector/shot['shot']/name
                if not file.exists():
                    continue
                fit=json.loads(file.read_text())
                for step in [fit,*fit.get('iterations',[])]:
                    if step.get('incomingVelocityMps') is None:
                        continue
                    t=step['bounceSeconds']
                    x,y,z=step['bouncePositionM']
                    if not (0<=x<=table['length'] and abs(y)<=table['width']/2):
                        continue
                    timeline={float(f['seconds']):f['frame'] for f in frames if f['seconds']>=t}
                    times=sorted({t,*map(float,np.arange(t+.004,t+.7,.004)),*timeline})
                    prediction=bridge.request(dict(type='predictTableRebound',calibration=calibration,
                        times=times,impact=dict(t=t,position=vector([x,y,z]),
                            velocity=vector(step['incomingVelocityMps']),omega=vector([0,0,0]))))
                    path=[]
                    for time,sample in zip(times,prediction['samples']):
                        if not sample:
                            break
                        point=sample['position']
                        if not (point['z']>=radius-1e-8 and 0<=point['x']<=table['length']
                                and abs(point['y'])<=table['width']/2):
                            break
                        uv=camera.project(point)
                        if uv:
                            path.append(dict(frame=timeline.get(time),x=uv[0],y=uv[1],seconds=time,
                                             positionM=[point[k] for k in 'xyz'],
                                             velocityMps=[sample['velocity'][k] for k in 'xyz'],
                                             spinRps=[sample['omega'][k]/(2*np.pi) for k in 'xyz']))
                    # Comparison only, after prediction. Take the nearest
                    # retained measurement per timestamp and keep the count.
                    measured={f['frame']:[b for b in f['candidates'] if 'alternativeTo' not in b]
                              for f in frames if f['seconds']>=max(t,fit['cutoffSeconds'])}
                    errors=[min(np.hypot(q['x']-b['x'],q['y']-b['y']) for b in measured[q['frame']])
                            for q in path if measured.get(q['frame'])]
                    # Bridge the gap from the last displayed incoming frame
                    # to plane contact using the same incoming ballistic arc.
                    frame_times={f['frame']:f['seconds'] for f in frames}
                    last=step['path'][-1] if step.get('path') else None
                    incoming_extension=[]
                    if last and path:
                        incoming_extension.append(dict(last))
                        last_time=frame_times[last['frame']]
                        v=np.array(step['incomingVelocityMps'])
                        for elapsed in np.arange(last_time+.002,t,.002)-t:
                            position=np.array([x,y,z])+elapsed*v
                            position[2]-=.5*calibration['gravity']*elapsed**2
                            uv=camera.project(vector(position))
                            if uv:
                                incoming_extension.append(dict(x=uv[0],y=uv[1],seconds=float(t+elapsed),positionM=position.tolist()))
                        incoming_extension.append(dict(x=path[0]['x'],y=path[0]['y'],seconds=t,
                                                       positionM=[x,y,z],velocityMps=v.tolist()))
                    step['rebound']=dict(path=path,incomingExtension=incoming_extension,
                                         assumedIncomingSpinRps=0,
                                         comparisonFrames=len(errors),
                                         comparisonMedianErrorPx=float(np.median(errors)) if errors else None,
                                         outgoingVelocityMps=prediction['outgoingVelocity'])
                if 'rebound' in fit:
                    count+=1
                    file.write_text(json.dumps(fit,indent=2)+'\n')
    finally:
        bridge.close()
    print(f'{count} fits with model-only rebound predictions')


if __name__=='__main__':
    main()
