#!/usr/bin/env python3
"""Fast fixed-light/center diagnostic: extra image-formation blur on ball signal.

Filters predicted-minus-background only; never blurs the observed/background
image. Effective incremental PSF diagnostic, not a calibrated optical model.
"""
import argparse,json
from pathlib import Path
import cv2,numpy as np
from scipy.optimize import least_squares
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def blur_signal(signal,sigma):
    if sigma<1e-7:return signal.copy()
    return cv2.GaussianBlur(signal,(17,17),float(sigma),borderType=cv2.BORDER_CONSTANT)


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--stage');p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    d=json.loads((a.run/'results.json').read_text());stage=next(s for s in d['stages'] if s['name']==(a.stage or d['finalStage']));cases=[]
    for row in stage['records']:
        with np.load(a.run/stage['name']/f"frame-{row['frame']:06d}"/'patches.npz') as z:c={k:z[k] for k in z.files}
        c.update(row);cases.append(c)
    train=[c for c in cases if c['frame'] in d['fitFrames']]
    def residual(x):return np.concatenate([(c['backgroundY']+blur_signal(c['predictionY']-c['backgroundY'],x[0])-c['observedY'])[c['mask']] for c in train])
    def jac(x):
        lo=max(0,x[0]-.01);hi=min(2.5,x[0]+.01)
        return ((residual([hi])-residual([lo]))/(hi-lo))[:,None]
    fit=least_squares(residual,[.5],jac=jac,bounds=([0],[2.5]),loss='soft_l1',f_scale=.5,ftol=1e-8,xtol=1e-6,gtol=1e-5,max_nfev=40);sigma=float(fit.x[0]);records=[]
    for c in cases:
        signal=c['predictionY']-c['backgroundY'];pred=c['backgroundY']+blur_signal(signal,sigma);mask=c['mask'];r=c['observedY']-pred;folder=a.output/f"frame-{c['frame']:06d}";folder.mkdir()
        np.savez_compressed(folder/'patches.npz',observedY=c['observedY'],backgroundY=c['backgroundY'],foregroundY=c['observedMinusBackgroundY'],predictionBeforeY=c['predictionY'],predictionAfterY=pred,residualBeforeY=c['residualY'],residualAfterY=r,mask=mask)
        panels=[(gray(c['observedY']),'Observed'),(gray(c['predictionY']),'Current model'),(gray(pred),'Extra blur on ball signal'),(signed_color(np.where(mask,c['residualY'],0)),'Residual before'),(signed_color(np.where(mask,r,0)),'Residual after'),(gray(c['coverage']*255),'Exposure coverage')]
        write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=420,height=280) for x in panels[i:i+3]]) for i in [0,3]]));records.append({'frame':c['frame'],'split':c['split'],'beforeSumAbsY':c['sumAbsY'],'afterSumAbsY':float(abs(r[mask]).sum()),'noiseSumAbsY':c['noiseSumAbsY']})
    summary={}
    for split in ['train','test','guard','diagnostic']:
        group=[r for r in records if r['split']==split];noise=sum(r['noiseSumAbsY'] for r in group);summary[split]={'before':sum(r['beforeSumAbsY'] for r in group)/noise,'after':sum(r['afterSumAbsY'] for r in group)/noise}
    out={'stage':stage['name'],'source':str(a.run.resolve()),'sigmaExtraPx':sigma,'success':bool(fit.success),'summary':summary,'records':records,'notes':['Only development frames choose one shared extra blur. Lighting/centers/background/masks stay fixed.','Filtering the residual contribution is an effective PSF diagnostic; not a calibrated optical/ISP model.','No reflection modeled; original crop clipping and inpainting errors remain.']};(a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({k:out[k] for k in ['sigmaExtraPx','summary']}))
if __name__=='__main__':main()
