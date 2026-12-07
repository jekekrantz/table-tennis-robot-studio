"""Train-only, marker-local corner bias estimation for geometry studies.

This module estimates whether detected square-marker corners are displaced
along their local horizontal and vertical edges. It uses other markers in each
view to estimate that view's pose, then learns a cross-view correction model.
It is intended for validation and offline experiments; callers must fit the
camera model and bias model without using the physical position being scored.
"""
from __future__ import annotations

from collections.abc import Sequence

import cv2
import numpy as np
from scipy.optimize import least_squares


FEATURE_NAMES = (
    "constant",
    "logHorizontalEdgeScale",
    "logVerticalEdgeScale",
    "normalizedImageX",
    "normalizedImageY",
    "horizontalScaleByImageX",
    "verticalScaleByImageY",
)
ORIENTATION_FEATURE_NAMES = FEATURE_NAMES + (
    "edgeOrientationCos2",
    "edgeOrientationSin2",
)
_CORNER_U_SIGN = np.asarray([1.0, -1.0, -1.0, 1.0])
_CORNER_V_SIGN = np.asarray([1.0, 1.0, -1.0, -1.0])


def _view_arrays(view: dict) -> tuple[np.ndarray, np.ndarray, tuple[int, int]]:
    objects = np.asarray(view["object"], dtype=np.float64).reshape(-1, 3)
    image = np.asarray(view["image"], dtype=np.float64).reshape(-1, 2)
    size = tuple(map(int, view["size"]))
    if len(objects) != len(image) or len(image) < 32 or len(image) % 4:
        raise ValueError("Each view must contain matching groups of at least eight marker corners.")
    if not np.isfinite(objects).all() or not np.isfinite(image).all():
        raise ValueError("Marker coordinates must be finite.")
    if len(size) != 2 or min(size) <= 0:
        raise ValueError("Each view must have a positive width and height.")
    return objects, image, size


def _marker_geometry(image: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    quads = np.asarray(image, dtype=np.float64).reshape(-1, 4, 2)
    horizontal = quads[:, 1] - quads[:, 0]
    vertical = quads[:, 3] - quads[:, 0]
    horizontal_length = np.linalg.norm(horizontal, axis=1)
    vertical_length = np.linalg.norm(vertical, axis=1)
    if np.any(horizontal_length <= 1e-8) or np.any(vertical_length <= 1e-8):
        raise ValueError("A marker has a degenerate detected edge.")
    horizontal /= horizontal_length[:, None]
    vertical /= vertical_length[:, None]
    centers = quads.mean(axis=1)
    return quads, horizontal, vertical, horizontal_length, vertical_length, centers


def _feature_row(center: np.ndarray, horizontal_length: float, vertical_length: float,
                 size: tuple[int, int], reference_edge_px: float,
                 horizontal_direction: np.ndarray | None = None) -> np.ndarray:
    width, height = size
    x = float((center[0] - (width - 1) / 2) / max((width - 1) / 2, 1))
    y = float((center[1] - (height - 1) / 2) / max((height - 1) / 2, 1))
    hu = float(np.log(max(horizontal_length, 1e-6) / reference_edge_px))
    hv = float(np.log(max(vertical_length, 1e-6) / reference_edge_px))
    base = [1.0, hu, hv, x, y, hu * x, hv * y]
    if horizontal_direction is not None:
        direction = np.asarray(horizontal_direction, dtype=np.float64).reshape(2)
        norm = float(np.linalg.norm(direction))
        if not np.isfinite(norm) or norm <= 1e-8:
            raise ValueError("The horizontal marker direction must be finite and nonzero.")
        ux, uy = direction / norm
        base.extend((ux * ux - uy * uy, 2.0 * ux * uy))
    return np.asarray(base, dtype=np.float64)


def _reference_edge_size(views: Sequence[dict]) -> float:
    lengths = []
    for view in views:
        _, image, _ = _view_arrays(view)
        _, _, _, horizontal, vertical, _ = _marker_geometry(image)
        lengths.extend(horizontal)
        lengths.extend(vertical)
    result = float(np.median(lengths))
    if not np.isfinite(result) or result <= 0:
        raise ValueError("Could not infer a positive reference marker size.")
    return result


def _heldout_marker_samples(view: dict, camera_matrix: np.ndarray,
                            distortion: np.ndarray) -> np.ndarray:
    """Return local inward displacement samples from complementary marker halves."""
    objects, image, _ = _view_arrays(view)
    count = len(image) // 4
    ids = np.arange(count)
    _, horizontal, vertical, _, _, _ = _marker_geometry(image)
    bias_rows: list[np.ndarray] = []

    for pose_parity in (0, 1):
        pose_markers = ids % 2 == pose_parity
        pose_corners = np.repeat(pose_markers, 4)
        held_markers = ids[~pose_markers]
        held_corners = ~pose_corners
        ok, rotation, translation = cv2.solvePnP(
            objects[pose_corners], image[pose_corners], camera_matrix, distortion,
            flags=cv2.SOLVEPNP_SQPNP)
        if not ok:
            raise ValueError("Could not estimate a view pose from the complementary marker half.")
        rotation, translation = cv2.solvePnPRefineLM(
            objects[pose_corners], image[pose_corners], camera_matrix, distortion,
            rotation, translation)
        predicted = cv2.projectPoints(objects[held_corners], rotation, translation,
                                      camera_matrix, distortion)[0].reshape(-1, 4, 2)
        observed = image[held_corners].reshape(-1, 4, 2)
        observed_minus_predicted = observed - predicted
        horizontal_projection = np.einsum(
            "mci,mi->mc", observed_minus_predicted, horizontal[held_markers])
        vertical_projection = np.einsum(
            "mci,mi->mc", observed_minus_predicted, vertical[held_markers])
        horizontal_inward = horizontal_projection * _CORNER_U_SIGN[None, :]
        vertical_inward = vertical_projection * _CORNER_V_SIGN[None, :]
        # A marker-level mean rejects opposing corner noise while retaining a
        # shared inward shift along both local marker axes.
        for index, marker_id in enumerate(held_markers):
            bias_rows.append([float(np.mean(horizontal_inward[index])),
                              float(np.mean(vertical_inward[index]))])
    return np.asarray(bias_rows)


def fit_marker_corner_bias(views: Sequence[dict], camera_matrix: np.ndarray,
                           distortion: np.ndarray, *, f_scale_px: float = 0.15,
                           orientation_sensitive: bool = False) -> dict:
    """Fit horizontal/vertical inward bias from training views only.

    Every view contributes residuals from both whole-marker split directions.
    The returned model can be serialized in a calibration diagnostic. For
    held-out position scoring, pass only training positions to this function.
    """
    if not views:
        raise ValueError("At least one training view is required.")
    if not np.isfinite(f_scale_px) or f_scale_px <= 0:
        raise ValueError("f_scale_px must be finite and positive.")
    matrix = np.asarray(camera_matrix, dtype=np.float64)
    coeffs = np.asarray(distortion, dtype=np.float64).reshape(-1, 1)
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        raise ValueError("camera_matrix must be finite and 3x3.")
    if not np.isfinite(coeffs).all():
        raise ValueError("distortion must be finite.")

    reference_edge_px = _reference_edge_size(views)
    rows_x: list[np.ndarray] = []
    rows_y: list[np.ndarray] = []
    for view in views:
        y = _heldout_marker_samples(view, matrix, coeffs)
        # Rebuild features using a common size reference across all training views.
        _, image, size = _view_arrays(view)
        _, horizontal, _, horizontal_length, vertical_length, centers = _marker_geometry(image)
        n = len(centers)
        for parity in (0, 1):
            for marker_id in np.flatnonzero(np.arange(n) % 2 != parity):
                rows_x.append(_feature_row(centers[marker_id], horizontal_length[marker_id],
                                           vertical_length[marker_id], size, reference_edge_px,
                                           horizontal[marker_id] if orientation_sensitive else None))
        rows_y.extend(y)
    design = np.asarray(rows_x, dtype=np.float64)
    targets = np.asarray(rows_y, dtype=np.float64)
    feature_names = ORIENTATION_FEATURE_NAMES if orientation_sensitive else FEATURE_NAMES
    if design.shape[0] != targets.shape[0] or len(targets) < len(feature_names) * 2:
        raise ValueError("Too few independent marker residuals to fit the corner-bias model.")

    parameters = []
    for axis in range(2):
        initial = np.linalg.lstsq(design, targets[:, axis], rcond=None)[0]
        result = least_squares(lambda value: design @ value - targets[:, axis], initial,
                               loss="soft_l1", f_scale=float(f_scale_px), max_nfev=200)
        if not result.success or not np.isfinite(result.x).all():
            raise ValueError("The robust marker-corner bias fit did not converge.")
        parameters.append(result.x)
    coefficients = np.stack(parameters, axis=1)
    pose_count = len({int(view.get("pose", index)) for index, view in enumerate(views)})
    return {
        "schema": "monitor-marker-corner-bias/v1",
        "status": "estimated from training positions",
        "basis": ("inward offsets along projected marker edges conditioned on edge orientation"
                  if orientation_sensitive else
                  "inward offsets along each marker's projected horizontal and vertical edges"),
        "featureNames": list(feature_names),
        "referenceEdgePx": reference_edge_px,
        "coefficientsUvPx": coefficients.tolist(),
        "trainingViewCount": len(views),
        "trainingPositionCount": pose_count,
        "sampleCount": int(len(targets)),
        "robustLoss": "soft_l1",
        "robustScalePx": float(f_scale_px),
    }


def apply_marker_corner_bias(view: dict, model: dict, *, strength: float = 1.0) -> dict:
    """Return a view with the learned inward measurement bias removed."""
    if model.get("schema") != "monitor-marker-corner-bias/v1":
        raise ValueError("Unsupported marker-corner bias model schema.")
    if not np.isfinite(strength) or strength < 0:
        raise ValueError("strength must be finite and nonnegative.")
    objects, image, size = _view_arrays(view)
    quads, horizontal, vertical, horizontal_length, vertical_length, centers = _marker_geometry(image)
    coefficients = np.asarray(model["coefficientsUvPx"], dtype=np.float64)
    feature_names = tuple(model.get("featureNames", FEATURE_NAMES))
    if feature_names not in (FEATURE_NAMES, ORIENTATION_FEATURE_NAMES):
        raise ValueError("The bias model has unsupported feature names.")
    if coefficients.shape != (len(feature_names), 2) or not np.isfinite(coefficients).all():
        raise ValueError("The bias model has invalid coefficient dimensions.")
    reference = float(model["referenceEdgePx"])
    design = np.asarray([_feature_row(centers[index], horizontal_length[index],
                                     vertical_length[index], size, reference,
                                     horizontal[index] if len(feature_names) > len(FEATURE_NAMES)
                                     else None)
                         for index in range(len(quads))])
    bias_uv = design @ coefficients
    offsets = (bias_uv[:, 0, None, None] * _CORNER_U_SIGN[None, :, None] * horizontal[:, None, :] +
               bias_uv[:, 1, None, None] * _CORNER_V_SIGN[None, :, None] * vertical[:, None, :])
    corrected = dict(view)
    corrected["object"] = objects.astype(np.float32)
    corrected["image"] = (quads - float(strength) * offsets).reshape(-1, 2).astype(np.float32)
    corrected["cornerBiasCorrection"] = {
        "modelSchema": model["schema"],
        "strength": float(strength),
        "medianHorizontalPx": float(np.median(bias_uv[:, 0])),
        "medianVerticalPx": float(np.median(bias_uv[:, 1])),
    }
    return corrected
