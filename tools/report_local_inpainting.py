#!/usr/bin/env python3
"""Report local inpainting evaluation without conflating real and injected data."""
import argparse,json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);a=p.parse_args();root=a.directory
    data=json.loads((root/'summary.json').read_text());results=data['results'];rows=data['cases'];names=list(results)
    x=np.arange(len(names));width=.36
    fig,axes=plt.subplots(2,2,figsize=(12,8),constrained_layout=True)
    for ax,kind,title in [(axes[0,0],'empty','Real empty frames: hidden-pixel prediction'),(axes[0,1],'stress','Injected lighting change on real empty frames')]:
        ax.bar(x-width/2,[results[n][kind]['noneHoleMaeY']['mean'] for n in names],width,label='Temporal prediction')
        ax.bar(x+width/2,[results[n][kind]['selectedHoleMaeY']['mean'] for n in names],width,label='Locally corrected')
        ax.set_ylabel('Mean per-patch hole MAE (8-bit Y)');ax.set_title(title);ax.legend()
    ax=axes[1,0]
    for delta,key,label in [(-width/2,'nonePhotometricRmseY','Temporal background'),(width/2,'selectedPhotometricRmseY','Locally corrected background')]:
        ax.bar(x+delta,[results[n]['ball'][key]['median'] for n in names],width,label=label)
    ax.set_title('Ball frames: frozen trajectory + exposure-integrated sphere');ax.set_ylabel('Median photometric RMSE (8-bit Y)');ax.legend()
    ax=axes[1,1]
    for i,name in enumerate(names):
        subset=[r for r in rows if r['dataset']==name and r['kind']=='ball' and r['trajectorySupport'] and not r['appearanceTraining'] and r['completeFootprint']]
        ratios=[100*r['selectedForegroundMassRatio'] for r in subset if r.get('selectedForegroundMassRatio') is not None]
        ax.errorbar(i,np.median(ratios),yerr=[[np.median(ratios)-np.percentile(ratios,5)],[np.percentile(ratios,95)-np.median(ratios)]],fmt='o',capsize=5)
    ax.axhline(100,color='gray',linewidth=1);ax.set_title('Ball foreground retained: median and 5th–95th percentiles');ax.set_ylabel('Residual mass relative to baseline (%)')
    for ax in axes.flat:ax.set_xticks(x,names);ax.set_xlabel('Saved clip');ax.grid(axis='y',alpha=.2)
    fig.suptitle('Local annulus correction, 17 November 2026\nReal-data results and synthetic lighting stress are separate; no trajectory refit')
    fig.savefig(root/'metrics.png',dpi=150);plt.close(fig)
    totals={}
    for kind in ['empty','stress','ball']:
        subset=[r for r in rows if r['kind']==kind and (kind!='ball' or (r['trajectorySupport'] and not r['appearanceTraining'] and r['completeFootprint']))]
        key='PhotometricRmseY' if kind=='ball' else 'HoleMaeY'
        before=np.array([r['none'+key] for r in subset]);after=np.array([r['selected'+key] for r in subset])
        totals[kind]={'cases':len(subset),'meanBeforeY':float(before.mean()),'meanAfterY':float(after.mean()),'medianBeforeY':float(np.median(before)),'medianAfterY':float(np.median(after)),
                      'pairedMeanImprovementY':float(np.mean(before-after)),'reductionPercent':float(100*(1-after.mean()/before.mean()))}
    ball=[r for r in rows if r['kind']=='ball' and r['trajectorySupport'] and not r['appearanceTraining'] and r['completeFootprint']]
    ratios=np.array([r['selectedForegroundMassRatio'] for r in ball if r.get('selectedForegroundMassRatio') is not None])
    totals['foregroundMassRatio']={'median':float(np.median(ratios)),'p05':float(np.percentile(ratios,5)),'minimum':float(ratios.min())}
    # Choose a nontrivial real lighting correction, a stress case and the largest
    # real regression; retain worst examples rather than presenting only wins.
    examples={}
    empty=[r for r in rows if r['kind']=='empty']
    examples['real_improvement']=max(empty,key=lambda r:r['noneHoleMaeY']-r['selectedHoleMaeY'])
    examples['real_regression']=max(empty,key=lambda r:r['selectedHoleMaeY']-r['noneHoleMaeY'])
    stress=[r for r in rows if r['kind']=='stress'];examples['stress']=min(stress,key=lambda r:abs(r['selectedHoleMaeY']-np.median([v['selectedHoleMaeY'] for v in stress])))
    examples['ball']=max(ball,key=lambda r:r['nonePhotometricRmseY']-r['selectedPhotometricRmseY'])
    (root/'aggregate.json').write_text(json.dumps({'totals':totals,'examples':examples},indent=2)+'\n')
    lines=['# Local background inpainting — 2026-11-17','','[Open the per-patch viewer](index.html). Left/right arrow keys step through cases; choose layers to inspect exact predictions and residuals.','','## Implementation','',
        '`tools/local_background_inpainting.py` predicts only a local patch from the cached temporal background (past and future ball-free samples). The full exposure-integrated ball footprint is expanded by12px, then surrounded by a12px annulus. Current pixels inside the protected hole never enter correction fitting or model selection. Robust noise-weighted fits compare no correction, a constant offset and an additive plane; texture/edges come from the temporal prediction. Four-pixel spatial blocks hold out25% of the annulus for complexity selection. A correction must improve clipped validation MAE by>2% and>0.02Y. The chosen model is then refit to the full annulus. Weak zero/slope priors, support/conditioning/coverage checks and a40Y extrapolation bound cause abstention when support is inadequate. No multiplicative gain or generative texture synthesis is used.','',
        '## Evaluation','',
        'For each of32 untouched empty frames per clip, six predetermined positions from the ball trajectory are hidden. Their current-frame pixels are known references, used only for scoring. Neither temporal background training nor annulus fitting uses these target pixels. A separate **synthetic stress** adds a5Y offset and a smooth gradient of +0.08Y/pixel in x and -0.06Y/pixel in y to the current empty image, with clipping. These are controlled perturbations of real textures, not observed lighting changes.','',
        'Ball geometry, camera pose, measured exposure and previously learned brightness are frozen. Costs compare identical pixels before/after correction. Main ball statistics use complete footprints within the existing trajectory fit support and exclude appearance-training frames; all available model frames are retained in the viewer. The pre-existing trajectory itself was fitted to these clips.','']
    for kind,label in [('empty','Real empty patches'),('stress','Injected lighting stress'),('ball','Held-out appearance ball patches')]:
        t=totals[kind];lines.append(f"- **{label}**: {t['cases']} cases, mean {'photometric RMSE' if kind=='ball' else 'hole MAE'} {t['meanBeforeY']:.4f}→{t['meanAfterY']:.4f}Y ({t['reductionPercent']:+.2f}% reduction).")
    lines+=['',f"Ball foreground residual mass: median {100*np.median(ratios):.2f}%, 5th percentile {100*np.percentile(ratios,5):.2f}%, minimum {100*ratios.min():.2f}% of baseline.",'',
        '![Metrics, with real data and injected stress separated](metrics.png)','','## Inspectable examples','']
    for label,r in examples.items():
        link=r['dataset']+'/'+r['caseId']
        lines.append(f"- [{label}: {r['dataset']} frame {r['frame']}]({link}/diagnostics.jpg) ([raw arrays]({link}/arrays.npz), [fit metadata]({link}/metadata.json)).")
    lines+=['','## Interpretation and limits','',
        'The real temporal background is already accurate, so correction should be conservative: do not expect it to remove geometric, timing, shading, rolling-shutter or trajectory errors. The injected stress tests establish behavior under a known smooth lighting mismatch, not general real-scene robustness. The surrounding annulus can be contaminated or clipped; abstention is deliberate. Variance/standard-error maps are approximate and are not independently calibrated probabilities. A changing occluder confined entirely to the hidden region cannot be inferred from its surroundings.','',
        'Keep this prediction/mask fixed during a bounded trajectory update. If a proposed trajectory moves outside the protected area, rebuild the mask/prediction in an outer iteration; do not let an optimizer change its own background-fitting pixels freely. This module is an offline Python prototype, not native Android integration or a new trajectory optimizer.','',
        'Each case contains12-panel diagnostics, individual layer PNGs, exact float arrays, masks and selection/fit metadata. Colors: blue=prediction darker than image, red=prediction brighter; residual range+/-60Y, correction+/-3Y, normalized residual+/-8sigma. Display clipping does not affect saved float arrays. Correction uncertainty is the fitted correction standard error, separate from temporal background variance.','',
        '## Reproduce','', '```sh',
        'OPENBLAS_NUM_THREADS=2 /tmp/tt-table-sfm-venv/bin/python -m unittest tools.test_local_background_inpainting tools.test_background_ball_verification tools.test_temporal_background',
        'OPENBLAS_NUM_THREADS=2 /tmp/tt-table-sfm-venv/bin/python tools/evaluate_local_inpainting.py --output /tmp/local-inpainting-new',
        'MPLCONFIGDIR=/tmp/ttr-mplconfig /tmp/tt-table-sfm-venv/bin/python tools/report_local_inpainting.py /tmp/local-inpainting-new', '```','']
    (root/'README.md').write_text('\n'.join(lines));print(json.dumps(totals,indent=2))


if __name__=='__main__':main()
