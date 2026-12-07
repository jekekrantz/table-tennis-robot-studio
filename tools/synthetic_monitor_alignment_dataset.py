#!/usr/bin/env python3
"""Render repeatable multi-pattern captures from a virtual curved monitor."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

try:
    from .monitor_alignment_patterns import (write_pattern_set,
                                             boundary_alignment_patterns)
    from .synthetic_monitor_geometry import camera_to_display_map, look_at
    from .monitor_photometric_models import render_monitor_target
    from .monitor_view_response import local_surface_view_angles
except ImportError:
    from monitor_alignment_patterns import write_pattern_set, boundary_alignment_patterns
    from synthetic_monitor_geometry import camera_to_display_map, look_at
    from monitor_photometric_models import render_monitor_target
    from monitor_view_response import local_surface_view_angles


POSITIONS_MM = ((0.0, 0.0, -850.0), (-125.0, 0.0, -900.0),
                (125.0, 0.0, -900.0), (80.0, 55.0, -950.0))


def _halton(index, base):
    value, scale = 0.0, 1.0
    while index:
        scale /= base
        index, digit = divmod(index, base)
        value += digit * scale
    return value


def planned_positions(count):
    """Spread additional virtual tripod positions across lateral, height and range axes."""
    if not 1 <= count <= 128:
        raise ValueError("The virtual pose count must be between 1 and 128.")
    positions = [tuple(position) for position in POSITIONS_MM[:count]]
    for index in range(len(positions), count):
        sample = index - len(POSITIONS_MM) + 1
        positions.append((360 * (_halton(sample, 2) - 0.5),
                          160 * (_halton(sample, 3) - 0.5),
                          -760 - 300 * _halton(sample, 5)))
    return positions


def _render(source, map_x, map_y, sigma_px):
    image = cv2.remap(source, map_x, map_y, cv2.INTER_LINEAR,
                      borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    if sigma_px > 0:
        image = cv2.GaussianBlur(image, (0, 0), sigmaX=sigma_px)
    return image.astype(np.float32)


def _supersampled_camera_matrix(matrix, factor):
    # Pixel centers, rather than image corners, must correspond after averaging.
    scaled = matrix.copy()
    scaled[0, 0] *= factor
    scaled[1, 1] *= factor
    scaled[0, 2] = factor * (matrix[0, 2] + 0.5) - 0.5
    scaled[1, 2] = factor * (matrix[1, 2] + 0.5) - 0.5
    return scaled


def _render_supersampled(source, map_x, map_y, sigma_px, camera_size, factor):
    image = cv2.remap(source.astype(np.float32), map_x, map_y, cv2.INTER_LINEAR,
                      borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    if sigma_px > 0:
        image = cv2.GaussianBlur(image, (0, 0), sigmaX=sigma_px * factor)
    return cv2.resize(image, camera_size, interpolation=cv2.INTER_AREA)


def _caption(image, label):
    width = image.shape[1]
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    result = image.copy()
    cv2.rectangle(result, (0, 0), (width, 25), (20, 20, 20), -1)
    cv2.putText(result, label, (8, 17), cv2.FONT_HERSHEY_SIMPLEX,
                0.48, (255, 255, 255), 1, cv2.LINE_AA)
    return result


def make_dataset(output_dir: Path, *, display_size=(960, 400), camera_size=(640, 360),
                 positions=24, frames=8, seed=20261203, sigma_px=0.8,
                 frame_noise_sigma=2.0, capture_renderer="point", pose_error_scale=0.0,
                 camera_error_scale=1.0, photometric_model=None,
                 local_angle_model=None,
                 include_boundary_patterns=False):
    if not 1 <= positions <= 128 or frames < 2:
        raise ValueError("positions must be 1–128 and frames must be at least two.")
    if (min(*display_size, *camera_size) < 32 or sigma_px < 0 or
            frame_noise_sigma < 0 or not np.isfinite(pose_error_scale) or pose_error_scale < 0 or
            not np.isfinite(camera_error_scale) or not 0 <= camera_error_scale <= 10):
        raise ValueError("Image dimensions and blur/noise parameters are invalid.")
    if capture_renderer not in ("point", "supersampled-2x"):
        raise ValueError("capture_renderer must be point or supersampled-2x.")
    if photometric_model is not None and any(
            key not in photometric_model
            for key in ("levels", "response", "blackCode", "screenMap", "cameraMap")):
        raise ValueError("photometric_model must contain a complete fitted flat-field response and shading model.")
    if local_angle_model is not None and local_angle_model.get(
            "schema") != "monitor-local-angle-response/v1":
        raise ValueError("local_angle_model must use monitor-local-angle-response/v1.")
    output_dir = Path(output_dir)
    pattern_manifest = write_pattern_set(output_dir / "targets", display_size, seed)
    if include_boundary_patterns:
        for boundary_record, boundary_image in boundary_alignment_patterns(display_size):
            boundary_path = output_dir / "targets" / f"{boundary_record['id']}.png"
            if not cv2.imwrite(str(boundary_path), boundary_image):
                raise OSError(f"Could not write synthetic boundary target {boundary_path}.")
            pattern_manifest["patterns"].append(dict(
                boundary_record, path=boundary_path.name,
                sha256=hashlib.sha256(boundary_path.read_bytes()).hexdigest()))
        (output_dir / "targets" / "patterns.json").write_text(
            json.dumps(pattern_manifest, indent=2) + "\n")
    camera_matrix = np.array([[525.0 * camera_size[0] / 640, 0.0, (camera_size[0] - 1) / 2],
                              [0.0, 535.0 * camera_size[1] / 360, (camera_size[1] - 1) / 2],
                              [0.0, 0.0, 1.0]], dtype=np.float64)
    distortion = np.array([-0.06, 0.015, 0.0004, -0.0003, 0.0], dtype=np.float64)
    initial_matrix = camera_matrix.copy()
    initial_matrix[0, 0] *= 1 + 0.02 * camera_error_scale
    initial_matrix[1, 1] *= 1 - 0.02 * camera_error_scale
    initial_matrix[0, 2] += 3.0 * camera_error_scale
    display_mm = (798.0, 335.0)
    radius_mm = 3800.0
    records = []
    preview_rows = []
    pose_records = []
    for pose, position in enumerate(planned_positions(positions)):
        rotation, translation = look_at(np.array(position), np.zeros(3))
        sign = -1.0 if pose % 2 else 1.0
        initial_rotation = rotation.reshape(3) + pose_error_scale * sign * np.array([0.004, -0.003, 0.002])
        initial_translation = translation.reshape(3) + pose_error_scale * sign * np.array([2.0, -1.5, 4.0])
        pose_records.append({"id": pose + 1, "positionMm": list(position),
                             "truthRotationVector": rotation.reshape(3).tolist(),
                             "truthTranslationVector": translation.reshape(3).tolist(),
                             "initialRotationVector": initial_rotation.tolist(),
                             "initialTranslationVector": initial_translation.tolist()})
        true_x, true_y, _ = camera_to_display_map(
            camera_matrix, distortion, rotation, translation, camera_size,
            display_size, display_mm, radius_mm)
        true_angles = (local_surface_view_angles(
            true_x, true_y, rotation, translation, display_size, display_mm, radius_mm)
            if local_angle_model is not None else None)
        if capture_renderer == "supersampled-2x":
            factor = 2
            sample_x, sample_y, _ = camera_to_display_map(
                _supersampled_camera_matrix(camera_matrix, factor), distortion,
                rotation, translation, tuple(dimension * factor for dimension in camera_size),
                display_size, display_mm, radius_mm)
            sample_angles = (local_surface_view_angles(
                sample_x, sample_y, rotation, translation, display_size, display_mm, radius_mm)
                if local_angle_model is not None else None)
        start_x, start_y, start_valid = camera_to_display_map(
            initial_matrix, distortion, initial_rotation, initial_translation, camera_size,
            display_size, display_mm, radius_mm)
        start_angles = (local_surface_view_angles(
            start_x, start_y, initial_rotation, initial_translation,
            display_size, display_mm, radius_mm) if local_angle_model is not None else None)
        # Build the fixed scoring support from the marker-start prediction.
        # The true map is kept only for synthetic diagnostics, not for deciding
        # which captured pixels the optimizer is allowed to score.
        mask = cv2.erode(start_valid.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
        pose_dir = output_dir / f"pose-{pose + 1:02d}"
        pose_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(pose_dir / "scoring-mask.png"), mask.astype(np.uint8) * 255)
        for index, pattern in enumerate(pattern_manifest["patterns"]):
            source = cv2.imread(str(output_dir / "targets" / pattern["path"]), cv2.IMREAD_GRAYSCALE)
            if photometric_model is None and local_angle_model is None:
                truth = (_render(source, true_x, true_y, sigma_px)
                         if capture_renderer == "point" else
                         _render_supersampled(source, sample_x, sample_y, sigma_px, camera_size, factor))
                starting = _render(source, start_x, start_y, sigma_px)
            elif capture_renderer == "point":
                truth = render_monitor_target(source, true_x, true_y, camera_size,
                                              sigma_px=sigma_px,
                                              photometric_model=photometric_model,
                                              local_angle_model=local_angle_model,
                                              angle_x=None if true_angles is None else true_angles[0],
                                              angle_y=None if true_angles is None else true_angles[1])
                starting = render_monitor_target(source, start_x, start_y, camera_size,
                                                 sigma_px=sigma_px,
                                                 photometric_model=photometric_model,
                                                 local_angle_model=local_angle_model,
                                                 angle_x=None if start_angles is None else start_angles[0],
                                                 angle_y=None if start_angles is None else start_angles[1])
            else:
                supersampled_size = tuple(dimension * factor for dimension in camera_size)
                high = render_monitor_target(source, sample_x, sample_y, supersampled_size,
                                             sigma_px=sigma_px * factor,
                                             photometric_model=photometric_model,
                                             local_angle_model=local_angle_model,
                                             angle_x=None if sample_angles is None else sample_angles[0],
                                             angle_y=None if sample_angles is None else sample_angles[1])
                truth = cv2.resize(high, camera_size, interpolation=cv2.INTER_AREA)
                starting = render_monitor_target(source, start_x, start_y, camera_size,
                                                 sigma_px=sigma_px,
                                                 photometric_model=photometric_model,
                                                 local_angle_model=local_angle_model,
                                                 angle_x=None if start_angles is None else start_angles[0],
                                                 angle_y=None if start_angles is None else start_angles[1])
            rng = np.random.default_rng(seed + pose * 100000 + index)
            if frame_noise_sigma == 0:
                # Preserve exact float measurements rather than introducing an
                # unintended integer-code floor in the zero-noise fixture.
                burst = np.repeat(truth[None, :, :], frames, axis=0)
            else:
                burst = np.clip(truth[None, :, :] + rng.normal(
                    0.0, frame_noise_sigma, (frames, *truth.shape)), 0, 255).astype(np.uint8)
            mean = burst.astype(np.float32).mean(axis=0)
            residual = mean - starting
            stem = pattern["id"]
            np.savez_compressed(pose_dir / f"{stem}-burst.npz", frames=burst)
            truth_path = pose_dir / f"{stem}-truth.npy"
            np.save(truth_path, np.asarray(truth, dtype=np.float32), allow_pickle=False)
            cv2.imwrite(str(pose_dir / f"{stem}-mean.png"), np.rint(mean).astype(np.uint8))
            cv2.imwrite(str(pose_dir / f"{stem}-prediction-start.png"),
                        np.rint(starting).astype(np.uint8))
            record = {
                "pose": pose + 1, "patternId": stem, "band": pattern["band"],
                "processingProfileId": "synthetic-fixed" if photometric_model is not None else None,
                "family": pattern["family"],
                "targetPath": f"targets/{pattern['path']}",
                "boundaryPattern": pattern.get("boundaryPattern"),
                "burstPath": f"pose-{pose + 1:02d}/{stem}-burst.npz",
                "measurementPath": f"pose-{pose + 1:02d}/{stem}-mean.png",
                "truthImagePath": f"pose-{pose + 1:02d}/{stem}-truth.npy",
                "startingPredictionPath": f"pose-{pose + 1:02d}/{stem}-prediction-start.png",
                "scoringMaskPath": f"pose-{pose + 1:02d}/scoring-mask.png",
                "startingPhotometricRmsCode": float(np.sqrt(np.mean(residual[mask] ** 2))),
                "truthNoiseRmsCode": float(np.sqrt(np.mean((mean[mask] - truth[mask]) ** 2))),
                "scoredPixels": int(mask.sum()),
            }
            records.append(record)
            if pose == 0 and pattern["variant"] == 1 and pattern["band"] in (1, 3, 6) and not pattern["inverted"]:
                residual_display = np.clip(128 + 6 * residual, 0, 255).astype(np.uint8)
                row = [_caption(np.rint(mean).astype(np.uint8), f"Measured band {pattern['band']}"),
                       _caption(np.rint(starting).astype(np.uint8), "Starting prediction"),
                       _caption(residual_display, "Signed residual x6")]
                preview_rows.append(cv2.hconcat(row))

    if preview_rows:
        cv2.imwrite(str(output_dir / "first-preview.png"), cv2.vconcat(preview_rows))
    manifest = {
        "schema": "synthetic-monitor-alignment/v1",
        "patternManifest": "targets/patterns.json",
        "display": {"pixels": list(display_size), "physicalSizeMm": list(display_mm),
                    "radiusMm": radius_mm},
        "camera": {"imageSize": list(camera_size), "cameraMatrix": camera_matrix.tolist(),
                   "initialCameraMatrix": initial_matrix.tolist(),
                   "distortionOpenCV": distortion.tolist()},
        "imageFormation": {"sigmaPx": sigma_px, "frameNoiseSigmaCode": frame_noise_sigma,
                           "framesPerBurst": frames, "seed": seed,
                           "captureRenderer": capture_renderer,
                           "measurementDtype": str(burst.dtype)},
        "photometricModelsByProfile": ({"synthetic-fixed": photometric_model}
                                        if photometric_model is not None else {}),
        "syntheticLocalAngleResponse": local_angle_model,
        "scoringMaskSource": "eroded-initial-projection-9x9",
        "poses": pose_records,
        "initialPoseErrorScale": pose_error_scale,
        "initialCameraErrorScale": camera_error_scale,
        "posePlan": "four-anchor-plus-Halton-lateral-height-range-v1",
        "captures": records,
    }
    (output_dir / "dataset.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--display-size", type=int, nargs=2, default=(960, 400), metavar=("W", "H"))
    parser.add_argument("--camera-size", type=int, nargs=2, default=(640, 360), metavar=("W", "H"))
    parser.add_argument("--poses", type=int, default=24)
    parser.add_argument("--frames", type=int, default=8)
    parser.add_argument("--sigma-px", type=float, default=0.8)
    parser.add_argument("--frame-noise-sigma", type=float, default=2.0)
    parser.add_argument("--capture-renderer", choices=("point", "supersampled-2x"), default="point")
    parser.add_argument("--pose-error-scale", type=float, default=0.0)
    parser.add_argument("--camera-error-scale", type=float, default=1.0)
    parser.add_argument("--local-angle-model", type=Path,
                        help="Inject a monitor-local-angle-response/v1 model into synthetic captures.")
    args = parser.parse_args()
    local_angle_model = (json.loads(args.local_angle_model.read_text())
                         if args.local_angle_model else None)
    manifest = make_dataset(args.output, display_size=tuple(args.display_size),
                            camera_size=tuple(args.camera_size), positions=args.poses,
                            frames=args.frames, sigma_px=args.sigma_px,
                            frame_noise_sigma=args.frame_noise_sigma,
                            capture_renderer=args.capture_renderer,
                            pose_error_scale=args.pose_error_scale,
                            camera_error_scale=args.camera_error_scale,
                            local_angle_model=local_angle_model)
    errors = [item["startingPhotometricRmsCode"] for item in manifest["captures"]]
    floors = [item["truthNoiseRmsCode"] for item in manifest["captures"]]
    print(json.dumps({"output": str(args.output.resolve()),
                      "captures": len(errors), "startingMeanRmsCode": float(np.mean(errors)),
                      "truthMeanNoiseRmsCode": float(np.mean(floors)),
                      "preview": str((args.output / "first-preview.png").resolve())}))


if __name__ == "__main__":
    main()
