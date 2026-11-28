"""Audio-only union candidate generator and cheap 23-feature prescorer.

Model feature order and candidate deduplication match the v3 release. A fit
label must NEVER be used to generate or select a candidate at inference time.
"""
from __future__ import annotations
import numpy as np
from .features import envelope_features, find_events, SR
from .experimental_generator import novelty_peaks, union_prefer_wavefront
from .prescore_features import feature_vector

def propose(wav):
    env=envelope_features(wav)
    old,_=find_events(env)
    attacks,novel=novelty_peaks(env,budget=32)
    times=union_prefer_wavefront(old,attacks,extra_budget=32)
    X=np.asarray([feature_vector(env,novel,int(t),old,attacks) for t in times],dtype=np.float32).reshape(-1,23)
    rows=[]
    for t in times:
        rows.append(dict(microphone_time_ms=float(t),microphone_sample_index=int(round(t*SR/1000)),
          wavefront_proposal=bool(any(abs(t-int(w))<=9 for w in attacks)),
          energy_proposal=bool(any(abs(t-int(o))<=9 for o in old))))
    return rows,X,dict(raw_energy_candidates=len(old),raw_wavefront_candidates=len(attacks),merged_before_ranking=len(times))

def rank(rows,features,prescorer,top=12):
    if len(rows)==0:return []
    ps=prescorer.predict_proba(features)[:,1]
    records=sorted(({**r,'ranking_score':float(p)} for r,p in zip(rows,ps)),key=lambda r:-r['ranking_score'])
    selected=[]
    for r in records:
        if all(abs(r['microphone_time_ms']-o['microphone_time_ms'])>12 for o in selected):selected.append(r)
        if len(selected)>=top:break
    return selected

def adaptive_count(scores,min_candidates=3,max_candidates=12,log_odds_gap=8.,low_confidence_threshold=.5):
    p=np.asarray(scores,dtype=float)
    if len(p)==0:return 0
    if not np.all(np.diff(p)<=1e-10):raise ValueError('scores must be descending')
    if p[0]<low_confidence_threshold:return min(len(p),max_candidates)
    z=np.log(np.clip(p,1e-8,1-1e-8))-np.log1p(-np.clip(p,1e-8,1-1e-8))
    competitive=int(np.sum(z>=z[0]-log_odds_gap))
    return int(min(len(p),max_candidates,max(min_candidates,competitive)))
