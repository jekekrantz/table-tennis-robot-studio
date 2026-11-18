#!/usr/bin/env python3
"""Robust shared table/SfM fit from covariance-weighted annotations.

The script deliberately keeps three estimates separate:

* a locally fitted six-DOF pose for every annotated image;
* one robust seven-DOF table-to-SfM transform shared by all images;
* a selected ground-truth pose set that substitutes a locally constrained pose
  when an image disagrees with the shared SfM geometry.

All inputs are read-only. Results are written below the requested output path.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from table_calibration_annotation_server import (
    AnnotationStore,
    LINE_CONTROL_KEYS,
    closest_polyline_residual,
    json_ready,
    rotation_error_degrees,
)


@dataclass
class Entry:
    name: str
    controls: dict[str, np.ndarray]
    noise: dict[str, np.ndarray]
    active: list[tuple[str, int]]
    sfm_rotation: np.ndarray
    sfm_translation: np.ndarray
    local_pose: dict | None = None
    local_metrics: dict | None = None


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--irls-iterations", type=int, default=5)
    return parser.parse_args()


def serialize(value):
    return json.loads(json.dumps(value, default=json_ready))


def active_annotation(store: AnnotationStore, name: str, frame: dict):
    points = store.validate_points(frame["points"])
    controls = (
        store.validate_line_controls(frame["lineControls"])
        if frame.get("lineControls") is not None
        else store.initialize_line_controls(points)
    )
    reliability = store.validate_line_reliability(frame.get("lineReliability"))
    noise = store.validate_line_control_noise(frame.get("lineControlNoisePx"))
    noise_set = store.validate_line_control_noise_set(frame.get("lineControlNoiseSet"))
    active = [
        (key, index)
        for key in LINE_CONTROL_KEYS
        for index in range(2)
        if reliability[key][index] and noise_set[key][index]
    ]
    if len(active) < 8:
        return None
    sfm = store.sfm_poses[name]
    return Entry(
        name=name,
        controls=controls,
        noise=noise,
        active=active,
        sfm_rotation=np.asarray(sfm["world_to_camera_rotation"], float),
        sfm_translation=np.asarray(sfm["world_to_camera_translation"], float),
    )


def projected_lines(store, world_lines, rotation, translation):
    result = {}
    for key in LINE_CONTROL_KEYS:
        camera_points = world_lines[key] @ rotation.T + translation
        if np.any(camera_points[:, 2] <= 0.02):
            return None
        result[key] = np.asarray(
            store.camera.img_from_cam(camera_points, check_cheirality=False)
        )
    return result


def line_residual(entry: Entry, projected, weighted=True):
    values = []
    for key, index in entry.active:
        value = closest_polyline_residual(entry.controls[key][index], projected[key])
        if weighted:
            value = value / entry.noise[key][index]
        values.extend(value)
    return np.asarray(values, float)


def pose_record(rotation, translation):
    center = -rotation.T @ translation
    return {
        "table_to_camera_rotation": rotation,
        "table_to_camera_translation_metres": translation,
        "camera_center_in_table_metres": center,
        "table_up_in_camera": rotation[:, 2],
        "estimated_net_centre_sag_m": 0.0,
    }


def fit_local_pose(store, world_lines, entry: Entry, stored_frame: dict):
    starts = []
    for source in (stored_frame.get("refitPose"), store.poses.get(entry.name)):
        if not source:
            continue
        rotation, translation = store.pose_arrays(source)
        starts.append(np.concatenate((cv2.Rodrigues(rotation)[0][:, 0], translation)))

    def residual(parameters, weighted=True):
        rotation = cv2.Rodrigues(parameters[:3])[0]
        projected = projected_lines(store, world_lines, rotation, parameters[3:])
        if projected is None:
            return np.full(2 * len(entry.active), 1e4)
        return line_residual(entry, projected, weighted)

    candidates = []
    for start in starts:
        candidates.append(least_squares(
            residual, start, method="trf", loss="cauchy", f_scale=1.25,
            max_nfev=600, xtol=1e-12, ftol=1e-12, gtol=1e-12,
        ))
    solved = min(candidates, key=lambda item: np.mean(residual(item.x) ** 2))
    rotation = cv2.Rodrigues(solved.x[:3])[0]
    translation = solved.x[3:]
    raw = residual(solved.x, weighted=False).reshape(-1, 2)
    weighted = residual(solved.x, weighted=True).reshape(-1, 2)
    raw_norm = np.linalg.norm(raw, axis=1)
    weighted_norm = np.linalg.norm(weighted, axis=1)
    singular = np.linalg.svd(solved.jac, compute_uv=False)
    rank = int(np.sum(singular > max(singular[0], 1.0) * 1e-8)) if len(singular) else 0
    condition = float(singular[0] / max(singular[-1], 1e-12)) if len(singular) else float("inf")
    weighted_rms = float(np.sqrt(np.mean(weighted_norm ** 2)))
    well_constrained = bool(
        len(entry.active) >= 10 and rank == 6 and condition < 1e9 and weighted_rms <= 1.75
    )
    return pose_record(rotation, translation), {
        "activeControlCount": len(entry.active),
        "rmsPx": float(np.sqrt(np.mean(raw_norm ** 2))),
        "medianPx": float(np.median(raw_norm)),
        "maxPx": float(np.max(raw_norm)),
        "weightedRmsSigma": weighted_rms,
        "jacobianRank": rank,
        "jacobianCondition": condition,
        "locallyWellConstrained": well_constrained,
        "optimizerEvaluations": int(solved.nfev),
    }


def initial_joint_parameters(summary):
    alignment = summary["table_alignment"]
    rotation = np.column_stack((
        alignment["axis_x"], alignment["axis_y"], alignment["axis_z"]
    ))
    return np.concatenate((
        cv2.Rodrigues(rotation)[0][:, 0],
        np.asarray(alignment["center"], float),
        [math.log(float(alignment["world_units_per_metre"]))],
    ))


def unpack_joint(parameters):
    return cv2.Rodrigues(parameters[:3])[0], parameters[3:6], math.exp(parameters[6])


def joint_pose(entry: Entry, parameters):
    table_to_world, center, scale = unpack_joint(parameters)
    rotation = entry.sfm_rotation @ table_to_world
    translation = (entry.sfm_rotation @ center + entry.sfm_translation) / scale
    return pose_record(rotation, translation)


def joint_projected(store, world_lines, entry: Entry, parameters):
    pose = joint_pose(entry, parameters)
    rotation, translation = store.pose_arrays(pose)
    return projected_lines(store, world_lines, rotation, translation)


def frame_joint_metrics(store, world_lines, entry, parameters):
    projected = joint_projected(store, world_lines, entry, parameters)
    raw = line_residual(entry, projected, weighted=False).reshape(-1, 2)
    weighted = line_residual(entry, projected, weighted=True).reshape(-1, 2)
    raw_norm = np.linalg.norm(raw, axis=1)
    weighted_norm = np.linalg.norm(weighted, axis=1)
    return {
        "rmsPx": float(np.sqrt(np.mean(raw_norm ** 2))),
        "medianPx": float(np.median(raw_norm)),
        "maxPx": float(np.max(raw_norm)),
        "weightedRmsSigma": float(np.sqrt(np.mean(weighted_norm ** 2))),
    }


def robust_frame_weights(rms_values):
    logged = np.log(np.maximum(np.asarray(rms_values, float), 1e-4))
    median = float(np.median(logged))
    mad = float(np.median(np.abs(logged - median)))
    scale = max(0.08, 1.4826 * mad)
    z = (logged - median) / scale
    upper = np.maximum(z, 0.0)
    u = upper / 4.685
    weights = np.where(u < 1.0, (1.0 - u * u) ** 2, 0.0)
    return weights, z, median, scale


def fit_robust_joint(store, world_lines, entries, iterations):
    initial = initial_joint_parameters(store.summary)
    initial_scale = math.exp(initial[6])
    lower = np.full(7, -np.inf)
    upper = np.full(7, np.inf)
    lower[6], upper[6] = math.log(initial_scale * 0.25), math.log(initial_scale * 4.0)
    parameters = initial.copy()
    frame_weights = np.ones(len(entries), float)
    iteration_rows = []

    for iteration in range(iterations):
        def residual(candidate):
            chunks = []
            for weight, entry in zip(frame_weights, entries):
                projected = joint_projected(store, world_lines, entry, candidate)
                if projected is None:
                    value = np.full(2 * len(entry.active), 1e4)
                else:
                    value = line_residual(entry, projected, weighted=True)
                chunks.append(math.sqrt(max(weight, 0.02)) * value)
            return np.concatenate(chunks)

        solved = least_squares(
            residual, parameters, bounds=(lower, upper), method="trf",
            loss="cauchy", f_scale=1.5, max_nfev=800,
            xtol=2e-12, ftol=2e-12, gtol=2e-12,
        )
        parameters = solved.x
        rms = [
            frame_joint_metrics(store, world_lines, entry, parameters)["weightedRmsSigma"]
            for entry in entries
        ]
        raw_weights, z, median_log, scale_log = robust_frame_weights(rms)
        iteration_rows.append({
            "iteration": iteration,
            "cost": float(np.mean(residual(parameters) ** 2)),
            "frameWeightedRmsSigma": rms,
            "frameRobustZ": z,
            "frameWeights": raw_weights,
            "medianLogRms": median_log,
            "robustLogScale": scale_log,
            "optimizerEvaluations": int(solved.nfev),
        })
        if np.max(np.abs(raw_weights - frame_weights)) < 0.015:
            frame_weights = raw_weights
            break
        frame_weights = 0.35 * frame_weights + 0.65 * raw_weights

    final_rms = [
        frame_joint_metrics(store, world_lines, entry, parameters)["weightedRmsSigma"]
        for entry in entries
    ]
    final_weights, final_z, _, _ = robust_frame_weights(final_rms)
    return parameters, final_weights, final_z, iteration_rows


def draw_lines(image, projected, color, thickness=2):
    if not projected:
        return
    for points in projected.values():
        valid = points[np.isfinite(points).all(axis=1)]
        if len(valid) >= 2:
            cv2.polylines(
                image, [np.round(valid).astype(np.int32)], False, color,
                thickness, cv2.LINE_AA,
            )


def render_overlay(store, world_lines, entry, joint_parameters, output, classification):
    image = cv2.imread(str(store.images / entry.name))
    joint = joint_pose(entry, joint_parameters)
    joint_rotation, joint_translation = store.pose_arrays(joint)
    draw_lines(
        image,
        projected_lines(store, world_lines, joint_rotation, joint_translation),
        (225, 110, 235), 2,
    )
    if entry.local_pose:
        local_rotation, local_translation = store.pose_arrays(entry.local_pose)
        draw_lines(
            image,
            projected_lines(store, world_lines, local_rotation, local_translation),
            (90, 235, 115), 1,
        )
    for key, index in entry.active:
        point = tuple(np.round(entry.controls[key][index]).astype(int))
        radius = int(np.clip(round(entry.noise[key][index]), 3, 18))
        cv2.circle(image, point, radius, (245, 215, 70), 1, cv2.LINE_AA)
        cv2.circle(image, point, 2, (255, 255, 255), -1, cv2.LINE_AA)
    local = entry.local_metrics
    joint_metrics = frame_joint_metrics(store, world_lines, entry, joint_parameters)
    text = (
        f"{classification}  local {local['rmsPx']:.2f}px/{local['weightedRmsSigma']:.2f}s  "
        f"joint {joint_metrics['rmsPx']:.2f}px/{joint_metrics['weightedRmsSigma']:.2f}s"
    )
    cv2.rectangle(image, (0, 0), (image.shape[1], 38), (8, 15, 20), -1)
    cv2.putText(image, text, (12, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.62,
                (245, 245, 245), 1, cv2.LINE_AA)
    output.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output), image)


def make_contact_sheet(paths, output, tile_width=520):
    tiles = []
    for path in paths:
        image = cv2.imread(str(path))
        scale = tile_width / image.shape[1]
        tiles.append(cv2.resize(image, (tile_width, round(image.shape[0] * scale))))
    columns = 3
    rows = math.ceil(len(tiles) / columns)
    height = max(tile.shape[0] for tile in tiles)
    sheet = np.full((rows * height, columns * tile_width, 3), 18, np.uint8)
    for index, tile in enumerate(tiles):
        y, x = divmod(index, columns)
        sheet[y * height:y * height + tile.shape[0], x * tile_width:(x + 1) * tile_width] = tile
    cv2.imwrite(str(output), sheet)


def main():
    args = parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    store = AnnotationStore(args.images, args.inputs)
    annotations = store.annotations
    world_lines = store.world_line_samples()
    entries = []
    skipped = {}
    for name, frame in annotations.get("frames", {}).items():
        try:
            entry = active_annotation(store, name, frame)
        except (KeyError, TypeError, ValueError) as error:
            skipped[name] = str(error)
            continue
        if entry is None:
            skipped[name] = "fewer than 8 active covariance-set controls"
            continue
        entry.local_pose, entry.local_metrics = fit_local_pose(store, world_lines, entry, frame)
        entries.append(entry)
    entries.sort(key=lambda item: item.name)
    if len(entries) < 2:
        raise RuntimeError("at least two annotated frames are required")

    joint_parameters, frame_weights, frame_z, iterations = fit_robust_joint(
        store, world_lines, entries, args.irls_iterations
    )
    table_rotation, table_center, scale = unpack_joint(joint_parameters)
    rows = []
    local_poses = {}
    robust_joint_poses = {}
    selected_poses = {}
    overlays = []
    for entry, weight, z in zip(entries, frame_weights, frame_z):
        joint = joint_pose(entry, joint_parameters)
        local = entry.local_pose
        joint_metrics = frame_joint_metrics(store, world_lines, entry, joint_parameters)
        local_rotation, _ = store.pose_arrays(local)
        joint_rotation, _ = store.pose_arrays(joint)
        local_center = np.asarray(local["camera_center_in_table_metres"])
        joint_center = np.asarray(joint["camera_center_in_table_metres"])
        position_delta_cm = float(np.linalg.norm(local_center - joint_center) * 100)
        rotation_delta_deg = rotation_error_degrees(local_rotation, joint_rotation)
        locally_good = entry.local_metrics["locallyWellConstrained"]
        pose_inconsistent = bool(
            locally_good
            and (position_delta_cm > 3.0 or rotation_delta_deg > 0.30)
            and z > 1.8
        )
        frame_outlier = bool(weight < 0.30 or z > 3.5)
        if pose_inconsistent or (frame_outlier and locally_good):
            classification = "sfm_pose_outlier"
            selected = local
        elif frame_outlier:
            classification = "annotation_outlier"
            selected = joint
        else:
            classification = "joint_inlier"
            selected = joint
        local_poses[entry.name] = local
        robust_joint_poses[entry.name] = joint
        selected_poses[entry.name] = selected
        row = {
            "image": entry.name,
            "classification": classification,
            "active_controls": len(entry.active),
            "frame_weight": float(weight),
            "frame_robust_z": float(z),
            "local_rms_px": entry.local_metrics["rmsPx"],
            "local_weighted_rms_sigma": entry.local_metrics["weightedRmsSigma"],
            "local_max_px": entry.local_metrics["maxPx"],
            "local_jacobian_rank": entry.local_metrics["jacobianRank"],
            "local_jacobian_condition": entry.local_metrics["jacobianCondition"],
            "locally_well_constrained": locally_good,
            "joint_rms_px": joint_metrics["rmsPx"],
            "joint_weighted_rms_sigma": joint_metrics["weightedRmsSigma"],
            "joint_max_px": joint_metrics["maxPx"],
            "local_to_joint_position_cm": position_delta_cm,
            "local_to_joint_rotation_deg": rotation_delta_deg,
            "selected_pose_source": "local_annotation" if selected is local else "robust_joint",
        }
        rows.append(row)
        overlay = args.output / "overlays" / entry.name
        render_overlay(store, world_lines, entry, joint_parameters, overlay, classification)
        overlays.append(overlay)

    all_joint_poses = {}
    for name in store.image_names:
        sfm = store.sfm_poses[name]
        placeholder = Entry(
            name, {}, {}, [],
            np.asarray(sfm["world_to_camera_rotation"], float),
            np.asarray(sfm["world_to_camera_translation"], float),
        )
        all_joint_poses[name] = joint_pose(placeholder, joint_parameters)
        selected_poses.setdefault(name, all_joint_poses[name])

    for filename, value in (
        ("local_annotation_poses.json", local_poses),
        ("robust_joint_camera_to_table_poses.json", all_joint_poses),
        ("selected_ground_truth_poses.json", selected_poses),
    ):
        (args.output / filename).write_text(json.dumps(value, indent=2, default=json_ready) + "\n")
    with (args.output / "per_frame_metrics.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    make_contact_sheet(overlays, args.output / "overlay_contact_sheet.jpg")

    weights = np.asarray([row["frame_weight"] for row in rows])
    summary = {
        "inputAnnotationRun": annotations.get("runLabel"),
        "inputFrameCount": len(annotations.get("frames", {})),
        "usedFrameCount": len(entries),
        "activeControlCount": int(sum(len(entry.active) for entry in entries)),
        "skippedFrames": skipped,
        "tableToWorldRotation": table_rotation,
        "tableCenterWorld": table_center,
        "worldUnitsPerMetre": scale,
        "parameters": joint_parameters,
        "irlsIterations": iterations,
        "classificationCounts": {
            name: sum(row["classification"] == name for row in rows)
            for name in ("joint_inlier", "sfm_pose_outlier", "annotation_outlier")
        },
        "frameWeight": {
            "median": float(np.median(weights)),
            "minimum": float(np.min(weights)),
        },
        "localRmsPxMedian": float(np.median([row["local_rms_px"] for row in rows])),
        "jointRmsPxMedian": float(np.median([row["joint_rms_px"] for row in rows])),
        "jointWeightedRmsSigmaMedian": float(np.median([
            row["joint_weighted_rms_sigma"] for row in rows
        ])),
    }
    (args.output / "robust_joint_summary.json").write_text(
        json.dumps(summary, indent=2, default=json_ready) + "\n"
    )
    print(json.dumps(summary, indent=2, default=json_ready))


if __name__ == "__main__":
    main()
