#!/usr/bin/env python3
"""Automatically sweep Android Camera2 recording modes and applied exposure.

The tool controls the debug app through ADB/CDP without navigating its UI. Each
case records a short MP4 and a JSON sidecar containing the requested settings and
per-frame CaptureResult values. The final report ranks what the camera actually
applied; requested exposure values are never treated as ground truth.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

try:
    from control_live_experiment import APK_DEFAULT, ADB_DEFAULT, Controller, resolve_serial
except ModuleNotFoundError:  # Imported as tools.sweep_camera_settings by unit tests.
    from tools.control_live_experiment import APK_DEFAULT, ADB_DEFAULT, Controller, resolve_serial


ROOT = Path(__file__).resolve().parent.parent


def unique(values: Iterable[int]) -> list[int]:
    result: list[int] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def select_camera(metadata: dict[str, Any], camera_id: str = "") -> dict[str, Any]:
    cameras = [item for item in metadata.get("cameras", []) if isinstance(item, dict)]
    if camera_id:
        selected = next((item for item in cameras if str(item.get("cameraId")) == camera_id), None)
        if selected is None:
            raise RuntimeError(f"Camera ID {camera_id!r} is not present in Camera2 metadata")
        return selected
    selected = next((item for item in cameras if item.get("lensFacing") == "back"), None)
    if selected is None:
        raise RuntimeError("No back-facing Camera2 camera was reported")
    return selected


def _size_profiles(camera: dict[str, Any]) -> dict[tuple[int, int], dict[str, Any]]:
    return {
        (int(item["width"]), int(item["height"])): item
        for item in camera.get("videoOutputs", [])
        if isinstance(item, dict) and item.get("width") and item.get("height")
    }


def _ae_values(camera: dict[str, Any]) -> list[int]:
    bounds = camera.get("aeCompensationRange") or {}
    lower = min(0, int(bounds.get("lower", 0)))
    return unique([0, int(round(lower / 2)), lower])


def build_cases(camera: dict[str, Any], quick: bool = False) -> list[dict[str, Any]]:
    """Build a compact, capability-driven sweep for one Camera2 camera."""
    cases: list[dict[str, Any]] = []
    profiles = _size_profiles(camera)
    ae_values = _ae_values(camera)
    desired_normal = [(3840, 2160), (1920, 1080), (1280, 720)]
    for width, height in desired_normal:
        profile = profiles.get((width, height))
        if not profile:
            continue
        fps = max(1, int(math.floor(float(profile.get("maximumFps") or 30) + 1e-3)))
        values = [ae_values[-1]] if quick else ae_values
        for compensation in values:
            cases.append({
                "id": f"normal-{width}x{height}-{fps}fps-ae{compensation:+d}",
                "width": width, "height": height, "fps": fps,
                "highSpeed": False, "manual": False,
                "aeCompensation": compensation,
            })

    # Probe manual requests even on LIMITED devices. Lack of MANUAL_SENSOR means
    # the behaviour is not guaranteed, not that an empirical probe is useless.
    manual_size = (1920, 1080) if (1920, 1080) in profiles else next(iter(profiles), None)
    if manual_size:
        exposure_range = camera.get("exposureTimeRangeNs") or {}
        iso_range = camera.get("sensitivityIsoRange") or {}
        min_us = max(1, int(exposure_range.get("lower", 1)) // 1000)
        max_us = max(min_us, int(exposure_range.get("upper", 20_000_000)) // 1000)
        min_iso = max(1, int(iso_range.get("lower", 1)))
        max_iso = max(min_iso, int(iso_range.get("upper", 6400)))
        manual_pairs = [(1000, min(max_iso, 3200))] if quick else [
            (500, max_iso), (1000, max_iso), (2000, max_iso), (4000, max_iso),
            (6000, min(max_iso, 3200)), (8000, min(max_iso, 2400)),
        ]
        for exposure_us, iso in manual_pairs:
            exposure_us = max(min_us, min(max_us, exposure_us))
            iso = max(min_iso, min(max_iso, iso))
            cases.append({
                "id": f"manual-probe-{manual_size[0]}x{manual_size[1]}-{exposure_us}us-iso{iso}",
                "width": manual_size[0], "height": manual_size[1], "fps": 30,
                "highSpeed": False, "manual": True,
                "aeCompensation": None, "exposureTimeUs": exposure_us, "iso": iso,
                "manualSensorAdvertised": bool(camera.get("manualSensor")),
            })

    high_speed = [item for item in camera.get("highSpeedVideoProfiles", []) if isinstance(item, dict)]
    high_speed.sort(key=lambda item: (int(item.get("width", 0)) * int(item.get("height", 0))), reverse=True)
    for profile in high_speed[:1] if quick else high_speed:
        fixed = [item for item in profile.get("fpsRanges", []) if item.get("lower") == item.get("upper")]
        ranges = fixed or profile.get("fpsRanges", [])
        if not ranges:
            continue
        fps = max(int(item.get("upper", 0)) for item in ranges)
        values = [ae_values[-1]] if quick else ae_values
        for compensation in values:
            width, height = int(profile["width"]), int(profile["height"])
            cases.append({
                "id": f"high-speed-{width}x{height}-{fps}fps-ae{compensation:+d}",
                "width": width, "height": height, "fps": fps,
                "highSpeed": True, "manual": False,
                "aeCompensation": compensation,
            })
        if int(profile.get("width", 0)) == 1280 and int(profile.get("height", 0)) == 720:
            for exposure_us in (1000, 2000):
                cases.append({
                    "id": f"high-speed-manual-1280x720-{fps}fps-{exposure_us}us-iso4000",
                    "width": 1280, "height": 720, "fps": fps,
                    "highSpeed": True, "manual": True,
                    "aeCompensation": None, "exposureTimeUs": exposure_us, "iso": 4000,
                    "manualSensorAdvertised": bool(camera.get("manualSensor")),
                })
    return cases


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * fraction))))
    return ordered[index]


def summarize_case(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    metadata = payload.get("frameMetadata") or {}
    layout = metadata.get("layout") or []
    rows = metadata.get("frames") or []
    columns = {name: index for index, name in enumerate(layout)}

    def values(name: str) -> list[float]:
        index = columns.get(name)
        if index is None:
            return []
        return [float(row[index]) for row in rows if len(row) > index and isinstance(row[index], (int, float))]

    exposure_ns = values("exposureTimeNs")
    iso = values("iso")
    frame_ns = values("frameDurationNs")
    timestamps = values("sensorTimestampNs")
    intervals = [b - a for a, b in zip(timestamps, timestamps[1:]) if b > a]
    analysis = metadata.get("analysisFrames") or []
    analysis_layout = {name: index for index, name in enumerate(metadata.get("analysisLayout") or [])}

    def analysis_values(name: str) -> list[float]:
        index = analysis_layout.get(name)
        if index is None:
            return []
        return [float(row[index]) for row in analysis if len(row) > index and isinstance(row[index], (int, float))]

    requested = payload.get("requested") or {}
    requested_us = requested.get("exposureTimeUs")
    median_us = statistics.median(exposure_ns) / 1000 if exposure_ns else None
    requested_iso = requested.get("iso")
    median_iso = statistics.median(iso) if iso else None
    manual_result = "not-requested"
    if requested.get("manual"):
        exposure_matches = median_us is not None and requested_us and abs(median_us - requested_us) <= max(50, requested_us * .08)
        iso_matches = median_iso is not None and requested_iso and abs(median_iso - requested_iso) <= max(10, requested_iso * .08)
        manual_result = "applied" if exposure_matches and iso_matches else "ignored-or-clamped"
    encoded_mean_y: float | None = None
    video_path = path.with_suffix(".mp4")
    if video_path.is_file():
        try:
            measured = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(video_path), "-vf", "fps=2,signalstats,metadata=print:file=-", "-f", "null", "-"],
                check=True, capture_output=True, text=True,
            )
            samples = [
                float(line.split("=", 1)[1]) for line in measured.stdout.splitlines()
                if line.startswith("lavfi.signalstats.YAVG=")
            ]
            if samples:
                encoded_mean_y = statistics.median(samples)
        except (FileNotFoundError, subprocess.CalledProcessError, ValueError):
            pass
    sampled_fps = 1e9 / statistics.median(intervals) if intervals else None
    sampling_stride = 4 if requested.get("highSpeed") else 1
    brightness_value = encoded_mean_y if encoded_mean_y is not None else (statistics.median(analysis_values("meanY")) if analysis_values("meanY") else None)
    brightness_class = "unknown" if brightness_value is None else "very-dark" if brightness_value < 12 else "dark" if brightness_value < 25 else "dim" if brightness_value < 40 else "usable"
    return {
        "captureId": payload.get("captureId") or path.stem,
        "status": payload.get("status"),
        "error": payload.get("error"),
        "width": requested.get("width"), "height": requested.get("height"),
        "requestedFps": requested.get("fps"), "highSpeed": bool(requested.get("highSpeed")),
        "manual": bool(requested.get("manual")), "manualResult": manual_result,
        "aeCompensation": requested.get("aeCompensation"),
        "requestedExposureUs": requested_us, "requestedIso": requested_iso,
        "frameSamples": len(rows),
        "exposureUsMin": min(exposure_ns) / 1000 if exposure_ns else None,
        "exposureUsMedian": median_us,
        "exposureUsP95": percentile(exposure_ns, .95) / 1000 if exposure_ns else None,
        "isoMedian": median_iso,
        "frameDurationMsMedian": statistics.median(frame_ns) / 1e6 if frame_ns else None,
        "captureResultSamplingStride": sampling_stride,
        "sampledResultFps": sampled_fps,
        "estimatedCaptureFps": sampled_fps * sampling_stride if sampled_fps is not None else None,
        "meanYMedian": statistics.median(analysis_values("meanY")) if analysis_values("meanY") else None,
        "encodedMeanYMedian": encoded_mean_y,
        "brightnessClass": brightness_class,
        "clippedFractionP95": percentile(analysis_values("clippedFraction"), .95),
        "droppedMetadata": metadata.get("droppedFrames", 0),
        "sidecar": path.name,
    }


def write_summary(directory: Path) -> list[dict[str, Any]]:
    sidecars = sorted(path for path in directory.glob("camera-sweep-*.json") if path.name != "camera-sweep-summary.json")
    summaries = [summarize_case(path) for path in sidecars]
    summaries.sort(key=lambda item: (
        item.get("status") != "complete",
        item.get("exposureUsMedian") is None,
        item.get("exposureUsMedian") or float("inf"),
        -(item.get("meanYMedian") or 0),
    ))
    report = {
        "schema": "table-tennis-robot-studio/camera-settings-sweep-summary/v1",
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "directory": str(directory.resolve()),
        "rankingRule": "complete cases first, then lower median applied exposure; mean luminance breaks ties",
        "cases": summaries,
    }
    (directory / "camera-sweep-summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    columns = list(summaries[0]) if summaries else ["captureId", "status", "error"]
    with (directory / "camera-sweep-summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(summaries)
    return summaries


def pull_prefix(controller: Controller, prefix: str, destination: Path) -> list[Path]:
    listing = controller.adb_run("shell", "run-as", "studio.tabletennis.robot", "ls", "files/developer-captures").stdout.splitlines()
    names = sorted(name.strip() for name in listing if name.strip().startswith(prefix))
    destination.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    for name in names:
        output = destination / name
        with output.open("wb") as handle:
            subprocess.run(
                [controller.adb, "-s", controller.serial, "exec-out", "run-as", "studio.tabletennis.robot", "cat", f"files/developer-captures/{name}"],
                check=True, stdout=handle,
            )
        outputs.append(output)
    return outputs


def device_metadata(controller: Controller) -> dict[str, Any]:
    value = controller.evaluate("JSON.parse(NativeApp.getCameraMetadata())")
    if not isinstance(value, dict):
        raise RuntimeError("Native camera metadata did not return an object")
    return value


def wait_for_automation(controller: Controller, timeout_seconds: float = 30) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            ready = controller.evaluate(
                "typeof TableTennisRobotStudio === 'object' && "
                "typeof TableTennisRobotStudio.automation?.startCameraSweepCase === 'function' && "
                "typeof TableTennisRobotStudio.automation?.cameraSweepStatus === 'function'"
            )
            if ready:
                return
        except Exception as error:
            last_error = error
        time.sleep(.25)
    detail = f": {last_error}" if last_error else ""
    raise RuntimeError(f"The Android app did not expose the camera sweep automation API within {timeout_seconds:g} seconds{detail}")


def run_operation(controller: Controller, options: dict[str, Any], poll_seconds: float = .35) -> dict[str, Any]:
    """Start without holding CDP, then poll compact operation status."""
    encoded = json.dumps(options, separators=(",", ":"))
    accepted = controller.evaluate(f"TableTennisRobotStudio.automation.startCameraSweepCase({encoded})", await_promise=False)
    if not isinstance(accepted, dict) or not accepted.get("accepted") or not accepted.get("operationId"):
        raise RuntimeError(f"Camera operation was not accepted: {accepted!r}")
    operation_id = accepted["operationId"]
    try:
        while True:
            status = controller.evaluate(
                f"TableTennisRobotStudio.automation.cameraSweepStatus({json.dumps(operation_id)})",
                await_promise=False,
            )
            print(json.dumps({"operation":operation_id, "status":status.get("status"), "phase":status.get("phase")}), flush=True)
            if status.get("status") in {"complete", "error", "canceled"}:
                if status.get("result"):
                    return status["result"]
                if status.get("error"):
                    raise RuntimeError(status["error"])
                return status
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        controller.evaluate(
            f"TableTennisRobotStudio.automation.cancelCameraSweep({json.dumps(operation_id)})",
            await_promise=False,
        )
        raise


def print_plan(camera: dict[str, Any], cases: list[dict[str, Any]]) -> None:
    print(json.dumps({
        "cameraId": camera.get("cameraId"),
        "hardwareLevel": camera.get("hardwareLevel"),
        "manualSensorAdvertised": camera.get("manualSensor"),
        "aeCompensationRange": camera.get("aeCompensationRange"),
        "caseCount": len(cases),
        "cases": cases,
    }, indent=2))


def main() -> None:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run", "summarize"), nargs="?", default="run")
    parser.add_argument("--adb", default=ADB_DEFAULT)
    parser.add_argument("--serial", default="")
    parser.add_argument("--apk", type=Path, default=APK_DEFAULT)
    parser.add_argument("--no-install", action="store_true")
    parser.add_argument("--camera-id", default="")
    parser.add_argument("--metadata", type=Path, help="camera metadata JSON for an offline plan")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/camera-settings-sweeps" / timestamp)
    parser.add_argument("--duration-ms", type=int, default=1800)
    parser.add_argument("--settle-ms", type=int, default=900)
    parser.add_argument("--quick", action="store_true", help="one AE value per mode and one manual probe")
    parser.add_argument("--max-cases", type=int, default=0)
    parser.add_argument("--match", default="", help="run only case IDs containing this text")
    args = parser.parse_args()

    if args.action == "summarize":
        summaries = write_summary(args.output)
        print(json.dumps({"cases": len(summaries), "best": summaries[:3]}, indent=2))
        return

    controller: Controller | None = None
    if args.metadata:
        metadata = json.loads(args.metadata.read_text(encoding="utf-8"))
    else:
        serial = resolve_serial(args.adb, args.serial)
        if args.action == "run" and not args.no_install:
            if not args.apk.is_file():
                raise RuntimeError(f"Debug APK is missing: {args.apk}. Build it before running the sweep.")
            subprocess.run([args.adb, "-s", serial, "install", "-r", str(args.apk)], check=True)
        controller = Controller(args.adb, serial)
        controller.connect()
        wait_for_automation(controller)
        metadata = device_metadata(controller)
    camera = select_camera(metadata, args.camera_id)
    cases = build_cases(camera, quick=args.quick)
    if args.match:
        cases = [case for case in cases if args.match in case["id"]]
    if args.max_cases > 0:
        cases = cases[:args.max_cases]
    print_plan(camera, cases)
    if args.action == "plan":
        return
    if controller is None:
        raise RuntimeError("Running a sweep requires a connected Android device")

    prefix = f"camera-sweep-{timestamp}"
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "camera-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    run_results: list[dict[str, Any]] = []
    try:
        for index, case in enumerate(cases, 1):
            capture_id = f"{prefix}-{index:02d}-{case['id']}"
            options = {
                **case,
                "captureId": capture_id,
                "cameraId": str(camera.get("cameraId", "")),
                "durationMs": args.duration_ms,
                "settleMs": args.settle_ms,
            }
            print(json.dumps({"running": index, "of": len(cases), "captureId": capture_id}), flush=True)
            result = run_operation(controller, options)
            run_results.append(result if isinstance(result, dict) else {"captureId": capture_id, "result": result})
            print(json.dumps(run_results[-1], indent=2), flush=True)
    finally:
        files = pull_prefix(controller, prefix, args.output)
        (args.output / "host-run-results.json").write_text(json.dumps(run_results, indent=2), encoding="utf-8")
        print(json.dumps({"downloaded": [str(path) for path in files]}, indent=2), flush=True)
    summaries = write_summary(args.output)
    print(json.dumps({"summary": str(args.output / 'camera-sweep-summary.json'), "best": summaries[:5]}, indent=2))


if __name__ == "__main__":
    main()
