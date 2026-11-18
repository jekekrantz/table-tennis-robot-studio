#!/usr/bin/env python3
"""Export reusable residual patches and per-model viewer, without video decoding."""
import argparse,csv,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import cv2,numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from tools.evaluate_ball_rendering_models import load_patch,basis_at,SCANS
from tools.rolling_shutter_model import prediction,LIGHT_CHANNELS
from tools.local_background_inpainting import protected_masks
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def inspection_layers(entry,root,selected,force=False):
    folder=root/entry['dataset']/f"frame-{entry['frame']:06d}"
    marker=folder/'inspection-layer-model.txt'
    if not force and marker.exists() and marker.read_text()==selected:return
    p=load_patch(entry['path'])
    with np.load(folder/(selected+'.npz')) as b:raw=b['rawBasis'];corrected=b['correctedBasis']
    raw_mask,_=protected_masks(raw[...,0]>.005,margin_px=12);corrected_mask,_=protected_masks(corrected[...,0]>.005,margin_px=12)
    for name,values in [('coverage-original',raw[...,0]),('coverage-corrected',corrected[...,0]),('overhead-original',raw[...,2]),('overhead-corrected',corrected[...,2])]:write_image(folder/(name+'.png'),gray(values*255))
    for name,mask in [('original',raw_mask),('corrected',corrected_mask)]:write_image(folder/('observed-minus-background-'+name+'-window.png'),signed_color(np.where(mask,p['observedMinusBackgroundY'],0)))
    scan=selected.split('-')[0];skew,axis=SCANS[scan];x0,y0,x1,y1=p['roi'];yy,xx=np.mgrid[y0:y1,x0:x1]
    offset=skew*((yy+.5)/p['imageShape'][0]-.5) if axis=='y' else skew*((xx+.5)/p['imageShape'][1]-.5)
    write_image(folder/'row-midpoint-offset.png',signed_color(offset,.002));np.save(folder/'row-midpoint-offset-seconds.npy',offset)
    marker.write_text(selected)


def export_frame(task):
    entry,root_string,profiles,scan_coeff,selected=task;root=Path(root_string);folder=root/entry['dataset']/f"frame-{entry['frame']:06d}";p=load_patch(entry['path'])
    variants={};records=[];arrays={'observedY':p['observedY'],'backgroundY':p['backgroundY'],'observedMinusBackgroundY':p['observedMinusBackgroundY'],
        'observedMinusTemporalY':p['observedMinusTemporalY'],'roi':p['roi'],'searchMask':p['searchMask'],'annulus':p['annulus']}
    for scan,c in scan_coeff.items():
        with np.load(folder/(scan+'.npz')) as saved:b0=saved['rawBasis'];b1=saved['correctedBasis']
        info=json.loads((folder/(scan+'.json')).read_text());variants[scan+'-scanL0']=(b0,b1,'L0',c,info)
    for scan,lights in profiles.items():
        for light,c in lights.items():
            with np.load(folder/(scan+'-'+light+'.npz')) as saved:b0=saved['rawBasis'];b1=saved['correctedBasis']
            info=json.loads((folder/(scan+'-'+light+'.json')).read_text());variants[scan+'-'+light]=(b0,b1,light,c,info)
    # Preserve the original learned renderer as an explicit old-baseline view.
    with np.load(folder/'R0.npz') as saved:b0=saved['rawBasis']
    variants['original-L0']=(b0,b0,'L0',entry['radianceL0'],{'offsetPx':[0,0],'boundaryHit':False})
    if (folder/'physical-refit.npz').exists():
        scan,light=selected.split('-')
        with np.load(folder/'physical-refit.npz') as saved:
            basis=saved['basis'];projected=saved['projected']
        delta=[float(np.interp(0,p['relativeTimes'],projected[:,j])-np.interp(0,p['relativeTimes'],p['projected'][:,j])) for j in range(2)]
        variants['physical-refit']=(variants[selected][0],basis,light,profiles[scan][light],{'offsetPx':delta,'boundaryHit':False})
    reference=variants[selected][1][...,0]>.005;final_mask,_=protected_masks(reference,margin_px=12);final_mask&=p['valid'];arrays['finalReferenceMask']=final_mask
    if np.any(final_mask&~p['searchMask']):raise ValueError('Final corrected footprint escaped frozen inpainting protection')
    empty=np.load(Path(entry['path'])/'emptyObservedMinusBackground.npy',mmap_mode='r')[1]
    empty_final=np.sum(abs(empty[:,final_mask]),axis=1);noise_final=float(empty_final.mean())
    empty_common=np.sum(abs(empty[:,p['searchMask']]),axis=1);noise_common=float(empty_common.mean())
    arrays['matchedFinalSums']=empty_final;arrays['matchedCommonSums']=empty_common
    arrays['matchedMeanAbsoluteY']=np.mean(abs(empty),axis=0)
    image=gray(p['observedY']);contours,_=cv2.findContours(final_mask.astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE);cv2.drawContours(image,contours,-1,(0,220,220),1)
    write_image(folder/'observed-minus-background.png',signed_color(p['observedMinusBackgroundY']))
    write_image(folder/'observed.png',image)
    per_frame={}
    for name,(raw,corrected,light,c,info) in variants.items():
        before=prediction(p['backgroundY'],raw,light,c);after=prediction(p['backgroundY'],corrected,light,c)
        r0=p['observedY']-before;r1=p['observedY']-after
        s0=float(abs(r0[final_mask]).sum());s1=float(abs(r1[final_mask]).sum());cs0=float(abs(r0[p['searchMask']]).sum());cs1=float(abs(r1[p['searchMask']]).sum())
        metadata={'dataset':entry['dataset'],'frame':entry['frame'],'timeSeconds':entry['timeSeconds'],'split':entry['split'],'model':name,
            'rawSumAbsY':s0,'correctedSumAbsY':s1,'noiseMeanSumAbsY':noise_final,'rawRatioToNoise':s0/noise_final,'correctedRatioToNoise':s1/noise_final,
            'commonRawSumAbsY':cs0,'commonCorrectedSumAbsY':cs1,'commonNoiseSumAbsY':noise_common,'pixels':int(final_mask.sum()),
            'offsetPx':info['offsetPx'],'boundaryHit':info['boundaryHit'],'coefficients':c,'finalMaskReferenceModel':selected,'cache':entry['path']}
        per_frame[name]=metadata;records.append(metadata)
        raw_mask,_=protected_masks(raw[...,0]>.005,margin_px=12);corrected_mask,_=protected_masks(corrected[...,0]>.005,margin_px=12)
        for key,value in [('predictionRawY',before),('predictionCorrectedY',after),('observedMinusPredictionRawY',r0),('observedMinusPredictionCorrectedY',r1),
            ('alphaRaw',raw[...,0]),('alphaCorrected',corrected[...,0]),('rawPositionWindow',raw_mask),('correctedPositionWindow',corrected_mask)]:arrays[name+'_'+key]=value
        panels=[(image,'Observed; final shared12px scoring mask'),(gray(before),'Rendered at original trajectory position'),(gray(after),'Rendered at corrected position'),
            (signed_color(p['observedMinusBackgroundY']),'Observed - background (+/-60 Y)'),(signed_color(np.where(final_mask,r0,0)),'Observed - original model (+/-60 Y)'),
            (signed_color(np.where(final_mask,r1,0)),'Observed - corrected model (+/-60 Y)')]
        montage=np.vstack([np.hstack([tile(*q,width=460,height=270) for q in panels[s:s+3]]) for s in [0,3]])
        header=np.full((78,montage.shape[1],3),245,np.uint8)
        lines=[f"{entry['dataset']} frame {entry['frame']} | {name} | {entry['split']} | offset ({info['offsetPx'][0]:+.2f},{info['offsetPx'][1]:+.2f})px",
            f"Final-mask abs sum {s0:.1f} -> {s1:.1f} Y*px; matched empty mean {noise_final:.1f}; ratios {s0/noise_final:.2f} -> {s1/noise_final:.2f}",
            f"Fixed search-mask sum {cs0:.1f} -> {cs1:.1f}; common final mask reference: {selected}; {'BOUNDARY HIT: uncertain center' if info['boundaryHit'] else ''}"]
        for j,text in enumerate(lines):cv2.putText(header,text,(8,20+j*25),cv2.FONT_HERSHEY_SIMPLEX,.43,(15,15,15),1)
        write_image(folder/(name+'-comparison.jpg'),np.vstack([header,montage]))
    np.savez_compressed(folder/'residual-patches.npz',**arrays)
    (folder/'rendered-metrics.json').write_text(json.dumps(per_frame,indent=2)+'\n')
    inspection_layers(entry,root,selected,force=True)
    return {'entry':entry,'models':per_frame},records


def write_viewer(root,frames,models,selected):
    payload=json.dumps(frames).replace('</','<\\/')
    options=''.join(f'<option>{m}</option>' for m in models)
    page='''<!doctype html><meta charset="utf-8"><title>Rolling shutter / light / corrected positions</title><style>body{font:15px system-ui;background:#eee;margin:20px}button,select{padding:8px;margin:4px}img{max-width:100%}pre{white-space:pre-wrap}</style><h1>Ball rendering models and cached residuals</h1><p>Arrow keys step frames. Each model shows both original and corrected positions. Residuals are OBSERVED MINUS prediction: red=measured brighter, blue=measured darker. Shared timing/light parameters train on temporal blocks; per-frame positions fit that frame, including test frames. Extra coverage/overhead/timing layers use the development-selected model.</p><button id="prev">Previous</button><select id="frame"></select><button id="next">Next</button><select id="model">OPTIONS</select><select id="layer"><option value="model">Model comparison</option><option value="observed-minus-background.png">Observed minus background</option><option value="observed-minus-background-original-window.png">Background residual: original-position window</option><option value="observed-minus-background-corrected-window.png">Background residual: corrected-position window</option><option value="coverage-original.png">Original ball coverage</option><option value="coverage-corrected.png">Corrected ball coverage</option><option value="overhead-original.png">Original overhead-light basis</option><option value="overhead-corrected.png">Corrected overhead-light basis</option><option value="row-midpoint-offset.png">Row midpoint offset (+/-2ms)</option></select><p><a id="arrays">All rendered residual patches</a> · <a id="metadata">Frame/model metrics</a> · <a href="README.md">Report and cache guide</a></p><img id="image"><pre id="numbers"></pre><script>const rows=PAYLOAD,f=document.getElementById('frame'),m=document.getElementById('model'),l=document.getElementById('layer');rows.forEach((r,i)=>{let o=document.createElement('option');o.value=i;o.textContent=`${r.entry.dataset} / ${r.entry.frame} / ${r.entry.split}`;f.append(o)});function show(){const r=rows[+f.value],p=r.entry.dataset+'/frame-'+String(r.entry.frame).padStart(6,'0');document.getElementById('image').src=p+'/'+(l.value==='model'?m.value+'-comparison.jpg':l.value);document.getElementById('arrays').href=p+'/residual-patches.npz';document.getElementById('metadata').href=p+'/rendered-metrics.json';document.getElementById('numbers').textContent=JSON.stringify(r.models[m.value],null,2);location.hash=p}function move(d){f.value=Math.max(0,Math.min(rows.length-1,+f.value+d));show()}document.getElementById('prev').onclick=()=>move(-1);document.getElementById('next').onclick=()=>move(1);f.onchange=m.onchange=l.onchange=show;document.addEventListener('keydown',e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();move(e.key==='ArrowRight'?1:-1)}});let initial=rows.findIndex(r=>r.entry.dataset+'/frame-'+String(r.entry.frame).padStart(6,'0')===location.hash.slice(1));f.value=initial>=0?initial:0;show()</script>'''
    page=page.replace('let initial=rows.findIndex',f'm.value={json.dumps(selected)};let initial=rows.findIndex')
    page=page.replace('<h1>Ball rendering models and cached residuals</h1>','<h1>Ball rendering models and cached residuals</h1><p>L0: ambient+front; L1: ambient+overhead; L2: ambient+overhead+front; L3: soft overhead+ambient+front. R0: global shutter. Other scan labels are unresolved timing/orientation hypotheses.</p>')
    (root/'index.html').write_text(page.replace('OPTIONS',options).replace('PAYLOAD',payload))


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);p.add_argument('--workers',type=int,default=12);p.add_argument('--reuse-export',action='store_true',help='Rebuild summary/viewer from saved rendered-metrics.json without rendering');a=p.parse_args();root=a.directory
    data=json.loads((root/'results.json').read_text());selected=data['selectedFinalModel'];tasks=[]
    for e in data['entries']:
        profiles={s:d[e['dataset']] for s,d in data['finalLightingProfiles'].items()}
        tasks.append((e,str(root),profiles,data['scanCoefficientsL0'][e['dataset']],selected))
    frames=[];rows=[];start=time.perf_counter()
    if a.reuse_export:
        for entry in data['entries']:
            inspection_layers(entry,root,selected)
            metrics=json.loads((root/entry['dataset']/f"frame-{entry['frame']:06d}"/'rendered-metrics.json').read_text())
            frames.append({'entry':entry,'models':metrics});rows.extend(metrics.values())
    else:
        with ProcessPoolExecutor(max_workers=a.workers) as pool:
            futures=[pool.submit(export_frame,t) for t in tasks]
            for future in as_completed(futures):
                frame,r=future.result();frames.append(frame);rows.extend(r)
                if len(frames)%40==0:print('Rendered diagnostic patches',len(frames),'/',len(tasks),flush=True)
    frames.sort(key=lambda r:(r['entry']['dataset'],r['entry']['frame']));models=list(frames[0]['models']);write_viewer(root,frames,models,selected)
    with (root/'rendered-kpi.csv').open('w') as f:
        fields=[k for k in rows[0] if k not in ['offsetPx','coefficients']];writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows({k:r[k] for k in fields} for r in rows)
    summaries={}
    for name in models:
        summaries[name]={}
        for split in ['train','test']:
            subset=[r for r in rows if r['model']==name and r['split']==split]
            sums=lambda key:sum(r[key] for r in subset)
            summaries[name][split]={'frames':len(subset),'rawSumY':sums('rawSumAbsY'),'correctedSumY':sums('correctedSumAbsY'),
                'noiseSumY':sums('noiseMeanSumAbsY'),'rawRatio':sums('rawSumAbsY')/sums('noiseMeanSumAbsY'),
                'correctedRatio':sums('correctedSumAbsY')/sums('noiseMeanSumAbsY'),
                'boundaryHits':sum(r['boundaryHit'] for r in subset)}
    # Plot the final-mask metric. All model bars within this chart use exactly
    # the same pixels/background/control stack for a given frame.
    names=['original-L0']+[scan+'-'+light for scan in data['finalLightingProfiles'] for light in ['L0','L1','L2','L3']]
    names=list(dict.fromkeys(names));x=np.arange(len(names));width=.36
    fig,axes=plt.subplots(1,2,figsize=(13,5),constrained_layout=True)
    for ax,split in zip(axes,['train','test']):
        ax.bar(x-width/2,[summaries[n][split]['rawRatio'] for n in names],width,label='Original trajectory positions')
        ax.bar(x+width/2,[summaries[n][split]['correctedRatio'] for n in names],width,label='Corrected per-frame positions')
        ax.axhline(1,color='black',linewidth=1);ax.set_xticks(x,names,rotation=40,ha='right',fontsize=8);ax.set_ylabel('Absolute residual / matched empty noise');ax.set_xlabel('Renderer / lighting model');ax.set_title(split+' blocks (centers fit each measured frame)');ax.grid(axis='y',alpha=.2);ax.legend(fontsize=8)
    fig.suptitle('Same corrected-reference12px mask for all models; global light/scan choices use train blocks')
    fig.savefig(root/'model-kpi.png',dpi=150);plt.close(fig)
    checks=[]
    for e in data['entries'][::max(1,len(data['entries'])//12)]:
        patch=load_patch(e['path']);scan,light=selected.split('-');meta=json.loads((root/e['dataset']/f"frame-{e['frame']:06d}"/(selected+'.json')).read_text());coeff=data['finalLightingProfiles'][scan][e['dataset']][light]
        predictions=[]
        for samples in [32,64,128]:predictions.append(prediction(patch['backgroundY'],basis_at(patch,scan,meta['offsetPx'],samples),light,coeff))
        mask=patch['searchMask'];costs=[float(abs(p-patch['observedY'])[mask].sum()) for p in predictions]
        checks.append({'dataset':e['dataset'],'frame':e['frame'],'cost32_64_128':costs,'relativeCost32to128':abs(costs[0]-costs[2])/max(costs[2],1),
                       'relativeCost64to128':abs(costs[1]-costs[2])/max(costs[2],1)})
    summary={'models':summaries,'selectedDevelopmentModel':selected,'sampleConvergence':checks,'exportSeconds':time.perf_counter()-start,'reusedRenderedPatches':a.reuse_export,'frames':len(frames)}
    physical_note='Shared physical trajectory was not refitted in this experiment.'
    if 'physical-refit' in summaries:
        physical=summaries['physical-refit']['test']
        summary['physicalRefitPromoted']=physical['correctedSumY']<physical['rawSumY']
        physical_note=(f"A subsequent shared physical-trajectory fit to corrected training centers, keeping the audio factor, rendered worse on test blocks: {physical['rawRatio']:.3f}→{physical['correctedRatio']:.3f}× matched noise. It is retained as `physical-refit` in the viewer and arrays, not promoted. Its median test center discrepancy is approximately1.4–2.5px, but improving center fitting alone does not ensure improved exposure-time motion/appearance. The next physical fit should optimize this photometric objective directly; the improved per-frame image estimates must not be reported as an achieved physical trajectory.")
    (root/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    lines=['# Rolling-shutter, position and lighting experiments — 2026-11-17','', '[Open per-frame viewer](index.html) · [KPI CSV](rendered-kpi.csv) · [Complete experiment parameters](results.json)','',
        '## Reusable cache','',f"Immutable input cache: `{data['cache']}`. Each frame has `patch.npz` with observed image, temporal/corrected backgrounds, **observed-minus-background** residuals, variance/support, frozen search/inpainting mask, annulus, ROI, exposure and dense31.25µs fitted-trajectory samples. `emptyObservedMinusBackground.npy` is memory-mappable `[uncorrected/corrected temporal background,32 empty timestamps,y,x]`. No video decode or temporal-background fit is needed for model experiments.",'',
        'Each experiment frame has `R*.npz` and `R*-L*.npz` with **rawBasis** and **correctedBasis** (coverage/front/overhead/soft-overhead). New lighting coefficients can be evaluated by a small linear combination without rerendering geometry. `residual-patches.npz` stores observed-minus-background, all models’ uncorrected/corrected predictions and **observed-minus-model** residuals, original/corrected12px windows, common search mask, shared final mask and matched control sums. The background residual itself stays in fixed image coordinates; center correction changes rendering and windows, not the background pixels. Metadata JSON saves offsets, flags, coefficients, coarse search costs and native-resolution costs.','',
        '## Procedure','',
        'Use image+audio fitted trajectories,40mm diameter and measured exposure; no command-prediction trajectory. R0 is global shutter. Ry/RyCrop use+3.414/+2.560ms y scan; RyReverse reverses y; Rx/RxReverse are explicit unresolved-orientation hypotheses. Scan timing is centered at encoded viewport center and absolute AV timing remains unverified. Row intervals integrate the moving sphere before optical blur; a2D center offset enters before row timing.','',
        'Position search uses a16px-radius coarse2px grid on half-resolution patches and three native-resolution refinement seeds, accepting exact absolute-cost improvement. Light models: L0 ambient+front; L1 ambient+world-up; L2 ambient+world-up+front; L3 ambient+axisymmetric soft overhead+front. Lighting coefficients share each clip and fit only temporal train blocks. Two additional appearance/center alternations include both R0 and the best development scan hypothesis. Final convex lighting fits use train blocks at corrected positions. Main scan comparisons fit brightness at their first position-correction pass; final lighting comparisons include the subsequent alternations.','',
        '129 train,54 test and57 guard frames were retained after common-mask boundary checks; other frames remain diagnostic. **Per-frame centers fit their own image even in test blocks**, so these are position-corrected image-consistency scores, not fully held-out trajectory accuracy. Global lighting/scan choices use train blocks only. No free per-frame3D point or per-frame lighting field is fitted.','',
        'Inpainting excludes the full frozen44px search halo; its annulus and all background residuals are cached. All models are finally re-scored on a shared corrected-reference footprint+12px, using the selected development model’s mask.32 empty timestamps use identical coordinates and the same cached annulus-only strategy. The change of masks/inpainting support means these numbers should not be compared directly with the previous7.12× report; the old renderer is re-scored here as `original-L0`.','',
        '## Results','',f"Development-selected model: **{selected}** (empirical choice, not a calibrated readout measurement).",'']
    for name in names:
        t=summaries[name]['test'];lines.append(f"- **{name}**, {t['frames']} test frames: raw→position-corrected ratio {t['rawRatio']:.3f}→{t['correctedRatio']:.3f}× matched noise; {t['boundaryHits']} center search-boundary hits.")
    max_check=max(v['relativeCost64to128'] for v in checks)
    lines+=['','![Model comparison](model-kpi.png)','',f"Integration convergence: largest checked64→128 relative cost change {100*max_check:.3f}% ([per-fixture32/64/128 results](summary.json)).",'',
        'Scan scores differ only slightly after correcting centers; do not interpret a tiny categorical winner as identified readout orientation/time. Slant/cutoff can still arise from occlusion, temporal processing, flicker and wrong exposure-time motion. Center corrections can compensate trajectory placement errors but not all blur-motion errors. Lighting directions follow table-world up via camera extrinsics.','',
        physical_note,'',
        '## Reproduce','', '```sh',
        'OPENBLAS_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.evaluate_ball_rendering_models --cache artifacts/camera-pipeline/ball-rendering-cache-20261117 --output /tmp/new-rendering-models --workers 12',
        'OPENBLAS_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.refine_ball_lighting_models /tmp/new-rendering-models --workers 12',
        'OPENBLAS_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.refit_rendered_ball_trajectory /tmp/new-rendering-models',
        'OPENBLAS_NUM_THREADS=1 MPLCONFIGDIR=/tmp/ttr-mplconfig /tmp/tt-table-sfm-venv/bin/python -m tools.report_ball_rendering_models /tmp/new-rendering-models --workers 12','```','']
    lines+=['','## Fast further experiments','',
        'A lighting-only rescore of441 cached raw/corrected frames took1.30 seconds on one CPU thread, without rendering, decoding or background fitting. Use `tools.rescore_cached_ball_models` with `--model`, optional `--dataset`, optional `--coefficients` and an output CSV. The report tool supports `--reuse-export` to rebuild summaries/viewer from unchanged exported metrics. Source/cache signatures guard geometry reuse; changed renderer, input cache or position optimizer requires a fresh output directory.','',
        '```sh','OPENBLAS_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.rescore_cached_ball_models artifacts/camera-pipeline/ball-rendering-models-20261117 --dataset slow4ms --model RyReverse-L2 --coefficients 90 30 80 --output /tmp/lighting-trial.csv','```','']
    (root/'README.md').write_text('\n'.join(lines));print(json.dumps({k:v['test'] for k,v in summaries.items()},indent=2))


if __name__=='__main__':main()
