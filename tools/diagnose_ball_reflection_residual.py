#!/usr/bin/env python3
"""Locate near-impact residual versus an approximate mirror-ball hypothesis.

A diagnostic mask, not a fitted reflection model. Mirrors the source fitted
trajectory at z=0 and applies the same image offset as the primary ball.
"""
import argparse,json
from pathlib import Path
import cv2,numpy as np
from tools.area_light_ball_model import render_ray_bases,camera_geometry
from tools.build_trajectory_context_viewer import unproject
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--study',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
    d=json.loads((a.run/'results.json').read_text());study=json.loads((a.study/'results.json').read_text());ref=json.loads((Path(study['reference'])/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};stage=d['stages'][-1];records=[];ds=d['dataset']
    for row in stage['records']:
        e=entries[ds,row['frame']];fit=json.loads(Path(e['fit']).read_text());bounce=fit['modelBounces'][0]['t'];relative=e['timeSeconds']-bounce
        if abs(relative)>.06:continue
        config=json.loads(Path(fit['configurationSource']).read_text());projector=Projector(config['camera'],1);patch=load_patch(e['path']);mirror=patch.copy();points=[]
        for point in patch['projected']:
            w=unproject(point,projector);w[2]*=-1;points.append(projector.project(dict(zip(['x','y','z'],w))))
        mirror['projected']=np.array(points)
        coverage=render_ray_bases(mirror,row['offsetPx'],camera_geometry(projector),[0,0],*SCANS[ref['model'].split('-')[0]],samples=64,psf=1.5,disk_hypotheses=[])[...,0]
        with np.load(a.run/stage['name']/f"frame-{row['frame']:06d}"/'patches.npz') as z:saved={k:z[k] for k in z.files}
        primary=cv2.dilate((saved['coverage']>.03).astype('uint8'),np.ones((5,5),np.uint8))>0
        region=(cv2.dilate((coverage>.03).astype('uint8'),np.ones((7,7),np.uint8))>0)&~primary&saved['mask']
        empty=np.load(Path(e['path'])/'emptyObservedMinusBackground.npy',mmap_mode='r')[1]
        noise=float(abs(empty[:,region]).sum(axis=1).mean())
        mass=float(abs(saved['residualY'][region]).sum());excess=mass-noise;total=row['sumAbsY']-row['noiseSumAbsY']
        # Assert the matched-control branch is the same KPI noise baseline.
        assert abs(float(abs(empty[:,saved['mask']]).sum(axis=1).mean())-row['noiseSumAbsY'])<.05
        folder=a.output/f"frame-{row['frame']:06d}";folder.mkdir()
        overlay=gray(saved['observedY']);contours,_=cv2.findContours(region.astype('uint8'),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE);cv2.drawContours(overlay,contours,-1,(0,200,255),1)
        panels=[(overlay,'Observed: reflection-only diagnostic mask'),(gray(coverage*255),'Approximate mirror coverage'),(signed_color(np.where(saved['mask'],saved['residualY'],0)),'Unexplained residual')];write_image(folder/'reflection-diagnostic.jpg',np.hstack([tile(*x,width=420,height=300) for x in panels]))
        np.savez_compressed(folder/'diagnostic.npz',observedY=saved['observedY'],observedMinusBackgroundY=saved['observedMinusBackgroundY'],residualY=saved['residualY'],mirrorCoverage=coverage,reflectionOnlyMask=region)
        records.append({'frame':row['frame'],'timeFromSourceFitBounceMs':relative*1000,'reflectionMaskPixels':int(region.sum()),'sumAbsYInMask':mass,'matchedNoiseInMask':noise,'excessInMask':excess,'totalExcess':total,'fractionOfExcessInMask':excess/max(total,1e-8)})
    out={'sourceRun':str(a.run.resolve()),'records':records,'pooledExcessFractionInReflectionMask':sum(r['excessInMask'] for r in records)/sum(r['totalExcess'] for r in records),'notes':['Approximate mirror of source image+audio fit; offsets applied equally to primary and reflection as a diagnostic only.','Region excludes primary footprint+2px; mirror footprint gets3px slack.','Only the existing scoring mask is measured; reflections outside its halo are uncounted.','Spatial overlap of excess residual is not proof of reflection and not a fitted correction.']};(a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({'frames':len(records),'pooledExcessFractionInReflectionMask':out['pooledExcessFractionInReflectionMask']}))
if __name__=='__main__':main()
