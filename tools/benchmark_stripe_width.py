#!/usr/bin/env python3
"""Width-only evaluation before pose/height/side-view filters; all annotated views."""
import argparse,json,hashlib
from pathlib import Path
import cv2,numpy as np
from table_calibration_annotation_server import AnnotationStore
from nearest_stripe_initialization import initialize,project,image_line


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();cv2.setNumThreads(1)
    root=Path('artifacts/table-camera-calibration-prototype/robust-autocalibration-20261114')
    images=Path('/tmp/table-calibration-images');store=AnnotationStore(images,root/'inputs')
    references=json.loads((root/'joint-ground-truth/selected_ground_truth_poses.json').read_text())
    names=sorted(set(references)&set(store.annotations['frames'])&set(store.image_names))
    camera=store.camera;scale=1280/camera.width;h=round(camera.height*scale)
    fx,fy,cx,cy=np.array(camera.params)[:4]*scale;k=np.array([[fx,0,cx],[0,fy,cy],[0,0,1.]])
    yy,xx=np.mgrid[:h,:1280];rays=np.column_stack(((xx.ravel()-cx)/fx,(yy.ravel()-cy)/fy,np.ones(xx.size)))
    source=np.asarray(camera.img_from_cam(rays,check_cheirality=False))
    mapx=source[:,0].reshape(h,1280).astype(np.float32);mapy=source[:,1].reshape(h,1280).astype(np.float32)
    args.output.mkdir(parents=True,exist_ok=False);rows=[]
    boundaries=[('x-',np.array([[-1.37,-.7625,0],[-1.37,.7625,0]]),np.array([.020,0,0])),
                ('x+',np.array([[1.37,-.7625,0],[1.37,.7625,0]]),np.array([-.020,0,0])),
                ('y-',np.array([[-1.37,-.7625,0],[1.37,-.7625,0]]),np.array([0,.020,0])),
                ('y+',np.array([[-1.37,.7625,0],[1.37,.7625,0]]),np.array([0,-.020,0]))]
    for name in names:
        ref=references[name];r=np.array(ref['table_to_camera_rotation']);t=np.array(ref['table_to_camera_translation_metres']);c=np.array(ref['camera_center_in_table_metres'])
        # Determine the closest finite perimeter segment, allowing ties at corners.
        distances=[]
        for label,ends,delta in boundaries:
            a,b=ends[:,:2];direction=b-a;u=np.clip((c[:2]-a)@direction/(direction@direction),0,1)
            distances.append(np.linalg.norm(c[:2]-(a+u*direction)))
        nearest=[b for b,d in zip(boundaries,distances) if d<=min(distances)+.01]
        image=cv2.remap(cv2.imread(str(images/name),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION),mapx,mapy,cv2.INTER_LINEAR)
        scans=initialize(image,k,np.array(ref['table_up_in_camera']),scan_only=True)
        matches=[]
        for label,ends,delta in nearest:
            outer,va=project(ends,r,t,k);inner,vb=project(ends+delta,r,t,k);center,vc=project(ends+delta/2,r,t,k)
            if not (va.all() and vb.all() and vc.all()):continue
            lo,li,lc=image_line(outer),image_line(inner),image_line(center)
            tangent=center[1]-center[0];length=np.linalg.norm(tangent);tangent/=length
            for scan in scans:
                p,q=np.array(scan['outer']),np.array(scan['inner']);mid=(p+q)/2
                direction=mid[-1]-mid[0];direction/=np.linalg.norm(direction)
                center_error=float(np.median(np.abs(np.column_stack((mid,np.ones(len(mid))))@lc)))
                u=(mid-center[0])@tangent
                on_span=(u>=-3)&(u<=length+3)
                # Association uses center position and direction, NEVER width error.
                if abs(direction@tangent)<np.cos(np.deg2rad(3)) or center_error>3 or on_span.mean()<.5:continue
                normal=(q-p);normal/=np.linalg.norm(normal,axis=1)[:,None]
                alpha=-(mid@lo[:2]+lo[2])/(normal@lo[:2]);beta=-(mid@li[:2]+li[2])/(normal@li[:2])
                expected=np.abs(beta-alpha);measured=np.linalg.norm(q-p,axis=1)
                valid=on_span&np.array(scan['support'])&np.isfinite(expected)&(expected>0)
                if valid.sum()<12:continue
                error=measured[valid]-expected[valid]
                matches.append({'perimeter':label,'photoRank':scan['photoRank'],'centerAssociationErrorPx':center_error,
                    'measuredMedianWidthPx':float(np.median(measured[valid])),'referenceMedianWidthPx':float(np.median(expected[valid])),
                    'medianSignedWidthErrorPx':float(np.median(error)),'medianAbsoluteWidthErrorPx':float(np.median(abs(error))),
                    'medianRelativeWidthError':float(np.median(abs(error)/expected[valid])),
                    'widthSigmaPx':float(np.sqrt(2)*.5),'samples':int(valid.sum()),'scan':scan})
        row={'image':name,'nearestPerimeters':[b[0] for b in nearest],'scanCandidates':len(scans),'matchingPairs':len(matches)}
        if matches:
            best=max(matches,key=lambda row:row['photoRank']);row['measurement']={key:value for key,value in best.items() if key!='scan'}
            overlay=image.copy()
            for key,color in [('outer',(0,0,255)),('inner',(255,255,0))]:
                p=np.array(best['scan'][key]);cv2.polylines(overlay,[np.int32(p)],False,color,2)
            cv2.imwrite(str(args.output/(Path(name).stem+'-scan.jpg')),overlay)
        rows.append(row)
    measured=[row['measurement'] for row in rows if 'measurement' in row]
    errors=np.array([m['medianSignedWidthErrorPx'] for m in measured]);sigma=np.sqrt(2)*.5
    report={'scope':'width scan only, before pose/height/side placement filters','annotatedImages':len(names),
        'matchedNearestStripes':len(measured),'processingWidth':1280,'units':'rectified processing pixels',
        'association':'reference-guided nearest-perimeter center/direction matching; strongest photometric pair selected without using width error; all unmatched images retained',
        'uncertainty':'independent shared edge-position Gaussian sigma .5px -> width sigma .707px; per-image checks, not 48 independent samples',
        'reference':'frozen camera calibration and annotation-constrained reference pose project the known 20mm stripe; reference/model error is included in observed discrepancy',
        'medianAbsoluteWidthErrorPx':float(np.median([m['medianAbsoluteWidthErrorPx'] for m in measured])) if measured else None,
        'medianRelativeWidthError':float(np.median([m['medianRelativeWidthError'] for m in measured])) if measured else None,
        'medianSignedBiasPx':float(np.median(errors)) if len(errors) else None,
        'p95AbsolutePerImageSignedErrorPx':float(np.percentile(abs(errors),95)) if len(errors) else None,
        'perImageCoverageCounts':{str(k)+'sigma':int(np.sum(abs(errors)<=k*sigma)) for k in (1,2,3)},
        'algorithmHash':hashlib.sha256(Path(__file__).with_name('nearest_stripe_initialization.py').read_bytes()).hexdigest(),'rows':rows}
    (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k!='rows'},indent=2))

if __name__=='__main__':main()
