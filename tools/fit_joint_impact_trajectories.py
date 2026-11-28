"""Fit incoming and outgoing detections with a shared contact model."""
import argparse
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.fit_shared_table_rebound import associate, settings
from tools.refine_incoming_ball_images import Flight, path_points, read, write

STATE_SCALE = np.array([.002, 2., 2., .15, .5, .5, .5, 18., 18., 18.])
STATE_LIMIT = np.array([4., 4., 4., 3., 4., 4., 4., 2., 2., 2.])


class ShotFit:
    def __init__(self, flight, baseline, incoming, outgoing):
        self.flight = flight
        self.baseline = baseline
        self.anchor = np.r_[flight.impact_time, flight.impact_pixel, flight.initial]
        self.measurements = [incoming, outgoing]
        self.times = [np.array([row['seconds'] for row, _ in group]) for group in self.measurements]
        self.pixels = [np.array([point for _, point in group]) for group in self.measurements]
        self.check = [np.arange(len(t)) % 4 == 2 for t in self.times]
        self.low, self.high = -STATE_LIMIT.copy(), STATE_LIMIT.copy()
        # Keep both groups on their own side of the collision, including the
        # half exposure around their frame midpoint.
        self.low[0] = max(self.low[0], (self.times[0].max() + .002 - self.anchor[0]) / STATE_SCALE[0])
        self.high[0] = min(self.high[0], (self.times[1].min() - .002 - self.anchor[0]) / STATE_SCALE[0])
        self.low[3] = max(self.low[3], (.45 - self.anchor[3]) / STATE_SCALE[3])
        self.high[6] = min(self.high[6], (-.05 - self.anchor[6]) / STATE_SCALE[6])
        self.state = np.zeros(len(self.anchor))

    def activate(self, state):
        values = self.anchor + STATE_SCALE * state
        f = self.flight
        f.impact_time = values[0]
        f.impact_pixel = values[1:3]
        ray = cv2.undistortPoints(values[1:3].reshape(1, 1, 2), f.matrix, f.distortion)
        f.ray = f.basis.T @ np.r_[ray.ravel(), 1.]
        return values[3:]

    def errors(self, state, bounce, held=False):
        parameters = self.activate(state)
        residuals = []
        for i, (times, pixels, check) in enumerate(zip(self.times, self.pixels, self.check)):
            selection = check if held else ~check
            # Integration walks away from contact in each segment.
            ids = np.flatnonzero(selection)[::1 if i else -1]
            positions = self.flight.request(parameters, times[ids], rebound=bool(i),
                                            table_bounce=settings(bounce))
            residuals.append(self.flight.project(positions)[:, :2] - pixels[ids])
        return residuals

    def optimize(self, bounce):
        def residual(state):
            before, after = self.errors(state, bounce)
            return np.r_[(before / 1.5).ravel(),
                         (after / (1.5 * np.sqrt(len(after) / len(before)))).ravel(),
                         state]
        self.state = least_squares(residual, self.state, bounds=(self.low, self.high),
                                   loss='soft_l1', f_scale=2., max_nfev=32).x

    def export(self, bounce, metrics):
        parameters = self.activate(self.state)
        f = self.flight
        contact = dict(seconds=float(f.impact_time), frame=None)
        path = path_points(f, parameters, [contact, *[row for row, _ in self.measurements[0]][::-1]])[::-1]
        after_rows = [row for row, _ in self.measurements[1] if row['seconds'] <= f.impact_time + .10]
        after = path_points(f, parameters, [contact, *after_rows], rebound=True, table_bounce=settings(bounce))
        return dict(kind='Joint incoming + rebound fit', path=path, bounceSeconds=float(f.impact_time),
                    bounceImagePx=f.impact_pixel.tolist(), spinRps=parameters[4:].tolist(),
                    rebound=dict(path=after, incomingExtension=[], jointlyFitted=True),
                    jointFit=metrics)


def incoming_matches(shot, baseline):
    predictions = {p['frame']: p for p in baseline['path']}
    pairs = []
    for row in shot['frames']:
        point = predictions.get(row['frame'])
        if not point or row['seconds'] >= baseline['bounceSeconds'] - .005:
            continue
        uv = np.array([point['x'], point['y']])
        candidates = [np.array([c['x'], c['y']]) for c in row['candidates']
                      if 'alternativeTo' not in c and not c.get('rejectedShadow')]
        if not candidates:
            continue
        best = min(candidates, key=lambda p: np.linalg.norm(p - uv))
        if np.linalg.norm(best - uv) < 5.:
            pairs.append((row, best))
    return pairs


def rms(errors):
    return [float(np.sqrt(np.mean(np.sum(segment**2, axis=1)))) for segment in errors]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    args = parser.parse_args()
    root = args.dataset
    output = root / 'joint-impact-trajectories-720p240'
    output.mkdir(exist_ok=True)
    camera = read(root / 'recalibration/camera-720p240.json')['camera']
    up = read(root / 'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    config = read(root / 'shot-plan.json')['calibration']
    calibration = {key:config[key] for key in ('physics','gravity')}
    direct = root / 'direct-incoming-alignment-720p240'
    shared = read(root / 'shared-table-rebound-720p240/summary.json')
    prior = shared['parameters'] if shared['accepted'] else shared['prior']
    bounce0 = np.array([prior['restitutionOffset'],prior['friction']])
    shots = read(root / 'ball-detection-paired-shadow-720p240/candidates.json')
    fits = {}
    bridge = None
    try:
        for shot in shots:
            name = shot['shot']
            baseline = read(direct / name / 'trajectory.json')
            flight = Flight(camera, up, calibration, baseline, bridge=bridge)
            bridge = flight.bridge
            outgoing = associate(shot, flight)
            incoming = incoming_matches(shot, baseline)
            if len(incoming) >= 12 and len(outgoing) >= 5:
                fits[name] = ShotFit(flight, baseline, incoming, outgoing)
        if not fits:
            raise ValueError('No shots with supported incoming and outgoing tracks')
        bounce = bounce0.copy()
        train = [case for name, case in fits.items() if int(name[-2:]) % 4]
        if not train:
            raise ValueError('No training shots for shared bounce fit')

        def shared_residual(parameters):
            errors = [case.errors(case.state, parameters)[1] for case in train]
            return np.r_[np.concatenate([(e / np.sqrt(len(e))).ravel() for e in errors]),
                         (parameters - bounce0) / [.04, .10]]

        for iteration in range(3):
            for case in fits.values():
                case.optimize(bounce)
            bounce = least_squares(shared_residual, bounce, bounds=([-.24,.01],[.12,.65]),
                                   loss='soft_l1', f_scale=1.5, max_nfev=20).x
            print(f'Pass {iteration+1}: {settings(bounce)}', flush=True)
        results = {}
        for name, case in fits.items():
            case.optimize(bounce)
            zero = np.zeros_like(case.state)
            before = rms(case.errors(zero,bounce0,held=True))
            after = rms(case.errors(case.state,bounce,held=True))
            shift = STATE_SCALE * case.state
            metrics = dict(heldOutRmsBeforePx=before, heldOutRmsAfterPx=after,
                           contactShiftMs=float(1000*shift[0]), contactShiftPx=float(np.linalg.norm(shift[1:3])),
                           postFrames=len(case.times[1]), incomingFrames=len(case.times[0]))
            results[name] = metrics
            write(output / f'{name}.json',case.export(bounce,metrics))
        write(output / 'summary.json',dict(prior=settings(bounce0), parameters=settings(bounce), shots=results))
    finally:
        if bridge is not None:
            bridge.close()


if __name__ == '__main__':
    main()
