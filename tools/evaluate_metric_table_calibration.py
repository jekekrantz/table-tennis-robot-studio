"""Rerank frozen image-generated proposals and refine without reference poses."""
import argparse,json,time
from pathlib import Path
import cv2,numpy as np
from metric_table_calibration import Score,refine_edges
from generalized_hough_table import pose,model_edges
from benchmark_generalized_hough import boundary_residuals
from table_calibration_annotation_server import AnnotationStore


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('proposals',type=Path);parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--reciprocal-weight',type=float,default=0.,help='experimental; rejected at 0.35 on historical set')
    args=parser.parse_args();cv2.setNumThreads(1)
    root=Path('artifacts/table-camera-calibration-prototype/robust-autocalibration-20261114')
    store=AnnotationStore(Path('/tmp/table-calibration-images'),root/'inputs')
    refs=json.loads((root/'joint-ground-truth/selected_ground_truth_poses.json').read_text())
    camera=store.camera;scale=1280/camera.width;h=round(camera.height*scale)
    fx,fy,cx,cy=np.array(camera.params)[:4]*scale;k=np.array([[fx,0,cx],[0,fy,cy],[0,0,1.]])
    yy,xx=np.mgrid[:h,:1280];rays=np.column_stack(((xx.ravel()-cx)/fx,(yy.ravel()-cy)/fy,np.ones(xx.size)))
    uv=np.asarray(camera.img_from_cam(rays,check_cheirality=False));mx=uv[:,0].reshape(h,1280).astype('float32');my=uv[:,1].reshape(h,1280).astype('float32')
    args.output.mkdir(parents=True,exist_ok=False);rows=[]
    for row in json.loads(args.proposals.read_text())['rows']:
        start=time.monotonic();name=row['image'];up=np.array(refs[name]['table_up_in_camera'])
        image=cv2.remap(cv2.imread('/tmp/table-calibration-images/'+name,cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION),mx,my,cv2.INTER_LINEAR)
        scorer=Score(image,k,up,collect_observed=args.reciprocal_weight>0);candidates=[]
        for c in row['candidates']:
            p=np.array(c['parameters']);score=scorer.evaluate(p)+.4*scorer.net_score(p)-args.reciprocal_weight*scorer.unexplained_stripes(p)
            candidates.append((score,p))
        candidates.sort(key=lambda v:v[0],reverse=True);final=[]
        for score,p in candidates[:3]:
            q,stages=refine_edges(image,k,up,p)
            scoreq=scorer.evaluate(q)+.4*scorer.net_score(q)-args.reciprocal_weight*scorer.unexplained_stripes(q)
            if scoreq<score:q=p;scoreq=score
            final.append((scoreq,q,stages,p))
        final.sort(key=lambda v:v[0],reverse=True)
        score,p,stages,initial=final[0];r,t=pose(p,scorer.basis)
        predicted={'rotation':r.tolist(),'translation':t.tolist()}
        error=boundary_residuals(predicted,refs[name],k,image.shape)
        # References enter evaluation only, after final selection/refinement.
        entry={'image':name,'score':score,'medianPx':float(np.median(error)),'p95Px':float(np.percentile(error,95)),
               'baselineMedianPx':row['topErrorPx'],'baselineP95Px':row['candidates'][0]['referenceBoundaryP95ErrorPx'],
               'parameters':p.tolist(),'rotation':r.tolist(),'translation':t.tolist(),'stages':stages,
               'seconds':time.monotonic()-start,'accepted':False}
        rows.append(entry)
        directory=args.output/Path(name).stem;directory.mkdir()
        def render(parameters,path):
            rr,tt=pose(parameters,scorer.basis);pic=image.copy()
            for points,_ in model_edges():
                from nearest_stripe_initialization import project
                q,front=project(points,rr,tt,k)
                if front.all():cv2.polylines(pic,[np.int32(np.clip(q,-20000,20000))],False,(0,0,255),1,cv2.LINE_AA)
            cv2.imwrite(str(path),pic)
        render(initial,directory/'before.jpg');render(p,directory/'after.jpg')
        for i,s in enumerate(stages):
            sub=directory/f'level-{i}';sub.mkdir();render(s['initialParameters'],sub/'before.jpg');render(s['parameters'],sub/'after.jpg')
            (sub/'metrics.json').write_text(json.dumps(s,indent=2))
        print(json.dumps({key:entry[key] for key in ('image','medianPx','p95Px','seconds')}),flush=True)
    report={'protocol':'Frozen image-generated proposal pool; reference gravity is oracle substitute for IMU. References used for evaluation only. Net secondary 0.4 weight, center-in-image constraint, six-level gradient refinement. Not a fresh full initialization benchmark.',
            'reciprocalWeight':args.reciprocal_weight,'frames':len(rows),'topMedianWithin5Px':sum(r['medianPx']<5 for r in rows),'topP95Within5Px':sum(r['p95Px']<5 for r in rows),
            'medianOfMedianPx':float(np.median([r['medianPx'] for r in rows])),'rows':rows,'accepted':False}
    (args.output/'report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({k:v for k,v in report.items() if k!='rows'},indent=2))


if __name__=='__main__':main()
