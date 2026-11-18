#!/usr/bin/env python3
"""Inspectable direct-intensity fit, pyramid checkpoints and explicit fit scope."""
import argparse,json,csv
from pathlib import Path
import cv2,numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from tools.evaluate_ball_rendering_models import load_patch
from tools.direct_physical_ball_alignment import DirectAlignment,ORDER,contribution
from tools.render_background_diagnostics import signed_color,write_image


def aggregate(frames):
    noise=sum(f['noiseMeanSumAbsY'] for f in frames)
    return {'frames':len(frames),'noiseSumY':noise,**{key:sum(f[key] for f in frames)/noise for key in ['original','center','direct','freePosition']}}


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);p.add_argument('--validation',type=Path);a=p.parse_args();root=a.directory
    data=json.loads((root/'results.json').read_text());source=json.loads((Path(data['source'])/'results.json').read_text());scan,light=source['selectedFinalModel'].split('-')
    rows=[];per_dataset={};all_stage_curves={}
    for report in data['datasets']:
        ds=report['dataset'];entries=[e for e in source['entries'] if e['dataset']==ds];entry_by_frame={e['frame']:e for e in entries}
        used=set(report['trainingFrames']);chosen=next((c for c in report['candidates'] if c['initializer']==report['chosenInitializer']),None)
        coarse=chosen['stages'][0]['parameters'] if chosen else report['originalParameters']
        original_fit=json.loads(Path(entries[0]['fit']).read_text());config=json.loads(Path(original_fit['configurationSource']).read_text())
        for f in report['frames']:f['usedForPhysicalFit']=f['frame'] in used
        per_dataset[ds]=aggregate([f for f in report['frames'] if f['usedForPhysicalFit']])
        # Save actual coarse checkpoint residuals, not a resized final result.
        align=DirectAlignment(config,[{'entry':entries[0],'patch':load_patch(entries[0]['path']),'referenceAlpha':np.zeros((1,1))}],scan,light,report['coefficients'])
        try:
            for start in range(0,len(entries),12):
                group=entries[start:start+12];items=[{'entry':e,'patch':load_patch(e['path'])} for e in group]
                trajectories,_=align.simulate([coarse[k] for k in ORDER],items)
                for item,trajectory in zip(items,trajectories):
                    e=item['entry'];folder=root/ds/f"frame-{e['frame']:06d}";p0=item['patch'];b=align.render(item,trajectory)
                    model=contribution(p0['backgroundY'],b,light,report['coefficients']);residual=p0['observedMinusBackgroundY']-model
                    np.savez_compressed(folder/'pyramid-coarse.npz',basis=b,observedMinusBackgroundY=p0['observedMinusBackgroundY'],residualY=residual,
                        parameters=np.array([coarse[k] for k in ORDER]),level=.5,relativeTimes=trajectory[0],projected=trajectory[1])
                    small=cv2.resize(residual,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
                    write_image(folder/'pyramid-coarse-residual.png',signed_color(small))
        finally:align.close()
        for f in report['frames']:
            folder=root/ds/f"frame-{f['frame']:06d}";image=cv2.imread(str(folder/'comparison.jpg'));image[:58]=245
            cv2.putText(image,f"{ds} frame {f['frame']} | {'used in physical fit' if f['usedForPhysicalFit'] else 'diagnostic'} | no per-frame trajectory offsets",(8,20),cv2.FONT_HERSHEY_SIMPLEX,.46,(10,10,10),1)
            n=f['noiseMeanSumAbsY'];cv2.putText(image,f"Ratio/noise: original {f['original']/n:.2f} -> center {f['center']/n:.2f} -> direct {f['direct']/n:.2f}; free-center reference {f['freePosition']/n:.2f}",(8,43),cv2.FONT_HERSHEY_SIMPLEX,.46,(10,10,10),1)
            write_image(folder/'comparison.jpg',image);(folder/'metrics.json').write_text(json.dumps(f,indent=2)+'\n');rows.append(f)
        all_stage_curves[ds]=report['trace']
    data['datasets'].sort(key=lambda r:r['dataset']);(root/'results.json').write_text(json.dumps(data,indent=2)+'\n')
    used_rows=[f for f in rows if f['usedForPhysicalFit']];totals=aggregate(used_rows)
    validation=None
    if a.validation:
        other=json.loads((a.validation/'results.json').read_text());test=[f for r in other['datasets'] for f in r['frames'] if f['split']=='test'];validation=aggregate(test)
    summary={'fitScope':data['datasets'][0]['fitScope'],'datasets':per_dataset,'allFittedFrames':totals,'blockedValidation':validation,
             'maximumFitSeconds':max(r['fitSeconds'] for r in data['datasets']),'framesRendered':len(rows)}
    (root/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    with (root/'frame-kpi.csv').open('w') as file:
        writer=csv.DictWriter(file,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    names=list(per_dataset);x=np.arange(len(names));width=.2;fig,axes=plt.subplots(1,2,figsize=(13,5),constrained_layout=True)
    for j,(key,label) in enumerate([('original','Original physical trajectory'),('center','After center-only fit'),('direct','After direct intensity fit'),('freePosition','Free per-frame position reference')]):
        axes[0].bar(x+(j-1.5)*width,[per_dataset[n][key] for n in names],width,label=label)
    axes[0].set_xticks(x,names,rotation=20);axes[0].axhline(1,color='black',linewidth=1);axes[0].set_ylabel('Absolute residual / matched noise');axes[0].set_title('All-supported per-shot reconstruction (in-sample)');axes[0].legend(fontsize=8)
    for ds,trace in all_stage_curves.items():
        for level in [.5,1.]:
            values=[t['sumAbsY'] for t in trace if t['level']==level];best=np.minimum.accumulate(values)
            axes[1].plot(np.arange(len(best)),best/best[0],label=ds+f' level{level}',linewidth=1,linestyle='-' if level==1 else '--')
    axes[1].set_xlabel('Per-level evaluations, including finite-difference probes');axes[1].set_ylabel('Best seen SAD / first SAD at that level');axes[1].set_title('Fixed search-mask cost; pyramid levels separate');axes[1].legend(fontsize=7)
    for ax in axes:ax.grid(axis='y',alpha=.2)
    fig.savefig(root/'summary.png',dpi=150);plt.close(fig)
    # Static local viewer; no filesystem fetch APIs or image interpretation needed.
    rows.sort(key=lambda f:(f['dataset'],f['frame']));payload=json.dumps(rows).replace('</','<\\/')
    (root/'index.html').write_text('''<!doctype html><meta charset="utf-8"><title>Direct physical intensity alignment</title><style>body{font:15px system-ui;background:#eee;margin:20px}button,select{padding:8px;margin:5px}img{max-width:100%}pre{white-space:pre-wrap}</style><h1>Center fit → direct ball-intensity alignment</h1><p>One shared physical trajectory per clip, aligned directly against observed-minus-background patches. No free per-frame offsets in the direct result. All-supported reconstruction is fitted to the recorded frames, not independent accuracy validation. Arrow keys change frames.</p><button id="prev">Previous</button><select id="frame"></select><button id="next">Next</button><select id="layer"><option value="comparison.jpg">Original / center fit / direct fit</option><option value="pyramid-coarse-residual.png">Actual coarse-stage residual</option></select><p><a id="arrays">Exact final patches</a> · <a id="coarse">Coarse-stage arrays</a> · <a href="README.md">Report</a></p><img id="image"><pre id="numbers"></pre><script>const rows=PAYLOAD,f=document.getElementById('frame'),l=document.getElementById('layer');rows.forEach((r,i)=>{let o=document.createElement('option');o.value=i;o.textContent=r.dataset+' / '+r.frame+' / '+(r.usedForPhysicalFit?'fit frame':'diagnostic');f.append(o)});function show(){let r=rows[+f.value],p=r.dataset+'/frame-'+String(r.frame).padStart(6,'0');document.getElementById('image').src=p+'/'+l.value;document.getElementById('arrays').href=p+'/patches.npz';document.getElementById('coarse').href=p+'/pyramid-coarse.npz';document.getElementById('numbers').textContent=JSON.stringify(r,null,2);location.hash=p}function move(d){f.value=Math.max(0,Math.min(rows.length-1,+f.value+d));show()}f.onchange=l.onchange=show;document.getElementById('prev').onclick=()=>move(-1);document.getElementById('next').onclick=()=>move(1);document.addEventListener('keydown',e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();move(e.key==='ArrowRight'?1:-1)}});let i=rows.findIndex(r=>r.dataset+'/frame-'+String(r.frame).padStart(6,'0')===location.hash.slice(1));f.value=i>=0?i:0;show()</script>'''.replace('PAYLOAD',payload))
    lines=['# Direct physical-trajectory intensity alignment','', '[Open frame viewer](index.html) · [Frame KPI CSV](frame-kpi.csv) · [All parameters, costs and candidates](results.json)','',
        'Center fitting is now followed by direct image alignment of the shared drag/Magnus/contact trajectory. The target is cached **observed-minus-background**, and predicted contribution is `renderedBallIntensity - coverage*background`. Subtracting covered background is necessary: a white ball can be darker than the background. This is algebraically equivalent to full predicted-image alignment, but reuses fixed residual patches.','',
        'Optimize launch time, speed, elevation, aim and spin together, preserving the existing physical model, measured exposure, row timing and fixed globally trained lighting. No free per-frame2D offsets remain in the final trajectory.32 temporal samples, piecewise trajectory interpolation with exact contact insertion; half/full-resolution pyramids; explicit finite-difference parameter scales and central derivatives; robust Charbonnier residual and the existing audio bounce factor. Each stage is accepted only for improved exact summed absolute image residual. Camera/table/robot geometry stays fixed.','',
        '## Reconstruction results','',f"On all{totals['frames']} supported frames: original **{totals['original']:.3f}×** matched noise; center-only **{totals['center']:.3f}×**; direct intensity fit **{totals['direct']:.3f}×**. Free per-frame center reference: {totals['freePosition']:.3f}×. These are in-sample per-shot reconstruction scores, not independent3D accuracy.",'',
        f"Four clips run in parallel; longest fitting stage {summary['maximumFitSeconds']:.1f}s. All{len(rows)} frames retain before/after residuals, exact patches, parameters and actual coarse-stage residuals. Source lighting/center-training split labels are retained only for traceability; `usedForPhysicalFit` states the physical fit's actual scope.",'']
    for ds,s in per_dataset.items():lines.append(f"- **{ds}**, {s['frames']} fit frames: original {s['original']:.3f} → center {s['center']:.3f} → direct {s['direct']:.3f}× noise.")
    if validation:
        lines+=['','## Separate blocked validation','',f"Fitting only the earlier temporal training blocks worsens the54 withheld-block score: original {validation['original']:.3f} → center {validation['center']:.3f} → direct {validation['direct']:.3f}×. This run is retained separately at `{a.validation}`. In the fast clip those fitting frames contain no post-bounce observations, while the withheld blocks contain post-bounce frames. The all-supported reconstruction intentionally uses the available before/after-bounce observations and makes no held-out claim. This still does not prove calibrated physical accuracy; geometry, bounce/flight model and image-formation errors remain."]
    lines+=['','![Direct alignment results](summary.png)','','The direct fit remains substantially above both matched noise and the independent-position reference. Next improvements should address the remaining physical/geometry/image-formation mismatch; do not infer accurate speed/spin solely from these residuals. Inputs, inpainting and masks are fixed for fair comparison; the search-mask fitting cost and final12px matched-noise KPI are both retained.','',
        '```sh','OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.evaluate_direct_physical_alignment --models artifacts/camera-pipeline/ball-rendering-models-20261117 --output /tmp/new-direct-physical-fit --fit-scope supported --workers 4',
        'OPENBLAS_NUM_THREADS=1 MPLCONFIGDIR=/tmp/ttr-mplconfig /tmp/tt-table-sfm-venv/bin/python -m tools.report_direct_physical_alignment /tmp/new-direct-physical-fit','```','']
    (root/'README.md').write_text('\n'.join(lines));print(json.dumps(summary,indent=2))


if __name__=='__main__':main()
