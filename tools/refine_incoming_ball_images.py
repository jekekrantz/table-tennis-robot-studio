"""Refine the image/audio-anchored incoming flight against recorded pixels."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import shutil

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.build_bounce_residual_viewer import estimate_illumination
from tools.fit_observed_impact_trajectories import xyz
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.rolling_shutter_model import render_basis
from tools.temporal_background import LinearBackground

ROOT = Path(__file__).resolve().parents[1]
LEVELS = (4, 2, 1)
SCALE = np.array([.2, .7, .7, .7, 15., 15., 15.])
DELTA = np.array([.40, 2., 2., 2., 35., 35., 35.])


def read(path):
    return json.loads(path.read_text())


def write(path, data):
    path.write_text(json.dumps(data, separators=(',', ':'), allow_nan=False) + '\n')


class Flight:
    ray_origin = np.zeros(3)

    def point_at_depth(self, depth):
        return self.ray_origin + depth * self.ray

    def __init__(self, camera, up, calibration, initial, bridge=None):
        up = np.asarray(up, dtype=float)
        up /= np.linalg.norm(up)
        right = np.array([1., 0, 0]) - up * up[0]
        right /= np.linalg.norm(right)
        self.basis = np.stack([right, np.cross(up, right), up], axis=1)
        self.normal_up = up * [1, -1, -1]
        self.matrix = np.array([[camera['fx'], 0, camera['cx']],
                                [0, camera['fy'], camera['cy']], [0, 0, 1.]])
        self.distortion = np.asarray(camera['distortion'])
        self.calibration = calibration
        self.diameter = calibration['physics']['ballDiameterM']
        self.impact_time = initial['bounceSeconds']
        self.impact_pixel = np.asarray(initial['bounceImagePx'])
        ray = cv2.undistortPoints(self.impact_pixel.reshape(1, 1, 2), self.matrix, self.distortion)
        self.ray = self.basis.T @ np.r_[ray.ravel(), 1.]
        incoming = initial['rebound']['incomingExtension'][-1]
        depth = (self.basis @ incoming['positionM'])[2]
        self.initial = np.r_[depth, incoming['velocityMps'], initial['spinRps']]
        self.bridge = bridge if bridge is not None else ModelBridge(ROOT)

    def request(self, parameters, times, rebound=False, states=False, table_bounce=None):
        times = np.asarray(times)
        request = dict(type='flightFromImpact', times=times.tolist(), rebound=rebound,
                       calibration=self.calibration, impact=dict(t=self.impact_time,
                       position=xyz(self.point_at_depth(parameters[0])), velocity=xyz(parameters[1:4]),
                       omega=xyz(parameters[4:] * (2 * np.pi))))
        if table_bounce is not None:
            request['tableBounce'] = table_bounce
        if states:
            return self.bridge.request(request)['samples']
        request['output'] = 'positions'
        return np.asarray(self.bridge.request(request)['positions'])

    def project(self, world):
        camera = world @ self.basis.T
        depth = camera[:, 2]
        # Measure local projected scale through the same distortion model as
        # the center. Use a circular sphere footprint at the mean pixel scale.
        half = self.diameter / 2
        displaced = np.concatenate([camera, camera + [half, 0, 0], camera + [0, half, 0]])
        center, dx, dy = np.split(cv2.projectPoints(displaced, np.zeros(3), np.zeros(3),
                                                    self.matrix, self.distortion)[0].reshape(-1, 2), 3)
        diameter = 2 * np.sqrt(np.linalg.norm(dx - center, axis=1) * np.linalg.norm(dy - center, axis=1))
        return np.column_stack([center, diameter, depth])

    def through_exposures(self, parameters, timeline):
        order = np.argsort(-timeline.ravel(), kind='stable')
        points = np.empty((len(order), 3))
        points[order] = self.request(parameters, timeline.ravel()[order])
        return self.project(points).reshape(*timeline.shape, 4)


def patches(source, flight, initial, frames, exposure, scan):
    model = LinearBackground.load(source / 'background-analysis/background.npz')
    video_path = str(next(source.glob('*.mp4')))
    options = [cv2.CAP_PROP_N_THREADS, 1] if hasattr(cv2, 'CAP_PROP_N_THREADS') else []
    video = cv2.VideoCapture(video_path, cv2.CAP_FFMPEG, options)
    h, w = model.intercept.shape
    if (w, h) != (int(video.get(cv2.CAP_PROP_FRAME_WIDTH)), int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))):
        video.release()
        raise ValueError(f'{source.name}: video and background dimensions differ')
    first = initial['path'][0]['frame']
    path_frames = [r for r in frames if r['frame'] >= first
                   and r['timeSeconds'] + .5 * (exposure + abs(scan)) <= flight.impact_time]
    if not path_frames:
        video.release()
        raise ValueError(f'{source.name}: no incoming exposures before impact')
    grid = np.linspace(-.5, .5, 9) * (exposure + abs(scan))
    times = np.array([r['timeSeconds'] for r in path_frames])[:, None] + grid
    projected = flight.through_exposures(flight.initial, times)
    items = []
    if not video.isOpened():
        raise RuntimeError(f'Cannot open video in {source}')
    try:
        next_frame = path_frames[0]['frame']
        video.set(cv2.CAP_PROP_POS_FRAMES, next_frame)
        for record, samples, timeline in zip(path_frames, projected, times):
            while next_frame < record['frame']:
                if not video.grab():
                    raise RuntimeError(f"{source.name}: failed skipping frame {next_frame}")
                next_frame += 1
            ok, rgb = video.read()
            next_frame += 1
            if not ok:
                raise RuntimeError(f"{source.name}: failed decoding frame {record['frame']}")
            if samples[:, 3].min() <= .1:
                continue
            u, v, diameter, _ = samples[len(grid) // 2]
            if not (0 <= u < w and 0 <= v < h):
                continue
            x, y = samples[:, :2].T
            margin = max(10., .65 * diameter + 7.)
            x0 = max(0, int(np.floor((x.min() - margin) / 4)) * 4)
            x1 = min(w, int(np.ceil((x.max() + margin) / 4)) * 4)
            y0 = max(0, int(np.floor((y.min() - margin) / 4)) * 4)
            y1 = min(h, int(np.ceil((y.max() + margin) / 4)) * 4)
            roi = (x0, y0, x1, y1)
            observed = cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY)
            expected, variance, valid = model.predict(record['timeSeconds'])
            sample_mask = np.ones(expected[::8, ::8].shape, dtype=bool)
            gain, offset, _ = estimate_illumination(expected, observed, valid,
                                                    (x0, y0, x1 - x0, y1 - y0), sample_mask)
            selection = np.s_[y0:y1, x0:x1]
            background = np.clip(gain * expected[selection] + offset, 0, 255)
            noise = np.sqrt(np.maximum(4., gain ** 2 * variance[selection]))
            ok_pixels = valid[selection] & np.isfinite(background) & np.isfinite(noise)
            if ok_pixels.mean() < .7:
                continue
            observed = observed[selection].astype(np.float32)
            background = np.where(ok_pixels, background, observed).astype(np.float32)
            items.append(dict(frame=record['frame'], time=record['timeSeconds'], roi=roi,
                              observed=observed, background=background, shape=(h, w),
                              inverse_noise=np.where(ok_pixels, 1 / noise, 0).astype(np.float32),
                              initial=samples, timeline=timeline, gain=gain, offset=offset))
    finally:
        video.release()
    if len(items) < 8:
        raise ValueError(f'{source.name}: only {len(items)} usable incoming patches')
    return grid, items


def reduce(image, level):
    if level == 1:
        return image
    h, w = image.shape[:2]
    return cv2.resize(image, (w // level, h // level), interpolation=cv2.INTER_AREA)


class Alignment:
    def __init__(self, flight, items, grid, exposure, scan, initial):
        self.flight = flight
        self.initial_trajectory = initial
        self.items = items
        self.timeline = np.stack([item['timeline'] for item in items])
        self.grid = grid
        self.exposure = exposure
        self.scan = scan
        self.centers = np.stack([item['initial'][len(grid) // 2, :2] for item in items])
        self.levels = {}
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
        for item in items:
            alpha = render_basis(grid, item['initial'], item['roi'], item['shape'], exposure,
                                 flight.normal_up, skew=scan, samples=12)[..., 0]
            item['fit_mask'] = cv2.dilate((alpha > .01).astype(np.uint8), kernel) != 0
        for level in LEVELS:
            target, weights = [], []
            for item in items:
                weight = reduce(item['inverse_noise'] * item['fit_mask'], level)
                weight[reduce((item['inverse_noise'] > 0).astype(np.float32), level) < .99] = 0
                weights.append(weight)
                target.append(reduce(item['observed'] - item['background'], level) * weight)
            self.levels[level] = weights, np.concatenate([part.ravel() for part in target])

    def evaluate(self, parameters, level, details=False):
        weights, target = self.levels[level]
        samples = self.flight.through_exposures(parameters, self.timeline)
        designs, occlusions, native = [], [], []
        for item, projected, weight in zip(self.items, samples, weights):
            basis = render_basis(self.grid, projected, item['roi'], item['shape'], self.exposure,
                                 self.flight.normal_up, skew=self.scan, samples=12)
            occlusion = item['background'] * basis[..., 0]
            # One common ambient, overhead and front-facing term per shot.
            terms = basis[..., [0, 3, 1]]
            designs.append((reduce(terms, level) * weight[..., None]).reshape(-1, 3))
            occlusions.append((reduce(occlusion, level) * weight).ravel())
            if details:
                native.append((basis[..., 0], terms, occlusion))
        design = np.concatenate(designs)
        occluded = np.concatenate(occlusions)
        rhs = target + occluded
        prior = np.array([110., 75., 15.])
        regularization = np.array([.07, .12, .12])
        penalty = np.diag(regularization)
        # Robust variable projection keeps the common lighting fit from chasing
        # a few bright artifacts or shadows that the sphere cannot explain.
        coefficients = prior.copy()
        for _ in range(3):
            residual = rhs - design @ coefficients
            weight = 1 / np.sqrt(1 + (residual / 3) ** 2)
            weighted = design.T * weight
            coefficients = np.linalg.solve(weighted @ design + penalty,
                                            weighted @ rhs + regularization * prior)
        pixel_error = rhs - design @ coefficients
        drift = np.linalg.norm(samples[:, len(self.grid) // 2, :2] - self.centers, axis=1)
        prior_state = (parameters - self.flight.initial) / np.array([.15, 1., 1., 1., 12., 12., 12.])
        residual = np.r_[pixel_error, np.maximum(drift - 6., 0) * 2,
                         prior_state, np.sqrt(regularization) * (coefficients - prior)]
        if not details:
            return residual
        report = dict(cost=float(9 * (np.hypot(1, residual / 3) - 1).sum()),
                      pixelCost=float(9 * (np.hypot(1, pixel_error / 3) - 1).sum()),
                      brightnessCoefficients=coefficients.tolist(),
                      centerShiftMedianPx=float(np.median(drift)), centerShiftMaxPx=float(drift.max()))
        return report, samples, native, coefficients

    def make_trajectory(self, parameters):
        return export_trajectory(self.flight, parameters, self.initial_trajectory, self.items)

    def fit(self, max_evaluations, output, *, export_images=True):
        start = self.flight.initial
        low = np.maximum(start - DELTA, [.55, -22, -22, -18, -60, -60, -60])
        high = np.minimum(start + DELTA, [9., 22, 22, -.05, 60, 60, 60])
        # Keep the input exactly feasible despite floating point conversion
        # from the serialized initial trajectory state.
        low = np.minimum(low, start)
        high = np.maximum(high, start)
        current = start.copy()
        trace = []
        for level in LEVELS:
            before = current.copy()

            def objective(q):
                return self.evaluate(start + SCALE * q, level)

            def jacobian(q):
                columns = []
                q_low, q_high = (low - start) / SCALE, (high - start) / SCALE
                for index in range(len(q)):
                    left, right = q.copy(), q.copy()
                    left[index] = max(q_low[index], q[index] - .0015)
                    right[index] = min(q_high[index], q[index] + .0015)
                    columns.append((objective(right) - objective(left)) / (right[index] - left[index]))
                return np.column_stack(columns)

            fit = least_squares(objective, (current - start) / SCALE, jac=jacobian,
                                bounds=((low - start) / SCALE, (high - start) / SCALE),
                                loss='soft_l1', f_scale=3, max_nfev=max_evaluations,
                                ftol=5e-4, xtol=2e-4)
            candidate = start + SCALE * fit.x
            old = self.evaluate(before, level, True)[0]
            new = self.evaluate(candidate, level, True)[0]
            accepted = new['cost'] < old['cost'] and new['pixelCost'] < old['pixelCost']
            if accepted:
                current = candidate
            trace.append(dict(downsample=level, accepted=accepted, evaluations=fit.nfev,
                              termination=fit.message, before=old, candidate=new))
            print(output.name, '1/' + str(level), round(old['pixelCost'], 2),
                  '→', round(new['pixelCost'], 2), 'accepted' if accepted else 'kept input', flush=True)
            if export_images:
                trace[-1]['footprint'] = export_level(output, self, level, before, current)
                trace[-1]['trajectory'] = self.make_trajectory(current)
        old, new = (self.evaluate(p, 1, True)[0] for p in (start, current))
        accepted = new['cost'] < old['cost'] and new['pixelCost'] < old['pixelCost']
        if not accepted:
            current = start
        footprint = export_level(output, self, 1, start, current, 'final') if export_images else None
        return current, trace, accepted, footprint


def image(path, values):
    if not cv2.imwrite(str(path), np.rint(np.clip(values, 0, 255)).astype(np.uint8)):
        raise OSError(f'Could not write {path}')


def export_level(output, alignment, level, before, after, folder_name=None):
    _, _, before_images, before_light = alignment.evaluate(before, level, True)
    _, _, after_images, after_light = alignment.evaluate(after, level, True)
    rows = []
    folder = output / (folder_name or f'level-{level}')
    folder.mkdir(exist_ok=True)
    for item, before_parts, after_parts in zip(alignment.items, before_images, after_images):
        observed = item['observed']
        background = item['background']
        before_alpha, before_terms, before_occ = before_parts
        after_alpha, after_terms, after_occ = after_parts
        p0 = background - before_occ + before_terms @ before_light
        p1 = background - after_occ + after_terms @ after_light
        frame = f"frame-{item['frame']:06d}"
        # A shared footprint gives both estimates the same pixels at this level.
        support = cv2.dilate(((before_alpha + after_alpha) > .01).astype(np.uint8),
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))) > 0
        support &= item['inverse_noise'] > 0
        area = int(support.sum())
        differences = [observed - p for p in (p0, p1)]
        images = [observed, background, 128 + 2 * (observed - background), p0, p1,
                  128 + 2 * differences[0], 128 + 2 * differences[1], 255 * after_alpha]
        tiles = [reduce(part.astype(np.float32), level) for part in images]
        sheet = np.vstack([np.hstack(tiles[:4]), np.hstack(tiles[4:])])
        image(folder / f'{frame}.png', sheet)
        rows.append(dict(frame=item['frame'], time=item['time'], roi=item['roi'], pixels=area,
                         sadY=[float(np.abs(diff[support]).sum()) for diff in differences],
                         signedMeanYAfter=float(differences[1][support].mean()),
                         gain=item['gain'], offset=item['offset']))
    write(folder / 'frames.json', rows)
    return residual_summary(rows)


def residual_summary(rows):
    return dict(pixels=sum(row['pixels'] for row in rows),
                sadY=np.sum([row['sadY'] for row in rows], axis=0).tolist())


def path_points(flight, parameters, rows, rebound=False, table_bounce=None, plane_normal=None):
    times = [row['seconds'] for row in rows]
    states = flight.request(parameters, times, rebound=rebound, states=True, table_bounce=table_bounce)
    world = np.array([[s['position'][k] for k in 'xyz'] for s in states])
    projected = flight.project(world)
    normal = np.array([0.,0.,1.]) if plane_normal is None else plane_normal
    contact_z = flight.point_at_depth(parameters[0]) @ normal
    points = []
    for row, state, position, (x, y, diameter, depth) in zip(rows, states, world, projected):
        if rebound and (depth <= .1 or position @ normal < contact_z - 1e-8):
            break
        if row['seconds'] == flight.impact_time:
            x, y = flight.impact_pixel
        points.append(dict(frame=row.get('frame'), seconds=row['seconds'], x=float(x), y=float(y),
                           positionM=position.tolist(), clearanceMm=float(1000 * (position @ normal - contact_z)),
                           velocityMps=[state['velocity'][k] for k in 'xyz'],
                           spinRps=[state['omega'][k] / (2 * np.pi) for k in 'xyz'],
                           diameterPx=float(diameter), cameraRelative=True))
    return points


def export_trajectory(flight, parameters, initial, items):
    contacts = initial['rebound']
    # Integrate backwards once from contact. Emit both path and extension in
    # chronological order for the existing trajectory viewer.
    rows = {r['seconds']: r for r in initial['path']}
    rows.update({r['time']: dict(seconds=r['time'], frame=r['frame']) for r in items})
    path_times = sorted(rows, reverse=True)
    path = path_points(flight, parameters, [rows[t] for t in path_times])[::-1]
    extension_rows = [r for r in contacts['incomingExtension'] if r['seconds'] > path_times[0]]
    extension = path_points(flight, parameters, extension_rows[::-1])[::-1]
    rebound = path_points(flight, parameters, contacts['path'], rebound=True)
    return dict(kind='Direct image alignment', path=path, bounceSeconds=flight.impact_time,
                bounceImagePx=flight.impact_pixel.tolist(), spinRps=parameters[4:].tolist(),
                rebound=dict(path=rebound, incomingExtension=[path[-1], *extension],
                             spinSource='joint incoming photometric fit'))


def comparison_overlay(output, source, initial, refined):
    bg = LinearBackground.load(source / 'background-analysis/background.npz').intercept
    overlay = cv2.cvtColor(np.clip(bg, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    for fit, color in ((initial, (50, 190, 255)), (refined, (255, 225, 55))):
        for path in (fit['path'] + fit['rebound']['incomingExtension'], fit['rebound']['path']):
            xy = np.array([[p['x'], p['y']] for p in path])
            if len(xy) >= 2:
                cv2.polylines(overlay, [np.rint(xy * 16).astype(np.int32)], False, color, 1, cv2.LINE_AA, 4)
    image(output / 'trajectory.png', overlay)


def fit_shot(task):
    name, tracking, inspector, output, camera, up, calibration, scan, max_evaluations = task
    cv2.setNumThreads(1)
    source = tracking / name
    output = output / name
    output.mkdir(parents=True, exist_ok=True)
    initial = read(inspector / name / 'robust-incoming-trajectory.json')
    manifest = read(source / 'manifest.json')
    capture_id = manifest['requestedCapture']['captureId']
    batch = read(source / f'{capture_id}.json')['frameMetadata']
    exposure_index = batch['layout'].index('exposureTimeNs')
    measured = np.array([r[exposure_index] for r in batch['frames'] if r[exposure_index]], dtype=float)
    if not len(measured) or np.ptp(measured) > .01 * np.median(measured):
        raise ValueError(f'{name}: expected a fixed measured exposure')
    exposure = float(np.median(measured)) / 1e9
    frame_file = source / 'physics-fit-audio/review/frame-states.jsonl'
    with frame_file.open() as stream:
        frames = [json.loads(line) for line in stream]
    flight = Flight(camera, up, calibration, initial)
    try:
        grid, items = patches(source, flight, initial, frames, exposure, scan)
        alignment = Alignment(flight, items, grid, exposure, scan, initial)
        parameters, stages, accepted, footprint = alignment.fit(max_evaluations, output)
        trajectory = export_trajectory(flight, parameters, initial, items)
        write(output / 'trajectory.json', trajectory)
        comparison_overlay(output, source, initial, trajectory)
        old = alignment.evaluate(flight.initial, 1, True)[0]
        new = alignment.evaluate(parameters, 1, True)[0]
        result = dict(shot=name, frames=len(items), exposureSeconds=exposure, readoutSeconds=scan,
                      parameterOrder=['impactDepthM', 'vx', 'vy', 'vz', 'spinX', 'spinY', 'spinZ'],
                      parametersBefore=flight.initial.tolist(), parametersAfter=parameters.tolist(),
                      before=old, after=new, accepted=accepted, stages=stages, footprint=footprint)
        write(output / 'summary.json', result)
        return result
    finally:
        flight.bridge.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--inspector', default='ball-detection-paired-shadow-720p240')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--shots', nargs='+', type=int)
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--max-evaluations', type=int, default=18)
    parser.add_argument('--readout-seconds', type=float, default=0,
                        help='Signed top-to-bottom rolling readout. Default zero pending mode-specific timing.')
    args = parser.parse_args()
    cpus = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, set(cpus[:12]))
    if args.workers < 1 or args.max_evaluations < 1:
        parser.error('Workers and max evaluations must be positive')
    from threadpoolctl import threadpool_limits
    dataset = args.dataset
    output = args.output or dataset / 'direct-incoming-alignment-720p240'
    inspector = dataset / args.inspector
    camera = read(dataset / 'recalibration/camera-720p240.json')['camera']
    up = read(dataset / 'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    stored = read(dataset / 'shot-plan.json')['calibration']
    calibration = {key: stored[key] for key in ('physics', 'gravity')}
    names = ([f'shot-{n:02d}' for n in args.shots] if args.shots
             else sorted(path.parent.name for path in inspector.glob('shot-*/robust-incoming-trajectory.json')))
    if not names:
        parser.error('No incoming trajectories found')
    output.mkdir(parents=True, exist_ok=True)
    tasks = [(name, dataset / 'tracking-720p240', inspector, output, camera, up, calibration,
              args.readout_seconds, args.max_evaluations) for name in names]
    with threadpool_limits(limits=1):
        with ProcessPoolExecutor(max_workers=min(args.workers, len(names), 12, len(cpus))) as pool:
            jobs = {name: pool.submit(fit_shot, task) for name, task in zip(names, tasks)}
            failures = []
            for name, job in jobs.items():
                try:
                    job.result()
                except Exception as exc:
                    print(f'{name}: {exc}', flush=True)
                    failures.append(dict(shot=name, error=str(exc)))
    failed = {failure['shot'] for failure in failures}
    results = [read(output / name / 'summary.json') for name in sorted(names) if name not in failed]
    write(output / 'summary.json', dict(shots=results, failures=failures))
    shutil.copyfile(ROOT / 'tools/direct_incoming_alignment.html', output / 'index.html')
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
