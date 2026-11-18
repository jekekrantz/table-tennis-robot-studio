#!/usr/bin/env python3
"""Camera-only fixed-focus still/240fps setup; never connects to the robot."""
import argparse
import contextlib
import json
from pathlib import Path
import time

from control_live_experiment import Controller, ADB_DEFAULT, resolve_serial
from sweep_camera_settings import wait_for_automation, run_operation, pull_prefix, device_metadata
from capture_calibration import wait_for_capture


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial',default='')
    parser.add_argument('--focus',type=float,required=True,help='Fixed focus in diopters, verified from applied metadata')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--audio',action='store_true',help='Capture synchronized PCM WAV sidecars as well')
    parser.add_argument('--duration-ms',type=int,default=3000)
    parser.add_argument('--exposures-us',type=int,nargs='+',default=[1000,2000])
    parser.add_argument('--match-brightness',action='store_true',help='Reduce ISO inversely with exposure relative to the reference product')
    parser.add_argument('--reference-exposure-us',type=int,default=1000)
    parser.add_argument('--reference-iso',type=int,default=4000)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    controller=Controller(ADB_DEFAULT,resolve_serial(ADB_DEFAULT,args.serial))
    controller.connect();wait_for_automation(controller)
    stamp=str(time.time_ns())
    manifest={'schema':'tracking-camera-setup/v1','focusRequestedDiopters':args.focus,'camera':device_metadata(controller),'cases':[]}
    def save():
        (args.output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    try:
        options={'operationId':'tracking-reference-'+stamp,'cameraId':'0','mode':'probe','timeBudgetMs':30000,'focusDistanceDiopters':args.focus}
        accepted=controller.evaluate('TableTennisRobotStudio.automation.startCalibrationCapture('+json.dumps(options)+')')
        with (args.output/'operations.log').open('a') as log,contextlib.redirect_stdout(log):
            operation=wait_for_capture(controller,accepted['operationId'])
        manifest['reference']=operation
        manifest['referenceFiles']=[v.name for v in pull_prefix(controller,options['operationId'],args.output)]
        save()
        if operation['status']!='complete':raise RuntimeError('Reference capture failed; inspect manifest')
        for exposure in args.exposures_us:
            if exposure<=0:raise ValueError('Exposure must be positive')
            iso=round(args.reference_iso*args.reference_exposure_us/exposure) if args.match_brightness else args.reference_iso
            case={'operationId':f'tracking-operation-{stamp}-{exposure}','captureId':f'tracking-{stamp}-{exposure}us','cameraId':'0',
                  'width':1280,'height':720,'fps':240,'highSpeed':True,'manual':True,'exposureTimeUs':exposure,'iso':iso,
                  'focusDistanceDiopters':args.focus,'durationMs':args.duration_ms,'settleMs':1000,'captureAudio':args.audio}
            with (args.output/'operations.log').open('a') as log,contextlib.redirect_stdout(log):
                result=run_operation(controller,case)
            manifest['cases'].append({'requested':case,'result':result,'files':[v.name for v in pull_prefix(controller,case['captureId'],args.output)]})
            save();print(json.dumps({'exposureUs':exposure,'status':result['status'],'error':result.get('error')}),flush=True)
            if result['status']!='complete':raise RuntimeError('High-speed capture failed; inspect manifest')
    finally:
        save();controller.socket.close()


if __name__=='__main__':main()
