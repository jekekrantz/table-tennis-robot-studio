"""M5 baseline: tiled robust per-pixel linear background and noise prediction.

Periodic/fan models are M7 work. Fits accept explicit foreground exclusions.
"""
from dataclasses import dataclass
from pathlib import Path
import numpy as np


@dataclass
class LinearBackground:
    intercept: np.ndarray
    slope: np.ndarray
    variance: np.ndarray
    support: np.ndarray
    center_time: float
    time_range: tuple

    def predict(self,time,roi=None):
        selection=np.s_[:,:] if roi is None else np.s_[roi[1]:roi[3],roi[0]:roi[2]]
        t=float(time)-self.center_time
        expected=self.intercept[selection]+t*self.slope[selection]
        span=max(self.time_range[1]-self.time_range[0],1e-6)
        outside=max(self.time_range[0]-time,time-self.time_range[1],0)
        variance=self.variance[selection]*(1+(outside/span)**2)
        return expected,variance,self.support[selection]>=4

    def save(self,path):
        np.savez_compressed(path,intercept=self.intercept,slope=self.slope,variance=self.variance,support=self.support,
                            center_time=self.center_time,time_range=np.array(self.time_range),schema='linear-background/v1')

    @classmethod
    def load(cls,path):
        with np.load(path) as d:return cls(d['intercept'],d['slope'],d['variance'],d['support'],float(d['center_time']),tuple(d['time_range']))


def masked_median(values,valid):
    safe=np.where(valid,values,np.nan)
    safe[:,~valid.any(axis=0)]=0
    return np.nanmedian(safe,axis=0)


def fit(frames,times,excluded=None,tile_rows=48,iterations=4):
    frames=np.asarray(frames);times=np.asarray(times,float)
    if frames.ndim!=3 or len(frames)!=len(times) or len(times)<4:raise ValueError('At least four aligned grayscale samples/times required')
    if not np.all(np.isfinite(times)) or np.any(np.diff(times)<=0):raise ValueError('Sample times must be finite and increasing')
    if excluded is not None and np.shape(excluded)!=frames.shape:raise ValueError('Exclusion shape mismatch')
    n,height,width=frames.shape;center=float(np.median(times));t=(times-center).astype(np.float32)[:,None,None]
    intercept=np.empty((height,width),np.float32);slope=intercept.copy();variance=intercept.copy();support=np.empty((height,width),np.uint16)
    for y in range(0,height,tile_rows):
        region=np.s_[:,y:y+tile_rows,:];values=frames[region].astype(np.float32)
        valid=np.isfinite(values) if excluded is None else np.isfinite(values)&~excluded[region]
        safe=np.where(valid,values,np.nan)
        base=masked_median(values,valid);beta=np.zeros_like(base)
        for _ in range(iterations):
            residual=values-base-t*beta
            sigma=np.maximum(2,1.4826*masked_median(abs(residual-masked_median(residual,valid)),valid))
            weights=np.where(valid,np.minimum(1,1.5*sigma/np.maximum(abs(residual),1e-6)),0)
            clean=np.where(valid,values,0);a=weights.sum(0);b=(weights*t).sum(0);c=(weights*t*t).sum(0);d=(weights*clean).sum(0);e=(weights*t*clean).sum(0);det=a*c-b*b
            beta=np.divide(a*e-b*d,det,out=np.zeros_like(base),where=det>1e-6)
            base=np.divide(d-beta*b,a,out=np.zeros_like(base),where=a>0)
        residual=values-base-t*beta
        sigma=np.maximum(2,1.4826*masked_median(abs(residual-masked_median(residual,valid)),valid))
        count=np.sum(valid&(abs(residual)<=3*sigma),axis=0)
        intercept[y:y+tile_rows]=np.nan_to_num(base);slope[y:y+tile_rows]=np.nan_to_num(beta)
        variance[y:y+tile_rows]=np.nan_to_num(sigma*sigma,nan=65536);support[y:y+tile_rows]=count
    return LinearBackground(intercept,slope,variance,support,center,(float(times[0]),float(times[-1])))
