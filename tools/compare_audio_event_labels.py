"""Summarize paired impact labels and trajectory errors for two audio datasets."""
import argparse
from pathlib import Path

import numpy as np

from tools.refine_incoming_ball_images import read, write


def distribution(values):
    x=np.asarray(values,dtype=float)
    return dict(count=len(x),mean=float(x.mean()),median=float(np.median(x)),
                p90=float(np.percentile(x,90)),max=float(x.max())) if len(x) else dict(count=0)


def compare(first, second, variants):
    output={}
    for variant in variants:
        left={r['shot']:r for r in read(first/variant/'index.json')}
        right={r['shot']:r for r in read(second/variant/'index.json')}
        rows={}
        for name in sorted(left.keys() & right.keys()):
            a,b=read(first/left[name]['labels']),read(second/right[name]['labels'])
            ma,mb=read(first/a['metadata']),read(second/b['metadata'])
            if (a['split']!=b['split'] or ma['audioSha256']!=mb['audioSha256']
                    or ma['clock']!=mb['clock']):
                raise ValueError(f'{name}: inconsistent pairing')
            ia,ib=a['fittedImpact'],b['fittedImpact']
            row=dict(split=a['split'],
                     fittedImpactShiftMs=1000*(ib['eventVideoSeconds']-ia['eventVideoSeconds']),
                     fittedImpactArrivalShiftSamples=ib['predictedArrivalSample']-ia['predictedArrivalSample'],
                     impactShiftPx=float(np.linalg.norm(np.subtract(ib['centerImagePx'],ia['centerImagePx']))),
                     impactSurfaceShiftMm=float(1000*np.linalg.norm(np.subtract(ib['surfacePositionM'],ia['surfacePositionM']))),
                     launchShiftMs=1000*(b['estimatedLaunch']['eventVideoSeconds']-a['estimatedLaunch']['eventVideoSeconds']),
                     incomingSpeedShiftMps=ib['incoming']['speedMps']-ia['incoming']['speedMps'],
                     impactAngleShiftDeg=ib['incoming']['angleToSurfaceDeg']-ia['incoming']['angleToSurfaceDeg'],
                     frictionShift=ib['friction']-ia['friction'],
                     restitutionOffsetShift=ib['restitutionOffset']-ia['restitutionOffset'])
            if a['planeIntersection'] and b['planeIntersection']:
                row['planeIntersectionShiftMs']=1000*(b['planeIntersection']['eventVideoSeconds']-
                                                      a['planeIntersection']['eventVideoSeconds'])
            cue=ma['originalAudioCue']['association']['arrivalVideoTimeSeconds']
            row['audioPeakArrivalResidualMs']=[1000*(item['predictedArrivalVideoSeconds']-cue) for item in (ia,ib)]
            row['imageRmsPx']=[item['fitMetrics']['heldOutRmsAfterPx'] for item in (a,b)]
            rows[name]=row
        if not rows:
            raise ValueError(f'{variant}: no paired labels')
        numeric=[k for k,v in next(iter(rows.values())).items() if isinstance(v,(float,int))]
        numeric.append('planeIntersectionShiftMs')
        groups={}
        for split in ('all','nontraining','test'):
            group=[r for r in rows.values() if split=='all' or (r['split']!='train' if split=='nontraining'
                                                               else r['split']=='test')]
            groups[split]=dict(shots=len(group),
                absoluteLabelChanges={k:distribution([abs(r[k]) for r in group if k in r]) for k in numeric},
                medianImageRmsPx={label:[float(np.median([r['imageRmsPx'][version][segment] for r in group]))
                     for version in (0,1)] for segment,label in enumerate(('incoming','rebound'))},
                medianAbsoluteAudioPeakArrivalResidualMs=[float(np.median([abs(r['audioPeakArrivalResidualMs'][version])
                     for r in group])) for version in (0,1)])
        output[variant]=dict(groups=groups,shots=rows)
    return output


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('images_only',type=Path)
    parser.add_argument('comparison',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    variants=('shared-bounce','per-shot-bounce')
    write(args.output,compare(args.images_only,args.comparison,variants))
