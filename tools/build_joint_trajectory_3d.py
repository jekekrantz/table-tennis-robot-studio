"""Build the 3D session view from the existing joint optimization datasets."""
import argparse
import json
import subprocess
from pathlib import Path

import cv2
import numpy as np

from tools.fit_joint_robot_table import table_transform
from tools.fit_robot_to_fixed_trajectories import LABELS, vector
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.fit_observed_impact_trajectories import xyz
from tools.refine_incoming_ball_images import read, write


DATASETS = {
    'wide-joint': ('Joint refinement · Wide starts and smooth Magnus',
                   'audio-event-dataset-wide-joint-720p240'),
    'rigid-joint': ('Joint refinement · Rigid tabletop contact', 'audio-event-dataset-rigid-joint-720p240'),
    'robust-commands': ('Robust robot commands · 0.1 mm tabletop prior',
                        'audio-event-dataset-robust-commands-720p240'),
    'contact-2mm': ('Fitted robot geometry · 1 mm release · 2 mm tabletop prior', 'audio-event-dataset-contact-2mm-720p240'),
    'contact-0p1mm': ('Fitted robot geometry · 1 mm release · 0.1 mm tabletop prior',
                     'audio-event-dataset-contact-0p1mm-720p240'),
    'estimated-robot': ('Fitted robot geometry · 1 mm release', 'audio-event-dataset-estimated-robot-720p240'),
    'tight-release': ('Tighter wheel release · Images only', 'audio-event-dataset-tight-wheel-release-720p240'),
    'connector': ('Connector aligned · Images only', 'audio-event-dataset-connector-at-edge-720p240'),
    'visual': ('Images only', 'audio-event-dataset-images-only-720p240'),
    'ablation': ('Images + audio cue', 'audio-event-dataset-images-plus-audio-cue-720p240'),
    'original': ('Original audio-assisted fit', 'audio-event-dataset-720p240'),
}
BOUNCES = {'shared-bounce': 'Shared bounce', 'per-shot-bounce': 'Per-shot bounce'}


def frame_centers(root, source):
    raw=read(root/'ball-detection-paired-shadow-720p240/candidates.json')
    points={}
    for shot in raw:
        name=shot['shot']
        points[name]={row['frame']:np.array([[b['x'],b['y']] for b in row['candidates']
            if 'alternativeTo' not in b and not b.get('rejectedShadow')]).reshape(-1,2)
            for row in shot['frames']}
        attempts=source/name/'attempts.json'
        if attempts.exists():
            for row in read(attempts):
                if row['status']=='recovered':
                    c=row['candidate']
                    points[name][row['frame']]=np.array([[c['x'],c['y']]])
    return points


def compact(path, candidates, n, surface, impact, launch, audio_cue, sound_speed):
    result=[]
    for point in path:
        p=np.array(point['positionM'])
        v=np.array(point['velocityMps'])
        spin=np.array(point['spinRps'])
        frame=point.get('frame')
        centers=candidates.get(frame)
        error=(float(np.linalg.norm(centers-[point['x'],point['y']],axis=1).min())
               if centers is not None and len(centers) else None)
        time=point['seconds']
        result.append([*p.tolist(),float(np.linalg.norm(v)),float(np.linalg.norm(spin)),
                       float(1000*(n@p-surface)),1000*(time-impact),error,frame,
                       1000*(time+np.linalg.norm(p)/sound_speed-audio_cue) if audio_cue is not None else None,
                       1000*(time-launch)])
    return result


def camera_model(camera):
    return np.array([[camera['fx'],0,camera['cx']],[0,camera['fy'],camera['cy']],[0,0,1]])


def fov_rays(camera, basis):
    w,h=camera['referenceWidth']-1,camera['referenceHeight']-1
    corners=np.array([[0,0],[w,0],[w,h],[0,h],[0,0]],dtype=float)
    pixels=np.concatenate([np.linspace(a,b,13)[:-1] for a,b in zip(corners[:-1],corners[1:])])
    xy=cv2.undistortPoints(pixels.reshape(-1,1,2),camera_model(camera),
                            np.asarray(camera['distortion'])).reshape(-1,2)
    camera_rays=np.column_stack([xy,np.ones(len(xy))])
    return (camera_rays@basis).tolist()


def launch_geometry(bridge, robot, command, rotation, origin, geometry=None, actuator=None):
    pose=dict(x=robot['baseX'],y=robot['baseY'],z=robot['baseZ'],yawDeg=robot['yawDeg'])
    angles=dict(aimDeg=command['aimDeg']*robot['aimGain'],
                elevationDeg=command['elevationDeg']*robot['elevationGain']+robot['elevationBiasDeg'])
    if actuator:
        angles={key:actuator[key] for key in angles}
    state=bridge.request(dict(type='robotLaunchStates',robotPose=pose,geometry=geometry,
                              shots=[angles],includeJoints=True))['states'][0]
    return dict(**angles,joints=[(rotation@vector(point)+origin).tolist() for point in state['joints']],
                forward=(rotation@vector(state['forward'])).tolist(),
                spinAxis=(rotation@vector(state['spinAxis'])).tolist())


def back_extension(bridge, calibration, track, launch_time, camera, basis):
    first=track['path'][0]
    if launch_time>=first['seconds']:
        return []
    dt=first['seconds']-launch_time
    times=np.linspace(first['seconds'],launch_time,max(2,int(np.ceil(dt/.004))+1))
    anchor=track['path'][-1]
    states=bridge.request(dict(type='flightFromImpact',times=times.tolist(),calibration=calibration,
        impact=dict(t=anchor['seconds'],position=xyz(anchor['positionM']),
                    velocity=xyz(anchor['velocityMps']),omega=xyz(np.asarray(anchor['spinRps'])*2*np.pi))))['samples'][::-1]
    positions=np.array([vector(state['position']) for state in states])
    raw=positions@basis.T
    image=cv2.projectPoints(raw,np.zeros(3),np.zeros(3),camera_model(camera),
                            np.asarray(camera['distortion']))[0].reshape(-1,2)
    points=[]
    for t,state,position,uv,camera_point in zip(times[::-1],states,positions,image,raw):
        points.append(dict(frame=None,seconds=float(t),positionM=position.tolist(),
                           velocityMps=vector(state['velocity']).tolist(),spinRps=(vector(state['omega'])/(2*np.pi)).tolist(),
                           x=float(uv[0]),y=float(uv[1]),inFrontOfCamera=bool(camera_point[2]>.05)))
    # Share the exact first tracked vertex at the seam.
    points[-1]={**first,'inFrontOfCamera':True}
    return points


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('dataset',type=Path)
    args=ap.parse_args()
    root=args.dataset
    output=root/'joint-trajectories-3d'
    output.mkdir(exist_ok=True)
    geometry=json.loads(subprocess.check_output(
        ['node','-p','JSON.stringify(require("./robot-geometry.js").constants)'],
        cwd=Path(__file__).resolve().parents[1],text=True))
    table_geometry=read(root/'shot-plan.json')['calibration']['table']
    original=frame_centers(root,root/'extended-rebound-720p240')
    endpoint=frame_centers(root,root/'visual-endpoint-fit-720p240/extended')
    variants=[]
    bridge=ModelBridge(Path(__file__).resolve().parents[1])
    for mode,(label,folder) in DATASETS.items():
        dataset=root/folder
        if not dataset.is_dir():
            continue
        summary=read(dataset/'calibration/shared.json')
        frames=read(dataset/'calibration/coordinate-frames.json')
        basis=np.asarray(frames['gravityFrameToRawCamera'])
        camera=read(dataset/'calibration/camera.json')['camera']
        calibration=read(dataset/'calibration/flight-physics.json')
        rays=fov_rays(camera,basis)
        robot,bounce,table=summary['robot'],summary['bounce'],summary['table']
        n=np.array(table['normalCameraGravity'])
        surface=table['surfaceOffsetM']
        q=np.r_[[robot[k] for k in LABELS],bounce['restitutionOffset'],bounce['friction'],
                 n[:2]/n[2],surface]
        rotation,origin=table_transform(q,np.array(frames['nominalTableToGravityFrame']),
                                         np.array(frames['nominalCameraPositionInTableM']))
        fitted_geometry=summary.get('robotGeometry')
        for variant,bounce_label in BOUNCES.items():
            if not (dataset/variant/'index.json').is_file():
                continue
            key=f'{mode}-{variant}'
            variants.append(dict(id=key,label=f'{label} · {bounce_label}'))
            shots=[]
            inspection=output/key
            inspection.mkdir(exist_ok=True)
            for row in read(dataset/variant/'index.json'):
                name=row['shot']
                events=read(dataset/row['labels'])
                track=read(dataset/row['trajectory'])
                metadata=read(dataset/events['metadata'])
                packet=metadata.get('command',{}).get('packetBytes',[])
                wheel_a=wheel_b=None
                if len(packet)>=15:
                    wheel_a=int.from_bytes(bytes(packet[7:11]),'little',signed=True)
                    wheel_b=int.from_bytes(bytes(packet[11:15]),'little',signed=True)
                observed=(original if mode=='original' else endpoint)[name]
                impact,launch=events['fittedImpact'],events['estimatedLaunch']
                cue=metadata['originalAudioCue']['association']['arrivalVideoTimeSeconds']
                def encode(points):
                    return compact(points,observed,n,surface,impact['eventVideoSeconds'],launch['eventVideoSeconds'],
                                   cue,metadata['clock']['speedOfSoundMps'])
                extension=back_extension(bridge,calibration,track,launch['eventVideoSeconds'],camera,basis)
                visible_extension=[p for p in extension if p['inFrontOfCamera']]
                track['launchExtrapolation']=visible_extension
                track['kind']='Selected 3D fit'
                write(inspection/f'{name}.json',track)
                joints=launch_geometry(bridge,robot,metadata['command']['params'],rotation,origin,
                                       fitted_geometry,events.get('robotActuatorState'))
                shots.append(dict(id=name,split=row['split'],incoming=encode(track['path']),
                    launchExtension=encode(extension),joints=joints,
                    rebound=encode(track['rebound']['path']),metrics=events['fitMetrics'],
                    command=metadata['command']['params'],wheelA=wheel_a,wheelB=wheel_b,
                    impact=impact,launch=launch,
                    robotLaunch=events.get('robotModeledLaunch',metadata['robotPredictedLaunch']),planeIntersection=events['planeIntersection']))
            write(output/f'{key}.json',dict(shots=shots,robot=robot,plane=table,table=table_geometry,
                  orientation=rotation.tolist(),origin=origin.tolist(),bounce=bounce,physics=summary['physics'],
                  geometry={**geometry,**(fitted_geometry or {})},fittedGeometry=bool(fitted_geometry),fovRays=rays,placement=summary.get("robotPlacementConstraint"),
                  launchPositionSigmaM=summary.get('launchPositionSigmaM',.05),
                  contactPositionSigmaM=summary.get('contactPositionSigmaM',.012),
                  contactPositionPriorLoss=summary.get('contactPositionPriorLoss','soft_l1'),
                  dataset=f'../{folder}/{variant}/index.json'))
    bridge.close()
    write(output/'variants.json',variants)
    target=Path(__file__).with_name('joint_trajectory_3d.html')
    (output/'index.html').write_text(target.read_text())
    print(f'{len(variants)} model variants, {len(shots)} shots per variant')


if __name__=='__main__':
    main()
