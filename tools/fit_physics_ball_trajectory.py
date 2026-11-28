#!/usr/bin/env python3
"""Fit the shared physical ball model directly to a tripod video.

The coarse trajectory CSV is used only to initialize and bound image patches.
Every fitted state comes from ball-trajectory-model.js through the persistent
Node bridge; no independent per-frame 3D positions are optimized.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import subprocess
import sys
import shutil
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares, minimize


@dataclass
class Observation:
    frame: int
    time: float
    x: float
    y: float
    diameter: float
    center_sigma: float
    diameter_sigma_log: float


def over_table(point, table, margin=0):
    return (point is not None and
            margin <= point['x'] <= table.get('length',2.74)-margin and
            abs(point['y']) <= table.get('width',1.525)/2-margin)


def first_table_interval(observations, samples, table, margin=0):
    """First contiguous tabletop interval only: a later net rebound cannot reenter."""
    if len(observations)!=len(samples):
        raise ValueError('Observation/model sample counts disagree')
    selected=[];entered=False;exited=False;excluded=[]
    for observation,sample in zip(observations,samples):
        inside=sample is not None and over_table(sample['position'],table,margin)
        if entered and not inside:exited=True
        if inside and not exited:
            entered=True;selected.append(observation)
        else:
            excluded.append({'frame':observation.frame,'timeSeconds':observation.time,
                             'reason':'after-first-table-exit' if exited else 'before-first-table-entry'})
    return selected,excluded


class ModelBridge:
    def __init__(self, root: Path):
        self.process = subprocess.Popen(
            ["node", str(root / "tools/trajectory_model_server.js")],
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

    def request(self, payload: dict) -> dict:
        assert self.process.stdin and self.process.stdout
        self.process.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            error = self.process.stderr.read() if self.process.stderr else ""
            raise RuntimeError(f"Trajectory model bridge stopped: {error}")
        result = json.loads(line)
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "Trajectory model request failed"))
        return result

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()


def load_observations(path: Path, scale: float) -> list[Observation]:
    observations = []
    with path.open() as handle:
        for row in csv.DictReader(handle):
            width = float(row["width_px"]) * scale
            height = float(row["height_px"]) * scale
            diameter = max(2.0, min(width, height))
            elongation = max(width, height) / max(1.0, diameter)
            observations.append(Observation(
                frame=int(row["frame"]),
                time=float(row["time_seconds"]),
                x=float(row["x_px"]) * scale,
                y=float(row["y_px"]) * scale,
                diameter=diameter,
                center_sigma=2.0 + min(10.0, max(width, height) * .08 + max(0.0, elongation - 1) * 1.5),
                diameter_sigma_log=.22 + min(.65, max(0.0, elongation - 1) * .18 + (3.0 / diameter)),
            ))
    return observations


def load_video(path: Path, width: int) -> tuple[list[np.ndarray], float, float]:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"Could not open {path}")
    source_width = capture.get(cv2.CAP_PROP_FRAME_WIDTH)
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 30)
    scale = min(1.0, width / source_width)
    frames = []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        frames.append(cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA))
    capture.release()
    return frames, fps, scale


def camera_basis(pose: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    side = 1 if pose.get("cameraSide") == "right" else -1
    heading = -side * math.pi / 2 + math.radians(float(pose["yawDeg"]))
    down = math.radians(float(pose["downDeg"]))
    roll = math.radians(float(pose["rollDeg"]))
    forward = np.array([math.cos(down) * math.cos(heading), math.cos(down) * math.sin(heading), -math.sin(down)])
    base_right = np.array([-math.sin(heading), math.cos(heading), 0.0])
    if pose.get('coordinateVersion',1)>=3:
        base_right=-base_right # Current app's physical right/down/forward frame.
    base_up = np.array([math.sin(down) * math.cos(heading), math.sin(down) * math.sin(heading), math.cos(down)])
    right = base_right * math.cos(roll) + base_up * math.sin(roll)
    up = -base_right * math.sin(roll) + base_up * math.cos(roll)
    position = np.array([
        2.74 / 2 + float(pose["alongM"]),
        side * (1.525 / 2 + float(pose["distanceM"])),
        float(pose["heightAboveTableM"]),
    ])
    return position, forward, right, up


class Projector:
    def __init__(self, camera: dict, scale: float):
        self.fx = float(camera["fx"]) * scale
        self.fy = float(camera["fy"]) * scale
        self.cx = float(camera["cx"]) * scale
        self.cy = float(camera["cy"]) * scale
        if camera['pose'].get('coordinateVersion',1)>=3:
            self.cx=(float(camera['cx'])+.5)*scale-.5
            self.cy=(float(camera['cy'])+.5)*scale-.5
        self.position, self.forward, self.right, self.up = camera_basis(camera["pose"])
        self.ball_diameter = .04
        self.distortion = np.asarray(camera.get('distortion', [0]*5), dtype=float)
        self.has_distortion = bool(np.any(abs(self.distortion)>1e-12))
        self.table_symmetry_180 = bool(camera.get("tableSymmetry180"))
        self.table_length = float(camera.get("tableLengthM", 2.74))

    def project(self, point: dict) -> tuple[float, float, float, float] | None:
        world = np.array([point["x"], point["y"], point["z"]], dtype=float)
        if self.table_symmetry_180:
            world[0] = self.table_length - world[0]
            world[1] = -world[1]
        delta = world - self.position
        depth = float(delta @ self.forward)
        if depth <= .02:
            return None
        x = self.cx + self.fx * float(delta @ self.right) / depth
        y = self.cy - self.fy * float(delta @ self.up) / depth
        diameter = self.fx * self.ball_diameter / depth
        if self.has_distortion:
            # OpenCV Brown distortion acts on normalized camera coordinates.
            # Retain the exact legacy path for existing zero-distortion fits.
            normalized=np.array([[[float(delta @ self.right)/depth,
                                   -float(delta @ self.up)/depth,1.]]])
            k=np.array([[self.fx,0,self.cx],[0,self.fy,self.cy],[0,0,1.]])
            pixel=cv2.projectPoints(normalized,np.zeros(3),np.zeros(3),k,self.distortion)[0].ravel()
            x,y=map(float,pixel)
        return x, y, diameter, depth

    def table_polylines(self, table: dict, samples: int = 80, *, image_size=None):
        """Sample markings so lens distortion also curves rendered table lines."""
        radius = math.inf
        if image_size is not None and self.has_distortion:
            width, height = image_size
            x = np.linspace(-.5, width-.5, 64)
            y = np.linspace(-.5, height-.5, 64)
            boundary = np.concatenate([
                np.column_stack((x, np.full_like(x, edge))) for edge in (y[0], y[-1])
            ] + [
                np.column_stack((np.full_like(y, edge), y)) for edge in (x[0], x[-1])
            ])
            intrinsic = np.array([[self.fx, 0, self.cx], [0, self.fy, self.cy], [0, 0, 1.]])
            rays = cv2.undistortPoints(boundary, intrinsic, self.distortion)
            # Reject rays beyond the sensor's outermost ray before distortion
            # can fold them back into the image. Keep gaps in the polyline.
            radius = float(np.linalg.norm(rays, axis=-1).max()) + .005
            samples = max(samples, 512)

        def visible_projection(point):
            if math.isfinite(radius):
                world = np.array([point[k] for k in 'xyz'])
                if self.table_symmetry_180:
                    world[:2] = [self.table_length-world[0], -world[1]]
                delta = world - self.position
                depth = delta @ self.forward
                if depth <= .02 or math.hypot(delta @ self.right, delta @ self.up) > radius * depth:
                    return None
            return self.project(point)

        length=table.get('length',2.74);width=table.get('width',1.525)
        markings=[]
        for y in [-width/2,-width/2+.02,width/2-.02,width/2,-.0015,.0015]:
            markings.append(('table',[{'x':x,'y':y,'z':0} for x in np.linspace(0,length,samples)]))
        for x in [0,.02,length/2,length-.02,length]:
            markings.append(('table',[{'x':x,'y':y,'z':0} for y in np.linspace(-width/2,width/2,samples)]))
        height=table.get('netHeight',.15)
        for z in [height-.015,height]:
            markings.append(('net',[{'x':length/2,'y':y,'z':z} for y in np.linspace(-width/2,width/2,samples)]))
        return [(kind,[visible_projection(p) for p in points]) for kind,points in markings]


def background_and_evidence(frames: list[np.ndarray], observations: list[Observation], background_model=None) -> tuple[np.ndarray, dict[int, np.ndarray]]:
    first = min(item.frame for item in observations)
    last = max(item.frame for item in observations)
    stable_indices = list(range(0, max(1, first - 5), 2)) + list(range(min(len(frames), last + 6), len(frames), 2))
    if len(stable_indices) < 6:
        stable_indices = [index for index in range(len(frames)) if index < first or index > last]
    if background_model is None:
        # Bound temporary memory while retaining samples on both sides of flight.
        stable_indices = [stable_indices[i] for i in np.linspace(0, len(stable_indices)-1, min(96,len(stable_indices)), dtype=int)]
        background = np.median(np.stack([frames[index] for index in stable_indices]), axis=0).astype(np.uint8)
    else:
        expected, _, _ = background_model.predict(observations[0].time)
        if expected.shape != frames[0].shape[:2]:
            raise ValueError('Background model resolution must match fitter work resolution')
        background = cv2.cvtColor(np.clip(expected,0,255).astype(np.uint8),cv2.COLOR_GRAY2BGR)
    background_gray = cv2.cvtColor(background, cv2.COLOR_BGR2GRAY).astype(np.float32)
    evidence = {}
    for observation in observations:
        gray = cv2.cvtColor(frames[observation.frame], cv2.COLOR_BGR2GRAY).astype(np.float32)
        valid = np.ones(gray.shape,bool)
        if background_model is not None:
            background_gray, _, valid = background_model.predict(observation.time)
        delta = np.abs(gray - background_gray)
        brighter = np.maximum(0, gray - background_gray)
        raw = np.clip((delta - 4) / 32, 0, 1) * (.35 + .65 * np.clip((gray - 35) / 150, 0, 1))
        raw = np.maximum(raw, .65 * np.clip((brighter - 3) / 45, 0, 1))
        evidence[observation.frame] = cv2.GaussianBlur(np.where(valid,raw,0).astype(np.float32), (0, 0), 1.1)
    return background, evidence


def bilinear(image: np.ndarray, x: float, y: float) -> float:
    height, width = image.shape
    if x < 0 or y < 0 or x >= width - 1 or y >= height - 1:
        return 0.0
    x0, y0 = int(math.floor(x)), int(math.floor(y))
    dx, dy = x - x0, y - y0
    return float(
        image[y0, x0] * (1 - dx) * (1 - dy)
        + image[y0, x0 + 1] * dx * (1 - dy)
        + image[y0 + 1, x0] * (1 - dx) * dy
        + image[y0 + 1, x0 + 1] * dx * dy
    )


def capsule_evidence(image: np.ndarray, start: tuple[float, float], end: tuple[float, float], radius: float) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    nx, ny = (-dy / length, dx / length) if length > 1e-6 else (0.0, 1.0)
    values = []
    steps = max(3, min(11, round(length / max(1.0, radius)) + 3))
    for along in np.linspace(0, 1, steps):
        cx = start[0] + along * dx
        cy = start[1] + along * dy
        for offset in (-.72, -.36, 0, .36, .72):
            values.append(bilinear(image, cx + nx * radius * offset, cy + ny * radius * offset))
    return float(np.mean(values)) if values else 0.0


def huber_square(value: float, transition: float = 1.0) -> float:
    absolute = abs(value)
    return value * value if absolute <= transition else 2 * transition * absolute - transition * transition


class Fitter:
    def __init__(self, bridge: ModelBridge, config: dict, observations: list[Observation], evidence: dict[int, np.ndarray], projector: Projector):
        self.bridge = bridge
        self.config = config
        self.observations = observations
        self.evidence = evidence
        self.projector = projector
        self.exposure = float(config["capture"]["exposureTimeSec"])
        self.audio_bounce_time = config["capture"].get("bounceAudioTimeSec")
        self.audio_bounce_sigma = max(.001,float(config['capture'].get('bounceAudioSigmaSec',.035)))
        self.command = config["command"]
        launch = float(config["capture"]["launchAudioTimeSec"])
        self.bounds_low = np.array([launch - .30, 2.0, -15.0, -25.0, -60.0])
        self.bounds_high = np.array([launch + .25, 12.0, 32.0, 25.0, 60.0])
        self.requests = 0

    def simulate(self, parameters: np.ndarray, exposure_samples: bool = False) -> dict:
        times = []
        for observation in self.observations:
            times.append(observation.time)
            if exposure_samples:
                times.extend([observation.time - self.exposure / 2, observation.time + self.exposure / 2])
        payload = {
            "type":"simulateRobotShot",
            "calibration":self.config["calibration"],
            "robotPose":self.config["robotPose"],
            "launchTimeSec":float(parameters[0]),
            "shot":{
                "speedMps":float(parameters[1]),
                "elevationDeg":float(parameters[2]),
                "aimDeg":float(parameters[3]),
                "spinRps":float(parameters[4]),
            },
            "times":times,
            "maxBounces":3,
        }
        self.requests += 1
        return self.bridge.request(payload)

    def observation_residuals(self, parameters: np.ndarray, include_priors: bool = True) -> np.ndarray:
        result = self.simulate(parameters)
        residuals = []
        for observation, sample in zip(self.observations, result["samples"]):
            if sample is None:
                residuals.extend([20, 20, 4])
                continue
            projected = self.projector.project(sample["position"])
            if projected is None:
                residuals.extend([20, 20, 4])
                continue
            x, y, diameter, _ = projected
            residuals.extend([
                (x - observation.x) / observation.center_sigma,
                (y - observation.y) / observation.center_sigma,
                (math.log(max(1.0, diameter)) - math.log(observation.diameter)) / observation.diameter_sigma_log,
            ])
        if self.audio_bounce_time is not None:
            bounces = result.get("bounces", [])
            residuals.append((float(bounces[0]["t"]) - float(self.audio_bounce_time)) / self.audio_bounce_sigma if bounces else 10.0)
        if include_priors:
            residuals.extend([
                (parameters[0] - float(self.config["capture"]["launchAudioTimeSec"])) / .10,
                (parameters[1] - float(self.command["speedMps"])) / 2.0,
                (parameters[2] - float(self.command["elevationDeg"])) / 8.0,
                (parameters[3] - float(self.command["aimDeg"])) / 8.0,
                (parameters[4] - float(self.command["spinRps"])) / 35.0,
            ])
        return np.asarray(residuals, dtype=np.float64)

    def direct_cost(self, parameters: np.ndarray, return_detail: bool = False):
        result = self.simulate(parameters, exposure_samples=True)
        samples = result["samples"]
        if self.config.get('enforceTableFootprint') and any(
                s is None or not over_table(s['position'],self.config['calibration']['table']) for s in samples):
            detail={'cost':1e6,'meanDirectEvidence':0,'medianDirectEvidence':0,
                    'centreRmsSigma':1e3,'bounceTimingErrorMs':0,'reason':'outside-table-footprint'}
            return (1e6,detail,result) if return_detail else 1e6
        evidence_scores = []
        center_errors = []
        diameter_errors = []
        for index, observation in enumerate(self.observations):
            middle, before, after = samples[index * 3 : index * 3 + 3]
            if middle is None or before is None or after is None:
                evidence_scores.append(0.0)
                center_errors.append(50.0)
                diameter_errors.append(2.0)
                continue
            projected = self.projector.project(middle["position"])
            projected_before = self.projector.project(before["position"])
            projected_after = self.projector.project(after["position"])
            if projected is None or projected_before is None or projected_after is None:
                evidence_scores.append(0.0)
                center_errors.append(50.0)
                diameter_errors.append(2.0)
                continue
            x, y, diameter, _ = projected
            score = capsule_evidence(
                self.evidence[observation.frame],
                (projected_before[0], projected_before[1]),
                (projected_after[0], projected_after[1]),
                max(1.5, diameter / 2),
            )
            evidence_scores.append(score)
            center_errors.append(math.hypot(x - observation.x, y - observation.y) / observation.center_sigma)
            diameter_errors.append((math.log(max(1, diameter)) - math.log(observation.diameter)) / observation.diameter_sigma_log)
        bounces = result.get("bounces", [])
        bounce_error = (0.0 if self.audio_bounce_time is None else
                        (float(bounces[0]['t'])-float(self.audio_bounce_time))/self.audio_bounce_sigma if bounces else 10.0)
        priors = [
            (parameters[0] - float(self.config["capture"]["launchAudioTimeSec"])) / .10,
            (parameters[1] - float(self.command["speedMps"])) / 2.0,
            (parameters[2] - float(self.command["elevationDeg"])) / 8.0,
            (parameters[3] - float(self.command["aimDeg"])) / 8.0,
            (parameters[4] - float(self.command["spinRps"])) / 35.0,
        ]
        cost = sum(1.8 * (1 - score) ** 2 for score in evidence_scores)
        cost += sum(.10 * huber_square(error, 2) for error in center_errors)
        cost += sum(.025 * huber_square(error, 2) for error in diameter_errors)
        cost += .35 * huber_square(bounce_error, 2)
        cost += sum(.04 * value * value for value in priors)
        detail = {
            "cost":cost,
            "meanDirectEvidence":float(np.mean(evidence_scores)),
            "medianDirectEvidence":float(np.median(evidence_scores)),
            "centreRmsSigma":float(np.sqrt(np.mean(np.square(center_errors)))),
            "bounceTimingErrorMs":float(bounce_error * self.audio_bounce_sigma * 1000) if self.audio_bounce_time is not None and bounces else None,
        }
        return (cost, detail, result) if return_detail else cost


def covariance_from_fit(fit) -> dict:
    jacobian = np.asarray(fit.jac)
    hessian = jacobian.T @ jacobian
    eigenvalues, eigenvectors = np.linalg.eigh(hessian)
    covariance = np.linalg.pinv(hessian)
    dof = max(1, len(fit.fun) - len(fit.x))
    variance = float(np.sum(np.square(fit.fun)) / dof)
    covariance *= variance
    std = np.sqrt(np.maximum(0, np.diag(covariance)))
    return {
        "standardDeviation":std.tolist(),
        "normalMatrixEigenvalues":eigenvalues.tolist(),
        "conditionNumber":float(eigenvalues[-1] / max(1e-12, eigenvalues[0])),
        "leastConstrainedDirection":eigenvectors[:, 0].tolist(),
    }


def render_overlay(path: Path, frames: list[np.ndarray], fps: float, observations: list[Observation], result: dict, projector: Projector, parameters: np.ndarray) -> None:
    height, width = frames[0].shape[:2]
    # Fractional measured rates such as240.217 exceed MPEG4's timebase limit.
    # This is a review movie; fitting uses observation/container timestamps.
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), round(fps), (width, height))
    if not writer.isOpened():
        raise RuntimeError('Could not create physics overlay video')
    by_frame = {item.frame:(item, sample) for item, sample in zip(observations, result["samples"])}
    first_frame=min(by_frame);last_frame=max(by_frame)
    history = []
    for frame_index, source in enumerate(frames):
        frame = source.copy()
        pair = by_frame.get(frame_index)
        if pair:
            observation, sample = pair
            cv2.drawMarker(frame, (round(observation.x), round(observation.y)), (0, 220, 255), cv2.MARKER_CROSS, 12, 1)
            if sample:
                projected = projector.project(sample["position"])
                if projected:
                    x, y, diameter, _ = projected
                    center = (round(x), round(y))
                    history.append(center)
                    cv2.circle(frame, center, max(3, round(diameter / 2)), (255, 200, 0), 1, cv2.LINE_AA)
                    cv2.line(frame, (round(observation.x), round(observation.y)), center, (0, 80, 255), 1, cv2.LINE_AA)
                    p = sample["position"]
                    cv2.putText(frame, f"table xyz {p['x']:.2f} {p['y']:.2f} {p['z']:.2f} m", (24, 76), cv2.FONT_HERSHEY_SIMPLEX, .72, (255, 255, 255), 2, cv2.LINE_AA)
        active=first_frame<=frame_index<=last_frame
        tail = history[-30:] if active else []
        for a, b in zip(tail, tail[1:]):
            cv2.line(frame, a, b, (255, 200, 0), 1, cv2.LINE_AA)
        if active:
            cv2.putText(frame, f"candidate {parameters[1]:.2f} m/s  {parameters[4]:+.1f} rps", (24, 42), cv2.FONT_HERSHEY_SIMPLEX, .82, (255, 255, 255), 2, cv2.LINE_AA)
        writer.write(frame)
    writer.release()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("trajectory_csv", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--work-width", type=int, default=960)
    parser.add_argument("--background-model", type=Path)
    parser.add_argument("--review-dataset", type=Path, help='Single-shot dataset root: generate full review movie and numbered frames')
    parser.add_argument("--report-only", action="store_true", help="Skip rendering the review video")
    parser.add_argument("--include-off-table", action='store_true', help='Diagnostic only: allow external collisions to contaminate fitting')
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parent.parent
    config = json.loads(args.config.read_text())
    frames, fps, scale = load_video(args.video, args.work_width)
    observations = load_observations(args.trajectory_csv, scale)
    raw_observations = observations.copy()
    support_report={'policy':'unrestricted diagnostic' if args.include_off_table else 'first continuous model tabletop interval',
                    'rawObservations':len(observations),'marginM':0.02,'iterations':[]}
    if args.background_model:
        from temporal_background import LinearBackground
        background_model = LinearBackground.load(args.background_model)
    else:
        background_model = None
    background, evidence = background_and_evidence(frames, observations, background_model)
    projector = Projector(config["camera"], scale)
    projector.ball_diameter = float(config["calibration"]["physics"]["ballDiameterM"])
    bridge = ModelBridge(root)
    fitter = Fitter(bridge, config, observations, evidence, projector)
    initial = np.array([
        float(config["capture"]["launchAudioTimeSec"]),
        float(config["command"]["speedMps"]),
        float(config["command"]["elevationDeg"]),
        float(config["command"]["aimDeg"]),
        float(config["command"]["spinRps"]),
    ])
    try:
        observation_fit = least_squares(
            fitter.observation_residuals,
            initial,
            bounds=(fitter.bounds_low, fitter.bounds_high),
            loss="soft_l1",
            f_scale=2.0,
            max_nfev=300,
            x_scale=np.array([.05, 1.5, 5.0, 5.0, 20.0]),
            verbose=0,
        )
        if not args.include_off_table:
            table=config['calibration']['table']
            # A robust preliminary fit only initializes support. It is never the
            # final reported fit. Remove observations monotonically, then refit.
            for iteration in range(6):
                modeled=fitter.simulate(observation_fit.x)
                selected,excluded=first_table_interval(observations,modeled['samples'],table,margin=.02)
                support_report['iterations'].append({'iteration':iteration,'retained':len(selected),'excluded':excluded})
                (args.output_dir/'support-selection.json').write_text(json.dumps(support_report,indent=2)+'\n')
                if len(selected)<12:
                    raise RuntimeError('Too few supported observations over the table; retain raw track and reject fit')
                if len(selected)==len(observations):break
                observations=selected
                fitter=Fitter(bridge,config,observations,evidence,projector)
                observation_fit=least_squares(fitter.observation_residuals,observation_fit.x,
                    bounds=(fitter.bounds_low,fitter.bounds_high),loss='soft_l1',f_scale=2,
                    max_nfev=300,x_scale=np.array([.05,1.5,5,5,20]))
            else:
                raise RuntimeError('Table support did not stabilize; fit rejected')
            config['enforceTableFootprint']=True
            support_report['usedFrames']=[v.frame for v in observations]
            support_report['excludedFrames']=[v.frame for v in raw_observations if v.frame not in set(support_report['usedFrames'])]
            (args.output_dir/'support-selection.json').write_text(json.dumps(support_report,indent=2)+'\n')
        direct_before = fitter.direct_cost(observation_fit.x, True)[1]
        direct_fit = minimize(
            fitter.direct_cost,
            observation_fit.x,
            method="Powell",
            bounds=list(zip(fitter.bounds_low, fitter.bounds_high)),
            options={"maxiter":120, "xtol":1e-4, "ftol":1e-4},
        )
        candidate_cost, candidate_detail, candidate_result = fitter.direct_cost(np.asarray(direct_fit.x), True)
        direct_improved = candidate_cost + 1e-9 < direct_before["cost"]
        final_parameters = np.asarray(direct_fit.x if direct_improved else observation_fit.x)
        direct_cost, direct_after, final_result = (candidate_cost, candidate_detail, candidate_result) if direct_improved else fitter.direct_cost(final_parameters, True)
        center_samples = final_result["samples"][::3]
        final_result_for_overlay = {**final_result, "samples":center_samples}
        if config.get('enforceTableFootprint') and any(s is None or not over_table(s['position'],config['calibration']['table']) for s in center_samples):
            raise RuntimeError('Final trajectory escaped supported tabletop interval')
        (args.output_dir/'trajectory-samples.json').write_text(json.dumps({
            'frames':[v.frame for v in observations],'times':[v.time for v in observations],
            'conditionalOnProvisionalExtrinsics':not bool(config.get('calibrationValidity',{}).get('camera') and config.get('calibrationValidity',{}).get('robot')),
            **final_result_for_overlay},indent=2)+'\n')
        parameter_names = ["launchTimeSec", "speedMps", "elevationDeg", "aimDeg", "spinRps"]
        covariance = covariance_from_fit(observation_fit)
        covariance["parameterOrder"] = parameter_names
        spin_index = parameter_names.index("spinRps")
        speed_index = parameter_names.index("speedMps")
        spin_std = covariance["standardDeviation"][spin_index]
        speed_std = covariance["standardDeviation"][speed_index]
        spin_constrained = bool(spin_std < 8 and abs(final_parameters[spin_index]) < 48 and direct_after["centreRmsSigma"] < 3)
        speed_constrained = bool(speed_std < 1 and direct_after["centreRmsSigma"] < 3)
        validity = config.get('calibrationValidity', {})
        extrinsics_validated = bool(validity.get('camera') and validity.get('robot'))
        spin_observable = spin_constrained and extrinsics_validated
        speed_reliable = speed_constrained and extrinsics_validated
        bound_hits=[name for name,value,lo,hi in zip(parameter_names,final_parameters,fitter.bounds_low,fitter.bounds_high)
                    if min(value-lo,hi-value)<.005*(hi-lo)]
        image_consistent=direct_after['centreRmsSigma']<=3 and not bound_hits
        speed_reliable = speed_reliable and image_consistent
        spin_observable = spin_observable and image_consistent
        report = {
            "schema":"table-tennis-robot-studio/physics-trajectory-fit/v1",
            "model":"shared BallTrajectoryModel drag/Magnus/RK4 plus TableBounce",
            "configurationSource":str(args.config.resolve()),
            "trajectorySource":str(args.trajectory_csv.resolve()),
            "audioBounceConstraint":config['capture'].get('audioAssociation'),
            "quality":{'imageConsistencyAccepted':image_consistent,'parametersNearBounds':bound_hits,
                       'reason':None if image_consistent else 'Large image residual or parameter at search bound; retain as rejection diagnostic'},
            "parameterOrder":parameter_names,
            "command":config["command"],
            "initialParameters":dict(zip(parameter_names, initial.tolist())),
            "observationFit":{
                "parameters":dict(zip(parameter_names, observation_fit.x.tolist())),
                "cost":float(observation_fit.cost),
                "optimality":float(observation_fit.optimality),
                "evaluations":int(observation_fit.nfev),
                "covariance":covariance,
            },
            "directFit":{
                "parameters":dict(zip(parameter_names, final_parameters.tolist())),
                "cost":float(direct_cost),
                "success":bool(direct_fit.success),
                "message":str(direct_fit.message),
                "evaluations":int(direct_fit.nfev),
                "accepted":bool(direct_improved),
                "before":direct_before,
                "after":direct_after,
            },
            "reportedEstimate":{
                "conditionalSpeedConstrained":speed_constrained,
                "conditionalSpinConstrained":spin_constrained,
                "extrinsicsValidated":extrinsics_validated,
                "launchSpeedMps":float(final_parameters[speed_index]) if speed_reliable else None,
                "launchSpeedCandidateMps":float(final_parameters[speed_index]),
                "launchSpeedReliable":speed_reliable,
                "spinRps":float(final_parameters[spin_index]) if spin_observable else None,
                "spinCandidateRps":float(final_parameters[spin_index]),
                "spinObservable":spin_observable,
                "reason":("Conditional fit only; camera or robot extrinsics remain unvalidated" if not extrinsics_validated else
                          None if speed_reliable and spin_observable else "fit is locally underconstrained or inconsistent with the current camera/robot calibration"),
            },
            "modelBounces":final_result.get("bounces", []),
            "observationCount":len(observations),
            "supportSelection":support_report,
            "modelRequests":fitter.requests,
            "backgroundModel":str(args.background_model) if args.background_model else 'bounded pre/post median',
            "reviewVideoFps":round(fps),
            "limitations":config.get('limitations',[])+[
                "camera-to-table pose is provisional",
                "robot pose is the uncalibrated default",
                f"measured container frame rate {fps:.3f}; review movie uses rounded rate",
                "local covariance is conditional on fixed camera/robot extrinsics and physics parameters",
                "command values are priors, not physical ground truth"
            ],
        }
        (args.output_dir / "physics-fit.json").write_text(json.dumps(report, indent=2) + "\n")
        cv2.imwrite(str(args.output_dir / "stable-background.jpg"), background)
        if args.review_dataset:
            subprocess.run([sys.executable,str(root/'tools/render_tracking_review.py'),str(args.review_dataset),
                '--fit-dir',str(args.output_dir.resolve()),'--output',str(args.output_dir/'review')],check=True)
            shutil.copy2(args.output_dir/'review/review.mp4',args.output_dir/'physics-fit-overlay.mp4')
        elif not args.report_only:
            render_overlay(args.output_dir / "physics-fit-overlay.mp4", frames, fps, observations, final_result_for_overlay, projector, final_parameters)
        print(json.dumps(report, indent=2))
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
