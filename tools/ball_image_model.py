"""Projected40mm-sphere coverage integrated over an exposure, without pose fitting."""
import cv2
import numpy as np
from scipy.optimize import minimize


def render(projected,roi,psf_sigma=.65):
    x0,y0,x1,y1=roi;yy,xx=np.mgrid[y0:y1,x0:x1]
    alpha=np.zeros(xx.shape,np.float32);shade=alpha.copy()
    if len(projected)==0:return alpha,shade
    for x,y,diameter,*_ in projected:
        radius=diameter/2;distance=np.sqrt((xx-x)**2+(yy-y)**2)
        coverage=np.clip(radius+.5-distance,0,1)
        alpha+=coverage
        shade+=coverage*np.sqrt(np.maximum(0,1-(distance/max(radius,.1))**2))
    alpha/=len(projected);shade/=len(projected)
    if psf_sigma>0:
        alpha=cv2.GaussianBlur(alpha,(0,0),psf_sigma,borderType=cv2.BORDER_CONSTANT)
        shade=cv2.GaussianBlur(shade,(0,0),psf_sigma,borderType=cv2.BORDER_CONSTANT)
    return alpha,shade


def expected(background,alpha,shade,radiance):
    return background*(1-alpha)+radiance[0]*alpha+radiance[1]*shade


def fit_radiance(records,mode):
    design=[];targets=[];noise=[]
    for record in records:
        alpha,shade=record[mode];keep=alpha>.025
        design.append(np.column_stack([alpha[keep],shade[keep]]))
        targets.append((record['image']-record['background']*(1-alpha))[keep])
        noise.append(np.sqrt(record['variance'][keep]))
    a=np.vstack(design);b=np.concatenate(targets);sigma=np.concatenate(noise)
    def objective(p):
        r=(a@p-b)/sigma;absolute=abs(r);derivative=np.clip(r,-4,4)
        value=np.where(absolute<=4,.5*r*r,4*absolute-8).mean()
        gradient=a.T@(derivative/sigma)/len(r)
        return value,gradient
    result=minimize(objective,[100,80],jac=True,method='SLSQP',bounds=[(0,255),(0,255)],
                    constraints=[{'type':'ineq','fun':lambda p:255-p.sum(),'jac':lambda p:np.array([-1.,-1.])}],
                    options={'ftol':1e-7,'maxiter':100})
    if not result.success:raise RuntimeError('Radiance calibration failed: '+result.message)
    return result.x


def foreground_component(image,background,variance,center):
    difference=image.astype(float)-background
    mask=(abs(difference)>np.maximum(8,4*np.sqrt(variance))).astype(np.uint8)
    count,labels,stats,_=cv2.connectedComponentsWithStats(mask)
    chosen=None;distance=float('inf')
    for label in range(1,count):
        if not 5<=stats[label,cv2.CC_STAT_AREA]<=2500:continue
        pixels=labels==label;weights=np.maximum(abs(difference)-2*np.sqrt(variance),0)*pixels
        yy,xx=np.indices(image.shape);mass=weights.sum()
        if mass<=0:continue
        centroid=np.array([(weights*xx).sum()/mass,(weights*yy).sum()/mass])
        error=float(np.linalg.norm(centroid-center))
        if error<distance:chosen=(pixels,weights,centroid);distance=error
    return chosen


def moments(weights,direction):
    yy,xx=np.indices(weights.shape);mass=weights.sum()
    if mass<=1e-6:return None
    center=np.array([(weights*xx).sum()/mass,(weights*yy).sum()/mass])
    dx=xx-center[0];dy=yy-center[1];cov=np.array([[(weights*dx*dx).sum(),(weights*dx*dy).sum()],[(weights*dx*dy).sum(),(weights*dy*dy).sum()]])/mass
    direction=np.array(direction,float,copy=True);direction/=max(np.linalg.norm(direction),1e-8);normal=np.array([-direction[1],direction[0]])
    along=float(direction@cov@direction);across=float(normal@cov@normal)
    return {'center':center.tolist(),'alongVariancePx2':along,'acrossVariancePx2':across,
            'equivalentStraightStreakPx':float(np.sqrt(max(0,12*(along-across))))}
