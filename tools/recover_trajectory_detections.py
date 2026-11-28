"""Search missing or off-track frames using a fitted trajectory as a seed."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path

import cv2
import numpy as np
from scipy.special import expit

from tools.build_bounce_residual_viewer import estimate_illumination
from tools.filter_ball_shadow_proposals import shadow_test
from tools.fit_observed_impact_trajectories import fit_shot
from tools.refine_incoming_ball_images import Flight, path_points, read, write
from tools.refine_signed_ball_silhouette import refine
from tools.temporal_background import LinearBackground


GATE = 3.


def model_patch(candidate, background):
    y, x = np.indices(background.shape)
    radius = candidate['diameter'] / 2
    theta = candidate['angle']
    offsets = np.linspace(-candidate['blur']/2, candidate['blur']/2, 7)[:, None, None]
    dx = x - candidate['x'] - np.cos(theta)*offsets
    dy = y - candidate['y'] - np.sin(theta)*offsets
    alpha = expit((radius - np.hypot(dx, dy))/.55)
    gx, gy = candidate['shading']
    brightness = np.clip(candidate['brightness'] + (gx*dx + gy*dy)/radius, 50, 255)
    return background + np.mean(alpha*(brightness-background), axis=0), alpha.mean(axis=0)


def evaluate(candidate, gray, bg, variance, valid):
    predicted, alpha = model_patch(candidate, bg)
    region = valid & (alpha > .18)
    sigma = np.sqrt(np.maximum(variance, 4))
    null, residual = (gray-bg)/sigma, (gray-predicted)/sigma
    loss = lambda z: 9*(np.hypot(1, z/3)-1)
    before, after = loss(null[region]), loss(residual[region])
    count = int(region.sum())
    improvement = float((before-after).sum())
    result = dict(validationPixels=count, imageEvidence=improvement,
                  improvementFraction=improvement/max(float(before.sum()), 1e-6),
                  changedPixels=int(np.sum(np.abs(null[region]) > 2.5)))
    return result


def save_review(folder, frame, gray, bg, prediction, seed, candidate):
    def residual(values):
        strength = np.clip(np.abs(values)/45, 0, 1)
        blank = np.full(values.shape, 225.)
        return np.stack([blank+strength*(np.where(values < 0, 255, 40)-blank),
                         blank-190*strength,
                         blank+strength*(np.where(values > 0, 255, 40)-blank)], axis=-1)
    observed = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    annotated = observed.copy()
    cv2.drawMarker(annotated, tuple(np.rint(seed).astype(int)), (0,225,255),
                   cv2.MARKER_CROSS, 5, 1)
    if candidate:
        cv2.circle(annotated, (round(candidate['x']), round(candidate['y'])),
                   round(candidate['diameter']/2), (95,255,95), 1, cv2.LINE_AA)
    show_pred = cv2.cvtColor(np.clip(prediction,0,255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    sheet = np.vstack([np.hstack([observed, annotated, show_pred]),
                       np.hstack([residual(gray-bg), residual(gray-prediction),
                                  cv2.cvtColor(bg.astype(np.uint8), cv2.COLOR_GRAY2BGR)])])
    if not cv2.imwrite(str(folder/f'{frame}.png'), sheet.astype(np.uint8)):
        raise OSError(f'Cannot write review for frame {frame}')


def recover(gray, expected, variance, support, seed, motion, diameter, stripe):
    pattern = np.indices(gray.shape).sum(axis=0) % 2 == 0
    train, test = support & pattern, support & ~pattern
    candidate = refine(gray, expected, variance, train, seed, (.78*diameter, 1.22*diameter),
                       motion, fast=True)
    if candidate is None:
        return None, {}, 'Insufficient stable background pixels'
    kpi = evaluate(candidate, gray, expected, variance, test)
    if kpi['validationPixels'] < 20:
        return candidate, kpi, 'Insufficient stable pixels in the fitted footprint'
    distance = np.linalg.norm(np.array([candidate['x'],candidate['y']])-seed)
    if distance > GATE:
        return candidate, kpi, 'Fitted center more than 3 px from trajectory'
    if (kpi['imageEvidence'] < 30 or kpi['improvementFraction'] < .20
            or kpi['changedPixels'] < max(10, .12*kpi['validationPixels'])):
        return candidate, kpi, 'Weak improvement on validation pixels'
    if stripe is not None:
        shadow = shadow_test(candidate, gray, expected, variance, support, 1., 0., stripe)
        if shadow and shadow['rejected']:
            return candidate, kpi, 'Appearance consistent with a shadow'
    return candidate, kpi, None


def run(task):
    shot, source, seed_file, output, camera, gravity, calibration, bounce, incoming_only, extend = task
    cv2.setNumThreads(1)
    name = shot['shot']
    fit = read(seed_file)
    incoming, outgoing = fit['path'], fit['rebound']['path']
    if not incoming_only:
        fit = {**fit, 'rebound': {**fit['rebound'], 'incomingExtension': [incoming[-1]]}}
    manifest = read(source/'manifest.json')
    capture = read(source/(manifest['requestedCapture']['captureId']+'.json'))['frameMetadata']
    column = capture['layout'].index('exposureTimeNs')
    measured = np.array([row[column] for row in capture['frames'] if row[column]])
    if not len(measured) or np.ptp(measured) > .01*np.median(measured):
        raise ValueError(f'{name}: expected fixed measured exposure')
    exposure = float(np.median(measured))/1e9
    flight = Flight(camera, gravity, calibration, fit)
    frames = {row['frame']: row for row in shot['frames']}
    records = source/'physics-fit-audio/review/frame-states.jsonl'
    with records.open() as stream:
        timeline = [json.loads(line) for line in stream]
    t0 = incoming[0]['seconds']
    t1 = (min(incoming[-1]['seconds'], flight.impact_time-exposure/2)
          if incoming_only else outgoing[-1]['seconds'])
    if extend:
        t0,t1=outgoing[-1]['seconds']+1e-7,flight.impact_time+.7
    targets = [dict(frame=row['frame'], seconds=row['timeSeconds']) for row in timeline
               if t0-1e-8 <= row['timeSeconds'] <= t1+1e-8]
    folder = output/name
    folder.mkdir(parents=True, exist_ok=True)
    if not targets:
        flight.bridge.close()
        write(folder/'attempts.json', [])
        return name, []
    times = np.array([row['seconds'] for row in targets])
    samples = times[:, None] + exposure*np.array([-.5, 0, .5])
    positions = np.empty((samples.size, 3))
    try:
        flat = samples.ravel()
        for post in (False, True):
            ids = np.flatnonzero((flat >= flight.impact_time) == post)
            ids = ids[np.argsort(flat[ids])]
            if len(ids):
                ids = ids if post else ids[::-1]
                positions[ids] = flight.request(flight.initial, flat[ids], rebound=post, table_bounce=bounce)
        projected = flight.project(positions).reshape(len(times),3,4)
    finally:
        if not extend:
            flight.bridge.close()
    attempts = []
    contact_z=incoming[-1]['positionM'][2]
    for index,(row, projections) in enumerate(zip(targets, projected)):
        if extend and (positions.reshape(-1,3,3)[index,:,2].min() <= contact_z
                       or not (0<=projections[1,0]<camera['referenceWidth']
                               and 0<=projections[1,1]<camera['referenceHeight'])):
            break
        x,y,d,z = projections[1]
        source_frame = frames.get(row['frame'], {})
        retained = [c for c in source_frame.get('candidates',[])
                    if 'alternativeTo' not in c and not c.get('rejectedShadow')]
        old_error = min((np.hypot(c['x']-x,c['y']-y) for c in retained), default=None)
        if extend or old_error is None or old_error > GATE:
            attempts.append((row,projections,old_error))
    folder = output/name
    folder.mkdir(parents=True, exist_ok=True)
    if not attempts:
        if extend:
            flight.bridge.close()
        write(folder/'attempts.json', [])
        return name, []
    background = LinearBackground.load(source/'background-analysis/background.npz')
    stripe_levels = [f['stripeCalibration']['referenceGray'] for f in frames.values() if 'stripeCalibration' in f]
    stripe = float(np.median(stripe_levels)) if stripe_levels else None
    video_file = str(next(source.glob('*.mp4')))
    options = [cv2.CAP_PROP_N_THREADS,1] if hasattr(cv2,'CAP_PROP_N_THREADS') else []
    cap = cv2.VideoCapture(video_file, cv2.CAP_FFMPEG, options)
    height,width = background.intercept.shape
    results = []
    misses=0
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, attempts[0][0]['frame'])
        next_frame = attempts[0][0]['frame']
        for row, projections, old_error in attempts:
            n = row['frame']
            while next_frame < n:
                if not cap.grab():
                    raise OSError(f'{name}: could not skip to frame {n}')
                next_frame += 1
            ok,image = cap.read()
            next_frame += 1
            if not ok:
                raise OSError(f'{name}: could not decode frame {n}')
            x,y,d,z = projections[1]
            motion = projections[2,:2]-projections[0,:2]
            if extend:
                trigger = 'Rebound continuation'
            else:
                trigger = 'No retained detection' if old_error is None else 'Existing detection more than 3 px off trajectory'
            record = dict(frame=n, seconds=row['seconds'], seed=[float(x),float(y)], trigger=trigger,
                          previousErrorPx=None if old_error is None else float(old_error),
                          status='failed', diameter=float(d), blur=float(np.linalg.norm(motion)))
            results.append(record)
            if not (z>.1 and 0<=x<width and 0<=y<height and 3<=d<=50):
                record['reason'] = 'Projected ball outside the usable image or size range'
                continue
            r = int(max(31, np.ceil(d/2+np.linalg.norm(motion)/2+13)))
            x0,x1 = max(0,int(x)-r),min(width,int(x)+r+1)
            y0,y1 = max(0,int(y)-r),min(height,int(y)+r+1)
            gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
            expected,var,valid = background.predict(row['seconds'])
            gain,offset,_ = estimate_illumination(expected, gray, valid, (x0,y0,x1-x0,y1-y0),
                                                  np.ones(expected[::8,::8].shape,dtype=bool))
            roi = np.s_[y0:y1,x0:x1]
            bg = np.clip(gain*expected[roi]+offset,0,255)
            observed = gray[roi]
            seed = np.array([x-x0,y-y0])
            candidate,kpi,reason = recover(observed,bg,gain**2*var[roi],valid[roi],seed,motion,d,
                                           None if stripe is None else gain*stripe+offset)
            if abs(row['seconds']-flight.impact_time) <= exposure/2:
                reason = 'Exposure crosses impact and requires a two-segment blur model'
            record.update(status='failed' if reason else 'recovered', reason=reason, metrics=kpi,
                          crop=[x0,y0,x1,y1], image=f'{n}.png')
            prediction = model_patch(candidate,bg)[0] if candidate else bg
            save_review(folder,n,observed,bg,prediction,seed,candidate)
            if extend:
                misses=misses+1 if reason else 0
            if candidate:
                record['candidate'] = {**candidate,'x': candidate['x']+x0,'y': candidate['y']+y0}
                record['fitErrorPx'] = float(np.linalg.norm(np.array([candidate['x'],candidate['y']])-seed))
            if extend and misses>=5:
                break
    finally:
        cap.release()
        if extend:
            try:
                accepted=[row for row in results if row['status']=='recovered']
                if accepted:
                    last=accepted[-1]['seconds']
                    rows=[row for row, _ in zip(targets,projected) if row['seconds']<=last]
                    path=path_points(flight,flight.initial,rows,rebound=True,table_bounce=bounce)
                    fit['rebound']['path'].extend(path)
                    fit['rebound']['extensionDetections']=len(accepted)
                # Restore the original incoming metadata for comparison.
                original=read(seed_file)
                original['rebound']['path']=fit['rebound']['path']
                original['rebound']['extensionDetections']=len(accepted)
                write(output/f'{name}.json',original)
            finally:
                flight.bridge.close()
    write(folder/'attempts.json',results)
    return name,results


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--incoming',action='store_true',
                        help='Recover from the first incoming fit and run one warm-start refit')
    parser.add_argument('--extend-rebound',action='store_true')
    args=parser.parse_args()
    if args.incoming and args.extend_rebound:
        parser.error('Choose one recovery mode')
    root=args.dataset
    joint=root/'joint-impact-trajectories-720p240'
    inspector=root/'ball-detection-paired-shadow-720p240'
    output=root/('pre-direct-detection-recovery-720p240' if args.incoming else
                 'extended-rebound-720p240' if args.extend_rebound else 'trajectory-detection-recovery-720p240')
    output.mkdir(exist_ok=True)
    shots=read(inspector/'candidates.json')
    camera=read(root/'recalibration/camera-720p240.json')['camera']
    gravity=read(root/'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    stored=read(root/'shot-plan.json')['calibration']
    calibration={key:stored[key] for key in ('physics','gravity')}
    bounce=None if args.incoming else read(joint/'summary.json')['parameters']
    tasks=[]
    for shot in shots:
        name=shot['shot']
        seed=inspector/name/'robust-incoming-trajectory.json' if args.incoming else joint/(name+'.json')
        if seed.exists():
            tasks.append((shot,root/'tracking-720p240'/name,seed,output,camera,gravity,
                          calibration,bounce,args.incoming,args.extend_rebound))
    with ProcessPoolExecutor(max_workers=6) as pool:
        results=dict(pool.map(run,tasks))
    if args.incoming:
        impacts=read(inspector/'image-audio-impacts.json')
        refits={}
        for shot, _, seed, *_ in tasks:
            name=shot['shot']
            accepted=[row for row in results[name] if row['status']=='recovered']
            if not accepted:
                continue
            frames={row['frame']:row for row in shot['frames']}
            for row in accepted:
                frame=frames.setdefault(row['frame'],dict(frame=row['frame'],seconds=row['seconds'],candidates=[]))
                frame['candidates'].append({**row['candidate'],'seedSource':'trajectory recovery before direct alignment'})
            updated={**shot,'frames':sorted(frames.values(),key=lambda f:f['frame'])}
            initial=read(seed)
            folder=output/name
            fit_shot((updated,impacts[name],camera,gravity,calibration,folder),initial_fit=initial)
            latest=read(folder/'robust-incoming-trajectory.json')
            refits[name]=dict(recovered=len(accepted),inliersBefore=initial['inliers'],inliersAfter=latest['inliers'],
                              rmsBeforePx=initial['rmsPx'],rmsAfterPx=latest['rmsPx'])
        write(output/'refits.json',refits)
    if args.extend_rebound:
        for shot, _, seed, *_ in tasks:
            path=output/(shot['shot']+'.json')
            if not path.exists():
                write(path,read(seed))
    write(output/'summary.json',results)
    (output/'index.html').write_text(Path(__file__).with_name('trajectory_recovery_viewer.html').read_text())
    for status in ('recovered','failed'):
        print(status,sum(row['status']==status for records in results.values() for row in records))


if __name__=='__main__':
    main()
