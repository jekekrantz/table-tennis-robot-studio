"""Standalone high-recall candidate discovery, independent of camera times.
Different acoustic proposal sources; label timestamps used only in experiment.py.
No proposal is ever selected or windowed using camera impact time.
"""
from __future__ import annotations
import numpy as np
from scipy import ndimage, signal

# 1ms band RMS from existing 48k microphone filterbank

def multimodal_novelty(env, attack_hop=4, noise_window=301):
    """Noise-normalized positive excitation across three physical frequency ranges.
    Output score per ms, event time indexed at the leading edge of the attack.
    This offline version uses centered filters; it is not a causal prototype.
    """
    arr=[]
    for key in ['low','mid','high','energy']:
        x=np.asarray(env[key],np.float64)
        # 4ms RMS energy smooth, linear power preserves transient edge
        power=ndimage.uniform_filter1d(x*x, size=5, mode='nearest')
        base=ndimage.median_filter(power,size=noise_window,mode='nearest')
        # log contrast plus positive temporal derivative at 4ms separation
        s=np.log1p(power/np.maximum(base,1e-12))
        smooth=ndimage.gaussian_filter1d(s,1.25)
        prev=np.pad(smooth[:-attack_hop],(attack_hop,0),mode='edge')
        d=np.maximum(smooth-prev,0)
        # suppress stationary speech with sustained high energy; rewards fast attack
        arr.append(d)
    a=np.stack(arr)
    # simultaneous energy growth in multiple ranges (not all peaks are broadband)
    combined=np.quantile(a,.68,axis=0)*.7 + np.max(a[1:],axis=0)*.3
    return ndimage.gaussian_filter1d(combined,1.2)

def novelty_peaks(env,budget=24,distance=23,prominence=.12):
    s=multimodal_novelty(env)
    pk,props=signal.find_peaks(s,prominence=prominence,distance=distance)
    pk=sorted(pk,key=lambda i:-s[i])[:budget]
    return np.asarray(pk,dtype=np.int32),s

def union_candidates(baseline, extras, extra_budget=24, separation_ms=9):
    """Always keep baseline; extra novelty proposals can be capped separately.
    Suppresses only close duplicates: no reference times available.
    """
    old=sorted(set(map(int,baseline)));out=list(old)
    for cand in extras[:extra_budget]:
        t=int(cand)
        if all(abs(t-z)>separation_ms for z in out):out.append(t)
    return sorted(out)

def prior_score(env,t):
    # A heuristic score for limiting proposals prior to neural ranker
    k=min(max(0,int(t)),len(env['energy'])-1)
    return float(np.log1p(env['z_multi'][k])+.8*np.log1p(env['z_high'][k]))

def causal_novelty(env, attack_hop=4, noise_window=301):
    """Online-compatible novelty where every output at t uses only frames <=t.
    Uses median of preceding 301ms (including current sample), 5ms causal RMS,
    and two causal 3-tap FIR smoothers. Filter state can carry across buffers.
    """
    arr=[]
    for key in ('low','mid','high','energy'):
        x=np.asarray(env[key],dtype=np.float64)
        power=signal.lfilter(np.ones(5)/5.,[1.],x*x)
        base=ndimage.median_filter(power,size=noise_window,origin=noise_window//2,mode='nearest')
        contrast=np.log1p(power/np.maximum(base,1e-12))
        sm=signal.lfilter([.5,.3,.2],[1.],contrast)
        shift=np.pad(sm[:-attack_hop],(attack_hop,0),mode='edge')
        arr.append(np.maximum(sm-shift,0.))
    a=np.stack(arr)
    combined=.7*np.quantile(a,.68,axis=0)+.3*np.max(a[1:],axis=0)
    return signal.lfilter([.5,.3,.2],[1.],combined)

def causal_novelty_peaks(env,budget=32,distance=23,prominence=.12):
    s=causal_novelty(env)
    pk,_=signal.find_peaks(s,prominence=prominence,distance=distance)
    return np.asarray(sorted(pk,key=lambda i:-s[i])[:budget],dtype=np.int32),s

def union_prefer_wavefront(baseline, novelty, extra_budget=32, separation_ms=9):
    """Keep proposed sharp attack ahead of broad energy peaks when close.
    The baseline source is preserved for events missed by the attack detector.
    """
    waves=list(map(int,novelty[:extra_budget]));out=[]
    for t in waves + sorted(set(map(int,baseline))):
        if all(abs(t-z)>separation_ms for z in out):out.append(t)
    return sorted(out)
