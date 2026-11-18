#!/usr/bin/env python3
"""Render every moving-interval/control frame from cached background evaluations.

No optimization is performed. Initial, observation-fit and retained final physical
parameters come verbatim from the saved fit; the same final radiance is used for
all stages so comparisons isolate geometry. Source decoding uses exact PTS/Y.
"""
import argparse
import csv
import html
import json
from pathlib import Path
from types import SimpleNamespace

import av
import cv2
import numpy as np

if __package__:
    from .robust_background import Background
    from .ball_image_model import render,expected,foreground_component
    from .fit_physics_ball_trajectory import ModelBridge,Projector,first_table_interval
else:
    from robust_background import Background
    from ball_image_model import render,expected,foreground_component
    from fit_physics_ball_trajectory import ModelBridge,Projector,first_table_interval

ROOT=Path(__file__).resolve().parent.parent
STAGES=['initial','observation','final']
COLORS={'initial':(210,80,210),'observation':(70,200,70),'final':(230,190,40)}


def signed_color(values,limit=60):
    """BGR: negative blue, zero white, positive red; fixed scale across frames."""
    normalized=np.clip(values/limit,-1,1)
    white=255*(1-abs(normalized))
    return np.stack([np.where(normalized<0,255,white),white,np.where(normalized>0,255,white)],axis=-1).astype(np.uint8)


def gray(values):
    return cv2.cvtColor(np.clip(values,0,255).astype(np.uint8),cv2.COLOR_GRAY2BGR)


def write_image(path,image):
    if not cv2.imwrite(str(path),image):raise OSError(f'Could not write {path}')


def tile(image,title,width=400,height=250):
    result=np.full((height,width,3),245,np.uint8)
    cv2.putText(result,title,(8,21),cv2.FONT_HERSHEY_SIMPLEX,.43,(20,20,20),1,cv2.LINE_AA)
    h,w=image.shape[:2];scale=min((width-12)/w,(height-36)/h)
    resized=cv2.resize(image,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_NEAREST if scale>1 else cv2.INTER_AREA)
    y=32+(height-36-resized.shape[0])//2;x=(width-resized.shape[1])//2
    result[y:y+resized.shape[0],x:x+resized.shape[1]]=resized
    return result


def valid_stage_frames(samples,times,table):
    items=[SimpleNamespace(frame=i,time=t) for i,t in enumerate(times)]
    interval,_=first_table_interval(items,samples,table)
    return {v.frame for v in interval}


def project_sample(projector,sample):
    return None if sample is None else projector.project(sample['position'])


def frame_roi(points,detected,width,height):
    bounds=[]
    for projected in points:
        for p in projected:
            if p is not None and np.isfinite(p[:3]).all() and -p[2]<p[0]<width+p[2] and -p[2]<p[1]<height+p[2]:
                bounds.append((p[0]-p[2]/2,p[1]-p[2]/2,p[0]+p[2]/2,p[1]+p[2]/2))
    if detected is not None:
        x,y,w,h=detected;bounds.append((x-w/2,y-h/2,x+w/2,y+h/2))
    if not bounds:return (width//2-60,height//2-60,width//2+60,height//2+60)
    b=np.asarray(bounds)
    return (max(0,int(np.floor(b[:,0].min()))-24),max(0,int(np.floor(b[:,1].min()))-24),
            min(width,int(np.ceil(b[:,2].max()))+25),min(height,int(np.ceil(b[:,3].max()))+25))


def gallery(output,entries,provenance):
    payload=json.dumps(entries).replace('</','<\\/')
    explanation=html.escape(provenance)
    page='''<!doctype html><meta charset="utf-8"><title>Per-frame background diagnostics</title>
<style>body{font:15px system-ui;margin:20px;background:#eee;color:#222}button,select{padding:8px;margin:4px}img{max-width:100%;background:white}pre{white-space:pre-wrap}a{margin-right:14px}.images{display:grid;grid-template-columns:1fr 1fr;gap:12px}</style>
<h1>Per-frame background / trajectory diagnostics</h1><p>EXPLANATION</p>
<p>Arrow keys: previous/next frame. Choose a layer to inspect full-resolution images. Blue residual = prediction darker than measurement; red = prediction brighter. Residual scales are fixed, not auto-stretched.</p>
<button id="prev">Previous</button><select id="frame"></select><button id="next">Next</button>
<select id="layer"><option value="diagnostics.jpg">12-panel detail</option><option value="trajectory-overlay.jpg">Full-frame trajectory overlay</option><option value="observed.png">Observed Y</option><option value="background.png">Predicted background</option><option value="foreground.png">Foreground mask</option><option value="background-minus-image.png">Background minus image (+/-60 Y)</option><option value="residual-initial.png">Before trajectory optimization residual</option><option value="residual-observation.png">After observation fit / before direct refinement residual</option><option value="residual-final.png">Retained final residual</option><option value="normalized-final.png">Final residual / noise (+/-8 sigma)</option><option value="final-alpha.png">Exposure-integrated ball coverage</option></select>
<p id="status"></p><p id="links"></p><img id="image"><pre id="metrics"></pre>
<script>const entries=PAYLOAD;const frame=document.getElementById('frame'),layer=document.getElementById('layer');
entries.forEach((e,i)=>{const o=document.createElement('option');o.value=i;o.textContent=`${e.frame} | ${e.timeSeconds.toFixed(6)}s | ${e.kind}`;frame.append(o)});
function show(){const e=entries[+frame.value],base=e.directory+'/';document.getElementById('image').src=base+layer.value;document.getElementById('status').textContent=`${+frame.value+1}/${entries.length} | ${e.status}`;document.getElementById('metrics').textContent=JSON.stringify(e.metrics,null,2);const links=document.getElementById('links');links.replaceChildren();for(const [name,file] of [['Trajectory overview','trajectory-overlay.jpg'],['Details','diagnostics.jpg'],['Exact crop arrays','arrays.npz'],['Metadata','metadata.json']]){const a=document.createElement('a');a.textContent=name;a.href=base+file;links.append(a)}location.hash=e.frame}
function move(delta){frame.value=Math.max(0,Math.min(entries.length-1,+frame.value+delta));show()}
document.getElementById('prev').onclick=()=>move(-1);document.getElementById('next').onclick=()=>move(1);frame.onchange=layer.onchange=show;
document.addEventListener('keydown',e=>{if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();move(e.key==='ArrowRight'?1:-1)}});
const found=entries.findIndex(e=>e.frame===+location.hash.slice(1));frame.value=found>=0?found:0;show();</script>'''
    (output/'index.html').write_text(page.replace('EXPLANATION',explanation).replace('PAYLOAD',payload))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evaluation',type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--frames',type=int,nargs='*',help='Optional exact source indices for smoke tests')
    parser.add_argument('--resume',action='store_true',help='Reuse fully written frames from this exact evaluation')
    args=parser.parse_args();source=args.evaluation.resolve();output=args.output.resolve();output.mkdir(parents=True,exist_ok=args.resume)
    report=json.loads((source/'summary.json').read_text());dataset=ROOT/report['dataset'];fit_path=ROOT/report['frozenFit']
    fit=json.loads(fit_path.read_text());config=json.loads(Path(fit['configurationSource']).read_text())
    model=Background.load(source/'background-model.npz');projector=Projector(config['camera'],1)
    state_path=fit_path.parent/'review-final/frame-states.jsonl'
    times=np.array([json.loads(v)['timeSeconds'] for v in state_path.read_text().splitlines()])
    detections={int(r['frame']):[float(r[k]) for k in ['x_px','y_px','width_px','height_px']] for r in csv.DictReader((dataset/'background-analysis/trajectory.csv').open())}
    evaluated={int(r['frame']) for r in csv.DictReader((source/'frame-metrics.csv').open())}
    selected=set(range(max(0,min(detections)-8),min(len(times),max(detections)+9)))|evaluated|set(report['emptyTestFrames'])
    if args.frames is not None:selected=set(args.frames)
    if not selected or min(selected)<0 or max(selected)>=len(times):raise ValueError('Invalid frame selection')
    ids=sorted(selected);parameters={'initial':fit['initialParameters'],'observation':fit['observationFit']['parameters'],'final':fit['directFit']['parameters']}
    exposure=report['exposureMs']/1000;count=report['exposureQuadratureSamples'];table=config['calibration']['table']
    simulated={};exposed={};valid={};bridge=ModelBridge(ROOT)
    try:
        for stage,p in parameters.items():
            common={'type':'simulateRobotShot','calibration':config['calibration'],'robotPose':config['robotPose'],'shot':p,'launchTimeSec':p['launchTimeSec'],'maxBounces':3}
            simulated[stage]=bridge.request({**common,'times':times.tolist()})
            valid[stage]=valid_stage_frames(simulated[stage]['samples'],times,table)
            query=[float(times[i]+exposure*((k+.5)/count-.5)) for i in ids for k in range(count)]
            exposed[stage]=bridge.request({**common,'times':query})['samples']
    finally:bridge.close()
    supported=set(fit['supportSelection']['usedFrames']);radiance=np.array(report['radiance']['blur']);entries=[];completed=set()
    if args.resume:
        for i in ids:
            directory=output/f'frame-{i:06d}';metadata=directory/'metadata.json'
            if not metadata.exists():continue
            saved=json.loads(metadata.read_text())
            if saved['parameters']!=parameters or saved['sameRadianceForAllStages']!=radiance.tolist() or abs(saved['timeSeconds']-times[i])>2e-6:
                raise ValueError('Cannot resume changed fit/radiance/timing')
            required=['observed.png','background.png','foreground.png','background-minus-image.png','trajectory-overlay.jpg','diagnostics.jpg','arrays.npz','final-alpha.png','normalized-final.png']
            required += [f'{kind}-{stage}.png' for stage in STAGES for kind in ['prediction','residual']]
            if not all((directory/name).is_file() for name in required):continue
            entries.append({k:saved[k] for k in ['frame','timeSeconds','kind','status','metrics']}|{'directory':directory.name});completed.add(i)
    with av.open(str(ROOT/report['sourceVideo'])) as container:
        first_pts=None;index_map={i:j for j,i in enumerate(ids)}
        for index,frame in enumerate(container.decode(video=0)):
            if first_pts is None:first_pts=frame.pts
            if index not in selected:continue
            pts=float((frame.pts-first_pts)*frame.time_base)
            if abs(pts-times[index])>2e-6:raise ValueError('Source PTS mismatch')
            if index in completed:continue
            plane=frame.planes[0];image=np.frombuffer(plane,np.uint8).reshape(frame.height,plane.line_size)[:,:frame.width].copy()
            height,width=image.shape;j=index_map[index];points={}
            for stage in STAGES:
                samples=exposed[stage][j*count:(j+1)*count]
                # Never extend the physical model beyond its first table interval.
                points[stage]=[project_sample(projector,s) for s in samples] if index in valid[stage] else []
                if any(p is None for p in points[stage]):points[stage]=[]
            detected=detections.get(index);roi=frame_roi(points.values(),detected,width,height);x0,y0,x1,y1=roi
            bg,var,trust=model.predict(times[index]);difference=bg-image;threshold=np.maximum(8,4*np.sqrt(var))
            foreground=(abs(difference)>threshold)&trust
            crop=image[y0:y1,x0:x1].astype(np.float32);b=bg[y0:y1,x0:x1];v=var[y0:y1,x0:x1];good=trust[y0:y1,x0:x1]
            alpha={};predictions={};masks={};residuals={}
            for stage in STAGES:
                alpha[stage],shade=render(points[stage],roi)
                predictions[stage]=expected(b,alpha[stage],shade,radiance)
                residuals[stage]=predictions[stage]-crop
                masks[stage]=abs(predictions[stage]-b)>threshold[y0:y1,x0:x1]
            region=cv2.dilate((np.logical_or.reduce(list(masks.values()))|foreground[y0:y1,x0:x1]).astype(np.uint8),np.ones((7,7),np.uint8)).astype(bool)&good
            if not region.any():region=good
            metrics={stage:{'modelAvailable':bool(points[stage]),'rmseYCommonRegion':float(np.sqrt(np.mean(residuals[stage][region]**2))) if points[stage] else None} for stage in STAGES}
            final_center=project_sample(projector,simulated['final']['samples'][index]) if points['final'] else None
            component=foreground_component(crop,b,v,np.array(final_center[:2])-np.array(roi[:2])) if final_center else None
            if component is not None:
                metrics['final']['componentCenterPx']=(component[2]+np.array(roi[:2])).tolist()
                metrics['final']['centerErrorPx']=float(np.linalg.norm(component[2]+np.array(roi[:2])-final_center[:2]))
            kind='empty-control' if index in report['emptyTestFrames'] else ('trajectory-fit-support' if index in supported else 'outside-fit-support')
            status=f"{kind}; direct refinement {'accepted' if fit['directFit']['accepted'] else 'REJECTED: retained observation fit'}; appearance {'training' if index in report['radianceTrainingFrames'] else 'held out'}"
            directory=output/f'frame-{index:06d}';directory.mkdir(exist_ok=args.resume)
            write_image(directory/'observed.png',image)
            write_image(directory/'background.png',np.clip(bg,0,255).astype(np.uint8))
            write_image(directory/'foreground.png',foreground.astype(np.uint8)*255)
            write_image(directory/'background-minus-image.png',signed_color(difference))
            overlay=gray(image)
            for stage in STAGES:
                path=[]
                for n in sorted(valid[stage]):
                    p=project_sample(projector,simulated[stage]['samples'][n])
                    if p is not None:
                        path.append((int(round(p[0])),int(round(p[1]))))
                if len(path)>1:cv2.polylines(overlay,[np.clip(path,-10000,10000).astype(np.int32)],False,COLORS[stage],1,cv2.LINE_AA)
                if points[stage]:
                    center=project_sample(projector,simulated[stage]['samples'][index]);cx,cy=map(lambda q:int(round(q)),center[:2])
                    cv2.circle(overlay,(cx,cy),max(1,round(center[2]/2)),COLORS[stage],1,cv2.LINE_AA)
                    segment=np.array([p[:2] for p in points[stage]])
                    cv2.polylines(overlay,[np.round(segment).astype(np.int32)],False,COLORS[stage],2,cv2.LINE_AA)
                    for at in [0,-1]:
                        direction=segment[min(len(segment)-1,1)]-segment[max(0,len(segment)-2)]
                        normal=np.array([-direction[1],direction[0]]);normal*=4/max(np.linalg.norm(normal),1e-9)
                        cv2.line(overlay,tuple(np.round(segment[at]-normal).astype(int)),tuple(np.round(segment[at]+normal).astype(int)),COLORS[stage],1,cv2.LINE_AA)
            if detected:
                dx,dy,dw,dh=detected;cv2.rectangle(overlay,(round(dx-dw/2),round(dy-dh/2)),(round(dx+dw/2),round(dy+dh/2)),(0,140,255),1)
            cv2.rectangle(overlay,(x0,y0),(x1-1,y1-1),(255,255,255),1)
            cv2.rectangle(overlay,(0,0),(width,75),(25,25,25),-1)
            for text,y in [(f'{dataset.name} | frame {index} | {times[index]:.6f}s',19),(status,40),('Purple: initial | green: observation fit | cyan: retained final | orange: raw detection',61)]:
                cv2.putText(overlay,text,(8,y),cv2.FONT_HERSHEY_SIMPLEX,.42,(245,245,245),1,cv2.LINE_AA)
            write_image(directory/'trajectory-overlay.jpg',overlay)
            trend=model.coefficients[0]+model.coefficients[1]*model.design([times[index]])[0,1]
            periodic=bg-trend
            panels=[(gray(crop),'Observed Y (same crop for every panel)'),(gray(b),'Predicted background'),
                    (gray(foreground[y0:y1,x0:x1]*255),'Foreground: abs(B-I)>max(8Y,4 sigma)'),
                    (signed_color(periodic[y0:y1,x0:x1],5),'Periodic background term (+/-5 Y)')]
            for stage in STAGES:
                title={'initial':'Before trajectory fit','observation':'After observation fit / before direct','final':'Retained final (direct accepted)' if fit['directFit']['accepted'] else 'Retained final (direct REJECTED)'}[stage]
                predicted=gray(predictions[stage])
                if not points[stage]:title=stage+': NO VALID MODEL (background only)'
                write_image(directory/f'prediction-{stage}.png',predicted)
                panels.append((predicted,title))
            coverage=gray(alpha['final']*255);write_image(directory/'final-alpha.png',coverage)
            panels.append((coverage,'Final ball coverage (0..1)' if points['final'] else 'Final coverage: NO VALID MODEL'))
            for stage in STAGES:
                colored=signed_color(residuals[stage]);write_image(directory/f'residual-{stage}.png',colored)
                value=metrics[stage]['rmseYCommonRegion'];stat=f'{value:.2f}' if value is not None else 'N/A'
                panels.append((colored,f'{stage}: prediction-I +/-60Y; RMSE {stat}'))
            normalized=signed_color(residuals['final']/np.sqrt(v),8);write_image(directory/'normalized-final.png',normalized)
            panels.append((normalized,'Final residual / noise (+/-8 sigma)'))
            montage=np.vstack([np.hstack([tile(*p) for p in panels[start:start+4]]) for start in range(0,12,4)])
            header=np.full((58,montage.shape[1],3),245,np.uint8)
            cv2.putText(header,f'Frame {index} | {times[index]:.6f}s | {exposure*1000:.1f}ms exposure | ROI {roi}',(8,20),cv2.FONT_HERSHEY_SIMPLEX,.5,(15,15,15),1)
            cv2.putText(header,status,(8,43),cv2.FONT_HERSHEY_SIMPLEX,.45,(15,15,15),1)
            write_image(directory/'diagnostics.jpg',np.vstack([header,montage]))
            arrays={'observedY':crop,'backgroundY':b,'varianceY2':v,'valid':good,'roi':np.array(roi),'evaluationMask':region,'timeSeconds':times[index],'exposureSeconds':exposure,
                    'backgroundMinusImage':b-crop,'periodicTermY':periodic[y0:y1,x0:x1]}
            for stage in STAGES:arrays.update({stage+'PredictionY':predictions[stage],stage+'MinusImage':residuals[stage],stage+'Alpha':alpha[stage],stage+'ExposureProjected':np.array(points[stage])})
            np.savez_compressed(directory/'arrays.npz',**arrays)
            metadata={'frame':index,'timeSeconds':float(times[index]),'roi':list(roi),'kind':kind,'status':status,'metrics':metrics,
                      'parameters':parameters,'sameRadianceForAllStages':radiance.tolist(),'directAccepted':fit['directFit']['accepted'],
                      'radianceTraining':index in report['radianceTrainingFrames'],'rawDetection':detected,
                      'scales':{'signedResidualY':[-60,60],'normalizedSigma':[-8,8],'periodicY':[-5,5]},
                      'fullFrameForegroundPixels':int(foreground.sum()),'validBackgroundFraction':float(trust.mean())}
            (directory/'metadata.json').write_text(json.dumps(metadata,indent=2)+'\n')
            entries.append({'frame':index,'timeSeconds':float(times[index]),'directory':directory.name,'kind':kind,'status':status,'metrics':metrics})
            if len(entries)%50==0:print(f'{dataset.name}: {len(entries)}/{len(ids)} frames rendered',flush=True)
    if len(entries)!=len(ids):raise ValueError('Missing requested source frames')
    entries.sort(key=lambda e:e['frame'])
    provenance=(f'{dataset.name}: {len(entries)} source frames. No new optimization. Initial -> saved observation fit -> retained saved direct result. '
                'The same brightness parameters are used for all stages. Empty controls and frames outside model support are intentionally included. '
                'No valid model means background-only prediction, with model RMSE marked N/A. Exact float arrays and ROI coordinates accompany every frame.')
    gallery(output,entries,provenance)
    (output/'manifest.json').write_text(json.dumps({'evaluation':str(source),'dataset':str(dataset),'fit':str(fit_path),'frames':entries,'description':provenance},indent=2)+'\n')
    print(f'Completed {output}: {len(entries)} frames',flush=True)


if __name__=='__main__':main()
