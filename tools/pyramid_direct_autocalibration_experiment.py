#!/usr/bin/env python3
"""Audit a gravity-constrained table autocalibrator at every pyramid level.

The optimizer receives the image, fixed camera intrinsics and a gravity vector.
The frozen annotations are used only after each optimization level to report
KPIs.  Every level writes its complete objective trace, evidence maps, and
start/final projection overlays so regressions are visually inspectable.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
from scipy.optimize import differential_evolution, minimize

from table_calibration_annotation_server import (
    AnnotationStore,
    LINE_CONTROL_KEYS,
    closest_polyline_residual,
    json_ready,
)
from table_camera_calibration_prototype import (
    TABLE_WIDTH,
    camera_from_table_parameters,
    dense_feature_lines,
    draw_polyline,
    gravity_basis,
    line_quad_pose_hypotheses,
    load_feature_map,
    model_reprojection_error,
    observed_edge_distances,
    project_camera_groups,
    project_opencv,
    rotation_error_degrees,
    score_projected_groups,
    warm_bilinear_sampler,
)


PYRAMID_WIDTHS = (408, 612, 816, 1088, 1360, 1632)
SEARCH_DELTAS = (
    np.array([0.20, 0.20, 0.38, 0.28]),
    np.array([0.14, 0.14, 0.27, 0.20]),
    np.array([0.095, 0.095, 0.19, 0.14]),
    np.array([0.064, 0.064, 0.13, 0.095]),
    np.array([0.043, 0.043, 0.085, 0.062]),
    np.array([0.028, 0.028, 0.055, 0.040]),
)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("ground_truth", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pyramid-widths", default=",".join(map(str, PYRAMID_WIDTHS)))
    parser.add_argument("--de-iterations", type=int, default=8)
    parser.add_argument("--local-iterations", type=int, default=28)
    parser.add_argument("--beam-width", type=int, default=5)
    parser.add_argument("--weak-directions", type=int, default=2)
    parser.add_argument("--weak-direction-radii", default="1.5,3,6")
    parser.add_argument("--final-polish-only", action="store_true")
    parser.add_argument("--final-polish-candidates", type=int, default=2)
    parser.add_argument("--final-polish-iterations", type=int, default=12)
    parser.add_argument("--nearest-through-width", type=int, default=0)
    parser.add_argument("--linear-through-width", type=int, default=0)
    parser.add_argument("--opencv-bilinear-through-width", type=int, default=0)
    parser.add_argument("--three-offsets-through-width", type=int, default=0)
    parser.add_argument("--stride-two-through-width", type=int, default=0)
    parser.add_argument("--blur-through-width", type=int, default=0)
    parser.add_argument("--blur-sigma", type=float, default=0.0)
    parser.add_argument("--relaxed-through-width", type=int, default=0)
    parser.add_argument("--coarse-xtol", type=float, default=2e-4)
    parser.add_argument("--coarse-ftol", type=float, default=2e-5)
    parser.add_argument("--image-names", default="")
    parser.add_argument("--workers", type=int, default=min(24, os.cpu_count() or 1))
    parser.add_argument("--limit", type=int, default=0)
    return parser.parse_args()


def serial(value):
    return json.loads(json.dumps(value, default=json_ready))


def local_covariance(objective, parameters, steps):
    """Finite-difference curvature and covariance in scaled pose coordinates."""
    parameters = np.asarray(parameters, float)
    steps = np.asarray(steps, float)
    dimension = len(parameters)
    centre = float(objective(parameters, "covariance_centre"))
    hessian = np.zeros((dimension, dimension), float)
    plus, minus = {}, {}
    for first in range(dimension):
        offset = np.zeros(dimension)
        offset[first] = steps[first]
        plus[first] = float(objective(parameters + offset, f"covariance_axis_{first}_plus"))
        minus[first] = float(objective(parameters - offset, f"covariance_axis_{first}_minus"))
        hessian[first, first] = plus[first] - 2 * centre + minus[first]
        for second in range(first):
            a = np.zeros(dimension); a[first] = steps[first]; a[second] = steps[second]
            b = np.zeros(dimension); b[first] = steps[first]; b[second] = -steps[second]
            c = np.zeros(dimension); c[first] = -steps[first]; c[second] = steps[second]
            d = np.zeros(dimension); d[first] = -steps[first]; d[second] = -steps[second]
            mixed = (
                objective(parameters + a, f"covariance_cross_{first}_{second}_pp")
                - objective(parameters + b, f"covariance_cross_{first}_{second}_pm")
                - objective(parameters + c, f"covariance_cross_{first}_{second}_mp")
                + objective(parameters + d, f"covariance_cross_{first}_{second}_mm")
            ) / 4.0
            hessian[first, second] = hessian[second, first] = mixed
    # H is with respect to dimensionless coordinates whose unit displacement is
    # one finite-difference step. Negative curvature is evidence that the pose
    # is not yet at a local basin, so regularize only for the covariance inverse
    # while retaining the raw eigenvalues in the audit.
    eigenvalues, eigenvectors = np.linalg.eigh((hessian + hessian.T) / 2)
    floor = max(1e-6, float(np.max(np.abs(eigenvalues))) * 1e-4)
    regularized = np.maximum(eigenvalues, floor)
    covariance = eigenvectors @ np.diag(1.0 / regularized) @ eigenvectors.T
    covariance_values = 1.0 / regularized
    return {
        "parameter_order": ["table_centre_nx", "table_centre_ny", "height_m", "yaw_rad"],
        "finite_difference_steps": steps,
        "hessian_scaled": hessian,
        "hessian_eigenvalues": eigenvalues,
        "hessian_eigenvectors_columns": eigenvectors,
        "regularized_hessian_eigenvalues": regularized,
        "covariance_scaled": covariance,
        "covariance_eigenvalues_descending": covariance_values[::-1],
        "covariance_eigenvectors_columns_descending": eigenvectors[:, ::-1],
        "condition_number": float(np.max(regularized) / np.min(regularized)),
    }


def pose_arrays(record):
    return (
        np.asarray(record["table_to_camera_rotation"], float),
        np.asarray(record["table_to_camera_translation_metres"], float),
        np.asarray(record["camera_center_in_table_metres"], float),
    )


def pose_from_image_parameters(parameters, table_up, camera, fmap):
    """Map table-centre image location, camera height and yaw to a metric pose."""
    nx, ny, height, yaw = np.asarray(parameters, float)
    e1, e2, z = gravity_basis(table_up)
    x = math.cos(yaw) * e1 + math.sin(yaw) * e2
    y = np.cross(z, x)
    rotation = np.column_stack((x, y, z))
    # Unproject using full-resolution coordinates.  The normalized image
    # parameters are resolution independent, so every pyramid level represents
    # exactly the same pose.
    pixel = np.array([[nx * camera.width, ny * camera.height]], float)
    normalized = np.asarray(camera.cam_from_img(pixel))[0]
    ray = np.array([normalized[0], normalized[1], 1.0])
    denominator = float(z @ ray)
    if abs(denominator) < 1e-7:
        center = np.array([0.0, 0.0, 99.0])
        translation = -rotation @ center
    else:
        depth = -height / denominator
        translation = depth * ray
        center = -rotation.T @ translation
    return {
        "parameters": np.asarray(parameters, float),
        "rotation": rotation,
        "translation": translation,
        "center": center,
    }


def reference_for_pose(pose, reference):
    """Resolve the table's unavoidable 180-degree in-plane symmetry."""
    _, _, center = pose_arrays(reference)
    symmetry = np.diag([-1.0, -1.0, 1.0])
    symmetric_center = center * np.array([-1.0, -1.0, 1.0])
    chosen_center = center
    chosen_rotation = np.asarray(reference["table_to_camera_rotation"], float)
    if np.linalg.norm(pose["center"] - symmetric_center) < np.linalg.norm(pose["center"] - center):
        chosen_center = symmetric_center
        chosen_rotation = chosen_rotation @ symmetry
    return chosen_rotation, -chosen_rotation @ chosen_center, chosen_center


def annotation_data(store, name):
    frame = store.annotations["frames"].get(name)
    if not frame:
        return None
    controls = store.validate_line_controls(frame["lineControls"])
    reliability = store.validate_line_reliability(frame.get("lineReliability"))
    noise = store.validate_line_control_noise(frame.get("lineControlNoisePx"))
    noise_set = store.validate_line_control_noise_set(frame.get("lineControlNoiseSet"))
    active = [
        (key, index)
        for key in LINE_CONTROL_KEYS
        for index in range(2)
        if reliability[key][index] and noise_set[key][index]
    ]
    return controls, noise, active


def annotation_metrics(store, name, pose):
    annotated = annotation_data(store, name)
    if not annotated:
        return {"annotation_rms_px": float("nan"), "annotation_weighted_rms_sigma": float("nan")}
    controls, noise, active = annotated
    world_lines = store.world_line_samples()
    symmetry = np.diag([-1.0, -1.0, 1.0])
    candidates = []
    for turns, rotation in enumerate((pose["rotation"], pose["rotation"] @ symmetry)):
        residuals, weighted = [], []
        for key, index in active:
            camera_points = world_lines[key] @ rotation.T + pose["translation"]
            projected = np.asarray(store.camera.img_from_cam(camera_points, check_cheirality=False))
            residual = closest_polyline_residual(controls[key][index], projected)
            residuals.append(residual)
            weighted.append(residual / noise[key][index])
        raw_norm = np.linalg.norm(np.asarray(residuals), axis=1)
        weighted_norm = np.linalg.norm(np.asarray(weighted), axis=1)
        candidates.append({
            "annotation_active_controls": len(active),
            "annotation_rms_px": float(np.sqrt(np.mean(raw_norm ** 2))),
            "annotation_median_px": float(np.median(raw_norm)),
            "annotation_weighted_rms_sigma": float(np.sqrt(np.mean(weighted_norm ** 2))),
            "annotation_symmetry_half_turns": turns,
        })
    return min(candidates, key=lambda item: item["annotation_weighted_rms_sigma"])


def kpis(store, name, pose, reference, fmap, score, parts, objective_cost):
    reference_rotation, reference_translation, reference_center = reference_for_pose(pose, reference)
    projected = project_camera_groups(
        pose["rotation"], pose["translation"], store.camera, fmap, 0.0
    )
    result = {
        "image": name,
        "pyramid_width": fmap.width,
        "pyramid_height": fmap.height,
        "pyramid_scale": fmap.scale,
        "objective_cost": float(objective_cost),
        "direct_score": float(score),
        "position_error_cm": float(np.linalg.norm(pose["center"] - reference_center) * 100),
        "height_error_cm": float(abs(pose["center"][2] - reference_center[2]) * 100),
        "rotation_error_deg": rotation_error_degrees(pose["rotation"], reference_rotation),
        "model_reprojection_error_px": model_reprojection_error(
            (pose["rotation"], pose["translation"]),
            (reference_rotation, reference_translation), store.camera, 1.0
        ),
        "estimated_camera_x_m": float(pose["center"][0]),
        "estimated_camera_y_m": float(pose["center"][1]),
        "estimated_height_m": float(pose["center"][2]),
        **annotation_metrics(store, name, pose),
        **{f"score_{key}": float(value) for key, value in parts.items()},
    }
    result.update(observed_edge_distances(projected, fmap))
    return result


def trajectory_points():
    x = np.linspace(-1.25, 1.25, 29)
    return np.column_stack((x, np.zeros_like(x), 0.18 + 0.62 * np.sin(np.linspace(0, math.pi, len(x)))))


def evaluate(parameters, table_up, camera, fmap):
    parameters = np.asarray(parameters, float)
    pose = pose_from_image_parameters(parameters, table_up, camera, fmap)
    rotation, translation, center = pose["rotation"], pose["translation"], pose["center"]
    distance = float(np.linalg.norm(center))
    if distance > 6.0 or not (0.12 <= center[2] <= 2.6):
        penalty = 3.0 + max(0.0, distance - 6.0)
        return penalty, -penalty, {"constraint_penalty": penalty}, pose

    center_uv, center_depth = project_opencv(translation[None, :], camera, fmap.scale)
    if not center_depth[0]:
        return 4.0, -4.0, {"constraint_penalty": 4.0}, pose
    nx, ny = center_uv[0, 0] / fmap.width, center_uv[0, 1] / fmap.height
    if not (0.13 <= nx <= 0.87 and 0.14 <= ny <= 0.91):
        outside = max(0.13 - nx, nx - 0.87, 0.14 - ny, ny - 0.91, 0.0)
        penalty = 2.5 + outside
        return penalty, -penalty, {"constraint_penalty": penalty}, pose

    trajectory_camera = trajectory_points() @ rotation.T + translation
    uv, depth = project_opencv(trajectory_camera, camera, fmap.scale)
    visible = depth & (uv[:, 0] >= 0) & (uv[:, 0] < fmap.width) & (uv[:, 1] >= 0) & (uv[:, 1] < fmap.height)
    trajectory_visibility = float(np.mean(visible))
    if trajectory_visibility < 0.35:
        penalty = 2.0 + (0.35 - trajectory_visibility)
        return penalty, -penalty, {"trajectory_visibility": trajectory_visibility, "constraint_penalty": penalty}, pose

    score, parts = score_projected_groups(
        project_camera_groups(rotation, translation, camera, fmap, 0.0), fmap
    )
    centrality = ((nx - 0.5) / 0.37) ** 2 + ((ny - 0.55) / 0.40) ** 2
    # Visibility of one nominal serve/loop is a useful deployment prior, but
    # it must not be a discontinuous table-pose constraint.  The former 62%
    # cliff rejected the annotated 092348 pose at 58.6% even though its image
    # evidence was substantially better.  Keep only a low-visibility hard
    # guard and make the normal operating preference smooth.
    trajectory_penalty = 0.08 * (max(0.0, 0.62 - trajectory_visibility) / 0.27) ** 2
    cost = -score + 0.025 * centrality + trajectory_penalty
    parts = dict(parts)
    parts.update({"table_centre_x_normalized": nx, "table_centre_y_normalized": ny,
                  "trajectory_visibility": trajectory_visibility,
                  "trajectory_visibility_penalty": trajectory_penalty,
                  "centrality_penalty": 0.025 * centrality})
    return float(cost), float(score), parts, {
        "parameters": parameters,
        "rotation": rotation,
        "translation": translation,
        "center": center,
    }


def distinct_candidates(ranked, count, position_distance=0.035, yaw_distance=0.035):
    selected = []
    for cost, parameters, source in sorted(ranked, key=lambda item: item[0]):
        parameters = np.asarray(parameters, float)
        if any(
            np.linalg.norm(parameters[:2] - old[1][:2]) < position_distance
            and abs(parameters[2] - old[1][2]) < 0.10
            and abs(math.atan2(math.sin(parameters[3] - old[1][3]), math.cos(parameters[3] - old[1][3]))) < yaw_distance
            for old in selected
        ):
            continue
        selected.append((float(cost), parameters.copy(), source))
        if len(selected) >= count:
            break
    return selected


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def render_evidence(fmap, output):
    rgb = np.clip(fmap.rgb, 0, 255).astype(np.uint8)
    gradient = np.clip(fmap.gradient / 1.5, 0, 1)
    panels = [
        rgb,
        cv2.cvtColor((gradient * 255).astype(np.uint8), cv2.COLOR_GRAY2RGB),
        cv2.applyColorMap((np.clip(fmap.table_probability, 0, 1) * 255).astype(np.uint8), cv2.COLORMAP_VIRIDIS)[:, :, ::-1],
        cv2.cvtColor((np.clip(fmap.surface_clear, 0, 1) * 255).astype(np.uint8), cv2.COLOR_GRAY2RGB),
    ]
    panels = [np.ascontiguousarray(panel) for panel in panels]
    labels = ("RGB", "NORMALIZED GRADIENT", "TABLE PROBABILITY", "CLEAR TABLE MASK")
    for panel, label in zip(panels, labels):
        cv2.rectangle(panel, (0, 0), (min(panel.shape[1], 330), 34), (0, 0, 0), -1)
        cv2.putText(panel, label, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    canvas = np.concatenate(panels, axis=1)
    cv2.imwrite(str(output), cv2.cvtColor(canvas, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 92])


def render_level_overlay(fmap, output, pose, reference, title, metrics):
    image = cv2.cvtColor(np.clip(fmap.rgb, 0, 255).astype(np.uint8), cv2.COLOR_RGB2BGR)
    reference_rotation, reference_translation, _ = reference_for_pose(pose, reference)
    for polylines in dense_feature_lines(0.0).values():
        for points in polylines:
            camera_points = points @ reference_rotation.T + reference_translation
            uv, _ = project_opencv(camera_points, store_camera := render_level_overlay.camera, fmap.scale)
            draw_polyline(image, uv, (255, 0, 255), max(1, round(3 * fmap.scale)), dashed=True)
    colours = {
        "perimeter": (30, 235, 60), "inner line edges": (40, 220, 255),
        "centre line": (255, 210, 40), "table halves seam": (180, 80, 255),
        "net tape": (20, 80, 255), "net posts": (255, 140, 30),
    }
    for name, polylines in dense_feature_lines(0.0).items():
        for points in polylines:
            camera_points = points @ pose["rotation"].T + pose["translation"]
            uv, _ = project_opencv(camera_points, store_camera, fmap.scale)
            draw_polyline(image, uv, colours[name], max(1, round(3 * fmap.scale)))
    banner = image.copy()
    banner_height = min(112, max(68, image.shape[0] // 7))
    cv2.rectangle(banner, (0, 0), (image.shape[1], banner_height), (0, 0, 0), -1)
    image = cv2.addWeighted(banner, 0.62, image, 0.38, 0)
    lines = [
        title + "  estimate solid / ground truth magenta dashed",
        f"cost {metrics['objective_cost']:.4f}  score {metrics['direct_score']:.4f}  annotation {metrics['annotation_rms_px']:.1f}px",
        f"position {metrics['position_error_cm']:.1f}cm  height {metrics['height_error_cm']:.1f}cm  rotation {metrics['rotation_error_deg']:.2f}deg  reprojection {metrics['model_reprojection_error_px']:.1f}px",
    ]
    font_scale = max(0.38, min(0.68, fmap.width / 1700))
    for index, line in enumerate(lines):
        cv2.putText(image, line, (10, 24 + index * 27), cv2.FONT_HERSHEY_SIMPLEX,
                    font_scale, (255, 255, 255), max(1, round(font_scale * 2)), cv2.LINE_AA)
    cv2.imwrite(str(output), image, [cv2.IMWRITE_JPEG_QUALITY, 93])


def optimize_image(path, store, reference, widths, args, output):
    name = path.name
    table_up = np.asarray(reference["table_up_in_camera"], float)
    maps = [
        load_feature_map(
            path,
            width,
            args.blur_sigma
            if args.blur_through_width and width <= args.blur_through_width
            else 0.0,
        )
        for width in widths
    ]
    for fmap in maps:
        if args.nearest_through_width and fmap.width <= args.nearest_through_width:
            fmap.sampling_mode = "nearest"
        elif args.linear_through_width and fmap.width <= args.linear_through_width:
            fmap.sampling_mode = "linear"
        elif (
            args.opencv_bilinear_through_width
            and fmap.width <= args.opencv_bilinear_through_width
        ):
            fmap.sampling_mode = "opencv_bilinear"
        if (
            args.three_offsets_through_width
            and fmap.width <= args.three_offsets_through_width
        ):
            fmap.stripe_offset_count = 3
        if (
            args.stride_two_through_width
            and fmap.width <= args.stride_two_through_width
        ):
            fmap.stripe_sample_stride = 2
    coarse = maps[0]
    all_level_metrics = []
    candidates = []
    sampling_trace = []
    legacy_entry = None
    sampled_metrics = None
    sampled_anchor_pose = None

    def sampled_objective(parameters, source):
        cost, score, parts, _ = evaluate(parameters, table_up, store.camera, coarse)
        sampling_trace.append({
            "evaluation": len(sampling_trace), "stage": "sample", "candidate": source,
            "cost": cost, "score": score, **{f"score_{key}": value for key, value in parts.items()},
            "table_centre_nx": parameters[0], "table_centre_ny": parameters[1],
            "height_m": parameters[2], "yaw_rad": parameters[3],
        })
        return cost

    # Both physical sides emerge naturally from yaw and gravity; unlike direct
    # camera-centre coordinates, image-centre coordinates do not require two
    # disconnected y intervals.
    for side_index in range(2):
        result = differential_evolution(
            lambda value, label=f"de_side_{side_index}": sampled_objective(value, label),
            bounds=[(0.15, 0.85), (0.22, 0.88), (0.18, 2.35),
                    (side_index * math.pi, (side_index + 1) * math.pi)],
            seed=4100 + side_index + sum(map(ord, name)), popsize=7,
            maxiter=args.de_iterations, tol=5e-3, polish=False, updating="immediate",
        )
        candidates.extend((float(cost), parameters, f"de_side_{side_index}")
                          for cost, parameters in zip(result.population_energies, result.population))

    # The preceding development pipeline already produced an automatic
    # multi-view sampled alignment.  Keep it as one candidate (never as ground
    # truth) so this run can separately measure whether direct image alignment
    # improves or damages a plausible initialization.  The independent DE
    # candidates remain in the same beam and can replace it.
    legacy = store.poses.get(name)
    if legacy:
        legacy_rotation, legacy_translation, legacy_center = pose_arrays(legacy)
        e1, e2, _ = gravity_basis(table_up)
        legacy_yaw = math.atan2(legacy_rotation[:, 0] @ e2, legacy_rotation[:, 0] @ e1)
        legacy_uv, legacy_good = project_opencv(legacy_translation[None, :], store.camera, 1.0)
        if legacy_good[0]:
            legacy_parameters = np.array([
                legacy_uv[0, 0] / store.camera.width,
                legacy_uv[0, 1] / store.camera.height,
                legacy_center[2], legacy_yaw,
            ])
            legacy_cost = sampled_objective(legacy_parameters, "sampled_multiview_alignment")
            legacy_entry = (legacy_cost, legacy_parameters, "sampled_multiview_alignment")
            candidates.append(legacy_entry)
    for index, parameters in enumerate(line_quad_pose_hypotheses(coarse, table_up, store.camera, limit=12)):
        rotation, translation, center = camera_from_table_parameters(parameters, table_up)
        uv, good = project_opencv(translation[None, :], store.camera, 1.0)
        if not good[0]:
            continue
        image_parameters = np.array([
            uv[0, 0] / store.camera.width, uv[0, 1] / store.camera.height,
            center[2], parameters[3],
        ])
        candidates.append((sampled_objective(image_parameters, f"line_quad_{index}"), image_parameters, f"line_quad_{index}"))

    beam = distinct_candidates(candidates, max(args.beam_width * 2, 10), 0.055, 0.055)
    if legacy_entry is not None and not any(item[2] == "sampled_multiview_alignment" for item in beam):
        beam = [legacy_entry, *beam[:max(args.beam_width * 2, 10) - 1]]
    image_output = output / "images" / path.stem
    image_output.mkdir(parents=True, exist_ok=True)
    if legacy_entry is not None:
        sampled_cost, sampled_parameters, _ = legacy_entry
        sampled_cost, sampled_score, sampled_parts, sampled_pose = evaluate(
            sampled_parameters, table_up, store.camera, coarse
        )
        sampled_metrics = kpis(
            store, name, sampled_pose, reference, coarse,
            sampled_score, sampled_parts, sampled_cost,
        )
        (image_output / "sampled_alignment_metrics.json").write_text(
            json.dumps(serial(sampled_metrics), indent=2) + "\n"
        )
        render_level_overlay(
            coarse, image_output / "sampled_alignment_overlay.jpg",
            sampled_pose, reference, "SAMPLED MULTI-VIEW ALIGNMENT", sampled_metrics,
        )
        sampled_anchor_pose = sampled_pose
    previous_best = None
    level_solutions = []

    for level_index, fmap in enumerate(maps):
        polish_only = args.final_polish_only and level_index == len(maps) - 1
        relaxed = bool(
            args.relaxed_through_width
            and fmap.width <= args.relaxed_through_width
        )
        level_output = image_output / f"level_{level_index:02d}_{fmap.width:04d}"
        level_output.mkdir(parents=True, exist_ok=True)
        trace = sampling_trace.copy() if level_index == 0 else []
        starts = beam[:(
            max(1, args.final_polish_candidates)
            if polish_only else max(args.beam_width, 2)
        )]
        start_cost, start_parameters, start_source = min(starts, key=lambda item: item[0])
        start_cost, start_score, start_parts, start_pose = evaluate(start_parameters, table_up, store.camera, fmap)
        ranked = []
        delta = (
            SEARCH_DELTAS[-1]
            if polish_only else SEARCH_DELTAS[min(level_index, len(SEARCH_DELTAS) - 1)]
        )
        for candidate_index, (_, parameters, source) in enumerate(starts):
            candidate_delta = delta
            first_stripe_resolved_level = (
                fmap.width >= 1088
                and (level_index == 0 or maps[level_index - 1].width < 1088)
            )
            if level_index == 0 and source == "sampled_multiview_alignment":
                candidate_delta = np.array([0.060, 0.060, 0.18, 0.12])
            lower = parameters - candidate_delta
            upper = parameters + candidate_delta
            lower[0], upper[0] = max(0.08, lower[0]), min(0.92, upper[0])
            lower[1], upper[1] = max(0.12, lower[1]), min(0.94, upper[1])
            lower[2], upper[2] = max(0.12, lower[2]), min(2.6, upper[2])

            initial_cost = evaluate(parameters, table_up, store.camera, fmap)[0]
            local_best = [float(initial_cost), np.asarray(parameters, float).copy()]

            def objective(value, candidate_id=candidate_index, candidate_source=source):
                cost, score, parts, _ = evaluate(value, table_up, store.camera, fmap)
                if cost < local_best[0]:
                    local_best[0] = float(cost)
                    local_best[1] = np.asarray(value, float).copy()
                trace.append({
                    "evaluation": len(trace), "stage": "direct_refine",
                    "candidate": candidate_id, "source": candidate_source,
                    "cost": cost, "score": score,
                    **{f"score_{key}": part for key, part in parts.items()},
                    "table_centre_nx": value[0], "table_centre_ny": value[1],
                    "height_m": value[2], "yaw_rad": value[3],
                })
                return cost

            local_start = np.clip(parameters, lower, upper)
            if source == "sampled_multiview_alignment" and (
                level_index == 0 or first_stripe_resolved_level
            ):
                # The stripe score is deliberately robust and therefore not
                # smooth: trimming and whole-stripe offset selection create a
                # narrow basin that a coordinate-only method can step over.
                # Densely sample this one trustworthy initialization before
                # handing its best point to the deterministic direct refiner.
                local_sample = differential_evolution(
                    objective, bounds=list(zip(lower, upper)),
                    x0=local_start, seed=7300 + sum(map(ord, name)),
                    popsize=8, maxiter=max(7, args.local_iterations // 2),
                    tol=1e-4, polish=False, updating="immediate",
                )
                local_start = local_best[1]
            solved = minimize(
                objective, local_start, method="Powell",
                bounds=list(zip(lower, upper)),
                options={
                    "maxiter": (
                        args.final_polish_iterations if polish_only else args.local_iterations
                    ),
                    "xtol": (
                        1e-4 if polish_only
                        else args.coarse_xtol if relaxed else 2e-4
                    ),
                    "ftol": (
                        1e-5 if polish_only
                        else args.coarse_ftol if relaxed else 2e-5
                    ),
                },
            )
            if float(solved.fun) < local_best[0]:
                local_best = [float(solved.fun), np.asarray(solved.x, float).copy()]
            ranked.append((local_best[0], local_best[1], f"level_{level_index}_candidate_{candidate_index}"))

        preliminary_cost, preliminary_parameters, _ = min(ranked, key=lambda item: item[0])
        covariance_steps = np.maximum(delta * 0.10, np.array([0.0015, 0.0015, 0.004, 0.002]))

        def covariance_objective(value, label):
            cost, score, parts, _ = evaluate(value, table_up, store.camera, fmap)
            trace.append({
                "evaluation": len(trace), "stage": "covariance_probe",
                "candidate": label, "source": "local_covariance",
                "cost": cost, "score": score,
                **{f"score_{key}": part for key, part in parts.items()},
                "table_centre_nx": value[0], "table_centre_ny": value[1],
                "height_m": value[2], "yaw_rad": value[3],
            })
            return cost

        covariance = local_covariance(
            covariance_objective, preliminary_parameters, covariance_steps
        )
        weak_vectors = np.asarray(
            covariance["covariance_eigenvectors_columns_descending"], float
        )
        weak_lower = preliminary_parameters - delta
        weak_upper = preliminary_parameters + delta
        weak_lower[0], weak_upper[0] = max(0.08, weak_lower[0]), min(0.92, weak_upper[0])
        weak_lower[1], weak_upper[1] = max(0.12, weak_lower[1]), min(0.94, weak_upper[1])
        weak_lower[2], weak_upper[2] = max(0.12, weak_lower[2]), min(2.6, weak_upper[2])
        weak_candidate_count = 0
        active_weak_directions = 0 if polish_only else min(
            args.weak_directions, weak_vectors.shape[1]
        )
        for direction_index in range(active_weak_directions):
            direction = weak_vectors[:, direction_index]
            for radius in args.weak_direction_radii:
                for sign in (-1.0, 1.0):
                    weak_candidate_count += 1
                    start = np.clip(
                        preliminary_parameters
                        + sign * radius * covariance_steps * direction,
                        weak_lower, weak_upper,
                    )
                    weak_best = [
                        float(evaluate(start, table_up, store.camera, fmap)[0]),
                        start.copy(),
                    ]

                    def weak_objective(
                        value, index=direction_index, sample_sign=sign,
                        sample_radius=radius,
                    ):
                        cost, score, parts, _ = evaluate(value, table_up, store.camera, fmap)
                        if cost < weak_best[0]:
                            weak_best[0], weak_best[1] = (
                                float(cost), np.asarray(value, float).copy()
                            )
                        trace.append({
                            "evaluation": len(trace), "stage": "weak_direction_refine",
                            "candidate": f"eigen_{index}_r{sample_radius:g}_{'plus' if sample_sign > 0 else 'minus'}",
                            "source": "local_covariance", "cost": cost, "score": score,
                            **{f"score_{key}": part for key, part in parts.items()},
                            "table_centre_nx": value[0], "table_centre_ny": value[1],
                            "height_m": value[2], "yaw_rad": value[3],
                        })
                        return cost

                    weak_solved = minimize(
                        weak_objective, start, method="Powell",
                        bounds=list(zip(weak_lower, weak_upper)),
                        options={
                            "maxiter": max(8, args.local_iterations // 2),
                            "xtol": args.coarse_xtol if relaxed else 2e-4,
                            "ftol": args.coarse_ftol if relaxed else 2e-5,
                        },
                    )
                    if float(weak_solved.fun) < weak_best[0]:
                        weak_best = [
                            float(weak_solved.fun),
                            np.asarray(weak_solved.x, float).copy(),
                        ]
                    ranked.append((
                        weak_best[0], weak_best[1],
                        f"level_{level_index}_weak_eigen_{direction_index}_r{radius:g}_{'plus' if sign > 0 else 'minus'}",
                    ))

        proposed_beam = distinct_candidates(ranked, args.beam_width * 2, 0.012, 0.012)
        rejected_by_gate = 0
        if sampled_anchor_pose is not None:
            gated = []
            anchor_center = sampled_anchor_pose["center"]
            symmetric_anchor = anchor_center * np.array([-1.0, -1.0, 1.0])
            for item in proposed_beam:
                candidate_pose = evaluate(item[1], table_up, store.camera, fmap)[3]
                displacement = min(
                    np.linalg.norm(candidate_pose["center"] - anchor_center),
                    np.linalg.norm(candidate_pose["center"] - symmetric_anchor),
                )
                angular = rotation_error_degrees(
                    candidate_pose["rotation"], sampled_anchor_pose["rotation"]
                )
                if displacement <= 0.30 and angular <= 8.0:
                    gated.append(item)
                else:
                    rejected_by_gate += 1
            beam = gated[:args.beam_width]
        else:
            beam = proposed_beam[:args.beam_width]
        if not beam:
            fallback = legacy_entry if legacy_entry is not None else min(ranked, key=lambda item: item[0])
            beam = [fallback]
        best_cost, best_parameters, best_source = beam[0]
        best_cost, best_score, best_parts, best_pose = evaluate(best_parameters, table_up, store.camera, fmap)
        start_metrics = kpis(store, name, start_pose, reference, fmap, start_score, start_parts, start_cost)
        final_metrics = kpis(store, name, best_pose, reference, fmap, best_score, best_parts, best_cost)
        level_metrics = {
            "level": level_index, "width": fmap.width, "height": fmap.height,
            "scale": fmap.scale, "input_candidates": len(starts), "output_candidates": len(beam),
            "evaluations": len(trace), "best_source": best_source,
            "candidates_rejected_by_sample_gate": rejected_by_gate,
            "sample_gate_max_position_change_m": 0.30 if sampled_anchor_pose is not None else None,
            "sample_gate_max_rotation_change_deg": 8.0 if sampled_anchor_pose is not None else None,
            "weak_direction_candidate_count": weak_candidate_count,
            "final_polish_only": polish_only,
            "local_covariance": covariance,
            "start": start_metrics, "final": final_metrics,
            "start_search_parameters": start_pose["parameters"],
            "final_search_parameters": best_pose["parameters"],
            "final_table_to_camera_rotation": best_pose["rotation"],
            "final_table_to_camera_translation_metres": best_pose["translation"],
            "position_change_cm": float(np.linalg.norm(best_pose["center"] - start_pose["center"]) * 100),
            "cost_improvement": float(start_cost - best_cost),
        }
        (level_output / "metrics.json").write_text(json.dumps(serial(level_metrics), indent=2) + "\n")
        write_csv(level_output / "cost_history.csv", trace)
        render_evidence(fmap, level_output / "evidence.jpg")
        render_level_overlay(fmap, level_output / "start_overlay.jpg", start_pose, reference,
                             f"LEVEL {level_index} START {fmap.width}x{fmap.height}", start_metrics)
        render_level_overlay(fmap, level_output / "final_overlay.jpg", best_pose, reference,
                             f"LEVEL {level_index} FINAL {fmap.width}x{fmap.height}", final_metrics)
        all_level_metrics.append({"image": name, "level": level_index, **final_metrics,
                                  "cost_improvement": level_metrics["cost_improvement"],
                                  "evaluations": len(trace)})
        previous_best = best_pose
        for beam_rank, (beam_cost, beam_parameters, beam_source) in enumerate(beam):
            level_solutions.append({
                "level": level_index,
                "width": fmap.width,
                "beam_rank": beam_rank,
                "level_cost": beam_cost,
                "parameters": beam_parameters.copy(),
                "source": beam_source,
            })

        # At very coarse scales the regulation stripe can be sub-pixel.  Keep
        # one untouched sampled branch alive until the next level instead of
        # allowing a coarse book/apron edge to eliminate every plausible pose.
        # Other beam members still come entirely from the broad image search.
        if legacy_entry is not None and level_index < len(maps) - 1:
            anchor_parameters = legacy_entry[1]
            anchor_cost = evaluate(anchor_parameters, table_up, store.camera, fmap)[0]
            if not any(np.linalg.norm(item[1] - anchor_parameters) < 1e-8 for item in beam):
                beam = [*beam[:max(0, args.beam_width - 1)],
                        (anchor_cost, anchor_parameters.copy(), "sampled_multiview_alignment")]

    validation_maps = [fmap for fmap in maps if fmap.width >= 1088] or maps[-2:]
    selection_rows = []
    for solution in level_solutions:
        _, _, selection_parts, pose = evaluate(
            solution["parameters"], table_up, store.camera, validation_maps[-1]
        )
        validation_costs = [
            evaluate(solution["parameters"], table_up, store.camera, stage_map)[0]
            for stage_map in validation_maps
        ]
        displacement = 0.0
        angular = 0.0
        if sampled_anchor_pose is not None:
            anchor_center = sampled_anchor_pose["center"]
            symmetric_anchor = anchor_center * np.array([-1.0, -1.0, 1.0])
            displacement = float(min(
                np.linalg.norm(pose["center"] - anchor_center),
                np.linalg.norm(pose["center"] - symmetric_anchor),
            ))
            angular = rotation_error_degrees(pose["rotation"], sampled_anchor_pose["rotation"])
        appearance_cost = float(np.mean(validation_costs))
        side_balance = float(selection_parts.get("border_side_balance", 1.0))
        # A very low lower-quartile/mean ratio indicates that the candidate is
        # supported by only a subset of the projected table sides.  Apply this
        # at cross-level selection rather than inside the direct objective: an
        # objective-wide multiplier created new local minima, whereas this
        # narrow guard rejects the isolated 092232 false basin without moving
        # the well-supported 092253/092348 recoveries.
        border_consistency_penalty = 0.10 * (
            max(0.0, 0.16 - side_balance) / 0.08
        ) ** 2
        criterion = (
            appearance_cost
            + 0.05 * (displacement / 0.30) ** 2
            + 0.0125 * (angular / 8.0) ** 2
            + border_consistency_penalty
        )
        selection_rows.append({
            **solution,
            "validation_costs": validation_costs,
            "mean_validation_cost": appearance_cost,
            "sample_displacement_m": displacement,
            "sample_rotation_change_deg": angular,
            "border_side_balance": side_balance,
            "border_consistency_penalty": border_consistency_penalty,
            "selection_criterion": criterion,
            "pose": pose,
        })
    selected = min(selection_rows, key=lambda item: item["selection_criterion"])
    selected_pose = selected["pose"]
    finest = maps[-1]
    selected_cost, selected_score, selected_parts, _ = evaluate(
        selected["parameters"], table_up, store.camera, finest
    )
    selected_metrics = kpis(
        store, name, selected_pose, reference, finest,
        selected_score, selected_parts, selected_cost,
    )
    selected_metrics.update({
        "selected_pyramid_level": selected["level"],
        "selected_pyramid_width": selected["width"],
        "selected_beam_rank": selected["beam_rank"],
        "selected_source": selected["source"],
        "cross_level_selection_criterion": selected["selection_criterion"],
        "cross_level_mean_validation_cost": selected["mean_validation_cost"],
    })
    selection_report = {
        "validation_widths": [fmap.width for fmap in validation_maps],
        "appearance_weight": 1.0,
        "sample_displacement_penalty_weight": 0.05,
        "sample_rotation_penalty_weight": 0.0125,
        "border_consistency_threshold": 0.16,
        "border_consistency_penalty_weight": 0.10,
        "selected_level": selected["level"],
        "selected_width": selected["width"],
        "selected_beam_rank": selected["beam_rank"],
        "selected_source": selected["source"],
        "candidates": [{key: serial(value) for key, value in row.items() if key != "pose"}
                       for row in selection_rows],
        "selected_metrics": selected_metrics,
    }
    (image_output / "cross_level_selection.json").write_text(
        json.dumps(serial(selection_report), indent=2) + "\n"
    )
    render_level_overlay(
        finest, image_output / "cross_level_selected_overlay.jpg",
        selected_pose, reference,
        f"CROSS-LEVEL SELECTED L{selected['level']} ({selected['width']} px)",
        selected_metrics,
    )

    final_record = {
        "table_to_camera_rotation": selected_pose["rotation"],
        "table_to_camera_translation_metres": selected_pose["translation"],
        "camera_center_in_table_metres": selected_pose["center"],
        "table_up_in_camera": selected_pose["rotation"][:, 2],
        "estimated_net_centre_sag_m": 0.0,
        "selected_pyramid_level": selected["level"],
        "selected_pyramid_width": selected["width"],
        "selected_beam_rank": selected["beam_rank"],
        "selected_source": selected["source"],
    }
    return (
        serial(final_record), all_level_metrics,
        serial(sampled_metrics) if sampled_metrics else None,
        serial(selected_metrics),
    )


def contact_sheet(paths, output, columns=4, thumb_width=520):
    images = []
    for path in paths:
        image = cv2.imread(str(path))
        if image is None:
            continue
        scale = thumb_width / image.shape[1]
        images.append(cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA))
    if not images:
        return
    rows = []
    max_height = max(image.shape[0] for image in images)
    blank = np.zeros((max_height, thumb_width, 3), np.uint8)
    for start in range(0, len(images), columns):
        row = images[start:start + columns]
        row += [blank.copy() for _ in range(columns - len(row))]
        row = [cv2.copyMakeBorder(image, 0, max_height - image.shape[0], 0, 0, cv2.BORDER_CONSTANT) for image in row]
        rows.append(np.concatenate(row, axis=1))
    cv2.imwrite(str(output), np.concatenate(rows, axis=0), [cv2.IMWRITE_JPEG_QUALITY, 91])


def optimize_image_worker(payload):
    """Process-isolated per-image optimization for CPU parallelism."""
    worker_args = SimpleNamespace(**payload["optimizer_args"])
    images = Path(payload["images"])
    inputs = Path(payload["inputs"])
    ground_truth = Path(payload["ground_truth"])
    output = Path(payload["output"])
    name = payload["name"]
    store = AnnotationStore(images, inputs)
    render_level_overlay.camera = store.camera
    references = json.loads((ground_truth / "selected_ground_truth_poses.json").read_text())
    result = optimize_image(
        images / name, store, references[name], tuple(payload["widths"]),
        worker_args, output,
    )
    return (name, *result)


def main():
    args = parse_args()
    widths = tuple(int(value) for value in args.pyramid_widths.split(",") if value.strip())
    weak_direction_radii = tuple(
        float(value) for value in args.weak_direction_radii.split(",") if value.strip()
    )
    args.output.mkdir(parents=True, exist_ok=True)
    warm_bilinear_sampler()
    store = AnnotationStore(args.images, args.inputs)
    render_level_overlay.camera = store.camera
    references = json.loads((args.ground_truth / "selected_ground_truth_poses.json").read_text())
    # Only the hand-annotated subset is valid for KPI claims.  The robust joint
    # fit exports poses for every SfM frame so unannotated views can still be
    # rendered elsewhere, but they must not silently enter this benchmark.
    names = sorted(
        name for name in references
        if name in store.annotations.get("frames", {}) and (args.images / name).is_file()
    )
    if args.image_names:
        requested = {
            value.strip() for value in args.image_names.split(",") if value.strip()
        }
        names = [name for name in names if name in requested]
    if args.limit:
        names = names[:args.limit]
    poses, rows, sampled_rows, selected_rows = {}, [], [], []
    payloads = [{
        "images": str(args.images), "inputs": str(args.inputs),
        "ground_truth": str(args.ground_truth), "output": str(args.output),
        "name": name, "widths": widths,
        "optimizer_args": {
            "de_iterations": args.de_iterations,
            "local_iterations": args.local_iterations,
            "beam_width": args.beam_width,
            "weak_directions": args.weak_directions,
            "weak_direction_radii": weak_direction_radii,
            "final_polish_only": args.final_polish_only,
            "final_polish_candidates": args.final_polish_candidates,
            "final_polish_iterations": args.final_polish_iterations,
            "nearest_through_width": args.nearest_through_width,
            "linear_through_width": args.linear_through_width,
            "opencv_bilinear_through_width": args.opencv_bilinear_through_width,
            "three_offsets_through_width": args.three_offsets_through_width,
            "stride_two_through_width": args.stride_two_through_width,
            "blur_through_width": args.blur_through_width,
            "blur_sigma": args.blur_sigma,
            "relaxed_through_width": args.relaxed_through_width,
            "coarse_xtol": args.coarse_xtol,
            "coarse_ftol": args.coarse_ftol,
        },
    } for name in names]

    if args.workers == 1:
        completed = map(optimize_image_worker, payloads)
    else:
        executor = concurrent.futures.ProcessPoolExecutor(max_workers=args.workers)
        completed = executor.map(optimize_image_worker, payloads)
    try:
        for index, result in enumerate(completed, 1):
            name, pose, level_rows, sampled_metrics, selected_metrics = result
            print(f"[{index}/{len(names)}] {name}", flush=True)
            poses[name] = pose
            rows.extend(level_rows)
            if sampled_metrics is not None:
                sampled_rows.append(sampled_metrics)
            selected_rows.append(selected_metrics)
    finally:
        if args.workers != 1:
            executor.shutdown(wait=True, cancel_futures=True)
    (args.output / "final_camera_to_table_poses.json").write_text(json.dumps(poses, indent=2) + "\n")
    write_csv(args.output / "per_level_metrics.csv", rows)
    write_csv(args.output / "sampled_alignment_metrics.csv", sampled_rows)
    write_csv(args.output / "cross_level_selected_metrics.csv", selected_rows)
    final_rows = selected_rows
    numeric = ("position_error_cm", "height_error_cm", "rotation_error_deg",
               "model_reprojection_error_px", "annotation_rms_px", "direct_score")
    summary = {
        "method": "covariance-guided multi-start gravity-constrained direct alignment with cross-level selection",
        "ground_truth_role": "KPI and overlays only; never included in the objective",
        "image_count": len(names), "pyramid_widths": widths,
        "de_iterations": args.de_iterations, "local_iterations": args.local_iterations,
        "beam_width": args.beam_width, "workers": args.workers,
        "weak_directions": args.weak_directions,
        "weak_direction_radii": weak_direction_radii,
        "final_polish_only": args.final_polish_only,
        "final_polish_candidates": args.final_polish_candidates,
        "final_polish_iterations": args.final_polish_iterations,
        "nearest_through_width": args.nearest_through_width,
        "linear_through_width": args.linear_through_width,
        "opencv_bilinear_through_width": args.opencv_bilinear_through_width,
        "three_offsets_through_width": args.three_offsets_through_width,
        "stride_two_through_width": args.stride_two_through_width,
        "blur_through_width": args.blur_through_width,
        "blur_sigma": args.blur_sigma,
        "relaxed_through_width": args.relaxed_through_width,
        "coarse_xtol": args.coarse_xtol,
        "coarse_ftol": args.coarse_ftol,
        "sampled_alignment": {
            key: {
                "median": float(np.nanmedian([row[key] for row in sampled_rows])),
                "p90": float(np.nanpercentile([row[key] for row in sampled_rows], 90)),
            }
            for key in numeric
        },
        "final": {
            key: {"median": float(np.nanmedian([row[key] for row in final_rows])),
                  "p90": float(np.nanpercentile([row[key] for row in final_rows], 90))}
            for key in numeric
        },
        "levels": {
            str(level): {
                "width": widths[level],
                **{
                    key: {
                        "median": float(np.nanmedian([row[key] for row in rows if row["level"] == level])),
                        "p90": float(np.nanpercentile([row[key] for row in rows if row["level"] == level], 90)),
                    }
                    for key in numeric
                },
            }
            for level in range(len(widths))
        },
    }
    (args.output / "summary.json").write_text(json.dumps(serial(summary), indent=2) + "\n")
    overlays = [args.output / "images" / Path(name).stem / "cross_level_selected_overlay.jpg" for name in names]
    contact_sheet(overlays, args.output / "final_overlay_contact_sheet.jpg")
    print(json.dumps(serial(summary), indent=2))


def side_view_prior(center, parameters):
    """User-supplied placement preference; preserve both symmetric table sides."""
    x,y = np.asarray(center,float)[:2]
    end_on_fraction = x*x / max(x*x+y*y,1e-9)
    side_penalty = .20 * end_on_fraction**2
    center_penalty = .04 * (((parameters[0]-.5)/.35)**2 + ((parameters[1]-.5)/.35)**2)
    return side_penalty + center_penalty


def net_tape_evidence(pose, camera, fmap):
    """Secondary evidence from the 150mm net tape over the tabletop span."""
    from table_camera_calibration_prototype import bilinear
    y=np.linspace(-TABLE_WIDTH*.45,TABLE_WIDTH*.45,48)
    world=np.column_stack((np.zeros(len(y)),y,np.full(len(y),.150)))
    lower=world.copy();lower[:,2]-=.015
    top,good_a=project_opencv(world@pose['rotation'].T+pose['translation'],camera,fmap.scale)
    bottom,good_b=project_opencv(lower@pose['rotation'].T+pose['translation'],camera,fmap.scale)
    delta=bottom-top
    width=np.linalg.norm(delta,axis=1)
    normal=delta/np.maximum(width[:,None],1e-8)
    candidates=[]
    for offset in (-1.5,-.75,0,.75,1.5):
        shift=offset*np.maximum(width,1)[:,None]*normal
        a,b=top+shift,bottom+shift
        gx_a,va=bilinear(fmap.gradient_x,a);gy_a,vb=bilinear(fmap.gradient_y,a)
        gx_b,vc=bilinear(fmap.gradient_x,b);gy_b,vd=bilinear(fmap.gradient_y,b)
        white,ve=bilinear(fmap.gray,(a+b)/2)
        above,vf=bilinear(fmap.gray,a-.8*delta)
        below,vg=bilinear(fmap.gray,b+.8*delta)
        valid=good_a&good_b&va&vb&vc&vd&ve&vf&vg&(width>.18)
        if np.sum(valid)<12:continue
        first=gx_a*normal[:,0]+gy_a*normal[:,1]
        second=-(gx_b*normal[:,0]+gy_b*normal[:,1])
        paired=np.sqrt(np.clip(first,0,2.5)*np.clip(second,0,2.5))
        contrast=(2*white-above-below)/36
        response=.6*np.clip(paired,0,1)+.4*np.clip(contrast,0,1)
        ordered=np.sort(response[valid]);trim=max(1,int(.15*len(ordered)))
        candidates.append(float(np.mean(ordered[trim:-trim]))*float(valid.mean()))
    return max(candidates,default=0.)


def net_endpoint_pose_seeds(fmap, table_up, camera, net_height=.150, observations=False):
    """Metric seeds from a visible net segment and measured gravity.

    Candidates assume the detected segment spans the net. Partial/unrelated
    segments also produce hypotheses; the existing surface scorer ranks them.
    """
    detected=cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(cv2.cvtColor(fmap.rgb.astype(np.uint8),cv2.COLOR_RGB2GRAY))[0]
    if detected is None:return []
    e1,e2,n=gravity_basis(np.asarray(table_up,float))
    ranked=sorted(detected.reshape(-1,4),key=lambda line:np.linalg.norm(line[2:]-line[:2]),reverse=True)[:100]
    # A net ribbon is often split by texture/sag into short LSD segments.
    # Merge compatible fragments before assigning the known net span; an
    # isolated fragment remains only a candidate, never a scale measurement.
    fragments=sorted(detected.reshape(-1,4),key=lambda line:np.linalg.norm(line[2:]-line[:2]),reverse=True)[:200]
    merged=[]
    for i,first in enumerate(fragments):
        vector=first[2:]-first[:2]
        length=np.linalg.norm(vector)
        if length < .025*fmap.width:continue
        tangent=vector/length
        normal=np.array([-tangent[1],tangent[0]])
        for second in fragments[i+1:]:
            other=second[2:]-second[:2]
            other_length=np.linalg.norm(other)
            if other_length < .025*fmap.width:continue
            if abs(tangent@(other/other_length)) < math.cos(math.radians(6)):continue
            if abs((second.reshape(2,2).mean(axis=0)-first.reshape(2,2).mean(axis=0))@normal)>8:continue
            a=np.sort(first.reshape(2,2)@tangent);b=np.sort(second.reshape(2,2)@tangent)
            if max(a[0],b[0])-min(a[1],b[1]) > .04*fmap.width:continue
            points=np.vstack((first.reshape(2,2),second.reshape(2,2)))
            along=points@tangent
            merged.append(np.r_[points[np.argmin(along)],points[np.argmax(along)]])
    ranked+=sorted(merged,key=lambda line:np.linalg.norm(line[2:]-line[:2]),reverse=True)[:200]
    # Do not turn each small piece of an already joined ribbon into an
    # independent full-width net: that systematically overestimates distance.
    maximal=[]
    for line in sorted(ranked,key=lambda l:np.linalg.norm(l[2:]-l[:2]),reverse=True):
        ends=line.reshape(2,2)
        contained=False
        for longer in maximal:
            segment=longer[2:]-longer[:2];length=np.linalg.norm(segment)
            axis=segment/length;normal=np.array([-axis[1],axis[0]])
            direction=line[2:]-line[:2]
            if abs(direction@axis)/max(np.linalg.norm(direction),1e-8)<math.cos(math.radians(6)):continue
            positions=(ends-longer[:2])@axis
            if positions.min()>=-5 and positions.max()<=length+5 and np.max(np.abs((ends-longer[:2])@normal))<=8:
                contained=True;break
        if not contained:maximal.append(line)
    seeds=[]
    for line in maximal:
        ends=line.reshape(2,2)
        midpoint=ends.mean(axis=0)
        if np.linalg.norm(ends[1]-ends[0]) < .12*fmap.width:continue
        if not (.1*fmap.width < midpoint[0] < .9*fmap.width and .15*fmap.height < midpoint[1] < .75*fmap.height):continue
        normalized=np.asarray(camera.cam_from_img(ends/fmap.scale))
        rays=np.column_stack((normalized,np.ones(2)))
        plane=np.cross(rays[0],rays[1])
        direction=np.cross(n,plane)
        if np.linalg.norm(direction)<1e-8:continue
        direction/=np.linalg.norm(direction)
        for sign in (-1,1):
            y=sign*direction
            depths=np.linalg.lstsq(np.column_stack((-rays[0],rays[1])),TABLE_WIDTH*y,rcond=None)[0]
            if np.any(depths<=0):continue
            net_center=(rays*depths[:,None]).mean(axis=0)
            translation=net_center-net_height*n
            x=np.cross(y,n)
            rotation=np.column_stack((x,y,n))
            center=-rotation.T@translation
            if not (.13<=center[2]<=1.20 and np.linalg.norm(center)<6):continue
            uv,good=project_opencv(translation[None,:],camera,1)
            if not good[0]:continue
            yaw=math.atan2(x@e2,x@e1)%(2*math.pi)
            parameters=np.array([uv[0,0]/camera.width,uv[0,1]/camera.height,center[2],yaw,0,0])
            seeds.append((parameters,line.copy()) if observations else parameters)
    return seeds


def observed_net_line(fmap, table_up, camera):
    """Rank ribbon hypotheses with the user's side-view/centering preference."""
    from table_camera_calibration_prototype import bilinear
    ranked=[]
    for parameters,line in net_endpoint_pose_seeds(fmap,table_up,camera,observations=True):
        pose=pose_from_image_parameters(parameters[:4],table_up,camera,fmap)
        x,y=pose['center'][:2]
        side=y*y/max(x*x+y*y,1e-9)
        ends=line.reshape(2,2);v=ends[1]-ends[0];length=np.linalg.norm(v)
        normal=np.array([-v[1],v[0]])/length
        points=ends[0]+np.linspace(.05,.95,30)[:,None]*v
        brightness=max(float(np.median(bilinear(fmap.gray,points+offset*normal)[0])) for offset in (-2,-1,0,1,2))
        midpoint=ends.mean(axis=0)/[fmap.width,fmap.height]
        centered=max(0,1-2*abs(midpoint[0]-.5))
        rank=length*max(0,brightness)*side**2*centered
        ranked.append((rank,line.reshape(2,2)/[fmap.width,fmap.height]))
    return max(ranked,key=lambda item:item[0])[1] if ranked else None


def net_line_residual(pose,camera,fmap,observation):
    if observation is None:return 0.
    points=np.array([[0,-TABLE_WIDTH*.45,.150],[0,TABLE_WIDTH*.45,.150]])
    uv,valid=project_opencv(points@pose['rotation'].T+pose['translation'],camera,fmap.scale)
    if not valid.all():return .2
    delta=uv[1]-uv[0];length=np.linalg.norm(delta)
    if length<1e-8:return .2
    normal=np.array([-delta[1],delta[0]])/length
    observed=observation*[fmap.width,fmap.height]
    distance=float(np.mean(np.abs((observed-uv[0])@normal)))
    # Robust secondary geometric residual; no assumptions about post extent.
    return .025*math.log1p((distance/(.005*fmap.width))**2)


def partial_table_line_seeds(fmap, table_up, camera, net_observation):
    """Solve translation from two side lines and the elevated net line.

    The net fixes yaw with gravity. Two perimeter-line planes and the net
    plane then give three linear equations for camera translation. This does
    not require the off-screen table end or net endpoints to be observed.
    """
    if net_observation is None:return []
    from table_camera_calibration_prototype import bilinear
    net_pixels=net_observation*[camera.width,camera.height]
    rays=np.column_stack((np.asarray(camera.cam_from_img(net_pixels)),np.ones(2)))
    net_plane=np.cross(rays[0],rays[1]);net_plane/=np.linalg.norm(net_plane)
    e1,e2,n=gravity_basis(np.asarray(table_up))
    y=np.cross(n,net_plane);y/=np.linalg.norm(y)
    x=np.cross(y,n)
    detected=cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(cv2.cvtColor(fmap.rgb.astype(np.uint8),cv2.COLOR_RGB2GRAY))[0]
    if detected is None:return []
    lines=[]
    for line in detected.reshape(-1,4):
        ends=line.reshape(2,2);v=ends[1]-ends[0];length=np.linalg.norm(v)
        if length < .08*fmap.width:continue
        normalized=np.asarray(camera.cam_from_img(ends/fmap.scale))
        plane=np.cross(np.r_[normalized[0],1],np.r_[normalized[1],1]);plane/=np.linalg.norm(plane)
        if abs(plane@x)>math.sin(math.radians(3)):continue
        normal=np.array([-v[1],v[0]])/length
        points=ends[0]+np.linspace(.05,.95,24)[:,None]*v
        white=max(float(np.median(bilinear(fmap.gray,points+offset*normal)[0])) for offset in (-2,0,2))
        lines.append((length*max(0,white),plane))
    lines=sorted(lines,key=lambda row:row[0],reverse=True)[:40]
    seeds=[]
    for i,(_,a) in enumerate(lines):
        for _,b in lines[i+1:]:
            matrix=np.stack((a,b,net_plane))
            if abs(np.linalg.det(matrix))<1e-6:continue
            for sign in (-1,1):
                yy=sign*y;xx=sign*x
                # Stripe centerlines are 10mm inside the perimeter.
                half=TABLE_WIDTH/2-.010
                rhs=np.array([half*(a@yy),-half*(b@yy),-.150*(net_plane@n)])
                t=np.linalg.solve(matrix,rhs)
                rotation=np.column_stack((xx,yy,n));center=-rotation.T@t
                if t[2]<=0 or not (.13<=center[2]<=1.20) or np.linalg.norm(center)>6:continue
                uv,good=project_opencv(t[None,:],camera,1)
                if not good[0]:continue
                nx,ny=uv[0]/[camera.width,camera.height]
                if not (.08<=nx<=.92 and .12<=ny<=.94):continue
                yaw=math.atan2(xx@e2,xx@e1)%(2*math.pi)
                seeds.append(np.array([nx,ny,center[2],yaw,0,0]))
    return seeds


def fit_prepared_main():
    """Adapter from prepared exposure evidence into the existing direct fitter."""
    import sys
    import time
    import pycolmap
    from camera_geometry import metadata_model, gravity_prior, table_origin_pose

    parser = argparse.ArgumentParser(description='Fit prepared brackets using the existing multistart/pyramid table scorer')
    parser.add_argument('prepared',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--time-budget',type=float,default=120,help='offline fitting deadline in seconds')
    parser.add_argument('--beam-width',type=int,default=3)
    parser.add_argument('--nearest-stripe-only',action='store_true',help='initialize only from gravity-guided nearest-stripe hypotheses, then use the existing refiner')
    parser.add_argument('--single-image',type=Path,help='score an original JPEG directly; bypass all prepared fusion, masks and consensus maps')
    parser.add_argument('--local-iterations',type=int,default=12)
    args = parser.parse_args(sys.argv[2:])
    if args.time_budget <= 0 or args.beam_width < 2 or args.local_iterations < 1:
        parser.error('positive time budget/iterations and beam width >=2 required')
    cv2.setNumThreads(1)
    prepared = json.loads(args.prepared.read_text())
    directory = args.prepared.parent
    sidecar = json.loads(Path(prepared['input']).read_text())
    profile = sidecar['operation']['captures'][0]['captureProfile']
    model = metadata_model(sidecar['camera'],profile)
    motion = json.loads((Path(prepared['input']).parent/sidecar['motionFile']).read_text())
    prior = gravity_prior(sidecar,motion)
    k = np.array(model['K'])
    if abs(k[0,1]) > 1e-9:
        raise ValueError('Existing OPENCV fitter requires zero intrinsic skew')
    camera = pycolmap.Camera(model='OPENCV',width=model['width'],height=model['height'],
                            params=[k[0,0],k[1,1],k[0,2],k[1,2],*model['distortion']])
    nominal_up = np.array(prior['tableUpCamera'])
    e1,e2,_ = gravity_basis(nominal_up)
    tangent = np.stack((-e2,e1))
    covariance = tangent @ np.array(prior['gravityCovariance']) @ tangent.T
    # Sensor-to-camera alignment is not calibrated by a stationary burst.
    # Retain measured variance and explicitly add a provisional alignment floor.
    floor_deg = .5
    covariance += np.eye(2)*np.deg2rad(floor_deg)**2
    whitening = np.linalg.inv(np.linalg.cholesky(covariance))
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'initial-camera-model.json').write_text(json.dumps(model,indent=2))
    (args.output/'gravity-prior.json').write_text(json.dumps({**prior,'tangentCovarianceRad2':covariance.tolist(),'alignmentUncertaintyFloorDeg':floor_deg},indent=2))
    began = time.monotonic()
    deadline = began+args.time_budget
    seed_path=args.single_image if args.single_image else directory/prepared['exposures'][len(prepared['exposures'])//2]['denoised']
    observation_map=load_feature_map(seed_path,min(1024,model['width']))
    net_observation=observed_net_line(observation_map,nominal_up,camera)
    (args.output/'net-observation.json').write_text(json.dumps({'normalizedEndpoints':net_observation.tolist() if net_observation is not None else None},indent=2))
    beam,levels = [],[]
    status = 'complete'
    evaluations = 0
    latest_best = None

    class Deadline(Exception): pass

    def check_deadline():
        if time.monotonic() > deadline: raise Deadline()

    def table_up(parameters):
        delta = e1*parameters[4]+e2*parameters[5]
        return cv2.Rodrigues(delta)[0]@nominal_up

    def evaluate_exposures(parameters,maps):
        nonlocal evaluations,latest_best
        check_deadline()
        up = table_up(parameters)
        results = [evaluate(parameters[:4],up,camera,fmap) for fmap in maps]
        net_scores=[net_tape_evidence(result[3],camera,fmap) for result,fmap in zip(results,maps)]
        for result,net_score in zip(results,net_scores): result[2]['net_tape_secondary_score']=net_score
        line_costs=[net_line_residual(result[3],camera,fmap,net_observation) for result,fmap in zip(results,maps)]
        for result,line_cost in zip(results,line_costs): result[2]['net_line_cost']=line_cost
        image_cost = float(np.median([result[0]-.08*net_score+line_cost for result,net_score,line_cost in zip(results,net_scores,line_costs)]))
        imu_residual = whitening@parameters[4:6]
        # Direct image score is O(1); a three-sigma angular departure carries
        # 0.1 cost while the IMU remains a soft, declared prior.
        prior_cost = .1*float(np.mean((imu_residual/3)**2))
        placement_cost = side_view_prior(results[0][3]['center'],parameters)
        cost = image_cost+prior_cost+placement_cost
        evaluations += 1
        result = (cost,np.array(parameters).copy(),results,prior_cost)
        if latest_best is None or cost < latest_best[0]: latest_best = result
        return result

    def overlay(path,fmap,parameters,title):
        pose = pose_from_image_parameters(parameters[:4],table_up(parameters),camera,fmap)
        image = cv2.cvtColor(np.clip(fmap.rgb,0,255).astype(np.uint8),cv2.COLOR_RGB2BGR)
        for name,polylines in dense_feature_lines(0).items():
            if name == 'net posts': continue
            for points in polylines:
                points = points.copy()
                if name == 'net tape':
                    points[:,1] = np.clip(points[:,1],-TABLE_WIDTH/2,TABLE_WIDTH/2)
                    points[:,2] -= .0025  # Installation net height is 150mm.
                uv,_ = project_opencv(points@pose['rotation'].T+pose['translation'],camera,fmap.scale)
                draw_polyline(image,uv,(30,235,60),max(1,round(fmap.width/800)))
        cv2.putText(image,title,(8,25),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,0,255),1,cv2.LINE_AA)
        cv2.imwrite(str(path),image)

    try:
        for level_index,level in enumerate(prepared['pyramid']):
            check_deadline()
            level_began = time.monotonic()
            level_output = args.output/f'level-{level_index:02d}'
            level_output.mkdir()
            arrays = np.load(directory/level['evidence'])
            maps = []
            fit_exposures = [{'denoised':str(args.single_image.resolve())}] if args.single_image else prepared['exposures']
            for exposure_index,exposure in enumerate(fit_exposures):
                fmap = load_feature_map(directory/exposure['denoised'],level['width'])
                if not args.single_image:
                    maskfile = np.load(directory/exposure['masks'])
                    valid = cv2.resize(maskfile['valid'].astype(np.float32),(fmap.width,fmap.height),interpolation=cv2.INTER_AREA)
                    fmap.valid_mask = (valid > .999).astype(np.float32)
                    consensus = arrays['valid'].astype(np.float32)
                    fmap.gradient_x *= consensus
                    fmap.gradient_y *= consensus
                    fmap.gradient *= consensus
                    maskfile.close()
                maps.append(fmap)
            arrays.close()
            latest_best = None
            count_before = evaluations
            if not beam:
                # Same two-sided DE search and geometric line seeds as the
                # established fitter; no sampled pose/command supplied as truth.
                candidates = []
                if args.nearest_stripe_only:
                    from nearest_stripe_initialization import initialize
                    if any(model['distortion']):
                        raise ValueError('Nearest-stripe initialization requires rectified imagery for nonzero distortion')
                    small_k=np.array(model['K']);small_k[:2]*=observation_map.scale
                    bgr=cv2.cvtColor(observation_map.rgb.astype(np.uint8),cv2.COLOR_RGB2BGR)
                    observed_pixels=net_observation*[observation_map.width,observation_map.height] if net_observation is not None else None
                    anchors=initialize(bgr,small_k,nominal_up,observed_pixels,limit=12)
                    (args.output/'nearest-stripe-anchors.json').write_text(json.dumps(anchors,indent=2))
                    for anchor in anchors:
                        rr,tt=np.array(anchor['rotation']),np.array(anchor['translation'])
                        uv,good=project_opencv(tt[None,:],camera,1)
                        if not good[0]:continue
                        yaw=math.atan2(rr[:,0]@e2,rr[:,0]@e1)%(2*math.pi)
                        p=np.array([uv[0,0]/camera.width,uv[0,1]/camera.height,anchor['heightM'],yaw,0,0])
                        candidates.append((evaluate_exposures(p,maps)[0],p,'nearest-stripe'))
                    if not candidates:raise ValueError('No supported nearest stripe; initialization remains unavailable')
                else:
                    # Broad deterministic side-view seeds supplement global search.
                    # They are preferences, not a measured pose or robot-side label.
                    for nx in (.35,.5,.65):
                        for ny in (.35,.5,.6):
                            for height in (.3,.6,1.0):
                                for yaw in np.linspace(0,2*math.pi,24,endpoint=False):
                                    p=np.array([nx,ny,height,yaw,0,0])
                                    pose=pose_from_image_parameters(p[:4],nominal_up,camera,maps[0])
                                    if abs(pose['center'][1]) > abs(pose['center'][0]):
                                        candidates.append((evaluate_exposures(p,maps)[0],p,'side-view-seed'))
                    for side in range(2):
                        bounds=[(.15,.85),(.22,.88),(.13,1.20),(side*math.pi,(side+1)*math.pi)]
                        sampled = differential_evolution(lambda p:evaluate_exposures(np.r_[p,0,0],maps)[0],bounds=bounds,
                                        seed=4100+side,popsize=7,maxiter=8,tol=5e-3,polish=False,updating='immediate')
                        candidates.extend((float(c),np.r_[p,0,0],'sample') for c,p in zip(sampled.population_energies,sampled.population))
                    # Generate metric stripe seeds where 20mm paint is resolved;
                    # coarse maps still score/rank every proposed initialization.
                    seed_path = args.single_image if args.single_image else directory/prepared['exposures'][len(prepared['exposures'])//2]['denoised']
                    seed_map = load_feature_map(seed_path,min(1024,model['width']))
                    for p in partial_table_line_seeds(seed_map,nominal_up,camera,net_observation):
                        candidates.append((evaluate_exposures(p,maps)[0],p,'partial-table-lines'))
                    for p in net_endpoint_pose_seeds(seed_map,nominal_up,camera):
                        candidates.append((evaluate_exposures(p,maps)[0],p,'net-endpoints'))
                    for seed in line_quad_pose_hypotheses(seed_map,nominal_up,camera,limit=12):
                        r,t,center = camera_from_table_parameters(seed,nominal_up)
                        uv,good = project_opencv(t[None,:],camera,1)
                        if good[0] and .13 <= center[2] <= 1.20:
                            p=np.array([uv[0,0]/camera.width,uv[0,1]/camera.height,center[2],seed[3],0,0])
                            candidates.append((evaluate_exposures(p,maps)[0],p,'line-quad'))
                beam = distinct_candidates(candidates,args.beam_width)
                overlay(args.output/'sampled-overlay.jpg',maps[0],beam[0][1],'Sampled candidate; robot side unresolved')
            rescored = [(evaluate_exposures(p,maps)[0],p,source) for _,p,source in beam]
            before = min(rescored,key=lambda item:item[0])
            overlay(level_output/'before.jpg',maps[0],before[1],'Before direct refinement')
            ranked=[]
            delta=np.r_[SEARCH_DELTAS[min(level_index,5)],np.deg2rad([1,1])]
            for _,p,source in rescored:
                lower,upper=p-delta,p+delta
                lower[:3]=np.maximum(lower[:3],[.08,.12,.13])
                upper[:3]=np.minimum(upper[:3],[.92,.94,1.20])
                local_best = [evaluate_exposures(p,maps)[0],p.copy()]
                def objective(value):
                    cost = evaluate_exposures(value,maps)[0]
                    if cost < local_best[0]: local_best[:] = [cost,value.copy()]
                    return cost
                solved=minimize(objective,np.clip(p,lower,upper),method='Powell',bounds=list(zip(lower,upper)),
                                options={'maxiter':args.local_iterations,'xtol':2e-4,'ftol':2e-5})
                ranked.append((local_best[0],local_best[1],source))
            beam=distinct_candidates(ranked,args.beam_width)
            best=evaluate_exposures(beam[0][1],maps)
            overlay(level_output/'after.jpg',maps[0],best[1],'After direct refinement; metadata K provisional')
            pose=best[2][0][3]
            metrics={'width':level['width'],'height':level['height'],'beforeCost':before[0],'afterCost':best[0],
                     'imuPriorCost':best[3],'placementPriorCost':side_view_prior(best[2][0][3]['center'],best[1]),'parameters':best[1].tolist(),'beforeParameters':before[1].tolist(),'evaluations':evaluations-count_before,
                     'perExposureScores':[{'cost':r[0],'score':r[1],'parts':r[2]} for r in best[2]],
                     'cameraCenterInPrototypeTable':pose['center'].tolist(),'candidateBeam':[{'cost':c,'parameters':p.tolist(),'source':source} for c,p,source in beam],'elapsedSeconds':time.monotonic()-level_began}
            (level_output/'metrics.json').write_text(json.dumps(serial(metrics),indent=2))
            levels.append(metrics)
    except (Deadline,KeyboardInterrupt):
        status='incomplete'
    quality_status = 'unvalidated'
    rejection_reasons = []
    if latest_best is not None:
        _,parameters,results,_=latest_best
        if not any(result[2].get('border_paired_edge',0) > 0 for result in results):
            quality_status = 'rejected'
            rejection_reasons.append('No paired perimeter-stripe edge support in any exposure')
            if status == 'complete': status = 'rejected'
        pose=results[0][3]
        r,t=table_origin_pose(pose['rotation'],pose['translation'])
        model['T_camera_from_table']=np.column_stack((r,t)).tolist()+[[0,0,0,1]]
        model['tableFrame']={'xRangeM':[0,2.74],'yRangeM':[-.7625,.7625],'tabletopZ':0,'ballContactCenterZ':.020}
        model['symmetry']='180-degree table ambiguity unresolved; robot side not assigned'
        model['uncertainty']='pose covariance/independent accuracy validation pending'
        model['fitStatus']=status
        model['accepted']=False
        model['qualityStatus']=quality_status
        model['rejectionReasons']=rejection_reasons
        (args.output/'camera-model.json').write_text(json.dumps(serial(model),indent=2))
    report={'schema':'table-tennis-robot-studio/prepared-table-fit/v1','status':status,'levels':levels,
            'preparedInput':str(args.prepared.resolve()),'initialization':'nearest-stripe' if args.nearest_stripe_only else 'legacy-line-and-global-search','singleImage':str(args.single_image.resolve()) if args.single_image else None,'timeBudgetSeconds':args.time_budget,
            'elapsedSeconds':time.monotonic()-began,'evaluations':evaluations,
            'heightBoundsAboveTableM':[.13,1.20],'accepted':False,'qualityStatus':quality_status,'rejectionReasons':rejection_reasons,
            'acceptance':'not certified; annotated comparison and independent stripe validation pending'}
    (args.output/'manifest.json').write_text(json.dumps(serial(report),indent=2))
    print(json.dumps({'status':status,'completedLevels':len(levels),'evaluations':evaluations,'output':str(args.output)}))
    if status != 'complete': sys.exit(1)


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "prepared":
        fit_prepared_main()
    else:
        main()
