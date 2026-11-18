#!/usr/bin/env python3
"""Summarize reproducible occlusion/finite-lamp experiments without rerendering."""
import argparse,json
from pathlib import Path
import numpy as np

def report(root):
    d=json.loads((root/'results.json').read_text());ref={(r['dataset'],r['frame']):r for r in d['refinedDiskRecords']}
    lines=['# Exposure occlusion and finite overhead lamp experiment','',
        'The existing renderer already integrates opaque-ball visibility over each pixel\'s row-dependent exposure. A partly swept pixel retains the background for the unoccluded portion of its exposure; this is not ball transparency. At frame785 the old model\'s central coverage exceeds99%.', '',
        'The new candidate uses exact perspective ray/sphere intersections (40mm diameter), ambient/front fill and a finite horizontal emitting disk above the beginning of the fitted image+audio trajectory. Lamp dimensions are hypotheses, not measurements: height/radius pairs0.75/0.25,1.25/0.40 and1.75/0.55m. The middle disk was selected using training frames. The original scan hypothesis, exposure and PSF remain fixed.', '',
        'Lighting is shared per clip and fitted on training frames only. Reported evaluation frames nevertheless fit their own2D centers; these are appearance reconstruction results, not independent position or physical trajectory accuracy. Two alternating position/light passes restrict centers to±3px about the previous reference. Masks, inpainting and matched-empty noise are unchanged.', '',
        '## Summed residual / summed matched noise', '']
    summary={}
    for split in ['train','test','diagnostic']:
        rows=[r for r in d['records'] if r['split']==split]
        if not rows:continue
        values={m:sum(r['metrics'][m]['sumAbsY'] for r in rows)/sum(r['metrics'][m]['noiseSumAbsY'] for r in rows) for m in ['legacy','circleEncoded','circle709','rayEncoded','ray709',d['selected']]}
        values['diskWithCenterRefit']=sum(ref[r['dataset'],r['frame']]['sumAbsY'] for r in rows)/sum(ref[r['dataset'],r['frame']]['noiseSumAbsY'] for r in rows);summary[split]={'frames':len(rows),**values}
        lines.append(f"- {split}, {len(rows)} frames: previous {values['legacy']:.3f}×; finite disk, fixed center {values[d['selected']]:.3f}×; finite disk + center fit {values['diskWithCenterRefit']:.3f}×.")
    lines += ['', 'Ray/sphere geometry alone and inverse-transfer-on-luma compositing did not improve the fixed-center evaluation result. They must not be promoted independently. The latter is only a luma-domain approximation, not calibrated linear RGB; nominal transfer constants follow [ITU BT.709-6](https://www.itu.int/dms_pubrec/itu-r/rec/bt/R-REC-BT.709-6-201506-I%21%21PDF-E.pdf).', '',
        '## Inspect', '', '[Open frame785 with the candidate](http://127.0.0.1:8885/trajectory.html?appearance=disk#fast4ms/frame-000785). Appearance switches between the previous model and candidate with common error colors. All441 frames retain predicted/residual arrays before and after candidate position fitting. The previous reference CSV remains unchanged.', '',
        '![Frame785: observed, previous prediction, finite disk prediction, residuals and coverage](fast4ms/frame-000785/disk-refined-comparison.jpg)', '',
        'Frame785 core top/bottom means: observed172/149Y; previous169/165Y; candidate175/158Y. The top-heavy mismatch improves but remains above matched empty-patch noise. Shadows, actual lamp geometry, ISP response, source trajectory/radius and background errors remain possible residual contributors.', '',
        '## Reproduce', '', 'Run these modules from the repository using the project CV Python environment:', '',
        '1. `tools.evaluate_area_light_models --reference artifacts/camera-pipeline/per-frame-direct-position-reference-20261117 --output <fresh-study> --workers 12`',
        '2. `tools.refine_area_light_positions <fresh-study> --workers 12`',
        '3. `tools.report_area_light_models <fresh-study>`', '',
        'Cached ray bases, shared light coefficients, per-frame offsets, exact predicted/residual arrays and comparison PNG/JPEGs are saved; no new phone acquisition is required.']
    (root/'README.md').write_text('\n'.join(lines)+'\n');(root/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    return summary
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);a=p.parse_args();print(json.dumps(report(a.directory)))
