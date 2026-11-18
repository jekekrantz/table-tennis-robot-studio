#!/usr/bin/env python3
"""Refresh image-fit KPIs from saved sampled/refined camera-to-table poses."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np
import pycolmap

import table_camera_calibration_prototype as calibration


KPI_KEYS = (
    "border_edge_distance_px", "border_edge_distance_p90_px",
    "border_edge_clear_distance_px", "border_edge_clear_distance_p90_px",
    "centre_edge_distance_px", "centre_edge_clear_distance_px",
    "middle_edge_distance_px", "middle_edge_clear_distance_px",
    "net_edge_distance_px", "direct_score",
)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("reconstruction", type=Path)
    parser.add_argument("--map-width", type=int, default=1632)
    return parser.parse_args()


def refresh_stage(images, output, camera, poses_name, metrics_name, map_width):
    poses = json.loads((output / poses_name).read_text())
    metrics_path = output / metrics_name
    rows = list(csv.DictReader(metrics_path.open()))
    by_name = {row["image"]: row for row in rows}
    for image_path in images:
        pose = poses[image_path.name]
        rotation = np.asarray(pose["table_to_camera_rotation"])
        translation = np.asarray(pose["table_to_camera_translation_metres"])
        fmap = calibration.load_feature_map(image_path, map_width)
        projected = calibration.project_camera_groups(rotation, translation, camera, fmap)
        by_name[image_path.name].update({
            key: float(value)
            for key, value in calibration.observed_edge_distances(projected, fmap).items()
        })
    fieldnames = list(rows[0])
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with metrics_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return rows


def aggregate(rows):
    result = {}
    for key in KPI_KEYS:
        values = np.asarray([float(row[key]) for row in rows], float)
        result[key] = {
            "median": float(np.nanmedian(values)),
            "p90": float(np.nanpercentile(values, 90)),
            "maximum": float(np.nanmax(values)),
        }
    return result


def main():
    args = parse_args()
    reconstruction = pycolmap.Reconstruction(args.reconstruction)
    camera = next(iter(reconstruction.cameras.values()))
    images = calibration.list_images(args.images)
    sampled = refresh_stage(
        images, args.output, camera,
        "camera_to_table_poses.json", "sampled_per_image_metrics.csv", args.map_width,
    )
    refined = refresh_stage(
        images, args.output, camera,
        "refined_camera_to_table_poses.json", "per_image_metrics.csv", args.map_width,
    )
    summary_path = args.output / "summary.json"
    summary = json.loads(summary_path.read_text())
    summary["sampled_alignment_kpis"] = aggregate(sampled)
    summary["auto_calibration_kpis"] = aggregate(refined)
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({
        "sampled_alignment_kpis": summary["sampled_alignment_kpis"],
        "auto_calibration_kpis": summary["auto_calibration_kpis"],
    }, indent=2))


if __name__ == "__main__":
    main()
