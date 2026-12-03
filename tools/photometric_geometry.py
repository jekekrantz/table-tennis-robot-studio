"""Geometry and exposure parameterizations for single-ball refinement.

This module deliberately stops at continuous geometry queries. Raster sampling,
PSF application, compositing, likelihoods, calibration loading, and optimization
belong to other layers. Coordinates are image pixel-center coordinates: x right,
y down. Camera-local normals use the contract's view convention x right, y down,
z toward the camera.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import cosh, exp, hypot, log, sinh, sqrt
from typing import Callable, Mapping, Protocol, Sequence

import numpy as np


BASIS_IDS = ("sh0-v1", "sh1-v1", "sh2-v1")
GEOMETRY_IDS = (
    "circle-v1",
    "affine-effective-v1",
    "affine-pre-exposure-v1",
    "perspective-sphere-v1",
)
EXPOSURE_IDS = (
    "exposure-none-v1",
    "exposure-line-v1",
    "exposure-gaussian-motion-v1",
)
_ANISOTROPY_BOUND = 2.0
_MIN_SPHERE_DEPTH_M = 0.020000001


def _finite_pair(value: Sequence[float], name: str) -> tuple[float, float]:
    if len(value) != 2:
        raise ValueError(f"{name} must contain exactly two values")
    result = (float(value[0]), float(value[1]))
    if not np.isfinite(result).all():
        raise ValueError(f"{name} must be finite")
    return result


@dataclass(frozen=True)
class ParameterSpec:
    """One named optimizer parameter, with units and an unconstrained scale."""

    name: str
    unit: str
    lower: float | None
    upper: float | None
    scale: float
    default: float | None = None


@dataclass(frozen=True)
class ShapeState:
    """Center and pre-exposure shape in image pixels.

    ``radius_px`` is positive. ``anisotropy_a`` and ``anisotropy_b`` parameterize
    the symmetric trace-free matrix in ``A = r exp(Q)``; they default to zero.
    The circle provider ignores anisotropy and emits only the three circle
    parameters in its parameter vector.
    """

    center_xy: tuple[float, float]
    radius_px: float
    anisotropy_a: float = 0.0
    anisotropy_b: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "center_xy", _finite_pair(self.center_xy, "center_xy"))
        values = (float(self.radius_px), float(self.anisotropy_a), float(self.anisotropy_b))
        if not np.isfinite(values).all() or values[0] <= 0:
            raise ValueError("radius_px must be finite and positive; anisotropy must be finite")
        if hypot(values[1], values[2]) > 20.0:
            raise ValueError("anisotropy is outside the numerically supported range")
        object.__setattr__(self, "radius_px", values[0])
        object.__setattr__(self, "anisotropy_a", values[1])
        object.__setattr__(self, "anisotropy_b", values[2])


@dataclass(frozen=True)
class CanonicalEvaluation:
    covered: bool
    canonical_xy: tuple[float, float]
    normal_xyz: tuple[float, float, float] | None
    bases: Mapping[str, tuple[float, ...]]


@dataclass(frozen=True)
class EllipseMetrics:
    """Unambiguous image-space shape summary; covariance is in px squared."""

    shape_matrix_px2: tuple[tuple[float, float], tuple[float, float]]
    area_equivalent_radius_px: float
    semiaxes_px: tuple[float, float]


def affine_map_matrix(state: ShapeState) -> np.ndarray:
    """Return A = r exp(Q), where Q=[[a,b],[b,-a]], without a singular angle."""
    a, b = state.anisotropy_a, state.anisotropy_b
    q = hypot(a, b)
    if q < 1e-7:
        # sinh(q)/q = 1 + q²/6 + q⁴/120 + O(q⁶); this is stable at a circle.
        q2 = q * q
        sinh_over_q = 1.0 + q2 / 6.0 + q2 * q2 / 120.0
        cosh_q = 1.0 + q2 / 2.0 + q2 * q2 / 24.0
    else:
        sinh_over_q = sinh(q) / q
        cosh_q = cosh(q)
    q_matrix = np.array([[a, b], [b, -a]], dtype=np.float64)
    return state.radius_px * (cosh_q * np.eye(2) + sinh_over_q * q_matrix)


def affine_inverse_map_matrix(state: ShapeState) -> np.ndarray:
    """Return A^-1 using exp(-Q)'s closed form, stable near zero anisotropy."""
    a, b = state.anisotropy_a, state.anisotropy_b
    q = hypot(a, b)
    if q < 1e-7:
        q2 = q * q
        sinh_over_q = 1.0 + q2 / 6.0 + q2 * q2 / 120.0
        cosh_q = 1.0 + q2 / 2.0 + q2 * q2 / 24.0
    else:
        sinh_over_q = sinh(q) / q
        cosh_q = cosh(q)
    q_matrix = np.array([[a, b], [b, -a]], dtype=np.float64)
    return (cosh_q * np.eye(2) - sinh_over_q * q_matrix) / state.radius_px


def ellipse_metrics(state: ShapeState, *, affine: bool = True) -> EllipseMetrics:
    """Return S=A A^T, sqrt(abs(det(A))) and descending semiaxes."""
    matrix = affine_map_matrix(state) if affine else np.eye(2) * state.radius_px
    shape = matrix @ matrix.T
    eigenvalues = np.linalg.eigvalsh(shape)
    if not np.isfinite(eigenvalues).all() or eigenvalues[0] <= 0:
        raise ValueError("shape matrix must be finite and positive definite")
    return EllipseMetrics(
        shape_matrix_px2=tuple(tuple(float(v) for v in row) for row in shape),
        area_equivalent_radius_px=sqrt(abs(float(np.linalg.det(matrix)))),
        semiaxes_px=(sqrt(float(eigenvalues[1])), sqrt(float(eigenvalues[0]))),
    )


def spherical_harmonic_basis(canonical_xy: Sequence[float], basis_id: str) -> tuple[float, ...]:
    """Evaluate the contract's unnormalized SH0/1/2 basis in its fixed order."""
    if basis_id not in BASIS_IDS:
        raise ValueError(f"unknown appearance basis {basis_id!r}")
    x, y = _finite_pair(canonical_xy, "canonical_xy")
    radius2 = x * x + y * y
    if radius2 > 1.0:
        return (0.0,) * {"sh0-v1": 1, "sh1-v1": 4, "sh2-v1": 9}[basis_id]
    z = sqrt(max(0.0, 1.0 - radius2))
    return spherical_harmonic_basis_from_normal((x, y, z), basis_id)


def spherical_harmonic_basis_from_normal(normal_xyz: Sequence[float], basis_id: str) -> tuple[float, ...]:
    """Evaluate the same fixed SH order from an explicit unit normal."""
    if basis_id not in BASIS_IDS:
        raise ValueError(f"unknown appearance basis {basis_id!r}")
    normal = np.asarray(normal_xyz, dtype=np.float64)
    if normal.shape != (3,) or not np.isfinite(normal).all():
        raise ValueError("normal_xyz must contain three finite values")
    norm = float(np.linalg.norm(normal))
    if norm <= 0:
        raise ValueError("normal_xyz must be nonzero")
    nx, ny, nz = map(float, normal / norm)
    values = (1.0, nx, ny, nz,
              nx * ny, nx * nz, ny * nz,
              nx * nx - ny * ny, 3.0 * nz * nz - 1.0)
    return values[: {"sh0-v1": 1, "sh1-v1": 4, "sh2-v1": 9}[basis_id]]


class GeometryProvider(Protocol):
    geometry_id: str

    def parameter_schema(self, reference_radius_px: float = 1.0) -> tuple[ParameterSpec, ...]: ...
    def default_state(self, center_xy: Sequence[float], radius_px: float) -> ShapeState: ...
    def state_from_parameters(self, parameters: Sequence[float]) -> ShapeState: ...
    def parameters_from_state(self, state: ShapeState) -> np.ndarray: ...
    def support_bounds(self, state: ShapeState, margin_px: float = 0.0) -> tuple[float, float, float, float]: ...
    def evaluate_canonical(
        self,
        point_xy: Sequence[float],
        time_offset_s: float,
        state: ShapeState,
        *,
        exposure: "ExposureProvider | None" = None,
        exposure_state: "ExposureState | None" = None,
        exposure_seconds: float | None = None,
        basis_ids: Sequence[str] = BASIS_IDS,
    ) -> CanonicalEvaluation: ...


class _DiskGeometry:
    geometry_id = ""
    _affine = False

    def _validate_state(self, state: ShapeState) -> None:
        log_radius = log(state.radius_px)
        if not -50.0 <= log_radius <= 50.0:
            raise ValueError("shape radius is outside the log_radius parameter bounds [-50, 50]")
        if self._affine and (abs(state.anisotropy_a) > _ANISOTROPY_BOUND
                             or abs(state.anisotropy_b) > _ANISOTROPY_BOUND):
            raise ValueError("affine anisotropy parameters must be in [-2, 2]")

    def parameter_schema(self, reference_radius_px: float = 1.0) -> tuple[ParameterSpec, ...]:
        radius_scale = max(float(reference_radius_px), 1.0)
        schema = [
            ParameterSpec("center_x", "px", None, None, radius_scale),
            ParameterSpec("center_y", "px", None, None, radius_scale),
            ParameterSpec("log_radius", "log(px)", -50.0, 50.0, 1.0),
        ]
        if self._affine:
            schema.extend((
                ParameterSpec("anisotropy_a", "dimensionless", -_ANISOTROPY_BOUND, _ANISOTROPY_BOUND, 1.0, 0.0),
                ParameterSpec("anisotropy_b", "dimensionless", -_ANISOTROPY_BOUND, _ANISOTROPY_BOUND, 1.0, 0.0),
            ))
        return tuple(schema)

    def default_state(self, center_xy: Sequence[float], radius_px: float) -> ShapeState:
        state = ShapeState(_finite_pair(center_xy, "center_xy"), float(radius_px))
        self._validate_state(state)
        return state

    def state_from_parameters(self, parameters: Sequence[float]) -> ShapeState:
        values = np.asarray(parameters, dtype=np.float64)
        expected = 5 if self._affine else 3
        if values.shape != (expected,) or not np.isfinite(values).all():
            raise ValueError(f"{self.geometry_id} expects {expected} finite parameters")
        cx, cy, log_radius = values[:3]
        if not -50.0 <= log_radius <= 50.0:
            raise ValueError("log_radius must be in [-50, 50]")
        radius = exp(float(log_radius))
        if self._affine:
            a, b = map(float, values[3:5])
            if abs(a) > _ANISOTROPY_BOUND or abs(b) > _ANISOTROPY_BOUND:
                raise ValueError("affine anisotropy parameters must be in [-2, 2]")
            return ShapeState((float(cx), float(cy)), radius, a, b)
        return ShapeState((float(cx), float(cy)), radius)

    def parameters_from_state(self, state: ShapeState) -> np.ndarray:
        self._validate_state(state)
        values = [state.center_xy[0], state.center_xy[1], log(state.radius_px)]
        if self._affine:
            values.extend((state.anisotropy_a, state.anisotropy_b))
        return np.asarray(values, dtype=np.float64)

    def shape_matrix(self, state: ShapeState) -> np.ndarray:
        self._validate_state(state)
        return affine_map_matrix(state) if self._affine else np.eye(2, dtype=np.float64) * state.radius_px

    def support_bounds(self, state: ShapeState, margin_px: float = 0.0) -> tuple[float, float, float, float]:
        self._validate_state(state)
        margin = float(margin_px)
        if not np.isfinite(margin) or margin < 0:
            raise ValueError("margin_px must be finite and nonnegative")
        matrix = self.shape_matrix(state)
        half_extents = np.sqrt(np.sum(matrix * matrix, axis=1))
        cx, cy = state.center_xy
        return (cx - float(half_extents[0]) - margin,
                cy - float(half_extents[1]) - margin,
                cx + float(half_extents[0]) + margin,
                cy + float(half_extents[1]) + margin)

    def evaluate_canonical(
        self,
        point_xy: Sequence[float],
        time_offset_s: float,
        state: ShapeState,
        *,
        exposure: "ExposureProvider | None" = None,
        exposure_state: "ExposureState | None" = None,
        exposure_seconds: float | None = None,
        basis_ids: Sequence[str] = BASIS_IDS,
    ) -> CanonicalEvaluation:
        self._validate_state(state)
        point = np.asarray(_finite_pair(point_xy, "point_xy"), dtype=np.float64)
        time_offset = float(time_offset_s)
        if not np.isfinite(time_offset):
            raise ValueError("time_offset_s must be finite")
        center = np.asarray(state.center_xy, dtype=np.float64)
        if exposure is not None:
            center += np.asarray(exposure.center_offset(time_offset, exposure_seconds, exposure_state), dtype=np.float64)
        delta = point - center
        if self._affine:
            canonical = affine_inverse_map_matrix(state) @ delta
        else:
            canonical = delta / state.radius_px
        covered = float(canonical @ canonical) <= 1.0
        normal: tuple[float, float, float] | None
        if covered:
            nz = sqrt(max(0.0, 1.0 - float(canonical @ canonical)))
            normal = (float(canonical[0]), float(canonical[1]), nz)
        else:
            normal = None
        bases: dict[str, tuple[float, ...]] = {}
        for basis_id in basis_ids:
            if basis_id not in BASIS_IDS:
                raise ValueError(f"unknown appearance basis {basis_id!r}")
            if covered:
                bases[basis_id] = spherical_harmonic_basis(canonical, basis_id)
            else:
                count = {"sh0-v1": 1, "sh1-v1": 4, "sh2-v1": 9}[basis_id]
                bases[basis_id] = (0.0,) * count
        return CanonicalEvaluation(covered, (float(canonical[0]), float(canonical[1])), normal, bases)


class CircularDiskGeometry(_DiskGeometry):
    """Circular projected disk with positive radius represented by log radius."""

    geometry_id = "circle-v1"


class AffineDiskGeometry(_DiskGeometry):
    """SPD affine disk using a symmetric trace-free log shape matrix."""

    _affine = True

    def __init__(self, geometry_id: str = "affine-pre-exposure-v1") -> None:
        if geometry_id not in ("affine-effective-v1", "affine-pre-exposure-v1"):
            raise ValueError(f"unsupported affine geometry id {geometry_id!r}")
        self.geometry_id = geometry_id


@dataclass(frozen=True)
class PerspectiveSphereState:
    """Projected 3D sphere-center location and positive ray distance."""

    center_projection_xy: tuple[float, float]
    depth_m: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "center_projection_xy",
                           _finite_pair(self.center_projection_xy, "center_projection_xy"))
        depth = float(self.depth_m)
        if not np.isfinite(depth) or depth < _MIN_SPHERE_DEPTH_M:
            raise ValueError("depth_m must be finite and greater than the 20 mm sphere radius")
        object.__setattr__(self, "depth_m", depth)


class PerspectiveSphereGeometry:
    """Calibrated-ray intersection with a fixed 40 mm sphere.

    Rays and projection callbacks use camera-local axes x right, y down, z
    toward the camera. A scene ray therefore points into negative z. The
    calibration bridge owns construction of these callbacks.
    """

    geometry_id = "perspective-sphere-v1"
    radius_m = 0.020

    def __init__(
        self,
        ray_for_pixel: Callable[[tuple[float, float]], Sequence[float]],
        project_camera_point: Callable[[Sequence[float]], Sequence[float]],
        *,
        contour_samples: int = 2048,
    ) -> None:
        if not callable(ray_for_pixel) or not callable(project_camera_point):
            raise ValueError("perspective sphere requires calibrated ray and projection callbacks")
        if contour_samples < 128:
            raise ValueError("contour_samples must be at least 128")
        self.ray_for_pixel = ray_for_pixel
        self.project_camera_point = project_camera_point
        self.contour_samples = int(contour_samples)

    def parameter_schema(self, reference_radius_px: float = 1.0) -> tuple[ParameterSpec, ...]:
        scale = max(float(reference_radius_px), 1.0)
        return (ParameterSpec("center_projection_x", "px", None, None, scale),
                ParameterSpec("center_projection_y", "px", None, None, scale),
                ParameterSpec("log_depth", "log(m)", log(_MIN_SPHERE_DEPTH_M), 20.0, 1.0))

    def default_state(self, center_projection_xy: Sequence[float], depth_m: float) -> PerspectiveSphereState:
        state = PerspectiveSphereState(_finite_pair(center_projection_xy, "center_projection_xy"), float(depth_m))
        if not log(_MIN_SPHERE_DEPTH_M) <= log(state.depth_m) <= 20.0:
            raise ValueError("log_depth is outside the positive 20 mm sphere parameter bounds")
        return state

    def state_from_parameters(self, parameters: Sequence[float]) -> PerspectiveSphereState:
        values = np.asarray(parameters, dtype=np.float64)
        if values.shape != (3,) or not np.isfinite(values).all():
            raise ValueError("perspective-sphere-v1 expects three finite parameters")
        if not log(_MIN_SPHERE_DEPTH_M) <= values[2] <= 20.0:
            raise ValueError("log_depth is outside the positive 20 mm sphere parameter bounds")
        return PerspectiveSphereState((float(values[0]), float(values[1])), exp(float(values[2])))

    def parameters_from_state(self, state: PerspectiveSphereState) -> np.ndarray:
        log_depth = log(state.depth_m)
        if not log(_MIN_SPHERE_DEPTH_M) <= log_depth <= 20.0:
            raise ValueError("log_depth is outside the positive 20 mm sphere parameter bounds")
        return np.asarray((*state.center_projection_xy, log_depth), dtype=np.float64)

    def _unit_scene_ray(self, point_xy: Sequence[float]) -> np.ndarray:
        pixel = _finite_pair(point_xy, "point_xy")
        ray = np.asarray(self.ray_for_pixel(pixel), dtype=np.float64)
        if ray.shape != (3,) or not np.isfinite(ray).all():
            raise ValueError("calibrated ray must contain three finite values")
        norm = float(np.linalg.norm(ray))
        if norm <= 0:
            raise ValueError("calibrated ray must be nonzero")
        ray /= norm
        if ray[2] >= 0:
            raise ValueError("camera-local scene rays must point toward negative z")
        return ray

    def center_camera_xyz(self, state: PerspectiveSphereState) -> np.ndarray:
        if not log(_MIN_SPHERE_DEPTH_M) <= log(state.depth_m) <= 20.0:
            raise ValueError("log_depth is outside the positive 20 mm sphere parameter bounds")
        center = self._unit_scene_ray(state.center_projection_xy) * state.depth_m
        if np.linalg.norm(center) <= self.radius_m:
            raise ValueError("sphere center must be farther from the camera than its radius")
        return center

    def support_bounds(
        self,
        state: PerspectiveSphereState,
        margin_px: float = 1.0,
    ) -> tuple[float, float, float, float]:
        """Bound the projected tangent contour with dense sampling and dilation.

        The requested margin absorbs contour sampling error and must be increased
        for strongly distorted projectors unless the adapter has bounded it.
        """
        margin = float(margin_px)
        if not np.isfinite(margin) or margin < 0:
            raise ValueError("margin_px must be finite and nonnegative")
        center = self.center_camera_xyz(state)
        distance = float(np.linalg.norm(center))
        axis = center / distance
        reference = np.array([1.0, 0.0, 0.0])
        if abs(float(axis @ reference)) > 0.9:
            reference = np.array([0.0, 1.0, 0.0])
        basis_x = np.cross(axis, reference)
        basis_x /= np.linalg.norm(basis_x)
        basis_y = np.cross(axis, basis_x)
        tangent_center = center * (1.0 - self.radius_m**2 / distance**2)
        tangent_radius = self.radius_m * sqrt(1.0 - self.radius_m**2 / distance**2)
        angles = np.arange(self.contour_samples, dtype=np.float64) * (2.0 * np.pi / self.contour_samples)
        points = tangent_center[None, :] + tangent_radius * (
            np.cos(angles)[:, None] * basis_x[None, :] + np.sin(angles)[:, None] * basis_y[None, :])
        pixels = np.asarray([self.project_camera_point(point) for point in points], dtype=np.float64)
        if pixels.shape != (self.contour_samples, 2) or not np.isfinite(pixels).all():
            raise ValueError("projector must return one finite (x,y) point for each sphere contour sample")
        low = pixels.min(axis=0) - margin
        high = pixels.max(axis=0) + margin
        return (float(low[0]), float(low[1]), float(high[0]), float(high[1]))

    def evaluate_canonical(
        self,
        point_xy: Sequence[float],
        time_offset_s: float,
        state: PerspectiveSphereState,
        *,
        exposure: "ExposureProvider | None" = None,
        exposure_state: "ExposureState | None" = None,
        exposure_seconds: float | None = None,
        basis_ids: Sequence[str] = BASIS_IDS,
    ) -> CanonicalEvaluation:
        if not np.isfinite(float(time_offset_s)):
            raise ValueError("time_offset_s must be finite")
        if exposure is not None and exposure.model_id != "exposure-none-v1":
            raise ValueError("perspective-sphere-v1 has no 3D motion state; use a separate velocity model")
        center = self.center_camera_xyz(state)
        ray = self._unit_scene_ray(point_xy)
        center_projection = float(ray @ center)
        discriminant = center_projection * center_projection - (float(center @ center) - self.radius_m**2)
        if discriminant < -1e-14:
            return self._outside_evaluation((0.0, 0.0), basis_ids)
        root = sqrt(max(0.0, discriminant))
        near = center_projection - root
        far = center_projection + root
        distance = near if near > 0.0 else far if far > 0.0 else None
        if distance is None:
            return self._outside_evaluation((0.0, 0.0), basis_ids)
        surface = distance * ray
        normal = (surface - center) / self.radius_m
        normal /= np.linalg.norm(normal)
        normal_tuple = tuple(float(v) for v in normal)
        bases: dict[str, tuple[float, ...]] = {}
        for basis_id in basis_ids:
            if basis_id not in BASIS_IDS:
                raise ValueError(f"unknown appearance basis {basis_id!r}")
            bases[basis_id] = spherical_harmonic_basis_from_normal(normal, basis_id)
        # For a perspective sphere, canonical_xy is the physical surface-normal
        # projection; normal_xyz retains the full 3D value for SH evaluation.
        return CanonicalEvaluation(True, (normal_tuple[0], normal_tuple[1]), normal_tuple, bases)

    @staticmethod
    def _outside_evaluation(canonical_xy: tuple[float, float], basis_ids: Sequence[str]) -> CanonicalEvaluation:
        counts = {"sh0-v1": 1, "sh1-v1": 4, "sh2-v1": 9}
        bases = {}
        for basis_id in basis_ids:
            if basis_id not in counts:
                raise ValueError(f"unknown appearance basis {basis_id!r}")
            bases[basis_id] = (0.0,) * counts[basis_id]
        return CanonicalEvaluation(False, canonical_xy, None, bases)


def geometry_provider(
    geometry_id: str,
    *,
    ray_for_pixel: Callable[[tuple[float, float]], Sequence[float]] | None = None,
    project_camera_point: Callable[[Sequence[float]], Sequence[float]] | None = None,
) -> GeometryProvider:
    if geometry_id == "circle-v1":
        return CircularDiskGeometry()
    if geometry_id in ("affine-effective-v1", "affine-pre-exposure-v1"):
        return AffineDiskGeometry(geometry_id)
    if geometry_id == "perspective-sphere-v1":
        if ray_for_pixel is None or project_camera_point is None:
            raise ValueError("perspective-sphere-v1 requires calibrated ray and projection callbacks")
        return PerspectiveSphereGeometry(ray_for_pixel, project_camera_point)
    raise ValueError(f"unknown geometry id {geometry_id!r}")


@dataclass(frozen=True)
class ExposureState:
    displacement_xy_px: tuple[float, float] = (0.0, 0.0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "displacement_xy_px", _finite_pair(self.displacement_xy_px, "displacement_xy_px"))


class ExposureProvider(Protocol):
    model_id: str

    def parameter_schema(self, reference_displacement_px: float = 1.0) -> tuple[ParameterSpec, ...]: ...
    def center_offset(self, time_offset_s: float, exposure_seconds: float | None, state: ExposureState | None) -> tuple[float, float]: ...
    def support_bounds(
        self,
        bounds_xyxy: Sequence[float],
        state: ExposureState | None,
        *,
        exposure_seconds: float | None = None,
        row_time_interval_s: tuple[float, float] | None = None,
        tail_sigma: float = 4.0,
    ) -> tuple[float, float, float, float]: ...


class NoExposure:
    model_id = "exposure-none-v1"

    def parameter_schema(self, reference_displacement_px: float = 1.0) -> tuple[ParameterSpec, ...]:
        return ()

    def center_offset(self, time_offset_s: float, exposure_seconds: float | None, state: ExposureState | None) -> tuple[float, float]:
        return (0.0, 0.0)

    def support_bounds(self, bounds_xyxy: Sequence[float], state: ExposureState | None, **_: object) -> tuple[float, float, float, float]:
        bounds = np.asarray(bounds_xyxy, dtype=np.float64)
        if bounds.shape != (4,) or not np.isfinite(bounds).all() or bounds[2] < bounds[0] or bounds[3] < bounds[1]:
            raise ValueError("bounds_xyxy must be four finite ordered coordinates")
        return tuple(map(float, bounds))  # type: ignore[return-value]


class UniformLineExposure:
    """Exact straight center path; displacement is total travel over exposure."""

    model_id = "exposure-line-v1"

    def parameter_schema(self, reference_displacement_px: float = 1.0) -> tuple[ParameterSpec, ...]:
        scale = max(float(reference_displacement_px), 0.1)
        return (ParameterSpec("exposure_dx", "px", None, None, scale, 0.0),
                ParameterSpec("exposure_dy", "px", None, None, scale, 0.0))

    def center_offset(self, time_offset_s: float, exposure_seconds: float | None, state: ExposureState | None) -> tuple[float, float]:
        if state is None:
            raise ValueError("line exposure requires an ExposureState")
        duration = float(exposure_seconds) if exposure_seconds is not None else 0.0
        if not np.isfinite(duration) or duration <= 0:
            raise ValueError("line exposure requires positive exposure_seconds")
        if not np.isfinite(time_offset_s):
            raise ValueError("time_offset_s must be finite")
        return tuple(float(v * float(time_offset_s) / duration) for v in state.displacement_xy_px)

    def sample_center_offsets(
        self,
        sample_count: int,
        exposure_seconds: float,
        state: ExposureState,
        *,
        row_midpoint_offset_s: float = 0.0,
    ) -> np.ndarray:
        if sample_count <= 0:
            raise ValueError("sample_count must be positive")
        if exposure_seconds <= 0 or not np.isfinite(exposure_seconds):
            raise ValueError("exposure_seconds must be finite and positive")
        tau = (np.arange(sample_count, dtype=np.float64) + 0.5) / sample_count - 0.5
        time = float(row_midpoint_offset_s) / float(exposure_seconds) + tau
        return time[:, None] * np.asarray(state.displacement_xy_px, dtype=np.float64)[None, :]

    def support_bounds(
        self,
        bounds_xyxy: Sequence[float],
        state: ExposureState | None,
        *,
        exposure_seconds: float | None = None,
        row_time_interval_s: tuple[float, float] | None = None,
        **_: object,
    ) -> tuple[float, float, float, float]:
        if state is None:
            raise ValueError("line exposure requires an ExposureState")
        duration = float(exposure_seconds) if exposure_seconds is not None else 0.0
        if duration <= 0 or not np.isfinite(duration):
            raise ValueError("line exposure requires positive exposure_seconds")
        lo_t, hi_t = row_time_interval_s if row_time_interval_s is not None else (0.0, 0.0)
        if lo_t > hi_t or not np.isfinite((lo_t, hi_t)).all():
            raise ValueError("row_time_interval_s must be finite and ordered")
        # Include the exposure endpoints around each row midpoint.
        t0, t1 = lo_t / duration - 0.5, hi_t / duration + 0.5
        d = np.asarray(state.displacement_xy_px, dtype=np.float64)
        shifts = np.stack((d * t0, d * t1))
        low, high = shifts.min(axis=0), shifts.max(axis=0)
        bounds = np.asarray(bounds_xyxy, dtype=np.float64)
        if bounds.shape != (4,) or not np.isfinite(bounds).all() or bounds[2] < bounds[0] or bounds[3] < bounds[1]:
            raise ValueError("bounds_xyxy must be four finite ordered coordinates")
        x0, y0, x1, y1 = map(float, bounds)
        return (x0 + low[0], y0 + low[1], x1 + high[0], y1 + high[1])

    @staticmethod
    def covariance_px2(state: ExposureState) -> np.ndarray:
        displacement = np.asarray(state.displacement_xy_px, dtype=np.float64)
        return np.outer(displacement, displacement) / 12.0

    @staticmethod
    def small_nonzero_seed(magnitude_px: float = 0.25, direction_xy: Sequence[float] = (1.0, 0.0)) -> ExposureState:
        magnitude = float(magnitude_px)
        direction = np.asarray(_finite_pair(direction_xy, "direction_xy"), dtype=np.float64)
        length = float(np.linalg.norm(direction))
        if not np.isfinite(magnitude) or magnitude <= 0 or length <= 0:
            raise ValueError("seed magnitude and direction must be positive and nonzero")
        direction /= length
        # Reporting convention only. The optimizer state itself remains signed.
        first = direction[np.flatnonzero(np.abs(direction) > 1e-14)[0]]
        if first < 0:
            direction = -direction
        return ExposureState(tuple(float(magnitude * v) for v in direction))

    @staticmethod
    def seed_from_motion_covariance(covariance_px2: Sequence[Sequence[float]]) -> ExposureState:
        covariance = np.asarray(covariance_px2, dtype=np.float64)
        if covariance.shape != (2, 2) or not np.isfinite(covariance).all():
            raise ValueError("motion covariance must be a finite 2x2 matrix")
        if not np.allclose(covariance, covariance.T, atol=1e-10):
            raise ValueError("motion covariance must be symmetric")
        values, vectors = np.linalg.eigh(covariance)
        if values[0] < -1e-10:
            raise ValueError("motion covariance must be positive semidefinite")
        index = int(np.argmax(values))
        displacement = sqrt(max(0.0, float(values[index])) * 12.0) * vectors[:, index]
        if abs(displacement[0]) > 1e-14:
            sign_anchor = displacement[0]
        else:
            sign_anchor = displacement[1]
        if sign_anchor < 0:
            displacement = -displacement
        return ExposureState(tuple(float(v) for v in displacement))


class GaussianMotionApproximation(UniformLineExposure):
    """Moment-matched Gaussian motion with covariance dd^T/12."""

    model_id = "exposure-gaussian-motion-v1"

    def sample_center_offsets(
        self,
        sample_count: int,
        exposure_seconds: float,
        state: ExposureState,
        *,
        row_midpoint_offset_s: float = 0.0,
    ) -> np.ndarray:
        raise ValueError("Gaussian motion is represented by a covariance, not explicit line-path samples")

    @staticmethod
    def effective_shape_matrix(pre_exposure_shape_matrix_px2: Sequence[Sequence[float]], state: ExposureState) -> np.ndarray:
        shape = np.asarray(pre_exposure_shape_matrix_px2, dtype=np.float64)
        if shape.shape != (2, 2) or not np.isfinite(shape).all():
            raise ValueError("pre-exposure shape matrix must be finite and 2x2")
        if not np.allclose(shape, shape.T, atol=1e-10):
            raise ValueError("pre-exposure shape matrix must be symmetric")
        if np.linalg.eigvalsh(shape)[0] <= 0:
            raise ValueError("pre-exposure shape matrix must be positive definite")
        displacement = np.asarray(state.displacement_xy_px, dtype=np.float64)
        # For an isolated uniform disk, converting the summed covariance back
        # to an ellipse shape matrix gives S_eff = S + dd^T/3.
        return shape + np.outer(displacement, displacement) / 3.0

    def center_offset(self, time_offset_s: float, exposure_seconds: float | None, state: ExposureState | None) -> tuple[float, float]:
        # The Gaussian operator broadens around the exposure center. It does not
        # assign a deterministic point on the path to each pixel query.
        return (0.0, 0.0)

    def support_bounds(
        self,
        bounds_xyxy: Sequence[float],
        state: ExposureState | None,
        *,
        tail_sigma: float = 4.0,
        **_: object,
    ) -> tuple[float, float, float, float]:
        if state is None:
            raise ValueError("Gaussian motion requires an ExposureState")
        sigma_limit = float(tail_sigma)
        if not np.isfinite(sigma_limit) or sigma_limit <= 0:
            raise ValueError("tail_sigma must be finite and positive")
        covariance = self.covariance_px2(state)
        extent = sigma_limit * np.sqrt(np.maximum(np.diag(covariance), 0.0))
        bounds = np.asarray(bounds_xyxy, dtype=np.float64)
        if bounds.shape != (4,) or not np.isfinite(bounds).all() or bounds[2] < bounds[0] or bounds[3] < bounds[1]:
            raise ValueError("bounds_xyxy must be four finite ordered coordinates")
        x0, y0, x1, y1 = map(float, bounds)
        # Gaussian support is infinite; this is a documented N-sigma truncation.
        return (x0 - extent[0], y0 - extent[1], x1 + extent[0], y1 + extent[1])


def exposure_provider(model_id: str) -> ExposureProvider:
    if model_id == "exposure-none-v1":
        return NoExposure()
    if model_id == "exposure-line-v1":
        return UniformLineExposure()
    if model_id == "exposure-gaussian-motion-v1":
        return GaussianMotionApproximation()
    raise ValueError(f"unknown exposure id {model_id!r}")


def validate_model_combination(geometry_id: str, exposure_id: str) -> None:
    """Reject explicit motion on top of a shape that already absorbs motion."""
    if geometry_id not in GEOMETRY_IDS:
        raise ValueError(f"unknown geometry id {geometry_id!r}")
    if exposure_id not in EXPOSURE_IDS:
        raise ValueError(f"unknown exposure id {exposure_id!r}")
    if geometry_id == "affine-effective-v1" and exposure_id != "exposure-none-v1":
        raise ValueError("affine-effective-v1 already absorbs apparent motion; do not add an explicit exposure model")
    if geometry_id == "perspective-sphere-v1" and exposure_id != "exposure-none-v1":
        raise ValueError("perspective-sphere-v1 is static; 3D exposure motion needs a separate velocity model")


def finite_difference_canonical_jacobian(
    provider: GeometryProvider,
    point_xy: Sequence[float],
    state: ShapeState,
    *,
    relative_step: float = 1e-5,
) -> np.ndarray:
    """Numerical reference Jacobian of canonical coordinates, not disk coverage.

    The hard support indicator has no classical derivative at the limb. This
    helper differentiates only the smooth inverse-coordinate map.
    """
    step_scale = float(relative_step)
    if not np.isfinite(step_scale) or step_scale <= 0:
        raise ValueError("relative_step must be finite and positive")
    parameters = provider.parameters_from_state(state)
    schema = provider.parameter_schema(state.radius_px)
    jacobian = np.empty((2, len(parameters)), dtype=np.float64)
    for index, spec in enumerate(schema):
        step = step_scale * spec.scale
        plus, minus = parameters.copy(), parameters.copy()
        value = parameters[index]
        can_minus = spec.lower is None or value - step >= spec.lower
        can_plus = spec.upper is None or value + step <= spec.upper
        if can_minus and can_plus:
            plus[index] += step
            minus[index] -= step
            qp = provider.evaluate_canonical(point_xy, 0.0, provider.state_from_parameters(plus), basis_ids=()).canonical_xy
            qm = provider.evaluate_canonical(point_xy, 0.0, provider.state_from_parameters(minus), basis_ids=()).canonical_xy
            jacobian[:, index] = (np.asarray(qp) - np.asarray(qm)) / (2.0 * step)
        elif can_plus:
            plus[index] += step
            qp = provider.evaluate_canonical(point_xy, 0.0, provider.state_from_parameters(plus), basis_ids=()).canonical_xy
            q0 = provider.evaluate_canonical(point_xy, 0.0, state, basis_ids=()).canonical_xy
            jacobian[:, index] = (np.asarray(qp) - np.asarray(q0)) / step
        elif can_minus:
            minus[index] -= step
            q0 = provider.evaluate_canonical(point_xy, 0.0, state, basis_ids=()).canonical_xy
            qm = provider.evaluate_canonical(point_xy, 0.0, provider.state_from_parameters(minus), basis_ids=()).canonical_xy
            jacobian[:, index] = (np.asarray(q0) - np.asarray(qm)) / step
        else:
            raise ValueError(f"cannot perturb parameter {spec.name} within its bounds")
    return jacobian


@dataclass(frozen=True)
class TimingResult:
    status: str
    time_seconds: float | None
    source_xy: tuple[float, float] | None
    reason: str | None = None


@dataclass(frozen=True)
class RollingShutterTiming:
    """Explicit first-to-last source-sensor scan timing.

    ``scan_axis_source_xy`` points from the first read source row/column toward
    the last. ``scan_start_coordinate_px`` is its dot-product coordinate at the
    first read row/column. ``reference_fraction`` defaults to the center row.
    Output-to-source coordinate mapping is supplied by the calibration adapter;
    a nominal frame rate is never used to infer readout timing.
    """

    scan_axis_source_xy: tuple[float, float] | None = None
    scan_start_coordinate_px: float | None = None
    scan_extent_px: float | None = None
    scan_duration_seconds: float | None = None
    reference_fraction: float = 0.5
    reference_time_seconds: float = 0.0
    unavailable_reason: str | None = None

    def __post_init__(self) -> None:
        if self.unavailable_reason is not None:
            return
        if self.scan_axis_source_xy is None or self.scan_start_coordinate_px is None:
            raise ValueError("available rolling-shutter timing requires a source scan axis and origin")
        axis = np.asarray(_finite_pair(self.scan_axis_source_xy, "scan_axis_source_xy"), dtype=np.float64)
        length = float(np.linalg.norm(axis))
        if length <= 0:
            raise ValueError("scan_axis_source_xy must be nonzero")
        axis /= length
        object.__setattr__(self, "scan_axis_source_xy", tuple(float(v) for v in axis))
        extent = float(self.scan_extent_px) if self.scan_extent_px is not None else 0.0
        duration = float(self.scan_duration_seconds) if self.scan_duration_seconds is not None else -1.0
        fraction = float(self.reference_fraction)
        reference_time = float(self.reference_time_seconds)
        start = float(self.scan_start_coordinate_px)
        if not np.isfinite((extent, duration, fraction, reference_time, start)).all() or extent <= 1 or duration < 0:
            raise ValueError("scan extent must exceed one pixel; duration and reference values must be finite and nonnegative")
        if not 0.0 <= fraction <= 1.0:
            raise ValueError("reference_fraction must lie in [0, 1]")

    @classmethod
    def unavailable(cls, reason: str = "rolling-shutter timing unavailable") -> "RollingShutterTiming":
        return cls(unavailable_reason=str(reason))

    @property
    def available(self) -> bool:
        return self.unavailable_reason is None

    @property
    def center_timestamp_convention(self) -> str:
        return "midpoint of exposure at reference scan coordinate" if self.available else "unavailable"

    def source_time_gradient(self) -> np.ndarray | None:
        if not self.available:
            return None
        return (np.asarray(self.scan_axis_source_xy, dtype=np.float64)
                * float(self.scan_duration_seconds) / (float(self.scan_extent_px) - 1.0))

    def output_time_gradient(self, source_from_output_jacobian: Sequence[Sequence[float]]) -> np.ndarray | None:
        """Map source timing gradient through a local rectification Jacobian."""
        gradient = self.source_time_gradient()
        if gradient is None:
            return None
        jacobian = np.asarray(source_from_output_jacobian, dtype=np.float64)
        if jacobian.shape != (2, 2) or not np.isfinite(jacobian).all():
            raise ValueError("source_from_output_jacobian must be finite and 2x2")
        return jacobian.T @ gradient

    def sample_time(
        self,
        output_xy: Sequence[float],
        *,
        source_xy: Sequence[float] | None = None,
        output_to_source: Callable[[tuple[float, float]], Sequence[float]] | None = None,
        exposure_sample_offset_s: float = 0.0,
    ) -> TimingResult:
        """Return one subpixel's exposure time using its source-sensor coordinate."""
        if not self.available:
            return TimingResult("unavailable", None, None, self.unavailable_reason)
        output = _finite_pair(output_xy, "output_xy")
        if source_xy is None and output_to_source is not None:
            source_xy = output_to_source(output)
        if source_xy is None:
            return TimingResult("unavailable", None, None,
                                "source coordinate mapping is required for rolling-shutter timing")
        source = _finite_pair(source_xy, "source_xy")
        axis = np.asarray(self.scan_axis_source_xy, dtype=np.float64)
        scalar = float(axis @ np.asarray(source))
        fraction = (scalar - float(self.scan_start_coordinate_px)) / (float(self.scan_extent_px) - 1.0)
        if fraction < -1e-9 or fraction > 1.0 + 1e-9:
            return TimingResult("invalid", None, source, "source coordinate lies outside the timed scan")
        fraction = min(1.0, max(0.0, fraction))
        exposure_offset = float(exposure_sample_offset_s)
        if not np.isfinite(exposure_offset):
            return TimingResult("invalid", None, source, "exposure sample offset must be finite")
        row_offset = (fraction - float(self.reference_fraction)) * float(self.scan_duration_seconds)
        timestamp = float(self.reference_time_seconds) + row_offset + exposure_offset
        return TimingResult("available", timestamp, source)


def local_inverse_warp_matrix(
    velocity_px_per_s: Sequence[float],
    time_gradient_s_per_px: Sequence[float],
    *,
    minimum_abs_determinant: float = 1e-6,
    maximum_condition_number: float = 1e8,
) -> np.ndarray:
    """Return W^-1 = I - v grad(t_mid)^T, rejecting near-singular mappings."""
    velocity = np.asarray(_finite_pair(velocity_px_per_s, "velocity_px_per_s"), dtype=np.float64)
    gradient = np.asarray(_finite_pair(time_gradient_s_per_px, "time_gradient_s_per_px"), dtype=np.float64)
    inverse = np.eye(2) - np.outer(velocity, gradient)
    determinant = float(np.linalg.det(inverse))
    condition = float(np.linalg.cond(inverse))
    if (not np.isfinite(inverse).all() or abs(determinant) < minimum_abs_determinant
            or not np.isfinite(condition) or condition > maximum_condition_number):
        raise ValueError("rolling-shutter local inverse is singular or ill-conditioned")
    return inverse


def local_inverse_warp_point(
    point_xy: Sequence[float],
    anchor_xy: Sequence[float],
    velocity_px_per_s: Sequence[float],
    anchor_midpoint_time_s: float,
    reference_time_s: float,
    time_gradient_s_per_px: Sequence[float],
) -> tuple[float, float]:
    """Undo a local first-order row-time warp around one observed anchor point."""
    point = np.asarray(_finite_pair(point_xy, "point_xy"), dtype=np.float64)
    anchor = np.asarray(_finite_pair(anchor_xy, "anchor_xy"), dtype=np.float64)
    velocity = np.asarray(_finite_pair(velocity_px_per_s, "velocity_px_per_s"), dtype=np.float64)
    gradient = np.asarray(_finite_pair(time_gradient_s_per_px, "time_gradient_s_per_px"), dtype=np.float64)
    local_inverse_warp_matrix(velocity, gradient)  # singularity guard
    anchor_time = float(anchor_midpoint_time_s)
    reference_time = float(reference_time_s)
    if not np.isfinite((anchor_time, reference_time)).all():
        raise ValueError("rolling-shutter times must be finite")
    row_time = anchor_time + float(gradient @ (point - anchor))
    corrected = point - velocity * (row_time - reference_time)
    return (float(corrected[0]), float(corrected[1]))


__all__ = [
    "AffineDiskGeometry", "BASIS_IDS", "CanonicalEvaluation", "CircularDiskGeometry",
    "EllipseMetrics", "ExposureState", "GaussianMotionApproximation", "GEOMETRY_IDS",
    "GeometryProvider", "NoExposure", "ParameterSpec", "PerspectiveSphereGeometry",
    "PerspectiveSphereState", "RollingShutterTiming",
    "ShapeState", "TimingResult", "UniformLineExposure", "affine_inverse_map_matrix",
    "affine_map_matrix", "ellipse_metrics", "exposure_provider", "finite_difference_canonical_jacobian",
    "geometry_provider", "local_inverse_warp_matrix", "local_inverse_warp_point",
    "spherical_harmonic_basis", "spherical_harmonic_basis_from_normal", "validate_model_combination",
]
