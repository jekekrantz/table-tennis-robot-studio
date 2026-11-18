#!/usr/bin/env python3
"""Matched-noise KPI for saved IMAGE+AUDIO fitted trajectories, never commands.

Each fitted ball frame defines its fixed exposure footprint + X pixels. The exact
same mask/coordinates are evaluated at all32 held-out empty timestamps of its
own clip. Each timestamp uses the same annulus-only local inpainting algorithm.
"""
import argparse,csv,json
from pathlib import Path
import cv2
import numpy as np
if __package__:
    from .trajectory_residual_kpi import score,compare
    from .local_background_inpainting import predict
    from .robust_background import Background
    from .ball_image_model import render,expected
    from .render_background_diagnostics import gray,signed_color,tile,write_image
else:
    from trajectory_residual_kpi import score,compare
    from local_background_inpainting import predict
    from robust_background import Background
    from ball_image_model import render,expected
    from render_background_diagnostics import gray,signed_color,tile,write_image

ROOT=Path(__file__).resolve().parent.parent


def gallery(root,rows):
    payload=json.dumps(rows).replace('</','<\\/')
    (root/'index.html').write_text('''<!doctype html><meta charset="utf-8"><title>Fitted trajectory residual KPI</title><style>body{font:15px system-ui;background:#eee;margin:20px}button,select{padding:8px;margin:5px}img{max-width:100%}pre{white-space:pre-wrap}</style><h1>Image+audio fitted trajectory: unexplained signal</h1><p>Fixed exposure footprint + X pixels. Predicted background plus fitted ball compared with32 empty timestamps at identical coordinates. No robot-command trajectory and no new optimization. Blue=prediction darker than image; red=prediction brighter. Arrow keys step between frames.</p><button id="prev">Previous</button><select id="frame"></select><button id="next">Next</button><select id="layer"><option value="diagnostics.jpg">Matched-noise diagnostic</option><option value="observed.png">Observed / footprint / KPI mask</option><option value="mask.png">Exact KPI mask</option><option value="residual-before.png">Residual before local correction</option><option value="residual-after.png">Residual after local correction</option><option value="noise-mean-absolute.png">Matched mean absolute empty residual</option><option value="excess-absolute.png">Absolute ball residual minus matched noise</option></select><p><a id="arrays">Float arrays</a> · <a id="controls">All matched control scores</a> · <a id="metadata">Frame metadata</a> · <a href="README.md">Report</a></p><img id="image"><pre id="numbers"></pre><script>const rows=PAYLOAD,s=document.getElementById('frame'),l=document.getElementById('layer');rows.forEach((r,i)=>{let o=document.createElement('option');o.value=i;o.textContent=`${r.dataset} / frame ${r.frame} / ${r.mainEvaluation?'held-out fit support':'diagnostic'}`;s.append(o)});function show(){let r=rows[+s.value],path=r.dataset+'/frame-'+String(r.frame).padStart(6,'0');document.getElementById('image').src=path+'/'+l.value;document.getElementById('arrays').href=path+'/arrays.npz';document.getElementById('controls').href=path+'/matched-empty.csv';document.getElementById('metadata').href=path+'/metadata.json';document.getElementById('numbers').textContent=JSON.stringify(r,null,2);location.hash=path}function move(d){s.value=Math.max(0,Math.min(rows.length-1,+s.value+d));show()}s.onchange=l.onchange=show;document.getElementById('prev').onclick=()=>move(-1);document.getElementById('next').onclick=()=>move(1);document.addEventListener('keydown',e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();move(e.key==='ArrowRight'?1:-1)}});const i=rows.findIndex(r=>r.dataset+'/frame-'+String(r.frame).padStart(6,'0')===location.hash.slice(1));s.value=i>=0?i:0;show()</script>'''.replace('PAYLOAD',payload))


def diagnostics(folder,image,background_before,background_after,pred_before,pred_after,alpha,mask,control_image,control_prediction,noise_map,metadata):
    folder.mkdir(exist_ok=True);observed=gray(image)
    for shape,color in [(mask,(0,230,230)),(alpha>.005,(220,200,0))]:
        contours,_=cv2.findContours(shape.astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE);cv2.drawContours(observed,contours,-1,color,1)
    before=pred_before-image;after=pred_after-image
    masked=lambda a:np.where(mask,a,0)
    excess=abs(after)-noise_map
    panels=[(observed,'Observed: cyan ball footprint; yellow KPI mask'),(gray(pred_after),'Corrected background + fitted ball'),
            (signed_color(masked(after)),'Fitted-ball residual in mask (+/-60 Y)'),(gray(mask*255),'Exact fixed evaluation mask'),
            (gray(control_image),'Representative matched EMPTY image'),(gray(control_prediction),'Its annulus-corrected background'),
            (signed_color(masked(control_prediction-control_image)),'Matched empty residual (+/-60 Y)'),(signed_color(masked(excess),20),'Abs ball residual - mean noise (+/-20 Y)')]
    montage=np.vstack([np.hstack([tile(*p) for p in panels[s:s+4]]) for s in [0,4]])
    header=np.full((80,montage.shape[1],3),245,np.uint8);after_score=metadata['after'];noise=metadata['afterMatchedNoise']
    strings=[f"{metadata['dataset']} frame {metadata['frame']} | FITTED IMAGE+AUDIO trajectory | X={metadata['marginPx']}px | {after_score['pixels']} pixels",
             f"Sum abs residual: before {metadata['before']['sumAbsY']:.1f} -> after {after_score['sumAbsY']:.1f} Y*px | empty mean {noise['noiseMeanSumAbsY']:.1f} (p95 {noise['noiseP95SumAbsY']:.1f})",
             f"Ratio to matched empty baseline: {noise['ratioToNoise']:.3f} | excess {noise['excessSumAbsY']:.1f} Y*px | {'MAIN held-out support' if metadata['mainEvaluation'] else 'diagnostic / outside main evaluation'}"]
    for j,text in enumerate(strings):cv2.putText(header,text,(8,20+25*j),cv2.FONT_HERSHEY_SIMPLEX,.46,(10,10,10),1)
    write_image(folder/'diagnostics.jpg',np.vstack([header,montage]))
    for name,img in [('observed.png',observed),('mask.png',gray(mask*255)),('residual-before.png',signed_color(masked(before))),
                     ('residual-after.png',signed_color(masked(after))),('noise-mean-absolute.png',gray(masked(noise_map)*20)),('excess-absolute.png',signed_color(masked(excess),20))]:write_image(folder/name,img)
    return before,after


def write_outputs(output,rows):
    fields=['dataset','frame','timeSeconds','mainEvaluation','heldOutFitSupport','maskClippedByImage','maskPixels','beforeSumAbsY','afterSumAbsY','noiseMeanSumAbsY','noiseP95SumAbsY','excessSumAbsY','ratioToNoise','afterMaeY','noiseMeanMaeY']
    with (output/'frame-metrics.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for r in rows:
            writer.writerow({**{k:r[k] for k in ['dataset','frame','timeSeconds','mainEvaluation','heldOutFitSupport','maskClippedByImage']},'maskPixels':r['after']['pixels'],
                'beforeSumAbsY':r['before']['sumAbsY'],'afterSumAbsY':r['after']['sumAbsY'],
                **{k:r['afterMatchedNoise'][k] for k in ['noiseMeanSumAbsY','noiseP95SumAbsY','excessSumAbsY','ratioToNoise','noiseMeanMaeY']},'afterMaeY':r['after']['maeY']})
    gallery(output,rows)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,default=ROOT/'artifacts/camera-pipeline/background-verification-20261117')
    p.add_argument('--local-results',type=Path,default=ROOT/'artifacts/camera-pipeline/local-inpainting-20261117')
    p.add_argument('--output',type=Path,required=True);p.add_argument('--margin-px',type=int,default=12)
    p.add_argument('--datasets',nargs='+',default=['fast4ms','slow4ms','slow3ms','slow1ms']);a=p.parse_args()
    if a.margin_px<0:raise ValueError('Nonnegative margin required')
    a.output.mkdir(parents=True,exist_ok=False);local=json.loads((a.local_results/'summary.json').read_text());rows=[];provenance={};controls_total=0
    for dataset in a.datasets:
        frame_dir=a.source/'per-frame'/dataset;manifest=json.loads((frame_dir/'manifest.json').read_text());evaluation=Path(manifest['evaluation'])
        fit=json.loads(Path(manifest['fit']).read_text())
        if not fit.get('audioBounceConstraint'):raise ValueError('Expected saved image+audio fitted trajectory')
        report=json.loads((evaluation/'summary.json').read_text());model=Background.load(evaluation/'background-model.npz');radiance=np.array(report['radiance']['blur'])
        controls={i:cv2.imread(str(frame_dir/f'frame-{i:06d}'/'observed.png'),cv2.IMREAD_GRAYSCALE) for i in report['emptyTestFrames']}
        if len(controls)!=32 or any(im is None for im in controls.values()):raise ValueError('Missing matched empty images')
        if set(controls)&(set(report['backgroundTrainingFrames'])|set(report['frequencySelectionFrames'])):raise ValueError('Noise control leakage into temporal fit')
        states=Path(manifest['fit']).parent/'review-final/frame-states.jsonl';times=np.array([json.loads(s)['timeSeconds'] for s in states.read_text().splitlines()])
        provenance[dataset]={'fit':manifest['fit'],'trajectorySource':'directFit.parameters (retained image+audio fit)','parameters':fit['directFit']['parameters'],
                             'exposureMs':report['exposureMs'],'radiance':radiance.tolist(),'matchedEmptyFrames':list(controls)}
        subset=[r for r in local['cases'] if r['dataset']==dataset and r['kind']=='ball'];dest=a.output/dataset;dest.mkdir()
        for index,r in enumerate(subset):
            frame=r['frame'];original_meta=json.loads((frame_dir/f'frame-{frame:06d}'/'metadata.json').read_text())
            if original_meta['parameters']['final']!=fit['directFit']['parameters']:raise ValueError('Cached trajectory is not the retained image+audio fitted trajectory')
            with np.load(frame_dir/f'frame-{frame:06d}'/'arrays.npz',allow_pickle=False) as saved:points=saved['finalExposureProjected']
            full=cv2.imread(str(frame_dir/f'frame-{frame:06d}'/'observed.png'),cv2.IMREAD_GRAYSCALE);h,w=full.shape
            extent=np.array([[p[0]-p[2]/2,p[1]-p[2]/2,p[0]+p[2]/2,p[1]+p[2]/2] for p in points]);padding=a.margin_px+12+8
            roi=(max(0,int(np.floor(extent[:,0].min()))-padding),max(0,int(np.floor(extent[:,1].min()))-padding),
                 min(w,int(np.ceil(extent[:,2].max()))+padding+1),min(h,int(np.ceil(extent[:,3].max()))+padding+1))
            x0,y0,x1,y1=roi;image=full[y0:y1,x0:x1].astype(float);bg,var,valid=model.predict(times[frame],roi)
            alpha,shade=render(points,roi);footprint=alpha>.005
            predicted=predict(image,bg,var,valid,footprint,margin_px=a.margin_px)
            mask=predicted.hole&valid
            if np.any(predicted.ring&mask):raise ValueError('Evaluation pixels entered correction fit')
            before_prediction=expected(bg,alpha,shade,radiance);after_prediction=expected(predicted.backgrounds[predicted.selected],alpha,shade,radiance)
            before=score(before_prediction,image,mask);after=score(after_prediction,image,mask)
            matched=[];absolute_maps=[];representatives=[]
            for empty_frame,empty_image in controls.items():
                measured=empty_image[y0:y1,x0:x1].astype(float);empty_bg,empty_var,empty_valid=model.predict(times[empty_frame],roi)
                corrected=predict(measured,empty_bg,empty_var,empty_valid,footprint,margin_px=a.margin_px)
                if not np.array_equal(mask,corrected.hole&empty_valid):raise ValueError('Matched mask changed')
                empty_prediction=corrected.backgrounds[corrected.selected]
                b=score(empty_bg,measured,mask);c=score(empty_prediction,measured,mask)
                matched.append({'frame':empty_frame,'timeSeconds':float(times[empty_frame]),'pixels':c['pixels'],'beforeSumAbsY':b['sumAbsY'],
                                'afterSumAbsY':c['sumAbsY'],'beforeMaeY':b['maeY'],'afterMaeY':c['maeY'],'selected':corrected.selected})
                absolute_maps.append(abs(empty_prediction-measured));representatives.append((measured,empty_prediction))
            controls_total+=len(matched)
            before_controls=[{'pixels':m['pixels'],'sumAbsY':m['beforeSumAbsY']} for m in matched]
            after_controls=[{'pixels':m['pixels'],'sumAbsY':m['afterSumAbsY']} for m in matched]
            before_noise=compare(before,before_controls);after_noise=compare(after,after_controls)
            eligible=bool(r['trajectorySupport'] and not r['appearanceTraining'] and r['completeFootprint'])
            clipped=bool((x0==0 and mask[:,0].any()) or (y0==0 and mask[0,:].any()) or (x1==w and mask[:,-1].any()) or (y1==h and mask[-1,:].any()))
            metadata={'dataset':dataset,'frame':frame,'timeSeconds':float(times[frame]),'marginPx':a.margin_px,'roi':list(roi),'imageShape':[h,w],
                      'mainEvaluation':eligible and not clipped,'heldOutFitSupport':eligible,'maskClippedByImage':clipped,
                      'trajectorySupport':r['trajectorySupport'],'appearanceTraining':r['appearanceTraining'],'completeFootprint':r['completeFootprint'],
                      'selectedCorrection':predicted.selected,'before':before,'after':after,'beforeMatchedNoise':before_noise,'afterMatchedNoise':after_noise,
                      'maskDefinition':'fitted exposure alpha >0.005, elliptical dilation X pixels, clipped to image/valid background; frozen for all controls',
                      'fit':manifest['fit'],'trajectoryParameterKey':'directFit.parameters','correctionFit':predicted.diagnostics}
            mean_map=np.mean(absolute_maps,axis=0);representative=int(np.argmin(abs(np.array([m['afterSumAbsY'] for m in matched])-after_noise['noiseMeanSumAbsY'])))
            folder=dest/f'frame-{frame:06d}';before_residual,after_residual=diagnostics(folder,image,bg,predicted.backgrounds[predicted.selected],before_prediction,after_prediction,alpha,mask,*representatives[representative],mean_map,metadata)
            np.savez_compressed(folder/'arrays.npz',observedY=image,mask=mask,annulus=predicted.ring,roi=np.array(roi),alpha=alpha,
                temporalBackgroundY=bg,correctedBackgroundY=predicted.backgrounds[predicted.selected],predictionBeforeY=before_prediction,predictionAfterY=after_prediction,
                residualBeforeY=before_residual,residualAfterY=after_residual,matchedMeanAbsY=mean_map,matchedStdAbsY=np.std(absolute_maps,axis=0,ddof=1),
                matchedEmptyFrames=np.array(list(controls)),matchedBeforeSums=np.array([m['beforeSumAbsY'] for m in matched]),matchedAfterSums=np.array([m['afterSumAbsY'] for m in matched]),
                fittedExposureProjected=points,representativeEmptyObservedY=representatives[representative][0],representativeEmptyPredictionY=representatives[representative][1])
            with (folder/'matched-empty.csv').open('w') as f:writer=csv.DictWriter(f,fieldnames=list(matched[0]));writer.writeheader();writer.writerows(matched)
            (folder/'metadata.json').write_text(json.dumps(metadata,indent=2)+'\n');rows.append(metadata)
            if (index+1)%50==0:print(f'{dataset}: {index+1}/{len(subset)} fitted frames, each with32 matched empty controls',flush=True)
        print(f'{dataset}: complete ({len(subset)} fitted frames)',flush=True)
    (a.output/'results.json').write_text(json.dumps({'frames':rows,'provenance':provenance,'marginPx':a.margin_px,'matchedComparisons':controls_total},indent=2)+'\n')
    write_outputs(a.output,rows);print(f'Completed {len(rows)} fitted frames / {controls_total} matched controls',flush=True)


if __name__=='__main__':main()
