"""48 kHz offline acoustic DSP; no camera timestamps in inference."""
from __future__ import annotations
import numpy as np
from scipy import signal, ndimage
SR = 48000
BANDS = {'low':(300,2200),'mid':(2200,6000),'high':(6000,14500)}
SOS = {name:signal.butter(3, band, btype='bandpass',fs=SR,output='sos') for name,band in BANDS.items()}
SOS['energy'] = signal.butter(3,2500,btype='highpass',fs=SR,output='sos')

def rms_ms(y):
    n=len(y)//48
    if n < 1: return np.empty(0,dtype=float)
    return np.sqrt(np.mean(np.asarray(y[:n*48]).reshape(n,48)**2,axis=1)+1e-13)

def envelope_features(wav):
    x=np.asarray(wav,dtype=np.float64).reshape(-1)
    if len(x)<SR//20: raise ValueError('Audio shorter than 50 ms')
    env={key:rms_ms(signal.sosfilt(sos,x)) for key,sos in SOS.items()}
    env['raw']=rms_ms(x)
    e=env['energy']
    med=ndimage.median_filter(e,size=201,mode='nearest')
    env['z_energy']=e/np.maximum(med,1e-5)
    high=env['high'];env['z_high']=high/np.maximum(ndimage.median_filter(high,size=201,mode='nearest'),2e-6)
    multi=np.sqrt(env['mid']**2+env['high']**2)
    env['z_multi']=multi/np.maximum(ndimage.median_filter(multi,size=201,mode='nearest'),1e-5)
    env['flux']=np.maximum(0,np.log(np.maximum(multi,1e-7))-np.log(np.maximum(np.roll(multi,5),1e-7)))
    return env

def find_candidates(env,threshold=3,max_count=120):
    z=env['z_energy']
    peaks,_=signal.find_peaks(z,distance=25,height=threshold,prominence=1.6)
    if len(peaks)>max_count: peaks=peaks[np.argsort(z[peaks])[-max_count:]]
    return np.asarray(sorted(peaks),dtype=int)

def smooth_contrast(env,width_ms=8):
    combined=[]
    for k in ('energy','mid','high'):
        e=env[k]
        avg=np.sqrt(ndimage.uniform_filter1d(e*e,size=width_ms,mode='nearest')+1e-12)
        bg=ndimage.median_filter(avg,size=241,mode='nearest')
        combined.append(avg/np.maximum(bg,5e-6))
    return np.maximum(.3*combined[0]+.7*combined[1],.3*combined[0]+.7*combined[2])

def find_events(env,smoothed_threshold=1.30,max_smoothed=90):
    raw=find_candidates(env,3.)
    z=smooth_contrast(env)
    peaks,_=signal.find_peaks(z,height=smoothed_threshold,prominence=.12,distance=32)
    if len(peaks)>max_smoothed:peaks=peaks[np.argsort(z[peaks])[-max_smoothed:]]
    merge=sorted([(int(t),'raw') for t in raw]+[(int(t),'smoothed') for t in peaks])
    groups=[]
    for t,origin in merge:
        if groups and t-groups[-1][-1][0]<=17:groups[-1].append((t,origin))
        else:groups.append([(t,origin)])
    times=[]
    for group in groups:
        r=[t for t,o in group if o=='raw']
        if r:t=max(r,key=lambda i:env['z_energy'][i])
        else:t=max((t for t,o in group),key=lambda i:z[i])
        times.append(int(t))
    return sorted(set(times)),z
