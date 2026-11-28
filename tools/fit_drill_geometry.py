"""Calibrate native drill video from visible table markings and matched JPEGs."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.calibrate_tracking_capture import matches
from tools.fit_physics_ball_trajectory import camera_basis


WORLD_LINES = np.array([
    [[0,.7625,0],[2.74,.7625,0]],
    [[0,.7425,0],[2.74,.7425,0]],
    [[0,-.7625,0],[2.74,-.7625,0]],
    [[.02,-.7425,0],[2.72,-.7425,0]],
    [[2.74,-.7625,0],[2.74,.7625,0]],
    [[2.72,-.7425,0],[2.72,.7425,0]],
    [[0,0,0],[2.74,0,0]],
    [[1.37,-.7625,.15],[1.37,.7625,.15]],
])
LINE_NAMES = ["near outer", "near paint edge", "far outer", "far paint edge",
              "end outer", "end paint edge", "centre stripe", "net tape"]
LINE_WEIGHTS = np.array([1,1,1,.6,1,1,.6,.12])


def sample_lines(lines):
    fraction = np.linspace(0, 1, 33)[None, :, None]
    return lines[:, :1] + fraction * (lines[:, 1:] - lines[:, :1])


def image_ray_contour(camera, width, height):
    """Trace the undistorted rays corresponding to the image boundary."""
    u = np.linspace(0.,width-1,129)
    v = np.linspace(0.,height-1,129)
    boundary = np.concatenate((
        np.column_stack((u,np.zeros_like(u))),
        np.column_stack((np.full_like(v,width-1),v)),
        np.column_stack((u[::-1],np.full_like(u,height-1))),
        np.column_stack((np.zeros_like(v),v[::-1])),
    ))
    if hasattr(cv2, "undistortPointsIter"):
        polygon = cv2.undistortPointsIter(
            boundary[:,None,:],camera.k.astype(float),camera.distortion,None,None,
            (cv2.TERM_CRITERIA_MAX_ITER | cv2.TERM_CRITERIA_EPS,100,1e-9),
        ).reshape(-1,2)
    else:
        # Some packaged OpenCV builds (including 5.0 wheels) expose only the
        # standard fixed-iteration API. This is used only to clip viewer lines
        # to the image footprint; retain compatibility without blocking review.
        polygon = cv2.undistortPoints(
            boundary[:,None,:],camera.k.astype(float),camera.distortion,None,None,
        ).reshape(-1,2)
    return polygon.astype(np.float32)


def visible_line_segments(camera, lines, width, height):
    """Clip finite lines to the undistorted image footprint before projection."""
    contour = image_ray_contour(camera,width,height)
    polygon = contour.astype(float)
    edges = np.roll(polygon,-1,axis=0)-polygon

    def cross(a,b):
        return a[...,0]*b[...,1]-a[...,1]*b[...,0]

    def clip_segment(ends):
        ends = ends@camera.r.T+camera.t
        z = ends[:,2]
        if np.max(z) <= .02:
            return []
        for i in np.flatnonzero(z < .02):
            ends[i] += (ends[1-i]-ends[i])*(.02-z[i])/(z[1-i]-z[i])
        a,b = ends[:,:2]/ends[:,2,None]
        delta = b-a
        denominator = cross(delta,edges)
        active = abs(denominator)>1e-12
        rel = polygon[active]-a
        t = cross(rel,edges[active])/denominator[active]
        s = cross(rel,delta)/denominator[active]
        cuts = np.unique(np.r_[0.,t[(s>=0)&(s<=1)&(t>0)&(t<1)],1.])
        visible = []
        for start,stop in zip(cuts[:-1],cuts[1:]):
            middle = tuple(a+delta*(start+stop)/2)
            if cv2.pointPolygonTest(contour,middle,False) < 0:
                continue
            rays = a+np.linspace(start,stop,65)[:,None]*delta
            pixels = cv2.projectPoints(np.c_[rays,np.ones(len(rays))],np.zeros(3),np.zeros(3),
                                       camera.k.astype(float),camera.distortion)[0][:,0,:]
            inside = np.flatnonzero(np.isfinite(pixels).all(axis=1) &
                                   (pixels>=-.01).all(axis=1) &
                                   (pixels<=[width-1+.01,height-1+.01]).all(axis=1))
            for group in np.split(inside,np.flatnonzero(np.diff(inside)>1)+1):
                if len(group)>=2:
                    visible.append(np.clip(pixels[group],[0,0],[width-1,height-1]).round(2).tolist())
        return visible

    return [clip_segment(ends) for ends in lines]


def line(ends):
    a = np.cross(np.r_[ends[0], 1], np.r_[ends[1], 1])
    return a / np.linalg.norm(a[:2])


def similarity(reference, target):
    source, destination = matches(reference, target)
    fit = (np.floor(source[:,0]/280) + np.floor(source[:,1]/190)) % 3 != 0
    matrix, inliers = cv2.estimateAffinePartial2D(
        source[fit], destination[fit], method=cv2.RANSAC,
        ransacReprojThreshold=2.5, maxIters=5000)
    if matrix is None or np.count_nonzero(inliers) < 30:
        raise ValueError("Insufficient still-to-video or video-to-video feature matches")
    error = np.linalg.norm(source @ matrix[:,:2].T + matrix[:,2] - destination, axis=1)
    consistent = error < 2.5
    held = error[~fit & consistent]
    if len(held) < 15:
        raise ValueError("Insufficient independent transform checks")
    return matrix, {
        "scale": float(np.linalg.norm(matrix[0,:2])),
        "matches": len(error),
        "inliers": int(consistent.sum()),
        "heldInlierCount": len(held),
        "heldInlierMedianPx": float(np.median(held)),
        "heldInlierP95Px": float(np.quantile(held, .95)),
        "heldContaminationFraction": float(np.mean(~consistent[~fit])),
    }


class Camera:
    def __init__(self, config):
        self.k = np.asarray(config["matrix"])
        self.distortion = np.asarray(config.get("distortionOpenCV", [0.] * 5), dtype=float)
        self.has_distortion = bool(np.any(self.distortion))
        self.r = np.asarray(config["rotation"])
        self.t = np.asarray(config["translation"])
        self.center = -self.r.T @ self.t

    def project(self, points, distorted=True):
        camera = np.asarray(points) @ self.r.T + self.t
        normalized = camera[..., :2] / np.maximum(camera[..., 2:], .01)
        if distorted and self.has_distortion:
            # The polynomial has no useful continuation for singular flight trials.
            normalized = np.where(np.abs(normalized) < 1e4, normalized, np.nan)
            x, y = np.moveaxis(normalized, -1, 0)
            k1, k2, p1, p2, k3 = self.distortion
            radius2 = x*x + y*y
            radial = 1 + radius2*(k1 + radius2*(k2 + radius2*k3))
            normalized = np.stack((
                x*radial + 2*p1*x*y + p2*(radius2 + 2*x*x),
                y*radial + p1*(radius2 + 2*y*y) + 2*p2*x*y,
            ), axis=-1)
        return normalized @ self.k[:2, :2].T + self.k[:2, 2]

    def undistort(self, pixels):
        pixels = np.asarray(pixels, dtype=float)
        if not self.has_distortion:
            return pixels
        return cv2.undistortPoints(np.ascontiguousarray(pixels.reshape(-1, 1, 2)),
                                   self.k, self.distortion, P=self.k).reshape(pixels.shape)

    def rays(self, pixels):
        pixels = self.undistort(pixels)
        return np.column_stack((pixels, np.ones(len(pixels)))) @ np.linalg.inv(self.k).T @ self.r

    def at_height(self, pixels, height):
        ray = self.rays(pixels)
        return self.center + ray * ((height - self.center[2]) / ray[:,2])[:,None]


def seed_camera(manifest):
    cal = manifest["cameraCalibration"]
    pose = dict(cal["pose"], cameraSide=cal["cameraSide"], coordinateVersion=cal["coordinateVersion"])
    pos, forward, right, up = camera_basis(pose)
    rotation = np.stack([right,-up,forward])
    return rotation, -rotation @ pos


def gravity_up(recording):
    # Use the same orientation convention as the app's camera calibration.
    program = ("const fs=require('fs'),c=require('./camera-extrinsic-calibration.js');"
               "const p=JSON.parse(fs.readFileSync(0,'utf8'));"
               "console.log(JSON.stringify(c.gravityOrientation(p.samples,[],p.angle)));")
    samples = json.loads(recording.file("-calibration-motion.json").read_text())["samples"]
    angle = recording.manifest["camera"]["sensorOrientationDeg"]
    result = subprocess.run(["node", "-e", program], check=True, text=True, capture_output=True,
                            input=json.dumps({"samples": samples, "angle": angle}),
                            cwd=Path(__file__).resolve().parents[1])
    return -np.asarray(json.loads(result.stdout)["cameraGravity"])


def calibrate(recording, image, controls, reference, folder):
    h, w = image.shape[:2]
    monitor = json.loads(Path(__file__).with_name("drill_monitor_intrinsics.json").read_text())
    video = recording.manifest["videoStarted"]
    camera = recording.manifest["camera"]
    camera_id = camera["cameraId"]
    matching_lens = any(np.isclose(focal, monitor["focalLengthMm"])
                        for focal in camera.get("focalLengthsMm", []))
    transfer_report = None
    mode = (camera_id, [w, h], video["frameRate"])
    if matching_lens and mode == (monitor["cameraId"], monitor["imageSize"], monitor["fps"]):
        intrinsics = monitor
        k = np.asarray(monitor["cameraMatrix"])
        distortion = monitor["distortionOpenCV"]
    else:
        still = cv2.imread(str(recording.file("-calibration.jpg")),
                           cv2.IMREAD_IGNORE_ORIENTATION | cv2.IMREAD_COLOR)
        still = cv2.resize(still, (w, h), interpolation=cv2.INTER_AREA)
        transfer, transfer_report = similarity(still, image)
        legacy = recording.manifest["cameraCalibration"]["cameraIntrinsics"]
        fx = legacy["fx"] * w / legacy["referenceWidth"]
        fy = legacy["fy"] * h / legacy["referenceHeight"]
        center = transfer[:, :2] @ np.array([(w-1)/2, (h-1)/2]) + transfer[:, 2]
        scale = transfer_report["scale"]
        k = np.array([[fx*scale, 0, center[0]], [0, fy*scale, center[1]], [0, 0, 1]])
        distortion = [0.] * 5
        intrinsics = {"source": "recording manifest and still transfer"}
    reference_registration = None
    if reference is not None:
        registration, reference_registration = similarity(reference, image)
        controls = controls @ registration[:, :2].T + registration[:, 2]
    return fit_table_pose(image, controls, folder, k, distortion, intrinsics,
                          *seed_camera(recording.manifest), gravity_up(recording),
                          transfer_report, reference_registration)


def fit_table_pose(image, controls, folder, k, distortion, intrinsics, r0, t0, up,
                   transfer_report=None, reference_registration=None):
    def unpack(params):
        return {"matrix": k, "distortionOpenCV": distortion,
                "rotation": cv2.Rodrigues(params[:3])[0], "translation": params[3:]}

    seed = Camera({"matrix": k, "distortionOpenCV": distortion, "rotation": r0, "translation": t0})
    straight_controls = seed.undistort(controls)
    observed = np.concatenate([straight_controls, np.ones((len(controls), 2, 1))], axis=2)

    def line_errors(cam, indices):
        projected_lines = np.array([line(points) for points in cam.project(WORLD_LINES[indices], distorted=False)])
        return (observed[indices] * projected_lines[:,None,:]).sum(axis=2)

    def fit(indices, initial):
        def residual(params):
            cam = Camera(unpack(params))
            return np.r_[(line_errors(cam, indices) * LINE_WEIGHTS[indices,None]).ravel(),
                         300*(cam.r[:,2] - up)]
        return least_squares(residual, initial, loss="soft_l1", f_scale=1.5).x

    initial = np.r_[cv2.Rodrigues(r0)[0].ravel(), t0]
    all_indices = np.flatnonzero(np.isfinite(controls).all(axis=(1, 2)))
    # Entire stripe groups are withheld on a separate fit. Some are much weaker
    # scale constraints than the full set, so expose each diagnostic separately.
    held = {}
    for group in ([1], [3], [6], [7]):
        if group[0] not in all_indices:
            continue
        solution = fit(all_indices[~np.isin(all_indices, group)], initial)
        held[LINE_NAMES[group[0]]] = line_errors(Camera(unpack(solution)), group).ravel().tolist()
    fitted = Camera(unpack(fit(all_indices, initial)))

    def overlay(cam, filename):
        view = image.copy()
        segments = np.concatenate((WORLD_LINES, [[[1.37,-.7625,0],[1.37,.7625,0]]]))
        for index, segment in enumerate(cam.project(sample_lines(segments))):
            cv2.polylines(view, [np.rint(segment).astype(np.int32)], False,
                          (200,140,30) if index >= 7 else (45,229,229), 1, cv2.LINE_AA)
        cv2.imwrite(str(filename), view)

    old = seed
    overlay(old, folder/"table-saved-pose.jpg")
    overlay(fitted, folder/"table-overlay.jpg")
    return {
        "matrix": k.tolist(),
        "distortionOpenCV": distortion,
        "intrinsicsSource": intrinsics,
        "lineResidualSpace": "undistorted pixels",
        "rotation": fitted.r.tolist(),
        "translation": fitted.t.tolist(),
        "cameraCenterM": fitted.center.tolist(),
        "gravityUpCamera": up.tolist(),
        "tableUpToImuDegrees": float(np.rad2deg(np.arccos(np.clip(fitted.r[:,2] @ up,-1,1)))),
        "stillTransfer": transfer_report,
        "referenceRegistration": reference_registration,
        "controlPixels": dict(zip((LINE_NAMES[i] for i in all_indices), controls[all_indices].tolist())),
        "fittedLineResidualPx": dict(zip((LINE_NAMES[i] for i in all_indices), line_errors(fitted, all_indices).tolist())),
        "savedPoseLineResidualPx": dict(zip((LINE_NAMES[i] for i in all_indices), line_errors(old, all_indices).tolist())),
        "heldMarkingLineResidualPx": held,
        "netHeightM": .15,
        "tableM": [2.74, 1.525],
    }
