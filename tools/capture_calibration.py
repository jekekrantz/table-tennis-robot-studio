#!/usr/bin/env python3
"""Capture a Camera2 long-exposure proof or low-ISO calibration bracket."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from control_live_experiment import ADB_DEFAULT, PACKAGE, Controller, resolve_serial
    from sweep_camera_settings import device_metadata, select_camera, wait_for_automation
except ModuleNotFoundError:
    from tools.control_live_experiment import ADB_DEFAULT, PACKAGE, Controller, resolve_serial
    from tools.sweep_camera_settings import device_metadata, select_camera, wait_for_automation

ROOT = Path(__file__).resolve().parent.parent


def valid_probe(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    captures = data.get("operation", {}).get("captures", [])
    good = [item for item in captures if item.get("matchedTimestamp") and item.get("controlsApplied")
            and abs(int(item.get("appliedExposureTimeNs") or 0) - 100_000_000) <= 8_000_000
            and abs(int(item.get("appliedIso") or 0) - 100) <= 10]
    if data.get("operation", {}).get("status") != "complete" or not good:
        raise ValueError("Bracket capture requires a completed 100 ms / ISO 100 probe with matched JPEG and result timestamps.")
    return good[0]


def wait_for_capture(controller: Controller, operation_id: str, timeout_s: float = 150) -> dict[str, Any]:
    """Cancel on interrupt/deadline, then wait for cleanup so completed files can be pulled."""
    deadline = time.monotonic() + timeout_s
    cancel_deadline = None
    while True:
        try:
            status = controller.evaluate(
                f"TableTennisRobotStudio.automation.calibrationCaptureStatus({json.dumps(operation_id)})",
                await_promise=False,
            )
            if not isinstance(status, dict) or status.get("status") == "unknown":
                raise RuntimeError(f"Calibration operation disappeared: {operation_id}")
            print(json.dumps({"operationId":operation_id, "status":status.get("status"),
                              "phase":status.get("phase"), "completed":status.get("completed"),
                              "total":status.get("total")}), flush=True)
            if status.get("status") in {"complete", "error", "canceled", "incomplete"}:
                return status
            now = time.monotonic()
            if cancel_deadline is not None and now >= cancel_deadline:
                # Preserve the latest completed-capture list even if native cleanup stalls.
                return {**status, "status":"incomplete", "error":"Cancellation cleanup timed out"}
            if now >= deadline and cancel_deadline is None:
                controller.evaluate(f"TableTennisRobotStudio.automation.cancelCalibrationCapture({json.dumps(operation_id)})", await_promise=False)
                cancel_deadline = now + 30
            time.sleep(.4)
        except KeyboardInterrupt:
            controller.evaluate(f"TableTennisRobotStudio.automation.cancelCalibrationCapture({json.dumps(operation_id)})", await_promise=False)
            if cancel_deadline is None:
                cancel_deadline = time.monotonic() + 30


def pull_still(controller: Controller, source_name: str, output: Path) -> None:
    with output.open("xb") as handle:
        subprocess.run([controller.adb, "-s", controller.serial, "exec-out", "run-as", PACKAGE,
                        "cat", f"files/developer-captures/{source_name}"], check=True, stdout=handle)


def capture_profile(camera: dict[str, Any], capture: dict[str, Any]) -> dict[str, Any]:
    applied = capture.get("appliedSettings", {})
    profile = {
        "cameraId":camera.get("cameraId"), "physicalCameraId":applied.get("physicalCameraId"),
        "width":capture.get("width"), "height":capture.get("height"),
        "sensorOrientationDeg":camera.get("sensorOrientationDeg"),
        "jpegOrientationDeg":applied.get("requestedStill", {}).get("jpegOrientationDeg"),
        "sessionType":applied.get("sessionType", "jpeg-still-only"),
        "focusDistanceDiopters":applied.get("focusDistanceDiopters"),
        "focalLengthMm":applied.get("focalLengthMm"), "activeArray":applied.get("activeArray"),
        "cropRegion":applied.get("cropRegion"), "zoomRatio":applied.get("zoomRatio"),
        "distortionCorrectionMode":applied.get("distortionCorrectionMode"),
        "rotateAndCrop":applied.get("rotateAndCrop"),
        "videoStabilizationMode":applied.get("videoStabilizationMode"),
        "opticalStabilizationMode":applied.get("opticalStabilizationMode"),
    }
    stable_json = json.dumps(profile, sort_keys=True, separators=(",", ":"))
    profile["configurationHash"] = hashlib.sha256(stable_json.encode("utf-8")).hexdigest()
    return profile


def sift_sanity(captures: list[dict[str, Any]], directory: Path, width: int = 1024) -> dict[str, Any]:
    """Detect obvious view changes; keypoint residuals are diagnostic, not stripe accuracy."""
    import cv2
    import numpy as np

    detector = cv2.SIFT_create(nfeatures=2500)
    reference = None
    rows = []
    for capture in captures:
        image = cv2.imread(str(directory / capture["localFile"]), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
        if image is None:
            return {"status":"unavailable", "reason":"jpeg-decode-failed", "captures":rows}
        height = round(image.shape[0] * width / image.shape[1])
        image = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
        keys, desc = detector.detectAndCompute(image, None)
        if desc is None or len(keys) < 30:
            return {"status":"unavailable", "reason":"insufficient-features", "captures":rows}
        if reference is None:
            reference = (keys, desc, height)
            continue
        rkeys, rdesc, rheight = reference
        if height != rheight:
            return {"status":"retry-required", "reason":"image-dimensions-changed", "captures":rows}
        matches = [pair[0] for pair in cv2.BFMatcher().knnMatch(rdesc, desc, k=2)
                   if len(pair) == 2 and pair[0].distance < .7 * pair[1].distance]
        if len(matches) < 30:
            return {"status":"unavailable", "reason":"insufficient-matches", "captures":rows}
        source = np.float32([rkeys[m.queryIdx].pt for m in matches])
        target = np.float32([keys[m.trainIdx].pt for m in matches])
        transform, mask = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC, ransacReprojThreshold=2)
        if transform is None or int(mask.sum()) < 30:
            return {"status":"unavailable", "reason":"insufficient-inliers", "captures":rows}
        valid = mask.ravel().astype(bool)
        residuals = np.linalg.norm(source @ transform[:,:2].T + transform[:,2] - target, axis=1)[valid]
        corners = np.float64([[0,0], [width-1,0], [0,height-1], [width-1,height-1]])
        displacement = float(np.max(np.linalg.norm(corners @ transform[:,:2].T + transform[:,2] - corners, axis=1)))
        tiles = {(min(3, int(x * 4 / width)), min(2, int(y * 3 / height))) for x,y in source[valid]}
        rows.append({"captureId":capture["captureId"], "inliers":int(valid.sum()), "tilesOf12":len(tiles),
                     "maxCornerDisplacementPx":displacement, "p95ResidualPx":float(np.percentile(residuals,95)),
                     "similarity":transform.tolist()})
    if not rows:
        return {"status":"unavailable", "reason":"need-at-least-two-images", "captures":rows}
    status = "pass"
    if any(row["tilesOf12"] < 4 for row in rows):
        status = "unavailable"
    elif any(row["maxCornerDisplacementPx"] > width * .005 for row in rows):
        status = "retry-required"
    return {"status":status, "width":width, "maxCornerDisplacementLimitPx":width*.005,
            "note":"Prototype motion sanity check; SIFT residuals are not a subpixel accuracy gate.", "captures":rows}


def run(args: argparse.Namespace) -> dict[str, Any]:
    if args.action == "bracket":
        valid_probe(args.probe)
    serial = resolve_serial(args.adb, args.serial)
    controller = Controller(args.adb, serial, args.cdp_port)
    controller.connect()
    wait_for_automation(controller)
    metadata = device_metadata(controller)
    camera = select_camera(metadata, args.camera_id)
    operation_id = args.operation_id or f"calibration-{args.action}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    accepted = controller.evaluate(
        "TableTennisRobotStudio.automation.startCalibrationCapture(" +
        json.dumps({"mode":args.action, "cameraId":str(camera.get("cameraId")), "operationId":operation_id, "timeBudgetMs":round(args.time_budget * 1000)}) + ")",
        await_promise=False,
    )
    if not isinstance(accepted, dict) or not accepted.get("accepted"):
        raise RuntimeError(f"Calibration capture was not accepted: {accepted!r}")
    status = wait_for_capture(controller, operation_id)
    args.output.mkdir(parents=True, exist_ok=True)
    records = []
    for capture in status.get("captures", []):
        capture["captureProfile"] = capture_profile(camera, capture)
        source_name = capture.get("sourceName")
        if not source_name:
            continue
        destination = args.output / source_name
        pull_still(controller, source_name, destination)
        records.append({**capture, "localFile":destination.name, "localBytes":destination.stat().st_size})
    motion_file = None
    if status.get("motionSourceName"):
        motion_file = args.output / status["motionSourceName"]
        pull_still(controller, status["motionSourceName"], motion_file)
    sanity = {"imu":status.get("motion"), "sift":sift_sanity(records, args.output) if args.action == "bracket" else {"status":"not-applicable"}}
    sidecar = {"schema":"table-tennis-robot-studio/calibration-capture/v1",
               "requestedAt":datetime.now(timezone.utc).isoformat(), "action":args.action,
               "operation":{"operationId":operation_id, "status":status.get("status"),
                            "phase":status.get("phase"), "error":status.get("error"), "captures":records,
                            "timeBudgetMs":status.get("timeBudgetMs"), "captureBudgetMs":status.get("captureBudgetMs"),
                            "actualDurationMs":status.get("actualDurationMs"), "incompleteReason":status.get("incompleteReason"),
                            "cleanupErrors":status.get("cleanupErrors")},
               "camera":camera, "sanityChecks":sanity, "motionFile":motion_file.name if motion_file else None, "exposureSelection":status.get("exposureSelection"),
               "requested":{"sessionType":"jpeg-still-only", "mode":args.action,
                            "exposuresNs":[capture.get("requestedExposureTimeNs") for capture in records],
                            "iso":[capture.get("requestedIso") for capture in records],
                            "focusDistanceDiopters":[capture.get("requestedFocusDistanceDiopters") for capture in records],
                            "whiteBalance":"metered AWB locked for each still where supported"},
               "probeReference":str(args.probe) if args.action == "bracket" else None}
    sidecar_path = args.output / f"{operation_id}.json"
    with sidecar_path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(sidecar, indent=2))
    passed = bool(sanity["imu"] and sanity["imu"].get("stable")) and (args.action == "probe" or sanity["sift"]["status"] == "pass")
    return {"sidecar":str(sidecar_path), "status":status.get("status"), "captures":len(records),
            "cameraId":camera.get("cameraId"), "sanityPassed":passed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("probe", "bracket"))
    parser.add_argument("--adb", default=ADB_DEFAULT)
    parser.add_argument("--serial", default="")
    parser.add_argument("--cdp-port", type=int, default=9222)
    parser.add_argument("--camera-id", default="")
    parser.add_argument("--operation-id", default="")
    parser.add_argument("--time-budget", type=float, default=12, help="total soft budget in seconds (4–30); capture target is 45%%")
    parser.add_argument("--probe", type=Path, help="completed probe sidecar; required for bracket")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/camera-pipeline" / datetime.now().strftime("%Y%m%d-%H%M%S"))
    args = parser.parse_args()
    if not 4 <= args.time_budget <= 30:
        parser.error("--time-budget must be 4–30 seconds")
    if args.action == "bracket" and not args.probe:
        parser.error("bracket requires --probe from a successful probe action")
    result = run(args)
    print(json.dumps(result, indent=2))
    if result["status"] != "complete" or not result["sanityPassed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
