#!/usr/bin/env python3
"""Compare ArUco corner refiners with grouped, raw-media monitor calibration."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import combine_monitor_calibrations as combine  # noqa: E402
import diagnose_monitor_calibration as audit  # noqa: E402
import monitor_camera_calibration as calibration  # noqa: E402
from monitor_corner_bias import apply_marker_corner_bias, fit_marker_corner_bias  # noqa: E402
from monitor_marker_template_refinement import refine_marker_set  # noqa: E402


MODELS = {
    **audit.MODELS,
    "rational_thin_prism_tilted": (
        cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_RATIONAL_MODEL |
        cv2.CALIB_THIN_PRISM_MODEL | cv2.CALIB_TILTED_MODEL | cv2.CALIB_FIX_K3
    ),
    "rational_thin_prism_tilted_free_k3": (
        cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_RATIONAL_MODEL |
        cv2.CALIB_THIN_PRISM_MODEL | cv2.CALIB_TILTED_MODEL
    ),
    "rational_tilted": (
        cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_RATIONAL_MODEL |
        cv2.CALIB_TILTED_MODEL | cv2.CALIB_FIX_K3
    ),
    "rational_thin_prism": (
        cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_RATIONAL_MODEL |
        cv2.CALIB_THIN_PRISM_MODEL | cv2.CALIB_FIX_K3
    ),
    "thin_prism_tilted": (
        cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_THIN_PRISM_MODEL |
        cv2.CALIB_TILTED_MODEL | cv2.CALIB_FIX_K3
    ),
}
REFINERS = {
    "subpix": cv2.aruco.CORNER_REFINE_SUBPIX,
    "apriltag": cv2.aruco.CORNER_REFINE_APRILTAG,
    # Template alignment starts from AprilTag's robust multi-frame detection,
    # then fits each known 5x5 marker patch on the selected burst image.
    "template": cv2.aruco.CORNER_REFINE_APRILTAG,
    # Same initialization, with a projective ECC adjustment within each patch.
    "template_homography": cv2.aruco.CORNER_REFINE_APRILTAG,
    # Blur the ideal target by the estimated camera-space PSF before ECC.
    "template_psf": cv2.aruco.CORNER_REFINE_APRILTAG,
}


def _pattern_stub(refinement_method: int, win_size: int = 5):
    parameters = cv2.aruco.DetectorParameters()
    parameters.cornerRefinementMethod = int(refinement_method)
    parameters.cornerRefinementWinSize = int(win_size)

    class PatternStub:
        def __init__(self):
            self.dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
            self.detector = cv2.aruco.ArucoDetector(self.dictionary, parameters)
            # The stored point arrays omit marker IDs. Let the production burst
            # selector retain every valid dictionary ID, then match the resulting
            # quadrilaterals to the stored object groups by their centers.
            self.corners = {index: np.zeros((4, 3), dtype=np.float32) for index in range(250)}
            self.display_pixels = {index: np.zeros((4, 2), dtype=np.float32) for index in range(250)}

        def detect(self, gray):
            corners, ids, _ = self.detector.detectMarkers(gray)
            if ids is None:
                return {}
            return {int(marker_id): points.reshape(4, 2)
                    for marker_id, points in zip(ids.ravel(), corners)
                    if int(marker_id) in self.corners}

    return PatternStub()


def _target_marker_side_pixels(target_path: str | Path | None,
                               marker_ids: list[int] | np.ndarray) -> list[int]:
    """Measure source marker pixel sizes so template fitting matches each layout."""
    defaults = [98] * len(marker_ids)
    if not target_path or not Path(target_path).is_file():
        return defaults
    target = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
    if target is None:
        return defaults
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    detector = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters())
    corners, ids, _ = detector.detectMarkers(target)
    if ids is None:
        return defaults
    side_by_id = {}
    for marker_id, quad in zip(ids.ravel(), corners):
        points = quad.reshape(4, 2).astype(np.float64)
        edge_lengths = np.linalg.norm(np.roll(points, -1, axis=0) - points, axis=1)
        # Detection corners lie near the first/last sample centers, one pixel
        # inside the geometric boundary of the displayed square.
        side_by_id[int(marker_id)] = max(21, int(round(float(np.mean(edge_lengths)) + 1.0)))
    return [side_by_id.get(int(marker_id), 98) for marker_id in marker_ids]


def _raw_frames(view: dict, mode: str) -> list[np.ndarray]:
    folder = Path(view["sourceFolder"])
    if mode == "full-res":
        frames = [cv2.imread(str(path), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
                  for path in sorted(folder.glob("*-full-res-*.jpg"))]
        return [frame for frame in frames if frame is not None]
    video_path = view.get("videoPath")
    if not video_path or not Path(video_path).is_file():
        raise FileNotFoundError(f"No raw 720p240 clip is available for {folder}.")
    return list(calibration.video_frames(Path(video_path)))


def _remap_to_saved_groups(saved_object: np.ndarray, saved_image: np.ndarray,
                           detected_image: np.ndarray, max_center_shift_px: float):
    saved = np.asarray(saved_image, dtype=np.float64).reshape(-1, 4, 2)
    objects = np.asarray(saved_object, dtype=np.float64).reshape(-1, 4, 3)
    found = np.asarray(detected_image, dtype=np.float64).reshape(-1, 4, 2)
    if not len(found):
        return np.empty((0, 3), np.float32), np.empty((0, 2), np.float32), []
    cost = np.linalg.norm(saved.mean(axis=1)[:, None] - found.mean(axis=1)[None, :], axis=2)
    saved_ids, found_ids = linear_sum_assignment(cost)
    object_rows, image_rows, shifts = [], [], []
    for saved_id, found_id in zip(saved_ids, found_ids):
        if cost[saved_id, found_id] > max_center_shift_px:
            continue
        candidate = min(
            (np.roll(found[found_id], offset, axis=0) for offset in range(4)),
            key=lambda points: float(np.mean(np.linalg.norm(saved[saved_id] - points, axis=1))))
        object_rows.extend(objects[saved_id])
        image_rows.extend(candidate)
        shifts.append(float(np.mean(np.linalg.norm(saved[saved_id] - candidate, axis=1))))
    return (np.asarray(object_rows, np.float32), np.asarray(image_rows, np.float32), shifts)


def reprocess_view(view: dict, mode: str, method: str,
                   camera_blur_sigma_px: float = 0.0) -> tuple[dict, dict]:
    frames = _raw_frames(view, mode)
    if not frames:
        raise ValueError(f"No raw frames were available for {view['sourceFolder']}.")
    is_template = method in ("template", "template_homography", "template_psf")
    burst = calibration.analyze_burst(
        frames, _pattern_stub(REFINERS[method]), include_reference=is_template)
    template_metadata = None
    if is_template:
        template_sides = _target_marker_side_pixels(
            view.get("targetPath"), burst["markerIds"])
        blur_sigmas = 0.0
        if method == "template_psf":
            observed_quads = np.asarray(burst["image"], dtype=np.float64).reshape(-1, 4, 2)
            observed_sides = np.mean(np.linalg.norm(
                np.roll(observed_quads, -1, axis=1) - observed_quads, axis=2), axis=1)
            blur_sigmas = camera_blur_sigma_px * np.asarray(template_sides) / np.maximum(
                observed_sides, 1.0)
        refined, template_metadata = refine_marker_set(
            burst["referenceImage"], burst["markerIds"],
            np.asarray(burst["image"], dtype=np.float32).reshape(-1, 4, 2),
            marker_side_px=template_sides,
            blur_sigma_px=blur_sigmas,
            motion_model=(cv2.MOTION_HOMOGRAPHY if method == "template_homography"
                          else cv2.MOTION_AFFINE))
        template_metadata["medianTemplateMarkerSidePx"] = (
            float(np.median(template_sides)) if template_sides else None)
        if method == "template_psf":
            template_metadata["cameraBlurSigmaPx"] = float(camera_blur_sigma_px)
            template_metadata["medianTemplateBlurSigmaPx"] = float(np.median(blur_sigmas))
        burst["image"] = refined.reshape(-1, 2)
    width, height = view["size"]
    shift_limit = max(20.0, 40.0 * width / 3840.0)
    objects, image, shifts = _remap_to_saved_groups(
        view["object"], view["image"], burst["image"], shift_limit)
    result = {key: view[key] for key in ("pose", "size", "profile", "sourceFolder") if key in view}
    result.update(object=objects, image=image)
    metadata = {
        "pose": int(view["pose"]),
        "sourceFolder": view["sourceFolder"],
        "rawFrames": len(frames),
        "cleanFrames": int(burst["cleanFrames"]),
        "alignedFrames": int(burst["alignedFrames"]),
        "matchedMarkers": int(len(image) // 4),
        "medianCornerShiftPx": float(np.median(shifts)) if shifts else None,
        "p90CornerShiftPx": float(np.quantile(shifts, 0.90)) if shifts else None,
    }
    if template_metadata is not None:
        metadata["templateRefinement"] = {
            key: value for key, value in template_metadata.items() if key != "markers"
        }
    return result, metadata


def _fit_initial(camera: dict, mode: str, views: list[dict]):
    if mode != "full-res":
        return None
    try:
        from camera_geometry import metadata_model
        return np.asarray(metadata_model(camera, views[0]["profile"])["K"], dtype=np.float64)
    except (ImportError, ValueError, KeyError, TypeError):
        return None


def _reparameterize_display_radius(view: dict, source_radius_mm: float,
                                   target_radius_mm: float,
                                   source_width_mm: float | None = None,
                                   target_width_mm: float | None = None,
                                   width_basis: str = "arc",
                                   quartic_sag_mm: float = 0.0,
                                   cubic_sag_mm: float = 0.0) -> dict:
    objects = np.asarray(view["object"], dtype=np.float64).reshape(-1, 3)
    if width_basis not in ("arc", "chord"):
        raise ValueError("width_basis must be 'arc' or 'chord'.")
    if not np.isfinite(quartic_sag_mm) or not np.isfinite(cubic_sag_mm):
        raise ValueError("Surface sag terms must be finite.")
    if source_radius_mm == 0:
        source_position = objects[:, 0]
    else:
        theta = np.arctan2(objects[:, 0], source_radius_mm + objects[:, 2])
        source_position = source_radius_mm * theta
    if source_width_mm is not None or target_width_mm is not None:
        if (source_width_mm is None or target_width_mm is None
                or not np.isfinite(source_width_mm) or not np.isfinite(target_width_mm)
                or source_width_mm <= 0 or target_width_mm <= 0):
            raise ValueError("Source and target display widths must both be finite and positive.")
        coordinate = source_position / float(source_width_mm) * float(target_width_mm)
    else:
        coordinate = source_position
    if target_radius_mm == 0:
        if width_basis == "chord":
            raise ValueError("A flat display has no curved chord parameterization.")
        adjusted = np.column_stack((coordinate, objects[:, 1], np.zeros(len(objects))))
    elif width_basis == "arc":
        angle = coordinate / target_radius_mm
        if np.any(np.abs(angle) >= np.pi):
            raise ValueError("The arc width must be less than pi times the target radius.")
        adjusted = np.column_stack((target_radius_mm * np.sin(angle), objects[:, 1],
                                    target_radius_mm * (np.cos(angle) - 1)))
    else:
        if np.any(np.abs(coordinate) >= target_radius_mm):
            raise ValueError("The chord half-width must be smaller than the target radius.")
        angle = np.arcsin(coordinate / target_radius_mm)
        adjusted = np.column_stack((coordinate, objects[:, 1],
                                    target_radius_mm * (np.cos(angle) - 1)))
    if quartic_sag_mm or cubic_sag_mm:
        if target_width_mm is None or not np.isfinite(target_width_mm) or target_width_mm <= 0:
            raise ValueError("A positive target width is required for polynomial sag adjustment.")
        normalized_x = np.clip(coordinate / (float(target_width_mm) / 2.0), -1.0, 1.0)
        adjusted[:, 2] += float(quartic_sag_mm) * normalized_x**4
        adjusted[:, 2] += float(cubic_sag_mm) * normalized_x**3
    result = dict(view)
    result["object"] = adjusted.astype(np.float32)
    return result


def _grouped_score(views: list[dict], flags: int, initial: np.ndarray | None,
                   bias_correction: bool, bias_strength: float = 1.0,
                   bias_orientation: bool = False) -> dict:
    poses = sorted({int(view["pose"]) for view in views})
    if len(poses) < 3:
        return {"status": "provisional", "reason": "At least three physical positions are required."}
    pose_rows = []
    all_errors = []
    learned_models = []
    heldout_view_rows = []
    for pose in poses:
        training = [view for view in views if int(view["pose"]) != pose]
        heldout = [view for view in views if int(view["pose"]) == pose]
        if bias_correction:
            _, matrix, distortion, _, _ = audit.fit(training, flags, initial)
            bias_model = fit_marker_corner_bias(
                training, matrix, distortion, orientation_sensitive=bias_orientation)
            learned_models.append(bias_model)
            training = [apply_marker_corner_bias(view, bias_model, strength=bias_strength)
                        for view in training]
            heldout = [apply_marker_corner_bias(view, bias_model, strength=bias_strength)
                       for view in heldout]
        train_rms, matrix, distortion, _, _ = audit.fit(training, flags, initial)
        errors = []
        for view_index, view in enumerate(heldout):
            _, _, delta = audit.eval_pose(view, matrix, distortion)
            view_errors = np.linalg.norm(delta, axis=1)
            errors.extend(view_errors)
            heldout_view_rows.append({
                "pose": pose,
                "view": str(view.get("sourceFolder", view_index)),
                "rmsPx": float(np.sqrt(np.mean(view_errors * view_errors))),
                "corners": int(len(view_errors)),
                "meanDxPx": float(np.mean(delta[:, 0])),
                "meanDyPx": float(np.mean(delta[:, 1])),
            })
        error_array = np.asarray(errors, dtype=np.float64)
        pose_rms = float(np.sqrt(np.mean(error_array * error_array)))
        all_errors.extend(errors)
        pose_rows.append({"pose": pose, "rmsPx": pose_rms, "corners": int(len(errors)),
                          "trainingFitRmsPx": float(train_rms)})
    pooled = float(np.sqrt(np.mean(np.square(all_errors))))
    return {
        "status": "exploratory grouped cross-validation",
        "grouping": "all captures at a physical position stay in one fold",
        "heldOutPoseRmsPx": pose_rows,
        "heldOutViewRmsPx": heldout_view_rows,
        "pooledRmsPx": pooled,
        "worstPoseRmsPx": max(row["rmsPx"] for row in pose_rows),
        "biasModelsByHeldOutPose": learned_models if bias_correction else None,
    }


def analyze(session: Path, mode: str, refiners: list[str], model: str,
            include_bias_correction: bool, radius_mm: float | None = None,
            bias_strength: float = 1.0,
            sweep_radii_mm: list[float] | None = None,
            sweep_bias_strengths: list[float] | None = None,
            sweep_models: list[str] | None = None,
            display_width_mm: float | None = None,
            display_width_basis: str = "arc",
            quartic_sag_mm: float = 0.0,
            sweep_quartic_sag_mm: list[float] | None = None,
            bias_orientation: bool = False,
            sweep_bias_orientation: bool = False,
            cubic_sag_mm: float = 0.0,
            sweep_cubic_sag_mm: list[float] | None = None,
            template_psf_sigma_px: float = 0.0) -> dict:
    session = session.expanduser().resolve()
    report_path = session / "calibration.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"No calibration.json was found in {session}.")
    report = combine.read_json(report_path)
    data = combine.load_dataset(session, report, 0)[mode]
    source_radius = (report.get("display") or {}).get("radiusMm")
    source_width = (report.get("display") or {}).get("mm", [None])[0]
    target_width = display_width_mm if display_width_mm is not None else source_width
    if display_width_mm is not None and (not np.isfinite(display_width_mm) or display_width_mm <= 0):
        raise ValueError("display_width_mm must be finite and positive.")
    if display_width_basis not in ("arc", "chord"):
        raise ValueError("display_width_basis must be 'arc' or 'chord'.")
    if not np.isfinite(quartic_sag_mm) or not np.isfinite(cubic_sag_mm):
        raise ValueError("Surface sag terms must be finite.")
    if not np.isfinite(template_psf_sigma_px) or template_psf_sigma_px < 0:
        raise ValueError("template_psf_sigma_px must be finite and nonnegative.")
    if "template_psf" in refiners and template_psf_sigma_px <= 0:
        raise ValueError("template_psf requires a positive --template-psf-sigma-px.")
    if radius_mm is not None:
        if source_radius is None or not np.isfinite(radius_mm) or radius_mm < 0:
            raise ValueError("A finite nonnegative --radius-mm and recorded source radius are required.")
    target_radius = float(radius_mm if radius_mm is not None else source_radius) \
        if (radius_mm is not None or source_radius is not None) else None
    folders = sorted(path for path in session.glob("position-*-capture-*") if path.is_dir())
    if not data:
        raise ValueError(f"The session has no point arrays for mode {mode}.")
    if not np.isfinite(bias_strength) or bias_strength < 0:
        raise ValueError("bias_strength must be finite and nonnegative.")
    if sweep_radii_mm and (source_radius is None or any(
            not np.isfinite(value) or value < 0 for value in sweep_radii_mm)):
        raise ValueError("Every --sweep-radius-mm must be finite and nonnegative, with a recorded source radius.")
    if sweep_bias_strengths and any(not np.isfinite(value) or value < 0
                                    for value in sweep_bias_strengths):
        raise ValueError("Every --sweep-bias-strength must be finite and nonnegative.")
    if sweep_quartic_sag_mm and any(not np.isfinite(value) for value in sweep_quartic_sag_mm):
        raise ValueError("Every --sweep-quartic-sag-mm must be finite.")
    if sweep_cubic_sag_mm and any(not np.isfinite(value) for value in sweep_cubic_sag_mm):
        raise ValueError("Every --sweep-cubic-sag-mm must be finite.")
    if len(folders) != len(data):
        raise ValueError("Could not map saved point arrays to their capture folders.")
    for view, folder in zip(data, folders):
        view["sourceFolder"] = str(folder)
        capture_id = int(folder.name.rsplit("-", 1)[1])
        target_path = folder.parent / f"target-{capture_id:02d}.png"
        if target_path.is_file():
            view["targetPath"] = str(target_path)
    initial = _fit_initial(report["cameraMetadata"], mode, data)
    variants = {}
    for method in refiners:
        processed, metadata = [], []
        for view_index, view in enumerate(data, start=1):
            print(f"Reprocessing {method} {view_index}/{len(data)} in {mode}.",
                  file=sys.stderr, flush=True)
            result, detail = reprocess_view(
                view, mode, method, template_psf_sigma_px)
            if len(result["image"]) < 32:
                raise ValueError(f"{method} retained too few marker corners in {detail['sourceFolder']}.")
            processed.append(result)
            metadata.append(detail)
        model_views = ([_reparameterize_display_radius(
            view, float(source_radius), target_radius, source_width,
            target_width, display_width_basis, quartic_sag_mm, cubic_sag_mm)
                        for view in processed] if source_radius is not None else processed)
        flags = MODELS[model]
        method_result = {
            "rawGroupedValidation": _grouped_score(model_views, flags, initial, False),
            "views": metadata,
        }
        if include_bias_correction:
            method_result["trainOnlyBiasCorrectedGroupedValidation"] = _grouped_score(
                model_views, flags, initial, True, bias_strength, bias_orientation)
        if (sweep_radii_mm or sweep_bias_strengths or sweep_quartic_sag_mm or sweep_cubic_sag_mm
                or sweep_bias_orientation):
            radii = list(dict.fromkeys([target_radius, *(sweep_radii_mm or [])]))
            strengths = list(dict.fromkeys([bias_strength, *(sweep_bias_strengths or [])]))
            quartics = list(dict.fromkeys([quartic_sag_mm, *(sweep_quartic_sag_mm or [])]))
            cubics = list(dict.fromkeys([cubic_sag_mm, *(sweep_cubic_sag_mm or [])]))
            orientations = [bias_orientation]
            if sweep_bias_orientation:
                orientations.append(not bias_orientation)
            orientations = list(dict.fromkeys(orientations))
            sweep_rows = []
            for candidate_radius in radii:
                for candidate_quartic in quartics:
                    for candidate_cubic in cubics:
                        candidate_views = ([_reparameterize_display_radius(
                            view, float(source_radius), float(candidate_radius), source_width,
                            target_width, display_width_basis, candidate_quartic,
                            candidate_cubic) for view in processed]
                            if source_radius is not None else processed)
                        for strength in strengths:
                            for orientation_sensitive in orientations:
                                report_row = _grouped_score(
                                    candidate_views, flags, initial, True, strength,
                                    orientation_sensitive)
                                sweep_rows.append({
                                    "radiusMm": float(candidate_radius),
                                    "quarticSagMm": float(candidate_quartic),
                                    "cubicSagMm": float(candidate_cubic),
                                    "biasStrength": float(strength),
                                    "biasOrientationSensitive": bool(orientation_sensitive),
                                    "pooledRmsPx": report_row.get("pooledRmsPx"),
                                    "worstPoseRmsPx": report_row.get("worstPoseRmsPx"),
                                    "heldOutPoseRmsPx": report_row.get("heldOutPoseRmsPx"),
                                })
            method_result["biasAndRadiusSensitivity"] = sweep_rows
        if sweep_models:
            candidate_models = list(dict.fromkeys([model, *sweep_models]))
            model_rows = []
            for candidate_model in candidate_models:
                candidate_flags = MODELS[candidate_model]
                raw_row = _grouped_score(model_views, candidate_flags, initial, False)
                corrected_row = _grouped_score(
                    model_views, candidate_flags, initial, True, bias_strength,
                    bias_orientation)
                model_rows.append({
                    "model": candidate_model,
                    "rawPooledRmsPx": raw_row.get("pooledRmsPx"),
                    "rawWorstPoseRmsPx": raw_row.get("worstPoseRmsPx"),
                    "correctedPooledRmsPx": corrected_row.get("pooledRmsPx"),
                    "correctedWorstPoseRmsPx": corrected_row.get("worstPoseRmsPx"),
                    "correctedHeldOutPoseRmsPx": corrected_row.get("heldOutPoseRmsPx"),
                })
            method_result["modelSensitivity"] = model_rows
        variants[method] = method_result
    return {
        "schema": "monitor-corner-refinement-study/v1",
        "session": str(session),
        "mode": mode,
        "displayRadiusMm": float(radius_mm if radius_mm is not None else source_radius)
        if (radius_mm is not None or source_radius is not None) else None,
        "displayWidthMm": float(target_width) if target_width is not None else None,
        "displayWidthBasis": display_width_basis,
        "surfaceQuarticSagMm": float(quartic_sag_mm),
        "surfaceCubicSagMm": float(cubic_sag_mm),
        "biasOrientationSensitive": bool(bias_orientation),
        "distortionModel": model,
        "templatePsfSigmaPx": float(template_psf_sigma_px),
        "biasCorrectionStrength": float(bias_strength) if include_bias_correction else None,
        "validation": "exploratory; the source positions are not an untouched final test set",
        "refiners": variants,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, help="Raw calibration session directory.")
    parser.add_argument("--mode", choices=("full-res", "720p240"), default="720p240")
    parser.add_argument("--refiner", action="append", choices=sorted(REFINERS),
                        help="Repeat to compare refiners; defaults to subpix and apriltag.")
    parser.add_argument("--model", choices=sorted(MODELS), default="baseline_fix_k3")
    parser.add_argument("--radius-mm", type=float,
                        help="Sensitivity-test a different cylinder radius; zero tests a flat screen.")
    parser.add_argument("--bias-correction", action="store_true",
                        help="Also test the marker-local model learned from training positions only.")
    parser.add_argument("--bias-strength", type=float, default=1.0,
                        help="Scale the learned bias correction during sensitivity studies (default: 1.0).")
    parser.add_argument("--sweep-radius-mm", type=float, action="append",
                        help="Also rescore with this radius; repeat to explore several values.")
    parser.add_argument("--sweep-bias-strength", type=float, action="append",
                        help="Also rescore with this train-only bias strength; repeat to explore values.")
    parser.add_argument("--sweep-model", choices=sorted(MODELS), action="append",
                        help="Also rescore with this distortion model; repeat to compare models.")
    parser.add_argument("--display-width-mm", type=float,
                        help="Override physical active width when reparameterizing the curved screen.")
    parser.add_argument("--display-width-basis", choices=("arc", "chord"), default="arc",
                        help="Interpret display width as surface arc length (default) or chord length.")
    parser.add_argument("--surface-quartic-sag-mm", type=float, default=0.0,
                        help="Add this screen-depth offset at the horizontal edges, tapered by normalized x^4.")
    parser.add_argument("--sweep-quartic-sag-mm", type=float, action="append",
                        help="Also rescore with this quartic edge sag; repeat to explore values.")
    parser.add_argument("--surface-cubic-sag-mm", type=float, default=0.0,
                        help="Add an asymmetric z offset at the horizontal edges tapered by normalized x^3.")
    parser.add_argument("--sweep-cubic-sag-mm", type=float, action="append",
                        help="Also rescore with this cubic edge-depth offset; repeat to explore values.")
    parser.add_argument("--bias-orientation", action="store_true",
                        help="Condition train-only corner-bias correction on projected edge direction.")
    parser.add_argument("--sweep-bias-orientation", action="store_true",
                        help="Also score the other orientation-sensitive bias-model setting.")
    parser.add_argument("--template-psf-sigma-px", type=float, default=0.0,
                        help="Measured 720p camera-space PSF sigma for template_psf;"
                             " scaled to each marker's rectified template.")
    parser.add_argument("--output", type=Path, default=Path("/tmp/monitor-corner-refinement-study.json"))
    args = parser.parse_args()
    refiners = args.refiner or ["subpix", "apriltag"]
    try:
        result = analyze(args.session, args.mode, refiners, args.model, args.bias_correction,
                         args.radius_mm, args.bias_strength,
                         args.sweep_radius_mm, args.sweep_bias_strength, args.sweep_model,
                         args.display_width_mm, args.display_width_basis,
                         args.surface_quartic_sag_mm, args.sweep_quartic_sag_mm,
                         args.bias_orientation, args.sweep_bias_orientation,
                         args.surface_cubic_sag_mm, args.sweep_cubic_sag_mm,
                         args.template_psf_sigma_px)
    except (OSError, ValueError, KeyError, TypeError, cv2.error) as error:
        parser.error(str(error))
    args.output.expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    args.output.expanduser().resolve().write_text(json.dumps(result, indent=2) + "\n")
    print(f"Corner-refinement study: {args.output.expanduser().resolve()}")
    for method, row in result["refiners"].items():
        raw = row["rawGroupedValidation"]
        print(f"{method}: raw pooled {raw.get('pooledRmsPx', float('nan')):.3f}px; "
              f"worst pose {raw.get('worstPoseRmsPx', float('nan')):.3f}px")
        corrected = row.get("trainOnlyBiasCorrectedGroupedValidation")
        if corrected:
            print(f"  train-only bias correction: pooled {corrected.get('pooledRmsPx', float('nan')):.3f}px; "
                  f"worst pose {corrected.get('worstPoseRmsPx', float('nan')):.3f}px")


if __name__ == "__main__":
    main()
