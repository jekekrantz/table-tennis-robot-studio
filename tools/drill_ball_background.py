"""Correct a small tracker background patch using nearby unoccluded frames."""
import numpy as np

from tools.filter_ball_shadow_proposals import illumination


def predict_patch(reference, measured, neighbors, offsets, seed, velocity, radius):
    yy,xx = np.indices(reference.shape)
    centers = np.asarray(seed) + np.asarray(offsets)[:,None]*np.asarray(velocity)
    clear = ((xx-centers[:,0,None,None])**2+(yy-centers[:,1,None,None])**2
             > (radius+3.)**2)
    samples = np.asarray(neighbors,dtype=float)
    # Require evidence from both sides. Matching before/after samples can
    # repair slow offsets and local texture errors without copying the ball.
    def estimate(ids):
        use = clear[ids]
        count = use.sum(axis=0)
        return np.sum(np.where(use,samples[ids],0.),axis=0)/np.maximum(count,1),count
    before,nb = estimate(slice(0,2))
    after,na = estimate(slice(2,4))
    agree = (nb>0)&(na>0)&(abs(before-after)<12)
    raw = np.where(agree,.5*reference+.25*(before+after),reference)
    ring = (xx-seed[0])**2+(yy-seed[1])**2 > max(20.,radius+6.)**2
    gain,offset = illumination(raw[ring],measured[ring]) or (1.,0.)
    disagreement = np.abs(samples-np.median(samples,axis=0))
    base_variance = (1.4826*np.median(disagreement,axis=0))**2
    variance = np.where(agree,np.maximum(9.,.25*(before-after)**2),np.maximum(9.,base_variance))
    return raw,np.clip(gain*raw+offset,0,255),variance,gain,offset
