#!/usr/bin/env python3
"""Create one inspectable trajectory-comparison image and manifest per robot shot."""

from __future__ import annotations

import argparse
import csv
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares, minimize

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import analyze_ball_capture as tracker  # noqa: E402
from fit_physics_ball_trajectory import (  # noqa: E402
    Fitter,
    ModelBridge,
    Projector,
    background_and_evidence,
    covariance_from_fit,
    load_observations,
)


PHYSICS = {
    "gravity":9.80665, "timeStep":.004, "maxFlightTime":4,
    "table":{"length":2.74, "width":1.525, "netHeight":.15},
    "physics":{
        "ballDiameterM":.04, "ballMassKg":.0027, "airTemperatureC":20,
        "airPressureKpa":101.325, "dryAirGasConstant":287.05,
        "sutherlandMu0":.00001716, "sutherlandT0":273.15, "sutherlandS":110.4,
        "dragScale":1, "magnusScale":1, "wind":{"x":0,"y":0,"z":0},
    },
}

WORKING_POSE = {
    "alongM":.715, "distanceM":.856, "heightAboveTableM":.338,
    "yawDeg":-30.67, "downDeg":19.437, "rollDeg":-4.801, "cameraSide":"right",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("timeline", type=Path)
    parser.add_argument("audio_json", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--work-width", type=int, default=1280)
    parser.add_argument("--pre-roll", type=float, default=.90)
    parser.add_argument("--duration", type=float, default=1.50)
    parser.add_argument("--exposure-seconds", type=float, default=.020002)
    parser.add_argument("--limit", type=int, default=0)
    return parser.parse_args()


def run_quiet(command: list[str]) -> None:
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def vector_magnitude(vector: dict | None) -> float | None:
    if not vector:
        return None
    return math.sqrt(sum(float(vector.get(axis, 0)) ** 2 for axis in "xyz"))


def serializable_sample(sample: dict | None) -> dict | None:
    if sample is None:
        return None
    return {
        "timeSeconds":sample.get("t"),
        "positionM":sample.get("position"),
        "velocityMps":sample.get("velocity"),
        "speedMps":vector_magnitude(sample.get("velocity")),
        "omegaRadPerSec":sample.get("omega"),
        "spinRps":None if vector_magnitude(sample.get("omega")) is None else vector_magnitude(sample.get("omega")) / (2 * math.pi),
        "bounceCount":sample.get("bounceCount"),
    }


def audio_candidates_for_clip(audio: dict, clip_start: float, duration: float) -> list[dict]:
    source_start = int(audio["startElapsedRealtimeNs"])
    result = []
    for item in audio.get("acousticImpactCandidates", []):
        absolute = item.get("timeElapsedRealtimeNs", item.get("timeMonotonicNs"))
        if absolute is None:
            continue
        source_time = (int(absolute) - source_start) / 1e9
        relative = source_time - clip_start
        if 0 <= relative <= duration:
            result.append({**item, "sourceVideoTimeSeconds":source_time, "clipTimeSeconds":relative})
    return result


def choose_bounce_audio(candidates: list[dict], target: float) -> dict | None:
    if not candidates:
        return None
    chosen = min(candidates, key=lambda item: abs(float(item["clipTimeSeconds"]) - target))
    return chosen if abs(float(chosen["clipTimeSeconds"]) - target) <= .14 else None


def write_track_csv(path: Path, track: list[tracker.Candidate], fps: float, scale_x: float, scale_y: float) -> None:
    tracker.write_csv(path, track, fps, scale_x, scale_y)


def camera_config(width: int, height: int) -> dict:
    # Camera2 intrinsic calibration [2906.2498, 2906.25, 2000, 1500] is for the
    # 4000x3000 active array. A centred 16:9 crop gives the verified 1395 px
    # focal length at 1080p and exactly twice that at 4K.
    fx = 1395.0 * width / 1920.0
    return {
        "width":width, "height":height, "fx":fx, "fy":fx,
        "cx":width / 2, "cy":height / 2,
        "pose":WORKING_POSE,
        "tableSymmetry180":True,
        "tableLengthM":2.74,
        "provenance":{
            "intrinsics":"Samsung A34 Camera2 intrinsic calibration scaled through centred 16:9 stream crop",
            "extrinsics":"2026-11-15 working table-line fit; 180-degree table symmetry selected from observed ball direction",
            "provisional":True,
        },
    }


def fit_camera_trajectory(
    clip: Path,
    trajectory_csv: Path,
    config: dict,
    work_width: int,
) -> tuple[np.ndarray, dict, dict]:
    capture = cv2.VideoCapture(str(clip))
    source_width = float(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    capture.release()
    scale = min(1.0, work_width / source_width)
    frames = []
    capture = cv2.VideoCapture(str(clip))
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        frames.append(cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA))
    capture.release()
    observations = load_observations(trajectory_csv, scale)
    _, evidence = background_and_evidence(frames, observations)
    projector = Projector(config["camera"], scale)
    projector.ball_diameter = .04
    bridge = ModelBridge(ROOT)
    fitter = Fitter(bridge, config, observations, evidence, projector)
    initial = np.array([
        config["capture"]["launchAudioTimeSec"], config["command"]["speedMps"],
        config["command"]["elevationDeg"], config["command"]["aimDeg"], config["command"]["spinRps"],
    ], dtype=float)
    try:
        starts = [initial]
        if len(observations) >= 6:
            starts.extend([
                initial + np.array([-.035, 0, 0, 0, 0]),
                initial + np.array([.035, 0, 0, 0, 0]),
            ])
        fits = [least_squares(
            fitter.observation_residuals, np.clip(start, fitter.bounds_low, fitter.bounds_high),
            bounds=(fitter.bounds_low, fitter.bounds_high), loss="soft_l1", f_scale=2,
            max_nfev=220, x_scale=np.array([.05, 1.5, 5, 5, 20]),
        ) for start in starts]
        observation_fit = min(fits, key=lambda item: item.cost)
        before_cost, before_detail, _ = fitter.direct_cost(observation_fit.x, True)
        direct = minimize(
            fitter.direct_cost, observation_fit.x, method="Powell",
            bounds=list(zip(fitter.bounds_low, fitter.bounds_high)),
            options={"maxiter":80, "xtol":2e-4, "ftol":2e-4},
        )
        candidate_cost, candidate_detail, _ = fitter.direct_cost(np.asarray(direct.x), True)
        accepted = candidate_cost < before_cost
        parameters = np.asarray(direct.x if accepted else observation_fit.x)
        covariance = covariance_from_fit(observation_fit)
        report = {
            "parameterOrder":["launchTimeSec","speedMps","elevationDeg","aimDeg","spinRps"],
            "parameters":dict(zip(["launchTimeSec","speedMps","elevationDeg","aimDeg","spinRps"], parameters.tolist())),
            "observationCost":float(observation_fit.cost),
            "observationEvaluations":int(sum(item.nfev for item in fits)),
            "directAccepted":bool(accepted),
            "directBefore":before_detail,
            "directAfter":candidate_detail if accepted else before_detail,
            "covariance":covariance,
            "locallyConstrained":bool(
                covariance["standardDeviation"][1] < 1.0
                and covariance["standardDeviation"][4] < 10.0
                and (candidate_detail if accepted else before_detail)["centreRmsSigma"] < 3.5
            ),
        }
        return parameters, report, {"requests":fitter.requests}
    finally:
        bridge.close()


def simulate(bridge: ModelBridge, config: dict, shot: dict, launch: float, times: list[float]) -> dict:
    return bridge.request({
        "type":"simulateRobotShot", "calibration":config["calibration"],
        "robotPose":config["robotPose"], "launchTimeSec":launch,
        "shot":shot, "times":times, "maxBounces":3,
    })


def projected_path(projector: Projector, samples: list[dict | None], shape: tuple[int, int]) -> list[list[tuple[int, int]]]:
    height, width = shape
    segments: list[list[tuple[int, int]]] = []
    current: list[tuple[int, int]] = []
    for sample in samples:
        projected = projector.project(sample["position"]) if sample else None
        if projected and -100 <= projected[0] <= width + 100 and -100 <= projected[1] <= height + 100:
            current.append((round(projected[0]), round(projected[1])))
        else:
            if len(current) >= 2:
                segments.append(current)
            current = []
    if len(current) >= 2:
        segments.append(current)
    return segments


def draw_panel(image: np.ndarray, lines: list[tuple[str, tuple[int, int, int]]]) -> None:
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = max(.64, image.shape[1] / 3840 * .82)
    thickness = max(1, round(image.shape[1] / 1900))
    line_height = round(36 * image.shape[1] / 1920)
    panel_width = min(image.shape[1] - 32, round(1190 * image.shape[1] / 1920))
    panel_height = 24 + line_height * len(lines)
    overlay = image.copy()
    cv2.rectangle(overlay, (16, 16), (16 + panel_width, 16 + panel_height), (0, 0, 0), -1)
    cv2.addWeighted(overlay, .68, image, .32, 0, image)
    for index, (text, color) in enumerate(lines):
        cv2.putText(image, text, (34, 16 + line_height * (index + 1)), font, scale, color, thickness, cv2.LINE_AA)


def state_text(prefix: str, state: dict | None) -> str:
    if not state:
        return f"{prefix}: outside simulated interval"
    velocity = state["velocityMps"]
    omega = state["omegaRadPerSec"]
    return (
        f"{prefix}: |v| {state['speedMps']:.2f} m/s  v=({velocity['x']:+.2f},{velocity['y']:+.2f},{velocity['z']:+.2f})  "
        f"spin {state['spinRps']:.1f} rps  omega=({omega['x']:+.0f},{omega['y']:+.0f},{omega['z']:+.0f}) rad/s"
    )


def render_overlay(
    image: np.ndarray,
    detection: tracker.Candidate,
    scale_x: float,
    scale_y: float,
    projector: Projector,
    camera_simulation: dict,
    robot_simulation: dict,
    camera_state: dict | None,
    robot_state: dict | None,
    title: str,
    timestamp: float,
    constrained: bool,
) -> np.ndarray:
    result = image.copy()
    camera_color = (255, 210, 0)  # cyan in BGR
    robot_color = (255, 60, 220)  # magenta
    detection_color = (0, 230, 255)  # yellow
    for segment in projected_path(projector, camera_simulation["samples"], result.shape[:2]):
        cv2.polylines(result, [np.asarray(segment)], False, camera_color, 3, cv2.LINE_AA)
    for segment in projected_path(projector, robot_simulation["samples"], result.shape[:2]):
        cv2.polylines(result, [np.asarray(segment)], False, robot_color, 3, cv2.LINE_AA)

    detected = (round(detection.x * scale_x), round(detection.y * scale_y))
    half_w = max(8, round(detection.width * scale_x / 2))
    half_h = max(8, round(detection.height * scale_y / 2))
    cv2.rectangle(result, (detected[0]-half_w, detected[1]-half_h), (detected[0]+half_w, detected[1]+half_h), detection_color, 4)
    cv2.drawMarker(result, detected, (255,255,255), cv2.MARKER_CROSS, 24, 3)

    for state, color, label in ((camera_state, camera_color, "CAM+AUDIO"), (robot_state, robot_color, "ROBOT")):
        if not state:
            continue
        projected = projector.project(state["positionM"])
        if projected:
            center = (round(projected[0]), round(projected[1]))
            radius = max(7, round(projected[2] / 2))
            cv2.circle(result, center, radius, color, 3, cv2.LINE_AA)
            cv2.putText(result, label, (center[0]+radius+8, center[1]-radius-6), cv2.FONT_HERSHEY_SIMPLEX, .65, color, 2, cv2.LINE_AA)

    lines = [
        (f"{title}  |  image t={timestamp:.6f} s", (255,255,255)),
        ("CYAN camera+audio fitted trajectory/ball   MAGENTA robot-parameter trajectory/ball   YELLOW detected ball", (220,220,220)),
        (state_text("CAM+AUDIO", camera_state), camera_color),
        (state_text("ROBOT", robot_state), robot_color),
        (("fit locally constrained" if constrained else "WARNING: fit locally underconstrained; values are candidates"), (80,220,80) if constrained else (40,120,255)),
    ]
    draw_panel(result, lines)
    return result


def process_shot(
    row: dict,
    args: argparse.Namespace,
    audio: dict,
    full_width: int,
    full_height: int,
    fps: float,
) -> dict:
    index = int(row["sample_index"])
    condition = row["condition_id"]
    event_time = float(row["robot_ball_video_time_s"])
    clip_start = max(0.0, event_time - args.pre_roll)
    shot_dir = args.output_dir / f"shot-{index:03d}-{condition}"
    shot_dir.mkdir(parents=True, exist_ok=True)
    command = {
        "speedMps":float(row["speed_mps"]), "spinRps":float(row["spin_rps"]),
        "elevationDeg":float(row["elevation_deg"]), "aimDeg":float(row["aim_deg"]),
    }
    with tempfile.TemporaryDirectory(prefix=f"ttrs-shot-{index:03d}-") as temporary:
        clip = Path(temporary) / "clip.mp4"
        run_quiet([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{clip_start:.6f}",
            "-i", str(args.video), "-t", f"{args.duration:.6f}", "-an", "-c:v", "libx264",
            "-preset", "ultrafast", "-crf", "18", str(clip),
        ])
        full_frames, work_frames, clip_fps = tracker.load_video(clip, args.work_width)
        background = tracker.static_background(work_frames, clip_fps)
        candidates = tracker.extract_candidates(work_frames, background)
        track = tracker.choose_track(candidates, clip_fps, work_frames[0].shape[1])
        bounces = tracker.find_bounces(track, clip_fps)
        scale_x = full_frames[0].shape[1] / work_frames[0].shape[1]
        scale_y = full_frames[0].shape[0] / work_frames[0].shape[0]
        trajectory_csv = shot_dir / "detections.csv"
        write_track_csv(trajectory_csv, track, clip_fps, scale_x, scale_y)

        clip_audio = audio_candidates_for_clip(audio, clip_start, args.duration)
        launch_anchor = max(.02, track[0].frame / clip_fps - .09)
        visual_bounce = bounces[0]["timeSeconds"] if bounces else None
        expected_bounce = visual_bounce if visual_bounce is not None else launch_anchor + float(row["modeled_flight_time_s"])
        bounce_audio = choose_bounce_audio(clip_audio, expected_bounce)
        config = {
            "camera":camera_config(full_width, full_height), "calibration":PHYSICS,
            "robotPose":{"x":0,"y":0,"z":0,"yawDeg":0,"pitchDeg":0,"rollDeg":0,"placement":"table","provisional":True},
            "command":command,
            "capture":{
                "frameRate":clip_fps, "exposureTimeSec":args.exposure_seconds,
                "launchAudioTimeSec":launch_anchor,
                "bounceAudioTimeSec":bounce_audio["clipTimeSeconds"] if bounce_audio else None,
            },
        }
        parameters, fit_report, fit_diagnostics = fit_camera_trajectory(clip, trajectory_csv, config, args.work_width)

        # Prefer a strong interior detection so both the ball and a meaningful
        # section of each projected trajectory are visible in the comparison.
        interior = track[1:-1] or track
        detection = max(interior, key=lambda item: item.quality)
        timestamp = detection.frame / clip_fps
        path_start = min(float(parameters[0]), launch_anchor)
        path_times = np.arange(path_start, max(timestamp + .55, path_start + 1.05), .01).tolist()
        camera_shot = {
            "speedMps":float(parameters[1]), "elevationDeg":float(parameters[2]),
            "aimDeg":float(parameters[3]), "spinRps":float(parameters[4]),
        }
        bridge = ModelBridge(ROOT)
        try:
            camera_path = simulate(bridge, config, camera_shot, float(parameters[0]), path_times)
            robot_path = simulate(bridge, config, command, launch_anchor, path_times)
            camera_at = simulate(bridge, config, camera_shot, float(parameters[0]), [timestamp])["samples"][0]
            robot_at = simulate(bridge, config, command, launch_anchor, [timestamp])["samples"][0]
        finally:
            bridge.close()
        camera_state = serializable_sample(camera_at)
        robot_state = serializable_sample(robot_at)
        full_projector = Projector(config["camera"], 1.0)
        full_projector.ball_diameter = .04
        overlay = render_overlay(
            full_frames[detection.frame], detection, scale_x, scale_y, full_projector,
            camera_path, robot_path, camera_state, robot_state,
            f"shot {index:03d}  {condition}", timestamp + clip_start, fit_report["locallyConstrained"],
        )
        cv2.imwrite(str(shot_dir / "overlay.jpg"), overlay, [cv2.IMWRITE_JPEG_QUALITY, 94])
        manifest = {
            "schema":"table-tennis-robot-studio/shot-trajectory-overlay/v1",
            "shot":{"sampleIndex":index,"conditionId":condition,"repetition":int(row["repetition"]),"command":command},
            "source":{
                "video":str(args.video), "audioDiagnostics":str(args.audio_json), "timeline":str(args.timeline),
                "sourceImageTimeSeconds":timestamp + clip_start, "clipStartSeconds":clip_start,
                "frameInClip":detection.frame, "frameRate":clip_fps,
            },
            "detectedBall":{
                "centerPx":[detection.x * scale_x, detection.y * scale_y],
                "boxPx":[detection.width * scale_x, detection.height * scale_y],
                "difference":detection.difference, "brightness":detection.brightness,
            },
            "cameraAudioEstimate":{
                "fit":fit_report, "stateAtImage":camera_state,
                "bounceAudioCandidate":bounce_audio,
                "visualBounceTimeSeconds":visual_bounce,
                "observationCount":len(track), "diagnostics":fit_diagnostics,
            },
            "robotParameterEstimate":{
                "parameters":command, "stateAtImage":robot_state,
                "launchTimingAnchorSeconds":launch_anchor,
                "timingAnchorProvenance":"first coherent visual detection minus 90 ms; robot event is notification time, not physical release time",
            },
            "camera":config["camera"],
            "limitations":[
                "camera extrinsic is the provisional 2026-11-15 working line fit, not surveyed ground truth",
                "180-degree table symmetry was resolved from the observed ball direction",
                "robot pose is the approximate default and was not calibrated against the table",
                "30 fps and 20 ms exposure make spin weakly observable in some shots",
                "camera/audio estimates marked underconstrained are candidates, not reliable measurements",
            ],
        }
        (shot_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return {
            "sampleIndex":index, "conditionId":condition, "folder":shot_dir.name,
            "observationCount":len(track), "locallyConstrained":fit_report["locallyConstrained"],
            "cameraSpeedMps":fit_report["parameters"]["speedMps"],
            "cameraSpinRps":fit_report["parameters"]["spinRps"],
            "robotSpeedMps":command["speedMps"], "robotSpinRps":command["spinRps"],
            "imageTimeSeconds":timestamp + clip_start,
        }


def main() -> None:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(args.timeline.open(newline="", encoding="utf-8")))
    if args.limit > 0:
        rows = rows[:args.limit]
    audio = json.loads(args.audio_json.read_text(encoding="utf-8"))
    capture = cv2.VideoCapture(str(args.video))
    if not capture.isOpened():
        raise RuntimeError(f"Could not open {args.video}")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 30)
    capture.release()
    summaries = []
    failures = []
    for position, row in enumerate(rows, 1):
        try:
            result = process_shot(row, args, audio, width, height, fps)
            summaries.append(result)
            status = "constrained" if result["locallyConstrained"] else "candidate"
            print(f"[{position:02d}/{len(rows):02d}] shot {result['sampleIndex']:03d} {result['conditionId']}: {status}", flush=True)
        except Exception as error:
            failure = {"sampleIndex":row.get("sample_index"),"conditionId":row.get("condition_id"),"error":str(error)}
            failures.append(failure)
            print(f"[{position:02d}/{len(rows):02d}] shot {row.get('sample_index')} {row.get('condition_id')}: FAILED {error}", flush=True)
    document = {
        "schema":"table-tennis-robot-studio/shot-overlay-dataset/v1",
        "source":{"video":str(args.video),"timeline":str(args.timeline),"audio":str(args.audio_json)},
        "imageSize":{"width":width,"height":height}, "frameRate":fps,
        "shots":summaries, "failures":failures,
        "completed":len(summaries), "failed":len(failures),
    }
    (args.output_dir / "dataset-manifest.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    (args.output_dir / "README.md").write_text(
        "# Shot trajectory overlay dataset\n\n"
        "Each `shot-*` folder contains `overlay.jpg`, `manifest.json`, and `detections.csv`.\n\n"
        "- Cyan: camera/audio fitted physical trajectory and ball at the image timestamp.\n"
        "- Magenta: authored robot-parameter physical trajectory and ball at the image timestamp.\n"
        "- Yellow box and white cross: detected ball evidence.\n"
        "- The text panel reports instantaneous table-frame velocity and spin for both estimates.\n\n"
        "Fits marked `candidate` are locally underconstrained. The camera extrinsic and robot pose are provisional; "
        "read each manifest's `limitations` before using numeric values as ground truth.\n",
        encoding="utf-8",
    )
    if failures:
        raise SystemExit(f"Created {len(summaries)} shot folders; {len(failures)} shots failed. See dataset-manifest.json")
    print(json.dumps({"completed":len(summaries),"failed":0,"output":str(args.output_dir)}, indent=2))


if __name__ == "__main__":
    main()
