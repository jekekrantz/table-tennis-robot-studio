"""Adapt native drill recordings to the existing rigid-contact joint solver."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.fit_drill_geometry import Camera, WORLD_LINES
from tools.fit_drill_trajectories import ROOT, frame_holdout, write_json
from tools.export_audio_shot_dataset import sample, state_vectors
from tools.fit_joint_impact_trajectories import rms
from tools.fit_joint_robot_table import (
    COMMANDS, DEFAULT, GEOMETRY_NAMES, GEOMETRY_SIGMA, LABELS, SHARED_SCALE,
    CoupledShot, bounce_options, geometry_options, joint_sparsity, launch_whitening,
    launches, normal, solve_joint_stage, table_transform, visual_command_weight,
)
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.refine_incoming_ball_images import Flight, read
from tools.trajectory_refinement_trace import SUPPORTS_CALLBACK, capture_iterations, projection_snapshot

# Use a single translation of the table frame. Each video keeps its measured
# camera orientation, intrinsics and ray origin in that shared frame.
ORIGIN = np.array([.7,1.51,.355])
LOCAL = np.r_[0:3,4:13]
SCALE = np.r_[SHARED_SCALE,2*GEOMETRY_SIGMA]
FINAL_RUNS = {"1795553273904","1795553953929"}
IDENTITY = np.eye(3)


class DrillFlight(Flight):
    def __init__(self, camera, config, shot, bridge):
        self.basis = camera.r
        self.matrix = camera.k
        self.distortion = camera.distortion
        self.calibration = {"physics":dict(config["physics"],magnusBreakpointBlendRadPerSec=4.),
                            "gravity":config["gravity"]}
        self.diameter = config["physics"]["ballDiameterM"]
        self.ray_origin = camera.center-ORIGIN
        impact = shot["impact"]
        self.impact_time = impact["seconds"]
        self.impact_pixel = np.asarray(impact["imagePx"])
        self.ray = camera.rays(self.impact_pixel[None,:])[0]
        depth = (camera.r @ (np.asarray(impact["positionM"])-camera.center))[2]
        self.initial = np.r_[depth,impact["incomingMps"],np.asarray(shot["spinPriorRadPerSec"])/(2*np.pi)]
        self.bridge = bridge

    def project(self, world):
        return super().project(np.asarray(world)-self.ray_origin)


def load_cases(folders, bridge, chosen=None):
    cases, cameras = {}, []
    for folder in folders:
        geo = read(folder/"camera.json")
        camera = Camera(geo)
        tracks = read(folder/"trajectories.json")
        observations = read(folder/"observations.json")["shots"]
        cameras.append((camera,geo))
        for shot,obs in zip(tracks["shots"],observations,strict=True):
            if shot["status"]!="table_bounce":
                continue
            key = f"{folder.name.split('-')[2]}-{shot['number']:03d}"
            if chosen is not None and key not in chosen:
                continue
            detection = {row[0]:row[1:3] for row in obs["observations"]}
            detection.update({row[0]:row[1:3] for row in shot.get("refinementObservations",[])})
            groups = [[],[]]
            baseline = [[],[]]
            for frame,t,*_,u,v in shot["fitSamples"]:
                i = int(t>shot["impact"]["seconds"])
                groups[i].append(({"frame":frame,"seconds":t},np.asarray(detection[frame])))
                baseline[i].append([u,v])
            checks = [frame_holdout(np.array([row["frame"] for row,_ in group],dtype=int)) for group in groups]
            if any(len(group)<2 for group in groups) or (any(c.any() for c in checks) and any(c.sum()<2 for c in checks)):
                continue
            engine = DrillFlight(camera,tracks["physics"],shot,bridge)
            case = CoupledShot(engine,shot,*groups,[obs["params"][k] for k in COMMANDS],obs["robotEventSeconds"])
            case.enable_actuator_fit()
            case.rigid_contact = True
            case.near_impact_sigma_px = 3.
            case.quadratic_release_prior = True
            case.launch_position_sigma_m = .001
            case.check = checks
            case.frame_holdout = any(check.any() for check in checks)
            # Freeze the original ordinal holdout. All held frames are scored.
            case.indices = [[np.flatnonzero(mask)[::1 if i else -1]
                             for i,mask in enumerate(case.check if held else [~x for x in case.check])]
                            for held in (False,True)]
            case.baseline_rms = rms([np.asarray(a)[check]-pix[check]
                                     for a,check,pix in zip(baseline,case.check if case.frame_holdout else [~x for x in case.check],case.pixels)])
            cases[key] = case
    return cases,cameras


def state_at(case, local):
    state = case.state.copy()
    state[LOCAL] = local
    return state


def solve_local(case, shared, position, weight, initial, budget=26, trace=None):
    def objective(values):
        state = state_at(case,values)
        result = case.residual(state,shared,position if weight else None,
                               position_weight=weight,motion_weight=weight)
        return result if weight else np.r_[*(r.ravel() for r in result),state[:10]*.5]
    start = np.clip(initial[LOCAL],case.low[LOCAL],case.high[LOCAL])
    states = [start.copy()]
    result = least_squares(
        objective,start,
        bounds=(case.low[LOCAL],case.high[LOCAL]),loss="soft_l1",f_scale=2,
        max_nfev=budget,**(capture_iterations(states) if trace is not None else {}))
    if trace is not None and SUPPORTS_CALLBACK:
        trace.extend(state_at(case,x) for x in states)
    return state_at(case,result.x)


def model_launch(bridge, case, shared):
    return lambda state: launches(bridge,[case],shared,IDENTITY,ORIGIN,[state])[0]


def seed_case(bridge,case,shared):
    visual = solve_local(case,shared,None,0,case.state)
    launch = model_launch(bridge,case,shared)
    command = solve_local(case,shared,launch,1,visual)
    before,after = (float(np.mean(rms(case.residual(s,shared)))) for s in (command,visual))
    weight = visual_command_weight(before,after)
    state = command if weight==1 else solve_local(case,shared,launch,weight,visual)
    return state,weight


def marking_residual(cameras, shared):
    rotation,offset = table_transform(shared,IDENTITY,ORIGIN)
    world = WORLD_LINES @ rotation.T + offset + ORIGIN
    errors = []
    for camera,geo in cameras:
        points = camera.project(world[:7], distorted=False)
        homogeneous = np.concatenate((points,np.ones((len(points),2,1))),axis=2)
        lines = np.cross(homogeneous[:,0],homogeneous[:,1])
        lines /= np.linalg.norm(lines[:,:2],axis=1)[:,None]
        controls = camera.undistort(np.array(list(geo["controlPixels"].values())[:7]))
        errors.extend(((lines[:,None,:2]*controls).sum(axis=2)+lines[:,None,2]).ravel())
    return np.asarray(errors)/2


def run_start(task):
    folders, output, seed, chosen, perturbation, budgets, hold_out = task
    cv2.setNumThreads(1)
    bridge = ModelBridge(ROOT)
    try:
        cases,cameras = load_cases(folders,bridge,chosen)
        cameras = [(cam,geo) for folder,(cam,geo) in zip(folders,cameras)
                   if folder.name.split("-")[2] not in hold_out]
        keys,train = list(cases),list(cases.values())
        weights = []
        initial_states = []
        for case in train:
            case.state,weight = seed_case(bridge,case,seed)
            initial_states.append(case.state.copy())
            weights.append(weight)
            # Keep the full span of each arc with bounded evaluation cost.
            case.indices[0] = [ids[np.linspace(0,len(ids)-1,min(len(ids),cap),dtype=int)]
                               for ids,cap in zip(case.indices[0],(32,21))]
        active = np.r_[0:16,18:22]
        size,local_size = len(active),len(LOCAL)
        shared = seed.copy()
        shared[[15,20,21]] += perturbation*np.array([.005,.022,-.022])
        lower = seed.copy()
        upper = seed.copy()
        spans = np.r_[.13,.16,.10,12.,.30,1.1,.35,7.,.35,.60,13.,
                      .15,.22,.04,.04,.04,0.,0.,.10,.09,.055,.055]
        lower -= spans
        upper += spans
        lower[[12,18,19,20,21]] = np.maximum(lower[[12,18,19,20,21]],[.025,.12,.14,.015,.015])
        upper[12] = min(upper[12],.6)
        x = np.r_[((shared-seed)/SCALE)[active],np.concatenate([s[LOCAL] for s in initial_states])]
        low = np.r_[((lower-seed)/SCALE)[active],np.concatenate([c.low[LOCAL] for c in train])]
        high = np.r_[((upper-seed)/SCALE)[active],np.concatenate([c.high[LOCAL] for c in train])]
        x = np.clip(x,low+1e-9,high-1e-9)
        nominal = launches(bridge,train,seed,IDENTITY,ORIGIN,initial_states)
        axes,excess,covariances = launch_whitening(train,initial_states,seed,nominal)
        whitener = None

        def unpack(x):
            q = seed.copy()
            q[active] += SCALE[active]*x[:size]
            states = [state_at(case,local) for case,local in
                      zip(train,x[size:].reshape(len(train),local_size))]
            return q,states

        def objective(x, blocks=False):
            q,states = unpack(x)
            modeled = launches(bridge,train,q,IDENTITY,ORIGIN,states)
            terms = [case.residual(state,q,release,position_weight=w,motion_weight=w,
                                   command_whiteners=whitener)
                     for case,state,release,w in zip(train,states,modeled,weights)]
            shared_terms = np.r_[2*x[:size],marking_residual(cameras,q)]
            return (terms,shared_terms) if blocks else np.r_[np.concatenate(terms),shared_terms]

        terms,other = objective(x,True)
        sparsity = joint_sparsity([len(term) for term in terms],size,local_size,len(other))
        stages, trace = [], []
        for scale,budget,tol in zip((1.,.36,0.),budgets,(5e-4,5e-4,1e-6)):
            if budget == 0:
                continue
            whitener = ((axes*(1/(1+scale*excess))[:,None,:]) @ axes.transpose(0,2,1)) if scale else None
            steps = [x.copy()]
            fit,report = solve_joint_stage(objective,x,low,high,sparsity,budget,tol,**capture_iterations(steps))
            if SUPPORTS_CALLBACK:
                for i,step in enumerate(steps):
                    q,states = unpack(step)
                    trace.append({"label":f"Shared calibration · phase {len(stages)+1} · " +
                                         (f"iteration {i}" if i else "initial"),
                                  "shared":q.tolist(),"states":[state.tolist() for state in states]})
            x = fit.x
            stages.append({"covarianceExcessScale":scale,**report})
            print(f"start {perturbation:+d}: {stages[-1]}",flush=True)
        shared,states = unpack(x)
        result = {"start":perturbation,"shared":shared.tolist(),"stages":stages,"trace":trace,
                  "commandCovariance":[a.tolist() for a in covariances],
                  "trainingShots":keys,"trainingCommandWeights":dict(zip(keys,weights)),
                  "states":{key:state.tolist() for key,state in zip(keys,states)},
                  "trainingHeldFrameRms":{key:rms(case.residual(state,shared,held=case.frame_holdout))
                                           for key,case,state in zip(keys,train,states)}}
        write_json(output/f"start-{perturbation:+d}.json",result)
        return result
    finally:
        bridge.close()


def snapshot_trace(case, label, state, shared):
    case.physics(shared)
    parameters = case.impact_parameters(state,shared)
    world = np.concatenate([
        case.flight.request(parameters,times,rebound=bool(i),table_bounce=bounce_options(shared))
        for i,times in enumerate(case.times)
    ])
    frames = [np.asarray([row["frame"] for row,_ in group]) for group in case.measurements]
    training, withheld = (np.concatenate([f[ids] for f,ids in zip(frames,group)])
                          for group in case.indices)
    return projection_snapshot(label,np.concatenate(frames),world+ORIGIN,
                               case.flight.project(world)[:,:2],np.concatenate(case.pixels),
                               training,withheld)


def evaluate(task):
    folder, output, starts, best, hold_out = task
    cv2.setNumThreads(1)
    bridge = ModelBridge(ROOT)
    try:
        cases,_ = load_cases([folder],bridge)
        q = np.asarray(best["shared"])
        models = [np.asarray(start["shared"]) for start in starts]
        training_indices = {key:i for i,key in enumerate(best["trainingShots"])}
        trace_dir = output / "refinement" / folder.name
        trace_dir.mkdir(parents=True,exist_ok=True)
        rows = {}
        for key,case in cases.items():
            initial = case.state.copy()
            visual_trace, command_trace, robust_trace = [], [], []
            is_training = key in training_indices
            visual = solve_local(case,q,None,0,initial,trace=None if is_training else visual_trace)
            launch = model_launch(bridge,case,q)
            command = solve_local(case,q,launch,1,visual,trace=None if is_training else command_trace)
            errors = lambda state,held: rms(case.residual(state,q,held=held and case.frame_holdout))
            weight = visual_command_weight(np.mean(errors(command,False)),np.mean(errors(visual,False)))
            if key in best["states"]:
                fitted = np.asarray(best["states"][key])
                weight = best["trainingCommandWeights"][key]
            else:
                fitted = command if weight==1 else solve_local(case,q,launch,weight,visual,trace=robust_trace)
            if is_training:
                position = training_indices[key]
                steps = [(s["label"],np.asarray(s["states"][position]),np.asarray(s["shared"]))
                         for s in best.get("trace",[])]
            else:
                steps = [(f"{label} · " + (f"iteration {i}" if i else "initial"),state,q)
                         for label,states in (("Fixed calibration, image fit",visual_trace),
                                               ("Fixed calibration, robot-assisted fit",robust_trace or command_trace))
                         for i,state in enumerate(states)]
            if steps:
                snapshots = [snapshot for label,state,shared in steps
                             if (snapshot := snapshot_trace(case,label,state,shared)) is not None]
                for item in snapshots:
                    item["kind"] = "joint-iteration"
                write_json(trace_dir/f"{int(key.rsplit('-',1)[1])}.json",snapshots)
            case.state = fitted
            release = launch(fitted)[0]+ORIGIN
            gap = 1e3*case.launch_position_sigma_m*np.linalg.norm(
                case.residual(fitted,q,launch,command_only=True)[0])
            estimate = case.export_solution(q,{})
            samples = [point for point in estimate["path"]+estimate["rebound"]["path"] if point["frame"] is not None]
            impact = estimate["path"][-1]
            launch_state=state_vectors(sample(bridge,case.flight.calibration,impact,case.fitted_launch_time(fitted)))
            launch_state["positionM"]=(np.asarray(launch_state["positionM"])+ORIGIN).tolist()
            model_exits = np.array([launches(bridge,[case],model,IDENTITY,ORIGIN)[0][0]+ORIGIN for model in models])
            sample_paths = [[point["frame"],point["seconds"],
                             *(np.asarray(point["positionM"])+ORIGIN).tolist(),point["x"],point["y"]]
                            for point in samples]
            rows[key] = {"split":("shared fit" if key in best["states"] else
                                 "held-out run" if key.split("-")[0] in hold_out else "unused for shared fit"),
                         "frameHoldout":case.frame_holdout,"baselineRmsPx":case.baseline_rms,"imageOnlySharedBounceRmsPx":errors(visual,True),
                         "jointRmsPx":errors(fitted,True),"commandWeight":weight,"releaseToFlightMm":float(gap),
                         "releaseM":release.tolist(),"releaseSeconds":case.fitted_launch_time(fitted),
                         "launchState":launch_state,"actuator":estimate["robotActuatorState"],
                         "sharedModeledExitsAcrossStartsM":model_exits.tolist(),
                         "bounceSeconds":impact["seconds"],"bouncePositionM":(np.asarray(impact["positionM"])+ORIGIN).tolist(),
                         "bounceImagePx":[impact["x"],impact["y"]],"incomingMps":impact["velocityMps"],
                         "reboundMps":estimate["rebound"]["path"][0]["velocityMps"],
                         "reboundSpinRps":estimate["rebound"]["path"][0]["spinRps"],
                         "fittedSpinRps":impact["spinRps"],"fitSamples":sample_paths}
        write_json(output/(folder.name+".json"),rows)
        print(folder.name,len(rows),"evaluated",flush=True)
        return len(rows)
    finally:
        bridge.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--per-run",type=int,default=24)
    parser.add_argument("--budgets",type=int,nargs=3,default=(15,18,36))
    parser.add_argument("--starts",type=int,nargs="+",default=(-1,0,1))
    parser.add_argument("--workers",type=int,default=7)
    parser.add_argument("--reuse-starts",action="store_true")
    parser.add_argument("--robot-table-seed", type=Path, help="Reuse a robot/table fit to initialize the solver")
    parser.add_argument("--training-start", type=Path, help="Use the eligible training shots from a previous start")
    parser.add_argument("--hold-out",action="append",help="Recording timestamp excluded from shared fitting")
    args = parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    folders = sorted(p for p in args.baseline.glob("drill-run-*") if p.is_dir())
    tokens = {folder.name.split("-")[2] for folder in folders}
    hold_out = set(args.hold_out) if args.hold_out else FINAL_RUNS & tokens
    if not hold_out<=tokens or not tokens-hold_out:
        parser.error("Holdout tokens must name recordings and leave at least one training recording")
    bridge = ModelBridge(ROOT)
    try:
        cases,_ = load_cases(folders,bridge)
        shared = read(args.robot_table_seed or args.baseline/"robot-table.json")
        robot = shared["robot"]["fitted"]["parameters"]
        bounce = shared["tableContact"]["fitted"]["coefficients"]
        nominal = bridge.request({"type":"robotGeometry"})["geometry"]
        config = next(iter(cases.values())).flight.calibration["physics"]
        seed = np.r_[[robot[k] for k in LABELS[:9]],DEFAULT[9:],
                     bounce["restitutionOffset"],bounce["friction"],0.,0.,-ORIGIN[2],
                     config["dragScale"],config["magnusScale"],[nominal[k] for k in GEOMETRY_NAMES]]
    finally:
        bridge.close()
    rng = np.random.default_rng(1124)
    chosen = set()
    for folder in folders:
        token = folder.name.split("-")[2]
        if token not in hold_out:
            names = [key for key in cases if key.startswith(token+"-")]
            chosen.update(rng.choice(names,min(len(names),args.per_run),replace=False).tolist())
    if args.training_start:
        prior_training = set(read(args.training_start)["trainingShots"])
        chosen = {key for key in prior_training & cases.keys() if key.split("-")[0] not in hold_out}
        print(f"Reusing {len(chosen)}/{len(prior_training)} eligible training shots", flush=True)
        if not chosen:
            parser.error("No eligible shots from the previous training start")
    if args.reuse_starts:
        starts = [read(args.output/f"start-{s:+d}.json") for s in args.starts]
        if any(shot.split("-")[0] in hold_out for start in starts for shot in start["trainingShots"]):
            parser.error("A saved start uses shots from a requested holdout recording")
    else:
        with ProcessPoolExecutor(max_workers=min(args.workers,len(args.starts))) as pool:
            starts = list(pool.map(run_start,[(folders,args.output,seed,chosen,s,args.budgets,hold_out) for s in args.starts]))
    best = min(starts,key=lambda item:item["stages"][-1]["cost"])
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        counts = list(pool.map(evaluate,[(f,args.output,starts,best,hold_out) for f in folders]))
    write_json(args.output/"joint-calibration.json",{
        "originM":ORIGIN.tolist(),"selectedStart":best["start"],"evaluatedShots":sum(counts),
        "heldOutRecordingTokens":sorted(hold_out),
        "starts":[{"start":s["start"],"numberOfTrainingShots":len(s["trainingShots"]),"stages":s["stages"],
                   "tableNormal":normal(s["shared"]).tolist(),
                   "surfaceAtReferenceXYM":float(s["shared"][15]/normal(s["shared"])[2]+ORIGIN[2]),
                   "surfaceOffsetCommonM":s["shared"][15],"robot":dict(zip(LABELS,s["shared"][:11])),
                   "geometry":geometry_options(np.asarray(s["shared"])),"bounce":bounce_options(s["shared"])}
                   for s in starts],
    })


if __name__=="__main__":
    main()
