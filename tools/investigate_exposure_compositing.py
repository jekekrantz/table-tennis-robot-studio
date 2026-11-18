#!/usr/bin/env python3
"""Selected-edge experiment with per-exposure radiance and spatial filter order.

Luma power response remains an effective approximation, not calibrated linear RGB.
Uses the existing renderer's material callback to capture its instantaneous
geometry/shading without changing the production renderer.
"""
import argparse,json,os,time
from pathlib import Path
import cv2
import numpy as np
from scipy.optimize import least_squares
from tools.area_light_ball_model import render_ray_bases,camera_geometry
from tools.evaluate_ball_rendering_models import load_patch,SCANS
from tools.fit_physics_ball_trajectory import Projector
from tools.fit_deformable_ball_alignment import shape_matrix
from tools.investigate_background_edge_leak import prepare,score
from tools.evaluate_cached_gamma_compositing import power_signed
from tools.render_background_diagnostics import gray,signed_color,tile,write_image


class ExposureTap:
    def __init__(self,q):self.q=q
    def prepare(self,nx,ny,nz,vx,vy,vz,alpha,camera):
        self.alpha=alpha.copy()
        normals=np.stack(np.broadcast_arrays(nx,ny,nz),axis=-1)
        basis=np.stack([camera['right'],camera['up'],camera['forward']])
        self.ambient=self.q[3]+normals@basis@self.q[4:7]
        self.direct=np.zeros_like(alpha)
    def point(self,lx,ly,lz,weight):
        # Derive world/source direction using the same normals as prepare.
        self.direct+=np.maximum(0,self.normals[...,0]*lx+self.normals[...,1]*ly+self.normals[...,2]*lz)*weight
    def finish_disk(self,norm):self.direct/=norm
    def values(self):
        self.ball=100*(self.ambient+self.q[2]*self.direct)
        z=np.zeros(self.alpha.shape[:2]);return [z,z,z]


def capture(c,entry,row,q,scan):
    source=json.loads(Path(entry['fit']).read_text());config=json.loads(Path(source['configurationSource']).read_text())
    p=load_patch(entry['path']);cam=camera_geometry(Projector(config['camera'],1));tap=ExposureTap(q)
    original=tap.prepare
    def prep(nx,ny,nz,*args):
        tap.normals=np.stack(np.broadcast_arrays(nx,ny,nz),axis=-1);original(nx,ny,nz,*args)
    tap.prepare=prep
    matrix=shape_matrix(row['shapeLog']);off=np.array(row['offsetPx'])
    basis=render_ray_bases(p,off,cam,q[:2],*scan,samples=64,psf=0,
                           disk_hypotheses=[(1.52,.185)],light_samples=48,
                           ambient_normals=True,image_shape_matrix=matrix,material=tap)
    # Renderer evaluates only a conservatively bounded ball rectangle.
    t=p['projected'];x0,y0,x1,y1=p['roi'];stretch=np.linalg.svd(matrix,compute_uv=False).max()
    tangent=np.sqrt(1+((t[:,0]+off[0]-cam['cx'])/cam['fx'])**2+((t[:,1]+off[1]-cam['cy'])/cam['fy'])**2)
    bound=t[:,2]/2*tangent*1.03*max(1.,stretch)
    ax=max(x0,int(np.floor(np.min(t[:,0]+off[0]-bound)))-4);ay=max(y0,int(np.floor(np.min(t[:,1]+off[1]-bound)))-4)
    h,w=tap.alpha.shape[:2];c['slice']=(slice(ay-y0,ay-y0+h),slice(ax-x0,ax-x0+w))
    c['instantAlpha']=tap.alpha;c['instantBall']=tap.ball;c['rawCoverage']=basis[...,0]
    # Numerical identity confirms tap/bounds/light agree with saved baseline.
    p0=predict(c,1.,False)
    err=float(abs(p0-c['base']).max());np.testing.assert_allclose(p0,c['base'],atol=2e-4,rtol=2e-6)
    return err


def blur(a):return cv2.GaussianBlur(a,(0,0),.65,borderType=cv2.BORDER_CONSTANT)


def predict(c,gamma,filter_signal,temporal=(0.,0.)):
    b=c['background'];a=c['instantAlpha'];ball=c['instantBall'];sl=c['slice']
    u=(np.arange(a.shape[2])+.5)/a.shape[2]-.5
    weights=np.exp(temporal[0]*(1-12*u*u)+temporal[1]*2*u);weights/=weights.mean()
    coverage=np.zeros_like(b);coverage[sl]=(a*weights).mean(axis=2)
    linear_bg=power_signed((b-16)/219,gamma)
    light=np.zeros_like(b)
    light[sl]=(a*power_signed((ball-16)/219,gamma)*weights).mean(axis=2)
    if filter_signal:
        signal=light-coverage*linear_bg
        output=linear_bg+blur(signal)
    else:output=linear_bg*(1-blur(coverage))+blur(light)
    return 16+219*power_signed(output,1/gamma)


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--selection',type=Path,required=True);p.add_argument('--output',type=Path,required=True);args=p.parse_args();args.output.mkdir(parents=True,exist_ok=False);start=time.perf_counter()
    run=json.loads((args.run/'results.json').read_text());selection=json.loads((args.selection/'results.json').read_text());ref=json.loads((Path(run['reference'])/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']}
    margins=json.loads((args.run/'residual-margin-data.json').read_text());mr={(r['dataset'],r['frame']):r for r in margins['frames']};rows={(r['dataset'],r['frame']):r for r in run['frames']};cases=[]
    for selected in selection['records']:
        key=selected['dataset'],selected['frame'];row=rows[key];c=prepare(row,args.run,mr[key]);c['identityMaxErrorY']=capture(c,entries[key],row,np.array(run['profiles'][key[0]]),SCANS[ref['model'].split('-')[0]])
        controls=np.load(Path(entries[key]['path'])/'emptyObservedMinusBackground.npy',mmap_mode='r')[1]
        c['emptyEdgeMAEY']=float(np.mean(abs(controls[:,c['edge']])))
        c['emptyEdgeGradientMAEY']=float(np.mean(np.concatenate([abs(np.diff(controls,axis=axis+1))[:,np.take(c['edge'],range(c['edge'].shape[axis]-1),axis=axis)&np.take(c['edge'],range(1,c['edge'].shape[axis]),axis=axis)].ravel() for axis in [0,1]])))
        cases.append(c)
    profiles={}
    for ds in run['profiles']:
        train=[c for c in cases if c['dataset']==ds and c['split']=='train'];profiles[ds]={}
        for order in [False,True]:
            def residual(v):return np.concatenate([((predict(c,v[0],order)-c['observed'])*np.sqrt(1+3*c['edge']))[c['mask']] for c in train])
            result=least_squares(residual,[1.2],bounds=([.5],[3]),diff_step=.002,loss='soft_l1',f_scale=3,max_nfev=30)
            profiles[ds]['signal' if order else 'separate']={'gamma':float(result.x[0]),'nfev':result.nfev,'success':bool(result.success)}
        for with_gamma in [False,True]:
            def residual(v):
                gamma=v[2] if with_gamma else 1.
                return np.concatenate([((predict(c,gamma,False,v[:2])-c['observed'])*np.sqrt(1+3*c['edge']))[c['mask']] for c in train])
            initial=[0.,0.,1.2] if with_gamma else [0.,0.]
            low=[-1.,-1.,.5] if with_gamma else [-1.,-1.];high=[1.,1.,3.] if with_gamma else [1.,1.]
            result=least_squares(residual,initial,bounds=(low,high),diff_step=.002,loss='soft_l1',f_scale=3,max_nfev=30)
            profiles[ds]['temporal-gamma' if with_gamma else 'temporal']={'parameters':result.x.tolist(),'success':bool(result.success),'nfev':result.nfev,'activeBounds':result.active_mask.tolist()}
        print(ds,profiles[ds],flush=True)
    records=[]
    for c in cases:
        folder=args.output/c['dataset']/f"frame-{c['frame']:06d}";folder.mkdir(parents=True)
        variants={'baseline':c['base'],'signal-encoded':predict(c,1.,True),
                  'per-sample-gamma':predict(c,profiles[c['dataset']]['separate']['gamma'],False),
                  'per-sample-gamma-signal':predict(c,profiles[c['dataset']]['signal']['gamma'],True),
                  'per-sample-gamma2.2':predict(c,2.2,False),
                  'temporal':predict(c,1.,False,profiles[c['dataset']]['temporal']['parameters']),
                  'temporal-gamma':predict(c,profiles[c['dataset']]['temporal-gamma']['parameters'][2],False,profiles[c['dataset']]['temporal-gamma']['parameters'][:2])}
        arrays={'observedY':c['observed'],'backgroundY':c['background'],'edgeMask':c['edge'],'mask':c['mask']}
        record={k:c[k] for k in ['dataset','frame','split','noise','edgePixels','identityMaxErrorY','emptyEdgeMAEY','emptyEdgeGradientMAEY']};record['scores']={m:score(c,v) for m,v in variants.items()}
        for m,v in variants.items():arrays[m+'PredictionY']=v;arrays[m+'ResidualY']=c['observed']-v
        np.savez_compressed(folder/'patches.npz',**arrays)
        yy,xx=np.nonzero(c['coverage']>.005);x0=max(0,xx.min()-5);x1=min(c['coverage'].shape[1],xx.max()+6);y0=max(0,yy.min()-5);y1=min(c['coverage'].shape[0],yy.max()+6)
        panels=[(gray(c['observed']),'Observed')]+[(gray(v),m) for m,v in variants.items()]+[(signed_color(c['observed']-v,30),m+' residual') for m,v in variants.items()]
        panels.append((gray(c['background']),'Background'))
        while len(panels)%3:panels.append((np.full_like(gray(c['background']),255),''))
        write_image(folder/'comparison.jpg',np.vstack([np.hstack([tile(im[y0:y1,x0:x1],title,340,240) for im,title in panels[i:i+3]]) for i in range(0,len(panels),3)]))
        record['directory']=str(folder.relative_to(args.output));records.append(record)
    summary={}
    for split in ['train','test']:
        group=[r for r in records if r['split']==split];summary[split]={}
        for mode in records[0]['scores']:
            scores=[r['scores'][mode] for r in group]
            summary[split][mode]={'frames':len(group),'ratioToNoise':sum(s['sumAbsY'] for s in scores)/sum(r['noise'] for r in group),'edgeMAEY':sum(s['edgeSumAbsY'] for s in scores)/sum(s['edgePixels'] for s in scores),'edgeGradientMAEY':sum(s['edgeGradientSumAbsY'] for s in scores)/sum(s['edgeGradientPairs'] for s in scores)}
    out={'profiles':profiles,'summary':summary,'records':records,'seconds':time.perf_counter()-start,'notes':['64 exposure samples and48 disk points; inverse effective Y power response before temporal integration, forward response after filtering/mixing. Brightness/geometry fixed.','Separate filters coverage/light before mixing with observed background; signal filters full linear occlusion contrast before adding observed background. Observed background is a proxy, not recovered latent radiance.','Temporal weight exp(c*(1-12*u*u)+s*2*u), u in[-.5,.5], normalized; bounds c,s[-1,1]. Diagnostic effective exposure weighting, not measured shutter metadata.','Gamma1 separate must reproduce saved baseline numerically. Shared per-clip coefficients fit on selected train only; evaluation positions/light still fitted to own source images. No promotion.']}
    (args.output/'results.json').write_text(json.dumps(out,indent=2)+'\n');print(json.dumps(summary),flush=True)


if __name__=='__main__':
    os.nice(10);os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:8]));cv2.setNumThreads(1);main()
