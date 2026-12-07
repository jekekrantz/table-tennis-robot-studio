"""Shared, smooth photometric response as distance to the projected panel edge."""
from __future__ import annotations

import cv2
import numpy as np


EDGE_RESPONSE_SCHEMA = "monitor-edge-response/v1"


def distance_inside_mask(mask: np.ndarray) -> np.ndarray:
    """Return Euclidean distance in camera pixels from each supported pixel to its edge."""
    support = np.asarray(mask, dtype=bool)
    if support.ndim != 2 or not np.any(support):
        raise ValueError("The projected panel mask must be a nonempty 2D array.")
    return cv2.distanceTransform(support.astype(np.uint8), cv2.DIST_L2, 3)


def projected_screen_mask(image_size, camera_matrix, distortion, rotation_vector,
                          translation_vector, display_outline, display_pixels) -> np.ndarray:
    """Rasterize the projected curved-panel perimeter without a dense ray map."""
    width, height = map(int, image_size)
    display_width, display_height = map(int, display_pixels)
    nx = max(2, int(np.ceil((display_width - 1) / 4.0)) + 1)
    ny = max(2, int(np.ceil((display_height - 1) / 4.0)) + 1)
    outline = np.asarray(display_outline, dtype=np.float64)
    expected_count = 2 * nx + 2 * ny
    if outline.shape != (expected_count, 3):
        raise ValueError("The projected outline must use the standard four-edge sample order.")
    projected = cv2.projectPoints(
        outline, np.asarray(rotation_vector, dtype=np.float64).reshape(3),
        np.asarray(translation_vector, dtype=np.float64).reshape(3),
        np.asarray(camera_matrix, dtype=np.float64),
        np.asarray(distortion, dtype=np.float64))[0].reshape(-1, 2)
    top = projected[:nx]
    bottom = projected[nx:2 * nx][::-1]
    left = projected[2 * nx:2 * nx + ny][::-1]
    right = projected[2 * nx + ny:]
    contour = np.rint(np.concatenate((top, right, bottom, left))).astype(np.int32)
    mask = np.zeros((height, width), dtype=np.uint8)
    cv2.fillPoly(mask, [contour], 1, lineType=cv2.LINE_8)
    return mask > 0


def load_edge_response_model(report: dict) -> dict:
    """Extract a validated reusable correction from an evaluation report."""
    if report.get("schema") != "monitor-shared-edge-response-evaluation/v1":
        raise ValueError("Unsupported shared edge-response evaluation schema.")
    edges = list(map(float, report["fitDistanceBinsPx"]))
    bins = report["edgeResponseBins"]
    if (len(edges) != len(bins) + 1 or len(edges) < 3 or
            not np.isfinite(edges).all() or any(b <= a for a, b in zip(edges, edges[1:]))):
        raise ValueError("Edge-response distance bins are invalid.")
    normalized = []
    for item in bins:
        gain, offset = float(item["gain"]), float(item["offsetCode"])
        if not (np.isfinite(gain) and np.isfinite(offset) and 0.1 <= gain <= 3.0 and
                -128.0 <= offset <= 128.0):
            raise ValueError("Edge-response coefficients must be finite and bounded.")
        normalized.append({"gain": gain, "offsetCode": offset,
                           "samples": int(item.get("samples", 0)),
                           "fitStatus": item.get("fitStatus", "fitted")})
    image_size = report.get("cameraImageSize")
    return {"schema": EDGE_RESPONSE_SCHEMA,
            "distanceBinEdgesPx": edges,
            "bins": normalized,
            "cameraImageSize": image_size,
            "fitSource": report.get("fit"),
            "supportMinSamples": int(report.get("minimumSamplesPerBin", 0))}


def apply_edge_response(predicted: np.ndarray, distance_px: np.ndarray,
                        model: dict) -> np.ndarray:
    """Apply linearly interpolated per-distance affine corrections to a camera image."""
    if model.get("schema") != EDGE_RESPONSE_SCHEMA:
        raise ValueError("Unsupported monitor edge-response model.")
    image = np.asarray(predicted, dtype=np.float32)
    distance = np.asarray(distance_px, dtype=np.float32)
    if image.shape != distance.shape or image.ndim != 2:
        raise ValueError("Predicted image and edge-distance map must have matching 2D shapes.")
    edges = np.asarray(model["distanceBinEdgesPx"], dtype=np.float64)
    bins = model["bins"]
    if len(edges) != len(bins) + 1:
        raise ValueError("Edge-response model bins do not match distance edges.")
    centers = (edges[:-1] + edges[1:]) * 0.5
    gains = np.asarray([item["gain"] for item in bins] + [1.0], dtype=np.float64)
    offsets = np.asarray([item["offsetCode"] for item in bins] + [0.0], dtype=np.float64)
    nodes = np.r_[centers, edges[-1]]
    gain_map = np.interp(distance, nodes, gains, left=gains[0], right=1.0)
    offset_map = np.interp(distance, nodes, offsets, left=offsets[0], right=0.0)
    return np.clip(image * gain_map + offset_map, 0.0, 255.0)
