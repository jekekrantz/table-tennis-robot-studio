#!/usr/bin/env python3
"""Run app automation without UI navigation or physical camera/robot activity."""
import functools,http.server,json,pathlib,subprocess,tempfile,threading,time,urllib.request,websocket,argparse,os,shutil

def main():
    root=pathlib.Path(__file__).resolve().parent.parent
    parser=argparse.ArgumentParser(description='Headless app calibration smoke test; mocked Camera2, real JS fitting.')
    parser.add_argument('--browser',default=os.environ.get('TTRS_CHROME') or shutil.which('google-chrome') or '/opt/google/chrome/chrome')
    parser.add_argument('--output',type=pathlib.Path,default=pathlib.Path('/tmp/app-ransac-smoke.json'))
    args=parser.parse_args()
    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self,*args):pass
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    with tempfile.TemporaryDirectory(prefix='tt-ransac-browser-') as profile:
        chrome=subprocess.Popen([args.browser,'--headless=new','--disable-gpu','--disable-background-networking','--no-first-run','--remote-debugging-port=0','--remote-allow-origins=*','--user-data-dir='+profile,'about:blank'],stdout=subprocess.DEVNULL,stderr=open('/tmp/tt-ransac-browser.log','w'))
        ws=None
        try:
            active=pathlib.Path(profile)/'DevToolsActivePort'
            for _ in range(80):
                if active.exists():break
                if chrome.poll() is not None:raise RuntimeError(pathlib.Path('/tmp/tt-ransac-browser.log').read_text())
                time.sleep(.1)
            port=int(active.read_text().splitlines()[0])
            target=json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/json'))[0]
            ws=websocket.create_connection(target['webSocketDebuggerUrl'],timeout=60,suppress_origin=True)
            counter=0
            def call(method,params):
                nonlocal counter
                counter+=1;ws.send(json.dumps({'id':counter,'method':method,'params':params}))
                while True:
                    result=json.loads(ws.recv())
                    if result.get('id')==counter:
                        if 'error' in result:raise RuntimeError(result)
                        return result['result']
            def evaluate(expression):
                r=call('Runtime.evaluate',{'expression':expression,'awaitPromise':True,'returnByValue':True})
                if 'exceptionDetails' in r:raise RuntimeError(r['exceptionDetails'])
                return r.get('result',{}).get('value')
            call('Page.navigate',{'url':f'http://127.0.0.1:{server.server_port}/index.html'})
            for _ in range(80):
                if evaluate("typeof TableTennisRobotStudio!=='undefined'&&!!TableTennisRobotStudio.automation"):break
                time.sleep(.1)
            evaluate('''(()=>{
              const C=CameraExtrinsicCalibration,table={length:2.74,width:1.525,netHeight:.1525};
              const pose={alongM:.2,distanceM:1.6,heightAboveTableM:.8,yawDeg:2,downDeg:20,rollDeg:0,fovScale:1,netStringThicknessM:.004};
              const camera={fx:900,fy:900,cx:640,cy:480,referenceWidth:1280,referenceHeight:960,width:1280,height:960};
              const g=C.modelGeometry(pose,camera,table,'left'),canvas=document.createElement('canvas');canvas.width=1280;canvas.height=960;
              const ctx=canvas.getContext('2d');ctx.fillStyle='#303030';ctx.fillRect(0,0,1280,960);ctx.fillStyle='#174c48';ctx.beginPath();g.corners.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));ctx.closePath();ctx.fill();
              const lines=[...g.outer,...g.innerEdges.map(f=>f.edge),g.centreUpper,g.centreLower,g.middleSeam,g.netUpper,g.netLower];
              for(const l of lines){ctx.strokeStyle='#eeeeea';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(l[0].x,l[0].y);ctx.lineTo(l[1].x,l[1].y);ctx.stroke();}
              const engine=CameraPrototypeRefinement;globalThis.CameraPrototypeRefinement={...engine,refine:o=>engine.refine({...o,weakDirections:0,beamWidth:1,maxiter:3})};
              const url=canvas.toDataURL(),emit=(id,type,data={})=>setTimeout(()=>__nativeCameraEvent({requestId:id,type,...data}),0);
              const settings={configurationSignature:'mock-fixed-sensor',exposureTimeNs:10000000,iso:200,focusDistanceDiopters:.5,cropRegion:[0,0,1280,960],distortionCorrectionMode:0};
              const samples=Array.from({length:6},(_,i)=>[9,i,i,i,3,9.81*Math.cos(20*Math.PI/180),0,9.81*Math.sin(20*Math.PI/180)]);
              globalThis.__calibrationMockCalls=[];
              globalThis.NativeApp={
                isNativeHost:()=>true,getCameraMetadata:()=>JSON.stringify({cameras:[{cameraId:'mock',lensFacing:'back',sensorOrientationDeg:90,intrinsicCalibration:[900,900,640.5,480.5,0],distortion:[0,0,0,0,0],sensitivityIsoRange:{lower:100,upper:1600},exposureTimeRangeNs:{lower:100000,upper:1000000000}}]}),
                startNativeCamera:(id)=>emit(id,'camera-started',{cameraId:'mock',width:1280,height:960,frameRate:60,appliedSettings:settings}),
                getNativeCameraState:()=>JSON.stringify({appliedSettings:settings}),
                startMotionCapture:()=>JSON.stringify({}),stopMotionCapture:()=>JSON.stringify({samples}),
                setNativeCalibrationProfile:(id,enabled)=>{__calibrationMockCalls.push({profile:enabled});emit(id,'camera-profile-applied',{appliedSettings:settings});},
                captureNativeCalibrationStill:(id,name,options)=>{__calibrationMockCalls.push({capture:JSON.parse(options)});emit(id,'still-captured',{url:'http://127.0.0.1/capture.jpg',width:1280,height:960,source:'mock',appliedSettings:settings});},
                detectNativeCalibrationLines:(id)=>emit(id,'calibration-lines-ready',{sourceName:'rectified.png',url,width:1280,height:960,sourceWidth:1280,sourceHeight:960,camera:{...camera,distortion:[0,0,0,0,0]},lines:lines.map(l=>[l[0].x,l[0].y,l[1].x,l[1].y,40])}),
                prepareNativeCalibrationFeatures:(id,name,requestedWidth)=>{
                  const width=Math.min(1280,requestedWidth),height=Math.round(width*960/1280),small=document.createElement('canvas');small.width=width;small.height=height;
                  const context=small.getContext('2d');context.drawImage(canvas,0,0,width,height);const rgba=context.getImageData(0,0,width,height).data,n=width*height,arrays=Array.from({length:5},()=>new Float32Array(n));
                  for(let i=0;i<n;i++){arrays[0][i]=.299*rgba[i*4]+.587*rgba[i*4+1]+.114*rgba[i*4+2]-30;arrays[3][i]=1;arrays[4][i]=1;}
                  for(let y=1;y<height-1;y++)for(let x=1;x<width-1;x++){const i=y*width+x;arrays[1][i]=(arrays[0][i+1]-arrays[0][i-1])/32;arrays[2][i]=(arrays[0][i+width]-arrays[0][i-width])/32;}
                  emit(id,'calibration-features-ready',{sourceName:'mock-features.f32',url:URL.createObjectURL(new Blob(arrays)),width,height,scale:width/1280});
                },
                deleteNativeCaptureMedia:()=>{},
              };
              return TableTennisRobotStudio.automation.startAutoCalibration({cameraId:'mock'});
            })()''')
            deadline=time.monotonic()+90
            while time.monotonic()<deadline:
                state=evaluate('TableTennisRobotStudio.automation.status().calibration')
                if not state['running']:break
                time.sleep(.5)
            assert not state['running'],state
            assert not state['error'],state
            assert state['result']['quality']['algorithm']=='prototype-paired-stripe-powell',state
            levels=state['result']['quality']['refinementLevels']
            assert sorted(set(l['width'] for l in levels))==[408,612,816,1088,1280]
            calls=evaluate('__calibrationMockCalls')
            assert len([c for c in calls if 'capture' in c])==3,calls
            assert calls[-1]=={'profile':False},calls
            result={'passed':True,'pose':state['result']['pose'],'pyramidWidths':sorted(set(l['width'] for l in levels)),'nativeCalls':calls}
            out=args.output;out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(result,indent=2)+'\n')
            print(json.dumps(result))
        finally:
            if ws:ws.close()
            chrome.terminate();chrome.wait(timeout=10);server.shutdown()

if __name__=='__main__':
    main()
