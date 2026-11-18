#!/usr/bin/env python3
"""Fast lighting-only rescore: cached geometry/centers, no rendering or video."""
import argparse,csv,json,time
from pathlib import Path
import numpy as np
from tools.evaluate_ball_rendering_models import load_patch,verify_geometry_cache
from tools.rolling_shutter_model import prediction,LIGHT_CHANNELS


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);p.add_argument('--model');p.add_argument('--dataset');p.add_argument('--coefficients',type=float,nargs='+');p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    start=time.perf_counter();data=json.loads((a.directory/'results.json').read_text());name=a.model or data['selectedFinalModel'];scan,light=name.split('-')
    verify_geometry_cache(a.directory,data['cache'])
    if a.coefficients is not None and (len(a.coefficients)!=len(LIGHT_CHANNELS[light]) or min(a.coefficients)<0 or sum(a.coefficients)>255):raise ValueError('Invalid nonnegative brightness coefficients')
    rows=[]
    for entry in data['entries']:
        if a.dataset and entry['dataset']!=a.dataset:continue
        patch=load_patch(entry['path']);folder=a.directory/entry['dataset']/f"frame-{entry['frame']:06d}"
        coeff=a.coefficients or data['finalLightingProfiles'][scan][entry['dataset']][light]
        with np.load(folder/(name+'.npz')) as b, np.load(folder/'residual-patches.npz') as cached:
            mask=cached['finalReferenceMask'];noise=float(cached['matchedFinalSums'].mean())
            raw=prediction(patch['backgroundY'],b['rawBasis'],light,coeff);corrected=prediction(patch['backgroundY'],b['correctedBasis'],light,coeff)
        raw_sum=float(abs(patch['observedY']-raw)[mask].sum());corrected_sum=float(abs(patch['observedY']-corrected)[mask].sum())
        rows.append({'dataset':entry['dataset'],'frame':entry['frame'],'split':entry['split'],'rawSumAbsY':raw_sum,'correctedSumAbsY':corrected_sum,'noiseMeanSumAbsY':noise,'ratioToNoise':corrected_sum/noise})
    with a.output.open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    print(json.dumps({'frames':len(rows),'seconds':time.perf_counter()-start,'model':name,'positions':'frozen cached raw/corrected geometry','csv':str(a.output)}))


if __name__=='__main__':main()
