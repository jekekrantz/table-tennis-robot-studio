#!/usr/bin/env python3
"""Gravity-guided near-stripe initialization on rectified, static camera images.

No HDR or masking: known 20mm paint supplies scale; other markings verify it.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import cv2
import numpy as np

WIDTH=1.525
LENGTH=2.74


def image_line(endpoints):
    line=np.cross(np.r_[endpoints[0],1.],np.r_[endpoints[1],1.])
    return line/max(np.linalg.norm(line[:2]),1e-12)


def stripe_pose(outer,inner,k,up,stripe_width=.020):
    """Recover yaw, height and side distance; translation along stripe is free."""
    n=np.asarray(up,float);n/=np.linalg.norm(n)
    a=k.T@image_line(outer);a/=np.linalg.norm(a)
    b=k.T@image_line(inner);b/=np.linalg.norm(b)
    if a@b<0:b=-b
    axis=np.cross(n,a+b)
    if np.linalg.norm(axis)<1e-8:return None
    axis/=np.linalg.norm(axis)
    for sign in (-1,1):
        x=sign*axis;y=np.cross(n,x)
        matrix=np.stack((a,b))
        rhs=np.array([WIDTH/2*(a@y),(WIDTH/2-stripe_width)*(b@y)])
        t=np.linalg.lstsq(matrix,rhs,rcond=None)[0]
        r=np.column_stack((x,y,n));center=-r.T@t
        if center[2]>0 and center[1]<-WIDTH/2:
            return r,t
    return None


def project(points,r,t,k):
    camera=np.asarray(points)@r.T+t
    homogeneous=camera@k.T
    return homogeneous[:,:2]/homogeneous[:,2,None],camera[:,2]>0


def sample(image,points):
    return cv2.remap(image,points[:,0].astype(np.float32).reshape(-1,1),points[:,1].astype(np.float32).reshape(-1,1),cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT,borderValue=0).ravel()


def marking_geometry(kind):
    if kind=='net':
        y=np.linspace(-WIDTH*.44,WIDTH*.44,64)
        return np.column_stack((np.zeros(len(y)),y,np.full(len(y),.1425))),np.tile([0,0,.0075],(len(y),1))
    x=np.linspace(-LENGTH*.48,LENGTH*.48,96)
    y=WIDTH/2-.01 if kind=='far' else 0
    return np.column_stack((x,np.full(len(x),y),np.zeros(len(x)))),np.tile([0,.010 if kind=='far' else .0015,0],(len(x),1))


def propagated_marking_sigma(outer,inner,k,up,along,net_plane,kind,edge_sigma_px):
    """First-order covariance from two independent Gaussian edge offsets.

    Each line has a shared normal-position error; orientation, gravity and K
    are held fixed inputs. This is a declared prototype localization model.
    """
    points,_=marking_geometry(kind)
    normal=inner.mean(axis=0)-outer.mean(axis=0);normal/=np.linalg.norm(normal)
    def predict(offsets):
        recovered=stripe_pose(outer+offsets[0]*normal,inner+offsets[1]*normal,k,up)
        if recovered is None:return None
        r,t=recovered
        value=along
        if net_plane is not None:
            denominator=net_plane@r[:,0]
            if abs(denominator)<1e-8:return None
            value=(-.150*(net_plane@up)-net_plane@t)/denominator
        return project(points,r,t+value*r[:,0],k)
    nominal=predict(np.zeros(2))
    if nominal is None:return np.full(len(points),np.inf)
    uv,valid=nominal
    tangent=uv[-1]-uv[0];cross=np.array([-tangent[1],tangent[0]])/max(np.linalg.norm(tangent),1e-8)
    derivatives=[]
    for axis in range(2):
        step=np.zeros(2);step[axis]=.05
        plus,minus=predict(step),predict(-step)
        if plus is None or minus is None:return np.full(len(points),np.inf)
        derivatives.append(((plus[0]-minus[0])/.1)@cross)
        valid &= plus[1]&minus[1]
    sigma=edge_sigma_px*np.sqrt(np.sum(np.array(derivatives)**2,axis=0))
    sigma[~valid]=np.inf
    return sigma


def stripe_metric_uncertainty(outer,inner,k,up,edge_sigma_px):
    normal=inner.mean(axis=0)-outer.mean(axis=0);normal/=np.linalg.norm(normal)
    def metric(offsets):
        pose=stripe_pose(outer+offsets[0]*normal,inner+offsets[1]*normal,k,up)
        if pose is None:return None
        r,t=pose;center=-r.T@t
        return np.array([center[2],-center[1]-WIDTH/2])
    columns=[]
    for axis in range(2):
        step=np.zeros(2);step[axis]=.05
        a,b=metric(step),metric(-step)
        if a is None or b is None:return None
        columns.append((a-b)/.1)
    jacobian=np.column_stack(columns)
    covariance=jacobian@jacobian.T*edge_sigma_px**2
    return {'heightSigmaM':float(np.sqrt(covariance[0,0])),
            'distanceSigmaM':float(np.sqrt(covariance[1,1])),
            'heightDistanceCovarianceM2':covariance.tolist()}


def marking_score(gray,k,r,t,kind,sigma_px):
    center,delta=marking_geometry(kind)
    white,valid=project(center,r,t,k)
    a,va=project(center+delta*2.5,r,t,k);b,vb=project(center-delta*2.5,r,t,k)
    h,w=gray.shape
    valid &= va&vb&np.isfinite(sigma_px)
    for p in (white,a,b):valid &= (p[:,0]>=2)&(p[:,0]<w-2)&(p[:,1]>=2)&(p[:,1]<h-2)
    if valid.sum()<12:return {'score':0.,'support':0.,'samples':int(valid.sum()),'offsetPx':0.}
    # Stripe width gives an approximate scale, not exact subpixel placement.
    # Search a narrow strip around each prediction with ONE common offset for
    # the whole marking; never choose an independent offset for every pixel.
    tangent=white[-1]-white[0];normal=np.array([-tangent[1],tangent[0]])/max(np.linalg.norm(tangent),1e-8)
    candidates=[]
    finite=sigma_px[valid & np.isfinite(sigma_px)]
    if not len(finite):return {'score':0.,'support':0.,'samples':0,'reason':'projection-uncertain'}
    corridor=3*float(np.max(finite))
    if corridor>.25*w:return {'score':0.,'support':0.,'samples':0,'reason':'corridor-too-wide','corridorHalfWidthPx':corridor}
    # The extra half-pixel is a raster sampling margin, not a confidence claim.
    corridor+=.5
    for offset in np.linspace(-corridor,corridor,max(5,min(201,int(2*corridor)+1))):
        shift=normal*offset
        mask=valid.copy()
        for p in (white+shift,a+shift,b+shift):mask &= (p[:,0]>=2)&(p[:,0]<w-2)&(p[:,1]>=2)&(p[:,1]<h-2)
        if mask.sum()<12:continue
        response=sample(gray,white+shift)-.5*(sample(gray,a+shift)+sample(gray,b+shift))
        values=response[mask]
        candidates.append({'score':float(np.median(np.clip(values/40,0,1))),
                           'support':float(np.mean(values>8)),'samples':int(mask.sum()),'offsetPx':float(offset),'corridorHalfWidthPx':corridor,'confidenceSigma':3})
    return max(candidates,key=lambda row:row['score'],default={'score':0.,'support':0.,'samples':0,'offsetPx':0.})


def initialize(image,k,up,net_line=None,limit=12,diagnostics=None,edge_sigma_px=.5,scan_only=False,soft_color=False):
    """Return ranked hypotheses, not an accepted camera calibration."""
    gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY).astype(np.float32)
    detected=cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(gray.astype(np.uint8))[0]
    if detected is None:return []
    h,w=gray.shape;k=np.asarray(k,float);n=np.asarray(up,float);n/=np.linalg.norm(n)
    lines=sorted(detected.reshape(-1,4),key=lambda l:np.linalg.norm(l[2:]-l[:2]),reverse=True)
    lines=[line.reshape(2,2) for line in lines if np.linalg.norm(line[2:]-line[:2])>=.10*w][:100]
    gx=cv2.Sobel(gray,cv2.CV_32F,1,0,scale=1/8);gy=cv2.Sobel(gray,cv2.CV_32F,0,1,scale=1/8)
    # Estimate the aimed-at tabletop appearance from the central/upper field.
    # This is hue independent and uses color likelihood, not an eroded edge mask.
    lab=cv2.cvtColor(image,cv2.COLOR_BGR2LAB).astype(np.float32)
    roi=lab[int(.30*h):int(.55*h),int(.25*w):int(.75*w)].reshape(-1,3)
    table_color=np.median(roi,axis=0)
    table_sigma=np.maximum(1.4826*np.median(np.abs(roi-table_color),axis=0),[6,3,3])
    proposals=[]
    scans=[]
    counts=diagnostics if diagnostics is not None else {}
    counts['tableColorLab']=table_color.tolist();counts['tableColorSigma']=table_sigma.tolist()
    counts.update({'parallelPairs':0,'overlappingPairs':0,'resolvedPairs':0,'photometricPairs':0,'metricPairs':0,'heightRejected':[]})
    for i,first in enumerate(lines):
        tangent=first[1]-first[0];tangent/=np.linalg.norm(tangent)
        for second in lines[i+1:]:
            direction=second[1]-second[0];direction/=np.linalg.norm(direction)
            if abs(tangent@direction)<np.cos(np.deg2rad(3)):continue
            counts['parallelPairs']+=1
            a=np.sort(first@tangent);b=np.sort(second@tangent)
            low,high=max(a[0],b[0]),min(a[1],b[1])
            if high-low<.10*w:continue
            counts['overlappingPairs']+=1
            normal=np.array([-tangent[1],tangent[0]])
            midpoint=np.vstack((first,second)).mean(axis=0)
            up_pixel=(k@n)[:2]-midpoint*(k@n)[2]
            if normal@up_pixel<0:normal=-normal
            def crossings(ends):
                line=image_line(ends);base=np.linspace(low,high,48)[:,None]*tangent
                denominator=line[:2]@normal
                return base+((-line[2]-base@line[:2])/denominator)[:,None]*normal
            p,q=crossings(first),crossings(second)
            if np.mean((q-p)@normal)<0:p,q=q,p
            widths=np.linalg.norm(q-p,axis=1)
            if not (.7<=np.median(widths)<=32):continue
            counts['resolvedPairs']+=1
            center=(p+q)/2
            inward=q+.75*(q-p)
            inward_lab=np.column_stack([sample(lab[:,:,channel],inward) for channel in range(3)])
            table_support=np.mean(np.all(np.abs(inward_lab-table_color)<=3*table_sigma,axis=1))
            if table_support<.6 and not soft_color:continue
            colors=np.column_stack([sample(image[:,:,channel].astype(np.float32),center) for channel in range(3)])
            chroma=(colors.max(axis=1)-colors.min(axis=1))/np.maximum(colors.max(axis=1),1)
            if np.median(chroma)>.30 and not soft_color:continue
            white=sample(gray,center)
            dark=.5*(sample(gray,p-.75*(q-p))+sample(gray,q+.75*(q-p)))
            polarity_a=sample(gx,p)*normal[0]+sample(gy,p)*normal[1]
            polarity_b=sample(gx,q)*normal[0]+sample(gy,q)*normal[1]
            support=(white-dark>8)&(polarity_a>0)&(polarity_b<0)
            if support.mean()<.5:continue
            counts['photometricPairs']+=1
            if scan_only:
                scans.append({'outer':p.tolist(),'inner':q.tolist(),'support':support.tolist(),'widthsPx':widths.tolist(),
                              'photoRank':float(np.median(white-dark)*support.mean()*(high-low))})
                continue
            pose=stripe_pose(p[[0,-1]],q[[0,-1]],k,n)
            if pose is None:continue
            counts['metricPairs']+=1
            r,t0=pose;camera=-r.T@t0
            if not (.13<=camera[2]<=1.2) or np.linalg.norm(camera)>6:
                if len(counts['heightRejected'])<40:counts['heightRejected'].append(camera.tolist())
                continue
            along_values=[(value,None) for value in (-1.2,-.6,0,.6,1.2)]
            constrained=False
            # Search for an orthogonal line AFTER the near stripe establishes
            # the camera-frame table axes. Net fragments suffice: use their
            # line plane, never assume that fragment endpoints span the net.
            net_candidates=[]
            observations=list(lines)
            if net_line is not None:observations.append(np.asarray(net_line))
            for observed in observations:
                plane=k.T@image_line(observed);plane/=np.linalg.norm(plane)
                denominator=plane@r[:,0]
                if abs(plane@r[:,1])>np.sin(np.deg2rad(3)) or abs(denominator)<1e-3:continue
                along=(-.150*(plane@n)-plane@t0)/denominator
                if np.linalg.norm(t0+along*r[:,0])>6:continue
                v=observed[1]-observed[0];length=np.linalg.norm(v)
                if length<1:continue
                norm=np.array([-v[1],v[0]])/length
                pts=observed[0]+np.linspace(.05,.95,32)[:,None]*v
                contrast=max(float(np.median(sample(gray,pts+offset*norm)-.5*(sample(gray,pts+5*norm)+sample(gray,pts-5*norm)))) for offset in (-2,0,2))
                if contrast<8:continue
                mid=observed.mean(axis=0)/[w,h]
                centered=max(0,1-2*abs(mid[0]-.5))
                net_candidates.append((length*contrast*centered,along,plane))
            if net_candidates:
                net_candidates.sort(key=lambda item:item[0],reverse=True)
                along_values=[(value,plane) for _,value,plane in net_candidates[:3]]
                constrained=True
            for along,net_plane in along_values:
                t=t0+along*r[:,0];camera=-r.T@t
                if np.linalg.norm(camera)>6:continue
                sigmas={kind:propagated_marking_sigma(p[[0,-1]],q[[0,-1]],k,n,along,net_plane,kind,edge_sigma_px) for kind in ('far','center','net')}
                checks={kind:marking_score(gray,k,r,t,kind,sigmas[kind]) for kind in ('far','center','net')}
                confirmation=max(checks['far']['score'],checks['center']['score'])
                # Projected gravity orders search from the near/lower side.
                down=-up_pixel/max(np.linalg.norm(up_pixel),1e-9)
                nearness=float(np.clip(.5+(midpoint-[w/2,h/2])@down/np.hypot(w,h),0,1))
                photo=float(np.median(white-dark))
                rank=.20*min(photo/80,1)+.10*nearness+.50*confirmation+.20*checks['net']['score']
                proposals.append({'rank':rank,'rotation':r.tolist(),'translation':t.tolist(),
                    'cameraCenter':camera.tolist(),'heightM':float(camera[2]),'distanceFromNearSideM':float(-camera[1]-WIDTH/2),
                    'tableColorSupport':float(table_support),'stripeChromaFraction':float(np.median(chroma)),'metricUncertainty':stripe_metric_uncertainty(p[[0,-1]],q[[0,-1]],k,n,edge_sigma_px),'scaleStatus':'weak' if np.sqrt(2)*edge_sigma_px/np.median(widths)>.25 else 'resolved','edgeSigmaPx':edge_sigma_px,'widthSigmaPx':float(np.sqrt(2)*edge_sigma_px),'relativeWidthSigma':float(np.sqrt(2)*edge_sigma_px/np.median(widths)),'widthPx':float(np.median(widths)),'stripeSupport':float(support.mean()),'nearness':nearness,
                    'outer':p[[0,-1]].tolist(),'inner':q[[0,-1]].tolist(),'checks':checks,
                    'alongStripeConstrained':constrained,'additionalMarkingSupport':confirmation>.1})
    if scan_only:return sorted(scans,key=lambda row:row['photoRank'],reverse=True)
    proposals.sort(key=lambda p:p['rank'],reverse=True)
    distinct=[]
    for proposal in proposals:
        if any(np.linalg.norm(np.array(proposal['cameraCenter'])-p['cameraCenter'])<.05 for p in distinct):continue
        distinct.append(proposal)
        if len(distinct)>=limit:break
    return distinct


def main():
    from camera_geometry import metadata_model,gravity_prior
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sidecar',type=Path);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--width',type=int,default=1280)
    parser.add_argument('--edge-sigma',type=float,default=.5,help='assumed independent normal-position sigma for each edge, in processing pixels')
    args=parser.parse_args();cv2.setNumThreads(1)
    if not np.isfinite(args.edge_sigma) or args.edge_sigma<=0 or args.width<256:
        parser.error('positive finite --edge-sigma and --width >=256 required')
    data=json.loads(args.sidecar.read_text());captures=data['operation']['captures']
    exposures=sorted({c['appliedExposureTimeNs'] for c in captures});capture=next(c for c in captures if c['appliedExposureTimeNs']==exposures[len(exposures)//2])
    model=metadata_model(data['camera'],capture['captureProfile'])
    motion=json.loads((args.sidecar.parent/data['motionFile']).read_text());prior=gravity_prior(data,motion)
    image=cv2.imread(str(args.sidecar.parent/capture['localFile']),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    k=np.array(model['K']);image=cv2.undistort(image,k,np.array(model['distortion'],float))
    scale=min(1,args.width/image.shape[1]);image=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA);k[:2]*=scale
    # Reuse the existing net-line detector only as an optional along-stripe cue.
    import pycolmap
    from pyramid_direct_autocalibration_experiment import observed_net_line
    from table_camera_calibration_prototype import load_feature_map
    camera=pycolmap.Camera(model='OPENCV',width=model['width'],height=model['height'],params=[*np.array(model['K'])[[0,1],[0,1]],model['K'][0][2],model['K'][1][2],*model['distortion']])
    fmap=load_feature_map(args.sidecar.parent/capture['localFile'],image.shape[1])
    observed=observed_net_line(fmap,np.array(prior['tableUpCamera']),camera)
    net=observed*[image.shape[1],image.shape[0]] if observed is not None else None
    diagnostics={}
    proposals=initialize(image,k,prior['tableUpCamera'],net,diagnostics=diagnostics,edge_sigma_px=args.edge_sigma)
    args.output.mkdir(parents=True,exist_ok=False)
    overlay=image.copy()
    if proposals:
        best=proposals[0]
        for key,color in [('outer',(0,0,255)),('inner',(255,255,0))]:
            a,b=np.int32(best[key]);cv2.line(overlay,tuple(a),tuple(b),color,2)
        r=np.array(best['rotation']);t=np.array(best['translation'])
        for y in (-WIDTH/2,0,WIDTH/2):
            uv,valid=project([[-LENGTH/2,y,0],[LENGTH/2,y,0]],r,t,k)
            if valid.all():cv2.line(overlay,tuple(np.int32(uv[0])),tuple(np.int32(uv[1])),(0,220,0),1)
    cv2.imwrite(str(args.output/'hypothesis.png'),overlay)
    report={'status':'hypotheses' if proposals else 'insufficient-stripe-support','accepted':False,
            'diagnostics':diagnostics,'sourceImage':capture['localFile'],'K':k.tolist(),'gravityPrior':prior,'candidates':proposals,
            'uncertaintyModel':{'edgeSigmaPx':args.edge_sigma,'edgeOffsets':'independent Gaussian; constant normal offset along each fitted edge','propagation':'finite-difference Jacobian; first-order local approximation','corridor':'3 sigma maximum over projected samples plus 0.5px raster margin','limitations':'K, gravity, edge angle, paint width and line assignment uncertainty are not included; sigma is assumed, not sensor-calibrated'},
            'note':'Saved static single JPEG; no HDR, masking or frame alignment. Pose accuracy not certified.'}
    (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'status':report['status'],'candidates':len(proposals),'best':proposals[0] if proposals else None}))


if __name__=='__main__':main()
