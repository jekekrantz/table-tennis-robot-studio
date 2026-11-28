"""Build a full-video review from native drill analysis outputs."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import shutil

import av
import cv2
import numpy as np

from tools.analyze_drill_dataset import load_recording
from tools.fit_drill_geometry import Camera, WORLD_LINES, visible_line_segments
from tools.fit_drill_trajectories import ROOT, fit_shot, write_json
from tools.fit_physics_ball_trajectory import ModelBridge
from tools.trajectory_impact_audio import NOMINAL_ONSET_SIGMA_S, SOUND_SPEED


def read(path):
    return json.loads(path.read_text())


def export_review_frames(recording, shots, output):
    """Export exact seekable stills for untracked shots and detailed RANSAC reviews."""
    pts = recording.pts
    token = recording.path.name.split("-")[2]
    for index, shot in enumerate(shots):
        if shot["status"] not in {"no_track", "misfire"} and "ransacReview" not in shot:
            continue
        event = min(shot["eventFrame"], len(pts) - 1)
        first = max(int(np.searchsorted(pts, pts[event]-270_000)),
                    min(event, shots[index-1]["eventFrame"]+1) if index else 0)
        last = min(int(np.searchsorted(pts, pts[event]+970_000))-1,
                   max(event, shots[index+1]["eventFrame"]-1) if index+1<len(shots) else len(pts)-1)
        relative = Path("shot-frames") / token / str(shot["number"])
        folder = output / relative
        folder.mkdir(parents=True, exist_ok=True)
        shot["frameImages"] = {"directory": relative.as_posix(), "first": first, "last": last}
        if all((folder / f"{i}.webp").is_file() for i in range(first, last+1)):
            continue
        next_frame = first
        with av.open(str(recording.file(".mp4"))) as video:
            stream = video.streams.video[0]
            stream.codec_context.thread_count = 1
            video.seek(int(np.floor((pts[first]/1e6)/stream.time_base)), stream=stream, backward=True)
            for frame in video.decode(stream):
                if frame.pts is None:
                    continue
                timestamp = round(frame.pts * frame.time_base * 1_000_000)
                if timestamp < pts[next_frame]-1:
                    continue
                if abs(timestamp - pts[next_frame]) > 1:
                    break
                target = folder / f"{next_frame}.webp"
                if not cv2.imwrite(str(target), frame.to_ndarray(format="bgr24"),
                                   [cv2.IMWRITE_WEBP_QUALITY, 101]):
                    raise OSError(f"Could not write {target}")
                next_frame += 1
                if next_frame > last:
                    break
        if next_frame <= last:
            raise ValueError(f"Could not decode shot {shot['number']} frame {next_frame} in {token}")


def line_rms(rows):
    return float(np.sqrt(np.mean(np.array(list(rows.values())[:-1])**2)))


def audio_cues(report, saved, fit, frame_times, camera_center):
    """Locate the source event along the saved flight, or keep its arrival time."""
    if not saved:
        return []
    zero = saved["windowWavZeroCameraSeconds"]
    scale = report["wavSecondsScale"]
    arrivals = [
        (zero + cue["microphone_time_ms"] * .001 * scale, cue)
        for cue in saved.get("candidates", saved.get("initial", []))
    ]
    accepted = saved.get("accepted")
    used = accepted.get("arrivalCameraSeconds") if accepted else None
    if used is not None and all(abs(arrival - used) > .0005 for arrival, _ in arrivals):
        arrivals.append((used, accepted))
    samples = np.array(fit.get("fitSamples", []) + fit.get("reboundExtensionSamples", []))
    if len(samples):
        samples = samples[np.argsort(samples[:, 1], kind="stable")]
        times = samples[:, 1]
        arrival_times = times + np.linalg.norm(samples[:, 2:5] - camera_center, axis=1) / SOUND_SPEED

    def frame_at(instant):
        i = int(np.searchsorted(frame_times, instant))
        return min((max(0, i-1), min(i, len(frame_times)-1)),
                   key=lambda index: abs(frame_times[index] - instant))

    cues = []
    for arrival, candidate in sorted(arrivals, key=lambda pair: pair[0]):
        estimate = arrival
        corrected = False
        if len(samples) >= 2:
            right = int(np.searchsorted(arrival_times, arrival))
            if 0 < right < len(times) and 0 < times[right]-times[right-1] <= .040:
                estimate = float(np.interp(arrival, arrival_times[right-1:right+1], times[right-1:right+1]))
                corrected = True
        sigma = math.hypot(
            candidate.get("nominal_onset_sigma_ms", NOMINAL_ONSET_SIGMA_S * 1000) * .001,
            report["clockSigmaMs"] * .001,
            .15 / SOUND_SPEED if corrected else 0,
        )
        cues.append({
            "frame": frame_at(estimate), "firstFrame": frame_at(estimate-sigma),
            "lastFrame": frame_at(estimate+sigma),
            "seconds": estimate, "arrivalSeconds": arrival, "sigmaMs": sigma * 1000,
            "score": candidate.get("cnn_impact_score"),
            "onFlight": corrected, "usedInFit": used is not None and abs(arrival - used) <= .0005,
        })
    return cues


def fit_residuals(shots):
    residuals = []
    for shot in shots:
        observations = {row[0]: row[1:3] for row in
                        shot.get("refinementObservations", shot.get("detections", []))}
        residuals.extend(float(np.linalg.norm(np.subtract((x,y), observations[frame])))
                         for frame,x,y in shot.get("fit", []) if frame in observations)
    return residuals


def kpi_summary(shots, frames):
    statuses = Counter(shot.get("status", "unknown") for shot in shots)
    fit_sse = fit_count = withheld_sse = withheld_count = 0
    fit_rms = []
    withheld_rms = []
    for shot in shots:
        quality = shot.get("fitQuality") or {}
        optimization = quality.get("optimization") or {}
        withheld = quality.get("withheldFrames") or {}
        if optimization.get("rmsPx") is not None and optimization.get("count"):
            count = int(optimization["count"])
            fit_count += count
            fit_sse += float(optimization["rmsPx"])**2 * count
            fit_rms.append(float(optimization["rmsPx"]))
        if withheld.get("rmsPx") is not None and withheld.get("count"):
            count = int(withheld["count"])
            withheld_count += count
            withheld_sse += float(withheld["rmsPx"])**2 * count
            withheld_rms.append(float(withheld["rmsPx"]))
    fitted = sum(count for status, count in statuses.items()
                 if status not in {"image_track_only", "no_track", "misfire", "unfitted", "failed"})
    residuals = fit_residuals(shots)
    bins = Counter(int(round(error * 100)) for error in residuals)
    return {
        "trackedDetections":len(residuals),
        "medianResidualPx":float(np.median(residuals)) if residuals else None,
        "residualHistogramCentipixels":dict(bins),
        "recordings": 1, "frames": int(frames), "events": len(shots),
        "fittedEvents": fitted, "misfires": statuses["misfire"],
        "bounceFits": sum(count for status, count in statuses.items()
                           if status in {"table_bounce", "table_bounce_short_rebound"}),
        "fitRmsPx": float(np.sqrt(fit_sse / fit_count)) if fit_count else None,
        "fitPoints": fit_count,
        "medianShotFitRmsPx": float(np.median(fit_rms)) if fit_rms else None,
        "withheldRmsPx": float(np.sqrt(withheld_sse / withheld_count)) if withheld_count else None,
        "withheldPoints": withheld_count,
        "medianShotWithheldRmsPx": float(np.median(withheld_rms)) if withheld_rms else None,
    }


def diagnose(recording, camera, trajectories, observations, bridge):
    parameters=recording.frame_parameters()
    seconds=recording.seconds
    result={}
    for observation,fit in zip(observations,trajectories["shots"],strict=True):
        if fit["status"] in {"table_bounce","table_bounce_short_rebound"}:
            continue
        diagnostic={}
        replay=fit_shot(bridge,camera,trajectories["physics"],seconds,parameters,observation,diagnostic)
        if replay["status"]!=fit["status"]:
            diagnostic["replayStatus"]=replay["status"]
        result[fit["number"]]=diagnostic
    return result


def build_run(source, output, robot, bridge, media_prefix=None, *, export_stills=True,
              skip_unfitted_diagnostics=False):
    recording = load_recording(source)
    run = source.name
    folder = output / run
    camera = read(folder / "camera.json")
    observations = read(folder / "observations.json")
    trajectories = read(folder / "trajectories.json")
    refinement_path = folder / "detection-refinement.json"
    refinement_report = read(refinement_path) if refinement_path.is_file() else {}
    proposal_path = folder / "candidate-proposals.json"
    proposal_report = read(proposal_path) if proposal_path.is_file() else None
    outcomes_path = source / "shot-outcomes.json"
    misfires = set(read(outcomes_path)["misfires"]) if outcomes_path.is_file() else set()
    rejected_path = folder / "rejected-detections.json"
    rejected = read(rejected_path) if rejected_path.is_file() else {}
    cam = Camera(camera)
    diagnostics=({} if skip_unfitted_diagnostics else
                 diagnose(recording,cam,trajectories,observations["shots"],bridge))
    audio_path = folder / "audio-impact-proposals.json"
    audio = read(audio_path) if audio_path.is_file() else {}
    audio_shots = {row["number"]: row for row in audio.get("shots", [])}
    if audio_shots:
        midpoint = recording.seconds + .5e-9 * np.nan_to_num(recording.frame_parameters()[:, :2]).sum(axis=1)
    shots = []
    for detection, fit in zip(observations["shots"],trajectories["shots"],strict=True):
        number = fit["number"]
        if number != detection["number"]:
            raise ValueError(f"Shot order disagrees in {run}")
        row = {key:detection[key] for key in ("number","robotEventSeconds","params")}
        row["eventFrame"] = int(np.searchsorted(recording.seconds,detection["robotEventSeconds"]))
        ransac_review = Path("ransac-review") / run.split("-")[2] / f"{number}.json"
        if (output / ransac_review).is_file():
            row["ransacReview"] = ransac_review.as_posix()
        row.update({key:fit[key] for key in ("status","impact","predictedImpact","fitQuality","netCrossing",
                                            "audioImpactProposal","reboundRecovery","boundaryGrowth",
                                            "ransacInitialization","refinementObservations","displayPath","detectionRefinement",
                                            "residualStableTailTrim","fitFailureReason") if key in fit})
        if number in misfires:
            row["status"] = "misfire"
            row.pop("fitQuality", None)
        elif number in audio_shots:
            saved_audio = audio_shots[number]
            if "ransacInitialization" in fit:
                saved_audio = {**saved_audio,"accepted":None}
            row["audioCues"] = audio_cues(audio, saved_audio, fit, midpoint, cam.center)
        row["detections"] = [values[:3] for values in detection["observations"]]
        refined = refinement_report.get(str(number), {})
        if refined:
            row["refinementEllipses"] = [
                [int(frame), round(value["x"], 2), round(value["y"], 2),
                 round(value["diameter"], 2), round(value["blur"], 2),
                 round(value["angle"], 5)]
                for frame, value in sorted(refined.items(), key=lambda item: int(item[0]))
            ]
        if proposal_report:
            proposal_shot = next((item for item in proposal_report["shots"]
                                  if item["number"] == number), None)
            if proposal_shot:
                row["candidateProposals"] = proposal_shot["frames"]
        row["rejectedDetections"] = rejected.get(str(number), {})
        if number in diagnostics and number not in misfires:
            row["diagnostic"]=diagnostics[number]
        row["fit"] = [[values[0],*(round(x,2) for x in values[-2:])] for values in fit.get("fitSamples",[])]
        row["world"] = [[values[0],*(round(x,4) for x in values[2:5])] for values in fit.get("fitSamples",[])]
        extension = fit.get("reboundExtensionSamples",[])
        row["reboundExtension"] = [[values[0],*(round(x,2) for x in values[-2:])] for values in extension]
        row["reboundExtensionWorld"] = [[values[0],*(round(x,4) for x in values[2:5])] for values in extension]
        if "reboundEndReason" in fit:
            row["reboundEndReason"] = fit["reboundEndReason"]
        if (run,number) in robot:
            estimate = robot[(run,number)]
            row["robot"] = {key:estimate[key] for key in (
                "releaseM","releaseSensorSeconds","releaseToFlightMm","launchDirectionErrorDegrees")}
        shots.append(row)
    if export_stills:
        export_review_frames(recording, shots, output)
    status = Counter(shot["status"] for shot in shots)
    image_medians = [shot["fitQuality"]["withheldFrames"]["medianPx"] for shot in shots
                     if shot.get("fitQuality", {}).get("withheldFrames", {}).get("medianPx") is not None]
    summary = {
        "run":run, "frames":observations["frames"], "seconds":round(float(recording.seconds[-1]),3),
        "events":len(shots), "status":dict(status),
        "tableLineRmsPx":line_rms(camera["fittedLineResidualPx"]),
        "savedPoseLineRmsPx":line_rms(camera["savedPoseLineResidualPx"]),
        "intrinsicsLabel":"Monitor · 720p/240 fps" if camera.get("intrinsicsSource", {}).get("mode") == "720p240"
                          else "Recording calibration",
        "modeScale":(camera.get("stillTransfer") or {}).get("scale"),
        "medianWithheldShotMedianPx":float(np.median(image_medians)) if image_medians else None,
        "medianExposureMs":observations["medianExposureMs"],
        "transferHeldInlierP95Px":(camera.get("stillTransfer") or {}).get("heldInlierP95Px"),
        "kpis":kpi_summary(shots, observations["frames"]),
        "refinementNoiseSchedule":trajectories.get("refinementNoiseSchedule"),
        "refinementSettings":trajectories.get("refinementSettings"),
    }
    geometry = np.concatenate((WORLD_LINES,[[[1.37,-.7625,0],[1.37,.7625,0]]]))
    geometry = visible_line_segments(cam,geometry,1280,720)
    data = {
        **summary,
        "name":recording.manifest["drill"]["name"],
        "recorded":recording.manifest["startedAt"],
        "mp4":os.path.relpath(recording.file(".mp4"), output) if media_prefix is None
              else f"{media_prefix}/{run}/{recording.file('.mp4').name}",
        "wav":os.path.relpath(recording.file(".wav"), output) if media_prefix is None
              else f"{media_prefix}/{run}/{recording.file('.wav').name}",
        "background":f"{run}/reference.png",
        "geometrySegments":geometry,
        "pts":recording.pts.tolist(),
        "shots":shots,
    }
    destination = output / f"run-{run.split('-')[2]}.js"
    destination.write_text("window.currentDrillRecording=" + json.dumps(data,separators=(",",":"),allow_nan=False)+";\n")
    return {**summary,"script":destination.name,"name":data["name"],"recorded":data["recorded"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--media-prefix",help="Relative URL for the recordings directory")
    parser.add_argument("--video-only", action="store_true", help="Use recorded video for review instead of exporting stills")
    parser.add_argument("--skip-unfitted-diagnostics", action="store_true",
                        help="Do not run the legacy robot-seeded fit for shots without an accepted image trajectory")
    args = parser.parse_args()
    shared_path = args.output/"robot-table.json"
    shared = read(shared_path) if shared_path.is_file() else None
    robot = {(row["run"],row["number"]):row for row in shared["predictions"]} if shared else {}
    bridge=ModelBridge(ROOT)
    try:
        runs = [build_run(path,args.output,robot,bridge,args.media_prefix,export_stills=not args.video_only,
                          skip_unfitted_diagnostics=args.skip_unfitted_diagnostics)
                for path in sorted(args.dataset.glob("drill-run-*")) if path.is_dir()]
    finally:
        bridge.close()
    status = Counter()
    for run in runs:
        status.update(run["status"])
    summary = {"runs":runs, "status":dict(status), "frames":sum(run["frames"] for run in runs),
               "events":sum(run["events"] for run in runs),
               "seconds":sum(run["seconds"] for run in runs)}
    run_kpis = [run["kpis"] for run in runs]
    fit_points = sum(item["fitPoints"] for item in run_kpis)
    withheld_points = sum(item["withheldPoints"] for item in run_kpis)
    fit_sse = sum((item["fitRmsPx"] or 0.)**2 * item["fitPoints"] for item in run_kpis)
    withheld_sse = sum((item["withheldRmsPx"] or 0.)**2 * item["withheldPoints"] for item in run_kpis)
    per_shot_fit = [item["medianShotFitRmsPx"] for item in run_kpis
                    if item["medianShotFitRmsPx"] is not None]
    per_shot_withheld = [item["medianShotWithheldRmsPx"] for item in run_kpis
                         if item["medianShotWithheldRmsPx"] is not None]
    residual_bins = Counter()
    for item in run_kpis:
        residual_bins.update(item["residualHistogramCentipixels"])
    pooled = np.repeat(list(residual_bins), list(residual_bins.values()))
    summary["kpis"] = {
        "trackedDetections":len(pooled),
        "medianResidualPx":float(np.median(pooled))/100 if len(pooled) else None,
        "residualHistogramCentipixels":dict(residual_bins),
        "recordings":len(runs), "frames":summary["frames"], "events":summary["events"],
        "fittedEvents":sum(item["fittedEvents"] for item in run_kpis),
        "misfires":status["misfire"],
        "bounceFits":sum(item["bounceFits"] for item in run_kpis),
        "fitRmsPx":float(np.sqrt(fit_sse/fit_points)) if fit_points else None,
        "fitPoints":fit_points,
        "medianShotFitRmsPx":float(np.median(per_shot_fit)) if per_shot_fit else None,
        "withheldRmsPx":float(np.sqrt(withheld_sse/withheld_points)) if withheld_points else None,
        "withheldPoints":withheld_points,
        "medianShotWithheldRmsPx":float(np.median(per_shot_withheld)) if per_shot_withheld else None,
    }
    if shared:
        summary.update(
            robotHeldOut={key:shared["robot"][key]["heldOut"] for key in ("nominal","fitted")},
            tableHeldOut={key:shared["tableContact"][key]["heldOut"] for key in ("nominal","fitted")})
    write_json(args.output/"summary.json",summary)
    (args.output/"review-data.js").write_text("window.drillReview=" + json.dumps(summary,separators=(",",":"))+";\n")
    shutil.copyfile(Path(__file__).with_name("drill_dataset_review.html"),args.output/"review.html")


if __name__ == "__main__":
    main()
