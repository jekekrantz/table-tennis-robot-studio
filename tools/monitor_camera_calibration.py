#!/usr/bin/env python3
"""Guided rear-camera calibration against a cylindrical monitor."""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import tkinter as tk

import cv2
import numpy as np
from PIL import Image, ImageTk

from capture_calibration import capture_profile
from control_live_experiment import ADB_DEFAULT, ROOT, Controller, resolve_serial
from sweep_camera_settings import select_camera


MODES = ("full-res", "720p240")



def display_info():
    try:
        lines = subprocess.check_output(["xrandr", "--prop"], text=True).splitlines()
        connected = [i for i, line in enumerate(lines) if " connected " in line]
        index = next((i for i in connected if " connected primary " in lines[i]), connected[0])
        header = lines[index]
        geometry = re.search(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", header)
        physical = re.search(r"(\d+)mm x (\d+)mm", header)
        edid = []
        for i in range(index + 1, len(lines)):
            if lines[i].strip() == "EDID:":
                for line in lines[i+1:]:
                    if not re.fullmatch(r"[0-9a-fA-F]{32}", line.strip()):
                        break
                    edid.append(line.strip())
                break
            if not lines[i].startswith((" ", "\t")):
                break
        blob = bytes.fromhex("".join(edid))
        name = next((blob[i+5:i+18].decode("ascii", "replace").strip()
                     for i in range(54, 126, 18) if blob[i:i+5] == b"\0\0\0\xfc\0"), None)
        return {"name": name, "geometry": list(map(int, geometry.groups())),
                "mm": list(map(int, physical.groups())) if physical else None}
    except (OSError, subprocess.SubprocessError, IndexError, AttributeError):
        return {}


def surface_points(pixels, size, mm, radius):
    s, y = (((pixels + .5) / size - .5) * np.asarray(mm)).T
    if radius == 0:
        return np.float32(np.column_stack((s, y, np.zeros_like(s))))
    theta = s / radius
    return np.float32(np.column_stack((radius*np.sin(theta), y, -2*radius*np.sin(theta/2)**2)))


PATTERN_LAYOUTS = [(0.069, 0., 0.)] + [
    (scale, dx, dy)
    for scale in (.069, .080, .094)
    for dx in (0., 1/3, -1/3)
    for dy in (0., 1/3, -1/3)
    if (scale, dx, dy) != (.069, 0., 0.)
]


class Pattern:
    def __init__(self, size, mm, radius, variant):
        self.size = size
        self.radius = radius
        w, h = size
        self.dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
        parameters = cv2.aruco.DetectorParameters()
        parameters.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        self.detector = cv2.aruco.ArucoDetector(self.dictionary, parameters)
        self._image = None
        self.corners = {}
        self.display_pixels = {}
        scale, dx, dy = PATTERN_LAYOUTS[variant]
        tile = self.tile = max(21, round(h * scale/7)*7)
        pitch = round(tile * 1.67)
        xs = range(pitch//2+round(pitch*dx), w-pitch//3, pitch)
        ys = range(pitch//2+round(pitch*dy), h-pitch//3, pitch)
        for x, y in ((x, y) for y in ys for x in xs):
            if min(x, y) < 6 or x+tile > w-6 or y+tile > h-6 or len(self.corners) >= 250:
                continue
            marker_id = len(self.corners)
            # The light/dark boundary is halfway between adjacent pixel centers.
            corners = np.float64([[x,y], [x+tile,y], [x+tile,y+tile], [x,y+tile]]) - .5
            self.display_pixels[marker_id] = corners
            self.corners[marker_id] = surface_points(corners, size, mm, radius)

    @property
    def image(self):
        if self._image is None:
            width, height = self.size
            self._image = np.full((height,width),220,np.uint8)
            for key, corners in self.display_pixels.items():
                x,y = np.int32(corners[0]+.5)
                self._image[y:y+self.tile,x:x+self.tile] = self.dictionary.generateImageMarker(key,self.tile)
        return self._image

    def detect(self, gray):
        corners, ids, _ = self.detector.detectMarkers(gray)
        if ids is None:
            return {}
        return {int(i): c.reshape(4, 2) for i, c in zip(ids.ravel(), corners) if i in self.corners}


def banding(gray, markers):
    # Compare row medians inside nearly uniform white cells only. Reject
    # strongly banded bursts via agreement as well as this local score.
    samples = []
    for p in list(markers.values())[:20]:
        to_patch = cv2.getPerspectiveTransform(p, np.float32([[0,0],[69,0],[69,69],[0,69]]))
        patch = cv2.warpPerspective(gray, to_patch, (70,70))
        for y in range(1,6):
            for x in range(1,6):
                cell = patch[y*10+2:y*10+8, x*10+2:x*10+8]
                if np.median(cell) > 150:
                    samples.append(float(np.ptp(np.median(cell, axis=1))))
    return float(np.median(samples)) if samples else 0.


def analyze_burst(images, pattern):
    rows = []
    for gray in images:
        points = pattern.detect(gray)
        if len(points) >= 8:
            bands = banding(gray, points)
            if bands <= 18:
                rows.append((gray, points, bands))
    if not rows:
        raise ValueError("Too few clean markers. Check focus, reflections and framing, then retry.")
    reference, points, _ = max(rows, key=lambda row: (len(row[1]), -row[2]))
    aligned = []
    for gray, found, _ in rows:
        shared = sorted(points.keys() & found.keys())
        if len(shared) >= 8:
            shift = np.linalg.norm(np.vstack([points[i]-found[i] for i in shared]), axis=1)
            if np.percentile(shift, 90) < .55:
                aligned.append(gray)
    if len(aligned) >= 2:
        fused = np.median(np.stack(aligned), axis=0).astype(np.uint8)
        fused_points = pattern.detect(fused)
        shared = sorted(points.keys() & fused_points.keys())
        if len(fused_points) >= len(points) and len(shared) >= 8:
            displacement = np.vstack([points[i]-fused_points[i] for i in shared])
            if np.percentile(np.linalg.norm(displacement, axis=1), 90) < .55:
                reference, points = fused, fused_points
    ids = sorted(points)
    objects = np.vstack([pattern.corners[i] for i in ids])
    pixels = np.vstack([points[i] for i in ids])
    preview = cv2.cvtColor(cv2.resize(reference, (480, round(reference.shape[0]*480/reference.shape[1]))), cv2.COLOR_GRAY2RGB)
    for pixel in pixels * (480/reference.shape[1]):
        cv2.circle(preview, tuple(np.rint(pixel).astype(int)), 2, (71,240,150), -1)
    return {"object": objects, "image": pixels, "size": reference.shape[::-1],
            "cleanFrames": len(rows), "alignedFrames": len(aligned), "preview": preview,
            "displayPixels": np.vstack([pattern.display_pixels[i] for i in ids])}


def coverage_bins(points, size, divisions=8):
    normalized = points / (np.asarray(size)-1)
    inside = np.all((normalized >= 0) & (normalized < 1), axis=1)
    return set(map(tuple, (normalized[inside]*divisions).astype(int)))


def choose_pattern(patterns, results, accumulated, pose, tried):
    projections = []
    for mode, recent in results.items():
        size = recent["size"]
        width, height = size
        # Estimate the display-to-image mapping in 720-pixel-height units.
        # This is for pattern selection; the solver uses cylindrical 3D points.
        scale = 720/height
        transform, inliers = cv2.findHomography(recent["displayPixels"],recent["image"]*scale,cv2.RANSAC,5.)
        if transform is None or int(inliers.sum()) < 24:
            continue
        global_bins = set()
        local_bins = set()
        for view in accumulated[mode]:
            global_bins.update(coverage_bins(view["image"],size,12))
            if view["pose"] == pose:
                local_bins.update(coverage_bins(view["image"],size,20))
        projections.append((size,scale,transform,global_bins,local_bins))
    best = None
    for index, pattern in enumerate(patterns):
        if index in tried:
            continue
        corners = np.float32(list(pattern.display_pixels.values()))
        score = 0.
        for size,scale,transform,global_bins,local_bins in projections:
            width,height = size
            projected = cv2.perspectiveTransform(corners.reshape(-1,1,2),transform).reshape(-1,4,2)/scale
            inside = np.all((projected >= 10/scale) & (projected < [width-10/scale,height-10/scale]),axis=(1,2))
            min_side = np.linalg.norm(projected-np.roll(projected,1,axis=1),axis=2).min(axis=1)
            usable = projected[inside & (min_side*scale >= 20)]
            if len(usable) < 8:
                continue
            points = usable.reshape(-1,2)
            new_global = coverage_bins(points,size,12)-global_bins
            new_local = coverage_bins(points,size,20)-local_bins
            edges = sum(min(x,y,11-x,11-y) <= 1 for x,y in new_global)
            score += len(new_global) + 1.4*edges + .24*len(new_local)
        if best is None or score > best[0]:
            best = score,index
    return best


def video_frames(path):
    stream = cv2.VideoCapture(str(path))
    stream.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)
    try:
        fps = stream.get(cv2.CAP_PROP_FPS)
        if not 228 <= fps <= 252:
            raise ValueError(f"Expected 240 fps video. The recording reports {fps:g} fps.")
        total = int(stream.get(cv2.CAP_PROP_FRAME_COUNT))
        targets = set(np.linspace(total*.25, total*.85, 7).astype(int))
        for index in range(max(targets)+1):
            if not stream.grab():
                break
            if index in targets:
                ok, frame = stream.retrieve()
                if ok:
                    if frame.shape[:2] != (720,1280):
                        raise ValueError(f"Expected landscape 1280 × 720 video, got {frame.shape[1::-1]}.")
                    yield cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    finally:
        stream.release()


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False)+"\n")
    temporary.replace(path)


def fit(views, initial=None):
    size = tuple(views[0]["size"])
    w, h = size
    if initial is None:
        initial = np.float64([[w,0,(w-1)/2],[0,w,(h-1)/2],[0,0,1]])
    result = cv2.calibrateCamera(
        [v["object"] for v in views], [v["image"] for v in views], size,
        initial.copy(), None, flags=cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_K3,
        criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, 1e-8))
    rms, matrix, distortion, rotations, _ = result
    if not np.isfinite(matrix).all() or not np.isfinite(distortion).all() or not np.isfinite(rms):
        raise ValueError("Camera fit is unstable. Capture more tilted views.")
    return rms, matrix, distortion, rotations


def quality(views, target, initial):
    # A whole physical position stays out of training, including all patterns at that position.
    groups = sorted({v["pose"] for v in views})
    if len(groups) < 3:
        return None
    rms, matrix, dist, rotations = fit(views, initial)
    if len(groups) == 3:
        return {"cameraMatrix":matrix.tolist(), "distortionOpenCV":dist.ravel().tolist(),
                "imageSize":list(views[0]["size"]), "fitRmsPx":float(rms), "targetRmsPx":target,
                "meetsTarget":False, "status":"provisional; capture another distinct position to validate"}
    size = np.asarray(views[0]["size"])
    pixels = np.vstack([v["image"] for v in views])
    normalized = pixels / (size-1)
    zones = np.minimum(2, np.maximum(0, np.int32(normalized*3)))
    occupied = len(set(map(tuple, zones)))
    edge = np.sum(np.column_stack((normalized[:,0]<.10, normalized[:,0]>.90,
                                  normalized[:,1]<.10, normalized[:,1]>.90)), axis=0)
    normals = [cv2.Rodrigues(r)[0][:,2] for r in rotations]
    spread = np.degrees(max(np.arccos(np.clip(a @ b,-1,1)) for a in normals for b in normals))
    grid = np.float64([(x,y) for y in np.linspace(.03,.97,7) for x in np.linspace(.03,.97,9)]) * (size-1)
    reference = cv2.undistortPoints(grid, matrix, dist, P=matrix)
    by_pose, drift = [], []
    for group in groups:
        _, k, d, _ = fit([v for v in views if v["pose"] != group], matrix)
        shifts = cv2.undistortPoints(grid, k, d, P=matrix)-reference
        drift.append(float(np.percentile(np.linalg.norm(shifts, axis=2), 95)))
        errors = []
        for v in (v for v in views if v["pose"] == group):
            # Hold out whole markers when estimating the evaluation pose.
            train = (np.arange(len(v["object"]))//4) % 2 == 0
            ok, r, t = cv2.solvePnP(v["object"][train], v["image"][train], k, d, flags=cv2.SOLVEPNP_SQPNP)
            if not ok:
                raise ValueError("Could not estimate a held-out pose.")
            r,t = cv2.solvePnPRefineLM(v["object"][train], v["image"][train], k,d,r,t)
            predicted = cv2.projectPoints(v["object"][~train],r,t,k,d)[0].reshape(-1,2)
            errors.extend(np.linalg.norm(predicted-v["image"][~train],axis=1))
        by_pose.append({"pose":group, "rmsPx":float(np.sqrt(np.mean(np.square(errors)))), "corners":len(errors)})
    held = max(item["rmsPx"] for item in by_pose)
    stable = max(drift)
    passed = held <= target and stable <= max(1., 2*target) and occupied == 9 and min(edge) >= 8 and spread >= 20
    return {"cameraMatrix":matrix.tolist(), "distortionOpenCV":dist.ravel().tolist(),
            "imageSize":size.tolist(), "pixelOrigin":"top-left pixel center (0,0)", "fitRmsPx":float(rms), "worstHeldOutRmsPx":held,
            "heldOutPoses":by_pose, "undistortionMapLeavePoseOutP95Px":stable,
            "occupiedImageZonesOf9":occupied, "edgeCornerCountsLTRB":edge.tolist(),
            "viewNormalSpreadDeg":float(spread), "targetRmsPx":target, "meetsTarget":bool(passed)}


def tracking_metadata(sidecar, focus):
    settings = sidecar["recordingState"]["appliedSettings"]
    if not settings.get("highSpeedRecording") or settings.get("fpsRange") != [240,240]:
        raise ValueError("Camera2 did not report the requested 240 fps mode.")
    if settings.get("focusDistanceDiopters") is None or abs(settings["focusDistanceDiopters"]-focus) > max(.05, focus*.05):
        raise ValueError("The tracking stream did not apply the requested focus.")
    if not settings.get("cropRegion"):
        raise ValueError("Camera2 did not report the tracking crop.")
    frames = sidecar["frameMetadata"]
    layout = frames["layout"]
    ts, duration = (layout.index(k) for k in ("sensorTimestampNs", "frameDurationNs"))
    times = np.array([row[ts] for row in frames["frames"] if row[duration] and row[duration] < 10_000_000])
    stride = frames.get("captureResultSamplingStride", 4)
    hz = float(1e9*stride/np.median(np.diff(times))) if len(times) >= 4 else 0.
    if not 228 <= hz <= 252:
        raise ValueError(f"Sensor timestamps did not confirm 240 fps ({hz:.1f} fps).")
    return {**settings, "measuredSensorFps":hz}


def signature(profile):
    keys = ("cameraId", "physicalCameraId", "focalLengthMm", "cropRegion", "zoomRatio",
            "distortionCorrectionMode", "rotateAndCrop", "videoStabilizationMode", "opticalStabilizationMode")
    return tuple(profile.get(key) for key in keys)


PACKAGE = "studio.monitorcalibration"
APK = ROOT / "android/monitor-calibration/build/outputs/apk/debug/monitor-calibration-debug.apk"


class MonitorController(Controller):
    activity = PACKAGE + "/studio.tabletennis.robot.MonitorCalibrationActivity"
    process = PACKAGE


def upright_preview(image, pattern):
    """Normalize PixelCopy frames to the landscape orientation shown on the phone.

    Some Android builds rotate the preview at composition time, leaving
    PixelCopy's underlying buffer sideways and scaled to the landscape size.
    Marker corners give us the target's horizontal direction in that buffer.
    """
    markers = pattern.detect(image)
    if len(markers) < 5:
        return image, markers
    horizontal = np.median([corners[1]-corners[0] for corners in markers.values()],axis=0)
    quarter_turns = int(np.rint(np.arctan2(horizontal[1],horizontal[0]) / (np.pi/2))) % 4
    rotations = {1:cv2.ROTATE_90_COUNTERCLOCKWISE,2:cv2.ROTATE_180,3:cv2.ROTATE_90_CLOCKWISE}
    if quarter_turns:
        image = cv2.resize(cv2.rotate(image,rotations[quarter_turns]),image.shape[::-1],interpolation=cv2.INTER_LINEAR)
        markers = pattern.detect(image)
    return image, markers


class Capture:
    def __init__(self, args):
        self.args = args
        self.controller = None
        self.focus = args.photo_focus

    def connect(self):
        args = self.args
        serial = resolve_serial(args.adb, args.serial)
        self.close()
        c = self.controller = MonitorController(args.adb, serial, args.cdp_port)
        installed = subprocess.run([c.adb,"-s",serial,"shell","pm","path",PACKAGE],
                                   capture_output=True,text=True,timeout=10)
        if args.install or not installed.stdout.startswith("package:"):
            apk = args.install or APK
            if not apk.is_file():
                raise RuntimeError("Build the standalone companion with android/gradlew -p android :monitor-calibration:assembleDebug.")
            c.adb_run("install", "-r", str(apk))
        c.connect()
        for _ in range(60):
            if c.evaluate("typeof window.cameraCommand === 'function'"):
                break
            time.sleep(.15)
        else:
            raise RuntimeError("The Monitor Camera Calibration companion did not start.")
        self.camera = select_camera(self.read("metadata"), args.camera_id)
        self.open_preview()
        self.preview_settings = (self.read("state").get("appliedSettings") or {})
        return self.camera

    def command(self, method, *args):
        values = [str(time.time_ns()),method,*args]
        return self.controller.evaluate("cameraCommand(..." + json.dumps(values) + ")")

    def read(self, method, *args):
        values = ",".join(json.dumps(value) for value in args)
        return self.controller.evaluate(f"JSON.parse(MonitorCamera.{method}({values}))")

    def open_preview(self):
        self.command("open", str(self.camera["cameraId"]))

    def status(self, title, description):
        values = ",".join(json.dumps(value) for value in (title,description))
        self.controller.evaluate(f"MonitorCamera.status({values})")

    def overlay(self, image):
        payload = ""
        if image is not None:
            ok, encoded = cv2.imencode(".png",image)
            if ok:
                payload = "data:image/png;base64," + base64.b64encode(encoded).decode("ascii")
        self.controller.evaluate("MonitorCamera.overlay(" + json.dumps(payload) + ")")

    def preview(self, pattern, status=None, overlay=None):
        if status is not None:
            self.status(*status)
            self.overlay(overlay)
        result = self.command("frame")
        if not result["image"]:
            return None
        raw = np.frombuffer(base64.b64decode(result["image"]), np.uint8)
        image = cv2.imdecode(raw, cv2.IMREAD_GRAYSCALE)
        if image is None:
            return None
        return upright_preview(image,pattern)

    def close(self):
        c = self.controller
        if c is None or not c.socket:
            return
        try:
            self.command("close")
        finally:
            c.socket.close()
            self.controller = None
            c.adb_run("forward", "--remove", f"tcp:{c.cdp_port}")

    def pull(self, name, folder):
        if Path(name).name != name:
            raise ValueError("Invalid capture filename.")
        path = folder / name
        c = self.controller
        with path.open("wb") as handle:
            subprocess.run([c.adb, "-s", c.serial, "exec-out", "run-as", PACKAGE,
                            "cat", f"files/developer-captures/{name}"], stdout=handle, check=True, timeout=25)
        c.evaluate("MonitorCamera.delete(" + json.dumps(name) + ")")
        return path

    def still(self, pattern, prefix, folder):
        self.command("lock", False)
        time.sleep(.25)
        self.command("lock", True)
        metered = self.read("state").get("appliedSettings") or {}
        focus = self.focus if self.focus is not None else metered.get("focusDistanceDiopters")
        if focus is None:
            raise ValueError("The camera did not report focus.")
        iso_range = self.camera.get("sensitivityIsoRange") or {}
        iso = max(100, iso_range.get("lower",100))
        middle = (metered.get("exposureTimeNs") or 16_667_000) * (metered.get("iso") or iso) / iso
        rows = []
        try:
            for index, scale in enumerate((1.,1.,.55)):
                exposure = round(np.clip(middle*scale, 3_000_000, 100_000_000))
                if exposure >= 16_667_000:
                    exposure = max(16_667_000, round(exposure/16_667_000)*16_667_000)
                row = self.command("photo", f"{prefix}-{index}", json.dumps({
                    "unrotated":True, "exposureTimeNs":exposure, "iso":iso, "focusDistanceDiopters":focus}))
                applied = row["appliedSettings"]
                if row["imageTimestampNs"] != applied["sensorTimestampNs"]:
                    raise ValueError("Camera2 JPEG/result timestamps did not match.")
                if abs(applied["focusDistanceDiopters"]-focus) > max(.05, focus*.05):
                    raise ValueError("The still camera did not apply the requested focus.")
                rows.append(row)
        finally:
            self.command("lock", False)
        write_json(folder / "still-operation.json", rows)
        images = [cv2.imread(str(self.pull(r["sourceName"],folder)), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
                  for r in rows]
        result = analyze_burst((frame for frame in images if frame is not None), pattern)
        result["profile"] = capture_profile(self.camera, rows[0])
        result["availableJpegSizes"] = self.camera.get("jpegSizes")
        self.focus = rows[0]["appliedSettings"]["focusDistanceDiopters"]
        return result

    def tracking(self, pattern, prefix, folder):
        focus = self.focus if self.args.video_focus is None else self.args.video_focus
        case = {"enabled":True, "width":1280, "height":720, "fps":240, "highSpeed":True, "manual":True,
                "exposureTimeUs":self.args.video_exposure_us, "iso":self.args.video_iso, "focusDistanceDiopters":focus}
        self.command("close")
        record = {"requested":case}
        try:
            configured = self.read("configure",json.dumps(case))
            if configured.get("error"):
                raise ValueError(configured["error"])
            self.open_preview()
            time.sleep(.4)
            self.command("record",prefix)
            time.sleep(.85)
            record["recordingState"] = self.read("state")
            record["recordingStopped"] = self.command("stop")
            record["frameMetadata"] = self.read("frames")
        finally:
            self.command("close")
            self.read("configure",json.dumps({"enabled":False}))
            self.open_preview()
        write_json(folder / f"{prefix}.json",record)
        profile = tracking_metadata(record,focus)
        name = record["recordingStopped"]["url"].rsplit("/",1)[-1]
        data = analyze_burst(video_frames(self.pull(name,folder)), pattern)
        data["profile"] = profile
        return data

    def pair(self, pattern, folder, notify):
        folder.mkdir()
        stem = f"monitor-{time.time_ns()}"
        results, errors = {}, {}
        for name, collect in zip(MODES, (self.still, self.tracking)):
            if name == "720p240" and self.focus is None and self.args.video_focus is None:
                errors[name] = "Tracking needs a fixed focus. Capture a sharp still first or use --video-focus."
                break
            notify(f"Capturing {name}. Please keep the tripod still.")
            try:
                results[name] = collect(pattern, stem+"-"+name, folder)
            except (ValueError, RuntimeError, OSError, KeyError, cv2.error, subprocess.SubprocessError) as error:
                errors[name] = str(error)
        return results, errors


def calibration_bundle(observations, camera, display, args):
    report = {"schema":"monitor-camera-calibration/v1", "cameraId":camera["cameraId"],
              "display":display, "cameraMetadata":camera, "modes":{}}
    for name, views in observations.items():
        if not views:
            continue
        initial = None
        if name == "full-res":
            from camera_geometry import metadata_model
            try:
                factory = metadata_model(camera, views[0]["profile"])
                initial = np.asarray(factory["K"], dtype=float)
            except (ValueError, KeyError):
                pass
        try:
            solution = quality(views, getattr(args, "photo_target" if name == "full-res" else "video_target"), initial)
        except (cv2.error, ValueError) as error:
            solution = {"meetsTarget":False, "error":str(error)}
        report["modes"][name] = {"positions":len({v["pose"] for v in views}), "views":len(views),
                                 "imageSize":list(views[0]["size"]), "profile":views[0]["profile"], "solution":solution}
        if name == "full-res":
            report["modes"][name]["availableJpegSizes"] = views[0]["availableJpegSizes"]
    photo = report["modes"].get("full-res", {}).get("solution")
    video = report["modes"].get("720p240", {}).get("solution")
    if all(s and "cameraMatrix" in s for s in (photo, video)):
        # Express the video viewport in ideal (undistorted) still-image pixels.
        # Actual distorted pixels should be mapped with both lens models.
        k_still, k_video = (np.asarray(s["cameraMatrix"]) for s in (photo, video))
        report["videoToStillUndistortedPixels"] = (k_still @ np.linalg.inv(k_video)).tolist()
    if args.radius_check:
        nominal = display["radiusMm"]
        for name, views in observations.items():
            solution = report["modes"].get(name, {}).get("solution") or {}
            if "worstHeldOutRmsPx" not in solution:
                continue
            k = np.asarray(solution["cameraMatrix"])
            d = np.asarray(solution["distortionOpenCV"])
            grid = np.float64([(x,y) for x in (.05,.5,.95) for y in (.05,.5,.95)]) * (np.asarray(views[0]["size"])-1)
            baseline = cv2.undistortPoints(grid,k,d,P=k)
            sensitivity = []
            for radius in args.radius_check:
                altered = []
                for view in views:
                    x,y,_ = view["object"].T
                    arc = np.arcsin(np.clip(x/nominal,-1,1))*nominal
                    theta = arc/radius
                    objects = np.float32(np.column_stack((radius*np.sin(theta), y, -2*radius*np.sin(theta/2)**2)))
                    altered.append({**view,"object":objects})
                try:
                    _, alternative_k, alternative_d, _ = fit(altered,k)
                    mapped = cv2.undistortPoints(grid,alternative_k,alternative_d,P=k)
                    error = float(np.linalg.norm(mapped-baseline,axis=2).max())
                    if np.isfinite(error):
                        sensitivity.append({"radiusMm":radius, "maxSampledRayShiftPx":error})
                except (cv2.error, ValueError):
                    continue
            solution["screenRadiusSensitivity"] = sensitivity
    return report


def marker_motion(a, b):
    shared = sorted(a.keys() & b.keys())
    if len(shared) < 5:
        return float("inf")
    differences = np.vstack([a[key]-b[key] for key in shared])
    return float(np.percentile(np.linalg.norm(differences,axis=1), 85))


def preview_matrix(camera, settings, size):
    """Map Camera2 sensor intrinsics through its preview aspect crop."""
    width, height = size
    crop = settings.get("cropRegion") or camera.get("activeArray")
    intrinsic = settings.get("intrinsicCalibration") or camera.get("intrinsicCalibration")
    if isinstance(crop,dict):
        crop = [crop[key] for key in ("left","top","right","bottom")]
    if crop and intrinsic and len(intrinsic) == 5:
        left, top, right, bottom = crop
        cw, ch = right-left, bottom-top
        if cw/ch > width/height:
            left += (cw - ch*width/height)/2
            cw = ch*width/height
        else:
            top += (ch - cw*height/width)/2
            ch = cw*height/width
        fx,fy,cx,cy,_ = intrinsic
        return np.float64([[fx*width/cw,0,(cx-left)*width/cw-.5],
                           [0,fy*height/ch,(cy-top)*height/ch-.5],[0,0,1]])
    return np.float64([[width*.86,0,(width-1)/2],[0,width*.86,(height-1)/2],[0,0,1]])


def target_pose(pattern, markers, matrix):
    common = sorted(pattern.corners.keys() & markers.keys())
    if len(common) < 8:
        return None
    objects = np.vstack([pattern.corners[key] for key in common])
    pixels = np.vstack([markers[key] for key in common])
    ok, r, t, inliers = cv2.solvePnPRansac(objects, pixels, matrix, None,
                                         iterationsCount=80, reprojectionError=6., flags=cv2.SOLVEPNP_EPNP)
    if not ok or inliers is None or len(inliers) < max(24, len(objects)*.50):
        return None
    index = inliers.ravel()
    r,t = cv2.solvePnPRefineLM(objects[index],pixels[index],matrix,None,r,t)
    rotation = cv2.Rodrigues(r)[0]
    center = (-rotation.T @ t).ravel()
    if not np.isfinite(center).all() or not -1800 < center[2] < -100:
        return None
    return {"center":center, "rotation":r, "translation":t, "objects":objects[index]}


def look_at(position, aim):
    forward = aim-position
    forward /= np.linalg.norm(forward)
    right = np.cross([0.,1.,0.],forward)
    right /= np.linalg.norm(right)
    down = np.cross(forward,right)
    rotation = np.vstack((right,down,forward))
    return cv2.Rodrigues(rotation)[0], (-rotation @ position).reshape(3,1)


def view_information(objects, rotation, translation, matrix):
    # Marginalize the six per-view pose parameters. Columns 6–13 are
    # fx, fy, cx, cy, k1, k2, p1 and p2 in OpenCV's projection Jacobian.
    _, jacobian = cv2.projectPoints(objects,rotation,translation,matrix,None)
    local = jacobian[:,:6]
    focal = matrix[0,0]
    scales = np.array([focal*.05,focal*.05,focal*.04,focal*.04,.15,.15,.03,.03])
    camera = jacobian[:,6:14]*scales
    residual = camera - local @ np.linalg.lstsq(local,camera,rcond=None)[0]
    return residual.T @ residual / len(objects)


def travel_bounds(origin, left_right=None, down_up=None, closer_back=None):
    """Absolute bounds in monitor coordinates from distances entered in cm."""
    low, high = np.full(3,-np.inf), np.full(3,np.inf)
    for axis, limits in enumerate((left_right, down_up, closer_back)):
        if limits is None:
            continue
        negative, positive = limits if axis == 0 else limits[::-1]
        low[axis] = origin[axis] - negative*10
        high[axis] = origin[axis] + positive*10
    return low,high


def propose_pose(pattern, estimates, current, matrix, size, declined=(), bounds=None):
    """Rank feasible nearby perspectives by information and sensor coverage."""
    w,h = size
    prior = np.eye(8)*.03
    occupied = set()
    for pose in estimates:
        prior += view_information(pose["objects"],pose["rotation"],pose["translation"],matrix)
        points = cv2.projectPoints(pose["objects"],pose["rotation"],pose["translation"],matrix,None)[0]
        occupied.update(coverage_bins(points.reshape(-1,2),size))
    start = current["center"]
    center_px = np.array([w,h])*.5
    base_objects = current["objects"]
    points = cv2.projectPoints(base_objects,current["rotation"],current["translation"],matrix,None)[0].reshape(-1,2)
    aim = base_objects[np.argmin(np.linalg.norm(points-center_px,axis=1))].astype(float)
    xy = np.float32([[-48,-34],[48,-34],[48,34],[-48,34]]) + aim[:2]
    depth = np.zeros(4) if not pattern.radius else -xy[:,0]**2/(pattern.radius+np.sqrt(pattern.radius**2-xy[:,0]**2))
    outline = np.float32(np.column_stack((xy,depth)))
    all_markers = np.float32(list(pattern.corners.values()))
    step = float(np.clip(-start[2]*.30,55,125))
    _, baseline_log = np.linalg.slogdet(prior)
    same_height = None
    height_change = None
    sampled = set()
    for step in (step, step*.72, step*1.30):
        for distance_delta in (0., -.45*step, .45*step) if bounds is not None else (0., -.45*step):
            for angle in np.arange(8)*np.pi/4:
                delta = np.array([step*np.cos(angle), .78*step*np.sin(angle), distance_delta])
                if abs(delta[1]) < 1e-6:
                    delta[1] = 0.
                position = start+delta
                if bounds is not None:
                    position = np.clip(position,*bounds)
                    delta = position-start
                key = tuple(np.round(position,3))
                if key in sampled:
                    continue
                sampled.add(key)
                if position[2] > -140 or abs(position[1]-aim[1]) > 235 or abs(position[0]-aim[0]) > 295:
                    continue
                if bounds is None and any(np.linalg.norm(position-pose["center"]) < 55 for pose in estimates):
                    continue
                if any(np.linalg.norm(position-pose["center"]) < 55 for pose in declined):
                    continue
                for aim_delta in ([0.,0.,0.],[-45.,0.,0.],[45.,0.,0.],[0.,-30.,0.],[0.,30.,0.]):
                    r,t = look_at(position,aim+aim_delta)
                    candidate = {"center":position,"rotation":r}
                    if any(same_view(candidate, old) for old in estimates):
                        continue
                    prediction = cv2.projectPoints(all_markers.reshape(-1,3),r,t,matrix,None)[0].reshape(-1,4,2)
                    visible = np.all((prediction>8) & (prediction<[w-8,h-8]),axis=(1,2))
                    if np.count_nonzero(visible) < 9:
                        continue
                    chosen = prediction[visible].reshape(-1,2)
                    new_bins = coverage_bins(chosen,size)-occupied
                    info = view_information(all_markers[visible].reshape(-1,3),r,t,matrix)
                    _, new_log = np.linalg.slogdet(prior+info)
                    score = new_log-baseline_log + len(new_bins)*.10 - np.linalg.norm(delta)*.002
                    desired_outline = cv2.projectPoints(outline,r,t,matrix,None)[0].reshape(-1,2)
                    if not np.all((desired_outline>8) & (desired_outline<[w-8,h-8])):
                        continue
                    candidate.update(translation=t,outline=outline,pixels=desired_outline,score=score)
                    if delta[1] == 0.:
                        if same_height is None or score > same_height["score"]:
                            same_height = candidate
                    else:
                        candidate["score"] -= abs(delta[1])*.008
                        if height_change is None or candidate["score"] > height_change["score"]:
                            height_change = candidate
    if same_height is None:
        return height_change
    # Establish the initial views with easy desk moves. Later, changing
    # height must beat the best same-height move by a meaningful margin.
    if (len(estimates) < 3 or height_change is None
            or height_change["score"] <= same_height["score"] + max(1.5,abs(same_height["score"])*.25)):
        return same_height
    return height_change


def view_tilt(a, b):
    first = cv2.Rodrigues(a["rotation"])[0][:,2]
    second = cv2.Rodrigues(b["rotation"])[0][:,2]
    return float(np.degrees(np.arccos(np.clip(first @ second,-1,1))))


def same_view(a, b):
    return np.linalg.norm(a["center"]-b["center"]) < 45 and view_tilt(a,b) < 9


def useful_new_view(current, captured):
    if not captured:
        return False
    for view in captured:
        change = np.linalg.norm(current["center"]-view["center"])
        tilt = view_tilt(current,view)
        if tilt < 9 or (change < 42 and tilt < 14):
            return False
    return True


def display_angles(rotation):
    """Yaw right, aim up, and roll clockwise, in degrees as seen from behind the phone."""
    right, _, forward = cv2.Rodrigues(rotation)[0]
    yaw = np.arctan2(forward[0],forward[2])
    pitch = np.arctan2(-forward[1],np.hypot(forward[0],forward[2]))
    level_right = np.array([np.cos(yaw),0.,-np.sin(yaw)])
    level_down = np.cross(forward,level_right)
    roll = np.arctan2(right @ level_down,right @ level_right)
    return np.degrees([yaw,pitch,roll])


def draw_pose_outline(canvas, points, color, label, above):
    height,width = canvas.shape[:2]
    poly = np.rint(np.clip(points,-10000,10000)).astype(np.int32)
    dark = (12,17,24,255)
    cv2.polylines(canvas,[poly],True,dark,11,cv2.LINE_AA)
    cv2.polylines(canvas,[poly],True,color,5,cv2.LINE_AA)
    if not np.any(np.all((poly >= 0) & (poly < [width,height]),axis=1)):
        return
    x,y = poly[0 if above else 3]
    x = int(np.clip(x,3,width-68))
    y = int(np.clip(y-23 if above else y+5,3,height-24))
    cv2.rectangle(canvas,(x,y),(x+62,y+22),dark,-1)
    cv2.putText(canvas,label,(x+5,y+17),cv2.FONT_HERSHEY_SIMPLEX,.5,color,2,cv2.LINE_AA)


def pose_feedback(current, goal, size, matrix):
    """Give live, signed movement and rotation instructions in screen coordinates."""
    w,h = size
    canvas = np.zeros((h,w,4),np.uint8)
    movement = (goal["center"]-current["center"]) / 10
    angles = display_angles(goal["rotation"]) - display_angles(current["rotation"])
    angles = (angles+180) % 360 - 180
    position_tolerances = np.array([2.9,2.8,3.8])
    angle_tolerances = np.array([5.,5.,6.])
    move_needed = np.abs(movement) > position_tolerances
    turn_needed = np.abs(angles) > angle_tolerances
    ready = not (np.any(move_needed) or np.any(turn_needed))

    pixels = cv2.projectPoints(goal["outline"],current["rotation"],current["translation"],matrix,None)[0].reshape(-1,2)
    draw_pose_outline(canvas,goal["pixels"],(255,220,72,255),"GOAL",True)
    draw_pose_outline(canvas,pixels,(108,255,90,255) if ready else (55,198,255,255),"LIVE",False)
    if ready:
        return "Close enough. Hold still for capture.", canvas, True

    directions = (("left","right"),("down","up"),("counterclockwise","clockwise"))
    position_directions = (("left","right"),("higher","lower"),("back from the screen","toward the screen"))
    move = [f"{abs(value):.0f} cm {negative if value < 0 else positive}"
            for value,(negative,positive),needed in zip(movement,position_directions,move_needed) if needed]
    turns = [f"{verb} {abs(value):.0f}° {negative if value < 0 else positive}"
             for verb,value,(negative,positive),needed in zip(("Turn","Tilt","Roll"),angles,directions,turn_needed) if needed]

    lines = []
    if move:
        lines.append("Move tripod: " + ", ".join(move))
        axis = int(np.argmax(np.abs(movement) / position_tolerances))
        if axis < 2:
            center = np.array([w//2,h//2])
            arrow = np.zeros(2,dtype=int)
            arrow[axis] = 46 if movement[axis]>0 else -46
            cv2.arrowedLine(canvas,tuple(center),tuple(center+arrow),(12,17,24,255),12,cv2.LINE_AA,tipLength=.32)
            cv2.arrowedLine(canvas,tuple(center),tuple(center+arrow),(55,198,255,255),5,cv2.LINE_AA,tipLength=.32)
    lines.extend(turns)
    return "\n".join(lines), canvas, False


def print_session_summary(output, elapsed, attempts):
    result_path = output / "calibration.json"
    print(f"\nCalibration session · {elapsed:.0f} s · {attempts} capture attempts")
    if not result_path.is_file():
        print("No calibration was saved.")
        return
    report = json.loads(result_path.read_text())
    for name in MODES:
        mode = report.get("modes",{}).get(name,{})
        solution = mode.get("solution") or {}
        profile = mode.get("profile",{})
        dims = mode.get("imageSize") or solution.get("imageSize") or [profile.get("width"),profile.get("height")]
        label = "Full resolution stills" if name == "full-res" else "720p/240 fps"
        print(f"{label}: {mode.get('positions',0)} tripod positions, {mode.get('views',0)} accepted patterns")
        if all(dims):
            print(f"  Image: {dims[0]} × {dims[1]} px · Camera2 crop: {profile.get('cropRegion')}")
        if profile.get("focusDistanceDiopters") is not None:
            print(f"  Focus: {profile['focusDistanceDiopters']:.3f} diopters")
        if "worstHeldOutRmsPx" in solution:
            label = "met" if solution["meetsTarget"] else "still open"
            print(f"  Held-out RMS: {solution['worstHeldOutRmsPx']:.2f} px · target {solution['targetRmsPx']:.2f} px ({label})")
            print(f"  Coverage: {solution['occupiedImageZonesOf9']}/9 zones · distortion stability: "
                  f"{solution['undistortionMapLeavePoseOutP95Px']:.2f} px · tilt spread: {solution['viewNormalSpreadDeg']:.1f}°")
            edges = "  ".join(f"{edge} {count}" for edge,count in zip(
                ("left","right","top","bottom"),solution["edgeCornerCountsLTRB"]))
            print(f"  Edge corners: {edges}")
        elif "fitRmsPx" in solution:
            print(f"  Provisional fit RMS: {solution['fitRmsPx']:.2f} px · need another tripod position for validation")
        else:
            print("  " + solution.get("error","Too few tripod positions for a fit."))
    print(f"Results: {result_path}",flush=True)


class Guide:
    def __init__(self, root, args, display):
        self.root, self.args, self.display = root, args, display
        self.session_started = time.monotonic()
        self.capture = Capture(args)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.views = {name:[] for name in MODES}
        self.pose = self.variant = self.attempt = 0
        self.patterns_tried = {0}
        self.stationary_anchor = None
        self.goal = None
        self.guide_overlay = None
        self.pose_estimates = []
        self.travel_envelope = None
        self.travel_limits = (args.left_right_cm,args.down_up_cm,args.closer_back_cm)
        self.declined_goals = []
        self.preview_k = None
        self.quality_summary = ""
        self.plan_next = False
        self.busy = False
        self.camera = None
        self.paused = False
        self.preview_pending = False
        self.finish_requested = False
        self.accept_requested = False
        self.debug_previews = set()
        self.last_preview = {}
        self.previous_position = None
        self.stable_since = None
        self.retries = 0
        self.report = {}
        root.title("Monitor camera calibration")
        geometry = display.get("geometry")
        if geometry:
            w,h,x,y = geometry
            root.geometry(f"{w}x{h}{x:+d}{y:+d}")
        root.attributes("-fullscreen", True)
        self.canvas = tk.Canvas(root, highlightthickness=0, bg="#dddddd")
        self.canvas.pack(fill="both", expand=True)
        root.wait_visibility(self.canvas)
        root.update_idletasks()
        self.size = (self.canvas.winfo_width(), self.canvas.winfo_height())
        if geometry and tuple(geometry[:2]) != self.size:
            raise RuntimeError("The fullscreen window did not match the detected display pixel size.")
        root.bind("<space>", lambda _: self.toggle_pause())
        root.bind("<Right>", lambda _: self.skip())
        root.bind("<Return>", lambda _: self.accept_view())
        root.bind("<KP_Enter>", lambda _: self.accept_view())
        root.bind("<Escape>", lambda _: self.finish())
        root.protocol("WM_DELETE_WINDOW", self.finish)
        self.patterns = [self.make_pattern(index) for index in range(len(PATTERN_LAYOUTS))]
        self.draw()
        root.after_idle(self.canvas.focus_force)
        self.connect()

    def make_pattern(self, variant):
        return Pattern(self.size, self.display["mm"], self.display["radiusMm"], variant)

    def draw(self, pattern=None):
        self.pattern = pattern if pattern is not None else self.patterns[self.variant]
        self.target = ImageTk.PhotoImage(Image.fromarray(self.pattern.image))
        self.canvas.delete("pattern")
        self.canvas.create_image(0,0,anchor="nw",image=self.target,tags="pattern")

    def message(self, description):
        title = f"Position {self.pose+1}"
        if self.quality_summary:
            description += "\n\n" + self.quality_summary
        self.phone_status = (title,description)

    def set_busy(self, busy):
        self.busy = busy

    def wait_for(self, action, done):
        self.set_busy(True)
        future = self.pool.submit(action)
        def poll():
            if not future.done():
                self.root.after(70, poll)
                return
            self.set_busy(False)
            if self.finish_requested:
                self.finish()
                return
            try:
                done(future.result())
            except Exception as error:
                self.paused = True
                print(error, flush=True)
                self.message(str(error) + "\nPress Space on the computer to retry.")
        self.root.after(70, poll)

    def connect(self):
        self.message("Connecting to the Monitor Camera Calibration companion…")
        self.wait_for(self.capture.connect, self.connected)

    def connected(self, camera):
        self.camera = camera
        self.paused = False
        self.set_busy(False)
        self.message("Aim the phone at the monitor. Capture starts automatically once the image is steady.")
        self.root.after(250, self.poll_preview)

    def poll_preview(self):
        if self.finish_requested:
            return
        if not self.busy and not self.preview_pending:
            self.preview_pending = True
            pattern = self.pattern
            future = self.pool.submit(self.capture.preview, pattern, self.phone_status, self.guide_overlay)
            def read_frame():
                if not future.done():
                    self.root.after(40, read_frame)
                    return
                self.preview_pending = False
                if self.finish_requested:
                    self.finish()
                    return
                try:
                    result = future.result()
                except Exception as error:
                    self.paused = True
                    print(f"Live preview stopped. Press Space on the computer to reconnect. {error}",flush=True)
                    self.message("Live preview stopped. Press Space on the computer to reconnect.")
                    self.camera = None
                    self.set_busy(False)
                    return
                if result and pattern is self.pattern:
                    self.on_preview(*result)
                elif not result:
                    self.message("Waiting for camera preview. Keep the companion open on the phone.")
                self.root.after(150, self.poll_preview)
            self.root.after(40, read_frame)
        else:
            self.root.after(100, self.poll_preview)

    def on_preview(self, gray, markers):
        h,w = gray.shape
        size = (w,h)
        if self.preview_k is None:
            self.preview_k = preview_matrix(self.camera,self.capture.preview_settings,size)
        points = np.vstack(list(markers.values())) if markers else np.zeros((1,2))
        span = np.ptp(points,axis=0)/[w,h]
        count = len(markers)
        enough = count >= 8
        spread = min(span) >= .25
        estimate = target_pose(self.pattern,markers,self.preview_k) if enough and spread else None
        still = marker_motion(self.last_preview, markers) <= 2.5
        self.last_preview = markers
        self.live_estimate = estimate
        if self.args.debug_preview and enough:
            label = (self.pose, estimate is not None)
            if label not in self.debug_previews:
                self.debug_previews.add(label)
                stem = f"preview-position-{self.pose+1:02d}-{'tracked' if estimate else 'untracked'}"
                cv2.imwrite(str(self.args.output / f"{stem}.png"),gray)
                write_json(self.args.output / f"{stem}.json",{
                    "matrix":self.preview_k.tolist(), "size":list(size), "markers":count,
                    "span":span.tolist(), "layout":self.variant,
                    "previewSettings":self.capture.preview_settings})
        if self.paused:
            self.stable_since = None
            self.guide_overlay = None
            return
        if self.accept_requested or (estimate is None and self.pose == 0 and enough and spread):
            self.guide_overlay = None
            prefix = "Enter received. " if self.accept_requested else ""
            if not enough:
                self.stable_since = None
                self.message(f"{prefix}{count}/8 markers. Aim at the monitor until at least 8 are visible.")
            else:
                self.check_steady(still, prefix)
            return
        if estimate is None:
            self.stable_since = None
            self.guide_overlay = None
            if not enough:
                message = f"{count}/8 markers. Aim at the monitor and keep the pattern in focus."
            elif not spread:
                axis = "width" if span[0] < span[1] else "height"
                message = (f"{count} markers is enough. They cover {100*min(span):.0f}% of the preview {axis}; "
                           "aim for 25%, or press Enter to use this view.")
            else:
                message = f"{count} markers is enough. Pose uncertain. Press Enter to capture this view anyway."
            self.message(message)
            return
        if self.plan_next:
            self.set_travel_origin(estimate)
            self.goal = propose_pose(self.pattern,self.pose_estimates,estimate,self.preview_k,size,
                                     declined=self.declined_goals,bounds=self.travel_envelope)
            self.plan_next = False
        if self.stationary_anchor is not None:
            self.guide_overlay = None
            aligned = (np.linalg.norm(estimate["center"]-self.stationary_anchor["center"]) <= 28
                       and view_tilt(estimate,self.stationary_anchor) <= 6)
            if not aligned and still and useful_new_view(estimate,self.pose_estimates):
                self.next_move()
                self.plan_next = False
                aligned = True
            message = ("Hold still for another capture." if aligned
                       else "The tripod moved. Return to the last view or move a little farther to start a new position.")
        elif self.goal is not None:
            message, self.guide_overlay, aligned = pose_feedback(estimate,self.goal,size,self.preview_k)
            if not aligned and useful_new_view(estimate,self.pose_estimates):
                aligned = True
                message = "This angle adds useful information. Hold still."
        else:
            self.guide_overlay = None
            farther = self.previous_position is not None
            separation = min((np.linalg.norm(estimate["center"]-old["center"]) for old in self.pose_estimates),
                             default=float("inf"))
            aligned = not farther or (separation >= 60 and marker_motion(self.previous_position,markers) >= 28)
            if aligned:
                message = "Target in view. Hold the tripod still."
            elif self.travel_envelope is not None:
                message = "No new view found within your travel limits. Aim at a different part of the monitor and press Enter, or press Esc to finish."
            else:
                message = "Move the tripod back or sideways to show the pattern from a new angle."
        if (self.stationary_anchor is None and not self.accept_requested
                and any(same_view(estimate, old) for old in self.pose_estimates)):
            aligned = False
            if self.goal is None:
                message = "This view is already saved. Try a different angle, or press Escape to finish."
        if not aligned:
            self.stable_since = None
            self.message(message)
            return
        self.check_steady(still)

    def check_steady(self, still, prefix=""):
        if not still:
            self.stable_since = None
            self.message(prefix+"Enough markers. Hold the tripod still.")
            return
        now = time.monotonic()
        if self.stable_since is None:
            self.stable_since = now
        if now-self.stable_since >= .65:
            self.start()
        else:
            self.message(prefix+"Enough markers. Capturing when steady…")

    def decline_goal(self):
        if self.goal is not None:
            self.declined_goals.append(self.goal)
            self.goal = None
            self.guide_overlay = None

    def accept_view(self):
        if self.busy or not self.camera:
            return
        self.decline_goal()
        self.plan_next = False
        self.accept_requested = True
        self.paused = False
        self.retries = 0
        self.stable_since = None
        self.message("Enter received. Hold still with at least 8 markers visible.")

    def toggle_pause(self):
        if self.busy:
            return
        if not self.camera:
            self.connect()
            return
        self.paused = not self.paused
        if not self.paused:
            self.retries = 0
        self.stable_since = None
        self.message("Paused. Press Space on the computer to continue." if self.paused else "Watching the live view…")

    def set_travel_origin(self, estimate):
        if self.travel_envelope is None and estimate is not None and any(self.travel_limits):
            self.travel_envelope = travel_bounds(estimate["center"],*self.travel_limits)

    def start(self):
        if self.busy or self.paused:
            return
        self.stable_since = None
        self.capture_preview = self.last_preview
        self.capture_estimate = self.live_estimate
        self.set_travel_origin(self.capture_estimate)
        self.capture_position = self.pose
        self.manual_capture = self.accept_requested
        if self.capture_estimate is None:
            # Without a reliable preview pose, do not claim a new independent
            # position if a successful capture already exists.
            positions = [view["pose"] for views in self.views.values() for view in views]
            if positions:
                self.capture_position = max(positions)
        elif self.manual_capture:
            for old in self.pose_estimates:
                if same_view(self.capture_estimate,old):
                    self.capture_position = old["position"]
                    break
        self.accept_requested = False
        self.set_busy(True)
        self.attempt += 1
        folder = self.args.output / f"position-{self.pose+1:02d}-capture-{self.attempt:02d}"
        pattern = self.pattern
        def run():
            cv2.imwrite(str(folder.parent / f"target-{self.attempt:02d}.png"), pattern.image)
            title = f"Position {self.pose+1}"
            self.capture.overlay(None)
            results, errors = self.capture.pair(pattern, folder, lambda text: self.capture.status(title,text))
            self.capture.status(title,"Checking detected corners and calibration accuracy…")
            for name, view in results.items():
                view["pose"] = self.capture_position
                previous = self.views[name]
                if previous and (view["size"] != previous[0]["size"]
                                 or signature(view["profile"]) != signature(previous[0]["profile"])):
                    errors[name] = "Camera geometry changed mid-session. Check the camera, crop and zoom."
                    continue
                if previous and abs(view["profile"]["focusDistanceDiopters"] - previous[0]["profile"]["focusDistanceDiopters"]) > .06:
                    errors[name] = "Lens focus changed mid-session."
                    continue
                previous.append(view)
                np.savez_compressed(folder/f"{name}-points.npz", object=view["object"], image=view["image"],
                                    size=view["size"], pose=view["pose"])
            report = calibration_bundle(self.views, self.camera, self.display, self.args)
            write_json(self.args.output/"calibration.json", report)
            return report, results, errors
        self.root.after(330, lambda: self.wait_for(run, self.show_result))

    def show_result(self, result):
        self.report, results, errors = result
        lines = []
        for name in MODES:
            if name in errors:
                lines.append(f"{name} · {errors[name]}")
                continue
            mode = self.report["modes"].get(name, {})
            solution = mode.get("solution") or {}
            label = "Stills" if name == "full-res" else "240 fps"
            detail = f"{mode.get('positions',0)} views"
            if "worstHeldOutRmsPx" in solution:
                detail += f" · check {solution['worstHeldOutRmsPx']:.2f} px · {solution['occupiedImageZonesOf9']}/9 zones"
                detail += f"\n   Stability {solution['undistortionMapLeavePoseOutP95Px']:.2f} px"
                if solution.get('meetsTarget'):
                    detail += " · target met"
                missing = [edge for edge, count in zip(("left", "right", "top", "bottom"), solution["edgeCornerCountsLTRB"]) if count < 8]
                if missing:
                    detail += " · missing " + ", ".join(missing) + " edges"
            elif "fitRmsPx" in solution:
                detail += f" · provisional fit {solution['fitRmsPx']:.2f} px"
            else:
                detail += " · need 4 to check"
            lines.append(f"{label}: {detail}")
        self.quality_summary = "\n".join(lines)
        met = all((self.report["modes"].get(name, {}).get("solution") or {}).get("meetsTarget") for name in MODES)
        if met:
            self.quality_summary += "\nTarget met for both. Press Esc on the computer whenever you want to finish."
        if errors:
            self.retries += 1
            self.accept_requested = self.manual_capture
            if self.retries >= 2:
                self.paused = True
                lines.append("Adjust focus or framing. Press Space on the computer to retry, or Right Arrow to skip.")
            else:
                lines.append("The guide will retry. Adjust focus or framing if needed.")
            self.previous_position = None
            self.last_preview = {}
        else:
            reused_position = self.capture_position != self.pose
            if self.capture_estimate is not None and self.stationary_anchor is None and not reused_position:
                self.pose_estimates.append({**self.capture_estimate,"position":self.capture_position})
            self.retries = 0
            candidate = None
            if self.capture_estimate is not None and not reused_position and len(self.patterns_tried) < 3:
                candidate = choose_pattern(self.patterns,results,self.views,self.pose,self.patterns_tried)
            if candidate is not None and candidate[0] >= (9 if len(self.patterns_tried) == 1 else 13):
                _, self.variant = candidate
                self.patterns_tried.add(self.variant)
                if self.stationary_anchor is None:
                    self.stationary_anchor = self.capture_estimate
                self.draw()
                self.previous_position = None
                self.goal = None
                self.guide_overlay = None
                self.last_preview = {}
                lines.append("The new pattern fills coverage gaps. Keep the tripod in place.")
            else:
                self.next_move()
                if reused_position:
                    lines.append("Saved as another capture from an existing tripod position.")
                else:
                    lines.append("Looking for a useful next angle. An exact outline match is optional.")
        self.message(lines[-1])

    def skip(self):
        if self.busy or not self.camera:
            return
        self.retries = 0
        self.paused = False
        self.capture_preview = self.last_preview
        self.decline_goal()
        self.next_move()
        self.message("Position skipped. Finding a useful next view…")

    def next_move(self):
        self.accept_requested = False
        self.pose += 1
        self.patterns_tried = {self.variant}
        self.stationary_anchor = None
        self.previous_position = self.capture_preview if len(self.capture_preview) >= 8 else None
        self.goal = None
        self.guide_overlay = None
        self.plan_next = True
        self.stable_since = None

    def finish(self):
        if self.busy or self.preview_pending:
            self.finish_requested = True
            return
        try:
            def close():
                if self.capture.controller and self.capture.controller.socket:
                    try:
                        note = "Calibration results are saved on the computer." if self.report else "The guide has closed."
                        self.capture.status("Session ended",note)
                    finally:
                        self.capture.close()
            self.pool.submit(close).result(timeout=25)
        except Exception as error:
            print(f"Cleanup: {error}")
        finally:
            self.pool.shutdown(wait=False)
            self.root.destroy()
        print_session_summary(self.args.output,time.monotonic()-self.session_started,self.attempt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=ADB_DEFAULT if Path(ADB_DEFAULT).is_file() else shutil.which("adb") or "adb")
    parser.add_argument("--serial", default="")
    parser.add_argument("--camera-id", default="")
    parser.add_argument("--cdp-port", type=int, default=9222)
    parser.add_argument("--install", type=Path, nargs="?", const=APK, help="Install or update the standalone Android companion.")
    parser.add_argument("--radius-mm", type=float, help="Cylinder radius, or 0 for flat (X34A defaults to 3800).")
    parser.add_argument("--radius-check", type=float, nargs=2, metavar=("LOW","HIGH"),
                        help="Also estimate calibration sensitivity to these two plausible radii in mm.")
    parser.add_argument("--screen-mm", type=float, nargs=2, metavar=("WIDTH","HEIGHT"))
    parser.add_argument("--photo-focus", type=float, help="Fixed still focus in diopters. Default: meter and lock on first usable burst.")
    parser.add_argument("--video-focus", type=float, help="Fixed tracking focus in diopters. Defaults to the still focus.")
    parser.add_argument("--video-exposure-us", type=int, default=4000)
    parser.add_argument("--video-iso", type=int, default=1000)
    parser.add_argument("--photo-target", type=float, default=.5)
    parser.add_argument("--video-target", type=float, default=.5)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--left-right-cm", type=float, nargs=2, metavar=("LEFT","RIGHT"),
                        help="Maximum travel to each side from the starting position.")
    parser.add_argument("--down-up-cm", type=float, nargs=2, metavar=("DOWN","UP"),
                        help="Maximum tripod height change relative to the starting position.")
    parser.add_argument("--closer-back-cm", type=float, nargs=2, metavar=("CLOSER","BACK"),
                        help="Maximum travel toward and away from the display relative to the start.")
    parser.add_argument("--debug-preview", action="store_true", help="Save the first preview in each tracking state.")

    args = parser.parse_args()
    for limits in (args.left_right_cm,args.down_up_cm,args.closer_back_cm):
        if limits is not None and any(not np.isfinite(value) or value < 0 for value in limits):
            parser.error("Travel distances must be finite, nonnegative numbers in centimeters.")
    display = display_info()
    display["mm"] = args.screen_mm or display.get("mm")
    radius = args.radius_mm
    if radius is None and display.get("name") == "Acer X34A":
        radius = 3800.
        if args.radius_check is None:
            args.radius_check = [3500., 3830.]
    if not display["mm"] or min(display["mm"]) <= 0 or radius is None:
        parser.error("Display geometry is unknown. Supply --screen-mm WIDTH HEIGHT and --radius-mm RADIUS (0 for flat).")
    if not np.isfinite([*display["mm"], radius, args.photo_target, args.video_target]).all() or radius < 0 or min(args.photo_target,args.video_target) <= 0:
        parser.error("Enter finite positive display dimensions and accuracy limits, and a nonnegative radius.")
    focus_values = [v for v in (args.photo_focus, args.video_focus) if v is not None]
    if any(not np.isfinite(v) or v < 0 for v in focus_values):
        parser.error("Focus must be a finite, nonnegative value in diopters.")
    if not 1 <= args.video_exposure_us <= 4166 or args.video_iso <= 0:
        parser.error("The 240 fps exposure must be 1–4166 µs and ISO must be positive.")
    if args.radius_check and (radius == 0 or not all(np.isfinite(r) and r > display["mm"][0]/np.pi for r in args.radius_check)):
        parser.error("Radius sensitivity requires positive cylinder radii consistent with the screen width.")
    display["radiusMm"] = radius
    if args.output is None:
        args.output = Path("artifacts") / "monitor-calibration" / time.strftime("%Y%m%d-%H%M%S")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    print(f"Results: {args.output}", flush=True)
    root = tk.Tk()
    Guide(root,args,display)
    root.mainloop()


if __name__ == "__main__":
    main()
