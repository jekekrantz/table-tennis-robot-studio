"""Gravity-constrained metric line assignments followed by physical stripe alignment.

No annotated positions are inputs. Coordinates are centered on the tabletop.
"""
import cv2
import numpy as np
from scipy.optimize import minimize,least_squares
try:
    from .nearest_stripe_initialization import project, sample, image_line
    from .generalized_hough_table import plane_basis, pose
except ImportError:
    from nearest_stripe_initialization import project, sample, image_line
    from generalized_hough_table import plane_basis, pose


def markings(count=48):
    groups=[]
    for axis, extent, along in [(0,1.37,.7625),(1,.7625,1.37)]:
        for sign in (-1,1):
            p=np.zeros((count,3));p[:,axis]=sign*(extent-.01)
            p[:,1-axis]=np.linspace(-along+.035,along-.035,count)
            inward=np.zeros(3);inward[axis]=-sign
            groups.append((p,inward,.01,'perimeter'))
    p=np.column_stack((np.linspace(-1.33,1.33,count),np.zeros((count,2))))
    groups.append((p,np.array([0,1,0]),.0015,'center'))
    return groups


class Score:
    def __init__(self,image,k,up,collect_observed=False):
        self.gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY).astype(np.float32)
        self.k=k;self.basis=plane_basis(up);self.groups=markings()
        # Spatially smoothed evidence broadens the basin without a pose-specific
        # nearest-edge search that could give every sample a different offset.
        self.images=[cv2.GaussianBlur(self.gray,(0,0),s) if s else self.gray for s in (4,2,1,0)]
        self.observed=[]
        if collect_observed and image.shape[1]>=900:
            try:
                from .nearest_stripe_initialization import initialize as scan
            except ImportError:
                from nearest_stripe_initialization import initialize as scan
            for candidate in scan(image,k,up,scan_only=True,soft_color=True):
                points=(np.array(candidate['outer'])+np.array(candidate['inner']))/2
                midpoint=points.mean(axis=0)
                if any(np.linalg.norm(midpoint-p.mean(axis=0))<20 for p in self.observed):continue
                self.observed.append(points[::4])
                if len(self.observed)>=6:break

    def unexplained_stripes(self,parameters):
        if not self.observed:return 0.
        r,t=pose(parameters,self.basis);segments=[]
        for points,_,_,_ in self.groups:
            uv,valid=project(points[[0,-1]],r,t,self.k)
            if valid.all():segments.append(uv)
        net=np.array([[0,-.7625,.1425],[0,.7625,.1425]])
        uv,valid=project(net,r,t,self.k)
        if valid.all():segments.append(uv)
        if not segments:return 1.
        errors=[]
        for observed in self.observed:
            distance=[]
            for a,b in segments:
                d=b-a;u=np.clip((observed-a)@d/max(d@d,1e-6),0,1)
                distance.append(np.linalg.norm(observed-a-u[:,None]*d,axis=1))
            errors.append(np.median(np.min(distance,axis=0)))
        return float(np.mean(np.clip(np.sort(errors)[:max(2,len(errors)-2)]/15,0,1)))

    def net_score(self,parameters):
        r,t=pose(parameters,self.basis)
        points=np.column_stack((np.zeros(80),np.linspace(-.70,.70,80),np.full(80,.1425)))
        uv,valid=project(points,r,t,self.k)
        below,front=project(points-[0,0,.025],r,t,self.k);valid &=front
        h,w=self.gray.shape
        for q in (uv,below):valid &=(q[:,0]>3)&(q[:,0]<w-3)&(q[:,1]>3)&(q[:,1]<h-3)
        if valid.sum()<12:return 0.
        return float(np.mean(np.clip((sample(self.gray,uv[valid])-sample(self.gray,below[valid]))/45,-1,1)))

    def evaluate(self,parameters,level=3,detail=False):
        r,t=pose(parameters,self.basis);gray=self.images[level];h,w=gray.shape
        q,v=project([[0,0,0]],r,t,self.k)
        if not v[0] or not (0<=q[0,0]<w and 0<=q[0,1]<h):
            return (-3.,[]) if detail else -3.
        rows=[]
        for p,n,half,kind in self.groups:
            uv,front=project(p,r,t,self.k)
            flank,good=project(p+n*(half+.028 if kind=='perimeter' else .012),r,t,self.k)
            other,_=project(p-n*(half+.012),r,t,self.k)
            valid=front&good
            for q in (uv,flank,other):
                valid &= np.isfinite(q).all(axis=1)&(q[:,0]>3)&(q[:,0]<w-3)&(q[:,1]>3)&(q[:,1]<h-3)
            if valid.sum()<8:continue
            white=sample(gray,uv[valid]);dark=sample(gray,flank[valid])
            if kind=='center':dark=.5*(dark+sample(gray,other[valid]))
            # Robust bounded local contrast handles books/occlusions and warm WB.
            contrast=np.clip((white-dark)/45,-1,1)
            value=float(np.mean(np.sort(contrast)[int(len(contrast)*.15):]))
            rows.append({'kind':kind,'score':value,'support':float(np.mean(white-dark>10)), 'count':int(valid.sum())})
        perimeter=[v['score'] for v in rows if v['kind']=='perimeter']
        center=[v['score'] for v in rows if v['kind']=='center']
        weights=[v['count'] for v in rows if v['kind']=='perimeter']
        value=(np.average(perimeter,weights=weights) if perimeter else -1)*min(1,len(perimeter)/2)
        if center:value+=.35*center[0]
        c=-r.T@t
        if not .13<c[2]<1.2 or np.linalg.norm(c)>6 or abs(c[1])<.7625:value-=2
        # Center should be visible; weak constraint only, expressed in pixels.
        value-=.04*max(0,abs(q[0,0]/w-.5)-.45)
        return (float(value),rows) if detail else float(value)


def initialize(image,k,up,limit=12):
    k=np.asarray(k,float);up=np.asarray(up,float).copy();up/=np.linalg.norm(up)
    scorer=Score(image,k,up);basis=scorer.basis
    lines=cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(scorer.gray.astype(np.uint8))[0]
    if lines is None:return {'candidates':[],'accepted':False}
    lines=sorted(lines.reshape(-1,2,2),key=lambda x:np.linalg.norm(x[1]-x[0]),reverse=True)
    lines=[v for v in lines if np.linalg.norm(v[1]-v[0])>45][:65]
    planes=[]
    for ends in lines:
        a=k.T@image_line(ends);a/=np.linalg.norm(a)
        d=np.cross(up,a);d/=max(np.linalg.norm(d),1e-12)
        planes.append((a,d))
    seeds=[]
    # Two parallel observations retain metric scale until a perpendicular
    # observation resolves the remaining along-edge translation.
    assignments=[(-.7425,.7425),(-.7625,.7625),(-.7425,0),(0,.7425),(-.7625,-.7425)]
    for i,(a,d) in enumerate(planes):
        x=d if (basis.T@d)[0]>=0 else -d
        y=np.cross(up,x);r=np.column_stack((x,y,up))
        yaw=np.arctan2((basis.T@x)[1],(basis.T@x)[0])
        for b,e in planes[i+1:]:
            if abs(d@e)<np.cos(np.deg2rad(2)):continue
            matrix=np.array([[a@y,-a@up],[b@y,-b@up]])
            if abs(np.linalg.det(matrix))<1e-5:continue
            for first,second in assignments:
                for ya,yb in [(first,second),(second,first)]:
                    ty,height=np.linalg.solve(matrix,[-ya*(a@y),-yb*(b@y)])
                    if not .13<height<1.2 or not .78<abs(ty)<6:continue
                    for c,f in planes:
                        if abs(x@f)>.035 or abs(c@x)<1e-4:continue
                        for mx,mz in [(0,0),(-1.35,0),(1.35,0),(0,.1475)]:
                            tx=-(c@(r@np.array([mx,ty,mz-height])))/(c@x)
                            if abs(tx)>3 or np.linalg.norm([tx,ty,height])>6:continue
                            p=np.array([yaw,height,tx,ty])
                            seeds.append(p)
    # The 20mm stripe pair is an independent scale hypothesis. Preserve it
    # alongside long-baseline line assignments, rather than force one source.
    try:
        from .nearest_stripe_initialization import initialize as stripe_initialize
    except ImportError:
        from nearest_stripe_initialization import initialize as stripe_initialize
    for candidate in stripe_initialize(image,k,up,limit=48,soft_color=True):
        rr=np.asarray(candidate['rotation']);tt=np.asarray(candidate['translation'])
        center=-rr.T@tt
        yaw=np.arctan2((basis.T@rr[:,0])[1],(basis.T@rr[:,0])[0])
        if .131<center[2]<1.199:seeds.append(np.array([yaw,center[2],-center[0],-center[1]]))
    if not seeds:return {'candidates':[],'featureCount':len(lines),'accepted':False}
    seeds=np.unique(np.round(seeds,4),axis=0)
    # Keep surface-based proposal generation. Early net ranking was tested and
    # reduced correct-basin retention in the hardest views; use it only later.
    ranked=sorted(((max(scorer.evaluate(p,0),scorer.evaluate(p,3)),p) for p in seeds),key=lambda x:x[0],reverse=True)
    selected=[]
    for score,p in ranked:
        if any(np.linalg.norm((p-v)/[.06,.07,.15,.15])<1 for v in selected):continue
        selected.append(p)
        if len(selected)>=16:break
    results=[]
    for start in selected:
        p=start.copy();stages=[]
        for level in range(4):
            bounds=list(zip(p-[.06,.15,.25,.25],p+[.06,.15,.25,.25]))
            bounds[1]=(max(.131,bounds[1][0]),min(1.199,bounds[1][1]))
            fit=minimize(lambda q:-scorer.evaluate(q,level),p,method='Powell',bounds=bounds,
                         options={'maxiter':14,'xtol':.0002,'ftol':.0002})
            before=scorer.evaluate(p,level)
            if scorer.evaluate(fit.x,level)>before:p=fit.x
            stages.append({'sigmaPx':[4,2,1,0][level],'before':before,'after':scorer.evaluate(p,level),'parameters':p.tolist()})
        r,t=pose(p,basis);surface,details=scorer.evaluate(p,3,True)
        net=scorer.net_score(p);unexplained=scorer.unexplained_stripes(p)
        value=surface+.4*net
        results.append({'score':value,'rotation':r.tolist(),'translation':t.tolist(),
                        'surfaceScore':surface,'netScore':net,'unexplainedStripePenalty':unexplained,
                        'cameraCenterM':(-r.T@t).tolist(),'stages':stages,'support':details,
                        'initialParameters':start.tolist(),'parameters':p.tolist()})
    results.sort(key=lambda x:x['score'],reverse=True)
    return {'candidates':results[:limit],'seedCount':len(seeds),'featureCount':len(lines),'accepted':False}


def refine_edges(image,k,up,parameters):
    """Six real image pyramid levels; robust signed boundary correspondences."""
    basis=plane_basis(up);p=np.array(parameters,float);stages=[]
    for width in (160,240,360,540,900,1280):
        scale=min(1,width/image.shape[1]);im=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
        kk=k.copy();kk[:2]*=scale
        gray=cv2.GaussianBlur(cv2.cvtColor(im,cv2.COLOR_BGR2GRAY).astype(np.float32),(0,0),.6)
        gx=cv2.Sobel(gray,cv2.CV_32F,1,0,scale=1/8);gy=cv2.Sobel(gray,cv2.CV_32F,0,1,scale=1/8)
        r,t=pose(p,basis);world=[];targets=[];normals=[]
        for points,n,half,kind in markings(64):
            for delta,polarity in [(-half,1),(half,-1)]:
                q=points+n*delta;uv,valid=project(q,r,t,kk);inside,front=project(q+n*.015,r,t,kk)
                normal=inside-uv;normal/=np.maximum(np.linalg.norm(normal,axis=1)[:,None],1e-6)
                offsets=np.linspace(-4,4,33)
                response=[]
                for offset in offsets:
                    at=uv+normal*offset
                    response.append(polarity*(sample(gx,at)*normal[:,0]+sample(gy,at)*normal[:,1])-.3*abs(offset))
                response=np.array(response);best=response.argmax(axis=0);amplitude=response[best,np.arange(len(q))]
                valid &= front&(uv[:,0]>7)&(uv[:,0]<im.shape[1]-7)&(uv[:,1]>7)&(uv[:,1]<im.shape[0]-7)&(amplitude>4)
                for j in np.flatnonzero(valid):
                    world.append(q[j]);normals.append(normal[j]);targets.append(uv[j]+normal[j]*offsets[best[j]])
        before=p.copy()
        pixel_cost_before=None;pixel_cost_after=None
        if len(world)>=20:
            world=np.array(world);targets=np.array(targets);normals=np.array(normals)
            def residual(q):
                rr,tt=pose(q,basis);uv,_=project(world,rr,tt,kk)
                return np.sum((uv-targets)*normals,axis=1)
            fit=least_squares(residual,p,loss='soft_l1',f_scale=.7,max_nfev=40,x_scale=[.1,.1,.3,.3])
            pixel_cost_before=float(np.mean(2*.7**2*(np.sqrt(1+(residual(p)/.7)**2)-1)))
            scorer=Score(im,kk,up)
            # Preserve evidence if an occluder's gradient attracts the ICP step.
            if scorer.evaluate(fit.x,3)>=scorer.evaluate(p,3)-.015:p=fit.x
            pixel_cost_after=float(np.mean(2*.7**2*(np.sqrt(1+(residual(p)/.7)**2)-1)))
        stages.append({'width':im.shape[1],'height':im.shape[0],'samples':len(world),
                       'pixelCostBefore':pixel_cost_before,'pixelCostAfter':pixel_cost_after,
                       'initialParameters':before.tolist(),'parameters':p.tolist()})
    return p,stages


def main():
    import argparse,json,time
    from pathlib import Path
    from camera_geometry import metadata_model,gravity_prior
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sidecar',type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args();cv2.setNumThreads(1)
    data=json.loads(args.sidecar.read_text());captures=data['operation']['captures']
    exposures=sorted({c['appliedExposureTimeNs'] for c in captures})
    capture=next(c for c in captures if c['appliedExposureTimeNs']==exposures[len(exposures)//2])
    model=metadata_model(data['camera'],capture['captureProfile'])
    motion=json.loads((args.sidecar.parent/data['motionFile']).read_text())
    prior=gravity_prior(data,motion)
    image=cv2.imread(str(args.sidecar.parent/capture['localFile']),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    k=np.array(model['K']);image=cv2.undistort(image,k,np.array(model['distortion'],float))
    scale=min(1,1280/image.shape[1]);image=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA);k[:2]*=scale
    started=time.monotonic();result=initialize(image,k,np.array(prior['tableUpCamera']))
    scorer=Score(image,k,np.array(prior['tableUpCamera']))
    for candidate in result['candidates'][:3]:
        q,stages=refine_edges(image,k,np.array(prior['tableUpCamera']),candidate['parameters'])
        value=scorer.evaluate(q)+.4*scorer.net_score(q)
        candidate['gradientStages']=stages
        if value>=candidate['score']:
            rr,tt=pose(q,scorer.basis)
            candidate.update(score=value,parameters=q.tolist(),rotation=rr.tolist(),translation=tt.tolist(),cameraCenterM=(-rr.T@tt).tolist())
    result['candidates'].sort(key=lambda c:c['score'],reverse=True)
    result.update(seconds=time.monotonic()-started,sourceImage=capture['localFile'],K=k.tolist(),gravityPrior=prior,
                  note='Experimental proposals, not certified. Current-view pose must not be reused after phone movement.')
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'report.json').write_text(json.dumps(result,indent=2))
    def render(parameters,path):
        r,t=pose(parameters,plane_basis(np.array(prior['tableUpCamera'])));pic=image.copy()
        for points,normal,half,kind in markings(100):
            for delta in (-half,half):
                uv,front=project(points+normal*delta,r,t,k)
                if front.all():cv2.polylines(pic,[np.int32(np.clip(uv,-20000,20000))],False,(0,0,255),1,cv2.LINE_AA)
        net=np.column_stack((np.zeros(80),np.linspace(-.7625,.7625,80),np.full(80,.15)))
        uv,front=project(net,r,t,k)
        if front.all():cv2.polylines(pic,[np.int32(np.clip(uv,-20000,20000))],False,(255,220,0),1,cv2.LINE_AA)
        cv2.imwrite(str(path),pic)
    for index,candidate in enumerate(result['candidates'][:3]):
        render(candidate['parameters'],args.output/f'candidate-{index}.jpg')
    if result['candidates']:
        c=result['candidates'][0];render(c['initialParameters'],args.output/'sampled.jpg')
        previous=c['initialParameters']
        for index,stage in enumerate(c['stages']):
            directory=args.output/f'smoothing-{index}';directory.mkdir()
            render(previous,directory/'before.jpg');render(stage['parameters'],directory/'after.jpg')
            (directory/'metrics.json').write_text(json.dumps(stage,indent=2));previous=stage['parameters']
        for index,stage in enumerate(c.get('gradientStages',[])):
            directory=args.output/f'level-{index}';directory.mkdir()
            render(stage['initialParameters'],directory/'before.jpg');render(stage['parameters'],directory/'after.jpg')
            (directory/'metrics.json').write_text(json.dumps(stage,indent=2))
    print(json.dumps({'candidates':len(result['candidates']),'seconds':result['seconds'],'best':result['candidates'][0] if result['candidates'] else None}))


if __name__=='__main__':main()
