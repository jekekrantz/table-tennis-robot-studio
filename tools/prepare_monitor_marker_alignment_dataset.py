#!/usr/bin/env python3
"""Prepare direct-alignment data from saved marker-calibration still captures."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

import cv2
import numpy as np

try:
    from .monitor_camera_calibration import surface_points
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:
    from monitor_camera_calibration import surface_points
    from synthetic_monitor_geometry import camera_to_display_map


def _solve_pose(objects, images, camera, distortion):
    ok, rotation, translation = cv2.solvePnP(
        objects, images, camera, distortion, flags=cv2.SOLVEPNP_SQPNP)
    if not ok:
        raise ValueError("PnP failed while pooling marker observations at a stationary pose.")
    try:
        rotation, translation = cv2.solvePnPRefineLM(
            objects, images, camera, distortion, rotation, translation)
    except cv2.error:
        pass
    projected = cv2.projectPoints(objects, rotation, translation, camera, distortion)[0].reshape(-1, 2)
    errors = np.linalg.norm(projected - images, axis=1)
    return rotation.reshape(3), translation.reshape(3), errors


def _scaled_camera(matrix, scale):
    result = np.asarray(matrix, dtype=np.float64).copy()
    result[0, :] *= scale
    result[1, :] *= scale
    result[0, 2] += (scale - 1.) * .5
    result[1, 2] += (scale - 1.) * .5
    return result


def _capture_rows(root, exposure_time_ns, iso):
    rows = []
    for folder in sorted(root.glob("position-*-capture-*")):
        match = re.search(r"capture-(\d+)$", folder.name)
        if not match or not (folder / "full-res-points.npz").is_file():
            continue
        capture_id = int(match.group(1))
        operations_path = folder / "still-operation.json"
        if not operations_path.is_file():
            continue
        operations = json.loads(operations_path.read_text())
        paths = sorted(folder.glob("*-full-res-*.jpg"))
        selected = []
        for path in paths:
            index_match = re.search(r"full-res-(\d+)", path.name)
            if not index_match:
                continue
            index = int(index_match.group(1))
            if index >= len(operations):
                continue
            applied = operations[index].get("appliedSettings") or {}
            if (int(applied.get("exposureTimeNs", -1)) == int(exposure_time_ns) and
                    int(applied.get("iso", -1)) == int(iso)):
                selected.append(path)
        if len(selected) < 2:
            continue
        with np.load(folder / "full-res-points.npz", allow_pickle=False) as archive:
            objects = np.asarray(archive["object"], dtype=np.float64).reshape(-1, 3)
            images = np.asarray(archive["image"], dtype=np.float64).reshape(-1, 2)
            source_pose = int(np.asarray(archive["pose"]).reshape(-1)[0])
        if len(objects) < 6 or images.shape != (len(objects), 2):
            continue
        rows.append({"folder": folder, "captureId": capture_id, "sourcePose": source_pose,
                     "objects": objects, "images": images,
                     "stillPaths": selected[:2],
                     "targetPath": root / f"target-{capture_id:02d}.png"})
    return rows


def prepare(calibration_path: Path, output_dir: Path, *, exposure_time_ns=33_334_000,
            iso=100, scale=.25, sigma_fullres_px=1.6, scoring_erosion_px=4):
    calibration_path = Path(calibration_path).resolve()
    output_dir = Path(output_dir).resolve()
    root = calibration_path.parent
    if not 0 < scale <= 1 or scoring_erosion_px < 0 or sigma_fullres_px < 0:
        raise ValueError("Scale must be in (0,1], and blur/erosion values must be nonnegative.")
    calibration = json.loads(calibration_path.read_text())
    mode = calibration["modes"]["full-res"]
    solution = mode["solution"]
    camera_full = np.asarray(solution["cameraMatrix"], dtype=np.float64)
    distortion = np.asarray(solution["distortionOpenCV"], dtype=np.float64).reshape(-1)
    full_size = tuple(map(int, solution["imageSize"]))
    camera_size = tuple(int(round(value * scale)) for value in full_size)
    camera = _scaled_camera(camera_full, scale)
    display_info = calibration["display"]
    display_size = tuple(map(int, display_info["geometry"][:2]))
    display_mm = tuple(map(float, display_info["mm"]))
    radius_mm = float(display_info["radiusMm"])
    captures = _capture_rows(root, exposure_time_ns, iso)
    if not captures:
        raise ValueError(f"No captures have at least two stills at {exposure_time_ns} ns / ISO {iso}.")
    target_rows = [row for row in captures if row["targetPath"].is_file()]
    captures = target_rows
    if not captures:
        raise ValueError("No selected still captures have matching saved monitor targets.")

    source_pose_ids = sorted({row["sourcePose"] for row in captures})
    pose_id_by_source = {source: index + 1 for index, source in enumerate(source_pose_ids)}
    captures_by_pose = {pose_id: sorted(
        (row for row in captures if row["sourcePose"] == source),
        key=lambda row: row["captureId"])
        for source, pose_id in pose_id_by_source.items()}
    pose_rows = []
    pose_parameters = {}
    marker_pose_reports = []
    for source_pose, pose_id in pose_id_by_source.items():
        group = captures_by_pose[pose_id]
        objects = np.concatenate([row["objects"] for row in group])
        images = np.concatenate([row["images"] for row in group])
        rotation, translation, errors = _solve_pose(objects, images, camera_full, distortion)
        pose_parameters[pose_id] = (rotation, translation)
        capture_reports = []
        for row in group:
            projected = cv2.projectPoints(row["objects"], rotation, translation,
                                          camera_full, distortion)[0].reshape(-1, 2)
            residual = np.linalg.norm(projected - row["images"], axis=1)
            capture_reports.append({"capture": row["captureId"], "points": int(len(residual)),
                                    "pooledPoseRmsPx": float(np.sqrt(np.mean(residual ** 2)))})
        marker_pose_reports.append({"pose": pose_id, "sourcePose": source_pose,
                                    "markerPoints": int(len(errors)),
                                    "reprojectionRmsPx": float(np.sqrt(np.mean(errors ** 2))),
                                    "captures": capture_reports})
        pose_rows.append({"id": pose_id, "sourcePoseId": source_pose,
                          "initialRotationVector": rotation.tolist(),
                          "initialTranslationVector": translation.tolist(),
                          "referenceRotationVector": rotation.tolist(),
                          "referenceTranslationVector": translation.tolist(),
                          "referenceMarkerRmsPx": float(np.sqrt(np.mean(errors ** 2)))})

    output_dir.mkdir(parents=True, exist_ok=True)
    targets_dir, bursts_dir, masks_dir = (output_dir / name for name in ("targets", "bursts", "masks"))
    for directory in (targets_dir, bursts_dir, masks_dir):
        directory.mkdir(exist_ok=True)
    per_pose_counts = {pose: len(group) for pose, group in captures_by_pose.items()}
    pattern_rows = []
    profile_id = f"jpeg-still|exposure-{int(exposure_time_ns)}ns|iso-{int(iso)}"
    mask_paths = {}
    for pose_id, group in captures_by_pose.items():
        rotation, translation = pose_parameters[pose_id]
        _, _, valid = camera_to_display_map(camera, distortion, rotation, translation,
                                            camera_size, display_size, display_mm, radius_mm)
        if scoring_erosion_px:
            kernel = np.ones((2 * scoring_erosion_px + 1, 2 * scoring_erosion_px + 1), np.uint8)
            valid = cv2.erode(valid.astype(np.uint8), kernel) > 0
        mask_path = masks_dir / f"pose-{pose_id:03d}.png"
        if not cv2.imwrite(str(mask_path), valid.astype(np.uint8) * 255):
            raise OSError(f"Could not write scoring mask {mask_path}.")
        mask_paths[pose_id] = mask_path
        count = len(group)
        for index, row in enumerate(group):
            if count >= 3:
                suffix = ("texture-01", "texture-02")[index] if index < 2 else "texture-03"
            elif count == 2:
                suffix = "texture-01" if index == 0 else "texture-03"
            else:
                suffix = "texture-01"
            target_name = f"target-{row['captureId']:03d}.png"
            target = cv2.imread(str(row["targetPath"]), cv2.IMREAD_GRAYSCALE)
            if target is None or target.shape != (display_size[1], display_size[0]):
                raise ValueError(f"Target shape mismatch for {row['targetPath']}.")
            target_out = targets_dir / target_name
            if not cv2.imwrite(str(target_out), target):
                raise OSError(f"Could not write target {target_out}.")
            frames = []
            still_settings = []
            for still_path in row["stillPaths"]:
                frame = cv2.imread(str(still_path), cv2.IMREAD_GRAYSCALE)
                if frame is None or frame.shape != full_size[::-1]:
                    raise ValueError(f"Still shape mismatch for {still_path}.")
                frame = cv2.resize(frame, camera_size, interpolation=cv2.INTER_AREA)
                frames.append(frame)
                index_still = int(re.search(r"full-res-(\d+)", still_path.name).group(1))
                operation = json.loads((row["folder"] / "still-operation.json").read_text())[index_still]
                still_settings.append(operation.get("appliedSettings") or {})
            burst_path = bursts_dir / f"capture-{row['captureId']:03d}.npz"
            frames = np.stack(frames, axis=0).astype(np.uint8)
            np.savez_compressed(burst_path, frames=frames,
                                robustMean=frames.astype(np.float32).mean(axis=0))
            pattern_id = f"band-01-target-{row['captureId']:03d}-{suffix}"
            pattern_rows.append({"pose": pose_id, "patternId": pattern_id, "band": 1,
                                 "family": "smooth", "captureId": row["captureId"],
                                 "sourcePoseId": row["sourcePose"],
                                 "processingProfileId": profile_id,
                                 "targetPath": str(target_out.relative_to(output_dir)),
                                 "burstPath": str(burst_path.relative_to(output_dir)),
                                 "scoringMaskPath": str(mask_paths[pose_id].relative_to(output_dir)),
                                 "sourceStillPaths": [str(path) for path in row["stillPaths"]],
                                 "exposureTimeNs": int(exposure_time_ns), "iso": int(iso),
                                 "focusDistanceDiopters": still_settings[0].get("focusDistanceDiopters"),
                                 "frameCount": int(len(frames)),
                                 "startingPhotometricRmsCode": None})

    point_count = sum(row["markerPoints"] for row in marker_pose_reports)
    squared_sum = sum(row["markerPoints"] * row["reprojectionRmsPx"] ** 2
                      for row in marker_pose_reports)
    pooled_rms_full = float(np.sqrt(squared_sum / point_count))
    baseline = {"source": "pooled saved marker correspondences under accepted full-res intrinsics",
                "pooledReprojectionRmsPx": pooled_rms_full,
                "worstPoseReprojectionRmsPx": max(row["reprojectionRmsPx"] for row in marker_pose_reports),
                "acceptedCalibrationPooledReprojectionRmsPx": solution.get("fitRmsPx"),
                "acceptedCalibrationWorstHeldOutRmsPx": solution.get("worstHeldOutRmsPx"),
                "selectedDataPooledReprojectionRmsPx": pooled_rms_full,
                "totalMarkerPoints": int(point_count), "poses": marker_pose_reports}
    manifest = {
        "schema": "synthetic-monitor-alignment/v1",
        "datasetKind": "real-marker-calibration-direct-alignment",
        "sourceCalibration": str(calibration_path),
        "sourceCaptureSession": str(root),
        "poseReferenceType": "accepted-keypoint-marker-PnP",
        "geometryReferenceLabel": "accepted keypoint calibration; pooled stationary-pose marker PnP",
        "patternManifest": None,
        "display": {"pixels": list(display_size), "physicalSizeMm": list(display_mm),
                    "radiusMm": radius_mm},
        "camera": {"imageSize": list(camera_size), "cameraMatrix": camera.tolist(),
                   "initialCameraMatrix": camera.tolist(), "distortionOpenCV": distortion.tolist(),
                   "sourceImageSize": list(full_size), "imageScale": float(scale)},
        "imageFormation": {"sigmaPx": float(sigma_fullres_px * scale),
                           "sigmaFullResolutionPx": float(sigma_fullres_px),
                           "captureRenderer": "supersampled-2x",
                           "framesPerBurst": 2, "measurementDtype": "uint8",
                           "sourceFormat": "Camera2 full-resolution JPEG, first two stills per target"},
        "photometricModelsByProfile": {}, "noiseModelsByProfile": {},
        "scoringMaskSource": f"accepted marker pose projection eroded {scoring_erosion_px}px",
        "markerGeometryBaseline": baseline,
        "captureProfile": {"exposureTimeNs": int(exposure_time_ns), "iso": int(iso),
                           "focusDistanceDiopters": still_settings[0].get("focusDistanceDiopters")},
        "poses": pose_rows, "captures": pattern_rows,
    }
    (output_dir / "dataset.json").write_text(json.dumps(manifest, indent=2) + "\n")
    report = {"dataset": str(output_dir), "poses": len(pose_rows),
              "captures": len(pattern_rows), "frames": sum(row["frameCount"] for row in pattern_rows),
              "captureProfile": manifest["captureProfile"], "markerGeometryBaseline": baseline,
              "trainingPatternCaptures": sum(row["patternId"].endswith(("texture-01", "texture-02"))
                                              for row in pattern_rows),
              "heldOutPatternCaptures": sum(row["patternId"].endswith("texture-03")
                                             for row in pattern_rows)}
    (output_dir / "prepare-report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calibration", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--exposure-time-ns", type=int, default=33_334_000)
    parser.add_argument("--iso", type=int, default=100)
    parser.add_argument("--scale", type=float, default=.25)
    parser.add_argument("--sigma-fullres-px", type=float, default=1.6)
    parser.add_argument("--scoring-erosion-px", type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(prepare(args.calibration, args.output,
                             exposure_time_ns=args.exposure_time_ns,
                             iso=args.iso, scale=args.scale,
                             sigma_fullres_px=args.sigma_fullres_px,
                             scoring_erosion_px=args.scoring_erosion_px), indent=2))


if __name__ == "__main__":
    main()
