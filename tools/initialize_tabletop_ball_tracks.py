"""Initialize image tracks from tabletop residuals and an audio impact cue."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.special import expit

from tools.build_bounce_residual_viewer import estimate_illumination, tabletop_sample_mask
from tools.detect_tabletop_ball import blobs
from tools.fit_physics_ball_trajectory import Projector
from tools.temporal_background import LinearBackground


def basis(t, bounce):
    dt = (t-bounce)*240
    return np.stack((np.ones_like(dt), dt, np.maximum(dt, 0)), axis=-1)


class BallGeometry:
    """Bounds for a 40 mm sphere over the table near impact."""
    def __init__(self, projector, table, diameter):
        self.camera = projector
        self.radius = diameter/2
        self.length, self.width = table['length'], table['width']
        self.intrinsic = np.array([[projector.fx,0,projector.cx],
                                   [0,projector.fy,projector.cy],[0,0,1.]])

    def rays(self, pixels):
        p = self.camera
        xy = cv2.undistortPoints(np.asarray(pixels,dtype=float).reshape(-1,1,2),
                                 self.intrinsic,p.distortion).reshape(-1,2)
        return p.forward + xy[:,:1]*p.right - xy[:,1:]*p.up

    def contact_points(self, pixels):
        rays = self.rays(pixels)
        with np.errstate(divide='ignore',invalid='ignore'):
            depth = (self.radius-self.camera.position[2])/rays[:,2]
            point = self.camera.position + rays*depth[:,None]
        x,y = point[:,:2].T
        valid = ((depth>0)&(x>=-self.radius)&(x<=self.length+self.radius)
                 &(abs(y)<=self.width/2+self.radius))
        return point,valid

    def filter_blobs(self, candidates):
        if not candidates:
            return []
        p = self.camera
        rays = self.rays([(b['x'],b['y']) for b in candidates])
        lower = np.array([-.06,-self.width/2-.06,self.radius])
        upper = np.array([self.length+.06,self.width/2+.06,.55])
        # The ray parameter is camera depth because forward has unit length
        # and the two other basis directions are perpendicular to it.
        parallel = abs(rays)<1e-9
        safe = np.where(parallel,1.,rays)
        a,b = (lower-p.position)/safe,(upper-p.position)/safe
        lo = np.maximum(.02,np.max(np.where(parallel,-np.inf,np.minimum(a,b)),axis=1))
        hi = np.min(np.where(parallel,np.inf,np.maximum(a,b)),axis=1)
        invalid = np.any(parallel & ((p.position<lower)|(p.position>upper)),axis=1)
        focal = (p.fx+p.fy)/2
        kept=[]
        for j, blob in enumerate(candidates):
            if invalid[j] or hi[j]<lo[j]:
                continue
            fitted = blob.get('alignedDiameterPx')
            visible_diameter = fitted if fitted is not None else min(blob['width'],blob['height'])
            smallest,largest=2*self.radius*focal/hi[j],2*self.radius*focal/lo[j]
            # Thresholding and partial visibility can shrink a blob. Blur can
            # enlarge it, so use the shorter axis and loose bounds.
            minimum_fraction = .55 if fitted is not None else .20
            if visible_diameter < max(2., minimum_fraction*smallest) or visible_diameter > 1.55*largest:
                continue
            diameter_depth=2*self.radius*focal/visible_diameter
            depth=float(np.clip(diameter_depth,lo[j],hi[j]))
            position=p.position+rays[j]*depth
            blob.update(sizeCheck='aligned silhouette' if fitted is not None else 'blob bounds only',
                        depthRangeM=[float(lo[j]),float(hi[j])],
                        apparentDiameterRangePx=[float(smallest),float(largest)],
                        approximatePositionM=position.tolist())
            kept.append(blob)
        return kept


def ransac(times, candidates, audio, geometry):
    """Fit two image-space velocities joined at a common impact position."""
    rng = np.random.default_rng(42)
    indices = np.array([i for i, group in enumerate(candidates) if group])
    if len(indices) < 8:
        return None
    xy = np.full((len(times), 20, 2), np.nan)
    for i in indices:
        xy[i,:len(candidates[i])] = [(b['x'], b['y']) for b in candidates[i]]
    best = None
    for bounce in audio + np.arange(-.04,.041,.004):
        design = basis(times,bounce)
        early = indices[times[indices] < bounce-.004]
        late = indices[times[indices] > bounce+.004]
        near = indices[np.abs(times[indices]-bounce)<.027]
        if min(len(early),len(late),len(near)) < 2:
            continue
        samples = np.column_stack([rng.choice(group, 150) for group in (early, near, late)])
        weights = np.array([[min(b['strength'], 30)**2 for b in group]+[0.]*(20-len(group)) for group in candidates])
        chosen = np.empty_like(samples)
        for i in np.unique(samples):
            take = samples==i
            chosen[take] = rng.choice(20,take.sum(),p=weights[i]/weights[i].sum())
        a=design[samples]
        okay=np.abs(np.linalg.det(a))>.1
        a=a[okay]
        if not len(a):continue
        coefficients=np.linalg.solve(a,xy[samples[okay],chosen[okay]])
        vx=coefficients[:,1,0]
        vx_after=vx+coefficients[:,2,0]
        okay=(np.abs(vx)>=2)&(np.abs(vx)<38)&(vx*vx_after>0)&(np.abs(vx_after)>=2)&(np.abs(vx_after)<38)
        coefficients=coefficients[okay]
        if not len(coefficients):continue
        _, plausible=geometry.contact_points(coefficients[:,0])
        coefficients=coefficients[plausible]
        if not len(coefficients):continue
        predicted=np.einsum('ij,hjk->hik',design,coefficients)
        delta=np.sum((predicted[:,:,None,:]-xy[None,:,:,:])**2,axis=-1)
        delta=np.nan_to_num(delta,nan=np.inf)
        nearest=delta.argmin(axis=-1)
        error=np.sqrt(np.take_along_axis(delta,nearest[...,None],axis=-1)[...,0])
        good=error<5
        # Audio acts as a soft timing prior. Require support on both sides.
        score=np.maximum(0,1-(error/5)**2).sum(axis=1)-.5*((bounce-audio)/.020)**2
        score[(good[:,times<bounce].sum(axis=1)<4)|(good[:,times>=bounce].sum(axis=1)<4)]=-np.inf
        k=int(np.argmax(score))
        if np.isfinite(score[k]) and (best is None or score[k]>best[0]):
            best=(float(score[k]),bounce,nearest[k],good[k])
    if best is None:return None
    score,bounce,j,valid=best
    detections={i:candidates[i][j[i]] for i in np.flatnonzero(valid)}
    coeff=np.linalg.lstsq(basis(times[valid],bounce),xy[np.flatnonzero(valid),j[valid]],rcond=None)[0]
    contact,valid=geometry.contact_points(coeff[:1])
    if not valid[0]:
        return None
    return dict(bounceSeconds=float(bounce),score=score,bounceImagePx=coeff[0].tolist(),
                bouncePositionM=contact[0].tolist(),detections=detections)


def align_center(blob, residual, sigma, mask):
    """Align a soft elliptical ball image to the signed residual patch."""
    x, y = blob['x'], blob['y']
    sx, sy = max(1., blob['width']/2.355), max(1., blob['height']/2.355)
    rx, ry = min(40, int(2.5*sx+4)), min(30, int(2.5*sy+4))
    x0, x1 = max(0, round(x)-rx), min(residual.shape[1], round(x)+rx+1)
    y0, y1 = max(0, round(y)-ry), min(residual.shape[0], round(y)+ry+1)
    region = np.s_[y0:y1,x0:x1]
    keep = mask[region]
    if keep.sum() < 16:
        return
    yy, xx = np.mgrid[y0:y1,x0:x1]
    xx, yy = xx[keep]-x, yy[keep]-y
    observed, noise = residual[region][keep], sigma[region][keep]
    amplitude = float(np.clip(np.quantile(observed, .95), 5, 255))

    def error(parameters):
        dx, dy, brightness, offset, radius_x, radius_y = parameters
        ell = np.sqrt(((xx-dx)/radius_x)**2+((yy-dy)/radius_y)**2+1e-9)
        edge = (ell-1)*min(radius_x,radius_y)
        template = expit(-edge/.8)
        return (brightness*template+offset-observed)/noise

    limit_x, limit_y = max(3.,rx-2), max(3.,ry-2)
    fit = least_squares(
        error, [0.,0.,amplitude,0.,min(limit_x,sx*1.1775),min(limit_y,sy*1.1775)],
        loss='soft_l1', f_scale=2,
        bounds=([-3,-3,0,-12,1,1],[3,3,255,12,limit_x,limit_y]),
        max_nfev=22,
    )
    dx,dy,brightness,_,radius_x,radius_y = map(float,fit.x)
    u,v = round(x+dx),round(y+dy)
    if 0<=v<mask.shape[0] and 0<=u<mask.shape[1] and mask[v,u]:
        blob.update(x=x+dx,y=y+dy,rawX=x,rawY=y)
        # A shape hitting a scale bound or missing edge support is unresolved.
        en = np.sqrt(((xx-dx)/radius_x)**2+((yy-dy)/radius_y)**2)
        edge = (en>=.8)&(en<=1.3)
        quadrants = (xx>dx).astype(int)+2*(yy>dy)
        edge_supported = all(np.count_nonzero(edge & (quadrants==k))>=2 for k in range(4))
        if (brightness>=8 and edge_supported and 1.05<radius_x<limit_x-.05
                and 1.05<radius_y<limit_y-.05):
            blob.update(alignedDiameterPx=2*min(radius_x,radius_y),
                        alignedSilhouettePx=[2*radius_x,2*radius_y])


def analyze(shot, model_view, diagnostics=None):
    fit=json.loads((shot/'physics-fit-audio/physics-fit.json').read_text())
    config=json.loads(Path(fit['configurationSource']).read_text())
    audio=(fit.get('audioBounceConstraint') or {}).get('estimatedImpactVideoTimeSeconds')
    if audio is None:return dict(shot=shot.name,status='no audio impact cue')
    states=[json.loads(line) for line in (shot/'physics-fit-audio/review/frame-states.jsonl').open()]
    ids=[i for i,row in enumerate(states) if abs(row['timeSeconds']-audio)<=.125]
    t=np.array([states[i]['timeSeconds'] for i in ids])
    p=Projector(config['camera'],1)
    geometry=BallGeometry(p,config['calibration']['table'],
                          config['calibration']['physics']['ballDiameterM'])
    w,h=config['camera']['referenceWidth'],config['camera']['referenceHeight']
    surface=tabletop_sample_mask(p,config['calibration']['table'],w,h,stride=1)
    ys,xs=np.where(surface)
    x0,x1,y0,y1=int(xs.min()),int(xs.max()+1),int(ys.min()),int(ys.max()+1)
    roi=np.s_[y0:y1,x0:x1]
    samples=surface[::8,::8]
    model=LinearBackground.load(shot/'background-analysis/background.npz')
    video,=shot.glob('*.mp4')
    cap=cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_FRAMES,ids[0])
    residuals=[]
    sigmas=[]
    masks=[]
    try:
        for time in t:
            ok,bgr=cap.read()
            if not ok:raise RuntimeError(f'{shot.name}: unable to read frame')
            frame=cv2.cvtColor(bgr,cv2.COLOR_BGR2GRAY)
            background,variance,valid=model.predict(time)
            # The bright moving ball occupies little of the tabletop. Huber
            # weights suppress it, along with other moving pixels.
            gain,offset,_=estimate_illumination(background,frame,valid,(0,0,0,0),samples)
            residuals.append(frame[roi]-np.clip(gain*background[roi]+offset,0,255))
            sigmas.append(np.sqrt(np.maximum(variance[roi],4)))
            masks.append(valid[roi] & surface[roi])
    finally:
        cap.release()
    pedestal=np.median(residuals,axis=0)
    options=[]
    for residual,sigma,mask in zip(residuals,sigmas,masks):
        difference = residual-pedestal
        group=blobs(difference,sigma,mask)
        for b in group:
            align_center(b, difference, sigma, mask)
            b['x']+=x0
            b['y']+=y0
            if 'rawX' in b:
                b['rawX']+=x0
                b['rawY']+=y0
        options.append(geometry.filter_blobs(group))
    if diagnostics is not None:
        diagnostics.extend(dict(frame=i, seconds=float(time), candidates=group)
                           for i,time,group in zip(ids,t,options))
    result=ransac(t,options,audio,geometry)
    if not result:return dict(shot=shot.name,status='no supported consensus',audioSeconds=audio)
    view_x,view_y,view_w,view_h=model_view['crop']
    track={}
    for i,b in result.pop('detections').items():
        track[ids[i]]={**b,'timeSeconds':float(t[i])}
    for frame in model_view['frames']:
        b=track.get(frame['frame'])
        frame['detection']=None
        if b and view_x<=b['x']<view_x+view_w and view_y<=b['y']<view_y+view_h:
            frame['detection']={**b,'x':b['x']-view_x,'y':b['y']-view_y}
    return dict(shot=shot.name,status='initialized',audioSeconds=audio,**result,detections=track)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('residual_viewer',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    cv2.setNumThreads(1)
    args.output.mkdir(parents=True,exist_ok=False)
    data=json.loads((args.residual_viewer/'data.json').read_text())
    results=[]
    for view in data:
        name=view['shot']
        result = analyze(args.tracking/name, view)
        results.append(result)
        view['initializer'] = {key: result.get(key) for key in ('status', 'bounceSeconds')}
        for frame in view['frames']:
            frame.setdefault('detection', None)
        (args.output/name).symlink_to((args.residual_viewer/name).resolve(),target_is_directory=True)
        print(name,results[-1]['status'],len(results[-1].get('detections',{})),flush=True)
    (args.output/'tracks.json').write_text(json.dumps(results,indent=2)+'\n')
    template=Path(__file__).with_name('bounce_residual_viewer.html').read_text()
    (args.output/'index.html').write_text(template.replace('__DATA__',json.dumps(data)))


if __name__=='__main__':
    main()
