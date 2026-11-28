"""Catalog storage and estimation jobs for the local estimation workspace."""
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock, Thread
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
KINDS = ("datasets", "estimates")
RUN = re.compile(r"drill-run-(\d{13})-capture-[\w-]+")
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}")
REQUIRED = (
    ".mp4", ".wav", "-manifest.json", "-video-timestamps.csv",
    "-frame-alignment.csv", "-camera-frames.jsonl", "-shot-events.jsonl",
)
PIPELINE = "native-drill"
OUTPUTS = ("observations.json", "trajectories.json", "camera.json", "reference.png")


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, data):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def relative_path(folder, path):
    if not isinstance(path, str) or not path or Path(path).is_absolute() or ".." in Path(path).parts:
        raise ValueError("Expected a path relative to the manifest")
    return folder / path


def local_path(path, directory=False):
    if not isinstance(path, str) or not path:
        raise ValueError("Enter a local filesystem path")
    resolved = Path(path).expanduser().resolve()
    if not (resolved.is_dir() if directory else resolved.is_file()):
        raise ValueError(f"Missing {'directory' if directory else 'file'}: {resolved}")
    return resolved


def validate_analysis(path, runs):
    for run in runs:
        for name in OUTPUTS:
            if not (path / run / name).is_file():
                raise ValueError(f"Missing estimate output: {run}/{name}")


def valid_controls(lines, count):
    return (isinstance(lines, list) and len(lines) == count
            and all(isinstance(line, list) and len(line) == 2
                    and all(isinstance(point, list) and len(point) == 2
                            and all(type(x) in (int, float) and math.isfinite(x) for x in point)
                            for point in line)
                    for line in lines))


def kpis_from_summary(summary):
    saved = summary.get("kpis")
    if isinstance(saved, dict):
        return saved
    statuses = summary.get("status", {})
    events = int(summary.get("events", 0))
    return {
        "recordings": len(summary.get("runs", [])),
        "frames": int(summary.get("frames", 0)),
        "events": events,
        "misfires": statuses.get("misfire", 0),
        "fittedEvents": sum(count for status, count in statuses.items()
                            if status not in {"image_track_only", "no_track", "misfire", "unfitted", "failed"}),
        "bounceFits": sum(count for status, count in statuses.items()
                          if status in {"table_bounce", "table_bounce_short_rebound"}),
        "fitRmsPx": None,
        "fitPoints": 0,
        "medianShotFitRmsPx": None,
        "withheldRmsPx": None,
        "withheldPoints": 0,
        "medianShotWithheldRmsPx": summary.get("medianWithheldShotMedianPx"),
    }


def aggregate_kpis(rows):
    rows = [row for row in rows if row.get("kpis")]
    keys = ("recordings", "frames", "events", "misfires", "fittedEvents", "bounceFits", "fitPoints", "withheldPoints")
    result = {key: sum(int(row["kpis"].get(key, 0) or 0) for row in rows) for key in keys}
    for name, rms_key, count_key in (("fitRmsPx", "fitRmsPx", "fitPoints"),
                                     ("withheldRmsPx", "withheldRmsPx", "withheldPoints")):
        count = result[count_key]
        squared = sum(float(row["kpis"].get(rms_key) or 0.)**2
                      * int(row["kpis"].get(count_key, 0) or 0) for row in rows)
        result[name] = math.sqrt(squared / count) if count else None
    histogram = {}
    for row in rows:
        for index, count in row["kpis"].get("residualHistogramCentipixels", {}).items():
            index = int(index)
            histogram[index] = histogram.get(index, 0) + count
    count = sum(histogram.values())
    result["trackedDetections"] = count if histogram else None
    median_bins = []
    cumulative = 0
    for index in sorted(histogram):
        end = cumulative + histogram[index]
        for midpoint in ((count-1)//2, count//2):
            if cumulative <= midpoint < end:
                median_bins.append(index)
        cumulative = end
    result["medianResidualPx"] = sum(median_bins)/200 if median_bins else None
    for name in ("medianShotFitRmsPx", "medianShotWithheldRmsPx"):
        values = [float(row["kpis"][name]) for row in rows if row["kpis"].get(name) is not None]
        result[name] = float(sorted(values)[len(values)//2]) if values else None
    return result


class Workspace:
    def __init__(self, root):
        self.root = root.expanduser().resolve()

    def create(self):
        for kind in KINDS:
            (self.root / kind).mkdir(parents=True, exist_ok=True)

    def folder(self, kind, identifier):
        if kind not in KINDS or not isinstance(identifier, str) or not ID.fullmatch(identifier):
            raise ValueError("Invalid catalog ID")
        return self.root / kind / identifier

    def entry(self, kind, identifier):
        folder = self.folder(kind, identifier)
        data = read_json(folder / "manifest.json")
        if data.get("schemaVersion") != 1 or data.get("id") != identifier or data.get("kind") != kind:
            raise ValueError(f"Incompatible manifest for {identifier}")
        return folder, data

    def entries(self, kind):
        for path in sorted((self.root / kind).glob("*/manifest.json")):
            yield path.parent.name

    def catalog(self):
        result = {"datasets": [], "estimates": [], "errors": []}
        for kind in KINDS:
            for identifier in self.entries(kind):
                try:
                    folder, data = self.entry(kind, identifier)
                    if kind == "datasets":
                        data["available"] = relative_path(folder, data["recordings"]).is_dir()
                    else:
                        for dataset in data["datasetIds"]:
                            self.entry("datasets", dataset)
                        view_dataset = data.get("viewDataset")
                        if view_dataset not in data["datasetIds"]:
                            raise ValueError("Viewer dataset must be one of the estimate inputs")
                        path = relative_path(folder, data["analysis"])
                        data["playable"] = data["status"] == "complete" and (path / "review.html").is_file()
                        if data["status"] == "complete" and not data["playable"]:
                            raise ValueError("Estimate review files are missing")
                        summary_path = path / "summary.json"
                        if data["playable"] and summary_path.is_file():
                            data["kpis"] = kpis_from_summary(read_json(summary_path))
                        data["jointViewer"] = bool(data.get("jointReview")) and (
                            relative_path(folder, data["jointReview"]) / "index.html").is_file()
                        data["hasLog"] = (folder / "run.log").is_file()
                    result[kind].append(data)
                except (AttributeError, KeyError, OSError, TypeError, ValueError) as error:
                    result["errors"].append(f"{kind}/{identifier}: {error}")
        datasets = result["datasets"]
        registered = set()
        for dataset in datasets:
            folder = self.folder("datasets", dataset["id"])
            source = relative_path(folder, dataset["recordings"]).resolve()
            registered.add(source)
            names = {row["name"] for row in dataset["runs"]}
            tokens = {RUN.fullmatch(name)[1] for name in names}
            dataset["controlsChoices"] = []
            dataset["estimateChoices"] = []
            candidates = [source / "table-controls.json"]
            for estimate in reversed(sorted(result["estimates"], key=lambda item: item["createdAt"])):
                if estimate["viewDataset"] == dataset["id"] and estimate["status"] == "complete":
                    path = relative_path(self.folder("estimates", estimate["id"]), estimate["analysis"]).resolve()
                    candidates.append(path / "table-controls.json")
            siblings = sorted(source.parent.glob(source.name + "-*"))
            for path in siblings:
                if path.is_dir() and names == {run.name for run in path.glob("drill-run-*") if run.is_dir()}:
                    if all((path / run / "trajectories.json").is_file() for run in names):
                        estimate_prefix = path.name.removesuffix("-analysis")
                        joint_review = path.with_name(estimate_prefix + "-review")
                        joint_fit = path.with_name(estimate_prefix + "-joint-fit")
                        dataset["estimateChoices"].append({
                            "id": str(path), "label": path.name,
                            "jointReview": str(joint_review) if (joint_review / "index.html").is_file() else "",
                            "jointFit": str(joint_fit) if (joint_fit / "joint-calibration.json").is_file() else "",
                        })
                        candidates.append(path / "table-controls.json")
            for path in dict.fromkeys(candidates):
                try:
                    calibration = read_json(path)
                    if (calibration["reference"] in tokens
                            and set(calibration["independentControls"]) <= tokens
                            and valid_controls(calibration["referencePixels"], len(calibration["lineOrder"]))):
                        dataset["controlsChoices"].append({"id": str(path), "label": path.parent.name + " · table controls"})
                except (OSError, TypeError, ValueError, KeyError):
                    continue
        roots = {ROOT / "artifacts/drill-datasets", self.root, *(path.parent for path in registered)}
        result["datasetChoices"] = [
            {"id": str(path), "label": path.name}
            for path in sorted({path.resolve() for root in roots for path in root.glob("*") if path.is_dir()})
            if path not in registered and any(run.is_dir() and RUN.fullmatch(run.name) for run in path.glob("drill-run-*"))
        ]
        kpi_rows = []
        for dataset in datasets:
            candidates = [estimate for estimate in result["estimates"]
                          if estimate.get("viewDataset") == dataset["id"]
                          and estimate.get("status") == "complete" and estimate.get("kpis")]
            latest = max(candidates, key=lambda item: item["createdAt"]) if candidates else None
            kpi_rows.append({"datasetId":dataset["id"], "dataset":dataset["label"],
                             "estimate":latest["label"] if latest else None,
                             "estimateId":latest["id"] if latest else None,
                             "kpis":latest["kpis"] if latest else None})
        result["datasetKpis"] = {"rows":kpi_rows, "aggregate":aggregate_kpis(kpi_rows)}
        return result

    def import_dataset(self, source, label=None):
        source = local_path(source, directory=True)
        runs = sorted(path for path in source.iterdir() if path.is_dir() and RUN.fullmatch(path.name))
        tokens = {RUN.fullmatch(run.name)[1] for run in runs}
        if not runs or len(tokens) != len(runs):
            raise ValueError("Expected native drill recording directories with unique recording timestamps")
        identifier = "drill-" + hashlib.sha256("\n".join(p.name for p in runs).encode()).hexdigest()[:20]
        folder = self.folder("datasets", identifier)
        if folder.exists():
            raise ValueError(f"Dataset is already registered as {identifier}")
        recordings = []
        for run in runs:
            for suffix in REQUIRED:
                if not (run / (run.name + suffix)).is_file():
                    raise ValueError(f"Missing recording input: {run.name}{suffix}")
            capture = read_json(run / (run.name + "-manifest.json"))
            files = {}
            for path in sorted(p for p in run.iterdir() if p.is_file()):
                if not path.resolve().is_relative_to(source):
                    raise ValueError(f"Recording file points outside the dataset: {path.name}")
                files[path.name] = {"bytes": path.stat().st_size, "sha256": checksum(path)}
            recordings.append({"name": run.name, "startedAt": capture.get("startedAt"),
                               "camera": capture.get("camera"), "files": files})
        data = {"schemaVersion": 1, "kind": "datasets", "id": identifier, "label": label or source.name,
                "createdAt": utc_now(), "format": "native-drill-v1", "recordings": "recordings",
                "legacyMount": source.name, "runs": recordings}
        with TemporaryDirectory(dir=folder.parent) as staging:
            staged = Path(staging) / identifier
            staged.mkdir()
            (staged / "recordings").symlink_to(source, target_is_directory=True)
            write_json(staged / "manifest.json", data)
            staged.rename(folder)
        return data

    def dataset_inputs(self, identifier, verify_hashes=False):
        folder, data = self.entry("datasets", identifier)
        if data.get("format") != "native-drill-v1":
            raise ValueError("Unsupported recording format")
        source = relative_path(folder, data["recordings"])
        expected = {row["name"] for row in data["runs"]}
        actual = {path.name for path in source.glob("drill-run-*") if path.is_dir()}
        if not expected or actual != expected:
            raise ValueError("Recording directories differ from the dataset manifest")
        for run in data["runs"]:
            for name, stat in run["files"].items():
                path = relative_path(source, f"{run['name']}/{name}")
                if (not path.is_file() or path.stat().st_size != stat["bytes"]
                        or (verify_hashes and checksum(path) != stat["sha256"])):
                    raise ValueError(f"Missing or changed recording file: {name}")
        return source, data

    def import_estimate(self, dataset_ids, source, label=None, joint_review=None, joint_fit=None):
        source = local_path(source, directory=True)
        if not isinstance(dataset_ids, list) or not dataset_ids:
            raise ValueError("Select the dataset used for playback")
        recordings, dataset = self.dataset_inputs(dataset_ids[0])
        for identifier in dataset_ids[1:]:
            self.entry("datasets", identifier)
        runs = {run["name"] for run in dataset["runs"]}
        if runs != {path.name for path in source.glob("drill-run-*") if path.is_dir()}:
            raise ValueError("The estimate recording directories do not match the selected dataset")
        validate_analysis(source, runs)
        joint_review = local_path(joint_review, directory=True) if joint_review else None
        joint_fit = local_path(joint_fit, directory=True) if joint_fit else None
        if joint_review and not (joint_review / "index.html").is_file():
            raise ValueError("The joint review directory needs an index.html")
        identifier = uuid4().hex
        folder = self.folder("estimates", identifier)
        data = {"schemaVersion": 1, "kind": "estimates", "id": identifier, "label": label or source.name,
                "datasetIds": list(dict.fromkeys(dataset_ids)), "viewDataset": dataset_ids[0],
                "pipeline": "imported-native-drill", "status": "complete", "createdAt": utc_now(),
                "analysis": "analysis", "legacyMount": source.name}
        with TemporaryDirectory(dir=folder.parent) as staging:
            staged = Path(staging) / identifier
            staged.mkdir()
            analysis = staged / "analysis"
            if (source / "review.html").is_file() and (source / "review-data.js").is_file():
                analysis.symlink_to(source, target_is_directory=True)
            else:
                analysis.mkdir()
                for run in runs:
                    (analysis / run).symlink_to(source / run, target_is_directory=True)
                for name in ("table-controls.json", "robot-table.json"):
                    if (source / name).is_file():
                        shutil.copyfile(source / name, analysis / name)
                subprocess.run([sys.executable, "-m", "tools.build_drill_review", str(recordings),
                                str(analysis), "--media-prefix", "../recordings"], cwd=ROOT, check=True)
            for key, path in (("jointReview", joint_review), ("jointFit", joint_fit)):
                if path:
                    (staged / key).symlink_to(path, target_is_directory=True)
                    data[key] = key
                    data[key + "Mount"] = path.name
            write_json(staged / "manifest.json", data)
            staged.rename(folder)
        return data


class EstimationRunner:
    def __init__(self, workspace):
        self.workspace = workspace
        self.lock = Lock()
        self.active = None
        self.process = None
        self.cancelled = False
        self.thread = None

    def start(self, dataset, controls, workers=6, audio_impact=False):
        if type(workers) is not int or not 1 <= workers <= 12:
            raise ValueError("Choose between 1 and 12 workers")
        if type(audio_impact) is not bool:
            raise ValueError("Audio impact proposals must be enabled or disabled")
        if audio_impact:
            from tools.trajectory_impact_audio import engine
            try:
                engine()
            except ImportError as error:
                raise ValueError("Install the audio dependencies in the Python environment running the workspace") from error
        recordings, source = self.workspace.dataset_inputs(dataset, verify_hashes=True)
        controls = local_path(controls)
        from tools.fit_drill_geometry import LINE_NAMES
        calibration = read_json(controls)
        tokens = {RUN.fullmatch(row["name"])[1] for row in source["runs"]}
        if (calibration.get("lineOrder") != LINE_NAMES or calibration.get("reference") not in tokens
                or not valid_controls(calibration.get("referencePixels"), len(LINE_NAMES))
                or not isinstance(calibration.get("independentControls"), dict)
                or not all(key in tokens and valid_controls(value, len(LINE_NAMES))
                           for key, value in calibration["independentControls"].items())):
            raise ValueError("Table controls have the wrong line order or reference recording")

        with self.lock:
            if self.active:
                raise ValueError("An estimation run is already active")
            identifier = uuid4().hex
            folder = self.workspace.folder("estimates", identifier)
            folder.mkdir()
            work = folder / "working"
            work.mkdir()
            write_json(work / "table-controls.json", calibration)
            revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
            code_files = (
                "tools/analyze_drill_dataset.py", "tools/fit_drill_geometry.py",
                "tools/drill_monitor_intrinsics.json",
                "tools/fit_drill_trajectories.py", "tools/fit_physics_ball_trajectory.py",
                "tools/fit_drill_robot_table.py", "tools/fit_joint_drill_dataset.py",
                "tools/build_drill_joint_review.py",
                "tools/trajectory_model_server.js", "tools/drill_detection_diagnostics.py",
                "tools/build_drill_review.py", "tools/drill_dataset_review.html",
                "tools/refine_drill_detections.py", "tools/refine_signed_ball_silhouette.py",
                "tools/recover_drill_rebound.py", "tools/recover_trajectory_detections.py",
                "tools/drill_signed_ball_proposals.py", "tools/build_ball_evidence_inspector.py",
                "tools/drill_ball_background.py", "tools/generate_physical_ball_candidates.py",
                "tools/trajectory_refinement_trace.py", "tools/fit_joint_robot_table.py",
                "tools/run_drill_center_gated.py", "tools/inspect_drill_ransac.py",
                "tools/refit_drill_ransac_spin.py", "tools/refine_drill_ransac_hypothesis.py",
                "tools/ransac_ball_trajectories.py",
                "tools/score_ball_proposal_images.py", "tools/filter_ball_shadow_proposals.py",
                "tools/calibrate_tracking_capture.py", "ball-trajectory-model.js", "table-bounce.js",
                "robot-geometry.js",
            )
            if audio_impact:
                audio_root = ROOT / "vendor/table_tennis_audio"
                code_files += ("tools/trajectory_impact_audio.py", *(
                    str(path.relative_to(ROOT)) for pattern in ("ttaudio/*.py", "models/*.pt", "models/*.joblib")
                    for path in sorted(audio_root.glob(pattern))))
            data = {"schemaVersion": 1, "kind": "estimates", "id": identifier,
                    "label": f"{source['label']} · {utc_now()}",
                    "datasetIds": [dataset], "viewDataset": dataset, "createdAt": utc_now(),
                    "pipeline": PIPELINE, "pipelineVersion": 7,
                    "codeRevision": revision.stdout.strip() or None,
                    "codeSha256": {name: checksum(ROOT / name) for name in code_files},
                    "settings": {"workers": workers, "audioImpact": audio_impact}, "analysis": "analysis",
                    "calibration": {"path": "analysis/table-controls.json",
                                    "sha256": checksum(work / "table-controls.json")},
                    "status": "running", "stage": "Starting", "completedStages": 0, "stageCount": 10}
            write_json(folder / "manifest.json", data)
            self.active = identifier
            self.cancelled = False
            self.thread = Thread(target=self.run, args=(folder, recordings, source, data))
            self.thread.start()
            return data

    def cancel(self, identifier):
        with self.lock:
            if self.active != identifier:
                raise ValueError("That estimate is no longer running")
            self.cancelled = True
            if self.process:
                self.terminate(self.process, signal.SIGTERM)

    @staticmethod
    def terminate(process, sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass

    def run(self, folder, recordings, source, data):
        manifest = folder / "manifest.json"
        work = folder / "working"
        workers = str(data["settings"]["workers"])
        ordered_runs = sorted(source["runs"], key=lambda row: row["name"])
        hold_out = RUN.fullmatch(ordered_runs[-1]["name"])[1] if len(ordered_runs) > 1 else None
        audio_args = ["--audio-impact"] if data["settings"]["audioImpact"] else []
        stages = [
            ("Detecting bright and dark ball proposals", "analyze_drill_dataset",
             ["--workers", workers, "--signed-proposals"]),
            ("Calibrating cameras", "fit_drill_trajectories",
             [str(work / "table-controls.json"), "--workers", workers, "--camera-only"]),
            ("Refining signed detections with illumination and exposure", "refine_drill_detections", ["--workers", workers]),
            ("Fitting trajectories", "fit_drill_trajectories",
             [str(work / "table-controls.json"), "--workers", workers, "--reuse-cameras", *audio_args]),
            ("Recovering rebound detections from video", "recover_drill_rebound", ["--workers", workers]),
            ("Refitting center-gated RANSAC trajectories", "run_drill_center_gated",
             [str(work), "--workers", workers]),
            ("Fitting shared robot and table response", "fit_drill_robot_table",
             (["--hold-out", hold_out] if hold_out else [])),
            ("Jointly refining trajectories, robot, and table", "fit_joint_drill_dataset",
             (["--hold-out", hold_out] if hold_out else []) + ["--per-run", "24", "--workers", workers,
                                                               "--robot-table-seed", str(work / "robot-table.json"),
                                                               str(work / "joint-fit")]),
            ("Building the viewer", "build_drill_review", ["--media-prefix", "../recordings", "--video-only"]),
            ("Building joint trajectory viewer", "build_drill_joint_review",
             [str(work / "joint-fit"), str(work / "joint-review")]),
        ]
        if hold_out is None:
            stages = [row for row in stages if row[1] not in ("fit_drill_robot_table", "fit_joint_drill_dataset",
                                                               "build_drill_joint_review")]
            data["jointFitUnavailableReason"] = "Joint robot/table fitting requires at least two recordings for a holdout split."
        data["stageCount"] = len(stages)
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
               "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
        try:
            with (folder / "run.log").open("w") as log:
                for index, (stage, module, args) in enumerate(stages):
                    with self.lock:
                        if self.cancelled:
                            break
                        data.update(stage=stage, completedStages=index)
                        write_json(manifest, data)
                        print(stage, file=log, flush=True)
                        if module == "fit_joint_drill_dataset":
                            command = [sys.executable, "-u", "-m", f"tools.{module}", str(work), *args]
                        elif module == "build_drill_joint_review":
                            joint_fit, joint_review = args
                            command = [sys.executable, "-u", "-m", f"tools.{module}",
                                       str(recordings), str(work), joint_fit, joint_review]
                        else:
                            command = [sys.executable, "-u", "-m", f"tools.{module}",
                                       str(recordings), str(work), *args]
                        self.process = subprocess.Popen(
                            command,
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                    while True:
                        try:
                            code = self.process.wait(timeout=2)
                            break
                        except subprocess.TimeoutExpired:
                            if self.cancelled:
                                self.terminate(self.process, signal.SIGKILL)
                    with self.lock:
                        self.process = None
                        if code and not self.cancelled:
                            raise RuntimeError(f"{stage} exited with code {code}")
        except (OSError, RuntimeError, ValueError) as error:
            data.update(status="failed", error=str(error))
        finally:
            with self.lock:
                if self.cancelled:
                    data.update(status="cancelled")
                elif data["status"] == "running":
                    try:
                        validate_analysis(work, [row["name"] for row in source["runs"]])
                        if not all((work / name).is_file() for name in ("review.html", "review-data.js")):
                            raise RuntimeError("Viewer outputs are missing")
                        work.rename(folder / "analysis")
                        data.update(status="complete", completedStages=len(stages))
                        # ``work`` has just been renamed to ``analysis`` above.
                        # Check the published location so completed joint viewers
                        # are linked from the workspace catalog.
                        analysis_dir = folder / "analysis"
                        if (analysis_dir / "joint-review" / "index.html").is_file():
                            data["jointReview"] = "analysis/joint-review"
                        if (analysis_dir / "joint-fit" / "joint-calibration.json").is_file():
                            data["jointFit"] = "analysis/joint-fit"
                    except (OSError, RuntimeError, ValueError) as error:
                        data.update(status="failed", error=str(error))
                data.update(finishedAt=utc_now())
                if data["status"] != "complete":
                    data["calibration"]["path"] = "working/table-controls.json"
                try:
                    write_json(manifest, data)
                finally:
                    self.active = None
                    self.process = None
