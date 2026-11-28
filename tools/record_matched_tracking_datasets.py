"""Capture matched randomized shot datasets using the installed Studio app."""
import argparse
import json
from pathlib import Path
import random
import subprocess
import sys

from capture_single_tracking_shot import predict_net_clearance
from control_live_experiment import ADB_DEFAULT, Controller, resolve_serial
from sweep_camera_settings import wait_for_automation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', default='')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--seed', default=406240, type=int)
    args = parser.parse_args()
    serial = resolve_serial(ADB_DEFAULT, args.serial)
    controller = Controller(ADB_DEFAULT, serial)
    controller.connect()
    wait_for_automation(controller)
    calibration = controller.evaluate('TableTennisRobotStudio.getLibrary().calibration')
    controller.socket.close()
    rng = random.Random(args.seed)
    table = calibration['table']
    shots = []
    for _ in range(1600):
        shot = dict(speedMps=round(rng.uniform(5.5, 8.5), 2),
                    spinRps=round(rng.uniform(-30, 30), 1),
                    elevationDeg=round(rng.uniform(4, 15), 2),
                    aimDeg=round(rng.uniform(-14, 14), 2))
        prediction = predict_net_clearance(calibration, shot)
        bounces = prediction['bounces']
        if not bounces or (prediction['netClearanceM'] or 0) < .04:
            continue
        landing = bounces[0]['position']
        if not (table['length']/2 < landing['x'] <= table['length']-.10
                and abs(landing['y']) <= table['width']/2-.10):
            continue
        shots.append({'command': shot, 'predicted': prediction})
        if len(shots) == 40:
            break
    if len(shots) != 40:
        raise RuntimeError('Could not generate 40 shots satisfying the predicted margins')
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output/'shot-plan.json').write_text(json.dumps({
        'seed': args.seed, 'calibration': calibration, 'shots': shots,
    }, indent=2))
    modes = {
        '720p240': dict(width=1280, height=720, fps=240, exposureTimeNs=4000000,
                        iso=1000, focusDistanceDiopters=1.2067089),
        '4k30': dict(width=3840, height=2160, fps=30, manual=False),
    }
    for mode, tracking in modes.items():
        folder = args.output/mode
        folder.mkdir()
        config = folder/'configuration.json'
        config.write_text(json.dumps({'tracking': tracking}))
        for i, entry in enumerate(shots, 1):
            print(f'{mode}: recording shot {i}/40', flush=True)
            shot = entry['command']
            subprocess.run([
                sys.executable, str(Path(__file__).with_name('capture_single_tracking_shot.py')),
                '--serial', serial, '--configuration', str(config),
                '--output', str(folder/f'shot-{i:02d}'), '--duration-ms', '6500',
                '--speed-mps', str(shot['speedMps']), '--spin-rps', str(shot['spinRps']),
                '--elevation-deg', str(shot['elevationDeg']), '--aim-deg', str(shot['aimDeg']),
            ], check=True)
            manifest = json.loads((folder/f'shot-{i:02d}'/'manifest.json').read_text())
            if manifest['status'] != 'complete' or not (manifest.get('shot') or {}).get('balls'):
                raise RuntimeError(f'{mode} shot {i} lacks a complete capture and robot ball event')


if __name__ == '__main__':
    main()
