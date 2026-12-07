#!/usr/bin/env python3
"""Leave-one-pattern-out local pose refinement on real monitor captures.

For each labeled stationary pose, optimize pose from one displayed marker
target and score the resulting pose against the other target captures. Camera
intrinsics, monitor geometry, and photometric response remain fixed except for
one affine gain/offset fitted independently for each rendered observation.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

try:
    from .synthetic_monitor_geometry import camera_to_display_map
except ImportError:
    from synthetic_monitor_geometry import camera_to_display_map


def _read_capture(folder, dataset_dir, camera, distortion, image_size,
                  display_pixels, display_mm, radius_mm, scale):
    match = re.search(r"capture-(\d+)$", folder.name)
    if not match:
        return None
    capture_id = int(match.group(1))
    points_path = folder / "full-res-points.npz"
    target_path = dataset_dir / f"target-{capture_id:02d}.png"
    still_paths = sorted(folder.glob("*-full-res-*.jpg"))
    if not points_path.exists() or not target_path.exists() or len(still_paths) < 2:
        return None
    with np.load(points_path) as data:
        objects = data["object"].astype(np.float64)
        images = data["image"].astype(np.float64)
        pose_id = int(data["pose"])
    ok, rvec, tvec = cv2.solvePnP(objects, images, camera, distortion,
                                  flags=cv2.SOLVEPNP_ITERATIVE)
    if not ok:
        return None
    try:
        rvec, tvec = cv2.solvePnPRefineLM(objects, images, camera, distortion, rvec, tvec)
    except cv2.error:
        pass
    frame_paths = still_paths[:2]
    frames = [cv2.imread(str(path), cv2.IMREAD_GRAYSCALE).astype(np.float32)
              for path in frame_paths]
    measurements = [cv2.resize(frame, (int(image_size[0] * scale), int(image_size[1] * scale)),
                               interpolation=cv2.INTER_AREA)
                    for frame in frames]
    source = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
    camera_small = camera.copy()
    camera_small[0, :] *= scale
    camera_small[1, :] *= scale
    camera_small[0, 2] += (scale - 1.0) * 0.5
    camera_small[1, 2] += (scale - 1.0) * 0.5
    size_small = (int(image_size[0] * scale), int(image_size[1] * scale))
    map_x, map_y, valid = camera_to_display_map(
        camera_small, distortion, rvec, tvec, size_small,
        display_pixels, display_mm, radius_mm)
    mask = cv2.erode(valid.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    return {
        "capture": capture_id, "pose": pose_id, "folder": folder,
        "target": target_path, "source": source, "frames": measurements,
        "poseParameters": np.r_[rvec.reshape(3), tvec.reshape(3)],
        "camera": camera_small, "imageSize": size_small,
        "mask": mask,
    }


def _render(capture, pose_parameters, distortion, display_pixels,
            display_mm, radius_mm, sigma):
    parameters = np.asarray(pose_parameters)
    rvec, tvec = parameters[:3].reshape(3, 1), parameters[3:].reshape(3, 1)
    map_x, map_y, _ = camera_to_display_map(
        capture["camera"], distortion, rvec, tvec, capture["imageSize"],
        display_pixels, display_mm, radius_mm)
    image = cv2.remap(capture["source"], map_x, map_y, cv2.INTER_LINEAR,
                      borderMode=cv2.BORDER_CONSTANT, borderValue=0).astype(np.float32)
    if sigma > 0:
        image = cv2.GaussianBlur(image, (0, 0), sigmaX=sigma)
    return image


def _fit_affine(prediction, measured, mask):
    x = prediction[mask].astype(np.float64)
    y = measured[mask].astype(np.float64)
    design = np.column_stack((x, np.ones_like(x)))
    gain, offset = np.linalg.lstsq(design, y, rcond=None)[0]
    residual = y - (gain * x + offset)
    return residual.astype(np.float32), float(np.sqrt(np.mean(residual * residual)))


def _evaluate(capture, pose, distortion, display_pixels, display_mm,
              radius_mm, sigma):
    prediction = _render(capture, pose, distortion, display_pixels,
                         display_mm, radius_mm, sigma)
    residuals, rms_values = [], []
    for measurement in capture["frames"]:
        residual, rms = _fit_affine(prediction, measurement, capture["mask"])
        residuals.append(residual)
        rms_values.append(rms)
    return float(np.mean(rms_values)), residuals, prediction


def evaluate(dataset_dir: Path, output_dir: Path, pose_ids=None, scale=0.25,
             sigma_fullres=1.6, max_nfev=16):
    dataset_dir, output_dir = dataset_dir.resolve(), output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    calibration = json.loads((dataset_dir / "calibration.json").read_text())
    solution = calibration["modes"]["full-res"]["solution"]
    camera = np.asarray(solution["cameraMatrix"], dtype=np.float64)
    distortion = np.asarray(solution["distortionOpenCV"], dtype=np.float64)
    image_size = tuple(solution["imageSize"])
    display = calibration["display"]
    display_pixels, display_mm, radius_mm = (display["geometry"][:2], display["mm"],
                                              display["radiusMm"])
    captures = []
    for folder in sorted(dataset_dir.glob("position-*-capture-*")):
        capture = _read_capture(folder, dataset_dir, camera, distortion,
                                image_size, display_pixels, display_mm,
                                radius_mm, scale)
        if capture is not None and (pose_ids is None or capture["pose"] in pose_ids):
            captures.append(capture)
    groups = {}
    for capture in captures:
        groups.setdefault(capture["pose"], []).append(capture)
    sigma = sigma_fullres * scale
    rows = []
    total_folds = sum(len(group) for group in groups.values())
    done = 0
    for pose_id, group in sorted(groups.items()):
        for train in group:
            holdouts = [capture for capture in group if capture is not train]
            if not holdouts:
                continue
            start = train["poseParameters"].copy()
            _, train_residual_before, _ = _evaluate(
                train, start, distortion, display_pixels, display_mm,
                radius_mm, sigma)

            def residual(values):
                pose = start + np.asarray(values) * np.array([.01, .01, .01, 5., 5., 5.])
                prediction = _render(train, pose, distortion, display_pixels,
                                     display_mm, radius_mm, sigma)
                pieces = []
                for measurement in train["frames"]:
                    values, _ = _fit_affine(prediction, measurement, train["mask"])
                    pieces.append(values)
                return np.concatenate(pieces).astype(np.float64)

            started = time.perf_counter()
            fit = least_squares(residual, np.zeros(6), method="trf", loss="soft_l1",
                                f_scale=10.0, x_scale=1.0,
                                bounds=(-np.ones(6) * 3, np.ones(6) * 3),
                                diff_step=0.1, max_nfev=max_nfev,
                                ftol=2e-4, xtol=2e-4, gtol=2e-4)
            optimized = start + fit.x * np.array([.01, .01, .01, 5., 5., 5.])
            elapsed = time.perf_counter() - started
            train_after, train_residual_after, train_prediction_after = _evaluate(
                train, optimized, distortion, display_pixels, display_mm,
                radius_mm, sigma)
            heldout_rows = []
            for heldout in holdouts:
                before, _, _ = _evaluate(
                    heldout, start, distortion, display_pixels, display_mm,
                    radius_mm, sigma)
                after, _, _ = _evaluate(
                    heldout, optimized, distortion, display_pixels, display_mm,
                    radius_mm, sigma)
                heldout_rows.append({"capture": heldout["capture"],
                                     "beforeRmsCode": before,
                                     "afterRmsCode": after})
            delta_r = optimized[:3] - start[:3]
            delta_t = optimized[3:] - start[3:]
            row = {
                "pose": pose_id, "trainCapture": train["capture"],
                "heldOutCaptures": heldout_rows,
                "trainBeforeRmsCode": float(np.mean([np.sqrt(np.mean(r*r)) for r in train_residual_before])),
                "trainAfterRmsCode": train_after,
                "rotationDeltaRad": delta_r.tolist(),
                "translationDeltaMm": delta_t.tolist(),
                "evaluations": int(fit.nfev), "runtimeSeconds": elapsed,
                "optimizerSuccess": bool(fit.success),
                "optimizerMessage": str(fit.message),
            }
            rows.append(row)
            done += 1
            print(f"fold {done}/{total_folds} pose={pose_id} train={train['capture']} "
                  f"train {row['trainBeforeRmsCode']:.2f}->{train_after:.2f} codes; "
                  f"holdout mean {np.mean([h['beforeRmsCode'] for h in heldout_rows]):.2f}->"
                  f"{np.mean([h['afterRmsCode'] for h in heldout_rows]):.2f} codes "
                  f"({elapsed:.1f}s)", flush=True)

            # Keep one representative before/after/residual triplet for the
            # first completed fold, at capture resolution for visual review.
            if done == 1:
                full_capture = _read_capture(train["folder"], dataset_dir, camera,
                                             distortion, image_size, display_pixels,
                                             display_mm, radius_mm, 1.0)
                if full_capture:
                    full_start = full_capture["poseParameters"]
                    initial_image = _render(full_capture, full_start, distortion,
                                            display_pixels, display_mm, radius_mm,
                                            sigma_fullres)
                    final_image = _render(full_capture, optimized, distortion,
                                          display_pixels, display_mm, radius_mm,
                                          sigma_fullres)
                    measured = full_capture["frames"][0]
                    def adjusted(image):
                        _, _ = _fit_affine(image, measured, full_capture["mask"])
                        x, y = image[full_capture["mask"]], measured[full_capture["mask"]]
                        gain, offset = np.linalg.lstsq(np.c_[x, np.ones_like(x)], y, rcond=None)[0]
                        return np.clip(gain * image + offset, 0, 255)
                    before = adjusted(initial_image).astype(np.uint8)
                    after = adjusted(final_image).astype(np.uint8)
                    error = np.clip(128 + 2 * (measured - after), 0, 255).astype(np.uint8)
                    cv2.imwrite(str(output_dir / "example-before.png"), before)
                    cv2.imwrite(str(output_dir / "example-after.png"), after)
                    cv2.imwrite(str(output_dir / "example-residual.png"), error)

    heldout_values = [(item["beforeRmsCode"], item["afterRmsCode"])
                      for row in rows for item in row["heldOutCaptures"]]
    summary = {
        "schema": "monitor-real-direct-pose-cv/v1",
        "dataset": str(dataset_dir),
        "intrinsicsSource": "accepted full-res marker calibration, fixed",
        "poseFit": "6DoF local pose, one affine gain/offset per training frame",
        "crossValidation": "train on one target capture at a labeled stationary pose; evaluate sibling targets",
        "imageScale": scale, "blurSigmaFullResolutionPx": sigma_fullres,
        "heldOutPatternRmsBeforeCode": float(np.mean([v[0] for v in heldout_values])) if heldout_values else None,
        "heldOutPatternRmsAfterCode": float(np.mean([v[1] for v in heldout_values])) if heldout_values else None,
        "heldOutPatternMedianDeltaCode": float(np.median([v[1] - v[0] for v in heldout_values])) if heldout_values else None,
        "medianRuntimePerFitSeconds": float(np.median([row["runtimeSeconds"] for row in rows])) if rows else None,
        "totalRuntimeSeconds": float(sum(row["runtimeSeconds"] for row in rows)),
        "folds": rows,
    }
    report_path = output_dir / "report.json"
    report_path.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({key: value for key, value in summary.items() if key != "folds"}, indent=2))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--poses", type=int, nargs="*", default=None)
    parser.add_argument("--scale", type=float, default=.25,
                        help="Camera image scale for optimization; 0.25 means one quarter linear size.")
    parser.add_argument("--sigma-fullres", type=float, default=1.6)
    parser.add_argument("--max-nfev", type=int, default=16)
    args = parser.parse_args()
    if not 0 < args.scale <= 1 or args.sigma_fullres < 0 or args.max_nfev < 1:
        parser.error("scale must be in (0,1], sigma nonnegative, max-nfev positive")
    evaluate(args.dataset, args.output, None if args.poses is None else set(args.poses),
             args.scale, args.sigma_fullres, args.max_nfev)


if __name__ == "__main__":
    main()
