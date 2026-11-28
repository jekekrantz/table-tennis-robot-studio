"""Deployable offline audio-to-RANSAC proposals, with recoverable CNN pruning.

The original v3 generator and full-38 model are reused without reference-time
input. This API accepts microphone WAV audio, not camera-derived timing labels.
"""
from __future__ import annotations
from pathlib import Path
import joblib
import numpy as np
import soundfile as sf
import torch
from scipy import signal
from .features import SR
from .generator import propose,rank,adaptive_count
from .network import (LearnedFilterbank,stft_patch,stft_spectrogram,
                      stft_patches_from_spectrogram)

MODEL_ROOT=Path(__file__).resolve().parents[1]/'models'

def read_audio(path):
    x,sr=sf.read(str(path),dtype='float32',always_2d=True)
    x=x.mean(axis=1).astype('float32')
    if sr!=SR:x=signal.resample_poly(x,SR,sr).astype('float32')
    return x

def _scores(cnn,wav,rows,device):
    if not rows:return []
    x=stft_patch(wav,[r['microphone_time_ms'] for r in rows])
    with torch.inference_mode():
        logits=cnn(torch.from_numpy(x).to(device)).cpu().numpy()
    return [{**row,'cnn_logit':float(z),'cnn_impact_score':float(1/(1+np.exp(-np.clip(z,-60,60))))}
            for row,z in zip(rows,logits)]

def _weights(rows):
    if not rows:return []
    a=[]
    for r in rows:
        if 'cnn_logit' in r:a.append(float(np.clip(r['cnn_logit'],-20,20)))
        else:
            p=float(np.clip(r['ranking_score'],1e-8,1-1e-8));a.append(float(np.log(p/(1-p))))
    logits=np.asarray(a)
    w=np.exp((logits-max(logits))/3)+0.05
    w=w/w.sum()
    return [{**{k:v for k,v in r.items() if k!='relative_audio_proposal_weight'},
             'relative_audio_proposal_weight':float(p),
             # Conservative *algorithmic* onset uncertainty; NOT validated clock uncertainty
             'nominal_onset_sigma_ms':4.0} for r,p in zip(rows,w)]

class AudioImpactSystem:
    def __init__(self,prescorer_path=None,cnn_path=None,device='cpu',threads=1):
        self.device=device
        if threads is not None:torch.set_num_threads(int(threads))
        self.prescorer=joblib.load(str(prescorer_path or MODEL_ROOT/'prescorer.joblib'))
        ck=torch.load(str(cnn_path or MODEL_ROOT/'cnn.pt'),map_location=device,weights_only=False)
        self.cnn=LearnedFilterbank(int(ck['filters']),int(ck['width'])).to(device)
        self.cnn.load_state_dict(ck['state_dict']);self.cnn.eval()
        self.metadata={k:v for k,v in ck.items() if k!='state_dict'}

    def score_audio_range(self,wav,step_ms=4.,batch_size=512):
        """Return the CNN impact response over the full WAV-relative audio range.

        Scores are uncalibrated sigmoid outputs. The default 4 ms spacing matches
        the model's STFT hop; a smaller spacing evaluates overlapping equivalent
        patches and does not add temporal resolution to the model.
        """
        wav=np.asarray(wav,dtype='float32').reshape(-1)
        if len(wav)<SR//20:raise ValueError('Audio shorter than 50 ms')
        if not np.isfinite(step_ms) or step_ms<=0:raise ValueError('step_ms must be positive')
        if int(batch_size)<=0:raise ValueError('batch_size must be positive')
        duration_ms=len(wav)*1000./SR
        times=np.arange(0.,duration_ms,step_ms,dtype=np.float32)
        if len(times)==0 or not np.isclose(times[-1],duration_ms):
            times=np.append(times,np.float32(duration_ms))
        spec=stft_spectrogram(wav)
        logits=np.empty(len(times),dtype=np.float32)
        with torch.inference_mode():
            for start in range(0,len(times),int(batch_size)):
                end=min(start+int(batch_size),len(times))
                patches=stft_patches_from_spectrogram(spec,times[start:end])
                logits[start:end]=self.cnn(torch.from_numpy(patches).to(self.device)).cpu().numpy()
        scores=1./(1.+np.exp(-np.clip(logits,-60,60)))
        return dict(times_ms=times,impact_scores=scores,cnn_logits=logits,
                    score_calibrated=False,
                    time_coordinates='WAV-relative microphone sound arrival')

    def infer(self,wav,min_candidates=3,max_pool=12,prescore_gap=8.,cnn_gap=10.,
              expand_on_low_confidence=True):
        wav=np.asarray(wav,dtype='float32').reshape(-1)
        rows,feats,counts=propose(wav)
        pool=rank(rows,feats,self.prescorer,top=max_pool)
        n=adaptive_count([x['ranking_score'] for x in pool],min_candidates,max_pool,prescore_gap,.5)
        scored=sorted(_scores(self.cnn,wav,pool[:n],self.device),key=lambda v:-v['cnn_logit'])
        if scored:
            best=scored[0]['cnn_logit']
            n2=len(scored) if expand_on_low_confidence and best<0 else max(1,sum(v['cnn_logit']>=best-cnn_gap for v in scored))
        else:n2=0
        active=_weights(scored[:n2])
        return dict(audio_candidates=active,
          deferred_scored_candidates=scored[n2:],deferred_unscored_candidates=pool[n:],
          initial_ransac_candidates=len(active),cnn_candidates_evaluated=len(scored),
          total_acoustic_pool=len(pool),**counts,
          policy=dict(prescore_min_candidates=min_candidates,max_pool=max_pool,prescore_gap=prescore_gap,
          cnn_logit_gap=cnn_gap,vision_only_sampling_mass=.35,cnn_score_calibrated=False,
          offline=True,arrival_time_coordinates='WAV-relative microphone sound arrival',
          clock_offset_provided_by_caller=True,
          notes='No camera impact-time guidance used; defer candidates rather than deleting them'))

    def expand(self,result,wav,target=12):
        """Call when visual RANSAC fit fails. Does not itself access images."""
        out={**result}
        active=list(result['audio_candidates']);scored=list(result['deferred_scored_candidates']);unscored=list(result['deferred_unscored_candidates'])
        needed=max(0,min(int(target)-len(active),len(scored)+len(unscored)))
        k=min(needed,len(scored));promoted=scored[:k];scored=scored[k:]
        m=needed-k
        if m:
            promoted+=_scores(self.cnn,wav,unscored[:m],self.device);unscored=unscored[m:]
        out['audio_candidates']=_weights(active+promoted)
        out['deferred_scored_candidates']=scored
        out['deferred_unscored_candidates']=unscored
        out['initial_ransac_candidates']=len(out['audio_candidates'])
        out['cnn_candidates_evaluated']=result['cnn_candidates_evaluated']+m
        out['expanded_due_to_visual_fit_failure']=True
        return out
