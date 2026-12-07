#!/usr/bin/env python3
"""Estimate a curved display's effective optical-layer thickness by pose folds."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analyze_monitor_corner_refinement as refine  # noqa: E402
import combine_monitor_calibrations as combine  # noqa: E402
from monitor_corner_bias import apply_marker_corner_bias, fit_marker_corner_bias  # noqa: E402
from monitor_optical_layers import eval_layered_view, fit_layered  # noqa: E402


def _rms(values: list[float]) -> float:
    return float(np.sqrt(np.mean(np.square(values))))


def estimate(session: Path, mode: str, refiner: str, model: str,
             radius_mm: float | None, refractive_index: float,
             thickness_candidates_mm: list[float], bias_strength: float,
             bias_correction: bool) -> dict:
    session = session.expanduser().resolve()
    report_path = session / "calibration.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"No calibration.json was found in {session}.")
    report = combine.read_json(report_path)
    source_radius = (report.get("display") or {}).get("radiusMm")
    source_width = (report.get("display") or {}).get("mm", [None])[0]
    radius = float(radius_mm if radius_mm is not None else source_radius)
    if not np.isfinite(radius) or radius <= 0:
        raise ValueError("A positive curved display radius is required.")
    if source_radius is None or source_width is None:
        raise ValueError("The source calibration must record display radius and width.")
    if not np.isfinite(refractive_index) or refractive_index <= 0:
        raise ValueError("refractive_index must be finite and positive.")
    if not thickness_candidates_mm or any(
            not np.isfinite(t) or t < 0 or t >= radius
            for t in thickness_candidates_mm):
        raise ValueError("Thickness candidates must be finite and in [0, display radius).")
    if len(set(thickness_candidates_mm)) != len(thickness_candidates_mm):
        raise ValueError("Thickness candidates must be unique.")
    if not np.isfinite(bias_strength) or bias_strength < 0:
        raise ValueError("bias_strength must be finite and nonnegative.")

    data = combine.load_dataset(session, report, 0)[mode]
    folders = sorted(path for path in session.glob("position-*-capture-*") if path.is_dir())
    if not data:
        raise ValueError(f"The session has no point arrays for mode {mode}.")
    if len(data) != len(folders):
        raise ValueError("Could not map saved point arrays to their capture folders.")

    views = []
    for index, (view, folder) in enumerate(zip(data, folders), start=1):
        view["sourceFolder"] = str(folder)
        capture_id = int(folder.name.rsplit("-", 1)[1])
        target = session / f"target-{capture_id:02d}.png"
        if target.is_file():
            view["targetPath"] = str(target)
        processed, metadata = refine.reprocess_view(view, mode, refiner)
        if source_radius != radius:
            processed = refine._reparameterize_display_radius(
                processed, float(source_radius), radius, float(source_width),
                float(source_width), "arc")
        else:
            processed = dict(processed)
        views.append(processed)
        print(f"Reprocessed {refiner} {index}/{len(data)}: "
              f"{metadata['matchedMarkers']} markers.", file=sys.stderr, flush=True)

    flags = refine.MODELS[model]
    initial = refine._fit_initial(report["cameraMetadata"], mode, views)
    poses = sorted({int(view["pose"]) for view in views})
    if len(poses) < 3:
        raise ValueError("At least three physical positions are required.")

    rows = []
    for pose in poses:
        training = [view for view in views if int(view["pose"]) != pose]
        heldout = [view for view in views if int(view["pose"]) == pose]
        fits = {}
        for thickness in thickness_candidates_mm:
            rms, matrix, distortion, _, _ = fit_layered(
                training, flags, radius, thickness, refractive_index, initial,
                iterations=3)
            fits[thickness] = (float(rms), matrix, distortion)
        selected = min(thickness_candidates_mm, key=lambda t: fits[t][0])

        def score_candidate(thickness: float) -> tuple[float, float]:
            _, start_matrix, start_distortion = fits[thickness]
            if bias_correction:
                bias = fit_marker_corner_bias(training, start_matrix, start_distortion)
                corrected_training = [apply_marker_corner_bias(
                    view, bias, strength=bias_strength) for view in training]
                corrected_heldout = [apply_marker_corner_bias(
                    view, bias, strength=bias_strength) for view in heldout]
            else:
                corrected_training, corrected_heldout = training, heldout
            train_rms, matrix, distortion, _, _ = fit_layered(
                corrected_training, flags, radius, thickness, refractive_index,
                initial, iterations=3)
            errors = []
            for view in corrected_heldout:
                delta = eval_layered_view(
                    view, matrix, distortion, radius, thickness, refractive_index)
                errors.extend(np.linalg.norm(delta, axis=1).tolist())
            return float(train_rms), _rms(errors)

        selected_corrected = score_candidate(selected)
        zero_corrected = (selected_corrected if selected == 0.0 else score_candidate(0.0))
        rows.append({
            "heldOutPose": int(pose),
            "selectedThicknessMm": float(selected),
            "trainingRmsByThicknessPx": {
                str(t): fits[t][0] for t in thickness_candidates_mm},
            "selectedCorrectedTrainingRmsPx": selected_corrected[0],
            "selectedHeldOutRmsPx": selected_corrected[1],
            "zeroThicknessHeldOutRmsPx": zero_corrected[1],
        })
        print(f"Pose {pose}: selected {selected:g} mm; "
              f"held-out {selected_corrected[1]:.3f} px "
              f"(zero {zero_corrected[1]:.3f} px).", flush=True)

    selected_errors = np.asarray([row["selectedHeldOutRmsPx"] for row in rows])
    zero_errors = np.asarray([row["zeroThicknessHeldOutRmsPx"] for row in rows])
    return {
        "schema": "monitor-optical-layer-estimate/v1",
        "session": str(session),
        "mode": mode,
        "cornerRefiner": refiner,
        "distortionModel": model,
        "displayRadiusMm": radius,
        "assumedRefractiveIndex": float(refractive_index),
        "thicknessCandidatesMm": list(map(float, thickness_candidates_mm)),
        "selection": "minimum raw training calibration RMS, independently per held-out physical position",
        "biasCorrection": ({"method": "train-only local marker corner bias",
                             "strength": float(bias_strength)} if bias_correction else None),
        "validation": "exploratory grouped cross-validation; source positions were used during development",
        "heldOutPositions": rows,
        "selectedThicknessCounts": {
            str(t): int(sum(row["selectedThicknessMm"] == t for row in rows))
            for t in thickness_candidates_mm},
        "selectedPooledRmsPx": float(np.sqrt(np.mean(selected_errors ** 2))),
        "selectedWorstPoseRmsPx": float(selected_errors.max()),
        "zeroThicknessPooledRmsPx": float(np.sqrt(np.mean(zero_errors ** 2))),
        "zeroThicknessWorstPoseRmsPx": float(zero_errors.max()),
        "physicalInterpretation": "single homogeneous concentric layer equivalent; not a measured glass-stack thickness",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, help="Raw monitor-calibration session directory.")
    parser.add_argument("--mode", choices=("full-res", "720p240"), default="720p240")
    parser.add_argument("--refiner", choices=sorted(refine.REFINERS), default="template")
    parser.add_argument("--model", choices=sorted(refine.MODELS), default="rational_tilted")
    parser.add_argument("--radius-mm", type=float,
                        help="Display radius to hold fixed; defaults to recorded radius.")
    parser.add_argument("--index", type=float, default=1.5,
                        help="Assumed refractive index for the effective layer.")
    parser.add_argument("--thickness-mm", type=float, action="append",
                        help="Candidate effective thickness; repeat to define a grid. "
                             "Defaults to 0, 0.5, 1, 1.5, 2, 3, 4 mm.")
    parser.add_argument("--bias-strength", type=float, default=0.8)
    parser.add_argument("--no-bias-correction", action="store_true")
    parser.add_argument("--output", type=Path,
                        default=Path("/tmp/monitor-optical-layer-estimate.json"))
    args = parser.parse_args()
    try:
        result = estimate(
            args.session, args.mode, args.refiner, args.model, args.radius_mm,
            args.index, args.thickness_mm or [0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0],
            args.bias_strength, not args.no_bias_correction)
    except (OSError, ValueError, KeyError, TypeError, cv2.error) as error:
        parser.error(str(error))
    output = args.output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Optical-layer estimate: {output}")
    print(f"selected thickness counts: {result['selectedThicknessCounts']}")
    print(f"fitted pooled/worst: {result['selectedPooledRmsPx']:.3f}/"
          f"{result['selectedWorstPoseRmsPx']:.3f} px")
    print(f"zero pooled/worst: {result['zeroThicknessPooledRmsPx']:.3f}/"
          f"{result['zeroThicknessWorstPoseRmsPx']:.3f} px")


if __name__ == "__main__":
    main()
