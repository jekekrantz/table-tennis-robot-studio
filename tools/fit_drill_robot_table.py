"""Fit shared robot command response and table contact on frozen drill trajectories."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import wave

import numpy as np
from scipy.optimize import least_squares
from scipy.signal import butter, find_peaks, sosfiltfilt

from tools.analyze_drill_dataset import load_recording
from tools.fit_drill_geometry import Camera
from tools.fit_drill_trajectories import ROOT, flight, write_json
from tools.fit_observed_impact_trajectories import xyz
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.fit_robot_to_fixed_trajectories import COMMANDS, DEFAULT, LABELS, vector
from tools.inspect_tracking_timing import audio_clock


def load_run(path, output):
    recording = load_recording(path)
    folder = output / path.name
    trajectories = json.loads((folder/"trajectories.json").read_text())
    camera = json.loads((folder/"camera.json").read_text())
    for expected, fitted in zip(recording.shots, trajectories["shots"], strict=True):
        if expected["number"] != fitted["number"]:
            raise ValueError(f"Shot order mismatch in {path.name}")
    return recording, camera, trajectories


def prepare(rows, bridge):
    states = []
    for shot in rows:
        impact = shot["fit"]["impact"]
        end = shot["fit"]["fitSamples"][0][1]
        beginning = max(shot["command"]["robotEventSeconds"]-.26, end-.37)
        grid = np.linspace(end, min(beginning,end-.031), 75)
        states.append(flight(bridge,shot["physics"],impact["seconds"],impact["positionM"],
                             impact["incomingMps"],shot["fit"]["spinPriorRadPerSec"],grid,states=True))
        shot["grid"] = grid
    p = np.array([[vector(row["position"]) for row in shot] for shot in states])
    v = np.array([[vector(row["velocity"]) for row in shot] for shot in states])
    return p,v


def summary(values):
    values = np.asarray(values)
    if not len(values):
        return None
    return {"count":len(values), "median":float(np.median(values)),
            "p90":float(np.quantile(values,.9))}


def robot_fit(bridge, rows, held):
    params = np.array([[shot["command"]["params"][key] for key in COMMANDS] for shot in rows])
    p,v = prepare(rows,bridge)
    timeline = np.array([shot["grid"] for shot in rows])
    events = np.array([shot["command"]["robotEventSeconds"] for shot in rows])
    segment = p[:,1:]-p[:,:-1]
    segment_length = np.sum(segment**2, axis=2)
    ids = np.arange(len(rows))
    default = DEFAULT[:9].copy()
    sigma = np.array([.045,.04,.038,5.,.14,.55,.15,2.7,.13])
    bound = np.array([.17,.19,.12,18.,.5,2.,.4,10.,.48])

    def evaluate(q):
        x,y,z,yaw,speed_gain,speed_bias,elevation_gain,elevation_bias,aim_gain = q
        corrected = params * [speed_gain,1.,elevation_gain,aim_gain] + [speed_bias,0,elevation_bias,0]
        current = bridge.request({
            "type":"robotLaunchStates","robotPose":{"x":x,"y":y,"z":z,"yawDeg":yaw},
            "shots":[dict(zip(COMMANDS,case.tolist())) for case in corrected],
        })["states"]
        release = np.array([vector(state["position"]) for state in current])
        command_v = np.array([vector(state["velocity"]) for state in current])
        offsets = release[:,None] - p[:,:-1]
        along = np.clip(np.sum(offsets * segment, axis=2) / np.maximum(segment_length,1e-12),0,1)
        nearest = p[:,:-1] + along[:,:,None]*segment
        diff = release[:,None] - nearest
        best = np.argmin(np.sum(diff**2,axis=2),axis=1)
        a = along[ids,best]
        observed_v = v[ids,best]*(1-a[:,None]) + v[ids,best+1]*a[:,None]
        release_time = timeline[ids,best]*(1-a) + timeline[ids,best+1]*a
        return diff[ids,best], command_v, observed_v, release_time, release, corrected

    def errors(q):
        diff,command_v,observed_v,*_ = evaluate(q)
        return np.r_[(diff[~held]/.028).ravel(), ((command_v-observed_v)[~held]/.45).ravel(),
                     (q-default)/sigma]

    pose = least_squares(errors,default,bounds=(default-bound,default+bound),
                         loss="soft_l1",f_scale=2,max_nfev=55,x_scale=sigma).x

    def describe(q):
        diff,w,vv,t,point,corrected = evaluate(q)
        speed = np.linalg.norm(w,axis=1)
        measured_speed = np.linalg.norm(vv,axis=1)
        direction = np.rad2deg(np.arccos(np.clip(np.sum(w*vv,axis=1)/(speed*measured_speed),-1,1)))
        metrics = {"releaseToFlightMm":1e3*np.linalg.norm(diff,axis=1),
                   "launchSpeedErrorMps":abs(speed-measured_speed),
                   "launchDirectionErrorDegrees":direction,
                   "releaseAfterRobotEventMs":1e3*(t-events)}
        report = {"parameters":dict(zip(LABELS[:9],q.tolist())),
                  "train":{k:summary(a[~held]) for k,a in metrics.items()},
                  "heldOut":{k:summary(a[held]) for k,a in metrics.items()}}
        each = [{"releaseM":point[i].tolist(),"releaseSensorSeconds":float(t[i]),
                 "observedVelocityMps":vv[i].tolist(),
                 "predictedVelocityMps":w[i].tolist(),
                 "modelCommand":dict(zip(COMMANDS,corrected[i].tolist())),
                 **{k:float(a[i]) for k,a in metrics.items()}} for i in ids]
        return report,each

    initial,_ = describe(default)
    fitted, predictions = describe(pose)
    return {"nominal":initial,"fitted":fitted},predictions


def bounce_fit(bridge, rows, held):
    v = np.array([shot["fit"]["impact"]["outgoingMps"] for shot in rows])
    impacts = [{"velocity":xyz(shot["fit"]["impact"]["incomingMps"]),
                "omega":xyz(shot["fit"]["spinPriorRadPerSec"])} for shot in rows]
    radius = rows[0]["physics"]["physics"]["ballDiameterM"]/2

    def predict(q):
        result = bridge.request({"type":"tableBounceStates","radiusM":radius,"impacts":impacts,
                                 "tableBounce":{"restitutionOffset":q[0],"friction":q[1]}})
        return np.array([vector(s["velocity"]) for s in result["states"]])

    def errors(q):
        return ((predict(q)-v)[~held]/[.5,.34,.22]).ravel()

    default = [0.,.25]
    solution = least_squares(errors,default,bounds=([-.25,.02],[.14,.65]),
                             loss="soft_l1",f_scale=1.5)

    def describe(q):
        diff = predict(q)-v
        values = {
            "outgoingVelocityErrorMps":np.linalg.norm(diff,axis=1),
            "normalVelocityErrorMps":abs(diff[:,2]),
            "tangentialVelocityErrorMps":np.linalg.norm(diff[:,:2],axis=1),
        }
        return {"coefficients":{"restitutionOffset":float(q[0]),"friction":float(q[1])},
                "train":{k:summary(a[~held]) for k,a in values.items()},
                "heldOut":{k:summary(a[held]) for k,a in values.items()}}

    return {"nominal":describe(default),"fitted":describe(solution.x),
            "coefficientsAtSearchBound":bool(np.any(solution.active_mask))}


def acoustic_evidence(recording, camera, fits):
    metadata = json.loads(recording.file("-audio.json").read_text())
    clock = audio_clock(metadata)
    if clock["timebase"] != "boottime":
        return {}
    with wave.open(str(recording.file(".wav")),"rb") as pcm:
        if pcm.getnchannels()!=1 or pcm.getsampwidth()!=2 or pcm.getnframes()!=metadata["sampleFrames"]:
            raise ValueError(f"PCM metadata mismatch for {recording.path.name}")
        rate = pcm.getframerate()
        signal = np.frombuffer(pcm.readframes(pcm.getnframes()),dtype="<i2").astype(np.float32)
    samples_per_ms = rate // 1000
    sos = butter(3,[1450,9000],fs=rate,btype="bandpass",output="sos")
    filtered = sosfiltfilt(sos,signal)
    env = np.sqrt(np.mean(filtered[:len(filtered)//samples_per_ms*samples_per_ms]
                          .reshape(-1,samples_per_ms)**2,axis=1))
    elapsed = (clock["sampleZeroHardwareTimeNs"]-recording.sensor_ns[0])*1e-9
    positions = (np.arange(len(env))+.5)*samples_per_ms/clock["hardwareRateHz"]+elapsed
    result = {}
    for fit in fits:
        impact = fit.get("impact")
        if impact is None:
            continue
        foot = np.r_[impact["positionM"][:2],0.]
        arrival = impact["seconds"]+np.linalg.norm(foot-camera.center)/343.
        neighborhood = np.flatnonzero(abs(positions-arrival) <= .045)
        ambient = env[(abs(positions-arrival) <= .14) & (abs(positions-arrival) > .055)]
        if len(neighborhood)<5 or not len(ambient):
            continue
        local = env[neighborhood]
        noise = max(float(np.median(ambient)),1.)
        peaks,_ = find_peaks(local,height=noise*4,distance=5)
        if not len(peaks):
            continue
        strongest = peaks[np.argmax(local[peaks])]
        index = neighborhood[strongest]
        result[fit["number"]] = {
            "offsetMs":float(1e3*(positions[index]-arrival)),
            "peakToLocalMedian":float(env[index]/noise),
            "candidates":len(peaks),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--hold-out",action="append",required=True,help="Run timestamp token to hold out")
    args = parser.parse_args()
    source = sorted(path for path in args.dataset.glob("drill-run-*") if path.is_dir())
    rows,report_runs,export = [],[],[]
    for path in source:
        recording,geometry,trajectories = load_run(path,args.output)
        camera = Camera(geometry)
        token = path.name.split("-")[2]
        held = token in args.hold_out
        audio = acoustic_evidence(recording,camera,trajectories["shots"])
        write_json(args.output/path.name/"audio-impact-check.json",audio)
        report_runs.append({
            "run":path.name, "heldOut":held,
            "audioOffsetMs":summary([x["offsetMs"] for x in audio.values() if x["candidates"]==1]),
            "audioCandidateShots":len(audio),
        })
        for command,fit in zip(recording.shots,trajectories["shots"],strict=True):
            export.append((token,command,fit,held,audio.get(command["number"])))
            if fit["status"]=="table_bounce":
                rows.append({"run":path.name,"heldOut":held,"command":command,
                             "fit":fit,"physics":trajectories["physics"]})
    bridge = ModelBridge(ROOT)
    try:
        held = np.array([row["heldOut"] for row in rows])
        if not np.any(held) or np.all(held):
            parser.error("Both training and held-out runs with table bounces are required")
        robot,predictions = robot_fit(bridge,rows,held)
        table = bounce_fit(bridge,rows,held)
    finally:
        bridge.close()
    write_json(args.output/"robot-table.json",{
        "robot":robot,"tableContact":table,"runs":report_runs,
        "trainingShots":int(np.sum(~held)), "heldOutShots":int(np.sum(held)),
        "assumptions":[
            "The robot is outside the image. Installation and command response are inferred by extrapolating accepted incoming flights.",
            "Shared table contact uses per-shot impact velocities from the image fits and commanded spin as a prior.",
            "Audio compares a local impulse search to predicted sound arrival. Coincident peaks are timing evidence, and absolute A/V alignment is unverified.",
        ],
        "predictions":[{"run":row["run"],"number":row["command"]["number"],"heldOut":row["heldOut"],**prediction}
                       for row,prediction in zip(rows,predictions,strict=True)],
    })
    with (args.output/"shots.csv").open("w",newline="") as stream:
        output = csv.writer(stream)
        output.writerow(["run","shot","split","status","robot_event_s",*COMMANDS,
                         "bounce_sensor_s","bounce_x_m","bounce_y_m","incoming_mps","outgoing_mps",
                         "withheld_frame_median_px","ball_bottom_above_nominal_net_m","acoustic_peak_offset_ms"])
        for token,command,fit,held,audio in export:
            impact = fit.get("impact")
            values = [None]*5 if impact is None else [
                impact["seconds"],*impact["positionM"][:2],np.linalg.norm(impact["incomingMps"]),
                np.linalg.norm(impact["outgoingMps"])]
            output.writerow([token,command["number"],"held out" if held else "fit",
                             fit["status"],command["robotEventSeconds"],
                             *(command["params"][key] for key in COMMANDS),*values,
                             fit.get("fitQuality",{}).get("withheldFrames",{}).get("medianPx"),
                             fit.get("netCrossing",{}).get("ballBottomAboveNominalNetM"),
                             audio["offsetMs"] if audio else None])
    print(json.dumps({"robot":robot,"table":table,"runs":report_runs},indent=2))


if __name__=="__main__":
    main()
