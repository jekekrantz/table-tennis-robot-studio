"""Diagnostic incoming-only fit to the saved impact time and tabletop."""
import argparse
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.drill_workspace import read_json, write_json
from tools.fit_drill_shared_lighting import geometric_votes
from tools.fit_drill_geometry import Camera, image_ray_contour
from tools.fit_drill_trajectories import ModelBridge, ROOT, fit_velocity, flight, load_recording
from tools.trajectory_refinement_trace import capture_iterations, projection_snapshot


def fit_incoming(recording, analysis, number):
    data = load_recording(recording)
    report = read_json(analysis/"trajectories.json")
    camera = Camera(read_json(analysis/"camera.json"))
    token = recording.name.split("-")[2]
    proposals = read_json(analysis.parent/"ransac-review"/token/f"{number}.json")
    groups = {d["frame"]:[d,*d.get("alternatives",[])] for d in proposals["detections"]}
    sigma,gate = (proposals["defaults"][k] for k in ("sigma","gate"))
    audio_bonus = proposals["defaults"]["audio"]
    lighting_bonus = proposals["lighting"]["maxBonusPerDetection"]

    def votes(hypothesis,row):
        f=row[0]
        image=geometric_votes(row,groups[f],sigma,gate)
        light=hypothesis.get("lightingVotes",{}).get(str(f),[])
        if light:
            image=image*(1+lighting_bonus*np.asarray(light[:len(image)])/2)
        return image

    def score(hypothesis):
        return sum(votes(hypothesis,row).max() for row in hypothesis["samples"]) + audio_bonus*hypothesis["audioSupport"]

    seed=max(proposals["variants"]["Shared lighting"],key=score)
    t=seed["impactSeconds"]
    radius=report["physics"]["physics"]["ballDiameterM"]/2
    frame_parameters = data.frame_parameters()
    timer = data.seconds+.5e-9*np.nan_to_num(frame_parameters[:,:2]).sum(axis=1)
    # Use phone detections and associations from RANSAC, including the
    # incoming detections outside the RANSAC support for this test.
    selected = {r[0]:int(votes(seed,r).argmax()) for r in seed["samples"]
                if votes(seed,r).max()>0}
    frames = np.array(list(groups))
    centers = np.array([[groups[f][selected.get(f,0)][k] for k in ("x","y")] for f in frames])
    before = timer[frames]+.5e-9*np.nan_to_num(frame_parameters[frames,0]) < t
    frames,pixels = frames[before],centers[before]
    if len(frames)<12:
        raise ValueError("Too few incoming observations")
    nearest=min(seed["samples"],key=lambda row:abs(timer[row[0]]-t))
    point=np.r_[nearest[3:5],radius]
    velocity=fit_velocity(camera,point,timer[frames]-t,pixels,report["physics"]["gravity"])
    base=np.r_[point[:2],velocity]
    spin=np.zeros(3)
    lower = np.array([.02,-.757,.10,-10.,-16.])
    upper = np.array([2.73,.757,22.,10.,-.05])
    contour=image_ray_contour(camera,1280,720)
    visible_frames=np.arange(frames[0],
                             np.searchsorted(timer,t,side="right"))
    bridge=ModelBridge(ROOT)
    try:
        def path(q, ids):
            return flight(bridge,report["physics"],t,np.r_[q[:2],radius],
                          q[2:5],q[5:] if len(q)>5 else spin,timer[ids])

        previous = camera.project(path(base,frames))
        stages=[]
        for free_spin in (False,True):
            start=np.r_[base,spin] if free_spin else base
            lo=np.r_[lower,spin-120] if free_spin else lower
            hi=np.r_[upper,spin+120] if free_spin else upper
            def error(q):
                residual=(camera.project(path(q,frames))-pixels).ravel()
                return residual
            start=np.clip(start,lo+1e-6,hi-1e-6)
            states=[start.copy()]
            solution=least_squares(error,start,bounds=(lo,hi),
                                   loss="soft_l1",f_scale=2.,x_scale="jac",max_nfev=300,
                                   **capture_iterations(states))
            if not solution.success:
                raise ValueError(solution.message)
            if not np.array_equal(states[-1],solution.x):
                states.append(solution.x.copy())
            label="Incoming only · fitted spin (phone only)" if free_spin else "Incoming only · zero spin (phone only)"

            def snapshot(q):
                world=path(q,frames)
                stage=projection_snapshot(label,frames,world,camera.project(world),pixels,frames,[])
                full=path(q,visible_frames)
                xyz=full@camera.r.T+camera.t
                uv=camera.project(full)
                stage["displayPath"]=[[int(f),*p.tolist()] for f,p,r in zip(visible_frames,uv,xyz,strict=True)
                                      if r[2]>.02 and 0<=p[0]<1280 and 0<=p[1]<720
                                      and cv2.pointPolygonTest(contour,tuple(r[:2]/r[2]),False)>=0]
                return stage

            stage=snapshot(solution.x)
            stage.update(kind="incoming-experiment",observationCount=len(frames),
                         steps=[snapshot(q) for q in states[:-1]])
            stage["incomingFit"]={"baselineRmsPx":float(np.sqrt(np.mean(np.sum((previous-pixels)**2,axis=1)))),
                                  "source":"phone image and audio RANSAC","ransacSample":seed["id"],"impactSeconds":t,"impactPositionM":[*solution.x[:2],radius],
                                  "spinRps":((solution.x[5:] if free_spin else spin)/(2*np.pi)).tolist()}
            stages.append(stage)
        return stages
    finally:
        bridge.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording",type=Path)
    parser.add_argument("analysis",type=Path)
    parser.add_argument("shot",type=int)
    args=parser.parse_args()
    stages=fit_incoming(args.recording,args.analysis,args.shot)
    trace=args.analysis/"refinement"/f"{args.shot}.json"
    write_json(trace,[s for s in read_json(trace) if s["kind"]!="incoming-experiment"]+stages)
    for s in stages:
        print(s["label"],s["observationCount"],s["rmsPx"],s["incomingFit"])


if __name__=="__main__":
    main()
