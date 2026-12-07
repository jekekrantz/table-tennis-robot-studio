#!/usr/bin/env python3
"""Effective single-layer refraction helpers for curved-monitor calibration.

The unknown cover stack is represented by one concentric cylindrical layer
with a fixed assumed refractive index and a fitted effective thickness.  For
each known screen point and camera pose, ``apparent_screen_points`` solves the
Snell boundary condition at the layer's outer cylinder.  The returned points
lie on that outer surface and project to the image locations predicted by the
refracted ray.

This is a calibration model, not a claim that the real panel contains one
homogeneous layer.  Thickness can trade off with screen radius, camera
intrinsics, and detector bias; estimate it from training positions only and
validate on held-out physical positions.
"""
from __future__ import annotations

from collections.abc import Sequence

import cv2
import numpy as np
from scipy.optimize import least_squares


def camera_center(rotation_vector: np.ndarray, translation_vector: np.ndarray) -> np.ndarray:
    """Return the camera center in display coordinates for an OpenCV pose."""
    rotation = cv2.Rodrigues(np.asarray(rotation_vector, dtype=np.float64).reshape(3, 1))[0]
    translation = np.asarray(translation_vector, dtype=np.float64).reshape(3)
    return -rotation.T @ translation


def _intersect_cylinder(origin: np.ndarray, directions: np.ndarray,
                        display_radius_mm: float, shell_radius_mm: float
                        ) -> tuple[np.ndarray, np.ndarray]:
    """Intersect rays with a vertical cylinder centered at z=-display_radius."""
    relative = np.asarray(origin, dtype=np.float64).reshape(1, 3).copy()
    relative[:, 2] += display_radius_mm
    rays = np.asarray(directions, dtype=np.float64)
    a = rays[:, 0] ** 2 + rays[:, 2] ** 2
    b = 2 * (relative[:, 0] * rays[:, 0] + relative[:, 2] * rays[:, 2])
    c = relative[:, 0] ** 2 + relative[:, 2] ** 2 - shell_radius_mm ** 2
    discriminant = b * b - 4 * a * c
    root = np.sqrt(np.maximum(discriminant, 0.0))
    first = np.divide(-b - root, 2 * a, out=np.full_like(a, -1.0), where=a > 1e-15)
    second = np.divide(-b + root, 2 * a, out=np.full_like(a, -1.0), where=a > 1e-15)
    distance = np.where((first > 1e-8) & ((second <= 1e-8) | (first < second)),
                        first, second)
    valid = (discriminant >= 0.0) & (distance > 1e-8)
    return np.asarray(origin, dtype=np.float64).reshape(1, 3) + distance[:, None] * rays, valid


def apparent_screen_points(points: np.ndarray, camera_position: np.ndarray,
                           display_radius_mm: float, thickness_mm: float,
                           refractive_index: float = 1.5, *,
                           max_iterations: int = 16,
                           tolerance: float = 1e-9) -> np.ndarray:
    """Map physical curved-screen points to their air-side apparent points.

    ``points`` are coordinates on the nominal display pixel surface, whose
    cylinder has radius ``display_radius_mm`` and center ``(0, 0, -R)``.
    The optical layer occupies the concentric shell between radii ``R-t`` and
    ``R``.  The camera is assumed to view from the concave side of the panel,
    as in the monitor calibration setup.  The result is a point on radius
    ``R-t`` whose projection is the outgoing air ray after refraction.

    A two-variable Newton solve enforces Snell's law in the cylinder tangent
    and vertical directions.  ``thickness_mm=0`` is the exact identity.
    """
    surface = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    camera = np.asarray(camera_position, dtype=np.float64).reshape(3)
    radius = float(display_radius_mm)
    thickness = float(thickness_mm)
    index = float(refractive_index)
    if not np.isfinite(surface).all() or not np.isfinite(camera).all():
        raise ValueError("Screen points and camera position must be finite.")
    if not np.isfinite([radius, thickness, index, tolerance]).all():
        raise ValueError("Radius, thickness, index, and tolerance must be finite.")
    if radius <= 0 or thickness < 0 or thickness >= radius or index <= 0:
        raise ValueError("Require radius > thickness >= 0 and refractive_index > 0.")
    if max_iterations < 1 or tolerance <= 0:
        raise ValueError("max_iterations and tolerance must be positive.")
    if thickness == 0:
        return surface.astype(np.float32)

    outer_radius = radius - thickness
    toward_screen = surface - camera[None, :]
    lengths = np.linalg.norm(toward_screen, axis=1)
    if np.any(lengths <= 1e-9):
        raise ValueError("Camera position cannot coincide with a screen point.")
    straight_directions = toward_screen / lengths[:, None]
    q, intersects = _intersect_cylinder(camera, straight_directions, radius, outer_radius)
    if not np.all(intersects):
        raise ValueError("The direct camera-to-screen rays do not meet the optical shell.")

    theta = np.arctan2(q[:, 0], q[:, 2] + radius)
    vertical = q[:, 1].copy()
    initial_theta = theta.copy()
    initial_vertical = vertical.copy()
    count = len(surface)
    ey = np.zeros_like(surface)
    ey[:, 1] = 1.0
    errors = np.full(count, np.inf, dtype=np.float64)
    apparent = q.copy()

    for _ in range(max_iterations):
        sine, cosine = np.sin(theta), np.cos(theta)
        normal = np.column_stack((sine, np.zeros(count), cosine))
        tangent = np.column_stack((cosine, np.zeros(count), -sine))
        apparent = np.column_stack((outer_radius * sine, vertical,
                                     outer_radius * cosine - radius))
        inside_vector = apparent - surface
        air_vector = camera[None, :] - apparent
        inside_length = np.linalg.norm(inside_vector, axis=1)
        air_length = np.linalg.norm(air_vector, axis=1)
        if np.any(inside_length <= 1e-12) or np.any(air_length <= 1e-12):
            raise ValueError("Degenerate refracted path while solving the optical layer.")
        inside_direction = inside_vector / inside_length[:, None]
        air_direction = air_vector / air_length[:, None]

        # Tangential optical momentum is continuous at the glass-to-air
        # boundary: n_glass * sin(theta_glass) = n_air * sin(theta_air).
        f_tangent = index * np.einsum("ij,ij->i", inside_direction, tangent) - \
            np.einsum("ij,ij->i", air_direction, tangent)
        f_vertical = index * inside_direction[:, 1] - air_direction[:, 1]
        errors = np.hypot(f_tangent, f_vertical)
        if float(np.max(errors, initial=0.0)) <= tolerance:
            break

        q_theta = outer_radius * tangent
        d_inside_theta = (q_theta - inside_direction *
                          np.einsum("ij,ij->i", inside_direction, q_theta)[:, None]) / inside_length[:, None]
        d_air_theta = (-q_theta + air_direction *
                       np.einsum("ij,ij->i", air_direction, q_theta)[:, None]) / air_length[:, None]
        d_inside_y = (ey - inside_direction * inside_direction[:, 1, None]) / inside_length[:, None]
        d_air_y = (-ey + air_direction * air_direction[:, 1, None]) / air_length[:, None]

        j11 = index * (np.einsum("ij,ij->i", d_inside_theta, tangent) -
                       np.einsum("ij,ij->i", inside_direction, normal)) - \
            np.einsum("ij,ij->i", d_air_theta, tangent) + \
            np.einsum("ij,ij->i", air_direction, normal)
        j12 = index * np.einsum("ij,ij->i", d_inside_y, tangent) - \
            np.einsum("ij,ij->i", d_air_y, tangent)
        j21 = index * d_inside_theta[:, 1] - d_air_theta[:, 1]
        j22 = index * d_inside_y[:, 1] - d_air_y[:, 1]
        determinant = j11 * j22 - j12 * j21
        safe_determinant = np.where(np.abs(determinant) > 1e-14, determinant, np.nan)
        delta_theta = (-j22 * f_tangent + j12 * f_vertical) / safe_determinant
        delta_y = (j21 * f_tangent - j11 * f_vertical) / safe_determinant
        if not np.isfinite(delta_theta).all() or not np.isfinite(delta_y).all():
            raise ValueError("Optical-layer Newton solve became singular.")
        theta += np.clip(delta_theta, -0.02, 0.02)
        vertical += np.clip(delta_y, -10.0, 10.0)

    threshold = max(tolerance * 10, 1e-7)
    failed = np.flatnonzero(errors > threshold)
    for point_index in failed:
        point = surface[point_index]

        def equations(candidate: np.ndarray) -> np.ndarray:
            angle, y = candidate
            sin_angle, cos_angle = np.sin(angle), np.cos(angle)
            local_tangent = np.asarray([cos_angle, 0.0, -sin_angle])
            local_q = np.asarray([outer_radius * sin_angle, y,
                                  outer_radius * cos_angle - radius])
            inside = local_q - point
            air = camera - local_q
            inside /= max(float(np.linalg.norm(inside)), 1e-12)
            air /= max(float(np.linalg.norm(air)), 1e-12)
            return np.asarray([index * np.dot(inside, local_tangent) -
                               np.dot(air, local_tangent),
                               index * inside[1] - air[1]])

        fallback = least_squares(
            equations, [initial_theta[point_index], initial_vertical[point_index]],
            max_nfev=80, ftol=1e-12, xtol=1e-12, gtol=1e-12)
        if not fallback.success or float(np.linalg.norm(fallback.fun)) > 1e-6:
            raise ValueError(f"Optical-layer Snell solve did not converge for point "
                             f"{point_index} (residual "
                             f"{float(np.linalg.norm(fallback.fun)):.3g}).")
        angle, y = fallback.x
        apparent[point_index] = [outer_radius * np.sin(angle), y,
                                 outer_radius * np.cos(angle) - radius]
    return apparent.astype(np.float32)


def fit_layered(views: Sequence[dict], flags: int, display_radius_mm: float,
                thickness_mm: float, refractive_index: float = 1.5,
                initial_camera_matrix: np.ndarray | None = None,
                iterations: int = 3) -> tuple[float, np.ndarray, np.ndarray,
                                               list[np.ndarray], list[np.ndarray]]:
    """Fit global intrinsics and per-view poses with an effective optical layer.

    Alternates between OpenCV calibration and recomputing the apparent screen
    points from the fitted per-view camera poses.  The returned poses correspond
    to the apparent outer-shell points used by the final calibration pass.
    """
    if not views:
        raise ValueError("At least one view is required.")
    if iterations < 1:
        raise ValueError("iterations must be positive.")
    size = tuple(map(int, views[0]["size"]))
    if any(tuple(map(int, view["size"])) != size for view in views):
        raise ValueError("All optical calibration views must use the same image size.")
    if thickness_mm == 0:
        # Keep the no-layer reference identical to the existing optimizer.
        import diagnose_monitor_calibration as audit
        return audit.fit(views, flags, initial_camera_matrix)

    import diagnose_monitor_calibration as audit
    current = list(views)
    result = audit.fit(current, flags, initial_camera_matrix)
    for _ in range(iterations):
        _, matrix, distortion, rotations, translations = result
        transformed = []
        for view, rotation, translation in zip(views, rotations, translations):
            copy = dict(view)
            copy["object"] = apparent_screen_points(
                view["object"], camera_center(rotation, translation), display_radius_mm,
                thickness_mm, refractive_index)
            transformed.append(copy)
        result = audit.fit(transformed, flags, matrix)
    return result


def solve_layered_pose(view: dict, camera_matrix: np.ndarray, distortion: np.ndarray,
                       point_mask: np.ndarray, display_radius_mm: float,
                       thickness_mm: float, refractive_index: float = 1.5
                       ) -> tuple[np.ndarray, np.ndarray]:
    """Solve one pose using only selected observations and refracted geometry."""
    objects = np.asarray(view["object"], dtype=np.float32).reshape(-1, 3)
    image = np.asarray(view["image"], dtype=np.float32).reshape(-1, 2)
    mask = np.asarray(point_mask, dtype=bool).reshape(-1)
    if len(mask) != len(objects) or not np.any(mask):
        raise ValueError("point_mask must select at least one matching observation.")
    ok, rotation, translation = cv2.solvePnP(
        objects[mask], image[mask], camera_matrix, distortion,
        flags=cv2.SOLVEPNP_SQPNP)
    if not ok:
        raise ValueError("Could not initialize the refractive pose solve.")
    for _ in range(6):
        apparent = apparent_screen_points(
            objects[mask], camera_center(rotation, translation), display_radius_mm,
            thickness_mm, refractive_index)
        ok, rotation, translation = cv2.solvePnP(
            apparent, image[mask], camera_matrix, distortion, rotation, translation,
            True, flags=cv2.SOLVEPNP_ITERATIVE)
        if not ok:
            raise ValueError("Could not refine the refractive pose solve.")
    return rotation, translation


def eval_layered_view(view: dict, camera_matrix: np.ndarray, distortion: np.ndarray,
                      display_radius_mm: float, thickness_mm: float,
                      refractive_index: float = 1.5) -> np.ndarray:
    """Return held-out per-point residuals with alternating marker halves."""
    objects = np.asarray(view["object"], dtype=np.float32).reshape(-1, 3)
    image = np.asarray(view["image"], dtype=np.float32).reshape(-1, 2)
    train_mask = (np.arange(len(objects)) // 4) % 2 == 0
    rotation, translation = solve_layered_pose(
        view, camera_matrix, distortion, train_mask, display_radius_mm,
        thickness_mm, refractive_index)
    apparent = apparent_screen_points(
        objects[~train_mask], camera_center(rotation, translation), display_radius_mm,
        thickness_mm, refractive_index)
    predicted = cv2.projectPoints(apparent, rotation, translation,
                                  camera_matrix, distortion)[0].reshape(-1, 2)
    return predicted - image[~train_mask]
