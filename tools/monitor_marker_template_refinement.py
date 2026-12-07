"""Refine detected ArUco corners by aligning the known marker image patch.

This is an experimental measurement path for calibration studies. It estimates
a local affine or projective adjustment from the marker pixel pattern while
leaving the production camera model unchanged. OpenCV's ECC objective is
insensitive to an affine gain/offset, which makes the fit usable across modest
exposure and display-response differences.
"""
from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np


DEFAULT_MARKER_SIDE_PX = 98
DEFAULT_CANVAS_SIDE_PX = 128
DEFAULT_MARGIN_PX = 15
DEFAULT_MAX_CORNER_SHIFT_PX = 3.0


@lru_cache(maxsize=250)
def _marker_template(marker_id: int, marker_side_px: int,
                     canvas_side_px: int, margin_px: int) -> np.ndarray:
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    marker = dictionary.generateImageMarker(int(marker_id), int(marker_side_px))
    canvas = np.full((canvas_side_px, canvas_side_px), 220, dtype=np.uint8)
    y = margin_px
    x = margin_px
    canvas[y:y+marker_side_px, x:x+marker_side_px] = marker
    return canvas


def refine_marker_corners(gray: np.ndarray, marker_id: int, corners: np.ndarray, *,
                          marker_side_px: int = DEFAULT_MARKER_SIDE_PX,
                          canvas_side_px: int | None = None,
                          margin_px: int = DEFAULT_MARGIN_PX,
                          blur_sigma_px: float = 0.0,
                          max_corner_shift_px: float = DEFAULT_MAX_CORNER_SHIFT_PX,
                          min_correlation: float = 0.35,
                          motion_model: int = cv2.MOTION_AFFINE,
                          max_iterations: int = 100) -> tuple[np.ndarray, dict]:
    """Return template-aligned corners and fit diagnostics for one marker.

    ``corners`` must be in the ArUco detector's clockwise quadrilateral order.
    Invalid or weak fits return the original corners rather than a speculative
    adjustment. Coordinates follow OpenCV's pixel-center convention.
    """
    image = np.asarray(gray)
    original = np.asarray(corners, dtype=np.float32).reshape(4, 2)
    if image.ndim != 2 or image.dtype != np.uint8:
        raise ValueError("gray must be an 8-bit single-channel image.")
    # uint8 samples are finite by construction; checking the full camera frame
    # once per marker would rescan millions of pixels for every feature.
    if not np.isfinite(original).all():
        raise ValueError("corners must contain finite values.")
    if not (0 <= int(marker_id) < 250):
        raise ValueError("marker_id must be in the DICT_5X5_250 range.")
    if marker_side_px < 21 or margin_px < 1:
        raise ValueError("The template marker and border dimensions must be positive.")
    if not np.isfinite(blur_sigma_px) or blur_sigma_px < 0:
        raise ValueError("blur_sigma_px must be finite and nonnegative.")
    if canvas_side_px is None:
        canvas_side_px = max(DEFAULT_CANVAS_SIDE_PX, int(marker_side_px) + 2 * int(margin_px))
    if canvas_side_px <= marker_side_px or 2 * margin_px + marker_side_px > canvas_side_px:
        raise ValueError("The template canvas must fit the marker and a positive border.")
    if not np.isfinite(max_corner_shift_px) or max_corner_shift_px <= 0:
        raise ValueError("max_corner_shift_px must be finite and positive.")
    if not np.isfinite(min_correlation) or not -1 <= min_correlation <= 1:
        raise ValueError("min_correlation must lie between -1 and 1.")
    if max_iterations < 1:
        raise ValueError("max_iterations must be positive.")
    if motion_model not in (cv2.MOTION_AFFINE, cv2.MOTION_HOMOGRAPHY):
        raise ValueError("motion_model must be affine or homography.")

    template = _marker_template(int(marker_id), int(marker_side_px),
                                int(canvas_side_px), int(margin_px))
    if blur_sigma_px > 0:
        template = cv2.GaussianBlur(
            template, (0, 0), sigmaX=float(blur_sigma_px),
            sigmaY=float(blur_sigma_px), borderType=cv2.BORDER_REPLICATE)
    # ArUco reports the marker's outer pixel boundary. The first and last
    # marker samples are centered at margin and margin+side-1, so the geometric
    # boundary lies half a template pixel outside those sample centers.
    marker_start = float(margin_px) - 0.5
    marker_end = float(margin_px + marker_side_px) - 0.5
    canonical = np.asarray([[marker_start, marker_start],
                            [marker_end, marker_start],
                            [marker_end, marker_end],
                            [marker_start, marker_end]], dtype=np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT,
                int(max_iterations), 1e-7)
    orientations = []
    for rotation in range(4):
        ordered = np.roll(original, rotation, axis=0)
        try:
            initial_image_to_template = cv2.getPerspectiveTransform(ordered, canonical)
            rectified = cv2.warpPerspective(
                image, initial_image_to_template, (canvas_side_px, canvas_side_px),
                flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=220)
            correlation = float(cv2.matchTemplate(
                template, rectified, cv2.TM_CCOEFF_NORMED)[0, 0])
            orientations.append((correlation, initial_image_to_template,
                                 rectified, ordered, rotation))
        except (cv2.error, np.linalg.LinAlgError):
            continue

    if not orientations:
        return original.copy(), {"accepted": False, "reason": "ECC did not converge"}
    initial_correlation, image_to_template, rectified, ordered, rotation = max(
        orientations, key=lambda row: row[0])
    try:
        warp = (np.eye(3, dtype=np.float32) if motion_model == cv2.MOTION_HOMOGRAPHY
                else np.eye(2, 3, dtype=np.float32))
        correlation, affine = cv2.findTransformECC(
            template, rectified, warp, motion_model,
            criteria, None, 5)
        template_to_rectified = (affine if motion_model == cv2.MOTION_HOMOGRAPHY else
                                 np.vstack((affine, np.asarray([0, 0, 1], dtype=np.float32))))
        # OpenCV's ECC matrix maps template coordinates into the rectified patch.
        # Compose it with the rectified-to-camera transform to recover corrected
        # corner coordinates in the original captured image.
        template_to_image = np.linalg.inv(image_to_template) @ template_to_rectified
        refined = cv2.perspectiveTransform(
            canonical.reshape(1, 4, 2), template_to_image.astype(np.float32))[0]
    except (cv2.error, np.linalg.LinAlgError):
        return original.copy(), {"accepted": False, "reason": "ECC did not converge"}
    shifts = np.linalg.norm(refined - ordered, axis=1)
    max_shift = float(np.max(shifts))
    accepted = bool(correlation >= min_correlation and max_shift <= max_corner_shift_px)
    result = refined if accepted else original
    return result.astype(np.float32), {
        "accepted": accepted,
        "correlation": float(correlation),
        "initialCorrelation": float(initial_correlation),
        "maxCornerShiftPx": max_shift,
        "rmsCornerShiftPx": float(np.sqrt(np.mean(shifts * shifts))),
        "cornerOrderRotation": int(rotation),
        "warpModel": "homography" if motion_model == cv2.MOTION_HOMOGRAPHY else "affine",
        "templateBlurSigmaPx": float(blur_sigma_px),
        "reason": None if accepted else ("weak correlation" if correlation < min_correlation
                                         else "corner shift exceeded limit"),
    }


def refine_marker_set(gray: np.ndarray, marker_ids: list[int] | np.ndarray,
                      corners: np.ndarray, *, marker_side_px: int | list[int] | np.ndarray =
                      DEFAULT_MARKER_SIDE_PX, **kwargs) -> tuple[np.ndarray, dict]:
    """Refine detected marker corners in ID order, preserving rejected inputs."""
    ids = np.asarray(marker_ids, dtype=np.int64).reshape(-1)
    quads = np.asarray(corners, dtype=np.float32).reshape(-1, 4, 2)
    if len(ids) != len(quads):
        raise ValueError("marker_ids and corners must have matching lengths.")
    sides = np.asarray(marker_side_px)
    if sides.ndim == 0:
        sides = np.full(len(ids), int(sides), dtype=np.int64)
    else:
        sides = sides.reshape(-1)
        if len(sides) != len(ids):
            raise ValueError("marker_side_px must be a scalar or match marker_ids.")
    blur_sigma_px = np.asarray(kwargs.pop("blur_sigma_px", 0.0), dtype=np.float64)
    if blur_sigma_px.ndim == 0:
        blur_sigmas = np.full(len(ids), float(blur_sigma_px), dtype=np.float64)
    else:
        blur_sigmas = blur_sigma_px.reshape(-1)
        if len(blur_sigmas) != len(ids):
            raise ValueError("blur_sigma_px must be a scalar or match marker_ids.")
    output = np.empty_like(quads)
    diagnostics = []
    for marker_id, side, sigma, quad in zip(ids, sides, blur_sigmas, quads):
        refined, detail = refine_marker_corners(
            gray, int(marker_id), quad, marker_side_px=int(side),
            blur_sigma_px=float(sigma), **kwargs)
        output[len(diagnostics)] = refined
        diagnostics.append({"markerId": int(marker_id), **detail})
    accepted = [item for item in diagnostics if item["accepted"]]
    return output, {
        "markerCount": int(len(ids)),
        "acceptedMarkerCount": int(len(accepted)),
        "medianCorrelation": (float(np.median([item["correlation"] for item in accepted]))
                              if accepted else None),
        "medianRmsCornerShiftPx": (
            float(np.median([item["rmsCornerShiftPx"] for item in accepted]))
            if accepted else None),
        "markers": diagnostics,
    }
