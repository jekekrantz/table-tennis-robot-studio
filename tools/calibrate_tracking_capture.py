#!/usr/bin/env python3
"""Fit a restricted still-to-tracking intrinsic transfer and meter white paint."""
import argparse
import json
from pathlib import Path
import subprocess

import cv2
import numpy as np
from scipy.optimize import least_squares


def fit_transfer(source, target, train):
    """Independent axis scales/offsets only; holdout points never enter fitting."""
    source=np.asarray(source,float);target=np.asarray(target,float)
    initial,mask=cv2.estimateAffinePartial2D(source[train],target[train],method=cv2.RANSAC,ransacReprojThreshold=2,maxIters=3000)
    if initial is None:raise ValueError('Insufficient static correspondences')
    rotation=float(np.degrees(np.arctan2(initial[1,0],initial[0,0])))
    if abs(rotation)>.3:raise ValueError(f'Unexpected image rotation {rotation:.3f}deg; verify stationary camera/orientation')
    selected=np.flatnonzero(train)[mask.ravel().astype(bool)]
    if len(selected)<20:raise ValueError('Too few transfer training inliers')
    def project(p,points):return points*np.array([p[0],p[1]])+np.array([p[2],p[3]])
    p=least_squares(lambda p:(project(p,source[selected])-target[selected]).ravel(),
        [initial[0,0],initial[1,1],initial[0,2],initial[1,2]],loss='huber',f_scale=.75,
        bounds=([.6,.6,-1000,-1000],[1.6,1.6,1000,1000])).x
    error=np.linalg.norm(project(p,source)-target,axis=1)
    return np.array([[p[0],0,p[2]],[0,p[1],p[3]],[0,0,1]]),error,rotation


def decode_video(path):
    samples=[];times=[];size=None
    result=subprocess.run(['ffprobe','-v','error','-select_streams','v:0','-show_entries','frame=best_effort_timestamp_time,width,height','-of','json',str(path)],capture_output=True,text=True,check=True)
    frames=json.loads(result.stdout)['frames']
    for frame in frames:
        if 'best_effort_timestamp_time' not in frame:raise ValueError('Encoded frame has no PTS')
        times.append(float(frame['best_effort_timestamp_time']));size=[frame['width'],frame['height']]
    cap=cv2.VideoCapture(str(path));cap.set(cv2.CAP_PROP_ORIENTATION_AUTO,0);decoded=0
    try:
        while True:
            ok,frame=cap.read()
            if not ok:break
            if 30<=decoded<=600 and decoded%40==0:samples.append(frame)
            decoded+=1
    finally:cap.release()
    if decoded!=len(times):raise ValueError('Decoder/PTS frame counts disagree')
    if not samples:raise ValueError('Not enough decoded tracking frames')
    times=np.array(times);dt=np.diff(times)
    if np.any(dt<=0):raise ValueError('Non-increasing video PTS')
    return np.median(samples,axis=0).astype(np.uint8),{'decodedFrames':len(times),'size':size,
        'encodedFps':float((len(times)-1)/(times[-1]-times[0])),'maxFrameGapMs':float(dt.max()*1000)}


def matches(reference,target):
    sift=cv2.SIFT_create(nfeatures=8000)
    ka,da=sift.detectAndCompute(cv2.cvtColor(reference,cv2.COLOR_BGR2GRAY),None)
    kb,db=sift.detectAndCompute(cv2.cvtColor(target,cv2.COLOR_BGR2GRAY),None)
    if da is None or db is None:raise ValueError('No descriptors in reference or tracking image')
    pairs=cv2.BFMatcher().knnMatch(da,db,k=2)
    good=[a for pair in pairs if len(pair)==2 for a,b in [pair] if a.distance<.7*b.distance]
    if len(good)<50:raise ValueError('Insufficient descriptor matches for held-out validation')
    return np.array([ka[v.queryIdx].pt for v in good]),np.array([kb[v.trainIdx].pt for v in good])


def geometry(calibration,camera,side,width,height):
    payload={'pose':calibration['pose'],'camera':dict(camera,width=width,height=height),'side':side}
    program="const fs=require('fs'),C=require('./camera-extrinsic-calibration.js'),p=JSON.parse(fs.readFileSync(0,'utf8'));process.stdout.write(JSON.stringify(C.modelGeometry(p.pose,p.camera,{length:2.74,width:1.525,netHeight:.1525},p.side)));"
    result=subprocess.run(['node','-e',program],cwd=Path(__file__).resolve().parent.parent,input=json.dumps(payload),capture_output=True,text=True,check=True)
    return json.loads(result.stdout)


def stripe_mask(gray,band):
    """Find the bright stripe locally; tolerate a provisional pose's small offset."""
    height,width=gray.shape
    white=np.array([[p['x'],p['y']] for p in band['white']]);delta=white[1]-white[0]
    normal=np.array([-delta[1],delta[0]])/np.linalg.norm(delta)
    mask=np.zeros(gray.shape,np.uint8);offsets=[]
    def at(point):
        x,y=np.rint(point).astype(int)
        return float(gray[y,x]) if 0<=x<width and 0<=y<height else None
    for t in np.linspace(.02,.98,450):
        base=white[0]+t*delta;best=None
        for offset in range(-16,17):
            point=base+offset*normal
            values=[at(point+v*normal) for v in [-5,-1,0,1,5]]
            if any(v is None for v in values):continue
            score=np.mean(values[1:4])-(values[0]+values[4])/2
            if best is None or score>best[0]:best=(score,offset,point,values[2])
        if best is None or best[0]<8:continue
        _,offset,point,peak=best;offsets.append(offset)
        for dy in range(-1,2):
            for dx in range(-1,2):
                x,y=np.rint(point+[dx,dy]).astype(int)
                if 0<=x<width and 0<=y<height and gray[y,x]>=peak*.9:mask[y,x]=255
    return mask,{'searchRadiusPx':16,'supportedSamples':len(offsets),'medianNormalOffsetPx':float(np.median(offsets)) if offsets else None}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--calibration',type=Path,required=True)
    args=parser.parse_args();root=args.dataset
    manifest=json.loads((root/'manifest.json').read_text());settings=json.loads(args.calibration.read_text());calibration=settings['calibration']
    if any(abs(v)>1e-12 for v in calibration['cameraIntrinsics'].get('distortion',[])):
        raise ValueError('This transfer prototype requires rectified/zero-distortion inputs')
    capture=manifest['reference']['captures'][0]
    reference=cv2.imread(str(root/capture['sourceName']),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if reference is None:raise ValueError('Reference JPEG cannot be decoded')
    original_height,original_width=reference.shape[:2]
    reference=cv2.resize(reference,(1280,round(original_height*1280/original_width)),interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(root/'reference-preview.jpg'),reference)
    report={'schema':'tracking-mode-transfer/v1','referenceCalibration':str(args.calibration),'cases':[],
            'scope':'Restricted fixed-focus mode transfer; does not establish off-plane physical accuracy.'}
    for case in manifest['cases']:
        prefix=case['requested']['captureId'];raw=json.loads((root/(prefix+'.json')).read_text())
        target,timing=decode_video(root/(prefix+'.mp4'));height,width=target.shape[:2]
        applied=raw['recordingState']['appliedSettings'];focus=manifest['focusRequestedDiopters']
        if abs(applied['focusDistanceDiopters']-focus)>.01 or abs(capture['appliedSettings']['focusDistanceDiopters']-focus)>.01:
            raise ValueError('Applied still/high-speed focus does not match')
        if abs(applied['exposureTimeNs']/1000-case['requested']['exposureTimeUs'])>100:raise ValueError('Requested shutter not applied')
        source_points,target_points=matches(reference,target)
        tiles=np.floor(source_points/np.array([reference.shape[1]/4,reference.shape[0]/3])).astype(int)
        train=(tiles[:,0]+tiles[:,1])%3!=0
        matrix,errors,rotation=fit_transfer(source_points,target_points,train)
        consistent=errors<3;held=consistent&~train
        held_errors=errors[held]
        if len(held_errors)<15:raise ValueError('Insufficient held-out transfer matches')
        coverage=len(set(map(tuple,tiles[consistent])))
        base=calibration['cameraIntrinsics'];sx=reference.shape[1]/base['referenceWidth'];sy=reference.shape[0]/base['referenceHeight']
        k=np.array([[base['fx']*sx,0,(base['cx']+.5)*sx-.5],[0,base['fy']*sy,(base['cy']+.5)*sy-.5],[0,0,1.]])
        transferred=matrix@k
        camera={'fx':transferred[0,0],'fy':transferred[1,1],'cx':transferred[0,2],'cy':transferred[1,2],
                'referenceWidth':width,'referenceHeight':height,'distortion':base.get('distortion',[0]*5)}
        g=geometry(calibration,camera,settings['cameraSide'],width,height)
        band=g['innerEdges'][2 if settings['cameraSide']=='right' else 3]
        gray=cv2.cvtColor(target,cv2.COLOR_BGR2GRAY);mask,localization=stripe_mask(gray,band);values=gray[mask>0]
        metering={'pixels':len(values),'p10':float(np.percentile(values,10)) if len(values) else None,
            'median':float(np.median(values)) if len(values) else None,'clippedFraction':float(np.mean(values>=250)) if len(values) else None,'localization':localization}
        overlay=target.copy()
        for line in g['outer']+[v['edge'] for v in g['innerEdges']]+[g['centre'],g['middleSeam'],g['netTop']]:
            if all(line):cv2.line(overlay,tuple(np.int32([line[0]['x'],line[0]['y']])),tuple(np.int32([line[1]['x'],line[1]['y']])),(0,0,255),1,cv2.LINE_AA)
        overlay[mask>0]=(overlay[mask>0]*.5+np.array([0,128,0])).clip(0,255).astype(np.uint8)
        cv2.imwrite(str(root/(prefix+'-median.jpg')),target);cv2.imwrite(str(root/(prefix+'-overlay.jpg')),overlay)
        np.savez_compressed(root/(prefix+'-matches.npz'),source=source_points,target=target_points,train=train,errors=errors)
        metrics={'matched':len(errors),'consistent':int(consistent.sum()),'rejected':int((~consistent).sum()),'tiles':coverage,
            'heldOutCount':int(held.sum()),'heldOutMedianPx':float(np.median(held_errors)),'heldOutP95Px':float(np.percentile(held_errors,95)),
            'descriptorMatchP95Px':float(np.percentile(errors,95)),'rotationDeg':rotation}
        strict=coverage>=8 and consistent.sum()>=80 and metrics['heldOutMedianPx']<=.7 and metrics['heldOutP95Px']<=1.5
        supported=coverage>=8 and consistent.sum()>=80 and metrics['heldOutMedianPx']<=1.5 and metrics['heldOutP95Px']<=3
        row={'captureId':prefix,'requested':case['requested'],'applied':applied,'timing':timing,'transfer':matrix.tolist(),'camera':camera,
            'geometrySupported':bool(supported),'strictGeometryGatePassed':bool(strict),'prototypeOnly':True,'metrics':metrics,'whiteStripeMetering':metering}
        report['cases'].append(row)
        print(json.dumps({'captureId':prefix,'timing':timing,'geometrySupported':bool(supported),'metrics':metrics,'metering':metering}),flush=True)
    supported=[v for v in report['cases'] if v['geometrySupported']]
    geometry_source=max(supported,key=lambda v:(v['metrics']['tiles'],v['metrics']['consistent'])) if supported else None
    for case in report['cases']:
        if geometry_source and case['applied']['configurationSignature']==geometry_source['applied']['configurationSignature']:
            case['geometrySourceCaptureId']=geometry_source['captureId']
    choices=[v for v in report['cases'] if v.get('geometrySourceCaptureId') and v['whiteStripeMetering']['pixels']>=200 and v['whiteStripeMetering']['p10']>=60 and v['whiteStripeMetering']['clippedFraction']<.03]
    report['selectedCaptureId']=min(choices,key=lambda v:v['applied']['exposureTimeNs'])['captureId'] if choices else None
    if choices:
        selected=min(choices,key=lambda v:v['applied']['exposureTimeNs'])
        config={'camera':{**geometry_source['camera'],'pose':{**calibration['pose'],'cameraSide':settings['cameraSide'],'coordinateVersion':3}},
            'tracking':{'width':selected['camera']['referenceWidth'],'height':selected['camera']['referenceHeight'],'fps':240,
                'exposureTimeNs':selected['applied']['exposureTimeNs'],'iso':selected['applied']['iso'],'focusDistanceDiopters':selected['applied']['focusDistanceDiopters']},
            'geometrySourceCaptureId':geometry_source['captureId'],'exposureSourceCaptureId':selected['captureId'],'prototypeOnly':True}
        report['selectedConfiguration']=config
        (root/'tracking-configuration.json').write_text(json.dumps(config,indent=2)+'\n')
    (root/'transfer-report.json').write_text(json.dumps(report,indent=2)+'\n')


if __name__=='__main__':main()
