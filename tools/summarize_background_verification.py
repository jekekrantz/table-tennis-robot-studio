#!/usr/bin/env python3
"""Create an inspectable report from the saved, disjoint background evaluations."""
import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    args=parser.parse_args();root=args.directory
    names=['slow1ms','slow3ms','slow4ms','fast4ms-corrected']
    labels=['Slow 1 ms','Slow 3 ms','Slow 4 ms','Fast 4 ms']
    reports=[json.loads((root/name/'summary.json').read_text()) for name in names]
    fits=[r['withinFinalTrajectoryFit'] for r in reports]
    fig,axes=plt.subplots(2,2,figsize=(12,8),constrained_layout=True)
    x=np.arange(len(names));width=.36
    ax=axes[0,0]
    ax.bar(x,[r['emptyTestBackground']['maeY'] for r in reports],color='slategray')
    ax.set_title('Held-out empty-frame background prediction');ax.set_ylabel('Mean absolute error (8-bit Y)')
    ax=axes[0,1]
    ax.bar(x-width/2,[r['centerErrorPx']['median'] for r in fits],width,label='Median')
    ax.bar(x+width/2,[r['centerErrorPx']['p95'] for r in fits],width,label='95th percentile')
    ax.set_title('Residual centroid versus frozen trajectory');ax.set_ylabel('Center disagreement (pixels)');ax.legend()
    for ax,key,title,unit in [(axes[1,0],'IoU','Thresholded ball silhouette overlap','Median intersection / union'),
                              (axes[1,1],'RmseY','Pixel error on identical evaluation regions','Median RMSE (8-bit Y)')]:
        ax.bar(x-width/2,[r['instant'+key]['median'] for r in fits],width,label='Instantaneous sphere')
        ax.bar(x+width/2,[r['blur'+key]['median'] for r in fits],width,label='Exposure-integrated sphere')
        ax.set_title(title);ax.set_ylabel(unit);ax.legend()
    for ax in axes.flat:ax.set_xticks(x,labels);ax.set_xlabel('Saved shot / applied exposure');ax.grid(axis='y',alpha=.2)
    fig.suptitle('Saved table-shot verification, 17 November 2026\nAppearance evaluated on held-out frames; trajectory previously fitted to video')
    fig.savefig(root/'metrics.png',dpi=150);plt.close(fig)

    rows=list(csv.DictReader((root/names[-1]/'frame-metrics.csv').open()))
    rows=[r for r in rows if r['complete']=='True' and r['radianceTraining']=='False']
    times=np.array([float(r['timeSeconds']) for r in rows]);supported=np.array([r['inFinalFit']=='True' for r in rows])
    fig,axes=plt.subplots(2,1,figsize=(12,6),constrained_layout=True,sharex=True)
    centers=np.array([float(r['centerErrorPx']) if r['centerErrorPx'] else np.nan for r in rows])
    axes[0].plot(times,centers,color='slategray',linewidth=1)
    axes[0].scatter(times[supported],centers[supported],s=14,label='Used by existing trajectory fit')
    axes[0].scatter(times[~supported],centers[~supported],s=22,marker='x',label='Outside existing fit support')
    axes[0].set_ylabel('Center disagreement (px)');axes[0].set_title('Fast 4 ms shot: disagreement is not hidden by background subtraction');axes[0].legend()
    for key,label in [('observedStreakPx','Measured residual'),('blurRenderedStreakPx','Exposure-integrated sphere')]:
        axes[1].plot(times,[float(r[key]) if r[key] else np.nan for r in rows],label=label,linewidth=1.2)
    axes[1].set_ylabel('Equivalent straight streak (px)');axes[1].set_xlabel('Source-video time (seconds)');axes[1].legend()
    for ax in axes:ax.grid(alpha=.2)
    fig.savefig(root/'fast-shot-temporal.png',dpi=150);plt.close(fig)

    lines=['# Background and exposure-blur verification — 2026-11-17','',
        'Offline evaluation on four saved 1280×720/240 fps table clips. No new phone capture, fan analysis, or robot firing.', '',
        '## Method','',
        'Per-pixel robust intercept, linear trend and optional sine/cosine terms, with MAD noise/support estimates. '
        '128 no-ball frames train the model; 32 separate frames select periodic terms; 32 untouched empty frames test prediction. '
        'The entire detected moving interval plus 0.3 seconds on each side is excluded. '
        'Frequencies are proposed from training tile traces and accepted only for >2% and >0.02 Y validation improvement. '
        'These four clips independently selected an apparent brightness frequency close to 100 Hz.', '',
        'Signed residual is predicted background minus measured image; a brighter ball is negative (blue in the full-frame images). '
        'Foreground components use absolute residual > max(8 Y, 4 local noise standard deviations); both brighter and darker objects are retained.', '',
        'The previously fitted shared physical trajectory, camera pose, 40 mm diameter and measured exposure are frozen. '
        '64 midpoint samples integrate projected sphere coverage through each exposure, with a fixed 0.65 px PSF. '
        'Only two bounded sphere brightness parameters are learned on every fourth eligible ball frame, separately for blurred and instantaneous models. '
        'The other ball frames evaluate appearance. Both image models use the same comparison pixels. '
        'Main numbers below restrict to the existing trajectory fit support; extrapolated frames remain in CSV/JSON and temporal plots.', '',
        '## Results','']
    for name,label,r,s in zip(names,labels,reports,fits):
        bg=r['emptyTestBackground'];instant=s['instantRmseY']['median'];blur=s['blurRmseY']['median']
        lines.append(f"- **{label}**: empty background MAE {bg['maeY']:.3f} Y / p95 {bg['p95AbsoluteY']:.3f} Y; "
            f"{s['componentFound']}/{s['frames']} expected-region residual components; center median/p95 "
            f"{s['centerErrorPx']['median']:.2f}/{s['centerErrorPx']['p95']:.2f} px; "
            f"instant→blur IoU {s['instantIoU']['median']:.3f}→{s['blurIoU']['median']:.3f}; "
            f"instant→blur RMSE {instant:.2f}→{blur:.2f} Y ({100*(1-blur/instant):+.1f}% reduction); "
            f"empty ROI controls {r['emptyControls']['componentsFoundInBallSizedRoi']}/32 components. "
            f"[Full numbers]({name}/summary.json).")
    fast=reports[-1];f=fits[-1];extra=fast['outsideFinalTrajectoryFit']
    lines+=['',f"Fast-shot median residual-component energy inside the predicted footprint +4 px margin: {100*f['blurComponentEnergyContained4px']['median']:.2f}%. "
        f"Median equivalent streak: measured {f['observedStreakPx']['median']:.2f} px, rendered {f['blurRenderedStreakPx']['median']:.2f} px. "
        f"Outside existing fit support, {extra['frames']} held-out frames have median center disagreement {extra['centerErrorPx']['median']:.2f} px; this is a visible failure, not a background failure.", '',
        '![Metric comparison](metrics.png)','![Fast-shot temporal errors](fast-shot-temporal.png)','',
        '## Images and raw outputs','',
        'Each shot folder has example six-panel comparisons, source decoded-luma images, predicted backgrounds, signed float residual NPZ files, per-frame metrics and a saved background model. '
        'Green contours are the frozen model, not a fit to that frame. The first `fast4ms` folder is superseded by `fast4ms-corrected` after correcting an in-place direction normalization in a diagnostic; the background and image errors were unchanged.', '',
        '## Limits and next step','',
        'This establishes image consistency and useful foreground separation, not independent 3D position, speed or spin accuracy. '
        'The trajectory was previously fitted to the same videos; its geometry is not held out. Residual extraction searches an expected region and is not a blind full-frame detector. '
        'Empty controls use one pre-bounce-sized region per clip; they do not establish a full-scene false-track rate. '
        'The model uses decoded Y and approximate shading/PSF, not a calibrated linear sensor/ISP response. '
        'Absolute timing, rolling-shutter row timing, occlusion and camera/table extrinsics remain possible causes of mismatch. '
        'Subtraction also retains sensor/codec noise, shadows, catch-net motion and unmodeled changes. '
        'Abrupt illumination segmentation and online operation are not implemented. '
        'The useful next step is direct shared-trajectory refinement against this background with robust occlusion/negative-evidence handling, preserving rejected-frame diagnostics.', '',
        '## Reproduce','', 'Dependencies are listed in `tools/table-camera-calibration-requirements.txt`.', '', '```sh',
        'MPLCONFIGDIR=/tmp/ttr-mplconfig OPENBLAS_NUM_THREADS=2 /tmp/tt-table-sfm-venv/bin/python tools/evaluate_ball_background.py artifacts/camera-pipeline/single-tracking-4ms-fast-clear-20261117 --output /tmp/background-fast-new',
        'OPENBLAS_NUM_THREADS=2 /tmp/tt-table-sfm-venv/bin/python -m unittest tools.test_background_ball_verification',
        'MPLCONFIGDIR=/tmp/ttr-mplconfig /tmp/tt-table-sfm-venv/bin/python tools/summarize_background_verification.py artifacts/camera-pipeline/background-verification-20261117', '```','']
    (root/'README.md').write_text('\n'.join(lines))
    (root/'results.json').write_text(json.dumps(dict(zip(names,reports)),indent=2)+'\n')


if __name__=='__main__':main()
