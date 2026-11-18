#!/usr/bin/env python3
"""Center initialization -> direct intensity alignment of the shared trajectory."""
import argparse,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import numpy as np
from tools.evaluate_ball_rendering_models import load_patch,verify_geometry_cache
from tools.direct_physical_ball_alignment import DirectAlignment,ORDER,contribution
from tools.render_background_diagnostics import gray,signed_color,tile,write_image
from tools.rolling_shutter_model import prediction


def run_dataset(task):
    root_string,output_string,dataset,entries,scan,light,coefficients,center_parameters,fit_scope=task
    root=Path(root_string);output=Path(output_string)/dataset;output.mkdir(parents=True)
    source=json.loads(Path(entries[0]['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text())
    items=[]
    for e in entries:
        patch=load_patch(e['path']);folder=root/dataset/f"frame-{e['frame']:06d}"
        with np.load(folder/(scan+'-'+light+'.npz')) as saved:alpha=saved['correctedBasis'][...,0]
        items.append({'entry':e,'patch':patch,'referenceAlpha':alpha})
    training=[i for i in items if (i['entry']['split']=='train' if fit_scope=='train' else i['entry']['split'] in ['train','test','guard'])]
    evaluator=DirectAlignment(config,training,scan,light,coefficients)
    anchor=np.array([source['directFit']['parameters'][k] for k in ORDER]);center=np.array([center_parameters[k] for k in ORDER]);start=time.perf_counter()
    try:
        before_original=evaluator.evaluate(anchor)[1];before_center=evaluator.evaluate(center)[1]
        # The center-fitted physical model is the primary initializer. Keep the
        # original trajectory as a second start because center-only fitting had
        # already been observed to worsen the direct image objective.
        candidates=[]
        for name,initial in [('center',center),('original',anchor)]:
            fitted,stages=evaluator.optimize(initial,anchor)
            detail=evaluator.evaluate(fitted)[1]
            candidates.append({'initializer':name,'parameters':dict(zip(ORDER,map(float,fitted))),'stages':stages,'score':detail})
            print(dataset,name,'direct aligned training SAD',detail['sumAbsY'],flush=True)
        best=min(candidates,key=lambda c:c['score']['sumAbsY']);final=np.array([best['parameters'][k] for k in ORDER])
        # Select only using training image costs, never held-out frames.
        if before_original['sumAbsY']<best['score']['sumAbsY']:final=anchor.copy();chosen='original-fallback'
        else:chosen=best['initializer']
        report={'dataset':dataset,'fitScope':fit_scope,'model':scan+'-'+light,'coefficients':coefficients,'originalParameters':dict(zip(ORDER,map(float,anchor))),
            'centerParameters':center_parameters,'parameters':dict(zip(ORDER,map(float,final))),'chosenInitializer':chosen,
            'beforeOriginal':before_original,'beforeCenter':before_center,'candidates':candidates,'trainingFrames':[i['entry']['frame'] for i in training],
            'trace':evaluator.trace,'fitSeconds':time.perf_counter()-start,'frames':[],'audioWeightYPixels':evaluator.audio_weight,
            'objective':'sum abs((observed-background)-(renderedBall-background*coverage)), fixed masks; row exposure + fixed global lighting; scalar audio factor'}
        # Render all states for inspection in batches; no free per-frame center
        # offset is applied in this final physical-model evaluation.
        for j in range(0,len(items),12):
            group=items[j:j+12];trajectories,_=evaluator.simulate(final,group)
            for item,trajectory in zip(group,trajectories):
                e=item['entry'];p=item['patch'];folder=output/f"frame-{e['frame']:06d}";folder.mkdir()
                basis=evaluator.render(item,trajectory);model_delta=contribution(p['backgroundY'],basis,light,coefficients)
                residual=p['observedMinusBackgroundY']-model_delta
                source_folder=root/dataset/f"frame-{e['frame']:06d}"
                with np.load(source_folder/'residual-patches.npz') as saved:
                    mask=saved['finalReferenceMask'];noise=float(saved['matchedFinalSums'].mean())
                    old_residual=saved[scan+'-'+light+'_observedMinusPredictionRawY']
                    free_residual=saved[scan+'-'+light+'_observedMinusPredictionCorrectedY']
                with np.load(source_folder/'physical-refit.npz') as saved:center_basis=saved['basis']
                center_residual=p['observedMinusBackgroundY']-contribution(p['backgroundY'],center_basis,light,coefficients)
                scores={name:float(abs(values[mask]).sum()) for name,values in [('original',old_residual),('center',center_residual),('direct',residual),('freePosition',free_residual)]}
                scores.update({'frame':e['frame'],'split':e['split'],'noiseMeanSumAbsY':noise,'pixels':int(mask.sum()),'dataset':dataset,
                               'usedForPhysicalFit':e['frame'] in report['trainingFrames']})
                report['frames'].append(scores)
                np.savez_compressed(folder/'patches.npz',observedY=p['observedY'],backgroundY=p['backgroundY'],observedMinusBackgroundY=p['observedMinusBackgroundY'],
                    originalResidualY=old_residual,centerResidualY=center_residual,directResidualY=residual,freePositionResidualY=free_residual,
                    directBallContributionY=model_delta,directBasis=basis,mask=mask,roi=p['roi'],relativeTimes=trajectory[0],projected=trajectory[1])
                panels=[(gray(p['observedY']),'Observed'),(signed_color(p['observedMinusBackgroundY']),'Observed - background'),
                    (gray(p['backgroundY']+model_delta),'Direct physical-trajectory prediction'),
                    (signed_color(np.where(mask,old_residual,0)),'Residual: original trajectory'),(signed_color(np.where(mask,center_residual,0)),'Residual: center-fitted trajectory'),
                    (signed_color(np.where(mask,residual,0)),'Residual: direct intensity fit')]
                image=np.vstack([np.hstack([tile(*q,width=440,height=260) for q in panels[k:k+3]]) for k in [0,3]])
                header=np.full((58,image.shape[1],3),245,np.uint8)
                import cv2
                cv2.putText(header,f"{dataset} frame {e['frame']} | {'used in physical fit' if scores['usedForPhysicalFit'] else 'diagnostic'} | shared physical trajectory, no per-frame offsets",(8,20),cv2.FONT_HERSHEY_SIMPLEX,.46,(10,10,10),1)
                cv2.putText(header,f"Ratio/noise: original {scores['original']/noise:.2f} -> center {scores['center']/noise:.2f} -> direct {scores['direct']/noise:.2f}; free-center reference {scores['freePosition']/noise:.2f}",(8,43),cv2.FONT_HERSHEY_SIMPLEX,.46,(10,10,10),1)
                write_image(folder/'comparison.jpg',np.vstack([header,image]));(folder/'metrics.json').write_text(json.dumps(scores,indent=2)+'\n')
        (output/'results.json').write_text(json.dumps(report,indent=2)+'\n')
        print(dataset,'completed direct physical alignment',time.perf_counter()-start,flush=True)
        return report
    finally:evaluator.close()


def main():
    p=argparse.ArgumentParser();p.add_argument('--models',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--datasets',nargs='*');p.add_argument('--workers',type=int,default=4);p.add_argument('--fit-scope',choices=['train','supported'],default='supported');a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False);data=json.loads((a.models/'results.json').read_text());verify_geometry_cache(a.models,data['cache'])
    scan,light=data['selectedFinalModel'].split('-');datasets=a.datasets or list(data['physicalRefits']);tasks=[]
    for ds in datasets:
        entries=[e for e in data['entries'] if e['dataset']==ds]
        tasks.append((str(a.models),str(a.output),ds,entries,scan,light,data['finalLightingProfiles'][scan][ds][light],data['physicalRefits'][ds]['parameters'],a.fit_scope))
    results=[]
    with ProcessPoolExecutor(max_workers=min(a.workers,len(tasks))) as pool:
        for future in as_completed([pool.submit(run_dataset,t) for t in tasks]):results.append(future.result())
    (a.output/'results.json').write_text(json.dumps({'source':str(a.models.resolve()),'datasets':results},indent=2)+'\n')


if __name__=='__main__':main()
