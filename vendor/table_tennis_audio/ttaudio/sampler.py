"""Soft audio/vision timing priors for an external (visual) RANSAC engine.

The detector measures acoustic MICROPHONE ARRIVAL in WAV-relative time. Every
hypothesized impact position produces a different acoustic propagation delay.
Audio/video clock offset must be supplied externally. No visual reference time
or inferred impact location is built into the detector.
"""
from __future__ import annotations
from typing import Sequence
import numpy as np
from scipy.special import logsumexp


def _candidate_means(candidates,xyz,mic,offset,speed,drift_ppm):
    d=float(np.linalg.norm(np.asarray(xyz,dtype=float)-np.asarray(mic,dtype=float)))
    if not np.isfinite(d):raise ValueError('Invalid positions')
    t=np.array([float(c['microphone_time_ms'])*.001 for c in candidates],dtype=float)
    return offset+t*(1+drift_ppm*1e-6)-d/speed,d

def _weights(candidates):
    w=np.array([max(0.,float(c.get('relative_audio_proposal_weight',0.))) for c in candidates],float)
    if not np.all(np.isfinite(w)):raise ValueError('Nonfinite candidate weight')
    if w.sum()<=0:w=np.ones(len(candidates))
    return w/w.sum()

def sample_contact_time(rng:np.random.Generator,candidates:list[dict],
                        time_range_camera_s:tuple[float,float],
                        impact_xyz_m:Sequence[float],microphone_xyz_m:Sequence[float],
                        audio_to_camera_offset_s:float,vision_only_mass:float=.35,
                        timing_sigma_s:float=.004,clock_sigma_s:float=0.,
                        speed_sound_m_s:float=343.,clock_drift_ppm:float=0.,
                        geometry_sigma_m:float=0.):
    """Sample a camera-clock contact time inside [lo,hi], never a fixed hard gate.

    `audio_to_camera_offset_s` = camera clock time corresponding to WAV sample 0.
    A positive drift means one WAV second lasts (1 + ppm*1e-6) camera seconds.
    If all acoustic proposals are outside the plausible visual interval, use the
    vision-only uniform branch; do not clip an invalid audio sample to a border.
    """
    lo,hi=map(float,time_range_camera_s)
    if not np.isfinite([lo,hi]).all() or not lo<hi:raise ValueError('invalid camera time window')
    if not 0<=vision_only_mass<=1:raise ValueError('vision_only_mass outside [0,1]')
    if min(timing_sigma_s,clock_sigma_s,geometry_sigma_m)<0 or speed_sound_m_s<=0:
        raise ValueError('invalid physics uncertainty / sound speed')
    total_sigma=np.sqrt(timing_sigma_s**2+clock_sigma_s**2+(geometry_sigma_m/speed_sound_m_s)**2)
    if not candidates or rng.random()<vision_only_mass:
        return dict(contact_camera_time_s=float(rng.uniform(lo,hi)),source='vision_uniform')
    mean,distance=_candidate_means(candidates,impact_xyz_m,microphone_xyz_m,
        float(audio_to_camera_offset_s),speed_sound_m_s,clock_drift_ppm)
    valid=(mean>=lo-max(3*total_sigma,.005))&(mean<=hi+max(3*total_sigma,.005))
    if not np.any(valid):return dict(contact_camera_time_s=float(rng.uniform(lo,hi)),source='vision_uniform_all_audio_outside_window')
    indices=np.flatnonzero(valid);p=_weights(candidates)[indices];p/=p.sum()
    idx=int(rng.choice(indices,p=p));mu=float(mean[idx]);sigma=max(total_sigma,1e-6)
    for _ in range(12):
        sampled=float(rng.normal(mu,sigma))
        if lo<=sampled<=hi:break
    else:sampled=float(rng.uniform(lo,hi))
    return dict(contact_camera_time_s=sampled,source='acoustic_candidate',candidate_index=idx,
       microphone_arrival_ms=float(candidates[idx]['microphone_time_ms']),
       distance_to_microphone_m=distance,propagation_delay_s=float(distance/speed_sound_m_s),
       sampling_sigma_s=float(sigma))

def contact_time_log_likelihood(contact_camera_time_s:float,candidates:list[dict],
                                time_range_camera_s:tuple[float,float],
                                impact_xyz_m:Sequence[float],microphone_xyz_m:Sequence[float],
                                audio_to_camera_offset_s:float,vision_only_mass=.35,
                                timing_sigma_s=.004,clock_sigma_s=0.,speed_sound_m_s=343.,
                                clock_drift_ppm=0.,geometry_sigma_m=0.):
    """Log of mixture density (s^-1) for a trajectory hypothesis's contact time.

    Uniform vision-only component ensures acoustic mismatch has a finite cost.
    CNN scores are uncalibrated; this is a sampling/ranking heuristic, not a
    probabilistically calibrated physical measurement likelihood.
    """
    lo,hi=map(float,time_range_camera_s);t=float(contact_camera_time_s)
    if not lo<hi or not 0<=vision_only_mass<=1:raise ValueError('invalid range or mass')
    if t<lo or t>hi:return -np.inf
    parts=[]
    if vision_only_mass>0:parts.append(np.log(vision_only_mass)-np.log(hi-lo))
    if candidates and vision_only_mass<1:
        mean,_=_candidate_means(candidates,impact_xyz_m,microphone_xyz_m,float(audio_to_camera_offset_s),speed_sound_m_s,clock_drift_ppm)
        sigma=max(float(np.sqrt(timing_sigma_s**2+clock_sigma_s**2+(geometry_sigma_m/speed_sound_m_s)**2)),1e-6)
        z=-.5*((t-mean)/sigma)**2-np.log(sigma*np.sqrt(2*np.pi))
        parts.append(np.log1p(-vision_only_mass)+logsumexp(z+np.log(_weights(candidates))))
    return float(logsumexp(parts)) if parts else -np.inf
