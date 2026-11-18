"""Robust per-pixel trend + validated harmonic background, in decoded8-bit Y.

Fit does not use the protected moving-object interval. Frequencies are proposed
from training tile traces; a separate selection set decides whether to keep them.
Final test frames are never used in either operation.
"""
from dataclasses import dataclass
import numpy as np
from scipy.signal import lombscargle,find_peaks
from scipy.optimize import minimize_scalar


@dataclass
class Background:
    coefficients: np.ndarray
    variance: np.ndarray
    support: np.ndarray
    origin: float
    span: float
    frequencies: tuple

    def design(self,times):
        t=np.asarray(times,float)-self.origin
        columns=[np.ones_like(t),t/self.span]
        for f in self.frequencies:columns.extend([np.sin(2*np.pi*f*t),np.cos(2*np.pi*f*t)])
        return np.column_stack(columns)

    def predict(self,time,roi=None):
        select=np.s_[:,:] if roi is None else np.s_[roi[1]:roi[3],roi[0]:roi[2]]
        mean=np.einsum('k,khw->hw',self.design([time])[0],self.coefficients[:,select[0],select[1]])
        return mean,self.variance[select],self.support[select]>=max(8,self.coefficients.shape[0]*2)

    def save(self,path):
        np.savez_compressed(path,coefficients=self.coefficients,variance=self.variance,support=self.support,
                            origin=self.origin,span=self.span,frequencies=np.array(self.frequencies),schema='robust-harmonic-background/v1')

    @classmethod
    def load(cls,path):
        with np.load(path,allow_pickle=False) as saved:
            if str(saved['schema'])!='robust-harmonic-background/v1':
                raise ValueError('Unsupported background model schema')
            return cls(saved['coefficients'],saved['variance'],saved['support'],
                       float(saved['origin']),float(saved['span']),tuple(saved['frequencies'].tolist()))


def fit(images,times,frequencies=(),tile_rows=24,iterations=7):
    images=np.asarray(images);times=np.asarray(times,float)
    if images.ndim!=3 or len(images)!=len(times) or len(times)<12 or np.any(np.diff(times)<=0):
        raise ValueError('At least12 increasing, aligned grayscale samples required')
    origin=float(np.median(times));span=max(float(np.ptp(times)),1)
    n,h,w=images.shape;k=2+len(frequencies)*2
    model=Background(np.empty((k,h,w),np.float32),np.empty((h,w),np.float32),np.empty((h,w),np.uint16),origin,span,tuple(frequencies))
    design=model.design(times);inverse=np.linalg.pinv(design,rcond=1e-6)
    for y in range(0,h,tile_rows):
        values=images[:,y:y+tile_rows].astype(np.float32).reshape(n,-1)
        c=inverse@values
        for _ in range(iterations):
            residual=values-design@c
            sigma=np.maximum(1,1.4826*np.median(abs(residual-np.median(residual,axis=0)),axis=0))
            # Preconditioned Huber steps: bound each sample's influence without
            # materializing a separate NxKxK weighted normal matrix per pixel.
            c+=inverse@np.clip(residual,-2.5*sigma,2.5*sigma)
        residual=values-design@c
        sigma=np.maximum(1,1.4826*np.median(abs(residual-np.median(residual,axis=0)),axis=0))
        shape=(min(tile_rows,h-y),w)
        model.coefficients[:,y:y+tile_rows]=c.reshape((k,*shape))
        model.variance[y:y+tile_rows]=(sigma*sigma).reshape(shape)
        model.support[y:y+tile_rows]=(abs(residual)<=3*sigma).sum(axis=0).reshape(shape)
    return model


def candidate_frequencies(images,times,fps,limit=3):
    n,h,w=images.shape
    traces=np.stack([images[:,y*h//6:(y+1)*h//6,x*w//8:(x+1)*w//8].mean(axis=(1,2)) for y in range(6) for x in range(8)],axis=1)
    t=np.asarray(times)-np.mean(times);design=np.column_stack([np.ones(n),t])
    traces=traces-design@np.linalg.lstsq(design,traces,rcond=None)[0]
    u,s,_=np.linalg.svd(traces,full_matrices=False)
    frequencies=np.arange(.8,min(118,fps/2-.5),.08);power=np.zeros(len(frequencies))
    for j in range(min(3,u.shape[1])):
        signal=u[:,j]*s[j]
        if np.std(signal)<.03:continue
        power+=lombscargle(t,signal,2*np.pi*frequencies,normalize=True)*(s[j]**2)
    peaks,_=find_peaks(power,distance=6);peaks=sorted(peaks,key=lambda i:power[i],reverse=True)
    result=[]
    for index in peaks:
        f=float(frequencies[index])
        if any(abs(f-v)<.5 for v in result):continue
        def objective(freq):
            x=np.column_stack([np.sin(2*np.pi*freq*t),np.cos(2*np.pi*freq*t)])
            projected=x@np.linalg.lstsq(x,traces,rcond=None)[0]
            return float(np.sum((traces-projected)**2))
        f=float(minimize_scalar(objective,bounds=(max(.5,f-.08),f+.08),method='bounded').x)
        result.append(f)
        if len(result)>=limit:break
    return result


def prediction_error(model,images,times):
    error=[]
    for image,time in zip(images,times):
        predicted,_,valid=model.predict(time)
        error.append(float(np.mean(np.minimum(abs(image.astype(float)-predicted)[valid],20))))
    return float(np.mean(error))


def select_frequencies(train,train_times,selection,selection_times,fps):
    choices=candidate_frequencies(train,train_times,fps);accepted=[];history=[]
    baseline=prediction_error(fit(train,train_times),selection,selection_times);best=baseline
    for frequency in choices:
        score=prediction_error(fit(train,train_times,accepted+[frequency]),selection,selection_times)
        keep=score<best-max(.02,best*.02)
        history.append({'frequencyHz':frequency,'selectionTrimmedMaeY':score,'accepted':bool(keep)})
        if keep:accepted.append(frequency);best=score
    return accepted,{'linearSelectionTrimmedMaeY':baseline,'selectedSelectionTrimmedMaeY':best,'candidates':history}
