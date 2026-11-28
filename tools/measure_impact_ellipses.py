"""Measure apparent ball shape around a fitted bounce with a two-part exposure path."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import json
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.special import expit

from tools.build_bounce_residual_viewer import estimate_illumination
from tools.refine_incoming_ball_images import Flight, read
from tools.temporal_background import LinearBackground


def fit_patch(observed, background, variance, valid, roi, projected, normal_axis):
    x0, y0, x1, y1 = roi
    rows, cols = np.mgrid[y0:y1, x0:x1]
    visible = valid & (variance < 144)
    if visible.sum() < 100:
        return None
    u, v = cols[visible], rows[visible]
    centers = projected[v-y0]
    dx = u[:, None]-centers[..., 0]
    dy = v[:, None]-centers[..., 1]
    r = centers[..., 2]/2
    fit_area = np.any(dx**2+dy**2 < (1.55*r+3)**2, axis=1)
    if fit_area.sum() < 100:
        return None
    dx, dy, r = dx[fit_area], dy[fit_area], r[fit_area]
    target = observed[visible][fit_area]
    bg = background[visible][fit_area, None]
    noise = np.sqrt(np.maximum(variance[visible][fit_area], 4))
    checker = (u[fit_area]+v[fit_area]) % 2 == 0

    def model(p):
        x, y = dx-p[0], dy-p[1]
        q, s = (p[6], p[7]) if len(p)>6 else (0., 0.)
        size = r*np.exp(p[2])*np.sqrt(1-q*q-s*s)
        ex, ey = ((1+q)*x+s*y)/size, (s*x+(1-q)*y)/size
        opacity = expit((1-np.hypot(ex, ey))*r/.65)
        luminance = np.clip(p[3]+(p[4]*x+p[5]*y)/r, 30, 255)
        return np.mean(opacity*(luminance-bg), axis=1)+bg[:, 0]

    def residual(p, mask):
        return (model(p)[mask]-target[mask])/noise[mask]

    lo, hi = [-10,-10,-.32,45,-100,-100], [10,10,.32,250,100,100]
    start = [0,0,0,150,0,-25]

    def solve(mask):
        circle = least_squares(residual,start,args=(mask,),bounds=(lo,hi),
                               loss='soft_l1',f_scale=3,max_nfev=26).x
        ellipse = least_squares(residual,np.r_[circle,0,0],args=(mask,),
                                bounds=(lo+[-.26,-.26],hi+[.26,.26]),
                                loss='soft_l1',f_scale=3,max_nfev=30).x
        return circle, ellipse

    improvements, ball_evidence, shapes = [], [], []
    for mask in (checker, ~checker):
        circle, ellipse = solve(mask)
        loss = lambda z: np.mean(9*(np.hypot(1,z/3)-1))
        circle_loss = loss(residual(circle,~mask))
        bg_loss = loss(((bg[:,0]-target)/noise)[~mask])
        improvements.append((circle_loss-loss(residual(ellipse,~mask)))/max(circle_loss,1e-6))
        ball_evidence.append(1-circle_loss/max(bg_loss,1e-6))
        shapes.append(ellipse)
    p = np.mean(shapes,axis=0)
    q,s = p[6:]
    stretch = np.hypot(q,s)
    transform = np.array([[1+q,s],[s,1-q]])
    size = np.exp(p[2])*np.sqrt(1-stretch**2)
    scale = float(np.median(r)*2)
    normal = size/np.linalg.norm(transform@normal_axis)
    tangent = size/np.linalg.norm(transform@np.array([-normal_axis[1],normal_axis[0]]))
    return dict(fittedDiameterPx=scale*np.exp(p[2]), majorPx=scale*size/(1-stretch),
                minorPx=scale*size/(1+stretch), axisRatio=(1+stretch)/(1-stretch),
                normalToTangent=normal/tangent, normalDiameterPx=scale*normal,
                tangentDiameterPx=scale*tangent, medianProjectedDiameterPx=scale,
                centerShiftPx=float(np.linalg.norm(p[:2])), ellipseValidationGain=float(np.mean(improvements)),
                ballValidationGain=float(np.mean(ball_evidence)), shapeSplitDifference=float(np.linalg.norm(shapes[0][6:]-shapes[1][6:])),
                shapeAtBound=bool(np.any(np.abs(np.asarray(shapes)[:,6:])>.255)))


def inspect(task):
    root, fit_dir, name, summary = task
    cv2.setNumThreads(1)
    source = root/'tracking-720p240'/name
    fit = read(fit_dir/f'{name}.json')
    fit['rebound']['incomingExtension'] = [fit['path'][-1]]
    camera = read(root/'recalibration/camera-720p240.json')['camera']
    gravity = read(root/'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    metadata = read(source/(read(source/'manifest.json')['requestedCapture']['captureId']+'.json'))['frameMetadata']
    def sensor(key):
        i = metadata['layout'].index(key)
        return float(np.median([row[i] for row in metadata['frames'] if row[i]>0]))/1e9
    exposure, skew = sensor('exposureTimeNs'), sensor('rollingShutterSkewNs')
    calibration = read(root/'shot-plan.json')['calibration']
    calibration['physics'].update(summary['physics'])
    flight = Flight(camera,gravity,calibration,fit)
    with (source/'physics-fit-audio/review/frame-states.jsonl').open() as f:
        timeline = [json.loads(line) for line in f]
    impacts = [r for r in timeline if abs(r['timeSeconds']-flight.impact_time) <= .020
               or any(abs(abs(r['timeSeconds']-flight.impact_time)-t) <= .0022 for t in (.028,.040))]
    grid = np.linspace(-.5,.5,49)*(exposure+abs(skew)+.0001)
    times = (np.array([row['timeSeconds'] for row in impacts])[:,None]+grid).ravel()
    positions = np.empty((len(times),3))
    try:
        for rebound in (False,True):
            ids = np.flatnonzero((times>=flight.impact_time)==rebound)
            ids = ids[np.argsort(times[ids])]
            if not rebound:
                ids = ids[::-1]
            positions[ids] = flight.request(flight.initial,times[ids],rebound=rebound,table_bounce=summary['bounce'])
        normal = np.asarray(summary['table']['normalCameraGravity'])
        projections = flight.project(positions).reshape(len(impacts),len(grid),4)
        shift = flight.project(positions[::len(grid)]+.01*normal)[:,:2]-projections[:,0,:2]
    finally:
        flight.bridge.close()
    model = LinearBackground.load(source/'background-analysis/background.npz')
    cap = cv2.VideoCapture(str(next(source.glob('*.mp4'))),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
    h,w = model.intercept.shape
    output = []
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES,impacts[0]['frame'])
        index = impacts[0]['frame']
        for row,p,axis in zip(impacts,projections,shift):
            while index < row['frame']:
                if not cap.grab():
                    raise RuntimeError(f'{name}: failed seeking to frame {row["frame"]}')
                index += 1
            ok, image = cap.read()
            index += 1
            if not ok:
                raise RuntimeError(f'{name}: failed reading frame {row["frame"]}')
            mid = p[len(grid)//2]
            if mid[3] <= .1 or not (0 <= mid[0] < w and 0 <= mid[1] < h):
                continue
            pad = p[:,2].max()*.8+11
            lo = np.maximum(np.floor(p[:,:2].min(0)-pad).astype(int),0)
            hi = np.minimum(np.ceil(p[:,:2].max(0)+pad).astype(int)+1,[w,h])
            x0,y0,x1,y1 = map(int,[*lo,*hi])
            t = row['timeSeconds']
            gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
            expected,var,valid = model.predict(t)
            gain,offset,_ = estimate_illumination(expected,gray,valid,(x0,y0,x1-x0,y1-y0),
                                                  np.ones(expected[::8,::8].shape,bool))
            roi = np.s_[y0:y1,x0:x1]
            query = ((np.arange(y0,y1)[:,None]+.5)/h-.5)*skew + exposure*((np.arange(11)+.5)/11-.5)
            projected = np.stack([np.interp(query,grid,p[:,i]) for i in range(3)],axis=-1)
            result = fit_patch(gray[roi],np.clip(gain*expected[roi]+offset,0,255),
                               gain**2*var[roi],valid[roi],(x0,y0,x1,y1),projected,
                               axis/np.linalg.norm(axis))
            if result:
                dt = t-flight.impact_time+((mid[1]+.5)/h-.5)*skew
                output.append(dict(shot=name,frame=row['frame'],timeFromBounceMs=dt*1000,
                                   crossesBounce=abs(dt)<=exposure/2, **result))
    finally:
        cap.release()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('fit',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--workers',type=int,default=4)
    args = parser.parse_args()
    summary = read(args.fit/'summary.json')
    tasks = [(args.dataset,args.fit,name,summary) for name in summary['shots']]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = [row for shot in pool.map(inspect,tasks) for row in shot]
    if not rows:
        raise RuntimeError('No comparable ball patches')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('w',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print(f'Wrote {len(rows)} frame measurements for {len(tasks)} shots to {args.output}')


if __name__ == '__main__':
    main()
