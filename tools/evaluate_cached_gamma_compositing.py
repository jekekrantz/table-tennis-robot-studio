#!/usr/bin/env python3
"""Frozen geometry/background effective transfer-function diagnostic on cached Y'.

Uses coverage and coverage-weighted mean ball intensity; this is NOT exact
per-exposure linear-RGB rendering or a calibrated camera response measurement.
"""
import argparse,json,os
from pathlib import Path
import numpy as np
from scipy.optimize import least_squares
from scipy.ndimage import distance_transform_edt
from tools.area_light_ball_model import to_linear_y,from_linear_y
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def power_signed(x,gamma):return np.sign(x)*np.abs(x)**gamma

def compose(c,v,mode):
 gamma,gain,bias=v;b=c['background'];a=c['coverage'];ball=gain*c['ball']+bias
 if mode=='709':return from_linear_y((1-a)*to_linear_y(b)+a*to_linear_y(ball))
 if mode=='power':
  bn=(b-16)/219;ln=(ball-16)/219
  return 16+219*power_signed((1-a)*power_signed(bn,gamma)+a*power_signed(ln,gamma),1/gamma)
 return (1-a)*b+a*ball


def fit(cases,mode):
 free=[0,1,2] if mode=='power' else [1,2];initial=np.array([1.,1.,0.]);low=np.array([.5,.65,-35]);high=np.array([3.,1.35,35]);steps=[.001,.001,.05]
 def residual(x):
  v=initial.copy();v[free]=x;return np.concatenate([(compose(c,v,mode)-c['observed'])[c['mask']] for c in cases])
 def jac(x):
  columns=[]
  for i,j in enumerate(free):
   a=x.copy();b=x.copy();a[i]=min(high[j],x[i]+steps[j]);b[i]=max(low[j],x[i]-steps[j]);columns.append((residual(a)-residual(b))/(a[i]-b[i]))
  return np.column_stack(columns)
 result=least_squares(residual,initial[free],jac=jac,bounds=(low[free],high[free]),loss='soft_l1',f_scale=.5,max_nfev=60,ftol=1e-8,xtol=1e-7,gtol=1e-5);v=initial.copy();v[free]=result.x
 return {'parameters':v.tolist(),'success':bool(result.success),'nfev':result.nfev,'activeBounds':result.active_mask.tolist()}


def main():
 p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False);d=json.loads((a.run/'results.json').read_text());margins=json.loads((a.run/'residual-margin-data.json').read_text());score_rows={(r['dataset'],r['frame']):r for r in margins['frames']};cases=[]
 for row in d['frames']:
  with np.load(a.run/'final'/row['dataset']/f"frame-{row['frame']:06d}"/'patches.npz') as z:
   alpha=z['coverage'].astype(float);b=z['backgroundY'];pred=z['predictionY'];ball=np.divide(pred-(1-alpha)*b,alpha,out=b.astype(float).copy(),where=alpha>1e-8);entry=score_rows[row['dataset'],row['frame']];raw=(a.run/entry['path']).read_bytes();n=alpha.size;distance=np.frombuffer(raw,dtype='<f4',count=n,offset=n*8).reshape(alpha.shape);valid=np.frombuffer(raw,dtype='uint8',count=n,offset=n*12).reshape(alpha.shape)>0
   c={'dataset':row['dataset'],'frame':row['frame'],'split':row['split'],'validReference':row['sourceValid'],'observed':z['observedY'],'background':b.copy(),'base':pred.copy(),'coverage':alpha,'ball':ball,'mask':(distance<=2+1e-6)&valid,'noise':entry['scores']['2']['noiseSumAbsY']};np.testing.assert_allclose(compose(c,[1,1,0],'power'),pred,atol=1e-5);cases.append(c)
 profiles={}
 for ds in d['profiles']:
  train=[c for c in cases if c['dataset']==ds and c['split']=='train' and c['validReference']];profiles[ds]={mode:fit(train,mode) for mode in ['encoded','709','power']};print(ds,profiles[ds],flush=True)
 records=[]
 for c in cases:
  variants={'baseline':c['base'],'709Fixed':compose(c,[1,1,0],'709')}
  for mode in profiles[c['dataset']]:variants[mode]=compose(c,profiles[c['dataset']][mode]['parameters'],mode)
  scores={m:float(abs((c['observed']-v)[c['mask']]).sum()) for m,v in variants.items()};records.append({'dataset':c['dataset'],'frame':c['frame'],'split':c['split'],'noiseSumAbsY':c['noise'],'scores':scores})
  if c['dataset']=='fast4ms' and c['frame'] in [783,784,785,797,798,799,800,801,802,803,804,832,838,840]:
   folder=a.output/c['dataset']/f"frame-{c['frame']:06d}";folder.mkdir(parents=True);arrays={'observedY':c['observed'],'backgroundY':c['background'],'coverage':c['coverage'],'mask':c['mask']}
   for mode,pred in variants.items():arrays[mode+'PredictionY']=pred;arrays[mode+'ResidualY']=c['observed']-pred
   np.savez_compressed(folder/'patches.npz',**arrays)
   panels=[(gray(c['observed']),'Observed')]+[(gray(variants[m]),m+' prediction') for m in ['baseline','encoded','709','power']]+[(signed_color(np.where(c['mask'],c['observed']-variants[m],0)),m+' residual') for m in ['baseline','encoded','709','power']]
   write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=350,height=250) for x in panels[i:i+3]]) for i in [0,3,6]]))
 summary={}
 for split in ['train','test','diagnostic','guard']:
  group=[r for r in records if r['split']==split];noise=sum(r['noiseSumAbsY'] for r in group);summary[split]={mode:sum(r['scores'][mode] for r in group)/noise for mode in records[0]['scores']}
 out={'profiles':profiles,'summary':summary,'records':records,'marginPx':2,'parameterOrder':['effectiveGamma','ballRadianceGain','ballRadianceBiasY'],'notes':['Shared clip transfer/radiance fits use only valid development frames; held-out frames do not refit these coefficients. Positions/shapes/light/background/coverage remain fixed.','Effective luma diagnostic using mean ball radiance: not exact linear RGB or per-shutter-sample transfer. Nominal limited-range black16/white235.','Gamma1 reproduces current prediction.709Fixed applies nominal transfer without brightness refitting; encoded/709/power all fit gain+bias fairly.','No corrected model is promoted to the main inspector or source fit.']};(a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print(json.dumps(summary),flush=True)
if __name__=='__main__':os.nice(10);os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:8]));main()
