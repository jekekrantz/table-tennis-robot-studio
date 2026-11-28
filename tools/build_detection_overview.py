"""Build clickable mean-background overlays for the ball evidence inspector."""
import argparse
import json
import os
import wave
from pathlib import Path

import cv2
import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, sosfilt

from tools.fit_physics_ball_trajectory import Projector
from tools.inspect_tracking_timing import audio_clock

from tools.temporal_background import LinearBackground


def publish_overview(overview, names, default_fit=None):
    tools=Path(__file__).parent
    html=(tools/'detection_overview.html').read_text()
    script=(tools/'detection_overview.js').read_text()
    palette=cv2.applyColorMap(np.arange(256,dtype=np.uint8),cv2.COLORMAP_TURBO).reshape(-1,3)
    colors=[f'#{r:02x}{g:02x}{b:02x}' for b,g,r in palette]
    module=(f'const overviewMarkup={json.dumps(html)};\n'
            f'const shots={json.dumps(names)};\nconst palette={json.dumps(colors)};\n'
            f'const defaultFit={json.dumps(default_fit)};\n'
            +script+'\nexport function openOverview(host, options={}) {\n'
            ' return mountOverview(host, {baseUrl:import.meta.url, '
            'data:shots.map(shot=>({shot})), colors:palette, defaultFit, ...options});\n}\n')
    for name,content in (
        ('overview-component.js',module),
        ('index.html','''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Detections on the mean background</title>
<style>:root{color-scheme:dark;background:#171a1e;color:#eef2f5;font:15px system-ui}
body{max-width:1280px;margin:18px auto;padding:0 14px}</style>
<main id="overview"></main>
<script type="module">
import {openOverview} from "./overview-component.js";
openOverview(document.getElementById("overview"));
</script></html>
''')):
        path=overview/name
        pending=path.with_suffix(path.suffix+'.tmp')
        pending.write_text(content)
        pending.replace(path)


def add_observed_recovery_frames(overview, shot, tracking):
    name=shot['shot']
    rows=[row for row in shot.get('detectionRecovery',[])
          if not (overview.parent/name/f"{row['frame']}-observed.jpg").exists()]
    if not rows:
        return
    target=overview/'observed'/name
    target.mkdir(parents=True,exist_ok=True)
    video=next((tracking/name).glob('*.mp4'))
    cap=cv2.VideoCapture(str(video),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
    try:
        next_frame=None
        for row in sorted(rows,key=lambda row:row['frame']):
            frame=row['frame']
            path=target/f'{frame}.jpg'
            if not path.exists():
                if next_frame is None:
                    cap.set(cv2.CAP_PROP_POS_FRAMES,frame)
                    next_frame=frame
                while next_frame<frame:
                    if not cap.grab():
                        raise OSError(f'{name}: cannot seek to observed frame {frame}')
                    next_frame+=1
                ok,image=cap.read()
                if not ok or not cv2.imwrite(str(path),image,[cv2.IMWRITE_JPEG_QUALITY,92]):
                    raise OSError(f'{name}: cannot save observed frame {frame}')
                next_frame=frame+1
            row['observed']=path.relative_to(overview).as_posix()
    finally:
        cap.release()


def add_trajectory_colors(shot, fits, tracking, camera):
    if not fits:
        return
    source=tracking/shot['shot']
    report=json.loads((source/'physics-fit-audio/physics-fit.json').read_text())
    cue=report['audioBounceConstraint']
    prefix=json.loads((source/'manifest.json').read_text())['requestedCapture']['captureId']
    metadata=json.loads((source/(prefix+'-audio.json')).read_text())
    rate=audio_clock(metadata)['hardwareRateHz']
    with wave.open(str(source/metadata['wavSourceName'])) as stream:
        if stream.getsampwidth()!=2 or stream.getnchannels()!=1:
            raise ValueError(f"{shot['shot']}: expected PCM16 mono audio")
        pcm=np.frombuffer(stream.readframes(stream.getnframes()),'<i2').astype(float)/32768
    highpass=sosfilt(butter(3,1000,fs=rate,btype='highpass',output='sos'),pcm)
    envelope=np.sqrt(np.maximum(0,uniform_filter1d(highpass**2,max(1,round(rate*.001)))))
    floor=max(1e-6,float(cue['association']['noiseMedian']))
    zero=cue['audioSampleZeroVideoSeconds']
    speed=cue['assumedSoundSpeedMps']
    config=json.loads(Path(report['configurationSource']).read_text())
    radius=.5*config['calibration']['physics']['ballDiameterM']
    times={f['frame']:f['seconds'] for f in shot['frames']}
    clock=np.arange(len(envelope))
    for fit in fits:
        for step in [fit,*[row.get('trajectory',row) for row in fit.get('iterations',[])]]:
            rebound=step.get('rebound',{})
            for key,path in (
                ('incoming',step.get('path',[])),
                ('extension',rebound.get('incomingExtension',[])),
                ('rebound',rebound.get('path',[])),
            ):
                measured=[(p,p.get('seconds',times.get(p.get('frame')))) for p in path if 'positionM' in p]
                measured=[(p,t) for p,t in measured if t is not None]
                if not measured:
                    continue
                xyz=np.array([p['positionM'] for p,_ in measured])
                microphone=np.zeros(3) if measured[0][0].get('cameraRelative') else camera.position
                delay=np.linalg.norm(xyz-microphone,axis=1)/speed
                sample=(np.array([t for _,t in measured])+delay-zero)*rate
                magnitude=np.interp(sample,clock,envelope,left=np.nan,right=np.nan)
                measured_times=np.array([t for _,t in measured])
                velocity=(np.gradient(xyz,measured_times,axis=0) if len(measured)>1
                          and np.all(np.diff(measured_times)>0) else np.full_like(xyz,np.nan))
                for (point,t),position,travel,value,speed_xyz in zip(measured,xyz,delay,magnitude,velocity):
                    point['seconds']=t
                    if np.isfinite(speed_xyz).all():
                        point.setdefault('velocityMps',np.round(speed_xyz,3).tolist())
                    point.setdefault('clearanceMm',round(1000*(position[2]-radius),2))
                    point['soundTravelMs']=round(1000*float(travel),2)
                    if np.isfinite(value):
                        point['impactAudioDb']=round(float(20*np.log10(max(1e-8,value)/floor)),2)

                # Interpolate the trajectory and recompute propagation delay
                # every 0.5 ms so frame-step colors cannot skip an impact peak.
                sample_times=np.array([t for _,t in measured])
                dense=np.unique(np.r_[sample_times,np.arange(sample_times[0],sample_times[-1],.0005)])
                if len(dense)>1 and len(sample_times)>1:
                    world=np.stack([np.interp(dense,sample_times,xyz[:,k]) for k in range(3)],axis=1)
                    u=np.interp(dense,sample_times,[p['x'] for p,_ in measured])
                    v=np.interp(dense,sample_times,[p['y'] for p,_ in measured])
                    arrivals=(dense+np.linalg.norm(world-microphone,axis=1)/speed-zero)*rate
                    amplitude=np.interp(arrivals,clock,envelope,left=np.nan,right=np.nan)
                    db=20*np.log10(np.maximum(1e-8,amplitude)/floor)
                    step.setdefault('audioColorPaths',{})[key]=[
                        [round(float(x),2),round(float(y),2),round(float(level),1) if np.isfinite(level) else None]
                        for x,y,level in zip(u,v,db)]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inspector',type=Path)
    parser.add_argument('backgrounds',type=Path)
    parser.add_argument('--tracking',type=Path)
    parser.add_argument('--camera',type=Path)
    parser.add_argument('--direct-alignment',type=Path)
    parser.add_argument('--shared-rebound',type=Path)
    parser.add_argument('--joint-impact',type=Path)
    parser.add_argument('--robot-table-joint',type=Path)
    parser.add_argument('--detection-recovery',type=Path)
    parser.add_argument('--recovery-direct',type=Path)
    parser.add_argument('--overview-name',default='overview')
    parser.add_argument('--session-3d',type=Path)
    parser.add_argument('--direct-residual-color-max',type=float,default=24.,
                        help='Upper colour-scale limit for direct-fit mean absolute luminance residual')
    args=parser.parse_args()
    if bool(args.tracking)!=bool(args.camera):
        parser.error('--tracking and --camera must be supplied together')
    camera=Projector(json.loads(args.camera.read_text())['camera'],1) if args.camera else None
    data=json.loads((args.inspector/'candidates.json').read_text())
    trajectories={}
    overview=args.inspector/args.overview_name
    direct_summaries={}
    if args.direct_alignment:
        report=json.loads((args.direct_alignment/'summary.json').read_text())
        direct_summaries={row['shot']:row for row in report['shots']}
    recovery_direct={}
    if args.recovery_direct:
        report=json.loads((args.recovery_direct/'summary.json').read_text())
        recovery_direct={row['shot']:row for row in report['shots']}
    for shot in data:
        current=args.inspector/shot['shot']/'robust-incoming-trajectory.json'
        name=shot['shot']
        fits=[]
        if current.exists():
            fits.append(json.loads(current.read_text()))
        if name in direct_summaries:
            report=direct_summaries[name]
            refined=json.loads((args.direct_alignment/name/'trajectory.json').read_text())
            if fits and (refined['bounceSeconds']!=fits[0]['bounceSeconds']
                         or refined['bounceImagePx']!=fits[0]['bounceImagePx']):
                raise ValueError(f'{name}: direct fit belongs to a different contact anchor')
            review_url=Path(os.path.relpath(args.direct_alignment,overview)).as_posix()
            def add_residual_values(path, folder):
                rows=json.loads((args.direct_alignment/name/folder/'frames.json').read_text())
                by_frame={item['frame']:item for item in rows}
                for point in path:
                    row=by_frame.get(point.get('frame'))
                    if row:
                        point['directResidualMeanBefore']=row['sadY'][0]/row['pixels']
                        point['directResidualMeanAfter']=row['sadY'][1]/row['pixels']
                        if 'signedMeanYAfter' in row:
                            point['directResidualSignedAfter']=row['signedMeanYAfter']
            add_residual_values(refined['path'], 'final')
            for level in report['stages']:
                stage_path=level['trajectory']
                add_residual_values(stage_path['path'], f"level-{level['downsample']}")
                stage_path['photometric']=dict(
                    frames=report['frames'],accepted=level['accepted'],
                    footprint=level['footprint'],
                    pixelCost=[level['before']['pixelCost'],level['candidate']['pixelCost']],
                    residualColorMax=args.direct_residual_color_max,
                    reviewUrl=f'{review_url}/#{name}')
            refined['iterations']=report['stages']
            refined['photometric']=dict(
                frames=report['frames'], accepted=report['accepted'], footprint=report.get('footprint'),
                pixelCost=[report['before']['pixelCost'],report['after']['pixelCost']],
                residualColorMax=args.direct_residual_color_max,
                reviewUrl=f'{review_url}/#{name}')
            fits.append(refined)
        if args.shared_rebound:
            path=args.shared_rebound/f'{name}.json'
            rebounds=json.loads(path.read_text()) if path.exists() else {}
            for trajectory in fits:
                is_direct=trajectory['kind']=='Direct image alignment'
                variants=[('direct' if is_direct else 'incoming',trajectory)]
                if is_direct:
                    variants.extend((f"stage-{stage['downsample']}",stage['trajectory'])
                                    for stage in trajectory['iterations'])
                for key, variant in variants:
                    rebound=variant['rebound']
                    fitted=rebounds.get(key)
                    rebound.update(fitted if fitted else dict(path=[], unsupported=True))
        if args.joint_impact:
            joint=args.joint_impact/f'{name}.json'
            if joint.exists():
                fits.append(json.loads(joint.read_text()))
        if args.detection_recovery:
            refit_path=args.detection_recovery/name/'robust-incoming-trajectory.json'
            if refit_path.exists():
                fits.append(json.loads(refit_path.read_text()))
        if name in recovery_direct:
            report=recovery_direct[name]
            refined=json.loads((args.recovery_direct/name/'trajectory.json').read_text())
            folder=args.recovery_direct/name/'final'
            by_frame={row['frame']:row for row in json.loads((folder/'frames.json').read_text())}
            for point in refined['path']:
                row=by_frame.get(point['frame'])
                if row and 'signedMeanYAfter' in row:
                    point['directResidualSignedAfter']=row['signedMeanYAfter']
            refined['kind']='Direct alignment after recovery'
            url=Path(os.path.relpath(args.recovery_direct,overview)).as_posix()
            refined['photometric']=dict(frames=report['frames'], accepted=report['accepted'],
                footprint=report['footprint'], pixelCost=[report['before']['pixelCost'],report['after']['pixelCost']],
                residualColorMax=args.direct_residual_color_max, reviewUrl=f'{url}/#{name}')
            fits.append(refined)
        if args.robot_table_joint:
            coupled=args.robot_table_joint/f'{name}.json'
            if coupled.exists():
                fits.append(json.loads(coupled.read_text()))
        trajectories[name]=fits
    if camera is not None:
        for shot in data:
            add_trajectory_colors(shot,trajectories.get(shot['shot']),args.tracking,camera)
    impact_file=args.inspector/'image-audio-impacts.json'
    impacts=json.loads(impact_file.read_text()) if impact_file.exists() else {}
    overview.mkdir(exist_ok=True)
    cv2.setNumThreads(1)
    for shot in data:
        model=LinearBackground.load(args.backgrounds/shot['shot']/'background.npz')
        bg,_,_=model.predict(np.mean([f['seconds'] for f in shot['frames']]))
        if not cv2.imwrite(str(overview/(shot['shot']+'.png')),np.clip(np.rint(bg),0,255).astype(np.uint8)):
            raise OSError(shot['shot'])
    compressed=[dict(shot=s['shot'],fire=s['fire'],imageAudioImpact=impacts.get(s['shot']),trajectories=trajectories.get(s['shot']),frames=[
        dict(frame=f['frame'],seconds=f['seconds'],candidates=[
            dict(x=b['x'],y=b['y'],diameter=b['diameter'],blur=b['blur'],angle=b.get('angle'),score=b.get('score'),
                 cause=('shadow' if b.get('rejectedShadow') else
                        'replaced' if b.get('alternativeTo') == 'joint fit' else
                        'duplicate' if b.get('alternativeTo') == 'converged duplicate' else
                        'overlap' if 'alternativeTo' in b else None),source=b['seedSource']) for b in f['candidates']])
        for f in s['frames']]) for s in data]
    if args.detection_recovery:
        recoveries=json.loads((args.detection_recovery/'summary.json').read_text())
        review_url=Path(os.path.relpath(args.detection_recovery,overview)).as_posix()
        for shot in compressed:
            name=shot['shot']
            shot['recoveryReview']=f'{review_url}/#{name}'
            shot['detectionRecovery']=recoveries.get(name,[])
    if args.session_3d:
        session_url=Path(os.path.relpath(args.session_3d,overview)).as_posix()
        for shot in compressed:
            shot['session3d']=f"{session_url}/#{shot['shot']}"
    for shot in compressed:
        if args.tracking:
            add_observed_recovery_frames(overview,shot,args.tracking)
        path=overview/(shot['shot']+'.json')
        pending=path.with_suffix('.json.tmp')
        pending.write_text(json.dumps(shot, separators=(',', ':'), allow_nan=False))
        pending.replace(path)
    publish_overview(overview,[s['shot'] for s in data])
    print(f'{len(data)} clickable overviews')


if __name__=='__main__':
    main()
