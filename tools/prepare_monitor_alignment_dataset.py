#!/usr/bin/env python3
"""Decode saved multi-scale monitor clips into a direct-fit dataset."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import zlib

import cv2
import numpy as np

try:
    from .fit_synthetic_monitor_alignment import observed_screen_signed_distance
    from .monitor_camera_calibration import surface_points
    from .monitor_photometric_models import _processing_profile_id, decode_yuv420_zlib
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:
    from fit_synthetic_monitor_alignment import observed_screen_signed_distance
    from monitor_camera_calibration import surface_points
    from monitor_photometric_models import _processing_profile_id, decode_yuv420_zlib
    from synthetic_monitor_geometry import camera_to_display_map


def _decode_video_window(path: Path, max_frames: int, start_fraction: float,
                         end_fraction: float, frame_window=None):
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError(f"Could not open video clip {path}.")
    try:
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        if width <= 0 or height <= 0 or count <= 0 or not np.isfinite(fps) or fps <= 0:
            raise ValueError(f"Video metadata is incomplete for {path}.")
        if frame_window is not None:
            first, end = map(int, frame_window)
            if not 0 <= first < end <= count:
                raise ValueError(f"Tagged frame window {frame_window} is outside {path}.")
            last = end - 1
            max_frames = last - first + 1
        else:
            first = min(count - 1, max(0, int(np.floor(count * start_fraction))))
            last = min(count - 1, max(first, int(np.ceil(count * end_fraction)) - 1))
        indices = np.unique(np.linspace(first, last, min(max_frames, last - first + 1))
                            .round().astype(int))
        frames = []
        for index in indices:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(index))
            ok, bgr = capture.read()
            if not ok:
                continue
            frames.append({"frameIndex": int(index),
                           "timestampNs": int(round(index * 1e9 / fps)),
                           "y": cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)})
        if not frames:
            raise ValueError(f"Video contains no decodable frames in the stable window: {path}.")
        return {"width": width, "height": height, "frameCount": count,
                "fps": fps, "selection": [first, last], "frames": frames}
    finally:
        capture.release()


def _stable_luma(capture, max_frames, start_fraction, end_fraction, expected_size=None,
                 use_lossless=True, dataset_fallback_reason=None):
    yuv_path = capture.get("losslessYuvPath")
    fallback_reason = dataset_fallback_reason
    if (use_lossless and capture.get("losslessYuvEligibility") == "eligible" and yuv_path
            and Path(yuv_path).is_file()):
        try:
            decoded = decode_yuv420_zlib(yuv_path, max_frames=max_frames)
            if expected_size and (decoded["width"], decoded["height"]) != tuple(expected_size):
                raise ValueError(f"Lossless YUV size {(decoded['width'], decoded['height'])} "
                                 f"does not match calibrated mode size {tuple(expected_size)}.")
            decoded["frames"] = [{"frameIndex": index, **frame}
                                 for index, frame in enumerate(decoded["frames"])]
            decoded["fps"] = None
            decoded["selection"] = [start_fraction, end_fraction]
            decoded["decoder"] = "lossless-camera2-yuv420"
        except (ValueError, OSError, zlib.error) as error:
            fallback_reason = str(error)
    elif not use_lossless:
        fallback_reason = fallback_reason or "dataset selected a consistent H.264 fallback profile"
    elif fallback_reason is None:
        if capture.get("losslessYuvEligibility") == "eligible":
            fallback_reason = "eligible lossless YUV file is missing"
        elif capture.get("losslessYuvEligibility"):
            fallback_reason = (capture.get("diagnosticCaptureError") or
                               f"lossless YUV was {capture['losslessYuvEligibility']}")
    if fallback_reason is not None or not (
            use_lossless and
            capture.get("losslessYuvEligibility") == "eligible" and yuv_path
            and Path(yuv_path).is_file()):
        video_path = Path(capture["videoPath"])
        decoded = _decode_video_window(video_path, max_frames, start_fraction, end_fraction,
                                       capture.get("frameWindow"))
        decoded["decoder"] = "opencv-h264-fallback"
        decoded["losslessYuvFallbackReason"] = fallback_reason
    frames = np.stack([np.asarray(frame["y"], dtype=np.uint8)
                       for frame in decoded["frames"]], axis=0)
    return decoded, frames


def _trimmed_mean(frames):
    values = np.asarray(frames, dtype=np.float32)
    if values.ndim != 3 or values.shape[0] == 0:
        raise ValueError("A measurement burst must contain grayscale frames.")
    ordered = np.sort(values, axis=0)
    trim = values.shape[0] // 10 if values.shape[0] >= 10 else 0
    if trim:
        ordered = ordered[trim:-trim]
    return ordered.mean(axis=0).astype(np.float32)


def _resolve_shading_sidecar(model, calibration_root):
    """Load typed shading arrays from a calibration report's NPZ sidecar."""
    if not isinstance(model, dict):
        return model
    result = dict(model)
    if result.get("status") == "separate-profiles":
        result["byProcessingProfile"] = {
            profile: _resolve_shading_sidecar(value, calibration_root)
            for profile, value in result.get("byProcessingProfile", {}).items()
        }
        return result
    reference = result.get("mapSidecar")
    if not reference:
        return result
    sidecar_path = Path(reference["path"])
    if not sidecar_path.is_absolute():
        sidecar_path = calibration_root / sidecar_path
    arrays = reference.get("arrays") or {}
    if not sidecar_path.is_file() or not all(key in arrays for key in ("screenMap", "cameraMap")):
        raise FileNotFoundError(f"Calibration shading map sidecar is incomplete: {sidecar_path}")
    with np.load(sidecar_path, allow_pickle=False) as archive:
        for key in ("screenMap", "cameraMap"):
            array_name = arrays[key]
            if array_name not in archive:
                raise ValueError(f"Calibration shading sidecar lacks array {array_name!r}.")
            values = np.asarray(archive[array_name], dtype=np.float32)
            metadata = (reference.get("metadata") or {}).get(key) or {}
            if metadata.get("shape") and list(values.shape) != metadata["shape"]:
                raise ValueError(f"Calibration shading sidecar shape mismatch for {key}.")
            if values.ndim != 2 or not np.isfinite(values).all() or np.any(values <= 0):
                raise ValueError(f"Calibration shading sidecar contains invalid {key} values.")
            result[key] = values.tolist()
    result.pop("mapSidecar", None)
    result.pop("screenMapPath", None)
    result.pop("cameraMapPath", None)
    return result


def _photometric_models_by_profile(mode_report, direct_profiles):
    """Select one renderer photometric model per exact capture profile.

    Flat-field shading models already contain a level response, so they take
    precedence over the lower-dimensional gray-swatch response fallback.
    """
    raw_shading = mode_report.get("shadingCalibration") or {}
    shading_by_profile = (raw_shading.get("byProcessingProfile", {})
                          if raw_shading.get("status") == "separate-profiles"
                          else {raw_shading.get("captureProfile"): raw_shading})
    result = {
        profile: model for profile, model in shading_by_profile.items()
        if profile in direct_profiles
        and model.get("status") in ("estimated", "provisional")
        and all(key in model for key in (
            "levels", "response", "blackCode", "screenMap", "cameraMap"))
    }
    response = mode_report.get("photometricResponse") or {}
    renderer_responses = response.get("rendererModelsByProcessingProfile", {})
    for profile in sorted(set(direct_profiles) - set(result)):
        candidate = renderer_responses.get(profile)
        if (candidate and candidate.get("status") in ("estimated", "provisional")
                and all(key in candidate for key in (
                    "levels", "response", "blackCode", "screenMap", "cameraMap"))):
            result[profile] = candidate
    return result


def _capture_processing_profile(item, decoder):
    """Return the identity and applied settings for the actual decoded path."""
    if decoder == "lossless-camera2-yuv420":
        profile = item.get("diagnosticProfile") or {}
        profile_id = _processing_profile_id(
            "lossless-yuv420-diagnostic", item, diagnostic=True)
    else:
        profile = item.get("profile") or {}
        profile_id = _processing_profile_id("high-speed-h264", item)
    return profile_id, profile


def _pose_from_points(points_path, camera, distortion):
    with np.load(points_path, allow_pickle=False) as data:
        object_points = np.asarray(data["object"], dtype=np.float64).reshape(-1, 3)
        image_points = np.asarray(data["image"], dtype=np.float64).reshape(-1, 2)
        source_pose = int(np.asarray(data["pose"]).reshape(-1)[0])
    if len(object_points) < 6 or image_points.shape != (len(object_points), 2):
        raise ValueError(f"Not enough paired marker points in {points_path}.")
    ok, rotation, translation = cv2.solvePnP(
        object_points, image_points, camera, distortion, flags=cv2.SOLVEPNP_SQPNP)
    if not ok:
        raise ValueError(f"PnP failed for {points_path}.")
    try:
        rotation, translation = cv2.solvePnPRefineLM(
            object_points, image_points, camera, distortion, rotation, translation)
    except cv2.error:
        pass
    projected = cv2.projectPoints(object_points, rotation, translation,
                                  camera, distortion)[0].reshape(-1, 2)
    errors = np.linalg.norm(projected - image_points, axis=1)
    return {"sourcePose": source_pose,
            "rotationVector": rotation.reshape(3).astype(float).tolist(),
            "translationVector": translation.reshape(3).astype(float).tolist(),
            "markerRmsPx": float(np.sqrt(np.mean(errors ** 2))),
            "markerPoints": int(len(errors))}


def _relative(path, root):
    return os.path.relpath(str(Path(path).resolve()), str(root.resolve()))


def prepare(calibration_path: Path, output_dir: Path, *, mode="720p240", max_frames=12,
            start_fraction=0.15, end_fraction=0.85, scoring_erosion_px=4):
    calibration_path = Path(calibration_path).resolve()
    output_dir = Path(output_dir).resolve()
    if not (0 <= start_fraction < end_fraction <= 1):
        raise ValueError("Frame window must satisfy 0 <= start < end <= 1.")
    if max_frames < 1 or scoring_erosion_px < 0:
        raise ValueError("max_frames must be positive and scoring erosion nonnegative.")
    report = json.loads(calibration_path.read_text())
    mode_report = report["modes"][mode]
    if "shadingCalibration" in mode_report:
        mode_report = dict(mode_report)
        mode_report["shadingCalibration"] = _resolve_shading_sidecar(
            mode_report["shadingCalibration"], calibration_path.parent)
    solution = mode_report["solution"]
    camera_matrix = np.asarray(solution["cameraMatrix"], dtype=np.float64)
    distortion = np.asarray(solution["distortionOpenCV"], dtype=np.float64).reshape(-1)
    image_size = tuple(map(int, solution["imageSize"]))
    display_info = report["display"]
    display_pixels = tuple(map(int, display_info["geometry"][:2]))
    display_mm = tuple(map(float, display_info["mm"]))
    radius_mm = float(display_info["radiusMm"])
    if min(*image_size, *display_pixels) <= 0 or min(*display_mm) <= 0:
        raise ValueError("Camera and display geometry must be positive.")
    camera_root = np.asarray(camera_matrix, dtype=np.float64)
    distortion_root = distortion

    sequences = mode_report.get("directAlignmentCaptureSequences") or []
    if not sequences:
        raise ValueError(f"Calibration has no direct-alignment sequences for mode {mode}.")
    sequence_items = [item for sequence in sequences
                      for item in sequence.get("captures", []) if item.get("status") != "failed"]
    use_lossless = bool(sequence_items)
    lossless_fallback_reason = None
    relevant_profile_keys = ("exposureTimeNs", "iso", "focusDistanceDiopters", "cropRegion",
                             "videoStabilizationMode", "opticalStabilizationMode", "awbMode",
                             "colorCorrectionGains", "colorCorrectionTransform")
    reference_yuv_profile = None
    for item in sequence_items:
        yuv_path = item.get("losslessYuvPath")
        if item.get("losslessYuvEligibility") != "eligible" or not yuv_path or not Path(yuv_path).is_file():
            use_lossless = False
            lossless_fallback_reason = "lossless YUV was not eligible for every direct-alignment target"
            break
        yuv_profile = item.get("diagnosticProfile") or {}
        profile_signature = {key: yuv_profile.get(key) for key in relevant_profile_keys
                             if yuv_profile.get(key) is not None}
        if reference_yuv_profile is None:
            reference_yuv_profile = profile_signature
        elif profile_signature != reference_yuv_profile:
            use_lossless = False
            lossless_fallback_reason = "lossless YUV applied camera settings differ across targets"
            break
        try:
            header = decode_yuv420_zlib(yuv_path, max_frames=1)
        except (ValueError, OSError, zlib.error) as error:
            use_lossless = False
            lossless_fallback_reason = f"lossless YUV preflight failed: {error}"
            break
        if (header["width"], header["height"]) != image_size:
            use_lossless = False
            lossless_fallback_reason = (
                f"lossless YUV size {(header['width'], header['height'])} does not match "
                f"calibrated mode size {image_size}")
            break
    output_dir.mkdir(parents=True, exist_ok=True)
    bursts_dir = output_dir / "bursts"
    masks_dir = output_dir / "masks"
    bursts_dir.mkdir(exist_ok=True)
    masks_dir.mkdir(exist_ok=True)

    pose_records = {}
    point_solutions = {}
    pose_point_paths = {}
    marker_estimates_by_pose = {}
    pending = []
    for sequence_index, sequence in enumerate(sequences):
        pose_id = int(sequence["pose"])
        for capture_index, item in enumerate(sequence.get("captures", [])):
            if item.get("status") == "failed":
                continue
            video_path = Path(item["videoPath"]).resolve()
            target_path = Path(item["targetPath"]).resolve()
            if not video_path.is_file() or not target_path.is_file():
                raise FileNotFoundError(f"Direct capture is missing its video or target: {item.get('id')}.")
            expected_hash = item.get("targetSha256")
            actual_hash = hashlib.sha256(target_path.read_bytes()).hexdigest()
            if expected_hash and actual_hash != expected_hash:
                raise ValueError(f"Target hash mismatch for {target_path}.")
            points_path = video_path.parent / f"{mode}-points.npz"
            if not points_path.is_file():
                raise FileNotFoundError(f"Marker points are missing beside the direct clip: {points_path}.")
            cache_key = str(points_path.resolve())
            if cache_key not in point_solutions:
                point_solutions[cache_key] = _pose_from_points(points_path, camera_root,
                                                               distortion_root)
            pose_estimate = point_solutions[cache_key]
            seen_paths = pose_point_paths.setdefault(pose_id, set())
            if cache_key not in seen_paths:
                marker_estimates_by_pose.setdefault(pose_id, []).append(pose_estimate)
                seen_paths.add(cache_key)
            decoded, frames = _stable_luma(item, max_frames, start_fraction, end_fraction,
                                           expected_size=image_size, use_lossless=use_lossless,
                                           dataset_fallback_reason=lossless_fallback_reason)
            if (decoded["width"], decoded["height"]) != image_size:
                raise ValueError(f"Decoded clip size {(decoded['width'], decoded['height'])} "
                                 f"does not match calibrated mode size {image_size}: {video_path}.")
            robust_mean = (frames.mean(axis=0, dtype=np.float32) if item.get("frameWindow") is not None
                           else _trimmed_mean(frames))
            burst_name = f"pose-{pose_id:03d}-capture-{len(pending)+1:05d}.npz"
            burst_path = bursts_dir / burst_name
            np.savez_compressed(burst_path, frames=frames, robustMean=robust_mean,
                                frameIndices=np.asarray([frame["frameIndex"]
                                                         for frame in decoded["frames"]],
                                                        dtype=np.int32),
                                timestampsNs=np.asarray([frame.get("timestampNs", -1)
                                                         for frame in decoded["frames"]],
                                                        dtype=np.int64))
            target_pattern_id = item.get(
                "id", item.get("target", f"pattern-{capture_index+1:03d}"))
            capture_id = f"capture-{len(pending)+1:05d}"
            processing_profile_id, applied_profile = _capture_processing_profile(
                item, decoded["decoder"])
            record = {
                "pose": pose_id,
                # The same target may be captured at multiple exposure/ISO
                # settings. Keep each observation addressable in the viewer
                # while preserving the original target suffix used by fit
                # variant selection (texture-01/02/03, sharp, and so on).
                "patternId": f"{capture_id}::{target_pattern_id}",
                "targetPatternId": target_pattern_id,
                "captureId": capture_id,
                "band": int(item.get("band", 0)),
                "family": item.get("family", "smooth"),
                "stage": item.get("stage"),
                "variant": item.get("variant"),
                "boundaryPattern": item.get("boundaryPattern"),
                "inverted": bool(item.get("inverted", False)),
                "targetPath": _relative(target_path, output_dir),
                "targetSha256": actual_hash,
                "burstPath": _relative(burst_path, output_dir),
                "scoringMaskPath": _relative(masks_dir / f"pose-{pose_id:03d}.png", output_dir),
                "rawVideoPath": str(video_path),
                "losslessYuvPath": item.get("losslessYuvPath"),
                "losslessYuvEligibility": item.get("losslessYuvEligibility"),
                "frameCount": int(decoded["frameCount"]),
                "selectedFrameIndices": [frame.get("frameIndex") for frame in decoded["frames"]],
                "decoder": decoded["decoder"],
                "losslessYuvFallbackCause": decoded.get("losslessYuvFallbackReason"),
                "profile": applied_profile,
                "videoProcessingProfile": item.get("profile"),
                "yuvDiagnosticProfile": item.get("diagnosticProfile"),
                "processingProfileId": processing_profile_id,
                "markerPoseRmsPx": pose_estimate["markerRmsPx"],
                "sourceFolder": str(video_path.parent),
                "exposureTimeNs": applied_profile.get("exposureTimeNs"),
                "iso": applied_profile.get("iso"),
            }
            pose_records.setdefault(pose_id, pose_estimate)
            pending.append(record)

    if not pending:
        raise ValueError("No complete direct-alignment clips were available to decode.")

    per_pose_marker = []
    all_marker_squared = 0.0
    all_marker_points = 0
    for pose_id, estimates in sorted(marker_estimates_by_pose.items()):
        count = sum(item["markerPoints"] for item in estimates)
        squared = sum(item["markerRmsPx"] ** 2 * item["markerPoints"] for item in estimates)
        rms = float(np.sqrt(squared / count))
        all_marker_squared += squared
        all_marker_points += count
        per_pose_marker.append({"pose": pose_id, "markerPoints": count,
                                "reprojectionRmsPx": rms,
                                "sourceViews": len(estimates)})
    marker_geometry_baseline = {
        "source": "saved mode marker points with accepted intrinsics and solvePnPRefineLM",
        "pooledReprojectionRmsPx": float(np.sqrt(all_marker_squared / all_marker_points)),
        "worstPoseReprojectionRmsPx": max(item["reprojectionRmsPx"] for item in per_pose_marker),
        "totalMarkerPoints": all_marker_points,
        "poses": per_pose_marker,
    }

    poses = []
    for pose_id, estimate in sorted(pose_records.items()):
        rotation = estimate["rotationVector"]
        translation = estimate["translationVector"]
        poses.append({"id": pose_id,
                      "initialRotationVector": rotation,
                      "initialTranslationVector": translation,
                      "referenceRotationVector": rotation,
                      "referenceTranslationVector": translation,
                      "referenceMarkerRmsPx": estimate["markerRmsPx"],
                      "referenceMarkerPointCount": estimate["markerPoints"]})
        _, _, valid = camera_to_display_map(
            camera_matrix, distortion, np.asarray(rotation), np.asarray(translation),
            image_size, display_pixels, display_mm, radius_mm)
        if scoring_erosion_px:
            radius = scoring_erosion_px
            valid = cv2.erode(valid.astype(np.uint8),
                              np.ones((2 * radius + 1, 2 * radius + 1), np.uint8)) > 0
        mask_path = masks_dir / f"pose-{pose_id:03d}.png"
        if not cv2.imwrite(str(mask_path), valid.astype(np.uint8) * 255):
            raise OSError(f"Could not save scoring mask {mask_path}.")

    # Estimate a screen-footprint reference from the nonrepeating captures at
    # each pose; the marker projection remains the fixed optimization support.
    for pose_id in pose_records:
        observations = []
        for record in pending:
            if record["pose"] != pose_id:
                continue
            with np.load(output_dir / record["burstPath"]) as burst:
                observations.append({"measurement": burst["robustMean"].astype(np.float32)})
        pose_estimate = pose_records[pose_id]
        _, _, expected_screen_mask = camera_to_display_map(
            camera_matrix, distortion, np.asarray(pose_estimate["rotationVector"]),
            np.asarray(pose_estimate["translationVector"]), image_size,
            display_pixels, display_mm, radius_mm)
        signed_distance, boundary_summary = observed_screen_signed_distance(
            observations, expected_aspect=display_mm[0] / display_mm[1],
            expected_screen_mask=expected_screen_mask)
        if signed_distance is None:
            for record in pending:
                if record["pose"] == pose_id:
                    record["observedScreenMaskAvailable"] = False
                    record["observedScreenMaskFailure"] = boundary_summary["reason"]
            continue
        silhouette = np.uint8(signed_distance > 0) * 255
        path = masks_dir / f"pose-{pose_id:03d}-observed-screen.png"
        if not cv2.imwrite(str(path), silhouette):
            raise OSError(f"Could not save observed screen mask {path}.")
        for record in pending:
            if record["pose"] == pose_id:
                record["observedScreenMaskPath"] = _relative(path, output_dir)
                record["observedScreenMaskAvailable"] = True
                record["observedScreenMaskThresholdCode"] = boundary_summary["thresholdCode"]
                record["observedScreenMaskSourceSignal"] = boundary_summary["sourceSignal"]
                record["observedScreenMaskSeparationScore"] = boundary_summary["separationScore"]

    direct_profiles = {row["processingProfileId"] for row in pending}
    photometric_models_by_profile = _photometric_models_by_profile(
        mode_report, direct_profiles)
    raw_noise_model = mode_report.get("noiseModel") or {}
    available_noise_models = (raw_noise_model.get("byProcessingProfile", {})
                              if raw_noise_model.get("status") == "separate-profiles"
                              else {raw_noise_model.get("captureProfile"): raw_noise_model})
    noise_models_by_profile = {
        profile: model for profile, model in available_noise_models.items()
        if profile in direct_profiles and model.get("status") in ("estimated", "provisional")
        and (model.get("parameters") or {}).get("values") is not None
    }
    dataset = {
        "schema": "monitor-direct-alignment-dataset/v1",
        "sourceCalibration": str(calibration_path),
        "cameraMode": mode,
        "display": {"name": display_info.get("name"), "pixels": list(display_pixels),
                    "physicalSizeMm": list(display_mm), "radiusMm": radius_mm},
        "camera": {"imageSize": list(image_size), "cameraMatrix": camera_matrix.tolist(),
                   "initialCameraMatrix": camera_matrix.tolist(),
                   "distortionOpenCV": distortion.tolist()},
        "imageFormation": {"sigmaPx": float((mode_report.get("effectivePsf") or {}).get("sigmaPx", 0.0)),
                           "framesPerBurst": max_frames,
                           "stableFrameWindowFraction": [start_fraction, end_fraction],
                           "robustAverage": "per-pixel trimmed mean; originals referenced by rawVideoPath"},
        "photometricModelsByProfile": photometric_models_by_profile,
        "noiseModelsByProfile": noise_models_by_profile,
        "captureSourceProfile": ("lossless-camera2-yuv420" if use_lossless
                                 else "opencv-h264-fallback"),
        "losslessYuvFallbackReason": lossless_fallback_reason,
        "scoringMaskSource": f"marker-PnP projection eroded by {scoring_erosion_px} px",
        "geometryReferenceLabel": "marker PnP reference; not ground truth",
        "poseReferenceType": "accepted-keypoint-marker-PnP",
        "markerGeometryBaseline": marker_geometry_baseline,
        "poses": poses,
        "captures": pending,
    }
    (output_dir / "dataset.json").write_text(json.dumps(dataset, indent=2) + "\n")
    return {"dataset": str(output_dir / "dataset.json"), "poses": len(poses),
            "captures": len(pending),
            "losslessYuvCaptures": sum(row["decoder"] == "lossless-camera2-yuv420" for row in pending),
            "h264FallbackCaptures": sum(row["decoder"] == "opencv-h264-fallback" for row in pending),
            "pooledMarkerReprojectionRmsPx": marker_geometry_baseline["pooledReprojectionRmsPx"],
            "worstPoseMarkerReprojectionRmsPx": marker_geometry_baseline["worstPoseReprojectionRmsPx"],
            "markerGeometryBaseline": marker_geometry_baseline}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calibration", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", default="720p240")
    parser.add_argument("--max-frames", type=int, default=12)
    parser.add_argument("--start-fraction", type=float, default=.15)
    parser.add_argument("--end-fraction", type=float, default=.85)
    parser.add_argument("--scoring-erosion-px", type=int, default=4)
    args = parser.parse_args()
    result = prepare(args.calibration, args.output, mode=args.mode,
                     max_frames=args.max_frames, start_fraction=args.start_fraction,
                     end_fraction=args.end_fraction,
                     scoring_erosion_px=args.scoring_erosion_px)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
