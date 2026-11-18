#!/usr/bin/env python3
"""Held-out background prediction and frozen-trajectory blur verification.

No camera/trajectory/position/radius is optimized. Only two bounded sphere
radiance coefficients are learned on a separate subset of ball frames.
"""
import argparse,csv,json,math
from pathlib import Path
import av,cv2,numpy as np
from threadpoolctl import threadpool_limits
if __package__:
    from . import robust_background as background
    from . import ball_image_model as ball
    from .fit_physics_ball_trajectory import ModelBridge,Projector,first_table_interval
else:
    import robust_background as background
    import ball_image_model as ball
    from fit_physics_ball_trajectory import ModelBridge,Projector,first_table_interval

ROOT=Path(__file__).resolve().parent.parent


def statistics(values):
    values=np.asarray([v for v in values if v is not None],float)
    return {'n':len(values),'median':float(np.median(values)),'p95':float(np.percentile(values,95)),'mean':float(values.mean())} if len(values) else {'n':0}


def evaluate(record,radiance):
    image,bg,var=record['image'],record['background'],record['variance'];difference=image-bg
    center=record['center']-np.array(record['roi'][:2]);component=ball.foreground_component(image,bg,var,center)
    threshold=np.maximum(8,4*np.sqrt(var));metrics={}
    mask=np.zeros(image.shape,bool) if component is None else component[0]
    direction=record['projected'][-1][:2]-record['projected'][0][:2]
    if np.linalg.norm(direction)<1e-5:direction=np.array([1.,0.])
    observed_moments=ball.moments(component[1],direction) if component else None
    metrics['componentFound']=component is not None
    metrics['centerErrorPx']=float(np.linalg.norm(component[2]-center)) if component else None
    metrics['observedStreakPx']=observed_moments['equivalentStraightStreakPx'] if observed_moments else None
    metrics['predictedEndpointTravelPx']=float(np.linalg.norm(direction))
    predictions={mode:ball.expected(bg,*record[mode],radiance[mode]) for mode in ['blur','instant']}
    common=mask.copy()
    for expected in predictions.values():common|=abs(expected-bg)>threshold
    region=cv2.dilate(common.astype(np.uint8),np.ones((7,7),np.uint8))>0
    if not region.any():region=record['blur'][0]>.01
    for mode in ['blur','instant']:
        alpha,shade=record[mode];expected=ball.expected(bg,alpha,shade,radiance[mode]);predicted=expected-bg
        predicted_mask=abs(predicted)>threshold
        union=mask|predicted_mask
        metrics[mode+'IoU']=float((mask&predicted_mask).sum()/max(1,union.sum()))
        metrics[mode+'RmseY']=float(np.sqrt(np.mean((image[region]-expected[region])**2)))
        metrics[mode+'BackgroundRmseY']=float(np.sqrt(np.mean(difference[region]**2)))
        tolerance=cv2.dilate(predicted_mask.astype(np.uint8),np.ones((9,9),np.uint8))>0
        mass=abs(difference)*mask
        metrics[mode+'ComponentEnergyContained4px']=float(mass[tolerance].sum()/max(mass.sum(),1e-9))
        predicted_moments=ball.moments(abs(predicted),direction)
        metrics[mode+'RenderedStreakPx']=predicted_moments['equivalentStraightStreakPx'] if predicted_moments else None
    return metrics,component


def draw_example(output,record,model,radiance,full_image,label):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    t=record['time'];bg,var,valid=model.predict(t);signed=bg-full_image
    alpha,shade=record['blur'];roi=record['roi'];x0,y0,x1,y1=roi
    expected=ball.expected(record['background'],alpha,shade,radiance['blur'])
    metrics,component=evaluate(record,radiance)
    directory=output/f"frame-{record['index']:06d}";directory.mkdir(exist_ok=True)
    cv2.imwrite(str(directory/'observed.png'),full_image.astype(np.uint8))
    cv2.imwrite(str(directory/'predicted-background.png'),np.clip(bg,0,255).astype(np.uint8))
    np.savez_compressed(directory/'residual.npz',backgroundMinusImage=signed.astype(np.float32),variance=var,valid=valid,
                        expectedBallAlpha=alpha,roi=np.array(roi),imageTime=t)
    threshold=np.maximum(8,4*np.sqrt(var));foreground=np.where(abs(signed)>threshold,abs(signed),0)
    cv2.imwrite(str(directory/'thresholded-residual.png'),np.clip(foreground*3,0,255).astype(np.uint8))
    fig,axes=plt.subplots(2,3,figsize=(15,7),constrained_layout=True)
    axes[0,0].imshow(full_image,cmap='gray',vmin=0,vmax=235);axes[0,0].set_title('Measured image (decoded Y)')
    axes[0,1].imshow(bg,cmap='gray',vmin=0,vmax=235);axes[0,1].set_title('Predicted background (no ball frames trained)')
    axes[0,2].imshow(signed,cmap='coolwarm',vmin=-60,vmax=60);axes[0,2].set_title('Background - image; blue = brighter moving object')
    axes[1,0].imshow(record['image'],cmap='gray',vmin=0,vmax=235);axes[1,0].set_title('Measured ball region')
    axes[1,1].imshow(record['image']-record['background'],cmap='coolwarm',vmin=-80,vmax=80)
    axes[1,1].contour(alpha,levels=[.10],colors=['lime'],linewidths=.8)
    axes[1,1].set_title('Image - background; green = frozen blur footprint')
    axes[1,2].imshow(expected,cmap='gray',vmin=0,vmax=235);axes[1,2].set_title('Background + exposure-integrated40mm sphere')
    for ax in axes.flat:ax.axis('off')
    fig.suptitle(f"{label} | frame {record['index']} t={t:.6f}s | center error {metrics['centerErrorPx']:.2f}px, blur IoU {metrics['blurIoU']:.3f}" if component else f"{label} | frame {record['index']} | no residual component")
    fig.savefig(directory/'comparison.jpg',dpi=140);plt.close(fig)
    (directory/'metrics.json').write_text(json.dumps(metrics,indent=2)+'\n')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('dataset',type=Path);parser.add_argument('--fit-dir',default='physics-fit-audio');parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    root=args.dataset;output=args.output;output.mkdir(parents=True,exist_ok=False)
    manifest=json.loads((root/'manifest.json').read_text());fit=json.loads((root/args.fit_dir/'physics-fit.json').read_text())
    config=json.loads(Path(fit.get('configurationSource',root/'physics-config.json')).read_text())
    prefix=manifest['requestedCapture']['captureId'];video=root/(prefix+'.mp4')
    review=root/args.fit_dir/'review-final';records=[json.loads(v) for v in (review/'frame-states.jsonl').read_text().splitlines()]
    times=np.array([r['timeSeconds'] for r in records]);n=len(times);fps=(n-1)/(times[-1]-times[0])
    detections=list(csv.DictReader((root/'background-analysis/trajectory.csv').open()));first=min(int(v['frame']) for v in detections);last=max(int(v['frame']) for v in detections)
    gap=(max(0,first-round(.3*fps)),min(n,last+round(.3*fps)))
    empty=np.r_[np.arange(gap[0]),np.arange(gap[1],n)];rng=np.random.default_rng(20261117);partition=rng.permutation(empty)
    if len(empty)<192:raise ValueError('Too few protected no-ball frames for disjoint training/selection/test')
    train_ids=np.sort(partition[:128]);selection_ids=np.sort(partition[128:160]);test_ids=np.sort(partition[160:192])
    projector=Projector(config['camera'],1);parameters=fit['directFit']['parameters'];table=config['calibration']['table']
    bridge=ModelBridge(ROOT)
    try:
        simulated=bridge.request({'type':'simulateRobotShot','calibration':config['calibration'],'robotPose':config['robotPose'],
            'shot':parameters,'launchTimeSec':parameters['launchTimeSec'],'times':times.tolist(),'maxBounces':3})
        from types import SimpleNamespace
        interval,_=first_table_interval([SimpleNamespace(frame=i,time=t) for i,t in enumerate(times)],simulated['samples'],table)
        with av.open(str(video)) as c:
            stream=c.streams.video[0];width,height=stream.width,stream.height
        active=[]
        for item in interval:
            p=projector.project(simulated['samples'][item.frame]['position'])
            if p and -p[2]/2<p[0]<width+p[2]/2 and -p[2]/2<p[1]<height+p[2]/2:active.append(item.frame)
        side=json.loads((root/(prefix+'.json')).read_text());batch=side['frameMetadata'];j=batch['layout'].index('exposureTimeNs');exposures=[r[j] for r in batch['frames'] if r[j]]
        exposure=float(np.median(exposures))/1e9
        if np.ptp(exposures)>.01*np.median(exposures):raise ValueError('Variable exposure needs exact frame mapping')
        count=64;query=[float(times[i]+exposure*((k+.5)/count-.5)) for i in active for k in range(count)]
        exposed=bridge.request({'type':'simulateRobotShot','calibration':config['calibration'],'robotPose':config['robotPose'],
            'shot':parameters,'launchTimeSec':parameters['launchTimeSec'],'times':query,'maxBounces':3})
    finally:bridge.close()
    keep=set(train_ids)|set(selection_ids)|set(test_ids)|set(active);images={}
    if set(active)&(set(train_ids)|set(selection_ids)|set(test_ids)):
        raise ValueError('Predicted ball interval overlaps nominally empty frames')
    with av.open(str(video)) as container:
        first_pts=None
        for i,frame in enumerate(container.decode(video=0)):
            if first_pts is None:first_pts=frame.pts
            if abs(float((frame.pts-first_pts)*frame.time_base)-times[i])>2e-6:raise ValueError('Source PTS mismatch')
            if i in keep:
                plane=frame.planes[0];images[i]=np.frombuffer(plane,np.uint8).reshape(frame.height,plane.line_size)[:,:frame.width].copy()
        if i+1!=n:raise ValueError('Source frame count mismatch')
    train=np.stack([images[i] for i in train_ids]);selection=np.stack([images[i] for i in selection_ids]);test=np.stack([images[i] for i in test_ids])
    tiny=lambda values:np.stack([cv2.resize(v,(256,144),interpolation=cv2.INTER_AREA) for v in values])
    with threadpool_limits(limits=2):
        frequencies,selection_report=background.select_frequencies(tiny(train),times[train_ids],tiny(selection),times[selection_ids],fps)
        print('Selected background frequencies',frequencies,flush=True)
        model=background.fit(train,times[train_ids],frequencies);model.save(output/'background-model.npz')
    absolute=[];false_pixels=[]
    for image,i in zip(test,test_ids):
        mean,var,valid=model.predict(times[i]);error=abs(image.astype(float)-mean)[valid];absolute.append(error)
        false_pixels.append(int(np.count_nonzero(error>np.maximum(8,4*np.sqrt(var[valid])))))
    absolute=np.concatenate(absolute)
    protected=set(fit['supportSelection']['usedFrames']);ball_records=[]
    for index,i in enumerate(active):
        states=exposed['samples'][index*count:(index+1)*count]
        if any(s is None for s in states):continue
        projected=np.array([projector.project(s['position']) for s in states]);center=np.array(projector.project(simulated['samples'][i]['position'])[:2])
        extent=np.column_stack([projected[:,0]-projected[:,2]/2,projected[:,1]-projected[:,2]/2,projected[:,0]+projected[:,2]/2,projected[:,1]+projected[:,2]/2])
        roi=(max(0,math.floor(extent[:,0].min())-20),max(0,math.floor(extent[:,1].min())-20),min(width,math.ceil(extent[:,2].max())+20),min(height,math.ceil(extent[:,3].max())+20))
        if roi[2]<=roi[0] or roi[3]<=roi[1]:continue
        bg,var,valid=model.predict(times[i],roi)
        if valid.mean()<.95:continue
        blurred=ball.render(projected,roi);instant=ball.render([projector.project(simulated['samples'][i]['position'])],roi)
        complete=extent[:,0].min()>3 and extent[:,1].min()>3 and extent[:,2].max()<width-3 and extent[:,3].max()<height-3
        ball_records.append({'index':i,'time':float(times[i]),'image':images[i][roi[1]:roi[3],roi[0]:roi[2]].astype(float),
             'background':bg,'variance':var,'roi':roi,'center':center,'projected':projected,'blur':blurred,'instant':instant,
             'complete':bool(complete),'inFinalFit':i in protected})
    calibration=[r for j,r in enumerate(ball_records) if j%4==0 and r['complete'] and r['inFinalFit']]
    if len(calibration)<8:raise ValueError('Too few ball radiance calibration frames')
    calibration_ids={r['index'] for r in calibration}
    radiance={mode:ball.fit_radiance(calibration,mode) for mode in ['blur','instant']}
    metrics=[]
    for r in ball_records:
        values,component=evaluate(r,radiance)
        metrics.append({'frame':r['index'],'timeSeconds':r['time'],'complete':r['complete'],'inFinalFit':r['inFinalFit'],
                        'radianceTraining':r['index'] in calibration_ids,**values})
    held=[m for m in metrics if m['complete'] and not m['radianceTraining']]
    fitted=[m for m in held if m['inFinalFit']];extrapolated=[m for m in held if not m['inFinalFit']]
    def summarize(rows):
        return {'frames':len(rows),'componentFound':sum(m['componentFound'] for m in rows),
                **{key:statistics([m[key] for m in rows]) for key in ['centerErrorPx','blurIoU','instantIoU','blurRmseY','instantRmseY','blurBackgroundRmseY','blurComponentEnergyContained4px','predictedEndpointTravelPx','observedStreakPx','blurRenderedStreakPx']}}
    # Empty-frame controls use the same image footprint but a disjoint, no-ball time.
    reference=min([r for r in ball_records if r['complete']],key=lambda r:abs(r['time']-(simulated['bounces'][0]['t']-.08)))
    controls=[]
    for i in test_ids:
        r={**reference,'time':float(times[i])};roi=r['roi'];r['image']=images[i][roi[1]:roi[3],roi[0]:roi[2]].astype(float);r['background'],r['variance'],_=model.predict(times[i],roi)
        values,_=evaluate(r,radiance);controls.append(values)
    choices=[]
    candidates=[m for m in held if m['componentFound']]
    for selected in [min(candidates,key=lambda m:m['centerErrorPx']),max(candidates,key=lambda m:m['predictedEndpointTravelPx']),max(candidates,key=lambda m:m['centerErrorPx'])]:
        if selected['frame'] not in choices:choices.append(selected['frame'])
    for index in choices:
        r=next(v for v in ball_records if v['index']==index);draw_example(output,r,model,radiance,images[index],root.name)
    report={'schema':'background-ball-verification/v1','dataset':str(root),'sourceVideo':str(video),'frozenFit':str(root/args.fit_dir/'physics-fit.json'),
            'exposureMs':exposure*1000,'units':'decoded8-bit Y (same units for prediction and measurement)',
            'backgroundTrainingFrames':train_ids.tolist(),'frequencySelectionFrames':selection_ids.tolist(),'emptyTestFrames':test_ids.tolist(),
            'excludedMovingIntervalFrames':list(gap),'selectedFrequenciesHz':frequencies,'frequencySelection':selection_report,
            'emptyTestBackground':{'maeY':float(absolute.mean()),'p95AbsoluteY':float(np.percentile(absolute,95)),'medianThresholdPixelsPerFrame':float(np.median(false_pixels))},
            'radianceTrainingFrames':sorted(calibration_ids),'radiance':{k:v.tolist() for k,v in radiance.items()},
            'heldOutPhotometricCalibrationAll':summarize(held),'withinFinalTrajectoryFit':summarize(fitted),'outsideFinalTrajectoryFit':summarize(extrapolated),
            'emptyControls':{'frames':len(controls),'componentsFoundInBallSizedRoi':sum(v['componentFound'] for v in controls),'blurIoU':statistics([v['blurIoU'] for v in controls])},
            'examples':choices,'psfSigmaPx':.65,'exposureQuadratureSamples':count,
            'limitations':['Trajectory/pose were previously fitted using these videos: this is image consistency, not independent3D ground truth',
                           'No ball frame is used to fit background or select its frequencies; final empty test frames are held out',
                           'Only two bounded radiance coefficients are calibrated on a separate subset of ball frames; no pose/size/exposure refit',
                           'Time origin, camera/robot extrinsics and rolling-shutter row timing remain provisional; no new rolling-shutter result is claimed',
                           'Subtraction also retains noise, shadows, catch-net motion and any unmodeled background changes']}
    (output/'summary.json').write_text(json.dumps(report,indent=2)+'\n')
    with (output/'frame-metrics.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(metrics[0]));writer.writeheader();writer.writerows(metrics)
    print(json.dumps({'dataset':root.name,'emptyBackground':report['emptyTestBackground'],'fittedFrames':len(fitted),'centerErrorPx':report['withinFinalTrajectoryFit']['centerErrorPx'],'blurIoU':report['withinFinalTrajectoryFit']['blurIoU']}),flush=True)


if __name__=='__main__':main()
