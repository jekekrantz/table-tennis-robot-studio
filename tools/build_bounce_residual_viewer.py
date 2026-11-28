"""Export observed minus expected intensity around fitted table bounces."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from tools.fit_physics_ball_trajectory import Projector
from tools.temporal_background import LinearBackground


def tabletop_sample_mask(projector, table, width, height, stride=8):
    """Intersect sampled pixel rays with the table plane in table coordinates."""
    yy, xx = np.mgrid[:height:stride, :width:stride]
    pixels = np.stack([xx, yy], axis=-1).astype(np.float64)
    intrinsic = np.array([[projector.fx, 0, projector.cx],
                          [0, projector.fy, projector.cy], [0, 0, 1.]])
    rays = cv2.undistortPoints(pixels.reshape(-1, 1, 2), intrinsic,
                               projector.distortion).reshape(*xx.shape, 2)
    direction = (projector.forward + rays[..., :1] * projector.right
                 - rays[..., 1:] * projector.up)
    with np.errstate(divide='ignore', invalid='ignore'):
        distance = -projector.position[2] / direction[..., 2]
        points = projector.position + distance[..., None]*direction
    length, table_width = table['length'], table['width']
    x, y = points[..., 0], points[..., 1]
    with np.errstate(divide='ignore', invalid='ignore'):
        net_distance = (length / 2 - projector.position[0]) / direction[..., 0]
        net_points = projector.position + net_distance[..., None] * direction
    crosses_net = ((net_distance > 0) & (net_distance < distance)
                   & (np.abs(net_points[..., 1]) < table_width/2 + .03)
                   & (net_points[..., 2] < table.get('netHeight', .1525) + .02))
    return ((distance > 0) & ~crosses_net & (x > .025) & (x < length-.025)
            & (np.abs(y) < table_width/2-.025) & (np.abs(y) > .006)
            & (np.abs(x-length/2) > .09))


def estimate_illumination(expected, observed, valid, crop_bounds, table_samples):
    """Fit observed = gain * expected + offset on stable, unclipped pixels."""
    x, y, width, height = crop_bounds
    stride = 8
    predicted = expected[::stride, ::stride]
    actual = observed[::stride, ::stride]
    yy, xx = np.ogrid[:observed.shape[0]:stride, :observed.shape[1]:stride]
    outside = (xx < x) | (xx >= x + width) | (yy < y) | (yy >= y + height)
    keep = (table_samples & valid[::stride, ::stride] & outside & np.isfinite(predicted)
            & (predicted > 4) & (predicted < 251) & (actual > 4) & (actual < 251))
    predicted = predicted[keep].astype(float)
    actual = actual[keep].astype(float)
    if len(predicted) < 100:
        return 1., 0., len(predicted)
    offset = float(np.median(actual - predicted))
    if np.quantile(predicted, .9) - np.quantile(predicted, .1) < 12:
        return 1., offset, len(predicted)
    gain = 1.
    design = np.column_stack((predicted, np.ones_like(predicted)))
    for _ in range(7):
        residual = actual - gain * predicted - offset
        sigma = max(1., 1.4826 * np.median(np.abs(residual - np.median(residual))))
        # Huber weights keep moving objects and local reflections from
        # dominating the global gain and offset.
        weight = np.sqrt(np.minimum(1., 1.5 * sigma / np.maximum(np.abs(residual), 1e-6)))
        gain, offset = np.linalg.lstsq(design * weight[:, None], actual * weight, rcond=None)[0]
    return float(gain), float(offset), len(predicted)


def export_shot(shot, output):
    fit_dir = shot / 'physics-fit-audio'
    fit = json.loads((fit_dir / 'physics-fit.json').read_text())
    config = json.loads(Path(fit['configurationSource']).read_text())
    bounce = fit['modelBounces'][0]
    association = fit.get('audioBounceConstraint') or {}
    image_time = association.get('visualBounceTimeSeconds', bounce['t'])
    audio_time = association.get('estimatedImpactVideoTimeSeconds')
    projector = Projector(config['camera'], 1)
    center = projector.project(bounce['position'])
    model = LinearBackground.load(shot / 'background-analysis/background.npz')
    video, = shot.glob('*.mp4')
    states = [json.loads(line) for line in (fit_dir/'review/frame-states.jsonl').open()]
    first = json.loads((fit_dir/'review/events.json').read_text()) if not states else states[0]
    time_key = next(k for k in ('timeSeconds', 'videoTimeSeconds', 'ptsSeconds') if k in first)
    indices = [i for i, row in enumerate(states) if abs(row[time_key]-image_time) <= .11]
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(video)
    width, height = (int(cap.get(k)) for k in (cv2.CAP_PROP_FRAME_WIDTH,cv2.CAP_PROP_FRAME_HEIGHT))
    table_samples = tabletop_sample_mask(projector, config['calibration']['table'], width, height)
    x = int(np.clip(round(center[0])-128, 0, width-256))
    y = int(np.clip(round(center[1])-96, 0, height-192))
    crop = np.s_[y:y+192,x:x+256]
    folder = output/shot.name
    folder.mkdir(exist_ok=True)
    cap.set(cv2.CAP_PROP_POS_FRAMES, indices[0])
    frames=[]
    try:
        for i in indices:
            ok, image = cap.read()
            if not ok:
                raise RuntimeError(f'Unable to decode {shot.name} frame {i}')
            t=states[i][time_key]
            background, _, valid=model.predict(t)
            gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
            gain, offset, fit_points = estimate_illumination(background, gray, valid, (x, y, 256, 192), table_samples)
            observed=gray[crop]
            raw_expected=np.rint(np.clip(background[crop],0,255)).astype(np.uint8)
            expected=np.rint(np.clip(gain * background[crop] + offset,0,255)).astype(np.uint8)
            raw_residual=observed.astype(np.int16)-raw_expected
            residual=observed.astype(np.int16)-expected
            mask=valid[crop]
            # Add 255 so the stored PNG preserves signed luma differences.
            panels={'observed':observed,'expected':expected,
                    'residual':np.dstack((np.clip(-residual,0,60),np.zeros_like(residual),np.clip(residual,0,60))).astype(np.float32)*(255/60)}
            panels['residual'][~mask]=50
            for label,pixels in panels.items():
                cv2.imwrite(str(folder/f'{i}-{label}.png'),pixels.astype(np.uint8))
            cv2.imwrite(str(folder/f'{i}-signed.png'),np.where(mask,residual+255,65535).astype(np.uint16))
            frames.append(dict(
                frame=i, seconds=t, gain=gain, offsetY=offset, illuminationFitPoints=fit_points,
                meanAbsoluteY=float(np.mean(np.abs(residual[mask]))) if mask.any() else None,
                rawMeanAbsoluteY=float(np.mean(np.abs(raw_residual[mask]))) if mask.any() else None,
            ))
    finally:
        cap.release()
    overview=cv2.resize(image,(640,360))
    cv2.rectangle(overview,(x//2,y//2),((x+256)//2,(y+192)//2),(0,255,255),1)
    cv2.imwrite(str(folder/'overview.jpg'),overview)
    return dict(shot=shot.name,frames=frames,imageBounceSeconds=image_time,audioBounceSeconds=audio_time,
                crop=[x,y,256,192])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('tracking',type=Path)
    p.add_argument('output',type=Path)
    args=p.parse_args()
    cv2.setNumThreads(1)
    args.output.mkdir(parents=True,exist_ok=True)
    data=[export_shot(shot,args.output) for shot in sorted(args.tracking.glob('shot-*')) if shot.is_dir()]
    (args.output/'data.json').write_text(json.dumps(data))
    template=Path(__file__).with_name('bounce_residual_viewer.html').read_text()
    (args.output/'index.html').write_text(template.replace('__DATA__',json.dumps(data)))
    print(f'{len(data)} shots, {sum(len(s["frames"]) for s in data)} frames')


if __name__=='__main__':
    main()
