#!/usr/bin/env python3
"""Compare rendered monitor targets with the matching captured calibration stills.

This is a diagnostic for the existing marker-calibration dataset, not a
photometric calibration fit. It uses the accepted full-resolution intrinsics,
per-capture marker points for a pose estimate, and the target numbered to
match each capture. Per-image gain and offset are fitted only to expose how
much residual remains after a simple global exposure/response adjustment.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import cv2
import numpy as np

try:
    from .monitor_camera_calibration import surface_points
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:
    from monitor_camera_calibration import surface_points
    from synthetic_monitor_geometry import camera_to_display_map


def _fit_photometric(prediction, measurement, mask, stride):
    selected = mask[::stride, ::stride]
    x = prediction[::stride, ::stride][selected].astype(np.float64)
    y = measurement[::stride, ::stride][selected].astype(np.float64)
    matrix = np.column_stack((x, np.ones_like(x)))
    gain, offset = np.linalg.lstsq(matrix, y, rcond=None)[0]
    residual = y - (gain * x + offset)
    return {
        "gain": float(gain),
        "offsetCode": float(offset),
        "rmsCode": float(np.sqrt(np.mean(residual * residual))),
        "biasCode": float(np.mean(residual)),
        "p95AbsCode": float(np.quantile(np.abs(residual), 0.95)),
        "correlation": float(np.corrcoef(x, y)[0, 1]),
        "pixels": int(x.size),
    }


def _draw_montage(rows, output_path, width=1800):
    panels = []
    for row in rows:
        measured = cv2.imread(row["measurementPath"], cv2.IMREAD_GRAYSCALE)
        predicted = cv2.imread(row["predictionPath"], cv2.IMREAD_GRAYSCALE)
        residual = cv2.imread(row["residualPath"], cv2.IMREAD_GRAYSCALE)
        if measured is None or predicted is None or residual is None:
            continue
        small = [cv2.resize(image, (width // 3, int(image.shape[0] * (width // 3) / image.shape[1])))
                 for image in (measured, predicted, residual)]
        height = small[0].shape[0]
        labels = np.zeros((28, width), dtype=np.uint8)
        cv2.putText(labels, f"Capture {row['capture']} / pose {row['pose']}  "
                    f"marker {row['markerReprojectionRmsPx']:.2f}px  "
                    f"image {row['bestImageFit']['rmsCode']:.2f} codes  "
                    f"sigma {row['bestImageFit']['sigmaPx']:.2f}px",
                    (8, 20), cv2.FONT_HERSHEY_SIMPLEX, .48, 240, 1, cv2.LINE_AA)
        panels.append(np.vstack((labels, np.hstack(small))))
    if panels:
        cv2.imwrite(str(output_path), np.vstack(panels))


def diagnose(dataset_dir: Path, output_dir: Path, blur_sigmas=(0.0, 0.8, 1.6), stride=4):
    dataset_dir = dataset_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    calibration = json.loads((dataset_dir / "calibration.json").read_text())
    mode = calibration["modes"]["full-res"]
    solution = mode["solution"]
    camera = np.asarray(solution["cameraMatrix"], dtype=np.float64)
    distortion = np.asarray(solution["distortionOpenCV"], dtype=np.float64)
    image_size = tuple(solution["imageSize"])
    display = calibration["display"]
    display_pixels = display["geometry"][:2]
    display_mm = display["mm"]
    radius_mm = display["radiusMm"]

    capture_dirs = sorted(dataset_dir.glob("position-*-capture-*"))
    captures = []
    grid_xy = np.array([[x * (display_pixels[0] - 1), y * (display_pixels[1] - 1)]
                        for y in np.linspace(.05, .95, 9)
                        for x in np.linspace(.05, .95, 13)], dtype=np.float64)
    display_grid = surface_points(grid_xy, display_pixels, display_mm,
                                  radius_mm).astype(np.float64)
    projected_grids_by_pose = {}
    for folder in capture_dirs:
        match = re.search(r"capture-(\d+)$", folder.name)
        if not match:
            continue
        capture_id = int(match.group(1))
        target_path = dataset_dir / f"target-{capture_id:02d}.png"
        points_path = folder / "full-res-points.npz"
        still_paths = sorted(folder.glob("*-full-res-*.jpg"))
        if not target_path.exists() or not points_path.exists() or not still_paths:
            captures.append({"capture": capture_id, "folder": folder.name,
                             "status": "incomplete-target-points-or-stills"})
            continue
        with np.load(points_path) as points:
            object_points = points["object"].astype(np.float64)
            image_points = points["image"].astype(np.float64)
            pose_id = int(points["pose"])
        ok, rotation, translation = cv2.solvePnP(
            object_points, image_points, camera, distortion,
            flags=cv2.SOLVEPNP_ITERATIVE)
        if not ok:
            captures.append({"capture": capture_id, "folder": folder.name,
                             "pose": pose_id, "status": "pnp-failed"})
            continue
        try:
            rotation, translation = cv2.solvePnPRefineLM(
                object_points, image_points, camera, distortion, rotation, translation)
        except cv2.error:
            pass
        projected = cv2.projectPoints(object_points, rotation, translation,
                                      camera, distortion)[0].reshape(-1, 2)
        marker_errors = np.linalg.norm(projected - image_points, axis=1)
        marker_rms = float(np.sqrt(np.mean(marker_errors ** 2)))
        projected_grid = cv2.projectPoints(display_grid, rotation, translation,
                                           camera, distortion)[0].reshape(-1, 2)
        projected_grids_by_pose.setdefault(pose_id, []).append((capture_id, projected_grid))

        stills = [cv2.imread(str(path), cv2.IMREAD_GRAYSCALE).astype(np.float32)
                  for path in still_paths]
        operation_path = folder / "still-operation.json"
        operation = json.loads(operation_path.read_text()) if operation_path.exists() else []
        settings_by_name = {event.get("sourceName"): event.get("appliedSettings", {})
                            for event in operation if event.get("type") == "still-captured"}
        measurement = np.mean(stills, axis=0)
        source = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
        map_x, map_y, valid = camera_to_display_map(
            camera, distortion, rotation, translation, image_size,
            display_pixels, display_mm, radius_mm)
        # Exclude a narrow rim from the global photometric fit; retain the
        # original projection boundary for separate visual inspection.
        fit_mask = cv2.erode(valid.astype(np.uint8), np.ones((13, 13), np.uint8)) > 0
        predictions = []
        frame_fits = [[] for _ in still_paths]
        for sigma in blur_sigmas:
            prediction = cv2.remap(source, map_x, map_y, cv2.INTER_LINEAR,
                                   borderMode=cv2.BORDER_CONSTANT,
                                   borderValue=0).astype(np.float32)
            if sigma > 0:
                prediction = cv2.GaussianBlur(prediction, (0, 0), sigmaX=float(sigma))
            metrics = _fit_photometric(prediction, measurement, fit_mask, stride)
            predictions.append((metrics["rmsCode"], float(sigma), metrics, prediction))
            for frame_index, frame in enumerate(stills):
                frame_fits[frame_index].append(
                    (float(sigma), _fit_photometric(prediction, frame, fit_mask, stride)))
        _, best_sigma, best_metrics, best_prediction = min(predictions, key=lambda row: row[0])
        gain, offset = best_metrics["gain"], best_metrics["offsetCode"]
        adjusted = np.clip(gain * best_prediction + offset, 0, 255)
        signed = np.clip(128 + 2.0 * (measurement - adjusted), 0, 255).astype(np.uint8)
        measured_u8 = np.clip(measurement, 0, 255).astype(np.uint8)
        predicted_u8 = np.clip(adjusted, 0, 255).astype(np.uint8)
        measurement_path = output_dir / f"capture-{capture_id:02d}-measured.png"
        prediction_path = output_dir / f"capture-{capture_id:02d}-predicted.png"
        residual_path = output_dir / f"capture-{capture_id:02d}-residual.png"
        cv2.imwrite(str(measurement_path), measured_u8)
        cv2.imwrite(str(prediction_path), predicted_u8)
        cv2.imwrite(str(residual_path), signed)
        frame_reports = []
        for frame_index, (path, candidates) in enumerate(zip(still_paths, frame_fits)):
            frame_sigma, frame_metrics = min(candidates, key=lambda row: row[1]["rmsCode"])
            settings = settings_by_name.get(path.name, {})
            frame_reports.append({
                "file": path.name,
                "exposureTimeNs": settings.get("exposureTimeNs"),
                "iso": settings.get("iso"),
                "bestImageFit": {"sigmaPx": frame_sigma, **frame_metrics},
            })
        captures.append({
            "capture": capture_id, "folder": folder.name, "pose": pose_id,
            "target": target_path.name, "stillCount": len(still_paths),
            "markerPointCount": int(len(object_points)),
            "markerReprojectionRmsPx": marker_rms,
            "markerReprojectionP95Px": float(np.quantile(marker_errors, .95)),
            "screenPixels": int(valid.sum()), "scoredPixels": int(fit_mask.sum()),
            "frames": frame_reports,
            "imageFits": [{"sigmaPx": sigma, **metrics}
                          for _, sigma, metrics, _ in predictions],
            "bestImageFit": {"sigmaPx": best_sigma, **best_metrics},
            "measurementPath": str(measurement_path),
            "predictionPath": str(prediction_path),
            "residualPath": str(residual_path),
            "status": "ok",
        })
        print(f"capture {capture_id:02d}/{len(capture_dirs):02d} pose={pose_id} "
              f"markers={marker_rms:.3f}px image={best_metrics['rmsCode']:.2f} codes "
              f"sigma={best_sigma:.2f}px corr={best_metrics['correlation']:.3f}",
              flush=True)

    complete = [row for row in captures if row.get("status") == "ok"]
    frame_reports = [frame for capture in complete for frame in capture.get("frames", [])]
    by_pose = {}
    for row in complete:
        by_pose.setdefault(row["pose"], []).append(row)
    poses = []
    for pose, rows in sorted(by_pose.items()):
        grid_views = projected_grids_by_pose.get(pose, [])
        grid_displacements = [float(np.sqrt(np.mean(np.sum((grid_views[i][1] - grid_views[j][1]) ** 2,
                                                           axis=1))))
                              for i in range(len(grid_views))
                              for j in range(i + 1, len(grid_views))]
        poses.append({
            "pose": pose, "captures": [row["capture"] for row in rows],
            "meanMarkerReprojectionRmsPx": float(np.mean([row["markerReprojectionRmsPx"] for row in rows])),
            "meanImageRmsCode": float(np.mean([row["bestImageFit"]["rmsCode"] for row in rows])),
            "worstImageRmsCode": float(max(row["bestImageFit"]["rmsCode"] for row in rows)),
            "medianBestSigmaPx": float(np.median([row["bestImageFit"]["sigmaPx"] for row in rows])),
            "pairwiseMarkerPoseGridRmsPx": grid_displacements,
            "meanPairwiseMarkerPoseGridRmsPx": float(np.mean(grid_displacements)) if grid_displacements else None,
        })
    summary = {
        "schema": "monitor-real-marker-direct-diagnostic/v1",
        "dataset": str(dataset_dir), "intrinsicsSource": "calibration.json:modes.full-res.solution",
        "poseSource": "full-res-points.npz per capture, solvePnPRefineLM",
        "targetAssociation": "capture-NN to target-NN; verified visually for capture 01",
        "display": display, "cameraImageSize": list(image_size),
        "blurSigmaCandidatesPx": list(map(float, blur_sigmas)),
        "photometricFit": "single affine gain and offset per capture, fitted on eroded screen projection",
        "capturesFound": len(capture_dirs), "capturesComplete": len(complete),
        "poses": poses,
        "aggregate": {
            "medianMarkerReprojectionRmsPx": float(np.median([r["markerReprojectionRmsPx"] for r in complete])) if complete else None,
            "pooledMarkerReprojectionRmsPx": float(np.sqrt(np.mean([
                r["markerReprojectionRmsPx"] ** 2 for r in complete]))) if complete else None,
            "medianDirectImageRmsCode": float(np.median([r["bestImageFit"]["rmsCode"] for r in complete])) if complete else None,
            "pooledDirectImageRmsCode": float(np.sqrt(np.mean([
                r["bestImageFit"]["rmsCode"] ** 2 for r in complete]))) if complete else None,
            "medianImageCorrelation": float(np.median([r["bestImageFit"]["correlation"] for r in complete])) if complete else None,
            "stillFrames": len(frame_reports),
            "medianDirectFrameImageRmsCode": float(np.median([
                frame["bestImageFit"]["rmsCode"] for frame in frame_reports])) if frame_reports else None,
            "medianFrameImageCorrelation": float(np.median([
                frame["bestImageFit"]["correlation"] for frame in frame_reports])) if frame_reports else None,
            "observedExposureTimesNs": sorted({frame["exposureTimeNs"] for frame in frame_reports
                                                if frame["exposureTimeNs"] is not None}),
            "observedIsoValues": sorted({frame["iso"] for frame in frame_reports
                                         if frame["iso"] is not None}),
        },
        "captures": captures,
    }
    report_path = output_dir / "report.json"
    report_path.write_text(json.dumps(summary, indent=2) + "\n")
    # Show median, worst, and best direct residuals for rapid visual review.
    ordered = sorted(complete, key=lambda row: row["bestImageFit"]["rmsCode"])
    montage_rows = [ordered[0], ordered[len(ordered) // 2], ordered[-1]] if ordered else []
    montage_path = output_dir / "residual-overview.png"
    _draw_montage(montage_rows, montage_path)
    return summary, report_path, montage_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--blur-sigmas", type=float, nargs="+", default=(0.0, 0.8, 1.6))
    parser.add_argument("--stride", type=int, default=4)
    args = parser.parse_args()
    if args.stride < 1 or any(sigma < 0 for sigma in args.blur_sigmas):
        parser.error("stride must be positive and blur sigmas nonnegative")
    summary, report_path, montage_path = diagnose(
        args.dataset, args.output, args.blur_sigmas, args.stride)
    print(json.dumps({"report": str(report_path), "montage": str(montage_path),
                      "captures": summary["capturesComplete"],
                      "aggregate": summary["aggregate"]}, indent=2))


if __name__ == "__main__":
    main()
