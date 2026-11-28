#!/usr/bin/env python3
"""Record one authorized 240fps shot using the existing app execution planner.

Never retries a Start after an ambiguous outcome. Requires a ready physical setup.
"""
import argparse,json,time,subprocess
from pathlib import Path
from control_live_experiment import Controller,ADB_DEFAULT,resolve_serial
from sweep_camera_settings import wait_for_automation,pull_prefix


def predict_net_clearance(calibration,shot):
    payload={'type':'simulateRobotShot','calibration':calibration,'robotPose':calibration['pose'],
             'shot':shot,'launchTimeSec':0,'times':[i/1000 for i in range(1001)],'maxBounces':3}
    result=json.loads(subprocess.run(['node',str(Path(__file__).with_name('trajectory_model_server.js'))],
        input=json.dumps(payload)+'\n',capture_output=True,text=True,check=True).stdout)
    points=[v for v in result['samples'] if v];table=calibration['table'];net_x=table['length']/2
    clearance=None
    for a,b in zip(points,points[1:]):
        p,q=a['position'],b['position']
        if (p['x']-net_x)*(q['x']-net_x)<=0 and p['x']!=q['x']:
            f=(net_x-p['x'])/(q['x']-p['x']);y=p['y']+f*(q['y']-p['y'])
            if abs(y)<=table['width']/2:
                clearance=p['z']+f*(q['z']-p['z'])-table['netHeight']-calibration['physics']['ballDiameterM']/2;break
    return {'netClearanceM':clearance,'bounces':result['bounces'],'provisionalRobotPose':True}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serial',default='');parser.add_argument('--configuration',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--duration-ms',type=int,default=12000)
    parser.add_argument('--speed-mps',type=float,default=5.84);parser.add_argument('--spin-rps',type=float,default=0);parser.add_argument('--elevation-deg',type=float,default=10.3);parser.add_argument('--allow-net-contact',action='store_true',help='Intentional collision diagnostic only');parser.add_argument('--aim-deg',type=float,default=0);args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False);config=json.loads(args.configuration.read_text());tracking=config['tracking']
    c=Controller(ADB_DEFAULT,resolve_serial(ADB_DEFAULT,args.serial));c.connect();wait_for_automation(c);c.evaluate('NativeApp.enterShotAnalysisLandscape()')
    robot=c.evaluate('TableTennisRobotStudio.automation.connectRobot()')
    manifest={'schema':'single-tracking-shot/v1','configuration':config,'robotBefore':robot,'status':'preparing'}
    manifest['studioCalibration']=c.evaluate('TableTennisRobotStudio.getLibrary().calibration')
    manifest['developerSettings']=c.evaluate('JSON.parse(localStorage.getItem("table-tennis-robot-studio-developer-v1"))')
    shot_spec={'speedMps':args.speed_mps,'spinRps':args.spin_rps,'elevationDeg':args.elevation_deg,'aimDeg':args.aim_deg}
    manifest['shotPrediction']=predict_net_clearance(manifest['studioCalibration'],shot_spec)
    def save():
        (args.output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    if manifest['shotPrediction']['netClearanceM'] is not None and manifest['shotPrediction']['netClearanceM']<0 and not args.allow_net_contact:
        manifest['status']='rejected-before-capture';save();raise RuntimeError('Nominal trajectory hits the net; choose a clear shot or explicitly allow a collision diagnostic')
    c.evaluate('globalThis.__singleTrackingShot=null;globalThis.__singleTrackingRequestedControls='+json.dumps(tracking))
    c.evaluate('globalThis.__singleTrackingRequestedShot='+json.dumps(shot_spec))
    save();capture='single-tracking-'+str(time.time_ns());options={'operationId':capture,'captureId':capture,'cameraId':'0','width':tracking['width'],'height':tracking['height'],'fps':tracking['fps'],'highSpeed':tracking['fps']>=120,'manual':tracking.get('manual',True),'exposureTimeUs':tracking.get('exposureTimeNs',0)//1000 or None,'iso':tracking.get('iso'),'focusDistanceDiopters':tracking.get('focusDistanceDiopters'),'captureAudio':True,'durationMs':args.duration_ms,'settleMs':1000}
    accepted=c.evaluate('TableTennisRobotStudio.automation.startCameraSweepCase('+json.dumps(options)+')');manifest['requestedCapture']=options;save()
    fired=False;recording_since=None;deadline=time.monotonic()+120
    try:
        while time.monotonic()<deadline:
            state=c.evaluate('TableTennisRobotStudio.automation.cameraSweepStatus('+json.dumps(accepted['operationId'])+')')
            if state['phase']=='recording':
                if recording_since is None:recording_since=time.monotonic()
                if not fired and time.monotonic()-recording_since>=2:
                    manifest['robotBeforeStart']=c.evaluate('TableTennisRobotStudio.automation.connectRobot()');save()
                    # Mark the attempt locally before sending: a transport timeout
                    # must never cause a second shot to be queued.
                    fired=True;manifest['shotStartAttempted']=True;save()
                    c.evaluate('''(()=>{
                      const S=TableTennisRobotStudio,robot=S.robot;
                      const native=JSON.parse(NativeApp.getNativeCameraState()),applied=native.appliedSettings,requested=globalThis.__singleTrackingRequestedControls;
                      if(!native.recording)throw Error('Camera is not recording');
                      if(!applied||!(applied.exposureTimeNs>0)||applied.recordingSize?.width!==requested.width||applied.recordingSize?.height!==requested.height||!(applied.frameDurationNs>0)||applied.frameDurationNs>1.05e9/requested.fps)throw Error('Recording format or exposure did not match the requested profile');
                      if(requested.manual!==false&&(Math.abs(applied.exposureTimeNs-requested.exposureTimeNs)>Math.max(100000,requested.exposureTimeNs*.08)||Math.abs(applied.iso-requested.iso)>10||Math.abs(applied.focusDistanceDiopters-requested.focusDistanceDiopters)>.05))throw Error('Recording controls do not match the requested shot profile');
                      if(!robot.connected||!robot.authenticated)throw Error('Robot is not connected');
                      const params=globalThis.__singleTrackingRequestedShot;
                      const plan=S.buildRobotExecutionPlan({shots:[{drillId:'__calibration__',nodeId:'__test_shot__',label:'Single-shot camera evaluation',params,skipRuntimeAdjustments:true,delayBefore:0}],warnings:[],trailingDelay:0});
                      if(plan.batches.length!==1||plan.batches[0].shots.length!==1)throw Error('Expected exactly one planned shot');
                      const batch=plan.batches[0],clock=JSON.parse(NativeApp.getCameraMetadata());
                      const result=globalThis.__singleTrackingShot={status:'sending',params,packet:Array.from(batch.packet),shot:batch.shots[0],appliedBeforeShot:applied,trace:[],balls:[],requestEpochMs:Date.now(),requestPerformanceMs:performance.now(),clock:{epochMs:clock.capturedAtEpochMs,elapsedRealtimeNs:clock.elapsedRealtimeNs}};
                      const telemetry=e=>result.trace.push({...e.detail,hostEpochMs:Date.now()}),ball=e=>result.balls.push({...e.detail,hostEpochMs:Date.now()});
                      robot.addEventListener('telemetry',telemetry);robot.addEventListener('ball',ball);
                      void robot.startBatch(batch.packet,{description:'One camera evaluation shot',timeoutMs:20000,expectedDurationMs:batch.encodedSeconds*1000}).then(()=>{result.status='complete';}).catch(e=>{result.status='error';result.error=e.message;}).finally(()=>{result.finishedEpochMs=Date.now();robot.removeEventListener('telemetry',telemetry);robot.removeEventListener('ball',ball);});
                      return {accepted:true,params,packet:result.packet};
                    })()''',await_promise=False)
                    print('One shot requested',flush=True)
            if fired:manifest['shot']=c.evaluate('JSON.parse(JSON.stringify(globalThis.__singleTrackingShot||null))')
            if state['status'] in ['complete','error','canceled']:
                manifest['capture']=state;manifest['status']=state['status'];break
            time.sleep(.25)
        else:raise RuntimeError('Capture status deadline exceeded; shot was not retried')
    except Exception as error:
        manifest['status']='error';manifest['error']=str(error);raise
    finally:
        if fired:
            try:manifest['shot']=c.evaluate('JSON.parse(JSON.stringify(globalThis.__singleTrackingShot||null))')
            except Exception as error:manifest['shotStatusError']=str(error)
        # Allow the bounded camera operation to finalize before copying MP4.
        for _ in range(80):
            try:
                pending=c.evaluate('TableTennisRobotStudio.automation.cameraSweepStatus('+json.dumps(accepted['operationId'])+')')
                if pending['status'] in ['complete','error','canceled']:
                    manifest['capture']=pending;break
            except Exception as error:
                manifest['cameraFinalizationError']=str(error);break
            time.sleep(.25)
        save()
        try:manifest['files']=[v.name for v in pull_prefix(c,capture,args.output)];save()
        finally:c.socket.close()
    print(json.dumps({'status':manifest['status'],'shot':manifest.get('shot',{}).get('status'),'servedEvents':len((manifest.get('shot') or {}).get('balls',[])),'files':manifest.get('files',[])}))


if __name__=='__main__':main()
