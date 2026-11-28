#!/usr/bin/env python3
"""Run and retrieve Android shot datasets without navigating the app UI."""

from __future__ import annotations

import argparse
import base64
import json
import shlex
import subprocess
import time
import urllib.request
from pathlib import Path
from zipfile import BadZipFile, ZipFile



PACKAGE = "studio.tabletennis.robot"
ACTIVITY = f"{PACKAGE}/.MainActivity"
ADB_DEFAULT = "/home/ekz/Android/Sdk/platform-tools/adb"
ROOT = Path(__file__).resolve().parent.parent
APK_DEFAULT = ROOT / "android/app/build/outputs/apk/debug/app-debug.apk"


def resolve_serial(adb: str, requested: str) -> str:
    def connected_devices() -> list[str]:
        result = subprocess.run([adb, "devices"], check=True, capture_output=True, text=True)
        return [line.split()[0] for line in result.stdout.splitlines()[1:] if line.strip().endswith("\tdevice")]

    devices = connected_devices()
    if requested and requested in devices:
        return requested
    if requested:
        subprocess.run([adb, "connect", requested], capture_output=True, text=True)
        if requested in connected_devices():
            return requested
    result = subprocess.run([adb, "mdns", "services"], check=True, capture_output=True, text=True)
    endpoints = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if "_adb-tls-connect._tcp" in fields and fields[-1].count(":") == 1:
            endpoints.append(fields[-1])
    for endpoint in endpoints:
        subprocess.run([adb, "connect", endpoint], capture_output=True, text=True)
        if endpoint in connected_devices():
            return endpoint
    devices = connected_devices()
    if len(devices) == 1:
        return devices[0]
    hint = f" Requested endpoint: {requested}." if requested else ""
    raise RuntimeError(f"No unique online ADB device was found.{hint} Enable wireless debugging and retry.")


class Controller:
    activity = ACTIVITY
    process = None

    def __init__(self, adb: str, serial: str, cdp_port: int = 9222) -> None:
        self.adb = adb
        self.serial = serial
        self.cdp_port = cdp_port
        self.message_id = 0
        self.socket: Any = None

    def adb_run(self, *args: str, capture: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.adb, "-s", self.serial, *args], check=True,
            capture_output=capture, text=capture,
        )

    def connect(self) -> None:
        try:
            import websocket
        except ImportError as error:
            raise RuntimeError("Device control requires the websocket-client Python package.") from error
        self.adb_run("shell", "am", "start", "-n", self.activity)
        deadline = time.monotonic() + 15
        socket_name = ""
        while time.monotonic() < deadline:
            unix = self.adb_run("shell", "cat", "/proc/net/unix").stdout
            names = [line.rsplit(maxsplit=1)[-1] for line in unix.splitlines() if "webview_devtools_remote" in line]
            if self.process:
                try:
                    pid = self.adb_run("shell", "pidof", "-s", self.process).stdout.strip()
                except subprocess.CalledProcessError:
                    pid = ""
                names = [name for name in names if pid and name.endswith("_" + pid)]
            if names:
                socket_name = names[-1].lstrip("@")
                break
            time.sleep(.25)
        if not socket_name:
            raise RuntimeError("The app WebView debugging socket did not appear.")
        self.adb_run("forward", f"tcp:{self.cdp_port}", f"localabstract:{socket_name}")
        deadline = time.monotonic() + 10
        targets = []
        while time.monotonic() < deadline:
            try:
                targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.cdp_port}/json", timeout=2))
                if targets:
                    break
            except Exception:
                time.sleep(.25)
        target = next((item for item in targets if item.get("type") == "page"), None)
        if not target:
            raise RuntimeError("No debuggable app page was exposed by the WebView.")
        self.socket = websocket.create_connection(target["webSocketDebuggerUrl"], suppress_origin=True, timeout=30)

    def evaluate(self, expression: str, await_promise: bool = True):
        if self.socket is None:
            raise RuntimeError("CDP is not connected")
        self.message_id += 1
        request_id = self.message_id
        self.socket.send(json.dumps({
            "id": request_id,
            "method": "Runtime.evaluate",
            "params": {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": True,
            },
        }))
        while True:
            message = json.loads(self.socket.recv())
            if message.get("id") != request_id:
                continue
            if message.get("exceptionDetails"):
                details = message["exceptionDetails"]
                raise RuntimeError(details.get("exception", {}).get("description") or details.get("text") or "CDP evaluation failed")
            result = message["result"]["result"]
            if result.get("subtype") == "error":
                raise RuntimeError(result.get("description", "JavaScript evaluation failed"))
            return result.get("value")

    def status(self) -> dict:
        value = self.evaluate("TableTennisRobotStudio.automation.status()")
        if not isinstance(value, dict):
            raise RuntimeError("Automation status did not return an object")
        return value

    def pull_session(self, session_id: str, destination: Path) -> list[Path]:
        self.evaluate("TableTennisRobotStudio.automation.storeSessionLog()")
        listing = self.adb_run("shell", "run-as", PACKAGE, "ls", "files/developer-captures").stdout.splitlines()
        names = sorted(name.strip() for name in listing if name.strip().startswith(session_id))
        if not names:
            raise RuntimeError(f"No private capture files matched {session_id}")
        destination.mkdir(parents=True, exist_ok=True)
        outputs = []
        for name in names:
            output = destination / name
            with output.open("wb") as handle:
                subprocess.run(
                    [self.adb, "-s", self.serial, "exec-out", "run-as", PACKAGE, "cat", f"files/developer-captures/{name}"],
                    check=True, stdout=handle,
                )
            outputs.append(output)
        return outputs

    def pull_drill_recording(self, session_id: str, destination: Path) -> list[Path]:
        listing = self.evaluate(
            f"JSON.parse(NativeApp.getDrillRecordingFiles({json.dumps(session_id)}))"
        )
        if listing.get("error"):
            raise RuntimeError(listing["error"])
        archive = listing.get("archiveUri")
        if archive:
            files = [(session_id + ".zip", None)]
        else:
            files = [(Path(path).name, ["cat", path]) for path in listing.get("files", [])]
        if not files:
            raise RuntimeError(f"No recording files found for {session_id}. Check that its storage is mounted.")
        destination.mkdir(parents=True, exist_ok=True)
        outputs = []
        for name, command in files:
            output = destination / name
            partial = output.with_name(output.name + ".part")
            try:
                with partial.open("wb") as handle:
                    if command is None:
                        self.stream_drill_archive(session_id, handle)
                    else:
                        subprocess.run(
                            [self.adb, "-s", self.serial, "exec-out", "run-as", PACKAGE, *map(shlex.quote, command)],
                            check=True, stdout=handle,
                        )
                if not partial.stat().st_size:
                    raise RuntimeError(f"The recording file {name} could not be read.")
                if archive:
                    try:
                        with ZipFile(partial) as bundle:
                            if "manifest.json" not in bundle.namelist():
                                raise RuntimeError(f"The recording archive {name} has no manifest.")
                    except BadZipFile as error:
                        raise RuntimeError(f"The recording archive {name} could not be read as a ZIP.") from error
                partial.replace(output)
                outputs.append(output)
            finally:
                partial.unlink(missing_ok=True)
        return outputs

    def stream_drill_archive(self, session_id: str, output) -> None:
        opened = self.evaluate(f"JSON.parse(NativeApp.openDrillArchiveDownload({json.dumps(session_id)}))")
        if not opened.get("ok"):
            raise RuntimeError(opened.get("error") or "Could not open the recording archive.")
        try:
            while True:
                result = self.evaluate("JSON.parse(NativeApp.readDrillArchiveDownload())")
                if result.get("error"):
                    raise RuntimeError(result["error"])
                if result.get("done"):
                    break
                output.write(base64.b64decode(result["chunk"], validate=True))
        finally:
            self.evaluate("NativeApp.closeDrillArchiveDownload()")


def candidate_epoch_ms(audio: dict, candidate: dict) -> float | None:
    elapsed = candidate.get("timeElapsedRealtimeNs")
    start_elapsed = audio.get("startElapsedRealtimeNs")
    start_epoch = audio.get("startEpochMs")
    if not all(isinstance(value, (int, float)) for value in (elapsed, start_elapsed, start_epoch)):
        return None
    return start_epoch + (elapsed - start_elapsed) / 1_000_000


def run_until_empty(controller: Controller, args: argparse.Namespace) -> dict:
    options = {
        "profile": args.profile,
        "repetitions": args.repetitions,
        "intervalSeconds": args.interval,
        "exposureUs": args.exposure_us,
        "captureAudio": True,
    }
    accepted = controller.evaluate(f"TableTennisRobotStudio.automation.startDataset({json.dumps(options)})")
    print(json.dumps(accepted, indent=2))
    processed: set[tuple] = set()
    decisions: list[dict] = []
    consecutive_misfires = 0
    session_id = ""
    while True:
        status = controller.status()
        session_id = status.get("sessionId") or session_id
        now_ms = time.time() * 1000
        audio = status.get("nativeAudio") or {}
        candidates = [candidate_epoch_ms(audio, item) for item in audio.get("acousticImpactCandidates", [])]
        candidates = [value for value in candidates if value is not None]
        for event in status.get("recentBallEvents", []):
            key = (event.get("epochMs"), (event.get("detail") or {}).get("deliveredIndex"))
            event_ms = event.get("epochMs")
            if key in processed or not isinstance(event_ms, (int, float)) or now_ms < event_ms + args.decision_delay_ms:
                continue
            # Ignore launch/mechanism noise immediately around the serve event. A
            # normal table contact should occur in this deliberately wide window.
            hits = [value for value in candidates if event_ms + args.impact_min_ms <= value <= event_ms + args.impact_max_ms]
            misfire = not hits
            consecutive_misfires = consecutive_misfires + 1 if misfire else 0
            decision = {
                "eventEpochMs": event_ms,
                "deliveredIndex": key[1],
                "impactCandidateEpochMs": hits,
                "misfire": misfire,
                "consecutiveMisfires": consecutive_misfires,
                "impactWindowMs": [args.impact_min_ms, args.impact_max_ms],
            }
            decisions.append(decision)
            processed.add(key)
            print(json.dumps(decision), flush=True)
            if consecutive_misfires >= 3:
                controller.evaluate("TableTennisRobotStudio.automation.stopDataset('three-consecutive-acoustic-misfires')")
                break
        if consecutive_misfires >= 3:
            break
        if not status.get("captureRunning") and not status.get("captureStarting"):
            if status.get("dataset"):
                break
        time.sleep(args.poll_seconds)
    final = controller.status()
    final["hostMisfireDecisions"] = decisions
    final["sessionId"] = final.get("sessionId") or session_id
    return final


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "connect", "run", "stop", "download",
                                           "drill-start", "drill-status", "drill-stop", "drill-download"))
    parser.add_argument("--adb", default=ADB_DEFAULT)
    parser.add_argument("--serial", default="", help="ADB serial; omitted means auto-discover wireless debugging")
    parser.add_argument("--apk", type=Path, default=APK_DEFAULT)
    parser.add_argument("--no-install", action="store_true", help="use the app already installed on the phone")
    parser.add_argument("--output", type=Path, default=Path("artifacts/live-ball-experiments/2026-11-15-main4k-extended"))
    parser.add_argument("--session-id", default="")
    parser.add_argument("--profile", choices=("fast-heavy", "balanced"), default="fast-heavy")
    parser.add_argument("--video-profile", choices=("720p240", "4k30"), default="720p240")
    parser.add_argument("--streams", nargs="+", choices=("video", "audio", "shots", "imu", "photo"),
                        default=("video", "audio", "shots", "imu", "photo"))
    parser.add_argument("--drill-id", help="Select a drill by ID before starting")
    parser.add_argument("--drill-source", choices=("builtin", "user"), default="builtin")
    parser.add_argument("--finite-sets", type=int, help="Stop automatically after this many drill loops")
    parser.add_argument("--capture-test-ms", type=int, help="Record for this long without connecting to Nova")
    parser.add_argument("--repetitions", type=int, default=20)
    parser.add_argument("--interval", type=float, default=1.25)
    parser.add_argument("--exposure-us", type=int, default=1000)
    parser.add_argument("--poll-seconds", type=float, default=.25)
    parser.add_argument("--decision-delay-ms", type=int, default=1100)
    parser.add_argument("--impact-min-ms", type=int, default=120)
    parser.add_argument("--impact-max-ms", type=int, default=900)
    args = parser.parse_args()

    serial = resolve_serial(args.adb, args.serial)
    print(json.dumps({"adbSerial": serial}), flush=True)
    if args.action in ("connect", "run") and not args.no_install:
        if not args.apk.is_file():
            raise RuntimeError(f"Debug APK is missing: {args.apk}. Build it before running the experiment.")
        subprocess.run([args.adb, "-s", serial, "install", "-r", str(args.apk)], check=True)
    controller = Controller(args.adb, serial)
    controller.connect()
    if args.action == "status":
        print(json.dumps(controller.status(), indent=2))
    elif args.action == "connect":
        print(json.dumps(controller.evaluate("TableTennisRobotStudio.automation.connectRobot()"), indent=2))
    elif args.action == "stop":
        print(json.dumps(controller.evaluate("TableTennisRobotStudio.automation.stopDataset('host-stop')"), indent=2))
    elif args.action == "drill-start":
        options = {
            "profile": args.video_profile,
            "streams": dict.fromkeys(args.streams, True),
            "drillId": args.drill_id,
            "drillSource": args.drill_source,
            "finiteSets": args.finite_sets,
            "captureOnly": args.capture_test_ms is not None,
            "durationMs": args.capture_test_ms,
        }
        status = controller.evaluate(f"TableTennisRobotStudio.automation.startDrillRecording({json.dumps(options)})")
        print(json.dumps(status, indent=2))
    elif args.action in ("drill-status", "drill-stop"):
        method = "drillRecordingStatus" if args.action == "drill-status" else "stopDrillRecording"
        print(json.dumps(controller.evaluate(f"TableTennisRobotStudio.automation.{method}()"), indent=2))
    elif args.action == "drill-download":
        status = controller.evaluate("TableTennisRobotStudio.automation.drillRecordingStatus()")
        session_id = args.session_id or (status.get("last") or {}).get("id")
        if not session_id:
            raise SystemExit("No finalized drill recording is available. Wait for it to finish or pass --session-id.")
        if status.get("active") and status.get("id") == session_id:
            raise SystemExit("Wait for the active recording to finish before downloading.")
        files = controller.pull_drill_recording(session_id, args.output)
        print(json.dumps({"sessionId": session_id, "files": [str(path) for path in files]}, indent=2))
    elif args.action == "download":
        session_id = args.session_id or controller.status().get("sessionId")
        if not session_id:
            raise SystemExit("No session ID is available; pass --session-id.")
        files = controller.pull_session(session_id, args.output)
        print(json.dumps({"sessionId": session_id, "files": [str(path) for path in files]}, indent=2))
    else:
        final = run_until_empty(controller, args)
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "host-run-summary.json").write_text(json.dumps(final, indent=2), encoding="utf-8")
        files = controller.pull_session(final["sessionId"], args.output)
        print(json.dumps({"sessionId": final["sessionId"], "files": [str(path) for path in files]}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
