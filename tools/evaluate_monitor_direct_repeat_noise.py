#!/usr/bin/env python3
"""Estimate burst noise and normalized direct-fit error for a held-out texture split.

This diagnostic uses the prepared per-capture bursts. It learns the GGD noise
table from training captures only, then scores the fit's held-out captures
against their robust burst averages. Because the available session has no
same-target repeat captures, its reference-noise correction is provisional
and based on temporal effective sample count within each H.264 burst.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import cv2
import numpy as np
from scipy.special import gammaln

try:
    from .fit_synthetic_monitor_alignment import camera_matrix, _local_angle_model_for_row
    from .monitor_photometric_models import (
        _fit_ggd_cells, noise_feature_bins, render_monitor_target,
    )
    from .monitor_view_response import local_surface_view_angles
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:  # pragma: no cover
    from fit_synthetic_monitor_alignment import camera_matrix, _local_angle_model_for_row
    from monitor_photometric_models import _fit_ggd_cells, noise_feature_bins, render_monitor_target
    from monitor_view_response import local_surface_view_angles
    from synthetic_monitor_geometry import camera_to_display_map


def _read_json(path: Path):
    return json.loads(path.read_text())


def _noise_source_report(report, report_path: Path):
    """Follow fixed-noise references to the report that actually fitted the GGD."""
    current, current_path = report, report_path.resolve()
    visited = set()
    while current.get("fixedNoiseModel"):
        if current_path in visited:
            raise ValueError("Fixed-noise report chain contains a cycle.")
        visited.add(current_path)
        next_path = Path(current["fixedNoiseModel"]).resolve()
        if next_path in visited:
            raise ValueError("Fixed-noise report chain contains a cycle.")
        if not next_path.is_file():
            raise ValueError(f"Fixed-noise source report is missing: {next_path}")
        current_path = next_path
        current = _read_json(current_path)
    return current, current_path


def _capture_key(row):
    return f"{row['captureId']}::{row['targetPatternId']}"


def _sample_capture(row, dataset_root, prediction, prediction_gx, prediction_gy,
                    map_x, map_y, map_valid, display_size, stride, maximum_pixels, rng,
                    max_gradient_code_per_pixel=None, support_prediction=None,
                    support_gx=None, support_gy=None):
    burst_path = Path(row["burstPath"])
    if not burst_path.is_absolute():
        burst_path = dataset_root / burst_path
    with np.load(burst_path) as data:
        stack = np.asarray(data["frames"], dtype=np.float32)
        mean = np.asarray(data["robustMean"], dtype=np.float32)
    mask_path = Path(row["scoringMaskPath"])
    if not mask_path.is_absolute():
        mask_path = dataset_root / mask_path
    mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
    if mask is None or stack.shape[1:] != prediction.shape or mean.shape != prediction.shape:
        raise ValueError(f"Invalid burst, mean, or scoring mask for {_capture_key(row)}")
    mask = mask > 0
    mask[:1] = mask[-1:] = False
    mask[:, :1] = mask[:, -1:] = False
    # Paired renderers share support and noise bins from one frozen reference.
    support_prediction = prediction if support_prediction is None else support_prediction
    support_gx = prediction_gx if support_gx is None else support_gx
    support_gy = prediction_gy if support_gy is None else support_gy
    if (support_prediction.shape != prediction.shape or support_gx.shape != prediction.shape
            or support_gy.shape != prediction.shape):
        raise ValueError(f"Reference support render shape mismatch for {_capture_key(row)}")
    support = (mask & map_valid & np.all((stack > 0) & (stack < 255), axis=0)
               & (support_prediction > 4) & (support_prediction < 250))
    if max_gradient_code_per_pixel is not None:
        gradient_magnitude = np.hypot(support_gx * 255.0, support_gy * 255.0)
        support &= gradient_magnitude <= float(max_gradient_code_per_pixel)
    sampled_support = support[::stride, ::stride]
    ys, xs = np.nonzero(sampled_support)
    if not len(xs):
        return None
    if len(xs) > maximum_pixels:
        chosen = rng.choice(len(xs), maximum_pixels, replace=False)
        ys, xs = ys[chosen], xs[chosen]
    px, py = xs * stride, ys * stride
    features = noise_feature_bins(support_prediction[::stride, ::stride],
                                  support_gx[::stride, ::stride],
                                  support_gy[::stride, ::stride])
    features = features[ys, xs].astype(np.int32)
    screen_x = map_x[py, px] / max(float(display_size[0] - 1), 1.0)
    screen_y = map_y[py, px] / max(float(display_size[1] - 1), 1.0)
    regions = np.minimum(2, (screen_y * 3).astype(np.int32)) * 3
    regions += np.minimum(2, (screen_x * 3).astype(np.int32))
    values = stack[:, py, px]
    # Leave-one-frame-out temporal medians retain frame noise plus the small
    # uncertainty of the other-frame median, without learning image residuals.
    temporal_residuals = np.stack([
        values[i] - np.median(np.delete(values, i, axis=0), axis=0)
        for i in range(len(values))
    ]).astype(np.float32)
    return {
        "features": features,
        "residuals": temporal_residuals.reshape(-1),
        "repeatedFeatures": np.tile(features, (len(values), 1)),
        "values": values,
        "predicted": prediction[py, px].astype(np.float32),
        "referencePredicted": support_prediction[py, px].astype(np.float32),
        "predictedGx": prediction_gx[py, px].astype(np.float32),
        "predictedGy": prediction_gy[py, px].astype(np.float32),
        "mean": mean[py, px],
        "regions": regions,
        "imageX": (px / max(float(prediction.shape[1] - 1), 1.0)).astype(np.float32),
        "imageY": (py / max(float(prediction.shape[0] - 1), 1.0)).astype(np.float32),
        "pose": int(row["pose"]),
        "target": row["targetPatternId"],
    }


def _temporal_correlation(samples):
    max_frames = min((item["values"].shape[0] for item in samples), default=0)
    if max_frames < 3:
        return {"autocorrelation": [], "effectiveFrames": None}
    covariance = np.zeros(max_frames, dtype=np.float64)
    left_energy = np.zeros(max_frames, dtype=np.float64)
    right_energy = np.zeros(max_frames, dtype=np.float64)
    for item in samples:
        value = item["values"].astype(np.float64)
        value -= np.mean(value, axis=0, keepdims=True)
        for lag in range(max_frames):
            a, b = value[:max_frames-lag], value[lag:]
            covariance[lag] += np.sum(a * b)
            left_energy[lag] += np.sum(a * a)
            right_energy[lag] += np.sum(b * b)
    rho = covariance / np.sqrt(np.maximum(left_energy * right_energy, 1e-18))
    rho[0] = 1.0
    n = max_frames
    retained = []
    for first in range(1, n, 2):
        pair_sum = float(rho[first])
        if first + 1 < n:
            pair_sum += float(rho[first + 1])
        if pair_sum <= 0:
            break
        retained.extend(range(first, min(first + 2, n)))
    tau = 1.0 + 2.0 * sum((1.0-k/n) * float(rho[k]) for k in retained)
    n_eff = n / max(tau, 1.0)
    return {"autocorrelation": rho.tolist(), "retainedPositiveLags": retained,
            "effectiveFrames": float(np.clip(n_eff, 1.0, n))}


def _noise_std(alpha, beta):
    # GGD alpha is a scale parameter, not standard deviation.
    return alpha * np.exp(.5 * (gammaln(3.0 / beta) - gammaln(1.0 / beta)))


def _robust_affine(records):
    expected = np.concatenate([item["predicted"] for item in records]).astype(np.float64)
    observed = np.concatenate([item["mean"] for item in records]).astype(np.float64)
    design = np.column_stack((expected, np.ones_like(expected)))
    weights = np.ones(len(expected), dtype=np.float64)
    coefficients = np.linalg.lstsq(design, observed, rcond=None)[0]
    for _ in range(8):
        residual = observed - design @ coefficients
        scale = max(float(1.4826 * np.median(np.abs(residual - np.median(residual)))), .05)
        threshold = 1.5 * scale
        weights = np.minimum(1.0, threshold / np.maximum(np.abs(residual), 1e-12))
        weighted = design * np.sqrt(weights[:, None])
        target = observed * np.sqrt(weights)
        coefficients = np.linalg.lstsq(weighted, target, rcond=None)[0]
    return {"gain": float(coefficients[0]), "offsetCode": float(coefficients[1]),
            "calibrationSamples": int(len(expected))}


def _robust_bilinear_offset(records):
    expected = np.concatenate([item["predicted"] for item in records]).astype(np.float64)
    observed = np.concatenate([item["mean"] for item in records]).astype(np.float64)
    x = np.concatenate([item["imageX"] for item in records]).astype(np.float64)
    y = np.concatenate([item["imageY"] for item in records]).astype(np.float64)
    design = np.column_stack((np.ones_like(x), x, y, x * y))
    target = observed - expected
    weights = np.ones(len(target), dtype=np.float64)
    coefficients = np.linalg.lstsq(design, target, rcond=None)[0]
    for _ in range(8):
        residual = target - design @ coefficients
        scale = max(float(1.4826 * np.median(np.abs(residual - np.median(residual)))), .05)
        threshold = 1.5 * scale
        weights = np.minimum(1.0, threshold / np.maximum(np.abs(residual), 1e-12))
        weighted = design * np.sqrt(weights[:, None])
        coefficients = np.linalg.lstsq(weighted, target * np.sqrt(weights), rcond=None)[0]
    return {"offsetCoefficientsCode": coefficients.tolist(),
            "calibrationSamples": int(len(target))}


def _robust_bilinear_affine(records):
    expected = np.concatenate([item["predicted"] for item in records]).astype(np.float64)
    observed = np.concatenate([item["mean"] for item in records]).astype(np.float64)
    x = np.concatenate([item["imageX"] for item in records]).astype(np.float64)
    y = np.concatenate([item["imageY"] for item in records]).astype(np.float64)
    spatial = np.column_stack((np.ones_like(x), x, y, x * y))
    design = np.column_stack((spatial, spatial * expected[:, None]))
    target = observed
    weights = np.ones(len(target), dtype=np.float64)
    coefficients = np.linalg.lstsq(design, target, rcond=None)[0]
    for _ in range(8):
        residual = target - design @ coefficients
        scale = max(float(1.4826 * np.median(np.abs(residual - np.median(residual)))), .05)
        threshold = 1.5 * scale
        weights = np.minimum(1.0, threshold / np.maximum(np.abs(residual), 1e-12))
        weighted = design * np.sqrt(weights[:, None])
        coefficients = np.linalg.lstsq(weighted, target * np.sqrt(weights), rcond=None)[0]
    return {"affineFieldCoefficients": coefficients.tolist(),
            "calibrationSamples": int(len(target))}


def _normalized_residuals(item, residual, grid, effective_frames):
    features = item["features"]
    z_values = np.full(len(residual), np.nan, dtype=np.float64)
    for cell in np.unique(features, axis=0):
        params = grid[tuple(map(int, cell))]
        if not np.isfinite(params).all():
            continue
        mask = np.all(features == cell, axis=1)
        _, alpha, beta = map(float, params)
        sigma_single = float(_noise_std(alpha, beta)) / math.sqrt(
            1.0 + 1.0 / max(len(item["values"]) - 1, 1))
        sigma_reference = sigma_single / math.sqrt(effective_frames)
        if sigma_reference > 0 and np.isfinite(sigma_reference):
            z_values[mask] = residual[mask] / sigma_reference
    return z_values


def evaluate(dataset_dir: Path, fit_path: Path, local_angle_path: Path,
             output_path: Path, *, stride=8, maximum_pixels=1200, seed=20261206,
             fixed_noise_model: Path | None = None,
             max_gradient_code_per_pixel: float | None = None,
             reference_local_angle_path: Path | None = None,
             reference_dataset_path: Path | None = None):
    if reference_dataset_path is not None and reference_local_angle_path is None:
        raise ValueError("Reference shading requires --reference-local-angle-model.")
    dataset_dir = dataset_dir.resolve()
    manifest = _read_json(dataset_dir / "dataset.json")
    reference_manifest_path = ((reference_dataset_path / "dataset.json")
                               if reference_dataset_path and reference_dataset_path.is_dir()
                               else reference_dataset_path)
    reference_manifest = (_read_json(reference_manifest_path)
                          if reference_manifest_path else manifest)
    fit = _read_json(fit_path)
    angle_model = _read_json(local_angle_path)
    reference_angle_model = (_read_json(reference_local_angle_path)
                             if reference_local_angle_path else None)
    split = fit["withinPosePatternSplit"]
    train_keys = {key for values in split["trainingPatternIdsByPose"].values() for key in values}
    heldout_keys = {key for values in split["heldOutPatternIdsByPose"].values() for key in values}
    captures = manifest["captures"]
    if not train_keys or not heldout_keys:
        raise ValueError("The fit report does not contain a nonempty within-pose capture split.")
    if not train_keys.issubset({_capture_key(row) for row in captures}) or not heldout_keys.issubset(
            {_capture_key(row) for row in captures}):
        raise ValueError("Fit capture split IDs do not match the dataset manifest.")
    if reference_manifest_path:
        candidate_keys = {_capture_key(row) for row in captures}
        reference_keys = {_capture_key(row) for row in reference_manifest.get("captures", [])}
        if candidate_keys != reference_keys:
            raise ValueError("Reference and candidate manifests must contain the same capture keys.")

    fixed_report = _read_json(fixed_noise_model) if fixed_noise_model else None
    if fixed_report is not None:
        if reference_angle_model is not None:
            source_report, _ = _noise_source_report(fixed_report, fixed_noise_model)
            fixed_dataset = Path(source_report.get("dataset", "")).resolve()
            fixed_angle = Path(source_report.get("localAngleModel", "")).resolve()
            reference_dataset_file = (reference_manifest_path.resolve() if reference_manifest_path
                                      else (dataset_dir / "dataset.json").resolve())
            if fixed_dataset != reference_dataset_file:
                raise ValueError("Fixed noise model dataset must match the reference dataset manifest.")
            if fixed_angle != reference_local_angle_path.resolve():
                raise ValueError("Fixed noise model must be trained with the selected reference angle model.")
        grid = np.asarray(fixed_report["ggdConditioning"][
            "fittedMuAlphaBetaByIntensityXGradient"], dtype=object).astype(np.float64)
        grid[~np.isfinite(grid)] = np.nan
        if grid.shape != (6, 3, 3, 3):
            raise ValueError(f"Fixed GGD table has unexpected shape {grid.shape}.")
        selected_count = int(fixed_report["trainingGgdFitResidualCount"])

    size = tuple(manifest["camera"]["imageSize"])
    display = manifest["display"]
    camera = camera_matrix(fit["fittedCameraParameters"])
    distortion = np.asarray(manifest["camera"]["distortionOpenCV"], dtype=np.float64)
    radius = float(fit.get("fittedDisplayRadiusMm", display["radiusMm"]))
    display_size = tuple(display["pixels"])
    display_mm = tuple(display["physicalSizeMm"])
    sigma = float(fit["renderSigmaPx"])
    photometric = manifest.get("photometricModelsByProfile", {})
    reference_photometric = reference_manifest.get("photometricModelsByProfile", {})
    missing_profiles = sorted({row["processingProfileId"] for row in captures
                               if row["processingProfileId"] not in reference_photometric})
    if reference_angle_model is not None and missing_profiles:
        raise ValueError("Reference manifest lacks candidate processing profile(s): "
                         + ", ".join(missing_profiles))
    rng = np.random.default_rng(seed)
    maps = {}
    for pose in manifest["poses"]:
        pose_id = int(pose["id"])
        params = fit["fittedPoseParameters"][str(pose_id)]
        rvec = np.asarray(params["rotationVector"], dtype=np.float64)
        tvec = np.asarray(params["translationVector"], dtype=np.float64)
        map_x, map_y, valid = camera_to_display_map(
            camera, distortion, rvec, tvec, size, display_size, display_mm, radius,
            optical_layers=manifest.get("opticalLayers"))
        angle_x, angle_y, angle_valid = local_surface_view_angles(
            map_x, map_y, rvec, tvec, display_size, display_mm, radius)
        maps[pose_id] = (map_x, map_y, valid & angle_valid, angle_x, angle_y)

    training = []
    heldout = []
    errors = []
    for index, row in enumerate(captures):
        key = _capture_key(row)
        if key not in train_keys and key not in heldout_keys:
            continue
        try:
            target_path = Path(row["targetPath"])
            if not target_path.is_absolute():
                target_path = dataset_dir / target_path
            source = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
            if source is None:
                raise ValueError("missing target image")
            map_x, map_y, valid, angle_x, angle_y = maps[int(row["pose"])]
            profile = row["processingProfileId"]
            prediction = render_monitor_target(
                source, map_x, map_y, size, sigma_px=sigma,
                photometric_model=photometric.get(profile),
                local_angle_model=_local_angle_model_for_row(angle_model, row),
                angle_x=angle_x, angle_y=angle_y)
            prediction = np.asarray(prediction, dtype=np.float32)
            gx = cv2.Sobel(prediction, cv2.CV_32F, 1, 0, ksize=3, scale=1/8) / 255.0
            gy = cv2.Sobel(prediction, cv2.CV_32F, 0, 1, ksize=3, scale=1/8) / 255.0
            support_prediction, support_gx, support_gy = prediction, gx, gy
            if reference_angle_model is not None:
                support_prediction = render_monitor_target(
                    source, map_x, map_y, size, sigma_px=sigma,
                    photometric_model=reference_photometric.get(profile),
                    local_angle_model=_local_angle_model_for_row(reference_angle_model, row),
                    angle_x=angle_x, angle_y=angle_y)
                support_prediction = np.asarray(support_prediction, dtype=np.float32)
                support_gx = cv2.Sobel(support_prediction, cv2.CV_32F, 1, 0,
                                       ksize=3, scale=1/8) / 255.0
                support_gy = cv2.Sobel(support_prediction, cv2.CV_32F, 0, 1,
                                       ksize=3, scale=1/8) / 255.0
            sample = _sample_capture(row, dataset_dir, prediction, gx, gy,
                                     map_x, map_y, valid, display_size,
                                     stride, maximum_pixels, rng,
                                     max_gradient_code_per_pixel,
                                     support_prediction, support_gx, support_gy)
            if sample is None:
                raise ValueError("no pixels pass the fixed scoring and unclipped mask")
            sample["captureKey"] = key
            sample["processingProfileId"] = profile
            (training if key in train_keys else heldout).append(sample)
        except Exception as error:  # retain data-quality problems in report
            errors.append({"capture": key, "reason": str(error)})
        if (index + 1) % 100 == 0:
            print(f"Rendered captures {index+1}/{len(captures)}", flush=True)

    if len(training) < 10 or len(heldout) < 10:
        raise ValueError(f"Insufficient usable captures: train={len(training)} heldout={len(heldout)}")
    train_features = np.concatenate([item["repeatedFeatures"] for item in training])
    train_residuals = np.concatenate([item["residuals"] for item in training]).astype(np.float64)
    # Limit each feature cell to a seeded representative sample for a stable,
    # practical likelihood fit; all 64 poses remain represented in training.
    if fixed_report is None:
        cells, inverse = np.unique(train_features, axis=0, return_inverse=True)
        per_cell = 30000
        selected = []
        for cell_index in range(len(cells)):
            indices = np.flatnonzero(inverse == cell_index)
            if len(indices) > per_cell:
                indices = rng.choice(indices, per_cell, replace=False)
            selected.extend(indices.tolist())
        selected = np.asarray(selected, dtype=np.int64)
        selected_count = int(len(selected))
        grid = _fit_ggd_cells(train_features[selected], train_residuals[selected],
                              minimum=500, quantization_step=1.0)
    supported = np.isfinite(grid[..., 1]) & np.isfinite(grid[..., 2])
    if not supported.any():
        raise ValueError("No GGD conditioning cells have sufficient training support.")
    temporal = (_temporal_correlation(training) if fixed_report is None
                else fixed_report["referenceNoise"])
    n_eff = float(temporal["effectiveFrames"])
    per_capture = {}
    per_intensity = {}
    per_region = {}
    normalized_sq = raw_sq = noise_sq = 0.0
    raw_sum = normalized_sum = 0.0
    normalized_count = raw_count = 0
    normalized_values = []
    for item in heldout:
        features = item["features"]
        predicted, mean = item["predicted"], item["mean"]
        residual = predicted - mean
        z_values = []
        raw_capture_sq = 0.0
        raw_capture_sum = 0.0
        raw_capture_count = 0
        for cell in np.unique(features, axis=0):
            key = tuple(map(int, cell))
            params = grid[key]
            if not np.isfinite(params).all():
                continue
            mask = np.all(features == cell, axis=1)
            mu, alpha, beta = map(float, params)
            sigma_single = float(_noise_std(alpha, beta)) / math.sqrt(1.0 + 1.0 / max(len(item["values"])-1, 1))
            sigma_reference = sigma_single / math.sqrt(n_eff)
            if not np.isfinite(sigma_reference) or sigma_reference <= 0:
                continue
            z = residual[mask] / sigma_reference
            z_values.extend(z.tolist())
            raw_capture_sq += float(np.sum(residual[mask] ** 2))
            raw_capture_sum += float(np.sum(residual[mask]))
            raw_capture_count += int(np.count_nonzero(mask))
            normalized_sq += float(np.sum(z*z))
            raw_sq += float(np.sum(residual[mask]**2))
            raw_sum += float(np.sum(residual[mask]))
            normalized_sum += float(np.sum(z))
            noise_sq += float(np.sum(np.full(np.count_nonzero(mask), sigma_reference**2)))
            normalized_count += int(np.count_nonzero(mask))
            raw_count += int(np.count_nonzero(mask))
            b = int(cell[0])
            bucket = per_intensity.setdefault(str(b), {"samples": 0, "normalizedSquared": 0.0,
                                                        "rawSquared": 0.0, "rawSum": 0.0})
            bucket["samples"] += int(np.count_nonzero(mask))
            bucket["normalizedSquared"] += float(np.sum(z*z))
            bucket["rawSquared"] += float(np.sum(residual[mask]**2))
            bucket["rawSum"] += float(np.sum(residual[mask]))
            region_values = item["regions"][mask]
            for region in np.unique(region_values):
                region_mask = region_values == region
                region_residual = residual[mask][region_mask]
                region_z = z[region_mask]
                label = str(int(region))
                region_bucket = per_region.setdefault(
                    label, {"samples": 0, "normalizedSquared": 0.0, "rawSquared": 0.0, "rawSum": 0.0})
                region_bucket["samples"] += int(len(region_z))
                region_bucket["normalizedSquared"] += float(np.sum(region_z**2))
                region_bucket["rawSquared"] += float(np.sum(region_residual**2))
                region_bucket["rawSum"] += float(np.sum(region_residual))
        if z_values:
            normalized_values.extend(z_values)
            per_capture[item["captureKey"]] = {
                "pose": item["pose"], "target": item["target"],
                "normalizedRms": float(np.sqrt(np.mean(np.asarray(z_values)**2))),
                "rawRmsCode": float(np.sqrt(raw_capture_sq / raw_capture_count)),
                "biasCode": float(raw_capture_sum / raw_capture_count),
                "samples": len(z_values),
            }
    if normalized_count == 0:
        raise ValueError("No held-out pixels were covered by the fitted GGD noise table.")
    paired_reference = None
    paired_texture_splits = None
    if reference_angle_model is not None:
        reference_sq = reference_raw_sq = reference_sum = 0.0
        reference_count = 0
        for item in heldout:
            residual = item["referencePredicted"] - item["mean"]
            features = item["features"]
            for cell in np.unique(features, axis=0):
                params = grid[tuple(map(int, cell))]
                if not np.isfinite(params).all():
                    continue
                mask = np.all(features == cell, axis=1)
                _, alpha, beta = map(float, params)
                sigma_single = float(_noise_std(alpha, beta)) / math.sqrt(
                    1.0 + 1.0 / max(len(item["values"]) - 1, 1))
                sigma_reference = sigma_single / math.sqrt(n_eff)
                if not np.isfinite(sigma_reference) or sigma_reference <= 0:
                    continue
                values = residual[mask]
                reference_sq += float(np.sum((values / sigma_reference) ** 2))
                reference_raw_sq += float(np.sum(values ** 2))
                reference_sum += float(np.sum(values))
                reference_count += int(len(values))
        if reference_count != normalized_count:
            raise ValueError(
                "Paired baseline and candidate do not share supported feature cells; "
                "use a fixed noise model trained on the reference support/features.")
        paired_reference = {
            "normalizedRms": float(np.sqrt(reference_sq / reference_count)),
            "rawRmsCode": float(np.sqrt(reference_raw_sq / reference_count)),
            "biasCode": float(reference_sum / reference_count),
            "samples": reference_count,
        }
        training_poses = {int(pose) for pose in fit.get("trainingPoses", [])}
        split_acc = {}
        pose_acc = {}
        for item in heldout:
            if item["target"].startswith("boundary-"):
                continue
            split_name = ("withinPoseTargetHoldout" if item["pose"] in training_poses
                          else "wholePoseHoldout")
            for key in (split_name, f"pose:{item['pose']}"):
                accum = split_acc.setdefault(key, {
                    "candidate": [0.0, 0.0, 0.0, 0],
                    "reference": [0.0, 0.0, 0.0, 0],
                })
                for cell in np.unique(item["features"], axis=0):
                    params = grid[tuple(map(int, cell))]
                    if not np.isfinite(params).all():
                        continue
                    mask = np.all(item["features"] == cell, axis=1)
                    _, alpha, beta = map(float, params)
                    sigma_single = float(_noise_std(alpha, beta)) / math.sqrt(
                        1.0 + 1.0 / max(len(item["values"]) - 1, 1))
                    sigma_reference = sigma_single / math.sqrt(n_eff)
                    if not np.isfinite(sigma_reference) or sigma_reference <= 0:
                        continue
                    for model_name, prediction_values in (
                            ("candidate", item["predicted"]),
                            ("reference", item["referencePredicted"])):
                        residuals = prediction_values[mask] - item["mean"][mask]
                        row = accum[model_name]
                        row[0] += float(np.sum((residuals / sigma_reference) ** 2))
                        row[1] += float(np.sum(residuals ** 2))
                        row[2] += float(np.sum(residuals))
                        row[3] += int(len(residuals))
            pose_acc[str(item["pose"])] = split_acc[f"pose:{item['pose']}"]

        def summarize_pair(accum):
            candidate, reference = accum["candidate"], accum["reference"]
            if candidate[3] != reference[3]:
                raise ValueError("Paired texture split has mismatched candidate/reference sample counts.")
            count = candidate[3]
            if not count:
                return {"samples": 0, "candidate": None, "reference": None}
            cand = {"normalizedRms": float(np.sqrt(candidate[0] / count)),
                    "rawRmsCode": float(np.sqrt(candidate[1] / count)),
                    "biasCode": float(candidate[2] / count), "samples": count}
            ref = {"normalizedRms": float(np.sqrt(reference[0] / count)),
                   "rawRmsCode": float(np.sqrt(reference[1] / count)),
                   "biasCode": float(reference[2] / count), "samples": count}
            return {"candidate": cand, "reference": ref,
                    "normalizedRmsChange": cand["normalizedRms"] - ref["normalizedRms"],
                    "normalizedRmsRelativeChange": (cand["normalizedRms"] / ref["normalizedRms"] - 1.0)
                    if ref["normalizedRms"] else None,
                    "samples": count}

        paired_texture_splits = {
            "scope": "held-out non-boundary texture captures, scored on common reference support/features",
            "byEvaluationSplit": {
                name: summarize_pair(split_acc[name])
                for name in ("withinPoseTargetHoldout", "wholePoseHoldout")
                if name in split_acc
            },
            "byPose": {pose: summarize_pair(accum) for pose, accum in pose_acc.items()},
        }
    all_samples = training + heldout
    pose_affines = {}
    pose_bilinear_offsets = {}
    pose_bilinear_affines = {}
    for pose in sorted({item["pose"] for item in all_samples}):
        flat_fields = [item for item in all_samples
                       if item["pose"] == pose and item["target"].startswith("boundary-")]
        if flat_fields:
            pose_affines[str(pose)] = _robust_affine(flat_fields)
            pose_bilinear_offsets[str(pose)] = _robust_bilinear_offset(flat_fields)
            pose_bilinear_affines[str(pose)] = _robust_bilinear_affine(flat_fields)
    affine_before_sq = affine_after_sq = 0.0
    affine_before_bias = affine_after_bias = 0.0
    affine_before_raw_sq = affine_after_raw_sq = 0.0
    affine_count = 0
    affine_by_pose = {}
    for item in heldout:
        if item["target"].startswith("boundary-"):
            continue
        transform = pose_affines.get(str(item["pose"]))
        if transform is None:
            continue
        before = item["predicted"] - item["mean"]
        after_prediction = transform["gain"] * item["predicted"] + transform["offsetCode"]
        after = after_prediction - item["mean"]
        before_z = _normalized_residuals(item, before, grid, n_eff)
        after_z = _normalized_residuals(item, after, grid, n_eff)
        common = np.isfinite(before_z) & np.isfinite(after_z)
        count = int(common.sum())
        if not count:
            continue
        before_z, after_z = before_z[common], after_z[common]
        before, after = before[common], after[common]
        affine_before_sq += float(np.sum(before_z**2))
        affine_after_sq += float(np.sum(after_z**2))
        affine_before_bias += float(np.sum(before[:count]))
        affine_after_bias += float(np.sum(after[:count]))
        affine_before_raw_sq += float(np.sum(before**2))
        affine_after_raw_sq += float(np.sum(after**2))
        affine_count += count
        row = affine_by_pose.setdefault(str(item["pose"]), {
            "gain": transform["gain"], "offsetCode": transform["offsetCode"],
            "beforeNormalizedSquared": 0.0, "afterNormalizedSquared": 0.0,
            "samples": 0, "evaluationSplit": ("within-pose target holdout"
                if item["pose"] in {int(x) for x in fit.get("trainingPoses", [])}
                else "whole-pose holdout")})
        row["beforeNormalizedSquared"] += float(np.sum(before_z**2))
        row["afterNormalizedSquared"] += float(np.sum(after_z**2))
        row["samples"] += int(count)
    for row in affine_by_pose.values():
        row["beforeNormalizedRms"] = float(np.sqrt(row.pop("beforeNormalizedSquared") / row["samples"]))
        row["afterNormalizedRms"] = float(np.sqrt(row.pop("afterNormalizedSquared") / row["samples"]))
    bilinear_before_sq = bilinear_after_sq = 0.0
    bilinear_before_raw_sq = bilinear_after_raw_sq = 0.0
    bilinear_before_bias = bilinear_after_bias = 0.0
    bilinear_count = 0
    bilinear_by_pose = {}
    for item in heldout:
        if item["target"].startswith("boundary-"):
            continue
        correction = pose_bilinear_offsets.get(str(item["pose"]))
        if correction is None:
            continue
        coeff = np.asarray(correction["offsetCoefficientsCode"], dtype=np.float64)
        basis = np.column_stack((np.ones(len(item["imageX"])), item["imageX"],
                                 item["imageY"], item["imageX"] * item["imageY"]))
        delta = basis @ coeff
        before = item["predicted"] - item["mean"]
        after = before + delta
        before_z = _normalized_residuals(item, before, grid, n_eff)
        after_z = _normalized_residuals(item, after, grid, n_eff)
        common = np.isfinite(before_z) & np.isfinite(after_z)
        count = int(common.sum())
        if not count:
            continue
        before, after = before[common], after[common]
        before_z, after_z = before_z[common], after_z[common]
        bilinear_before_sq += float(np.sum(before_z**2))
        bilinear_after_sq += float(np.sum(after_z**2))
        bilinear_before_raw_sq += float(np.sum(before**2))
        bilinear_after_raw_sq += float(np.sum(after**2))
        bilinear_before_bias += float(np.sum(before))
        bilinear_after_bias += float(np.sum(after))
        bilinear_count += count
        row = bilinear_by_pose.setdefault(str(item["pose"]), {
            "offsetCoefficientsCode": coeff.tolist(),
            "beforeNormalizedSquared": 0.0, "afterNormalizedSquared": 0.0,
            "samples": 0, "evaluationSplit": ("within-pose target holdout"
                if item["pose"] in {int(x) for x in fit.get("trainingPoses", [])}
                else "whole-pose holdout")})
        row["beforeNormalizedSquared"] += float(np.sum(before_z**2))
        row["afterNormalizedSquared"] += float(np.sum(after_z**2))
        row["samples"] += count
    for row in bilinear_by_pose.values():
        row["beforeNormalizedRms"] = float(np.sqrt(row.pop("beforeNormalizedSquared") / row["samples"]))
        row["afterNormalizedRms"] = float(np.sqrt(row.pop("afterNormalizedSquared") / row["samples"]))
    bilinear_affine_before_sq = bilinear_affine_after_sq = 0.0
    bilinear_affine_before_raw_sq = bilinear_affine_after_raw_sq = 0.0
    bilinear_affine_before_bias = bilinear_affine_after_bias = 0.0
    bilinear_affine_count = 0
    bilinear_affine_by_pose = {}
    for item in heldout:
        if item["target"].startswith("boundary-"):
            continue
        correction = pose_bilinear_affines.get(str(item["pose"]))
        if correction is None:
            continue
        x, y = item["imageX"], item["imageY"]
        spatial = np.column_stack((np.ones(len(x)), x, y, x * y))
        design = np.column_stack((spatial, spatial * item["predicted"][:, None]))
        fitted_observation = design @ np.asarray(correction["affineFieldCoefficients"])
        delta = fitted_observation - item["predicted"]
        before = item["predicted"] - item["mean"]
        after = before + delta
        before_z = _normalized_residuals(item, before, grid, n_eff)
        after_z = _normalized_residuals(item, after, grid, n_eff)
        common = np.isfinite(before_z) & np.isfinite(after_z)
        count = int(common.sum())
        if not count:
            continue
        before, after = before[common], after[common]
        before_z, after_z = before_z[common], after_z[common]
        bilinear_affine_before_sq += float(np.sum(before_z**2))
        bilinear_affine_after_sq += float(np.sum(after_z**2))
        bilinear_affine_before_raw_sq += float(np.sum(before**2))
        bilinear_affine_after_raw_sq += float(np.sum(after**2))
        bilinear_affine_before_bias += float(np.sum(before))
        bilinear_affine_after_bias += float(np.sum(after))
        bilinear_affine_count += count
        row = bilinear_affine_by_pose.setdefault(str(item["pose"]), {
            "affineFieldCoefficients": correction["affineFieldCoefficients"],
            "beforeNormalizedSquared": 0.0, "afterNormalizedSquared": 0.0,
            "samples": 0, "evaluationSplit": ("within-pose target holdout"
                if item["pose"] in {int(x) for x in fit.get("trainingPoses", [])}
                else "whole-pose holdout")})
        row["beforeNormalizedSquared"] += float(np.sum(before_z**2))
        row["afterNormalizedSquared"] += float(np.sum(after_z**2))
        row["samples"] += count
    for row in bilinear_affine_by_pose.values():
        row["beforeNormalizedRms"] = float(np.sqrt(row.pop("beforeNormalizedSquared") / row["samples"]))
        row["afterNormalizedRms"] = float(np.sqrt(row.pop("afterNormalizedSquared") / row["samples"]))
    for item in per_intensity.values():
        item["normalizedRms"] = float(np.sqrt(item.pop("normalizedSquared") / item["samples"]))
        item["rawRmsCode"] = float(np.sqrt(item.pop("rawSquared") / item["samples"]))
        item["biasCode"] = float(item.pop("rawSum") / item["samples"])
    for item in per_region.values():
        item["normalizedRms"] = float(np.sqrt(item.pop("normalizedSquared") / item["samples"]))
        item["rawRmsCode"] = float(np.sqrt(item.pop("rawSquared") / item["samples"]))
        item["biasCode"] = float(item.pop("rawSum") / item["samples"])
    by_pose = {}
    for key, item in per_capture.items():
        row = by_pose.setdefault(str(item["pose"]), {"sumSquares": 0.0, "samples": 0,
                                                       "rawSquares": 0.0, "rawSum": 0.0})
        row["sumSquares"] += item["normalizedRms"]**2 * item["samples"]
        row["rawSquares"] += item["rawRmsCode"]**2 * item["samples"]
        row["rawSum"] += item["biasCode"] * item["samples"]
        row["samples"] += item["samples"]
    by_pose = {pose: {"normalizedRms": float(np.sqrt(row["sumSquares"]/row["samples"])),
                      "rawRmsCode": float(np.sqrt(row["rawSquares"]/row["samples"])),
                      "biasCode": float(row["rawSum"]/row["samples"]),
                      "samples": row["samples"]} for pose, row in by_pose.items()}
    safe_grid = grid.astype(object)
    safe_grid[~np.isfinite(grid)] = None
    output = {
        "schema": "monitor-direct-repeat-noise-evaluation/v1",
        "dataset": str((dataset_dir / "dataset.json").resolve()),
        "fit": str(fit_path.resolve()), "localAngleModel": str(local_angle_path.resolve()),
        "referenceLocalAngleModel": (str(reference_local_angle_path.resolve())
                                     if reference_local_angle_path else None),
        "referenceDataset": (str(reference_manifest_path.resolve())
                             if reference_manifest_path else str((dataset_dir / "dataset.json").resolve())),
        "splitUnit": "within-pose target group; GGD trained only on fit training captures",
        "trainingCaptureCount": len(training), "heldOutCaptureCount": len(heldout),
        "trainingPoseCount": len({item["pose"] for item in training}),
        "heldOutPoseCount": len({item["pose"] for item in heldout}),
        "trainingSampledFrameResiduals": int(len(train_residuals)),
        "trainingGgdFitResidualCount": selected_count,
        "maximumPredictionGradientCodePerPixel": (float(max_gradient_code_per_pixel)
                                                     if max_gradient_code_per_pixel is not None else None),
        "transferNoiseConditioning": "Baseline prediction features are held fixed for all illumination corrections.",
        "fixedNoiseModel": str(fixed_noise_model.resolve()) if fixed_noise_model else None,
        "ggdConditioning": {"intensityBins": 6, "signedGxBins": 3, "signedGyBins": 3,
                            "gradientEdgesNormalized": [-0.02, 0.02],
                            "minimumTrainingResidualsPerCell": 500,
                            "populatedCells": int(supported.sum()), "totalCells": 54,
                            "alphaIsScaleNotStdDev": True,
                            "fittedMuAlphaBetaByIntensityXGradient": safe_grid.tolist()},
        "referenceNoise": {"method": "GGD standard deviation from training burst leave-one-frame-out residuals, corrected for approximate LOO reference variance and temporal effective frame count",
                           "effectiveFrames": n_eff,
                           "temporalAutocorrelation": temporal.get(
                               "autocorrelation", temporal.get("temporalAutocorrelation", [])),
                           "retainedPositiveAutocorrelationLags": temporal.get(
                               "retainedPositiveLags",
                               temporal.get("retainedPositiveAutocorrelationLags", [])),
                           "referenceAveraging": "robustMean uses all frames; independent temporal mean approximation",
                           "sameTargetIndependentRepeatCapturesAvailable": False},
        "heldOut": {"normalizedRms": float(np.sqrt(normalized_sq/normalized_count)),
                    "rawRmsCode": float(np.sqrt(raw_sq/raw_count)),
                    "biasCode": float(raw_sum/raw_count),
                    "normalizedBias": float(normalized_sum/normalized_count),
                    "meanReferenceNoiseStdCode": float(np.sqrt(noise_sq/normalized_count)),
                    "samples": normalized_count,
                    "pairedReference": paired_reference,
                    "pairedTextureBySplit": paired_texture_splits,
                    "byIntensityBin": per_intensity,
                    "byScreenRegion3x3": per_region,
                    "byPose": by_pose,
                    "byCapture": per_capture},
        "flatFieldAffineTransfer": {
            "method": "Robust per-pose observed-versus-predicted affine estimated only from that pose's low-gradient black, white, and RGB boundary fields; applied to held-out texture captures.",
            "usesHeldOutPoseBoundaryCalibration": True,
            "heldOutTextureNormalizedRmsBefore": (float(np.sqrt(affine_before_sq/affine_count))
                                                    if affine_count else None),
            "heldOutTextureNormalizedRmsAfter": (float(np.sqrt(affine_after_sq/affine_count))
                                                   if affine_count else None),
            "heldOutTextureRawRmsCodeBefore": (float(np.sqrt(affine_before_raw_sq/affine_count))
                                                if affine_count else None),
            "heldOutTextureRawRmsCodeAfter": (float(np.sqrt(affine_after_raw_sq/affine_count))
                                               if affine_count else None),
            "heldOutTextureBiasCodeBefore": (float(affine_before_bias/affine_count)
                                             if affine_count else None),
            "heldOutTextureBiasCodeAfter": (float(affine_after_bias/affine_count)
                                            if affine_count else None),
            "samples": affine_count, "perPoseGainOffsetAndScore": affine_by_pose,
            "perPoseCalibration": pose_affines,
        },
        "flatFieldBilinearOffsetTransfer": {
            "method": "Robust 2x2 bilinear additive luma correction fitted from same-pose low-gradient black, white, and RGB boundary fields; applied to held-out texture captures.",
            "usesHeldOutPoseBoundaryCalibration": True,
            "heldOutTextureNormalizedRmsBefore": (float(np.sqrt(bilinear_before_sq/bilinear_count))
                                                    if bilinear_count else None),
            "heldOutTextureNormalizedRmsAfter": (float(np.sqrt(bilinear_after_sq/bilinear_count))
                                                   if bilinear_count else None),
            "heldOutTextureRawRmsCodeBefore": (float(np.sqrt(bilinear_before_raw_sq/bilinear_count))
                                                if bilinear_count else None),
            "heldOutTextureRawRmsCodeAfter": (float(np.sqrt(bilinear_after_raw_sq/bilinear_count))
                                               if bilinear_count else None),
            "heldOutTextureBiasCodeBefore": (float(bilinear_before_bias/bilinear_count)
                                             if bilinear_count else None),
            "heldOutTextureBiasCodeAfter": (float(bilinear_after_bias/bilinear_count)
                                            if bilinear_count else None),
            "samples": bilinear_count,
            "perPoseCoefficientsAndScore": bilinear_by_pose,
            "perPoseCalibration": pose_bilinear_offsets,
        },
        "flatFieldBilinearAffineTransfer": {
            "method": "Robust 2x2 bilinear fields for both gain and additive offset, fitted from same-pose low-gradient black, white, and RGB boundary fields; applied to held-out texture captures.",
            "usesHeldOutPoseBoundaryCalibration": True,
            "heldOutTextureNormalizedRmsBefore": (float(np.sqrt(bilinear_affine_before_sq/bilinear_affine_count))
                                                    if bilinear_affine_count else None),
            "heldOutTextureNormalizedRmsAfter": (float(np.sqrt(bilinear_affine_after_sq/bilinear_affine_count))
                                                   if bilinear_affine_count else None),
            "heldOutTextureRawRmsCodeBefore": (float(np.sqrt(bilinear_affine_before_raw_sq/bilinear_affine_count))
                                                if bilinear_affine_count else None),
            "heldOutTextureRawRmsCodeAfter": (float(np.sqrt(bilinear_affine_after_raw_sq/bilinear_affine_count))
                                               if bilinear_affine_count else None),
            "heldOutTextureBiasCodeBefore": (float(bilinear_affine_before_bias/bilinear_affine_count)
                                             if bilinear_affine_count else None),
            "heldOutTextureBiasCodeAfter": (float(bilinear_affine_after_bias/bilinear_affine_count)
                                            if bilinear_affine_count else None),
            "samples": bilinear_affine_count,
            "perPoseCoefficientsAndScore": bilinear_affine_by_pose,
            "perPoseCalibration": pose_bilinear_affines,
        },
        "captureErrors": errors,
        "limitations": [
            "The source session has no same-target repeated photometric captures; temporal H.264 frames are a provisional noise source.",
            "Temporal correlation, monitor refresh, ISP adaptation and display drift can remain in the repeat scale despite the effective-frame correction.",
            "Geometry is scored separately against marker-PnP references; this image-noise report does not establish independent geometry accuracy.",
            "The GGD table is learned from a sample capped per feature cell; held-out captures are never used to fit it.",
        ],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps({"output": str(output_path.resolve()),
                      "trainingCaptures": len(training), "heldOutCaptures": len(heldout),
                      "effectiveFrames": n_eff,
                      "heldOutNormalizedRms": output["heldOut"]["normalizedRms"],
                      "heldOutRawRmsCode": output["heldOut"]["rawRmsCode"],
                      "meanReferenceNoiseStdCode": output["heldOut"]["meanReferenceNoiseStdCode"],
                      "captureErrors": len(errors)}, indent=2), flush=True)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("local_angle_model", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stride", type=int, default=8)
    parser.add_argument("--maximum-pixels-per-capture", type=int, default=1200)
    parser.add_argument("--seed", type=int, default=20261206)
    parser.add_argument("--fixed-noise-model", type=Path,
                        help="Reuse another report's training-only GGD table and temporal scale for fair model comparisons.")
    parser.add_argument("--reference-local-angle-model", type=Path,
                        help="Render a frozen reference model to define common support/features and report paired baseline metrics.")
    parser.add_argument("--reference-dataset-manifest", type=Path,
                        help="Use photometric shading models from this manifest for the frozen reference render; capture keys must match.")
    parser.add_argument("--max-gradient-code-per-pixel", type=float,
                        help="Exclude high-gradient camera pixels from noise fitting and held-out scoring.")
    args = parser.parse_args()
    evaluate(args.dataset, args.fit, args.local_angle_model, args.output,
             stride=args.stride, maximum_pixels=args.maximum_pixels_per_capture,
             seed=args.seed, fixed_noise_model=args.fixed_noise_model,
             max_gradient_code_per_pixel=args.max_gradient_code_per_pixel,
             reference_local_angle_path=args.reference_local_angle_model,
             reference_dataset_path=args.reference_dataset_manifest)


if __name__ == "__main__":
    main()
