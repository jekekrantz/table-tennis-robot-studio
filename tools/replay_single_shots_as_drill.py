"""Replay single-shot 720p clips through the native drill detector and trajectory fitter."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

from tools.fit_drill_geometry import Camera, WORLD_LINES, fit_table_pose, line
from tools.fit_drill_trajectories import ROOT, fit_shot, write_json
from tools.fit_physics_ball_trajectory import ModelBridge, camera_basis
from tools.fit_drill_robot_table import bounce_fit, robot_fit
from tools.drill_workspace import read_json
from tools.video_timing import inspect_video


class Clip:
    def __init__(self, folder, event_seconds):
        self.path = folder
        self.manifest = read_json(folder / "manifest.json")
        self.prefix = self.manifest["requestedCapture"]["captureId"]
        timing = inspect_video(self.file(".mp4"))
        stream = timing["stream"]
        if (stream["width"], stream["height"], stream["rotationDeg"]) != (1280, 720, 0):
            raise ValueError(f"Expected raw 1280x720 frames in {folder.name}")
        pts_ns = np.array([frame["pts_ns"] for frame in timing["frames"]], dtype=np.int64)
        self.pts = np.rint(pts_ns / 1000).astype(np.int64)
        self.seconds = (pts_ns - pts_ns[0]) / 1e9
        self.shots = [{"number": int(folder.name.rsplit("-", 1)[1]),
                       "robotEventSeconds": event_seconds, "params": self.manifest["shot"]["params"]}]

    def file(self, suffix):
        return self.path / (self.prefix + suffix)

    def parameters(self):
        # The legacy export has partial Camera2 rows and no PTS alignment.
        batch = read_json(self.file(".json"))["frameMetadata"]
        values = []
        for name in ("exposureTimeNs", "rollingShutterSkewNs"):
            column = batch["layout"].index(name)
            samples = [row[column] for row in batch["frames"] if row[column] is not None]
            values.append(float(np.median(samples)) if samples else 0.)
        return np.tile(values, (len(self.pts), 1))


def get_camera(root, destination):
    recal = root / "recalibration"
    old = read_json(recal / "camera-720p240.json")["camera"]
    still = read_json(recal / "extrinsics-monitor.json")["camera"]
    saved = read_json(recal / "fit/report.json")
    annotations = next(iter(read_json(recal / "still-annotations/ground_truth_annotations.json")["frames"].values()))
    controls = annotations["lineControls"]
    sx, sy = [old[key]/still[key] for key in ("fx", "fy")]
    offset = np.array([old["cx"]+.5-sx*(still["cx"]+.5), old["cy"]+.5-sy*(still["cy"]+.5)])

    def video_pixels(points):
        return (np.asarray(points)+.5)*[sx, sy]+offset-.5

    pos, forward, right, up = camera_basis(old["pose"])
    rotation = np.stack([right, -up, forward])
    translation = -rotation @ pos
    old_k = np.array([[old["fx"],0,old["cx"]],[0,old["fy"],old["cy"]],[0,0,1]])
    guide = Camera({"matrix":old_k, "distortionOpenCV":old["distortion"],
                    "rotation":rotation, "translation":translation})
    fitted_controls = np.full((8, 2, 2), np.nan)
    for kind, indices in (("outer", [0, 2, 4]), ("inner", [1, 3, 5])):
        candidates = np.array([video_pixels(value) for key,value in controls.items() if key.startswith(kind+":")])
        lines = np.array([line(points) for points in guide.project(WORLD_LINES[indices], distorted=False)])
        straight = guide.undistort(candidates)
        error = np.abs(np.einsum("ld,cnd->lcn", lines[:, :2], straight)+lines[:, 2, None, None]).mean(axis=2)
        rows, columns = linear_sum_assignment(error)
        fitted_controls[np.asarray(indices)[rows]] = candidates[columns]
    fitted_controls[6] = video_pixels(controls["doubles:0"])
    monitor = read_json(Path(__file__).with_name("drill_monitor_intrinsics.json"))
    with_video = next((root/"720p240/shot-01").glob("*.mp4"))
    capture = cv2.VideoCapture(str(with_video))
    try:
        ok, image = capture.read()
    finally:
        capture.release()
    if not ok:
        raise ValueError(f"Could not read {with_video}")
    geo = fit_table_pose(image, fitted_controls, destination, np.asarray(monitor["cameraMatrix"]),
                         monitor["distortionOpenCV"], monitor, rotation, translation,
                         np.asarray(saved["gravityPrior"]["tableUpCamera"]))
    return geo


def replay(task):
    folder, event_seconds, geo, config, saved_candidates, ransac_shots = task
    clip = Clip(folder, event_seconds)
    obs = clip.shots[0]
    candidate_frames = saved_candidates[obs["number"]-1]["frames"]
    by_frame = {row["frame"]: row for row in candidate_frames}
    observations = []
    cue = None
    if ransac_shots is not None:
        hypotheses = ransac_shots[obs["number"]-1].get("trajectories", [])
        if not hypotheses:
            raise ValueError(f"{folder.name}: calibrated RANSAC produced no trajectory")
        matches = hypotheses[0]["matches"]
        cue = hypotheses[0].get("audioImpactProposal")
        selected = [(item["frame"], item["candidate"]) for item in matches]
    else:
        selected = []
        for row in candidate_frames:
            eligible = [candidate for candidate in row["candidates"]
                        if "alternativeTo" not in candidate and not candidate.get("rejectedShadow")]
            if eligible:
                selected.append((row["frame"], max(eligible, key=lambda item: item.get("score", 0.))))
    for frame, candidate in selected:
        if isinstance(candidate, int):
            row = by_frame[frame]
            if candidate >= len(row["candidates"]):
                raise ValueError(f"{folder.name} frame {frame}: RANSAC candidate index is missing")
            candidate = row["candidates"][candidate]
        observations.append([frame, candidate["x"], candidate["y"],
                             candidate.get("width", candidate.get("diameter", 12.)),
                             candidate.get("height", candidate.get("diameter", 12.)),
                             candidate.get("area", 0.), candidate.get("strength", 0.)])
    obs["observations"] = observations
    bridge = ModelBridge(ROOT)
    try:
        trajectory = fit_shot(bridge, Camera(geo), config, clip.seconds, clip.parameters(), obs)
    finally:
        bridge.close()
    if cue:
        trajectory["audioImpactProposal"] = {"source": "legacy-ransac", **cue}
    print(folder.name, len(obs["observations"]), trajectory["status"], flush=True)
    return obs, {"number":obs["number"], **trajectory}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("historical_summary", type=Path)
    parser.add_argument("--candidates", type=Path,
                        help="Best saved refined detections; defaults to the paired-shadow pipeline")
    parser.add_argument("--ransac", type=Path,
                        help="Use candidate associations from calibrated RANSAC")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cv2.setNumThreads(1)
    geo = get_camera(args.dataset, args.output)
    write_json(args.output/"camera.json", geo)
    historical = read_json(args.historical_summary)
    shot_plan = read_json(args.dataset/"shot-plan.json")["calibration"]
    config = {key:shot_plan[key] for key in ("physics","gravity")}
    # This input supplies the previously synchronized robot event time only.
    clocks = {row["shot"]:row["fire"] for row in read_json(
        args.dataset/"ball-detection-paired-shadow-720p240/candidates.json")}
    candidates_path = args.candidates or args.dataset/"ball-detection-paired-shadow-720p240/candidates.json"
    saved_candidates = read_json(candidates_path)
    ransac_shots = read_json(args.ransac) if args.ransac else None
    expected = {row["shot"] for row in saved_candidates}
    folders = sorted((args.dataset/"720p240").glob("shot-*"))
    if expected != {folder.name for folder in folders}:
        parser.error("Saved detector results must contain every source shot exactly once")
    tasks = [(folder, clocks[folder.name], geo, config, saved_candidates, ransac_shots)
             for folder in folders]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = dict(zip((task[0].name for task in tasks), pool.map(replay, tasks), strict=True))
    # Native joint fitting holds out by recording. Keep the original shot split
    # with two logical groups because this session recorded each shot separately.
    for token, names in (
        ("1795030000000", sorted(set(historical["trainingShots"]) & results.keys())),
        ("1795030000001", sorted(results.keys()-set(historical["trainingShots"]))),
    ):
        folder = args.output / f"drill-run-{token}-capture-single-shots"
        folder.mkdir(exist_ok=True)
        obs, trajectories = zip(*(results[name] for name in names), strict=True)
        write_json(folder/"camera.json", geo)
        write_json(folder/"observations.json", {"shots":obs})
        write_json(folder/"trajectories.json", {"physics":config, "shots":trajectories})
    fit_robot_seed(args.output)


def fit_robot_seed(output):
    rows = []
    for folder in sorted(output.glob("drill-run-*")):
        tracks = read_json(folder/"trajectories.json")
        observations = read_json(folder/"observations.json")["shots"]
        for command, fit in zip(observations, tracks["shots"], strict=True):
            if fit["status"] == "table_bounce":
                rows.append({"run":folder.name, "heldOut":folder.name.split("-")[2]=="1795030000001",
                             "command":command, "fit":fit, "physics":tracks["physics"]})
    held = np.array([row["heldOut"] for row in rows])
    bridge = ModelBridge(ROOT)
    try:
        robot, _ = robot_fit(bridge, rows, held)
        bounce = bounce_fit(bridge, rows, held)
    finally:
        bridge.close()
    write_json(output/"robot-table.json", {"robot":robot, "tableContact":bounce})


if __name__ == "__main__":
    main()
