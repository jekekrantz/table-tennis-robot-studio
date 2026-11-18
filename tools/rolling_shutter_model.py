"""Patch-only row-exposure sphere renderer; scan geometry is explicit."""
import cv2
import numpy as np

BASIS_NAMES=('coverage','front','overhead','softOverhead')
LIGHT_CHANNELS={'L0':(0,1),'L1':(0,2),'L2':(0,2,1),'L3':(0,3,1)}


def render_basis(times,projected,roi,image_shape,exposure,normal_z,skew=0.,axis='y',offset=(0.,0.),samples=32,psf=.65):
    """Times are relative to the nominal frame midpoint, in seconds.

    normal_z maps camera-right, camera-up, camera-toward-viewer normals to
    table-world vertical. Offset moves projected centers BEFORE row integration.
    Each pixel's exposure interval uses its own encoded scan coordinate.
    """
    times=np.asarray(times);projected=np.asarray(projected);x0,y0,x1,y1=roi;h,w=image_shape
    out=np.zeros((y1-y0,x1-x0,4),np.float32)
    radius=projected[:,2]/2
    # Conservative bound over the entire cached time window, never over a
    # completed bitmap. Applying PSF outside this support would be all zeros.
    ax=max(x0,int(np.floor(np.min(projected[:,0]+offset[0]-radius)))-4)
    bx=min(x1,int(np.ceil(np.max(projected[:,0]+offset[0]+radius)))+5)
    ay=max(y0,int(np.floor(np.min(projected[:,1]+offset[1]-radius)))-4)
    by=min(y1,int(np.ceil(np.max(projected[:,1]+offset[1]+radius)))+5)
    if bx<=ax or by<=ay:return out
    xx=np.arange(ax,bx,dtype=np.float32)[None,:,None];yy=np.arange(ay,by,dtype=np.float32)[:,None,None]
    coordinate=(np.arange(ay,by)+.5)/h-.5 if axis=='y' else (np.arange(ax,bx)+.5)/w-.5
    query=coordinate[:,None]*skew+exposure*((np.arange(samples)+.5)/samples-.5)[None,:]
    if query.min()<times[0]-1e-9 or query.max()>times[-1]+1e-9:raise ValueError('Cached time interval does not cover row exposure')
    p=np.stack([np.interp(query,times,projected[:,j]) for j in range(3)],axis=-1).astype(np.float32)
    if axis=='y':cx=p[:,None,:,0]+offset[0];cy=p[:,None,:,1]+offset[1];r=p[:,None,:,2]/2
    else:cx=p[None,:,:,0]+offset[0];cy=p[None,:,:,1]+offset[1];r=p[None,:,:,2]/2
    dx=xx-cx;dy=cy-yy;distance=np.sqrt(dx*dx+dy*dy)
    alpha=np.clip(r+.5-distance,0,1);nx=dx/np.maximum(r,.1);ny=dy/np.maximum(r,.1)
    nz=np.sqrt(np.maximum(0,1-nx*nx-ny*ny))
    up=nx*normal_z[0]+ny*normal_z[1]+nz*normal_z[2]
    top=np.maximum(0,up)
    # Axisymmetric soft source: half vertical, half a uniform angular ring
    # around world-up. Analytic azimuthal mean of max(0,a+b*cos(phi)).
    a=up/np.sqrt(1+.35**2);b=.35*np.sqrt(np.maximum(0,1-np.clip(up,-1,1)**2))/np.sqrt(1+.35**2)
    angle=np.arccos(np.clip(-a/np.maximum(b,1e-8),-1,1))
    ring=np.where(a>=b,a,np.where(a<=-b,0,(a*angle+b*np.sin(angle))/np.pi))
    soft=.5*top+.5*ring
    values=np.stack([alpha.mean(axis=2),(alpha*nz).mean(axis=2),(alpha*top).mean(axis=2),(alpha*soft).mean(axis=2)],axis=-1)
    out[ay-y0:by-y0,ax-x0:bx-x0]=values
    if psf>0:out=cv2.GaussianBlur(out,(0,0),psf,borderType=cv2.BORDER_CONSTANT)
    return out


def prediction(background,basis,light,coefficients):
    return background*(1-basis[...,0])+basis[...,LIGHT_CHANNELS[light]]@np.asarray(coefficients)
