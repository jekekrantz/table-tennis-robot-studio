#!/usr/bin/env python3
"""Frozen annotated-set test of the nearest-stripe initializer; no tuning/refinement."""
import argparse
import hashlib
import json
import time
from pathlib import Path
import cv2
import numpy as np
from table_calibration_annotation_server import AnnotationStore,closest_polyline_residual
from nearest_stripe_initialization import initialize,project,image_line


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--images',type=Path,default=Path('/tmp/table-calibration-images'))
    parser.add_argument('--inputs',type=Path,default=Path('artifacts/table-camera-calibration-prototype/robust-autocalibration-20261114/inputs'))
    parser.add_argument('--references',type=Path,default=Path('artifacts/table-camera-calibration-prototype/robust-autocalibration-20261114/joint-ground-truth/selected_ground_truth_poses.json'))
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--width',type=int,default=1280)
    args=parser.parse_args();cv2.setNumThreads(1);started=time.monotonic()
    store=AnnotationStore(args.images,args.inputs)
    references=json.loads(args.references.read_text())
    names=sorted(set(references)&set(store.annotations['frames'])&set(store.image_names))
    args.output.mkdir(parents=True,exist_ok=False)
    camera=store.camera
    scale=args.width/camera.width
    height=round(camera.height*scale)
    fx,fy,cx,cy=np.asarray(camera.params)[:4]*scale
    k=np.array([[fx,0,cx],[0,fy,cy],[0,0,1.]])
    # Inverse map: each rectified output ray is projected into the original
    # calibrated thin-prism fisheye, preserving the owning dataset model.
    yy,xx=np.mgrid[:height,:args.width]
    normalized=np.column_stack(((xx.ravel()-cx)/fx,(yy.ravel()-cy)/fy,np.ones(xx.size)))
    uv=np.asarray(camera.img_from_cam(normalized,check_cheirality=False))
    map_x=uv[:,0].reshape(height,args.width).astype(np.float32)
    map_y=uv[:,1].reshape(height,args.width).astype(np.float32)
    rows=[]
    def metrics(candidate,reference):
        r=np.array(reference['table_to_camera_rotation']);t=np.array(reference['table_to_camera_translation_metres'])
        center=np.array(reference['camera_center_in_table_metres']);side=np.sign(center[1])
        distances=[]
        for key,y in [('outer',side*.7625),('inner',side*(.7625-.020))]:
            world=np.column_stack((np.linspace(-1.37,1.37,400),np.full(400,y),np.zeros(400)))
            camera_points=world@r.T+t
            camera_points=camera_points[camera_points[:,2]>.02]
            if len(camera_points)<2:continue
            expected=np.asarray(camera.img_from_cam(camera_points,check_cheirality=False))
            rectified=np.array(candidate[key])
            rays=np.column_stack(((rectified[:,0]-cx)/fx,(rectified[:,1]-cy)/fy,np.ones(2)))
            original=np.asarray(camera.img_from_cam(rays,check_cheirality=False))
            distances.extend(float(np.linalg.norm(closest_polyline_residual(point,expected))) for point in original)
        return {'heightAbsErrorM':abs(candidate['heightM']-center[2]),
                'sideDistanceAbsErrorM':abs(candidate['distanceFromNearSideM']-(abs(center[1])-.7625)),
                'nearBoundaryMedianErrorSourcePx':float(np.median(distances)) if distances else None,
                'estimatedHeightM':candidate['heightM'],'estimatedSideDistanceM':candidate['distanceFromNearSideM']}
    for index,name in enumerate(names):
        reference=references[name];center=np.array(reference['camera_center_in_table_metres'])
        row={'image':name,'referenceHeightM':float(center[2]),'referenceSideDistanceM':float(abs(center[1])-.7625)}
        if not .13<=center[2]<=1.20 or abs(center[1])<=.7625:
            row.update(status='outside-prototype-placement-bounds',candidateCount=0);rows.append(row);continue
        image=cv2.imread(str(args.images/name),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
        image=cv2.remap(image,map_x,map_y,cv2.INTER_LINEAR)
        # No reference translation/yaw/annotations are supplied to initialize.
        up=np.array(reference['table_up_in_camera'])
        proposals=initialize(image,k,up,limit=12)
        row.update(status='hypotheses' if proposals else 'no-stripe',candidateCount=len(proposals))
        if proposals:
            evaluated=[metrics(proposal,reference) for proposal in proposals]
            row['topRanked']=evaluated[0]
            row['bestRetainedBoundary']=min(evaluated,key=lambda m:m['nearBoundaryMedianErrorSourcePx'] if m['nearBoundaryMedianErrorSourcePx'] is not None else float('inf'))
            row['bestRetainedScale']=min(evaluated,key=lambda m:m['heightAbsErrorM']+m['sideDistanceAbsErrorM'])
            row['candidates']=proposals
        overlay=image.copy()
        for y,color in [(np.sign(center[1])*.7625,(0,240,0)),(np.sign(center[1])*(.7625-.02),(0,190,0))]:
            uv,valid=project([[-1.37,y,0],[1.37,y,0]],np.array(reference['table_to_camera_rotation']),np.array(reference['table_to_camera_translation_metres']),k)
            if valid.all():cv2.line(overlay,tuple(np.int32(uv[0])),tuple(np.int32(uv[1])),color,2)
        if proposals:
            for key,color in [('outer',(0,0,255)),('inner',(255,255,0))]:
                a,b=np.int32(proposals[0][key]);cv2.line(overlay,tuple(a),tuple(b),color,2)
        cv2.putText(overlay,name+(' | no stripe' if not proposals else ' | top-ranked anchor'),(10,25),0,.6,(0,0,255),1,cv2.LINE_AA)
        cv2.imwrite(str(args.output/(Path(name).stem+'-overlay.jpg')),overlay)
        rows.append(row)
        print(json.dumps({'completed':index+1,'total':len(names),'image':name,'candidates':len(proposals),'top':row.get('topRanked')}),flush=True)
    eligible=[row for row in rows if row['status']!='outside-prototype-placement-bounds']
    found=[row for row in eligible if row['candidateCount']]
    def summary(key):
        result={}
        for metric in ['heightAbsErrorM','sideDistanceAbsErrorM','nearBoundaryMedianErrorSourcePx']:
            values=[row[key][metric] for row in found if row[key][metric] is not None]
            result[metric]={'median':float(np.median(values)),'p95':float(np.percentile(values,95)),'maximum':float(max(values))} if values else None
        return result
    report={'schema':'table-tennis-robot-studio/nearest-stripe-annotated-benchmark/v1',
            'protocol':{'inputs':'rectified original single images; frozen dataset thin-prism camera calibration; oracle reference gravity',
                        'withheld':'reference translation, yaw, line annotations and selected-pose labels are not inputs to initializer',
                        'net':'no reference or detected net supplied; initializer searches orthogonal image lines itself',
                        'scope':'initializer only; no refinement; best-retained values are oracle diagnostics, not algorithm selection',
                        'edgeSigmaPx':.5,'processingWidth':args.width,'boundaryMetric':'map detected rectified endpoints back through calibrated fisheye; distance to finite reference-projected near-side boundary polylines in original source pixels',
                        'referenceLimitation':'annotation-constrained image/SfM reference poses, not surveyed physical ground truth'},
            'annotatedFrames':len(names),'eligibleFrames':len(eligible),'foundFrames':len(found),
            'topRanked':summary('topRanked'),'bestRetainedBoundary':summary('bestRetainedBoundary'),
            'topBoundaryWithin10SourcePx':sum(row['topRanked']['nearBoundaryMedianErrorSourcePx'] is not None and row['topRanked']['nearBoundaryMedianErrorSourcePx']<=10 for row in found),
            'anyRetainedBoundaryWithin10SourcePx':sum(row['bestRetainedBoundary']['nearBoundaryMedianErrorSourcePx'] is not None and row['bestRetainedBoundary']['nearBoundaryMedianErrorSourcePx']<=10 for row in found),
            'elapsedSeconds':time.monotonic()-started,'rows':rows,
            'hashes':{'references':hashlib.sha256(args.references.read_bytes()).hexdigest(),'algorithm':hashlib.sha256(Path(__file__).with_name('nearest_stripe_initialization.py').read_bytes()).hexdigest()}}
    (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({key:value for key,value in report.items() if key not in ('rows','protocol')},indent=2))


if __name__=='__main__':main()
