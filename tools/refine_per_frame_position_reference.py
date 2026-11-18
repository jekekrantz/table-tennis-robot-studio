#!/usr/bin/env python3
"""Final subpixel DIRECT intensity alignment of each saved position reference.

Current per-frame centers initialize two native-resolution robust-loss passes.
Only image position changes; trajectory exposure motion, size, lighting, row
timing, masks and background stay fixed. This is not shared-trajectory fitting.
"""
import argparse,csv,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import cv2,numpy as np
from scipy.optimize import least_squares,minimize
from tools.evaluate_ball_rendering_models import load_patch,basis_at,verify_geometry_cache
from tools.direct_physical_ball_alignment import contribution
from tools.local_background_inpainting import protected_masks
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def refine_patch(p,scan,light,coefficients,initial,max_step=4.):
    initial=np.array(initial,float);mask=p['searchMask'];observed=p['observedMinusBackgroundY'];background=p['backgroundY'];cache={}
    def evaluate(offset):
        key=tuple(np.round(offset,7))
        if key not in cache:
            basis=basis_at(p,scan,offset,samples=64);signal=contribution(background,basis,light,coefficients);residual=observed-signal
            cache[key]=(basis,signal,residual,float(abs(residual[mask]).sum()))
            if len(cache)>24:cache.pop(next(iter(cache)))
        return cache[key]
    def residual(offset):return evaluate(offset)[2][mask]
    def jacobian(offset):
        h=.02;columns=[]
        for j in range(2):
            plus=offset.copy();minus=offset.copy();plus[j]+=h;minus[j]-=h
            columns.append((residual(plus)-residual(minus))/(2*h))
        return np.column_stack(columns)
    starting=evaluate(initial);best=initial.copy();stages=[]
    for epsilon in [.5,.1]:
        before=evaluate(best)[3];fit=least_squares(residual,best,jac=jacobian,bounds=(initial-max_step,initial+max_step),
            loss='soft_l1',f_scale=epsilon,max_nfev=60,xtol=1e-7,ftol=1e-8,gtol=1e-5)
        candidate=evaluate(fit.x);reference,_=protected_masks(candidate[0][...,0]>.005,margin_px=12)
        safe=not np.any(reference&p['valid']&~p['searchMask'])
        accepted=bool(candidate[3]<before and safe)
        if accepted:best=fit.x.copy()
        stages.append({'epsilonY':epsilon,'beforeSumAbsY':before,'candidateSumAbsY':candidate[3],'accepted':accepted,
                       'safeMask':safe,'offsetPx':best.tolist(),'nfev':fit.nfev,'success':bool(fit.success),'message':fit.message})
    def surface_at(center):return [[float(dx),float(dy),evaluate(center+np.array([dx,dy]))[3]] for dy in np.linspace(-1,1,9) for dx in np.linspace(-1,1,9)]
    surface=surface_at(best)
    admissible=[v for v in surface if np.all(abs(best+np.array(v[:2])-initial)<=max_step)]
    neighbor=min(admissible,key=lambda v:v[2]);before_polish=evaluate(best)[3]
    if neighbor[2]<before_polish-max(.1,before_polish*.0001):
        seed=best+np.array(neighbor[:2]);fit=minimize(lambda x:evaluate(x)[3],seed,method='Powell',bounds=list(zip(initial-max_step,initial+max_step)),
            options={'maxfev':100,'xtol':.002,'ftol':1e-8})
        choices=[best,seed,fit.x];accepted=False
        for candidate in sorted(choices,key=lambda x:evaluate(x)[3]):
            reference,_=protected_masks(evaluate(candidate)[0][...,0]>.005,margin_px=12)
            if not np.any(reference&p['valid']&~mask):accepted=evaluate(candidate)[3]<before_polish;best=np.array(candidate);break
        stages.append({'exactSadPolish':True,'beforeSumAbsY':before_polish,'afterSumAbsY':evaluate(best)[3],'accepted':bool(accepted),'nfev':fit.nfev})
        surface=surface_at(best)
    final=evaluate(best);j=jacobian(best);ball=final[0][...,0]>.01
    values=final[2][ball];sigma=max(1.,float(np.median(np.sqrt(p['varianceY2'][ball]))),float(1.4826*np.median(abs(values-np.median(values))))) if ball.any() else 100.
    normal=j.T@j/max(sigma*sigma,1);eigen,vectors=np.linalg.eigh(normal)
    cov=(vectors*np.maximum(1/np.maximum(eigen,1e-6),.05**2))@vectors.T
    background_cost=float(abs(observed[mask]).sum());boundary=bool(np.max(abs(best-initial))>max_step-.05)
    status='aligned'
    if background_cost<=final[3]:status='poor-ball-evidence'
    elif eigen[0]<1e-4 or eigen[-1]/max(eigen[0],1e-12)>1e4:status='weak-position-constraint'
    elif boundary:status='local-search-boundary'
    return starting,final,{'initialOffsetPx':initial.tolist(),'offsetPx':best.tolist(),'incrementPx':(best-initial).tolist(),
        'beforeSearchSumAbsY':starting[3],'afterSearchSumAbsY':final[3],'backgroundOnlySumAbsY':background_cost,'stages':stages,
        'conditionalCovariancePx2':cov.tolist(),'modelResidualScaleY':sigma,'positionNormalEigenvalues':eigen.tolist(),'status':status,
        'validReference':status=='aligned','costSurfaceDxDySumAbsY':surface}


def worker(task):
    entry,source_string,output_string,model,coefficients=task;source=Path(source_string);out=Path(output_string)/entry['dataset']/f"frame-{entry['frame']:06d}";out.mkdir(parents=True,exist_ok=True)
    scan,light=model.split('-');p=load_patch(entry['path']);folder=source/entry['dataset']/f"frame-{entry['frame']:06d}"
    initial=json.loads((folder/(model+'.json')).read_text())['offsetPx']
    before,after,metrics=refine_patch(p,scan,light,coefficients,initial)
    with np.load(folder/'residual-patches.npz') as saved:mask=saved['finalReferenceMask'];noise=float(saved['matchedFinalSums'].mean())
    final_mask,_=protected_masks(after[0][...,0]>.005,margin_px=12);final_mask&=p['valid']
    empty=np.load(Path(entry['path'])/'emptyObservedMinusBackground.npy',mmap_mode='r')[1]
    final_noise=np.mean(abs(empty[:,final_mask]).sum(axis=1))
    original_center=np.array([np.interp(0,p['relativeTimes'],p['projected'][:,j]) for j in range(2)])
    before_center=original_center+np.array(initial);after_center=original_center+np.array(metrics['offsetPx'])
    metrics.update({'dataset':entry['dataset'],'frame':entry['frame'],'timeSeconds':entry['timeSeconds'],'split':entry['split'],'model':model,
        'originalTrajectoryCenterPx':original_center.tolist(),'beforeCenterPx':before_center.tolist(),'centerPx':after_center.tolist(),
        'beforeFinalSumAbsY':float(abs(before[2][mask]).sum()),'afterFinalSumAbsY':float(abs(after[2][mask]).sum()),'matchedNoiseSumAbsY':noise,
        'beforeFinalRatio':float(abs(before[2][mask]).sum()/noise),'afterFinalRatio':float(abs(after[2][mask]).sum()/noise),
        'recenteredMaskSumAbsY':float(abs(after[2][final_mask]).sum()),'recenteredNoiseSumAbsY':float(final_noise)})
    np.savez_compressed(out/'patches.npz',observedY=p['observedY'],backgroundY=p['backgroundY'],observedMinusBackgroundY=p['observedMinusBackgroundY'],
        expectedBallSignalBeforeY=before[1],expectedBallSignalAfterY=after[1],residualBeforeY=before[2],residualAfterY=after[2],
        basisBefore=before[0],basisAfter=after[0],comparisonMask=mask,referenceMask=final_mask,roi=p['roi'],annulus=p['annulus'])
    image=gray(p['observedY']);origin=np.array(p['roi'][:2]);a=tuple(np.round(before_center-origin).astype(int));b=tuple(np.round(after_center-origin).astype(int))
    cv2.drawMarker(image,a,(0,150,255),cv2.MARKER_CROSS,7,1);cv2.drawMarker(image,b,(255,180,0),cv2.MARKER_TILTED_CROSS,7,1)
    panels=[(image,'Observed: orange old center; cyan direct reference'),(signed_color(p['observedMinusBackgroundY']),'Observed minus background'),
        (gray(p['backgroundY']+after[1]),'Direct-aligned ball prediction'),(signed_color(np.where(mask,before[2],0)),'Residual before final direct alignment'),
        (signed_color(np.where(mask,after[2],0)),'Residual after final direct alignment'),(gray(after[0][...,0]*255),'Final exposure-integrated coverage')]
    montage=np.vstack([np.hstack([tile(*q,width=440,height=260) for q in panels[i:i+3]]) for i in [0,3]])
    header=np.full((58,montage.shape[1],3),245,np.uint8)
    cv2.putText(header,f"{entry['dataset']} frame {entry['frame']} | PER-FRAME direct position reference | {metrics['status']}",(8,20),cv2.FONT_HERSHEY_SIMPLEX,.45,(10,10,10),1)
    cv2.putText(header,f"Center update ({metrics['incrementPx'][0]:+.4f},{metrics['incrementPx'][1]:+.4f})px | matched-noise ratio {metrics['beforeFinalRatio']:.4f} -> {metrics['afterFinalRatio']:.4f}",(8,43),cv2.FONT_HERSHEY_SIMPLEX,.45,(10,10,10),1)
    write_image(out/'comparison.jpg',np.vstack([header,montage]));(out/'metrics.json').write_text(json.dumps(metrics,indent=2)+'\n')
    return metrics


def main():
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,default=12);p.add_argument('--resume',action='store_true');p.add_argument('--frames',nargs='*',help='Explicit dataset:frame IDs to recompute');a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=a.resume);data=json.loads((a.source/'results.json').read_text());verify_geometry_cache(a.source,data['cache']);model=data['selectedFinalModel'];scan,light=model.split('-')
    if not 1<=a.workers<=24:raise ValueError('Use1..24 workers')
    previous=json.loads((a.output/'results.json').read_text()) if a.resume and (a.output/'results.json').exists() else None
    if previous and (previous['source']!=str(a.source.resolve()) or previous['model']!=model):raise ValueError('Resume source/model changed')
    ids=set(a.frames) if a.frames else None
    rows=[r for r in previous['frames'] if ids is not None and f"{r['dataset']}:{r['frame']}" not in ids] if previous else []
    entries=[e for e in data['entries'] if ids is None or f"{e['dataset']}:{e['frame']}" in ids]
    tasks=[(e,str(a.source),str(a.output),model,data['finalLightingProfiles'][scan][e['dataset']][light]) for e in entries];start=time.perf_counter()
    completed=0
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for future in as_completed([pool.submit(worker,t) for t in tasks]):
            rows.append(future.result())
            completed+=1
            if completed%40==0 or completed==len(tasks):print('Per-frame direct reference',completed,'/',len(tasks),flush=True)
    rows.sort(key=lambda r:(r['dataset'],r['frame']));result={'source':str(a.source.resolve()),'model':model,'seconds':time.perf_counter()-start+(previous['seconds'] if previous else 0),'frames':rows}
    (a.output/'results.json').write_text(json.dumps(result,indent=2)+'\n')
    fields=['dataset','frame','timeSeconds','split','xPx','yPx','initialXPx','initialYPx','dxPx','dyPx','sigmaXPx','sigmaYPx','covXYPx2','validReference','status','beforeFinalSumAbsY','afterFinalSumAbsY','matchedNoiseSumAbsY']
    with (a.output/'reference.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for r in rows:
            writer.writerow({**{k:r[k] for k in fields if k in r},'xPx':r['centerPx'][0],'yPx':r['centerPx'][1],'initialXPx':r['beforeCenterPx'][0],'initialYPx':r['beforeCenterPx'][1],
                'dxPx':r['incrementPx'][0],'dyPx':r['incrementPx'][1],'sigmaXPx':np.sqrt(r['conditionalCovariancePx2'][0][0]),'sigmaYPx':np.sqrt(r['conditionalCovariancePx2'][1][1]),'covXYPx2':r['conditionalCovariancePx2'][0][1]})
    print('Completed per-frame reference refinement',result['seconds'],'seconds',flush=True)


if __name__=='__main__':main()
