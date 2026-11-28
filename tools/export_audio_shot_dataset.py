"""Export raw PCM recordings and two sets of trajectory-derived audio labels."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import wave

import numpy as np
from scipy.optimize import brentq, minimize_scalar

from tools.fit_joint_robot_table import ANGLE_SIGMA, GEOMETRY_NAMES, launches
from tools.fit_observed_impact_trajectories import xyz
from tools.fit_physics_ball_trajectory import ModelBridge, camera_basis
from tools.fit_robot_to_fixed_trajectories import COMMANDS, LABELS, vector
from tools.inspect_tracking_timing import audio_clock
from tools.refine_incoming_ball_images import Flight, read, write

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = {'shared-bounce':'joint-robot-table-720p240',
            'per-shot-bounce':'per-shot-bounce-720p240'}


def state_vectors(state):
    return dict(positionM=vector(state['position']).tolist(),
                velocityMps=vector(state['velocity']).tolist(),
                spinRps=(vector(state['omega'])/(2*np.pi)).tolist())


def describe_state(state, n):
    v=np.asarray(state['velocityMps'])
    vn=float(v@n)
    tangential=v-vn*n
    speed=float(np.linalg.norm(v))
    return {**state,'speedMps':speed,'normalVelocityMps':vn,
            'tangentialVelocityMps':tangential.tolist(),
            'tangentialSpeedMps':float(np.linalg.norm(tangential)),
            'angleToSurfaceDeg':float(np.rad2deg(np.arctan2(abs(vn),np.linalg.norm(tangential)))),
            'unitVelocity':(v/max(speed,1e-12)).tolist()}


def arrival(time, point, clock):
    distance=float(np.linalg.norm(point))
    delay=distance/clock['speedOfSoundMps']
    rate=clock['hardwareRateHz']
    zero=clock['audioSampleZeroVideoSeconds']
    sample=(time+delay-zero)*rate
    return dict(eventVideoSeconds=float(time),phoneDistanceM=distance,propagationSeconds=delay,
                predictedArrivalVideoSeconds=float(time+delay),
                eventSampleWithoutPropagation=(time-zero)*rate,
                predictedArrivalSample=sample, inRecording=0<=sample<clock['wavFrames'])


def sample(bridge, calibration, anchor, seconds):
    return bridge.request(dict(type='flightFromImpact',times=[float(seconds)],calibration=calibration,
        impact=dict(t=anchor['seconds'],position=xyz(anchor['positionM']),
                    velocity=xyz(anchor['velocityMps']),omega=xyz(2*np.pi*np.array(anchor['spinRps'])))))['samples'][0]


def closest_launch(bridge, calibration, fit, origin, clock, command_time, n):
    last=fit['path'][-1]
    first=fit['path'][0]['seconds']
    start=first-.25

    def geometric_loss(t):
        offset=vector(sample(bridge,calibration,last,t)['position'])-origin
        return float(offset@offset)

    t=fit.get('fittedLaunchVideoSeconds')
    if t is None:
        optimum=minimize_scalar(geometric_loss,bounds=(start,first),method='bounded',
                                options={'xatol':1e-6})
        t=min((start,float(optimum.x),first),key=geometric_loss)
        method='Closest pre-observation point on the incoming trajectory to fitted robot release point'
    else:
        method='Launch time estimated by the trajectory fit with the wheel exit position prior'
    state=describe_state(state_vectors(sample(bridge,calibration,last,t)),n)
    launch=dict(**arrival(t,state['positionM'],clock),state=state,method=method,
                closestDistanceM=float(np.sqrt(geometric_loss(t))),
                delayAfterMappedCommandSeconds=t-command_time)
    if 'fittedLaunchVideoSeconds' not in fit:
        launch.update(searchBoundsVideoSeconds=[start,first],atSearchBoundary=min(t-start,first-t)<.0001)
    return launch


def impact_labels(bridge, calibration, fit, table, bounce, clock):
    a,b=fit['path'][-1],fit['rebound']['path'][0]
    if a['seconds']!=b['seconds'] or a['positionM']!=b['positionM']:
        raise ValueError('Incoming and outgoing contact disagree')
    n=np.array(table['normalCameraGravity'])
    radius=calibration['physics']['ballDiameterM']/2
    surface=table['surfaceOffsetM']
    center=np.array(a['positionM'])
    signed=float(n@center-surface-radius)
    foot=center-(n@center-surface)*n
    pre,post=(describe_state({k:row[k] for k in ('positionM','velocityMps','spinRps')},n)
              for row in (a,b))
    incoming_vn=pre['normalVelocityMps']
    if incoming_vn>=0:
        raise ValueError('Impact must approach the table')
    restitution=float(np.clip(.98+.02*incoming_vn+bounce['restitutionOffset'],0,1))
    slip=np.asarray(pre['tangentialVelocityMps'])+radius*np.cross(n,2*np.pi*np.array(pre['spinRps']))
    slip_speed=float(np.linalg.norm(slip))
    alpha=min(.4,bounce['friction']*(1+restitution)*abs(incoming_vn)/max(slip_speed,1e-9))
    contact=dict(**arrival(a['seconds'],foot,clock),centerPositionM=center.tolist(),
                 surfacePositionM=foot.tolist(),centerImagePx=fit['bounceImagePx'],
                 signedRadiusCorrectedPlaneErrorM=signed,incoming=pre,outgoing=post,
                 restitutionOffset=bounce['restitutionOffset'],friction=bounce['friction'],
                 effectiveRestitution=restitution,normalSpeedRatio=-post['normalVelocityMps']/incoming_vn,
                 incomingContactSlipVelocityMps=slip.tolist(),incomingContactSlipSpeedMps=slip_speed,
                 tangentialImpulseFactor=alpha,contactMode='rolling' if alpha>=.4 else 'sliding')

    def relative_height(t):
        world=vector(sample(bridge,calibration,a,t)['position'])
        return float(n@world-surface-radius)

    lo,hi=a['seconds']-.06,a['seconds']+.06
    crossing=None
    if relative_height(lo)>=0 and relative_height(hi)<=0:
        t=brentq(relative_height,lo,hi,xtol=1e-7)
        state=describe_state(state_vectors(sample(bridge,calibration,a,t)),n)
        foot=np.asarray(state['positionM'])-radius*n
        crossing=dict(**arrival(t,foot,clock),surfacePositionM=foot.tolist(),
                      incoming=state,deltaFromFittedContactSeconds=t-a['seconds'],
                      extrapolatedPastFittedContact=t>a['seconds']+1e-7)
    return contact,crossing


def export(dataset, output, fit_root=None, label_source=None, shared_only=False):
    fit_root=fit_root or dataset
    variants={'shared-bounce':VARIANTS['shared-bounce']} if shared_only else VARIANTS
    shared_dir=fit_root/VARIANTS['shared-bounce']
    shared=read(shared_dir/'summary.json')
    table=shared['table']
    n=np.array(table['normalCameraGravity'])
    physics=read(dataset/'shot-plan.json')['calibration']
    config={key:physics[key] for key in ('physics','gravity')}
    config['physics'].update(shared['physics'])
    camera_report=read(dataset/'recalibration/camera-720p240.json')
    camera=camera_report['camera']
    position,forward,right,up=camera_basis(camera['pose'])
    gravity=read(dataset/'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    shot_candidates=read(dataset/'ball-detection-paired-shadow-720p240/candidates.json')
    names=sorted(shared['shots'])
    shots={s['shot']:s for s in shot_candidates}
    original_impacts=read(dataset/'ball-detection-paired-shadow-720p240/image-audio-impacts.json')
    visual_impacts=read(dataset/'visual-endpoint-fit-720p240/visual-impacts.json') if label_source else None
    shared_bounce=shared['bounce']
    shared_vector=np.r_[[shared['robot'][k] for k in LABELS],
                       shared_bounce['restitutionOffset'],shared_bounce['friction'],n[:2]/n[2],
                       table['surfaceOffsetM'],shared['physics']['dragScale'],shared['physics']['magnusScale']]
    if shared.get('robotGeometry'):
        shared_vector=np.r_[shared_vector,[shared['robotGeometry'][key] for key in GEOMETRY_NAMES]]
    output.mkdir(parents=True,exist_ok=True)
    calibration_dir=output/'calibration'
    calibration_dir.mkdir(exist_ok=True)
    write(calibration_dir/'camera.json',camera_report)
    write(calibration_dir/'shared.json',shared)
    if not shared_only:
        write(calibration_dir/'per-shot-bounce.json',read(fit_root/VARIANTS['per-shot-bounce']/'summary.json'))
    write(calibration_dir/'flight-physics.json',config)
    splits={}
    held_count=0
    for name in names:
        if name in shared['trainingShots']:
            splits[name]='train'
        else:
            splits[name]='validation' if held_count%2==0 else 'test'
            held_count+=1

    bridge=ModelBridge(ROOT)
    counts={variant:[] for variant in variants}
    try:
        example=read(shared_dir/(names[0]+'.json'))
        example['rebound']['incomingExtension']=[example['path'][-1]]
        flight=Flight(camera,gravity,config,example,bridge=bridge)
        rotation=flight.basis.T@np.stack([right,-up,forward])
        write(calibration_dir/'coordinate-frames.json',dict(gravityUpInRawCamera=gravity,
              gravityFrameToRawCamera=flight.basis.tolist(),nominalTableToGravityFrame=rotation.tolist(),
              nominalCameraPositionInTableM=position.tolist(),tablePlane=table))
        shot_records=[]
        commands=[]
        for name in names:
            folder=dataset/'tracking-720p240'/name
            manifest=read(folder/'manifest.json')
            commands.append(SimpleNamespace(command=[manifest['shot']['params'][k] for k in COMMANDS]))
            shot_records.append((name,folder,manifest))
        releases=launches(bridge,commands,shared_vector,rotation,position)
        common=[]
        for (name,folder,manifest),(release,velocity,spin) in zip(shot_records,releases):
            dest=output/'recordings'/name
            dest.mkdir(parents=True,exist_ok=True)
            capture_id=manifest['requestedCapture']['captureId']
            audio_path=folder/f'{capture_id}-audio.json'
            audio=read(audio_path)
            wav_file=dest/'audio.wav'
            shutil.copyfile(folder/audio['wavSourceName'],wav_file)
            with wave.open(str(wav_file),'rb') as wav:
                assert wav.getnframes()==audio['sampleFrames']
                assert wav.getnchannels()==audio['channels']
                assert wav.getsampwidth()==2 and wav.getframerate()==audio['sampleRateHz']
            shutil.copyfile(audio_path,dest/'audio-device.json')
            shutil.copyfile(folder/f'{capture_id}.json',dest/'camera-device.json')
            shutil.copyfile(folder/'manifest.json',dest/'command-and-capture.json')
            shutil.copyfile(folder/'audio-association.json',dest/'audio-association.json')
            states=folder/'physics-fit-audio/review/frame-states.jsonl'
            with states.open() as stream,(dest/'video-timestamps.jsonl').open('w') as out:
                for line in stream:
                    row=json.loads(line)
                    out.write(json.dumps(dict(frame=row['frame'],videoSeconds=row['timeSeconds']))+'\n')
            fit_report=read(folder/'physics-fit-audio/physics-fit.json')
            cue=fit_report['audioBounceConstraint']
            camera_device=read(dest/'camera-device.json')['frameMetadata']
            sensor_index=camera_device['layout'].index('sensorTimestampNs')
            video_zero=camera_device['frames'][0][sensor_index]
            clock=audio_clock(audio)
            clock.update(audioSampleZeroVideoSeconds=(clock['sampleZeroHardwareTimeNs']-video_zero)/1e9,
                         wavFrames=audio['sampleFrames'],speedOfSoundMps=343.,
                         absoluteAvOffsetVerified=False)
            event=manifest['shot']
            packet_hex=bytes(event['packet']).hex()
            transmissions=[row for row in event['trace'] if row['direction']=='tx' and
                           row.get('hex','').lower().replace(' ','')==packet_hex]
            fire=shots[name]['fire']
            recording=dict(shot=name,split=splits[name],clock=clock,
                audioSha256=hashlib.sha256(wav_file.read_bytes()).hexdigest(),
                command=dict(params=event['params'],packetBytes=event['packet'],
                    requestEpochMs=event['requestEpochMs'],requestPerformanceMs=event['requestPerformanceMs'],
                    matchingPacketTransmissions=transmissions,shotClockAnchor=event['clock'],
                    mappedVideoSeconds=fire,mappedWavSample=(fire-clock['audioSampleZeroVideoSeconds'])*clock['hardwareRateHz'],
                    mappingSource=read(folder/'physics-config-audio.json')['capture']['launchTimeSource']),
                robotPredictedLaunch=dict(positionM=release.tolist(),velocityMps=velocity.tolist(),spinRps=spin.tolist()),
                originalImpactAnchor=original_impacts[name],originalAudioCue=cue,
                sourceCaptureId=capture_id)
            if visual_impacts is not None:
                recording['visualImpactAnchor']=visual_impacts[name]
            write(dest/'recording.json',recording)
            audio_rel=f'recordings/{name}/audio.wav'
            common.append(dict(shot=name,split=splits[name],audio=audio_rel,
                               metadata=f'recordings/{name}/recording.json'))
            for variant,folder_name in variants.items():
                fitted=read(fit_root/folder_name/f'{name}.json')
                bounce=(shared_bounce if variant=='shared-bounce' else
                        fitted['rebound']['contactParameters'])
                contact,crossing=impact_labels(bridge,config,fitted,table,bounce,clock)
                actuator=fitted.get('robotActuatorState')
                modeled=(release,velocity,spin)
                if actuator:
                    state=np.r_[np.zeros(11),np.array([actuator['elevationOffsetDeg'],actuator['aimOffsetDeg']])/ANGLE_SIGMA]
                    cmd=SimpleNamespace(command=[event['params'][key] for key in COMMANDS])
                    modeled=launches(bridge,[cmd],shared_vector,rotation,position,[state])[0]
                launch=closest_launch(bridge,config,fitted,modeled[0],clock,fire,n)
                labels=dict(shot=name,split=splits[name],variant=variant,audio=audio_rel,
                            metadata=f'recordings/{name}/recording.json',fitMetrics=fitted['jointFit'],
                            fittedImpact=contact,planeIntersection=crossing,estimatedLaunch=launch)
                if actuator:
                    labels['robotActuatorState']=actuator
                    labels['robotModeledLaunch']=dict(zip(('positionM','velocityMps','spinRps'),
                                                         (v.tolist() for v in modeled)))
                target=output/variant
                target.mkdir(exist_ok=True)
                write(target/f'{name}.json',labels)
                write(target/f'{name}.trajectory.json',fitted)
                counts[variant].append(dict(shot=name,split=splits[name],audio=audio_rel,
                    labels=f'{variant}/{name}.json',trajectory=f'{variant}/{name}.trajectory.json'))
        write(output/'recordings.json',common)
        for variant,rows in counts.items():
            write(output/variant/'index.json',rows)
        write(output/'dataset.json',dict(schema='table-tennis-audio-events/v1',recordings=len(common),
            variants={k:f'{k}/index.json' for k in counts},splits=splits,labelSource=label_source))
        guide=(ROOT/'tools/audio_shot_dataset_README.md').read_text()
        if label_source:
            label_notes={
                'images-only':'Labels use the visual direction change, image detections, robot release geometry, and the table plane. Audio is attached after fitting for training and comparison.',
                'images-plus-audio-cue':'This paired comparison adds the existing acoustic arrival cue with its 20 ms uncertainty. It shares the visual seeds, extended image detections, priors, and split with the images-only dataset.'}
            guide=guide.replace('## Files',label_notes[label_source]+'\n\n## Files',1)
        (output/'README.md').write_text(guide)
        print('Exported',len(common),'lossless recordings and',sum(map(len,counts.values())),'label files')
    finally:
        bridge.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--fit-root',type=Path)
    parser.add_argument('--label-source',choices=['images-only','images-plus-audio-cue'])
    parser.add_argument('--shared-only',action='store_true')
    args=parser.parse_args()
    export(args.dataset,args.output or args.dataset/'audio-event-dataset-720p240',args.fit_root,args.label_source,args.shared_only)
