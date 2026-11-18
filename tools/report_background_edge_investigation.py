#!/usr/bin/env python3
"""Build an inspectable report from the small edge-leak experiments."""
import argparse,json,os
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    p=argparse.ArgumentParser();p.add_argument('--cached',type=Path,required=True);p.add_argument('--exposure',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--run',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    d=json.loads((a.cached/'results.json').read_text());e=json.loads((a.exposure/'results.json').read_text());er={(r['dataset'],r['frame']):r for r in e['records']};records=[]
    run=json.loads((a.run/'results.json').read_text());ref=json.loads((Path(run['reference'])/'results.json').read_text());source=json.loads((Path(ref['source'])/'results.json').read_text());entries={(r['dataset'],r['frame']):r for r in source['entries']}
    for r in d['records']:
        folder=Path(r['directory']);z=np.load(a.cached/folder/'patches.npz');q=np.load(a.exposure/folder/'patches.npz');models={k[:-11]:z[k] for k in z.files if k.endswith('PredictionY')};models.update({k[:-11]:q[k] for k in q.files if k.endswith('PredictionY')})
        observed=z['observedY'];background=z['backgroundY'];coverage=z['coverage'];yy,xx=np.nonzero(coverage>.005);x0=max(0,xx.min()-5);x1=min(coverage.shape[1],xx.max()+6);y0=max(0,yy.min()-5);y1=min(coverage.shape[0],yy.max()+6)
        # Focused representative figure, same ranges and same crop in all panels.
        mode='texture-blur-locked';pred=models[mode];fig,axes=plt.subplots(2,4,figsize=(13,6.8),layout='constrained')
        panels=[(observed,'Observed'),(background,'Inpainted background'),(models['baseline'],'Baseline prediction'),(pred,'Diagnostic texture attenuation')]
        for ax,(im,title) in zip(axes[0],panels):ax.imshow(im[y0:y1,x0:x1],cmap='gray',vmin=0,vmax=255,interpolation='nearest');ax.set_title(title);ax.axis('off')
        for ax,im,title in [(axes[1,0],observed-models['baseline'],'Baseline residual'),(axes[1,1],observed-pred,'Diagnostic residual')]:
            ax.imshow(im[y0:y1,x0:x1],cmap='bwr',vmin=-30,vmax=30,interpolation='nearest');ax.set_title(title+' (±30Y)');ax.axis('off')
        col=r['edgeProfile']['column'];rows=r['edgeProfile']['rows'];lo=max(0,col-8);hi=min(observed.shape[1],col+10);xs=np.arange(lo,hi)
        controls=np.load(Path(entries[r['dataset'],r['frame']]['path'])/'emptyObservedMinusBackground.npy',mmap_mode='r')[1]
        control_contrasts=(controls[:,rows,col+1]-controls[:,rows,col]).mean(axis=1) if rows else np.zeros(0)
        control_summary={'signedContrastErrorMeanY':float(control_contrasts.mean()) if rows else None,'signedContrastErrorStdY':float(control_contrasts.std()) if rows else None,'signedContrastError5to95Y':np.quantile(control_contrasts,[.05,.95]).tolist() if rows else [],'controls':len(control_contrasts)}
        if rows:
            for im,label,style in [(background,'Background',':'),(observed,'Observed','-'),(models['baseline'],'Baseline','--'),(pred,'Texture attenuation','-')]:axes[1,2].plot(xs,im[rows,lo:hi].mean(axis=0),style,label=label)
            axes[1,2].axvline(col+.5,color='gray',lw=.7);axes[1,2].legend(fontsize=7);axes[1,2].set(title='Across strongest supported vertical edge',xlabel='Patch x (original pixels)',ylabel='Mean encoded Y (0–255)')
        else:axes[1,2].axis('off')
        raw=r['scores'];new=er[r['dataset'],r['frame']];base=raw['baseline'];score=raw[mode]
        text=f"{r['dataset']} / frame {r['frame']} / {r['split']}\n\nFixed 2px KPI: {base['sumAbsY']/r['noise']:.3f} → {score['sumAbsY']/r['noise']:.3f} × noise\nHigh-contrast MAE: {base['edgeSumAbsY']/r['edgePixels']:.2f} → {score['edgeSumAbsY']/r['edgePixels']:.2f} Y\nBall-free edge MAE: {new['emptyEdgeMAEY']:.2f} Y\n\nDiagnostic only; frozen source trajectory.\nResidual = observed − prediction.\nRed positive, blue negative.\nCoefficients fitted on train frames only."
        axes[1,3].axis('off');axes[1,3].text(0,.97,text,va='top',fontsize=9);fig.suptitle('Background contrast retained beneath a moving ball',fontsize=14)
        target=a.output/r['dataset']/f"frame-{r['frame']:06d}";target.mkdir(parents=True);fig.savefig(target/'detail.png',dpi=130);plt.close(fig)
        source=Path(os.path.relpath(a.cached/folder,a.output));other=Path(os.path.relpath(a.exposure/folder,a.output))
        np.savez_compressed(target/'edge-controls.npz',emptySignedContrastErrorY=control_contrasts,backgroundEdgeProfileY=background[rows,lo:hi],observedEdgeProfileY=observed[rows,lo:hi],rows=rows,column=col,x=xs)
        records.append(dict(dataset=r['dataset'],frame=r['frame'],split=r['split'],detail=str((target/'detail.png').relative_to(a.output)),source=str(source),exposure=str(other),scores={**r['scores'],**new['scores']},noise=r['noise'],edgePixels=r['edgePixels'],emptyEdgeMAEY=new['emptyEdgeMAEY'],edgeProfile=r['edgeProfile'],emptyControls=control_summary))
        # Extra physical-test PNGs for the existing source-agnostic scrubber.
        from tools.render_background_diagnostics import write_image,gray,signed_color
        for m in er[r['dataset'],r['frame']]['scores']:
            write_image(target/(m+'.png'),gray(models[m]));write_image(target/(m+'-residual.png'),signed_color(observed-models[m],30))
    summary={'cached':d['summary'],'exposure':e['summary'],'profiles':{'cached':d['profiles'],'exposure':e['profiles']},'notes':d['notes']+e['notes'],'records':records}
    (a.output/'report.json').write_text(json.dumps(summary,indent=2)+'\n')
    payload=json.dumps(summary).replace('</','<\\/')
    page='''<!doctype html><meta charset="utf-8"><title>Ball/background contrast investigation</title><style>body{font:15px system-ui;margin:16px;color:#222;background:#eee}button,select{padding:8px}img{max-width:100%}pre{white-space:pre-wrap}.patches{display:flex;gap:8px}.patches figure{margin:0;flex:1;min-width:0}.patches img{width:100%;image-rendering:pixelated}figcaption{font-weight:600}a{color:#135a91}</style><h1>Ball/background contrast investigation</h1><p>20 background-selected high-contrast patches: 11 fitting frames and 9 evaluation frames, four clips. All comparisons use unchanged geometry and a fixed 2-pixel scoring margin. Appearance reconstruction, not independent trajectory ground truth.</p><p><b>Finding:</b> the current prediction preserves too much background texture. The diagnostic attenuation helps on evaluation frames; gamma, extra blur and exposure weighting do not fully explain it. No correction has been promoted.</p><button id="prev">Previous</button><select id="frame"></select><button id="next">Next</button><select id="model"></select><p id="score"></p><img id="detail"><div class="patches"><figure><figcaption>Observed</figcaption><img id="observed"></figure><figure><figcaption>Selected prediction</figcaption><img id="prediction"></figure><figure><figcaption>Observed − prediction (±30Y)</figcaption><img id="residual"></figure></div><p id="links"></p><details><summary>Numbers, fitted parameters and limitations</summary><pre id="summary"></pre></details><script>const d=DATA;const f=document.querySelector('#frame'),m=document.querySelector('#model');d.records.forEach((r,i)=>f.add(new Option(`${r.dataset} / ${r.frame} / ${r.split}`,i)));Object.keys(d.records[0].scores).forEach(k=>m.add(new Option(k,k)));m.value='texture-blur-locked';function show(){const r=d.records[+f.value],s=r.scores[m.value],b=r.scores.baseline;const physical=['signal-encoded','per-sample-gamma','per-sample-gamma-signal','per-sample-gamma2.2','temporal','temporal-gamma'].includes(m.value);let root=physical?r.detail.replace('detail.png',''):r.source+'/';document.querySelector('#detail').src=r.detail;document.querySelector('#observed').src=r.source+'/observed.png';document.querySelector('#prediction').src=root+m.value+'.png';document.querySelector('#residual').src=root+m.value+'-residual.png';document.querySelector('#score').textContent=`${+f.value+1}/${d.records.length} | ${r.split} | fixed 2px KPI ${(b.sumAbsY/r.noise).toFixed(3)} → ${(s.sumAbsY/r.noise).toFixed(3)} × noise | high-contrast MAE ${(b.edgeSumAbsY/r.edgePixels).toFixed(2)} → ${(s.edgeSumAbsY/r.edgePixels).toFixed(2)} Y | empty control ${r.emptyEdgeMAEY.toFixed(2)} Y`;document.querySelector('#links').innerHTML=`<a href="${r.source}/patches.npz">Cached model arrays</a> · <a href="${r.exposure}/patches.npz">Per-exposure model arrays</a> · <a href="../combined-ball-analysis-20261118/?appearance=disk#final/${r.dataset}/frame-${String(r.frame).padStart(6,'0')}">Source trajectory inspector</a>`;location.hash=r.dataset+'/'+r.frame}function move(n){f.value=Math.max(0,Math.min(d.records.length-1,+f.value+n));show()}document.querySelector('#prev').onclick=()=>move(-1);document.querySelector('#next').onclick=()=>move(1);f.onchange=m.onchange=show;document.onkeydown=e=>{if(e.target.tagName==='SELECT')return;if(e.key==='ArrowRight')move(1);if(e.key==='ArrowLeft')move(-1)};document.querySelector('#summary').textContent=JSON.stringify(d,null,2);const i=d.records.findIndex(r=>r.dataset+'/'+r.frame===(location.hash.slice(1)||'fast4ms/801'));f.value=i<0?0:i;show();</script>'''
    (a.output/'index.html').write_text(page.replace('DATA',payload))


if __name__=='__main__':os.nice(10);main()
