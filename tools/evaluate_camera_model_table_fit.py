#!/usr/bin/env python3
"""Evaluate candidate COLMAP camera models against held-out table geometry."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pycolmap

import table_camera_calibration_prototype as calibration


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--candidate", action="append", required=True,
        help="name,reconstruction_dir,alignment_summary_json",
    )
    parser.add_argument("--map-width", type=int, default=816)
    parser.add_argument("--alignment-views", type=int, default=20)
    return parser.parse_args()


def aggregate(rows, indexes):
    keys = (
        "border_edge_distance_px", "border_edge_distance_p90_px",
        "centre_edge_distance_px", "middle_edge_distance_px", "direct_score",
    )
    result = {}
    for key in keys:
        values = np.asarray([rows[index][key] for index in indexes], float)
        result[key] = {
            "median": float(np.nanmedian(values)),
            "p90": float(np.nanpercentile(values, 90)),
            "maximum": float(np.nanmax(values)),
        }
    return result


def main():
    args = parse_args()
    image_paths = calibration.list_images(args.images)
    training = set(np.linspace(0, len(image_paths) - 1, min(args.alignment_views, len(image_paths))).round().astype(int))
    reports = []
    for candidate in args.candidate:
        name, reconstruction_path, summary_path = candidate.split(",", 2)
        reconstruction = pycolmap.Reconstruction(reconstruction_path)
        camera, records, *_ = calibration.reconstruction_data(reconstruction)
        alignment = json.loads(Path(summary_path).read_text())["table_alignment"]
        frame = calibration.TableFrame(
            np.asarray(alignment["center"]), np.asarray(alignment["axis_x"]),
            np.asarray(alignment["axis_y"]), np.asarray(alignment["axis_z"]),
            float(alignment["world_units_per_metre"]),
        )
        rows = []
        for path in image_paths:
            fmap = calibration.load_feature_map(path, args.map_width)
            center, rotation = calibration.reference_camera_pose(frame, records[path.name])
            translation = -rotation @ center
            projected = calibration.project_camera_groups(rotation, translation, camera, fmap)
            score, _ = calibration.score_projected_groups(projected, fmap)
            rows.append({
                **calibration.observed_edge_distances(projected, fmap),
                "direct_score": float(score),
            })
        held_out = [index for index in range(len(rows)) if index not in training]
        report = {
            "model": name,
            "camera_model": camera.model_name,
            "camera_parameters": np.asarray(camera.params).tolist(),
            "alignment_views": aggregate(rows, sorted(training)),
            "held_out_views": aggregate(rows, held_out),
            "all_views": aggregate(rows, range(len(rows))),
        }
        reports.append(report)
        print(json.dumps(report, indent=2), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"models": reports}, indent=2) + "\n")


if __name__ == "__main__":
    main()
