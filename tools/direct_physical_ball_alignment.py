"""Joint physical-trajectory alignment against cached I-background patches."""
import time
from pathlib import Path
import numpy as np
import cv2
from scipy.optimize import least_squares
from tools.fit_physics_ball_trajectory import ModelBridge,Projector
from tools.rolling_shutter_model import render_basis,LIGHT_CHANNELS
from tools.evaluate_ball_rendering_models import SCANS

ROOT=Path(__file__).resolve().parent.parent
ORDER=['launchTimeSec','speedMps','elevationDeg','aimDeg','spinRps']
SCALES=np.array([.01,.5,1.,1.,10.])
FINITE_STEP=np.array([.003,.004,.005,.005,.005])


def contribution(background,basis,light,coefficients):
    """Predicted I-B includes background OCCLUSION, not just ball emission."""
    return basis[...,LIGHT_CHANNELS[light]]@np.asarray(coefficients)-background*basis[...,0]


def project_positions(points,projector):
    points=np.asarray(points,float).copy()
    if projector.table_symmetry_180:points[:,0]=projector.table_length-points[:,0];points[:,1]*=-1
    delta=points-projector.position;depth=delta@projector.forward
    if np.any(depth<=.02):raise ValueError('Trajectory projects behind camera')
    return np.column_stack([projector.cx+projector.fx*(delta@projector.right)/depth,
        projector.cy-projector.fy*(delta@projector.up)/depth,projector.fx*projector.ball_diameter/depth,depth])


class DirectAlignment:
    def __init__(self,config,items,scan,light,coefficients,samples=32):
        self.config=config;self.items=items;self.scan=scan;self.light=light;self.coefficients=coefficients;self.samples=samples
        self.projector=Projector(config['camera'],1);self.bridge=ModelBridge(ROOT);self.grid=np.arange(-.006,.0060001,.00025)
        self.audio_time=config['capture'].get('bounceAudioTimeSec');self.audio_sigma=max(.001,float(config['capture'].get('bounceAudioSigmaSec',.02)))
        # One audio event gets approximately one typical ball footprint's weight,
        # not one copy per image pixel or an arbitrary command prior.
        self.audio_weight=float(np.median([max(1,(item['referenceAlpha']>.01).sum()) for item in items]))
        self.evaluations=0;self.trace=[];self.last=None

    def close(self):self.bridge.close()

    def simulate(self,parameters,items=None):
        items=self.items if items is None else items
        times=[float(item['entry']['timeSeconds']+dt) for item in items for dt in self.grid]
        values=dict(zip(ORDER,map(float,parameters)))
        result=self.bridge.request({'type':'simulateRobotShot','output':'positions','calibration':self.config['calibration'],'robotPose':self.config['robotPose'],
            'shot':values,'launchTimeSec':values['launchTimeSec'],'times':times,'maxBounces':3})
        if any(p is None for p in result['positions']):raise ValueError('Physical candidate does not cover observations')
        points=np.asarray(result['positions'],float).reshape(len(items),len(self.grid),3);output=[]
        for item,positions in zip(items,points):
            t=self.grid.copy();positions=positions.copy()
            # Include contact exactly, preserving the corner instead of blending
            # pre/post-bounce motion across a coarse interpolation interval.
            for bounce in result['bounces']:
                dt=float(bounce['t']-item['entry']['timeSeconds'])
                if t[0]<dt<t[-1] and np.min(abs(t-dt))>1e-9:
                    at=np.searchsorted(t,dt);t=np.insert(t,at,dt)
                    positions=np.insert(positions,at,[bounce['position'][k] for k in ['x','y','z']],axis=0)
            output.append((t,project_positions(positions,self.projector)))
        return output,result['bounces']

    def render(self,item,trajectory):
        p=item['patch'];skew,axis=SCANS[self.scan]
        return render_basis(*trajectory,p['roi'],p['imageShape'],float(p['exposureSeconds']),p['normalZ'],skew,axis,samples=self.samples)

    def evaluate(self,parameters,level=1.,keep=False):
        trajectories,bounces=self.simulate(parameters);residuals=[];sad=0.;rendered=[]
        for item,trajectory in zip(self.items,trajectories):
            p=item['patch'];basis=self.render(item,trajectory)
            model=contribution(p['backgroundY'],basis,self.light,self.coefficients)
            observed=p['observedMinusBackgroundY'];mask=p['searchMask']
            if level!=1:
                size=(max(1,round(model.shape[1]*level)),max(1,round(model.shape[0]*level)))
                model=cv2.resize(model,size,interpolation=cv2.INTER_AREA);observed=cv2.resize(observed,size,interpolation=cv2.INTER_AREA)
                mask=cv2.resize(mask.astype(np.uint8),size,interpolation=cv2.INTER_NEAREST)>0
            residual=observed[mask]-model[mask]
            residuals.append(residual);sad+=float(abs(residual).sum())/(level*level)
            if keep:rendered.append(basis)
        audio=0.
        if self.audio_time is not None:audio=(float(bounces[0]['t'])-self.audio_time)/self.audio_sigma if bounces else 100.
        residuals.append(np.array([self.audio_weight*level*level*audio]))
        self.evaluations+=1
        self.trace.append({'evaluation':self.evaluations,'level':level,'parameters':dict(zip(ORDER,map(float,parameters))),'sumAbsY':sad,'audioResidualSigma':audio})
        return np.concatenate(residuals),{'sumAbsY':sad,'audioResidualSigma':audio,'bounces':bounces},rendered,trajectories

    def optimize(self,initial,anchor,max_nfev=35):
        initial=np.asarray(initial,float);anchor=np.asarray(anchor,float)
        low=np.maximum(anchor-np.array([.04,2,6,6,40]),[anchor[0]-.04,2,-15,-25,-60])
        high=np.minimum(anchor+np.array([.04,2,6,6,40]),[anchor[0]+.04,12,32,25,60])
        current=np.clip(initial,low+1e-8,high-1e-8);stages=[]
        for level in [.5,1.]:
            base=current.copy();stored={}
            def residual(q):
                key=tuple(q)
                if key not in stored:
                    parameters=base+q*SCALES
                    stored[key]=self.evaluate(parameters,level)[0]
                    if len(stored)>16:
                        stored.pop(next(iter(stored)))
                return stored[key]
            def jacobian(q):
                value=residual(q);columns=[]
                for j,h0 in enumerate(FINITE_STEP):
                    h=h0*(.25 if level==1 else 1.)
                    plus=q.copy();minus=q.copy();plus[j]+=h;minus[j]-=h
                    if base[j]+plus[j]*SCALES[j]>=high[j]:columns.append((value-residual(minus))/h)
                    elif base[j]+minus[j]*SCALES[j]<=low[j]:columns.append((residual(plus)-value)/h)
                    else:columns.append((residual(plus)-residual(minus))/(2*h))
                return np.column_stack(columns)
            before=self.evaluate(current,level)[1]
            fit=least_squares(residual,np.zeros(5),jac=jacobian,bounds=((low-base)/SCALES,(high-base)/SCALES),
                loss='soft_l1',f_scale=.5,xtol=1e-5,ftol=1e-6,gtol=1e-4,max_nfev=max_nfev)
            candidate=base+fit.x*SCALES;after=self.evaluate(candidate,level)[1]
            # Preserve the initializer if robust/smoothed numerical optimization
            # fails to improve the user's exact summed absolute image residual.
            accepted=after['sumAbsY']<before['sumAbsY']
            if accepted:current=candidate
            stages.append({'level':level,'before':before,'candidateAfter':after,'accepted':accepted,'parameters':dict(zip(ORDER,map(float,current))),
                           'evaluations':fit.nfev,'success':bool(fit.success),'message':fit.message})
        return current,stages
