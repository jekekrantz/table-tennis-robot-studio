"""Publish native drill recordings in the shared 3D and detection viewers."""
import argparse
import html
import json
import os
from pathlib import Path

import numpy as np

from tools.analyze_drill_dataset import load_recording
from tools.build_detection_overview import publish_overview
from tools.build_joint_trajectory_3d import compact, fov_rays, launch_geometry
from tools.export_audio_shot_dataset import describe_state, state_vectors
from tools.fit_drill_geometry import Camera
from tools.fit_drill_trajectories import ROOT
from tools.fit_joint_robot_table import LABELS, table_transform
from tools.fit_observed_impact_trajectories import xyz
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.refine_incoming_ball_images import read, write


def flight_samples(bridge, calibration, row, camera, table_bounce):
    impact=row['bounceSeconds']
    center=np.asarray(row['bouncePositionM'])
    seed=dict(t=impact,position=xyz(center),velocity=xyz(row['incomingMps']),
              omega=xyz(2*np.pi*np.asarray(row['fittedSpinRps'])))
    groups=[[item[:2] for item in row['fitSamples'] if (item[1]>impact)==rebound]
            for rebound in (False,True)]
    first=groups[0][0][1]
    launch=row['releaseSeconds']
    extension=np.linspace(launch,first,max(2,int(np.ceil((first-launch)/.008))+1))
    traces=[]
    for rebound,group in enumerate(groups):
        ordered=[(None,impact),*(group if rebound else reversed(group))]
        if not rebound and launch<first:
            ordered.extend((None,t) for t in extension[-2::-1])
        states=bridge.request(dict(type='flightFromImpact',impact=seed,calibration=calibration,
                       times=[t for _,t in ordered],rebound=bool(rebound),tableBounce=table_bounce))['samples']
        points=[]
        for (frame,time),state in zip(ordered,states,strict=True):
            p=state_vectors(state)
            world=np.asarray(p['positionM'])
            x,y=camera.project(world)
            p.update(frame=frame,seconds=time,x=float(x),y=float(y),
                     inFrontOfCamera=bool((camera.r@(world-camera.center))[2]>.1),
                     positionM=(world-camera.center).tolist())
            points.append(p)
        traces.append(points)
    incoming=list(reversed(traces[0][:1+len(groups[0])]))
    return incoming,traces[1],list(reversed(traces[0][1+len(groups[0]):]))+incoming[:1] if launch<first else []


def build_run(source, analysis, fit, run_output, bridge, joint, geometry):
    recording=load_recording(source)
    run=analysis/source.name
    token=source.name.split('-')[2]
    camera=Camera(read(run/'camera.json'))
    trajectories=read(run/'trajectories.json')
    observations=read(run/'observations.json')['shots']
    fits=read(fit/f'{source.name}.json')
    selected=next(row for row in joint['starts'] if row['start']==joint['selectedStart'])
    n=np.asarray(selected['tableNormal'])
    origin=np.asarray(joint['originM'])
    table=selected['surfaceOffsetCommonM']
    bounce=selected['bounce']
    robot=selected['robot']
    parameters=np.r_[[robot[k] for k in LABELS],bounce['restitutionOffset'],bounce['friction'],n[:2]/n[2],table]
    rotation,offset=table_transform(parameters,np.eye(3),origin)
    offset=offset+origin-camera.center
    surface=table+n@(origin-camera.center)
    calibration=trajectories['physics']
    calibration['physics']['magnusBreakpointBlendRadPerSec']=4.
    image_model=dict(fx=camera.k[0,0],fy=camera.k[1,1],cx=camera.k[0,2],cy=camera.k[1,2],
                     distortion=camera.distortion.tolist(),referenceWidth=1280,referenceHeight=720)
    size=dict(length=2.74,width=1.525,netHeight=read(run/'camera.json')['netHeightM'])
    view=run_output/'joint-trajectories-3d'
    overview=run_output/'detections'
    overlay=view/'native-drill'
    overlay.mkdir(parents=True,exist_ok=True)
    overview.mkdir(parents=True,exist_ok=True)
    relative=lambda path:Path(os.path.relpath(path,overview)).as_posix()
    playback=relative(analysis/'review.html')
    video=relative(recording.file('.mp4'))
    background=relative(run/'reference.png')
    sensor_seconds=recording.seconds
    pts=recording.pts
    names,models=[],[]
    split={'shared fit':'train','held-out run':'test','unused for shared fit':'validation'}
    for obs in observations:
        number=obs['number']
        row=fits.get(f'{token}-{number:03d}')
        if row is None:
            continue
        name=f'shot-{number:03d}'
        names.append(name)
        incoming,rebound,extension=flight_samples(bridge,calibration,row,camera,bounce)
        impact_time=row['bounceSeconds']
        launch_time=row['releaseSeconds']
        impact_center=np.asarray(incoming[-1]['positionM'])
        gap=float(n@impact_center-surface-calibration['physics']['ballDiameterM']/2)
        pre=describe_state(incoming[-1],n)
        post=describe_state(rebound[0],n)
        impact=dict(centerPositionM=impact_center.tolist(),surfacePositionM=(impact_center-(n@impact_center-surface)*n).tolist(),
                    signedRadiusCorrectedPlaneErrorM=gap,incoming=pre,outgoing=post,eventVideoSeconds=impact_time,
                    friction=bounce['friction'],restitutionOffset=bounce['restitutionOffset'],
                    normalSpeedRatio=-post['normalVelocityMps']/pre['normalVelocityMps'])
        launch=describe_state({**row['launchState'],
            'positionM':(np.asarray(row['launchState']['positionM'])-camera.center).tolist()},n)
        metrics=dict(frameHoldout=row.get("frameHoldout",True),heldOutRmsAfterPx=row['jointRmsPx'],heldOutRmsBeforePx=row['baselineRmsPx'],
                     commandWeight=row['commandWeight'],planeErrorMm=gap*1000)
        centers={}
        frames=[]
        for frame,x,y,w,h,_,strength in obs['observations']:
            centers[frame]=np.array([[x,y]])
            next_pts=pts[min(frame+1,len(pts)-1)]
            media=(pts[frame]-pts[0]+min(1000,(next_pts-pts[frame])/2))/1e6
            frames.append(dict(frame=frame,seconds=float(sensor_seconds[frame]),mediaSeconds=media,
                 candidates=[dict(x=x,y=y,diameter=min(w,h),blur=abs(w-h),box=[w,h],score=strength)]))
        def encode(points):
            return compact(points,centers,n,surface,impact_time,launch_time,None,343.)
        actuator=row['actuator']
        joints=launch_geometry(bridge,robot,obs['params'],rotation,offset,selected['geometry'],actuator)
        speed=obs['params']['speedMps']*robot['speedGain']+robot['speedBiasMps']
        models.append(dict(id=name,split=split[row['split']],incoming=encode(incoming),rebound=encode(rebound),
            launchExtension=encode(extension),joints=joints,metrics=metrics,command=obs['params'],
            wheelA=obs['wheelA'],wheelB=obs['wheelB'],impact=impact,
            launch=dict(state=launch,eventVideoSeconds=launch_time,closestDistanceM=row['releaseToFlightMm']/1000),
            robotLaunch=dict(positionM=(np.asarray(row['releaseM'])-camera.center).tolist(),
                             velocityMps=(speed*np.asarray(joints['forward'])).tolist())))
        for point in incoming+rebound+extension:
            point['clearanceMm']=float(1000*(n@np.asarray(point['positionM'])-surface-calibration['physics']['ballDiameterM']/2))
        write(overlay/f'{name}.json',dict(kind='Selected 3D fit',path=incoming,rebound=dict(path=rebound,jointlyFitted=True),
            launchExtrapolation=[point for point in extension if point['inFrontOfCamera'] and
                                0<=point['x']<1280 and 0<=point['y']<720],
            jointFit=metrics))
        write(overview/f'{name}.json',dict(shot=name,fire=obs['robotEventSeconds'],frames=frames,trajectories=[],
            background=background,video=video,selectedFitBase='../joint-trajectories-3d/',
            reviewUrl=f'{playback}?run={token}&shot={number}'))
    name=recording.manifest['drill']['name']
    write(view/'native-drill.json',dict(shots=models,robot=robot,table=size,
        plane=dict(normalCameraGravity=n.tolist(),surfaceOffsetM=float(surface)),
        orientation=rotation.tolist(),origin=offset.tolist(),bounce=bounce,
        physics=calibration['physics'],geometry={**geometry,**selected['geometry']},fittedGeometry=True,
        fovRays=fov_rays(image_model,camera.r),launchPositionSigmaM=.001,contactPositionPriorLoss='exact',
        dataset=os.path.relpath(fit/'joint-calibration.json',view),overviewUrl='../detections/',recordingName=name))
    write(view/'variants.json',[dict(id='native-drill',label='Native drill · Joint robot and table fit')])
    template=Path(__file__).with_name('joint_trajectory_3d.html').read_text()
    (view/'index.html').write_text(template.replace('<html lang="en">','<html lang="en" data-drill-review>'))
    publish_overview(overview,names,default_fit='native-drill')
    return name,len(names)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('analysis',type=Path)
    parser.add_argument('fit',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    joint=read(args.fit/'joint-calibration.json')
    bridge=ModelBridge(ROOT)
    links=[]
    try:
        geometry=bridge.request({'type':'robotGeometry'})['geometry']
        for i,source in enumerate(sorted(p for p in args.dataset.glob('drill-run-*') if p.is_dir()),1):
            token=source.name.split('-')[2]
            name,count=build_run(source,args.analysis,args.fit,args.output/token,bridge,joint,geometry)
            playback=html.escape(os.path.relpath(args.analysis/'review.html',args.output))
            links.append(f'<li>Run {i} · {html.escape(name)} · {count} fitted trajectories '
                         f'<a href="{token}/joint-trajectories-3d/">Joint viewer</a> '
                         f'<a href="{playback}?run={token}">Full recording</a></li>')
            print(f'Run {i}: {count} trajectories',flush=True)
    finally:
        bridge.close()
    (args.output/'index.html').write_text('''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Drill recordings</title>
<style>:root{color-scheme:dark;font:16px system-ui;background:#101622;color:#e1e8f1}main{max-width:940px;margin:3em auto;padding:0 1em}
li{padding:.6em 0}a{color:#91d8f9;margin-left:.5em}</style><main><h1>Drill recordings</h1>'''
        +f'<p><a href="{html.escape(os.path.relpath(args.analysis/"review.html",args.output))}?filter=missing">Review shots without a tabletop fit</a> '
        +f'<a href="{html.escape(os.path.relpath(args.analysis/"review.html",args.output))}?filter=edge">Short rebounds and edge predictions</a></p>'
        +'<ul>'+''.join(links)+'</ul></main></html>')


if __name__=='__main__':
    main()
