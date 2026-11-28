"""Browse the local estimation workspace and optionally run estimators."""
import argparse
from collections import OrderedDict
import fcntl
from functools import partial
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import re
import signal
import subprocess
from threading import Lock
from urllib.parse import parse_qs, unquote, urlsplit

from tools.drill_workspace import EstimationRunner, Workspace, relative_path, utc_now, write_json
from tools.serve_drill_review import ReviewHandler


_FRAME_CACHE = OrderedDict()
_FRAME_CACHE_LOCK = Lock()
_FRAME_CACHE_LIMIT = 64


class WorkspaceHandler(ReviewHandler):
    def __init__(self, *args, workspace, runner, **kwargs):
        self.workspace = workspace
        self.runner = runner
        super().__init__(*args, directory=str(workspace.root), **kwargs)

    def payload(self, data, content_type, status=200):
        self.remaining = None
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        return BytesIO(data)

    def json_payload(self, data, status=200):
        return self.payload(json.dumps(data).encode(), "application/json", status)

    def valid_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def send_head(self):
        self.remaining = None
        if not self.valid_host():
            self.send_error(403)
            return None
        url = urlsplit(self.path)
        path = url.path
        if path == "/api/folders":
            requested = parse_qs(url.query).get("path", [str(self.workspace.root)])[0]
            try:
                folder = Path(requested).expanduser().resolve()
                children = sorted((child for child in folder.iterdir()
                                   if not child.name.startswith(".") and child.is_dir()),
                                  key=lambda child: child.name.casefold())
                return self.json_payload({
                    "path": str(folder), "parent": str(folder.parent),
                    "folders": [{"name": child.name, "path": str(child)} for child in children],
                    "places": {"Home": str(Path.home()), "Workspace": str(self.workspace.root),
                               "Recorded drills": str(Path(__file__).resolve().parent.parent / "artifacts/drill-datasets")},
                })
            except (OSError, RuntimeError, ValueError) as error:
                return self.json_payload({"error": str(error)}, 400)
        if path == "/":
            return self.payload(Path(__file__).with_name("drill_workspace.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/catalog":
            return self.json_payload({**self.workspace.catalog(), "runnerEnabled": self.runner is not None,
                                      "audioImpactSupported": self.runner is not None})
        match = re.fullmatch(r"/api/log/([\w-]+)", path)
        if match:
            try:
                folder, _ = self.workspace.entry("estimates", match[1])
                with (folder / "run.log").open("rb") as log:
                    log.seek(max(0, log.seek(0, 2) - 24000))
                    return self.payload(log.read(), "text/plain; charset=utf-8")
            except (OSError, ValueError):
                self.send_error(404)
                return None
        match = re.fullmatch(r"/view/([\w-]+)/([^/]+)/(.*)", unquote(path))
        if match:
            try:
                return self.serve_view(*match.groups())
            except (OSError, KeyError, TypeError, ValueError) as error:
                self.send_error(404, str(error))
                return None
        self.send_error(404)
        return None

    def serve_view(self, identifier, mount, tail):
        folder, estimate = self.workspace.entry("estimates", identifier)
        if estimate["status"] != "complete":
            raise ValueError("This estimate is incomplete")
        dataset_dir, dataset = self.workspace.entry("datasets", estimate["viewDataset"])
        source = relative_path(dataset_dir, dataset["recordings"]).resolve()
        analysis = relative_path(folder, estimate["analysis"]).resolve()
        mounts = {"analysis": analysis, "recordings": source}
        for key in ("jointReview", "jointFit"):
            if estimate.get(key):
                mounts[key] = relative_path(folder, estimate[key]).resolve()
                alias = estimate.get(key + "Mount")
                if alias:
                    mounts.setdefault(alias, mounts[key])
        for alias, directory in ((dataset.get("legacyMount"), source), (estimate.get("legacyMount"), analysis)):
            if alias:
                mounts.setdefault(alias, directory)
        base = mounts[mount]
        diagnostic = re.fullmatch(r"inspection/(\d{13})/(\d+)/(\d+)(-observed)?\.png", tail)
        if base == analysis and diagnostic:
            return self.send_diagnostic_from(source, analysis, *diagnostic.groups())
        refinement = re.fullmatch(r"refinement/(\d{13})/(\d+)\.json", tail)
        if base == analysis and refinement:
            token, shot = refinement[1], int(refinement[2])
            name = next((row["name"] for row in dataset["runs"] if row["name"].split("-")[2] == token), None)
            if name is None:
                raise ValueError("Unknown recording")
            stages = []
            trace = base / name / "refinement" / f"{shot}.json"
            if trace.is_file():
                stages = json.loads(trace.read_text())
            joint = mounts.get("jointFit")
            joint_path = joint / f"{name}.json" if joint else None
            if joint_path and joint_path.is_file():
                joint_trace = joint / "refinement" / name / f"{shot}.json"
                if joint_trace.is_file():
                    stages.extend(json.loads(joint_trace.read_text()))
                row = json.loads(joint_path.read_text()).get(f"{token}-{shot:03d}")
                if row and row.get("fitSamples"):
                    stages.append({"label":"Joint robot and table fit",
                                   "path":[[r[0], *r[-2:]] for r in row["fitSamples"]],
                                   "world":[[r[0], *r[2:5]] for r in row["fitSamples"]]})
            return self.json_payload(stages)
        if base == analysis and tail == "review.html":
            return self.payload(Path(__file__).with_name("drill_dataset_review.html").read_bytes(),
                                "text/html; charset=utf-8")
        if base == analysis and (tail == "review-data.js" or re.fullmatch(r"run-\d{13}\.js", tail)):
            # These files are regenerated as detector and fit results evolve.
            # Serve them through the no-store response helper so a reload cannot
            # silently reuse a stale observation or proposal list.
            data_file = relative_path(base, tail).resolve()
            if not data_file.is_relative_to(base) or not data_file.is_file():
                self.send_error(404)
                return None
            return self.payload(data_file.read_bytes(), "application/javascript; charset=utf-8")
        if base == source:
            still = re.fullmatch(r"frame/([\w-]+)/([0-9]+)\.jpg", tail)
            if still:
                run_name, frame_text = still.groups()
                run = next((row for row in dataset["runs"] if row["name"] == run_name), None)
                if run is None:
                    raise ValueError("Unknown recording")
                video_name = next((name for name in run["files"] if name.endswith(".mp4")), None)
                if video_name is None:
                    raise ValueError("Recording has no video")
                video_path = relative_path(source, f"{run_name}/{video_name}").resolve()
                if not video_path.is_relative_to(source) or not video_path.is_file():
                    raise ValueError("Recording video is missing")
                return self.send_frame_still(video_path, int(frame_text))
            parts = tail.split("/")
            if len(parts) != 2 or Path(parts[1]).suffix not in {".mp4", ".wav"}:
                raise ValueError("Unknown recording file")
            if not any(parts[0] == row["name"] and parts[1] in row["files"] for row in dataset["runs"]):
                raise ValueError("Recording file is absent from manifest")
        target = relative_path(base, tail or "index.html")
        if tail.endswith("/"):
            target = target / "index.html"
        if base == analysis:
            # Imports can mount one estimate directory per recording.
            approved = [base, *((base / run["name"]).resolve() for run in dataset["runs"])]
        else:
            approved = [base]
        resolved = target.resolve()
        if not any(resolved.is_relative_to(root) for root in approved) or not resolved.is_file():
            raise ValueError("Viewer file is missing")
        self.mounted_file = str(resolved)
        return super().send_head()

    def send_frame_still(self, video_path, frame_index):
        if frame_index > 1_000_000:
            raise ValueError("Frame index is out of range")
        key = (str(video_path), frame_index)
        with _FRAME_CACHE_LOCK:
            encoded = _FRAME_CACHE.get(key)
            if encoded is not None:
                _FRAME_CACHE.move_to_end(key)
        if encoded is None:
            import cv2

            capture = cv2.VideoCapture(str(video_path))
            if not capture.isOpened():
                raise ValueError("Could not open recording video")
            try:
                capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
                ok, image = capture.read()
            finally:
                capture.release()
            if not ok:
                raise ValueError("Frame is outside the recording")
            ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
            if not ok:
                raise ValueError("Could not encode recording frame")
            encoded = buffer.tobytes()
            with _FRAME_CACHE_LOCK:
                _FRAME_CACHE[key] = encoded
                _FRAME_CACHE.move_to_end(key)
                while len(_FRAME_CACHE) > _FRAME_CACHE_LIMIT:
                    _FRAME_CACHE.popitem(last=False)
        return self.payload(encoded, "image/jpeg")

    def translate_path(self, path):
        return self.mounted_file

    def do_POST(self):
        origin = self.headers.get("Origin")
        if (not self.valid_host() or (origin and origin != f"http://{self.headers.get('Host')}")
                or self.headers.get_content_type() != "application/json"):
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 32768:
                raise ValueError("Invalid request body size")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            if self.path == "/api/import-dataset":
                result = self.workspace.import_dataset(data.get("path"), data.get("label"))
            elif self.path == "/api/import-estimate":
                result = self.workspace.import_estimate(data.get("datasetIds"), data.get("path"),
                                                        data.get("label"), data.get("jointReview"),
                                                        data.get("jointFit"))
            elif self.path == "/api/run" and self.runner:
                result = self.runner.start(data.get("dataset"), data.get("controls"), data.get("workers", 6),
                                           data.get("audioImpact", False))
            elif self.path == "/api/cancel" and self.runner:
                self.runner.cancel(data.get("id"))
                result = {"cancelling": True}
            else:
                self.send_error(404)
                return
            response = self.json_payload(result, 202 if self.path == "/api/run" else 200)
        except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as error:
            response = self.json_payload({"error": str(error)}, 400)
        with response:
            self.wfile.write(response.read())


def serve(workspace, port, read_only):
    with (workspace.root / ".viewer.lock").open("a") as lock:
        if not read_only:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("A viewer is already serving this workspace") from None
        runner = None if read_only else EstimationRunner(workspace)
        if not read_only:
            for identifier in workspace.entries("estimates"):
                try:
                    folder, data = workspace.entry("estimates", identifier)
                except (OSError, ValueError, AttributeError):
                    continue
                if data.get("status") == "running":
                    data.update(status="interrupted", finishedAt=utc_now())
                    write_json(folder / "manifest.json", data)
        handler = partial(WorkspaceHandler, workspace=workspace, runner=runner)
        def interrupt(signum, frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, interrupt)
        with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
            print(f"Estimation workspace: http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                if runner and runner.thread:
                    with runner.lock:
                        active = runner.active
                    if active:
                        try:
                            runner.cancel(active)
                        except ValueError:
                            pass
                    runner.thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(os.getenv("TT_STUDIO_DATA_ROOT", "~/table-tennis-data")))
    actions = parser.add_subparsers(dest="action", required=True)
    server = actions.add_parser("serve")
    server.add_argument("--port", type=int, default=8896)
    server.add_argument("--no-runner", action="store_true", help="Disable estimation jobs")
    dataset = actions.add_parser("import-dataset")
    dataset.add_argument("path")
    dataset.add_argument("--label")
    estimate = actions.add_parser("import-estimate")
    estimate.add_argument("path")
    estimate.add_argument("--dataset", action="append", required=True, help="Playback dataset first, then other inputs")
    estimate.add_argument("--label")
    estimate.add_argument("--joint-review")
    estimate.add_argument("--joint-fit")
    actions.add_parser("list")
    args = parser.parse_args()
    workspace = Workspace(args.workspace)
    try:
        workspace.create()
        if args.action == "serve":
            serve(workspace, args.port, args.no_runner)
        elif args.action == "import-dataset":
            print(workspace.import_dataset(args.path, args.label)["id"])
        elif args.action == "import-estimate":
            print(workspace.import_estimate(args.dataset, args.path, args.label, args.joint_review, args.joint_fit)["id"])
        else:
            print(json.dumps(workspace.catalog(), indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
