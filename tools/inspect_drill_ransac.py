"""Export a reproducible RANSAC experiment for one recorded drill shot."""
import argparse
import math
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.ndimage import gaussian_filter1d

from tools.analyze_drill_dataset import load_recording
from tools.benchmark_trajectory_stages import native_projection
from tools.drill_ball_background import predict_patch
from tools.drill_detection_diagnostics import detection_geometry, frame_images, frames_by_index
from tools.drill_workspace import read_json
from tools.fit_drill_geometry import Camera
from tools.fit_drill_trajectories import contact_candidates, frame_holdout, write_json
from tools.ransac_ball_trajectories import (
    BallFit, BOOTSTRAP_SIGMA_PX, FULL_WEIGHT_SIGMAS, LAPLACE_TAIL_SCALE, OUTLIER_SIGMAS,
    TEMPORAL_GAP_GRACE_OPPORTUNITIES, TEMPORAL_GAP_PENALTY_PER_OPPORTUNITY,
    TEMPORAL_GAP_QUADRATIC_PENALTY,
    temporal_gap_penalty,
)
from tools.refine_signed_ball_silhouette import exposure_components, exposure_delta, refine as refine_silhouette


VISUAL_CONTACT_DRAWS = 8000
VISUAL_CONTACT_OFFSETS_MS = np.arange(-4.,4.01,1.)


def detector_patch(recording, frame, model, background, images=None):
    indices = [frame-4,frame-3,frame,frame+3,frame+4]
    previous, near, observed, after, following = (
        frame_images(recording,frame) if images is None else (images[i] for i in indices))
    x0,y0,w,h = model["crop"]
    roi = np.s_[y0:y0+h,x0:x0+w]
    gray = observed[roi]
    neighbors = np.stack([p[roi] for p in (previous,near,after,following)])
    context = model.get("backgroundPatch")
    if context:
        offsets = recording.seconds[frame+np.array([-4,-3,3,4])]-recording.seconds[frame]
        _, bg, variance, _, _ = predict_patch(background[roi],gray,neighbors,offsets,
                context["seed"],context["velocityPxPerSec"],context["radiusPx"])
    else:
        bg = np.clip(model["backgroundGain"]*background[roi]+model["backgroundOffset"],0,255)
        noise = np.median(abs(neighbors-np.median(neighbors,axis=0)),axis=0)
        variance = np.maximum(9.,(1.4826*noise)**2)
    return gray,bg,variance,x0,y0


def pixel_covariance(model, patch):
    """Local robust information, marginalizing appearance, angle and blur."""
    if patch is None:
        return np.diag([4.,4.,9.])
    gray,bg,variance,x0,y0 = patch
    yy,xx = np.indices(gray.shape)
    u = (xx+x0-model["x"]).ravel()
    v = (yy+y0-model["y"]).ravel()
    keep = np.hypot(u,v) < model["diameter"]/2+model["blur"]/2+5
    u,v = u[keep],v[keep]
    if len(u)<24:
        return np.diag([4.,4.,9.])
    bg = bg.ravel()[keep]
    measured = gray.ravel()[keep]-bg
    noise = np.sqrt(variance.ravel()[keep])
    start = np.array([0.,0.,model["diameter"],model["blur"],model["angle"],
                      model["brightness"],*model["shading"]])

    def residual(q):
        dx,dy,diameter,blur,angle,brightness,gx,gy = q
        predicted = exposure_delta(u-dx,v-dy,bg,diameter,blur,angle,brightness,gx,gy,
                                   (v-dy)*model["readoutPerRow"],model.get("normalLight"))
        return (predicted-measured)/noise

    jac = []
    for axis, step in enumerate((.05,.05,.08,.08,.01,.3,.3,.3)):
        delta = np.zeros(8)
        delta[axis] = step
        jac.append((residual(start+delta)-residual(start-delta))/(2*step))
    error = residual(start)
    weighted = np.column_stack(jac)*(1+(error/3)**2)[:,None]**(-.75)
    prior = np.diag(1/np.square([8.,8.,12.,8.,1.,100.,80.,80.]))
    covariance = np.linalg.inv(weighted.T@weighted+prior)[:3,:3]
    inflation = max(1.,float(np.median(abs(error))/.6745))**2
    return covariance*inflation + np.diag([.5**2,.5**2,1.**2])


def prepare(source, analysis, shot_number, *, cached=False, image_patches=None,
            unlinked_proposals=False):
    recording = load_recording(source)
    camera = Camera(read_json(analysis/"camera.json"))
    obs = next(row for row in read_json(analysis/"observations.json")["shots"]
               if row["number"]==shot_number)
    refined = analysis/"detection-refinement.json"
    models = read_json(refined).get(str(shot_number),{}) if refined.is_file() else {}
    if unlinked_proposals:
        proposal_path = analysis/"candidate-proposals.json"
        if not proposal_path.is_file():
            raise ValueError("Missing candidate-proposals.json")
        # Large recordings can contain hundreds of megabytes of proposals.
        # Prefer the per-shot cache so each worker does not parse the entire
        # recording once for every shot. Keep the combined file as a fallback
        # for older analysis exports.
        proposal_shot_path = analysis/"candidate-proposals"/f"{shot_number}.json"
        if proposal_shot_path.is_file():
            proposal_shot = read_json(proposal_shot_path)
        else:
            proposal_shot = next(row for row in read_json(proposal_path)["shots"]
                                 if row["number"]==shot_number)
        frame_rows = []
        detections = []
        covariance = np.diag([4.,4.,9.]).tolist()
        for item in proposal_shot["frames"]:
            frame = int(item["frame"])
            if not 8 < frame < len(recording.pts)-8:
                continue
            group = []
            for candidate in item["candidates"]:
                x,y = candidate["xPx"],candidate["yPx"]
                if not 8 < x < 1272:
                    continue
                group.append({
                    "frame":frame,"x":x,"y":y,
                    "diameter":float(min(candidate["widthPx"],candidate["heightPx"])),
                    "score":float(candidate["strength"]),"covariance":covariance,
                    "source":"unlinked signed proposal",
                })
            ellipse = models.get(str(frame))
            if ellipse and 8 < ellipse["x"] < 1272:
                refined_candidate = {
                    "frame":frame,"x":float(ellipse["x"]),"y":float(ellipse["y"]),
                    "diameter":float(ellipse["diameter"]),
                    "score":float(np.clip(ellipse.get("score",0.),0,8000)),
                    "covariance":covariance,"source":"direct-refinement ellipse",
                    "motion":[float(ellipse.get("blur",0.)),float(ellipse.get("angle",0.))],
                }
                nearby = [i for i,detection in enumerate(group)
                          if np.hypot(detection["x"]-refined_candidate["x"],
                                      detection["y"]-refined_candidate["y"]) < 4.]
                if nearby:
                    group[nearby[0]] = refined_candidate
                else:
                    group.append(refined_candidate)
            if group:
                frame_rows.append(frame)
                detections.append(group)
        if not frame_rows:
            raise ValueError(f"No usable unlinked proposals in shot {shot_number}")
        frames = np.asarray(frame_rows,dtype=int)
        params = recording.frame_parameters()
        times = recording.seconds[frames]+.5e-9*np.nan_to_num(params[frames,:2]).sum(axis=1)
        radius = (recording.manifest.get("calibration") or
                  read_json(analysis/"trajectories.json")["physics"])["physics"]["ballDiameterM"]/2
        model = BallFit(native_projection(camera),{"length":2.74,"width":1.525},radius,[
            {"seconds":time,"candidates":group}
            for time,group in zip(times,detections,strict=True)])
        return camera,model,frames,detections,obs,{}
    background = None if cached else cv2.imread(str(analysis/"diagnostic-backgrounds"/f"{shot_number}.png"),0)
    if not cached and background is None:
        raise ValueError("Missing detector background")
    rows = [r for r in obs["observations"] if 8 < r[1] < 1263]
    frames = np.array([r[0] for r in rows])
    params = recording.frame_parameters()
    times = recording.seconds[frames]+.5e-9*np.nan_to_num(params[frames,:2]).sum(axis=1)
    images = None
    if image_patches is not None:
        images = frames_by_index(recording, (f+offset for f in frames
            if str(f) in models and 4<=f<len(recording.pts)-4 for offset in (-4,-3,0,3,4)))
    detections = []
    corrections = {}
    centers = np.array([r[1:3] for r in rows])
    for index,row in enumerate(rows):
        frame,x,y,w,h,*_ = row
        patch = models.get(str(frame))
        image = detector_patch(recording,frame,patch,background,images) if not cached and patch and 4<=frame<len(recording.pts)-4 else None
        if image is not None and image_patches is not None:
            image_patches[frame] = image
        cov = pixel_covariance(patch,image)
        primary = {
            "frame":frame,"x":x,"y":y,"diameter":patch["diameter"] if patch else min(w,h),
            "score":patch["score"] if patch else 0.,"covariance":cov.tolist(),
            "source":"saved silhouette",
        }
        if patch:
            primary["motion"] = [patch["blur"],patch["angle"],patch["readoutPerRow"]]
        group = [primary]
        if image is not None:
            gray,bg,variance,x0,y0 = image
            a,b = max(0,index-3),min(index+3,len(rows)-1)
            measured_velocity = (centers[b]-centers[a])/(times[b]-times[a])
            exposure = params[frame,0]*1e-9
            motion = measured_velocity*exposure if np.isfinite(exposure) else np.zeros(2)
            point = camera.center+camera.rays([[x,y]])[0]*2.
            up = np.diff(camera.project([point,point+[0,0,.03]]),axis=0)[0]
            diameter = patch["diameter"]
            trial = refine_silhouette(
                gray,bg,variance,np.ones(gray.shape,bool),(x-x0,y-y0),
                (max(3.,.70*diameter),min(55.,1.25*diameter+2.)),
                motion,fast=True,readout_ratio=patch["readoutPerRow"],light_up=up,
                motion_sigma_px=.8+.05*np.linalg.norm(motion),
            )
            if trial is not None and trial["score"]>30 and np.hypot(trial["x"]+x0-x,trial["y"]+y0-y)<9:
                trial["x"] += x0
                trial["y"] += y0
                trial.update({key:patch[key] for key in ("crop","readoutPerRow","backgroundGain",
                             "backgroundOffset","backgroundPatch") if key in patch})
                trial["motionPriorPx"] = motion.tolist()
                if (np.hypot(trial["x"]-x,trial["y"]-y)>1 or abs(trial["diameter"]-diameter)>1.5
                        or abs(trial["blur"]-patch["blur"])>2):
                    alternate = {key:trial[key] for key in ("x","y","diameter","score")}
                    alternate.update(frame=frame,covariance=pixel_covariance(trial,image).tolist(),
                                     source="overhead light and exposure motion",
                                     motion=[trial["blur"],trial["angle"],trial["readoutPerRow"]],
                                     outline=detection_geometry(trial,row,trial["crop"]))
                    group.append(alternate)
                if frame==50038:
                    corrections[str(frame)] = {"model":trial,"original":patch,"exposureMotionPx":float(np.linalg.norm(motion)),
                                               "projectedUp":(up/np.linalg.norm(up)).tolist()}
        detections.append(group)
    radius = (recording.manifest.get("calibration") or read_json(analysis/"trajectories.json")["physics"])["physics"]["ballDiameterM"]/2
    model = BallFit(native_projection(camera),{"length":2.74,"width":1.525},radius,[
        {"seconds":time,"candidates":group} for time,group in zip(times,detections,strict=True)])
    return camera, model, frames, detections, obs, corrections


def calculate(source, analysis, shot, draws, *, compact=False, image_patches=None,
              unlinked_proposals=False, sampler="weighted"):
    camera, model, frames, detections, obs, corrections = prepare(
        source,analysis,shot,cached=compact and image_patches is None,image_patches=image_patches,
        unlinked_proposals=unlinked_proposals)
    times = model.times
    index_by_frame = {int(frame):i for i,frame in enumerate(frames)}
    centers = np.nan_to_num(model.xy)
    diameter = np.zeros(model.valid.shape)
    covariance = np.tile(np.eye(3),(*model.valid.shape,1,1))
    for i,group in enumerate(detections):
        for j,det in enumerate(group):
            diameter[i,j] = det["diameter"]
            covariance[i,j] = det["covariance"]
    inv = np.linalg.inv(covariance)
    inv_center = np.linalg.inv(covariance[:,:,:2,:2])
    q_weight = model.quality
    # This replay is an estimation pass, not a held-out benchmark. Use all
    # observed frames in RANSAC and let consensus plus robust refinement reject
    # inconsistent candidates; reserve holdouts for explicit evaluation runs.
    held = np.zeros(len(frames),dtype=bool)

    audio_path = analysis/"audio-impact-proposals.json"
    report = read_json(audio_path) if audio_path.is_file() else {}
    audio = next((row for row in report.get("shots",[]) if row["number"]==shot),None)
    cues = [] if not audio else [
        (audio["windowWavZeroCameraSeconds"]+cue["microphone_time_ms"]*.001*report["wavSecondsScale"],
         cue["cnn_impact_score"],cue.get("relative_audio_proposal_weight",1.))
        for cue in audio["initial"]
    ]
    sigma_t = math.hypot(report.get("clockSigmaMs",5.),4.)*.001
    response = None if not audio else audio.get("response")
    if response and response.get("timesMs") and response.get("impactScores"):
        response_times = np.asarray(response["timesMs"],dtype=float)
        response_scores = np.clip(np.asarray(response["impactScores"],dtype=float),0.,1.)
        if len(response_times)!=len(response_scores) or len(response_times)<2:
            response_times=response_scores=None
        else:
            spacing=float(np.median(np.diff(response_times)))
            if not np.isfinite(spacing) or spacing<=0:
                response_times=response_scores=None
            else:
                response_scores=gaussian_filter1d(response_scores,sigma_t*1000/spacing,mode="nearest")
    else:
        response_times=response_scores=None
    audio_time_prior_available=bool(cues) or response_times is not None

    def response_at_arrival(arrival):
        """Bounded soft support at a microphone arrival time, including clock blur."""
        if response_times is not None:
            zero=float(audio.get("windowWavZeroCameraSeconds",report.get("wavZeroCameraSeconds",0.)))
            scale=float(report.get("wavSecondsScale",1.))
            local_ms=(float(arrival)-zero)*1000./scale
            raw=float(np.interp(local_ms,response_times,response_scores,left=0.,right=0.))
        elif cues:
            total=sum(max(0.,weight) for _,_,weight in cues)
            raw=(sum(max(0.,weight)*np.clip(strength,0.,1.)*
                      math.exp(-.5*((cue_arrival-arrival)/sigma_t)**2)
                      for cue_arrival,strength,weight in cues)/total if total>0 else 0.)
        else:
            return 0.
        # Keep an exploration floor so weak audio never rules a visual fit out.
        return float(.05+.95*np.clip(raw,0.,1.))

    def seed_time_audio_support(instant):
        if not audio_time_prior_available:
            return 0.
        closest=int(np.argmin(abs(times-instant)))
        point=camera.at_height(centers[closest:closest+1,0],model.radius)[0]
        predicted=float(instant+np.linalg.norm(point*[1.,1.,0.]-camera.center)/343.)
        return response_at_arrival(predicted)

    visual = contact_candidates(times,centers[:,0],camera,model.radius,min_rebound=3)
    # Keep a uniform visual baseline around the observed flight and densify
    # around each visual contact. Audio times are an additional seed pool.
    visual_times = list(times[8:-8:6])
    visual_contact_times = set()
    for _,j,_ in visual:
        # The reversal is observed only at frame timestamps, but the physical
        # velocity reversal can occur between them. A RANSAC seed is sensitive
        # to sub-frame contact-time errors, so test a small symmetric grid.
        for offset_ms in VISUAL_CONTACT_OFFSETS_MS:
            value=float(times[j]+offset_ms*.001)
            if times[4] < value < times[-5]:
                visual_contact_times.add(value)
    visual_times += sorted(visual_contact_times)
    extra_times = []
    for arrival,strength,_ in cues:
        if strength < .2:
            continue
        closest = int(np.argmin(abs(times-arrival)))
        point = camera.at_height(centers[closest:closest+1,0],model.radius)[0]
        delay = np.linalg.norm(point*[1.,1.,0.]-camera.center)/343.
        extra_times.extend(arrival-delay+sigma_t*np.array([-2.,-1.,-.5,0.,.5,1.,2.]))
    rng = np.random.default_rng(61)
    pool = []
    attempted = {"visual":0,"audio":0,"grouped":0}
    single = BallFit(native_projection(camera),{"length":2.74,"width":1.525},model.radius,[
        {"seconds":time,"candidates":group[:1]} for time,group in zip(times,detections,strict=True)])
    sampling = (("grouped",visual_times+extra_times,model),) if compact else (
        ("visual",visual_times,single),("audio",extra_times,single),
        ("grouped",visual_times+extra_times,model))
    for source_name,seeds,engine in sampling:
        for instant in sorted(set(seeds)):
            if not times[4] < instant < times[-5]:
                continue
            seed_draws = (max(draws,int(np.ceil(VISUAL_CONTACT_DRAWS/
                          max(1,len(VISUAL_CONTACT_OFFSETS_MS)))))
                          if compact and source_name=="grouped" and instant in visual_contact_times
                          else draws)
            if sampler=="prosac" and source_name=="grouped" and audio_time_prior_available:
                # Audio ranks impact-time hypotheses softly; retain at least a
                # quarter of the visual sampling budget for weak-response times.
                audio_quality=seed_time_audio_support(instant)
                seed_draws=max(1,int(round(seed_draws*(.25+.75*audio_quality))))
            q, sampled, slots = engine.seed(rng,instant,seed_draws,provenance=True,
                                            quality_weighted=source_name=="grouped",
                                            progressive_quality=(sampler=="prosac" and
                                                                 source_name=="grouped"),
                                            local_linking=True)
            attempted[source_name]+=seed_draws
            if compact and len(q):
                values, _, _ = engine.measure(q, instant)
                best = np.argsort(values)[-2:]
                best = best[np.isfinite(values[best])]
                q, sampled, slots = q[best], sampled[best], slots[best]
            for params, indices, selected in zip(q,sampled,slots,strict=True):
                if not held[indices].any():
                    pool.append((np.r_[params,instant],indices,selected,source_name))
    if not pool:
        raise ValueError("No physically valid hypotheses")

    def projection(q, ids):
        world = model.state(q[:8],q[8],times[ids])
        uv,depth = model.project(world)
        size = 2*model.radius*np.sqrt(camera.k[0,0]*camera.k[1,1])/np.maximum(depth,.1)
        return world,uv,depth,np.column_stack((uv,size))

    def metrics(q):
        world,uv,depth,image = projection(q,slice(None))
        residual = image[:,None,:]-np.dstack((centers,diameter))
        valid = (depth>.1)&(world[:,2]>=model.radius-.008)&(world[:,2]<2.2)
        valid &= np.isfinite(uv).all(axis=1)
        px = np.linalg.norm(residual[:,:,:2],axis=-1)
        xy = np.sqrt(np.maximum(0,np.einsum("nmi,nmij,nmj->nm",residual[:,:,:2],inv_center,residual[:,:,:2])))
        joint = np.sqrt(np.maximum(0,np.einsum("nmi,nmij,nmj->nm",residual,inv,residual)))
        predicted_arrival = q[8]+np.linalg.norm(np.r_[q[:2],0.]-camera.center)/343.
        # Dense response is queried at the hypothesis's microphone arrival;
        # older candidate-only reports use the same bounded Gaussian mixture.
        sound=response_at_arrival(predicted_arrival)
        return world,uv,valid,px,xy,joint,sound

    def score(q, use_covariance, audio_weight, grouped):
        _,_,valid,px,_,joint,sound = metrics(q)
        error = joint if use_covariance else px
        inliers = valid[:,None] & model.valid & (error < BOOTSTRAP_SIGMA_PX*OUTLIER_SIGMAS)
        if not grouped:
            inliers[:,1:] = False
        weight = np.exp(-np.sqrt(2)*np.maximum(0.,error/BOOTSTRAP_SIGMA_PX-FULL_WEIGHT_SIGMAS)/LAPLACE_TAIL_SCALE)
        votes = np.where(inliers,(1+q_weight)*weight,0.)
        choice = votes.argmax(axis=1)
        vote = votes[np.arange(len(frames)),choice]
        accepted = (vote>0)&~held
        before = times < q[8]
        support = min(np.sum(accepted&before),np.sum(accepted&~before))
        gap_penalty = temporal_gap_penalty(times,accepted,model.valid.any(axis=1)&~held)
        score = vote[accepted].sum()+audio_weight*sound-gap_penalty
        return (float(score) if support>=5 and score>0 else -1.),accepted,choice

    def refine(q, use_covariance, audio_weight, grouped):
        steps = []
        low = np.array([0,-.7625,-4.4,-4.4,-4.4,-4.4,-4.4,.016,times[4]])
        high = np.array([2.74,.7625,4.4,4.4,-.03,4.4,4.4,4.4,times[-5]])
        for _ in range(2):
            value,inliers,chosen = score(q,use_covariance,audio_weight,grouped)
            if value < 0:
                break
            ids = np.flatnonzero(inliers)
            slots = chosen[ids]
            observed = np.column_stack((centers[ids,slots],diameter[ids,slots]))
            chol = np.linalg.cholesky(inv[ids,slots]).transpose(0,2,1) if use_covariance else None
            w = np.sqrt(1+q_weight[ids,slots])[:,None]

            def cost(p):
                residual = projection(p,ids)[-1]-observed
                error = np.einsum("nij,nj->ni",chol,residual) if use_covariance else residual[:,:2]
                return (error*w).ravel()

            def cost_with_audio(p):
                image_cost=cost(p)
                if audio_weight<=0 or not audio_time_prior_available:
                    return image_cost
                sound=metrics(p)[-1]
                audio_cost=np.sqrt(2.*audio_weight*max(0.,1.-sound))
                return np.r_[image_cost,audio_cost]

            fit = least_squares(cost_with_audio,np.clip(q,low+1e-7,high-1e-7),bounds=(low,high),
                                loss="soft_l1",f_scale=BOOTSTRAP_SIGMA_PX,max_nfev=60)
            accepted = model.physically_valid(fit.x[None,:8])[0] and score(fit.x,use_covariance,audio_weight,grouped)[0]>=value
            steps.append({"inliers":frames[ids].tolist(),"accepted":bool(accepted)})
            if accepted:
                q = fit.x
        return q,steps

    def export(identifier,q,indices,slots,source_name,steps,grouped):
        world,uv,valid,px,xy,joint,sound = metrics(q)
        rows = []
        for i in np.flatnonzero(valid):
            u,v = uv[i].round(3).tolist()
            row = [int(frames[i]),u,v,*world[i].round(5).tolist(),
                   round(px[i,0],3),round(xy[i,0],3),round(joint[i,0],3)]
            if grouped and len(detections[i])>1:
                row.append([[round(px[i,j],3),round(xy[i,j],3),round(joint[i,j],3)]
                            for j in range(1,len(detections[i]))])
            rows.append(row)
        seed_frames,seed_slots,rejected = [],[],[]
        for frame,slot in zip(frames[indices],slots,strict=True):
            i=index_by_frame[int(frame)]
            error=float(px[i,slot])
            if valid[i] and error < BOOTSTRAP_SIGMA_PX*OUTLIER_SIGMAS:
                seed_frames.append(int(frame)); seed_slots.append(int(slot))
            else:
                rejected.append({"frame":int(frame),"slot":int(slot),
                                 "centerResidualPx":None if not np.isfinite(error) else round(error,3),
                                 "reason":"outside visible flight support" if not valid[i]
                                         else "outside RANSAC inlier gate"})
        # Keep the displayed flight within observed support after impact. Once
        # four proposal-bearing frames in a row disagree, the ball likely hit
        # the catch net; its later roll/fall path is outside this flight model.
        supported=np.any(model.valid & valid[:,None]
                         & (px < BOOTSTRAP_SIGMA_PX*OUTLIER_SIGMAS),axis=1)
        impact_idx=int(np.searchsorted(times,q[8]))
        last_supported=None
        misses=0
        stopped=False
        for i in range(impact_idx,len(frames)):
            if supported[i]:
                last_supported=int(frames[i]); misses=0
            elif last_supported is not None:
                misses+=1
                if misses>=4:
                    stopped=True
                    break
        display_end=(last_supported if last_supported is not None else
                     int(frames[indices].max()))
        impact = int(np.argmin(abs(times-q[8])))
        rebound = int(np.searchsorted(times,q[8]))
        return {"id":identifier,"seedFrames":seed_frames,"seedSlots":seed_slots,
                "rejectedSeedSamples":rejected,
                "displayEndFrame":display_end,
                "displayEndReason":"Four consecutive frames outside the inlier gate" if stopped else "Last supported flight frame",
                "source":source_name,"impactFrame":int(frames[impact]),"firstReboundFrame":int(frames[rebound]),
                "impactSeconds":q[8],"audioSupport":sound,"samples":rows,"passes":steps}

    variants = {}
    experiments = (
        ("Baseline",False,False,False,False),
        ("Two inlier refits",False,True,False,False),
        ("Audio impact sampling",True,False,False,False),
        ("Detection covariance",False,True,True,False),
        ("Combined",True,True,True,False),
        ("Grouped detections",True,True,True,True),
    )
    if compact:
        experiments = experiments[-1:]
        pool.sort(key=lambda row: score(row[0],False,4.,True)[0],reverse=True)
        distinct = []
        for row in pool:
            q = row[0]
            if all(abs(q[8]-other[0][8])>.004 or np.linalg.norm(q[:2]-other[0][:2])>.04
                   for other in distinct):
                distinct.append(row)
            if len(distinct)>=3:
                break
        pool = distinct
    for label,use_audio,two_pass,cov,grouped in experiments:
        audio_weight = 4. if use_audio else 0.
        variants[label] = []
        for i,(q,indices,slots,source_name) in enumerate(pool):
            if (not use_audio and source_name=="audio") or (source_name=="grouped" and not grouped):
                continue
            q,steps = refine(q,cov,audio_weight,grouped) if two_pass else (q,[])
            variants[label].append(export(i+1,q,indices,slots,source_name,steps,grouped))

    visual_scores = [score(q,False,0.,False)[0] for q,_,_,name in pool if name=="visual"]
    upper = max(visual_scores,default=0.)
    useful = sum(value>=.95*upper for value in visual_scores) if upper>0 else 0
    probability = useful/attempted["visual"] if attempted["visual"] else 0.
    nominal = math.ceil(math.log(.01)/math.log1p(-probability)) if 0<probability<1 else None
    return {"shot":shot,"event":obs["robotEventSeconds"],
            "detections":[{**group[0],"alternatives":group[1:]} for group in detections],
            "variants":variants,"heldOutFrames":frames[held].tolist(),"detectorTrials":corrections,
            "inputMode":"unlinked per-frame proposals + saved direct-refinement ellipses"
                        if unlinked_proposals else "linked observations",
            "sampling":{"sampler":sampler,
                        "drawsPerImpactTime":draws,"attempted":attempted,
                        "visualContactCandidateDraws":VISUAL_CONTACT_DRAWS,
                        "visualContactOffsetsMs":VISUAL_CONTACT_OFFSETS_MS.tolist(),
                        "contactTimeDrawsPerOffset":int(np.ceil(VISUAL_CONTACT_DRAWS/
                            len(VISUAL_CONTACT_OFFSETS_MS))),
                        "nearBestVisualDraws":useful,"nominalDrawsFor99Percent":nominal,
                        "groupedCandidateSampling":"detector quality squared times soft local-link support; 0.15 baseline preserves exploration",
                        "localLinking":{"enabled":True,"method":"short three-frame constant-velocity image-path consistency",
                                        "candidateCount":int(model.valid.sum()),
                                        "supportedCandidateCount":int(np.sum(model.local_link_support>.25)),
                                        "medianSupport":float(np.median(model.local_link_support[model.valid])) if model.valid.any() else 0.,
                                        "meanSupport":float(np.mean(model.local_link_support[model.valid])) if model.valid.any() else 0.,
                                        "role":"sampling prior only; never a hard rejection or geometric fit term"},
            "audioImpactPrior":{"available":audio_time_prior_available,"candidateCount":len(cues),
                                            "timingSigmaMs":round(sigma_t*1000,3),
                                            "clockOffsetSource":report.get("offsetSource") if cues else None,
                                            "denseResponseAvailable":response_times is not None,
                                            "score":"interpolated bounded response at predicted microphone arrival with sound travel-time correction; candidate-mixture fallback"},
            "audioProsac":{"enabled":bool(sampler=="prosac" and audio_time_prior_available),
                           "role":"softly scales impact-time seed draws from 25% to 100% by audio response; visual frame PROSAC ordering remains active"},
            "defaults":{"sigma":BOOTSTRAP_SIGMA_PX,"gate":OUTLIER_SIGMAS,"quality":.5,"audio":4.,"size":1.},
            "weightShape":[FULL_WEIGHT_SIGMAS,LAPLACE_TAIL_SCALE],
            "temporalGapPenalty":{"graceCandidateFrames":TEMPORAL_GAP_GRACE_OPPORTUNITIES,
                                  "perMissingCandidateFrame":TEMPORAL_GAP_PENALTY_PER_OPPORTUNITY,
                                  "quadraticBeyondGrace":TEMPORAL_GAP_QUADRATIC_PENALTY}}


def write_detector_trials(source, analysis, shot, result, output):
    recording = load_recording(source)
    background = cv2.imread(str(analysis/"diagnostic-backgrounds"/f"{shot}.png"),0)
    for key,trial in result["detectorTrials"].items():
        frame = int(key)
        gray,bg,_,x0,y0 = detector_patch(recording,frame,trial["original"],background)
        yy,xx = np.indices(gray.shape)
        renders = []
        for name, model in (("saved",trial["original"]),("overhead",trial["model"])):
            u,v = (xx+x0-model["x"]).ravel(),(yy+y0-model["y"]).ravel()
            diff,mask = exposure_components(u,v,bg.ravel(),model["diameter"],model["blur"],model["angle"],
                                            model["brightness"],*model["shading"],v*model["readoutPerRow"],
                                            model.get("normalLight"))
            predicted = np.clip(bg+diff.reshape(bg.shape),0,255)
            renders.append((predicted,mask.reshape(bg.shape)))
            filename = f"detector-{key}-{name}.webp"
            if not cv2.imwrite(str(output/filename),np.rint(predicted).astype(np.uint8),
                               [cv2.IMWRITE_WEBP_QUALITY,101]):
                raise OSError(f"Could not write {filename}")
            trial[name+"Image"] = filename
        mask = (renders[0][1]>.1)|(renders[1][1]>.1)
        trial["maskedMae"] = [float(np.mean(abs(prediction-gray)[mask])) for prediction,_ in renders]
        model = trial["model"]
        trial["outline"] = detection_geometry(model,[frame,model["x"],model["y"],0,0],model["crop"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording",type=Path)
    parser.add_argument("analysis",type=Path)
    parser.add_argument("shot",type=int)
    parser.add_argument("--draws",type=int,default=150)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    result = calculate(args.recording,args.analysis,args.shot,args.draws)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    write_detector_trials(args.recording,args.analysis,args.shot,result,args.output.parent)
    write_json(args.output,result)
    print({name:len(rows) for name,rows in result["variants"].items()},flush=True)


if __name__ == "__main__":
    main()
