#!/usr/bin/env python3
"""Create fitter inputs solely from the recorded single-shot dataset provenance."""
import argparse,json
from pathlib import Path
import numpy as np


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('dataset',type=Path);args=parser.parse_args();root=args.dataset
    m=json.loads((root/'manifest.json').read_text());shot=m.get('shot')
    if not shot or shot.get('status')!='complete' or len(shot.get('balls',[]))!=1:
        raise ValueError('Expected exactly one completed current shot; do not analyze failed/stale attempts')
    prefix=m['requestedCapture']['captureId'];side=json.loads((root/(prefix+'.json')).read_text())
    batch=side['frameMetadata'];layout=batch['layout'];rows=batch['frames']
    if not rows:raise ValueError('No recording metadata')
    first=rows[0][layout.index('sensorTimestampNs')]
    ball=shot['balls'][0];clock=shot['clock']
    event_ns=clock['elapsedRealtimeNs']+(ball['hostEpochMs']-clock['epochMs'])*1_000_000
    calibration=m.get('studioCalibration')
    if not calibration:calibration=json.loads((root/'studio-snapshot.json').read_text())['calibration']
    exposure=float(np.median([r[layout.index('exposureTimeNs')] for r in rows]))/1e9
    config={'camera':m['configuration']['camera'],'calibration':calibration,'robotPose':calibration['pose'],
            'command':shot['params'],'calibrationValidity':{'camera':False,'robot':False},
            'capture':{'exposureTimeSec':exposure,'launchAudioTimeSec':(event_ns-first)/1e9,
                       'bounceAudioTimeSec':None,'absoluteAvOffsetVerified':False,
                       'launchTimeSource':'robot event mapped provisionally to first tagged sensor callback; not an audio measurement'},
            'limitations':['Provisional table and robot extrinsics','Absolute camera/audio offset remains unverified']}
    with (root/'physics-config.json').open('x') as f:json.dump(config,f,indent=2);f.write('\n')
    print(json.dumps({'video':str(root/(prefix+'.mp4')),'launchTimeSeconds':config['capture']['launchAudioTimeSec'],'exposureSeconds':exposure}))


if __name__=='__main__':main()
