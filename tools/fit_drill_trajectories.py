"""Estimate table-anchored trajectories from the native drill observation export."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import brentq, least_squares

from tools.analyze_drill_dataset import load_recording
from tools.fit_drill_geometry import Camera, LINE_NAMES, calibrate
from tools.fit_observed_impact_trajectories import xyz
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.trajectory_impact_audio import RecordingAudio
from tools.trajectory_refinement_trace import SUPPORTS_CALLBACK, capture_iterations, projection_snapshot


ROOT = Path(__file__).resolve().parents[1]
TABLE_LENGTH, HALF_WIDTH = 2.74, .7625
REFINEMENT_SCHEDULE = ((8., 14), (5., 14), (3., 14), (2., 48))
BOUNDARY_NOISE_SCALES = (12., 10., 8., 6.5, 5., 4., 3.2, 2.6, 2.2, 2.)


def frame_holdout(frames):
    every = int(os.environ.get("DRILL_FRAME_HOLDOUT", "0"))
    return frames % every == 0 if every > 1 else np.zeros(len(frames), dtype=bool)


def refine_with_noise_schedule(residual, start, states, *, balanced_residual=None, **options):
    for scale,budget in REFINEMENT_SCHEDULE:
        if balanced_residual is None:
            objective,loss = residual,"soft_l1"
        else:
            objective = lambda q: balanced_residual(q,scale)
            loss = "linear"
        fit = least_squares(objective,start,loss=loss,f_scale=scale,max_nfev=budget,
                            **options,**capture_iterations(states))
        start = fit.x
    return fit


def write_json(path, value):
    path.write_text(json.dumps(value, allow_nan=False, separators=(",", ":")) + "\n")


def contact_candidates(time, pixels, camera, radius, min_rebound=6):
    """Compare a local impact kink against a smooth arc on identical samples."""
    results = []
    for j, instant in enumerate(time):
        local = time - instant
        use = np.flatnonzero((abs(local) <= .043) & (abs(local) > .002))
        if np.count_nonzero(local[use] < 0) < 6 or np.count_nonzero(local[use] > 0) < min_rebound:
            continue
        dt = local[use] * 100
        y = pixels[use]
        base = np.column_stack([np.ones(len(dt)), dt, dt*dt])
        hinged = np.column_stack([np.ones(len(dt)), dt, np.maximum(dt, 0)])
        smooth = base @ np.linalg.lstsq(base, y, rcond=None)[0]
        fit = np.linalg.lstsq(hinged, y, rcond=None)[0]
        error = np.linalg.norm(hinged@fit-y, axis=1)
        change = fit[2] * 100
        gain = np.median(np.linalg.norm(smooth-y, axis=1)) - np.median(error)
        if gain < .23 or change[1] > -110 or np.median(error) > 4.5:
            continue
        # Do not accept catch-net or wall reflections as table contacts.
        if max(fit[1,0], fit[1,0]+fit[2,0]) > -.7:
            continue
        location = camera.at_height(fit[0][None,:], radius)[0]
        if not (.025 < location[0] < TABLE_LENGTH-.01 and abs(location[1]) < HALF_WIDTH-.01):
            continue
        if np.any(~np.isfinite(location)):
            continue
        results.append((float(gain/(.5+np.median(error))), j, location))
    # Cluster adjacent samples of the same kink before trying another impact.
    selected = []
    for score, j, point in sorted(results, key=lambda row: -row[0]):
        if all(abs(time[j]-time[other]) > .034 for _, other, _ in selected):
            selected.append((score, j, point))
    return selected[:4]


def fit_velocity(camera, position, time, pixels, gravity):
    rays = camera.rays(pixels)
    ray_camera = rays @ camera.r.T
    normals = np.stack([
        np.column_stack([np.ones(len(time)), np.zeros(len(time)), -ray_camera[:,0]]),
        np.column_stack([np.zeros(len(time)), np.ones(len(time)), -ray_camera[:,1]]),
    ], axis=1)
    d = normals @ camera.r
    static = position + time[:,None]**2 * np.array([0,0,-gravity/2])
    rhs = -np.sum(d * (static-camera.center)[:,None,:], axis=2)
    return np.linalg.lstsq((d*time[:,None,None]).reshape(-1,3), rhs.ravel(), rcond=None)[0]


def flight(bridge, config, t, p, v, omega, times, *, states=False, rebound=None):
    result = bridge.request({
        "type": "flightFromImpact", "calibration": config, "times": np.asarray(times).tolist(),
        "impact": {"t": float(t), "position": xyz(p), "velocity": xyz(v), "omega": xyz(omega)},
        "output": "states" if states else "positions",
        **({"rebound": True, "tableBounce": rebound} if rebound is not None else {}),
    })
    return result["samples"] if states else np.asarray(result["positions"], dtype=float)


def loss_summary(error, checked):
    def numbers(values):
        if not len(values):
            return {"count":0,"medianPx":None,"p90Px":None,"rmsPx":None}
        return {"count": len(values), "medianPx": float(np.median(values)),
                "p90Px": float(np.quantile(values,.9)), "rmsPx": float(np.sqrt(np.mean(values**2)))}
    return {"optimization": numbers(error[~checked]), "withheldFrames": numbers(error[checked])}


def sample_fit(bridge, camera, config, t, p, v, omega, times):
    world = flight(bridge, config, t,p,v,omega,times)
    return world, camera.project(world)


def reject(diagnostic, reason):
    if diagnostic is not None:
        diagnostic["reason"]=reason
    return None


def fit_trace(groups, frames, pixels, label, states, project, training, withheld):
    ids = np.concatenate(groups)
    return [snapshot for i,q in enumerate(states)
            if (snapshot := projection_snapshot(
                f"{label} · " + (f"iteration {i}" if i else "initial"),
                frames[ids], *map(np.concatenate, zip(*project(q,groups))), pixels[ids],
                frames[np.concatenate(training)], frames[np.concatenate(withheld)])) is not None]


def supported_rebound(times, pixels, world, projected, last_time, radius, image_size):
    """Return the supported prefix and first failure, allowing isolated misses."""
    errors = np.linalg.norm(projected-pixels,axis=1)
    width,height = image_size
    missed = []
    last_good = -1
    stop = "End of tracked detections"
    for i,(time,point,uv,error) in enumerate(zip(times,world,projected,errors)):
        if time-last_time > .040:
            stop = "Detection gap exceeded 40 ms"
            break
        if not np.isfinite(point).all() or not np.isfinite(uv).all():
            stop = "Invalid projection"
            break
        if point[2] < radius-.003:
            stop = "Predicted second contact with table height"
            break
        if not (0<=uv[0]<width and 0<=uv[1]<height):
            stop = "Projection left the image"
            break
        if error <= 7.:
            last_good = i
        missed.append(error > 7.)
        if sum(missed[-4:]) >= 3:
            stop = "At least 3 of 4 detections exceeded 7 px"
            break
        last_time = time
    return last_good+1, stop


def extend_rebound(time, pixels, frames, last_id, project, radius, stop=None):
    ids = np.arange(last_id+1,len(time))
    if stop or not len(ids):
        samples = []
        reason = stop or "End of tracked detections"
    else:
        world,uv = project(ids)
        count,reason = supported_rebound(time[ids],pixels[ids],world,uv,time[last_id],radius,(1280,720))
        samples = [[int(frames[j]),float(time[j]),*p.tolist(),*x.tolist()]
                   for j,p,x in zip(ids[:count],world[:count],uv[:count])]
    return {"reboundExtensionSamples":samples,"reboundEndReason":reason}


def fit_bounce(bridge, camera, config, time, pixels, frames, score, ix, seed, omega, diagnostic=None,
               *, seed_time=None, seed_velocities=None, incoming_window=.54, support_ids=None,
               initial_time=None, noise_scale=None, measurement_residual=None, impact_residual=None,
               table_bounce=None):
    radius = config["physics"]["ballDiameterM"]/2
    anchor = time[ix] if seed_time is None else seed_time
    delta = time-anchor
    available = np.arange(len(time)) if support_ids is None else support_ids
    incoming = available[(delta[available] < -.006) &
                         ((delta[available] > -incoming_window) | (support_ids is not None))]
    outgoing = available[(delta[available] > .006) & ((delta[available] < .195) | (support_ids is not None))]
    if len(incoming) < 14 or len(outgoing) < 9 or np.ptp(time[incoming]) < .060:
        return reject(diagnostic,"Too little incoming or rebound support around this candidate")
    if seed_velocities is None:
        pre_v = fit_velocity(camera, seed, delta[incoming], pixels[incoming], config["gravity"])
        post_v = fit_velocity(camera, seed, delta[outgoing[:21]], pixels[outgoing[:21]], config["gravity"])
    else:
        pre_v, post_v = seed_velocities
    lower = np.array([.02,-HALF_WIDTH+.005,-.012,.35,-8.,-14.,.15,-8.,.10])
    upper = np.array([TABLE_LENGTH-.01,HALF_WIDTH-.005,.012,18.,8.,-.12,18.,8.,10.])
    offset = 0. if initial_time is None else initial_time-anchor
    if table_bounce is None:
        q0 = np.r_[seed[:2], offset, pre_v, post_v]
        state = flight(bridge,config,anchor,seed,np.clip(pre_v,lower[3:6]+1e-5,upper[3:6]-1e-5),omega,[anchor],
                       states=True,rebound={"restitutionOffset":0., "friction":.17})[0]
        fixed_spin = np.array([state["omega"][axis] for axis in "xyz"])
    else:
        q0 = np.r_[seed[:2], offset, pre_v, table_bounce["restitutionOffset"], table_bounce["friction"]]
        lower = np.r_[lower[:6], -.25, 0.]
        upper = np.r_[upper[:6], .2, .65]
    q0 = np.clip(q0,lower+1e-5,upper-1e-5)

    def bounce_options(q):
        return {"restitutionOffset": float(q[6]), "friction": float(q[7])}

    def rebound_state(q):
        if table_bounce is None:
            return q[6:9], fixed_spin
        t = anchor + q[2]
        bounce = flight(bridge,config,t,np.r_[q[:2],radius],q[3:6],omega,[t],
                        states=True,rebound=bounce_options(q))[0]
        return tuple(np.array([bounce[key][axis] for axis in "xyz"]) for key in ("velocity","omega"))

    def run(parameters, parts):
        x,y,dt = parameters[:3]
        t, p = anchor+dt, np.array([x,y,radius])
        ids = np.concatenate(parts)
        world = np.empty((len(ids),3))
        rebound = time[ids] >= t
        if (~rebound).any():
            world[~rebound] = flight(bridge,config,t,p,parameters[3:6],omega,time[ids[~rebound]])
        if rebound.any():
            if table_bounce is None:
                world[rebound] = flight(bridge,config,t,p,parameters[6:9],fixed_spin,time[ids[rebound]])
            else:
                world[rebound] = flight(bridge,config,t,p,parameters[3:6],omega,time[ids[rebound]],
                                        rebound=bounce_options(parameters))
        uv = camera.project(world)
        split = len(parts[0])
        return [(world[:split],uv[:split]),(world[split:],uv[split:])]

    # Frames in a fixed ordinal fold never reach either least-squares fit.
    solves = []
    converged = True
    def solve(parts, initial, include_contact=False):
        nonlocal converged
        optimization = []
        for ids in parts:
            train = ids[~frame_holdout(frames[ids])]
            near = abs(delta[train])<=.006
            optimization.append(train if len(train)==len(ids) else np.sort(np.r_[train[~near][::2],train[near]]))
        states = [initial.copy()]
        if SUPPORTS_CALLBACK:
            solves.append((tuple(parts), optimization, states))

        def error(q):
            projected = run(q, optimization)
            terms = []
            for (world,uv),ids in zip(projected,optimization):
                values = uv-pixels[ids] if measurement_residual is None else measurement_residual(world,uv,ids)
                if include_contact:
                    values = values*np.where(abs(delta[ids])<=.008,.5,1.)[:,None]
                terms.append(values.ravel())
            if impact_residual is not None:
                terms.append(np.atleast_1d(impact_residual(anchor+q[2],np.r_[q[:2],radius])))
            if table_bounce is not None:
                terms.append(np.array([q[6]/.08, (q[7]-.25)/.15]))
            residual = np.concatenate(terms)
            return np.where(np.isfinite(residual), residual, 1e4)

        contact_scale = [1.,1.,1.] if table_bounce is None else [.08,.15]
        options = dict(bounds=(lower,upper),x_scale=[.15,.15,.006,2.,1.,1.5,*contact_scale])
        if noise_scale is None:
            return refine_with_noise_schedule(error,initial,states,**options).x
        fit = least_squares(error,initial,loss="soft_l1",f_scale=noise_scale,max_nfev=240,
                            ftol=1e-6,xtol=1e-6,gtol=1e-6,**options,**capture_iterations(states))
        converged &= fit.success
        return fit.x

    parts = [incoming, outgoing]
    q = solve(parts,q0)
    # Truncate at the first sustained deviation (second contact or obstruction).
    _, uv = run(q, parts)[1]
    misses = (np.linalg.norm(uv-pixels[outgoing], axis=1) > 7) & (~frame_holdout(frames[outgoing]))
    eligible = np.flatnonzero(np.convolve(misses.astype(int), np.ones(6,dtype=int), mode="valid") >= 5)
    if len(eligible):
        if eligible[0] < 9:
            return reject(diagnostic,"Rebound diverged too soon")
        parts[1] = outgoing[:eligible[0]]
        q = solve(parts,q)
    near = available[abs(delta[available])<=.006]
    if len(near):
        parts = [np.sort(np.r_[parts[0],near[delta[near]<0]]),
                 np.sort(np.r_[parts[1],near[delta[near]>=0]])]
        q = solve(parts,q,include_contact=True)
    if not converged:
        return reject(diagnostic,"Fixed-noise fit did not converge")
    fitted = run(q,parts)
    if any(not np.isfinite(world).all() or not np.isfinite(uv).all() for world, uv in fitted):
        return reject(diagnostic, "Flight integrator returned a nonfinite sample")
    combined = np.concatenate(parts)
    errors = np.concatenate([np.linalg.norm(uv-pixels[ids],axis=1) for (_,uv),ids in zip(fitted,parts)])
    held = frame_holdout(frames[combined])
    validation = held if held.any() else np.ones(len(held),dtype=bool)
    if diagnostic is not None and np.any(held):
        diagnostic.update(heldFrames=int(held.sum()),medianPx=float(np.median(errors[held])),
                          p90Px=float(np.quantile(errors[held],.9)))
    slack = max(1., (noise_scale or 2.)/2.)
    if (np.count_nonzero(validation) < 5 or np.median(errors[validation]) > 3*slack or
            np.quantile(errors[validation], .9) > 7*slack):
        return reject(diagnostic,"Withheld-frame support or reprojection error failed")
    physical = slice(None) if table_bounce is None else slice(6)
    if np.any(abs(q[physical]-lower[physical]) < 1e-4) or np.any(abs(q[physical]-upper[physical]) < 1e-4):
        return reject(diagnostic,"A fitted bounce parameter reached its bound")
    t, p = anchor+q[2], np.r_[q[:2],radius]
    if np.any(np.concatenate([world for world,_ in fitted])[time[combined]<t,2] < -.012):
        return reject(diagnostic,"Fitted incoming arc went below the tabletop")
    refinement = []
    for i,(groups, training, states) in enumerate(solves):
        label = "Contact frames included" if any(np.any(abs(delta[ids])<=.006) for ids in groups) else \
                "Physics fit" if not i else "Trimmed rebound fit"
        for state in states:
            trace = fit_trace(groups, frames, pixels, label,[state],run,training,
                              [ids[frame_holdout(frames[ids])] for ids in groups])
            if trace:
                trace[0]["label"] = f"{label} · iteration {len(refinement)}"
                after_velocity, after_spin = rebound_state(state)
                trace[0]["displayState"] = [float(anchor+state[2]),*state[:2],radius,
                                           *state[3:6],*after_velocity,*omega,*after_spin]
                refinement.extend(trace)
    after_velocity, after_spin = rebound_state(q)
    return {
        "status":"table_bounce",
        "impact":{"seconds":float(t),"positionM":p.tolist(),"imagePx":camera.project(p).tolist(),
                  "incomingMps":q[3:6].tolist(),"outgoingMps":after_velocity.tolist(),"initialKinkScore":score,
                  **({"tableBounce":bounce_options(q)} if table_bounce is not None else {})},
        "spinPriorRadPerSec":omega.tolist(),
        "reboundSpinPriorRadPerSec":after_spin.tolist(),
        "fitQuality":loss_summary(errors,held),
        "refinement":refinement,
        **extend_rebound(time,pixels,frames,int(parts[1][-1]),
                         lambda ids: sample_fit(bridge,camera,config,t,p,after_velocity,after_spin,time[ids]),
                         radius,"Sustained deviation during fitted rebound" if len(eligible) else None),
        "fitSamples":[[int(frames[j]),float(time[j]),*point.tolist(),*image.tolist()]
                      for (world,uv),ids in zip(fitted,parts) for j,point,image in zip(ids,world,uv)],
    }


def fit_unanchored(bridge,camera,config,time,pixels,frames,silhouette,omega,diagnostic=None):
    # Estimate scale from the known ball diameter and the apparent minor axis.
    # A weak size model makes this useful for review without equating its scale
    # confidence to a surface-anchored bounce.
    if len(time) < 18:
        return reject(diagnostic,"Fewer than 18 usable detections")
    cutoff = np.searchsorted(time, time[0]+.19)
    indices = np.arange(min(cutoff,len(time)))
    if len(indices) < 16:
        return reject(diagnostic,"Fewer than 16 detections in the initial 190 ms")
    t = time[0]
    diameter = config["physics"]["ballDiameterM"]
    ray = camera.rays(pixels[:1])[0]
    rough_depth = np.clip(camera.k[0,0]*diameter/np.median(silhouette[indices[:6]]), .65, 4.5)
    p0 = camera.center+ray*rough_depth
    v0 = fit_velocity(camera,p0,time[indices]-t,pixels[indices],config["gravity"])
    lo, hi = [.55,.20,-8.,-10.], [5.,20.,8.,13.]
    refinement = []

    def model(q, ids):
        return sample_fit(bridge,camera,config,t,camera.center+ray*q[0],q[1:],omega,time[ids])

    def solve(ids, start, label, previous=None, *, added_count=0):
        failure = diagnostic if previous is None else None
        train = ids[~frame_holdout(frames[ids])]
        held = ids[frame_holdout(frames[ids])]

        def residual(q):
            positions, uv = model(q,train)
            depth = (positions@camera.r.T+camera.t)[:,2]
            predicted = camera.k[0,0]*diameter / np.maximum(depth,.1)
            diam_error = np.log(predicted / silhouette[train])
            error = np.r_[(uv-pixels[train]).ravel(), 4*diam_error, 5*np.log(q[0]/rough_depth)]
            return np.where(np.isfinite(error), error, 1e4)

        states = [start.copy()]
        fit = refine_with_noise_schedule(residual,start,states,bounds=(lo,hi),x_scale=[.5,2.,2.,2.])
        if np.any(np.isclose(fit.x,lo,atol=.001)) or np.any(np.isclose(fit.x,hi,atol=.001)):
            return reject(failure,"Flight depth or velocity reached its bound")
        world, uv = model(fit.x,ids)
        if not np.isfinite(world).all() or not np.isfinite(uv).all():
            return reject(failure,"Flight integrator returned a nonfinite sample")
        error = np.linalg.norm(uv-pixels[ids],axis=1)
        checked = frame_holdout(frames[ids])
        validation = checked if checked.any() else np.ones(len(checked),dtype=bool)
        if validation.sum() < 3 or np.median(error[validation]) > 3 or np.quantile(error[validation],.9) > 7:
            return reject(failure,"Withheld-frame support or reprojection error failed")
        if world[:,2].min() < -.04 or world[:,2].max() > 2.2:
            return reject(failure,"Fitted flight left the allowed height range")
        if previous is not None:
            common = np.isin(ids, previous[0]) & validation
            prior_error = previous[1]
            if np.sqrt(np.mean(error[common]**2)) > np.sqrt(np.mean(prior_error**2)) + .25:
                return None
        if added_count and np.quantile(error[-added_count:],.9) > 3.:
            return None
        if SUPPORTS_CALLBACK:
            if not np.array_equal(states[-1],fit.x):
                states.append(fit.x)
            trace = fit_trace([ids],frames,pixels,label,states,
                              lambda q,_: [model(q,ids)], [train], [held])
            for stage in trace:
                stage["observationCount"] = len(ids)
            refinement.extend(trace)
        return fit.x, world, uv, error, checked

    initial = np.clip(np.r_[rough_depth,v0],np.array(lo)+.001,np.array(hi)-.001)
    result = solve(indices, initial, "Initial flight fit")
    if result is None:
        return None
    initial_validation = (indices, result[3][result[4]] if result[4].any() else result[3])
    next_id = cutoff
    while next_id < len(time):
        q = result[0]
        end = int(np.searchsorted(time, time[next_id] + .040, side="right"))
        candidates = np.arange(next_id, end)
        next_world, next_uv = model(q,candidates)
        for radius_px in (3., 6., 10.):
            added = []
            last = indices[-1]
            misses = 0
            for j, point, uv in zip(candidates,next_world,next_uv):
                if time[j]-time[last] > .040 or not np.isfinite(point).all() or not np.isfinite(uv).all():
                    break
                if point[2] < -.04 or not (0 <= uv[0] < 1280 and 0 <= uv[1] < 720):
                    break
                if np.linalg.norm(uv-pixels[j]) <= radius_px:
                    last = j
                    added.append(j)
                    misses = 0
                else:
                    misses += 1
                    if misses == 3:
                        break
            # A single bad observation should not veto the supported prefix.
            for count in dict.fromkeys((len(added), len(added)//2, min(len(added),3))):
                if not count:
                    continue
                grown = np.r_[indices, added[:count]]
                updated = solve(grown, q, "Grow flight", initial_validation,
                                added_count=count if radius_px > 3. else 0)
                if updated is not None:
                    break
            else:
                continue
            break
        else:
            break
        indices, result = grown, updated
        next_id = indices[-1] + 1
    q, world, uv, error, checked = result
    prediction=predict_edge_contact(bridge,camera,config,t,world[0],q[1:],omega,time,pixels)
    return {
        "status":"table_contact_predicted" if prediction else "flight_only_scale_weak",
        **({"predictedImpact":prediction} if prediction else {}),
        "spinPriorRadPerSec":omega.tolist(),
        "fitQuality":loss_summary(error,checked),
        "refinement":refinement,
        "fitSamples":[[int(frame),float(sec),*point.tolist(),*image.tolist()]
                      for frame,sec,point,image in zip(frames[indices],time[indices],world,uv)],
    }


def fit_short_rebound(bridge,camera,config,time,pixels,frames,ix,seed,omega,*,seed_time=None):
    anchor = time[ix] if seed_time is None else seed_time
    delta=time-anchor
    before=np.flatnonzero((delta<-.006)&(delta>-.54))
    after=np.flatnonzero((delta>.006)&(delta<.195))[:12]
    if len(before)<14 or len(after)<3 or np.ptp(time[before])<.060:
        return None
    near=np.flatnonzero(abs(delta)<=.006)
    before=np.sort(np.r_[before,near[delta[near]<0]])
    after=np.sort(np.r_[after,near[delta[near]>=0]])
    # A brief rebound constrains contact through the existing bounce model.
    # Its few samples cannot independently constrain a second velocity vector.
    bounce={"restitutionOffset":0.,"friction":.17}
    kept=[]
    train=[]
    for group in (before,after):
        held=group[frame_holdout(frames[group])]
        if not len(held) and int(os.environ.get("DRILL_FRAME_HOLDOUT","0"))>1:
            held=group[-1:]
        kept.append(held)
        train.append(group[~np.isin(group,held)])
    radius=config["physics"]["ballDiameterM"]/2
    lo=np.array([.025,-HALF_WIDTH+.01,-.008,.35,-8.,-14.])
    hi=np.array([TABLE_LENGTH-.01,HALF_WIDTH-.01,.008,18.,8.,-.12])
    v=fit_velocity(camera,seed,delta[before],pixels[before],config["gravity"])
    start=np.clip(np.r_[seed[:2],0.,v],lo+1e-5,hi-1e-5)
    def predict(q,groups):
        t=anchor+q[2]
        p=np.r_[q[:2],radius]
        ids=np.concatenate(groups)
        world=np.empty((len(ids),3))
        after_contact=time[ids]>=t
        for mask,rebound in ((~after_contact,None),(after_contact,bounce)):
            if mask.any():
                world[mask]=flight(bridge,config,t,p,q[3:],omega,time[ids[mask]],rebound=rebound)
        return np.split(world,[len(groups[0])])
    def errors(q,groups):
        return [camera.project(world)-pixels[group] for world,group in zip(predict(q,groups),groups)]
    def objective(q,scale):
        residuals = []
        for e,ids in zip(errors(q,train),train):
            # Apply soft L1 in pixel units before equalizing the contribution
            # of the long incoming arc and short rebound.
            robust = e*np.sqrt(2/(np.hypot(1,e/scale)+1))
            weights = np.where(abs(delta[ids])<=.008,.5,1.)
            residuals.append((robust*weights[:,None]).ravel()/np.sqrt(len(e)))
        residual = np.concatenate(residuals)
        return np.where(np.isfinite(residual), residual, 1e4)
    states = [start.copy()]
    fit=refine_with_noise_schedule(None,start,states,balanced_residual=objective,
                      bounds=(lo,hi),x_scale=[.15,.15,.006,2.,1.,1.5])
    if np.any(fit.active_mask):
        return None
    groups=(before,after)
    path=predict(fit.x,groups)
    if any(not np.isfinite(world).all() for world in path):
        return None
    residuals=[np.linalg.norm(e,axis=1) for e in errors(fit.x,groups)]
    if any(np.median(e)>3 or np.quantile(e,.9)>7 for e in residuals):
        return None
    if any(np.median(np.linalg.norm(e,axis=1))>3.5 for e in errors(fit.x,[h if len(h) else t for h,t in zip(kept,train)])) or path[0][:,2].min()<-.012:
        return None
    t=anchor+fit.x[2]
    p=np.r_[fit.x[:2],radius]
    outgoing=flight(bridge,config,t,p,fit.x[3:],omega,[t],states=True,rebound=bounce)[0]
    checked=np.isin(np.concatenate(groups),np.concatenate(kept))
    refinement = fit_trace(groups,frames,pixels,"Short rebound fit",states,
        lambda q,ids: [(world,camera.project(world)) for world in predict(q,ids)],
        train,kept) if SUPPORTS_CALLBACK else []
    return dict(status="table_bounce_short_rebound",
                impact=dict(seconds=float(t),positionM=p.tolist(),imagePx=camera.project(p).tolist(),
                            incomingMps=fit.x[3:].tolist(),
                            outgoingMps=[outgoing["velocity"][axis] for axis in "xyz"],
                            reboundObservations=len(after)),
                fitQuality=loss_summary(np.concatenate(residuals),checked),
                refinement=refinement,
                **extend_rebound(time,pixels,frames,int(after[-1]),
                    lambda ids: (lambda world: (world,camera.project(world)))(
                        flight(bridge,config,t,p,fit.x[3:],omega,time[ids],rebound=bounce)),
                    radius),
                fitSamples=[[int(frames[j]),float(time[j]),*position.tolist(),*uv.tolist()]
                            for group,world in zip(groups,path)
                            for j,position,uv in zip(group,world,camera.project(world))])


def predict_edge_contact(bridge,camera,config,origin_time,origin,velocity,omega,time,pixels):
    radius=config["physics"]["ballDiameterM"]/2
    eligible=time<=origin_time+.36
    timeline=time[eligible]
    world=flight(bridge,config,origin_time,origin,velocity,omega,timeline)
    errors=np.linalg.norm(camera.project(world)-pixels[eligible],axis=1)
    missed=np.flatnonzero((errors[1:]>7)&(errors[:-1]>7))
    end=missed[0] if len(missed) else len(timeline)-1
    supported=np.flatnonzero(errors[:end+1]<=5)
    if len(supported)<14:
        return None
    last=timeline[supported[-1]]
    def position(t):
        return flight(bridge,config,origin_time,origin,velocity,omega,[t])[0]
    start,end=last-.004,last+.12
    if position(start)[2]<radius or position(end)[2]>=radius:
        return None
    t=brentq(lambda value:position(value)[2]-radius,start,end)
    p=position(t)
    u,v=camera.project(p)
    if not (0<=p[0]<=TABLE_LENGTH and abs(p[1])<=HALF_WIDTH):
        return None
    if min(u,v,1279-u,719-v)>16:
        return None
    return dict(seconds=t,positionM=p.tolist(),imagePx=[float(u),float(v)],
                offscreen=bool(not(0<=u<1280 and 0<=v<720)),extrapolationMs=float(max(0.,t-last)*1000))


def audio_contact_seeds(audio, candidates, camera, radius, time, pixels):
    """Seed continuous impact times using local, two-sided image support."""
    seeds = []
    for candidate in candidates:
        # Get a spatial hypothesis to correct travel time, then update it
        # from the two image arcs at the proposed contact.
        nominal = audio.zero_s + candidate["microphone_time_ms"] * .001 * audio.wav_seconds_scale
        if nominal < time[0] - .02 or nominal > time[-1] + .03:
            continue
        nearest = np.argmin(abs(time - nominal))
        point = camera.at_height(pixels[nearest:nearest+1], radius)[0]
        if not np.isfinite(point).all():
            continue
        for shift in (0., -audio.sigma_s, audio.sigma_s):
            anchor = audio.corrected_time(candidate, point * [1, 1, 0], camera.center) + shift
            dt = time - anchor
            nearby = abs(dt) < .060
            dt = dt[nearby]
            if np.count_nonzero(dt < 0) < 5 or np.count_nonzero(dt > 0) < 3:
                continue
            design = np.column_stack([np.ones(len(dt)), dt, np.maximum(dt, 0)])
            observed = pixels[nearby]
            hinge = np.linalg.lstsq(design, observed, rcond=None)[0]
            if hinge[2, 1] > -80 or np.median(np.linalg.norm(design @ hinge - observed, axis=1)) > 5:
                continue
            seed = camera.at_height(hinge[None, 0], radius)[0]
            if not (.025 < seed[0] < TABLE_LENGTH-.01 and abs(seed[1]) < HALF_WIDTH-.01):
                continue
            anchor = audio.corrected_time(candidate, seed * [1, 1, 0], camera.center) + shift
            if all(abs(anchor - prior[0]) > .002 for prior in seeds):
                seeds.append((anchor, seed, candidate))
    return seeds


def boundary_inliers(bridge, camera, config, time, pixels, fit, boundary, side, *, gate):
    """Find nearby support along one end of the current physical arc."""
    impact = fit["impact"]
    t = impact["seconds"]
    if side == "incoming":
        candidates = np.flatnonzero(time < time[boundary])
        candidates = candidates[::-1]
        velocity, spin = impact["incomingMps"], fit["spinPriorRadPerSec"]
    else:
        candidates = np.flatnonzero(time > time[boundary])
        velocity, spin = impact["outgoingMps"], fit["reboundSpinPriorRadPerSec"]
    if not len(candidates):
        return []
    world, uv = sample_fit(bridge,camera,config,t,np.asarray(impact["positionM"]),
                           velocity,spin,time[candidates])
    minimum_height = -.012 if side == "incoming" else config["physics"]["ballDiameterM"]/2-.003
    added, misses, last = [], 0, boundary
    for j, point, image in zip(candidates,world,uv):
        if (abs(time[j]-time[last]) > .040 or not np.isfinite(point).all() or point[2] < minimum_height or
                not (0 <= image[0] < 1280 and 0 <= image[1] < 720)):
            break
        if np.linalg.norm(image-pixels[j]) <= gate:
            added.append(j)
            misses = 0
            last = j
        else:
            misses += 1
            if misses >= 3:
                break
    return added


def grow_audio_bounce(bridge, camera, config, time, pixels, frames, omega, anchor, point, best=None):
    """Alternate boundary matching and optimization until neither end grows."""
    index = int(np.argmin(abs(time-anchor)))
    local = best is None
    if local:
        best = fit_bounce(bridge,camera,config,time,pixels,frames,0.,index,point,omega,
                          seed_time=anchor,incoming_window=.16)
        if best is None:
            return None
    history = []

    def snapshot(fit, label, matched=None):
        samples = np.asarray(fit["fitSamples"])
        ids = np.searchsorted(frames,samples[:,0]) if matched is None else matched
        held = frame_holdout(frames[ids])
        trace = fit["refinement"]
        trained = trace[-1].get("trainingFrames") if trace else None
        world, projected = samples[:,2:5], samples[:,5:7]
        if matched is not None:
            impact = fit["impact"]
            t, point = impact["seconds"], np.asarray(impact["positionM"])
            world = np.empty((len(ids),3))
            incoming = time[ids] < t
            for mask, velocity, spin in (
                (incoming,impact["incomingMps"],fit["spinPriorRadPerSec"]),
                (~incoming,impact["outgoingMps"],fit["reboundSpinPriorRadPerSec"]),
            ):
                if mask.any():
                    world[mask] = flight(bridge,config,t,point,velocity,spin,time[ids[mask]])
            projected = camera.project(world)
        stage = projection_snapshot(label,frames[ids],world,projected,
                                    pixels[ids],trained,frames[ids][held])
        stage["observationCount"] = len(ids)
        impact = fit["impact"]
        stage["displayState"] = [impact["seconds"],*impact["positionM"],*impact["incomingMps"],
                                 *impact["outgoingMps"],*fit["spinPriorRadPerSec"],*fit["reboundSpinPriorRadPerSec"]]
        stage["displayEndFrame"] = (fit.get("reboundExtensionSamples") or fit["fitSamples"])[-1][0]
        if matched is not None:
            stage["matchedFrames"] = frames[np.setdiff1d(ids,np.searchsorted(frames,samples[:,0]))].tolist()
            stage["phase"] = "match"
        history.append(stage)
        return ids

    support = snapshot(best, "Sound-supported local bounce" if local else "Sound-supported bounce")
    core = support.copy()
    held_mask = frame_holdout(frames[core])
    if not held_mask.any():
        held_mask[:] = True
    held = core[held_mask]
    uv = np.asarray(best["fitSamples"])[:,5:7]
    initial_rms = float(np.sqrt(np.mean(np.sum((uv[held_mask]-pixels[held])**2,axis=1))))
    original = best
    total_passes = 0
    completed_scales = []

    def fit_support(ids, scale):
        impact = best["impact"]
        velocities = (impact["incomingMps"], impact["outgoingMps"])
        candidate = fit_bounce(
            bridge,camera,config,time,pixels,frames,0.,index,np.asarray(impact["positionM"]),omega,
            seed_time=anchor,seed_velocities=velocities,support_ids=ids,initial_time=impact["seconds"],
            noise_scale=scale,table_bounce=impact.get("tableBounce"),
        )
        if candidate is None:
            return None
        samples = np.asarray(candidate["fitSamples"])
        fitted = np.searchsorted(frames,samples[:,0])
        if not np.array_equal(ids,fitted):
            return None
        errors = np.linalg.norm(samples[:,5:7]-pixels[fitted],axis=1)
        extra = ~np.isin(fitted,core)
        if (np.sqrt(np.mean(errors[np.isin(fitted,held)]**2)) > initial_rms + max(.5,.25*scale)
                or (extra.any() and np.quantile(errors[extra],.9) > 1.5*scale)):
            return None
        return candidate

    for scale in BOUNDARY_NOISE_SCALES:
        # Coarse matches are provisional. Contract toward the measured core
        # until the first solve at this scale passes the same validation.
        seed = None
        for retain in (1., .5, .25, 0.):
            left = support[support<core[0]][::-1]
            right = support[support>core[-1]]
            ids = np.union1d(core,np.r_[left[:int(len(left)*retain)],right[:int(len(right)*retain)]])
            seed = fit_support(ids,scale)
            if seed is not None:
                break
        if seed is None:
            # Do not call an unconverged coarse result a fine solution.
            best = original
            break
        best = seed
        support = snapshot(best, f"{scale:g} px noise · optimize support")
        history[-1]["noiseScalePx"] = scale
        while True:
            changed = False
            for side in ("incoming", "rebound"):
                boundary = int(support[0] if side == "incoming" else support[-1])
                matches = boundary_inliers(bridge,camera,config,time,pixels,best,boundary,side,gate=4*scale)
                for count in dict.fromkeys((len(matches),len(matches)//2,min(4,len(matches)),1)):
                    if not 0 < count <= len(matches):
                        continue
                    ids = np.union1d(support,matches[:count])
                    accepted = fit_support(ids,scale)
                    if accepted is not None:
                        label = f"{scale:g} px noise · {side} · pass {total_passes+1}"
                        snapshot(best, f"{label} · match", ids)
                        best = accepted
                        total_passes += 1
                        support = snapshot(best, f"{label} · optimize")
                        history[-1]["noiseScalePx"] = scale
                        changed = True
                        break
            if not changed:
                break
        completed_scales.append(scale)
    if best is original:
        return original
    best["refinement"] = history
    best["boundaryGrowth"] = {"passes":total_passes,"finalObservations":len(support),
                              "convergedNoiseScalesPx":completed_scales}
    return best


def audio_support(audio, cue, instant, point, camera_center):
    corrected = audio.corrected_time(cue, np.asarray(point) * [1, 1, 0], camera_center)
    residual = abs(instant-corrected)/audio.sigma_s
    strength = cue.get("cnn_impact_score",0.)
    return strength*np.exp(-.5*residual**2), corrected, residual


def fit_audio_contact(bridge, camera, config, time, pixels, frames, omega, audio, visual=()):
    radius = config["physics"]["ballDiameterM"] / 2
    best_short = None
    for phase in ("initial", "expanded"):
        candidates = audio.result["audio_candidates"] if phase == "initial" else audio.expand()
        visual_seeds = []
        for _,j,point in visual:
            for cue in candidates:
                weight, _, residual = audio_support(audio,cue,time[j],point,camera.center)
                if cue.get("cnn_impact_score",0.) >= .5 and residual <= 2.:
                    visual_seeds.append((weight,(time[j],point,cue)))
        trials = [seed for _,seed in sorted(visual_seeds,key=lambda row:-row[0])]
        trials += audio_contact_seeds(audio, candidates, camera, radius, time, pixels)
        for anchor, point, cue in trials:
            index = int(np.argmin(abs(time - anchor)))
            fit = fit_bounce(bridge, camera, config, time, pixels, frames, 0., index, point, omega,
                             seed_time=anchor)
            if fit is None and cue.get("cnn_impact_score",0.) >= .5:
                fit = grow_audio_bounce(bridge,camera,config,time,pixels,frames,omega,anchor,point)
            if fit is None and best_short is None:
                fit = fit_short_rebound(bridge, camera, config, time, pixels, frames, index, point, omega,
                                        seed_time=anchor)
            if fit is None:
                continue
            location = np.asarray(fit["impact"]["positionM"]) * [1, 1, 0]
            corrected = audio.corrected_time(cue, location, camera.center)
            if abs(fit["impact"]["seconds"] - corrected) > 3 * audio.sigma_s:
                continue
            if fit["status"] == "table_bounce" and "boundaryGrowth" not in fit:
                grown = grow_audio_bounce(bridge,camera,config,time,pixels,frames,omega,anchor,point,best=fit)
                impact = grown["impact"]
                new_corrected = audio.corrected_time(cue, np.asarray(impact["positionM"]) * [1, 1, 0],
                                                     camera.center)
                if abs(impact["seconds"] - new_corrected) <= 3 * audio.sigma_s:
                    fit, corrected = grown, new_corrected
            fit["audioImpactProposal"] = {
                "source": phase, "seedCameraSeconds": anchor, "correctedCameraSeconds": corrected,
                "arrivalCameraSeconds": audio.zero_s + cue["microphone_time_ms"] * .001 * audio.wav_seconds_scale,
                "cnnLogit": cue["cnn_logit"], "timingSigmaMs": 1000 * audio.sigma_s,
            }
            if fit["status"] == "table_bounce":
                return fit
            best_short = fit
    return best_short


def with_net_crossing(fit, radius):
    for first, second in zip(fit["fitSamples"], fit["fitSamples"][1:]):
        if second[1] >= fit["impact"]["seconds"]:
            break
        if first[2] <= TABLE_LENGTH/2 < second[2] and second[1] - first[1] <= .022:
            fraction = (TABLE_LENGTH/2 - first[2]) / (second[2] - first[2])
            t, y, z = (first[k]+fraction*(second[k]-first[k]) for k in (1,3,4))
            if abs(y) <= HALF_WIDTH:
                fit["netCrossing"] = {"seconds":t,"yM":y,"ballBottomAboveNominalNetM":z-radius-.15}
            break
    return fit


def fit_shot(bridge,camera,config,seconds,parameters,shot,diagnostic=None,*,audio=None,impact_seeds=()):
    track = np.asarray(shot["observations"])
    if diagnostic is not None:
        diagnostic.update(usableDetections=0,candidates=[])
    if len(track) == 0:
        reject(diagnostic,"The tracker retained no ball detections")
        return {"status":"no_track"}
    inside = (track[:,1] > 8) & (track[:,1] < 1263)
    track = track[inside]
    frames = track[:,0].astype(int)
    if diagnostic is not None:
        diagnostic["usableDetections"]=len(track)
    if len(track) < 16:
        reject(diagnostic,"Fewer than 16 detections after removing image-edge observations")
        return {"status":"image_track_only"}
    pixels = track[:,1:3]
    # Readout midpoint is used for every row. Direction-specific timing is
    # intentionally absent from this first dataset-level analysis.
    mid_exposure = np.nan_to_num(parameters[frames,:2]).sum(axis=1) * .5e-9
    time = seconds[frames]+mid_exposure
    state = bridge.request({"type":"robotLaunchStates","shots":[shot["params"]]})["states"][0]
    omega = np.array([state["omega"][axis] for axis in "xyz"])
    radius = config["physics"]["ballDiameterM"]/2
    candidates = contact_candidates(time,pixels,camera,radius)
    # Prefer the first supported table contact before subsequent external hits.
    ordered = sorted(candidates,key=lambda row: row[1])
    if audio and len(ordered) > 1:
        # Sound can distinguish nearby visual hypotheses. Later impacts remain
        # separate hypotheses in case they came from another surface.
        first = time[ordered[0][1]]
        nearby = [row for row in ordered if time[row[1]]-first <= .050]
        cues = [cue for cue in audio.result["audio_candidates"] if cue.get("cnn_impact_score",0.) >= .5]
        ordered[:len(nearby)] = sorted(nearby,key=lambda row: -max((
            audio_support(audio,cue,time[row[1]],row[2],camera.center)[0] for cue in cues
        ), default=0.))
    for score,j,point in ordered:
        candidate=None if diagnostic is None else dict(frame=int(frames[j]),imagePx=pixels[j].tolist())
        if diagnostic is not None:
            diagnostic["candidates"].append(candidate)
        fit = fit_bounce(bridge,camera,config,time,pixels,frames,score,j,point,omega,candidate)
        if fit is not None:
            return with_net_crossing(fit, radius)
    seeded_short = None
    for seed in impact_seeds:
        anchor = seed["bounceSeconds"]
        point = np.asarray(seed["bouncePositionM"])
        index = int(np.argmin(abs(time - anchor)))
        fit = fit_bounce(bridge, camera, config, time, pixels, frames, 0., index, point, omega,
                         seed_time=anchor, seed_velocities=(seed["preBounceVelocityMps"],
                                                           seed["postBounceVelocityMps"]))
        if fit is not None:
            fit["ransacImpactSeedSeconds"] = anchor
            return with_net_crossing(fit, radius)
        if seeded_short is None:
            seeded_short = fit_short_rebound(bridge, camera, config, time, pixels, frames, index,
                                             point, omega, seed_time=anchor)
            if seeded_short is not None:
                seeded_short["ransacImpactSeedSeconds"] = anchor
    audio_fit = fit_audio_contact(bridge, camera, config, time, pixels, frames, omega, audio,
                                  candidates) if audio else None
    if audio_fit and audio_fit["status"] == "table_bounce":
        return with_net_crossing(audio_fit, radius)
    short=contact_candidates(time,pixels,camera,radius,min_rebound=3)
    for _,ix,point in sorted(short,key=lambda row:row[1]):
        result=fit_short_rebound(bridge,camera,config,time,pixels,frames,ix,point,omega)
        if result is not None:
            return result
    if audio_fit:
        return audio_fit
    if seeded_short is not None:
        return with_net_crossing(seeded_short, radius)
    fallback=None if diagnostic is None else {}
    result = fit_unanchored(bridge,camera,config,time,pixels,frames,np.min(track[:,3:5],axis=1),omega,fallback)
    if diagnostic is not None:
        diagnostic["fallback"]=fallback.get("reason","Silhouette-based flight accepted")
    return result or {"status":"image_track_only"}


def run(task):
    path,output,reference_path,controls,retry,reuse_cameras,use_audio,camera_only = task
    cv2.setNumThreads(1)
    cv2.setRNGSeed(42)
    recording = load_recording(path)
    observation = json.loads((output/"observations.json").read_text())
    saved={}
    if retry or reuse_cameras:
        geometry=json.loads((output/"camera.json").read_text())
    if retry:
        previous=json.loads((output/"trajectories.json").read_text())["shots"]
        saved={row["number"]:row for row in previous if row["status"]=="table_bounce"}
    if not (retry or reuse_cameras):
        reference = cv2.imread(str(reference_path)) if reference_path is not None else None
        image = cv2.imread(str(output/"reference.png"))
        geometry = calibrate(recording,image,np.asarray(controls),reference,output)
        write_json(output/"camera.json",geometry)
    if camera_only:
        return path.name, {"camera": "calibrated"}
    camera = Camera(geometry)
    config = {key: recording.manifest["calibration"][key] for key in ("physics","gravity")}
    parameters = recording.frame_parameters()
    seconds = recording.seconds
    audio = None
    audio_report = None
    if use_audio:
        try:
            audio = RecordingAudio.from_native(recording)
            audio_report = {"wavZeroCameraSeconds": audio.zero_s, "wavSecondsScale": audio.scale,
                            "clockSigmaMs": 1000 * audio.clock_sigma_s, "shots": []}
        except (OSError, ValueError, KeyError) as error:
            audio_report = {"unavailable": str(error)}
    bridge = ModelBridge(ROOT)
    try:
        shots = []
        for shot in observation["shots"]:
            number = shot["number"]
            fire = shot["robotEventSeconds"]
            proposals = audio.infer((fire-.27, fire+.97)) if audio else None
            initial = list(proposals.result["audio_candidates"]) if proposals else []
            fit = saved.get(number) or {"number": number, **fit_shot(
                bridge,camera,config,seconds,parameters,shot,audio=proposals)}
            shots.append(fit)
            if proposals:
                impact = fit.get("impact")
                errors = [1000 * (proposals.corrected_time(cue, np.r_[impact["positionM"][:2], 0.], camera.center)
                                  - impact["seconds"]) for cue in initial] if impact else []
                audio_report["shots"].append({"number": number, "initial": initial,
                    "candidates": proposals.result["audio_candidates"],
                    "response": proposals.score_range(),
                    "windowWavZeroCameraSeconds": proposals.zero_s,
                    "finalPoolSize": len(proposals.result["audio_candidates"]),
                    "nearestInitialToFittedImpactMs": min(errors, key=abs) if errors else None,
                    "accepted": fit.get("audioImpactProposal")})
    finally:
        bridge.close()
    for shot in shots:
        refinement = shot.pop("refinement", [])
        if refinement:
            folder = output / "refinement"
            folder.mkdir(exist_ok=True)
            write_json(folder / f"{shot['number']}.json",refinement)
        if "fitSamples" in shot:
            shot["fitSamples"] = [[row[0],*(round(x,7) for x in row[1:])] for row in shot["fitSamples"]]
    report = {"schema":"table-tennis-robot-studio/drill-trajectory/v1", "run":path.name,
              "refinementNoiseSchedule":[{"scalePx":s,"maxEvaluations":n} for s,n in REFINEMENT_SCHEDULE],
              "sampleFields":["frame","sensorSeconds","xM","yM","zM","xPx","yPx"],
              "coordinates":"Origin at the robot end centre on the playing surface. +x toward far end, +z up.",
              "physics":config,"shots":shots}
    target=output/"trajectories.json"
    pending=target.with_suffix(".tmp")
    write_json(pending,report)
    pending.replace(target)
    if audio_report is not None:
        write_json(output/"audio-impact-proposals.json", audio_report)
    return path.name,{key:sum(shot["status"]==key for shot in shots) for key in sorted({s["status"] for s in shots})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("controls",type=Path)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--run",action="append",help="Run timestamp token to process")
    parser.add_argument("--retry-unfitted",action="store_true",
                        help="Reuse saved cameras and retry shots without a full tabletop fit")
    parser.add_argument("--reuse-cameras", action="store_true", help="Refit all shots using saved camera.json files")
    parser.add_argument("--audio-impact", action="store_true", help="Use acoustic impact proposals for weak visual fits")
    parser.add_argument("--camera-only", action="store_true", help="Fit camera poses before local ball refinement")
    args = parser.parse_args()
    calibration = json.loads(args.controls.read_text())
    if calibration["lineOrder"] != LINE_NAMES:
        parser.error("Table control line order disagrees with model")
    runs = sorted(path for path in args.dataset.glob("drill-run-*") if path.is_dir())
    reference_path = None
    if not (args.reuse_cameras or args.retry_unfitted):
        reference_run = next((p for p in runs if p.name.split("-")[2]==calibration["reference"]),None)
        if reference_run is None:
            parser.error("The camera calibration reference recording is missing")
        reference_path = args.output / reference_run.name / "reference.png"
    tasks = []
    for path in runs:
        token = path.name.split("-")[2]
        if args.run and token not in args.run:
            continue
        if token in calibration["independentControls"]:
            reference,controls = None,calibration["independentControls"][token]
        else:
            reference = None if token==calibration["reference"] else reference_path
            controls = calibration["referencePixels"]
        tasks.append((path,args.output/path.name,reference,controls,args.retry_unfitted,args.reuse_cameras,
                      args.audio_impact,args.camera_only))
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for name,counts in pool.map(run,tasks):
            print(name,counts,flush=True)


if __name__=="__main__":
    main()
