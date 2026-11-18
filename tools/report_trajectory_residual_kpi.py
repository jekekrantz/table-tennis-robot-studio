#!/usr/bin/env python3
"""Report summed absolute fitted-ball residuals against exact matched empty masks."""
import argparse,json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
if __package__:
    from .evaluate_trajectory_residual_kpi import write_outputs
else:
    from evaluate_trajectory_residual_kpi import write_outputs


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);a=p.parse_args();root=a.directory
    saved=json.loads((root/'results.json').read_text());rows=saved['frames'];names=list(saved['provenance']);write_outputs(root,rows)
    results={}
    for name in names:
        r=[v for v in rows if v['dataset']==name and v['mainEvaluation']]
        before=np.array([v['before']['sumAbsY'] for v in r]);after=np.array([v['after']['sumAbsY'] for v in r]);noise=np.array([v['afterMatchedNoise']['noiseMeanSumAbsY'] for v in r])
        results[name]={'frames':len(r),'medianBeforeSumAbsY':float(np.median(before)),'medianAfterSumAbsY':float(np.median(after)),
            'medianNoiseMeanSumAbsY':float(np.median(noise)),'totalAfterSumAbsY':float(after.sum()),'totalExpectedNoiseSumAbsY':float(noise.sum()),
            'ratioOfSumsToNoise':float(after.sum()/noise.sum()),'medianFrameRatioToNoise':float(np.median(after/noise)),
            'meanAfterMaeY':float(np.mean([v['after']['maeY'] for v in r])),'meanNoiseMaeY':float(np.mean([v['afterMatchedNoise']['noiseMeanMaeY'] for v in r])),
            'framesAboveOwnEmptyP95':sum(v['after']['sumAbsY']>v['afterMatchedNoise']['noiseP95SumAbsY'] for v in r)}
    fig,axes=plt.subplots(len(names),2,figsize=(14,3*len(names)),constrained_layout=True)
    for index,name in enumerate(names):
        series=sorted([r for r in rows if r['dataset']==name],key=lambda r:r['frame']);t=np.array([r['timeSeconds'] for r in series])
        after=np.array([r['after']['sumAbsY'] for r in series]);before=np.array([r['before']['sumAbsY'] for r in series]);noise=np.array([r['afterMatchedNoise']['noiseMeanSumAbsY'] for r in series])
        main=np.array([r['mainEvaluation'] for r in series]);ax=axes[index,0]
        ax.fill_between(t,[r['afterMatchedNoise']['noiseP05SumAbsY'] for r in series],[r['afterMatchedNoise']['noiseP95SumAbsY'] for r in series],color='gray',alpha=.25,label='Empty controls: 5th–95th percentiles')
        ax.plot(t,noise,color='black',linewidth=1,label='Matched empty mean')
        ax.plot(t,before,color='orange',linewidth=1,label='Fitted ball: before local correction')
        ax.plot(t,after,color='steelblue',linewidth=1,label='Fitted ball: after local correction')
        ax.scatter(t[main],after[main],s=9,color='steelblue',label='Main held-out fit-support frames')
        ax.set_title(name+': summed absolute residual');ax.set_ylabel('Sum |prediction − image| (Y × pixels)')
        ax=axes[index,1];ax.plot(t,after/noise,color='steelblue',linewidth=1);ax.scatter(t[main],(after/noise)[main],s=9,color='steelblue')
        ax.axhline(1,color='black',linewidth=1,label='Matched empty mean');ax.set_title(name+': unexplained signal / matched noise');ax.set_ylabel('Residual sum / empty mean (ratio)')
        for ax in axes[index]:ax.set_xlabel('Source-video time (seconds)');ax.grid(alpha=.2)
    axes[0,0].legend(fontsize=7);axes[0,1].legend(fontsize=8)
    fig.suptitle(f"Image+audio FITTED trajectories — exposure footprint + {saved['marginPx']} px\nEach frame has32 empty controls at exactly the same image coordinates; lines include diagnostic frames")
    fig.savefig(root/'temporal-kpi.png',dpi=140);plt.close(fig)
    fig,axes=plt.subplots(1,2,figsize=(12,4.5),constrained_layout=True);x=np.arange(len(names));width=.25
    for delta,key,label,color in [(-width,'medianBeforeSumAbsY','Before local correction','orange'),(0,'medianAfterSumAbsY','After local correction','steelblue'),(width,'medianNoiseMeanSumAbsY','Matched empty mean','gray')]:
        axes[0].bar(x+delta,[results[n][key] for n in names],width,label=label,color=color)
    axes[0].set_ylabel('Median per-frame absolute sum (Y × pixels)');axes[0].set_title('Main held-out frames: model versus background noise');axes[0].legend(fontsize=8)
    axes[1].bar(x,[results[n]['ratioOfSumsToNoise'] for n in names],color='steelblue');axes[1].axhline(1,color='black',linewidth=1)
    axes[1].set_ylabel('Total fitted-ball residual / total expected noise');axes[1].set_title('Overall unexplained signal relative to matched noise')
    for ax in axes:ax.set_xticks(x,names);ax.set_xlabel('Saved clip');ax.grid(axis='y',alpha=.2)
    fig.savefig(root/'summary-kpi.png',dpi=150);plt.close(fig)
    main=[r for r in rows if r['mainEvaluation']];examples={'lowest_ratio':min(main,key=lambda r:r['afterMatchedNoise']['ratioToNoise']),
                                                        'highest_ratio':max(main,key=lambda r:r['afterMatchedNoise']['ratioToNoise'])}
    totals={'mainFrames':len(main),'allDiagnosticFrames':len(rows),'matchedEmptyComparisons':saved['matchedComparisons'],
            'ratioOfSumsToNoise':sum(r['after']['sumAbsY'] for r in main)/sum(r['afterMatchedNoise']['noiseMeanSumAbsY'] for r in main)}
    eligible=[r for r in rows if r['heldOutFitSupport']]
    totals['allHeldOutFitSupportFrames']=len(eligible)
    totals['heldOutMasksClippedByImage']=sum(r['maskClippedByImage'] for r in eligible)
    totals['ratioIncludingClippedHeldOutMasks']=sum(r['after']['sumAbsY'] for r in eligible)/sum(r['afterMatchedNoise']['noiseMeanSumAbsY'] for r in eligible)
    (root/'summary.json').write_text(json.dumps({'datasets':results,'totals':totals,'examples':examples},indent=2)+'\n')
    lines=['# Fitted trajectory unexplained-signal KPI — 2026-11-17','', '[Open per-frame viewer](index.html) · [Per-frame CSV](frame-metrics.csv) · [Full results and provenance](results.json)','',
        '## Definition','',
        f"The mask is the **image+audio fitted**40mm sphere swept over the measured exposure (64 samples), coverage threshold0.005, expanded by **X={saved['marginPx']} pixels** in every direction using an elliptical dilation. This mask is frozen; it never includes a detector-derived union and is never taken from the commanded shot trajectory. Camera, exposure, fitted trajectory and learned brightness are unchanged. The cache is checked against `physics-fit-audio/physics-fit.json:directFit.parameters`, the retained fitted estimate, and a saved audio constraint is required.",'',
        '`S = sum(mask * abs(predictedBackgroundPlusFittedBall - measuredImage))`. Units: decoded8-bit Y × pixels. Absolute values prevent signed errors from cancelling. Also save MAE=S/maskArea, excess S−matchedEmptyMean, and ratio S/matchedEmptyMean. Excess remains signed; a zero matched baseline produces an undefined ratio rather than infinity.','',
        'For **each individual ball mask**, all32 held-out empty timestamps from the same clip are evaluated at the **identical coordinates, shape and area**. Empty predictions contain background only. Each timestamp independently applies the same annulus-only inpainting correction and model selection. No evaluation-mask pixel fits the correction. Baseline frames were excluded from temporal training and frequency selection. Temporal background texture comes from past/future frames. The empirical baseline includes inpainting error, sensor/codec noise and any residual motion at those timestamps; it is not pure sensor noise.','',
        '## Results','']
    for name,s in results.items():
        lines.append(f"- **{name}** ({s['frames']} main frames): median absolute sum before→after {s['medianBeforeSumAbsY']:.1f}→{s['medianAfterSumAbsY']:.1f} Y×pixels; median matched empty mean {s['medianNoiseMeanSumAbsY']:.1f}. Ratio of total residual to total expected noise **{s['ratioOfSumsToNoise']:.2f}×**; {s['framesAboveOwnEmptyP95']}/{s['frames']} frames exceed their own empty-control95th percentile. Mean frame MAE {s['meanAfterMaeY']:.3f}Y versus empty {s['meanNoiseMaeY']:.3f}Y.")
    lines+=['',f"Totals: {totals['mainFrames']} main frames, {totals['allDiagnosticFrames']} available fitted-frame diagnostics and {totals['matchedEmptyComparisons']} exact-mask empty comparisons. Overall ratio of sums **{totals['ratioOfSumsToNoise']:.2f}×**.",'',
        '![Summary KPI](summary-kpi.png)','![Per-frame sums, baseline percentiles and ratios](temporal-kpi.png)','','## Inspectable extremes','']
    for label,r in examples.items():
        link=f"{r['dataset']}/frame-{r['frame']:06d}"
        lines.append(f"- [{label}: {r['dataset']} frame {r['frame']}]({link}/diagnostics.jpg), ratio {r['afterMatchedNoise']['ratioToNoise']:.3f}× ([exact arrays]({link}/arrays.npz), [all32 control scores]({link}/matched-empty.csv)).")
    lines+=['','## Scope and interpretation','',
        f"Main statistics include complete ball footprints **and untruncated expanded masks** within existing fit support, withholding appearance-training frames. Of{len(eligible)} held-out fit-support frames, {totals['heldOutMasksClippedByImage']} have image-boundary-clipped masks and remain diagnostic. Including those frames gives a ratio of sums {totals['ratioIncludingClippedHeldOutMasks']:.2f}×. The remaining available fitted frames are also retained and labeled diagnostics in the viewer/plots. All masks, sums, predictions, representative empty residuals and mean absolute control maps are inspectable. No new trajectory optimization is performed; no robot-command trajectory contributes to the mask or rendered ball. The existing fitted estimate may have command priors, but this is the retained image/audio fit, not the command prediction.",'',
        'Ratios above1 indicate residual beyond the matched empty reference. They include position/timing/geometry errors, ball appearance/shading mismatch, shadows, ISP/codec behavior and possibly ball-dependent photon noise. A perfect physical model is not guaranteed to have exactly the same noise as a ball-free scene. The32 controls are temporally correlated; their percentiles are empirical reference intervals, not calibrated confidence bounds.','',
        'A margin can miss a sufficiently misplaced real ball; freezing the mask avoids candidate-dependent score gaming but does not prove the region is complete. Keep X fixed for comparisons and inspect detections outside the mask separately. Increasing X adds matched noise area and can dilute the normalized ratio. Boundary-clipped masks remain diagnostic; complete-footprint main labels follow the previous evaluation. This is an image-consistency KPI, not independent3D/spin accuracy.','',
        'Files per frame:8-panel diagnostics; observed image with cyan footprint/yellow evaluation boundary; exact binary mask; residual images before/after (+/-60Y); mean absolute empty residual (20 display greys/Y); absolute residual excess map (+/-20Y); exact float NPZ arrays; metadata and all32 control scores.','',
        '## Reproduce','', '```sh',
        'OPENBLAS_NUM_THREADS=2 /tmp/tt-table-sfm-venv/bin/python -m unittest tools.test_trajectory_residual_kpi',
        'OPENBLAS_NUM_THREADS=2 /tmp/tt-table-sfm-venv/bin/python tools/evaluate_trajectory_residual_kpi.py --margin-px 12 --output /tmp/fitted-residual-kpi-new',
        'MPLCONFIGDIR=/tmp/ttr-mplconfig /tmp/tt-table-sfm-venv/bin/python tools/report_trajectory_residual_kpi.py /tmp/fitted-residual-kpi-new','```','']
    (root/'README.md').write_text('\n'.join(lines));print(json.dumps({'datasets':results,'totals':totals},indent=2))


if __name__=='__main__':main()
