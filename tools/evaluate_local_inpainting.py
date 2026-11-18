#!/usr/bin/env python3
"""Evaluate local annulus correction using cached bidirectional backgrounds.

Untouched empty source frames provide actual hidden-pixel references. Ball cases
keep geometry, exposure and radiance frozen. No target pixel fits the correction.
"""
import argparse,csv,json,time
from collections import Counter
from pathlib import Path
import cv2
import numpy as np
if __package__:
    from .robust_background import Background
    from .local_background_inpainting import predict
    from .ball_image_model import render,expected,foreground_component
    from .render_background_diagnostics import gray,signed_color,tile,write_image
else:
    from robust_background import Background
    from local_background_inpainting import predict
    from ball_image_model import render,expected,foreground_component
    from render_background_diagnostics import gray,signed_color,tile,write_image

ROOT=Path(__file__).resolve().parent.parent


def summary(rows,key):
    values=[r[key] for r in rows if r.get(key) is not None]
    return {'n':len(values),'mean':float(np.mean(values)),'median':float(np.median(values)),'p95':float(np.percentile(values,95))} if values else {'n':0}


def case(image,model,points,t,radiance,kind,output,info):
    extent=np.array([[p[0]-p[2]/2,p[1]-p[2]/2,p[0]+p[2]/2,p[1]+p[2]/2] for p in points])
    h,w=image.shape;roi=(max(0,int(np.floor(extent[:,0].min()))-32),max(0,int(np.floor(extent[:,1].min()))-32),
                       min(w,int(np.ceil(extent[:,2].max()))+33),min(h,int(np.ceil(extent[:,3].max()))+33))
    x0,y0,x1,y1=roi
    if x1<=x0 or y1<=y0:return None
    measured=image[y0:y1,x0:x1].astype(float);baseline,var,valid=model.predict(t,roi)
    if kind=='stress':
        yy,xx=np.indices(measured.shape);center=np.mean(np.array(points)[:,:2],axis=0)
        measured=np.clip(measured+5+.08*(xx+x0-center[0])-.06*(yy+y0-center[1]),0,255)
    alpha,shade=render(points,roi);seed=alpha>.005
    if seed.sum()<4:return None
    start=time.perf_counter();result=predict(measured,baseline,var,valid,seed);elapsed=(time.perf_counter()-start)*1000
    mask=result.hole&valid
    if mask.sum()<10:return None
    backgrounds={**result.backgrounds,'selected':result.backgrounds[result.selected]}
    center=np.array(points[len(points)//2][:2])-np.array(roi[:2])
    component=foreground_component(measured,baseline,var,center) if kind=='ball' else None
    foreground=component[0] if component else np.zeros(measured.shape,bool)
    evaluation=cv2.dilate(((alpha>.01)|foreground).astype(np.uint8),np.ones((7,7),np.uint8)).astype(bool)&valid
    predictions={name:expected(bg,alpha,shade,radiance) if kind=='ball' else bg for name,bg in backgrounds.items()}
    metrics={**info,'kind':kind,'selected':result.selected,'runtimeMs':elapsed,'roi':list(roi),
             'completeFootprint':bool(extent[:,0].min()>3 and extent[:,1].min()>3 and extent[:,2].max()<w-3 and extent[:,3].max()<h-3),
             'pastTrainingFrames':int(np.sum(info['trainingTimes']<t)),'futureTrainingFrames':int(np.sum(info['trainingTimes']>t))}
    metrics.pop('trainingTimes')
    for name,bg in backgrounds.items():
        if kind=='ball':
            metrics[name+'PhotometricRmseY']=float(np.sqrt(np.mean((predictions[name][evaluation]-measured[evaluation])**2)))
            mass=float(np.sum(abs(measured-bg)[foreground]));base_mass=float(np.sum(abs(measured-baseline)[foreground]))
            metrics[name+'ForegroundMassRatio']=mass/max(base_mass,1e-9) if component else None
            detected=foreground_component(measured,bg,var,center)
            metrics[name+'CenterErrorPx']=float(np.linalg.norm(detected[2]-center)) if detected else None
        else:
            metrics[name+'HoleMaeY']=float(np.mean(abs(bg[mask]-measured[mask])))
            metrics[name+'HoleRmseY']=float(np.sqrt(np.mean((bg[mask]-measured[mask])**2)))
    before=predictions['none']-measured;after=predictions['selected']-measured
    observed=gray(measured);contours,_=cv2.findContours(result.hole.astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(observed,contours,-1,(0,220,220),1)
    rings=np.zeros((*mask.shape,3),np.uint8);rings[result.hole]=(90,90,90);rings[result.ring]=(255,255,255)
    correction=result.corrections[result.selected]
    panels=[(observed,'Observed; yellow = protected hole'),(gray(baseline),'Temporal inpainting'),
            (gray(backgrounds.get('offset',baseline)),'Offset-corrected inpainting'),(gray(backgrounds.get('plane',baseline)),'Plane-corrected inpainting'),
            (rings,'Grey: hole; white: correction annulus'),(signed_color(correction,3),'Selected correction (+/-3 Y)'),
            (signed_color(baseline-measured),'Background-I before (+/-60 Y)'),(signed_color(backgrounds['selected']-measured),'Background-I after (+/-60 Y)'),
            (signed_color(before),'Prediction-I before (+/-60 Y)'),(signed_color(after),'Prediction-I after (+/-60 Y)'),
            (signed_color(after/np.sqrt(var),8),'Corrected model residual (+/-8 sigma)'),(gray(result.uncertainty*20),'Correction uncertainty: 20 greys / Y')]
    output.mkdir()
    for name,img in [('observed.png',observed),('temporal.png',gray(baseline)),('corrected.png',gray(backgrounds['selected'])),('annulus.png',rings),
                     ('correction.png',signed_color(correction,3)),('before.png',signed_color(before)),('after.png',signed_color(after))]:write_image(output/name,img)
    montage=np.vstack([np.hstack([tile(*p) for p in panels[s:s+4]]) for s in [0,4,8]])
    header=np.full((55,montage.shape[1],3),245,np.uint8)
    label=f"{info['dataset']} | frame {info['frame']} | {kind} | {t:.6f}s | selected: {result.selected}"
    metric_key='PhotometricRmseY' if kind=='ball' else 'HoleMaeY'
    cv2.putText(header,label,(8,20),cv2.FONT_HERSHEY_SIMPLEX,.5,(10,10,10),1)
    cv2.putText(header,f"{metric_key}: {metrics['none'+metric_key]:.3f} -> {metrics['selected'+metric_key]:.3f} Y | no pixels inside the hole used for correction",(8,43),cv2.FONT_HERSHEY_SIMPLEX,.45,(10,10,10),1)
    write_image(output/'diagnostics.jpg',np.vstack([header,montage]))
    arrays={'observedY':measured,'temporalY':baseline,'varianceY2':var,'valid':valid,'hole':result.hole,'ring':result.ring,'roi':np.array(roi),
            'alpha':alpha,'correctionUncertaintyY':result.uncertainty,'evaluationMask':evaluation,'baselineComponentMask':foreground,'timeSeconds':t}
    for name,bg in backgrounds.items():arrays.update({name+'BackgroundY':bg,name+'PredictionY':predictions[name],name+'ResidualY':predictions[name]-measured})
    np.savez_compressed(output/'arrays.npz',**arrays)
    (output/'metadata.json').write_text(json.dumps({'metrics':metrics,'correctionFit':result.diagnostics},indent=2)+'\n')
    return metrics


def write_gallery(output,rows):
    entries=[{'label':f"{r['dataset']} / {r['caseId']} / {r['selected']}",'path':r['dataset']+'/'+r['caseId'],'metrics':r} for r in rows]
    payload=json.dumps(entries).replace('</','<\\/')
    (output/'index.html').write_text('''<!doctype html><meta charset="utf-8"><title>Local background inpainting</title><style>body{font:15px system-ui;margin:20px;background:#eee}button,select{padding:8px;margin:5px}img{max-width:100%}pre{white-space:pre-wrap}</style><h1>Local background inpainting</h1><p>Current-frame pixels inside the yellow mask never fit/select the correction. Empty cases measure actual hidden pixels; ball cases use frozen geometry, exposure and brightness. Blue=prediction darker than measurement; red=prediction brighter. Fixed scales across all cases. No new trajectory optimization.</p><button id="prev">Previous</button><select id="case"></select><button id="next">Next</button><select id="layer"><option value="diagnostics.jpg">12-panel diagnostic</option><option value="observed.png">Observed patch / hole</option><option value="temporal.png">Temporal background</option><option value="corrected.png">Corrected background</option><option value="annulus.png">Hole and fit annulus</option><option value="correction.png">Selected correction (+/-3 Y)</option><option value="before.png">Residual before (+/-60 Y)</option><option value="after.png">Residual after (+/-60 Y)</option></select><p><a id="arrays">Float arrays</a> · <a id="meta">Fit metadata</a> · <a href="README.md">Report</a></p><img id="image"><pre id="metrics"></pre><script>const data=PAYLOAD,select=document.getElementById('case'),layer=document.getElementById('layer');data.forEach((e,i)=>{let o=document.createElement('option');o.value=i;o.textContent=e.label;select.append(o)});function show(){let e=data[+select.value];document.getElementById('image').src=e.path+'/'+layer.value;document.getElementById('metrics').textContent=JSON.stringify(e.metrics,null,2);document.getElementById('arrays').href=e.path+'/arrays.npz';document.getElementById('meta').href=e.path+'/metadata.json';location.hash=e.path}function move(d){select.value=Math.max(0,Math.min(data.length-1,+select.value+d));show()}select.onchange=layer.onchange=show;document.getElementById('prev').onclick=()=>move(-1);document.getElementById('next').onclick=()=>move(1);document.addEventListener('keydown',e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();move(e.key==='ArrowRight'?1:-1)}});const start=data.findIndex(e=>e.path===location.hash.slice(1));select.value=start>=0?start:0;show()</script>'''.replace('PAYLOAD',payload))


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',type=Path,default=ROOT/'artifacts/camera-pipeline/background-verification-20261117');p.add_argument('--output',type=Path,required=True);p.add_argument('--datasets',nargs='+',default=['fast4ms','slow4ms','slow3ms','slow1ms']);a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False);rows=[]
    for dataset in a.datasets:
        frame_dir=a.source/'per-frame'/dataset;manifest=json.loads((frame_dir/'manifest.json').read_text());evaluation=Path(manifest['evaluation'])
        report=json.loads((evaluation/'summary.json').read_text());model=Background.load(evaluation/'background-model.npz');radiance=np.array(report['radiance']['blur'])
        source_states=Path(manifest['fit']).parent/'review-final/frame-states.jsonl';times=np.array([json.loads(s)['timeSeconds'] for s in source_states.read_text().splitlines()])
        training_times=times[report['backgroundTrainingFrames']]
        valid_frames=[e for e in manifest['frames'] if e['metrics']['final']['modelAvailable']]
        reference=[]
        for e in valid_frames:
            with np.load(frame_dir/e['directory']/'arrays.npz') as saved:points=saved['finalExposureProjected']
            if len(points) and all(35<p[0]-p[2]/2 and p[0]+p[2]/2<1245 and 35<p[1]-p[2]/2 and p[1]+p[2]/2<685 for p in points):reference.append(points)
        if not reference:raise ValueError('No fully supported empty-control footprint')
        references=[reference[i] for i in np.linspace(0,len(reference)-1,min(6,len(reference)),dtype=int)]
        dest=a.output/dataset;dest.mkdir();before=len(rows)
        for e in manifest['frames']:
            control=e['kind']=='empty-control'
            if not control and not e['metrics']['final']['modelAvailable']:continue
            image=cv2.imread(str(frame_dir/e['directory']/'observed.png'),cv2.IMREAD_GRAYSCALE)
            if image is None:raise ValueError('Missing source image')
            if control:positions=references
            else:
                with np.load(frame_dir/e['directory']/'arrays.npz') as saved:positions=[saved['finalExposureProjected']]
            for j,points in enumerate(positions):
                kind='empty' if control else 'ball';case_id=f"frame-{e['frame']:06d}-{'empty-'+str(j) if control else 'ball'}"
                info={'dataset':dataset,'frame':e['frame'],'timeSeconds':e['timeSeconds'],'caseId':case_id,'trajectorySupport':e['kind']=='trajectory-fit-support',
                      'appearanceTraining':'appearance training' in e['status'],'trainingTimes':training_times}
                r=case(image,model,points,e['timeSeconds'],radiance,kind,dest/case_id,info)
                if r is not None:rows.append(r)
                if control:
                    stress_id=case_id+'-stress';stress_info={**info,'caseId':stress_id}
                    r=case(image,model,points,e['timeSeconds'],radiance,'stress',dest/stress_id,stress_info)
                    if r is not None:rows.append(r)
        print(f'{dataset}: {len(rows)-before} cases',flush=True)
    results={}
    keys=['noneHoleMaeY','offsetHoleMaeY','planeHoleMaeY','selectedHoleMaeY','nonePhotometricRmseY','selectedPhotometricRmseY',
          'noneCenterErrorPx','selectedCenterErrorPx','selectedForegroundMassRatio','runtimeMs']
    for dataset in a.datasets:
        results[dataset]={}
        for kind in ['empty','stress','ball']:
            subset=[r for r in rows if r['dataset']==dataset and r['kind']==kind and (kind!='ball' or (r['trajectorySupport'] and not r['appearanceTraining'] and r['completeFootprint']))]
            results[dataset][kind]={'cases':len(subset),'selectedCounts':dict(Counter(r['selected'] for r in subset)),**{k:summary(subset,k) for k in keys}}
    (a.output/'summary.json').write_text(json.dumps({'results':results,'cases':rows,'constants':{'marginPx':12,'ringPx':12,'validationBlockPx':4,'maximumCorrectionY':40}},indent=2)+'\n')
    with (a.output/'metrics.csv').open('w') as f:
        keys=sorted(set().union(*(r.keys() for r in rows)));writer=csv.DictWriter(f,fieldnames=keys);writer.writeheader();writer.writerows(rows)
    write_gallery(a.output,rows)
    print(json.dumps(results),flush=True)


if __name__=='__main__':main()
