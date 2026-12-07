#!/usr/bin/env python3
"""Guided rear-camera calibration against a cylindrical monitor."""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import tkinter as tk

import cv2
import numpy as np
from PIL import Image, ImageTk

from capture_calibration import capture_profile
from control_live_experiment import ADB_DEFAULT, ROOT, Controller, resolve_serial
from sweep_camera_settings import select_camera

try:
    from .monitor_alignment_patterns import alignment_patterns, boundary_alignment_patterns
    from . import monitor_fast_burst as fast_burst
except ImportError:
    from monitor_alignment_patterns import alignment_patterns, boundary_alignment_patterns
    import monitor_fast_burst as fast_burst


MODES = ("full-res", "720p240")
PHOTOMETRIC_LEVELS = tuple(range(16, 209, 16)) + (220, 232)
PHOTOMETRIC_SEQUENCE_REPEATS = 2
PHOTOMETRIC_BRACKET_REPEATS = 2
DIRECT_ALIGNMENT_VIDEO_DURATION_SECONDS = 0.75
# Allow for the Camera2 YUV stream to settle before the 10-frame eligibility check.
DIRECT_ALIGNMENT_YUV_DURATION_SECONDS = 0.70
UNGUIDED_STILL_SECONDS = 1.0
UNGUIDED_MAX_PREVIEW_GAP_SECONDS = 1.0
PREVIEW_MOTION_THRESHOLD_PX = 2.5


def probe_video(path):
    """Return encoded-stream properties and frame timing/type data when ffprobe exists."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {"status":"unavailable", "reason":"ffprobe is not installed"}
    fields = ("stream=codec_name,profile,width,height,pix_fmt,color_range,color_space,"
              "color_transfer,color_primaries,r_frame_rate,avg_frame_rate,bit_rate,time_base,"
              "start_pts,start_time,duration_ts:"
              "format=bit_rate,duration,start_time:"
              "frame=pts,best_effort_timestamp,best_effort_timestamp_time,pkt_dts,"
              "pkt_duration,pkt_duration_time,pict_type,key_frame")
    try:
        result = subprocess.run(
            [ffprobe,"-v","error","-select_streams","v:0","-show_streams","-show_format",
             "-show_frames","-show_entries",fields,"-of","json",str(path)],
            capture_output=True,text=True,check=True,timeout=30,
        )
        data = json.loads(result.stdout)
        frames = data.get("frames") or []
        frame_types = {}
        timestamps = []
        raw_best_effort_pts=[]
        raw_pts=[]
        raw_dts=[]
        raw_durations=[]
        for frame in frames:
            kind = frame.get("pict_type", "unknown")
            frame_types[kind] = frame_types.get(kind, 0)+1
            if frame.get("best_effort_timestamp_time") is not None:
                timestamps.append(float(frame["best_effort_timestamp_time"]))
            for value,destination in ((frame.get("best_effort_timestamp"),raw_best_effort_pts),
                                      (frame.get("pts"),raw_pts),(frame.get("pkt_dts"),raw_dts),
                                      (frame.get("pkt_duration"),raw_durations)):
                try:destination.append(int(value))
                except (TypeError,ValueError):destination.append(None)
        intervals = np.diff(timestamps) if len(timestamps) > 1 else np.asarray([])
        stream = (data.get("streams") or [{}])[0]
        try:
            fps_num, fps_den = map(float, stream.get("r_frame_rate", "0/1").split("/"))
            nominal_interval = fps_den/fps_num if fps_num > 0 else None
        except (ValueError,ZeroDivisionError):
            nominal_interval = None
        positive_intervals = intervals[intervals > 0]
        return {"status":"available", "codec":stream.get("codec_name"),
                "profile":stream.get("profile"), "width":stream.get("width"),
                "height":stream.get("height"), "pixelFormat":stream.get("pix_fmt"),
                "colorRange":stream.get("color_range"), "colorStandard":stream.get("color_space"),
                "colorTransfer":stream.get("color_transfer"), "colorPrimaries":stream.get("color_primaries"),
                "timeBase":stream.get("time_base"),"streamStartPts":stream.get("start_pts"),
                "streamStartTimeSeconds":stream.get("start_time"),
                "streamDurationTicks":stream.get("duration_ts"),
                "formatStartTimeSeconds":(data.get("format") or {}).get("start_time"),
                "nominalFrameRate":stream.get("r_frame_rate"), "averageFrameRate":stream.get("avg_frame_rate"),
                "streamBitrate":stream.get("bit_rate"), "containerBitrate":(data.get("format") or {}).get("bit_rate"),
                "durationSeconds":(data.get("format") or {}).get("duration"),
                "decodedFrameCount":len(frames), "frameTypeCounts":frame_types,
                "timestampIntervalSeconds":{"median":float(np.median(intervals)) if len(intervals) else None,
                                             "p01":float(np.quantile(intervals,.01)) if len(intervals) else None,
                                             "p99":float(np.quantile(intervals,.99)) if len(intervals) else None,
                                             "duplicateOrReorderedCount":int(np.count_nonzero(intervals<=0)),
                                             "duplicateCount":int(np.count_nonzero(intervals==0)),
                                             "reorderedCount":int(np.count_nonzero(intervals<0)),
                                             "irregularGapCount":int(np.count_nonzero(positive_intervals>nominal_interval*1.5)) if nominal_interval else None,
                                             "nominalIntervalSeconds":nominal_interval},
                "frameTimestampsSeconds":timestamps,
                "frameBestEffortPts":raw_best_effort_pts,"framePts":raw_pts,
                "frameDts":raw_dts,"frameDurationTicks":raw_durations,
                "timestampStatus":"container-decoder-presentation-timestamps; sensor mapping not established"}
    except (OSError,subprocess.SubprocessError,json.JSONDecodeError,ValueError) as error:
        return {"status":"unavailable", "reason":str(error)}


def photometric_targets(size):
    """Make black/gray flat fields and a multilevel oriented-edge chart."""
    width, height = size
    targets = []
    targets.append(("flat-000", np.zeros((height, width), np.uint8)))
    for level in (16, 48, 96, 144, 192, 232):
        targets.append((f"flat-{level:03d}", np.full((height,width), level, np.uint8)))

    image = np.full((height,width), 16, np.uint8)
    columns, rows = 4, 3
    tile_w, tile_h = width//columns, height//rows
    levels = (32, 80, 128, 176, 224, 56, 104, 152, 200, 40, 120, 216)
    for index, (row, column) in enumerate((r,c) for r in range(rows) for c in range(columns)):
        x0, y0 = column*tile_w, row*tile_h
        x1 = width if column == columns-1 else (column+1)*tile_w
        y1 = height if row == rows-1 else (row+1)*tile_h
        base = levels[index]
        contrast = min(96, max(24, min(base,255-base)))
        direction = index%3
        tile = np.full((y1-y0,x1-x0), base-contrast, np.uint8)
        if direction == 0:
            tile[:, tile.shape[1]//2:] = base+contrast
        elif direction == 1:
            tile[tile.shape[0]//2:, :] = base+contrast
        else:
            polygon = np.array([[tile.shape[1]//2,0],[tile.shape[1],0],
                                [tile.shape[1],tile.shape[0]],[tile.shape[1]//2,tile.shape[0]]],np.int32)
            cv2.fillConvexPoly(tile,polygon,base+contrast)
        image[y0:y1,x0:x1] = tile
    targets.append(("oriented-edges", image))
    return targets


def photometric_capture_plan(size, repeats=PHOTOMETRIC_SEQUENCE_REPEATS):
    """Plan complete repeated passes so target drift can be compared at each pose."""
    if isinstance(repeats,bool) or int(repeats)!=repeats or int(repeats)<=0:
        raise ValueError("Photometric sequence repeats must be a positive integer.")
    targets=photometric_targets(size)
    return [{"target":name,"repeatIndex":repeat_index,
             "fileTag":f"{name}-repeat-{repeat_index:02d}","image":image}
            for repeat_index in range(1,int(repeats)+1)
            for name,image in targets]


def direct_alignment_capture_plan(size, seed=20261203):
    """Plan coarse-to-fine textures plus explicit screen-boundary targets."""
    plan=[]
    for metadata,image in alignment_patterns(size,seed,coarse_to_fine=True):
        family=metadata["family"]
        stage=("smooth-multiscale" if family=="smooth" else "sharp-textures")
        if metadata.get("inverted"):
            stage="inverted-photometric-pairs"
        plan.append({"id":metadata["id"],"target":metadata["id"],"fileTag":metadata["id"],
                     "family":family,"stage":stage,"band":int(metadata["band"]),
                     "variant":int(metadata["variant"]),
                     "cyclesAcrossWidth":int(metadata["cyclesAcrossWidth"]),
                     "approximatePeriodPx":float(metadata["approximatePeriodPx"]),
                     "gridSize":metadata["gridSize"],
                     "inverted":bool(metadata.get("inverted",False)),
                     "codeLevels":metadata.get("codeLevels",[48,208]),
                     "seed":int(metadata["seed"]),"image":image})
    for metadata, image in boundary_alignment_patterns(size):
        plan.append({"id":metadata["id"],"target":metadata["id"],
                     "fileTag":metadata["id"],"family":"boundary",
                     "stage":"screen-boundary","band":0,
                     "variant":int(metadata["variant"]),
                     "boundaryPattern":metadata["boundaryPattern"],
                     "codeLevels":metadata["codeLevels"],
                     "inverted":False,"image":image})
    return plan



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


def keep_monitor_awake(root):
    """Suspend display blanking for the lifetime of the calibration window."""
    window = hex(root.winfo_id())
    try:
        subprocess.run(["xdg-screensaver", "reset"], check=True, timeout=5)
        subprocess.run(["xdg-screensaver", "suspend", window], check=True, timeout=5)
        return window
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Could not suspend display sleep for calibration: {error}", flush=True)
        return None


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
        self.photometric_patches = []
        scale, dx, dy = PATTERN_LAYOUTS[variant]
        tile = self.tile = max(21, round(h * scale/7)*7)
        pitch = round(tile * 1.67)
        xs = [x for x in range(pitch//2+round(pitch*dx), w-pitch//3, pitch)
              if x >= 6 and x+tile <= w-6]
        ys = [y for y in range(pitch//2+round(pitch*dy), h-pitch//3, pitch)
              if y >= 6 and y+tile <= h-6]
        # DICT_5X5_250 has a hard limit of 250 distinct IDs. On denser and
        # especially ultra-wide targets, taking the first 250 grid locations
        # in row-major order can omit later rows. Choose a subgrid within the
        # dictionary limit so features span both display axes.
        marker_limit = 250
        best_grid = (0, 0, 0, float("inf"))  # count, columns, rows, aspect error
        for column_count in range(1, min(len(xs), marker_limit)+1):
            row_count = min(len(ys), marker_limit//column_count)
            if row_count < 1:
                continue
            count = column_count*row_count
            aspect_error = abs(np.log((column_count/row_count)/(w/h)))
            if count > best_grid[0] or (count == best_grid[0] and aspect_error < best_grid[3]):
                best_grid = (count, column_count, row_count, aspect_error)
        _, column_count, row_count, _ = best_grid
        selected_x = np.rint(np.linspace(0, len(xs)-1, column_count)).astype(int)
        selected_y = np.rint(np.linspace(0, len(ys)-1, row_count)).astype(int)
        for y_index in selected_y:
            y = ys[int(y_index)]
            for x_index in selected_x:
                x = xs[int(x_index)]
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
            marker_x, marker_y = set(), set()
            for key, corners in self.display_pixels.items():
                x,y = np.int32(corners[0]+.5)
                marker_x.add(int(x))
                marker_y.add(int(y))
                self._image[y:y+self.tile,x:x+self.tile] = self.dictionary.generateImageMarker(key,self.tile)
            # Small gray swatches form a photometric grid in the empty cells
            # between markers. Their borders add PSF edges without touching
            # the ArUco squares used for geometric calibration.
            columns, rows = sorted(marker_x), sorted(marker_y)
            patch_size = 8
            for row_index, (top, bottom) in enumerate(zip(rows[:-1], rows[1:])):
                gap_y = bottom-top-self.tile
                for column_index, (left, right) in enumerate(zip(columns[:-1], columns[1:])):
                    gap_x = right-left-self.tile
                    size = min(patch_size, gap_x-2, gap_y-2)
                    if size < 4:
                        continue
                    x = left+self.tile+(gap_x-size)//2
                    y = top+self.tile+(gap_y-size)//2
                    level_index = (row_index*17+column_index*7) % len(PHOTOMETRIC_LEVELS)
                    level = PHOTOMETRIC_LEVELS[level_index]
                    self._image[y:y+size,x:x+size] = level
                    self.photometric_patches.append({"x":x, "y":y, "width":size,
                                                     "height":size, "level":level})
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


def analyze_burst(images, pattern, *, include_reference=False):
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
    result = {"object": objects, "image": pixels, "size": reference.shape[::-1],
              "cleanFrames": len(rows), "alignedFrames": len(aligned), "preview": preview,
              "displayPixels": np.vstack([pattern.display_pixels[i] for i in ids])}
    if include_reference:
        result["markerIds"] = ids
        result["referenceImage"] = reference
    return result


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


def _detect_psf_markers(image, detector):
    corners, ids, _ = detector.detectMarkers(image)
    if ids is None:
        return {}
    return {int(marker_id): points.reshape(4, 2)
            for marker_id, points in zip(ids.ravel(), corners)}


def _fit_marker_psf(observed, expected):
    from scipy.optimize import least_squares

    height, width = observed.shape
    center_x, center_y = (width-1)/2, (height-1)/2

    def residual(parameters):
        sigma, dx, dy, scale, gain, bias = parameters
        transform = np.float32([
            [scale, 0, center_x*(1-scale)+dx],
            [0, scale, center_y*(1-scale)+dy],
        ])
        rendered = cv2.warpAffine(expected, transform, (width, height),
                                  flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        if sigma > .01:
            rendered = cv2.GaussianBlur(rendered, (0, 0), sigma, borderType=cv2.BORDER_REPLICATE)
        return ((gain*rendered+bias-observed)/255.).ravel()

    initial = [.5, 0, 0, 1, 1, 0]
    lower = [0, -1.5, -1.5, .9, .4, -100]
    upper = [2, 1.5, 1.5, 1.1, 1.8, 100]
    result = least_squares(residual, initial, bounds=(lower, upper), max_nfev=25,
                           ftol=1e-5, xtol=1e-5, gtol=1e-5)
    return result.x, float(np.sqrt(np.mean(result.fun**2)))


def _gaussian_covariance_kernel(sigma_major, sigma_minor, angle_rad):
    sigma_major=max(float(sigma_major),.01);sigma_minor=max(float(sigma_minor),.01)
    radius=max(1,int(np.ceil(3*max(sigma_major,sigma_minor))))
    axis=np.arange(-radius,radius+1,dtype=np.float64)
    xx,yy=np.meshgrid(axis,axis)
    c,s=np.cos(angle_rad),np.sin(angle_rad)
    inv_xx=c*c/sigma_major**2+s*s/sigma_minor**2
    inv_xy=c*s*(1/sigma_major**2-1/sigma_minor**2)
    inv_yy=s*s/sigma_major**2+c*c/sigma_minor**2
    kernel=np.exp(-.5*(inv_xx*xx*xx+2*inv_xy*xx*yy+inv_yy*yy*yy))
    kernel/=kernel.sum()
    return kernel.astype(np.float32)


def _fit_marker_psf_covariance(observed, expected):
    """Fit anisotropic Gaussian blur in the locally rectified feature coordinates."""
    from scipy.optimize import least_squares
    height,width=observed.shape;center_x,center_y=(width-1)/2,(height-1)/2
    expected=np.asarray(expected,dtype=np.float32);observed=np.asarray(observed,dtype=np.float32)
    def residual(parameters):
        sigma_major,sigma_minor,angle,dx,dy,scale,gain,bias=parameters
        transform=np.float32([[scale,0,center_x*(1-scale)+dx],
                              [0,scale,center_y*(1-scale)+dy]])
        rendered=cv2.warpAffine(expected,transform,(width,height),flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_REPLICATE)
        kernel=_gaussian_covariance_kernel(sigma_major,sigma_minor,angle)
        rendered=cv2.filter2D(rendered,-1,kernel,borderType=cv2.BORDER_REPLICATE)
        return ((gain*rendered+bias-observed)/255.).ravel()
    initial=[.7,.7,0.,0.,0.,1.,1.,0.]
    lower=[0.,0.,-np.pi/2,-1.5,-1.5,.9,.4,-100.]
    upper=[2.,2.,np.pi/2,1.5,1.5,1.1,1.8,100.]
    fitted=least_squares(residual,initial,bounds=(lower,upper),max_nfev=40,
                         ftol=1e-5,xtol=1e-5,gtol=1e-5)
    return fitted.x,float(np.sqrt(np.mean(fitted.fun**2)))


def _calibration_video_median(path, matrix, distortion):
    stream = cv2.VideoCapture(str(path))
    stream.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)
    frames = []
    try:
        total = int(stream.get(cv2.CAP_PROP_FRAME_COUNT))
        if total < 8:
            return None
        sample_indices = set(np.linspace(total*.25, total*.85, 8).astype(int))
        for index in range(max(sample_indices)+1):
            if not stream.grab():
                break
            if index not in sample_indices:
                continue
            ok, frame = stream.retrieve()
            if not ok or frame.shape[:2] != (720, 1280):
                continue
            frames.append(cv2.undistort(frame, matrix, distortion))
    finally:
        stream.release()
    if len(frames) < 4:
        return None
    return np.median(np.stack(frames), axis=0).astype(np.uint8)


def _summarize_psf_views(view_estimates, bootstrap_samples=5000, seed=20261204):
    """Aggregate clip estimates with physical pose as the independent unit."""
    if not view_estimates:
        return {"status": "unavailable",
                "reason": "No calibration views had enough matched video markers."}
    per_view = np.asarray([item["sigmaPx"] for item in view_estimates], dtype=np.float64)
    grouped_views = {}
    for index, item in enumerate(view_estimates):
        # If an older caller omits pose IDs, conservatively treat clips as
        # independent groups rather than merging unrelated measurements.
        group_id = (f"pose:{item['pose']}" if item.get("pose") is not None
                    else f"clip:{index}")
        grouped_views.setdefault(group_id, []).append(item)
    pose_estimates = []
    for group_id, items in grouped_views.items():
        pose_estimates.append({
            "groupId": group_id,
            "pose": items[0].get("pose"),
            "clipCount": len(items),
            "sigmaPx": float(np.median([item["sigmaPx"] for item in items])),
            "covariancePx2": np.median(
                np.asarray([item["covariancePx2"] for item in items]), axis=0).tolist(),
        })
    pose_sigmas = np.asarray([item["sigmaPx"] for item in pose_estimates],
                             dtype=np.float64)
    if pose_sigmas.size >= 2:
        rng = np.random.default_rng(seed)
        bootstrap = np.median(rng.choice(
            pose_sigmas, size=(bootstrap_samples, pose_sigmas.size), replace=True), axis=1)
        pose_interval = np.quantile(bootstrap, [.025, .975]).tolist()
    else:
        pose_interval = None
    pose_fwhm_interval = (None if pose_interval is None else
                          [float(2 * np.sqrt(2 * np.log(2)) * value)
                           for value in pose_interval])
    covariance = np.median(
        np.asarray([item["covariancePx2"] for item in pose_estimates]), axis=0)
    eigenvalues, eigenvectors = np.linalg.eigh(covariance)
    major_index = int(np.argmax(eigenvalues))
    principal_sigma = np.sqrt(np.maximum(eigenvalues, 0.))
    source_clip_paths = sorted({item["sourceClipPath"] for item in view_estimates})
    return {
        "sigmaPx": float(np.median(pose_sigmas)),
        "fwhmPx": float(2 * np.sqrt(2 * np.log(2)) * np.median(pose_sigmas)),
        "principalSigmaPx": principal_sigma.tolist(),
        "principalFwhmPx": (2 * np.sqrt(2 * np.log(2)) * principal_sigma).tolist(),
        "covariancePx2": covariance.tolist(),
        "majorAxisAngleDeg": float(np.degrees(np.arctan2(
            eigenvectors[1, major_index], eigenvectors[0, major_index]))),
        "kernelSupportRadiusPx": int(np.ceil(3 * principal_sigma.max())),
        "viewMedianSigmaPx": float(np.median(per_view)),
        "viewMedianSigmaP10P90Px": np.quantile(per_view, [.1, .9]).tolist(),
        "poseCount": len(pose_estimates),
        "poseMedianSigmaP10P90Px": np.quantile(pose_sigmas, [.1, .9]).tolist(),
        "poseBootstrap95PercentIntervalSigmaPx": pose_interval,
        "poseBootstrap95PercentIntervalFwhmPx": pose_fwhm_interval,
        "viewEstimates": view_estimates,
        "poseEstimates": pose_estimates,
        "sourceClipCount": len(source_clip_paths),
        "sourceClipPaths": source_clip_paths,
        "features": int(sum(item["features"] for item in view_estimates)),
        "medianFeatureFitResidualFraction": float(np.median(
            [item["medianResidualFraction"] for item in view_estimates])),
    }


def estimate_effective_psf(views, solution, max_features_per_view=24):
    """Estimate the 720p240 capture-chain blur from known monitor markers.

    Every marker gets its own local projective rectification and nuisance
    translation/scale/brightness fit, so small residual intrinsic errors do
    not become an apparent blur estimate.
    """
    if not solution or "cameraMatrix" not in solution:
        return {"status": "unavailable", "reason": "No fitted 720p240 camera model."}
    matrix = np.asarray(solution["cameraMatrix"], dtype=np.float64)
    distortion = np.asarray(solution["distortionOpenCV"], dtype=np.float64)
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    parameters = cv2.aruco.DetectorParameters()
    parameters.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    detector = cv2.aruco.ArucoDetector(dictionary, parameters)
    view_estimates = []

    for view in views:
        video_path = Path(view.get("videoPath", ""))
        target_path = Path(view.get("targetPath", ""))
        if not video_path.is_file() or not target_path.is_file():
            continue
        observed_color = _calibration_video_median(video_path, matrix, distortion)
        if observed_color is None:
            continue
        observed_image = cv2.cvtColor(observed_color, cv2.COLOR_BGR2GRAY)
        target_image = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
        if target_image is None:
            continue
        target_markers = _detect_psf_markers(target_image, detector)
        observed_markers = _detect_psf_markers(observed_image, detector)
        common = sorted(target_markers.keys() & observed_markers.keys())
        if not common:
            continue
        if len(common) > max_features_per_view:
            pick = np.linspace(0, len(common)-1, max_features_per_view).astype(int)
            common = [common[index] for index in pick]

        estimates = []
        for marker_id in common:
            source = target_markers[marker_id].astype(np.float32)
            destination = observed_markers[marker_id].astype(np.float32)
            side = float(np.mean([
                np.linalg.norm(destination[(index+1) % 4]-destination[index])
                for index in range(4)
            ]))
            if side < 8:
                continue
            margin = max(4, round(side*.45))
            patch_size = max(16, min(112, int(round(side+2*margin))))
            center = (patch_size-1)/2
            homography = cv2.getPerspectiveTransform(source, destination)
            translate = np.float64([
                [1, 0, -destination[:, 0].mean()+center],
                [0, 1, -destination[:, 1].mean()+center],
                [0, 0, 1],
            ])
            expected = cv2.warpPerspective(
                target_image, translate@homography, (patch_size, patch_size),
                flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE,
            ).astype(np.float32)
            x0 = int(round(destination[:, 0].mean()-center))
            y0 = int(round(destination[:, 1].mean()-center))
            x0 = max(0, min(observed_image.shape[1]-patch_size, x0))
            y0 = max(0, min(observed_image.shape[0]-patch_size, y0))
            observed = observed_image[y0:y0+patch_size, x0:x0+patch_size].astype(np.float32)
            if observed.shape != expected.shape:
                continue
            try:
                fit, error = _fit_marker_psf_covariance(observed, expected)
            except (ValueError, cv2.error):
                continue
            if error < .24 and np.isfinite(fit).all():
                sigma_major,sigma_minor,angle=map(float,fit[:3])
                c,s=np.cos(angle),np.sin(angle)
                rotation=np.asarray([[c,-s],[s,c]])
                covariance=rotation@np.diag([sigma_major**2,sigma_minor**2])@rotation.T
                sigma_equivalent=float(np.sqrt(np.trace(covariance)/2.))
                estimates.append({"sigmaEquivalent":sigma_equivalent,"covariance":covariance,
                                  "sigmaMajor":sigma_major,"sigmaMinor":sigma_minor,
                                  "angleRad":angle,"residual":error,"side":side})

        if len(estimates) >= 8:
            sigma_values = np.asarray([item["sigmaEquivalent"] for item in estimates])
            covariance=np.median(np.asarray([item["covariance"] for item in estimates]),axis=0)
            eigenvalues,eigenvectors=np.linalg.eigh(covariance)
            major_index=int(np.argmax(eigenvalues))
            view_estimates.append({
                "pose": int(view["pose"]) if view.get("pose") is not None else None,
                "sigmaPx": float(np.median(sigma_values)),
                "covariancePx2": covariance.tolist(),
                "sourceClipPath":str(video_path),
                "principalSigmaPx": [float(np.sqrt(max(eigenvalues[0],0))),
                                     float(np.sqrt(max(eigenvalues[1],0)))],
                "majorAxisAngleDeg": float(np.degrees(np.arctan2(eigenvectors[1,major_index],
                                                                  eigenvectors[0,major_index]))),
                "features": len(estimates),
                "featureSigmaP10P90Px": np.quantile(sigma_values, [.1, .9]).tolist(),
                "medianResidualFraction": float(np.median([item["residual"] for item in estimates])),
            })

    aggregate = _summarize_psf_views(view_estimates)
    if aggregate.get("status") == "unavailable":
        return aggregate
    return {
        "status": "estimated",
        "model": "anisotropic-gaussian-covariance",
        "sourceClipCount":aggregate["sourceClipCount"],
        "sourceClipPaths":aggregate["sourceClipPaths"],
        "sourceDatasetIds":sorted({source_dataset_id(path)
                                    for path in aggregate["sourceClipPaths"]}),
        "sigmaPx": aggregate["sigmaPx"],
        "fwhmPx": aggregate["fwhmPx"],
        "fwhmDefinition": "Equivalent isotropic FWHM; principal FWHM values are exported separately.",
        "principalSigmaPx": aggregate["principalSigmaPx"],
        "principalFwhmPx": aggregate["principalFwhmPx"],
        "covariancePx2": aggregate["covariancePx2"],
        "majorAxisAngleDeg": aggregate["majorAxisAngleDeg"],
        "kernelSupportRadiusPx": aggregate["kernelSupportRadiusPx"],
        "coordinateDomain":"locally rectified marker-patch pixel coordinates after camera undistortion and projective resampling",
        "includedSampling":"display pixels, projective interpolation, video sampling, ISP and H.264 encode/decode; these contributions are not separated",
        "viewMedianSigmaP10P90Px": aggregate["viewMedianSigmaP10P90Px"],
        "viewMedianSigmaPx": aggregate["viewMedianSigmaPx"],
        "views": len(view_estimates),
        "poseCount": aggregate["poseCount"],
        "poseMedianSigmaP10P90Px": aggregate["poseMedianSigmaP10P90Px"],
        "poseBootstrap95PercentIntervalSigmaPx": aggregate[
            "poseBootstrap95PercentIntervalSigmaPx"],
        "poseBootstrap95PercentIntervalFwhmPx": aggregate[
            "poseBootstrap95PercentIntervalFwhmPx"],
        "viewEstimates": aggregate["viewEstimates"],
        "poseEstimates": aggregate["poseEstimates"],
        "features": aggregate["features"],
        "medianFeatureFitResidualFraction": aggregate["medianFeatureFitResidualFraction"],
        "method": "Mode-specific undistortion; per-feature rectification; anisotropic Gaussian covariance fit with local translation, scale, gain and bias fitted independently.",
        "scope": "Effective display, video and ISP blur; not an isolated lens PSF.",
    }


def _sample_photometric_patches(observed_color, target_image, patches, detector):
    target_markers = _detect_psf_markers(target_image, detector)
    observed_gray = cv2.cvtColor(observed_color, cv2.COLOR_BGR2GRAY)
    observed_markers = _detect_psf_markers(observed_gray, detector)
    common = sorted(target_markers.keys() & observed_markers.keys())
    if len(common) < 8:
        return []
    marker_centers = {marker_id: target_markers[marker_id].mean(axis=0) for marker_id in common}
    transforms = {
        marker_id: cv2.getPerspectiveTransform(
            target_markers[marker_id].astype(np.float32),
            observed_markers[marker_id].astype(np.float32),
        ) for marker_id in common
    }
    samples = []
    for patch_index, patch in enumerate(patches):
        level = int(patch["level"])
        width, height = int(patch["width"]), int(patch["height"])
        if level not in PHOTOMETRIC_LEVELS or width < 6 or height < 6:
            continue
        x, y = int(patch["x"]), int(patch["y"])
        center = np.array([x+(width-1)/2, y+(height-1)/2])
        marker_id = min(common, key=lambda item: np.linalg.norm(marker_centers[item]-center))
        patch_to_target = np.float64([[1,0,x],[0,1,y],[0,0,1]])
        patch_to_image = transforms[marker_id] @ patch_to_target
        image_to_patch = np.linalg.inv(patch_to_image)
        rectified = cv2.warpPerspective(
            observed_color, image_to_patch, (width, height), flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        )
        inner = rectified[height//4:height-height//4, width//4:width-width//4]
        if inner.size:
            samples.append({"patchIndex":patch_index, "inputCode":level,
                            "rgb":np.median(inner.reshape(-1, 3), axis=0)[::-1]})
    return samples


def fit_fixed_iso_exposure_powerlaw(measurements_by_patch, min_patch_groups=20):
    """Estimate per-channel black offset and exposure-time exponent from repeated patches."""
    from scipy.optimize import least_squares

    results = {}
    equal_ev_residuals = {channel:[] for channel in ("red","green","blue")}
    channel_index = {"red":0,"green":1,"blue":2}
    for channel,index in channel_index.items():
        patch_groups = []
        for group in measurements_by_patch.values():
            fixed_iso = [item for item in group if abs(float(item["isoRatio"])-1.) < .02]
            if len({round(float(item["exposureTimeRatio"]),3) for item in fixed_iso}) >= 3:
                patch_groups.append(fixed_iso)
        if len(patch_groups) < min_patch_groups:
            continue
        for group in measurements_by_patch.values():
            for first in range(len(group)):
                for second in range(first+1,len(group)):
                    ea,eb=float(group[first]["exposureRatio"]),float(group[second]["exposureRatio"])
                    if abs(np.log(max(ea,1e-9)/max(eb,1e-9))) < .025 and group[first]["label"] != group[second]["label"]:
                        equal_ev_residuals[channel].append(abs(float(group[first]["rgb"][index])-float(group[second]["rgb"][index])))

        def residual(parameters):
            black,exponent=parameters
            errors=[]
            for group in patch_groups:
                exposure=np.asarray([item["exposureTimeRatio"] for item in group],dtype=np.float64)
                observed=np.asarray([item["rgb"][index] for item in group],dtype=np.float64)
                response=np.power(exposure,exponent)
                active=observed>black+1
                if active.sum()<3:
                    continue
                response,observed=response[active],observed[active]
                amplitude=max(0.,float(np.dot(response,observed-black)/np.dot(response,response)))
                errors.extend((black+amplitude*response-observed)/8.)
            return np.asarray(errors,dtype=np.float64)

        fit=least_squares(residual,[0,.45],bounds=([-40,.15],[80,2.5]),loss="soft_l1",max_nfev=100)
        results[channel]={"exponent":float(fit.x[1]),"blackCode":float(fit.x[0]),
                          "fitResidualCodeRms":float(np.sqrt(np.mean(fit.fun**2))*8.),
                          "patchGroups":len(patch_groups)}
    return results,{channel:(float(np.median(values)) if values else None)
                    for channel,values in equal_ev_residuals.items()}


def fit_exposure_response_model_comparison(measurements_by_patch, channel_index, min_patch_groups=20,
                                           group_labels=None):
    """Compare fixed-ISO linear, power-law and regularized monotone-LUT transfers.

    When ``group_labels`` maps patch-group keys to physical poses, each outer
    fold holds out the entire pose and all its bracket clips. A held-out patch's
    unknown amplitude is calibrated only from its base-exposure observation;
    every other exposure in that pose is scored as transfer data.
    """
    from scipy.optimize import least_squares

    groups={};excluded={"missingAppliedExposureTime":0,"missingAppliedIso":0,
                        "isoMismatch":0,"clippedOrNearBlack":0}
    for patch,records in measurements_by_patch.items():
        rows=[]
        for item in records:
            if item.get("exposureTimeRatio") is None:
                excluded["missingAppliedExposureTime"]+=1;continue
            if item.get("isoRatio") is None:
                excluded["missingAppliedIso"]+=1;continue
            exposure=float(item["exposureTimeRatio"])
            iso_ratio=float(item["isoRatio"])
            if not np.isfinite(exposure) or exposure<=0:
                excluded["missingAppliedExposureTime"]+=1;continue
            if not np.isfinite(iso_ratio) or iso_ratio<=0:
                excluded["missingAppliedIso"]+=1;continue
            if abs(iso_ratio-1.)>=.02:
                excluded["isoMismatch"]+=1;continue
            value=float(np.asarray(item["rgb"],dtype=float)[channel_index])
            if not np.isfinite([exposure,value]).all() or exposure<=0:continue
            if value<=1. or value>=254.:
                excluded["clippedOrNearBlack"]+=1;continue
            rows.append((exposure,value))
        if len({round(e,6) for e,_ in rows})>=3:groups[patch]=np.asarray(rows,dtype=float)
    levels=sorted({round(float(e),6) for group in groups.values() for e in group[:,0]})
    if len(groups)<min_patch_groups or len(levels)<3:
        return {"status":"unavailable","reason":"Too few usable fixed-ISO patches or exposure levels.",
                "patchGroups":len(groups),"exposureLevels":levels,"excludedSamples":excluded}

    def fit_one(model,training):
        if model in ("linear-with-offset","power-law-with-offset"):
            def residual(p):
                black=float(p[0]);gamma=1. if model.startswith("linear") else float(p[1]);errors=[]
                for values in training.values():
                    exposure,observed=values[:,0],values[:,1];curve=exposure**gamma
                    amplitude=max(0.,float(np.dot(curve,observed-black)/max(np.dot(curve,curve),1e-12)))
                    errors.extend((black+amplitude*curve-observed)/8.)
                return np.asarray(errors,dtype=float)
            if model.startswith("linear"):
                fit=least_squares(residual,[0.],bounds=([-40.],[80.]),loss="soft_l1",max_nfev=200);gamma=1.
            else:
                fit=least_squares(residual,[0.,.6],bounds=([-40.,.15],[80.,2.5]),
                                  loss="soft_l1",max_nfev=200);gamma=float(fit.x[1])
            black=float(fit.x[0]);response=lambda e:np.power(e,gamma)
            amps={}
            for patch,values in training.items():
                curve=response(values[:,0]);observed=values[:,1]
                amps[patch]=max(0.,float(np.dot(curve,observed-black)/max(np.dot(curve,curve),1e-12)))
            return {"black":black,"gamma":gamma,"response":response,"amplitudes":amps,
                    "trainingRmsCode":float(np.sqrt(np.mean(fit.fun**2))*8.),"optimizerSuccess":bool(fit.success)}

        knots=np.asarray(sorted(set([1.]+[float(e) for values in training.values() for e in values[:,0]])))
        anchor=int(np.argmin(np.abs(np.log(knots))));log_knots=np.log(knots)
        initial_increments=np.maximum(.6*np.diff(log_knots),.001)
        def decode(z):
            curve=np.zeros(len(knots),dtype=float)
            for i in range(anchor-1,-1,-1):curve[i]=curve[i+1]-np.exp(z[i])
            for i in range(anchor,len(knots)-1):curve[i+1]=curve[i]+np.exp(z[i])
            return curve
        def lut_residual(parameters):
            black=float(parameters[0]);log_curve=decode(parameters[1:]);errors=[]
            for values in training.values():
                exposure,observed=values[:,0],values[:,1]
                response=np.exp(np.interp(np.log(exposure),log_knots,log_curve))
                amplitude=max(0.,float(np.dot(response,observed-black)/max(np.dot(response,response),1e-12)))
                errors.extend((black+amplitude*response-observed)/8.)
            if len(log_curve)>2:errors.extend((np.diff(log_curve,n=2)*.08).tolist())
            return np.asarray(errors,dtype=float)
        fit=least_squares(lut_residual,np.r_[0.,np.log(initial_increments)],
                          bounds=(np.r_[-40.,np.full(len(knots)-1,-7.)],
                                  np.r_[80.,np.full(len(knots)-1,3.)]),
                          loss="soft_l1",max_nfev=400)
        log_curve=decode(fit.x[1:]);black=float(fit.x[0])
        response=lambda e:np.exp(np.interp(np.log(e),log_knots,log_curve))
        amps={}
        for patch,values in training.items():
            curve=response(values[:,0]);observed=values[:,1]
            amps[patch]=max(0.,float(np.dot(curve,observed-black)/max(np.dot(curve,curve),1e-12)))
        training_errors=np.concatenate([black+amps[patch]*response(values[:,0])-values[:,1]
                                        for patch,values in training.items()])
        return {"black":black,"gamma":None,"response":response,"amplitudes":amps,
                "trainingRmsCode":float(np.sqrt(np.mean(training_errors**2))),
                "optimizerSuccess":bool(fit.success),
                "responseCurve":{"kind":"regularized-monotone-log-LUT","normalization":"response(1)=1",
                                 "exposureTimeRatios":knots.tolist(),"relativeResponse":np.exp(log_curve).tolist(),
                                 "supportedExposureTimeRatioRange":[float(knots[0]),float(knots[-1])],
                                 "extrapolation":"unsupported",
                                 "regularization":"second-difference penalty in log response"}}

    def summarize(errors):
        values=np.asarray(errors,dtype=float)
        return {"samples":int(len(values)),"biasCode":float(np.mean(values)),
                "maeCode":float(np.mean(np.abs(values))),"rmsCode":float(np.sqrt(np.mean(values**2))),
                "absoluteErrorP50P90P95Code":np.quantile(np.abs(values),[.5,.9,.95]).tolist()}

    names=("linear-with-offset","power-law-with-offset","monotone-response-LUT");results={}
    group_labels=group_labels or {}
    pose_ids=sorted({group_labels[key] for key in groups if key in group_labels},key=str)
    for model in names:
        folds=[];errors=[];outOfSupport=[]
        for held_level in levels:
            training={patch:values[np.abs(values[:,0]-held_level)>1e-6]
                      for patch,values in groups.items()}
            training={patch:values for patch,values in training.items()
                      if len({round(float(e),6) for e in values[:,0]})>=2}
            testing={patch:values[np.abs(values[:,0]-held_level)<=1e-6]
                     for patch,values in groups.items() if patch in training}
            if len(training)<min_patch_groups or not any(len(values) for values in testing.values()):continue
            training_levels=sorted({float(e) for values in training.values() for e in values[:,0]})
            if held_level<training_levels[0] or held_level>training_levels[-1]:
                outOfSupport.append(held_level);continue
            fitted=fit_one(model,training);fold_errors=[]
            for patch,values in testing.items():
                if len(values) and patch in fitted["amplitudes"]:
                    prediction=fitted["black"]+fitted["amplitudes"][patch]*fitted["response"](values[:,0])
                    fold_errors.extend((prediction-values[:,1]).tolist())
            if fold_errors:
                fold=summarize(fold_errors);fold["heldOutExposureTimeRatio"]=held_level
                folds.append(fold);errors.extend(fold_errors)
        pose_folds=[];pose_errors=[]
        for held_pose in pose_ids:
            training={key:values for key,values in groups.items()
                      if key in group_labels and group_labels[key]!=held_pose}
            testing={key:values for key,values in groups.items()
                     if group_labels.get(key)==held_pose}
            if len(training)<min_patch_groups or not testing:
                continue
            fitted_pose=fit_one(model,training)
            training_levels=np.asarray(sorted({float(e) for rows in training.values() for e in rows[:,0]}))
            pose_fold_errors=[];patch_groups_scored=0;skipped=[]
            for key,values in testing.items():
                exposure=values[:,0]
                anchor=np.isclose(exposure,1.,rtol=0.,atol=1e-6)
                if not np.any(anchor):
                    skipped.append({"patchGroup":str(key),"reason":"no applied base-exposure sample"})
                    continue
                observed=values[:,1]
                base_code=float(np.median(observed[anchor]))
                response_at_base=float(fitted_pose["response"](1.))
                amplitude=max(0.,(base_code-fitted_pose["black"])/max(response_at_base,1e-12))
                evaluate=~anchor
                unsupported=evaluate&((exposure<training_levels[0])|(exposure>training_levels[-1]))
                if np.any(unsupported):
                    skipped.append({"patchGroup":str(key),"reason":"test exposure outside training support",
                                    "exposureTimeRatios":exposure[unsupported].tolist()})
                evaluate &= ~unsupported
                if not np.any(evaluate):
                    continue
                prediction=fitted_pose["black"]+amplitude*fitted_pose["response"](exposure[evaluate])
                pose_fold_errors.extend((prediction-observed[evaluate]).tolist())
                patch_groups_scored+=1
            summary=summarize(pose_fold_errors) if pose_fold_errors else None
            pose_folds.append({"heldOutPose":held_pose,"patchGroupsScored":patch_groups_scored,
                               "samples":len(pose_fold_errors),"metrics":summary,"skippedGroups":skipped,
                               "trainingPatchGroups":len(training),"testPatchGroups":len(testing),
                               "trainingPoseIds":sorted({group_labels[key] for key in training if key in group_labels},key=str),
                               "trainingExposureTimeRatioRange":[float(training_levels[0]),
                                                                  float(training_levels[-1])],
                               "trainingFit":{"blackCode":float(fitted_pose["black"]),
                                              "exposureResponseExponent":fitted_pose.get("gamma"),
                                              "responseCurve":fitted_pose.get("responseCurve")}})
            if summary:pose_errors.extend(pose_fold_errors)
        fitted=fit_one(model,groups)
        full={"blackCode":fitted["black"],"trainingRmsCode":fitted["trainingRmsCode"],
              "optimizerSuccess":fitted["optimizerSuccess"]}
        if model=="monotone-response-LUT":
            full["responseCurve"]=fitted["responseCurve"]
        else:
            full["exposureResponseExponent"]=fitted["gamma"]
            full["responseCurve"]={"kind":model,"normalization":"relativeResponse(1)=1",
                                   "exposureTimeRatios":levels,
                                   "relativeResponse":[float(fitted["response"](level)) for level in levels],
                                   "supportedExposureTimeRatioRange":[float(levels[0]),float(levels[-1])],
                                   "extrapolation":"unsupported"}
        results[model]={"fullFit":full,"heldOutExposureTransfer":summarize(errors) if errors else None,
                        "heldOutExposureFolds":folds,"notScoredOutOfSupportLevels":outOfSupport,
                        "heldOutPoseTransfer":summarize(pose_errors) if pose_errors else None,
                        "heldOutPoseFolds":pose_folds}
    pose_fold_maps={name:{fold["heldOutPose"]:fold for fold in value["heldOutPoseFolds"]}
                    for name,value in results.items()}
    common_pose_ids=set.intersection(*[
        {pose for pose,fold in pose_fold_maps[name].items() if fold.get("metrics") is not None}
        for name in names
    ]) if names else set()
    shared_pose_ids=[]
    for pose in sorted(common_pose_ids,key=str):
        counts=[int(pose_fold_maps[name][pose]["metrics"]["samples"]) for name in names]
        if counts and len(set(counts))==1:
            shared_pose_ids.append(pose)
    grouped_scores={}
    for name in names:
        folds=[pose_fold_maps[name][pose]["metrics"] for pose in shared_pose_ids]
        total=sum(int(fold["samples"]) for fold in folds)
        if total:
            grouped_scores[name]=float(np.sqrt(sum(fold["rmsCode"]**2*fold["samples"] for fold in folds)/total))
        results[name]["poseGroupedSelectionRmsCode"]=grouped_scores.get(name)
    exposure_scores={name:value["heldOutExposureTransfer"]["rmsCode"] for name,value in results.items()
                     if value["heldOutExposureTransfer"] is not None}
    pose_validation_complete=len(shared_pose_ids)>=3 and len(grouped_scores)==len(names)
    scores=grouped_scores if pose_validation_complete else exposure_scores
    selected=min(scores,key=scores.get) if scores else None
    return {"status":"exploratory" if selected and pose_validation_complete else "provisional",
            "scope":"fixed applied ISO; exposure-time transfer only; monitor code response is separate",
            "channelIndex":int(channel_index),"appliedExposureMetadata":"exposureTimeRatio and isoRatio per captured bracket",
            "blackLevelGauge":"additive output-code offset; response(1)=1; patch amplitude absorbs stationary unknown patch radiance",
            "validationSupport":"Exposure-level folds hold one applied exposure across patches; pose folds hold complete physical positions and all bracket clips, estimate each held-out patch amplitude from its base exposure only, and score its remaining exposure levels.",
            "patchGroups":len(groups),"exposureLevels":levels,"excludedSamples":excluded,
            "modelSelection":("lowest leave-one-physical-pose-out RMS; each held-out patch amplitude uses only its base-exposure sample"
                              if pose_validation_complete else
                              "provisional lowest held-out exposure-level RMS; independent pose support is insufficient"),
            "poseGroupedValidationStatus":"scored" if grouped_scores else "unavailable",
            "poseGroupedValidationPoseCount":len(pose_ids),
            "poseGroupedSharedSupport":{"poseIds":shared_pose_ids,
                                        "samplesByPose":({str(pose):int(pose_fold_maps[names[0]][pose]["metrics"]["samples"])
                                                          for pose in shared_pose_ids} if names else {}),
                                        "selectionSamples":int(sum(
                                            pose_fold_maps[names[0]][pose]["metrics"]["samples"]
                                            for pose in shared_pose_ids)) if names else 0},
            "poseGroupedSelectionEligible":pose_validation_complete,
            "selectionStatus":"pose-grouped-model-selection" if pose_validation_complete else
                              "provisional-exposure-level-selection-only" if selected else "unavailable",
            "selectedModel":selected,"models":results}


def powerlaw_response_luts(black_code, exponent, saturation_code=255, count=256):
    """Create forward/inverse LUTs for a normalized relative-linear power-law response."""
    black_code=float(black_code); exponent=float(exponent); saturation_code=float(saturation_code)
    if not np.isfinite([black_code,exponent,saturation_code]).all() or exponent<=0 or saturation_code<=black_code:
        raise ValueError("Response LUT needs finite black/saturation levels and a positive exponent.")
    linear=np.linspace(0.,1.,int(count))
    recorded=np.arange(int(count),dtype=np.float64)
    forward=black_code+(saturation_code-black_code)*linear**exponent
    inverse=np.clip((recorded-black_code)/(saturation_code-black_code),0.,1.)**(1./exponent)
    return {"forwardLinearToRecordedCode":forward.tolist(),
            "inverseRecordedCodeToRelativeLinear":inverse.tolist()}


def displayed_code_response_luts(offset_code, gain_code, gamma, count=256):
    """Forward/inverse LUTs for the separate display-code-to-decoded-code fit."""
    offset_code=float(offset_code);gain_code=float(gain_code);gamma=float(gamma);count=int(count)
    if count<2 or not np.isfinite([offset_code,gain_code,gamma]).all() or gain_code<=0 or gamma<=0:
        raise ValueError("Displayed-code response LUT needs finite offset, positive gain and gamma, and at least two entries.")
    displayed=np.linspace(0.,255.,count);captured=np.arange(count,dtype=np.float64)
    forward=offset_code+gain_code*(displayed/255.)**gamma
    inverse=np.clip((captured-offset_code)/gain_code,0.,1.)**(1./gamma)
    return {"forwardDisplayedCodeToCapturedCode":forward.tolist(),
            "inverseCapturedCodeToDisplayedRelativeCode":inverse.tolist(),
            "validInputCodeRange":[0.,255.],
            "validOutputCodeRange":[offset_code,min(255.,offset_code+gain_code)],
            "outsideRange":"inverse clips to relative displayed code 0..1"}


def _renderer_response_profiles(view_fits):
    """Build profile-keyed grayscale renderer LUTs from marker gray swatches.

    These LUTs model the decoded luma output of the captured display/camera
    pipeline. They are intentionally separate from spatial shading maps and
    are only eligible for clips with an exactly matching processing profile.
    """
    grouped = {}
    for item in view_fits:
        profile_id = item.get("processingProfileId")
        if profile_id:
            grouped.setdefault(profile_id, []).append(item)

    channel_names = ("red", "green", "blue")
    luma_weights = np.asarray([0.299, 0.587, 0.114], dtype=np.float64)
    levels = list(PHOTOMETRIC_LEVELS) + [255]
    result = {}
    for profile_id, items in sorted(grouped.items()):
        channel_parameters = {}
        for channel in channel_names:
            channel_parameters[channel] = {
                key: float(np.median([view["channels"][channel][key] for view in items]))
                for key in ("offsetCode", "gainCode", "gamma")
            }
        offsets = np.asarray([channel_parameters[name]["offsetCode"]
                              for name in channel_names])
        black_code = float(offsets @ luma_weights)
        response = {}
        for level in levels:
            code = float(level) / 255.0
            signal = np.asarray([
                channel_parameters[name]["gainCode"] * code **
                channel_parameters[name]["gamma"]
                for name in channel_names
            ])
            response[str(level)] = float(signal @ luma_weights)
        pose_ids = sorted({int(item["pose"]) for item in items if item.get("pose") is not None})
        renderer_model = {
            "status": "provisional",
            "model": "profiled-rgb-power-law-to-decoded-luma",
            "levels": levels,
            "response": response,
            "screenMap": [[1.0]],
            "cameraMap": [[1.0]],
            "blackCode": black_code,
            "fittedRgbPowerLawParameters": channel_parameters,
            "sourceProcessingProfileId": profile_id,
            "sourceViewCount": len(items),
            "sourcePoseIds": pose_ids,
            "responseSemantics": "captured-luma excursion above fitted black code for the displayed gray code",
            "validationStatus": "provisional; fitted from gray swatches without held-out pattern or pose transfer",
        }
        result[profile_id] = renderer_model
    return result


def _exposure_repeatability(measurements_by_group):
    """Compare repeated patch samples at the same applied exposure and ISO."""
    channels=("red","green","blue")
    paired={channel:[] for channel in channels}
    for (pose,patch),measurements in measurements_by_group.items():
        grouped={}
        for item in measurements:
            repeat=int(item.get("repeatIndex",0))
            if repeat<=0:
                continue
            exposure=item.get("exposureTimeRatio")
            iso=item.get("isoRatio")
            rgb=item.get("rgb")
            if exposure is None or iso is None or rgb is None or len(rgb)!=3:
                continue
            key=(float(exposure),float(iso))
            grouped.setdefault(key,{}).setdefault(repeat,[]).append(np.asarray(rgb,dtype=np.float64))
        for (exposure,iso),repeats in grouped.items():
            repeat_ids=sorted(repeats)
            if len(repeat_ids)<2:
                continue
            repeat_means={index:np.mean(repeats[index],axis=0) for index in repeat_ids}
            for first_index in range(len(repeat_ids)-1):
                for second_index in range(first_index+1,len(repeat_ids)):
                    delta=repeat_means[repeat_ids[first_index]]-repeat_means[repeat_ids[second_index]]
                    for channel_index,channel in enumerate(channels):
                        paired[channel].append({"pose":int(pose),"patchIndex":int(patch),
                                                "exposureTimeRatio":exposure,"isoRatio":iso,
                                                "repeatIndices":[repeat_ids[first_index],repeat_ids[second_index]],
                                                "differenceCode":float(delta[channel_index])})
    by_channel={}
    for channel,items in paired.items():
        values=np.asarray([item["differenceCode"] for item in items],dtype=np.float64)
        by_channel[channel]={"status":"estimated" if len(values) else "unavailable",
                             "pairedPatchSettings":len(values),
                             "poseCount":len({item["pose"] for item in items}),
                             "biasCode":float(np.mean(values)) if len(values) else None,
                             "maeCode":float(np.mean(np.abs(values))) if len(values) else None,
                             "rmsCode":float(np.sqrt(np.mean(values*values))) if len(values) else None,
                             "absoluteDifferenceP50P90P95Code":np.quantile(np.abs(values),[.5,.9,.95]).tolist()
                             if len(values) else None,
                             "byAppliedExposure":[
                                 {"exposureTimeRatio":float(exposure),"isoRatio":float(iso),
                                  "pairedPatchSettings":len(selected),
                                  "biasCode":float(np.mean([item["differenceCode"] for item in selected])),
                                  "rmsCode":float(np.sqrt(np.mean(np.square(
                                      [item["differenceCode"] for item in selected]))))}
                                 for exposure,iso in sorted({(item["exposureTimeRatio"],item["isoRatio"])
                                                             for item in items})
                                 for selected in [[item for item in items
                                                   if item["exposureTimeRatio"]==exposure
                                                   and item["isoRatio"]==iso]]]}
    available=[value for value in by_channel.values() if value["status"]=="estimated"]
    return {"status":"estimated" if available else "unavailable",
            "method":"paired differences between repeated patch medians at equal applied exposure-time and ISO ratios within a physical pose",
            "byChannel":by_channel,
            "interpretation":"Repeat differences include display drift, ISP variation, residual motion, patch sampling error and temporal noise; they are not a pure sensor-noise estimate."}


def estimate_effective_photometry(views, solution):
    """Fit the per-channel screen-code-to-video response from gray swatches."""
    from scipy.optimize import least_squares
    try:
        from .monitor_photometric_models import _processing_profile_id
    except ImportError:
        from monitor_photometric_models import _processing_profile_id

    if not solution or "cameraMatrix" not in solution:
        return {"status": "unavailable", "reason": "No fitted 720p240 camera model."}
    matrix = np.asarray(solution["cameraMatrix"], dtype=np.float64)
    distortion = np.asarray(solution["distortionOpenCV"], dtype=np.float64)
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    parameters = cv2.aruco.DetectorParameters()
    parameters.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    detector = cv2.aruco.ArucoDetector(dictionary, parameters)
    view_fits = []
    all_samples = {level: [] for level in PHOTOMETRIC_LEVELS}
    all_sample_counts = {level: 0 for level in PHOTOMETRIC_LEVELS}
    exposure_response_views = []
    pooled_exposure_measurements={}
    pooled_exposure_group_labels={}
    source_clip_paths=set()

    for view in views:
        video_path = Path(view.get("videoPath", ""))
        target_path = Path(view.get("targetPath", ""))
        patches = view.get("photometricPatches") or []
        if not patches or not video_path.is_file() or not target_path.is_file():
            continue
        observed_color = _calibration_video_median(video_path, matrix, distortion)
        target_image = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
        if observed_color is None or target_image is None:
            continue
        source_clip_paths.add(str(video_path.resolve()))
        target_markers = _detect_psf_markers(target_image, detector)
        observed_gray = cv2.cvtColor(observed_color, cv2.COLOR_BGR2GRAY)
        observed_markers = _detect_psf_markers(observed_gray, detector)
        common = sorted(target_markers.keys() & observed_markers.keys())
        if len(common) < 8:
            continue
        marker_centers = {marker_id: target_markers[marker_id].mean(axis=0) for marker_id in common}
        transforms = {
            marker_id: cv2.getPerspectiveTransform(
                target_markers[marker_id].astype(np.float32),
                observed_markers[marker_id].astype(np.float32),
            ) for marker_id in common
        }
        values_by_level = {level: [] for level in PHOTOMETRIC_LEVELS}
        for patch in patches:
            level = int(patch["level"])
            if level not in values_by_level:
                continue
            width, height = int(patch["width"]), int(patch["height"])
            if width < 6 or height < 6:
                continue
            x, y = int(patch["x"]), int(patch["y"])
            center = np.array([x+(width-1)/2, y+(height-1)/2])
            marker_id = min(common, key=lambda item: np.linalg.norm(marker_centers[item]-center))
            patch_to_target = np.float64([[1,0,x],[0,1,y],[0,0,1]])
            patch_to_image = transforms[marker_id] @ patch_to_target
            image_to_patch = np.linalg.inv(patch_to_image)
            rectified = cv2.warpPerspective(
                observed_color, image_to_patch, (width, height), flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
            inner = rectified[height//4:height-height//4, width//4:width-width//4]
            if inner.size:
                values_by_level[level].append(np.median(inner.reshape(-1, 3), axis=0))

        levels, rgb_values, counts = [], [], []
        for level in PHOTOMETRIC_LEVELS:
            samples = values_by_level[level]
            if len(samples) < 3:
                continue
            bgr = np.median(np.asarray(samples), axis=0)
            levels.append(level)
            rgb_values.append(bgr[::-1])
            counts.append(len(samples))
            all_samples[level].append(bgr[::-1])
            all_sample_counts[level] += len(samples)
        if len(levels) < 8:
            continue

        x_codes = np.asarray(levels, dtype=np.float64)/255.
        captured = np.asarray(rgb_values, dtype=np.float64)
        channel_fits = {}
        for channel_index, channel in enumerate(("red", "green", "blue")):
            y_codes = captured[:, channel_index]

            def residual(parameters):
                offset, gain, gamma = parameters
                return (offset+gain*np.power(x_codes, gamma)-y_codes)/16.

            fit = least_squares(residual, [0, 255, 1.8], bounds=([-32, 40, .35], [100, 400, 4]),
                                loss="soft_l1", max_nfev=100)
            offset, gain, gamma = map(float, fit.x)
            channel_fits[channel] = {"gamma": gamma, "offsetCode": offset, "gainCode": gain}
        profile = view.get("profile") or {}
        profile_id = None
        if profile.get("exposureTimeNs") is not None and profile.get("iso") is not None:
            profile_id = _processing_profile_id(
                "high-speed-h264", {"profile": profile})
        view_fits.append({"pose": view.get("pose"),
                          "processingProfileId": profile_id,
                          "channels": channel_fits, "levels": levels,
                          "capturedRgb": captured.tolist(), "sampleCounts": counts})

        brackets = view.get("photometricBrackets") or [{
            "videoPath":str(video_path), "exposureTimeNs":view["profile"].get("exposureTimeNs"),
            "iso":view["profile"].get("iso"), "label":"base",
        }]
        reference_product = int((view["profile"].get("appliedExposureSummary") or {}).get(
            "exposureProduct", int(view["profile"].get("exposureTimeNs") or 0) * int(view["profile"].get("iso") or 0)))
        if reference_product <= 0 or len(brackets) < 3:
            continue
        measurements_by_patch = {}
        applied_brackets = []
        for bracket in brackets:
            bracket_path = Path(bracket.get("videoPath", ""))
            exposure_product = int(bracket.get("exposureProduct") or (
                int(bracket.get("exposureTimeNs") or 0)*int(bracket.get("iso") or 0)))
            if exposure_product <= 0 or not bracket_path.is_file():
                continue
            source_clip_paths.add(str(bracket_path.resolve()))
            bracket_image = _calibration_video_median(bracket_path, matrix, distortion)
            if bracket_image is None:
                continue
            bracket_samples = _sample_photometric_patches(bracket_image, target_image, patches, detector)
            applied_brackets.append({
                "label":bracket.get("label", "capture"),
                "repeatIndex":int(bracket.get("repeatIndex",0)),
                "videoPath":str(bracket_path.resolve()),
                "exposureProductRatio":exposure_product/reference_product,
                "exposureTimeNs":int(bracket["exposureTimeNs"]), "iso":int(bracket["iso"]),
                "appliedFrameStats":(bracket.get("profile") or {}).get("appliedExposureSummary"),
            })
            for sample in bracket_samples:
                measurement={
                    "exposureRatio":exposure_product/reference_product,
                    "exposureTimeRatio":float(bracket["exposureTimeNs"])/max(float(view["profile"].get("exposureTimeNs") or 1),1),
                    "isoRatio":float(bracket["iso"])/max(float(view["profile"].get("iso") or 1),1),
                    "rgb":sample["rgb"], "inputCode":sample["inputCode"],
                    "label":bracket.get("label", "capture"),
                    "repeatIndex":int(bracket.get("repeatIndex",0)),
                }
                measurements_by_patch.setdefault(sample["patchIndex"], []).append(measurement)
                global_key=(int(view["pose"]),int(sample["patchIndex"]))
                pooled_exposure_measurements.setdefault(global_key,[]).append(measurement)
                pooled_exposure_group_labels[global_key]=int(view["pose"])

        channel_exponents,equal_ev_residuals = fit_fixed_iso_exposure_powerlaw(measurements_by_patch)
        channel_model_comparisons = {
            channel:fit_exposure_response_model_comparison(measurements_by_patch,index)
            for channel,index in {"red":0,"green":1,"blue":2}.items()
        } if len(applied_brackets)>=3 else {}
        if len(applied_brackets) >= 3:
            exposure_response_views.append({
                "pose":int(view["pose"]), "settings":applied_brackets,
                "channels":channel_exponents,
                "modelComparisonsByChannel":channel_model_comparisons,
                "repeatability":_exposure_repeatability({(int(view["pose"]),int(patch)):values
                                                          for patch,values in measurements_by_patch.items()}),
                "sourceClipPaths":[item["videoPath"] for item in applied_brackets],
                "equalEvResiduals":{channel:float(np.median(values)) if values else None
                                    for channel, values in equal_ev_residuals.items()},
            })

    pooled_model_comparisons={
        channel:fit_exposure_response_model_comparison(
            pooled_exposure_measurements,index,group_labels=pooled_exposure_group_labels)
        for channel,index in {"red":0,"green":1,"blue":2}.items()
    } if pooled_exposure_measurements else {}
    pooled_channel_exponents,pooled_equal_ev_residuals=(
        fit_fixed_iso_exposure_powerlaw(pooled_exposure_measurements)
        if pooled_exposure_measurements else ({},{})
    )

    if not view_fits:
        return {"status": "unavailable", "reason": "No views had enough matched gray swatches."}

    channels = {}
    for channel in ("red", "green", "blue"):
        gamma = np.asarray([item["channels"][channel]["gamma"] for item in view_fits])
        offset = np.asarray([item["channels"][channel]["offsetCode"] for item in view_fits])
        gain = np.asarray([item["channels"][channel]["gainCode"] for item in view_fits])
        channels[channel] = {
            "effectiveGamma": float(np.median(gamma)),
            "gammaP10P90": np.quantile(gamma, [.1, .9]).tolist(),
            "inverseResponseExponent": float(1/np.median(gamma)),
            "offsetCode": float(np.median(offset)),
            "gainCode": float(np.median(gain)),
            "gainP10P90": np.quantile(gain, [.1, .9]).tolist(),
        }
        offset_code=channels[channel]["offsetCode"]
        gain_code=channels[channel]["gainCode"]
        gamma_code=channels[channel]["effectiveGamma"]
        channels[channel]["displayCodeResponseLuts"]={
            "axis":{"input":"displayed grayscale code 0..255","output":"decoded RGB code 0..255"},
            **displayed_code_response_luts(offset_code,gain_code,gamma_code),
            "interpretation":"end-to-end code response, not a camera-linearization curve"}
    gain_rgb = np.asarray([channels[channel]["gainCode"] for channel in ("red", "green", "blue")])
    gain_rgb /= np.mean(gain_rgb)
    for index, channel in enumerate(("red", "green", "blue")):
        channels[channel]["relativeGain"] = float(gain_rgb[index])
        channels[channel]["inverseGainCorrection"] = float(1/gain_rgb[index])

    exposure_response = {"status":"unavailable", "reason":"No multi-exposure views had enough usable swatches."}
    if pooled_model_comparisons:
        exposure_channels={};renderer_channels={}
        for channel,comparison in pooled_model_comparisons.items():
            selected=comparison.get("selectedModel")
            if not selected or selected not in comparison.get("models",{}):
                continue
            model_result=comparison["models"][selected]
            full=model_result["fullFit"]
            response_curve=full.get("responseCurve") or {}
            ratios=np.asarray(response_curve.get("exposureTimeRatios",[]),dtype=float)
            relative=np.asarray(response_curve.get("relativeResponse",[]),dtype=float)
            if len(ratios)<2 or len(relative)!=len(ratios):
                continue
            inverse_order=np.argsort(relative,kind="stable")
            grouped_validation=model_result.get("heldOutPoseTransfer")
            lo_po_fits=[fold.get("trainingFit") or {} for fold in model_result.get("heldOutPoseFolds",[])]
            black_jackknife=[float(item["blackCode"]) for item in lo_po_fits
                             if item.get("blackCode") is not None]
            exponent_jackknife=[float(item["exposureResponseExponent"]) for item in lo_po_fits
                                if item.get("exposureResponseExponent") is not None]
            legacy=pooled_channel_exponents.get(channel,{})
            equal_ev=pooled_equal_ev_residuals.get(channel)
            exposure_channels[channel]={
                "selectedModel":selected,"blackCode":float(full["blackCode"]),
                "exposureResponseExponent":full.get("exposureResponseExponent"),
                "legacyPowerLawExponent":legacy.get("exponent"),
                "legacyPowerLawBlackCode":legacy.get("blackCode"),
                "equalEvIsoPairResidualCode":equal_ev,
                "heldOutPoseTransfer":grouped_validation,
                "poseJackknifeBlackCodeRange":[min(black_jackknife),max(black_jackknife)] if black_jackknife else None,
                "poseJackknifeExponentRange":[min(exponent_jackknife),max(exponent_jackknife)] if exponent_jackknife else None,
            }
            renderer_channels[channel]={
                "blackCode":float(full["blackCode"]),
                "normalization":"relativeResponse(1)=1; recordedCode=blackCode+patchAmplitude*relativeResponse",
                "forward":{"input":"relative applied exposure time at fixed ISO",
                           "inputUnits":"exposureTimeRatio","exposureTimeRatios":ratios.tolist(),
                           "output":"relative recorded-code excursion per stationary patch",
                           "relativeResponse":relative.tolist()},
                "inverse":{"input":"relative recorded-code excursion per stationary patch",
                           "relativeResponse":relative[inverse_order].tolist(),
                           "exposureTimeRatios":ratios[inverse_order].tolist()},
                "validExposureTimeRatioRange":[float(ratios.min()),float(ratios.max())],
                "validRelativeResponseRange":[float(relative.min()),float(relative.max())],
                "interpolation":"piecewise linear in log exposure ratio; inverse is piecewise linear in relative response",
                "extrapolation":"unsupported",
                "model":selected,
            }
        comparison_validation=("leave-one-physical-pose-out; all clips at a pose held out together"
                              if exposure_channels and all(item.get("poseGroupedSelectionEligible")
                                                           for item in pooled_model_comparisons.values())
                              else "provisional; only held-out exposure-level comparison is available")
        exposure_response={
            "status":"provisional" if exposure_channels else "unavailable",
            "reason":None if exposure_channels else "No exposure-response family met the sample and held-out support requirements.",
            "model":"shared-fixed-ISO-response-with-free-patch-amplitudes",
            "channels":exposure_channels,
            "views":len(exposure_response_views),
            "cameraPositions":sorted({int(item["pose"]) for item in exposure_response_views}),
            "modelComparisonsByChannel":pooled_model_comparisons,
            "modelComparisonsByView":[{"pose":item["pose"],"channels":item.get("modelComparisonsByChannel",{})}
                                      for item in exposure_response_views],
            "repeatability":_exposure_repeatability(pooled_exposure_measurements),
            "sourceClipPaths":sorted(source_clip_paths),
            "method":"Shared channel response and unknown stationary-patch amplitudes fit from applied exposure-time brackets at fixed ISO; higher-ISO equal-EV observations are reported separately.",
            "validationStatus":comparison_validation,
        }
        if renderer_channels:
            exposure_response["rendererCurve"]={
                "status":"provisional","model":"selected-heldout-fixed-ISO-exposure-response-by-channel",
                "scope":"effective decoded RGB exposure transfer; not an absolute scene-radiance calibration",
                "normalization":"per-patch relative response is one at base exposure; absolute patch radiance and common scale remain unidentified",
                "captureProfile":{"exposureTimeNs":views[0]["profile"].get("exposureTimeNs"),
                                  "iso":views[0]["profile"].get("iso")},
                "channels":renderer_channels,
                "isoDependence":{"model":"equal-exposure-product higher-ISO diagnostic; not pooled into the fixed-ISO curve",
                                 "equalEvResidualCodeByChannel":pooled_equal_ev_residuals},
                "limitations":["Exposure ratio is supported only over each channel's measured range; values outside it are unsupported.",
                               "The response is normalized relative exposure transfer with free patch amplitudes, not a universal radiance-to-code curve.",
                               "An independent session-level final test and real exposure brackets are still required before renderer use."]}

    response_samples = []
    for level in PHOTOMETRIC_LEVELS:
        samples = all_samples[level]
        if not samples:
            continue
        response_samples.append({
            "inputCode": level,
            "capturedMedianRgb": np.median(np.asarray(samples), axis=0).tolist(),
            "patches": all_sample_counts[level],
        })
    gamma_values = [item["channels"][channel]["gamma"]
                    for item in view_fits for channel in ("red", "green", "blue")]
    source_clip_paths=sorted(source_clip_paths)
    return {
        "status": "estimated",
        "sourceClipCount":len(source_clip_paths),"sourceClipPaths":source_clip_paths,
        "sourceDatasetIds":sorted({source_dataset_id(path) for path in source_clip_paths}),
        "validationStatus":"provisional; no held-out exposure, patch, clip or independent physical-pose validation is available for this end-to-end code-response fit",
        "model": "per-channel-offset-plus-power-law",
        "inputDomain": "Displayed grayscale code value, 0 to 255.",
        "outputDomain": "Captured 720p240 video RGB code value, 0 to 255.",
        "colorConvention":{"channelOrder":"RGB; OpenCV VideoCapture BGR output is reordered",
                           "range":"decoded 8-bit code 0..255; source range tags are recorded per clip but no additional range normalization is applied",
                           "transfer":"decoder output transfer; not converted to camera-linear radiance",
                           "status":"effective decoded color response; camera/encoder transfer metadata may be unspecified"},
        "scope": "Displayed-code response is end-to-end; the separate exposure-bracket response estimates camera/ISP sensitivity while cancelling each swatch's fixed monitor brightness.",
        "channels": channels,
        "responseSamples": response_samples,
        "views": len(view_fits),
        "patches": int(sum(sum(item["sampleCounts"]) for item in view_fits)),
        "medianEffectiveGamma": float(np.median(gamma_values)),
        "rendererModelsByProcessingProfile": _renderer_response_profiles(view_fits),
        "exposureBracketResponse": exposure_response,
        "method": "Distributed known gray swatches are locally rectified from matched ArUco features; each view and color channel gets its own offset, gain and gamma fit.",
    }


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False)+"\n")
    temporary.replace(path)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda:handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_dataset_id(path):
    resolved=Path(path).expanduser().resolve()
    for parent in resolved.parents:
        if parent.name.startswith("position-"):
            return str(parent.parent)
    return str(resolved.parent)


def write_capture_integrity(capture_folder, session_root, target_path=None):
    """Append hashes for a completed capture without rewriting prior media entries."""
    session_root = Path(session_root)
    capture_folder = Path(capture_folder)
    manifest_path = session_root / "dataset-integrity.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError,json.JSONDecodeError) as error:
            raise RuntimeError(f"Existing dataset integrity manifest is unreadable: {error}") from error
    else:
        manifest = {"schema":"monitor-camera-dataset-integrity/v1", "files":[]}
    indexed = {item["path"]:item for item in manifest.get("files",[])}
    transfer_path = session_root / "media-transfers.json"
    transfer_hashes = {}
    if transfer_path.is_file():
        try:
            transfers = json.loads(transfer_path.read_text()).get("transfers",[])
            transfer_hashes = {item["path"]:item for item in transfers if item.get("sha256Verified")}
        except (OSError,json.JSONDecodeError):
            transfer_hashes = {}
    candidates = [path for path in capture_folder.rglob("*") if path.is_file()]
    if target_path is not None:
        candidates.append(Path(target_path))
    session_files = [session_root/"calibration.json",session_root/"media-transfers.json"]
    session_files.extend(session_root.glob("*.npz"))
    session_files.extend(session_root.glob("*.npy"))
    session_files.extend(session_root.glob("preview-position-*.png"))
    session_files.extend(session_root.glob("preview-position-*.json"))
    for session_file in session_files:
        if session_file.is_file():
            candidates.append(session_file)
    for path in sorted(set(candidates)):
        relative = path.resolve().relative_to(session_root.resolve()).as_posix()
        transfer = transfer_hashes.get(relative)
        digest = transfer["sha256"] if transfer else sha256_file(path)
        indexed[relative] = {"path":relative,"bytes":path.stat().st_size,"sha256":digest,
                             "transferSha256Verified":bool(transfer)}
    manifest["files"] = [indexed[key] for key in sorted(indexed)]
    manifest["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())
    write_json(manifest_path,manifest)
    return manifest


def refresh_dataset_integrity(session_root):
    """Refresh hashes for session-level reports and model sidecars after final fitting."""
    session_root = Path(session_root)
    manifest_path = session_root / "dataset-integrity.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Existing dataset integrity manifest is unreadable: {error}") from error
        if manifest.get("schema") != "monitor-camera-dataset-integrity/v1":
            raise RuntimeError("Existing dataset integrity manifest has an unsupported schema.")
    else:
        manifest = {"schema":"monitor-camera-dataset-integrity/v1", "files":[]}
    indexed = {item["path"]:item for item in manifest.get("files",[])}
    transfer_path = session_root / "media-transfers.json"
    transfer_hashes = {}
    if transfer_path.is_file():
        try:
            transfers = json.loads(transfer_path.read_text()).get("transfers",[])
            transfer_hashes = {item["path"]:item for item in transfers if item.get("sha256Verified")}
        except (OSError,json.JSONDecodeError):
            transfer_hashes = {}
    session_files = [session_root/"calibration.json", transfer_path]
    session_files.extend(session_root.glob("*.npz"))
    session_files.extend(session_root.glob("*.npy"))
    session_files.extend(session_root.glob("preview-position-*.png"))
    session_files.extend(session_root.glob("preview-position-*.json"))
    for path in sorted({path for path in session_files if path.is_file()}):
        relative = path.resolve().relative_to(session_root.resolve()).as_posix()
        transfer = transfer_hashes.get(relative)
        digest = transfer["sha256"] if transfer else sha256_file(path)
        indexed[relative] = {"path":relative,"bytes":path.stat().st_size,"sha256":digest,
                             "transferSha256Verified":bool(transfer)}
    manifest["files"] = [indexed[key] for key in sorted(indexed)]
    manifest["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())
    write_json(manifest_path,manifest)
    return manifest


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
    by_pose, drift, all_heldout_errors = [], [], []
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
        all_heldout_errors.extend(errors)
        by_pose.append({"pose":group, "rmsPx":float(np.sqrt(np.mean(np.square(errors)))), "corners":len(errors)})
    held = max(item["rmsPx"] for item in by_pose)
    pooled_held = float(np.sqrt(np.mean(np.square(all_heldout_errors))))
    stable = max(drift)
    passed = held <= target and stable <= max(1., 2*target) and occupied == 9 and min(edge) >= 8 and spread >= 20
    return {"cameraMatrix":matrix.tolist(), "distortionOpenCV":dist.ravel().tolist(),
            "imageSize":size.tolist(), "pixelOrigin":"top-left pixel center (0,0)", "fitRmsPx":float(rms),
            "pooledHeldOutRmsPx":pooled_held, "worstHeldOutRmsPx":held,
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


def applied_exposure_summary(sidecar):
    metadata = sidecar.get("frameMetadata") or {}
    layout = metadata.get("layout", [])
    frames = metadata.get("frames", [])
    if not frames or "exposureTimeNs" not in layout or "iso" not in layout:
        return None
    exposure_index, iso_index = layout.index("exposureTimeNs"), layout.index("iso")
    duration_index = layout.index("frameDurationNs") if "frameDurationNs" in layout else None
    pairs = []
    for row in frames:
        if len(row) <= max(exposure_index, iso_index):
            continue
        if duration_index is not None and (len(row) <= duration_index or not row[duration_index] or row[duration_index] >= 10_000_000):
            continue
        exposure, iso = row[exposure_index], row[iso_index]
        if exposure and iso:
            pairs.append((int(exposure), int(iso)))
    if len(pairs) < 4:
        return None
    exposure = np.asarray([pair[0] for pair in pairs], dtype=np.float64)
    iso = np.asarray([pair[1] for pair in pairs], dtype=np.float64)
    product = exposure*iso
    return {
        "sampleCount":len(pairs),
        "exposureTimeNs":int(round(np.median(exposure))),
        "exposureTimeNsP10P90":np.quantile(exposure, [.1, .9]).astype(int).tolist(),
        "iso":int(round(np.median(iso))),
        "isoP10P90":np.quantile(iso, [.1, .9]).astype(int).tolist(),
        "exposureProduct":int(round(np.median(product))),
    }


def signature(profile):
    keys = ("cameraId", "physicalCameraId", "focalLengthMm", "cropRegion", "zoomRatio",
            "distortionCorrectionMode", "rotateAndCrop", "videoStabilizationMode", "opticalStabilizationMode")
    return tuple(profile.get(key) for key in keys)


def _audit_capture_timing(capture):
    """Summarize sensor and encoded clocks independently for one saved clip."""
    metadata=capture.get("frameMetadata") or {}
    layout=metadata.get("layout") or []
    rows=metadata.get("frames") or []
    stride=metadata.get("captureResultSamplingStride")
    indexes={key:layout.index(key) for key in (
        "sensorTimestampNs","frameDurationNs","exposureTimeNs","rollingShutterSkewNs") if key in layout}
    result_samples=[]
    for row in rows:
        values={key:row[index] for key,index in indexes.items() if len(row)>index and row[index] is not None}
        if values:
            result_samples.append(values)
    sensor_times=np.asarray([sample["sensorTimestampNs"] for sample in result_samples
                             if sample.get("sensorTimestampNs") is not None],dtype=np.float64)
    timestamp_steps=np.diff(sensor_times) if len(sensor_times)>1 else np.asarray([],dtype=np.float64)
    positive_steps=timestamp_steps[timestamp_steps>0]
    frame_durations=np.asarray([sample["frameDurationNs"] for sample in result_samples
                                if sample.get("frameDurationNs") is not None and sample["frameDurationNs"]>0],dtype=np.float64)
    exposures=np.asarray([sample["exposureTimeNs"] for sample in result_samples
                          if sample.get("exposureTimeNs") is not None and sample["exposureTimeNs"]>0],dtype=np.float64)
    skew=np.asarray([sample["rollingShutterSkewNs"] for sample in result_samples
                     if sample.get("rollingShutterSkewNs") is not None],dtype=np.float64)
    p50_frame=float(np.median(frame_durations)) if len(frame_durations) else None
    sensor_fps=(float(1e9*int(stride)/np.median(positive_steps))
                if stride and len(positive_steps) else None)
    sensor_monotonic=bool(len(sensor_times)>1 and np.all(timestamp_steps>=0))
    sensor_span=float(sensor_times[-1]-sensor_times[0]) if sensor_monotonic else None
    estimated_sensor_count=(float(sensor_span/p50_frame+1.)
                            if sensor_span is not None and p50_frame and p50_frame>0 else None)
    video=capture.get("videoMetadata") or {}
    pts=np.asarray(video.get("frameTimestampsSeconds") or [],dtype=np.float64)
    pts_steps=np.diff(pts) if len(pts)>1 else np.asarray([],dtype=np.float64)
    pts_span=float(pts[-1]-pts[0]) if len(pts)>1 and np.all(pts_steps>=0) else None
    duration=video.get("durationSeconds")
    if duration is None and pts_span is not None:
        duration=pts_span
    decoded_count=video.get("decodedFrameCount")
    encoded_fps=(float((int(decoded_count)-1)/pts_span)
                 if decoded_count is not None and int(decoded_count)>1 and pts_span and pts_span>0 else None)
    expected_count=(float(float(duration)*sensor_fps)
                    if duration is not None and sensor_fps is not None else None)
    count_ratio=(float(int(decoded_count)/expected_count)
                 if decoded_count is not None and expected_count and expected_count>0 else None)
    def quantiles(values):
        return np.quantile(values,[.1,.5,.9]).astype(int).tolist() if len(values) else None
    if sensor_times.size or pts.size:
        status="metadata-derived-provisional"
    else:
        status="unavailable"
    return {"status":status,"pose":capture.get("pose"),"target":capture.get("target"),
            "sourceClipPath":(str(Path(capture["videoPath"]).expanduser().resolve())
                              if capture.get("videoPath") else None),
            "sourceDatasetId":(source_dataset_id(capture["videoPath"]) if capture.get("videoPath") else None),
            "captureResultSamplingStride":int(stride) if stride is not None else None,
            "sampledCaptureResultCount":len(result_samples),
            "sensorTimestampSpanNs":sensor_span,
            "sensorTimestampSequenceMonotonic":sensor_monotonic if len(sensor_times)>1 else None,
            "sensorTimestampIntervalNs":{"medianPositive":float(np.median(positive_steps)) if len(positive_steps) else None,
                                         "p01Positive":float(np.quantile(positive_steps,.01)) if len(positive_steps) else None,
                                         "p99Positive":float(np.quantile(positive_steps,.99)) if len(positive_steps) else None,
                                         "duplicateCount":int(np.count_nonzero(timestamp_steps==0)),
                                         "reorderedCount":int(np.count_nonzero(timestamp_steps<0))},
            "sensorFpsFromTimestampStride":sensor_fps,
            "frameDurationNsP10P50P90":quantiles(frame_durations),
            "estimatedSensorFramesOverMetadataSpan":estimated_sensor_count,
            "exposureTimeNsP10P50P90":quantiles(exposures),
            "rollingShutterSkewNsP10P50P90":quantiles(skew),
            "encoded":{"probeStatus":video.get("status"),"decodedFrameCount":decoded_count,
                       "containerDurationSeconds":duration,"presentationTimestampSpanSeconds":pts_span,
                       "streamTimeBase":video.get("timeBase"),
                       "streamStartPts":video.get("streamStartPts"),
                       "streamStartTimeSeconds":video.get("streamStartTimeSeconds"),
                       "formatStartTimeSeconds":video.get("formatStartTimeSeconds"),
                       "streamDurationTicks":video.get("streamDurationTicks"),
                       "presentationPts":video.get("frameBestEffortPts"),
                       "packetPts":video.get("framePts"),"packetDts":video.get("frameDts"),
                       "packetDurationTicks":video.get("frameDurationTicks"),
                       "frameOrderConvention":"ffprobe show_frames order; best-effort PTS is used for presentation intervals",
                       "presentationTimestampIntervals":video.get("timestampIntervalSeconds"),
                       "observedEncodedFpsFromPts":encoded_fps,
                       "decodedToSensorRateCountRatioApproximate":count_ratio},
            "sensorToEncodedCorrespondence":"not-established",
            "countComparisonMeaning":"The count ratio uses container duration and sampled sensor FPS only; recording start/stop latency and per-frame correspondence are unknown, so it is not a dropped-frame rate."}


def summarize_exposure_timing(views):
    """Summarize available clocks and shutter metadata without inventing line timing."""
    samples = []
    media = []
    profiles = []
    strides = []
    capture_audits=[]
    for view in views:
        for capture in view.get("photometricCaptures") or []:
            if capture.get("captureMode") != "constrained-high-speed-240fps":
                continue
            profile = capture.get("profile") or {}
            profiles.append(profile)
            frames = capture.get("frameMetadata") or {}
            if frames.get("captureResultSamplingStride") is not None:
                strides.append(int(frames["captureResultSamplingStride"]))
            layout = frames.get("layout") or []
            rows = frames.get("frames") or []
            indexes = {key:layout.index(key) for key in (
                "sensorTimestampNs","exposureTimeNs","frameDurationNs","rollingShutterSkewNs")
                if key in layout}
            for row in rows:
                if "sensorTimestampNs" not in indexes or len(row) <= max(indexes.values()):
                    continue
                samples.append({key:row[index] for key,index in indexes.items()})
            media.append(capture.get("videoMetadata") or {})
            capture_audits.append(_audit_capture_timing(capture))
    timestamps = np.asarray([item["sensorTimestampNs"] for item in samples
                             if item.get("sensorTimestampNs") is not None], dtype=np.float64)
    intervals = np.diff(timestamps) if len(timestamps)>1 else np.asarray([])
    skew = [item["rollingShutterSkewNs"] for item in samples
            if item.get("rollingShutterSkewNs") is not None]
    exposure = [item["exposureTimeNs"] for item in samples
                if item.get("exposureTimeNs") is not None]
    frame_duration = [item["frameDurationNs"] for item in samples
                      if item.get("frameDurationNs") is not None]
    return {
        "status":"metadata-derived-provisional" if samples else "unavailable",
        "sensorTimestampSource":next((item.get("sensorTimestampSource") for item in profiles
                                       if item.get("sensorTimestampSource") is not None),None),
        "sampledCaptureResultCount":len(samples),
        "sensorTimestampIntervalsNs":{
            "median":float(np.median(intervals)) if len(intervals) else None,
            "p01":float(np.quantile(intervals,.01)) if len(intervals) else None,
            "p99":float(np.quantile(intervals,.99)) if len(intervals) else None,
            "captureResultSamplingStrideValues":sorted(set(strides))},
        "exposureDurationNsP10P50P90":np.quantile(exposure,[.1,.5,.9]).astype(int).tolist() if exposure else None,
        "frameDurationNsP10P50P90":np.quantile(frame_duration,[.1,.5,.9]).astype(int).tolist() if frame_duration else None,
        "rollingShutterSkewNsP10P50P90":np.quantile(skew,[.1,.5,.9]).astype(int).tolist() if skew else None,
        "sensorGeometry":{"activeArray":next((item.get("activeArray") for item in profiles if item.get("activeArray")),None),
                          "preCorrectionActiveArray":next((item.get("preCorrectionActiveArray") for item in profiles if item.get("preCorrectionActiveArray")),None),
                          "pixelArraySize":next((item.get("pixelArraySize") for item in profiles if item.get("pixelArraySize")),None),
                          "cropRegion":next((item.get("cropRegion") for item in profiles if item.get("cropRegion")),None),
                          "sensorOrientationDeg":next((item.get("sensorOrientationDeg") for item in profiles if item.get("sensorOrientationDeg") is not None),None)},
        "encodedFrameDiagnostics":{"probeAvailableCaptures":sum(item.get("status")=="available" for item in media),
                                   "frameTypeCounts":{kind:int(sum((item.get("frameTypeCounts") or {}).get(kind,0) for item in media))
                                                       for kind in sorted({kind for item in media for kind in (item.get("frameTypeCounts") or {})})},
                                   "presentationTimestampStatus":"container presentation timestamps are recorded when ffprobe is available; sensor-to-frame correspondence is not established",
                                   "captureClockAudits":capture_audits},
        "timingModel":{"status":"unavailable",
                        "reason":"Exposure start/midpoint/end and row timing are not derived until encoded-frame correspondence and sensor-row to output-row/crop mapping are validated.",
                        "originalDistortedCoordinates":"unavailable",
                        "rectifiedCoordinates":"unavailable",
                        "externalTimingTarget":"optional future empirical calibration mode"},
        "limitations":["Sensor timestamps are sampled at the reported capture-result stride; this is not a complete sensor frame log.",
                        "Presentation timestamps and frame-type counts do not establish which sensor result produced an encoded frame.",
                        "Rolling-shutter skew is retained as reported metadata and is not divided by output-image height."]}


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


class CaptureMotionRejected(Exception):
    """The current attempt cannot be used as a stationary observation."""


class CaptureStopped(Exception):
    """The monitor target was closed before acquisition finished."""


class Capture:
    def __init__(self, args):
        self.args = args
        self.controller = None
        self.focus = args.photo_focus
        self.motion = None
        self.stop_requested = threading.Event()

    def require_target(self):
        if self.stop_requested.is_set():
            raise CaptureStopped("The session ended before this capture finished.")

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
        if args.unguided:
            if not c.evaluate("typeof MonitorCamera.setUnguided === 'function'"):
                raise RuntimeError("Update the phone companion by relaunching with --unguided --install.")
            c.evaluate("MonitorCamera.setUnguided(true)")
        else:
            c.evaluate("MonitorCamera.setUnguided?.(false)")
        self.fast_exposure_available = c.evaluate("typeof MonitorCamera.exposure === 'function'")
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

    def status(self, title, description, progress=-2):
        values = ",".join(json.dumps(value) for value in (title,description))
        if self.args.unguided:
            self.controller.evaluate(f"MonitorCamera.captureStatus({values},{progress})")
        else:
            self.controller.evaluate(f"MonitorCamera.status({values})")

    def start_motion_guard(self):
        state = self.read("startMotion", str(time.time_ns()))
        # Android sensor types 4 and 10 are the calibrated gyroscope and
        # linear acceleration. Even with gravity removed, the latter can have
        # a nonzero offset that changes with the phone's orientation.
        self.motion = {"last": state["startElapsedRealtimeNs"], "over_limit_since": {},
                       "linear_baseline": None}
        time.sleep(.20)
        batch = self.read("drainMotion")
        linear = [row[5:8] for row in batch["samples"]
                  if row[0] == 10 and None not in row[5:8]]
        if len(linear) >= 5:
            self.motion["linear_baseline"] = np.median(linear, axis=0).tolist()
        self.check_motion(batch=batch)

    def check_motion(self, *, stop=False, batch=None):
        if self.motion is None:
            return
        motion = self.motion
        if stop:
            self.motion = None
        if batch is None:
            batch = self.read("stopMotion" if stop else "drainMotion")
        if motion.get("reason"):
            raise CaptureMotionRejected(motion["reason"])
        if batch["droppedSamples"]:
            motion["reason"] = "The phone's motion sensor buffer overflowed."
        for kind, stamp, _, _, _, *values in batch["samples"]:
            limit = {4: .06, 10: .18}.get(kind)
            if limit is None or any(value is None for value in values[:3]):
                continue
            motion["last"] = max(motion["last"], stamp)
            if kind == 10:
                baseline = motion["linear_baseline"]
                if baseline is None:
                    continue
                values = [value-offset for value, offset in zip(values, baseline)]
            above = sum(value * value for value in values[:3]) > limit * limit
            if above:
                since = motion["over_limit_since"].setdefault(kind, stamp)
                if stamp - since >= 20_000_000:
                    motion["reason"] = "The phone moved during capture."
                    break
            else:
                motion["over_limit_since"].pop(kind, None)
        if batch["elapsedRealtimeNs"] - motion["last"] > 600_000_000:
            motion["reason"] = "The phone's motion sensor stopped reporting."
        if motion.get("reason"):
            raise CaptureMotionRejected(motion["reason"])

    def motion_wait(self, duration):
        deadline = time.monotonic() + duration
        while True:
            self.require_target()
            self.check_motion()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(.12, remaining))

    def verify_capture_position(self, pattern, reference):
        # The marker target is back on screen. Check for slow translation or
        # drift that may have stayed below the inertial sensor thresholds.
        for _ in range(6):
            self.require_target()
            preview = self.preview(pattern)
            if (preview and marker_motion(reference, preview[1]) <= PREVIEW_MOTION_THRESHOLD_PX):
                return
            self.motion_wait(.25)
        raise CaptureMotionRejected("The markers shifted or disappeared during capture.")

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
        if self.args.unguided:
            # Keep the camera's pixel axes. Rotating the monitor upright
            # removes real camera roll and resampling changes the intrinsics.
            return image, pattern.detect(image)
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
        remote_hash = c.evaluate("MonitorCamera.sha256(" + json.dumps(name) + ")")
        if not isinstance(remote_hash,str) or not re.fullmatch(r"[0-9a-f]{64}",remote_hash):
            raise RuntimeError("The companion could not provide a SHA-256 for this capture; the source remains on the phone. Rebuild and install the latest standalone companion.")
        partial = path.with_name(path.name+".partial")
        with partial.open("wb") as handle:
            subprocess.run([c.adb, "-s", c.serial, "exec-out", "run-as", PACKAGE,
                            "cat", f"files/developer-captures/{name}"], stdout=handle, check=True, timeout=25)
        local_hash = sha256_file(partial)
        if local_hash != remote_hash:
            partial.unlink(missing_ok=True)
            raise RuntimeError(f"SHA-256 mismatch while transferring {name}; the phone source was retained.")
        os.replace(partial,path)
        deleted = bool(c.evaluate("MonitorCamera.delete(" + json.dumps(name) + ")"))
        manifest_path = self.args.output / "media-transfers.json"
        transfer_manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {
            "schema":"monitor-camera-media-transfers/v1", "transfers":[]}
        transfer_manifest["transfers"].append({
            "sourceName":name,"path":path.resolve().relative_to(self.args.output.resolve()).as_posix(),
            "bytes":path.stat().st_size,"sha256":local_hash,"sha256Verified":True,
            "deviceSourceDeleted":deleted,
        })
        write_json(manifest_path,transfer_manifest)
        return path

    def still(self, pattern, prefix, folder):
        self.require_target()
        self.command("lock", False)
        self.motion_wait(.25)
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
                self.require_target()
                self.check_motion()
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
            self.require_target()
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

    def _tracking_clip(self, prefix, folder, focus, exposure_us, iso, duration=.85,
                       high_speed=True, lossless_yuv=False, capture_states=None, ready_to_move=None,
                       all_frame_results=False):
        self.require_target()
        self.check_motion()
        case = {"enabled":True, "width":1280, "height":720, "fps":240 if high_speed else 30,
                "highSpeed":high_speed, "manual":True, "losslessYuv":lossless_yuv,
                "lockWhiteBalance":True,
                "exposureTimeUs":int(exposure_us), "iso":int(iso), "focusDistanceDiopters":focus}
        if all_frame_results:
            case["allFrameResults"] = True
        self.command("close")
        record = {"requested":case}
        try:
            configured = self.read("configure",json.dumps(case))
            if configured.get("error"):
                raise ValueError(configured["error"])
            self.open_preview()
            self.motion_wait(.4)
            self.command("record",prefix)
            try:
                if capture_states is None:
                    self.motion_wait(duration)
                else:
                    capture_states()
                self.require_target()
            except (CaptureMotionRejected, CaptureStopped):
                # Stop the in-flight clip before the normal camera-mode cleanup.
                try:
                    stopped = self.command("stop")
                    names = [stopped.get("sourceName"), (stopped.get("losslessYuv") or {}).get("sourceName")]
                    for name in filter(None, names):
                        self.controller.evaluate("MonitorCamera.delete(" + json.dumps(name) + ")")
                except (RuntimeError, OSError) as error:
                    print(f"Could not finalize the interrupted phone clip: {error}", flush=True)
                raise
            record["recordingState"] = self.read("state")
            record["recordingStopped"] = self.command("stop")
            record["frameMetadata"] = self.read("frames")
        finally:
            self.command("close")
            self.read("configure",json.dumps({"enabled":False}))
            if not self.stop_requested.is_set():
                self.open_preview()
        if ready_to_move is not None:
            ready_to_move()
        write_json(folder / f"{prefix}.json",record)
        if high_speed:
            profile = tracking_metadata(record,focus)
        else:
            applied = (record.get("recordingState", {}).get("appliedSettings") or {})
            profile = dict(applied)
            if profile.get("focusDistanceDiopters") is None:
                raise ValueError("The YUV recording did not report applied focus.")
            if abs(profile["focusDistanceDiopters"]-focus) > max(.05, focus*.05):
                raise ValueError("The YUV recording did not apply the requested focus.")
        measured = applied_exposure_summary(record)
        if measured:
            profile.update({
                "exposureTimeNs":measured["exposureTimeNs"], "iso":measured["iso"],
                "appliedExposureSummary":measured,
            })
        name = record["recordingStopped"]["url"].rsplit("/",1)[-1]
        video_path = self.pull(name,folder)
        video_metadata = probe_video(video_path)
        record["videoMetadata"] = video_metadata
        if all_frame_results:
            record["frameMetadataClockLinkage"] = "sensor-timestamps-unjoined-to-encoded-PTS"
        write_json(folder / f"{prefix}.json",record)
        result = {"record":record, "profile":profile, "videoPath":str(video_path),
                  "videoMetadata":video_metadata}
        yuv = record["recordingStopped"].get("losslessYuv") or {}
        if yuv.get("sourceName"):
            result["yuvPath"] = str(self.pull(yuv["sourceName"],folder))
        result["losslessYuv"] = yuv
        return result

    def tracking(self, pattern, prefix, folder):
        focus = self.focus if self.args.video_focus is None else self.args.video_focus
        clip = self._tracking_clip(prefix, folder, focus, self.args.video_exposure_us, self.args.video_iso)
        video_path = Path(clip["videoPath"])
        data = analyze_burst(video_frames(video_path), pattern)
        data["profile"] = clip["profile"]
        data["videoPath"] = str(video_path)
        data["capturePrefix"] = prefix
        capture_index = int(folder.name.rsplit("-", 1)[-1])
        data["targetPath"] = str(folder.parent / f"target-{capture_index:02d}.png")
        data["photometricPatches"] = pattern.photometric_patches
        return data

    def photometric_bracket(self, view, folder, notify=None):
        """Capture two repeated fixed-ISO brackets and separate equal-EV ISO diagnostics."""
        base = view["profile"]
        base_exposure_us = max(1, int(round(base["exposureTimeNs"]/1000)))
        base_iso = int(base["iso"])
        base_product = int((base.get("appliedExposureSummary") or {}).get(
            "exposureProduct", int(base["exposureTimeNs"])*base_iso))
        iso_range = self.camera.get("sensitivityIsoRange") or {}
        iso_max = int(iso_range.get("upper", base_iso*4))
        high_iso = min(iso_max, base_iso*4)
        low_exposures = sorted({max(100, base_exposure_us//16), max(100, base_exposure_us//8),
                                max(100, base_exposure_us//4), max(100, base_exposure_us//2)})
        fixed_iso_exposures=sorted(set([*low_exposures,base_exposure_us]))
        equal_ev_exposure = max(100, int(round(base_product/1000/high_iso))) if high_iso > base_iso else base_exposure_us
        equal_ev_iso = high_iso

        brackets = [{
            "videoPath":view["videoPath"], "exposureTimeNs":int(base["exposureTimeNs"]),
            "iso":base_iso, "exposureProduct":base_product,
            "profile":base, "label":"base", "repeatIndex":0,
        }]
        prefix = view["capturePrefix"]
        focus = self.focus if self.focus is not None else base["focusDistanceDiopters"]
        cases=[(exposure,base_iso) for exposure in fixed_iso_exposures]
        if equal_ev_iso>base_iso:
            cases.append((equal_ev_exposure,equal_ev_iso))
        total = len(cases) * PHOTOMETRIC_BRACKET_REPEATS
        for repeat_index in range(1,PHOTOMETRIC_BRACKET_REPEATS+1):
            for exposure_us, iso in cases:
                if notify:
                    index = len(brackets)
                    notify(f"Clip {index}/{total} · {exposure_us} µs · ISO {iso}", (index-1)/total)
                label = f"photo-repeat-{repeat_index:02d}-{exposure_us}us-iso{iso}"
                clip = self._tracking_clip(f"{prefix}-{label}", folder, focus, exposure_us, iso, duration=.45)
                brackets.append({
                    "videoPath":clip["videoPath"],
                    "exposureTimeNs":int(clip["profile"]["exposureTimeNs"]),
                    "iso":int(clip["profile"]["iso"]),
                    "exposureProduct":int((clip["profile"].get("appliedExposureSummary") or {}).get(
                        "exposureProduct", int(clip["profile"]["exposureTimeNs"])*int(clip["profile"]["iso"]))),
                    "profile":clip["profile"], "label":label,
                    "repeatIndex":repeat_index,
                    "videoMetadata":clip.get("videoMetadata"),
                })
        write_json(folder/"photometric-bracket.json", brackets)
        return brackets

    def pair(self, pattern, folder, notify):
        folder.mkdir()
        stem = f"monitor-{time.time_ns()}"
        results, errors = {}, {}
        for index, (name, collect) in enumerate(zip(MODES, (self.still, self.tracking)), 1):
            if name == "720p240" and self.focus is None and self.args.video_focus is None:
                errors[name] = "Tracking needs a fixed focus. Capture a sharp still first or use --video-focus."
                break
            notify(f"Step {index}/{len(MODES)} · {name}. Keep the camera still.", (index-1)/len(MODES))
            try:
                results[name] = collect(pattern, stem+"-"+name, folder)
            except (ValueError, RuntimeError, OSError, KeyError, cv2.error, subprocess.SubprocessError) as error:
                errors[name] = str(error)
        return results, errors

    def fast_tracking(self, pattern, folder, prefix, capture_states, ready_to_move,
                      all_frame_results=False):
        clip = self._tracking_clip(
            prefix+"-fast-burst", folder, self.focus, self.args.video_exposure_us, self.args.video_iso,
            capture_states=capture_states, ready_to_move=ready_to_move,
            all_frame_results=all_frame_results,
        )
        video_path = folder/f"{prefix}-720p240.mp4"
        fast_burst.save_marker_clip(clip["videoPath"], video_path)
        observation = analyze_burst(video_frames(video_path), pattern,
                                    include_reference=all_frame_results)
        observation.pop("referenceImage", None)
        write_json(video_path.with_suffix(".json"), {**clip["record"], "videoMetadata":probe_video(video_path),
                   "sourceBurstVideo":Path(clip["videoPath"]).name})
        capture_index = int(folder.name.rsplit("-", 1)[-1])
        observation.update({
            "profile":clip["profile"], "videoPath":str(video_path),
            "capturePrefix":prefix+"-720p240",
            "targetPath":str(folder.parent / f"target-{capture_index:02d}.png"),
            "photometricPatches":pattern.photometric_patches,
        })
        return observation, clip


def _renderer_contract_record(name, pointer, raw, source_ids, fallback_reason=None):
    raw = raw if isinstance(raw, dict) else {}
    raw_status = raw.get("status", "unavailable")
    status = "provisional" if raw_status in ("separate-profiles", "metadata-derived-provisional") else raw_status
    if name == "cameraGeometry" and "cameraMatrix" in raw:
        status = "estimated" if raw.get("meetsTarget") is True else "provisional"
    if status not in ("estimated", "provisional", "unavailable", "pending"):
        status = "provisional"
    paths = raw.get("sourceClipPaths") or []
    clip_count = raw.get("sourceClipCount")
    if clip_count is None:
        clip_count = len(set(map(str, paths))) if paths else 0
    frame_count = raw.get("sourceFrameCount", raw.get("sourceFrames"))
    units = raw.get("units")
    if units is None:
        units = {
            "cameraGeometry": "pixels; native distorted image coordinates",
            "displayedCodeResponse": "8-bit decoded RGB code values 0..255",
            "cameraResponse": "recorded code 0..255 and relative linear input 0..1",
            "exposureAndIsoResponse": "code values 0..255; applied exposure-time and ISO ratios",
            "exposureTiming": "nanoseconds for timestamps and durations; hertz for rates",
            "effectivePsf": {"sigma": "pixels", "fwhm": "pixels"},
            "orientedEdgeMtf": {"frequency": "cycles per undistorted output pixel", "intensity": "normalized decoded luma code"},
            "spatialShading": "relative multiplicative map; input/output luma code 0..255",
            "localAngleResponse": {"angle":"radians", "blackShift":"luma codes before camera shading",
                                   "contrastGainDelta":"dimensionless"},
            "conditionalNoise": {"mu": "luma code", "alpha": "luma code", "beta": "dimensionless"},
            "dynamicImageFormation": None,
        }.get(name)
    scope = raw.get("scope") or {
        "cameraGeometry": "mode-specific camera intrinsics and OpenCV distortion for native image pixels",
        "displayedCodeResponse": "displayed code through the monitor, camera, ISP, and encoded-video path; not camera radiance linearization",
        "cameraResponse": "fixed-applied-ISO camera/ISP exposure-time response; per-channel and relative scale only",
        "exposureAndIsoResponse": "fixed-ISO exposure transfer with free stationary-patch amplitude; ISO diagnostics remain separate",
        "exposureTiming": "metadata-derived sensor and encoded clocks; no frame join or row timing unless explicitly validated",
        "effectivePsf": "effective monitor-camera blur including display, sampling, ISP, and codec; not camera-only optical PSF",
        "orientedEdgeMtf": "effective display-to-video edge response; not camera-only optical MTF",
        "spatialShading": "screen and camera relative shading maps; physical separation requires supported cross-pose overlap",
        "localAngleResponse": "anchored local black shift and contrast gain as functions of signed surface viewing angles",
        "conditionalNoise": "conditional scalar generalized-Gaussian marginal for decoded production luma residuals",
        "dynamicImageFormation": "independently timed dynamic image-formation response",
    }.get(name)
    fit_diagnostics = raw.get("fitDiagnostics")
    if fit_diagnostics is None:
        summary_keys = ("fitRmsPx", "pooledHeldOutRmsPx", "worstHeldOutRmsPx", "logResidualRms", "sampleCount",
                        "medianFeatureFitResidualFraction", "medianMtf50CyclesPerPixel")
        fit_diagnostics = {key:raw[key] for key in summary_keys if key in raw} or None
    validation = raw.get("validation") or raw.get("heldOutValidation")
    if validation is None and name == "cameraGeometry" and "meetsTarget" in raw:
        validation = {"status":"passed" if raw["meetsTarget"] else "failed",
                      "targetRmsPx":raw.get("targetRmsPx"),
                      "pooledHeldOutRmsPx":raw.get("pooledHeldOutRmsPx"),
                      "worstHeldOutRmsPx":raw.get("worstHeldOutRmsPx"),
                      "reason":None if raw["meetsTarget"] else "The geometry solution does not meet every configured held-out criterion."}
    if validation is None and raw.get("validationStatus"):
        validation = {"status":"provisional", "summary":raw["validationStatus"]}
    if name == "cameraGeometry" and raw.get("meetsTarget") is False:
        status = "provisional"
    if isinstance(raw.get("validationStatus"), str) and "provisional" in raw["validationStatus"].lower():
        status = "provisional"
    if status == "estimated" and validation is None and name in (
            "effectivePsf", "orientedEdgeMtf", "displayedCodeResponse", "cameraResponse"):
        status = "provisional"
    if validation is None:
        validation = {"status":"unavailable" if status in ("unavailable", "pending") else "not-run",
                      "reason":raw.get("reason") or fallback_reason or "No independent validation record is available."}
    model_name = raw.get("model") or {
        "cameraGeometry":"opencv-camera-matrix-and-distortion",
        "displayedCodeResponse":"per-channel-end-to-end-code-response",
        "cameraResponse":"fixed-ISO-exposure-response-curve",
        "exposureAndIsoResponse":"fixed-ISO-exposure-model-comparison",
        "exposureTiming":"camera2-and-container-clock-audit",
        "effectivePsf":"effective-anisotropic-gaussian-blur",
        "orientedEdgeMtf":"slanted-edge-oversampled-esf-lsf-mtf",
        "spatialShading":"screen-and-camera-relative-flat-field-maps",
        "localAngleResponse":"anchored-local-black-shift-and-contrast-gain",
        "conditionalNoise":"conditional-generalized-gaussian-marginal-luma",
        "dynamicImageFormation":"independent-dynamic-target-response",
    }.get(name)
    reason = raw.get("reason") or fallback_reason
    if not reason and isinstance(validation, dict):
        reason = validation.get("reason")
    result = {"status":status, "model":model_name, "units":units, "scope":scope,
              "sourceDatasetIds":raw.get("sourceDatasetIds", source_ids),
              "sourceClipCount":int(clip_count) if clip_count is not None else None,
              "sourceFrameCount":int(frame_count) if frame_count is not None else None,
              "fitDiagnostics":fit_diagnostics, "validation":validation,
              "jsonPointer":pointer}
    if reason:
        result["reason"] = reason
    if raw_status == "separate-profiles":
        result["processingProfiles"] = sorted((raw.get("byProcessingProfile") or {}).keys())
        result["reason"] = "Select one processing profile; profile-specific model records remain separate."
    return result


def externalize_calibration_model_sidecars(report, output_root):
    """Store fitted shading maps as typed NPZ arrays and leave portable references in JSON."""
    root=Path(output_root).expanduser().resolve()
    root.mkdir(parents=True,exist_ok=True)
    sidecar_name="photometric-maps-720p240.npz"
    arrays={}

    def visit(value,path=()):
        if not isinstance(value,dict):
            if isinstance(value,list):
                for index,item in enumerate(value):visit(item,(*path,str(index)))
            return
        if "screenMap" in value and "cameraMap" in value:
            screen=np.asarray(value["screenMap"],dtype=np.float32)
            camera=np.asarray(value["cameraMap"],dtype=np.float32)
            if (screen.ndim!=2 or camera.ndim!=2 or not np.isfinite(screen).all()
                    or not np.isfinite(camera).all()):
                raise ValueError("Shading maps must be finite two-dimensional arrays before export.")
            suffix=hashlib.sha256("/".join(path or ("default",)).encode()).hexdigest()[:10]
            screen_key=f"screenMap_{suffix}";camera_key=f"cameraMap_{suffix}"
            arrays[screen_key]=np.ascontiguousarray(screen)
            arrays[camera_key]=np.ascontiguousarray(camera)
            value["mapSidecar"]={
                "path":sidecar_name,
                "arrays":{"screenMap":screen_key,"cameraMap":camera_key},
                "metadata":{
                    "screenMap":{"shape":list(screen.shape),"dtype":"float32","units":"dimensionless relative gain",
                                 "coordinates":"monitor surface; normalized screen coordinates; top-left origin; pixel centers",
                                 "normalization":value.get("screenMapNormalization")},
                    "cameraMap":{"shape":list(camera.shape),"dtype":"float32","units":"dimensionless relative gain",
                                 "coordinates":"native 720p240 image; normalized image coordinates; top-left origin; pixel centers",
                                 "normalization":value.get("cameraMapNormalization")},
                },
            }
            value["screenMapPath"]=sidecar_name;value["cameraMapPath"]=sidecar_name
            del value["screenMap"];del value["cameraMap"]
        for key,item in list(value.items()):
            if key=="mapSidecar":continue
            visit(item,(*path,str(key)))

    for mode_name,mode in (report.get("modes") or {}).items():
        if mode_name=="720p240":visit(mode.get("shadingCalibration"),("modes",mode_name,"shadingCalibration"))
    if arrays:
        np.savez_compressed(root/sidecar_name,**arrays)
    return {"sidecarPath":str(root/sidecar_name) if arrays else None,
            "arrayCount":len(arrays)}


def calibration_bundle(observations, camera, display, args, include_psf=False, progress=None):
    source_dataset_ids=list(getattr(args,"source_dataset_ids",[]) or [])
    output_path=getattr(args,"output",None)
    if not source_dataset_ids and output_path is not None:
        source_dataset_ids=[str(Path(output_path).expanduser().resolve())]
    source_dataset_ids=sorted(set(source_dataset_ids))
    report = {"schema":"monitor-camera-calibration/v1", "cameraId":camera["cameraId"],
              "display":display, "cameraMetadata":camera,"sourceDatasetIds":source_dataset_ids,"modes":{}}
    for name, views in observations.items():
        if not views:
            continue
        if progress:
            progress(f"Fitting camera geometry for {name} ({len(views)} views)")
        mode_clip_paths=set()
        for view in views:
            if view.get("videoPath"):
                mode_clip_paths.add(str(Path(view["videoPath"]).resolve()))
            for capture in view.get("photometricCaptures") or []:
                if capture.get("videoPath"):
                    mode_clip_paths.add(str(Path(capture["videoPath"]).resolve()))
            for capture in view.get("directAlignmentCaptures") or []:
                if capture.get("videoPath"):
                    mode_clip_paths.add(str(Path(capture["videoPath"]).resolve()))
            for bracket in view.get("photometricBrackets") or []:
                if bracket.get("videoPath"):
                    mode_clip_paths.add(str(Path(bracket["videoPath"]).resolve()))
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
                                 "imageSize":list(views[0]["size"]), "profile":views[0]["profile"], "solution":solution,
                                 "sourceDatasetIds":source_dataset_ids,
                                 "sourceClipCount":len(mode_clip_paths),"sourceClipPaths":sorted(mode_clip_paths)}
        report["modes"][name]["coordinateConvention"] = "top-left pixel center (0,0)"
        if solution and "cameraMatrix" in solution:
            try:
                from camera_geometry import compare_mode_intrinsics
                report["modes"][name]["camera2MappingComparison"] = compare_mode_intrinsics(
                    camera, views[0]["profile"], solution["cameraMatrix"], name)
            except (ValueError, KeyError, TypeError, IndexError) as error:
                report["modes"][name]["camera2MappingComparison"] = {
                    "status":"unavailable", "reason":str(error),
                    "meaning":"A missing Camera2 field prevents comparison; fitted mode intrinsics remain separate."}
        if name == "720p240":
            report["modes"][name]["temporalCameraCalibration"] = summarize_exposure_timing(views)
            bracket_views = sum(bool(view.get("photometricBrackets")) for view in views)
            report["modes"][name]["photometricExposureBrackets"] = {
                "enabled":bool(getattr(args, "capture_photometric_exposure", bracket_views)),
                "views":bracket_views,
            }
            report["modes"][name]["photometricCalibrationEnabled"] = bool(
                getattr(args, "capture_photometric_exposure", bracket_views))
            sequences = []
            for view in views:
                captures = view.get("photometricCaptures") or []
                if captures or view.get("photometricCaptureError"):
                    sequences.append({
                        "pose":int(view["pose"]), "captures":captures,
                        "error":view.get("photometricCaptureError"),
                    })
            report["modes"][name]["photometricCaptureSequences"] = sequences
            direct_sequences=[]
            for view in views:
                captures=view.get("directAlignmentCaptures") or []
                if captures or view.get("directAlignmentCaptureError"):
                    direct_sequences.append({
                        "pose":int(view["pose"]),"captures":captures,
                        "targetManifest":view.get("directAlignmentTargetManifest"),
                        "error":view.get("directAlignmentCaptureError"),
                    })
            report["modes"][name]["directAlignmentCaptureSequences"] = direct_sequences
            fast_exposure_sequences = [
                {"pose":int(view["pose"]), "captures":view.get("fastExposureCaptures", []),
                 "error":view.get("fastExposureCaptureError")}
                for view in views if view.get("fastExposureCaptures") or view.get("fastExposureCaptureError")
            ]
            if fast_exposure_sequences:
                report["modes"][name]["fastExposureCaptureSequences"] = fast_exposure_sequences
            if include_psf:
                if progress:
                    progress("Estimating lens blur from marker clips")
                try:
                    psf = estimate_effective_psf(views, solution)
                except Exception as error:
                    psf = {"status": "unavailable", "reason": str(error)}
                report["modes"][name]["effectivePsf"] = psf
                if progress:
                    progress("Measuring oriented edge response")
                try:
                    from monitor_photometric_models import estimate_oriented_edge_mtf
                    edge_mtf = estimate_oriented_edge_mtf(views, solution, display)
                except Exception as error:
                    edge_mtf = {"status":"unavailable", "reason":str(error)}
                report["modes"][name]["orientedEdgeMtf"] = edge_mtf
                if progress:
                    progress("Fitting displayed brightness and exposure response")
                try:
                    photometry = estimate_effective_photometry(views, solution)
                except Exception as error:
                    photometry = {"status": "unavailable", "reason": str(error)}
                report["modes"][name]["photometricResponse"] = photometry
                if progress:
                    progress("Fitting shading, view-angle response, and noise")
                try:
                    from monitor_photometric_models import fit_photometric_models
                    models = fit_photometric_models(views, solution, display,
                                                    report["modes"][name].get("effectivePsf"))
                except Exception as error:
                    models = {
                        "shadingCalibration":{"status":"unavailable", "reason":str(error)},
                        "localAngleResponseModel":{"status":"unavailable", "reason":str(error)},
                        "noiseModel":{"status":"unavailable", "reason":str(error)},
                    }
                report["modes"][name].update(models)
            else:
                report["modes"][name]["effectivePsf"] = {
                    "status": "pending",
                    "reason": "Estimated from captured marker videos when the calibration session ends.",
                }
                report["modes"][name]["orientedEdgeMtf"] = {
                    "status":"pending", "reason":"Estimated from saved oriented-edge production clips when the calibration session ends."}
                report["modes"][name]["photometricResponse"] = {
                    "status": "pending",
                    "reason": "Estimated from the gray calibration swatches when the session ends.",
                }
                report["modes"][name]["shadingCalibration"] = {
                    "status":"pending", "reason":"Fit from saved lossless photometric YUV captures at session end."}
                report["modes"][name]["localAngleResponseModel"] = {
                    "status":"pending", "reason":"Fit anchored black shift and contrast gain from captured black and gray fields; validate on held-out poses."}
                report["modes"][name]["noiseModel"] = {
                    "status":"pending", "reason":"Fit from decoded 720p240 production video at session end."}
        if name == "full-res":
            report["modes"][name]["availableJpegSizes"] = views[0]["availableJpegSizes"]
    video_mode = report["modes"].get("720p240")
    if video_mode:
        solution = video_mode.get("solution") or {}
        response = video_mode.get("photometricResponse") or {}
        curve = response.get("exposureBracketResponse", {}).get("rendererCurve") or {}
        psf = video_mode.get("effectivePsf") or {}
        noise = video_mode.get("noiseModel") or {}
        report["rendererModels"] = {
            "schema":"monitor-camera-renderer-models/v1",
            "captureMode":"1280x720-constrained-high-speed-240fps",
            "processingProfile":"camera2-isp-h264-mp4; color conversion recorded per clip when ffprobe is available",
            "coordinateConvention":"distorted image coordinates use top-left pixel centers (0,0); rectified model coordinates are not yet exported",
            "pixelIntensityUnits":"model-specific; decoded video channels are 8-bit code 0..255, and conditional-noise alpha/residuals use luma code units",
            "gradientUnits":"conditional-noise features use normalized luma-code change per upright image pixel after 3x3 Sobel /8",
            "models":{
                "cameraGeometry":{"status":"estimated" if "cameraMatrix" in solution else "unavailable",
                                  "jsonPointer":"/modes/720p240/solution",
                                  "validity":"validated only when solution.meetsTarget is true"},
                "displayedCodeResponse":{"status":response.get("status","unavailable"),
                                         "jsonPointer":"/modes/720p240/photometricResponse",
                                         "scope":"monitor displayed code through camera and encoder; not camera linearization"},
                "cameraResponse":{"status":curve.get("status","unavailable"),
                                  "jsonPointer":"/modes/720p240/photometricResponse/exposureBracketResponse/rendererCurve",
                                  "reason":curve.get("limitations",["No fixed-ISO renderer curve could be fitted."])},
                "exposureAndIsoResponse":{"status":(response.get("exposureBracketResponse") or {}).get("status","unavailable"),
                                          "jsonPointer":"/modes/720p240/photometricResponse/exposureBracketResponse",
                                          "candidateModels":"fixed-ISO linear-with-offset, power-law-with-offset and regularized monotone response LUT; validation is grouped by held-out exposure level"},
                "exposureTiming":{"status":(video_mode.get("temporalCameraCalibration") or {}).get("status","unavailable"),
                                  "jsonPointer":"/modes/720p240/temporalCameraCalibration",
                                  "timingModelStatus":(video_mode.get("temporalCameraCalibration") or {}).get("timingModel",{}).get("status","unavailable")},
                "effectivePsf":{"status":psf.get("status","unavailable"),
                                "jsonPointer":"/modes/720p240/effectivePsf",
                                "scope":psf.get("scope","effective monitor-camera blur; not a camera-only optical PSF")},
                "orientedEdgeMtf":{"status":video_mode.get("orientedEdgeMtf",{}).get("status","unavailable"),
                                   "jsonPointer":"/modes/720p240/orientedEdgeMtf",
                                   "scope":(video_mode.get("orientedEdgeMtf",{}).get("scope") or
                                            "effective display-to-video edge response; not camera-only optical MTF")},
                "spatialShading":{"status":video_mode.get("shadingCalibration",{}).get("status","unavailable"),
                                  "jsonPointer":"/modes/720p240/shadingCalibration"},
                "localAngleResponse":{"status":video_mode.get("localAngleResponseModel",{}).get("status","unavailable"),
                                      "jsonPointer":"/modes/720p240/localAngleResponseModel",
                                      "scope":"anchored local black shift and contrast gain as functions of signed surface viewing angles"},
                "conditionalNoise":{"status":noise.get("status","unavailable"),
                                    "jsonPointer":"/modes/720p240/noiseModel",
                                    "evaluator":"tools.monitor_photometric_models.evaluate_noise_model; interpolates location linearly and alpha/shape in log space, renormalizes supported neighbors, then uses deterministic nearest-cell fallback",
                                    "reference":"leave-one-frame-out temporal median; block-reference diagnostics included",
                                    "validation":"pose-held-out NLL, central interval coverage and conditioning support; empirical validity depends on available captures"},
                "dynamicImageFormation":{"status":"unavailable",
                                         "reason":"No independently timed dynamic target sequence has been captured."}},
            "status":"provisional",
            "limitations":["The evaluator contract and numeric reference vectors are software-defined; they do not establish physical calibration accuracy.",
                            "Photometric, shading, noise, and timing estimates remain provisional or unavailable when the required source captures are absent."]}
        from monitor_calibration_contract import build_evaluator_contract
        report["rendererModels"]["evaluatorContract"] = build_evaluator_contract()
        exposure = response.get("exposureBracketResponse") or {}
        model_records = {
            "cameraGeometry":(solution, "/modes/720p240/solution", solution.get("error")),
            "displayedCodeResponse":(response, "/modes/720p240/photometricResponse", response.get("reason")),
            "cameraResponse":({**curve,
                               "sourceClipPaths":exposure.get("sourceClipPaths", response.get("sourceClipPaths", [])),
                               "sourceDatasetIds":response.get("sourceDatasetIds", source_dataset_ids),
                               "validationStatus":curve.get("validationStatus") or exposure.get("validationStatus")},
                              "/modes/720p240/photometricResponse/exposureBracketResponse/rendererCurve",
                              curve.get("reason") or "No fixed-ISO renderer response curve was fitted."),
            "exposureAndIsoResponse":(exposure, "/modes/720p240/photometricResponse/exposureBracketResponse", exposure.get("reason")),
            "exposureTiming":(video_mode.get("temporalCameraCalibration") or {},
                              "/modes/720p240/temporalCameraCalibration", None),
            "effectivePsf":(psf, "/modes/720p240/effectivePsf", psf.get("reason")),
            "orientedEdgeMtf":(video_mode.get("orientedEdgeMtf") or {},
                                "/modes/720p240/orientedEdgeMtf", (video_mode.get("orientedEdgeMtf") or {}).get("reason")),
            "spatialShading":(video_mode.get("shadingCalibration") or {},
                               "/modes/720p240/shadingCalibration", (video_mode.get("shadingCalibration") or {}).get("reason")),
            "localAngleResponse":(video_mode.get("localAngleResponseModel") or {},
                                   "/modes/720p240/localAngleResponseModel",
                                   (video_mode.get("localAngleResponseModel") or {}).get("reason")),
            "conditionalNoise":(noise, "/modes/720p240/noiseModel", noise.get("reason")),
            "dynamicImageFormation":({}, "/modes/720p240/dynamicImageFormation",
                                     "No independently timed dynamic target sequence has been captured."),
        }
        for model_name, (raw_model, pointer, reason) in model_records.items():
            record = _renderer_contract_record(model_name, pointer, raw_model,
                                               source_dataset_ids, reason)
            report["rendererModels"]["models"][model_name].update(record)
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
    for mode in report["modes"].values():
        for key in ("effectivePsf","orientedEdgeMtf","photometricResponse","shadingCalibration",
                    "localAngleResponseModel","noiseModel"):
            model=mode.get(key)
            if isinstance(model,dict):
                model.setdefault("sourceDatasetIds",mode.get("sourceDatasetIds",source_dataset_ids))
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


def same_unguided_position(a, b):
    """Keep re-rolls of the same view in one held-out position."""
    first = cv2.Rodrigues(a["rotation"])[0][2]
    second = cv2.Rodrigues(b["rotation"])[0][2]
    aim = np.degrees(np.arccos(np.clip(first @ second,-1,1)))
    return np.linalg.norm(a["center"]-b["center"]) < 45 and aim < 9


def same_unguided_view(a, b):
    if not same_unguided_position(a,b):
        return False
    first = cv2.Rodrigues(a["rotation"])[0]
    second = cv2.Rodrigues(b["rotation"])[0]
    angle = np.degrees(np.arccos(np.clip((np.trace(first @ second.T)-1)/2,-1,1)))
    return angle < 9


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
        mapping = mode.get("camera2MappingComparison") or {}
        if mapping.get("status") != "unavailable" and mapping.get("focalLengthPercentDifferenceFxFy"):
            fx_pct, fy_pct = mapping["focalLengthPercentDifferenceFxFy"]
            dx, dy = mapping["principalPointOffsetPx"]
            print(f"  Camera2 mapping delta: focal {fx_pct:+.1f}%/{fy_pct:+.1f}% · "
                  f"principal point {dx:+.1f}/{dy:+.1f} px (centered-crop hypothesis)")
        if "worstHeldOutRmsPx" in solution:
            label = "met" if solution["meetsTarget"] else "still open"
            if solution.get("pooledHeldOutRmsPx") is not None:
                print(f"  Held-out RMS across all positions: {solution['pooledHeldOutRmsPx']:.2f} px pooled · "
                      f"{solution['worstHeldOutRmsPx']:.2f} px worst · target {solution['targetRmsPx']:.2f} px ({label})")
            else:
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
        if name == "720p240":
            psf = mode.get("effectivePsf") or {}
            if psf.get("sigmaPx") is not None:
                print(f"  Effective blur: sigma {psf['sigmaPx']:.3f} px · FWHM {psf.get('fwhmPx', float('nan')):.3f} px ({psf.get('status')})")
            response = mode.get("photometricResponse") or {}
            if response.get("medianEffectiveGamma") is not None:
                print(f"  Displayed-code response: median gamma {response['medianEffectiveGamma']:.3f} · {response.get('views',0)} views")
            shading = mode.get("shadingCalibration") or {}
            print(f"  Spatial shading: {shading.get('status','pending')} · {shading.get('poses',0)} poses · {shading.get('sampleCount',0)} samples")
            noise = mode.get("noiseModel") or {}
            diagnostics = noise.get("fitDiagnostics") or {}
            nll = diagnostics.get("heldOutNllNatsPerPixel")
            nll_text = f" · held-out NLL {nll:.4f} nats/pixel" if isinstance(nll,(int,float)) else ""
            print(f"  GGD luma noise: {noise.get('status','pending')} · {diagnostics.get('samples',0)} residual samples{nll_text}")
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
        self.finalizing = False
        self.accept_requested = False
        self.debug_previews = set()
        self.last_preview = {}
        self.previous_position = None
        self.stable_since = None
        self.unguided_stable_markers = None
        self.last_preview_at = None
        self.rejection_notice = None
        self.retries = 0
        self.report = {}
        root.title("Monitor camera calibration")
        geometry = display.get("geometry")
        if geometry:
            w,h,x,y = geometry
            root.geometry(f"{w}x{h}{x:+d}{y:+d}")
        root.attributes("-fullscreen", True)
        self.canvas = tk.Canvas(root, highlightthickness=0, bg="#dddddd", cursor="none")
        self.canvas.pack(fill="both", expand=True)
        root.wait_visibility(self.canvas)
        root.update_idletasks()
        self.size = (self.canvas.winfo_width(), self.canvas.winfo_height())
        if geometry and tuple(geometry[:2]) != self.size:
            raise RuntimeError("The fullscreen window did not match the detected display pixel size.")
        self.screensaver_window = keep_monitor_awake(root)
        root.bind("<space>", lambda _: self.toggle_pause())
        root.bind("<Right>", lambda _: self.skip())
        root.bind("<Return>", lambda _: self.accept_view())
        root.bind("<KP_Enter>", lambda _: self.accept_view())
        root.bind("<Escape>", lambda _: self.finish())
        root.protocol("WM_DELETE_WINDOW", self.finish)
        self.patterns = [self.make_pattern(index) for index in range(len(PATTERN_LAYOUTS))]
        self.fast_targets = []
        self.fast_exposure_targets = []
        if args.capture_fast_burst:
            selected = [item for item in direct_alignment_capture_plan(self.size)
                        if item["family"] == "boundary" or (
                            item["family"] == "smooth" and not item["inverted"] and item["variant"] <= 2)]
            for index, item in enumerate(selected):
                tag_id, image = fast_burst.tag_target(item.pop("image"), index)
                item["displayTagId"] = tag_id
                self.fast_targets.append((item, image, self.calibration_photo(image)))
            flat = np.full((self.size[1], self.size[0]), 128, np.uint8)
            self.fast_neutral_photo = self.calibration_photo(flat)
            for index in range(3):
                tag_id, image = fast_burst.tag_target(flat, len(self.fast_targets)+index)
                self.fast_exposure_targets.append((tag_id, image, self.calibration_photo(image)))
        self.draw()
        root.after_idle(self.canvas.focus_force)
        self.connect()

    def make_pattern(self, variant):
        return Pattern(self.size, self.display["mm"], self.display["radiusMm"], variant)

    def draw(self, pattern=None):
        self.pattern = pattern if pattern is not None else self.patterns[self.variant]
        self.draw_calibration_image(self.pattern.image)

    def calibration_photo(self, image):
        display_image = (cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                         if image.ndim == 3 and image.shape[2] == 3 else image)
        return ImageTk.PhotoImage(Image.fromarray(display_image))

    def draw_calibration_image(self, image):
        self.draw_photo(self.calibration_photo(image))

    def draw_photo(self, photo):
        self.target = photo
        self.canvas.delete("pattern")
        self.canvas.create_image(0,0,anchor="nw",image=self.target,tags="pattern")

    def switch_target(self, update):
        if self.finish_requested:
            raise CaptureStopped("The monitor target has closed.")
        displayed = threading.Event()
        errors = []

        def display():
            try:
                if not self.finish_requested:
                    update()
            except Exception as error:
                errors.append(error)
            finally:
                displayed.set()

        self.root.after(0, display)
        if not displayed.wait(5):
            raise TimeoutError("The monitor did not switch targets.")
        if self.finish_requested:
            raise CaptureStopped("The monitor target has closed.")
        if errors:
            raise errors[0]

    def restore_marker_target(self, pattern):
        try:
            self.switch_target(lambda: self.draw(pattern))
        except CaptureStopped:
            pass

    def fast_record_position(self, pattern, folder, ready_to_move):
        repeat_count = int(getattr(self.args, "same_pose_repeat_count", 1))
        self.capture.status("Capturing pose", f"Recording {repeat_count} independent 240 fps clip(s). Keep the camera still.", 0.)
        if self.capture.focus is None:
            self.capture.focus = self.args.video_focus
            if self.capture.focus is None:
                focus = self.capture.read("state").get("appliedSettings", {}).get("focusDistanceDiopters")
                if focus is None:
                    raise ValueError("The preview did not report a focus distance.")
                self.capture.focus = focus
        folder.mkdir()
        prefix = f"monitor-{time.time_ns()}"
        dwell = fast_burst.state_dwell_seconds(self.args.fast_frames)
        exposure_states = []
        exposure_error = None

        def display_state(photo):
            self.switch_target(lambda: self.draw_photo(photo))
            return time.monotonic()

        def finish_state(shown):
            self.capture.check_motion()
            time.sleep(max(0., dwell-(time.monotonic()-shown)))

        def acquire():
            nonlocal exposure_error
            self.capture.motion_wait(fast_burst.MARKER_DWELL_SECONDS)
            try:
                for index, (_, _, photo) in enumerate(self.fast_targets, 1):
                    shown = display_state(photo)
                    if index in (1, 6, 11):
                        self.capture.status("Capturing pose", f"Target {index}/{len(self.fast_targets)}.", index/len(self.fast_targets))
                    finish_state(shown)
                if not self.capture.fast_exposure_available:
                    exposure_error = "The installed phone companion does not support in-clip exposure changes."
                    return
                base_exposure, base_iso = self.args.video_exposure_us, self.args.video_iso
                iso_limit = (self.capture.camera.get("sensitivityIsoRange") or {}).get("upper", base_iso*2)
                short = max(1, base_exposure//2)
                higher_iso = min(base_iso*2, iso_limit)
                settings = [(base_exposure,base_iso), (short,base_iso), (short,higher_iso)]
                self.capture.status("Capturing exposure and ISO", "Keep the camera still.", -1)
                changed = False
                try:
                    for (tag_id, image, photo), (exposure_us, iso) in zip(self.fast_exposure_targets, dict.fromkeys(settings)):
                        self.switch_target(lambda: self.draw_photo(self.fast_neutral_photo))
                        if (exposure_us,iso) != (base_exposure,base_iso):
                            changed = True
                            applied = self.capture.command("exposure", exposure_us, iso)["appliedSettings"]
                        else:
                            applied = self.capture.read("state")["appliedSettings"]
                        finish_state(display_state(photo))
                        exposure_states.append((tag_id, image, exposure_us, iso, applied))
                except RuntimeError as error:
                    exposure_error = str(error)
                finally:
                    if changed:
                        self.switch_target(lambda: self.draw_photo(self.fast_neutral_photo))
                        try:
                            self.capture.command("exposure", base_exposure, base_iso)
                        except RuntimeError as error:
                            exposure_error = str(error)
            finally:
                self.restore_marker_target(pattern)

        # A repeat group remains inside this accepted pose attempt. Each additional
        # clip restarts Camera2 and the encoder while the target sequence is replayed.
        view, source = self.capture.fast_tracking(
            pattern, folder, prefix, acquire, ready_to_move if repeat_count == 1 else None,
            all_frame_results=repeat_count > 1)
        view["pose"] = self.capture_position
        previous = self.views["720p240"]
        if previous and (view["size"] != previous[0]["size"]
                         or signature(view["profile"]) != signature(previous[0]["profile"])):
            raise RuntimeError("The 240 fps camera geometry changed during the session.")
        target_ids = [item["displayTagId"] for item, _, _ in self.fast_targets]
        target_ids.extend(tag_id for tag_id, *_ in exposure_states)
        windows = {}
        try:
            windows = fast_burst.read_target_windows(source["videoPath"], target_ids,
                                                     frames_per_target=self.args.fast_frames)
            if len(windows) < len(target_ids):
                denser = fast_burst.read_target_windows(source["videoPath"], target_ids, stride=1,
                                                        frames_per_target=self.args.fast_frames)
                if len(denser) > len(windows):
                    windows = denser
        except (ValueError, cv2.error) as error:
            print(f"Could not read all target windows from {source['videoPath']}: {error}", flush=True)
        captures = []
        missing = []
        target_dir = folder/"direct-alignment-targets"
        target_dir.mkdir()
        for item, image, _ in self.fast_targets:
            window = windows.get(item["displayTagId"])
            if window is None:
                missing.append(item["id"])
                continue
            target_path = target_dir/f"{item['fileTag']}.png"
            if not cv2.imwrite(str(target_path), image):
                raise OSError(f"Could not save fast direct target {target_path}.")
            captures.append({
                **item, "repeatIndex":1,
                "targetPath":str(target_path), "targetSha256":sha256_file(target_path),
                "videoPath":source["videoPath"], "pose":self.capture_position,
                "frameWindow":window, "profile":source["profile"],
                "profileScope":"whole-clip; not joined to this frameWindow",
                "frameMetadataClockLinkage":"sensor-timestamps-unjoined-to-encoded-PTS",
                "captureMode":"constrained-high-speed-240fps",
                "processingProfile":"camera2-isp-h264-mp4-1280x720",
            })
        manifest = {"schema":"monitor-direct-alignment-captures/v1", "pose":self.capture_position,
                    "status":"partial" if missing else "captured", "missingTargets":missing,
                    "framesPerTarget":self.args.fast_frames, "captures":captures}
        write_json(folder/"direct-alignment-captures.json", manifest)
        view["directAlignmentCaptures"] = captures
        if missing:
            view["directAlignmentCaptureError"] = f"No stable frame window for {', '.join(missing)}."
        exposure_rows = []
        for index, (tag_id, image, exposure_us, iso, applied) in enumerate(exposure_states, 1):
            window = windows.get(tag_id)
            if window is None:
                exposure_error = f"No stable frame window for at least one requested exposure."
                continue
            target_path = folder/f"fast-exposure-target-{index:02d}.png"
            if not cv2.imwrite(str(target_path), image):
                raise OSError(f"Could not save fast exposure target {target_path}.")
            exposure_rows.append({
                "repeatIndex":1, "displayTagId":tag_id, "targetPath":str(target_path),
                "targetSha256":sha256_file(target_path), "videoPath":source["videoPath"], "frameWindow":window,
                "requestedExposureUs":exposure_us, "requestedIso":iso,
                "appliedSettings":applied,
            })
        write_json(folder/"fast-exposure-captures.json", {
            "schema":"monitor-fast-exposure-captures/v1", "captures":exposure_rows, "error":exposure_error,
            "pose":self.capture_position,
        })
        view["fastExposureCaptures"] = exposure_rows
        if exposure_error:
            view["fastExposureCaptureError"] = exposure_error

        if repeat_count > 1:
            repeat_root = folder / "same-pose-repeats"
            repeat_root.mkdir()
            repeat_rows = [{
                "repeatIndex":1, "videoPath":source["videoPath"],
                "videoSha256":sha256_file(source["videoPath"]),
                "markerVideoPath":view.get("videoPath"),
                "markerVideoSha256":sha256_file(view["videoPath"]),
                "recordPath":str(folder / f"{prefix}-fast-burst.json"),
                "profile":source["profile"], "videoMetadata":source.get("videoMetadata"),
                "markerPointsPath":str(folder / "720p240-points.npz"),
                "markerTargetPath":view.get("targetPath"),
                "markerTargetSha256":sha256_file(view["targetPath"]),
                "directAlignmentCaptures":captures, "exposureCaptures":exposure_rows,
                "frameMetadataClockLinkage":"sensor-timestamps-unjoined-to-encoded-PTS",
            }]
            repeat_manifest = {
                "schema":"monitor-same-pose-repeats/v1", "pose":self.capture_position,
                "captureAttempt":self.attempt, "repeatCount":repeat_count,
                "requestedProfile":{"width":1280,"height":720,"fps":240,
                                    "exposureTimeUs":self.args.video_exposure_us,
                                    "iso":self.args.video_iso,"focusDistanceDiopters":self.capture.focus},
                "poseGroupAssignment":"all clips share this accepted pose attempt",
                "motionVerification":("phone-IMU motion guard active throughout each target dwell" if self.args.unguided
                                      else "guided mode does not run the phone-IMU guard; camera movement is discouraged and marker correspondences support offline comparison"),
                "status":"partial", "repeats":repeat_rows,
            }
            write_json(folder / "same-pose-repeats.json", repeat_manifest)
            for repeat_index in range(2, repeat_count + 1):
                repeat_folder = repeat_root / f"repeat-{repeat_index:02d}"
                repeat_folder.mkdir()
                exposure_states.clear()
                repeat_prefix = f"{prefix}-repeat-{repeat_index:02d}"
                observation, repeat_source = self.capture.fast_tracking(
                    pattern, repeat_folder, repeat_prefix, acquire, None,
                    all_frame_results=True,
                )
                repeat_row = {
                    "repeatIndex":repeat_index, "videoPath":repeat_source["videoPath"],
                    "videoSha256":sha256_file(repeat_source["videoPath"]),
                    "markerVideoPath":observation.get("videoPath"),
                    "markerVideoSha256":sha256_file(observation["videoPath"]),
                    "profile":repeat_source["profile"],
                    "recordPath":str(repeat_folder / f"{repeat_prefix}-fast-burst.json"),
                    "status":"captured-pending-validation",
                }
                repeat_rows.append(repeat_row)
                repeat_manifest["repeats"] = repeat_rows
                write_json(folder / "same-pose-repeats.json", repeat_manifest)
                base_profile = source["profile"]
                repeat_profile = repeat_source["profile"]
                mode_keys = ("highSpeedRecording", "fpsRange", "width", "height")
                if (signature(repeat_profile) != signature(base_profile)
                        or any(repeat_profile.get(key) != base_profile.get(key) for key in mode_keys)):
                    message = f"Repeat {repeat_index} changed camera mode, crop, stabilization or optical profile; raw clip was retained."
                    repeat_row.update({"status":"rejected-profile-mismatch", "validationError":message})
                    write_json(folder / "same-pose-repeats.json", repeat_manifest)
                    raise ValueError(message)
                base_focus = base_profile.get("focusDistanceDiopters")
                repeat_focus = repeat_profile.get("focusDistanceDiopters")
                if (base_focus is None or repeat_focus is None or abs(base_focus-repeat_focus) > .06):
                    message = f"Repeat {repeat_index} applied focus differs by more than 0.06 D; raw clip was retained."
                    repeat_row.update({"status":"rejected-focus-mismatch", "validationError":message})
                    write_json(folder / "same-pose-repeats.json", repeat_manifest)
                    raise ValueError(message)
                repeat_marker_target = repeat_folder / "marker-target.png"
                if not cv2.imwrite(str(repeat_marker_target), pattern.image):
                    raise OSError(f"Could not save repeat marker target {repeat_marker_target}.")
                observation["targetPath"] = str(repeat_marker_target)
                observation["targetSha256"] = sha256_file(repeat_marker_target)
                np.savez_compressed(
                    repeat_folder / "720p240-points.npz", object=observation["object"],
                    image=observation["image"], size=observation["size"],
                    pose=self.capture_position, markerIds=np.asarray(observation["markerIds"], dtype=np.int32),
                )
                repeat_targets = [item[0]["displayTagId"] for item in self.fast_targets]
                repeat_targets.extend(item[0] for item in exposure_states)
                repeat_windows = fast_burst.read_target_windows(
                    repeat_source["videoPath"], repeat_targets,
                    frames_per_target=self.args.fast_frames)
                if len(repeat_windows) < len(repeat_targets):
                    dense = fast_burst.read_target_windows(
                        repeat_source["videoPath"], repeat_targets, stride=1,
                        frames_per_target=self.args.fast_frames)
                    if len(dense) > len(repeat_windows):
                        repeat_windows = dense
                repeat_captures = []
                repeat_missing = []
                repeat_target_dir = repeat_folder / "direct-alignment-targets"
                repeat_target_dir.mkdir()
                for item, image, _ in self.fast_targets:
                    window = repeat_windows.get(item["displayTagId"])
                    if window is None:
                        repeat_missing.append(item["id"])
                        continue
                    target_path = repeat_target_dir / f"{item['fileTag']}.png"
                    if not cv2.imwrite(str(target_path), image):
                        raise OSError(f"Could not save fast direct target {target_path}.")
                    repeat_captures.append({
                        **item, "targetPath":str(target_path), "targetSha256":sha256_file(target_path),
                        "videoPath":repeat_source["videoPath"], "pose":self.capture_position,
                        "frameWindow":window, "profile":repeat_source["profile"],
                        "profileScope":"whole-clip; not joined to this frameWindow",
                        "frameMetadataClockLinkage":"sensor-timestamps-unjoined-to-encoded-PTS",
                        "repeatIndex":repeat_index,
                        "captureMode":"constrained-high-speed-240fps",
                        "processingProfile":"camera2-isp-h264-mp4-1280x720",
                    })
                repeat_exposures = []
                for index, (tag_id, image, exposure_us, iso, applied) in enumerate(exposure_states, 1):
                    window = repeat_windows.get(tag_id)
                    if window is None:
                        continue
                    target_path = repeat_folder / f"fast-exposure-target-{index:02d}.png"
                    if not cv2.imwrite(str(target_path), image):
                        raise OSError(f"Could not save fast exposure target {target_path}.")
                    repeat_exposures.append({
                        "repeatIndex":repeat_index, "displayTagId":tag_id, "targetPath":str(target_path),
                        "targetSha256":sha256_file(target_path), "videoPath":repeat_source["videoPath"],
                        "frameWindow":window, "requestedExposureUs":exposure_us,
                        "requestedIso":iso, "appliedSettings":applied,
                    })
                write_json(repeat_folder / "direct-alignment-captures.json", {
                    "schema":"monitor-direct-alignment-captures/v1", "pose":self.capture_position,
                    "repeatIndex":repeat_index,
                    "status":"partial" if repeat_missing else "captured",
                    "missingTargets":repeat_missing, "framesPerTarget":self.args.fast_frames,
                    "captures":repeat_captures,
                })
                repeat_row.update({
                    "videoMetadata":repeat_source.get("videoMetadata"),
                    "markerPointsPath":str(repeat_folder / "720p240-points.npz"),
                    "markerTargetPath":str(repeat_marker_target),
                    "markerTargetSha256":observation["targetSha256"],
                    "recordPath":str(repeat_folder / f"{repeat_prefix}-fast-burst.json"),
                    "directAlignmentCaptures":repeat_captures,
                    "exposureCaptures":repeat_exposures,
                    "missingTargets":repeat_missing,
                    "frameMetadataClockLinkage":"sensor-timestamps-unjoined-to-encoded-PTS",
                    "status":"partial" if repeat_missing else "captured",
                })
                repeat_manifest["repeats"] = repeat_rows
                write_json(folder / "same-pose-repeats.json", repeat_manifest)
            repeat_manifest["status"] = "captured"
            write_json(folder / "same-pose-repeats.json", repeat_manifest)
            view["samePoseRepeatGroupPath"] = str(folder / "same-pose-repeats.json")
            if ready_to_move is not None:
                ready_to_move()
        return {"720p240":view}, {}, {"720p240":view}

    def show_photometric_target(self, image, title, description, progress):
        self.capture.require_target()
        self.capture.status(title,description,progress)
        self.switch_target(lambda: self.draw_calibration_image(image))
        self.capture.motion_wait(.35)

    def capture_photometric_sequence(self, view, pattern, folder):
        """Capture production 720p240 clips plus a separate lossless-YUV diagnostic."""
        profile = view["profile"]
        focus = self.args.video_focus if self.args.video_focus is not None else profile["focusDistanceDiopters"]
        exposure_us = max(1, int(round(profile["exposureTimeNs"]/1000)))
        iso = int(profile["iso"])
        manifest_path = folder/"photometric-captures.json"
        captures = []
        try:
            targets = photometric_capture_plan(self.size)
            for index, plan in enumerate(targets, 1):
                name=plan["target"]
                repeat_index=plan["repeatIndex"]
                image=plan["image"]
                target_path = folder/f"photometric-target-{plan['fileTag']}.png"
                video_prefix = f"photo-{view['pose']+1:02d}-{plan['fileTag']}"
                cv2.imwrite(str(target_path), image)
                self.show_photometric_target(
                    image, "Photometric capture",
                    f"Target {index}/{len(targets)} · {name}. Keep the camera still.",
                    (index-1)/len(targets),
                )
                # The renderer's production profile is constrained-high-speed 240 fps.
                # Camera2 cannot combine that session with the ordinary YUV ImageReader,
                # so the YUV stream is captured as a separate diagnostic profile.
                clip = self.capture._tracking_clip(
                    video_prefix, folder, focus, exposure_us, iso, duration=1.5,
                    high_speed=True,
                )
                diagnostic = None
                yuv_error = None
                try:
                    diagnostic = self.capture._tracking_clip(
                        video_prefix+"-yuv-diagnostic", folder, focus, exposure_us, iso,
                        duration=1.5, high_speed=False, lossless_yuv=True,
                    )
                    yuv_status = diagnostic.get("losslessYuv") or {}
                    if (not diagnostic.get("yuvPath") or int(yuv_status.get("frames") or 0) < 10
                            or yuv_status.get("error")):
                        detail = yuv_status.get("error")
                        raise RuntimeError(detail or "The Camera2 session produced no lossless YUV frames.")
                except (CaptureMotionRejected, CaptureStopped):
                    raise
                except Exception as error:
                    yuv_error = str(error)
                    if diagnostic:
                        diagnostic["rejectedYuvPath"] = diagnostic.get("yuvPath")
                        diagnostic["yuvPath"] = None
                        diagnostic["losslessYuvEligibility"] = "rejected"
                else:
                    diagnostic["losslessYuvEligibility"] = "eligible"
                captures.append({
                    "target":name, "targetPath":str(target_path),
                    "repeatIndex":repeat_index,
                    "videoPath":clip["videoPath"], "pose":int(view["pose"]),
                    "captureMode":"constrained-high-speed-240fps",
                    "processingProfile":"camera2-isp-h264-mp4-1280x720",
                    "profile":clip["profile"], "frameMetadata":clip["record"].get("frameMetadata"),
                    "videoMetadata":clip.get("videoMetadata"),
                    "diagnosticVideoPath":diagnostic.get("videoPath") if diagnostic else None,
                    "diagnosticProfile":diagnostic.get("profile") if diagnostic else None,
                    "diagnosticFrameMetadata":diagnostic["record"].get("frameMetadata") if diagnostic else None,
                    "diagnosticVideoMetadata":diagnostic.get("videoMetadata") if diagnostic else None,
                    "losslessYuvPath":diagnostic.get("yuvPath") if diagnostic else None,
                    "rejectedYuvPath":diagnostic.get("rejectedYuvPath") if diagnostic else None,
                    "losslessYuvEligibility":diagnostic.get("losslessYuvEligibility") if diagnostic else "unavailable",
                    "losslessYuv":diagnostic.get("losslessYuv") if diagnostic else None,
                    "diagnosticCaptureError":yuv_error,
                })
                write_json(manifest_path, {
                    "status":"captured", "pose":int(view["pose"]),
                    "captures":captures,
                })
        except Exception as error:
            write_json(manifest_path, {
                "status":"partial", "pose":int(view["pose"]),
                "captures":captures, "error":str(error),
            })
            raise
        finally:
            self.restore_marker_target(pattern)
        view["photometricCaptures"] = captures

    def capture_direct_alignment_sequence(self, view, pattern, folder):
        """Capture the multi-scale rendered-overlay targets at one stationary pose."""
        profile=view["profile"]
        focus=(self.args.video_focus if self.args.video_focus is not None
               else profile["focusDistanceDiopters"])
        exposure_us=max(1,int(round(profile["exposureTimeNs"]/1000)))
        iso=int(profile["iso"])
        target_dir=folder/"direct-alignment-targets"
        target_dir.mkdir(parents=True,exist_ok=True)
        captures=[]
        manifest_path=folder/"direct-alignment-captures.json"
        target_manifest_path=target_dir/"patterns.json"
        plan=direct_alignment_capture_plan(self.size)
        try:
            manifest_patterns=[]
            for index,item in enumerate(plan,1):
                image=item.pop("image")
                target_path=target_dir/f"{item['fileTag']}.png"
                if not cv2.imwrite(str(target_path),image):
                    raise OSError(f"Could not save direct-alignment target {target_path}.")
                item["targetPath"]=str(target_path.resolve())
                item["sha256"]=hashlib.sha256(target_path.read_bytes()).hexdigest()
                manifest_patterns.append({key:value for key,value in item.items()
                                          if key not in ("targetPath",)})
                write_json(target_manifest_path,{
                    "schema":"monitor-alignment-patterns/v1",
                    "displayPixels":list(self.size),"seed":20261203,
                    "captureOrder":"coarse-to-fine-smooth, selected inverted pairs, then sharp textures",
                    "patterns":manifest_patterns,
                })
                description = f"Pattern {index}/{len(plan)} · {item['stage']}. Keep the camera still."
                self.show_photometric_target(image,"Direct-alignment capture",description,(index-1)/len(plan))
                prefix=f"direct-{view['pose']+1:02d}-{item['fileTag']}"
                clip=self.capture._tracking_clip(
                    prefix,folder,focus,exposure_us,iso,
                    duration=DIRECT_ALIGNMENT_VIDEO_DURATION_SECONDS,
                    high_speed=True)
                diagnostic=None
                yuv_error=None
                try:
                    diagnostic=self.capture._tracking_clip(
                        prefix+"-yuv-diagnostic",folder,focus,exposure_us,iso,
                        duration=DIRECT_ALIGNMENT_YUV_DURATION_SECONDS,
                        high_speed=False,lossless_yuv=True)
                    yuv_status=diagnostic.get("losslessYuv") or {}
                    if (not diagnostic.get("yuvPath") or int(yuv_status.get("frames") or 0)<10
                            or yuv_status.get("error")):
                        raise RuntimeError(yuv_status.get("error") or
                                           "The Camera2 session produced no lossless YUV frames.")
                except (CaptureMotionRejected, CaptureStopped):
                    raise
                except Exception as error:
                    yuv_error=str(error)
                    if diagnostic:
                        diagnostic["rejectedYuvPath"]=diagnostic.get("yuvPath")
                        diagnostic["yuvPath"]=None
                        diagnostic["losslessYuvEligibility"]="rejected"
                else:
                    diagnostic["losslessYuvEligibility"]="eligible"
                captures.append({
                    **{key:value for key,value in item.items()
                       if key not in ("targetPath","sha256")},
                    "targetPath":str(target_path.resolve()),"targetSha256":item["sha256"],
                    "pose":int(view["pose"]),
                    "captureMode":"constrained-high-speed-240fps",
                    "processingProfile":"camera2-isp-h264-mp4-1280x720",
                    "videoPath":clip["videoPath"],"profile":clip["profile"],
                    "frameMetadata":clip["record"].get("frameMetadata"),
                    "videoMetadata":clip.get("videoMetadata"),
                    "diagnosticVideoPath":diagnostic.get("videoPath") if diagnostic else None,
                    "diagnosticProfile":diagnostic.get("profile") if diagnostic else None,
                    "diagnosticFrameMetadata":diagnostic["record"].get("frameMetadata") if diagnostic else None,
                    "diagnosticVideoMetadata":diagnostic.get("videoMetadata") if diagnostic else None,
                    "losslessYuvPath":diagnostic.get("yuvPath") if diagnostic else None,
                    "rejectedYuvPath":diagnostic.get("rejectedYuvPath") if diagnostic else None,
                    "losslessYuvEligibility":diagnostic.get("losslessYuvEligibility") if diagnostic else "unavailable",
                    "losslessYuv":diagnostic.get("losslessYuv") if diagnostic else None,
                    "diagnosticCaptureError":yuv_error,
                    "videoDurationSeconds":DIRECT_ALIGNMENT_VIDEO_DURATION_SECONDS,
                    "yuvDiagnosticDurationSeconds":DIRECT_ALIGNMENT_YUV_DURATION_SECONDS,
                })
                write_json(manifest_path,{"schema":"monitor-direct-alignment-captures/v1",
                                          "status":"captured","pose":int(view["pose"]),
                                          "captures":captures,
                                          "targetManifestPath":str(target_manifest_path.resolve())})
        except Exception as error:
            write_json(manifest_path,{"schema":"monitor-direct-alignment-captures/v1",
                                      "status":"partial","pose":int(view["pose"]),
                                      "captures":captures,"error":str(error),
                                      "targetManifestPath":str(target_manifest_path.resolve())})
            view["directAlignmentCaptures"]=captures
            if target_manifest_path.is_file():
                view["directAlignmentTargetManifest"]=json.loads(target_manifest_path.read_text())
            raise
        finally:
            self.restore_marker_target(pattern)
        view["directAlignmentCaptures"]=captures
        view["directAlignmentTargetManifest"]=json.loads(target_manifest_path.read_text())

    def message(self, description, *, title=None, progress=-2):
        if title is None:
            title = (f"Unguided calibration · {len(self.pose_estimates)} positions"
                     if self.args.unguided else f"Position {self.pose+1}")
        if self.args.unguided and self.rejection_notice and time.monotonic() < self.rejection_notice[0]:
            description = self.rejection_notice[1] + "\n" + description
        elif self.quality_summary and progress < -1:
            description += "\n\n" + self.quality_summary
        self.phone_status = (title,description,progress)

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
                try:
                    future.result()
                except Exception as error:
                    print(f"Capture cleanup: {error}", flush=True)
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
        self.preview_k = None
        self.last_preview = {}
        self.last_preview_at = None
        self.stable_since = None
        self.unguided_stable_markers = None
        self.paused = False
        self.set_busy(False)
        if self.args.unguided:
            self.message("Unguided capture is on. Move the camera around the monitor; each new view is recorded automatically after it stands still. Press Escape on the computer to finish.")
        else:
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
                    if self.args.unguided:
                        self.stable_since = None
                        self.unguided_stable_markers = None
                        self.last_preview = {}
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
        estimate = target_pose(self.pattern,markers,self.preview_k) if enough and (spread or self.args.unguided) else None
        now = time.monotonic()
        if (self.args.unguided and self.last_preview_at is not None
                and now-self.last_preview_at > UNGUIDED_MAX_PREVIEW_GAP_SECONDS):
            self.stable_since = None
            self.unguided_stable_markers = None
            self.last_preview = {}
        self.last_preview_at = now
        still = marker_motion(self.last_preview, markers) <= PREVIEW_MOTION_THRESHOLD_PX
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
            self.unguided_stable_markers = None
            self.guide_overlay = None
            return
        if self.args.unguided:
            self.on_unguided_preview(count, markers, enough, estimate, still)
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

    def on_unguided_preview(self, count, markers, enough, estimate, still):
        """Record each novel steady view without asking the user to follow a pose goal."""
        self.guide_overlay = None
        if not enough:
            self.stable_since = None
            self.unguided_stable_markers = None
            self.message(f"{count}/8 markers visible. Move the camera until more of the pattern is in view.")
            return
        if estimate is None:
            self.stable_since = None
            self.unguided_stable_markers = None
            self.message("The view is visible but its pose is uncertain. Keep moving to a clearer angle.")
            return

        # A pattern change may request one more image from the same tripod pose.
        # Otherwise a saved pose is suppressed until the user moves to a new view.
        if self.stationary_anchor is not None and same_unguided_view(estimate, self.stationary_anchor):
            settled = self.unguided_is_steady(still, markers)
            self.check_steady(settled, "Same position · ")
            return
        if any(same_unguided_view(estimate, old) for old in self.pose_estimates):
            self.stable_since = None
            self.unguided_stable_markers = None
            self.message("This view is already recorded. Move to a new angle or position.")
            return

        # Treat a settled camera move as the next physical position. The prior
        # pose remains distinct for held-out validation, even across pattern changes.
        if self.stationary_anchor is not None:
            if not still:
                self.stable_since = None
                self.unguided_stable_markers = None
                self.message("Camera movement detected. New views record automatically after you stop.")
                return
            self.next_move()
            self.plan_next = False
        settled = self.unguided_is_steady(still, markers)
        self.check_steady(settled)

    def unguided_is_steady(self, still, markers):
        """Reject gradual drift across the whole settling interval, not just frame to frame."""
        if not still:
            self.stable_since = None
            self.unguided_stable_markers = None
            return False
        if self.unguided_stable_markers is None:
            self.unguided_stable_markers = {key:value.copy() for key,value in markers.items()}
            return True
        if marker_motion(self.unguided_stable_markers, markers) > PREVIEW_MOTION_THRESHOLD_PX:
            self.stable_since = None
            self.unguided_stable_markers = {key:value.copy() for key,value in markers.items()}
            return False
        return True

    def check_steady(self, still, prefix=""):
        if not still:
            self.stable_since = None
            self.message(prefix+"Enough markers. Hold the tripod still.")
            return
        now = time.monotonic()
        if self.stable_since is None:
            self.stable_since = now
        duration = UNGUIDED_STILL_SECONDS if self.args.unguided else .65
        elapsed = now-self.stable_since
        if elapsed >= duration:
            self.start()
        elif self.args.unguided:
            self.message(prefix+"Keep the camera still.",
                         title=f"Capture starts in {duration-elapsed:.1f} s", progress=elapsed/duration)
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
        self.unguided_stable_markers = None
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
        elif self.args.unguided:
            for old in self.pose_estimates:
                if same_unguided_position(self.capture_estimate,old):
                    self.capture_position = old["position"]
                    break
        elif self.manual_capture:
            for old in self.pose_estimates:
                if same_view(self.capture_estimate,old):
                    self.capture_position = old["position"]
                    break
        self.accept_requested = False
        self.set_busy(True)
        self.attempt += 1
        folder = self.args.output / f"position-{self.pose+1:02d}-capture-{self.attempt:02d}"
        target_path = folder.parent / f"target-{self.attempt:02d}.png"
        pattern = self.pattern

        def run():
            cv2.imwrite(str(target_path), pattern.image)
            self.capture.overlay(None)
            capture_started = time.monotonic()

            def release_fast_pose():
                self.capture.require_target()
                if self.args.unguided:
                    self.capture.verify_capture_position(pattern, self.capture_preview)
                    self.capture.check_motion(stop=True)
                elapsed = time.monotonic()-capture_started
                write_json(folder/"fast-capture-timing.json", {"holdSeconds":elapsed})
                self.capture.status("Pose captured", "You can move while this pose saves.", -1)
                print(f"Fast pose hold: {elapsed:.2f} s", flush=True)

            try:
                try:
                    self.capture.require_target()
                    if self.args.unguided:
                        self.capture.start_motion_guard()
                        self.capture.verify_capture_position(pattern, self.capture_preview)
                    if self.args.capture_fast_burst:
                        results, errors, accepted = self.fast_record_position(pattern, folder, release_fast_pose)
                    else:
                        results, errors, accepted = self.record_position(pattern, folder)
                    if not self.args.capture_fast_burst:
                        self.capture.require_target()
                    if self.args.unguided and not self.args.capture_fast_burst:
                        self.capture.status("Checking camera position", "Keep still until this check finishes.", -1)
                        self.capture.verify_capture_position(pattern, self.capture_preview)
                finally:
                    try:
                        self.capture.check_motion(stop=True)
                    except CaptureMotionRejected:
                        if not self.finish_requested:
                            raise
            except CaptureStopped as error:
                self.discard_moving_capture(folder, target_path, str(error), status="cancelled")
                print("Stopped the in-progress pose. Earlier poses are saved.", flush=True)
                return str(error)
            except CaptureMotionRejected as error:
                self.discard_moving_capture(folder, target_path, str(error))
                return str(error)
            except Exception:
                # The raw media can be useful when processing fails after
                # transfer. Index it so the other saved poses remain usable.
                if folder.is_dir() and target_path.is_file():
                    write_capture_integrity(folder, self.args.output, target_path)
                raise

            if not self.finish_requested:
                self.capture.status("Saving capture", "You can move the camera to the next position.", -1)
            for name, view in accepted.items():
                self.views[name].append(view)
                point_fields = {"object":view["object"], "image":view["image"],
                                "size":view["size"], "pose":view["pose"]}
                if view.get("markerIds") is not None:
                    point_fields["markerIds"] = np.asarray(view["markerIds"], dtype=np.int32)
                np.savez_compressed(folder/f"{name}-points.npz", **point_fields)
            report = calibration_bundle(self.views, self.camera, self.display, self.args)
            write_json(self.args.output/"calibration.json", report)
            write_capture_integrity(folder, self.args.output, target_path)
            return report, results, errors

        self.root.after(0 if self.args.unguided else 330, lambda: self.wait_for(run, self.show_result))

    def record_position(self, pattern, folder):
        title = f"Capturing position {self.pose+1}"
        results, errors = self.capture.pair(
            pattern, folder, lambda text, progress: self.capture.status(title, text, progress))
        accepted = {}
        for name, view in results.items():
            view["pose"] = self.capture_position
            previous = self.views[name]
            first_view_at_position = not any(old["pose"] == view["pose"] for old in previous)
            if previous and (view["size"] != previous[0]["size"]
                             or signature(view["profile"]) != signature(previous[0]["profile"])):
                errors[name] = "Camera geometry changed mid-session. Check the camera, crop and zoom."
                continue
            if previous and abs(view["profile"]["focusDistanceDiopters"] - previous[0]["profile"]["focusDistanceDiopters"]) > .06:
                errors[name] = "Lens focus changed mid-session."
                continue
            if (name == "720p240" and self.args.capture_photometric_exposure and view["pose"] < 3
                    and first_view_at_position):
                try:
                    view["photometricBrackets"] = self.capture.photometric_bracket(
                        view, folder, lambda text, progress: self.capture.status("Exposure and ISO", text, progress))
                except (CaptureMotionRejected, CaptureStopped):
                    raise
                except Exception as error:
                    view["photometricBracketError"] = str(error)
                    write_json(folder/"photometric-bracket.json", {"status":"unavailable", "reason":str(error)})
                try:
                    self.capture_photometric_sequence(view, pattern, folder)
                except (CaptureMotionRejected, CaptureStopped):
                    raise
                except Exception as error:
                    view["photometricCaptureError"] = str(error)
                try:
                    self.capture_direct_alignment_sequence(view, pattern, folder)
                except (CaptureMotionRejected, CaptureStopped):
                    raise
                except Exception as error:
                    view["directAlignmentCaptureError"] = str(error)
            accepted[name] = view
        return results, errors, accepted

    def discard_moving_capture(self, folder, target_path, reason, *, status="rejected-motion"):
        if folder.is_dir():
            shutil.rmtree(folder)
        target_path.unlink(missing_ok=True)
        transfers_path = self.args.output / "media-transfers.json"
        if transfers_path.is_file():
            transfers = json.loads(transfers_path.read_text())
            prefix = folder.name + "/"
            transfers["transfers"] = [row for row in transfers["transfers"]
                                      if not row["path"].startswith(prefix)]
            write_json(transfers_path, transfers)
        rejected = self.args.output / "rejected-attempts"
        rejected.mkdir(exist_ok=True)
        note = rejected / f"{folder.name}.json"
        write_json(note, {"status":status, "reason":reason})
        write_capture_integrity(rejected, self.args.output)

    def show_result(self, result):
        if isinstance(result, str):
            self.last_preview = {}
            self.last_preview_at = None
            self.stable_since = None
            self.unguided_stable_markers = None
            self.rejection_notice = (time.monotonic() + 4, result)
            print(f"Capture rejected. {result}", flush=True)
            self.message(f"Hold still for {UNGUIDED_STILL_SECONDS:g} second to try again.", title="Capture rejected")
            return
        self.report, results, errors = result
        lines = []
        for name in MODES:
            if self.args.capture_fast_burst and name == "full-res":
                continue
            if name in errors:
                lines.append(f"{name} · {errors[name]}")
                continue
            mode = self.report["modes"].get(name, {})
            solution = mode.get("solution") or {}
            label = "Stills" if name == "full-res" else "240 fps"
            detail = f"{mode.get('positions',0)} views"
            if "worstHeldOutRmsPx" in solution:
                if solution.get("pooledHeldOutRmsPx") is not None:
                    detail += (f" · RMS all poses {solution['pooledHeldOutRmsPx']:.2f} pooled / "
                               f"{solution['worstHeldOutRmsPx']:.2f} worst px")
                else:
                    detail += f" · check {solution['worstHeldOutRmsPx']:.2f} px"
                detail += f" · {solution['occupiedImageZonesOf9']}/9 zones"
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
            if (self.capture_estimate is not None and self.stationary_anchor is None
                    and (self.args.unguided or not reused_position)):
                self.pose_estimates.append({**self.capture_estimate,"position":self.capture_position})
            self.retries = 0
            candidate = None
            if (not self.args.capture_fast_burst and self.capture_estimate is not None
                    and not reused_position and len(self.patterns_tried) < 3):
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
        self.unguided_stable_markers = None

    def finalize_calibration(self):
        def progress(stage):
            self.finalization_progress = (stage, time.monotonic())
            print(f"{stage}…", flush=True)

        if self.screensaver_window:
            try:
                subprocess.run(["xdg-screensaver", "resume", self.screensaver_window], timeout=5)
            except (OSError, subprocess.SubprocessError) as error:
                print(f"Could not release display sleep inhibition: {error}", flush=True)
        controller = self.capture.controller
        if controller and controller.socket:
            try:
                self.capture.status("Finalizing calibration", "See the computer terminal for progress.")
                self.capture.command("close")
            except Exception as error:
                print(f"Could not stop the phone preview: {error}", flush=True)
        try:
            if self.views["720p240"]:
                report = calibration_bundle(self.views, self.camera, self.display, self.args,
                                            include_psf=True, progress=progress)
                progress("Saving the final report and updating the dataset index")
                externalize_calibration_model_sidecars(report, self.args.output)
                write_json(self.args.output/"calibration.json", report)
                refresh_dataset_integrity(self.args.output)
                self.report = report
        finally:
            if controller and controller.socket:
                try:
                    try:
                        self.capture.status("Session ended", "See the computer terminal for the results.")
                    finally:
                        self.capture.close()
                except Exception as error:
                    print(f"Phone cleanup: {error}", flush=True)

    def finish(self):
        if not self.finish_requested:
            self.finish_requested = True
            self.root.withdraw()
            self.capture.stop_requested.set()
            print("Target closed. Final calibration progress will appear here.", flush=True)
        if self.busy or self.preview_pending or self.finalizing:
            return
        self.finalizing = True
        self.finalization_progress = ("Closing the capture session", time.monotonic())
        future = self.pool.submit(self.finalize_calibration)
        next_update = time.monotonic() + 10

        def poll():
            nonlocal next_update
            if not future.done():
                now = time.monotonic()
                stage, since = self.finalization_progress
                if now >= next_update:
                    if now-since >= 10:
                        print(f"{stage}… {now-since:.0f} s", flush=True)
                    next_update = now + 10
                self.root.after(200, poll)
                return
            try:
                future.result()
            except Exception as error:
                print(f"Final calibration failed: {error}", flush=True)
            finally:
                self.pool.shutdown(wait=False)
                self.root.destroy()
            print_session_summary(self.args.output,time.monotonic()-self.session_started,self.attempt)

        self.root.after(200, poll)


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
    parser.add_argument("--unguided", action="store_true",
                        help="Automatically capture each new, steady camera view without pose guidance.")
    parser.add_argument("--full-photometric", action="store_true",
                        help="Offer the separate, longer exposure, noise and lossless reference procedure.")
    parser.add_argument("--fast-frames", choices=(10,20), type=int, default=10,
                        help="Stable 240 fps frames to keep per target in the fast pose burst.")
    parser.add_argument("--same-pose-repeat-count", type=int, default=1,
                        help="Opt in to independently restarted fast 240 fps clips at each accepted pose (count includes the first clip).")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--left-right-cm", type=float, nargs=2, metavar=("LEFT","RIGHT"),
                        help="Maximum travel to each side from the starting position.")
    parser.add_argument("--down-up-cm", type=float, nargs=2, metavar=("DOWN","UP"),
                        help="Maximum tripod height change relative to the starting position.")
    parser.add_argument("--closer-back-cm", type=float, nargs=2, metavar=("CLOSER","BACK"),
                        help="Maximum travel toward and away from the display relative to the start.")
    parser.add_argument("--debug-preview", action="store_true", help="Save the first preview in each tracking state.")

    args = parser.parse_args()
    if not 1 <= args.same_pose_repeat_count <= 10:
        parser.error("Same-pose repeat count must be between 1 and 10.")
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
    root.title("Monitor camera calibration setup")
    root.geometry("560x250")
    root.resizable(False, False)
    options = tk.Frame(root, padx=24, pady=20)
    options.pack(fill="both", expand=True)
    tk.Label(options, text="Calibration options", font=("TkDefaultFont", 15, "bold")).pack(anchor="w")
    label = ("Capture full photometric, noise and direct-alignment references"
             if args.full_photometric else "Capture the fast 240 fps direct-alignment burst")
    description = (
        "Exposure and ISO brackets, repeated flat fields and edges, 33 patterns and lossless YUV diagnostics."
        if args.full_photometric else
        f"One short clip per pose with markers and 15 targets. Use {args.fast_frames} stable frames per target. "
        "Uncheck to capture full-resolution and 240 fps geometry only.")
    tk.Label(options, text="Choose what to capture at each position.",
             justify="left", wraplength=500).pack(anchor="w", pady=(10, 8))
    photometric_exposure = tk.BooleanVar(value=True)
    tk.Checkbutton(
        options,
        text=label,
        variable=photometric_exposure, anchor="w", justify="left", wraplength=500,
    ).pack(anchor="w", pady=4)
    tk.Label(options, text=description,
             justify="left", wraplength=500, fg="#555555").pack(anchor="w", pady=(2, 12))

    def begin_calibration():
        args.capture_fast_burst = bool(photometric_exposure.get()) and not args.full_photometric
        args.capture_photometric_exposure = bool(photometric_exposure.get()) and args.full_photometric
        if args.capture_fast_burst and shutil.which("ffmpeg") is None:
            from tkinter import messagebox
            messagebox.showerror("FFmpeg is missing", "Install FFmpeg or uncheck fast capture to use geometry only.")
            return
        for child in root.winfo_children():
            child.destroy()
        Guide(root,args,display)

    buttons = tk.Frame(options)
    buttons.pack(anchor="e")
    tk.Button(buttons, text="Cancel", command=root.destroy).pack(side="right", padx=(8, 0))
    tk.Button(buttons, text="Start calibration", command=begin_calibration, default="active").pack(side="right")
    root.bind("<Return>", lambda _: begin_calibration())
    root.mainloop()


if __name__ == "__main__":
    main()
