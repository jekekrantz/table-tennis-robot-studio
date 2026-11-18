"""Refit both camera models with a shared table-coordinate release translation."""
import argparse
import copy
import json
import os
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

from tools.refit_calibrated_camera_trajectories import (
    ORDER, Fitter, ModelBridge, Observation, Projector, center_errors,
    covariance_from_fit,
)


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    root = parser.parse_args().directory
    os.sched_setaffinity(0, set(sorted(os.sched_getaffinity(0))[:12]))
    results = read(root / 'results.json')
    bridge = ModelBridge(Path.cwd())
    try:
        for model in ('old', 'new'):
            shots = []
            for shot in results['datasets']:
                folder = root / shot['dataset']
                report = read(folder / 'physics-fit-refit/physics-fit.json')
                config = read(folder / 'physics-config-audio.json')
                if model == 'old':
                    config = read(Path(read(Path(shot['sourceFit']))['configurationSource']))
                parameter_key = 'matchedOldParameters' if model == 'old' else 'parameters'
                parameters = [shot[parameter_key][key] for key in ORDER]
                used = set(report['supportSelection']['usedFrames'])
                observations = [
                    Observation(m['frame'], m['rowTimeSeconds'], m['xPx'], m['yPx'], 12.,
                                m['sigmaPx'], 10.)
                    for m in read(folder / 'measurements.json') if m['frame'] in used
                ]
                config['commandRobotPose'] = copy.deepcopy(config['robotPose'])
                fitter = Fitter(bridge, config, observations, {}, Projector(config['camera'], 1))
                shots.append((shot, folder, report, fitter, parameters))

            def evaluate(values):
                for i, (_, _, _, fitter, _) in enumerate(shots):
                    config = fitter.config
                    for axis, offset in zip('xyz', values[:3]):
                        config['robotPose'][axis] = config['commandRobotPose'].get(axis, 0) + float(offset)
                    yield fitter, values[3+5*i:8+5*i]

            def residual(values):
                return np.concatenate([
                    values[:3] / .05,
                    *(fitter.observation_residuals(p) for fitter, p in evaluate(values)),
                ])

            initial = np.concatenate([np.zeros(3), *(s[4] for s in shots)])
            fit = least_squares(
                residual, initial, loss='soft_l1', f_scale=2, max_nfev=180,
                x_scale=[.05]*3 + [.05, 1.5, 5, 5, 20]*len(shots),
                bounds=(np.concatenate([[-.15]*3, *(s[3].bounds_low for s in shots)]),
                        np.concatenate([[.15]*3, *(s[3].bounds_high for s in shots)])),
            )
            if not fit.success:
                raise RuntimeError(fit.message)
            for (shot, folder, report, _, _), (fitter, params) in zip(shots, evaluate(fit.x)):
                sim = fitter.simulate(params)
                errors = center_errors(fitter.projector, fitter.observations, sim)
                parameters = dict(zip(ORDER, map(float, params)))
                prefix = 'matchedOld' if model == 'old' else 'new'
                for metric, value in [('Median', np.median(errors)), ('Rms', np.sqrt(np.mean(np.square(errors))))]:
                    shot['metrics'][f'{prefix}{metric}CenterResidualPx'] = float(value)
                shot['metrics'][f'{model}ReleaseOffsetM'] = dict(zip('xyz', map(float, fit.x[:3])))
                shot[f'{model}Bounces'] = sim['bounces']
                if model == 'old':
                    shot['matchedOldParameters'] = parameters
                    write(folder / 'physics-config-old-release.json', fitter.config)
                else:
                    shot['parameters'] = parameters
                    report['calibrationRefit'] = shot['metrics']
                    report['modelBounces'] = sim['bounces']
                    report['observationFit'] = {'parameters': parameters, 'jointFit': True}
                    report['directFit'].update(parameters=parameters, cost=None,
                                               message='Joint release offset and trajectory fit to saved centers and audio')
                    report['reportedEstimate'].update(launchSpeedCandidateMps=parameters['speedMps'],
                                                       spinCandidateRps=parameters['spinRps'],
                                                       reason='Conditional on camera, shared release translation and physics model')
                    report.pop('modelRequests', None)
                    write(folder / 'physics-config-audio.json', fitter.config)
                    write(folder / 'physics-fit-refit/physics-fit.json', report)
                    write(folder / 'physics-fit-refit/trajectory-samples.json', {
                        'frames': [o.frame for o in fitter.observations],
                        'times': [o.time for o in fitter.observations], **sim,
                    })
            write(root / f'{model}-shared-release-fit.json', {
                'offsetM': fit.x[:3].tolist(), 'cost': fit.cost, 'evaluations': fit.nfev,
                'covarianceDiagnostics': covariance_from_fit(fit),
                'parameterOrder': ['dx', 'dy', 'dz'] + [
                    f"{shot['dataset']}.{key}" for shot, *_ in shots for key in ORDER
                ],
            })
            print(model, fit.x[:3].tolist(), flush=True)
        results['notes'].append('Each camera model uses one shared release translation across the four shots. Command projections retain the default robot placement.')
        write(root / 'results.json', results)
    finally:
        bridge.close()


if __name__ == '__main__':
    main()
