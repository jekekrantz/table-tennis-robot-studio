#!/usr/bin/env python3
"""Render an existing single-shot physical fit without refitting or firing.

Requires PyAV, OpenCV, NumPy, ffmpeg/ffprobe and the shared Node physics bridge.
Exports every source frame, exact-PTS H.264 video and per-frame state/audio JSONL.
"""
import argparse
import csv
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import subprocess
import wave

import cv2
import numpy as np

if __package__:
    from .fit_physics_ball_trajectory import ModelBridge, Projector, first_table_interval, load_observations
    from .inspect_tracking_timing import audio_clock
    from .video_timing import inspect_video
    from .tracking_review_events import review_events
else:
    from fit_physics_ball_trajectory import ModelBridge, Projector, first_table_interval, load_observations
    from inspect_tracking_timing import audio_clock
    from video_timing import inspect_video
    from tracking_review_events import review_events

ROOT=Path(__file__).resolve().parent.parent
ROBOT=(230,80,230);ESTIMATE=(255,210,0);DETECTED=(0,235,255);TABLE=(70,200,70)


def impact_countdown(time, index, bounces, times, end):
    future=[v for v in bounces if time-1e-9<=v['t']<=end+1e-9]
    if not future:return None
    impact=min(future,key=lambda v:v['t'])['t']
    return {'timeSeconds':impact,'secondsRemaining':max(0,impact-time),
            'framesRemaining':max(0,float(np.interp(impact,times,np.arange(len(times))))-index)}


def audio_interval(pcm, rate, offset, previous, current):
    """offset: audio sample zero relative to video zero; half-open sample bins."""
    start=math.ceil((previous-offset)*rate-1e-7)
    end=math.ceil((current-offset)*rate-1e-7)
    lo=max(0,start);hi=min(len(pcm),end)
    values=pcm[lo:hi] if hi>lo else pcm[:0]
    return values,{'requestedStartSample':start,'requestedEndSample':end,
                   'startSample':lo,'endSample':max(lo,hi),'sampleCount':len(values),
                   'complete':start>=0 and end<=len(pcm)}


def vec(value, divisor=1):
    return '('+', '.join(f'{value[k]/divisor:+.2f}' for k in 'xyz')+')'


def state_lines(label,state,impact):
    if state is None:return [label+': outside supported interval','p/v/spin: --; next table impact: --']
    return [label+' p [m]: '+vec(state['position'])+'  v [m/s]: '+vec(state['velocity']),
            'spin [rps, xyz]: '+vec(state['omega'],2*math.pi)+' | '+
            (f"next table impact: {impact['secondsRemaining']*1000:.1f} ms / {impact['framesRemaining']:.2f} frames"
             if impact else 'next table impact: none within supported interval')]


def panel(image,lines):
    width=min(image.shape[1]-16,900);height=21*len(lines)+12
    roi=image[6:6+height,6:6+width];roi[:]=(roi*.55).astype(np.uint8)
    for row,(text,color) in enumerate(lines):
        cv2.putText(image,text,(14,25+21*row),cv2.FONT_HERSHEY_SIMPLEX,.48,color,1,cv2.LINE_AA)


def projected(projector,point):
    p=projector.project(point)
    return None if p is None else (round(p[0]),round(p[1]))


def trajectory_layer(shape,projector,samples,valid,color):
    image=np.zeros(shape,np.uint8);previous=None
    for state,keep in zip(samples,valid):
        point=projected(projector,state['position']) if keep else None
        if point is not None and previous is not None:
            cv2.line(image,previous,point,color,1,cv2.LINE_AA)
        previous=point
    return image


def exposure_ticks(image,projector,samples,color):
    points=[projector.project(s['position']) if s else None for s in samples]
    if not all(points):return
    delta=np.array(points[1][:2])-points[0][:2];length=np.linalg.norm(delta)
    if length<1e-5:delta=np.array([1.,0.])
    for state,point in zip(samples,points):
        tangent=delta
        if 'velocity' in state:
            nearby=projector.project({k:state['position'][k]+state['velocity'][k]*1e-4 for k in 'xyz'})
            if nearby is not None:
                local=np.array(nearby[:2])-point[:2]
                if np.linalg.norm(local)>1e-8:tangent=local
        normal=np.array([-tangent[1],tangent[0]])/np.linalg.norm(tangent)*3
        center=np.array(point[:2])
        cv2.line(image,tuple(np.rint(center-normal).astype(int)),tuple(np.rint(center+normal).astype(int)),color,1,cv2.LINE_AA)


def measurement(state,observation,projector):
    if state is None or observation is None:return None
    p=projector.project(state['position'])
    if p is None:return None
    dx=p[0]-observation.x;dy=p[1]-observation.y
    residual=math.hypot(dx,dy);diameter_error=math.log(max(p[2],1)/max(observation.diameter,1))
    return {'centerResidualPx':residual,'dxPx':dx,'dyPx':dy,'diameterResidualPx':p[2]-observation.diameter,
            'centerResidualSigma':residual/observation.center_sigma,
            'diameterResidualSigma':diameter_error/observation.diameter_sigma_log}


def properly_tracked(residual):
    return residual is not None and residual['centerResidualSigma']<=3 and abs(residual['diameterResidualSigma'])<=3


def temporal_plots(output,times,models,validity,measurements,tracked,visible,accepted=True,event_report=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    union=np.logical_or(*validity.values());active=np.flatnonzero(union)
    events=(event_report or {}).get('events',[])
    event_times=[e['timeSeconds'] for e in events if e['timeSeconds'] is not None]
    limits=(min([times[active[0]]]+event_times)-.04,max([times[active[-1]]]+event_times)+.04)
    def event_lines(axes,fig):
        handles=[];labels=[]
        for event in events:
            if event['timeSeconds'] is None:continue
            for j,ax in enumerate(axes):
                line=ax.axvline(event['timeSeconds'],color=event['color'],linestyle='--',linewidth=.9,alpha=.8)
                if j==0:handles.append(line);labels.append(event['label'])
        if handles:fig.legend(handles,labels,loc='outside lower center',ncol=3,fontsize=8)
    for name,model in models.items():
        valid=validity[name];color='tab:purple' if name=='ROBOT' else 'tab:cyan'
        speed=np.array([math.sqrt(sum(s['velocity'][k]**2 for k in 'xyz')) if s and valid[i] else np.nan for i,s in enumerate(model['samples'])])
        spin=np.array([math.sqrt(sum(s['omega'][k]**2 for k in 'xyz'))/(2*math.pi) if s and valid[i] else np.nan for i,s in enumerate(model['samples'])])
        residual=np.array([m['centerResidualPx'] if m and valid[i] else np.nan for i,m in enumerate(measurements[name])])
        fig,axes=plt.subplots(4,1,figsize=(12,8),sharex=True,constrained_layout=True)
        axes[0].plot(times,speed,color=color);axes[0].set_ylabel('Speed [m/s]')
        axes[1].plot(times,spin,color=color);axes[1].set_ylabel('Spin magnitude [rps]')
        for mask,y,c,label in [(valid&tracked,1,'green','Tracked'),(valid&~tracked&visible,0,'red','Missing/rejected'),(valid&~visible,-1,'gray','Not visible')]:
            axes[2].plot(times[mask],np.full(mask.sum(),y),'|',color=c,markersize=9,label=label)
        axes[2].set_yticks([-1,0,1],['Not visible','Not tracked','Tracked']);axes[2].set_ylim(-1.5,1.5)
        axes[2].legend(loc='upper right',ncol=3,fontsize=8)
        axes[3].plot(times,residual,'.-',color=color,markersize=3,linewidth=.7)
        axes[3].set_ylabel('Center residual [px]');axes[3].set_xlabel('Video time [s]')
        for ax in axes:
            ax.set_xlim(*limits);ax.grid(alpha=.25)
        top=axes[0].secondary_xaxis('top',functions=(lambda t:np.interp(t,times,np.arange(len(times))),lambda f:np.interp(f,np.arange(len(times)),times)))
        top.set_xlabel('Source frame number')
        fig.suptitle(name+(' | IMAGE FIT REJECTED' if not accepted else ' | provisional extrinsics')+'; event bars use the image/audio estimate')
        event_lines(axes,fig)
        fig.savefig(output/(name.lower()+'-temporal.png'),dpi=150,bbox_inches='tight');plt.close(fig)
        fig,axes=plt.subplots(3,1,figsize=(12,7),sharex=True,constrained_layout=True)
        for j,axis in enumerate('xyz'):
            values=[s['position'][axis] if s and valid[i] else np.nan for i,s in enumerate(model['samples'])]
            axes[j].plot(times,values,color=color)
            axes[j].set_ylabel(f'{axis} [m]');axes[j].set_xlim(*limits);axes[j].grid(alpha=.25)
        axes[2].set_xlabel('Video time [s]');axes[2].axhline(0,color='gray',linewidth=.7)
        fig.suptitle(name+' table coordinates | curves stop at fitted/table support; exit/contact events may be predictions')
        event_lines(axes,fig)
        fig.savefig(output/(name.lower()+'-position.png'),dpi=150,bbox_inches='tight');plt.close(fig)


def audio_strip(image,values,info,previous,current,gain):
    h,w=image.shape[:2];top=h-100
    image[top:]=(image[top:]*.18).astype(np.uint8)
    peak=float(np.max(abs(values))) if len(values) else None
    rms=float(np.sqrt(np.mean(values*values))) if len(values) else None
    title=f'AUDIO since previous frame: {previous:.6f} to {current:.6f}s; {len(values)} samples'
    cv2.putText(image,title,(12,top+19),cv2.FONT_HERSHEY_SIMPLEX,.46,(230,230,230),1,cv2.LINE_AA)
    text=(f'peak {peak:.5f}  RMS {rms:.5f}' if peak is not None else 'No audio samples in this interval')+' | sync provisional'
    cv2.putText(image,text,(12,top+37),cv2.FONT_HERSHEY_SIMPLEX,.43,(190,190,255),1,cv2.LINE_AA)
    middle=top+68;cv2.line(image,(12,middle),(w-12,middle),(80,80,80),1)
    if len(values):
        # Extrema bins retain brief clicks even when an interval spans many samples.
        bins=np.array_split(values,min(w-24,len(values)))
        previous_point=None
        for j,b in enumerate(bins):
            x=12+round(j*(w-25)/max(1,len(bins)-1))
            low=middle-round(float(np.clip(b.min()/gain,-1,1))*23)
            high=middle-round(float(np.clip(b.max()/gain,-1,1))*23)
            cv2.line(image,(x,low),(x,high),(80,230,130),1)
            point=(x,round((low+high)/2))
            if previous_point is not None:cv2.line(image,previous_point,point,(80,230,130),1)
            previous_point=point
    return {'peak':peak,'rms':rms,**info}


def validate_review(source_timing,output):
    rendered=inspect_video(output/'review.mp4')
    before=np.array([v['pts_ns'] for v in source_timing['frames']],np.int64)
    after=np.array([v['pts_ns'] for v in rendered['frames']],np.int64)
    names=sorted(p.name for p in (output/'frames').glob('frame-*.jpg'))
    if len(after)!=len(before) or names!=[f'frame-{i:06d}.jpg' for i in range(len(before))]:
        raise ValueError('Review movie/numbered image count disagrees with source')
    error=int(np.max(abs((after-after[0])-(before-before[0]))))
    if error>12000:raise ValueError(f'Review timestamps changed by {error}ns')
    with (output/'frame-states.jsonl').open() as file:
        records=[json.loads(line) for line in file]
    if [r['frame'] for r in records]!=list(range(len(before))):raise ValueError('Incomplete frame-state records')
    report={'sourceFrames':len(before),'outputFrames':len(after),'numberedImages':len(names),
            'frameNamesContiguous':True,'maxPtsDifferenceNs':error}
    (output/'validation.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


def main():
    import av
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--fit-dir',default='physics-fit-over-table')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--plots-only',action='store_true',help='Update figures/events in an existing matching review without re-encoding video')
    parser.add_argument('--max-cores',type=int,default=12)
    args=parser.parse_args();root=args.dataset;fit=root/args.fit_dir
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:min(12,max(1,args.max_cores))]));cv2.setNumThreads(1)
    manifest=json.loads((root/'manifest.json').read_text())
    report=json.loads((fit/'physics-fit.json').read_text())
    config=json.loads(Path(report.get('configurationSource',root/'physics-config.json')).read_text())
    support=json.loads((fit/'support-selection.json').read_text())
    prefix=manifest['requestedCapture']['captureId'];video=root/(prefix+'.mp4')
    timing=inspect_video(video);stream_info=timing['stream']
    if stream_info['rotationDeg']!=0:raise ValueError('Rectified/unrotated dataset required; do not silently rotate camera coordinates')
    times=np.array([v['pts_ns'] for v in timing['frames']],np.int64);times=(times-times[0])/1e9
    if np.any(np.diff(times)<=0):raise ValueError('Strictly increasing video PTS required')
    width,height=stream_info['width'],stream_info['height']
    camera=config['camera'];scale=width/camera['referenceWidth']
    if abs(height/camera['referenceHeight']-scale)>1e-8:raise ValueError('Video/camera aspect mismatch')
    projector=Projector(camera,scale)
    parameters=report['directFit']['parameters'];table=config['calibration']['table']
    source=json.loads((root/(prefix+'.json')).read_text());batch=source['frameMetadata']
    exposure_index=batch['layout'].index('exposureTimeNs')
    applied_exposures=[r[exposure_index] for r in batch['frames'] if r[exposure_index] is not None and r[exposure_index]>0]
    exposure=float(np.median(applied_exposures))/1e9 if applied_exposures else config['capture']['exposureTimeSec']
    if applied_exposures and max(applied_exposures)-min(applied_exposures)>.01*np.median(applied_exposures):
        raise ValueError('Variable exposure requires frame-aligned metadata; do not draw invented exposure bounds')
    bridge=ModelBridge(ROOT)
    rolling_skew=float(report.get('calibrationRefit',{}).get('rollingShutterSeconds',0.))
    try:
        def simulate(shot,launch,robot_pose):
            query_times=times.copy()
            for iteration in range(3 if rolling_skew else 1):
                result=bridge.request({'type':'simulateRobotShot','calibration':config['calibration'],
                    'robotPose':robot_pose,'shot':shot,'launchTimeSec':launch,
                    'times':[u for t in query_times for u in [float(t),float(t-exposure/2),float(t+exposure/2)]],'maxBounces':3})
                if rolling_skew and iteration<2:
                    values=result['samples'][::3]
                    centers=[projector.project(s['position']) if s else None for s in values]
                    query_times=np.array([float(t)+rolling_skew*((v[1]+.5)/height-.5) if v else float(t) for t,v in zip(times,centers)])
            values=result['samples']
            return {**result,'samples':values[::3],'centerQueryTimes':query_times.tolist(),'exposureSamples':[values[i+1:i+3] for i in range(0,len(values),3)]}
        expected=simulate(config['command'],config['capture']['launchAudioTimeSec'],config.get('commandRobotPose',config['robotPose']))
        estimated=simulate(parameters,parameters['launchTimeSec'],config['robotPose'])
    finally:bridge.close()
    from types import SimpleNamespace
    observations=[SimpleNamespace(frame=i,time=t) for i,t in enumerate(times)]
    command_support,_=first_table_interval(observations,expected['samples'],table)
    expected_valid=np.zeros(len(times),bool);expected_valid[[p.frame for p in command_support]]=True
    used=support['usedFrames'];estimated_valid=(times>=times[min(used)]-1e-9)&(times<=times[max(used)]+1e-9)
    estimate_end=float(times[max(used)]);command_end=float(times[command_support[-1].frame]) if command_support else -1
    video_zero_ns=batch['frames'][0][batch['layout'].index('sensorTimestampNs')]
    audio_meta=json.loads((root/(prefix+'-audio.json')).read_text());clock=audio_clock(audio_meta)
    offset=(clock['sampleZeroHardwareTimeNs']-video_zero_ns)/1e9
    with wave.open(str(root/audio_meta['wavSourceName']),'rb') as wav:
        if wav.getsampwidth()!=2 or wav.getnchannels()!=1:raise ValueError('Expected mono signed16 PCM WAV')
        pcm=np.frombuffer(wav.readframes(wav.getnframes()),dtype='<i2').astype(np.float32)/32768
    rate=clock['hardwareRateHz'];gain=max(.002,float(np.quantile(abs(pcm),.9995)))
    geometry = []
    for kind, points in projector.table_polylines(table, image_size=(width, height)):
        color = TABLE if kind == 'table' else (0, 170, 255)
        run = []
        for point in [*points, None]:
            if point is not None:
                run.append(point[:2])
                continue
            if len(run) >= 2:
                pixels = np.rint(np.clip(run, -100000, 100000)).astype(np.int32)
                geometry.append((color, pixels))
            run = []
    observation_file=Path(report.get('trajectorySource',root/'background-analysis/trajectory.csv'))
    with observation_file.open() as stream:
        detections={int(v['frame']):v for v in csv.DictReader(stream)}
    observed={o.frame:o for o in load_observations(observation_file,1)}
    background_file=fit/'stable-background.jpg'
    background=cv2.imread(str(background_file)) if background_file.exists() else None
    work_width=background.shape[1] if background is not None else report.get('imageWorkWidth',width)
    observation_scale=work_width/width
    work_observed={o.frame:o for o in load_observations(observation_file,observation_scale)}
    for index,o in observed.items():
        o.center_sigma=work_observed[index].center_sigma/observation_scale
        o.diameter_sigma_log=work_observed[index].diameter_sigma_log
    models={'ROBOT':expected,'ESTIMATE':estimated};validity={'ROBOT':expected_valid,'ESTIMATE':estimated_valid}
    residuals={name:[measurement(s,observed.get(i),projector) if validity[name][i] else None for i,s in enumerate(model['samples'])] for name,model in models.items()}
    tracked=np.array([properly_tracked(r) for r in residuals['ESTIMATE']],bool)
    visible=[]
    for i in range(len(times)):
        s=estimated['samples'][i] if estimated_valid[i] else expected['samples'][i] if expected_valid[i] else None
        p=projector.project(s['position']) if s else None
        visible.append(p is not None and 0<=p[0]<width and 0<=p[1]<height)
    visible=np.array(visible,bool)
    accepted=report.get('quality',{}).get('imageConsistencyAccepted',True)
    event_report=review_events(times,estimated,observed,projector,table,width,height,
                               config['capture']['launchAudioTimeSec'],estimate_end,accepted)
    if args.plots_only:
        previous=json.loads((args.output/'manifest.json').read_text())
        if previous['sourceVideo']!=str(video.resolve()):raise ValueError('Existing review belongs to another source video')
    args.output.mkdir(parents=True,exist_ok=args.plots_only);frames_dir=args.output/'frames';frames_dir.mkdir(exist_ok=args.plots_only)
    metadata={'schema':'tracking-review/v1','sourceVideo':str(video.resolve()),'fit':str((fit/'physics-fit.json').resolve()),'fitQuality':report.get('quality'),
        'frameNumbering':'zero-based source decoded frame index; frame-000000.jpg',
        'audioAlignment':{'sampleZeroVideoSeconds':offset,'sampleRateHardwareHz':rate,'videoZeroSensorNs':video_zero_ns,
            'method':'first tagged sensor callback (encoder offset unverified)','verified':False},
        'estimatedInputs':['image observations','command priors']+(['audio bounce'] if config['capture'].get('bounceAudioTimeSec') is not None else []),
        'rotationUnits':'signed xyz revolutions per second in table coordinates',
        'exposureSeconds':exposure,'exposureSource':'applied Camera2 recording rows' if applied_exposures else 'configuration fallback',
        'exposureTimingConvention':'center-row exposure midpoint from provisional scan; absolute encoder offset remains provisional' if rolling_skew else 'fit timestamp is exposure midpoint; rolling shutter and absolute encoder offset remain provisional',
        'rollingShutterSeconds':rolling_skew,
        'trackingGate':'image-fit center residual <=3sigma AND absolute log-diameter residual <=3sigma; missing or unsupported fit is not tracked',
        'circleColors':{'green':'tracked/consistent with image fit','red':'missing/rejected/unsupported by image fit'},
        'impact':'next modeled table contact within supported interval; fractional frame index interpolated from source PTS',
        'calibrationValidated':report['reportedEstimate'].get('extrinsicsValidated',False),'sourceFrames':len(times)}
    metadata['commandTiming']={'launchTimeSeconds':config['capture']['launchAudioTimeSec'],
                               'source':config['capture'].get('launchTimeSource','capture configuration')}
    metadata['reviewEvents']=event_report
    (args.output/'manifest.json').write_text(json.dumps(metadata,indent=2)+'\n')
    (args.output/'events.json').write_text(json.dumps(event_report,indent=2)+'\n')
    temporal_plots(args.output,times,models,validity,residuals,tracked,visible,accepted,event_report)
    if args.plots_only:
        validate_review(timing,args.output);print('Updated position, temporal and event plots');return
    shape=(height,width,3)
    robot_path=trajectory_layer(shape,projector,expected['samples'],expected_valid,ROBOT)
    estimate_path=trajectory_layer(shape,projector,estimated['samples'],estimated_valid,ESTIMATE)
    raw_video=args.output/'review-video-only.mp4'
    with av.open(str(video)) as source_container,av.open(str(raw_video),'w') as output,(args.output/'frame-states.jsonl').open('w') as states:
        source_stream=source_container.streams.video[0]
        target=output.add_stream('libx264',rate=Fraction(240,1),options={'crf':'19','preset':'fast','bf':'0'})
        target.width=width;target.height=height;target.pix_fmt='yuv420p'
        target.time_base=source_stream.time_base;target.codec_context.time_base=source_stream.time_base
        target.codec_context.thread_count=4
        first_pts=None
        for i,frame in enumerate(source_container.decode(video=0)):
            if i>=len(times):raise ValueError('Decoded more frames than PTS records')
            if frame.pts is None:raise ValueError('Decoded frame lacks PTS')
            if first_pts is None:first_pts=frame.pts
            t=float(times[i]);image=frame.to_ndarray(format='bgr24')
            for color, pixels in geometry:
                cv2.polylines(image, [pixels], False, color, 1, cv2.LINE_AA)
            frame_states={};lines=[(f'Frame {i:06d} | t={t:.6f}s | TABLE green; detection yellow',(230,230,230))]
            for name,simulation,valid,color,path,end in [('ROBOT',expected,expected_valid,ROBOT,robot_path,command_end),('ESTIMATE',estimated,estimated_valid,ESTIMATE,estimate_path,estimate_end)]:
                state=simulation['samples'][i] if valid[i] else None
                impact=impact_countdown(t,i,simulation['bounces'],times,end) if state else None
                frame_states[name]={'state':state,'nextImpact':impact,'measurementResidual':residuals[name][i],
                                    'tracked':bool(tracked[i]),'supported':bool(valid[i]),
                                    'samplingTimeSeconds':simulation['centerQueryTimes'][i] if state else None,
                                    'exposureStartStop':simulation['exposureSamples'][i] if state else None}
                if state:
                    mask=np.any(path!=0,axis=2)
                    alpha=(path[mask].max(axis=1)/max(color))[:,None]
                    image[mask]=np.clip(image[mask]*(1-alpha)+path[mask],0,255).astype(np.uint8)
                    p=projector.project(state['position'])
                    exposure_ticks(image,projector,simulation['exposureSamples'][i],color)
                    if p:
                        cv2.circle(image,(round(p[0]),round(p[1])),max(2,round(p[2]/2)),(40,240,40) if tracked[i] else (40,40,255),1,cv2.LINE_AA)
                        cv2.putText(image,name[0],(round(p[0])+7,round(p[1])-7),cv2.FONT_HERSHEY_SIMPLEX,.35,color,1,cv2.LINE_AA)
                lines.extend((line,color) for line in state_lines(name,state,impact))
            if i in detections:
                d=detections[i];cv2.drawMarker(image,(round(float(d['x_px'])),round(float(d['y_px']))),DETECTED,cv2.MARKER_CROSS,11,1)
            input_label='images + audio + command priors' if config['capture'].get('bounceAudioTimeSec') is not None else 'images + command priors; audio not fused'
            lines.append((('ESTIMATE REJECTED: physical-fit residual/bound failure' if not accepted else 'ESTIMATE: '+input_label)+'. Rings green=consistent, red=unused/rejected',(170,170,255)))
            panel(image,lines)
            previous=float(times[i-1]) if i else t
            values,info=audio_interval(pcm,rate,offset,previous,t)
            audio=audio_strip(image,values,info,previous,t,gain)
            filename=f'frame-{i:06d}.jpg'
            if not cv2.imwrite(str(frames_dir/filename),image,[cv2.IMWRITE_JPEG_QUALITY,92]):raise IOError('Could not save '+filename)
            states.write(json.dumps({'frame':i,'timeSeconds':t,'image':'frames/'+filename,'trajectories':frame_states,'audio':audio})+'\n')
            encoded=av.VideoFrame.from_ndarray(image,format='bgr24');encoded.pts=frame.pts-first_pts;encoded.time_base=source_stream.time_base
            for packet in target.encode(encoded):output.mux(packet)
            if i%500==0:print(f'Rendered {i}/{len(times)}',flush=True)
        if i+1!=len(times):raise ValueError('Decode/PTS count mismatch')
        for packet in target.encode():output.mux(packet)
    # Give the review movie audible PCM too, with the same explicit provisional offset.
    trim=max(0,-offset);delay=max(0,offset)*1000
    duration=float(times[-1]+np.median(np.diff(times)))
    subprocess.run(['ffmpeg','-v','error','-y','-i',str(raw_video),'-i',str(root/audio_meta['wavSourceName']),
        '-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-af',
        f'atrim=start={trim:.9f},asetpts=PTS-STARTPTS,adelay={delay:.3f}:all=1,apad',
        '-t',f'{duration:.9f}','-movflags','+faststart',str(args.output/'review.mp4')],check=True)
    raw_video.unlink()
    validate_review(timing,args.output)
    print(json.dumps({'frames':len(times),'output':str(args.output),'audioOffsetSeconds':offset}))


if __name__=='__main__':main()
