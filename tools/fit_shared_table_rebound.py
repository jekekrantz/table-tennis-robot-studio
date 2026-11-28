"""Fit shared table contact settings with a fixed incoming trajectory and impact."""
import argparse
from contextlib import ExitStack
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

from tools.refine_incoming_ball_images import Flight, path_points, read, write


PRIOR = np.array([0., .25])
HORIZON = .10
GATE = 5.


def settings(parameters):
    return dict(restitutionOffset=float(parameters[0]), friction=float(parameters[1]))


def associate(shot, flight):
    """Link a short outgoing track from the observed contact independently of the fit."""
    impact = flight.impact_time
    rows = [f for f in shot['frames'] if .006 < f['seconds'] - impact <= HORIZON]
    if len(rows) < 5:
        return []
    elapsed = np.array([f['seconds'] - impact for f in rows])
    candidates = [np.array([[c['x'], c['y']] for c in f['candidates']
                           if 'alternativeTo' not in c and not c.get('rejectedShadow')]).reshape(-1, 2)
                  for f in rows]
    anchor = flight.impact_pixel
    # Remove the small expected image curvature before searching for a velocity.
    # This supplies curvature only. The slope comes from the detections.
    curve = flight.project(flight.request(flight.initial, [impact, *[f['seconds'] for f in rows]],
                                         rebound=True))[:, :2]
    slope = (curve[1] - curve[0]) / elapsed[0]
    base = anchor + curve[1:] - curve[0] - elapsed[:, None] * slope

    def match(velocity):
        predictions = base + elapsed[:, None] * velocity
        linked = []
        last_time = 0.
        for index, (points, prediction) in enumerate(zip(candidates, predictions)):
            if elapsed[index] - last_time > .023:
                break
            if len(points):
                distances = np.linalg.norm(points - prediction, axis=1)
                nearest = int(np.argmin(distances))
                if distances[nearest] < GATE:
                    linked.append((index, points[nearest], float(distances[nearest])))
                    last_time = elapsed[index]
        return linked

    seeds = [(point - base[i]) / elapsed[i] for i, points in enumerate(candidates)
             if .018 <= elapsed[i] <= .060 for point in points]
    if not seeds:
        return []
    links = max(map(match, seeds), key=lambda hits: (len(hits), -sum(hit[2] for hit in hits)))
    for _ in range(3):
        if len(links) < 5:
            return []
        ids = np.array([i for i, _, _ in links])
        measured = np.array([p for _, p, _ in links])
        t = elapsed[ids]
        links = match(t @ (measured - base[ids]) / (t @ t))
    if len(links) < 5:
        return []
    return [(rows[i], point) for i, point, _ in links]


def pixel_errors(case, parameters):
    flight, points = case
    times = [row['seconds'] for row, _ in points]
    projection = flight.project(flight.request(flight.initial, times, rebound=True,
                                               table_bounce=settings(parameters)))
    return projection[:, :2] - np.array([p for _, p in points])


def fit(cases):
    def residual(parameters):
        errors = [(pixel_errors(case, parameters) / np.sqrt(len(case[1]))).ravel()
                  for case in cases]
        return np.concatenate([*errors, (parameters - PRIOR) / [.04, .10]])
    return least_squares(residual, PRIOR, bounds=([-.24, .01], [.12, .65]),
                         loss='soft_l1', f_scale=1.5, diff_step=1e-4).x


def evaluate(cases, parameters):
    return {name: float(np.median(np.linalg.norm(pixel_errors(case, parameters), axis=1)))
            for name, case in cases.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    args = parser.parse_args()
    dataset = args.dataset
    inspector = dataset / 'ball-detection-paired-shadow-720p240'
    direct = dataset / 'direct-incoming-alignment-720p240'
    output = dataset / 'shared-table-rebound-720p240'
    output.mkdir(exist_ok=True)
    camera = read(dataset / 'recalibration/camera-720p240.json')['camera']
    up = read(dataset / 'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    stored = read(dataset / 'shot-plan.json')['calibration']
    calibration = {key: stored[key] for key in ('physics', 'gravity')}
    shots = read(inspector / 'candidates.json')
    summaries = {row['shot']: row for row in read(direct / 'summary.json')['shots']}
    variants = {}
    cases = {}
    with ExitStack() as stack:
        # All trajectories use the same physics bridge. Requests are sequential.
        bridge = None
        for shot in shots:
            name = shot['shot']
            fits = {'incoming': read(inspector / name / 'robust-incoming-trajectory.json'),
                    'direct': read(direct / name / 'trajectory.json')}
            fits.update({f"stage-{stage['downsample']}": stage['trajectory']
                         for stage in summaries[name]['stages'] if 'trajectory' in stage})
            variants[name] = fits
            flight = Flight(camera, up, calibration, fits['direct'], bridge=bridge)
            if bridge is None:
                bridge = flight.bridge
                stack.callback(bridge.close)
            linked = associate(shot, flight)
            if linked:
                cases[name] = flight, linked
        held = {name: case for name, case in cases.items() if int(name[-2:]) % 4 == 0}
        train = {name: case for name, case in cases.items() if name not in held}
        if len(train) < 8 or len(held) < 3:
            raise ValueError('Insufficient supported rebounds for a held-out comparison')
        parameters = fit(list(train.values()))
        prior_errors = evaluate(held, PRIOR)
        fitted_errors = evaluate(held, parameters)
        accepted = np.median(list(fitted_errors.values())) < np.median(list(prior_errors.values()))
        active = parameters if accepted else PRIOR
        for name, fits in variants.items():
            if name not in cases:
                continue
            _, linked = cases[name]
            rebounds = {}
            for key, original in fits.items():
                flight = Flight(camera, up, calibration, original, bridge=bridge)
                last = linked[-1][0]['seconds']
                source = original['rebound']
                rows = [row for row in source['path'] if row['seconds'] <= last]
                # Always preserve the observed contact and include measurement times.
                by_time = {row['seconds']: row for row in rows}
                by_time.update({row['seconds']: row for row, _ in linked})
                rows = [by_time[t] for t in sorted(by_time)]
                path = path_points(flight, flight.initial, rows, rebound=True,
                                   table_bounce=settings(active))
                if len(path) < 2:
                    continue
                path[0]['positionM'] = source['incomingExtension'][-1]['positionM']
                errors = pixel_errors((flight, linked), active)
                rebounds[key] = dict(path=path, comparisonFrames=len(linked),
                                     comparisonMedianErrorPx=float(np.median(np.linalg.norm(errors, axis=1))),
                                     fittedTableBounce=bool(accepted), baselineMedianErrorPx=float(
                                         np.median(np.linalg.norm(pixel_errors((flight, linked), PRIOR), axis=1))))
            write(output / f'{name}.json', rebounds)
        write(output / 'summary.json', dict(parameters=settings(parameters), prior=settings(PRIOR),
              accepted=bool(accepted), trainShots=list(train), heldOutBefore=prior_errors,
              heldOutAfter=fitted_errors, supportedShots=len(cases), matchedFrames=sum(len(c[1]) for c in cases.values()),
              allBefore=evaluate(cases, PRIOR), allAfter=evaluate(cases, active)))
        print(f'{len(cases)} supported shots, {len(held)} held out: '
              f'{np.median(list(prior_errors.values())):.2f} → {np.median(list(fitted_errors.values())):.2f} px')
        print(settings(parameters), 'accepted' if accepted else 'using priors')


if __name__ == '__main__':
    main()
