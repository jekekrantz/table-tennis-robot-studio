#!/usr/bin/env python3
"""Rescore cached before/after residuals over final exposure footprint + margins.

No fitting, image/background prediction, or source-reference modification.
"""
import argparse,json,csv,os
from pathlib import Path
import numpy as np
from scipy.ndimage import distance_transform_edt
MARGINS=[0,2,4,6,8,12,16,24]


def score(before,after,noise,dist,valid,margin):
 mask=(dist<=margin+1e-6)&valid;n=int(mask.sum());touch=bool(mask[0].any() or mask[-1].any() or mask[:,0].any() or mask[:,-1].any() or np.any((dist<=margin+1e-6)&~valid))
 baseline=float(noise[mask].sum());out={'pixels':n,'noiseSumAbsY':baseline,'clipped':touch}
 for name,r in [('before',before),('after',after)]:
  sad=float(abs(r[mask]).sum());out[name]={'sumAbsY':sad,'ratioToNoise':sad/baseline if baseline else None,'maeY':sad/n if n else None,'excessSumAbsY':sad-baseline}
 return out


def aggregate(rows,margin,complete=False):
 selected=[r['scores'][str(margin)] for r in rows if not complete or not r['scores']['24']['clipped']];n=sum(r['noiseSumAbsY'] for r in selected);pixels=sum(r['pixels'] for r in selected);out={'frames':len(selected),'clippedFrames':sum(r['clipped'] for r in selected),'pixels':pixels,'noiseSumAbsY':n}
 for model in ['before','after']:
  sad=sum(r[model]['sumAbsY'] for r in selected);out[model]={'sumAbsY':sad,'ratioToNoise':sad/n if n else None,'maeY':sad/pixels if pixels else None,'excessSumAbsY':sad-n}
 return out


def prepare(root):
 run=json.loads((root/'results.json').read_text());study=json.loads((Path(run['sourceStudy'])/'results.json').read_text());ref=json.loads((Path(study['reference'])/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};rows=[];hist={m:np.zeros(2048,dtype=np.int64) for m in MARGINS};csvrows=[]
 for i,row in enumerate(run['frames']):
  ds=row['dataset'];frame=row['frame'];folder=root/'final'/ds/f'frame-{frame:06d}';entry=entries[ds,frame]
  with np.load(folder/'patches.npz') as z:before=z['residualBeforeY'].astype(float);after=z['residualY'].astype(float);footprint=z['coverage']>.005
  with np.load(Path(entry['path'])/'patch.npz') as z:valid=z['valid'].astype(bool)
  distance=distance_transform_edt(~footprint) if footprint.any() else np.full(footprint.shape,np.inf)
  controls=np.load(Path(entry['path'])/'emptyObservedMinusBackground.npy',mmap_mode='r')[1];noise=np.mean(abs(controls),axis=0,dtype=np.float64)
  scores={str(m):score(before,after,noise,distance,valid,m) for m in MARGINS}
  binary=folder/'residual-view.bin'
  with binary.open('wb') as f:
   for a in [before,after,distance]:f.write(np.asarray(a,dtype='<f4').tobytes())
   f.write(valid.astype('uint8').tobytes())
  rows.append({'dataset':ds,'frame':frame,'path':str(binary.relative_to(root)),'width':before.shape[1],'height':before.shape[0],'scores':scores})
  for m in MARGINS:
   mask=(distance<=m+1e-6)&valid
   for a in [before,after]:hist[m]+=np.histogram(np.minimum(abs(a[mask]),511.999),bins=2048,range=(0,512))[0]
   s=scores[str(m)];csvrows.append({'dataset':ds,'frame':frame,'marginPx':m,'pixels':s['pixels'],'clipped':s['clipped'],'beforeSumAbsY':s['before']['sumAbsY'],'afterSumAbsY':s['after']['sumAbsY'],'matchedNoiseSumAbsY':s['noiseSumAbsY'],'beforeRatio':s['before']['ratioToNoise'],'afterRatio':s['after']['ratioToNoise']})
  if (i+1)%80==0:print('Rescored',i+1,flush=True)
 ranges={str(m):max(1.,(np.searchsorted(np.cumsum(h),h.sum()*.995)+1)*.25) for m,h in hist.items()}
 groups={'all':rows,**{ds:[r for r in rows if r['dataset']==ds] for ds in run['profiles']}}
 summary={name:{str(m):{'all':aggregate(group,m),'completeCommon':aggregate(group,m,True)} for m in MARGINS} for name,group in groups.items()}
 out={'margins':MARGINS,'defaultMarginPx':2,'coverageThreshold':.005,'frames':rows,'summary':summary,'autoAllRangeY':ranges,'binaryLayout':'little-endian float32 before[H,W], after[H,W], Euclidean distance-to-footprint[H,W], uint8 valid[H,W]','maskDefinition':'Final fitted exposure coverage >0.005, expanded by Euclidean pixel distance, intersect valid cached patch. Same mask for both models.','notes':['These are new margin scores, not the original published frozen-reference12px score.','Noise is mean absolute matched-empty residual over the same pixels (32 controls).','Clipping includes image/patch boundaries and invalid pixels; common-complete aggregates use only frames complete at24px for every margin.','Auto range is99.5th percentile of absolute before+after residuals inside selected mask; all-frame range pooled over441 frames.']}
 (root/'residual-margin-data.json').write_text(json.dumps(out,indent=2)+'\n')
 with (root/'residual-margin-scores.csv').open('w') as f:w=csv.DictWriter(f,fieldnames=list(csvrows[0]));w.writeheader();w.writerows(csvrows)
 print(json.dumps({'frames':len(rows),'margins':MARGINS,'autoRanges':ranges}))
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('root',type=Path);a=p.parse_args();os.nice(10);os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:8]));prepare(a.root)
