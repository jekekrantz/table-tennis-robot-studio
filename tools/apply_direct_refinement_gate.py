#!/usr/bin/env python3
"""Gate saved direct candidates and rebuild the final calibration audit."""

from __future__ import annotations

import argparse
import csv
import json
import shutil
from pathlib import Path

import numpy as np
import pycolmap

import table_camera_calibration_prototype as calibration


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("reconstruction", type=Path)
    return parser.parse_args()


def read_rows(path):
    return {row["image"]: row for row in csv.DictReader(path.open())}


def pose_for_json(pose):
    return {
        "table_to_camera_rotation": pose["table_to_camera_rotation"],
        "table_to_camera_translation_metres": pose["table_to_camera_translation_metres"],
        "camera_center_in_table_metres": pose["camera_center_in_table_metres"],
        "table_up_in_camera": pose["table_up_in_camera"],
        "estimated_net_centre_sag_m": float(pose.get("estimated_net_centre_sag_m", 0.0)),
    }


def main():
    args = parse_args()
    camera = next(iter(pycolmap.Reconstruction(args.reconstruction).cameras.values()))
    sampled_rows = read_rows(args.output / "sampled_per_image_metrics.csv")
    candidate_rows = read_rows(args.output / "per_image_metrics.csv")
    sampled_poses = json.loads((args.output / "camera_to_table_poses.json").read_text())
    candidate_poses = json.loads((args.output / "refined_camera_to_table_poses.json").read_text())

    shutil.copy2(args.output / "per_image_metrics.csv", args.output / "direct_candidate_per_image_metrics.csv")
    shutil.copy2(
        args.output / "refined_camera_to_table_poses.json",
        args.output / "direct_candidate_camera_to_table_poses.json",
    )
    candidate_overlays = args.output / "direct_candidate_overlays"
    shutil.copytree(args.output / "overlays", candidate_overlays, dirs_exist_ok=True)
    shutil.copy2(
        args.output / "overlay_contact_sheet.jpg",
        args.output / "direct_candidate_overlay_contact_sheet.jpg",
    )

    selected_rows = []
    selected_poses = {}
    selected_overlays = []
    accepted = 0
    for image_path in calibration.list_images(args.images):
        name = image_path.name
        sampled = sampled_rows[name]
        candidate = candidate_rows[name]
        use_candidate = calibration.direct_candidate_is_coherent(sampled, candidate)
        accepted += int(use_candidate)
        if use_candidate:
            row = dict(candidate)
            row["direct_candidate_accepted"] = True
            pose = candidate_poses[name]
        else:
            row = dict(sampled)
            row.update({
                "stage": "sampled retained",
                "direct_candidate_accepted": False,
                "candidate_direct_score": candidate["direct_score"],
                "candidate_position_change_cm": candidate["sample_to_refined_position_cm"],
                "candidate_rotation_change_deg": candidate["sample_to_refined_rotation_deg"],
                "sample_to_refined_position_cm": 0.0,
                "sample_to_refined_rotation_deg": 0.0,
                "refine_evaluations": candidate["refine_evaluations"],
            })
            pose = sampled_poses[name]
        selected_rows.append(row)
        selected_poses[name] = pose_for_json(pose)

        rotation = np.asarray(pose["table_to_camera_rotation"])
        translation = np.asarray(pose["table_to_camera_translation_metres"])
        reference_rotation = np.asarray(sampled_poses[name]["table_to_camera_rotation"])
        reference_translation = np.asarray(sampled_poses[name]["table_to_camera_translation_metres"])
        output_path = args.output / "overlays" / name
        render_row = {}
        for key, value in row.items():
            try:
                render_row[key] = float(value)
            except (TypeError, ValueError):
                render_row[key] = value
        calibration.render_overlay(
            image_path, output_path, camera,
            (rotation, translation), (reference_rotation, reference_translation), render_row,
        )
        selected_overlays.append(output_path)

    fieldnames = list(dict.fromkeys(key for row in selected_rows for key in row))
    with (args.output / "per_image_metrics.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(selected_rows)
    (args.output / "refined_camera_to_table_poses.json").write_text(
        json.dumps(selected_poses, indent=2) + "\n"
    )
    calibration.make_contact_sheet(selected_overlays, args.output / "overlay_contact_sheet.jpg")

    summary_path = args.output / "summary.json"
    summary = json.loads(summary_path.read_text())
    keys = tuple(summary["auto_calibration_kpis"])
    aggregates = {}
    for key in keys:
        values = np.asarray([float(row[key]) for row in selected_rows], float)
        aggregates[key] = {
            "median": float(np.nanmedian(values)),
            "p90": float(np.nanpercentile(values, 90)),
            "maximum": float(np.nanmax(values)),
        }
    summary["auto_calibration_kpis"] = aggregates
    summary["direct_refinement_gate"] = {
        "accepted_images": accepted,
        "rejected_images": len(selected_rows) - accepted,
    }
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({
        "direct_refinement_gate": summary["direct_refinement_gate"],
        "auto_calibration_kpis": aggregates,
    }, indent=2))


if __name__ == "__main__":
    main()
