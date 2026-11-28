"""Fit table-relative 3D ball trajectories to image detections without robot pose."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.fit_physics_ball_trajectory import Projector
from tools.trajectory_impact_audio import RecordingAudio


BOOTSTRAP_SIGMA_PX = 4.
MIN_SIGMA_PX = 2.
FULL_WEIGHT_SIGMAS = 1.5
LAPLACE_TAIL_SCALE = 1.5
OUTLIER_SIGMAS = 3.
TIME_SCALE = .2
GRAVITY = 9.81
BASE_VOTE = 1.
QUALITY_BONUS = 1.  # At the cap, quality supplies half of the vote.
REFINEMENT_PASSES = 60
NOISE_DECAY = .90
INITIAL_EXCESS_SIGMA_PX = 20.
QUALITY_CAP = 8000.
QUALITY_SCALE = 100.
AUDIO_SCORE_WEIGHT = 4.
TEMPORAL_GAP_GRACE_OPPORTUNITIES = 6
TEMPORAL_GAP_PENALTY_PER_OPPORTUNITY = 1.
TEMPORAL_GAP_QUADRATIC_PENALTY = .02


def temporal_gap_penalty(times, accepted, opportunities=None):
    """Penalize unsupported stretches inside a candidate-supported trajectory.

    `times` contains the ordered measurement opportunities, not every video
    frame. Leading and trailing unobserved regions are intentionally free; only
    gaps between two accepted measurements are charged. Six missed proposal
    frames are tolerated, then each additional missed opportunity costs one
    nominal detection vote, with a small quadratic term for exceptionally long
    gaps so a pair of distant bursts cannot dominate as if it were one track.
    """
    times = np.asarray(times, dtype=float)
    accepted = np.asarray(accepted, dtype=bool)
    opportunities = (np.ones(len(times), dtype=bool) if opportunities is None
                     else np.asarray(opportunities, dtype=bool))
    support = np.flatnonzero(accepted & opportunities)
    if len(support) < 2:
        return 0.
    penalty = 0.
    for left, right in zip(support[:-1], support[1:]):
        missed = int(np.count_nonzero(opportunities[left+1:right]))
        excess = max(0, missed-TEMPORAL_GAP_GRACE_OPPORTUNITIES)
        penalty += (TEMPORAL_GAP_PENALTY_PER_OPPORTUNITY*excess
                    + TEMPORAL_GAP_QUADRATIC_PENALTY*excess**2)
    return float(penalty)


def annealed_sigma(sigma, iteration):
    return max(MIN_SIGMA_PX,sigma)+INITIAL_EXCESS_SIGMA_PX*NOISE_DECAY**iteration


def laplace_weights(error, sigma):
    return np.where(error < OUTLIER_SIGMAS*sigma,
                    np.exp(-np.sqrt(2)*np.maximum(0.,error/sigma-FULL_WEIGHT_SIGMAS)/LAPLACE_TAIL_SCALE),0.)


def residual_sigma(residual):
    if not len(residual):
        return MIN_SIGMA_PX
    centered=(residual-np.median(residual,axis=0)).ravel()
    return max(MIN_SIGMA_PX,np.sqrt(2)/np.log(2)*float(np.median(np.abs(centered))))


class BallFit:
    def __init__(self, camera, table, radius, frames):
        self.camera = Projector(camera,1) if isinstance(camera, dict) else camera
        p = self.camera
        self.intrinsic=np.array([[p.fx,0,p.cx],[0,p.fy,p.cy],[0,0,1.]])
        self.rotation=np.stack([p.right,-p.up,p.forward])
        self.length,self.width=table['length'],table['width']
        self.radius=radius
        self.audio_prior=None
        self.focal_px=float(np.sqrt(p.fx*p.fy))
        self.sigma_px=BOOTSTRAP_SIGMA_PX
        self.times=np.array([f['seconds'] for f in frames])
        slots=max(1,max(sum('alternativeTo' not in b for b in f['candidates']) for f in frames))
        self.xy=np.full((len(frames),slots,2),np.nan)
        self.diameter=np.full((len(frames),slots),np.nan)
        self.quality=np.zeros(self.xy.shape[:2])
        self.ids=[]
        for i,f in enumerate(frames):
            keep=[(j,b) for j,b in enumerate(f['candidates']) if 'alternativeTo' not in b]
            self.ids.append([j for j,_ in keep])
            for j,(_,b) in enumerate(keep):
                self.xy[i,j]=b['x'],b['y']
                self.diameter[i,j]=max(0.,float(b.get('diameter') or 0.))
                score=np.clip(b.get('score') or 0,0,QUALITY_CAP)
                self.quality[i,j]=np.log1p(score/QUALITY_SCALE)/np.log1p(QUALITY_CAP/QUALITY_SCALE)
        self.valid=np.isfinite(self.xy[:,:,0])
        self.local_link_support=self._local_link_support()
        # Keep this as a prior for drawing hypotheses, not as an observation
        # weight in the geometric fit.  It can focus sampling on short,
        # temporally coherent candidate chains while retaining nonzero mass
        # for isolated detections and detector failures.
        self.sampling_quality=self.quality*(.35+.65*self.local_link_support)
        normalized=np.zeros_like(self.xy)
        normalized[self.valid]=cv2.undistortPoints(self.xy[self.valid].reshape(-1,1,2),self.intrinsic,p.distortion).reshape(-1,2)
        self.ray_equations=self.rotation[:2]-normalized[...,None]*self.rotation[2]

    def _local_link_support(self):
        """Soft three-frame association score for unlinked proposals.

        For each candidate, test whether a candidate in a nearby earlier frame
        and one in a nearby later frame form a locally smooth image path.
        Linear interpolation is only used over short spans; the 2 px floor
        accommodates detector noise and mild projected acceleration.  This is
        deliberately a sampling prior, never a hard rejection or a fit term.
        """
        support=np.zeros(self.valid.shape,dtype=float)
        if len(self.times)<3:
            return support
        for center_index in range(1,len(self.times)-1):
            earlier=[]
            for index in range(center_index-1,max(-1,center_index-7),-1):
                if self.times[center_index]-self.times[index]>.035:
                    break
                if self.valid[index].any():earlier.append(index)
            later=[]
            for index in range(center_index+1,min(len(self.times),center_index+7)):
                if self.times[index]-self.times[center_index]>.035:
                    break
                if self.valid[index].any():later.append(index)
            if not earlier or not later:continue
            center_ids=np.flatnonzero(self.valid[center_index])
            center_xy=self.xy[center_index,center_ids]
            center_quality=np.maximum(.05,self.quality[center_index,center_ids])
            best=np.zeros(len(center_ids),dtype=float)
            for left in earlier:
                left_ids=np.flatnonzero(self.valid[left])
                left_xy=self.xy[left,left_ids]
                left_quality=np.maximum(.05,self.quality[left,left_ids])
                for right in later:
                    span=self.times[right]-self.times[left]
                    if span>.060:continue
                    right_ids=np.flatnonzero(self.valid[right])
                    right_xy=self.xy[right,right_ids]
                    right_quality=np.maximum(.05,self.quality[right,right_ids])
                    alpha=(self.times[center_index]-self.times[left])/span
                    predicted=(1-alpha)*left_xy[:,None,:]+alpha*right_xy[None,:,:]
                    diameter=np.nanmean([self.diameter[left],self.diameter[center_index],
                                         self.diameter[right]])
                    sigma=2.0+.35*max(0.,diameter)
                    error=np.linalg.norm(center_xy[:,None,None,:]-predicted[None,:,:,:],axis=-1)
                    smooth=np.exp(-.5*(error/sigma)**2)
                    detector=(left_quality[None,:,None]*center_quality[:,None,None]*
                              right_quality[None,None,:])**(1/3)
                    best=np.maximum(best,(smooth*detector).max(axis=(1,2)))
            support[center_index,center_ids]=best
        return support

    def state(self, params, bounce, times):
        dt=(times-bounce)/TIME_SCALE
        q=np.asarray(params)
        x=q[...,0,None]+np.where(dt<0,q[...,2,None],q[...,5,None])*dt
        y=q[...,1,None]+np.where(dt<0,q[...,3,None],q[...,6,None])*dt
        z=self.radius+np.where(dt<0,q[...,4,None],q[...,7,None])*dt-.5*GRAVITY*(dt*TIME_SCALE)**2
        return np.stack([x,y,z],axis=-1)

    def project(self, points):
        p=self.camera
        xyz=(points-p.position)@self.rotation.T
        pixels=cv2.projectPoints(xyz.reshape(-1,3),np.zeros(3),np.zeros(3),self.intrinsic,p.distortion)[0].reshape(points.shape[:-1]+(2,))
        return pixels,xyz[...,2]

    def physically_valid(self, q):
        state=(q[:,0]>=0)&(q[:,0]<=self.length)&(abs(q[:,1])<=self.width/2)
        pre,post=q[:,2:5]/TIME_SCALE,q[:,5:8]/TIME_SCALE
        return (state & (pre[:,2]<-.15) & (post[:,2]>.08)
                & (np.linalg.norm(pre,axis=1)<22) & (np.linalg.norm(post,axis=1)<22)
                & (np.sum(pre[:,:2]*post[:,:2],axis=1)>0)
                & (post[:,2]<=-pre[:,2]*1.2+.25))

    def measure(self, params, bounce, sigma=None):
        points=self.state(params,bounce,self.times)
        pix,depth=self.project(points)
        valid=(depth>.1)&(points[...,2]>=self.radius-.008)&(points[...,2]<.9)
        dist=np.linalg.norm(pix[...,None,:]-self.xy,axis=-1)
        dist=np.where(valid[...,None]&self.valid,dist,np.inf)
        # One vote per frame. A bounded quality term cannot rescue a
        # detection that does not align with the projected trajectory.
        robust = self.likelihood(dist,sigma)
        predicted_diameter=2*self.radius*self.focal_px/np.maximum(depth[...,None],.1)
        size_log_error=np.abs(np.log(np.maximum(self.diameter,.1)/np.maximum(predicted_diameter,.1)))
        # Size is a soft cue in consensus scoring; reject only grossly
        # impossible samples (e.g. a 3 px speck where the ball is ~14 px).
        # Padded candidate slots have NaN diameters; their NaN weights must not
        # leak through 0 * NaN and win np.argmax over valid candidates.
        size_weight=np.where(self.valid,np.exp(-.5*(size_log_error/.40)**2),0.)
        votes = (BASE_VOTE + QUALITY_BONUS*self.quality)*robust*size_weight
        choice=np.argmax(votes,axis=-1)
        selected=np.take_along_axis(dist,choice[...,None],axis=-1)[...,0]
        winning_vote=np.take_along_axis(votes,choice[...,None],axis=-1)[...,0]
        good=winning_vote>0
        before=self.times<bounce
        supported=(good[...,before].sum(axis=-1)>=5)&(good[...,~before].sum(axis=-1)>=5)
        scores = np.asarray(winning_vote.sum(axis=-1))
        single = scores.ndim == 0
        if single:
            scores = scores[None]
            good_rows = good[None, :]
            supported_rows = np.asarray([supported])
        else:
            good_rows = good
            supported_rows = supported
        # Reject trajectories that explain two distant bursts while skipping
        # many frames that had detector proposals in between.
        for row in range(len(scores)):
            if supported_rows[row]:
                scores[row] -= temporal_gap_penalty(
                    self.times, good_rows[row], self.valid.any(axis=1))
        scores = np.where(supported_rows & (scores > 0.),scores,-np.inf)
        if self.audio_prior is not None:
            audio_support=self.audio_prior.support_at_impact(
                bounce,np.column_stack((np.asarray(params)[...,0],np.asarray(params)[...,1],
                                        np.zeros(len(np.atleast_2d(params))))),self.camera.position)
            scores=scores+AUDIO_SCORE_WEIGHT*np.asarray(audio_support).reshape(scores.shape)
        return (scores[0] if single else scores), choice, selected

    @property
    def gate_px(self):
        return OUTLIER_SIGMAS*self.sigma_px

    def likelihood(self, error, sigma=None):
        sigma = self.sigma_px if sigma is None else sigma
        return laplace_weights(error,sigma)

    def estimate_sigma(self, solution):
        _,params,choices,errors,_=solution
        ids=np.flatnonzero(errors<self.gate_px)
        pixels,_=self.project(self.state(params[:8],params[8],self.times[ids]))
        residual=self.xy[ids,choices[ids]]-pixels
        # Estimate one isotropic coordinate scale from signed x/y components.
        self.sigma_px=residual_sigma(residual)
        return params

    def seed(self, rng, bounce, draws, *, provenance=False, quality_weighted=False,
             progressive_quality=False, local_linking=True):
        offsets=(self.times-bounce)/TIME_SCALE
        early=np.flatnonzero((offsets<-.03)&self.valid.any(axis=1))
        # The far tail often contains the catch net, while a legitimate table
        # rebound can leave the playing surface within a few dozen frames.
        # Draw both post-impact rays from the near-bounce interval instead of
        # forcing one sample from each half of the entire recording.
        late=np.flatnonzero((offsets>.03)&(offsets<=.12)&self.valid.any(axis=1))
        if len(early)<5 or len(late)<2:
            empty = np.empty((0,8))
            return (empty,np.empty((0,4),dtype=int),np.empty((0,4),dtype=int)) if provenance else empty
        # Stratify each minimal set across early incoming, late incoming, early
        # rebound, and late rebound observations. PROSAC-style growth ranks
        # frames by their best candidate quality, then progressively admits
        # lower-ranked frames so a bad score ordering cannot permanently hide
        # a valid observation.
        groups=[early[:len(early)//2],early[len(early)//2:],late,late]
        if progressive_quality:
            groups=[early[:len(early)//2],early[len(early)//2:],
                    late[:len(late)//2],late[len(late)//2:]]
            blocks=min(32,draws)
            edges=np.linspace(0,draws,blocks+1,dtype=int)
            columns=[]
            for group in groups:
                # Randomize ties, while keeping detector confidence as the
                # monotone ordering signal used by progressive sampling.
                tie=rng.random(len(group))
                ranking=self.sampling_quality if local_linking else self.quality
                frame_quality=np.max(ranking[group],axis=1)
                ranked=group[np.lexsort((tie,-frame_quality))]
                samples=np.empty(draws,dtype=int)
                for block,(start,end) in enumerate(zip(edges[:-1],edges[1:])):
                    progress=(block+1)/blocks
                    prefix=min(len(ranked),max(min(4,len(ranked)),
                        int(np.ceil(len(ranked)*(.20+.80*progress)))))
                    samples[start:end]=rng.choice(ranked[:prefix],end-start)
                columns.append(samples)
            i=np.column_stack(columns)
        else:
            i=np.column_stack([rng.choice(g,draws) for g in groups])
        # Two post-impact rays must be temporally separated enough to constrain
        # rebound velocity; otherwise the 8x8 system is near-degenerate.
        separated=np.abs(self.times[i[:,2]]-self.times[i[:,3]])>=.008
        i=i[separated]
        if not len(i):
            empty = np.empty((0,8))
            return (empty,np.empty((0,4),dtype=int),np.empty((0,4),dtype=int)) if provenance else empty
        if quality_weighted:
            # Quality is bounded and all valid candidates retain nonzero mass.
            rank=self.sampling_quality if local_linking else self.quality
            weights=np.where(self.valid[i],.15+rank[i]**2,0.)
            cumulative=np.cumsum(weights,axis=-1)
            j=np.sum(cumulative <= (rng.random(i.shape)*cumulative[...,-1])[...,None],axis=-1)
        else:
            j=np.floor(rng.random(i.shape)*self.valid.sum(axis=1)[i]).astype(int)
        a=self.ray_equations[i,j]
        dt=offsets[i]
        m=np.zeros((*i.shape,2,8))
        m[:,:,:,:2]=a[:,:,:,:2]
        m[:,:,: ,2:5]=a*dt[...,None,None]*(dt<0)[...,None,None]
        m[:,:,: ,5:8]=a*dt[...,None,None]*(dt>0)[...,None,None]
        gravity_z=self.radius-.5*GRAVITY*(dt*TIME_SCALE)**2
        rhs=np.einsum('hijk,k->hij',a,self.camera.position)-a[...,2]*gravity_z[...,None]
        m=m.reshape(-1,8,8)
        rhs=rhs.reshape(-1,8)
        good=abs(np.linalg.det(m))>1e-9
        q=np.linalg.solve(m[good],rhs[good,:,None])[...,0]
        sample_i=i[good]
        sample_j=j[good]
        valid = self.physically_valid(q)
        if len(q):
            sample_world=self.state(q,bounce,self.times[sample_i])
            _,sample_depth=self.project(sample_world)
            sample_size=2*self.radius*self.focal_px/np.maximum(sample_depth,.1)
            observed_size=self.diameter[sample_i,sample_j]
            ratio=observed_size/np.maximum(sample_size,.1)
            plausible=((sample_depth>.1)&(sample_world[...,2]>=self.radius-.008)
                       &(sample_world[...,2]<.9)&(sample_world[...,0]>=0.)
                       &(ratio>=.55)&(ratio<=2.2))
            valid &= plausible.all(axis=1)
        return (q[valid],sample_i[valid],sample_j[valid]) if provenance else q[valid]

    def refine(self, q, bounce, *, anneal=True):
        trace=[]
        low=[0,-self.width/2,-4.4,-4.4,-4.4,-4.4,-4.4,.015,self.times[4]]
        high=[self.length,self.width/2,4.4,4.4,-.02,4.4,4.4,4.4,self.times[-5]]
        params=np.clip(np.r_[q,bounce],np.array(low)+1e-7,np.array(high)-1e-7)
        best=None
        for i in range(REFINEMENT_PASSES):
            sigma=annealed_sigma(self.sigma_px,i) if anneal else self.sigma_px
            gate=OUTLIER_SIGMAS*sigma
            value,j,errors=self.measure(params[:8],params[8],sigma)
            if not np.isfinite(value) or not self.physically_valid(params[None,:8])[0]:
                break
            ids=np.flatnonzero(errors<gate)
            observed=self.xy[ids,j[ids]]
            # Freeze fit weights for this pass. Inlier-sized residuals get
            # the same photometric weight, regardless of distance to the fit.
            weights=np.sqrt((BASE_VOTE+QUALITY_BONUS*self.quality[ids,j[ids]])
                            *self.likelihood(errors[ids],sigma))[:,None]
            def residual(p):
                pixels,_=self.project(self.state(p[:8],p[8],self.times[ids]))
                image=((pixels-observed)*weights).ravel()
                if self.audio_prior is None:
                    return image
                audio=float(self.audio_prior.support_at_impact(
                    p[8],p[:2].tolist()+[0.],self.camera.position))
                return np.r_[image,np.sqrt(2.*AUDIO_SCORE_WEIGHT*max(0.,1.-audio))]
            fit=least_squares(residual,params,bounds=(low,high),max_nfev=45)
            delta=np.max(abs(fit.x-params))
            updated_value,updated_j,updated_errors=self.measure(fit.x[:8],fit.x[8],sigma)
            if (self.physically_valid(fit.x[None,:8])[0]
                    and updated_value>=value):
                params=fit.x
                value,j,errors=updated_value,updated_j,updated_errors
            trace.append((i,sigma,float(value),params.copy(),j.copy(),errors.copy()))
            if not anneal and delta<1e-5:
                break
        if anneal:
            # Every alternative is ranked at the same last scheduled sigma,
            # even if its trajectory stopped updating on an earlier pass.
            final_sigma=annealed_sigma(self.sigma_px,REFINEMENT_PASSES-1)
            for _,_,_,p,_,_ in trace:
                value,j,errors=self.measure(p[:8],p[8],final_sigma)
                if np.isfinite(value) and (best is None or value>best[0]):
                    best=(float(value),p,j,errors)
        elif trace:
            _,_,value,p,j,errors=trace[-1]
            best=(value,p,j,errors)
        return None if best is None else (*best,trace)


def acoustic_seeds(model, audio, cues, rng):
    from vendor.table_tennis_audio.ttaudio.sampler import sample_contact_time
    lo, hi = model.times[10], model.times[-11]
    weights = np.asarray([cue["relative_audio_proposal_weight"] for cue in cues])
    nearby = []
    for cue, weight in zip(cues, weights):
        arrival = audio.zero_s + cue["microphone_time_ms"] * .001 * audio.wav_seconds_scale
        if lo - .03 <= arrival <= hi + .04:
            nearby.append((cue, weight, arrival))
    if not nearby:
        return []
    probability = np.asarray([row[1] for row in nearby])
    probability /= probability.sum()
    seeds, tried = [], []
    for index in rng.choice(len(nearby), size=20, p=probability):
        cue, _, arrival = nearby[index]
        eligible = np.flatnonzero(model.valid.any(axis=1))
        if not len(eligible):
            break
        i = eligible[np.argmin(abs(model.times[eligible] - arrival))]
        j = np.argmax(np.where(model.valid[i], model.quality[i], -1))
        ray = np.cross(*model.ray_equations[i, j])
        if abs(ray[2]) < 1e-6:
            continue
        center = model.camera.position
        contact = center - ray * center[2] / ray[2]
        if not (0 <= contact[0] <= model.length and abs(contact[1]) <= model.width/2):
            continue
        sample = sample_contact_time(rng, [cue], (lo, hi), contact, center,
            audio_to_camera_offset_s=audio.zero_s, vision_only_mass=0.,
            clock_drift_ppm=(audio.wav_seconds_scale-1.)*1e6,
            clock_sigma_s=audio.clock_sigma_s, geometry_sigma_m=.15)
        if sample["source"] != "acoustic_candidate":
            continue
        bounce = sample["contact_camera_time_s"]
        if any(abs(bounce - value) < .0015 for value in tried):
            continue
        tried.append(bounce)
        params = model.seed(rng, bounce, 220)
        if not len(params):
            continue
        values, _, _ = model.measure(params, bounce)
        # Recheck the propagation delay against each sampled position.
        corrected = audio.corrected_time(cue, np.column_stack((params[:, :2], np.zeros(len(params)))), center)
        values = np.where(abs(corrected - bounce) <= 3 * audio.sigma_s, values, -np.inf)
        best = np.argmax(values)
        if np.isfinite(values[best]):
            seeds.append((float(values[best]), params[best], bounce, cue))
    return sorted(seeds, key=lambda row: -row[0])[:6]


def solve(task, *, audio=None):
    shot,camera,table,radius,*audio_folder=task
    cv2.setNumThreads(1)
    frames=shot['frames']
    model=BallFit(camera,table,radius,frames)
    if audio is None and audio_folder and len(frames)>21:
        try:
            audio = RecordingAudio.from_legacy(audio_folder[0] / shot["shot"]).infer()
        except (OSError, ValueError, KeyError) as error:
            shot["audioImpactDiagnostics"] = {"unavailable": str(error)}
    if audio is not None:
        model.audio_prior=audio
    rng=np.random.default_rng(61)
    seeds=[]
    bounce_times=model.times[10:-10:2]
    bounce_support={}
    if audio is not None:
        for bounce in bounce_times:
            eligible=np.flatnonzero(model.valid.any(axis=1))
            if not len(eligible):
                bounce_support[float(bounce)]=.05
                continue
            i=eligible[np.argmin(abs(model.times[eligible]-bounce))]
            j=int(np.argmax(np.where(model.valid[i],model.quality[i],-1)))
            ray=np.cross(*model.ray_equations[i,j])
            if abs(ray[2])<1e-6:
                bounce_support[float(bounce)]=.05
                continue
            contact=camera.position-ray*camera.position[2]/ray[2]
            if not (0<=contact[0]<=model.length and abs(contact[1])<=model.width/2):
                bounce_support[float(bounce)]=.05
                continue
            bounce_support[float(bounce)]=float(audio.support_at_impact(
                bounce,contact,camera.position))
        bounce_times=sorted(bounce_times,key=lambda t:-bounce_support[float(t)])
    for bounce in bounce_times:
        audio_quality=bounce_support.get(float(bounce),.5)
        draws=220 if audio is None else max(55,int(round(220*(.25+.75*audio_quality))))
        params=model.seed(rng,bounce,draws)
        if not len(params):continue
        values,_,_=model.measure(params,bounce)
        for index in np.argsort(values)[-3:]:
            if np.isfinite(values[index]):seeds.append((float(values[index]),params[index],bounce))
    seeds.sort(key=lambda item:-item[0])
    bootstrap=[model.refine(q,bounce,anneal=False) for _,q,bounce in seeds[:4]]
    valid_bootstrap=[fit for fit in bootstrap if fit is not None]
    if valid_bootstrap:
        params=model.estimate_sigma(max(valid_bootstrap,key=lambda fit:fit[0]))
        seeds.insert(0,(np.inf,params[:8],params[8]))
    final_sigma=annealed_sigma(model.sigma_px,REFINEMENT_PASSES-1)
    final_gate=OUTLIER_SIGMAS*final_sigma
    ranked=[]
    starts = [(*row,None) for row in seeds[:41]]
    if audio:
        audio_rng = np.random.default_rng(137)
        initial = audio.result["audio_candidates"]
        proposed = acoustic_seeds(model, audio, initial, audio_rng)
        if not proposed or not valid_bootstrap:
            proposed += acoustic_seeds(model, audio, audio.expand(), audio_rng)
        starts.extend(proposed)
        shot["audioImpactDiagnostics"] = {
            "wavZeroCameraSeconds": audio.zero_s, "wavSecondsScale": audio.wav_seconds_scale,
            "timingSigmaMs": 1000*audio.sigma_s, "initial": initial,
            "finalPoolSize": len(audio.result["audio_candidates"]), "refinementStarts": len(proposed),
            "denseResponseUsedForOptimization": True,
            "impactTimeSampling": "softly ranked by dense response; 25%-100% per-time draw budget",
        }
    for _,q,bounce,cue in starts:
        result=model.refine(q,bounce)
        if not result:continue
        value,p,j,e,trace=result
        ids=np.flatnonzero(e<final_gate)
        pix,_=model.project(model.state(p[:8],p[8],model.times))
        duplicate=None
        for i,other in enumerate(ranked):
            common=np.intersect1d(ids,other[2])
            if len(common)>=.65*min(len(ids),len(other[2])) and np.median(np.linalg.norm(pix[common]-other[3][common],axis=1))<3:
                duplicate=i
                break
        if duplicate is None:
            ranked.append((result,p,ids,pix,cue))
        elif value>ranked[duplicate][0][0]:
            ranked[duplicate]=(result,p,ids,pix,cue)
    ranked.sort(key=lambda item:-item[0][0])
    def snapshot(i,sigma,value,pix,ids,errors,positions):
        return dict(iteration=i, sigmaPx=float(sigma), inlierGatePx=OUTLIER_SIGMAS*sigma,
                    fullWeightSigmas=FULL_WEIGHT_SIGMAS,laplaceTailScale=LAPLACE_TAIL_SCALE,
                    score=value, inliers=len(ids), rmsPx=float(np.sqrt(np.mean(errors[ids]**2))), path=[
                        dict(frame=frames[k]['frame'],x=float(pix[k,0]),y=float(pix[k,1]),positionM=positions[k].tolist())
                        for k in range(ids[0],ids[-1]+1)])

    trajectories=[]
    best=ranked[0][0][0] if ranked else np.inf
    for (value,p,j,e,trace),_,ids,pix,cue in ranked:
        if value<.70*best or len(trajectories)>=5:break
        path=[dict(frame=frames[i]['frame'],x=float(pix[i,0]),y=float(pix[i,1]),positionM=model.state(p[:8],p[8],model.times[i:i+1])[0].tolist())
              for i in range(ids[0],ids[-1]+1)]
        iterations=[]
        for i,sigma,v,q,_,errors in trace:
            positions=model.state(q[:8],q[8],model.times)
            points,_=model.project(positions)
            iterations.append(snapshot(i,sigma,v,points,np.flatnonzero(errors<OUTLIER_SIGMAS*sigma),errors,positions))
        trajectories.append(dict(score=value,inliers=len(ids),sigmaPx=final_sigma,inlierGatePx=final_gate,fullWeightSigmas=FULL_WEIGHT_SIGMAS,laplaceTailScale=LAPLACE_TAIL_SCALE,rmsPx=float(np.sqrt(np.mean(e[ids]**2))),
            bounceSeconds=float(p[8]),bouncePositionM=[float(p[0]),float(p[1]),radius],
            preBounceVelocityMps=(p[2:5]/TIME_SCALE).tolist(),postBounceVelocityMps=(p[5:8]/TIME_SCALE).tolist(),
            inlierIterations=[step["inliers"] for step in iterations],iterations=iterations,path=path,
            matches=[dict(frame=frames[i]['frame'],candidate=model.ids[i][j[i]],errorPx=float(e[i])) for i in ids]))
        if cue is not None:
            trajectories[-1]["audioImpactProposal"] = {
                "microphoneArrivalWavMs": cue["microphone_time_ms"], "cnnLogit": cue["cnn_logit"],
                "correctedCameraSeconds": audio.corrected_time(cue, [p[0], p[1], 0.], model.camera.position),
            }
    shot['trajectories']=trajectories
    shot['trajectoryNoiseSigmaPx']=model.sigma_px
    print(shot['shot'],[(v['inliers'],round(v['rmsPx'],2)) for v in trajectories],flush=True)
    return shot


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inspector',type=Path)
    parser.add_argument('camera',type=Path)
    parser.add_argument('shot_plan',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--audio-recordings', type=Path, help='Original shot directories with WAV and hardware timestamps')
    parser.add_argument('--workers', type=int, default=8)
    args=parser.parse_args()
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    data=json.loads((args.inspector/'candidates.json').read_text())
    camera=json.loads(args.camera.read_text())['camera']
    if (camera['referenceWidth'],camera['referenceHeight']) != (1280,720):
        parser.error('Expected the 1280 × 720 calibrated camera model')
    if len(camera.get('distortion', [])) != 5:
        parser.error('Expected explicit Brown distortion coefficients')
    calibration=json.loads(args.shot_plan.read_text())['calibration']
    audio = (args.audio_recordings,) if args.audio_recordings else ()
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
        results=list(pool.map(solve,[(s,camera,calibration['table'],calibration['physics']['ballDiameterM']/2,*audio) for s in data]))
    for shot in results:
        shot['trajectoryFitProvenance'] = dict(
            cameraSource=str(args.camera.resolve()), robotPoseUsed=False,
            qualityMaxShare=QUALITY_BONUS/(BASE_VOTE+QUALITY_BONUS),
            refinementPassLimit=REFINEMENT_PASSES, inlierGateSigmas=OUTLIER_SIGMAS, sigmaEstimator="sqrt(2)/log(2) multiplied by pooled signed coordinate MAD",
            weight="flat through 1.5 sigma, then softened Laplace tail",
            sigmaSchedule=f"max({MIN_SIGMA_PX}, MAD sigma) + {INITIAL_EXCESS_SIGMA_PX} * {NOISE_DECAY}**i",
            model='gravity with independent pre-impact and post-impact velocities',
            temporalGapPenalty=(f"{TEMPORAL_GAP_PENALTY_PER_OPPORTUNITY:g} vote per candidate frame "
                                f"beyond {TEMPORAL_GAP_GRACE_OPPORTUNITIES} missed opportunities plus "
                                f"{TEMPORAL_GAP_QUADRATIC_PENALTY:g} quadratic cost"),
        )
    args.output.write_text(json.dumps(results))


if __name__=='__main__':
    main()
