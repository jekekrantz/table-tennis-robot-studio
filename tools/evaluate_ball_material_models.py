#!/usr/bin/env python3
"""Fixed shared lighting, continuous rough-diffuse/broad-highlight ablation."""
import argparse,json,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from scipy.optimize import least_squares
from tools.area_light_ball_model import render_ray_bases,camera_geometry
from tools.ball_material_model import MaterialProbe,predict_material,jacobian_material
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


def cache_job(task):
    entry,row,q,scan,output=task
    fit=json.loads(Path(entry['fit']).read_text());config=json.loads(Path(fit['configurationSource']).read_text());camera=camera_geometry(Projector(config['camera'],1));p=load_patch(entry['path'])
    probe=MaterialProbe(100*q[3],100*np.array(q[4:7]))
    b=render_ray_bases(p,row['offsetPx'],camera,q[:2],*scan,samples=64,disk_hypotheses=[(1.52,.185)],light_samples=48,ambient_normals=True,material=probe)
    ambient=100*(q[3]*b[...,0]+b[...,4:7]@np.array(q[4:7]));diffuse=100*q[2]*b[...,3]+ambient
    base=p['backgroundY']*(1-b[...,0])+diffuse;rough=100*q[2]*b[...,7]+b[...,8]
    folder=Path(output)/f"frame-{entry['frame']:06d}";folder.mkdir()
    # Fixed-light diagnostic source has exactly the same mask and inpainting.
    np.savez_compressed(folder/'material-cache.npz',observedY=p['observedY'],backgroundY=p['backgroundY'],basePredictionY=base,diffuseY=diffuse,roughBasisY=rough,specularBasis=b[...,9],coverage=b[...,0])
    return entry['frame']


def fit_model(cases,mode):
    free=[0] if mode=='rough' else [1] if mode=='specular' else [0,1]
    def residual(p):
        v=np.zeros(2);v[free]=p
        return np.concatenate([(predict_material(c['basePredictionY'],c['diffuseY'],c['roughBasisY'],c['specularBasis'],v)-c['observedY'])[c['mask']] for c in cases])
    def jac(p):
        v=np.zeros(2);v[free]=p
        return np.vstack([jacobian_material(c['diffuseY'],c['roughBasisY'],c['specularBasis'],v)[c['mask']][:,free] for c in cases])
    high=np.array([1.44,100.]);result=least_squares(residual,np.array([.01,1.])[free],jac=jac,bounds=(np.zeros(len(free)),high[free]),loss='soft_l1',f_scale=.5,max_nfev=80,ftol=1e-10,xtol=1e-9,gtol=1e-7);v=np.zeros(2);v[free]=result.x
    return {'sigmaSquared':v[0],'roughnessRadians':float(np.sqrt(v[0])),'highlightAmplitudeY':v[1],'success':bool(result.success),'nfev':result.nfev}


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--study',type=Path,required=True);ap.add_argument('--joint-light',type=Path,required=True);ap.add_argument('--output',type=Path,required=True);ap.add_argument('--workers',type=int,default=12);a=ap.parse_args();a.output.mkdir(parents=True,exist_ok=False);start=time.perf_counter()
    study=json.loads((a.study/'results.json').read_text());light=json.loads((a.joint_light/'results.json').read_text());q=light['parameters'];reference=Path(study['reference']);ref=json.loads((reference/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};rows={(r['dataset'],r['frame']):r for r in study['refinedDiskRecords']};ds=light['dataset'];scan=SCANS[ref['model'].split('-')[0]]
    tasks=[(entries[ds,f],rows[ds,f],q,scan,str(a.output)) for f in light['frames']]
    with ProcessPoolExecutor(max_workers=min(24,a.workers)) as pool:
        for i,_ in enumerate(pool.map(cache_job,tasks)):
            if (i+1)%20==0:print('Material cache',i+1,flush=True)
    cases=[]
    for f in light['frames']:
        with np.load(a.output/f'frame-{f:06d}'/'material-cache.npz') as z:c={k:z[k].astype(float) for k in z.files}
        with np.load(a.joint_light/f'frame-{f:06d}'/'patches.npz') as z:
            c['mask']=z['mask'].astype(bool);assert np.max(abs(z['predictionAfterY']-c['basePredictionY']))<.001
        c.update(frame=f,split=rows[ds,f]['split'],noise=rows[ds,f]['noiseSumAbsY']);cases.append(c)
    train=[c for c in cases if c['frame'] in light['fitFrames']];profiles={m:fit_model(train,m) for m in ['rough','specular','combined']};records=[]
    for c in cases:
        folder=a.output/f"frame-{c['frame']:06d}";obs=c['observedY'];mask=c['mask'];variants={'lambert':c['basePredictionY']}
        for m,p in profiles.items():variants[m]=predict_material(c['basePredictionY'],c['diffuseY'],c['roughBasisY'],c['specularBasis'],[p['sigmaSquared'],p['highlightAmplitudeY']])
        arrays={'observedY':obs,'backgroundY':c['backgroundY'],'observedMinusBackgroundY':obs-c['backgroundY'],'mask':mask};metrics={}
        for m,pred in variants.items():
            residual=obs-pred;sad=float(abs(residual[mask]).sum());metrics[m]={'sumAbsY':sad,'ratio':sad/c['noise']};arrays[m+'PredictionY']=pred;arrays[m+'ResidualY']=residual
            write_image(folder/(m+'-residual.png'),signed_color(np.where(mask,residual,0)))
        np.savez_compressed(folder/'comparisons.npz',**arrays)
        panels=[(gray(obs),'Observed'),(gray(variants['lambert']),'Lambert, shared lighting'),(gray(variants['combined']),'Rough diffuse + broad highlight'),(signed_color(np.where(mask,obs-variants['lambert'],0)),'Baseline residual'),(signed_color(np.where(mask,obs-variants['combined'],0)),'Material-fit residual'),(gray(c['coverage']*255),'Exposure coverage')]
        write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(*x,width=420,height=280) for x in panels[i:i+3]]) for i in [0,3]]))
        records.append({'frame':c['frame'],'split':c['split'],'noiseSumAbsY':c['noise'],'metrics':metrics})
    summary={}
    for split in ['train','test','guard','diagnostic']:
        group=[r for r in records if r['split']==split];noise=sum(r['noiseSumAbsY'] for r in group)
        summary[split]={m:sum(r['metrics'][m]['sumAbsY'] for r in group)/noise for m in variants}
    out={'profiles':profiles,'summary':summary,'records':records,'fitFrames':[c['frame'] for c in train],'sourceLight':str(a.joint_light.resolve()),'seconds':time.perf_counter()-start,'notes':['Lighting, centers, timing, PSF, background and masks fixed across material models.','Simplified Oren-Nayar eq30; same roughness for measured disk and reconstructed directional ambient.','Broad direct-light Blinn highlight exponent16 fixed; amplitude fitted. Empirical additive highlight, not energy-conserving calibrated BRDF.','Ambient radiance reconstructed from first-order irradiance; nonnegative checked before integration.','Environment rough term96 directions; direct lamp48 directions;64 exposure samples.','Output-luma approximation remains; material parameters are not physical measurements.']};(a.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({'profiles':profiles,'summary':summary,'seconds':out['seconds']}),flush=True)
if __name__=='__main__':main()
