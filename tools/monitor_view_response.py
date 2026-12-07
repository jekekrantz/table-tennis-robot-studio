"""Shared, low-order photometric response conditioned on monitor view angle."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np


LOCAL_ANGLE_BASIS = ("horizontalRad", "verticalRad", "horizontalSquaredRad2",
                     "verticalSquaredRad2", "horizontalVerticalRad2")


def local_surface_view_angles(map_x, map_y, rotation_vector, translation_vector,
                              display_size, display_mm, radius_mm):
    """Return signed local horizontal/vertical viewing angles for camera pixels.

    ``map_x`` and ``map_y`` are the inverse camera-to-display maps returned by
    ``camera_to_display_map``. Angles are radians in the display coordinate
    convention, positive toward +X and +Y respectively.
    """
    x = np.asarray(map_x, dtype=np.float64)
    y = np.asarray(map_y, dtype=np.float64)
    if x.shape != y.shape or x.ndim < 1:
        raise ValueError("map_x and map_y must be matching arrays.")
    width, height = map(int, display_size)
    mm_width, mm_height = map(float, display_mm)
    radius = float(radius_mm)
    if min(width, height) <= 0 or min(mm_width, mm_height) <= 0 or radius < 0:
        raise ValueError("Display dimensions must be positive and radius nonnegative.")
    surface_x = ((x + 0.5) / width - 0.5) * mm_width
    surface_y = ((y + 0.5) / height - 0.5) * mm_height
    if radius == 0:
        theta = np.zeros_like(surface_x)
        points = np.stack((surface_x, surface_y, np.zeros_like(surface_x)), axis=-1)
        normals = np.zeros_like(points)
        normals[..., 2] = -1.0
        tangents = np.zeros_like(points)
        tangents[..., 0] = 1.0
    else:
        theta = surface_x / radius
        points = np.stack((radius*np.sin(theta), surface_y,
                           radius*(np.cos(theta)-1.0)), axis=-1)
        normals = np.stack((-np.sin(theta), np.zeros_like(theta), -np.cos(theta)), axis=-1)
        tangents = np.stack((np.cos(theta), np.zeros_like(theta), -np.sin(theta)), axis=-1)
    rotation = cv2.Rodrigues(np.asarray(rotation_vector, dtype=np.float64).reshape(3))[0]
    translation = np.asarray(translation_vector, dtype=np.float64).reshape(3)
    camera_center = -rotation.T @ translation
    toward_camera = camera_center - points
    toward_camera /= np.maximum(np.linalg.norm(toward_camera, axis=-1, keepdims=True), 1e-12)
    normal_component = np.sum(toward_camera * normals, axis=-1)
    horizontal_component = np.sum(toward_camera * tangents, axis=-1)
    vertical_component = toward_camera[..., 1]
    angle_x = np.arctan2(horizontal_component, normal_component)
    angle_y = np.arctan2(vertical_component,
                         np.hypot(normal_component, horizontal_component))
    valid = (np.isfinite(x) & np.isfinite(y) & (x >= 0) & (x < width) &
             (y >= 0) & (y < height))
    return np.where(valid, angle_x, 0.0), np.where(valid, angle_y, 0.0), valid


def _local_angle_features(angle_x, angle_y):
    ax = np.asarray(angle_x, dtype=np.float64).reshape(-1)
    ay = np.asarray(angle_y, dtype=np.float64).reshape(-1)
    if ax.shape != ay.shape or not np.isfinite(ax).all() or not np.isfinite(ay).all():
        raise ValueError("Local angle arrays must be matching finite values.")
    return np.column_stack((ax, ay, ax*ax, ay*ay, ax*ay))


def fit_local_angle_response(expected_codes, observed_codes, angle_x, angle_y):
    """Fit anchored black shift and contrast gain from gray/black samples.

    Expected codes are the baseline camera prediction before angle response.
    The fitted relation is ``observed = expected + B(a,b) + expected*D(a,b)``;
    consequently black shift is zero and gain is one at normal incidence.
    """
    expected = np.asarray(expected_codes, dtype=np.float64).reshape(-1)
    observed = np.asarray(observed_codes, dtype=np.float64).reshape(-1)
    features = _local_angle_features(angle_x, angle_y)
    if expected.shape != observed.shape or expected.shape != (len(features),):
        raise ValueError("Expected, observed, and angle samples must have equal lengths.")
    valid = np.isfinite(expected) & np.isfinite(observed) & (expected >= 0) & (expected <= 255)
    valid &= (observed >= 0) & (observed <= 255)
    if valid.sum() < 12:
        raise ValueError("At least 12 valid samples are required for local-angle fitting.")
    f = features[valid]
    e = expected[valid]
    design = np.column_stack((f, f * e[:, None]))
    target = observed[valid] - e
    coefficients, _, rank, singular = np.linalg.lstsq(design, target, rcond=None)
    if rank < design.shape[1]:
        raise ValueError("Local-angle samples do not identify all anchored response terms.")
    fitted = e + design @ coefficients
    return {"schema": "monitor-local-angle-response/v1",
            "angleUnits": "radians", "basis": list(LOCAL_ANGLE_BASIS),
            "blackShiftCoefficients": coefficients[:5].tolist(),
            "contrastGainDeltaCoefficients": coefficients[5:].tolist(),
            "normalIncidenceBlackShift": 0.0, "normalIncidenceGain": 1.0,
            "sampleCount": int(valid.sum()), "designConditionNumber": float(singular[0] / singular[-1]),
            "fitRmsCodes": float(np.sqrt(np.mean((fitted - observed[valid])**2)))}


def apply_local_angle_response(image, angle_x, angle_y, model):
    image = np.asarray(image, dtype=np.float32)
    ax, ay = np.asarray(angle_x), np.asarray(angle_y)
    if image.shape != ax.shape or image.shape != ay.shape:
        raise ValueError("Image and local angle maps must have matching shapes.")
    features = np.stack((ax, ay, ax*ax, ay*ay, ax*ay), axis=-1)
    black = features @ np.asarray(model["blackShiftCoefficients"], dtype=np.float32)
    gain = 1.0 + features @ np.asarray(model["contrastGainDeltaCoefficients"], dtype=np.float32)
    return np.clip(gain * image + black, 0, 255)


def apply_output_code_spatial_residual(image, map_x, map_y, angle_x, angle_y,
                                       display_size, model):
    """Apply a shared post-blur residual in the camera's decoded luma codes."""
    if model.get("schema") != "monitor-output-code-spatial-residual/v1":
        raise ValueError("Unsupported output-code spatial residual model.")
    coefficients = np.asarray(model["coefficients"], dtype=np.float32)
    if coefficients.shape != (16,) or not np.isfinite(coefficients).all():
        raise ValueError("The output-code spatial residual requires 16 finite coefficients.")
    image = np.asarray(image, dtype=np.float32)
    map_x, map_y, angle_x, angle_y = (
        np.asarray(values, dtype=np.float32) for values in (map_x, map_y, angle_x, angle_y))
    if any(values.shape != image.shape for values in (map_x, map_y, angle_x, angle_y)):
        raise ValueError("Spatial residual maps must match the camera image.")
    width, height = image.shape[::-1]
    display_width, display_height = display_size
    x = np.arange(width, dtype=np.float32)[None, :] / max(width-1, 1)
    y = np.arange(height, dtype=np.float32)[:, None] / max(height-1, 1)
    u = map_x / max(display_width-1, 1)
    v = map_y / max(display_height-1, 1)
    bias, cx, cy, cxx, cxy, cyy, su, sv, suu, suv, svv, ax, ay, axy, axx, ayy = coefficients
    residual = (
        bias + x*(cx + cxx*x + cxy*y) + y*(cy + cyy*y)
        + u*(su + suu*u + suv*v) + v*(sv + svv*v)
        + angle_x*(ax + axx*angle_x + axy*angle_y) + angle_y*(ay + ayy*angle_y)
    )
    valid = ((map_x >= 0) & (map_x < display_width)
             & (map_y >= 0) & (map_y < display_height))
    return image + np.where(valid, residual, 0.0)


def remove_local_angle_response(image, angle_x, angle_y, model):
    """Invert the anchored local-angle response before fitting shared shading."""
    image = np.asarray(image, dtype=np.float32)
    ax, ay = np.asarray(angle_x), np.asarray(angle_y)
    if image.shape != ax.shape or image.shape != ay.shape:
        raise ValueError("Image and local angle maps must have matching shapes.")
    features = np.stack((ax, ay, ax*ax, ay*ay, ax*ay), axis=-1)
    black = features @ np.asarray(model["blackShiftCoefficients"], dtype=np.float32)
    gain = 1.0 + features @ np.asarray(model["contrastGainDeltaCoefficients"], dtype=np.float32)
    if not np.isfinite(gain).all() or np.any(gain <= .05):
        raise ValueError("Local-angle contrast gain is nonpositive or numerically unstable.")
    return (image - black) / gain


def center_view_cosine(rotation_vector, translation_vector) -> float:
    rotation, _ = cv2.Rodrigues(np.asarray(rotation_vector, dtype=np.float64).reshape(3))
    translation = np.asarray(translation_vector, dtype=np.float64).reshape(3)
    to_camera = -translation / max(np.linalg.norm(translation), 1e-12)
    # The monitor's active surface normal points along local -Z in the
    # calibration coordinate convention.
    facing_camera = -rotation[:, 2]
    return float(np.clip(np.dot(facing_camera, to_camera), 0.0, 1.0))


def load_response_model(path, name="gain0_offset1"):
    path = Path(path).resolve()
    report = json.loads(path.read_text())
    if report.get("schema") != "monitor-shared-view-response-evaluation/v1":
        raise ValueError("Unsupported shared view-response report schema.")
    models = report.get("sharedResponseModels", {})
    if name not in models:
        raise ValueError(f"Shared view-response model {name!r} is absent from {path}.")
    model = models[name]
    return {"name": name, "sourcePath": str(path),
            "viewCosineCenter": float(model["viewCosineCenter"]),
            "viewCosineScale": float(model["viewCosineScale"]),
            "gainPolynomialLowToHigh": list(map(float, model["gainPolynomialLowToHigh"])),
            "offsetPolynomialLowToHigh": list(map(float, model["offsetPolynomialLowToHigh"]))}


def response_affine(model, rotation_vector, translation_vector):
    cosine = center_view_cosine(rotation_vector, translation_vector)
    normalized = (cosine - float(model["viewCosineCenter"])) / float(model["viewCosineScale"])
    gain = np.polynomial.polynomial.polyval(
        normalized, np.asarray(model["gainPolynomialLowToHigh"], dtype=np.float64))
    offset = np.polynomial.polynomial.polyval(
        normalized, np.asarray(model["offsetPolynomialLowToHigh"], dtype=np.float64))
    return float(np.clip(gain, 0.1, 3.0)), float(np.clip(offset, -128.0, 128.0))
