"""Refine a saved grouped RANSAC hypothesis with the drill flight model."""
import argparse
import math
from pathlib import Path

import cv2
import numpy as np

from tools.fit_drill_geometry import image_ray_contour
from tools.drill_workspace import read_json, write_json
from tools.fit_drill_trajectories import (
    Camera, ModelBridge, ROOT, fit_bounce, grow_audio_bounce,
    load_recording, sample_fit, with_net_crossing,
)
from tools.ransac_ball_trajectories import (
    GRAVITY, FULL_WEIGHT_SIGMAS, LAPLACE_TAIL_SCALE, temporal_gap_penalty,
)

def display_flight(bridge,camera,config,frame_times,event,end,state,contour,*,ballistic=False):
    """Sample a display-only arc on the video clock and clip to visible rays."""
    stop=np.searchsorted(frame_times,frame_times[end],side="right")
    ids=np.arange(np.searchsorted(frame_times,event),stop)
    times=frame_times[ids]
    contact,point,vi,vo,wi,wo=state[0],np.asarray(state[1:4]),state[4:7],state[7:10],state[10:13],state[13:16]
    world=np.empty((len(ids),3))
    for mask,velocity,spin in ((times<contact,vi,wi),(times>=contact,vo,wo)):
        if not mask.any():
            continue
        if ballistic:
            delta=times[mask]-contact
            world[mask]=point+delta[:,None]*velocity
            world[mask,2]-=.5*GRAVITY*delta**2
        else:
            world[mask]=sample_fit(bridge,camera,config,contact,point,velocity,spin,times[mask])[0]
    xyz=world@camera.r.T+camera.t
    valid=np.flatnonzero(np.isfinite(xyz).all(axis=1)&(xyz[:,2]>.02))
    valid=[i for i in valid if cv2.pointPolygonTest(contour,tuple(xyz[i,:2]/xyz[i,2]),False)>=0]
    projected=camera.project(world[valid])
    return [[int(ids[i]),*uv.round(3).tolist()] for i,uv in zip(valid,projected,strict=True)
            if np.isfinite(uv).all() and 0<=uv[0]<1280 and 0<=uv[1]<720]


def residual_tail_change(fit, frames, pixels):
    """Find a persistent rebound-tail residual rise, returning a safe cutoff."""
    impact=fit["impact"]["seconds"]
    frame_index={int(frame):i for i,frame in enumerate(frames)}
    post=[]
    for row in fit.get("fitSamples",[]):
        frame,stamp=int(row[0]),float(row[1])
        if stamp<=impact+.006 or frame not in frame_index:
            continue
        i=frame_index[frame]
        error=float(np.linalg.norm(np.asarray(row[5:7])-pixels[i]))
        if np.isfinite(error):
            post.append((frame,error))
    if len(post)<15:
        return None
    errors=np.asarray([error for _,error in post])
    baseline_count=max(8,int(.60*len(errors)))
    baseline=errors[:baseline_count]
    center=float(np.median(baseline))
    mad=float(np.median(np.abs(baseline-center)))
    sigma=max(.5,1.4826*mad)
    threshold=max(2.,center+2.5*sigma,2.*center)
    window=5
    rolling=np.asarray([np.median(errors[i:i+window])
                        for i in range(len(errors)-window+1)])
    trigger=None
    # Require three adjacent elevated windows; this rejects isolated blur or
    # localization spikes while detecting a sustained net-contact deviation.
    for i in range(max(0,baseline_count-window+1),len(rolling)-2):
        if np.all(rolling[i:i+3]>threshold):
            trigger=i
            break
    if trigger is None or trigger<8:
        return None
    cutoff_index=trigger-1
    if cutoff_index<8:
        return None
    return {
        "triggerFrame":int(post[trigger][0]),
        "lastStableFrame":int(post[cutoff_index][0]),
        "removedFrames":len(post)-cutoff_index-1,
        "baselineMedianPx":center,
        "baselineMadPx":mad,
        "thresholdPx":threshold,
        "triggerWindowMediansPx":rolling[trigger:trigger+3].round(3).tolist(),
        "postImpactSamplesBefore":len(post),
    }


def refine(recording, analysis, report, shot, variant):
    data = load_recording(recording)
    trajectories = read_json(analysis/"trajectories.json")
    camera = Camera(read_json(analysis/"camera.json"))
    config = trajectories["physics"]
    radius = config["physics"]["ballDiameterM"]/2
    command = next(row for row in data.shots if row["number"]==shot)
    groups = {d["frame"]:[d,*d.get("alternatives",[])] for d in report["detections"]}
    frames = np.array(list(groups))
    frame_times = data.seconds+.5e-9*np.nan_to_num(data.frame_parameters()[:,:2]).sum(axis=1)
    times = frame_times[frames]
    contour=image_ray_contour(camera,1280,720)
    index_by_frame = {f:i for i,f in enumerate(frames)}
    defaults = report["defaults"]
    sigma = defaults["sigma"]
    gate = defaults["gate"]*sigma
    quality = defaults["quality"]/(1-defaults["quality"])
    held = np.isin(frames, report["heldOutFrames"])

    def rank(hypothesis):
        chosen, total = {}, defaults["audio"]*hypothesis["audioSupport"]
        for row in hypothesis["samples"]:
            f = row[0]
            terms = [row[6:9],*(row[9] if len(row)>9 else [])]
            votes=[]
            for slot,(px,center,error) in enumerate(terms):
                gate_error = px if hypothesis.get("centerGate") else error
                if hypothesis.get("centerGate"):
                    diameter = math.sqrt(max(0.,error*error-center*center))
                    error = math.hypot(px,min(.25*diameter,sigma))
                q = math.log1p(np.clip(groups[f][slot]["score"],0,8000)/100)/math.log(81)
                base = math.exp(-math.sqrt(2)*max(0.,error/sigma-FULL_WEIGHT_SIGMAS)/LAPLACE_TAIL_SCALE) if gate_error<gate else 0.
                light = hypothesis.get("lightingVotes",{}).get(str(f),[])
                agreement = light[slot]*report.get("lighting",{}).get("maxBonusPerDetection",0.) if slot<len(light) else 0.
                votes.append((base*(1+quality*q+agreement),-error,slot))
            vote,_,slot=max(votes)
            if vote>0:
                chosen[f]=slot
                if not held[index_by_frame[f]]:
                    total+=vote
        side = hypothesis["firstReboundFrame"]
        before=sum(f<side and not held[index_by_frame[f]] for f in chosen)
        after=sum(f>=side and not held[index_by_frame[f]] for f in chosen)
        supported = np.zeros(len(frames),dtype=bool)
        for frame in chosen:
            supported[index_by_frame[frame]] = True
        gap_cost = temporal_gap_penalty(times,supported,~held)
        return (total-gap_cost if min(before,after)>=5 else -1.), chosen

    ranked=sorted(((rank(h),h) for h in report["variants"][variant]),
                  key=lambda row:(-row[0][0],row[1]["id"]))
    bridge=ModelBridge(ROOT)
    try:
        for (score,selected),h in ranked[:12]:
            if score<0:
                break
            anchor=h["impactSeconds"]
            rows=np.array(h["samples"],dtype=object)
            ids=np.array([index_by_frame[row[0]] for row in rows])
            world=np.array([r[3:6] for r in rows],dtype=float)
            dt=times[ids]-anchor
            design=np.column_stack((np.ones(len(ids)),np.minimum(dt,0.),np.maximum(dt,0.)))
            gravity=np.column_stack((np.zeros((len(ids),2)),.5*GRAVITY*dt**2))
            center,incoming,outgoing=np.linalg.lstsq(design,world+gravity,rcond=None)[0]
            center[2]=radius
            fitted_spin = "spinRps" in h
            omega = np.asarray(h.get("spinRps", [0.,0.,0.])) * (2*np.pi)
            rebound_spin = np.asarray(h.get("reboundSpinRps", [0.,0.,0.])) * (2*np.pi)
            if fitted_spin:
                center = np.asarray(h["impactPositionM"])
                incoming = np.asarray(h["impactVelocityMps"])
                outgoing = np.asarray(h["reboundVelocityMps"])
            seed_state=[anchor,*center,*incoming,*outgoing,*omega,*rebound_spin]
            pixels=np.array([[groups[f][selected.get(f,0)][k] for k in ("x","y")] for f in frames])
            support=np.array([index_by_frame[f] for f in sorted(selected)])
            ix=int(np.argmin(abs(times-anchor)))
            for window in (None,.24,.16):
                limited=support if window is None else support[(times[support]>=anchor-window)&(times[support]<=anchor+.195)]
                f=fit_bounce(bridge,camera,config,times,pixels,frames,0.,ix,center,omega,
                             seed_time=anchor,seed_velocities=(incoming,outgoing),support_ids=limited,
                             table_bounce=h.get("tableBounce"))
                if f:
                    break
            if not f:
                continue
            f=grow_audio_bounce(bridge,camera,config,times,pixels,frames,omega,anchor,center,best=f)
            # Reassign one candidate per frame, then optimize with the same
            # residual units and bounded bonuses used to rank RANSAC.
            initial_history = f["refinement"].copy()
            chosen_slots = dict(selected)
            inverse = {k:[np.linalg.cholesky(np.linalg.inv(d["covariance"])).T for d in group]
                       for k,group in groups.items()}
            focal = math.sqrt(camera.k[0,0]*camera.k[1,1])
            audio_path = analysis/"audio-impact-proposals.json"
            audio = read_json(audio_path) if audio_path.is_file() else {}
            event = next((r for r in audio.get("shots",[]) if r["number"]==shot),None)
            cues = [] if event is None else [
                (event["windowWavZeroCameraSeconds"]+c["microphone_time_ms"]*.001*audio["wavSecondsScale"],
                 c["cnn_impact_score"]) for c in event.get("initial",[]) if c["cnn_impact_score"]>=.5]
            timing_sigma = math.hypot(audio.get("clockSigmaMs",5.),4.)*.001

            def timing(t,point):
                arrival=t+np.linalg.norm(point*[1,1,0]-camera.center)/343.
                # Bounded loss against the best of the plausible audio events.
                agreement=max((w*math.exp(-.5*((arrival-a)/timing_sigma)**2) for a,w in cues),default=1.)
                return math.sqrt(max(0.,defaults["audio"]*(1-agreement)))

            def residual_for(world,uv,frame,slot):
                d=groups[frame][slot]
                depth=world@camera.r[2]+camera.t[2]
                size=2*radius*focal/max(depth,.1)
                return inverse[frame][slot]@np.r_[uv-[d["x"],d["y"]],size-d["diameter"]]

            def multiplier(frame,slot):
                d=groups[frame][slot]
                q=math.log1p(np.clip(d["score"],0,8000)/100)/math.log(81)
                light=h.get("lightingVotes",{}).get(str(frame),[])
                return 1+quality*q+(.35*light[slot] if slot<len(light) else 0.)

            passes=0
            for level in (4.,3.,2.):
                for _ in range(8):
                    impact=f["impact"]
                    matches=[]
                    # Reconsider seed detections on every pass so exclusion is reversible.
                    eligible = sorted(set(selected) | {row[0] for row in f["fitSamples"]})
                    ids = np.array([index_by_frame[frame] for frame in eligible])
                    world = np.empty((len(ids),3))
                    pre = times[ids] < impact["seconds"]
                    for mask, velocity, spin in (
                        (pre,impact["incomingMps"],f["spinPriorRadPerSec"]),
                        (~pre,impact["outgoingMps"],f["reboundSpinPriorRadPerSec"]),
                    ):
                        if mask.any():
                            world[mask] = sample_fit(bridge,camera,config,impact["seconds"],
                                impact["positionM"],velocity,spin,times[ids[mask]])[0]
                    projected = camera.project(world)
                    for frame, point, uv in zip(eligible,world,projected,strict=True):
                        if not np.isfinite(uv).all() or point[2] < radius-.008:
                            continue
                        votes=[]
                        for slot, detection in enumerate(groups[frame]):
                            center_error=np.linalg.norm(uv-[detection["x"],detection["y"]])
                            if center_error >= defaults["gate"]*level:
                                continue
                            diameter_error=abs(residual_for(point,uv,frame,slot)[2])
                            error=np.hypot(center_error, min(.25*diameter_error,level))
                            vote=multiplier(frame,slot)*math.exp(-math.sqrt(2)*max(0.,error/level-FULL_WEIGHT_SIGMAS)/LAPLACE_TAIL_SCALE)
                            votes.append((vote,-error,slot))
                        if votes:
                            matches.append((frame,max(votes)[2]))
                    if len(matches)<25:
                        break
                    assignment=dict(matches)
                    supported=np.array([index_by_frame[k] for k in assignment])
                    trial_pixels=np.array(pixels)
                    for frame,slot in matches:
                        d=groups[frame][slot]
                        trial_pixels[index_by_frame[frame]]=[d["x"],d["y"]]

                    def measure(world,uv,ids):
                        values=[]
                        for w,p,i in zip(world,uv,ids,strict=True):
                            frame=frames[i]
                            slot=assignment[frame]
                            d=groups[frame][slot]
                            diameter_error=residual_for(w,p,frame,slot)[2]
                            # Bound diameter influence when blur or silhouette bias breaks the depth proxy.
                            diameter_term=level*np.tanh(.25*diameter_error/level)
                            values.append(np.r_[p-[d["x"],d["y"]],diameter_term]*
                                          math.sqrt(multiplier(frame,slot)))
                        return np.asarray(values)

                    candidate=fit_bounce(
                        bridge,camera,config,times,trial_pixels,frames,0.,ix,np.asarray(impact["positionM"]),omega,
                        seed_time=anchor,initial_time=impact["seconds"],
                        seed_velocities=(impact["incomingMps"],impact["outgoingMps"]),
                        support_ids=supported,noise_scale=level,measurement_residual=measure,impact_residual=timing,
                        table_bounce=impact.get("tableBounce"),
                    )
                    if not candidate:
                        break
                    passes+=1
                    if candidate.get("refinement"):
                        phase=candidate["refinement"][-1]
                    else:
                        # Fits built without the optional optimizer callback
                        # have no native trace. Keep the same scrubber stage
                        # available from the accepted fit samples themselves.
                        samples=candidate["fitSamples"]
                        phase={
                            "label":"",
                            "kind":"iteration",
                            "path":[[row[0],row[5],row[6]] for row in samples],
                            "world":[[row[0],row[2],row[3],row[4]] for row in samples],
                            "matchedFrames":[row[0] for row in samples],
                        }
                    phase.update(label=f"{level:g} σ · reassociate and optimize · pass {passes}",
                                 observationCount=len(candidate["fitSamples"]),
                                 associationScale=level, associationSlots=assignment,
                                 associationWindow=eligible)
                    accepted_impact=candidate["impact"]
                    phase["displayState"]=[accepted_impact["seconds"],*accepted_impact["positionM"],
                        *accepted_impact["incomingMps"],*accepted_impact["outgoingMps"],
                        *candidate["spinPriorRadPerSec"],*candidate["reboundSpinPriorRadPerSec"]]
                    phase["displayEndFrame"]=(candidate.get("reboundExtensionSamples") or candidate["fitSamples"])[-1][0]
                    initial_history.append(phase)
                    stable=assignment==chosen_slots and abs(candidate["impact"]["seconds"]-impact["seconds"])<1e-5
                    f,pixels,chosen_slots=candidate,trial_pixels,assignment
                    if stable:
                        break
            tail_trim_rounds=[]
            for _ in range(2):
                change=residual_tail_change(f,frames,pixels)
                if change is None:
                    break
                cutoff=change["lastStableFrame"]
                impact=f["impact"]
                support_ids=np.asarray(sorted({index_by_frame[int(row[0])]
                    for row in f["fitSamples"]
                    if row[0] in index_by_frame and
                    (float(row[1])<=impact["seconds"]+.006 or int(row[0])<=cutoff)}),dtype=int)
                post_count=int(np.sum(times[support_ids]>impact["seconds"]+.006))
                pre_count=int(np.sum(times[support_ids]<impact["seconds"]-.006))
                if len(support_ids)<25 or pre_count<8 or post_count<8:
                    break
                trimmed=fit_bounce(
                    bridge,camera,config,times,pixels,frames,0.,
                    int(np.argmin(abs(times-impact["seconds"]))),
                    np.asarray(impact["positionM"]),omega,
                    seed_time=anchor,initial_time=impact["seconds"],
                    seed_velocities=(impact["incomingMps"],impact["outgoingMps"]),
                    support_ids=support_ids,noise_scale=2.,impact_residual=timing,
                    table_bounce=impact.get("tableBounce"),
                )
                if not trimmed or len(trimmed.get("fitSamples",[]))<25:
                    break
                change["retainedSamples"] = len(trimmed["fitSamples"])
                change["fitRmsBeforePx"] = f["fitQuality"]["optimization"]["rmsPx"]
                change["fitRmsAfterPx"] = trimmed["fitQuality"]["optimization"]["rmsPx"]
                tail_trim_rounds.append(change)
                f=trimmed
                f["reboundExtensionSamples"]=[]
                f["reboundEndReason"]=(
                    f"Residual rise after frame {cutoff}; retained the last stable rebound segment")
            f["refinement"]=initial_history
            # Preserve the dedicated refit stages in the scrubber, then expose
            # an explicit endpoint decision even when the residuals stay stable.
            for change in tail_trim_rounds:
                samples=f["fitSamples"]
                impact=f["impact"]
                final_state=[impact["seconds"],*impact["positionM"],*impact["incomingMps"],
                    *impact["outgoingMps"],*f["spinPriorRadPerSec"],
                    *f["reboundSpinPriorRadPerSec"]]
                f["refinement"].append({
                    "label":f"Residual-stable rebound trim · through frame {change['lastStableFrame']}",
                    "kind":"iteration","path":[[r[0],r[5],r[6]] for r in samples],
                    "world":[[r[0],r[2],r[3],r[4]] for r in samples],
                    "matchedFrames":[r[0] for r in samples],
                    "observationCount":len(samples),"displayState":final_state,
                    "displayEndFrame":samples[-1][0],"residualTailTrim":change,
                })
            if not tail_trim_rounds:
                samples=f["fitSamples"]
                impact=f["impact"]
                final_state=[impact["seconds"],*impact["positionM"],*impact["incomingMps"],
                    *impact["outgoingMps"],*f["spinPriorRadPerSec"],*f["reboundSpinPriorRadPerSec"]]
                f["refinement"].append({
                    "label":"Residual-stable rebound endpoint · unchanged","kind":"iteration",
                    "path":[[r[0],r[5],r[6]] for r in samples],
                    "world":[[r[0],r[2],r[3],r[4]] for r in samples],
                    "matchedFrames":[r[0] for r in samples],"observationCount":len(samples),
                    "displayState":final_state,
                    "displayEndFrame":(f.get("reboundExtensionSamples") or samples)[-1][0],
                    "residualTailTrim":{"applied":False,"reason":"No persistent rebound residual rise"},
                })
            f["residualStableTailTrim"]={"applied":bool(tail_trim_rounds),"rounds":tail_trim_rounds}
            f["ransacMeasurementPasses"]=passes
            seed_rows=[r for r in h["samples"] if r[0] in selected]
            f["refinement"].insert(0,{"label":f"{variant} RANSAC · sample {h['id']}","kind":"iteration",
                "path":[r[:3] for r in h["samples"] if r[0]<=h.get("displayEndFrame",r[0])],
                "world":[[r[0],*r[3:6]] for r in h["samples"] if r[0]<=h.get("displayEndFrame",r[0])],
                "matchedFrames":list(selected),"observationCount":len(selected)})
            end=(f.get("reboundExtensionSamples") or f["fitSamples"])[-1][0]
            shot_event=command["robotEventSeconds"]
            extension_frames=[r[0] for r in f.get("reboundExtensionSamples", [])]

            def detection_scores(stage, state, *, ballistic=False, seed=False):
                t, point = state[0], np.asarray(state[1:4])
                before = times < t
                world = np.empty((len(times), 3))
                for mask, velocity, spin in ((before,state[4:7],state[10:13]),
                                             (~before,state[7:10],state[13:16])):
                    if not mask.any():
                        continue
                    if ballistic:
                        dt = times[mask]-t
                        world[mask] = point + dt[:,None]*velocity
                        world[mask,2] -= .5*GRAVITY*dt**2
                    else:
                        world[mask] = sample_fit(bridge,camera,config,t,point,velocity,spin,times[mask])[0]
                uv = camera.project(world)
                associations = stage.pop("associationSlots", selected)
                training = set(stage.get("trainingFrames", []))
                withheld = set(stage.get("withheldFrames", []))
                included = set(selected) if seed else (training | withheld or {r[0] for r in stage["path"]})
                scale = stage.pop("associationScale", None)
                window = set(stage.pop("associationWindow", []))
                seed_residuals = {row[0]:[row[6:9], *(row[9] if len(row)>9 else [])]
                                  for row in h["samples"]} if seed else {}
                rows = {}
                for i, frame in enumerate(frames):
                    if seed and frame not in seed_residuals:
                        continue
                    if not np.isfinite(uv[i]).all() or world[i] @ camera.r[2]+camera.t[2] <= .02:
                        continue
                    scores = []
                    for slot,detection in enumerate(groups[frame]):
                        if seed:
                            terms = seed_residuals[frame]
                            if slot >= len(terms):
                                break
                            px, _, error = terms[slot]
                        else:
                            px = np.linalg.norm(uv[i]-[detection["x"],detection["y"]])
                            error = np.linalg.norm(residual_for(world[i],uv[i],frame,slot))
                        if scale is None:
                            weight = float(1/np.hypot(1.,error/(sigma if seed else 2.)))
                        else:
                            diameter_error=abs(residual_for(world[i],uv[i],frame,slot)[2])
                            match_error=np.hypot(px,min(.25*diameter_error,scale))
                            weight = math.exp(-math.sqrt(2)*max(0.,match_error/scale-FULL_WEIGHT_SIGMAS)/LAPLACE_TAIL_SCALE)
                            if px >= defaults["gate"]*scale:
                                weight=0.
                        scores.append([round(float(px),3),round(float(error),3),round(weight,4)])
                    status = 2 if frame in withheld else 1 if frame in included else 3 if frame in extension_frames and stage is final_stage else 0
                    rows[int(frame)] = [status, int(associations.get(frame,0)), scores,
                                        None if scale is None else 2 if frame in associations else 1 if frame in window else 0]
                stage["detectionRefinement"] = {"rows":rows, "gate":None if scale is None else defaults["gate"]*scale,
                                                "seed":seed,"gateUnit":"px" if scale is not None else None}

            final_stage = f["refinement"][-1]
            final_stage["reboundEndReason"] = f.get("reboundEndReason")
            for i,stage in enumerate(f["refinement"]):
                state=stage.pop("displayState",None)
                if i==0:
                    state=seed_state
                if state is not None:
                    detection_scores(stage,state,ballistic=i==0 and not fitted_spin,seed=i==0)
                    stage["displayPath"]=display_flight(
                        bridge,camera,config,frame_times,shot_event,
                        stage.pop("displayEndFrame",max(row[0] for row in stage["path"])) if i else max(row[0] for row in seed_rows),
                        state,contour,ballistic=i==0 and not fitted_spin)
                    if i==0:
                        exact={row[0]:row[:3] for row in h["samples"]}
                        stage["displayPath"]=[exact.get(row[0],row) for row in stage["displayPath"]]
            impact=f["impact"]
            state=[impact["seconds"],*impact["positionM"],*impact["incomingMps"],
                   *impact["outgoingMps"],*f["spinPriorRadPerSec"],*f["reboundSpinPriorRadPerSec"]]
            f["displayPath"]=display_flight(bridge,camera,config,frame_times,shot_event,end,state,contour)
            f["detectionRefinement"] = final_stage.get("detectionRefinement")
            f["ransacInitialization"]={"variant":variant,"sample":h["id"],"score":score,
                "impactFrame":h["impactFrame"],"inliers":len(selected),"alternatives":sum(s>0 for s in selected.values())}
            f["refinementObservations"]=[[int(frame),*xy.tolist()] for frame,xy in zip(frames,pixels,strict=True)]
            return with_net_crossing(f,radius)
        raise ValueError("No shortlisted hypothesis passed the physics fit")
    finally:
        bridge.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording",type=Path)
    parser.add_argument("analysis",type=Path)
    parser.add_argument("review",type=Path)
    parser.add_argument("shot",type=int)
    parser.add_argument("--variant",help="Saved RANSAC version. Defaults to the spin version when available.")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    report=read_json(args.review)
    variant=args.variant or ("Shared lighting + spin" if "Shared lighting + spin" in report["variants"] else "Shared lighting")
    result=refine(args.recording,args.analysis,report,args.shot,variant)
    write_json(args.output,result)
    print(result["ransacInitialization"],result["fitQuality"],len(result["fitSamples"]))


if __name__=="__main__":
    main()
