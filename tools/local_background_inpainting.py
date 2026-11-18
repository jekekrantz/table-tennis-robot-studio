"""Local, non-generative temporal inpainting corrected from a protected annulus.

Only surrounding current-frame pixels enter the fit or model selection. The
caller must mask the full exposure footprint plus localization/ISP uncertainty.
Correction is additive, retaining texture/edges from the temporal prediction.
"""
from dataclasses import dataclass
import cv2
import numpy as np


@dataclass
class LocalPrediction:
    backgrounds: dict
    corrections: dict
    selected: str
    hole: np.ndarray
    ring: np.ndarray
    uncertainty: np.ndarray
    diagnostics: dict


def protected_masks(footprint, margin_px=12, ring_px=12):
    if margin_px<0 or ring_px<1:raise ValueError('Invalid mask margins')
    seed=np.asarray(footprint,bool)
    def dilate(mask,radius):
        if radius==0:return mask.copy()
        kernel=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,2*radius+1))
        return cv2.dilate(mask.astype(np.uint8),kernel)>0
    hole=dilate(seed,margin_px)
    return hole,dilate(hole,ring_px)&~hole


def _fit(image,background,variance,support,design,plane):
    count=int(support.sum());k=3 if plane else 1
    if count<max(32,k*16):return None
    x=design[support,:k];target=(image-background)[support];noise=np.sqrt(variance[support])
    if plane and np.linalg.cond(x.T@x)>100:return None
    # Weak zero correction prior; slope priors refer to the normalized ring scale.
    precision=np.diag([1/32**2]+([1/8**2]*2 if plane else []))
    weights=1/np.maximum(noise,1)**2;c=np.zeros(k)
    for _ in range(12):
        normal=x.T@(weights[:,None]*x)+precision
        candidate=np.linalg.solve(normal,x.T@(weights*target))
        residual=target-x@candidate
        scale=max(1.,1.4826*np.median(abs(residual-np.median(residual))))
        standardized=abs(residual)/np.maximum(noise,scale)
        robust=np.minimum(1,1.5/np.maximum(standardized,1e-9))
        weights=robust/np.maximum(noise,scale)**2
        if np.max(abs(candidate-c))<1e-5:c=candidate;break
        c=candidate
    correction=design[...,:k]@c
    # Abstain rather than clamp a poorly supported extrapolation silently.
    if not np.isfinite(correction).all() or np.max(abs(correction))>40:return None
    covariance=np.linalg.inv(x.T@(weights[:,None]*x)+precision)
    uncertainty=np.sqrt(np.maximum(.25**2,4*np.einsum('...i,ij,...j->...',design[...,:k],covariance,design[...,:k])))
    return correction,uncertainty,{'coefficients':c.tolist(),'ringResidualSigmaY':float(scale),'supportPixels':count}


def predict(image,temporal,variance,valid,footprint,margin_px=12,ring_px=12):
    image=np.asarray(image,float);temporal=np.asarray(temporal,float);variance=np.asarray(variance,float)
    if image.ndim!=2 or any(np.shape(a)!=image.shape for a in [temporal,variance,valid,footprint]):raise ValueError('Aligned 2D patches required')
    hole,ring=protected_masks(footprint,margin_px,ring_px)
    ring &= np.asarray(valid,bool)&np.isfinite(image)&np.isfinite(temporal)&np.isfinite(variance)&(variance>0)
    yy,xx=np.indices(image.shape);ys,xs=np.nonzero(hole)
    cy=float(ys.mean()) if len(ys) else image.shape[0]/2;cx=float(xs.mean()) if len(xs) else image.shape[1]/2
    scale=max(8.,np.sqrt(max(1,hole.sum())/np.pi)+ring_px)
    design=np.stack([np.ones_like(xx),(xx-cx)/scale,(yy-cy)/scale],axis=-1)
    # Spatial blocks, rather than interleaved neighboring pixels, hold out annulus
    # support for selecting complexity. The protected hole is never inspected.
    validation=ring&(((xx//4+2*(yy//4))%4)==0);training=ring&~validation
    selection_cap=np.maximum(8,4*np.sqrt(np.maximum(variance[validation],1)))
    def selection_error(predicted):
        return float(np.mean(np.minimum(abs(image[validation]-predicted[validation]),selection_cap)))
    baseline_error=selection_error(temporal) if validation.any() else None
    selected='none';best=baseline_error;diagnostics={'ringPixels':int(ring.sum()),'holePixels':int(hole.sum()),
        'validationPixels':int(validation.sum()),'selectionTrimmedMaeY':{'none':baseline_error},'fit':{}}
    backgrounds={'none':temporal.copy()};corrections={'none':np.zeros(image.shape)};uncertainties={'none':np.zeros(image.shape)}
    quadrants=set(np.unique(((yy>=cy)*2+(xx>=cx))[ring]).tolist())
    for name,plane in [('offset',False),('plane',True)]:
        if not hole.any() or validation.sum()<16 or (plane and len(quadrants)<3):continue
        fitted=_fit(image,temporal,variance,training,design,plane)
        full=_fit(image,temporal,variance,ring,design,plane)
        if fitted is None or full is None:continue
        correction,uncertainty,info=full
        score=selection_error(temporal+fitted[0])
        diagnostics['selectionTrimmedMaeY'][name]=score;diagnostics['fit'][name]=info
        backgrounds[name]=temporal+correction;corrections[name]=correction;uncertainties[name]=uncertainty
        if score<best-max(.02,.02*best):selected=name;best=score
    diagnostics['selected']=selected;diagnostics['quadrants']=len(quadrants)
    diagnostics['status']='ok' if len(backgrounds)>1 else 'insufficient_or_unreliable_surroundings'
    return LocalPrediction(backgrounds,corrections,selected,hole,ring,uncertainties[selected],diagnostics)
