"""Deterministic line-triplet RANSAC with latent metric marking assignments."""
import cv2
import numpy as np
from scipy.optimize import least_squares
try:
    from .nearest_stripe_initialization import image_line,project,sample
    from .generalized_hough_table import plane_basis,pose
    from .metric_table_calibration import Score,refine_edges
except ImportError:
    from nearest_stripe_initialization import image_line,project,sample
    from generalized_hough_table import plane_basis,pose
    from metric_table_calibration import Score,refine_edges


def model_lines():
    rows=[]
    # direction axis, cross-axis coordinate, height, half-length, physical group
    for axis,extent,along in [(0,.7625,1.37),(1,1.37,.7625)]:
        for sign in (-1,1):
            for inset in (0,.020):
                rows.append((axis,sign*(extent-inset),0.,along,f'edge-{axis}-{sign}'))
    for y in (-.0015,.0015):rows.append((0,y,0.,1.35,'center'))
    rows.append((1,0.,0.,.7425,'seam'))
    for z in (.135,.15):rows.append((1,0.,z,.7625,'net'))
    return rows


def observations(image,k,up):
    gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY).astype(np.float32)
    found=cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(gray.astype(np.uint8))[0]
    if found is None:return []
    result=[]
    for ends in found.reshape(-1,2,2):
        length=np.linalg.norm(ends[1]-ends[0])
        if length<35:continue
        line=image_line(ends);plane=k.T@line;plane/=np.linalg.norm(plane)
        direction=np.cross(up,plane)
        if np.linalg.norm(direction)<1e-6:continue
        direction/=np.linalg.norm(direction)
        middle=ends.mean(axis=0);normal=line[:2]
        contrast=abs(float(sample(gray,(middle+normal*2)[None])[0]-sample(gray,(middle-normal*2)[None])[0]))
        result.append({'ends':ends,'plane':plane,'direction':direction,'length':length,'weight':min(length,250)*min(1,contrast/20)})
    # Spatial coverage rather than only the longest book/window/net fragments.
    result.sort(key=lambda x:x['weight'],reverse=True)
    selected=[];tiles={}
    h,w=gray.shape
    for item in result:
        middle=item['ends'].mean(axis=0);tile=(int(middle[0]/w*4),int(middle[1]/h*3))
        if tiles.get(tile,0)>=12:continue
        selected.append(item);tiles[tile]=tiles.get(tile,0)+1
        if len(selected)>=100:break
    return selected


def consensus(parameters,basis,k,obs,shape,threshold=3.):
    r,t=pose(parameters,basis);models=model_lines();h,w=shape[:2]
    center=-r.T@t
    uv_center,front=project([[0,0,0]],r,t,k)
    if (not np.isfinite(parameters).all() or not .13<center[2]<1.2 or np.linalg.norm(center)>6
            or not front[0] or not (0<=uv_center[0,0]<w and 0<=uv_center[0,1]<h)):
        return -1.,[]
    endpoints=[];valid_models=[]
    for i,(axis,value,z,extent,group) in enumerate(models):
        p=np.zeros((2,3));p[:,axis]=[-extent,extent];p[:,1-axis]=value;p[:,2]=z
        uv,good=project(p,r,t,k)
        if not good.all() or not np.isfinite(uv).all():continue
        # Clip projected finite segments to image; don't reward offscreen length.
        ok,a,b=cv2.clipLine((0,0,w,h),tuple(np.int32(np.clip(uv[0],-100000,100000))),tuple(np.int32(np.clip(uv[1],-100000,100000))))
        if not ok or np.linalg.norm(np.array(b)-a)<12:continue
        endpoints.append(uv);valid_models.append(i)
    if not endpoints:return -1.,[]
    ends=np.array([o['ends'] for o in obs]);points=ends[:,None,0,:]+np.linspace(.15,.85,5)[None,:,None]*(ends[:,None,1,:]-ends[:,None,0,:])
    errors=[]
    for segment in endpoints:
        a,b=segment;d=b-a;u=np.clip(np.sum((points-a)*d,axis=2)/max(d@d,1e-9),0,1)
        errors.append(np.median(np.linalg.norm(points-a-u[:,:,None]*d,axis=2),axis=1))
    errors=np.array(errors);best=errors.argmin(axis=0);distance=errors[best,np.arange(len(obs))]
    support={};matches=[]
    for j in np.flatnonzero(distance<threshold):
        index=valid_models[best[j]];group=models[index][4]
        support[group]=support.get(group,0)+obs[j]['length']*max(0,1-(distance[j]/threshold)**2)
        matches.append((int(j),index,float(distance[j])))
    # Inner/outer paint edges and fragmented detections count once per stripe.
    score=sum(min(value/250,1.) for value in support.values())
    axes={models[index][0] for _,index,_ in matches if models[index][4]!='net'}
    if len(axes)<2:score*=.5
    visible_groups={models[i][4] for i in valid_models if models[i][4].startswith('edge')}
    score-=.25*len(visible_groups-set(support))
    return float(score),matches


def minimal_hypotheses(first,second,third,k,up,shape):
    d=first['direction'].copy()
    if d@second['direction']<0:d-=second['direction']
    else:d+=second['direction']
    d/=np.linalg.norm(d);basis=plane_basis(up);models=model_lines();out=[]
    for axis in (0,1):
        x=d if axis==0 else np.cross(d,up)
        if (basis.T@x)[0]<0:x=-x
        y=np.cross(up,x);r=np.column_stack((x,y,up))
        matrix=np.array([[o['plane']@x,o['plane']@y,-o['plane']@up] for o in (first,second,third)])
        if np.linalg.cond(matrix)>1e5:continue
        assignments=[];rhs=[]
        for i,a in enumerate(models):
            if a[0]!=axis:continue
            for j,b in enumerate(models):
                if b[0]!=axis or i==j:continue
                for m,c in enumerate(models):
                    if c[0]==axis:continue
                    assignment=(i,j,m)
                    values=[]
                    for observed,index in zip((first,second,third),assignment):
                        along,value,z,extent,group=models[index]
                        values.append(-(observed['plane']@r[:,1-along])*value-(observed['plane']@up)*z)
                    assignments.append(assignment);rhs.append(values)
        solution=np.linalg.solve(matrix,np.array(rhs).T).T
        tx,ty,height=solution.T
        valid=(height>.13)&(height<1.2)&(np.linalg.norm(solution,axis=1)<6)&((abs(tx)>1.37)|(abs(ty)>.7625))
        yaw=np.arctan2((basis.T@x)[1],(basis.T@x)[0])
        for index in np.flatnonzero(valid):
            p=np.r_[yaw,height[index],tx[index],ty[index]];rr,tt=pose(p,basis)
            center,front=project([[0,0,0]],rr,tt,k)
            if front[0] and 0<=center[0,0]<shape[1] and 0<=center[0,1]<shape[0]:
                out.append((p,assignments[index]))
    return out


def initialize(image,k,up,limit=12,trials=500,seed=42):
    cv2.setNumThreads(1);k=np.asarray(k,float);up=np.array(up,float,copy=True)
    if trials<1 or limit<1 or k.shape!=(3,3) or not np.isfinite(k).all() or not np.isfinite(up).all() or np.linalg.norm(up)<1e-9:
        raise ValueError('Positive trials/limit, finite 3x3 K and nonzero gravity are required')
    up/=np.linalg.norm(up)
    obs=observations(image,k,up);basis=plane_basis(up)
    if len(obs)<3:return {'candidates':[],'featureCount':len(obs),'accepted':False}
    # Draw compatible triples. Uncertainty in line assignment is enumerated,
    # never fixed from a reference pose. Fixed seed makes experiments repeatable.
    rng=np.random.default_rng(seed);directions=np.array([o['direction'] for o in obs]);pairs=[]
    for i in range(len(obs)):
        for j in range(i+1,len(obs)):
            if abs(directions[i]@directions[j])<np.cos(np.deg2rad(2.5)):continue
            orth=np.flatnonzero(np.abs(directions@directions[i])<np.sin(np.deg2rad(3)))
            if len(orth):pairs.append((i,j,orth))
    if not pairs:return {'candidates':[],'featureCount':len(obs),'accepted':False}
    weights=np.array([np.sqrt(obs[i]['weight']*obs[j]['weight']) for i,j,_ in pairs]);weights=np.maximum(weights,1e-3);weights/=weights.sum()
    seen=set();pool=[];generated=0
    for iteration in range(trials):
        i,j,orth=pairs[rng.choice(len(pairs),p=weights)]
        third=int(rng.choice(orth));hypotheses=minimal_hypotheses(obs[i],obs[j],obs[third],k,up,image.shape)
        for p,assignment in hypotheses:
            key=tuple(np.round(p/[.01,.01,.03,.03]).astype(int))
            if key in seen:continue
            seen.add(key);generated+=1
            score,matches=consensus(p,basis,k,obs,image.shape)
            if len(matches)>=4:pool.append((score,p,(i,j,third),assignment))
        if len(pool)>300:pool=sorted(pool,key=lambda x:x[0],reverse=True)[:100]
    pool.sort(key=lambda x:x[0],reverse=True);selected=[]
    for item in pool:
        if any(np.linalg.norm((item[1]-v[1])/[.04,.05,.10,.10])<1 for v in selected):continue
        selected.append(item)
        if len(selected)>=16:break
    scorer=Score(image,k,up);results=[]
    models=model_lines()
    for initial,p,triplet,assignment in selected:
        start=p.copy()
        # LO-RANSAC: refit to all current line inliers, then reassociate.
        for _ in range(3):
            score,matches=consensus(p,basis,k,obs,image.shape,threshold=4)
            if len(matches)<4:break
            def residual(q):
                r,t=pose(q,basis);res=[]
                for oi,mi,_ in matches:
                    axis,value,z,extent,group=models[mi]
                    points=np.zeros((2,3));points[:,axis]=[-extent,extent];points[:,1-axis]=value;points[:,2]=z
                    uv,front=project(points,r,t,k)
                    if not front.all():res.extend([100.,100.]);continue
                    line=image_line(uv);res.extend((np.column_stack((obs[oi]['ends'],np.ones(2)))@line).tolist())
                return res
            fit=least_squares(residual,p,loss='soft_l1',f_scale=1.5,max_nfev=35,x_scale=[.1,.1,.3,.3])
            if consensus(fit.x,basis,k,obs,image.shape)[0]>=consensus(p,basis,k,obs,image.shape)[0]:p=fit.x
        score,matches=consensus(p,basis,k,obs,image.shape)
        r,t=pose(p,basis)
        results.append({'score':score,'consensusScore':score,'appearanceScore':scorer.evaluate(p)+.5*scorer.net_score(p),
                        'rotation':r.tolist(),'translation':t.tolist(),'cameraCenterM':(-r.T@t).tolist(),
                        'parameters':p.tolist(),'initialParameters':start.tolist(),'sampledLines':list(triplet),
                        'sampledAssignments':list(assignment),'inliers':matches,
                        'supportedMarkings':sorted({models[index][4] for _,index,_ in matches})})
    results.sort(key=lambda c:(c['consensusScore'],c['appearanceScore']),reverse=True)
    return {'candidates':results[:limit],'featureCount':len(obs),'hypothesisCount':generated,'trials':trials,'seed':seed,
            'minimalSampleSize':3,'modelLines':[list(v) for v in models],
            'observedLines':[o['ends'].tolist() for o in obs],'accepted':False}


def direct_refine(image,k,up,result):
    """Refine multiple consensus hypotheses, preserving a rejected start."""
    up=np.array(up,float,copy=True);up/=np.linalg.norm(up);basis=plane_basis(up)
    obs=observations(image,k,up);scorer=Score(image,k,up)
    for candidate in result['candidates'][:3]:
        p=np.array(candidate['parameters']);q,stages=refine_edges(image,k,up,p)
        before=consensus(p,basis,k,obs,image.shape)[0];after,matches=consensus(q,basis,k,obs,image.shape)
        candidate['directStages']=stages;candidate['beforeDirectParameters']=p.tolist()
        candidate['directAccepted']=bool(after>=before-.15 and scorer.evaluate(q)>=scorer.evaluate(p)-.015)
        if candidate['directAccepted']:
            r,t=pose(q,basis)
            candidate.update(parameters=q.tolist(),rotation=r.tolist(),translation=t.tolist(),cameraCenterM=(-r.T@t).tolist(),
                             consensusScore=after,inliers=matches,
                             score=after,appearanceScore=scorer.evaluate(q)+.5*scorer.net_score(q))
    result['candidates'].sort(key=lambda c:(c['consensusScore'],c['appearanceScore']),reverse=True)
    return result


def main():
    import argparse,json,time
    from pathlib import Path
    from camera_geometry import metadata_model,gravity_prior
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sidecar',type=Path);parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--trials',type=int,default=500);parser.add_argument('--seed',type=int,default=42)
    args=parser.parse_args();cv2.setNumThreads(1)
    data=json.loads(args.sidecar.read_text());captures=data['operation']['captures']
    times=sorted({c['appliedExposureTimeNs'] for c in captures})
    capture=next(c for c in captures if c['appliedExposureTimeNs']==times[len(times)//2])
    model=metadata_model(data['camera'],capture['captureProfile'])
    motion=json.loads((args.sidecar.parent/data['motionFile']).read_text());prior=gravity_prior(data,motion)
    image=cv2.imread(str(args.sidecar.parent/capture['localFile']),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    k=np.array(model['K']);image=cv2.undistort(image,k,np.array(model['distortion'],float))
    scale=min(1,1280/image.shape[1]);image=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA);k[:2]*=scale
    up=np.array(prior['tableUpCamera']);start=time.monotonic()
    result=initialize(image,k,up,trials=args.trials,seed=args.seed)
    result=direct_refine(image,k,up,result)
    result.update(seconds=time.monotonic()-start,K=k.tolist(),gravityPrior=prior,sourceImage=capture['localFile'])
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'report.json').write_text(json.dumps(result,indent=2))
    basis=plane_basis(up)
    def render(parameters,path):
        rr,tt=pose(parameters,basis);pic=image.copy()
        for axis,value,z,extent,group in model_lines():
            points=np.zeros((2,3));points[:,axis]=[-extent,extent];points[:,1-axis]=value;points[:,2]=z
            uv,front=project(points,rr,tt,k)
            if front.all():cv2.line(pic,tuple(np.int32(np.clip(uv[0],-20000,20000))),tuple(np.int32(np.clip(uv[1],-20000,20000))),
                                   (255,200,0) if group=='net' else (0,0,255),1,cv2.LINE_AA)
        cv2.imwrite(str(path),pic)
    for i,candidate in enumerate(result['candidates'][:3]):
        render(candidate['parameters'],args.output/f'candidate-{i}.jpg')
    if result['candidates']:
        c=result['candidates'][0];render(c['initialParameters'],args.output/'sampled.jpg')
        for i,stage in enumerate(c.get('directStages',[])):
            directory=args.output/f'level-{i}';directory.mkdir()
            render(stage['initialParameters'],directory/'before.jpg');render(stage['parameters'],directory/'after.jpg')
            (directory/'metrics.json').write_text(json.dumps(stage,indent=2))
    print(json.dumps({key:result[key] for key in ('featureCount','hypothesisCount','trials','seed','seconds')}))


if __name__=='__main__':main()
