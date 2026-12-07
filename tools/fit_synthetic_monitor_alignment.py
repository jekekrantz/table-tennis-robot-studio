#!/usr/bin/env python3
"""Reference direct fit of shared intrinsics to synthetic monitor textures."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
from scipy.optimize import least_squares, minimize
from scipy.sparse import lil_matrix

try:
    from .synthetic_monitor_geometry import (camera_pixels_to_display_map,
                                             camera_to_display_map, look_at)
    from .monitor_camera_calibration import surface_points
    from .monitor_photometric_models import (render_monitor_target,
                                             evaluate_noise_model_arrays,
                                             quantized_ggd_nll)
    from .monitor_view_response import (response_affine, local_surface_view_angles,
                                       apply_local_angle_response)
    from .monitor_edge_response import (apply_edge_response as apply_edge_response_model,
                                        distance_inside_mask, projected_screen_mask)
    from .monitor_image_pyramid import build_pyramid_dataset, scaled_camera_parameters
except ImportError:
    from synthetic_monitor_geometry import (camera_pixels_to_display_map,
                                            camera_to_display_map, look_at)
    from monitor_camera_calibration import surface_points
    from monitor_photometric_models import (render_monitor_target, evaluate_noise_model_arrays,
                                             quantized_ggd_nll)
    from monitor_view_response import (response_affine, local_surface_view_angles,
                                       apply_local_angle_response)
    from monitor_edge_response import (apply_edge_response as apply_edge_response_model,
                                       distance_inside_mask, projected_screen_mask)
    from monitor_image_pyramid import build_pyramid_dataset, scaled_camera_parameters


def camera_matrix(parameters):
    fx, fy, cx, cy = parameters
    return np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=np.float64)


def _supersampled_camera_matrix(matrix, factor):
    """Scale intrinsics so high-resolution pixel centers average to base pixels."""
    scaled = matrix.copy()
    scaled[0, 0] *= factor
    scaled[1, 1] *= factor
    scaled[0, 2] = factor * (matrix[0, 2] + 0.5) - 0.5
    scaled[1, 2] = factor * (matrix[1, 2] + 0.5) - 0.5
    return scaled


def _capture_sampling_factor(manifest):
    return 2 if manifest.get("imageFormation", {}).get("captureRenderer") == "supersampled-2x" else 1


def _downsample_capture_prediction(image, camera_size, factor):
    if factor == 1:
        return image
    return cv2.resize(image, tuple(map(int, camera_size)), interpolation=cv2.INTER_AREA)


def _render_monitor_target_capture(source, map_x, map_y, camera_size, render_size,
                                   sampling_factor, camera_parameters, distortion,
                                   pose_values, display_size, display_mm, radius_mm,
                                   *, sigma_px, photometric_model=None,
                                   local_angle_model=None, angle_x=None, angle_y=None,
                                   optical_layers=None):
    """Render a capture and apply output-code fields at native pixel centers."""
    residual_model = (local_angle_model or {}).get("outputCodeSpatialResidual")
    render_angle_model = local_angle_model
    if residual_model is not None:
        render_angle_model = dict(local_angle_model)
        render_angle_model.pop("outputCodeSpatialResidual", None)
    image = render_monitor_target(
        source, map_x, map_y, render_size,
        sigma_px=sigma_px * sampling_factor,
        photometric_model=photometric_model,
        local_angle_model=render_angle_model,
        angle_x=angle_x, angle_y=angle_y)
    image = _downsample_capture_prediction(image, camera_size, sampling_factor)
    if residual_model is None:
        return image
    if sampling_factor == 1:
        base_map_x, base_map_y = map_x, map_y
        base_angle_x, base_angle_y = angle_x, angle_y
    else:
        base_map_x, base_map_y, _ = camera_to_display_map(
            camera_matrix(camera_parameters), distortion, pose_values[:3],
            pose_values[3:], camera_size, display_size, display_mm, radius_mm,
            optical_layers=optical_layers)
        base_angle_x, base_angle_y, _ = local_surface_view_angles(
            base_map_x, base_map_y, pose_values[:3], pose_values[3:],
            display_size, display_mm, radius_mm)
    try:
        from .monitor_view_response import apply_output_code_spatial_residual
    except ImportError:  # pragma: no cover
        from monitor_view_response import apply_output_code_spatial_residual
    return apply_output_code_spatial_residual(
        image, base_map_x, base_map_y, base_angle_x, base_angle_y,
        source.shape[1::-1], residual_model)


def _reflect101(indices, length):
    if length <= 1:
        return np.zeros_like(indices)
    period = 2 * length - 2
    folded = np.mod(indices, period)
    return np.where(folded < length, folded, period - folded)


def sparse_render_plan(camera_size, stride, sampling_factor, sigma_px, *, base_points=None):
    """Plan exact blurred supersample averaging only at scored camera pixels."""
    width, height = map(int, camera_size)
    stride, factor = int(stride), int(sampling_factor)
    sigma = float(sigma_px) * factor
    if stride < 1 or factor < 1 or not np.isfinite(sigma) or sigma < 0:
        raise ValueError("Sparse render stride/factor must be positive and blur finite nonnegative.")
    if base_points is None:
        xs = np.arange(0, width, stride, dtype=np.int32)
        ys = np.arange(0, height, stride, dtype=np.int32)
        grid_x, grid_y = np.meshgrid(xs, ys)
        base_x, base_y = grid_x.reshape(-1), grid_y.reshape(-1)
        output_shape = grid_x.shape
    else:
        points = np.asarray(base_points, dtype=np.int32)
        if points.ndim != 2 or points.shape[1] != 2:
            raise ValueError("Explicit sparse render base points must be Nx2 camera pixels.")
        base_x, base_y = points[:, 0], points[:, 1]
        output_shape = (1, len(points))
    if sigma <= 0:
        kernel = np.ones(1, dtype=np.float64)
    else:
        kernel_size = max(1, int(np.rint(8.0 * sigma + 1.0)) | 1)
        kernel = cv2.getGaussianKernel(kernel_size, sigma, cv2.CV_64F).reshape(-1)
    radius = len(kernel) // 2
    coordinates, weights = [], []
    for sub_y in range(factor):
        for sub_x in range(factor):
            center_x = factor * base_x + sub_x
            center_y = factor * base_y + sub_y
            for offset_y in range(-radius, radius + 1):
                for offset_x in range(-radius, radius + 1):
                    x = _reflect101(center_x + offset_x, factor * width)
                    y = _reflect101(center_y + offset_y, factor * height)
                    coordinates.append(np.column_stack((x, y)))
                    weights.append(kernel[offset_y + radius] * kernel[offset_x + radius] /
                                   (factor * factor))
    camera_pixels = np.stack(coordinates)
    pixel_dtype = (np.int16 if max(factor * width, factor * height) <= np.iinfo(np.int16).max
                   else np.int32)
    return {"cameraPixels": camera_pixels.astype(pixel_dtype),
            "weights": np.asarray(weights, dtype=np.float64),
            "basePixels": np.column_stack((base_x, base_y)).astype(np.int32),
            "outputShape": output_shape,
            "samplingFactor": factor, "sigmaPx": float(sigma_px)}


def _prepare_sparse_render_source(source, camera_size, render_size, photometric_model):
    source = np.asarray(source)
    if photometric_model is None:
        return source.astype(np.float32), None, 0.0
    levels = np.asarray(photometric_model["levels"], dtype=np.float64)
    response_map = photometric_model["response"]
    response = np.asarray([response_map.get(str(int(level)), response_map.get(int(level)))
                           for level in levels], dtype=np.float64)
    source_response = np.interp(source.astype(np.float64), np.r_[0.0, levels],
                                np.r_[0.0, response]).astype(np.float32)
    screen_map = cv2.resize(np.asarray(photometric_model["screenMap"], dtype=np.float32),
                            (source.shape[1], source.shape[0]), interpolation=cv2.INTER_LINEAR)
    camera_gain = cv2.resize(np.asarray(photometric_model["cameraMap"], dtype=np.float32),
                             tuple(map(int, render_size)), interpolation=cv2.INTER_LINEAR)
    return (source_response * screen_map, camera_gain,
            float(photometric_model.get("blackCode", 0.0)))


def _sparse_camera_map(plan, camera_parameters, distortion, pose_values,
                       render_size, display_size, display_mm, radius_mm,
                       optical_layers=None):
    render_k = _supersampled_camera_matrix(camera_matrix(camera_parameters),
                                          plan["samplingFactor"])
    return camera_pixels_to_display_map(
        render_k, distortion, pose_values[:3], pose_values[3:], render_size,
        plan["cameraPixels"], display_size, display_mm, radius_mm,
        optical_layers=optical_layers)


def _sparse_spatial_center_context(plan, camera_parameters, distortion, pose_values,
                                   camera_size, render_size, display_size, display_mm,
                                   radius_mm, optical_layers=None):
    """Map each scored base pixel center for a post-blur output correction."""
    factor = int(plan["samplingFactor"])
    base_pixels = np.asarray(plan["basePixels"], dtype=np.float32)
    render_centers = (base_pixels + 0.5) * factor - 0.5
    render_k = _supersampled_camera_matrix(camera_matrix(camera_parameters), factor)
    map_x, map_y, valid = camera_pixels_to_display_map(
        render_k, distortion, pose_values[:3], pose_values[3:], render_size,
        render_centers, display_size, display_mm, radius_mm,
        optical_layers=optical_layers)
    angle_x, angle_y, angle_valid = local_surface_view_angles(
        map_x, map_y, pose_values[:3], pose_values[3:], display_size,
        display_mm, radius_mm)
    return map_x, map_y, angle_x, angle_y, valid & angle_valid


def _render_monitor_target_sparse_mapped(render_source, camera_gain, black_code,
                                         plan, map_x, map_y, *, local_angle_model=None,
                                         local_angles=None, spatial_context=None,
                                         camera_size=None, display_size=None):
    values = cv2.remap(render_source, map_x, map_y, cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    if local_angle_model is not None:
        if local_angles is None:
            raise ValueError("Sparse local-angle response needs local angle maps.")
        angle_x, angle_y, valid = local_angles
        corrected = apply_local_angle_response(values, angle_x, angle_y,
                                               local_angle_model)
        values = np.where(valid, corrected, values)
    if camera_gain is not None:
        pixels = plan["cameraPixels"]
        values *= camera_gain[pixels[..., 1], pixels[..., 0]]
    if black_code:
        values += black_code
    blurred_samples = np.tensordot(plan["weights"], values, axes=(0, 0))
    rendered = blurred_samples.reshape(plan["outputShape"])
    residual_model = (local_angle_model or {}).get("outputCodeSpatialResidual")
    if residual_model is not None:
        if spatial_context is None or camera_size is None or display_size is None:
            raise ValueError("Sparse output-code residual needs base-pixel maps and image dimensions.")
        if residual_model.get("schema") != "monitor-output-code-spatial-residual/v1":
            raise ValueError("Unsupported output-code spatial residual model.")
        coefficients = np.asarray(residual_model.get("coefficients"), dtype=np.float32)
        if coefficients.shape != (16,) or not np.isfinite(coefficients).all():
            raise ValueError("Output-code spatial residual needs 16 finite coefficients.")
        base_pixels = np.asarray(plan["basePixels"], dtype=np.float32)
        center_map_x, center_map_y, center_angle_x, center_angle_y, center_valid = spatial_context
        width, height = map(int, camera_size)
        display_width, display_height = map(int, display_size)
        x = base_pixels[:, 0] / max(width - 1, 1)
        y = base_pixels[:, 1] / max(height - 1, 1)
        u = np.asarray(center_map_x, dtype=np.float32) / max(display_width - 1, 1)
        v = np.asarray(center_map_y, dtype=np.float32) / max(display_height - 1, 1)
        ax = np.asarray(center_angle_x, dtype=np.float32)
        ay = np.asarray(center_angle_y, dtype=np.float32)
        (bias, cx, cy, cxx, cxy, cyy, su, sv, suu, suv, svv,
         ca_x, ca_y, ca_xy, ca_xx, ca_yy) = coefficients
        correction = (bias + x * (cx + cxx*x + cxy*y) + y * (cy + cyy*y)
                      + u * (su + suu*u + suv*v) + v * (sv + svv*v)
                      + ax * (ca_x + ca_xx*ax + ca_xy*ay)
                      + ay * (ca_y + ca_yy*ay))
        valid = ((center_map_x >= 0) & (center_map_x < display_width)
                 & (center_map_y >= 0) & (center_map_y < display_height))
        rendered = (rendered.reshape(-1) + np.where(valid, correction, 0.0)).reshape(
            plan["outputShape"])
    return rendered


def _local_angle_model_for_row(model, row):
    """Select an optional channel-specific response for a scalar capture row."""
    if model is None:
        return None
    channels = model.get("channels")
    if not channels:
        return model
    name = row.get("colorChannelName")
    if name not in channels:
        raise ValueError(f"No local-angle response for color channel {name!r}.")
    return channels[name]


def _render_monitor_target_sparse(render_source, camera_gain, black_code,
                                  plan, camera_parameters, distortion,
                                  pose_values, camera_size, render_size,
                                  display_size, display_mm, radius_mm,
                                  optical_layers=None):
    map_x, map_y, _ = _sparse_camera_map(
        plan, camera_parameters, distortion, pose_values, render_size,
        display_size, display_mm, radius_mm, optical_layers)
    return _render_monitor_target_sparse_mapped(
        render_source, camera_gain, black_code, plan, map_x, map_y)


def _fit_with_cpp_backend(*, training, sparse_plan, marker_parameters, initial_vector,
                          initial_poses, training_pose_ids, fit_poses, camera_size,
                          render_size, display_size, display, distortion, sampling_factor,
                          intrinsics_prior_sigma, intrinsics_prior_weight_code,
                          pose_prior_sigma, pose_prior_weight_code,
                          marker_pose_prior_centers, view_response_model,
                          local_angle_response_model, optical_layers,
                          boundary_outline, boundary_observations,
                          boundary_observation_summaries,
                          screen_boundary_weight_code_per_px,
                          local_boundary_weight_code_per_px, edge_response_model,
                          loss_model, max_iterations, num_threads=0,
                          elapsed_offset_seconds=0.0, noise_sparse_plan=None,
                          noise_models=None, radius_prior=None):
    """Run the hot image residual and nonlinear solve in native C++/Ceres."""
    if loss_model not in ("least-squares", "ggd"):
        raise ValueError("The native C++ backend supports least-squares and GGD loss.")
    if loss_model == "ggd" and (noise_sparse_plan is None or noise_models is None):
        raise ValueError("Native GGD fitting requires a noise sampling plan and fitted noise models.")
    if edge_response_model is not None:
        raise ValueError("The native C++ backend does not yet include edge-response models.")
    if optical_layers:
        raise ValueError("The native C++ backend does not yet trace optical display layers.")
    if fit_poses and view_response_model is not None:
        raise ValueError("The native C++ backend currently freezes view-response affine "
                         "terms and cannot combine them with per-pose fitting.")
    try:
        from .monitor_direct_cpp.backend import load_native_backend
    except ImportError:
        from monitor_direct_cpp.backend import load_native_backend
    native = load_native_backend()

    packed_captures = []
    image_count = 0
    for record in training:
        if loss_model == "ggd":
            noise_mask = np.asarray(record["noiseMask"], dtype=bool)
            if noise_mask.shape != tuple(noise_sparse_plan["outputShape"]):
                raise ValueError("GGD mask and native noise sampling plan have different shapes.")
            base_pixels = np.asarray(noise_sparse_plan["basePixels"], dtype=np.int32)
            width, height = map(int, camera_size)
            sample_mask = noise_mask.reshape(-1)
            profile = record["row"].get("processingProfileId")
            if profile not in noise_models:
                raise ValueError(f"No GGD noise model for processing profile {profile!r}.")
            selected_pixels = base_pixels[sample_mask]
            if selected_pixels.shape[0] == 0:
                continue
            offsets = [(dx, dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
            neighbor_pixels = np.stack([
                np.column_stack((_reflect101(selected_pixels[:, 0] + dx, width),
                                 _reflect101(selected_pixels[:, 1] + dy, height)))
                for dx, dy in offsets], axis=1).reshape(-1, 2)
            neighbor_plan = sparse_render_plan(
                camera_size, 1, sampling_factor, noise_sparse_plan["sigmaPx"],
                base_points=neighbor_pixels)
            camera_pixels = np.asarray(neighbor_plan["cameraPixels"], dtype=np.float32)
            observations = np.asarray(
                record["frames"][:, sample_mask.reshape(noise_mask.shape)], dtype=np.float64)
            noise_model = noise_models[profile]
            conditioning = noise_model.get("conditioning") or {}
            row = {"pose": int(record["row"]["pose"]),
                   "source": np.asarray(record["sparseRenderSource"], dtype=np.float32),
                   "cameraPixels": camera_pixels,
                   "blurWeights": np.asarray(neighbor_plan["weights"], dtype=np.float64),
                   "observationFrames": observations,
                   "noiseTable": np.asarray(noise_model["parameters"]["values"],
                                             dtype=np.float64),
                   "gradientEdges": np.asarray(conditioning.get(
                       "gradientBinEdgesNormalized", [-0.02, 0.02]), dtype=np.float64),
                   "priorPixels": int(record["mask"].sum())}
            spatial_base_pixels = np.asarray(neighbor_plan["basePixels"], dtype=np.float32)
            image_count += int(record["mask"].sum())
        else:
            sample_mask = np.asarray(record["mask"], dtype=bool).reshape(-1)
            sampled_measurement = np.asarray(
                record["measurement"][record["sample"]], dtype=np.float64).reshape(-1)
            if sample_mask.size != sampled_measurement.size:
                raise ValueError("Training mask and sampled measurement have different shapes.")
            camera_pixels = np.asarray(sparse_plan["cameraPixels"][:, sample_mask, :],
                                       dtype=np.float32)
            if camera_pixels.shape[1] == 0:
                continue
            row = {"pose": int(record["row"]["pose"]),
                   "source": np.asarray(record["sparseRenderSource"], dtype=np.float32),
                   "cameraPixels": camera_pixels,
                   "blurWeights": np.asarray(sparse_plan["weights"], dtype=np.float64),
                   "measurement": sampled_measurement[sample_mask],
                   "priorPixels": int(sample_mask.sum())}
            spatial_base_pixels = np.asarray(sparse_plan["basePixels"], dtype=np.float32)[sample_mask]
            image_count += int(sample_mask.sum())
        if record["sparseCameraGain"] is not None:
            row["cameraGain"] = np.asarray(record["sparseCameraGain"], dtype=np.float32)
        else:
            row["cameraGain"] = None
        row["blackCode"] = float(record["sparseBlackCode"])
        row_angle_model = _local_angle_model_for_row(
            local_angle_response_model, record["row"])
        if row_angle_model is not None:
            if ("blackShiftCoefficients" in row_angle_model or
                    "contrastGainDeltaCoefficients" in row_angle_model):
                black = np.asarray(row_angle_model.get("blackShiftCoefficients"),
                                   dtype=np.float64).reshape(-1)
                gain = np.asarray(row_angle_model.get("contrastGainDeltaCoefficients"),
                                  dtype=np.float64).reshape(-1)
                if black.shape != (5,) or gain.shape != (5,):
                    raise ValueError("Native local-angle response needs two five-term coefficient vectors.")
                row["localAngleBlackShiftCoefficients"] = black.tolist()
                row["localAngleGainDeltaCoefficients"] = gain.tolist()
            spatial_model = row_angle_model.get("outputCodeSpatialResidual")
            if spatial_model is not None:
                if spatial_model.get("schema") != "monitor-output-code-spatial-residual/v1":
                    raise ValueError("Unsupported output-code spatial residual model.")
                coefficients = np.asarray(spatial_model.get("coefficients"), dtype=np.float64)
                if coefficients.shape != (16,) or not np.isfinite(coefficients).all():
                    raise ValueError("Native output-code spatial residual needs 16 finite coefficients.")
                row["spatialResidualCoefficients"] = coefficients.tolist()
                row["spatialCameraPixels"] = spatial_base_pixels
        if view_response_model is not None:
            pose_values = np.r_[initial_poses[row["pose"]][0],
                                initial_poses[row["pose"]][1]]
            gain, offset = response_affine(
                view_response_model, pose_values[:3], pose_values[3:])
            row["viewGain"], row["viewOffset"] = float(gain), float(offset)
            row["quantizeView"] = True
        packed_captures.append(row)
    if not packed_captures:
        raise ValueError("No scored training pixels were available for the C++ backend.")

    camera_prior = None
    if intrinsics_prior_weight_code:
        if intrinsics_prior_sigma is None:
            raise ValueError("The native intrinsics prior needs four positive sigmas.")
        camera_prior = {
            "center": np.asarray(marker_parameters, dtype=np.float64).tolist(),
            "sigma": np.asarray(intrinsics_prior_sigma, dtype=np.float64).tolist(),
            "weight": float(intrinsics_prior_weight_code * np.sqrt(image_count / 4.0)),
        }
    pose_prior = None
    if fit_poses and pose_prior_weight_code:
        if pose_prior_sigma is None:
            raise ValueError("The native pose prior needs six positive sigmas.")
        pose_prior = {
            "sigma": np.asarray(pose_prior_sigma, dtype=np.float64).tolist(),
            "weight": float(pose_prior_weight_code),
            "centers": {
                int(pose): np.r_[marker_pose_prior_centers[pose][0],
                                 marker_pose_prior_centers[pose][1]].tolist()
                for pose in training_pose_ids
            },
        }
    pose_ids = training_pose_ids if fit_poses else sorted(initial_poses)
    native_poses = {}
    for pose in pose_ids:
        if fit_poses and pose in training_pose_ids:
            start = 4 + 6 * training_pose_ids.index(pose)
            values = np.asarray(initial_vector[start:start + 6], dtype=np.float64)
        else:
            values = np.r_[initial_poses[pose][0], initial_poses[pose][1]]
        native_poses[int(pose)] = values.tolist()
    native_boundary_observations = []
    if screen_boundary_weight_code_per_px:
        for pose in training_pose_ids:
            observation = boundary_observations.get(pose)
            if observation is None:
                continue
            pose_records = [record for record in training if record["row"]["pose"] == pose]
            pose_image_count = sum(int(record["mask"].sum()) for record in pose_records)
            confidence = boundary_observation_confidence(
                boundary_observation_summaries.get(pose))
            scale = (screen_boundary_weight_code_per_px * confidence *
                     np.sqrt(pose_image_count / max(1, len(observation["outlineIndices"]))))
            indices = np.asarray(observation["outlineIndices"], dtype=np.int64)
            native_boundary_observations.append({
                "pose": int(pose),
                "surfacePoints": np.asarray(boundary_outline[indices], dtype=np.float64),
                "imagePoints": np.asarray(observation["points"], dtype=np.float64),
                "normals": np.asarray(observation["normals"], dtype=np.float64),
                "weights": np.asarray(observation["weights"], dtype=np.float64) * scale,
            })
    result = native.optimize(
        packed_captures, native_boundary_observations,
        np.asarray(initial_vector[:4], dtype=np.float64).tolist(),
        native_poses, np.asarray(distortion, dtype=np.float64).reshape(-1).tolist(),
        list(map(int, camera_size)), list(map(int, render_size)),
        list(map(int, display_size)), list(map(float, display["physicalSizeMm"])),
        float(display["radiusMm"]), int(sampling_factor), bool(fit_poses),
        int(max_iterations), int(num_threads), camera_prior, pose_prior,
        radius_prior)
    if not result["usable"]:
        raise RuntimeError(f"Ceres could not use the direct-alignment solution: {result['message']}")
    fitted_camera = np.asarray(result["cameraParameters"], dtype=np.float64)
    fitted_pose_map = {int(pose): np.asarray(values, dtype=np.float64)
                       for pose, values in result["poses"].items()}
    fitted_vector = fitted_camera.copy()
    if fit_poses:
        fitted_vector = np.r_[fitted_vector,
                              *[fitted_pose_map[pose] for pose in training_pose_ids]]
    if radius_prior is not None:
        fitted_vector = np.r_[fitted_vector, float(result["radiusMm"])]
    return SimpleNamespace(x=fitted_vector, message=result["message"]), result


def observed_screen_signed_distance(rows, expected_aspect=None, expected_screen_mask=None):
    """Estimate the visible screen using brightness and across-pattern variation."""
    if not rows:
        raise ValueError("At least one capture is needed to estimate the screen boundary.")
    stack = np.stack([np.asarray(row["measurement"], dtype=np.float32) for row in rows])
    average = np.mean(stack, axis=0)
    # Normalize capture-to-capture background drift using the predicted screen
    # footprint. Keep screen values intact so only the background is stabilized.
    if expected_screen_mask is not None:
        expected_screen_mask = np.asarray(expected_screen_mask, dtype=bool)
        background = ~expected_screen_mask
        if background.shape != stack.shape[1:] or background.sum() < max(64, stack.shape[1] * stack.shape[2] // 100):
            expected_screen_mask = None
        elif expected_screen_mask.any():
            contours, _ = cv2.findContours(expected_screen_mask.astype(np.uint8),
                                           cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if contours:
                _, _, width, height = cv2.boundingRect(max(contours, key=cv2.contourArea))
                expected_aspect = width / max(1, height)
    if expected_screen_mask is not None:
        centered_stack = stack.copy()
        for index in range(len(stack)):
            offset = float(np.median(stack[index][background]))
            centered_stack[index][background] -= offset
    else:
        # A global offset is the safest fallback when the predicted footprint
        # leaves too little background visible for a stable estimate.
        centered_stack = stack - np.median(stack, axis=(1, 2), keepdims=True)
    median = np.median(centered_stack, axis=0)
    variation = np.median(np.abs(centered_stack - median[None, ...]), axis=0) * 1.4826

    def candidate(signal, source):
        quantized = np.clip(signal, 0, 255).astype(np.uint8)
        threshold, binary = cv2.threshold(quantized, 0, 255,
                                         cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
        if count <= 1:
            return None
        component = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        silhouette = np.uint8(labels == component)
        fraction = float(silhouette.mean())
        if not 0.01 <= fraction <= 0.98:
            return None
        contours, _ = cv2.findContours(silhouette, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        filled = np.zeros_like(silhouette)
        cv2.drawContours(filled, [max(contours, key=cv2.contourArea)], -1, 1, thickness=cv2.FILLED)
        inside_values = signal[filled > 0]
        outside_values = signal[filled == 0]
        if not inside_values.size or not outside_values.size:
            return None
        outside_mad = float(np.median(np.abs(outside_values - np.median(outside_values))))
        separation = float(np.median(inside_values) - np.median(outside_values))
        quality = separation / (1.4826 * outside_mad + 1.0)
        if not np.isfinite(quality):
            return None
        if expected_aspect is not None and expected_aspect > 0:
            x, y, width, height = cv2.boundingRect(max(contours, key=cv2.contourArea))
            aspect = width / max(1, height)
            shape_similarity = float(np.exp(-abs(np.log(aspect / expected_aspect))))
            selection_score = quality * (0.25 + 0.75 * shape_similarity)
        else:
            aspect, shape_similarity, selection_score = None, None, quality
        screen_iou = None
        if expected_screen_mask is not None:
            expected = expected_screen_mask.astype(bool)
            intersection = int(np.count_nonzero((filled > 0) & expected))
            union = int(np.count_nonzero((filled > 0) | expected))
            screen_iou = float(intersection / max(1, union))
            # Mean intensity can reveal the screen footprint, while per-pattern
            # variation often highlights only the texture inside it. Use the
            # marker-projected footprint to reject those texture components;
            # the selected contour still comes from the captured pixels.
            selection_score *= 0.05 + 0.95 * screen_iou * screen_iou
        return (filled, float(threshold), quality, source, selection_score,
                aspect, shape_similarity, screen_iou)

    candidates = [item for item in (candidate(average, "mean-intensity"),
                                    candidate(variation, "across-pattern-variation"))
                  if item is not None]
    if not candidates:
        return None, {"available": False, "sourceCaptures": len(rows),
                      "reason": "no foreground contrast in mean intensity or pattern variation"}
    filled, threshold, quality, source, selection_score, aspect, shape_similarity, screen_iou = max(
        candidates, key=lambda item: item[4])
    contour_kernel = np.ones((3, 3), np.uint8)
    contour_pixels = int(cv2.countNonZero(cv2.subtract(
        cv2.dilate(filled, contour_kernel), cv2.erode(filled, contour_kernel))))
    expected_contour_pixels = None
    contour_smoothness = 1.0
    if expected_screen_mask is not None:
        expected_u8 = expected_screen_mask.astype(np.uint8)
        expected_contour_pixels = int(cv2.countNonZero(cv2.subtract(
            cv2.dilate(expected_u8, contour_kernel), cv2.erode(expected_u8, contour_kernel))))
        contour_smoothness = float(min(1.0, expected_contour_pixels / max(1, contour_pixels)))
    footprint_support = (1.0 if screen_iou is None else
                         0.25 + 0.75 * screen_iou * screen_iou)
    fit_confidence = float(np.clip((quality - 1.0) / 4.0, 0.0, 1.0) ** 2 *
                           contour_smoothness * footprint_support)
    inside = cv2.distanceTransform(filled, cv2.DIST_L2, 3)
    outside = cv2.distanceTransform(1 - filled, cv2.DIST_L2, 3)
    signed_distance = inside - outside
    return signed_distance.astype(np.float32), {
        "thresholdCode": int(round(threshold)),
        "pixels": int(filled.sum()),
        "contourPixels": contour_pixels,
        "expectedContourPixels": expected_contour_pixels,
        "contourSmoothness": contour_smoothness,
        "sourceCaptures": len(rows),
        "sourceSignal": source,
        "separationScore": quality,
        "selectionScore": selection_score,
        "screenAspectRatio": aspect,
        "expectedAspectRatio": expected_aspect,
        "aspectSimilarity": shape_similarity,
        "expectedFootprintIoU": screen_iou,
        "fitConfidence": fit_confidence,
        "candidateSeparationScores": {item[3]: item[2] for item in candidates},
        "available": True,
    }


def display_outline_points(display):
    width, height = display["pixels"]
    step = 4.0
    xs = np.linspace(0, width - 1, max(2, int(np.ceil((width - 1) / step)) + 1))
    ys = np.linspace(0, height - 1, max(2, int(np.ceil((height - 1) / step)) + 1))
    pixels = np.concatenate((np.column_stack((xs, np.zeros_like(xs))),
                             np.column_stack((xs, np.full_like(xs, height - 1))),
                             np.column_stack((np.zeros_like(ys), ys)),
                             np.column_stack((np.full_like(ys, width - 1), ys))))
    return surface_points(pixels, display["pixels"], display["physicalSizeMm"],
                          display["radiusMm"]).astype(np.float64)


def projected_boundary_visibility(pose_values, parameters, distortion, outline, image_shape):
    projected = cv2.projectPoints(outline, pose_values[:3], pose_values[3:],
                                  camera_matrix(parameters),
                                  np.asarray(distortion, dtype=np.float64))[0].reshape(-1, 2)
    height, width = image_shape
    return ((projected[:, 0] >= 0.0) & (projected[:, 0] <= width - 1.0) &
            (projected[:, 1] >= 0.0) & (projected[:, 1] <= height - 1.0))


def projected_boundary_residual(pose_values, parameters, distortion, outline,
                                observed_distance, weight_code_per_px, visible=None):
    projected = cv2.projectPoints(outline, pose_values[:3], pose_values[3:],
                                  camera_matrix(parameters),
                                  np.asarray(distortion, dtype=np.float64))[0].reshape(-1, 2)
    if visible is None:
        visible = projected_boundary_visibility(pose_values, parameters, distortion,
                                                outline, observed_distance.shape)
    visible = np.asarray(visible, dtype=bool)
    if not visible.any():
        return np.empty(0, dtype=np.float64)
    map_x = projected[visible, 0].astype(np.float32).reshape(-1, 1)
    map_y = projected[visible, 1].astype(np.float32).reshape(-1, 1)
    distance = cv2.remap(observed_distance, map_x, map_y, cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_REPLICATE)
    return distance.reshape(-1).astype(np.float64) * weight_code_per_px


def boundary_observation_confidence(summary):
    """Downweight screen outlines whose foreground/background contrast is weak."""
    if not summary or not summary.get("available"):
        return 0.0
    if "meanConfidence" in summary:
        return float(np.clip(summary["meanConfidence"], 0.0, 1.0))
    if "fitConfidence" in summary:
        return float(summary["fitConfidence"])
    quality = float(summary.get("separationScore", 0.0))
    return float(np.clip((quality - 1.0) / 4.0, 0.0, 1.0) ** 2)


def projected_boundary_distance(pose_values, parameters, distortion, outline,
                                observed_distance, visible=None):
    """Signed outline distance in observed-mask pixels, without loss weighting."""
    return projected_boundary_residual(pose_values, parameters, distortion, outline,
                                        observed_distance, 1.0, visible)


def observed_screen_edge_points(rows, projected_outline, expected_screen_mask,
                                search_radius_px=8.0, profile_step_px=0.5):
    """Measure the display edge locally along its projected contour.

    Whole-image thresholding can mistake dark calibration features for the
    screen silhouette. This instead follows the expected curved outline and
    finds the strongest inward brightness transition in a narrow normal
    profile. The returned samples keep correspondence with ``projected_outline``
    so the optimizer can compare the same physical edge points across trials.
    """
    if not rows:
        return None, {"available": False, "reason": "no captures"}
    projected = np.asarray(projected_outline, dtype=np.float64).reshape(-1, 2)
    expected = np.asarray(expected_screen_mask, dtype=bool)
    if expected.ndim != 2 or not expected.any() or not projected.size:
        return None, {"available": False, "reason": "invalid expected footprint"}
    if not np.isfinite(projected).all() or search_radius_px <= 1 or profile_step_px <= 0:
        raise ValueError("Projected outline and profile settings must be finite and positive.")
    images = np.stack([np.asarray(row["measurement"], dtype=np.float32) for row in rows])
    if images.shape[1:] != expected.shape:
        raise ValueError("Screen-edge captures and expected footprint have different sizes.")
    boundary_kinds = [
        row.get("boundaryPattern", row.get("row", {}).get("boundaryPattern"))
        for row in rows]
    background = ~expected
    if background.sum() >= max(64, expected.size // 100):
        # Remove frame-wide ambient/exposure offsets without changing the
        # local screen-to-background edge contrast.
        offsets = np.median(images[:, background], axis=1)
        images = images - offsets[:, None, None]
    paired_boundary = ("black-field" in boundary_kinds and
                       "white-field" in boundary_kinds)
    if paired_boundary:
        # A matched white-minus-black image isolates light emitted by the
        # display and cancels static room illumination and bezel texture.
        # Never median the black and white fields together: that destroys the
        # intentional temporal contrast used to locate the active panel.
        black = np.median(images[np.asarray(boundary_kinds, dtype=object) == "black-field"], axis=0)
        white = np.median(images[np.asarray(boundary_kinds, dtype=object) == "white-field"], axis=0)
        image = (white - black).astype(np.float32)
        edge_method = "projected-normal-black-white-difference"
    else:
        image = np.median(images, axis=0).astype(np.float32)
        edge_method = "projected-normal-brightness-gradient"
    image = cv2.GaussianBlur(image, (0, 0), 0.65)
    inside = cv2.distanceTransform(expected.astype(np.uint8), cv2.DIST_L2, 3)
    outside = cv2.distanceTransform((~expected).astype(np.uint8), cv2.DIST_L2, 3)
    signed = inside - outside
    normal_x = cv2.Sobel(signed, cv2.CV_32F, 1, 0, ksize=3) / 8.0
    normal_y = cv2.Sobel(signed, cv2.CV_32F, 0, 1, ksize=3) / 8.0
    height, width = expected.shape
    radius = float(search_radius_px)
    valid = ((projected[:, 0] >= radius + 1) & (projected[:, 0] < width - radius - 1) &
             (projected[:, 1] >= radius + 1) & (projected[:, 1] < height - radius - 1))
    all_indices = np.flatnonzero(valid)
    if not all_indices.size:
        return None, {"available": False, "reason": "no outline samples away from image border"}
    px = projected[all_indices]
    ix = np.rint(px[:, 0]).astype(np.int32)
    iy = np.rint(px[:, 1]).astype(np.int32)
    nx, ny = normal_x[iy, ix], normal_y[iy, ix]
    normal_norm = np.hypot(nx, ny)
    oriented = normal_norm > 0.12
    all_indices, px, nx, ny, normal_norm = (array[oriented] for array in
                                             (all_indices, px, nx, ny, normal_norm))
    if not all_indices.size:
        return None, {"available": False, "reason": "could not orient visible outline samples"}
    nx, ny = nx / normal_norm, ny / normal_norm
    offsets = np.arange(-radius, radius + profile_step_px * 0.51, profile_step_px,
                        dtype=np.float32)
    xx = px[:, 0, None] + nx[:, None] * offsets[None, :]
    yy = px[:, 1, None] + ny[:, None] * offsets[None, :]
    profiles = cv2.remap(image, xx.astype(np.float32), yy.astype(np.float32),
                         cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    derivative = np.gradient(profiles, float(profile_step_px), axis=1)
    # The normal points from background into the monitor, whose mean level is
    # expected to increase at its physical edge. Saturated texture transitions
    # are rejected below by checking the signed contrast over a short baseline.
    peak_indices = np.argmax(derivative, axis=1)
    row_indices = np.arange(len(peak_indices))
    contrast = derivative[row_indices, peak_indices]
    offsets_at_peak = offsets[peak_indices].astype(np.float64)
    left = np.maximum(peak_indices - 1, 0)
    right = np.minimum(peak_indices + 1, len(offsets) - 1)
    denom = derivative[row_indices, left] - 2.0 * contrast + derivative[row_indices, right]
    subpixel = np.zeros_like(contrast, dtype=np.float64)
    curvature = np.abs(denom) > 1e-6
    subpixel[curvature] = np.clip(
        0.5 * (derivative[row_indices[curvature], left[curvature]] -
               derivative[row_indices[curvature], right[curvature]]) /
        denom[curvature], -0.5, 0.5) * profile_step_px
    offsets_at_peak += subpixel
    confidence = np.clip((contrast - 2.0) / 18.0, 0.0, 1.0)
    # Discard texture-only/ambient gradients with little screen-edge support.
    keep = (contrast >= 4.0) & (offsets_at_peak >= -radius + 1.0) & \
        (offsets_at_peak <= radius - 1.0)
    indices = all_indices[keep]
    normals = np.column_stack((nx[keep], ny[keep]))
    target_points = px[keep] + offsets_at_peak[keep, None] * normals
    weights = confidence[keep]
    if not indices.size:
        return None, {"available": False, "reason": "no sufficiently strong inward edge transitions"}
    summary = {
        "available": True,
        "method": edge_method,
        "sourceCaptures": len(rows),
        "candidateSamples": int(len(all_indices)),
        "fitVisibleOutlineSamples": int(len(indices)),
        "edgeSampleCoverage": float(len(indices) / max(1, len(all_indices))),
        "medianInwardContrastCodePerPx": float(np.median(contrast[keep])),
        "medianAbsoluteOffsetPx": float(np.median(np.abs(offsets_at_peak[keep]))),
        "p95AbsoluteOffsetPx": float(np.quantile(np.abs(offsets_at_peak[keep]), 0.95)),
        "meanConfidence": float(np.mean(weights)),
        "medianConfidence": float(np.median(weights)),
    }
    return {"outlineIndices": indices.astype(np.int32), "points": target_points,
            "normals": normals, "weights": weights,
            "offsetsPx": offsets_at_peak[keep]}, summary


def projected_edge_point_residual(pose_values, parameters, distortion, outline,
                                  observation, weight=1.0):
    """Signed normal distance from projected outline samples to measured edges."""
    if observation is None or not len(observation["outlineIndices"]):
        return np.empty(0, dtype=np.float64)
    projected = cv2.projectPoints(
        outline[observation["outlineIndices"]], pose_values[:3], pose_values[3:],
        camera_matrix(parameters), np.asarray(distortion, dtype=np.float64))[0].reshape(-1, 2)
    displacement = projected - observation["points"]
    signed_distance = np.sum(displacement * observation["normals"], axis=1)
    return signed_distance * observation["weights"] * float(weight)


def estimate_screen_edge_blur_sigma(rows, observation, profile_radius_px=8.0,
                                    profile_step_px=0.25):
    """Estimate effective Gaussian spread from captured screen/background ESFs.

    The value describes the complete display-to-decoded-image chain at this
    resolution. It must not be interpreted as camera-only optical blur.
    """
    if observation is None or not len(observation.get("points", [])):
        return {"status": "unavailable", "reason": "No measured screen-edge samples."}
    radius = float(profile_radius_px)
    step = float(profile_step_px)
    if radius < 3 or step <= 0 or not np.isfinite([radius, step]).all():
        raise ValueError("Edge-profile radius and spacing must be finite and positive.")
    points = np.asarray(observation["points"], dtype=np.float32)
    normals = np.asarray(observation["normals"], dtype=np.float32)
    offsets = np.arange(-radius, radius + step * 0.51, step, dtype=np.float32)
    xx = points[:, 0, None] + normals[:, 0, None] * offsets[None, :]
    yy = points[:, 1, None] + normals[:, 1, None] * offsets[None, :]
    sampled_profiles = []
    for row in rows:
        image = np.asarray(row["measurement"], dtype=np.float32)
        if image.ndim != 2:
            raise ValueError("Screen-edge profile images must be grayscale.")
        profile = cv2.remap(image, xx, yy, cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_REPLICATE)
        outside = np.median(profile[:, offsets <= -4.0], axis=1)
        inside = np.median(profile[:, offsets >= 4.0], axis=1)
        contrast = inside - outside
        valid = np.isfinite(contrast) & (contrast >= 8.0)
        if np.any(valid):
            normalized = (profile[valid] - outside[valid, None]) / contrast[valid, None]
            sampled_profiles.append(normalized)
    if not sampled_profiles:
        return {"status": "unavailable", "reason": "No bright-to-dark edge profiles with adequate contrast."}
    profiles = np.concatenate(sampled_profiles, axis=0)
    curve = np.median(profiles, axis=0)
    from scipy.special import ndtr

    def residual(parameters):
        sigma, shift = parameters
        return ndtr((offsets - shift) / sigma) - curve

    result = least_squares(residual, np.array([0.8, 0.0]), bounds=([0.05, -2.0], [8.0, 2.0]),
                           loss="soft_l1", f_scale=0.025, max_nfev=100)
    sigma, shift = map(float, result.x)
    model = ndtr((offsets - shift) / sigma)
    profile_rms = float(np.sqrt(np.mean((curve - model) ** 2)))
    return {"status": "estimated", "model": "normal-edge-spread",
            "scope": "effective display-to-camera-decoder blur; includes monitor pixel response, sampling and ISP",
            "sigmaPx": sigma, "fwhmPx": float(2.0 * np.sqrt(2.0 * np.log(2.0)) * sigma),
            "edgeLocationShiftPx": shift, "profileRmsNormalized": profile_rms,
            "profiles": int(len(profiles)), "edgeSamples": int(len(points)),
            "profileRadiusPx": radius, "profileStepPx": step,
            "medianNormalizedEsf": curve.astype(float).tolist(),
            "offsetsPx": offsets.astype(float).tolist()}


def overlay_grid_error(parameters, truth_parameters, poses, distortion, size, display,
                       truth_poses=None, predicted_display=None):
    """Measure projected overlay displacement on visible monitor grid points."""
    width, height = display["pixels"]
    grid = np.array([[x * (width - 1), y * (height - 1)]
                     for y in np.linspace(0.05, 0.95, 9)
                     for x in np.linspace(0.05, 0.95, 13)], dtype=np.float64)
    surface = surface_points(grid, display["pixels"], display["physicalSizeMm"],
                             display["radiusMm"]).astype(np.float64)
    predicted_surface = (surface if predicted_display is None else
        surface_points(grid, predicted_display["pixels"],
                       predicted_display["physicalSizeMm"],
                       predicted_display["radiusMm"]).astype(np.float64))
    per_pose = []
    all_squared = []
    for pose, (rotation, translation) in poses.items():
        truth_rotation, truth_translation = (truth_poses or poses)[pose]
        actual = cv2.projectPoints(surface, truth_rotation, truth_translation,
                                   camera_matrix(truth_parameters), distortion)[0].reshape(-1, 2)
        predicted = cv2.projectPoints(predicted_surface, rotation, translation,
                                      camera_matrix(parameters), distortion)[0].reshape(-1, 2)
        visible = ((actual[:, 0] >= 0) & (actual[:, 0] < size[0]) &
                   (actual[:, 1] >= 0) & (actual[:, 1] < size[1]))
        squared = np.sum((predicted[visible] - actual[visible]) ** 2, axis=1)
        if not len(squared):
            raise ValueError(f"No visible overlay grid points for pose {pose}.")
        all_squared.extend(squared)
        per_pose.append({"pose": pose, "gridPoints": int(len(squared)),
                         "rmsPx": float(np.sqrt(np.mean(squared)))})
    return {"pooledRmsPx": float(np.sqrt(np.mean(all_squared))),
            "worstPoseRmsPx": max(row["rmsPx"] for row in per_pose),
            "poses": per_pose}


def select_overlay_poses(result, pose_ids):
    rows = [row for row in result["poses"] if row["pose"] in pose_ids]
    if not rows:
        return None
    count = sum(row["gridPoints"] for row in rows)
    return {"pooledRmsPx": float(np.sqrt(sum(row["gridPoints"] * row["rmsPx"] ** 2
                                            for row in rows) / count)),
            "worstPoseRmsPx": max(row["rmsPx"] for row in rows), "poses": rows}


def load_dataset(directory, stride, include_frames=False):
    manifest = json.loads((directory / "dataset.json").read_text())
    size = tuple(manifest["camera"]["imageSize"])
    records = []
    color_frame_cache = {}
    for row in manifest["captures"]:
        channel = row.get("colorChannelIndex")
        color_channel = channel is not None
        source = cv2.imread(str(directory / row["targetPath"]),
                            cv2.IMREAD_COLOR if color_channel else cv2.IMREAD_GRAYSCALE)
        if color_channel:
            channel = int(channel)
            if channel not in (0, 1, 2) or source is None or source.ndim != 3:
                raise ValueError(f"Invalid BGR source/channel for {row.get('patternId')}.")
            source = source[:, :, channel]
            cache_key = (str(row["directVideoPath"]), tuple(row["directFrameIndices"]))
            if cache_key not in color_frame_cache:
                capture = cv2.VideoCapture(str(row["directVideoPath"]))
                if not capture.isOpened():
                    raise ValueError(f"Could not open RGB capture {row['directVideoPath']}.")
                frames = []
                try:
                    for frame_index in row["directFrameIndices"]:
                        capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
                        ok, bgr = capture.read()
                        if ok:
                            frames.append(bgr.copy())
                finally:
                    capture.release()
                if not frames:
                    raise ValueError(f"No RGB frames decoded for {row.get('patternId')}.")
                color_frame_cache[cache_key] = np.median(
                    np.stack(frames, axis=0), axis=0).astype(np.float32)
            measurement = color_frame_cache[cache_key][:, :, channel]
            burst = None
            robust_mean = measurement
        else:
            with np.load(directory / row["burstPath"]) as data:
                burst = data["frames"]
                robust_mean = data["robustMean"] if "robustMean" in data else None
            measurement = None
        mask = cv2.imread(str(directory / row["scoringMaskPath"]), cv2.IMREAD_GRAYSCALE) > 0
        burst_shape_ok = color_channel or (burst is not None and burst.shape[1:] == size[::-1])
        if source is None or mask.shape != size[::-1] or not burst_shape_ok:
            raise ValueError(f"Invalid source, mask, or burst for {row['patternId']}")
        sample = (slice(None, None, stride), slice(None, None, stride))
        noise_stride = stride * 2
        noise_sample = (slice(None, None, noise_stride), slice(None, None, noise_stride))
        frame_samples = None
        if include_frames and not color_channel:
            frame_indices = np.unique(np.linspace(0, len(burst) - 1,
                                                 min(4, len(burst)), dtype=np.int64))
            frame_samples = burst[frame_indices, noise_sample[0], noise_sample[1]].copy()
        records.append({"row": row, "source": source,
                        "frames": frame_samples,
                        "measurement": (robust_mean.astype(np.float32) if robust_mean is not None
                                        else burst.astype(np.float32).mean(axis=0)),
                        "mask": mask[sample], "sample": sample,
                        "noiseMask": mask[noise_sample], "noiseSample": noise_sample,
                        "noiseStride": noise_stride})
    if not records:
        raise ValueError("No captures matched the selected bands.")
    return manifest, records


def write_preview(output_dir, pose_records, initial_pose, final_pose, initial_parameters,
                  final_parameters, distortion, size, display, sigma, sampling_factor,
                  photometric_models, view_response_model=None, edge_response_model=None,
                  local_angle_response_model=None, final_display=None):
    available_bands = sorted({record["row"]["band"] for record in pose_records})
    preferred = [band for band in (1, 3, 6) if band in available_bands]
    selected_bands = preferred or available_bands
    selected = [next(record for record in pose_records if record["row"]["band"] == band
                     and record["row"]["patternId"].endswith(("texture-01", "sharp-01")))
                for band in selected_bands]
    maps = []
    for index, (parameters, (rvec, tvec)) in enumerate(
            ((initial_parameters, initial_pose), (final_parameters, final_pose))):
        active_display = display if index == 0 or final_display is None else final_display
        fitted_k = _supersampled_camera_matrix(camera_matrix(parameters), sampling_factor)
        render_size = tuple(int(dimension * sampling_factor) for dimension in size)
        map_x, map_y, _ = camera_to_display_map(
            fitted_k, distortion, rvec, tvec, render_size,
            active_display["pixels"], active_display["physicalSizeMm"], active_display["radiusMm"])
        screen_mask = projected_screen_mask(
            size, camera_matrix(parameters), distortion, rvec, tvec,
            display_outline_points(active_display), active_display["pixels"])
        angles = (local_surface_view_angles(
            map_x, map_y, rvec, tvec, active_display["pixels"],
            active_display["physicalSizeMm"], active_display["radiusMm"])
            if local_angle_response_model is not None else None)
        maps.append((map_x, map_y, parameters, rvec, tvec, screen_mask, angles,
                     active_display))
    rows = []
    for record in selected:
        predictions = []
        photometric_model = photometric_models.get(
            record["row"].get("processingProfileId"))
        for map_x, map_y, parameters, rvec, tvec, screen_mask, angles, active_display in maps:
            image = _render_monitor_target_capture(
                record["source"], map_x, map_y, size,
                tuple(int(dimension * sampling_factor) for dimension in size),
                sampling_factor, parameters, distortion, np.r_[rvec, tvec],
                active_display["pixels"], active_display["physicalSizeMm"],
                active_display["radiusMm"], sigma_px=sigma,
                photometric_model=photometric_model,
                local_angle_model=_local_angle_model_for_row(
                    local_angle_response_model, record["row"]),
                angle_x=None if angles is None else angles[0],
                angle_y=None if angles is None else angles[1],
                optical_layers=None)
            pose_values = np.r_[rvec, tvec]
            if view_response_model is not None:
                gain, offset = response_affine(view_response_model, rvec, tvec)
                corrected = np.clip(np.rint(gain * image.astype(np.float32) + offset),
                                    0, 255).astype(np.uint8)
                image = image.copy()
                image[screen_mask] = corrected[screen_mask]
            if edge_response_model is not None:
                distance = distance_inside_mask(screen_mask)
                distance[~screen_mask] = max(edge_response_model["distanceBinEdgesPx"]) + 1.0
                image = np.clip(np.rint(apply_edge_response_model(
                    image, distance, edge_response_model)), 0, 255).astype(np.uint8)
            predictions.append(np.clip(np.rint(image), 0, 255).astype(np.uint8))
        measured = np.rint(record["measurement"]).astype(np.uint8)
        difference = record["measurement"] - predictions[1].astype(np.float32)
        residual = np.clip(128 + 6 * difference, 0, 255).astype(np.uint8)
        labels = (f"Measured band {record['row']['band']}", "Before fit", "After fit", "Residual after x6")
        images = (measured, predictions[0], predictions[1], residual)
        tiles = []
        for image, label in zip(images, labels):
            tile = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
            cv2.rectangle(tile, (0, 0), (size[0], 24), (20, 20, 20), -1)
            cv2.putText(tile, label, (8, 17), cv2.FONT_HERSHEY_SIMPLEX,
                        0.48, (255, 255, 255), 1, cv2.LINE_AA)
            tiles.append(tile)
        rows.append(cv2.hconcat(tiles))
    cv2.imwrite(str(output_dir / "fit-preview.png"), cv2.vconcat(rows))


def fit(directory, output_dir, bands=(1, 2, 3, 4, 5, 6), stride=4, max_nfev=24,
        initial_override=None, fit_poses=False, initial_pose_override=None,
        intrinsics_prior_sigma=None, intrinsics_prior_weight_code=0.0,
        training_poses=None, include_sharp=False, evaluate_holdout_local=True,
        boundary_band_px=0, local_boundary_weight_code_per_px=0.0,
        screen_boundary_weight_code_per_px=0.0, loss_model="least-squares",
        sigma_override=None, view_response_model=None, edge_response_model=None,
        local_angle_response_model=None,
        pose_prior_sigma=None, pose_prior_weight_code=0.0,
        optimizer_backend="scipy", num_threads=0, ggd_likelihood_backend="auto",
        holdout_exposure_iso=None, require_exposure_holdout=True,
        initial_radius_mm=None, radius_prior_mean_mm=3800.0,
        radius_prior_sigma_mm=None, radius_prior_weight_code=1.0,
        train_texture_variant=None):
    directory = Path(directory)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if loss_model not in ("least-squares", "ggd"):
        raise ValueError("loss_model must be 'least-squares' or 'ggd'.")
    if optimizer_backend not in ("auto", "scipy", "cpp"):
        raise ValueError("optimizer_backend must be 'auto', 'scipy', or 'cpp'.")
    if ggd_likelihood_backend not in ("auto", "python", "cpp"):
        raise ValueError("ggd_likelihood_backend must be 'auto', 'python', or 'cpp'.")
    requested_optimizer_backend = optimizer_backend
    radius_prior_enabled = radius_prior_sigma_mm is not None
    if radius_prior_enabled:
        radius_prior_mean_mm = float(radius_prior_mean_mm)
        radius_prior_sigma_mm = float(radius_prior_sigma_mm)
        if (not np.isfinite(radius_prior_mean_mm) or radius_prior_mean_mm <= 0 or
                not np.isfinite(radius_prior_sigma_mm) or radius_prior_sigma_mm <= 0 or
                not np.isfinite(radius_prior_weight_code) or radius_prior_weight_code <= 0):
            raise ValueError("An enabled radius prior needs positive finite mean, sigma, and weight.")
        if optimizer_backend == "scipy":
            raise ValueError("Monitor-radius fitting requires the native Ceres backend.")
        if screen_boundary_weight_code_per_px > 0:
            raise ValueError("Monitor-radius fitting cannot use cached screen-boundary points yet.")
    elif radius_prior_weight_code < 0 or not np.isfinite(radius_prior_weight_code):
        raise ValueError("radius_prior_weight_code must be finite and nonnegative.")
    if holdout_exposure_iso is not None:
        if (len(holdout_exposure_iso) != 2 or
                any(isinstance(value, bool) or int(value) != value or int(value) <= 0
                    for value in holdout_exposure_iso)):
            raise ValueError("holdout_exposure_iso must be a positive (exposureTimeNs, ISO) pair.")
        holdout_exposure_iso = tuple(map(int, holdout_exposure_iso))
    if view_response_model is not None and not isinstance(view_response_model, dict):
        raise ValueError("view_response_model must be a loaded model dictionary or None.")
    if edge_response_model is not None and not isinstance(edge_response_model, dict):
        raise ValueError("edge_response_model must be a loaded model dictionary or None.")
    if local_angle_response_model is not None:
        if (not isinstance(local_angle_response_model, dict) or
                local_angle_response_model.get("schema") != "monitor-local-angle-response/v1"):
            raise ValueError("local_angle_response_model must use monitor-local-angle-response/v1.")
    manifest, records = load_dataset(directory, stride, include_frames=(loss_model == "ggd"))
    if loss_model == "ggd":
        invalid_noise_captures = [record["row"].get("patternId", "<unknown>")
                                  for record in records
                                  if record["row"].get("rawFrameStatisticsAvailable") is False]
        if invalid_noise_captures:
            raise ValueError(
                "Conditional noise fitting requires original multi-frame samples; "
                "the dataset contains single-frame or averaged-only captures: "
                + ", ".join(invalid_noise_captures[:5]))
    cpp_incompatibilities = []
    if edge_response_model is not None:
        cpp_incompatibilities.append("edge-response model")
    if manifest.get("opticalLayers"):
        cpp_incompatibilities.append("optical display layers")
    if fit_poses and view_response_model is not None:
        cpp_incompatibilities.append("view response with fitted poses")
    if optimizer_backend == "auto":
        optimizer_backend = "scipy"
        if not cpp_incompatibilities:
            try:
                try:
                    from .monitor_direct_cpp.backend import load_native_backend
                except ImportError:
                    from monitor_direct_cpp.backend import load_native_backend
                load_native_backend()
                optimizer_backend = "cpp"
            except (RuntimeError, ImportError, OSError):
                pass
    elif optimizer_backend == "cpp" and cpp_incompatibilities:
        raise ValueError("The C++ Ceres backend does not support: " +
                         ", ".join(cpp_incompatibilities) + ".")
    if radius_prior_enabled and optimizer_backend != "cpp":
        raise RuntimeError(
            "Monitor-radius fitting requires the native Ceres backend; it is not available.")
    pose_reference_type = manifest.get("poseReferenceType", "synthetic-truth")
    geometry_reference_label = manifest.get("geometryReferenceLabel", "synthetic truth")
    if (not np.isfinite(local_boundary_weight_code_per_px)
            or local_boundary_weight_code_per_px < 0):
        raise ValueError("local_boundary_weight_code_per_px must be finite and nonnegative")
    if boundary_band_px < 0:
        raise ValueError("boundary_band_px cannot be negative")
    if (not np.isfinite(screen_boundary_weight_code_per_px)
            or screen_boundary_weight_code_per_px < 0):
        raise ValueError("screen_boundary_weight_code_per_px must be finite and nonnegative")
    if boundary_band_px:
        sampled_radius = int(np.ceil(boundary_band_px / stride))
        kernel_size = 2 * sampled_radius + 1
        kernel = np.ones((kernel_size, kernel_size), dtype=np.uint8)
        for record in records:
            record["mask"] = cv2.dilate(record["mask"].astype(np.uint8), kernel) > 0
    camera = manifest["camera"]
    display = dict(manifest["display"])
    display_truth = dict(display)
    if initial_radius_mm is not None:
        initial_radius_mm = float(initial_radius_mm)
        if not np.isfinite(initial_radius_mm) or initial_radius_mm <= 0:
            raise ValueError("initial_radius_mm must be positive and finite.")
        display["radiusMm"] = initial_radius_mm
    if radius_prior_enabled:
        if (display["radiusMm"] <= display["physicalSizeMm"][0] / np.pi or
                radius_prior_mean_mm <= display["physicalSizeMm"][0] / np.pi):
            raise ValueError("Monitor radius prior and start must exceed screen width / pi.")
    size = tuple(camera["imageSize"])
    display_size = tuple(display["pixels"])
    distortion = np.asarray(camera["distortionOpenCV"], dtype=np.float64)
    dataset_sigma = float(manifest["imageFormation"]["sigmaPx"])
    sigma = dataset_sigma if sigma_override is None else float(sigma_override)
    if not np.isfinite(sigma) or sigma < 0:
        raise ValueError("The effective renderer blur sigma must be finite and nonnegative.")
    if edge_response_model is not None:
        model_size = edge_response_model.get("cameraImageSize")
        if model_size is not None and list(model_size) != list(size):
            raise ValueError("The edge-response model image size does not match the dataset.")
    sampling_factor = _capture_sampling_factor(manifest)
    render_size = tuple(int(dimension * sampling_factor) for dimension in size)
    photometric_models = manifest.get("photometricModelsByProfile", {})
    noise_models = manifest.get("noiseModelsByProfile", {})
    sparse_plan = sparse_render_plan(size, stride, sampling_factor, sigma)
    noise_sparse_plan = (sparse_render_plan(size, stride * 2, sampling_factor, sigma)
                         if loss_model == "ggd" else None)
    for record in records:
        profile = record["row"].get("processingProfileId")
        (record["sparseRenderSource"], record["sparseCameraGain"],
         record["sparseBlackCode"]) = _prepare_sparse_render_source(
             record["source"], size, render_size, photometric_models.get(profile))
    truth_poses = {}
    initial_poses = {}
    for pose in manifest["poses"]:
        if "truthRotationVector" in pose and "truthTranslationVector" in pose:
            reference = (np.asarray(pose["truthRotationVector"], dtype=np.float64),
                         np.asarray(pose["truthTranslationVector"], dtype=np.float64))
        elif "referenceRotationVector" in pose and "referenceTranslationVector" in pose:
            reference = (np.asarray(pose["referenceRotationVector"], dtype=np.float64),
                         np.asarray(pose["referenceTranslationVector"], dtype=np.float64))
        elif "positionMm" in pose:
            reference = look_at(np.asarray(pose["positionMm"], dtype=np.float64),
                                np.zeros(3, dtype=np.float64))
        elif "initialRotationVector" in pose and "initialTranslationVector" in pose:
            reference = (np.asarray(pose["initialRotationVector"], dtype=np.float64),
                         np.asarray(pose["initialTranslationVector"], dtype=np.float64))
        else:
            raise ValueError(f"Pose {pose.get('id')} has no truth, reference, or initial pose.")
        truth_poses[pose["id"]] = reference
        initial_poses[pose["id"]] = (
            np.asarray(pose.get("initialRotationVector", reference[0]), dtype=np.float64).reshape(3),
            np.asarray(pose.get("initialTranslationVector", reference[1]), dtype=np.float64).reshape(3))
    marker_pose_prior_centers = {
        pose: (values[0].copy(), values[1].copy())
        for pose, values in initial_poses.items()
    }
    if initial_pose_override is not None:
        for pose in initial_poses:
            saved = initial_pose_override[str(pose)]
            initial_poses[pose] = (np.asarray(saved["rotationVector"], dtype=np.float64),
                                   np.asarray(saved["translationVector"], dtype=np.float64))
    pose_ids = sorted(truth_poses)
    training_pose_ids = pose_ids if training_poses is None else sorted(set(training_poses))
    if not training_pose_ids or not set(training_pose_ids).issubset(pose_ids):
        raise ValueError("Training poses must be nonempty IDs present in the dataset.")
    heldout_pose_ids = [pose for pose in pose_ids if pose not in training_pose_ids]

    def pose_payload(pose_map):
        return {str(pose): {"rotationVector": np.asarray(pose_map[pose][0]).reshape(3).tolist(),
                            "translationVector": np.asarray(pose_map[pose][1]).reshape(3).tolist()}
                for pose in pose_ids}

    def decode_parameters(parameters):
        camera_parameters = np.asarray(parameters[:4], dtype=np.float64)
        if not fit_poses:
            return camera_parameters, initial_poses
        candidate = initial_poses.copy()
        for index, pose in enumerate(training_pose_ids):
            values = np.asarray(parameters[4 + 6 * index:10 + 6 * index], dtype=np.float64)
            candidate[pose] = (values[:3], values[3:])
        return camera_parameters, candidate

    def fitted_display(parameters):
        if not radius_prior_enabled:
            return display
        return {**display, "radiusMm": float(parameters[-1])}

    def is_train_variant(record):
        row = record["row"]
        pattern = row["patternId"]
        if train_texture_variant is not None:
            return (row.get("family") == "boundary" or
                    str(row.get("targetPatternId", pattern)).endswith(train_texture_variant))
        return (pattern.endswith(("texture-01", "texture-02")) or
                (include_sharp and pattern.endswith(("sharp-01", "sharp-02"))))

    def matches_heldout_exposure(record):
        if holdout_exposure_iso is None:
            return False
        row = record["row"]
        exposure, iso = row.get("exposureTimeNs"), row.get("iso")
        return (exposure is not None and iso is not None and
                int(exposure) == holdout_exposure_iso[0] and
                int(iso) == holdout_exposure_iso[1])

    exposure_heldout = [record for record in records
                        if record["row"]["pose"] in training_pose_ids
                        and record["row"]["band"] in bands
                        and matches_heldout_exposure(record)]
    if holdout_exposure_iso is not None and not exposure_heldout and require_exposure_holdout:
        raise ValueError("No captures in the selected training poses match the held-out exposure/ISO pair.")
    training = [record for record in records if record["row"]["pose"] in training_pose_ids
                and (record["row"]["band"] in bands or
                     (train_texture_variant is not None and
                      record["row"].get("family") == "boundary"))
                and is_train_variant(record)
                and not matches_heldout_exposure(record)]
    photometric_models_used = {
        profile: photometric_models[profile].get("status", "available")
        for profile in sorted({record["row"].get("processingProfileId") for record in training})
        if profile in photometric_models
    }
    noise_models_used = {
        profile: noise_models[profile].get("status", "available")
        for profile in sorted({record["row"].get("processingProfileId") for record in training})
        if profile in noise_models
    }
    if loss_model == "ggd":
        missing_noise_profiles = sorted({record["row"].get("processingProfileId") for record in training}
                                        - set(noise_models))
        if missing_noise_profiles:
            raise ValueError(f"GGD loss requested but no conditional noise model is available for profiles: {missing_noise_profiles}")
    native_noise_backend = None
    native_noise_tables = {}
    if loss_model == "ggd":
        if ggd_likelihood_backend != "python":
            try:
                from .monitor_direct_cpp.backend import load_native_backend
            except ImportError:
                from monitor_direct_cpp.backend import load_native_backend
            try:
                native_noise_backend = load_native_backend()
            except (RuntimeError, ImportError, OSError):
                if ggd_likelihood_backend == "cpp":
                    raise
                # Keep the existing SciPy/Python implementation usable when
                # the optional C++ extension has not been built.
                native_noise_backend = None
        if native_noise_backend is not None:
            for profile in {record["row"].get("processingProfileId")
                            for record in training}:
                model = noise_models[profile]
                conditioning = model.get("conditioning") or {}
                native_noise_tables[profile] = (
                    np.asarray(model["parameters"]["values"], dtype=np.float64),
                    np.asarray(conditioning.get(
                        "gradientBinEdgesNormalized", [-0.02, 0.02]),
                               dtype=np.float64))

    def conditional_noise_parameters(model, profile, intensity, gx, gy):
        if native_noise_backend is None:
            return evaluate_noise_model_arrays(model, intensity, gx, gy)
        intensity_values, gx_values, gy_values = np.broadcast_arrays(
            np.asarray(intensity, dtype=np.float64), np.asarray(gx, dtype=np.float64),
            np.asarray(gy, dtype=np.float64))
        features = np.column_stack((intensity_values.ravel(), gx_values.ravel(),
                                    gy_values.ravel()))
        table, edges = native_noise_tables[profile]
        selected = native_noise_backend.noise_model_parameters(
            features, table, edges.tolist()).reshape((*intensity_values.shape, 3))
        return selected[..., 0], selected[..., 1], selected[..., 2]

    def ggd_pixel_nll(residual, mu, alpha, beta):
        if native_noise_backend is None:
            return quantized_ggd_nll(residual, mu, alpha, beta,
                                     quantization_step=1.0, reduction="none")
        residual_values, mu_values, alpha_values, beta_values = np.broadcast_arrays(
            np.asarray(residual, dtype=np.float64), np.asarray(mu, dtype=np.float64),
            np.asarray(alpha, dtype=np.float64), np.asarray(beta, dtype=np.float64))
        return native_noise_backend.quantized_ggd_nll(
            residual_values.ravel(), mu_values.ravel(), alpha_values.ravel(),
            beta_values.ravel(), 1.0).reshape(residual_values.shape)
    pattern_heldout = [record for record in records
                       if record["row"]["pose"] in training_pose_ids
                       and not is_train_variant(record)
                       and not matches_heldout_exposure(record)]
    # Keep the long-standing held-out-texture metric specific to its pattern
    # split. Exposure-setting captures are scored in their own report below.
    heldout = pattern_heldout
    training_pattern_ids_by_pose = {
        str(pose): sorted({record["row"]["patternId"] for record in training
                           if record["row"]["pose"] == pose})
        for pose in training_pose_ids
    }
    heldout_pattern_ids_by_pose = {
        str(pose): sorted({record["row"]["patternId"] for record in pattern_heldout
                           if record["row"]["pose"] == pose})
        for pose in training_pose_ids
    }
    exposure_heldout_pattern_ids_by_pose = {
        str(pose): sorted({record["row"]["patternId"] for record in exposure_heldout
                           if record["row"]["pose"] == pose})
        for pose in training_pose_ids
    }
    records_by_pose = {pose: [record for record in training if record["row"]["pose"] == pose]
                       for pose in training_pose_ids}
    boundary_observations = {}
    boundary_observation_summaries = {}
    boundary_outline = None
    heldout_by_pose = {pose: [record for record in heldout if record["row"]["pose"] == pose]
                       for pose in training_pose_ids}
    exposure_heldout_by_pose = {
        pose: [record for record in exposure_heldout if record["row"]["pose"] == pose]
        for pose in training_pose_ids
    }
    heldout_smooth_by_pose = {pose: [record for record in heldout_by_pose[pose]
                                     if record["row"].get("family", "smooth") == "smooth"]
                              for pose in training_pose_ids}
    heldout_sharp_by_pose = {pose: [record for record in heldout_by_pose[pose]
                                    if record["row"].get("family", "smooth") == "sharp"]
                             for pose in training_pose_ids}
    whole_pose_by_pose = {pose: [record for record in records if record["row"]["pose"] == pose]
                          for pose in heldout_pose_ids}
    history = []
    started = time.perf_counter()

    def apply_view_response(predicted, pose_values):
        if view_response_model is None:
            return predicted
        gain, offset = response_affine(view_response_model, pose_values[:3], pose_values[3:])
        return np.clip(np.rint(gain * predicted.astype(np.float32) + offset),
                       0, 255).astype(np.uint8)

    def local_angles(map_x, map_y, pose_values, radius_mm=None):
        if local_angle_response_model is None:
            return None
        return local_surface_view_angles(
            map_x, map_y, pose_values[:3], pose_values[3:], display_size,
            display["physicalSizeMm"],
            display["radiusMm"] if radius_mm is None else radius_mm)

    def edge_response_distance(camera_parameters, pose_values, radius_mm=None):
        if edge_response_model is None:
            return None
        active_display = display if radius_mm is None else {**display, "radiusMm": radius_mm}
        panel_mask = projected_screen_mask(
            size, camera_matrix(camera_parameters), distortion,
            pose_values[:3], pose_values[3:],
            display_outline_points(active_display), display_size)
        distance = distance_inside_mask(panel_mask)
        distance[~panel_mask] = max(edge_response_model["distanceBinEdgesPx"]) + 1.0
        return distance

    def apply_edge_response(predicted, distance):
        if edge_response_model is None:
            return predicted
        if distance.shape != predicted.shape:
            raise ValueError("Edge-distance map does not match the predicted image.")
        return np.clip(np.rint(apply_edge_response_model(
            predicted, distance, edge_response_model)), 0, 255).astype(np.uint8)

    def image_residual(parameters, groups=None, pose_override=None, include_boundary=False):
        if groups is None:
            groups = records_by_pose
        camera_parameters, candidate_poses = decode_parameters(parameters)
        active_display = fitted_display(parameters)
        if pose_override:
            candidate_poses = candidate_poses | pose_override
        pieces = []
        boundary_pieces = []
        for pose, pose_records in groups.items():
            if not pose_records:
                continue
            rvec, tvec = candidate_poses[pose]
            map_x, map_y, _ = _sparse_camera_map(
                sparse_plan, camera_parameters, distortion, np.r_[rvec, tvec],
                render_size, display_size, active_display["physicalSizeMm"],
                active_display["radiusMm"], manifest.get("opticalLayers"))
            angle_map = local_angles(map_x, map_y, np.r_[rvec, tvec],
                                     active_display["radiusMm"])
            spatial_context = None
            if any((_local_angle_model_for_row(local_angle_response_model, record["row"]) or {})
                   .get("outputCodeSpatialResidual") is not None for record in pose_records):
                spatial_context = _sparse_spatial_center_context(
                    sparse_plan, camera_parameters, distortion, np.r_[rvec, tvec],
                    size, render_size, display_size, active_display["physicalSizeMm"],
                    active_display["radiusMm"], manifest.get("opticalLayers"))
            distance = edge_response_distance(camera_parameters, np.r_[rvec, tvec],
                                              active_display["radiusMm"])
            if distance is not None:
                distance = distance[::stride, ::stride]
            for record in pose_records:
                predicted = _render_monitor_target_sparse_mapped(
                    record["sparseRenderSource"], record["sparseCameraGain"],
                    record["sparseBlackCode"], sparse_plan, map_x, map_y,
                    local_angle_model=_local_angle_model_for_row(
                        local_angle_response_model, record["row"]),
                    local_angles=angle_map, spatial_context=spatial_context,
                    camera_size=size, display_size=display_size)
                predicted = apply_view_response(predicted, np.r_[rvec, tvec])
                predicted = apply_edge_response(predicted, distance)
                sample = record["sample"]
                difference = predicted.astype(np.float32) - record["measurement"][sample]
                pieces.append(difference[record["mask"]])
            if include_boundary and pose in boundary_observations:
                image_count = sum(int(record["mask"].sum()) for record in pose_records)
                observation = boundary_observations[pose]
                confidence = boundary_observation_confidence(boundary_observation_summaries[pose])
                scale = (screen_boundary_weight_code_per_px *
                         confidence *
                         np.sqrt(image_count /
                                 max(1, len(observation["outlineIndices"]))))
                boundary_pieces.append(projected_edge_point_residual(
                    np.r_[rvec, tvec], camera_parameters, distortion,
                    boundary_outline, observation, scale))
        image = np.concatenate(pieces).astype(np.float64)
        if boundary_pieces:
            return np.r_[image, np.concatenate(boundary_pieces).astype(np.float64)]
        return image

    def image_nll(parameters, groups=None, pose_override=None, include_penalties=False):
        """Mean per-frame GGD NLL on original burst frames and fixed image support."""
        groups = records_by_pose if groups is None else groups
        camera_parameters, candidate_poses = decode_parameters(parameters)
        active_display = fitted_display(parameters)
        if pose_override:
            candidate_poses = candidate_poses | pose_override
        render_k = _supersampled_camera_matrix(camera_matrix(camera_parameters), sampling_factor)
        total, observations = 0.0, 0
        for pose, pose_records in groups.items():
            if not pose_records:
                continue
            rvec, tvec = candidate_poses[pose]
            map_x, map_y, _ = camera_to_display_map(
                render_k, distortion, rvec, tvec, render_size, display_size,
                active_display["physicalSizeMm"], active_display["radiusMm"])
            angle_map = local_angles(map_x, map_y, np.r_[rvec, tvec],
                                     active_display["radiusMm"])
            distance = edge_response_distance(camera_parameters, np.r_[rvec, tvec],
                                              active_display["radiusMm"])
            for record in pose_records:
                profile = record["row"].get("processingProfileId")
                noise_model = noise_models[profile]
                photometric_model = photometric_models.get(profile)
                predicted = _render_monitor_target_capture(
                    record["source"], map_x, map_y, size, render_size,
                    sampling_factor, camera_parameters, distortion,
                    np.r_[rvec, tvec], display_size,
                    active_display["physicalSizeMm"], active_display["radiusMm"],
                    sigma_px=sigma, photometric_model=photometric_model,
                    local_angle_model=_local_angle_model_for_row(
                        local_angle_response_model, record["row"]),
                    angle_x=None if angle_map is None else angle_map[0],
                    angle_y=None if angle_map is None else angle_map[1])
                predicted = apply_view_response(predicted, np.r_[rvec, tvec])
                predicted = apply_edge_response(predicted, distance)
                gx = cv2.Sobel(predicted, cv2.CV_32F, 1, 0, ksize=3, scale=1 / 8) / 255.0
                gy = cv2.Sobel(predicted, cv2.CV_32F, 0, 1, ksize=3, scale=1 / 8) / 255.0
                sample = record["noiseSample"]
                sampled_prediction = predicted[sample]
                mu, alpha, beta = conditional_noise_parameters(
                    noise_model, profile, sampled_prediction, gx[sample], gy[sample])
                support = record["noiseMask"] & (sampled_prediction > 4) & (sampled_prediction < 250)
                if not np.any(support):
                    continue
                observed = record["frames"][:, support].astype(np.float64)
                expected = sampled_prediction[support].astype(np.float64)
                local_mu, local_alpha, local_beta = mu[support], alpha[support], beta[support]
                valid = (observed > 0) & (observed < 255)
                if not np.any(valid):
                    continue
                residual = observed - expected[None, :]
                per_sample = ggd_pixel_nll(
                    residual, local_mu[None, :], local_alpha[None, :],
                    local_beta[None, :])
                total += float(np.sum(per_sample[valid]))
                observations += int(valid.sum())
        if observations == 0:
            return 1e8, 0
        cost = total / observations
        if include_penalties:
            image_count = sum(int(record["mask"].sum()) for group in groups.values()
                              for record in group)
            if screen_boundary_weight_code_per_px:
                residual = image_residual(parameters, groups=groups, include_boundary=True)
                boundary_count = residual.size - image_count
                if boundary_count > 0:
                    cost += 0.5 * float(np.sum(residual[image_count:] ** 2)) / max(image_count, 1)
            if intrinsics_prior_weight_code:
                normalized = ((parameters[:4] - marker_parameters) / intrinsics_prior_sigma)
                penalty = normalized * intrinsics_prior_weight_code * np.sqrt(image_count / 4)
                cost += 0.5 * float(np.sum(penalty * penalty)) / max(image_count, 1)
            pose_penalty = pose_prior_residual(parameters)
            if pose_penalty.size:
                cost += 0.5 * float(np.sum(pose_penalty * pose_penalty)) / max(image_count, 1)
            if radius_prior_enabled:
                radius_residual = ((float(parameters[-1]) - radius_prior_mean_mm) /
                                   radius_prior_sigma_mm * radius_prior_weight_code *
                                   np.sqrt(image_count))
                cost += 0.5 * radius_residual ** 2 / max(image_count, 1)
        return cost, observations

    def image_nll_residuals(parameters, groups=None, pose_override=None,
                            include_penalties=False):
        """Return pseudo-residuals whose squared norm is twice summed GGD NLL."""
        groups = records_by_pose if groups is None else groups
        camera_parameters, candidate_poses = decode_parameters(parameters)
        active_display = fitted_display(parameters)
        if pose_override:
            candidate_poses = candidate_poses | pose_override
        render_k = _supersampled_camera_matrix(camera_matrix(camera_parameters), sampling_factor)
        pieces, boundary_pieces = [], []
        image_count = sum(int(record["mask"].sum()) for group in groups.values()
                          for record in group)
        for pose, pose_records in groups.items():
            if not pose_records:
                continue
            rvec, tvec = candidate_poses[pose]
            map_x, map_y, _ = camera_to_display_map(
                render_k, distortion, rvec, tvec, render_size, display_size,
                active_display["physicalSizeMm"], active_display["radiusMm"])
            angle_map = local_angles(map_x, map_y, np.r_[rvec, tvec],
                                     active_display["radiusMm"])
            distance = edge_response_distance(camera_parameters, np.r_[rvec, tvec],
                                              active_display["radiusMm"])
            for record in pose_records:
                profile = record["row"].get("processingProfileId")
                predicted = _render_monitor_target_capture(
                    record["source"], map_x, map_y, size, render_size,
                    sampling_factor, fitted_parameters, distortion,
                    np.r_[rvec, tvec], display_size,
                    active_display["physicalSizeMm"], active_display["radiusMm"],
                    sigma_px=sigma, photometric_model=photometric_models.get(profile),
                    local_angle_model=_local_angle_model_for_row(
                        local_angle_response_model, record["row"]),
                    angle_x=None if angle_map is None else angle_map[0],
                    angle_y=None if angle_map is None else angle_map[1])
                predicted = apply_view_response(predicted, np.r_[rvec, tvec])
                predicted = apply_edge_response(predicted, distance)
                gx = cv2.Sobel(predicted, cv2.CV_32F, 1, 0, ksize=3, scale=1 / 8) / 255.0
                gy = cv2.Sobel(predicted, cv2.CV_32F, 0, 1, ksize=3, scale=1 / 8) / 255.0
                support = record["noiseMask"]
                observed = record["frames"][:, support].astype(np.float64)
                sample = record["noiseSample"]
                sampled_prediction = predicted[sample]
                mu, alpha, beta = conditional_noise_parameters(
                    noise_models[profile], profile, sampled_prediction,
                    gx[sample], gy[sample])
                expected = sampled_prediction[support].astype(np.float64)
                valid = (observed > 0) & (observed < 255)
                residual = observed - expected[None, :]
                losses = ggd_pixel_nll(
                    residual, mu[support][None, :], alpha[support][None, :],
                    beta[support][None, :])
                pieces.append(np.sqrt(2.0 * losses[valid]))
            if include_penalties and screen_boundary_weight_code_per_px and pose in boundary_observations:
                observation = boundary_observations[pose]
                confidence = boundary_observation_confidence(boundary_observation_summaries[pose])
                scale = (screen_boundary_weight_code_per_px *
                         confidence *
                         np.sqrt(sum(int(record["mask"].sum()) for record in pose_records) /
                                  max(1, len(observation["outlineIndices"]))))
                boundary_pieces.append(projected_edge_point_residual(
                    np.r_[rvec, tvec], camera_parameters, distortion,
                    boundary_outline, observation, scale))
        residuals = np.concatenate(pieces).astype(np.float64) if pieces else np.empty(0)
        if boundary_pieces:
            residuals = np.r_[residuals, *boundary_pieces]
        if include_penalties and intrinsics_prior_weight_code:
            normalized = ((parameters[:4] - marker_parameters) / intrinsics_prior_sigma)
            penalty = normalized * intrinsics_prior_weight_code * np.sqrt(image_count / 4)
            residuals = np.r_[residuals, penalty]
        pose_penalty = pose_prior_residual(parameters) if include_penalties else np.empty(0)
        if pose_penalty.size:
            residuals = np.r_[residuals, pose_penalty]
        if include_penalties and radius_prior_enabled:
            radius_residual = radius_prior_residual(parameters, image_count)
            residuals = np.r_[residuals, radius_residual]
        return residuals

    initial = np.asarray(camera["initialCameraMatrix"], dtype=np.float64)
    marker_parameters = np.array([initial[0, 0], initial[1, 1], initial[0, 2], initial[1, 2]])
    initial_parameters = marker_parameters.copy()
    if initial_override is not None:
        initial_parameters = np.asarray(initial_override, dtype=np.float64)
        if initial_parameters.shape != (4,) or not np.isfinite(initial_parameters).all() or min(initial_parameters[:2]) <= 0:
            raise ValueError("Initial intrinsics must be finite fx fy cx cy with positive focal lengths.")
    if not np.isfinite(intrinsics_prior_weight_code) or intrinsics_prior_weight_code < 0:
        raise ValueError("The intrinsics prior weight must be nonnegative and finite.")
    if intrinsics_prior_sigma is not None:
        intrinsics_prior_sigma = np.asarray(intrinsics_prior_sigma, dtype=np.float64)
        if (intrinsics_prior_sigma.shape != (4,) or
                not np.isfinite(intrinsics_prior_sigma).all() or
                np.any(intrinsics_prior_sigma <= 0)):
            raise ValueError("The intrinsics prior needs four positive finite standard deviations.")
    if intrinsics_prior_weight_code and intrinsics_prior_sigma is None:
        raise ValueError("An intrinsics prior weight requires four standard deviations.")
    if not np.isfinite(pose_prior_weight_code) or pose_prior_weight_code < 0:
        raise ValueError("The pose prior weight must be nonnegative and finite.")
    if pose_prior_sigma is not None:
        pose_prior_sigma = np.asarray(pose_prior_sigma, dtype=np.float64)
        if (pose_prior_sigma.shape != (6,) or not np.isfinite(pose_prior_sigma).all()
                or np.any(pose_prior_sigma <= 0)):
            raise ValueError("The pose prior needs six positive finite standard deviations.")
    if pose_prior_weight_code and pose_prior_sigma is None:
        raise ValueError("A pose prior weight requires six standard deviations.")
    if pose_prior_weight_code and not fit_poses:
        raise ValueError("A pose prior can only be used when fit_poses is enabled.")
    training_image_count = sum(int(record["mask"].sum()) for record in training)
    pose_prior_scale = (pose_prior_weight_code *
                        np.sqrt(training_image_count / max(6 * len(training_pose_ids), 1))
                        if pose_prior_weight_code else 0.0)

    def pose_prior_residual(parameters):
        if not pose_prior_weight_code:
            return np.empty(0, dtype=np.float64)
        _, candidate_poses = decode_parameters(parameters)
        values = []
        for pose in training_pose_ids:
            current = np.r_[candidate_poses[pose][0], candidate_poses[pose][1]]
            center = np.r_[marker_pose_prior_centers[pose][0],
                           marker_pose_prior_centers[pose][1]]
            values.extend(((current - center) / pose_prior_sigma * pose_prior_scale).tolist())
        return np.asarray(values, dtype=np.float64)

    def radius_prior_residual(parameters, image_count=None):
        if not radius_prior_enabled:
            return np.empty(0, dtype=np.float64)
        count = training_image_count if image_count is None else int(image_count)
        return np.asarray([
            (float(parameters[-1]) - radius_prior_mean_mm) /
            radius_prior_sigma_mm * radius_prior_weight_code * np.sqrt(max(count, 1))
        ], dtype=np.float64)
    if screen_boundary_weight_code_per_px:
        boundary_outline = display_outline_points(display)
        for pose in training_pose_ids:
            pose_records = [record for record in records if record["row"]["pose"] == pose]
            if not pose_records:
                continue
            dedicated_boundary_records = [
                record for record in pose_records
                if record["row"].get("family") == "boundary"]
            if dedicated_boundary_records:
                pose_records = dedicated_boundary_records
            _, _, expected_mask = camera_to_display_map(
                camera_matrix(initial_parameters), distortion, *initial_poses[pose],
                size, display_size, display["physicalSizeMm"], display["radiusMm"])
            initial_pose_values = np.r_[*initial_poses[pose]]
            projected_outline = cv2.projectPoints(
                boundary_outline, initial_pose_values[:3], initial_pose_values[3:],
                camera_matrix(initial_parameters), distortion)[0].reshape(-1, 2)
            observation, summary = observed_screen_edge_points(
                pose_records, projected_outline, expected_mask)
            boundary_observation_summaries[pose] = summary
            if observation is not None:
                boundary_observations[pose] = observation

    def objective(parameters, track=True):
        image = image_residual(parameters, include_boundary=bool(screen_boundary_weight_code_per_px))
        image_count = sum(int(record["mask"].sum()) for record in training)
        photometric = image[:image_count]
        image_rms = float(np.sqrt(np.mean(photometric * photometric)))
        penalty = np.empty(0, dtype=np.float64)
        objective_squared_sum = float(np.sum(image * image))
        if intrinsics_prior_weight_code:
            normalized = (parameters[:4] - marker_parameters) / intrinsics_prior_sigma
            penalty = normalized * intrinsics_prior_weight_code * np.sqrt(image_count / 4)
            objective_squared_sum += float(np.sum(penalty * penalty))
        pose_penalty = pose_prior_residual(parameters)
        objective_squared_sum += float(np.sum(pose_penalty * pose_penalty))
        radius_penalty = radius_prior_residual(parameters, image_count)
        objective_squared_sum += float(np.sum(radius_penalty * radius_penalty))
        objective_rms = float(np.sqrt(objective_squared_sum / image_count))
        if track and (not history or objective_rms < history[-1]["objectiveRmsCode"] - 1e-4):
            camera_parameters, candidate_poses = decode_parameters(parameters)
            entry = {"evaluation": objective.calls, "seconds": time.perf_counter() - started,
                     "rmsCode": image_rms, "objectiveRmsCode": objective_rms,
                     "cameraParameters": camera_parameters.tolist()}
            if radius_prior_enabled:
                entry["radiusMm"] = float(parameters[-1])
            if fit_poses:
                entry["poseParameters"] = pose_payload(candidate_poses)
            history.append(entry)
        if track:
            objective.calls += 1
        return np.r_[image, penalty, pose_penalty, radius_penalty]

    objective.calls = 0
    initial_vector = initial_parameters.copy()
    if fit_poses:
        initial_vector = np.concatenate([initial_vector] + [
            np.r_[initial_poses[pose][0], initial_poses[pose][1]] for pose in training_pose_ids])
    radius_prior = None
    if radius_prior_enabled:
        initial_vector = np.r_[initial_vector, float(display["radiusMm"])]
        radius_prior = {"meanMm": radius_prior_mean_mm,
                        "sigmaMm": radius_prior_sigma_mm,
                        "weight": radius_prior_weight_code}

    def run_cpp_optimizer(start_parameters, objective_loss):
        return _fit_with_cpp_backend(
            training=training, sparse_plan=sparse_plan,
            marker_parameters=marker_parameters,
            initial_vector=np.asarray(start_parameters, dtype=np.float64),
            initial_poses=initial_poses, training_pose_ids=training_pose_ids,
            fit_poses=fit_poses, camera_size=size, render_size=render_size,
            display_size=display_size, display=display, distortion=distortion,
            sampling_factor=sampling_factor,
            intrinsics_prior_sigma=intrinsics_prior_sigma,
            intrinsics_prior_weight_code=intrinsics_prior_weight_code,
            pose_prior_sigma=pose_prior_sigma,
            pose_prior_weight_code=pose_prior_weight_code,
            marker_pose_prior_centers=marker_pose_prior_centers,
            view_response_model=view_response_model,
            local_angle_response_model=local_angle_response_model,
            optical_layers=manifest.get("opticalLayers"),
            boundary_outline=boundary_outline,
            boundary_observations=boundary_observations,
            boundary_observation_summaries=boundary_observation_summaries,
            screen_boundary_weight_code_per_px=screen_boundary_weight_code_per_px,
            local_boundary_weight_code_per_px=local_boundary_weight_code_per_px,
            edge_response_model=edge_response_model, loss_model=objective_loss,
            max_iterations=max_nfev, num_threads=num_threads,
            elapsed_offset_seconds=time.perf_counter() - started,
            noise_sparse_plan=noise_sparse_plan, noise_models=noise_models,
            radius_prior=radius_prior)
    scales = ([500, 500, 300, 180] +
              ([0.01, 0.01, 0.01, 10, 10, 10] * len(training_pose_ids)
               if fit_poses else []) +
              ([radius_prior_sigma_mm] if radius_prior_enabled else []))
    # Keep finite-difference and GGD trial steps inside a physically meaningful
    # camera domain. In particular, an unconstrained trial can flip a focal
    # length negative; camera_to_display_map then correctly rejects it, but that
    # aborts least_squares instead of letting the optimizer retreat from the
    # bad step. Wide principal-point limits still permit substantial intrinsic
    # correction while preventing the projection from escaping the sensor.
    lower_bounds = np.full(len(initial_vector), -np.inf, dtype=np.float64)
    upper_bounds = np.full(len(initial_vector), np.inf, dtype=np.float64)
    width, height = size
    lower_bounds[:4] = [1e-3, 1e-3, -width, -height]
    upper_bounds[:4] = [10 * max(width, height), 10 * max(width, height),
                        2 * width, 2 * height]
    if radius_prior_enabled:
        lower_bounds[-1] = display["physicalSizeMm"][0] / np.pi + 1e-3
        upper_bounds[-1] = 20000.0
    jacobian_method = "2-point"
    jacobian_sparsity = None
    if fit_poses:
        per_pose_counts = {pose: sum(int(record["mask"].sum()) for record in pose_records)
                           for pose, pose_records in records_by_pose.items()}
        boundary_counts = {pose: (len(boundary_observations[pose]["outlineIndices"])
                                  if pose in boundary_observations else 0)
                           for pose in training_pose_ids}
        row_count = (sum(per_pose_counts.values()) + sum(boundary_counts.values()) +
                     (4 if intrinsics_prior_weight_code else 0) +
                     (6 * len(training_pose_ids) if pose_prior_weight_code else 0))
        row_ranges = {}
        image_offset = 0
        boundary_offset = sum(per_pose_counts.values())
        pose_prior_offset = (boundary_offset + sum(boundary_counts.values()) +
                             (4 if intrinsics_prior_weight_code else 0))
        for index, pose in enumerate(training_pose_ids):
            image_count = per_pose_counts[pose]
            contour_count = boundary_counts[pose]
            row_ranges[pose] = (slice(image_offset, image_offset + image_count),
                                slice(boundary_offset, boundary_offset + contour_count),
                                slice(pose_prior_offset + 6 * index,
                                      pose_prior_offset + 6 * (index + 1)))
            image_offset += image_count
            boundary_offset += contour_count
        absolute_steps = np.array([0.06, 0.06, 0.06, 0.06] +
                                  [0.0002, 0.0002, 0.0002, 0.12, 0.12, 0.12] *
                                  len(training_pose_ids))

        def jacobian(parameters):
            baseline = objective(parameters, track=False)
            jac = lil_matrix((len(baseline), len(parameters)), dtype=np.float64)
            for column in range(4):
                shifted = parameters.copy()
                shifted[column] += absolute_steps[column]
                jac[:, column] = ((objective(shifted, track=False) - baseline) /
                                  absolute_steps[column]).reshape(-1, 1)
            for axis in range(6):
                shifted = parameters.copy()
                for index in range(len(training_pose_ids)):
                    column = 4 + 6 * index + axis
                    shifted[column] += absolute_steps[column]
                delta = objective(shifted, track=False) - baseline
                for index, pose in enumerate(training_pose_ids):
                    column = 4 + 6 * index + axis
                    for rows in row_ranges[pose]:
                        if rows.stop > rows.start:
                            jac[rows, column] = (delta[rows] / absolute_steps[column]).reshape(-1, 1)
            return jac.tocsr()

        jacobian_method = jacobian
    initial_training_nll = final_training_nll = None
    initial_heldout_nll = initial_heldout_pose_nll = None
    heldout_nll = heldout_pose_nll = None
    likelihood_evaluations = 0
    ggd_warm_start_parameters = None
    ggd_warm_start_rms = None
    ggd_warm_start_seconds = 0.0
    ggd_warm_start_nll = None
    native_report = None
    if loss_model == "ggd":
        initial_training_nll, _ = image_nll(initial_vector)
        initial_heldout_nll = image_nll(initial_vector, heldout_by_pose)[0] if heldout else None
        initial_heldout_pose_nll = (image_nll(initial_vector, whole_pose_by_pose)[0]
                                    if heldout_pose_ids else None)
        warm_start_started = time.perf_counter()
        if optimizer_backend == "cpp":
            objective(initial_vector)
            warm_result, warm_native_report = run_cpp_optimizer(
                initial_vector, "least-squares")
        else:
            warm_result = least_squares(
                objective, initial_vector, method="trf", jac=jacobian_method,
                diff_step=0.0004 if not fit_poses else None, x_scale=scales,
                bounds=(lower_bounds, upper_bounds),
                max_nfev=max_nfev, ftol=1e-7, xtol=1e-7, gtol=1e-7)
        ggd_warm_start_parameters = warm_result.x.copy()
        warm_residual = image_residual(ggd_warm_start_parameters)
        ggd_warm_start_rms = float(np.sqrt(np.mean(warm_residual ** 2)))
        ggd_warm_start_seconds = time.perf_counter() - warm_start_started
        best_cost = [float("inf")]
        ggd_observations = sum(int(((record["frames"][:, record["noiseMask"]] > 0) &
                                    (record["frames"][:, record["noiseMask"]] < 255)).sum())
                               for record in training)

        def ggd_objective(parameters, track=True):
            nonlocal likelihood_evaluations, ggd_warm_start_nll
            pseudo_residuals = image_nll_residuals(
                parameters, include_penalties=True)
            likelihood_evaluations += 1
            objective_value = 0.5 * float(np.sum(pseudo_residuals ** 2))
            if ggd_warm_start_nll is None:
                ggd_warm_start_nll = float(objective_value / max(ggd_observations, 1))
            if track and objective_value < best_cost[0] - 1e-7:
                best_cost[0] = objective_value
                residual = image_residual(parameters)
                image_count = sum(int(record["mask"].sum()) for record in training)
                image_rms = float(np.sqrt(np.mean(residual[:image_count] ** 2)))
                camera_parameters, candidate_poses = decode_parameters(parameters)
                entry = {"evaluation": objective.calls + likelihood_evaluations,
                         "seconds": time.perf_counter() - started,
                         "rmsCode": image_rms, "objectiveRmsCode": image_rms,
                         "nllNatsPerFrameObservation": float(objective_value /
                                                              max(ggd_observations, 1)),
                         "nllObservations": int(ggd_observations),
                         "cameraParameters": camera_parameters.tolist()}
                if fit_poses:
                    entry["poseParameters"] = pose_payload(candidate_poses)
                history.append(entry)
            return pseudo_residuals

        ggd_jacobian = "2-point"
        if fit_poses:
            image_rows = {pose: sum(int(((record["frames"][:, record["noiseMask"]] > 0) &
                                         (record["frames"][:, record["noiseMask"]] < 255)).sum())
                                    for record in records_by_pose[pose])
                          for pose in training_pose_ids}
            boundary_rows = {pose: (len(boundary_observations[pose]["outlineIndices"]) if
                                    screen_boundary_weight_code_per_px and
                                    pose in boundary_observations else 0)
                             for pose in training_pose_ids}
            ranges = {}
            image_offset = 0
            boundary_offset = sum(image_rows.values())
            pose_prior_offset = (boundary_offset + sum(boundary_rows.values()) +
                                 (4 if intrinsics_prior_weight_code else 0))
            for index, pose in enumerate(training_pose_ids):
                image_count = image_rows[pose]
                contour_count = boundary_rows[pose]
                ranges[pose] = (slice(image_offset, image_offset + image_count),
                                slice(boundary_offset, boundary_offset + contour_count),
                                slice(pose_prior_offset + 6 * index,
                                      pose_prior_offset + 6 * (index + 1)))
                image_offset += image_count
                boundary_offset += contour_count

            def ggd_sparse_jacobian(parameters):
                baseline = ggd_objective(parameters, track=False)
                jac = lil_matrix((len(baseline), len(parameters)), dtype=np.float64)
                for column in range(4):
                    shifted = parameters.copy()
                    shifted[column] += absolute_steps[column]
                    jac[:, column] = ((ggd_objective(shifted, track=False) - baseline) /
                                      absolute_steps[column]).reshape(-1, 1)
                for axis in range(6):
                    shifted = parameters.copy()
                    for index in range(len(training_pose_ids)):
                        column = 4 + 6 * index + axis
                        shifted[column] += absolute_steps[column]
                    delta = ggd_objective(shifted, track=False) - baseline
                    for index, pose in enumerate(training_pose_ids):
                        column = 4 + 6 * index + axis
                        for rows in ranges[pose]:
                            if rows.stop > rows.start:
                                jac[rows, column] = (delta[rows] /
                                                     absolute_steps[column]).reshape(-1, 1)
                return jac.tocsr()

            ggd_jacobian = ggd_sparse_jacobian
        if optimizer_backend == "cpp":
            result, native_report = run_cpp_optimizer(
                ggd_warm_start_parameters, "ggd")
            likelihood_evaluations = int(native_report["numResidualEvaluations"])
            native_observations = max(
                int(native_report.get("numLikelihoodObservations", 0)), 1)
            ggd_warm_start_nll = float(native_report["initialCost"] / native_observations)
            result.message = (f"Ceres least-squares warm start ({warm_result.message}); "
                              f"Ceres conditional GGD fit ({result.message})")
            for native_iteration in native_report["iterationHistory"]:
                nll = float(native_iteration["cost"] / native_observations)
                camera_iteration = np.asarray(
                    native_iteration["cameraParameters"], dtype=np.float64)
                iteration_parameters = camera_iteration.copy()
                iteration_poses = initial_poses.copy()
                if fit_poses:
                    pose_parameters = []
                    for pose in training_pose_ids:
                        values = np.asarray(
                            native_iteration["poses"][int(pose)], dtype=np.float64)
                        iteration_poses[int(pose)] = (values[:3], values[3:])
                        pose_parameters.extend(values.tolist())
                    iteration_parameters = np.r_[iteration_parameters, pose_parameters]
                if radius_prior_enabled:
                    iteration_parameters = np.r_[
                        iteration_parameters, float(native_iteration["radiusMm"])]
                image_rms = float(np.sqrt(np.mean(
                    image_residual(iteration_parameters) ** 2)))
                entry = {
                    "evaluation": int(native_iteration["iteration"]),
                    "seconds": float(ggd_warm_start_seconds +
                                     native_iteration["seconds"]),
                    "rmsCode": image_rms,
                    "objectiveRmsCode": image_rms,
                    "nllNatsPerFrameObservation": nll,
                    "objectiveNllNatsPerFrameObservation": nll,
                    "nllObservations": native_observations,
                    "cameraParameters": camera_iteration.tolist(),
                    "optimizerIteration": int(native_iteration["iteration"]),
                }
                if radius_prior_enabled:
                    entry["radiusMm"] = float(native_iteration["radiusMm"])
                if fit_poses:
                    entry["poseParameters"] = pose_payload(iteration_poses)
                history.append(entry)
        else:
            result = least_squares(
                ggd_objective, ggd_warm_start_parameters, method="trf",
                jac=ggd_jacobian, x_scale=scales,
                bounds=(lower_bounds, upper_bounds), max_nfev=max_nfev,
                ftol=1e-7, xtol=1e-7, gtol=1e-7)
            result.message = (f"Least-squares warm start ({warm_result.message}); "
                              f"GGD pseudo-residual fit ({result.message})")
        final_training_nll, _ = image_nll(result.x)
        heldout_nll = image_nll(result.x, heldout_by_pose)[0] if heldout else None
        heldout_pose_nll = image_nll(result.x, whole_pose_by_pose)[0] if heldout_pose_ids else None
    else:
        native_report = None
        if optimizer_backend == "cpp":
            objective(initial_vector)
            elapsed_offset_seconds = time.perf_counter() - started
            result, native_report = run_cpp_optimizer(initial_vector, loss_model)
            for native_iteration in native_report["iterationHistory"]:
                if int(native_iteration["iteration"]) == 0:
                    continue
                camera_iteration = np.asarray(
                    native_iteration["cameraParameters"], dtype=np.float64)
                cost_rms = float(np.sqrt(max(0.0, 2.0 * native_iteration["cost"] /
                                             max(training_image_count, 1))))
                entry = {
                    "evaluation": int(native_iteration["iteration"]),
                    "seconds": float(elapsed_offset_seconds +
                                     native_iteration["seconds"]),
                    "objectiveRmsCode": cost_rms,
                    "cameraParameters": camera_iteration.tolist(),
                    "optimizerIteration": int(native_iteration["iteration"]),
                }
                if not (intrinsics_prior_weight_code or pose_prior_weight_code):
                    entry["rmsCode"] = cost_rms
                if fit_poses:
                    iteration_poses = initial_poses.copy()
                    for pose, values in native_iteration["poses"].items():
                        if int(pose) in training_pose_ids:
                            values = np.asarray(values, dtype=np.float64)
                            iteration_poses[int(pose)] = (values[:3], values[3:])
                    entry["poseParameters"] = pose_payload(iteration_poses)
                if radius_prior_enabled:
                    entry["radiusMm"] = float(native_iteration["radiusMm"])
                history.append(entry)
            native_final_objective = objective(result.x, track=False)
            native_final_image = native_final_objective[:training_image_count]
            native_final_objective_rms = float(np.sqrt(np.mean(native_final_objective ** 2)))
            history.append({
                "evaluation": int(native_report["numResidualEvaluations"]),
                "seconds": time.perf_counter() - started,
                "rmsCode": float(np.sqrt(np.mean(native_final_image ** 2))),
                "objectiveRmsCode": native_final_objective_rms,
                "cameraParameters": result.x[:4].tolist(),
                **({"poseParameters": pose_payload(decode_parameters(result.x)[1])}
                   if fit_poses else {}),
            })
            if radius_prior_enabled:
                history[-1]["radiusMm"] = float(result.x[-1])
        else:
            result = least_squares(objective, initial_vector, method="trf", jac=jacobian_method,
                                   diff_step=0.0004 if not fit_poses else None,
                                   x_scale=scales, bounds=(lower_bounds, upper_bounds),
                                   max_nfev=max_nfev,
                                   ftol=1e-7, xtol=1e-7, gtol=1e-7)
    fitted_parameters, fitted_poses = decode_parameters(result.x)
    fit_display = fitted_display(result.x)
    truth = np.asarray(camera["cameraMatrix"], dtype=np.float64)
    truth_parameters = [truth[0, 0], truth[1, 1], truth[0, 2], truth[1, 2]]
    final_residual = image_residual(result.x)
    final_objective_residual = objective(result.x, track=False)
    initial_boundary_by_pose = {}
    final_boundary_by_pose = {}
    if boundary_observations:
        initial_camera_parameters, initial_candidate_poses = decode_parameters(initial_vector)
        for pose, observation in boundary_observations.items():
            start_pose = np.r_[*initial_candidate_poses[pose]]
            final_pose = np.r_[*fitted_poses[pose]]
            before = projected_edge_point_residual(
                start_pose, initial_camera_parameters, distortion,
                boundary_outline, observation)
            after = projected_edge_point_residual(
                final_pose, fitted_parameters, distortion, boundary_outline, observation)
            initial_boundary_by_pose[str(pose)] = (float(np.sqrt(np.mean(before ** 2)))
                                                   if before.size else None)
            final_boundary_by_pose[str(pose)] = (float(np.sqrt(np.mean(after ** 2)))
                                                 if after.size else None)
    initial_heldout = image_residual(initial_vector, heldout_by_pose) if heldout else None
    final_heldout = image_residual(result.x, heldout_by_pose) if heldout else None
    initial_exposure_heldout = (image_residual(initial_vector, exposure_heldout_by_pose)
                                if exposure_heldout else None)
    final_exposure_heldout = (image_residual(result.x, exposure_heldout_by_pose)
                              if exposure_heldout else None)
    final_heldout_smooth = (image_residual(result.x, heldout_smooth_by_pose)
                            if any(heldout_smooth_by_pose.values()) else None)
    final_heldout_sharp = (image_residual(result.x, heldout_sharp_by_pose)
                           if any(heldout_sharp_by_pose.values()) else None)
    initial_whole_pose = (image_residual(initial_vector, whole_pose_by_pose)
                          if heldout_pose_ids else None)
    final_whole_pose = (image_residual(result.x, whole_pose_by_pose)
                        if heldout_pose_ids else None)
    final_whole_pose_truth = (image_residual(result.x, whole_pose_by_pose,
                                            {pose: truth_poses[pose] for pose in heldout_pose_ids})
                               if heldout_pose_ids else None)
    heldout_pose_refinements = []
    for pose in heldout_pose_ids if evaluate_holdout_local else ():
        pose_rows = whole_pose_by_pose[pose]
        local_training = [record for record in pose_rows
                          if record["row"].get("family", "smooth") == "smooth"
                          and record["row"]["patternId"].endswith(("texture-01", "texture-02"))]
        local_training_ids = {record["row"]["patternId"] for record in local_training}
        local_heldout = [record for record in pose_rows
                         if record["row"]["patternId"] not in local_training_ids]
        start_rotation, start_translation = initial_poses[pose]
        boundary_observation = boundary_summary = outline = None
        local_boundary_confidence = 0.0
        local_boundary_active = False
        # Keep edge evidence for the viewer even when it is not weighted in
        # the optimizer. This makes the boundary layer auditable without
        # allowing a low-confidence contour to pull the fitted pose.
        _, _, expected_mask = camera_to_display_map(
            camera_matrix(fitted_parameters), distortion, start_rotation, start_translation,
            size, display_size, fit_display["physicalSizeMm"], fit_display["radiusMm"])
        outline = display_outline_points(fit_display)
        projected_outline = cv2.projectPoints(
            outline, start_rotation, start_translation,
            camera_matrix(fitted_parameters), distortion)[0].reshape(-1, 2)
        edge_records = [record for record in pose_rows
                        if record["row"].get("family") == "boundary"] or local_training
        boundary_observation, boundary_summary = observed_screen_edge_points(
            edge_records, projected_outline, expected_mask)
        local_boundary_confidence = boundary_observation_confidence(boundary_summary)
        local_boundary_active = (local_boundary_weight_code_per_px > 0 and
                                 boundary_observation is not None and
                                 local_boundary_confidence > 0)

        def local_prediction_values(values, rows):
            predicted_pieces, observed_pieces = [], []
            map_x, map_y, _ = _sparse_camera_map(
                sparse_plan, fitted_parameters, distortion, values,
                render_size, display_size, fit_display["physicalSizeMm"],
                fit_display["radiusMm"], manifest.get("opticalLayers"))
            angle_map = local_angles(map_x, map_y, values, fit_display["radiusMm"])
            spatial_context = None
            if any((_local_angle_model_for_row(local_angle_response_model, record["row"]) or {})
                   .get("outputCodeSpatialResidual") is not None for record in rows):
                spatial_context = _sparse_spatial_center_context(
                    sparse_plan, fitted_parameters, distortion, values, size,
                    render_size, display_size, fit_display["physicalSizeMm"],
                    fit_display["radiusMm"], manifest.get("opticalLayers"))
            distance = edge_response_distance(fitted_parameters, values,
                                              fit_display["radiusMm"])
            if distance is not None:
                distance = distance[::stride, ::stride]
            for record in rows:
                predicted = _render_monitor_target_sparse_mapped(
                    record["sparseRenderSource"], record["sparseCameraGain"],
                    record["sparseBlackCode"], sparse_plan, map_x, map_y,
                    local_angle_model=_local_angle_model_for_row(
                        local_angle_response_model, record["row"]),
                    local_angles=angle_map, spatial_context=spatial_context,
                    camera_size=size, display_size=display_size)
                predicted = apply_view_response(predicted, values)
                predicted = apply_edge_response(predicted, distance)
                sample = record["sample"]
                # Sparse renderer output is already at the sampled camera size;
                # `sample` applies only to the full-resolution measurement.
                predicted_pieces.append(predicted[record["mask"]].astype(np.float64))
                observed_pieces.append(record["measurement"][sample][record["mask"]].astype(np.float64))
            predicted_values = (np.concatenate(predicted_pieces) if predicted_pieces else
                                np.empty(0, dtype=np.float64))
            observed_values = (np.concatenate(observed_pieces) if observed_pieces else
                               np.empty(0, dtype=np.float64))
            return predicted_values, observed_values

        def local_residual(values, rows, include_boundary=False, photometric_affine=None):
            predicted_values, observed_values = local_prediction_values(values, rows)
            if photometric_affine is not None:
                gain, offset = photometric_affine
                predicted_values = np.clip(gain * predicted_values + offset, 0.0, 255.0)
            image = predicted_values - observed_values
            if include_boundary and local_boundary_active:
                scale = (local_boundary_weight_code_per_px * local_boundary_confidence *
                         np.sqrt(image.size / max(1, len(boundary_observation["outlineIndices"]))))
                boundary = projected_edge_point_residual(
                    values, fitted_parameters, distortion, outline,
                    boundary_observation, scale)
                return np.r_[image, boundary]
            return image

        start_pose = np.r_[start_rotation, start_translation]
        local_steps = np.array([0.0002, 0.0002, 0.0002, 0.12, 0.12, 0.12])

        def local_jacobian(values):
            baseline = local_residual(values, local_training, include_boundary=True)
            columns = []
            for index, step in enumerate(local_steps):
                shifted = values.copy()
                shifted[index] += step
                columns.append((local_residual(shifted, local_training,
                                              include_boundary=True) - baseline) / step)
            return np.column_stack(columns)

        local_start = time.perf_counter()
        if loss_model == "ggd":
            local_scale = np.asarray([0.01, 0.01, 0.01, 10., 10., 10.])
            local_lower = np.r_[start_pose[:3] - 0.35,
                                start_pose[3:] + [-400., -400., -500.]]
            local_upper = np.r_[start_pose[:3] + 0.35,
                                start_pose[3:] + [400., 400., 500.]]
            local_lower[-1] = max(local_lower[-1], 1.)
            local_result = minimize(
                lambda values: image_nll(
                    result.x, groups={pose: local_training},
                    pose_override={pose: (values[:3] * local_scale[:3],
                                          values[3:] * local_scale[3:])})[0],
                start_pose / local_scale, method="L-BFGS-B",
                bounds=list(zip((local_lower / local_scale).tolist(),
                                (local_upper / local_scale).tolist())),
                options={"maxiter": 24, "maxfun": 24 * 7,
                         "ftol": 1e-12, "gtol": 1e-7, "maxls": 30})
            refined = np.asarray(local_result.x) * local_scale
        else:
            local_result = least_squares(
                lambda values: local_residual(values, local_training, include_boundary=True), start_pose,
                jac=local_jacobian, x_scale=[0.01, 0.01, 0.01, 10, 10, 10],
                max_nfev=24, ftol=1e-7, xtol=1e-7, gtol=1e-7)
            refined = local_result.x
        affine_source, affine_target = local_prediction_values(refined, local_training)
        affine_valid = ((affine_source > 4.0) & (affine_source < 251.0) &
                        (affine_target > 4.0) & (affine_target < 251.0))
        if np.count_nonzero(affine_valid) >= 16:
            affine_design = np.column_stack((affine_source[affine_valid],
                                             np.ones(np.count_nonzero(affine_valid))))
            affine_gain, affine_offset = np.linalg.lstsq(
                affine_design, affine_target[affine_valid], rcond=None)[0]
            affine_gain = float(np.clip(affine_gain, 0.1, 3.0))
            affine_offset = float(np.clip(affine_offset, -128.0, 128.0))
        else:
            affine_gain, affine_offset = 1.0, 0.0
        photometric_affine = (affine_gain, affine_offset)
        smooth_eval = [record for record in pose_rows
                       if record["row"].get("family", "smooth") == "smooth"
                       and record["row"]["patternId"].endswith("texture-03")]
        sharp_eval = [record for record in pose_rows
                      if record["row"].get("family") == "sharp"]
        metrics = {}
        for label, rows in (("smooth", smooth_eval), ("sharp", sharp_eval),
                            ("allUnseen", local_heldout)):
            before = local_residual(start_pose, rows)
            after = local_residual(refined, rows)
            after_affine = local_residual(refined, rows,
                                          photometric_affine=photometric_affine)
            metrics[label] = {"beforeRmsCode": (float(np.sqrt(np.mean(before ** 2)))
                                                if before.size else None),
                              "afterRmsCode": (float(np.sqrt(np.mean(after ** 2)))
                                               if after.size else None),
                              "afterPhotometricRmsCode": (
                                  float(np.sqrt(np.mean(after_affine ** 2)))
                                  if after_affine.size else None),
                              "afterPhotometricBiasCode": (
                                  float(np.mean(after_affine)) if after_affine.size else None),
                              "captures": len(rows), "scoredSamples": int(after.size)}
        grid_before = overlay_grid_error(fitted_parameters, truth_parameters,
                                         {pose: (start_pose[:3], start_pose[3:])},
                                         distortion, size, display_truth,
                                         {pose: truth_poses[pose]},
                                         predicted_display=fit_display)
        grid_after = overlay_grid_error(fitted_parameters, truth_parameters,
                                        {pose: (refined[:3], refined[3:])},
                                        distortion, size, display_truth,
                                        {pose: truth_poses[pose]},
                                        predicted_display=fit_display)
        local_refinement = {
            "pose": pose, "localTrainingCaptures": len(local_training),
            "localHeldOutCaptures": len(local_heldout), "metrics": metrics,
            "markerPose": {"rotationVector": start_pose[:3].tolist(),
                           "translationVector": start_pose[3:].tolist()},
            "refinedPose": {"rotationVector": refined[:3].tolist(),
                            "translationVector": refined[3:].tolist()},
            "photometricAffine": {"gain": affine_gain, "offsetCode": affine_offset,
                                  "trainingPixels": int(affine_valid.sum()),
                                  "trainingPatterns": [
                                      record["row"]["patternId"] for record in local_training]},
            "referencePose": pose_payload({**truth_poses, pose: truth_poses[pose]})[str(pose)],
            "overlayBeforeRmsPx": grid_before["pooledRmsPx"],
            "overlayAfterRmsPx": grid_after["pooledRmsPx"],
            "boundaryObservation": boundary_summary,
            "boundaryEdgePoints": ({
                "outlineIndices": boundary_observation["outlineIndices"].tolist(),
                "points": boundary_observation["points"].tolist(),
                "normals": boundary_observation["normals"].tolist(),
                "weights": boundary_observation["weights"].tolist(),
                "summary": boundary_summary,
            } if boundary_observation is not None else None),
            "boundaryResidualWeightCodePerPx": float(local_boundary_weight_code_per_px),
            "runtimeSeconds": time.perf_counter() - local_start,
            "optimizerStatus": local_result.message}
        if pose_reference_type == "synthetic-truth":
            local_refinement["truthPose"] = local_refinement["referencePose"]
        heldout_pose_refinements.append(local_refinement)
    if records_by_pose[training_pose_ids[0]]:
        first_pose = training_pose_ids[0]
        write_preview(output_dir, records_by_pose[first_pose],
                      initial_poses[first_pose],
                      fitted_poses[first_pose], initial_parameters, fitted_parameters,
                      distortion, size, display, sigma, sampling_factor, photometric_models,
                      view_response_model, edge_response_model,
                      local_angle_response_model, final_display=fit_display)
    initial_overlay = overlay_grid_error(initial_parameters, truth_parameters,
                                         initial_poses,
                                         distortion, size, display_truth, truth_poses,
                                         predicted_display=display)
    final_overlay = overlay_grid_error(fitted_parameters, truth_parameters,
                                       fitted_poses, distortion, size, display_truth,
                                       truth_poses, predicted_display=fit_display)
    intrinsics_only_overlay = overlay_grid_error(fitted_parameters, truth_parameters,
                                                  truth_poses, distortion, size, display_truth,
                                                  predicted_display=fit_display)
    pose_only_overlay = overlay_grid_error(truth_parameters, truth_parameters,
                                           fitted_poses, distortion, size, display_truth,
                                           truth_poses, predicted_display=fit_display)
    report = {
        "schema": ("synthetic-monitor-direct-fit/v1" if pose_reference_type == "synthetic-truth"
                   else "monitor-direct-fit/v1"),
        "geometryReferenceLabel": geometry_reference_label,
        "poseReferenceType": pose_reference_type,
        "markerGeometryBaseline": manifest.get("markerGeometryBaseline"),
        "sourceDataset": str(directory.resolve()),
        "selectedBands": list(bands), "sampleStride": stride,
        "datasetImageFormationSigmaPx": dataset_sigma,
        "renderSigmaPx": sigma,
        "renderFwhmPx": float(2.0 * np.sqrt(2.0 * np.log(2.0)) * sigma),
        "evaluateHeldOutPoseLocal": bool(evaluate_holdout_local),
        "localBoundaryWeightCodePerPx": float(local_boundary_weight_code_per_px),
        "screenBoundaryWeightCodePerPx": float(screen_boundary_weight_code_per_px),
        "initialScreenBoundaryRmsPx": (float(np.mean(list(initial_boundary_by_pose.values())))
                                        if initial_boundary_by_pose else None),
        "finalScreenBoundaryRmsPx": (float(np.mean(list(final_boundary_by_pose.values())))
                                      if final_boundary_by_pose else None),
        "initialScreenBoundaryRmsByPosePx": initial_boundary_by_pose,
        "finalScreenBoundaryRmsByPosePx": final_boundary_by_pose,
        "screenBoundaryObservations": {str(pose): summary for pose, summary
                                       in boundary_observation_summaries.items()},
        "screenBoundaryEdgePointsByPose": {
            **{str(pose): {
                "outlineIndices": observation["outlineIndices"].tolist(),
                "points": observation["points"].tolist(),
                "normals": observation["normals"].tolist(),
                "weights": observation["weights"].tolist(),
                "summary": boundary_observation_summaries[pose],
            }
            for pose, observation in boundary_observations.items()},
            **{str(item["pose"]): item["boundaryEdgePoints"]
               for item in heldout_pose_refinements if item.get("boundaryEdgePoints")}},
        "trainingCaptures": len(training), "heldOutCaptures": len(heldout), "poses": len(pose_ids),
        "withinPosePatternSplit": {
            "policy": ((f"Fit {train_texture_variant} and all boundary patterns per training pose; "
                        "score the other texture variant at those poses.")
                       if train_texture_variant else
                       ("Fit smooth texture-01/02 per training pose; "
                        "also fit sharp-01/02 when includeSharpTraining is true; "
                        "score all other patterns at those poses.")),
            "trainingTextureVariant": train_texture_variant,
            "trainingPatternIdsByPose": training_pattern_ids_by_pose,
            "heldOutPatternIdsByPose": heldout_pattern_ids_by_pose,
            "trainingCaptures": len(training),
            "heldOutCaptures": len(pattern_heldout),
        },
        "heldOutExposureIso": ({
            "exposureTimeNs": holdout_exposure_iso[0],
            "iso": holdout_exposure_iso[1],
            "captureCount": len(exposure_heldout),
            "capturePatternIdsByPose": exposure_heldout_pattern_ids_by_pose,
            "initialRmsCode": (float(np.sqrt(np.mean(initial_exposure_heldout ** 2)))
                               if initial_exposure_heldout is not None else None),
            "finalRmsCode": (float(np.sqrt(np.mean(final_exposure_heldout ** 2)))
                             if final_exposure_heldout is not None else None),
            "initialBiasCode": (float(np.mean(initial_exposure_heldout))
                                if initial_exposure_heldout is not None else None),
            "finalBiasCode": (float(np.mean(final_exposure_heldout))
                              if final_exposure_heldout is not None else None),
        } if holdout_exposure_iso is not None else None),
        "includeSharpTraining": include_sharp,
        "photometricModelsAppliedByProfile": photometric_models_used,
        "lossModel": loss_model,
        "optimizerBackend": optimizer_backend,
        "optimizerBackendRequested": requested_optimizer_backend,
        "ggdLikelihoodBackend": ("cpp" if native_noise_backend is not None else "python")
                                 if loss_model == "ggd" else None,
        "nativeOptimizer": native_report,
        "edgeResponseModel": edge_response_model,
        "viewResponseModel": view_response_model,
        "localAngleResponseModel": local_angle_response_model,
        "noiseLikelihoodPixelStride": (stride * 2 if loss_model == "ggd" else None),
        "noiseModelsAppliedByProfile": noise_models_used if loss_model == "ggd" else {},
        "initialTrainingNllNatsPerFrameObservation": initial_training_nll,
        "finalTrainingNllNatsPerFrameObservation": final_training_nll,
        "initialHeldOutNllNatsPerFrameObservation": initial_heldout_nll,
        "finalHeldOutNllNatsPerFrameObservation": heldout_nll,
        "initialHeldOutPoseNllNatsPerFrameObservation": initial_heldout_pose_nll,
        "finalHeldOutPoseNllNatsPerFrameObservation": heldout_pose_nll,
        "likelihoodEvaluations": likelihood_evaluations,
        "ggdWarmStartCameraParameters": (ggd_warm_start_parameters.tolist()
                                         if ggd_warm_start_parameters is not None else None),
        "ggdWarmStartRmsCode": ggd_warm_start_rms,
        "ggdWarmStartSeconds": ggd_warm_start_seconds,
        "ggdWarmStartNllNatsPerFrameObservation": ggd_warm_start_nll,
        "trainingSharpCaptures": sum(record["row"].get("family") == "sharp" for record in training),
        "trainingPoses": training_pose_ids, "heldOutPoses": heldout_pose_ids,
        "heldOutPoseCaptures": sum(map(len, whole_pose_by_pose.values())),
        "fitPoses": fit_poses,
        "intrinsicsPrior": {"center": marker_parameters.tolist(),
                            "sigma": intrinsics_prior_sigma.tolist() if intrinsics_prior_sigma is not None else None,
                            "weightCode": intrinsics_prior_weight_code},
        "posePrior": {"center": pose_payload(marker_pose_prior_centers),
                       "sigma": pose_prior_sigma.tolist() if pose_prior_sigma is not None else None,
                       "weightCode": pose_prior_weight_code},
        "initialCameraParameters": initial_parameters.tolist(),
        "fittedCameraParameters": fitted_parameters.tolist(),
        "initialDisplayRadiusMm": float(display["radiusMm"]),
        "fittedDisplayRadiusMm": float(fit_display["radiusMm"]),
        "monitorRadiusPrior": ({
            "distribution": "normal",
            "meanMm": radius_prior_mean_mm,
            "standardDeviationMm": radius_prior_sigma_mm,
            "weightCode": radius_prior_weight_code,
            "initialRadiusMm": float(display["radiusMm"]),
            "fittedRadiusMm": float(fit_display["radiusMm"]),
            "standardizedResidual": float(
                (fit_display["radiusMm"] - radius_prior_mean_mm) / radius_prior_sigma_mm),
            "source": "tools/monitor_geometry_prior.json",
        } if radius_prior_enabled else None),
        "referenceCameraParameters": truth_parameters,
        "initialPoseParameters": pose_payload(initial_poses),
        "fittedPoseParameters": pose_payload(fitted_poses),
        "referencePoseParameters": pose_payload(truth_poses),
        "initialRmsCode": history[0]["rmsCode"],
        "finalRmsCode": float(np.sqrt(np.mean(final_residual ** 2))),
        "finalObjectiveRmsCode": float(np.sqrt(np.mean(final_objective_residual ** 2)) *
                                       np.sqrt(len(final_objective_residual) / len(final_residual))),
        "initialHeldOutRmsCode": float(np.sqrt(np.mean(initial_heldout ** 2))) if heldout else None,
        "finalHeldOutRmsCode": float(np.sqrt(np.mean(final_heldout ** 2))) if heldout else None,
        "finalHeldOutSmoothRmsCode": (float(np.sqrt(np.mean(final_heldout_smooth ** 2)))
                                       if final_heldout_smooth is not None else None),
        "finalHeldOutSharpRmsCode": (float(np.sqrt(np.mean(final_heldout_sharp ** 2)))
                                      if final_heldout_sharp is not None else None),
        "initialHeldOutPoseRmsCode": (float(np.sqrt(np.mean(initial_whole_pose ** 2)))
                                      if heldout_pose_ids else None),
        "finalHeldOutPoseRmsCode": (float(np.sqrt(np.mean(final_whole_pose ** 2)))
                                    if heldout_pose_ids else None),
        "finalHeldOutPoseReferencePoseRmsCode": (float(np.sqrt(np.mean(final_whole_pose_truth ** 2)))
                                                 if heldout_pose_ids else None),
        "heldOutPoseLocalRefinements": heldout_pose_refinements,
        "parameterError": (fitted_parameters - truth_parameters).tolist(),
        "initialOverlayGridError": initial_overlay,
        "finalOverlayGridError": final_overlay,
        "finalTrainingOverlayGridError": select_overlay_poses(final_overlay, training_pose_ids),
        "finalHeldOutPoseOverlayGridError": select_overlay_poses(final_overlay, heldout_pose_ids),
        "finalIntrinsicsOnlyOverlayGridError": intrinsics_only_overlay,
        "finalPoseOnlyOverlayGridError": pose_only_overlay,
        "scoredSamples": int(final_residual.size),
        "heldOutSamples": int(final_heldout.size) if heldout else 0,
        "boundaryBandPx": int(boundary_band_px),
        "evaluations": (int(native_report["numResidualEvaluations"]) if native_report is not None else
                        likelihood_evaluations + objective.calls if loss_model == "ggd" else objective.calls),
        "elapsedSeconds": time.perf_counter() - started,
        "optimizerStatus": result.message,
        "history": history,
    }
    if pose_reference_type == "synthetic-truth":
        report["truthCameraParameters"] = truth_parameters
        report["truthPoseParameters"] = pose_payload(truth_poses)
        report["finalHeldOutPoseTruthPoseRmsCode"] = report["finalHeldOutPoseReferencePoseRmsCode"]
    (output_dir / "fit.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def fit_image_pyramid(directory, output_dir, factors=(4, 2, 1), *, progress=None,
                      bands=(1, 2, 3, 4, 5, 6), stride=4, max_nfev=24,
                      initial_intrinsics=None, fit_poses=False,
                      intrinsics_prior_sigma=None, intrinsics_prior_weight_code=0.0,
                      training_poses=None, include_sharp=False, boundary_band_px=0,
                      local_boundary_weight_code_per_px=0.0,
                      screen_boundary_weight_code_per_px=0.0, sigma_override=None,
                      view_response_model=None, edge_response_model=None,
                      local_angle_response_model=None,
                      loss_model="least-squares", evaluate_holdout_local=True,
                      pose_prior_sigma=None, pose_prior_weight_code=0.0,
                      optimizer_backend="scipy", num_threads=0,
                      ggd_likelihood_backend="auto", holdout_exposure_iso=None):
    """Run spatially antialiased coarse-to-fine fits and return the full-res fit."""
    directory, output_dir = Path(directory).resolve(), Path(output_dir).resolve()
    factors = tuple(int(value) for value in factors)
    if (len(factors) < 2 or factors[-1] != 1 or
            any(value < 1 for value in factors) or
            any(left <= right for left, right in zip(factors, factors[1:]))):
        raise ValueError("Image-pyramid factors must descend strictly and end in 1.")
    base_manifest = json.loads((directory / "dataset.json").read_text())
    base_width, base_height = map(int, base_manifest["camera"]["imageSize"])
    base_matrix = np.asarray(base_manifest["camera"]["initialCameraMatrix"], dtype=np.float64)
    base_parameters = (np.asarray(initial_intrinsics, dtype=np.float64) if initial_intrinsics is not None
                       else np.array([base_matrix[0, 0], base_matrix[1, 1],
                                      base_matrix[0, 2], base_matrix[1, 2]]))
    if base_parameters.shape != (4,):
        raise ValueError("Initial pyramid intrinsics must contain fx, fy, cx, cy.")
    started = time.perf_counter()
    previous_report = None
    previous_size = None
    stage_summaries = []
    first_report = None
    output_dir.mkdir(parents=True, exist_ok=True)
    for stage_index, factor in enumerate(factors):
        if factor == 1:
            level_dataset = directory
            level_manifest = base_manifest
        else:
            level_dataset = output_dir / f"pyramid-dataset-{factor}x"
            level_manifest = build_pyramid_dataset(directory, level_dataset, factor)
        level_width, level_height = map(int, level_manifest["camera"]["imageSize"])
        scale_x, scale_y = level_width / base_width, level_height / base_height
        if previous_report is None:
            full_parameters = base_parameters
            initial_pose_override = None
        else:
            previous_size_width, previous_size_height = previous_size
            full_parameters = np.asarray(scaled_camera_parameters(
                previous_report["fittedCameraParameters"],
                base_width / previous_size_width,
                base_height / previous_size_height), dtype=np.float64)
            initial_pose_override = (previous_report["fittedPoseParameters"]
                                     if fit_poses else None)
        level_initial = scaled_camera_parameters(full_parameters, scale_x, scale_y)
        level_prior = (None if intrinsics_prior_sigma is None else
                       np.asarray(intrinsics_prior_sigma, dtype=np.float64) *
                       np.asarray([scale_x, scale_y, scale_x, scale_y]))
        level_sigma = sigma_override
        if level_sigma is not None:
            level_sigma = float(np.sqrt(
                float(sigma_override) ** 2 * scale_x * scale_y +
                ((1.0 - scale_x ** 2) + (1.0 - scale_y ** 2)) / 24.0))
        level_edge_model = edge_response_model
        if edge_response_model is not None and factor != 1:
            level_edge_model = json.loads(json.dumps(edge_response_model))
            level_edge_model["cameraImageSize"] = [level_width, level_height]
            distance_scale = float(np.sqrt(scale_x * scale_y))
            for key in ("distanceBinEdgesPx", "fitDistanceBinsPx"):
                if key in level_edge_model:
                    level_edge_model[key] = [float(value) * distance_scale
                                             for value in level_edge_model[key]]
        level_weight_scale = 1.0 / float(np.sqrt(scale_x * scale_y))
        level_loss = loss_model if factor == 1 else "least-squares"
        # At coarser camera levels, antialiasing removes the finest displayed
        # texture bands. Introduce those bands gradually so the pyramid does
        # not optimize against aliased or nearly textureless measurements.
        level_band_count = max(1, int(np.ceil(len(bands) / factor)))
        level_bands = tuple(bands[:level_band_count])
        level_include_sharp = bool(include_sharp and factor == 1)
        stage_dir = output_dir if factor == 1 else output_dir / f"pyramid-{factor}x"
        report = fit(
            level_dataset, stage_dir, bands=level_bands, stride=stride, max_nfev=max_nfev,
            initial_override=level_initial, fit_poses=fit_poses,
            initial_pose_override=initial_pose_override,
            intrinsics_prior_sigma=level_prior,
            intrinsics_prior_weight_code=intrinsics_prior_weight_code,
            training_poses=training_poses, include_sharp=level_include_sharp,
            evaluate_holdout_local=(evaluate_holdout_local and stage_index == len(factors) - 1),
            boundary_band_px=max(0, int(round(boundary_band_px * scale_x))),
            local_boundary_weight_code_per_px=local_boundary_weight_code_per_px * level_weight_scale,
            screen_boundary_weight_code_per_px=screen_boundary_weight_code_per_px * level_weight_scale,
            sigma_override=level_sigma, view_response_model=view_response_model,
            edge_response_model=level_edge_model, loss_model=level_loss,
            local_angle_response_model=local_angle_response_model,
            pose_prior_sigma=pose_prior_sigma,
            pose_prior_weight_code=pose_prior_weight_code,
            optimizer_backend=optimizer_backend, num_threads=num_threads,
            ggd_likelihood_backend=ggd_likelihood_backend,
            holdout_exposure_iso=holdout_exposure_iso,
            require_exposure_holdout=(stage_index == len(factors) - 1))
        relative_fit_path = str((stage_dir / "fit.json").relative_to(output_dir))
        summary = {"factor": factor, "scaleX": scale_x, "scaleY": scale_y,
                   "cameraImageSize": [level_width, level_height],
                   "fitPath": relative_fit_path, "lossModel": level_loss,
                   "bands": list(level_bands), "includeSharp": level_include_sharp,
                   "trainingRmsCode": report["finalRmsCode"],
                   "heldOutTextureRmsCode": report["finalHeldOutRmsCode"],
                   "heldOutPoseRmsCode": report["finalHeldOutPoseRmsCode"],
                   "gridRmsPxAtLevel": report["finalOverlayGridError"]["pooledRmsPx"],
                   "elapsedSeconds": report["elapsedSeconds"]}
        stage_summaries.append(summary)
        if first_report is None:
            first_report = report
        if progress is not None:
            progress(summary)
        previous_report = report
        previous_size = (level_width, level_height)
    final_report = previous_report
    final_report["strategy"] = "image-pyramid"
    final_report["imagePyramid"] = {
        "factors": list(factors), "stages": stage_summaries,
        "resampling": "OpenCV INTER_AREA for measured frames and burst averages; masks use nearest neighbor",
        "coarseLossModel": "least-squares" if loss_model == "ggd" else loss_model,
        "finalLossModel": loss_model,
        "pipelineElapsedSeconds": time.perf_counter() - started,
    }
    final_report["pipelineInitialHeldOutRmsCode"] = first_report["initialHeldOutRmsCode"]
    final_report["pipelineInitialHeldOutPoseRmsCode"] = first_report["initialHeldOutPoseRmsCode"]
    first_scale = float(np.sqrt(stage_summaries[0]["scaleX"] * stage_summaries[0]["scaleY"]))
    first_overlay = json.loads(json.dumps(first_report["initialOverlayGridError"]))
    first_overlay["pooledRmsPx"] /= first_scale
    first_overlay["worstPoseRmsPx"] /= first_scale
    for row in first_overlay.get("poses", []):
        row["rmsPx"] /= first_scale
    final_report["pipelineInitialOverlayGridError"] = first_overlay
    final_report["pipelineElapsedSeconds"] = final_report["imagePyramid"]["pipelineElapsedSeconds"]
    (output_dir / "fit.json").write_text(json.dumps(final_report, indent=2) + "\n")
    return final_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bands", type=int, nargs="+", default=[1, 2, 3, 4, 5, 6])
    parser.add_argument("--stride", type=int, default=4)
    parser.add_argument("--boundary-band-px", type=int, default=0,
                        help="Dilate the fixed scoring mask to include this many pixels around its boundary.")
    parser.add_argument("--local-boundary-weight-code-per-px", type=float, default=0.0,
                        help="Weight image-derived screen-outline distance during held-out local pose refinement.")
    parser.add_argument("--screen-boundary-weight-code-per-px", type=float, default=0.0,
                        help="Fit the observed screen outline as a separate signed-distance term in the shared training objective.")
    parser.add_argument("--max-nfev", type=int, default=24)
    parser.add_argument("--sigma-px", type=float,
                        help="Override fixed renderer blur sigma in base camera pixels for a controlled sweep.")
    parser.add_argument("--view-response-model", type=Path,
                        help="Apply a cross-pose view-angle photometric response evaluation JSON.")
    parser.add_argument("--view-response-model-name", default="gain0_offset1",
                        help="Model key inside --view-response-model (default: gain0_offset1).")
    parser.add_argument("--local-angle-response-model", type=Path,
                        help="Apply a fitted monitor-local-angle-response/v1 model.")
    parser.add_argument("--edge-response-report", type=Path,
                        help="Apply a cross-validated distance-to-panel-edge response report.")
    parser.add_argument("--skip-heldout-local", action="store_true",
                        help="Skip separate per-pose held-out refinement; retain global held-out metrics.")
    parser.add_argument("--initial-intrinsics", type=float, nargs=4,
                        metavar=("FX", "FY", "CX", "CY"))
    parser.add_argument("--initial-radius-mm", type=float,
                        help="Starting curved-monitor radius. Only used with a radius prior.")
    parser.add_argument("--radius-prior-mean-mm", type=float, default=3800.0,
                        help="Gaussian prior mean for Ceres monitor-radius fitting.")
    parser.add_argument("--radius-prior-sigma-mm", type=float,
                        help="Enable joint Ceres radius fitting with this Gaussian prior sigma.")
    parser.add_argument("--radius-prior-weight-code", type=float, default=1.0,
                        help="Prior strength in image-code RMS per prior sigma (default: 1).")
    strategy = parser.add_mutually_exclusive_group()
    strategy.add_argument("--image-pyramid", action="store_true",
                          help="Fit antialiased spatial image levels coarse to fine, then finish at full resolution.")
    strategy.add_argument("--coarse-to-fine", action="store_true",
                          help="Fit band 1 first, then initialize the selected-band fit from it.")
    strategy.add_argument("--progressive", action="store_true",
                          help="Fit broad smooth, overlapping smooth, all smooth, then sharp detail.")
    parser.add_argument("--include-sharp", action="store_true",
                        help="Include sharp variants 1 and 2 in a direct or final coarse-to-fine fit.")
    parser.add_argument("--train-texture-variant", choices=("texture-01", "texture-02"),
                        help="Train on this texture variant plus boundary fields, and score the other variant within every pose.")
    parser.add_argument("--pyramid-factors", type=int, nargs="+", default=[4, 2, 1],
                        help="Descending camera-image scale factors for --image-pyramid (default: 4 2 1).")
    parser.add_argument("--loss-model", choices=("least-squares", "ggd"), default="least-squares",
                        help="Fit with code residual least squares or a profile-matched conditional GGD likelihood.")
    parser.add_argument("--ggd-likelihood-backend", choices=("auto", "python", "cpp"),
                        default="auto",
                        help="Conditional GGD likelihood kernel. Auto uses the native C++ kernel when built and otherwise falls back to Python.")
    parser.add_argument("--optimizer-backend", choices=("auto", "scipy", "cpp"), default="auto",
                        help="Solver backend. Auto prefers native Ceres for supported least-squares fits and falls back to SciPy when unavailable or unsupported.")
    parser.add_argument("--optimizer-threads", type=int, default=0,
                        help="Ceres worker threads (0 selects a count based on training captures).")
    parser.add_argument("--fit-poses", action="store_true",
                        help="Fit per-pose extrinsics along with shared intrinsics.")
    parser.add_argument("--intrinsics-prior-sigma", type=float, nargs=4,
                        metavar=("FX", "FY", "CX", "CY"),
                        help="Marker intrinsics standard deviations in pixel units.")
    parser.add_argument("--intrinsics-prior-weight-code", type=float, default=0.0,
                        help="Regularization strength expressed as image-code RMS per prior sigma.")
    parser.add_argument("--pose-prior-sigma", type=float, nargs=6,
                        metavar=("RX", "RY", "RZ", "TX", "TY", "TZ"),
                        help="Marker pose standard deviations: rotation-vector radians, then translation mm.")
    parser.add_argument("--pose-prior-weight-code", type=float, default=0.0,
                        help="Pose regularization strength in image-code RMS per prior sigma.")
    parser.add_argument("--train-poses", type=int, nargs="+",
                        help="Fit only these pose IDs; score every other complete pose as held out.")
    parser.add_argument("--holdout-exposure-iso", type=int, nargs=2,
                        metavar=("EXPOSURE_NS", "ISO"),
                        help="Exclude this applied exposure/ISO pair from fitting and score it separately.")
    args = parser.parse_args()
    if args.train_texture_variant and (args.image_pyramid or args.coarse_to_fine or args.progressive):
        parser.error("--train-texture-variant currently requires a direct fit without staged fitting flags.")
    if args.view_response_model is not None:
        try:
            from .monitor_view_response import load_response_model
        except ImportError:
            from monitor_view_response import load_response_model
        try:
            view_response_model = load_response_model(args.view_response_model,
                                                      args.view_response_model_name)
        except (ValueError, KeyError, OSError, json.JSONDecodeError) as error:
            parser.error(str(error))
    else:
        view_response_model = None
    if args.local_angle_response_model is not None:
        try:
            local_angle_response_model = json.loads(
                args.local_angle_response_model.read_text())
            if local_angle_response_model.get("schema") != "monitor-local-angle-response/v1":
                raise ValueError("Unsupported local-angle response model schema.")
        except (ValueError, OSError, json.JSONDecodeError) as error:
            parser.error(str(error))
    else:
        local_angle_response_model = None
    if args.edge_response_report is not None:
        try:
            from .monitor_edge_response import load_edge_response_model
        except ImportError:
            from monitor_edge_response import load_edge_response_model
        try:
            edge_response_model = load_edge_response_model(
                json.loads(args.edge_response_report.read_text()))
        except (ValueError, KeyError, OSError, json.JSONDecodeError) as error:
            parser.error(str(error))
    else:
        edge_response_model = None
    if (args.stride < 1 or args.max_nfev < 1 or args.boundary_band_px < 0
            or not np.isfinite(args.local_boundary_weight_code_per_px)
            or args.local_boundary_weight_code_per_px < 0
            or not np.isfinite(args.screen_boundary_weight_code_per_px)
            or args.screen_boundary_weight_code_per_px < 0
            or not np.isfinite(args.pose_prior_weight_code)
            or args.pose_prior_weight_code < 0
            or (args.sigma_px is not None and
                (not np.isfinite(args.sigma_px) or args.sigma_px < 0))
            or any(b not in range(1, 7) for b in args.bands)):
        parser.error("stride and max-nfev must be positive, boundary settings nonnegative, and bands must be 1–6")
    if (args.radius_prior_sigma_mm is not None and
            (not np.isfinite(args.radius_prior_sigma_mm) or args.radius_prior_sigma_mm <= 0 or
             not np.isfinite(args.radius_prior_mean_mm) or args.radius_prior_mean_mm <= 0 or
             not np.isfinite(args.radius_prior_weight_code) or args.radius_prior_weight_code <= 0)):
        parser.error("Radius prior mean, sigma, and weight must be positive and finite.")
    if args.radius_prior_sigma_mm is None and args.initial_radius_mm is not None:
        parser.error("--initial-radius-mm requires --radius-prior-sigma-mm.")
    if args.radius_prior_sigma_mm is not None and (args.image_pyramid or args.progressive or
                                                    args.coarse_to_fine):
        parser.error("Radius-prior fitting currently runs as one joint Ceres stage; remove staged fitting flags.")
    if args.pose_prior_weight_code and args.pose_prior_sigma is None:
        parser.error("--pose-prior-weight-code requires --pose-prior-sigma with six values")
    if args.pose_prior_weight_code and not args.fit_poses:
        parser.error("A marker pose prior requires --fit-poses")
    if args.image_pyramid and (len(args.pyramid_factors) < 2 or
            args.pyramid_factors[-1] != 1 or
            any(factor < 1 for factor in args.pyramid_factors) or
            any(left <= right for left, right in zip(args.pyramid_factors,
                                                       args.pyramid_factors[1:]))):
        parser.error("--pyramid-factors must descend strictly and end in 1")
    if args.image_pyramid:
        def report_pyramid_stage(summary):
            print(json.dumps({"stage": f"image {summary['factor']}x",
                              "factor": summary["factor"],
                              "cameraImageSize": summary["cameraImageSize"],
                              "trainingRmsCode": summary["trainingRmsCode"],
                              "heldOutTextureRmsCode": summary["heldOutTextureRmsCode"],
                              "heldOutPoseRmsCode": summary["heldOutPoseRmsCode"],
                              "gridRmsPxAtLevel": summary["gridRmsPxAtLevel"],
                              "elapsedSeconds": summary["elapsedSeconds"]}), flush=True)
        report = fit_image_pyramid(
            args.dataset, args.output, args.pyramid_factors, progress=report_pyramid_stage,
            bands=args.bands, stride=args.stride, max_nfev=args.max_nfev,
            initial_intrinsics=args.initial_intrinsics, fit_poses=args.fit_poses,
            intrinsics_prior_sigma=args.intrinsics_prior_sigma,
            intrinsics_prior_weight_code=args.intrinsics_prior_weight_code,
            training_poses=args.train_poses, include_sharp=args.include_sharp,
            boundary_band_px=args.boundary_band_px,
            local_boundary_weight_code_per_px=args.local_boundary_weight_code_per_px,
            screen_boundary_weight_code_per_px=args.screen_boundary_weight_code_per_px,
            sigma_override=args.sigma_px, view_response_model=view_response_model,
            local_angle_response_model=local_angle_response_model,
            edge_response_model=edge_response_model, loss_model=args.loss_model,
            evaluate_holdout_local=not args.skip_heldout_local,
            pose_prior_sigma=args.pose_prior_sigma,
            pose_prior_weight_code=args.pose_prior_weight_code,
            optimizer_backend=args.optimizer_backend,
            num_threads=args.optimizer_threads,
            ggd_likelihood_backend=args.ggd_likelihood_backend,
            holdout_exposure_iso=args.holdout_exposure_iso)
    elif args.progressive:
        if sorted(set(args.bands)) != [1, 2, 3, 4, 5, 6]:
            parser.error("Progressive fitting requires all six bands.")
        stages = (("broad smooth", (1,), False),
                  ("overlapping smooth", (1, 2, 3), False),
                  ("all smooth", (1, 2, 3, 4, 5, 6), False),
                  ("sharp detail", (1, 2, 3, 4, 5, 6), True))
        stage_reports = []
        previous = None
        for index, (name, bands, sharp) in enumerate(stages):
            stage_output = (args.output if index == len(stages) - 1 else
                            args.output / f"stage-{index + 1:02d}-{name.replace(' ', '-')}")
            current = fit(args.dataset, stage_output, bands=bands, stride=args.stride,
                          max_nfev=args.max_nfev,
                          initial_override=(args.initial_intrinsics if previous is None else
                                            previous["fittedCameraParameters"]),
                          fit_poses=args.fit_poses,
                          initial_pose_override=(previous["fittedPoseParameters"]
                                                 if previous is not None and args.fit_poses else None),
                          intrinsics_prior_sigma=args.intrinsics_prior_sigma,
                          intrinsics_prior_weight_code=args.intrinsics_prior_weight_code,
                          training_poses=args.train_poses, include_sharp=sharp,
                          boundary_band_px=args.boundary_band_px,
                          local_boundary_weight_code_per_px=args.local_boundary_weight_code_per_px,
                          screen_boundary_weight_code_per_px=args.screen_boundary_weight_code_per_px,
                          sigma_override=args.sigma_px,
                          view_response_model=view_response_model,
                          local_angle_response_model=local_angle_response_model,
                          edge_response_model=edge_response_model,
                          loss_model=args.loss_model,
                          pose_prior_sigma=args.pose_prior_sigma,
                          pose_prior_weight_code=args.pose_prior_weight_code,
                          optimizer_backend=args.optimizer_backend,
                          num_threads=args.optimizer_threads,
                          ggd_likelihood_backend=args.ggd_likelihood_backend,
                          holdout_exposure_iso=args.holdout_exposure_iso,
                          require_exposure_holdout=(index == len(stages) - 1),
                          evaluate_holdout_local=(index == len(stages) - 1 and
                                                  not args.skip_heldout_local))
            stage_reports.append({"name": name, "bands": list(bands), "includeSharp": sharp,
                                  "fitPath": str((stage_output / "fit.json").relative_to(args.output)),
                                  "initialRmsCode": current["initialRmsCode"],
                                  "finalRmsCode": current["finalRmsCode"],
                                  "finalHeldOutSmoothRmsCode": current["finalHeldOutSmoothRmsCode"],
                                  "finalHeldOutSharpRmsCode": current["finalHeldOutSharpRmsCode"],
                                  "finalHeldOutPoseRmsCode": current["finalHeldOutPoseRmsCode"],
                                  "elapsedSeconds": current["elapsedSeconds"]})
            print(json.dumps({"stage": name, "stageIndex": index + 1,
                              "stagesTotal": len(stages),
                              "trainingRmsCode": current["finalRmsCode"],
                              "heldOutSmoothRmsCode": current["finalHeldOutSmoothRmsCode"],
                              "heldOutSharpRmsCode": current["finalHeldOutSharpRmsCode"],
                              "heldOutPoseRmsCode": current["finalHeldOutPoseRmsCode"],
                              "elapsedSeconds": current["elapsedSeconds"]}), flush=True)
            previous = current
        report = previous
        report["strategy"] = "progressive"
        report["stages"] = stage_reports
        first = json.loads((args.output / stage_reports[0]["fitPath"]).read_text())
        report["pipelineInitialHeldOutRmsCode"] = first["initialHeldOutRmsCode"]
        report["pipelineInitialHeldOutPoseRmsCode"] = first["initialHeldOutPoseRmsCode"]
        report["pipelineInitialOverlayGridError"] = first["initialOverlayGridError"]
        report["pipelineElapsedSeconds"] = sum(stage["elapsedSeconds"] for stage in stage_reports)
        (args.output / "fit.json").write_text(json.dumps(report, indent=2) + "\n")
    elif args.coarse_to_fine:
        coarse = fit(args.dataset, args.output / "coarse-stage", (1,), args.stride,
                     args.max_nfev, args.initial_intrinsics, args.fit_poses,
                     intrinsics_prior_sigma=args.intrinsics_prior_sigma,
                     intrinsics_prior_weight_code=args.intrinsics_prior_weight_code,
                     training_poses=args.train_poses,
                     evaluate_holdout_local=False,
                     boundary_band_px=args.boundary_band_px,
                     local_boundary_weight_code_per_px=args.local_boundary_weight_code_per_px,
                     screen_boundary_weight_code_per_px=args.screen_boundary_weight_code_per_px,
                     sigma_override=args.sigma_px,
                     view_response_model=view_response_model,
                     local_angle_response_model=local_angle_response_model,
                     edge_response_model=edge_response_model,
                     loss_model=args.loss_model,
                     pose_prior_sigma=args.pose_prior_sigma,
                     pose_prior_weight_code=args.pose_prior_weight_code,
                     initial_radius_mm=args.initial_radius_mm,
                     radius_prior_mean_mm=args.radius_prior_mean_mm,
                     radius_prior_sigma_mm=args.radius_prior_sigma_mm,
                     radius_prior_weight_code=args.radius_prior_weight_code,
                     optimizer_backend=args.optimizer_backend,
                     num_threads=args.optimizer_threads,
                     ggd_likelihood_backend=args.ggd_likelihood_backend,
                     holdout_exposure_iso=args.holdout_exposure_iso,
                     require_exposure_holdout=False)
        report = fit(args.dataset, args.output, args.bands, args.stride, args.max_nfev,
                     coarse["fittedCameraParameters"], args.fit_poses,
                     coarse["fittedPoseParameters"] if args.fit_poses else None,
                     args.intrinsics_prior_sigma, args.intrinsics_prior_weight_code,
                     args.train_poses, args.include_sharp,
                     boundary_band_px=args.boundary_band_px,
                     local_boundary_weight_code_per_px=args.local_boundary_weight_code_per_px,
                     screen_boundary_weight_code_per_px=args.screen_boundary_weight_code_per_px,
                     sigma_override=args.sigma_px,
                     view_response_model=view_response_model,
                     local_angle_response_model=local_angle_response_model,
                     edge_response_model=edge_response_model,
                     loss_model=args.loss_model,
                     pose_prior_sigma=args.pose_prior_sigma,
                     pose_prior_weight_code=args.pose_prior_weight_code,
                     initial_radius_mm=args.initial_radius_mm,
                     radius_prior_mean_mm=args.radius_prior_mean_mm,
                     radius_prior_sigma_mm=args.radius_prior_sigma_mm,
                     radius_prior_weight_code=args.radius_prior_weight_code,
                     optimizer_backend=args.optimizer_backend,
                     num_threads=args.optimizer_threads,
                     ggd_likelihood_backend=args.ggd_likelihood_backend,
                     holdout_exposure_iso=args.holdout_exposure_iso,
                     evaluate_holdout_local=not args.skip_heldout_local)
        report["strategy"] = "coarse-to-fine"
        report["coarseStage"] = {key: coarse[key] for key in (
            "initialRmsCode", "finalRmsCode", "initialHeldOutRmsCode",
            "finalHeldOutRmsCode", "initialHeldOutPoseRmsCode", "finalHeldOutPoseRmsCode",
            "initialOverlayGridError", "finalOverlayGridError",
            "fittedCameraParameters", "fittedPoseParameters", "evaluations", "elapsedSeconds")}
        report["pipelineInitialHeldOutRmsCode"] = coarse["initialHeldOutRmsCode"]
        report["pipelineInitialHeldOutPoseRmsCode"] = coarse["initialHeldOutPoseRmsCode"]
        report["pipelineInitialOverlayGridError"] = coarse["initialOverlayGridError"]
        report["pipelineElapsedSeconds"] = coarse["elapsedSeconds"] + report["elapsedSeconds"]
        (args.output / "fit.json").write_text(json.dumps(report, indent=2) + "\n")
    else:
        report = fit(args.dataset, args.output, args.bands, args.stride, args.max_nfev,
                     args.initial_intrinsics, args.fit_poses,
                     intrinsics_prior_sigma=args.intrinsics_prior_sigma,
                     intrinsics_prior_weight_code=args.intrinsics_prior_weight_code,
                     training_poses=args.train_poses, include_sharp=args.include_sharp,
                     train_texture_variant=args.train_texture_variant,
                     boundary_band_px=args.boundary_band_px,
                     local_boundary_weight_code_per_px=args.local_boundary_weight_code_per_px,
                     screen_boundary_weight_code_per_px=args.screen_boundary_weight_code_per_px,
                     sigma_override=args.sigma_px,
                     view_response_model=view_response_model,
                     local_angle_response_model=local_angle_response_model,
                     edge_response_model=edge_response_model,
                     loss_model=args.loss_model,
                     pose_prior_sigma=args.pose_prior_sigma,
                     pose_prior_weight_code=args.pose_prior_weight_code,
                     initial_radius_mm=args.initial_radius_mm,
                     radius_prior_mean_mm=args.radius_prior_mean_mm,
                     radius_prior_sigma_mm=args.radius_prior_sigma_mm,
                     radius_prior_weight_code=args.radius_prior_weight_code,
                     optimizer_backend=args.optimizer_backend,
                     num_threads=args.optimizer_threads,
                     ggd_likelihood_backend=args.ggd_likelihood_backend,
                     holdout_exposure_iso=args.holdout_exposure_iso,
                     evaluate_holdout_local=not args.skip_heldout_local)
    print(json.dumps({"fitPath": str((args.output / "fit.json").resolve()),
                      "strategy": report.get("strategy", "direct"),
                      "trainingPoses": report["trainingPoses"],
                      "heldOutPoses": report["heldOutPoses"],
                      "finalRmsCode": report["finalRmsCode"],
                      "finalHeldOutSmoothRmsCode": report["finalHeldOutSmoothRmsCode"],
                      "finalHeldOutSharpRmsCode": report["finalHeldOutSharpRmsCode"],
                      "finalHeldOutPoseRmsCode": report["finalHeldOutPoseRmsCode"],
                      "finalTrainingOverlayGridRmsPx": report["finalTrainingOverlayGridError"]["pooledRmsPx"],
                      "fittedDisplayRadiusMm": report["fittedDisplayRadiusMm"],
                      "monitorRadiusPrior": report["monitorRadiusPrior"],
                      "finalHeldOutPoseOverlayGridRmsPx": (
                          report["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"]
                          if report["finalHeldOutPoseOverlayGridError"] else None),
                      "lossModel": report["lossModel"],
                      "renderSigmaPx": report["renderSigmaPx"],
                      "renderFwhmPx": report["renderFwhmPx"],
                      "finalTrainingNllNatsPerFrameObservation":
                          report["finalTrainingNllNatsPerFrameObservation"],
                      "finalHeldOutNllNatsPerFrameObservation":
                          report["finalHeldOutNllNatsPerFrameObservation"],
                      "initialScreenBoundaryRmsPx": report["initialScreenBoundaryRmsPx"],
                      "finalScreenBoundaryRmsPx": report["finalScreenBoundaryRmsPx"],
                      "elapsedSeconds": report.get("pipelineElapsedSeconds", report["elapsedSeconds"])}))


if __name__ == "__main__":
    main()
