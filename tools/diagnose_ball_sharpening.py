#!/usr/bin/env python3
"""Cached effective ISP sharpening test with lighting and centers fixed."""
import argparse,json
from pathlib import Path
import cv2,numpy as np
from scipy.optimize import least_squares
from tools.render_background_diagnostics import gray,signed_color,tile,write_image

def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False);d=json.loads((a.run/'results.json').read_text());stage=d['stages'][-1];cases=[]
    for row in stage['records']:
        with np.load(a.run/stage['name']/f"frame-{row['frame']:06d}"/'patches.npz') as z:c={k:z[k] for k in z.files}
        c.update(row);signal=c['predictionY']-c['backgroundY'];c['correction']=signal-cv2.GaussianBlur(signal,(9,9),1.,borderType=cv2.BORDER_CONSTANT);cases.append(c)
    train=[c for c in cases if c['frame'] in d['fitFrames']];target=np.concatenate([c['residualY'][c['mask']] for c in train]);column=np.concatenate([c['correction'][c['mask']] for c in train])
    fit=least_squares(lambda x:column*x[0]-target,[.2],jac=lambda x:column[:,None],bounds=([0],[2]),loss='soft_l1',f_scale=.5)
    amount=float(fit.x[0]);records=[]
    for c in cases:
        mask=c['mask'];pred=c['predictionY']+amount*c['correction'];r=c['observedY']-pred;col=c['correction'][mask];local=least_squares(lambda x:col*x[0]-c['residualY'][mask],[.2],jac=lambda x:col[:,None],bounds=([0],[2]),loss='soft_l1',f_scale=.5);folder=a.output/f"frame-{c['frame']:06d}";folder.mkdir()
        np.savez_compressed(folder/'patches.npz',observedY=c['observedY'],backgroundY=c['backgroundY'],predictionBeforeY=c['predictionY'],predictionAfterY=pred,residualBeforeY=c['residualY'],residualAfterY=r,mask=mask,sharpeningBasis=c['correction'])
        panels=[(gray(c['observedY']),'Observed'),(gray(c['predictionY']),'Baseline'),(gray(pred),'Shared effective sharpening'),(signed_color(np.where(mask,c['residualY'],0)),'Residual before'),(signed_color(np.where(mask,r,0)),'Residual after'),(signed_color(c['correction']),'Sharpening correction basis')];write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=420,height=280) for x in panels[i:i+3]]) for i in [0,3]]))
        records.append({'frame':c['frame'],'split':c['split'],'beforeSumAbsY':c['sumAbsY'],'afterSumAbsY':float(abs(r[mask]).sum()),'noiseSumAbsY':c['noiseSumAbsY'],'localAmount':float(local.x[0]),'localSumAbsY':float(abs(c['residualY'][mask]-local.x[0]*col).sum())})
    summary={}
    for split in ['train','test','guard','diagnostic']:
        g=[r for r in records if r['split']==split];n=sum(r['noiseSumAbsY'] for r in g);summary[split]={'before':sum(r['beforeSumAbsY'] for r in g)/n,'sharedAfter':sum(r['afterSumAbsY'] for r in g)/n,'localDiagnosticAfter':sum(r['localSumAbsY'] for r in g)/n}
    out={'sharedAmount':amount,'summary':summary,'records':records,'sourceRun':str(a.run.resolve()),'notes':['Effective fixed-sigma1px unsharp filter on predicted-minus-background only, no filtering of observed/background.','Shared amount fit24 development frames. Per-frame amounts diagnostic only.','This is an image-processing hypothesis, not measured ISP behavior. Centers/light/masks fixed.']};(a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({'amount':amount,'summary':summary}))
if __name__=='__main__':main()
