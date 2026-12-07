#!/usr/bin/env python3
"""Synthetic geometry fixtures and a curved-monitor virtual camera renderer.

The calibration fixture generates screen-surface corner coordinates, projects
them through OpenCV's camera model, and sends those correspondences through the
same ``fit`` and ``quality`` functions used by the real calibration workflow.
The renderer maps camera pixels back to an arbitrary supplied monitor image by
intersecting camera rays with the configured flat or cylindrical display.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

import cv2
import numpy as np

try:  # Works both as ``python tools/synthetic_monitor_geometry.py`` and as a module.
    from .monitor_camera_calibration import fit, look_at, quality, surface_points
except ImportError:  # pragma: no cover - exercised by the script entry point.
    from monitor_camera_calibration import fit, look_at, quality, surface_points


DEFAULT_POSES = (
    # Keep the whole monitor visible across seven poses and place actual
    # features inside every production edge-coverage band at realistic camera
    # distances.
    ((0.0, 0.0, -467.5), (0.0, 0.0, 0.0)),
    ((137.5, 0.0, -522.5), (0.0, 0.0, 0.0)),
    ((-137.5, 0.0, -522.5), (0.0, 0.0, 0.0)),
    ((0.0, 88.0, -495.0), (0.0, 0.0, 0.0)),
    ((0.0, -88.0, -495.0), (0.0, 0.0, 0.0)),
    ((165.0, 66.0, -550.0), (0.0, 40.0, 0.0)),
    ((-165.0, -55.0, -550.0), (0.0, -40.0, 0.0)),
)


def _validate_camera(camera_matrix, distortion, image_size):
    width, height = map(int, image_size)
    matrix = np.asarray(camera_matrix, dtype=np.float64)
    coeffs = np.asarray(distortion, dtype=np.float64).reshape(-1)
    if width <= 0 or height <= 0:
        raise ValueError("Camera imageSize must contain positive width and height.")
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all() or matrix[0, 0] <= 0 or matrix[1, 1] <= 0:
        raise ValueError("cameraMatrix must be a finite 3x3 OpenCV camera matrix with positive focal lengths.")
    if len(coeffs) not in (4, 5, 8, 12, 14) or not np.isfinite(coeffs).all():
        raise ValueError("distortionOpenCV must contain 4, 5, 8, 12, or 14 finite coefficients.")
    return matrix, coeffs, (width, height)


DEFAULT_DISPLAY_MM = (798.0, 335.0)
DEFAULT_RADIUS_MM = 3800.0


def make_optimizer_fixture(*, camera_size=(1280, 720), display_size=(1720, 720),
                           display_mm=DEFAULT_DISPLAY_MM, radius_mm=DEFAULT_RADIUS_MM,
                           camera_matrix=None, distortion=None, measurement_sigma_px=0.0,
                           seed=20261203, poses=DEFAULT_POSES, columns=13, rows=9,
                           half_size_px=12.0):
    """Make real-optimizer inputs with known curved-target coordinates.

    ``measurement_sigma_px`` is the per-coordinate Gaussian localization error
    in pixels. Zero yields exact CV projections. Each view retains one integer
    pose group so the production leave-one-position-out quality calculation can
    be applied without merging captures.
    """
    width, height = map(int, camera_size)
    display_size = tuple(map(int, display_size))
    display_mm = tuple(map(float, display_mm))
    if width <= 0 or height <= 0 or len(display_mm) != 2 or min(display_mm) <= 0:
        raise ValueError("Camera and physical display dimensions must be positive.")
    if not math.isfinite(radius_mm) or radius_mm < 0:
        raise ValueError("radius_mm must be finite and nonnegative; use zero for a flat monitor.")
    if radius_mm > 0 and display_mm[0] >= math.pi*radius_mm:
        raise ValueError("A curved display width must be less than pi times its radius.")
    if not math.isfinite(measurement_sigma_px) or measurement_sigma_px < 0:
        raise ValueError("measurement_sigma_px must be finite and nonnegative.")
    if camera_matrix is None:
        camera_matrix = [[1000.0, 0, (width-1)/2],
                         [0, 1020.0, (height-1)/2], [0, 0, 1]]
    if distortion is None:
        distortion = [-.06, .015, .0004, -.0003, 0.0]
    matrix, coeffs, camera_size = _validate_camera(camera_matrix, distortion, (width, height))

    # Generate the actual feature geometry with the caller's monitor, rather
    # than the defaults used by the helper's convenient initial implementation.
    feature_pixels, feature_centers = [], []
    for y in np.linspace(.08, .92, rows):
        for x in np.linspace(.05, .95, columns):
            cx, cy = x*(display_size[0]-1), y*(display_size[1]-1)
            feature_pixels.append([[cx-half_size_px, cy-half_size_px],
                                   [cx+half_size_px, cy-half_size_px],
                                   [cx+half_size_px, cy+half_size_px],
                                   [cx-half_size_px, cy+half_size_px]])
            feature_centers.append([cx, cy])
    object_features = surface_points(np.asarray(feature_pixels).reshape(-1, 2),
                                     display_size, display_mm, radius_mm).reshape(-1, 4, 3)
    object_centers = surface_points(np.asarray(feature_centers), display_size, display_mm, radius_mm)
    rng = np.random.default_rng(seed)
    views = []
    camera_truth_poses = []
    for pose_id, (position, aim) in enumerate(poses):
        rvec, tvec = look_at(np.asarray(position, dtype=np.float64),
                             np.asarray(aim, dtype=np.float64))
        projected = cv2.projectPoints(object_features.reshape(-1, 3), rvec, tvec,
                                       matrix, coeffs)[0].reshape(-1, 4, 2)
        projected_centers = cv2.projectPoints(object_centers, rvec, tvec,
                                              matrix, coeffs)[0].reshape(-1, 2)
        visible = ((projected_centers[:, 0] >= -30) &
                   (projected_centers[:, 0] <= width+30) &
                   (projected_centers[:, 1] >= -30) &
                   (projected_centers[:, 1] <= height+30))
        if int(visible.sum()) < 12:
            raise ValueError(f"Synthetic pose {pose_id} has fewer than 12 visible features.")
        objects = object_features[visible].reshape(-1, 3).astype(np.float32)
        # Retain clean projections beside simulated observations. This lets
        # tests score the recovered camera against ground truth instead of
        # only measuring how well it explains the same noisy coordinates it
        # was fitted to.
        truth_image_points = projected[visible].reshape(-1, 2)
        image_points = truth_image_points.copy()
        if measurement_sigma_px:
            image_points = image_points + rng.normal(0.0, measurement_sigma_px, image_points.shape)
        views.append({"object": objects,
                      "image": image_points.astype(np.float32),
                      "truthImage": truth_image_points.astype(np.float32),
                      "size": camera_size,
                      "pose": pose_id,
                      "featureCount": int(visible.sum()),
                      "measurementSigmaPx": float(measurement_sigma_px)})
        camera_truth_poses.append({"rotationVector": rvec.reshape(3).tolist(),
                                   "translationVector": tvec.reshape(3).tolist(),
                                   "cameraPositionMm": list(map(float, position)),
                                   "aimPointMm": list(map(float, aim))})
    truth = {"cameraMatrix": matrix.tolist(), "distortionOpenCV": coeffs.tolist(),
             "cameraSize": list(camera_size), "displaySize": list(display_size),
             "displayMm": list(display_mm), "radiusMm": float(radius_mm),
             "measurementSigmaPx": float(measurement_sigma_px),
             "seed": int(seed), "poses": camera_truth_poses}
    return views, truth


def evaluate_optimizer_fixture(views, truth, target_rms_px=.5):
    """Fit and score a fixture using production fitting and grouped validation.

    In addition to the production noisy-observation metric, score held-out
    marker corners against the clean projections from the known camera. This
    reports calibration error independently from the injected localization
    noise.
    """
    fit_rms, matrix, distortion, _ = fit(views)
    report = quality(views, target_rms_px, None)
    truth_errors = []
    truth_by_pose = []
    for pose_id in sorted({view["pose"] for view in views}):
        training_views = [view for view in views if view["pose"] != pose_id]
        held_views = [view for view in views if view["pose"] == pose_id]
        _, held_matrix, held_distortion, _ = fit(training_views)
        errors = []
        for view in held_views:
            held_mask = (np.arange(len(view["object"])) // 4) % 2 == 1
            training_mask = ~held_mask
            ok, rotation, translation = cv2.solvePnP(
                view["object"][training_mask], view["image"][training_mask],
                held_matrix, held_distortion, flags=cv2.SOLVEPNP_SQPNP)
            if not ok:
                raise ValueError(f"Could not estimate synthetic held-out pose {pose_id}.")
            rotation, translation = cv2.solvePnPRefineLM(
                view["object"][training_mask], view["image"][training_mask],
                held_matrix, held_distortion, rotation, translation)
            predicted = cv2.projectPoints(
                view["object"][held_mask], rotation, translation,
                held_matrix, held_distortion)[0].reshape(-1, 2)
            errors.extend(np.linalg.norm(predicted-view["truthImage"][held_mask], axis=1))
        pose_rms = float(np.sqrt(np.mean(np.square(errors))))
        truth_by_pose.append({"pose": int(pose_id), "rmsPx": pose_rms,
                              "corners": len(errors)})
        truth_errors.extend(errors)
    worst_truth_rms = max(item["rmsPx"] for item in truth_by_pose)
    truth_matrix = np.asarray(truth["cameraMatrix"], dtype=np.float64)
    truth_distortion = np.asarray(truth["distortionOpenCV"], dtype=np.float64)
    return {"fitRmsPx": float(fit_rms),
            "worstHeldOutRmsPx": report.get("worstHeldOutRmsPx"),
            "heldOutPoses": report.get("heldOutPoses", []),
            "groundTruthHeldOutRmsPx": float(np.sqrt(np.mean(np.square(truth_errors)))),
            "worstGroundTruthHeldOutRmsPx": worst_truth_rms,
            "groundTruthHeldOutPoses": truth_by_pose,
            "cameraMatrix": matrix.tolist(),
            "distortionOpenCV": distortion.reshape(-1).tolist(),
            "cameraMatrixAbsError": np.abs(matrix-truth_matrix).tolist(),
            "distortionAbsError": np.abs(distortion.reshape(-1)-truth_distortion).tolist(),
            "targetRmsPx": float(target_rms_px),
            "meetsRmsTarget": bool(worst_truth_rms <= target_rms_px),
            "productionQuality": report}


def _validate_optical_layers(optical_layers):
    """Normalize contiguous layers listed from the pixel plane toward air."""
    if optical_layers is None:
        return ()
    if not isinstance(optical_layers, (list, tuple)):
        raise ValueError("optical_layers must be an array of thickness/index objects.")
    layers = []
    for index, layer in enumerate(optical_layers):
        if not isinstance(layer, dict):
            raise ValueError(f"optical_layers[{index}] must be an object.")
        thickness = float(layer.get("thicknessMm", float("nan")))
        refractive_index = float(layer.get("refractiveIndex", float("nan")))
        if not np.isfinite([thickness, refractive_index]).all() or thickness < 0 or refractive_index <= 0:
            raise ValueError("Each optical layer needs finite thicknessMm >= 0 and refractiveIndex > 0.")
        if thickness > 0:
            layers.append({"thicknessMm": thickness, "refractiveIndex": refractive_index})
    return tuple(layers)


def _intersect_cylinder(origins, directions, center_radius_mm, shell_radius_mm):
    """Intersect world rays with a vertical cylinder centered at z=-R."""
    relative = origins.copy()
    relative[:, 2] += center_radius_mm
    a = directions[:, 0]**2 + directions[:, 2]**2
    b = 2*(relative[:, 0]*directions[:, 0] + relative[:, 2]*directions[:, 2])
    c = relative[:, 0]**2 + relative[:, 2]**2-shell_radius_mm**2
    discriminant = b*b-4*a*c
    root = np.sqrt(np.maximum(discriminant, 0))
    first = np.divide(-b-root, 2*a, out=np.full_like(a, -1), where=a > 1e-15)
    second = np.divide(-b+root, 2*a, out=np.full_like(a, -1), where=a > 1e-15)
    distance = np.where((first > 1e-8) & ((second <= 1e-8) | (first < second)), first, second)
    valid = (discriminant >= 0) & (distance > 1e-8)
    return origins+directions*distance[:, None], valid


def _refract_rays(directions, normals, n_from, n_to):
    """Apply vector Snell refraction with normals pointing along ray travel."""
    cosine = np.einsum("ij,ij->i", directions, normals)
    tangent = directions-cosine[:, None]*normals
    ratio = float(n_from)/float(n_to)
    sin_squared = ratio*ratio*np.einsum("ij,ij->i", tangent, tangent)
    valid = (cosine > 1e-10) & (sin_squared <= 1.0+1e-10)
    normal_component = np.sqrt(np.maximum(0.0, 1.0-sin_squared))
    refracted = ratio*tangent+normal_component[:, None]*normals
    norm = np.linalg.norm(refracted, axis=1)
    valid &= norm > 1e-12
    refracted = np.divide(refracted, norm[:, None], out=np.zeros_like(refracted),
                          where=norm[:, None] > 1e-12)
    return refracted, valid


def _trace_rays_to_pixel_surface(origin, directions, radius_mm, optical_layers):
    """Trace air rays through concentric/parallel transparent layers to pixels."""
    count = len(directions)
    origins = np.broadcast_to(np.asarray(origin, dtype=np.float64), (count, 3)).copy()
    directions = np.asarray(directions, dtype=np.float64).copy()
    directions /= np.maximum(np.linalg.norm(directions, axis=1, keepdims=True), 1e-12)
    valid = np.ones(count, dtype=bool)
    current_index = 1.0
    for layer_index in range(len(optical_layers)-1, -1, -1):
        layer = optical_layers[layer_index]
        depth_from_pixels = sum(
            item["thicknessMm"] for item in optical_layers[:layer_index+1])
        if radius_mm == 0:
            plane_z = -depth_from_pixels
            distance = np.divide(plane_z-origins[:, 2], directions[:, 2],
                                 out=np.full(count, -1.0),
                                 where=np.abs(directions[:, 2]) > 1e-12)
            hit_valid = distance > 1e-8
            hit = origins+directions*distance[:, None]
            normals = np.zeros_like(directions)
            normals[:, 2] = 1.0
        else:
            shell_radius = radius_mm-depth_from_pixels
            hit, hit_valid = _intersect_cylinder(origins, directions, radius_mm, shell_radius)
            radial = hit.copy()
            radial[:, 1] = 0.0
            radial[:, 2] += radius_mm
            normals = radial/max(shell_radius, 1e-12)
        hit_valid &= valid
        safe_hit = np.where(hit_valid[:, None], hit, origins)
        refracted, refract_valid = _refract_rays(
            directions, normals, current_index, layer["refractiveIndex"])
        step_valid = hit_valid & refract_valid
        origins = np.where(step_valid[:, None], safe_hit, origins)
        directions = np.where(step_valid[:, None], refracted, directions)
        valid &= step_valid
        current_index = layer["refractiveIndex"]

    if radius_mm == 0:
        distance = np.divide(-origins[:, 2], directions[:, 2],
                             out=np.full(count, -1.0),
                             where=np.abs(directions[:, 2]) > 1e-12)
        hit_valid = distance > 1e-8
        hit = origins+directions*distance[:, None]
    else:
        hit, hit_valid = _intersect_cylinder(origins, directions, radius_mm, radius_mm)
    valid &= hit_valid
    return hit, valid


def camera_to_display_map(camera_matrix, distortion, rotation_vector, translation_vector,
                          camera_size, display_size, display_mm, radius_mm, row_chunk=256,
                          optical_layers=None):
    """Build inverse camera-to-screen maps by tracing rays to the display.

    Camera pixels are first undistorted to normalized rays. Rays are transformed
    into display coordinates and optionally refracted through contiguous optical
    layers before intersecting the pixel plane. Curved layers are concentric
    cylinders; flat layers are parallel planes. Layer order is pixel plane to
    air. The final hit is converted to source-image pixel coordinates.
    """
    matrix, coeffs, (width, height) = _validate_camera(camera_matrix, distortion, camera_size)
    display_width, display_height = map(int, display_size)
    mm_width, mm_height = map(float, display_mm)
    radius = float(radius_mm)
    layers = _validate_optical_layers(optical_layers)
    if display_width <= 0 or display_height <= 0 or mm_width <= 0 or mm_height <= 0:
        raise ValueError("Display pixel and physical dimensions must be positive.")
    if not math.isfinite(radius) or radius < 0 or row_chunk <= 0:
        raise ValueError("radius_mm must be nonnegative and row_chunk must be positive.")
    if radius > 0 and mm_width >= math.pi*radius:
        raise ValueError("A curved display width must be less than pi times its radius.")
    if radius > 0 and sum(layer["thicknessMm"] for layer in layers) >= radius:
        raise ValueError("The total optical-layer thickness must be less than display radius.")
    rmat = cv2.Rodrigues(np.asarray(rotation_vector, dtype=np.float64).reshape(3, 1))[0]
    tvec = np.asarray(translation_vector, dtype=np.float64).reshape(3)
    origin = -rmat.T @ tvec
    map_x = np.full((height, width), -1, np.float32)
    map_y = np.full((height, width), -1, np.float32)
    valid_map = np.zeros((height, width), bool)
    columns = np.arange(width, dtype=np.float32)

    for y0 in range(0, height, row_chunk):
        y1 = min(height, y0+row_chunk)
        rows = np.arange(y0, y1, dtype=np.float32)
        xx, yy = np.meshgrid(columns, rows)
        distorted_pixels = np.column_stack((xx.ravel(), yy.ravel())).reshape(-1, 1, 2)
        normalized = cv2.undistortPoints(distorted_pixels, matrix, coeffs).reshape(-1, 2)
        rays_camera = np.column_stack((normalized, np.ones(len(normalized))))
        directions = rays_camera @ rmat
        hit, valid = _trace_rays_to_pixel_surface(origin, directions, radius, layers)
        if radius == 0:
            screen_x, screen_y = hit[:, 0], hit[:, 1]
        else:
            screen_x = radius*np.arctan2(hit[:, 0], hit[:, 2]+radius)
            screen_y = hit[:, 1]

        source_x = (screen_x/mm_width+.5)*display_width-.5
        source_y = (screen_y/mm_height+.5)*display_height-.5
        valid &= ((source_x >= 0) & (source_x <= display_width-1) &
                  (source_y >= 0) & (source_y <= display_height-1))
        shape = (y1-y0, width)
        map_x[y0:y1] = source_x.reshape(shape).astype(np.float32)
        map_y[y0:y1] = source_y.reshape(shape).astype(np.float32)
        valid_map[y0:y1] = valid.reshape(shape)
    return map_x, map_y, valid_map


def camera_pixels_to_display_map(camera_matrix, distortion, rotation_vector,
                                 translation_vector, camera_size, camera_pixels,
                                 display_size, display_mm, radius_mm,
                                 optical_layers=None):
    """Map selected camera pixel centers to display coordinates without a dense map."""
    matrix, coeffs, _ = _validate_camera(camera_matrix, distortion, camera_size)
    display_width, display_height = map(int, display_size)
    mm_width, mm_height = map(float, display_mm)
    radius = float(radius_mm)
    layers = _validate_optical_layers(optical_layers)
    pixels = np.asarray(camera_pixels, dtype=np.float32)
    if pixels.ndim < 2 or pixels.shape[-1] != 2 or not np.isfinite(pixels).all():
        raise ValueError("camera_pixels must be a finite array whose last dimension is 2.")
    if display_width <= 0 or display_height <= 0 or mm_width <= 0 or mm_height <= 0:
        raise ValueError("Display pixel and physical dimensions must be positive.")
    if not math.isfinite(radius) or radius < 0:
        raise ValueError("radius_mm must be finite and nonnegative.")
    input_shape = pixels.shape[:-1]
    distorted_pixels = pixels.reshape(-1, 1, 2).astype(np.float32)
    normalized = cv2.undistortPoints(distorted_pixels, matrix, coeffs).reshape(-1, 2)
    rays_camera = np.column_stack((normalized, np.ones(len(normalized))))
    rotation = cv2.Rodrigues(np.asarray(rotation_vector, dtype=np.float64).reshape(3, 1))[0]
    translation = np.asarray(translation_vector, dtype=np.float64).reshape(3)
    origin = -rotation.T @ translation
    directions = rays_camera @ rotation
    hit, valid = _trace_rays_to_pixel_surface(origin, directions, radius, layers)
    if radius == 0:
        screen_x, screen_y = hit[:, 0], hit[:, 1]
    else:
        screen_x = radius*np.arctan2(hit[:, 0], hit[:, 2]+radius)
        screen_y = hit[:, 1]
    source_x = (screen_x/mm_width+.5)*display_width-.5
    source_y = (screen_y/mm_height+.5)*display_height-.5
    valid &= ((source_x >= 0) & (source_x <= display_width-1) &
              (source_y >= 0) & (source_y <= display_height-1))
    shape = input_shape
    return (source_x.reshape(shape).astype(np.float32),
            source_y.reshape(shape).astype(np.float32),
            valid.reshape(shape))


def render_curved_monitor_image(source_image, camera_matrix, distortion,
                                rotation_vector, translation_vector,
                                camera_size, display_mm, radius_mm, *,
                                sigma_px=0.0, noise_sigma=0.0, gain=1.0, offset=0.0,
                                background=0, seed=0, optical_layers=None):
    """Render a supplied uint8 monitor image through a virtual curved display."""
    source = np.asarray(source_image)
    if source.dtype != np.uint8 or source.ndim not in (2, 3) or (source.ndim == 3 and source.shape[2] not in (3, 4)):
        raise ValueError("source_image must be an 8-bit grayscale, BGR, or BGRA image.")
    if not np.isfinite([sigma_px, noise_sigma, gain, offset]).all() or sigma_px < 0 or noise_sigma < 0:
        raise ValueError("sigma_px, noise_sigma, gain, and offset must be finite; blur and noise cannot be negative.")
    height, width = source.shape[:2]
    image_size = tuple(map(int, camera_size))
    map_x, map_y, valid = camera_to_display_map(
        camera_matrix, distortion, rotation_vector, translation_vector,
        image_size, (width, height), display_mm, radius_mm,
        optical_layers=optical_layers)
    rendered = cv2.remap(source, map_x, map_y, cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=background)
    if sigma_px > 0:
        rendered = cv2.GaussianBlur(rendered, (0, 0), sigmaX=float(sigma_px), sigmaY=float(sigma_px))
    if gain != 1.0 or offset != 0.0:
        rendered = np.clip(rendered.astype(np.float32)*gain+offset, 0, 255).astype(np.uint8)
    if noise_sigma > 0:
        rng = np.random.default_rng(seed)
        noise = rng.normal(0.0, noise_sigma, rendered.shape)
        rendered = np.clip(rendered.astype(np.float32)+noise, 0, 255).astype(np.uint8)
    return rendered, valid


def _safe_name(value):
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value)).strip(".-")
    return name or "view"


def render_config(source_path, config_path, output_dir):
    """Render one capture per configured pose and write a reproducibility manifest."""
    source_path = Path(source_path).resolve()
    config_path = Path(config_path).resolve()
    output_dir = Path(output_dir).resolve()
    source = cv2.imread(str(source_path), cv2.IMREAD_UNCHANGED)
    if source is None:
        raise ValueError(f"Could not decode supplied monitor image: {source_path}")
    config = json.loads(config_path.read_text())
    if config.get("schema") not in (None, "curved-monitor-render/v1"):
        raise ValueError("Unsupported renderer config schema; expected curved-monitor-render/v1.")
    camera = config.get("camera") or {}
    display = config.get("display") or {}
    camera_size = camera.get("imageSize")
    camera_matrix, distortion, _ = _validate_camera(
        camera.get("cameraMatrix"), camera.get("distortionOpenCV", [0, 0, 0, 0, 0]), camera_size)
    display_mm = display.get("physicalSizeMm")
    radius = display.get("radiusMm", 0)
    optical_layers = _validate_optical_layers(display.get("opticalLayers", []))
    display_size = display.get("pixels", [source.shape[1], source.shape[0]])
    if list(map(int, display_size)) != [source.shape[1], source.shape[0]]:
        raise ValueError("display.pixels must match the supplied image dimensions exactly.")
    views = config.get("views")
    if not isinstance(views, list) or not views:
        raise ValueError("Renderer config must provide a non-empty views array.")
    if not isinstance(display_mm, list) or len(display_mm) != 2:
        raise ValueError("display.physicalSizeMm must contain width and height in millimeters.")

    output_dir.mkdir(parents=True, exist_ok=True)
    source_digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
    records = []
    for index, view in enumerate(views):
        if "cameraPositionMm" in view:
            rvec, tvec = look_at(np.asarray(view["cameraPositionMm"], dtype=np.float64),
                                 np.asarray(view.get("aimPointMm", [0, 0, 0]), dtype=np.float64))
        else:
            rvec = np.asarray(view.get("rotationVector"), dtype=np.float64).reshape(3, 1)
            tvec = np.asarray(view.get("translationVector"), dtype=np.float64).reshape(3, 1)
        label = _safe_name(view.get("name", f"view-{index+1:02d}"))
        output_path = output_dir/f"capture-{index+1:02d}-{label}.png"
        image, valid = render_curved_monitor_image(
            source, camera_matrix, distortion, rvec, tvec, camera_size,
            display_mm, radius, sigma_px=float(view.get("sigmaPx", 0)),
            noise_sigma=float(view.get("noiseSigma", 0)),
            gain=float(view.get("gain", 1)), offset=float(view.get("offset", 0)),
            background=view.get("background", config.get("background", 0)),
            seed=int(view.get("seed", index)), optical_layers=optical_layers)
        if not cv2.imwrite(str(output_path), image):
            raise OSError(f"Could not write rendered capture: {output_path}")
        records.append({"name": label, "path": output_path.name,
                        "rotationVector": np.asarray(rvec).reshape(3).tolist(),
                        "translationVector": np.asarray(tvec).reshape(3).tolist(),
                        "cameraPositionMm": view.get("cameraPositionMm"),
                        "aimPointMm": view.get("aimPointMm", [0, 0, 0]),
                        "sigmaPx": float(view.get("sigmaPx", 0)),
                        "noiseSigma": float(view.get("noiseSigma", 0)),
                        "gain": float(view.get("gain", 1)),
                        "offset": float(view.get("offset", 0)),
                        "validScreenPixels": int(valid.sum()),
                        "imageSize": list(camera_size)})
    manifest = {"schema": "curved-monitor-render-output/v1",
                "configPath": str(config_path), "sourceImagePath": str(source_path),
                "sourceImageSha256": source_digest,
                "sourceImageSize": [int(source.shape[1]), int(source.shape[0])],
                "display": {"physicalSizeMm": list(map(float, display_mm)),
                            "radiusMm": float(radius), "pixels": list(map(int, display_size)),
                            "opticalLayers": list(optical_layers)},
                "camera": {"imageSize": list(map(int, camera_size)),
                           "cameraMatrix": camera_matrix.tolist(),
                           "distortionOpenCV": distortion.tolist()},
                "renderer": {"model": "inverse-distorted-pixel-ray with Snell refraction through optional concentric-cylinder or parallel-plane layers",
                             "interpolation": "OpenCV INTER_LINEAR", "colorSpace": "input code values passed through unchanged before optional gain/offset, blur, and noise",
                             "limitations": ["Optical layer thickness/index are hypothetical inputs unless measured independently.",
                                             "Layers are smooth homogeneous media and do not simulate anti-glare microtexture or scattering.",
                                             "Does not simulate monitor EOTF, display nonuniformity, camera demosaic/ISP, rolling shutter, codec, or correlated noise."]},
                "captures": records}
    (output_dir/"render-manifest.json").write_text(json.dumps(manifest, indent=2)+"\n")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    render_parser = subparsers.add_parser("render", help="Render a supplied image from configured virtual camera poses.")
    render_parser.add_argument("image", type=Path, help="Source image shown on the virtual monitor.")
    render_parser.add_argument("--config", required=True, type=Path, help="Camera, monitor, and camera-pose JSON.")
    render_parser.add_argument("--output-dir", required=True, type=Path)
    fixture_parser = subparsers.add_parser("fit-fixture", help="Run the production fitter on a deterministic synthetic dataset.")
    fixture_parser.add_argument("--noise-px", type=float, default=0.0, help="Per-coordinate Gaussian corner noise in pixels.")
    fixture_parser.add_argument("--seed", type=int, default=20261203)
    fixture_parser.add_argument("--output", type=Path, help="Optional JSON report path.")
    args = parser.parse_args(argv)
    if args.command == "render":
        manifest = render_config(args.image, args.config, args.output_dir)
        print(json.dumps({"outputDir": str(args.output_dir.resolve()),
                          "captures": len(manifest["captures"]),
                          "sourceImageSha256": manifest["sourceImageSha256"]}, indent=2))
        return 0
    views, truth = make_optimizer_fixture(measurement_sigma_px=args.noise_px, seed=args.seed)
    report = evaluate_optimizer_fixture(views, truth)
    payload = {"schema": "curved-monitor-optimizer-fixture/v1", "truth": truth,
               "result": report}
    rendered = json.dumps(payload, indent=2)+"\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    print(json.dumps({"noiseSigmaPx": args.noise_px,
                      "fitRmsPx": report["fitRmsPx"],
                      "worstHeldOutRmsPx": report["worstHeldOutRmsPx"],
                      "worstGroundTruthHeldOutRmsPx": report["worstGroundTruthHeldOutRmsPx"],
                      "meetsRmsTarget": report["meetsRmsTarget"],
                      "fullQualityMeetsTarget": report["productionQuality"].get("meetsTarget", False)}, indent=2))
    return 0 if report["meetsRmsTarget"] else 2


if __name__ == "__main__":
    sys.exit(main())
