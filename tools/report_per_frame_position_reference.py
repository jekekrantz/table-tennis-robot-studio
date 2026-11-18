#!/usr/bin/env python3
"""Report and view direct-aligned per-frame image position references."""
import argparse,json,csv,shutil
from pathlib import Path
from collections import Counter
import cv2,numpy as np
from tools.render_background_diagnostics import signed_color,gray,write_image


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);a=p.parse_args();root=a.directory;data=json.loads((root/'results.json').read_text());rows=data['frames']
    summaries={}
    for name in ['all','supported','test']:
        selected=[r for r in rows if name=='all' or (r['split'] in ['train','test','guard'] if name=='supported' else r['split']=='test')]
        before=sum(r['beforeFinalSumAbsY'] for r in selected);after=sum(r['afterFinalSumAbsY'] for r in selected);noise=sum(r['matchedNoiseSumAbsY'] for r in selected)
        moves=np.array([np.linalg.norm(r['incrementPx']) for r in selected])
        summaries[name]={'frames':len(selected),'beforeRatio':before/noise,'afterRatio':after/noise,'improvementPercent':100*(1-after/before),
            'medianPositionChangePx':float(np.median(moves)),'p95PositionChangePx':float(np.percentile(moves,95)),
            'statuses':dict(Counter(r['status'] for r in selected))}
    for r in rows:
        folder=root/r['dataset']/f"frame-{r['frame']:06d}"
        with np.load(folder/'patches.npz',allow_pickle=False) as saved:
            mask=saved['comparisonMask']
            for name,values in [('observed-minus-background',saved['observedMinusBackgroundY']),('ball-signal-before',saved['expectedBallSignalBeforeY']),
                ('ball-signal-after',saved['expectedBallSignalAfterY']),('residual-before',np.where(mask,saved['residualBeforeY'],0)),('residual-after',np.where(mask,saved['residualAfterY'],0))]:
                write_image(folder/(name+'.png'),signed_color(values))
        costs=np.array(r['costSurfaceDxDySumAbsY'])[:,2].reshape(9,9);relative=costs-costs.min();normalized=np.uint8(np.clip(relative/max(relative.max(),1e-9)*255,0,255))
        surface=cv2.resize(cv2.applyColorMap(normalized,cv2.COLORMAP_VIRIDIS),(270,270),interpolation=cv2.INTER_NEAREST)
        display=np.full((320,380,3),245,np.uint8);display[25:295,55:325]=surface
        cv2.putText(display,'Native exact SAD around final center',(5,17),cv2.FONT_HERSHEY_SIMPLEX,.45,(10,10,10),1)
        cv2.putText(display,'dx,dy = -1..+1 px; 0.25px spacing',(5,312),cv2.FONT_HERSHEY_SIMPLEX,.45,(10,10,10),1)
        write_image(folder/'cost-surface.png',display)
    summary={'model':data['model'],'runtimeSeconds':data['seconds'],'groups':summaries,'statusCounts':dict(Counter(r['status'] for r in rows))}
    (root/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    payload=json.dumps(rows).replace('</','<\\/')
    (root/'index.html').write_text('''<!doctype html><meta charset="utf-8"><title>Per-frame direct position reference</title><style>body{font:15px system-ui;background:#eee;margin:20px}button,select{padding:8px;margin:5px}img{max-width:100%}pre{white-space:pre-wrap}</style><h1>Per-frame position reference: direct intensity alignment</h1><p>Existing image centers initialize final subpixel alignment against observed-minus-background. Only per-frame position changes; size, exposure motion, row timing, light and inpainting stay fixed. Orange=old center; cyan=refined reference. Covariance is conditional, not verified ground-truth accuracy. Arrow keys step frames.</p><button id="prev">Previous</button><select id="frame"></select><button id="next">Next</button><select id="layer"><option value="comparison.jpg">Before / after comparison</option><option value="observed-minus-background.png">Observed - background</option><option value="ball-signal-before.png">Predicted ball contribution before</option><option value="ball-signal-after.png">Predicted ball contribution after</option><option value="residual-before.png">Residual before</option><option value="residual-after.png">Residual after</option><option value="cost-surface.png">Exact local cost surface</option></select><p><a href="reference.csv">Corrected position reference CSV</a> · <a id="arrays">Exact patches</a> · <a href="README.md">Report</a></p><img id="image"><pre id="numbers"></pre><script>const rows=PAYLOAD,f=document.getElementById('frame'),l=document.getElementById('layer');rows.forEach((r,i)=>{let o=document.createElement('option');o.value=i;o.textContent=r.dataset+' / '+r.frame+' / '+r.status;f.append(o)});function show(){let r=rows[+f.value],p=r.dataset+'/frame-'+String(r.frame).padStart(6,'0');document.getElementById('image').src=p+'/'+l.value;document.getElementById('arrays').href=p+'/patches.npz';document.getElementById('numbers').textContent=JSON.stringify(r,null,2);location.hash=p}function move(d){f.value=Math.max(0,Math.min(rows.length-1,+f.value+d));show()}f.onchange=l.onchange=show;document.getElementById('prev').onclick=()=>move(-1);document.getElementById('next').onclick=()=>move(1);document.addEventListener('keydown',e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();move(e.key==='ArrowRight'?1:-1)}});let i=rows.findIndex(r=>r.dataset+'/frame-'+String(r.frame).padStart(6,'0')===location.hash.slice(1));f.value=i>=0?i:0;show()</script>'''.replace('PAYLOAD',payload))
    lines=['# Per-frame position reference — final direct intensity refinement','', '[Open viewer](index.html) · [Corrected positions and conditional covariance](reference.csv) · [Summary](summary.json)','',
        'This improves the **per-frame image position reference itself**, not the shared physical trajectory. The previous position corrector already minimized an intensity objective; its saved centers initialize a final native-resolution direct pass after global lighting is fixed. The additional improvement is therefore modest rather than a new coarse acquisition gain.','',
        'For each frame, align expected ball contribution against cached observed-minus-background. Contribution includes occlusion: `ballIntensity - coverage*background`. Two subpixel least-squares passes use Charbonnier scales0.5/0.1Y, central image derivatives at0.02px and64 exposure samples. A local exact-cost surface triggers an additional native exact-SAD polish if an admissible neighboring point is better. Bounds are±4px around the existing center. Accept only exact summed-absolute-loss improvement and a footprint that remains within the protected background region. Exposure-time displacement, diameter, row timing, camera, lighting and background do not change. No final shared-trajectory constraint pulls the reference back to a poor model.','',
        'Before/after KPI uses the same frozen12px comparison mask and matched empty baseline from the previous model experiment. A separately re-centered12px mask/KPI is also saved, explicitly distinguished from the common-mask comparison. Conditional covariance accounts for local image derivatives and residual scale, with a0.05px precision floor; it excludes model/calibration uncertainty and is not certified positional accuracy. Missing/poor ball evidence or local search-boundary hits invalidate a reference.','',
        f"All{len(rows)} frames completed in{data['seconds']:.1f}s using12 workers. Status counts: {dict(Counter(r['status'] for r in rows))}.",'']
    for group,s in summaries.items():lines.append(f"- **{group}**, {s['frames']} frames: residual/noise {s['beforeRatio']:.5f}→{s['afterRatio']:.5f}× ({s['improvementPercent']:.2f}% reduction); median center change {s['medianPositionChangePx']:.3f}px, p95 {s['p95PositionChangePx']:.3f}px.")
    lines+=['','Evaluation-block positions are fitted to their own images; only the shared lighting was withheld from those blocks. These are image-consistency improvements, not independent ground-truth accuracy. The reference CSV is a model-based estimate and must remain distinct from manual annotations.','',
        'Each frame retains observed-minus-background; expected ball signal before/after; residual before/after; integrated coverage; original/refined centers; shared/re-centered masks; local exact cost surface; conditional covariance; optimizer stages and validity flags. The original center and caches remain unchanged.','',
        '```sh','OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.refine_per_frame_position_reference --source artifacts/camera-pipeline/ball-rendering-models-20261117 --output /tmp/new-per-frame-reference --workers 12',
        'OPENBLAS_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.report_per_frame_position_reference /tmp/new-per-frame-reference','```','']
    (root/'README.md').write_text('\n'.join(lines))
    if (root/'trajectory-context.json').exists():
        from tools.build_trajectory_context_viewer import build,FULL_FRAMES
        context=json.loads((root/'trajectory-context.json').read_text())
        shutil.copy2(root/'index.html',root/'patch-gallery.html')
        build(root,Path(context.get('fullFramesRoot',FULL_FRAMES)),context.get('appearanceStudy'))
    print(json.dumps(summary,indent=2))


if __name__=='__main__':main()
