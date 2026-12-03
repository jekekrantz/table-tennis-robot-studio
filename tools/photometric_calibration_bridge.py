"""Immutable calibration providers and an adapter for monitor calibration exports.

This module is deliberately downstream of the standalone calibration tools. It
does not fit calibration parameters. Exported values retain their source status,
coordinate/radiometric conventions, and provenance so a renderer must opt into
provisional or approximate behavior explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import json
import math
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence

import numpy as np

from tools.photometric_refinement_contract import (
    CameraProfile as SharedCameraProfile,
    ComponentRef,
    ImageEncoding,
    PROFILE_SCHEMA as SHARED_PROFILE_SCHEMA,
)

# Public CameraProfile is the repository's shared contract type. The adapter
# returns a CalibrationProfileBundle carrying that ref object plus providers.
CameraProfile = SharedCameraProfile


PROFILE_SCHEMA = SHARED_PROFILE_SCHEMA
PROFILE_BUNDLE_SCHEMA = "photometric-calibration-bundle/v1"
CALIBRATION_SCHEMA = "monitor-camera-calibration/v1"
RENDERER_INDEX_SCHEMA = "monitor-camera-renderer-models/v1"
_VALID_STATUSES = {"absent", "provisional", "validated", "unsupported", "mock"}


class CalibrationBridgeError(ValueError):
    """Base error for invalid profile data or incompatible calibration use."""


class UnsupportedSchemaError(CalibrationBridgeError):
    """Raised when strict profile construction is requested for an unknown schema."""


class OutOfDomainError(CalibrationBridgeError):
    """Raised when a response curve is evaluated outside its declared support."""


class ComponentStatus(str, Enum):
    ABSENT = "absent"
    PROVISIONAL = "provisional"
    VALIDATED = "validated"
    UNSUPPORTED = "unsupported"
    MOCK = "mock"


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def _tuple_matrix(value: Any, shape: tuple[int, int], name: str) -> tuple[tuple[float, ...], ...]:
    array = np.asarray(value, dtype=np.float64)
    if array.shape != shape or not np.isfinite(array).all():
        raise CalibrationBridgeError(f"{name} must be a finite {shape[0]}x{shape[1]} matrix.")
    return tuple(tuple(float(x) for x in row) for row in array)


def _finite_number(value: Any, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool):
        raise CalibrationBridgeError(f"{name} must be a finite number.")
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0):
        qualifier = "positive and " if positive else ""
        raise CalibrationBridgeError(f"{name} must be {qualifier}finite.")
    return number


def _domain_pair(value: Sequence[float], name: str) -> tuple[float, float]:
    if len(value) != 2:
        raise CalibrationBridgeError(f"{name} must contain two endpoints.")
    lower, upper = (_finite_number(value[0], name), _finite_number(value[1], name))
    if not lower < upper:
        raise CalibrationBridgeError(f"{name} must be increasing.")
    return lower, upper


def _status(value: Any, *, default: str = "absent") -> ComponentStatus:
    text = str(value or default).lower()
    aliases = {
        "estimated": "provisional",
        "metadata-derived-provisional": "provisional",
        "pending": "absent",
        "unavailable": "absent",
        "separate-profiles": "unsupported",
    }
    text = aliases.get(text, text)
    return ComponentStatus(text if text in _VALID_STATUSES else "unsupported")


@dataclass(frozen=True)
class ComponentRecord:
    name: str
    status: ComponentStatus
    source: str
    source_pointer: str | None = None
    units: str | None = None
    coordinate_domain: str | None = None
    radiometric_domain: str | None = None
    mode: str | None = None
    processing_profile_id: str | None = None
    validity: str | None = None
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResponseValue:
    value: float
    valid: bool
    clipped: bool = False
    extrapolated: bool = False
    status: str = "ok"


class ResponseProvider(Protocol):
    record: ComponentRecord
    channel: str
    color_space: str
    linear_domain: tuple[float, float]
    code_domain: tuple[float, float]
    black_level: float
    monotonicity: str

    def encode(self, relative_linear: float, *, outside: str = "error") -> ResponseValue: ...
    def decode(self, code: float, *, outside: str = "error") -> ResponseValue: ...
    def derivative_encode(self, relative_linear: float, *, outside: str = "error") -> ResponseValue: ...


@dataclass(frozen=True)
class ResponseCurve:
    """Scalar response curve whose external code values are normalized to [0,1]."""

    record: ComponentRecord
    kind: str
    channel: str
    color_space: str
    linear_samples: tuple[float, ...]
    code_samples: tuple[float, ...]
    linear_domain: tuple[float, float]
    code_domain: tuple[float, float]
    black_level: float
    gamma: float | None = None
    gain: float | None = None
    inverse_code_samples: tuple[float, ...] | None = None
    inverse_linear_samples: tuple[float, ...] | None = None
    extrapolation_allowed: bool = True
    monotonicity: str = "strictly-increasing"

    @classmethod
    def identity(cls, record: ComponentRecord, *, channel: str = "Y", color_space: str = "normalized-luma-code") -> "ResponseCurve":
        return cls(record, "identity", channel, color_space, (0.0, 1.0), (0.0, 1.0),
                   (0.0, 1.0), (0.0, 1.0), 0.0, 1.0, 1.0)

    @classmethod
    def power_law_offset(
        cls, record: ComponentRecord, *, gamma: float, black_level: float,
        gain: float = 1.0, channel: str = "Y", color_space: str = "normalized-luma-code",
    ) -> "ResponseCurve":
        gamma = _finite_number(gamma, "response gamma", positive=True)
        black_level = _finite_number(black_level, "response black level")
        gain = _finite_number(gain, "response gain", positive=True)
        if black_level < 0 or black_level + gain > 1:
            raise CalibrationBridgeError("Power-law response output must stay within normalized code [0,1].")
        xs = tuple(i / 256 for i in range(257))
        ys = tuple(black_level + gain * (x ** gamma) for x in xs)
        return cls(record, "power-law-offset", channel, color_space, xs, ys, (0.0, 1.0),
                   (black_level, black_level + gain), black_level, gamma, gain)

    @classmethod
    def lut(
        cls, record: ComponentRecord, *, linear_samples: Sequence[float], code_samples: Sequence[float],
        channel: str = "Y", color_space: str = "normalized-luma-code",
        linear_domain: Sequence[float] | None = None, code_domain: Sequence[float] | None = None,
        black_level: float | None = None, inverse_samples: Sequence[float] | None = None,
        inverse_code_axis: Sequence[float] | None = None, inverse_tolerance: float = 2e-3,
        allow_extrapolation: bool = False,
    ) -> "ResponseCurve":
        xs = tuple(_finite_number(x, "LUT linear sample") for x in linear_samples)
        ys = tuple(_finite_number(y, "LUT code sample") for y in code_samples)
        if len(xs) < 2 or len(xs) != len(ys):
            raise CalibrationBridgeError("Response LUT axes must have the same length of at least two.")
        if any(b <= a for a, b in zip(xs, xs[1:])) or any(b <= a for a, b in zip(ys, ys[1:])):
            raise CalibrationBridgeError("Response LUT axes and values must be strictly increasing.")
        if xs[0] < 0 or xs[-1] > 1 or ys[0] < 0 or ys[-1] > 1:
            raise CalibrationBridgeError("Normalized response LUT values must stay within [0,1].")
        x_domain = _domain_pair((xs[0], xs[-1]) if linear_domain is None else linear_domain,
                                "response linear domain")
        y_domain = _domain_pair((ys[0], ys[-1]) if code_domain is None else code_domain,
                                "response code domain")
        if x_domain[0] < xs[0] or x_domain[1] > xs[-1] or y_domain[0] < ys[0] or y_domain[1] > ys[-1]:
            raise CalibrationBridgeError("Declared LUT support must be contained in the sampled axes.")
        inverse_axis: tuple[float, ...] | None = None
        inverse_values: tuple[float, ...] | None = None
        if inverse_samples is not None:
            ix = tuple(_finite_number(x, "inverse LUT sample") for x in inverse_samples)
            inverse_axis_source = () if inverse_code_axis is None else inverse_code_axis
            ia = tuple(_finite_number(x, "inverse LUT code axis") for x in inverse_axis_source)
            if len(ix) < 2 or len(ix) != len(ia) or any(b <= a for a, b in zip(ia, ia[1:])):
                raise CalibrationBridgeError("Inverse LUT samples need a matching increasing code axis.")
            if ia[0] > y_domain[0] or ia[-1] < y_domain[1]:
                raise CalibrationBridgeError("Inverse LUT axis must cover the declared code support.")
            if any(b < a for a, b in zip(ix, ix[1:])):
                raise CalibrationBridgeError("Inverse LUT values must be monotone non-decreasing.")
            if ix[0] < x_domain[0] or ix[-1] > x_domain[1]:
                raise CalibrationBridgeError("Inverse LUT values must remain in the declared linear domain.")
            for x, y in zip(xs, ys):
                if y_domain[0] - 1e-12 <= y <= y_domain[1] + 1e-12:
                    decoded = float(np.interp(y, ia, ix))
                    if abs(decoded - x) > inverse_tolerance:
                        raise CalibrationBridgeError("Forward and inverse response LUTs are inconsistent.")
            inverse_axis, inverse_values = ia, ix
        resolved_black_level = ys[0] if black_level is None else _finite_number(black_level, "response black level")
        if not 0.0 <= resolved_black_level <= 1.0:
            raise CalibrationBridgeError("Normalized response black level must be within [0,1].")
        return cls(record, "lut", channel, color_space, xs, ys, x_domain, y_domain,
                   resolved_black_level,
                   inverse_code_samples=inverse_axis, inverse_linear_samples=inverse_values,
                   extrapolation_allowed=bool(allow_extrapolation))

    @staticmethod
    def _resolve(value: float, domain: tuple[float, float], outside: str) -> tuple[float | None, bool, bool]:
        value = _finite_number(value, "response input")
        lo, hi = domain
        if lo <= value <= hi:
            return value, False, False
        if outside == "clip":
            return min(hi, max(lo, value)), True, False
        if outside == "invalid":
            return None, False, False
        if outside == "linear-extrapolate":
            return value, False, True
        if outside != "error":
            raise CalibrationBridgeError(f"Unknown response outside-domain policy: {outside}")
        raise OutOfDomainError(f"Response input {value:g} is outside supported range [{lo:g}, {hi:g}].")

    def _map(self, value: float, x: tuple[float, ...], y: tuple[float, ...], domain: tuple[float, float], outside: str) -> ResponseValue:
        resolved, clipped, extrapolated = self._resolve(value, domain, outside)
        if resolved is None:
            return ResponseValue(math.nan, False, status="outside-domain")
        result = float(np.interp(resolved, x, y))
        if extrapolated:
            if resolved < x[0]:
                slope = (y[1] - y[0]) / (x[1] - x[0])
                result = y[0] + (resolved - x[0]) * slope
            else:
                slope = (y[-1] - y[-2]) / (x[-1] - x[-2])
                result = y[-1] + (resolved - x[-1]) * slope
        return ResponseValue(result, True, clipped, extrapolated,
                             "clipped" if clipped else "extrapolated" if extrapolated else "ok")

    def encode(self, relative_linear: float, *, outside: str = "error") -> ResponseValue:
        if outside == "linear-extrapolate" and not self.extrapolation_allowed:
            raise OutOfDomainError("Response LUT extrapolation is unsupported by this profile.")
        if self.kind == "identity":
            return self._map(relative_linear, (0.0, 1.0), (0.0, 1.0), self.linear_domain, outside)
        if self.kind == "power-law-offset" and self.gamma is not None and self.gain is not None:
            x, clipped, extrapolated = self._resolve(relative_linear, self.linear_domain, outside)
            if x is None:
                return ResponseValue(math.nan, False, status="outside-domain")
            return ResponseValue(self.black_level + self.gain * x**self.gamma, True, clipped, extrapolated,
                                 "clipped" if clipped else "extrapolated" if extrapolated else "ok")
        return self._map(relative_linear, self.linear_samples, self.code_samples, self.linear_domain, outside)

    def decode(self, code: float, *, outside: str = "error") -> ResponseValue:
        if outside == "linear-extrapolate" and not self.extrapolation_allowed:
            raise OutOfDomainError("Response LUT extrapolation is unsupported by this profile.")
        if self.inverse_code_samples is not None and self.inverse_linear_samples is not None:
            return self._map(code, self.inverse_code_samples, self.inverse_linear_samples,
                             self.code_domain, outside)
        return self._map(code, self.code_samples, self.linear_samples, self.code_domain, outside)

    def derivative_encode(self, relative_linear: float, *, outside: str = "error") -> ResponseValue:
        x, clipped, extrapolated = self._resolve(relative_linear, self.linear_domain, outside)
        if x is None:
            return ResponseValue(math.nan, False, status="outside-domain")
        if self.kind == "power-law-offset" and self.gamma is not None and self.gain is not None:
            if x == 0 and self.gamma < 1:
                return ResponseValue(math.inf, False, clipped, extrapolated, "singular-derivative")
            derivative = self.gain * self.gamma * (x ** (self.gamma - 1))
        else:
            index = min(len(self.linear_samples) - 2,
                        max(0, int(np.searchsorted(self.linear_samples, x, side="right") - 1)))
            derivative = ((self.code_samples[index + 1] - self.code_samples[index]) /
                          (self.linear_samples[index + 1] - self.linear_samples[index]))
        return ResponseValue(float(derivative), math.isfinite(derivative), clipped, extrapolated,
                             "clipped" if clipped else "extrapolated" if extrapolated else "ok")


@dataclass(frozen=True)
class GeometryProvider:
    record: ComponentRecord
    image_size: tuple[int, int]
    coordinate_domain: str
    camera_matrix: tuple[tuple[float, ...], ...] | None
    distortion: tuple[float, ...]
    native_to_rectified: tuple[tuple[float, ...], ...] | None = None
    source_row_lookup: tuple[tuple[float, ...], ...] | None = None
    source_coordinate_map: tuple[tuple[tuple[float, float], ...], ...] | None = None
    source_map_origin_xy: tuple[int, int] = (0, 0)
    source_map_domain: str | None = None
    crop_id: str | None = None
    stabilization_id: str | None = None
    rectification_id: str | None = None
    ray_units: str = "unitless"

    def __post_init__(self) -> None:
        if self.coordinate_domain not in ("native", "rectified"):
            raise CalibrationBridgeError("Geometry coordinate_domain must be native or rectified.")
        if (len(self.image_size) != 2 or any(isinstance(v, bool) or int(v) != float(v) or int(v) <= 0
                                             for v in self.image_size)):
            raise CalibrationBridgeError("Geometry image_size must be positive integer [width,height].")
        object.__setattr__(self, "image_size", tuple(int(v) for v in self.image_size))
        object.__setattr__(self, "distortion", tuple(_finite_number(v, "distortion coefficient")
                                                       for v in self.distortion))
        if self.camera_matrix is not None:
            camera_matrix = _tuple_matrix(self.camera_matrix, (3, 3), "cameraMatrix")
            if (camera_matrix[0][0] <= 0 or camera_matrix[1][1] <= 0 or
                    abs(float(np.linalg.det(np.asarray(camera_matrix)))) < 1e-12):
                raise CalibrationBridgeError("cameraMatrix must be invertible with positive focal lengths.")
            object.__setattr__(self, "camera_matrix", camera_matrix)
        if self.native_to_rectified is not None:
            transform = _tuple_matrix(self.native_to_rectified, (3, 3), "nativeToRectified")
            if abs(float(np.linalg.det(np.asarray(transform)))) < 1e-12:
                raise CalibrationBridgeError("nativeToRectified must be invertible.")
            object.__setattr__(self, "native_to_rectified", transform)
        if self.source_map_domain is not None and self.source_map_domain not in ("native", "rectified"):
            raise CalibrationBridgeError("Source-row map domain must be native or rectified.")
        if self.source_row_lookup is not None or self.source_coordinate_map is not None:
            source_map = self.source_row_lookup if self.source_row_lookup is not None else self.source_coordinate_map
            if not source_map or not source_map[0]:
                raise CalibrationBridgeError("Source-coordinate lookup must be a nonempty rectangular grid.")
            width = len(source_map[0])
            if any(len(row) != width for row in source_map):
                raise CalibrationBridgeError("Source-coordinate lookup must be rectangular.")
            if (len(self.source_map_origin_xy) != 2 or
                    any(isinstance(v, bool) or int(v) != float(v) or int(v) < 0 for v in self.source_map_origin_xy)):
                raise CalibrationBridgeError("Source-map origin must be a nonnegative integer [x,y].")
            if (self.source_map_origin_xy[0] + width > self.image_size[0] or
                    self.source_map_origin_xy[1] + len(source_map) > self.image_size[1]):
                raise CalibrationBridgeError("Source-coordinate lookup lies outside its image domain.")
            if self.source_row_lookup is not None:
                rows = tuple(tuple(_finite_number(v, "source row") for v in row)
                             for row in self.source_row_lookup)
                object.__setattr__(self, "source_row_lookup", rows)
            if self.source_coordinate_map is not None:
                coordinates = tuple(tuple(tuple(_finite_number(v, "source coordinate") for v in point)
                                           for point in row) for row in self.source_coordinate_map)
                if any(len(point) != 2 for row in coordinates for point in row):
                    raise CalibrationBridgeError("Source-coordinate map entries must be [x,y] pairs.")
                object.__setattr__(self, "source_coordinate_map", coordinates)

    def map_point(self, x: float, y: float, *, from_domain: str, to_domain: str) -> tuple[float, float]:
        x, y = _finite_number(x, "pixel x"), _finite_number(y, "pixel y")
        if from_domain not in ("native", "rectified") or to_domain not in ("native", "rectified"):
            raise CalibrationBridgeError(f"Unsupported coordinate domains {from_domain!r} and {to_domain!r}.")
        if from_domain == to_domain:
            return x, y
        if self.native_to_rectified is None:
            raise CalibrationBridgeError(f"No mapping is available from {from_domain} to {to_domain}.")
        matrix = np.asarray(self.native_to_rectified, dtype=np.float64)
        if from_domain == "native" and to_domain == "rectified":
            transform = matrix
        elif from_domain == "rectified" and to_domain == "native":
            transform = np.linalg.inv(matrix)
        else:
            raise CalibrationBridgeError(f"Unsupported coordinate conversion {from_domain} -> {to_domain}.")
        point = transform @ np.asarray([x, y, 1.0])
        if abs(point[2]) < 1e-12:
            raise CalibrationBridgeError("Coordinate mapping sent the pixel to infinity.")
        return float(point[0] / point[2]), float(point[1] / point[2])

    def source_row_at(self, x: float, y: float, *, coordinate_domain: str) -> float:
        if self.source_row_lookup is not None or self.source_coordinate_map is not None:
            source_map = self.source_row_lookup if self.source_row_lookup is not None else self.source_coordinate_map
            map_domain = self.source_map_domain or self.coordinate_domain
            if coordinate_domain != map_domain:
                x, y = self.map_point(x, y, from_domain=coordinate_domain, to_domain=map_domain)
            height, width = len(source_map), len(source_map[0])
            gx, gy = x - self.source_map_origin_xy[0], y - self.source_map_origin_xy[1]
            if not (0 <= gx <= width - 1 and 0 <= gy <= height - 1):
                raise CalibrationBridgeError("Pixel is outside the source-row lookup map.")
            x0, y0 = int(math.floor(gx)), int(math.floor(gy))
            x1, y1 = min(x0 + 1, width - 1), min(y0 + 1, height - 1)
            wx, wy = gx - x0, gy - y0
            sample = (lambda row, col: self.source_row_lookup[row][col]
                      if self.source_row_lookup is not None else self.source_coordinate_map[row][col][1])
            return float((1 - wy) * ((1 - wx) * sample(y0, x0) + wx * sample(y0, x1)) +
                         wy * ((1 - wx) * sample(y1, x0) + wx * sample(y1, x1)))
        raise CalibrationBridgeError(
            "Source sensor row is unavailable without an explicit source-row lookup or sampling map.")

    def camera_ray(self, x: float, y: float, *, coordinate_domain: str | None = None) -> tuple[float, float, float]:
        if self.camera_matrix is None:
            raise CalibrationBridgeError("Camera intrinsics are unavailable.")
        requested_domain = coordinate_domain or self.coordinate_domain
        if requested_domain != self.coordinate_domain:
            x, y = self.map_point(x, y, from_domain=requested_domain, to_domain=self.coordinate_domain)
        width, height = self.image_size
        if not (-0.5 <= x <= width - 0.5 and -0.5 <= y <= height - 0.5):
            raise CalibrationBridgeError("Camera ray pixel lies outside the calibrated image domain.")
        intrinsic = np.asarray(self.camera_matrix, dtype=np.float64)
        distorted = np.linalg.inv(intrinsic) @ np.asarray([x, y, 1.0], dtype=np.float64)
        xd, yd = float(distorted[0] / distorted[2]), float(distorted[1] / distorted[2])
        try:
            import cv2
        except ImportError:
            cv2 = None
        if cv2 is not None:
            points = np.asarray([[[x, y]]], dtype=np.float64)
            distortion = np.asarray(self.distortion, dtype=np.float64)
            if not distortion.size:
                distortion = np.zeros(5, dtype=np.float64)
            normalized = cv2.undistortPoints(points, intrinsic,
                                             distortion)
            nx, ny = map(float, normalized.reshape(2))
        else:
            # OpenCV's common 4/5/8 coefficient pinhole model, inverted by
            # fixed-point iteration. More exotic thin-prism/tilt terms require
            # OpenCV and are rejected instead of approximated silently.
            coefficients = list(self.distortion)
            if len(coefficients) not in (0, 4, 5, 8):
                raise CalibrationBridgeError("This distortion model needs OpenCV for camera-ray inversion.")
            coefficients += [0.0] * (8 - len(coefficients))
            k1, k2, p1, p2, k3, k4, k5, k6 = coefficients
            nx, ny = xd, yd
            for _ in range(20):
                r2 = nx * nx + ny * ny
                r4, r6 = r2 * r2, r2 * r2 * r2
                numerator = 1 + k1 * r2 + k2 * r4 + k3 * r6
                denominator = 1 + k4 * r2 + k5 * r4 + k6 * r6
                radial = numerator / denominator
                if abs(radial) < 1e-12:
                    raise CalibrationBridgeError("Distortion inversion reached a singular radial factor.")
                delta_x = 2 * p1 * nx * ny + p2 * (r2 + 2 * nx * nx)
                delta_y = p1 * (r2 + 2 * ny * ny) + 2 * p2 * nx * ny
                next_x, next_y = (xd - delta_x) / radial, (yd - delta_y) / radial
                if max(abs(next_x - nx), abs(next_y - ny)) < 1e-14:
                    nx, ny = next_x, next_y
                    break
                nx, ny = next_x, next_y
        ray = np.asarray([nx, ny, 1.0], dtype=np.float64)
        ray /= np.linalg.norm(ray)
        return tuple(float(value) for value in ray)


class PsfProvider(Protocol):
    record: ComponentRecord
    covariance: tuple[tuple[float, float], tuple[float, float]]
    coordinate_domain: str
    radiometric_domain: str
    pixel_area_integration: bool | None
    included_components: tuple[str, ...]

    def query_covariance(self, *, coordinate_domain: str, radiometric_domain: str) -> tuple[tuple[float, float], tuple[float, float]]: ...
    def kernel(self, *, sampling_policy: str | None = None) -> tuple[tuple[float, ...], ...]: ...


@dataclass(frozen=True)
class GaussianPsf:
    record: ComponentRecord
    covariance: tuple[tuple[float, float], tuple[float, float]]
    coordinate_domain: str
    radiometric_domain: str
    pixel_area_integration: bool | None
    included_components: tuple[str, ...] = ()
    identity: bool = False
    truncation_sigma: float = 3.0
    sampling_convention: str = "point-sampled"

    def __post_init__(self) -> None:
        cov = np.asarray(self.covariance, dtype=np.float64)
        if cov.shape != (2, 2) or not np.isfinite(cov).all() or not np.allclose(cov, cov.T, atol=1e-12):
            raise CalibrationBridgeError("PSF covariance must be finite, symmetric and 2x2.")
        eigenvalues = np.linalg.eigvalsh(cov)
        if self.identity:
            if not np.allclose(cov, np.zeros((2, 2)), atol=1e-12):
                raise CalibrationBridgeError("Identity PSF must have zero covariance.")
        elif np.min(eigenvalues) <= 0:
            raise CalibrationBridgeError("Gaussian PSF covariance must be positive definite.")
        if self.truncation_sigma <= 0:
            raise CalibrationBridgeError("PSF truncation radius must be positive.")

    def query_covariance(self, *, coordinate_domain: str, radiometric_domain: str) -> tuple[tuple[float, float], tuple[float, float]]:
        if coordinate_domain != self.coordinate_domain:
            raise CalibrationBridgeError(f"PSF is calibrated in {self.coordinate_domain}, not {coordinate_domain}.")
        if radiometric_domain != self.radiometric_domain:
            raise CalibrationBridgeError(f"PSF is defined in {self.radiometric_domain}, not {radiometric_domain}.")
        return self.covariance

    def kernel(self, *, sampling_policy: str | None = None) -> tuple[tuple[float, ...], ...]:
        policy = sampling_policy or self.sampling_convention
        if policy == "unspecified":
            raise CalibrationBridgeError("PSF sampling convention is incomplete; select an approximation explicitly.")
        if policy not in ("point-sampled", "pixel-integrated"):
            raise CalibrationBridgeError(f"Unsupported PSF sampling policy: {policy}")
        if self.identity:
            return ((1.0,),)
        cov = np.asarray(self.covariance, dtype=np.float64)
        sigmas = np.sqrt(np.linalg.eigvalsh(cov))
        radius = max(1, int(math.ceil(self.truncation_sigma * float(sigmas[-1]))))
        coordinates = np.arange(-radius, radius + 1, dtype=np.float64)
        xx, yy = np.meshgrid(coordinates, coordinates)
        inverse = np.linalg.inv(cov)
        if policy == "point-sampled":
            points = np.stack((xx, yy), axis=-1)
            exponent = np.einsum("...i,ij,...j->...", points, inverse, points)
            values = np.exp(-0.5 * exponent)
        else:
            # Deterministic 5x5 subpixel quadrature over each unit pixel.
            offsets = (np.arange(5, dtype=np.float64) + 0.5) / 5 - 0.5
            values = np.zeros_like(xx)
            for ox in offsets:
                for oy in offsets:
                    points = np.stack((xx + ox, yy + oy), axis=-1)
                    exponent = np.einsum("...i,ij,...j->...", points, inverse, points)
                    values += np.exp(-0.5 * exponent)
            values /= 25.0
        total = float(values.sum())
        if not math.isfinite(total) or total <= 0:
            raise CalibrationBridgeError("Gaussian PSF kernel could not be normalized.")
        values /= total
        return tuple(tuple(float(x) for x in row) for row in values)


class ShadingProvider(Protocol):
    record: ComponentRecord
    gain_map: tuple[tuple[float, ...], ...]
    coordinate_domain: str
    radiometric_domain: str
    origin_xy: tuple[float, float]
    spacing_xy: tuple[float, float]

    def gain_at(self, x: float, y: float, *, coordinate_domain: str,
                outside: str = "error") -> ResponseValue: ...


@dataclass(frozen=True)
class SpatialGainMap:
    """Immutable spatial gain sampler; renderers choose how its domain applies."""

    record: ComponentRecord
    gain_map: tuple[tuple[float, ...], ...]
    coordinate_domain: str
    radiometric_domain: str
    origin_xy: tuple[float, float] = (0.0, 0.0)
    spacing_xy: tuple[float, float] = (1.0, 1.0)
    normalization: str = "unspecified"
    target: str = "unspecified"

    def __post_init__(self) -> None:
        values = np.asarray(self.gain_map, dtype=np.float64)
        if values.ndim != 2 or min(values.shape, default=0) < 2 or not np.isfinite(values).all() or np.any(values <= 0):
            raise CalibrationBridgeError("Shading gain map must be a finite positive grid at least 2x2.")
        if not all(math.isfinite(v) for v in (*self.origin_xy, *self.spacing_xy)) or min(self.spacing_xy) <= 0:
            raise CalibrationBridgeError("Shading map origin and spacing must be finite; spacing must be positive.")

    def gain_at(self, x: float, y: float, *, coordinate_domain: str,
                outside: str = "error") -> ResponseValue:
        if coordinate_domain != self.coordinate_domain:
            raise CalibrationBridgeError(f"Shading map is defined in {self.coordinate_domain}, not {coordinate_domain}.")
        gx = (float(x) - self.origin_xy[0]) / self.spacing_xy[0]
        gy = (float(y) - self.origin_xy[1]) / self.spacing_xy[1]
        height, width = len(self.gain_map), len(self.gain_map[0])
        clipped = False
        if gx < 0 or gy < 0 or gx > width - 1 or gy > height - 1:
            if outside == "clip":
                gx, gy = min(width - 1, max(0, gx)), min(height - 1, max(0, gy))
                clipped = True
            elif outside == "invalid":
                return ResponseValue(math.nan, False, status="outside-domain")
            elif outside != "error":
                raise CalibrationBridgeError(f"Unknown shading-map outside policy: {outside}")
            else:
                raise OutOfDomainError("Pixel is outside the shading map's sampled support.")
        x0, y0 = int(math.floor(gx)), int(math.floor(gy))
        x1, y1 = min(x0 + 1, width - 1), min(y0 + 1, height - 1)
        wx, wy = gx - x0, gy - y0
        value = ((1 - wy) * ((1 - wx) * self.gain_map[y0][x0] + wx * self.gain_map[y0][x1]) +
                 wy * ((1 - wx) * self.gain_map[y1][x0] + wx * self.gain_map[y1][x1]))
        return ResponseValue(float(value), True, clipped, status="clipped" if clipped else "ok")


@dataclass(frozen=True)
class TimingSample:
    available: bool
    row_offset_s: float | None = None
    exposure_duration_s: float | None = None
    exposure_start_offset_s: float | None = None
    exposure_mid_offset_s: float | None = None
    exposure_end_offset_s: float | None = None
    timestamp_reference: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class CaptureSettings:
    """Immutable mode-level camera settings, kept separate from frame timing.

    Exposure and frame-duration values may be profile summaries. They are not
    treated as per-frame timestamps, exposure offsets, or rolling-shutter maps.
    """

    mode: str
    source_profile_id: str | None
    requested_tracking_exposure_s: float | None
    applied_exposure_s: float | None
    applied_iso: int | None
    frame_duration_s: float | None
    fps_range: tuple[float, float] | None
    measured_sensor_fps: float | None
    high_speed_recording: bool | None
    recording_size_wh: tuple[int, int] | None
    still_size_wh: tuple[int, int] | None
    source_metadata: Mapping[str, Any]
    temporal_metadata: Mapping[str, Any]
    source: str
    scope: str = "mode-level metadata; not a per-frame timing join"
    notes: tuple[str, ...] = ()

    @property
    def nominal_fps(self) -> float | None:
        if self.measured_sensor_fps is not None:
            return self.measured_sensor_fps
        if self.fps_range is not None and self.fps_range[0] == self.fps_range[1]:
            return self.fps_range[0]
        return None


@dataclass(frozen=True)
class TimingProvider:
    record: ComponentRecord
    nominal_fps: float | None
    exposure_duration_s: float | None
    timestamp_reference: str | None
    exposure_offsets_s: tuple[float, float, float] | None
    row_timing_kind: str
    row_offsets_s: tuple[float, ...] | None = None
    row_coordinate_domain: str | None = None
    row_offsets_origin: float = 0.0
    row_offsets_step: float = 1.0

    def at_pixel(self, x: float, y: float, *, coordinate_domain: str, geometry: GeometryProvider | None = None) -> TimingSample:
        row_offset = None
        if self.row_timing_kind == "global":
            row_offset = 0.0
        elif self.row_timing_kind == "row-table" and self.row_offsets_s:
            if coordinate_domain == self.row_coordinate_domain:
                source_row = float(y)
            elif geometry is not None:
                try:
                    source_row = geometry.source_row_at(x, y, coordinate_domain=coordinate_domain)
                except CalibrationBridgeError as error:
                    return TimingSample(False, reason=str(error))
            else:
                return TimingSample(False, reason="No native-to-row coordinate mapping is available.")
            position = (source_row - self.row_offsets_origin) / self.row_offsets_step
            if position < 0 or position > len(self.row_offsets_s) - 1:
                return TimingSample(False, reason="Mapped source row is outside the timing table.")
            lo = int(math.floor(position))
            hi = min(lo + 1, len(self.row_offsets_s) - 1)
            weight = position - lo
            row_offset = (1 - weight) * self.row_offsets_s[lo] + weight * self.row_offsets_s[hi]
        if self.exposure_offsets_s is None:
            return TimingSample(False, row_offset_s=row_offset,
                                exposure_duration_s=self.exposure_duration_s,
                                timestamp_reference=self.timestamp_reference,
                                reason="Exposure start/midpoint/end offsets are unavailable.")
        return TimingSample(True, row_offset, self.exposure_duration_s,
                            *self.exposure_offsets_s, self.timestamp_reference)


@dataclass(frozen=True)
class NoisePrediction:
    residual_location: float
    alpha: float
    beta: float
    status: str
    fallback: str = "none"
    differentiability: str = "unknown"
    input_clipped: bool = False
    units: str = "normalized-code"
    location_reference: str = "unspecified"


class NoiseProvider(Protocol):
    record: ComponentRecord
    feature_stencil: str | None
    gradient_units: str
    feature_border: str
    supported_feature_domain: tuple[tuple[float, float], ...]
    differentiability: str

    def predict(self, expected_code: float, gradient_x: float, gradient_y: float,
                *, feature_stencil: str | None = None) -> NoisePrediction: ...


@dataclass(frozen=True)
class ConstantNoise:
    record: ComponentRecord
    residual_location: float
    alpha: float
    beta: float
    feature_stencil: str | None = None
    gradient_units: str = "normalized-code-per-pixel"
    feature_border: str = "not-used-constant-model"
    differentiability: str = "smooth"
    supported_feature_domain: tuple[tuple[float, float], ...] = ((0.0, 1.0), (-1.0, 1.0), (-1.0, 1.0))

    def __post_init__(self) -> None:
        if not math.isfinite(self.residual_location) or not math.isfinite(self.alpha) or self.alpha <= 0:
            raise CalibrationBridgeError("Constant GGD location/scale must be finite and scale positive.")
        if not math.isfinite(self.beta) or self.beta <= 0:
            raise CalibrationBridgeError("Constant GGD shape must be finite and positive.")

    def predict(self, expected_code: float, gradient_x: float, gradient_y: float,
                *, feature_stencil: str | None = None) -> NoisePrediction:
        values = (expected_code, gradient_x, gradient_y)
        if not all(math.isfinite(float(value)) for value in values):
            raise CalibrationBridgeError("Noise feature inputs must be finite.")
        if self.feature_stencil and feature_stencil != self.feature_stencil:
            raise CalibrationBridgeError("Requested noise feature stencil must explicitly match the provider.")
        return NoisePrediction(self.residual_location, self.alpha, self.beta,
                               self.record.status.value, differentiability=self.differentiability,
                               location_reference="synthetic noise around declared residual location")


@dataclass(frozen=True)
class SmoothConditionalNoise:
    record: ComponentRecord
    location_coefficients: tuple[float, ...]
    log_alpha_coefficients: tuple[float, ...]
    log_beta_coefficients: tuple[float, ...]
    feature_stencil: str | None = None
    gradient_units: str = "normalized-code-per-pixel"
    feature_border: str = "unspecified"
    differentiability: str = "smooth"
    supported_feature_domain: tuple[tuple[float, float], ...] = ((0.0, 1.0), (-1.0, 1.0), (-1.0, 1.0))

    def __post_init__(self) -> None:
        if any(len(row) != 5 for row in (self.location_coefficients, self.log_alpha_coefficients,
                                         self.log_beta_coefficients)):
            raise CalibrationBridgeError("Smooth noise coefficient vectors must have five terms.")
        if not all(math.isfinite(v) for row in (self.location_coefficients, self.log_alpha_coefficients,
                                                self.log_beta_coefficients) for v in row):
            raise CalibrationBridgeError("Smooth noise coefficients must be finite.")

    @staticmethod
    def _features(intensity: float, gx: float, gy: float) -> tuple[float, ...]:
        return (1.0, intensity, gx, gy, gx * gy)

    def predict(self, expected_code: float, gradient_x: float, gradient_y: float,
                *, feature_stencil: str | None = None) -> NoisePrediction:
        values = tuple(float(v) for v in (expected_code, gradient_x, gradient_y))
        if not all(math.isfinite(value) for value in values):
            raise CalibrationBridgeError("Noise feature inputs must be finite.")
        if not 0 <= values[0] <= 1 or any(abs(v) > 1 for v in values[1:]):
            raise CalibrationBridgeError("Smooth-noise features lie outside their normalized domains.")
        if self.feature_stencil and feature_stencil != self.feature_stencil:
            raise CalibrationBridgeError("Requested noise feature stencil must explicitly match the provider.")
        if not self.feature_border or self.feature_border == "unspecified":
            raise CalibrationBridgeError("Conditional-noise provider has no declared border convention.")
        features = self._features(*values)
        dot = lambda coefficients: float(sum(a * b for a, b in zip(features, coefficients)))
        return NoisePrediction(dot(self.location_coefficients), math.exp(dot(self.log_alpha_coefficients)),
                               math.exp(dot(self.log_beta_coefficients)), self.record.status.value,
                               differentiability=self.differentiability,
                               location_reference="synthetic conditional residual model")


@dataclass(frozen=True)
class ExportedGgdNoise:
    record: ComponentRecord
    model: Mapping[str, Any]
    feature_stencil: str | None
    gradient_units: str
    feature_border: str = "unspecified"
    supported_feature_domain: tuple[tuple[float, float], ...] = ((0.0, 1.0), (-1.0, 1.0), (-1.0, 1.0))
    differentiability: str = "piecewise-smooth-with-explicit-sparse-fallback"
    fallback_policy: str = "exported-evaluator"
    location_reference: str = "leave-one-decoded-frame-out reference"

    def predict(self, expected_code: float, gradient_x: float, gradient_y: float,
                *, feature_stencil: str | None = None) -> NoisePrediction:
        values = tuple(float(value) for value in (expected_code, gradient_x, gradient_y))
        if not all(math.isfinite(value) for value in values):
            raise CalibrationBridgeError("Noise feature inputs must be finite.")
        if self.feature_stencil and feature_stencil != self.feature_stencil:
            raise CalibrationBridgeError("Requested noise feature stencil must explicitly match the exported evaluator.")
        if not self.feature_border or self.feature_border == "unspecified":
            raise CalibrationBridgeError("Conditional-noise export has no declared border convention.")
        clipped = (min(1.0, max(0.0, values[0])),
                   min(1.0, max(-1.0, values[1])), min(1.0, max(-1.0, values[2])))
        try:
            result = _evaluate_exported_noise_model(self.model, clipped[0] * 255.0, clipped[1], clipped[2])
        except (ValueError, TypeError, IndexError, KeyError) as error:
            raise CalibrationBridgeError(f"Exported conditional-noise evaluator rejected the model: {error}") from error
        return NoisePrediction(float(result["mu"]) / 255.0, float(result["alpha"]) / 255.0,
                               float(result["beta"]), self.record.status.value,
                               fallback=str(result["fallback"]), differentiability=self.differentiability,
                               input_clipped=clipped != values,
                               location_reference=self.location_reference)


def _evaluate_exported_noise_model(model: Mapping[str, Any], expected_intensity: float,
                                   gradient_x: float, gradient_y: float) -> Mapping[str, Any]:
    """Use the repository evaluator when importable, otherwise its documented v1 algorithm."""
    conditioning = model.get("conditioning") or {}
    parameters = model.get("parameters") or {}
    bins = int(conditioning.get("intensityBins", 0))
    edges = tuple(float(v) for v in conditioning.get("gradientBinEdgesNormalized", (-0.02, 0.02)))
    raw_values = parameters.get("values")
    values = np.asarray(raw_values, dtype=object)
    if (bins <= 0 or len(edges) != 2 or not all(math.isfinite(v) for v in edges) or edges[0] >= edges[1]
            or values.shape not in ((bins, 3, 3, 3), (bins, 3, 3))):
        raise ValueError("Noise model parameters must be intensity x gx x gy x (mu,alpha,beta).")
    # Current monitor exports serialize an unsupported cell as JSON null, which
    # collapses numpy's inferred shape to intensity x gx x gy.  The maintained
    # evaluator currently requires a dense 4-D array, so use the equivalent v1
    # interpolation below for sparse exports; use the reference for dense ones.
    if values.ndim == 4:
        try:
            from tools.monitor_photometric_models import evaluate_noise_model
        except (ImportError, ModuleNotFoundError):
            evaluate_noise_model = None
        if evaluate_noise_model is not None:
            return evaluate_noise_model(model, expected_intensity, gradient_x, gradient_y)
    raw = np.asarray([expected_intensity, gradient_x, gradient_y], dtype=np.float64)
    if not np.isfinite(raw).all():
        raise ValueError("Noise evaluator inputs must be finite.")
    clipped = np.asarray([np.clip(expected_intensity, 0.0, 255.0),
                          np.clip(gradient_x, -1.0, 1.0), np.clip(gradient_y, -1.0, 1.0)])
    intensity_bin = min(bins - 1, int(math.floor(clipped[0] / 256.0 * bins)))
    gx_bin = int(np.digitize(clipped[1], edges))
    gy_bin = int(np.digitize(clipped[2], edges))
    cell = np.asarray([intensity_bin, gx_bin, gy_bin], dtype=int)
    table = np.full((bins, 3, 3, 3), np.nan, dtype=np.float64)
    for index in np.ndindex(bins, 3, 3):
        value = values[index] if values.ndim == 3 else values[index]
        if value is None:
            continue
        candidate = np.asarray(value, dtype=object)
        if candidate.shape == (3,) and all(v is not None for v in candidate):
            table[index] = np.asarray(candidate, dtype=np.float64)
    populated = np.argwhere(np.isfinite(table[..., 1]))
    if not len(populated):
        raise ValueError("Noise model has no fitted cells.")
    centers = ((np.arange(bins) + 0.5) * 256.0 / bins,
               np.asarray([(edges[0] - 1.0) / 2.0, (edges[0] + edges[1]) / 2.0, (edges[1] + 1.0) / 2.0]),
               np.asarray([(edges[0] - 1.0) / 2.0, (edges[0] + edges[1]) / 2.0, (edges[1] + 1.0) / 2.0]))

    def bracket(value: float, axis: int) -> list[tuple[int, float]]:
        axis_centers = centers[axis]
        upper = int(np.searchsorted(axis_centers, value, side="right"))
        if upper <= 0:
            return [(0, 1.0)]
        if upper >= len(axis_centers):
            return [(len(axis_centers) - 1, 1.0)]
        lower = upper - 1
        fraction = float((value - axis_centers[lower]) / (axis_centers[upper] - axis_centers[lower]))
        if fraction <= 1e-12:
            return [(lower, 1.0)]
        if fraction >= 1.0 - 1e-12:
            return [(upper, 1.0)]
        return [(lower, 1.0 - fraction), (upper, fraction)]

    axes = [bracket(float(value), axis) for axis, value in enumerate(clipped)]
    candidates: list[tuple[float, np.ndarray, tuple[int, int, int]]] = []
    for i, wi in axes[0]:
        for j, wj in axes[1]:
            for k, wk in axes[2]:
                weight = wi * wj * wk
                params = table[i, j, k]
                if weight > 0 and np.isfinite(params).all():
                    candidates.append((weight, params, (i, j, k)))
    if candidates:
        total = sum(item[0] for item in candidates)
        interpolated = np.zeros(3, dtype=np.float64)
        for weight, params, _ in candidates:
            interpolated += weight * np.asarray([params[0], math.log(params[1]), math.log(params[2])])
        interpolated /= total
        mu, alpha, beta = float(interpolated[0]), math.exp(interpolated[1]), math.exp(interpolated[2])
        selected = min(candidates, key=lambda item: sum((np.asarray(item[2]) - cell) ** 2))[2]
        expected_neighbors = math.prod(len(axis) for axis in axes)
        fallback = "none" if expected_neighbors == 1 and len(candidates) == 1 else "interpolated"
        if len(candidates) < expected_neighbors:
            fallback = "sparse-neighborhood-interpolation"
    else:
        distances = np.sum((populated - cell[None, :]) ** 2, axis=1)
        selected = tuple(int(v) for v in populated[int(np.argmin(distances))])
        mu, alpha, beta = map(float, table[selected])
        fallback = "nearest-populated-cell"
    if not all(math.isfinite(v) for v in (mu, alpha, beta)) or alpha <= 0 or beta <= 0:
        raise ValueError("Selected noise-model cell contains invalid GGD parameters.")
    return {"mu": mu, "alpha": alpha, "beta": beta, "cell": list(selected),
            "fallback": fallback, "conditioningClipped": bool(np.any(clipped != raw))}


@dataclass(frozen=True)
class CalibrationProfileBundle:
    schema: str
    profile_id: str
    mode: str
    image_size: tuple[int, int]
    image_domain: str
    capture_profile_id: str | None
    processing_profile_id: str | None
    intensity_channel: str
    color_space: str
    code_range: tuple[float, float]
    bit_depth: int
    quantization_step: float
    focus_distance_diopters: float | None
    crop_id: str | None
    stabilization_id: str | None
    geometry: GeometryProvider | None
    response: ResponseCurve | None
    psf: GaussianPsf | None
    timing: TimingProvider | None
    shading: SpatialGainMap | None
    noise: NoiseProvider | None
    component_records: tuple[ComponentRecord, ...]
    status: ComponentStatus = ComponentStatus.PROVISIONAL
    unsupported_reason: str | None = None
    capture_settings: CaptureSettings | None = None
    encoding_is_explicit: bool = True
    encoding_notes: tuple[str, ...] = ()

    def component(self, name: str) -> ComponentRecord:
        for record in self.component_records:
            if record.name == name:
                return record
        return ComponentRecord(name, ComponentStatus.ABSENT, self.profile_id, notes=("No component record was supplied.",))

    def provenance(self) -> tuple[ComponentRecord, ...]:
        return self.component_records

    @property
    def camera_profile(self) -> SharedCameraProfile | None:
        """Return the canonical shared profile refs for direct renderer/refiner binding."""
        if self.status == ComponentStatus.UNSUPPORTED or self.image_domain not in {"native", "rectified"}:
            return None

        def reference(name: str) -> ComponentRef:
            record = self.component(name)
            component_status = record.status.value
            if component_status not in {"validated", "provisional", "mock"}:
                component_status = "unavailable"
            provider = getattr(self, name, None)
            component_id = _stable_component_id(name, provider, record, self)
            provenance = record.source + (f"#{record.source_pointer}" if record.source_pointer else "")
            component_notes = record.notes + (self.encoding_notes if name == "response" else ())
            note = "; ".join(component_notes)
            return ComponentRef(component_id, "1", component_status, provenance, note)

        return SharedCameraProfile(
            profile_id=self.capture_profile_id or self.profile_id,
            version="1",
            image_encoding=ImageEncoding(self.image_domain, self.color_space, self.bit_depth,
                                         self.quantization_step, (0.0, 1.0)),
            geometry=reference("geometry"), response=reference("response"),
            psf=reference("psf"), noise=reference("noise"), timing=reference("timing"),
        )

    def to_dict(self) -> dict[str, Any]:
        profile = self.camera_profile
        if profile is None:
            raise UnsupportedSchemaError(self.unsupported_reason or "No bindable shared profile is available.")
        return profile.to_dict()


def _stable_component_id(name: str, provider: Any, record: ComponentRecord,
                         profile: CalibrationProfileBundle) -> str:
    if provider is None:
        return f"unavailable-{name}"
    if name == "response":
        return f"response-{provider.channel}-{profile.processing_profile_id or profile.mode}"
    if name == "psf":
        cov = provider.covariance
        return "identity-psf" if getattr(provider, "identity", False) else f"gaussian-psf-{cov[0][0]:.6g}-{cov[1][1]:.6g}"
    if name == "geometry":
        return f"camera-geometry-{profile.mode}"
    if name == "noise":
        return str((getattr(provider, "model", None) or {}).get("model", "conditional-ggd"))
    if name == "timing":
        return f"exposure-timing-{provider.row_timing_kind}"
    if name == "shading":
        return f"spatial-gain-map-{profile.mode}"
    return f"{name}-{record.status.value}"


@dataclass(frozen=True)
class CompatibilityReport:
    compatible: bool
    errors: tuple[str, ...]
    selected_fallbacks: tuple[str, ...]
    provenance: tuple[ComponentRecord, ...]

    @property
    def status(self) -> str:
        if not self.compatible:
            return "incompatible"
        return "compatible-with-fallbacks" if self.selected_fallbacks else "compatible"


def _record(name: str, config: Mapping[str, Any] | None, *, source: str,
            pointer: str | None, mode: str | None, processing_profile_id: str | None = None,
            default_status: str = "absent") -> ComponentRecord:
    config = config or {}
    notes = config.get("notes", ())
    if isinstance(notes, str):
        notes = (notes,)
    return ComponentRecord(
        name=name, status=_status(config.get("status"), default=default_status), source=source,
        source_pointer=pointer, units=config.get("units"), coordinate_domain=config.get("coordinateDomain"),
        radiometric_domain=config.get("radiometricDomain"), mode=mode,
        processing_profile_id=config.get("processingProfileId", processing_profile_id),
        validity=config.get("validity"), notes=tuple(str(v) for v in notes),
    )


def _include_index_provenance(record: ComponentRecord,
                              entry: Mapping[str, Any] | None) -> ComponentRecord:
    """Retain evaluator-index validation and fit provenance beside direct values."""
    if not isinstance(entry, Mapping):
        return record
    notes = list(record.notes)
    validity = record.validity
    units = record.units
    for key in ("status", "scope", "reason", "validity", "validation", "fitDiagnostics",
                "sourceDatasetIds", "sourceClipCount", "sourceFrameCount"):
        value = entry.get(key)
        if value is None:
            continue
        encoded = value if isinstance(value, str) else json.dumps(value, sort_keys=True, separators=(",", ":"))
        notes.append(f"Renderer index {key}: {encoded}.")
        if key in ("validation", "validity"):
            validity = "; ".join(filter(None, (validity, f"index {key}={encoded}")))
    if entry.get("units") is not None:
        index_units = entry["units"] if isinstance(entry["units"], str) else json.dumps(
            entry["units"], sort_keys=True, separators=(",", ":"))
        if units is None:
            units = index_units
        else:
            notes.append(f"Renderer index units: {index_units}.")
    return replace(record, units=units, validity=validity, notes=tuple(notes))


def _profile_from_canonical(data: Mapping[str, Any], *, source: str) -> CalibrationProfileBundle:
    if data.get("schema") != PROFILE_BUNDLE_SCHEMA:
        raise UnsupportedSchemaError(f"Unsupported calibration bundle schema: {data.get('schema')!r}.")
    size = data.get("imageSize")
    if (not isinstance(size, (list, tuple)) or len(size) != 2 or
            any(isinstance(v, bool) or int(v) != float(v) or int(v) <= 0 for v in size)):
        raise CalibrationBridgeError("imageSize must be [width,height] with positive dimensions.")
    image_size = (int(size[0]), int(size[1]))
    intensity = data.get("intensity") or {}
    code_range = _domain_pair(intensity.get("codeRange", (0.0, 1.0)), "profile code range")
    bit_depth_value = intensity.get("bitDepth", 8)
    if isinstance(bit_depth_value, bool) or int(bit_depth_value) != float(bit_depth_value):
        raise CalibrationBridgeError("Profile bit depth must be an integer.")
    bit_depth = int(bit_depth_value)
    if bit_depth <= 0:
        raise CalibrationBridgeError("Profile bit depth must be positive.")
    quantization_step = _finite_number(intensity.get("quantizationStep", 1.0 / ((1 << bit_depth) - 1)),
                                       "quantization step", positive=True)
    encoding_is_explicit = all(key in intensity for key in (
        "channel", "colorSpace", "codeRange", "bitDepth"))
    encoding_notes = []
    if not encoding_is_explicit:
        encoding_notes.append(
            "Profile intensity encoding is incomplete; defaults are interface conventions, not calibrated metadata.")
    if "quantizationStep" not in intensity:
        encoding_notes.append(
            "Quantization step was derived from the declared bit depth using uniform full-range levels.")
    components = data.get("components") or {}
    mode = str(data.get("mode", "unknown"))
    processing_id = data.get("processingProfileId")
    crop_id = data.get("cropId")
    stabilization_id = data.get("stabilizationId")
    records: list[ComponentRecord] = []

    def component(name: str) -> Mapping[str, Any]:
        value = components.get(name) or {}
        if not isinstance(value, Mapping):
            raise CalibrationBridgeError(f"Component {name} must be an object.")
        return value

    raw_geometry = component("geometry")
    geometry_record = _record("geometry", raw_geometry, source=source,
                              pointer=f"/components/geometry", mode=mode)
    geometry = None
    if geometry_record.status not in (ComponentStatus.ABSENT, ComponentStatus.UNSUPPORTED):
        try:
            matrix = raw_geometry.get("cameraMatrix")
            camera_matrix = _tuple_matrix(matrix, (3, 3), "cameraMatrix") if matrix is not None else None
            distortion = tuple(_finite_number(v, "distortion coefficient") for v in raw_geometry.get("distortion", ()))
            transform = raw_geometry.get("nativeToRectified")
            native_to_rectified = _tuple_matrix(transform, (3, 3), "nativeToRectified") if transform is not None else None
            source_rows = raw_geometry.get("sourceRowLookup")
            source_row_lookup = (tuple(tuple(_finite_number(v, "source row") for v in row) for row in source_rows)
                                 if source_rows is not None else None)
            source_map = raw_geometry.get("sourceCoordinateMap")
            source_coordinate_map = (tuple(tuple(tuple(_finite_number(v, "source coordinate") for v in p)
                                                  for p in row) for row in source_map)
                                     if source_map is not None else None)
            if source_coordinate_map and any(len(point) != 2 for row in source_coordinate_map for point in row):
                raise CalibrationBridgeError("Source-coordinate map entries must be [x,y] pairs.")
            raw_origin = raw_geometry.get("sourceRowLookupOriginXY", (0, 0))
            if any(isinstance(v, bool) or int(v) != float(v) for v in raw_origin):
                raise CalibrationBridgeError("Source-row lookup origin must use integer pixel centers.")
            source_origin = tuple(int(v) for v in raw_origin)
            if len(source_origin) != 2 or any(v < 0 for v in source_origin):
                raise CalibrationBridgeError("Source-row lookup origin must be nonnegative [x,y].")
            for lookup in (source_row_lookup, source_coordinate_map):
                if lookup is not None:
                    lookup_height, lookup_width = len(lookup), len(lookup[0]) if lookup else 0
                    if not lookup_height or not lookup_width or any(len(row) != lookup_width for row in lookup):
                        raise CalibrationBridgeError("Source-coordinate lookup must be a nonempty rectangular grid.")
                    if source_origin[0] + lookup_width > image_size[0] or source_origin[1] + lookup_height > image_size[1]:
                        raise CalibrationBridgeError("Source-coordinate lookup lies outside its image domain.")
            geometry = GeometryProvider(
                record=geometry_record, image_size=image_size,
                coordinate_domain=str(raw_geometry.get("coordinateDomain", data.get("imageDomain", "native"))),
                camera_matrix=camera_matrix, distortion=distortion,
                native_to_rectified=native_to_rectified, source_row_lookup=source_row_lookup,
                source_coordinate_map=source_coordinate_map, source_map_origin_xy=source_origin,
                source_map_domain=raw_geometry.get("sourceRowLookupDomain",
                                                   raw_geometry.get("coordinateDomain", data.get("imageDomain", "native"))),
                crop_id=raw_geometry.get("cropId", crop_id),
                stabilization_id=raw_geometry.get("stabilizationId", stabilization_id),
                rectification_id=raw_geometry.get("rectificationId"))
        except (CalibrationBridgeError, TypeError, ValueError) as error:
            geometry_record = ComponentRecord(**{**geometry_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                                  "notes": geometry_record.notes + (str(error),)})
    records.append(geometry_record)

    raw_response = component("response")
    response_record = _record("response", raw_response, source=source,
                              pointer="/components/response", mode=mode,
                              processing_profile_id=processing_id)
    response = None
    if response_record.status not in (ComponentStatus.ABSENT, ComponentStatus.UNSUPPORTED):
        try:
            kind = str(raw_response.get("kind", "identity"))
            channel = str(raw_response.get("channel", intensity.get("channel", "Y")))
            color_space = str(raw_response.get("colorSpace", intensity.get("colorSpace", "normalized-luma-code")))
            if kind == "identity":
                response = ResponseCurve.identity(response_record, channel=channel, color_space=color_space)
            elif kind == "power-law-offset":
                response = ResponseCurve.power_law_offset(response_record,
                    gamma=raw_response["gamma"], black_level=raw_response.get("blackLevel", 0.0),
                    gain=raw_response.get("gain", 1.0), channel=channel, color_space=color_space)
            elif kind == "lut":
                response = ResponseCurve.lut(response_record, linear_samples=raw_response["linearSamples"],
                    code_samples=raw_response["codeSamples"], channel=channel, color_space=color_space,
                    linear_domain=raw_response.get("linearDomain"), code_domain=raw_response.get("codeDomain"),
                    black_level=raw_response.get("blackLevel"), inverse_samples=raw_response.get("inverseSamples"),
                    inverse_code_axis=raw_response.get("inverseCodeAxis"),
                    inverse_tolerance=float(raw_response.get("inverseTolerance", 2e-3)),
                    allow_extrapolation=bool(raw_response.get("extrapolationAllowed", False)))
            else:
                raise CalibrationBridgeError(f"Unsupported response model: {kind}.")
        except (CalibrationBridgeError, KeyError, TypeError, ValueError) as error:
            response_record = ComponentRecord(**{**response_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                                  "notes": response_record.notes + (str(error),)})
    records.append(response_record)

    raw_psf = component("psf")
    psf_record = _record("psf", raw_psf, source=source,
                         pointer="/components/psf", mode=mode,
                         processing_profile_id=processing_id)
    psf = None
    if psf_record.status not in (ComponentStatus.ABSENT, ComponentStatus.UNSUPPORTED):
        try:
            identity = str(raw_psf.get("kind", "gaussian")) == "identity"
            covariance = ((0.0, 0.0), (0.0, 0.0)) if identity else _tuple_matrix(
                raw_psf.get("covariance"), (2, 2), "PSF covariance")
            psf = GaussianPsf(psf_record, covariance,
                str(raw_psf.get("coordinateDomain", data.get("imageDomain", "native"))),
                str(raw_psf.get("radiometricDomain", "normalized-linear")),
                raw_psf.get("pixelAreaIntegration"),
                tuple(str(v) for v in raw_psf.get("includedComponents", ())), identity,
                float(raw_psf.get("truncationSigma", 3.0)),
                str(raw_psf.get("samplingConvention", "unspecified")))
        except (CalibrationBridgeError, KeyError, TypeError, ValueError) as error:
            psf_record = ComponentRecord(**{**psf_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                             "notes": psf_record.notes + (str(error),)})
    records.append(psf_record)

    raw_timing = component("timing")
    timing_record = _record("timing", raw_timing, source=source,
                            pointer="/components/timing", mode=mode,
                            processing_profile_id=processing_id)
    timing = None
    if timing_record.status not in (ComponentStatus.ABSENT, ComponentStatus.UNSUPPORTED):
        try:
            row_offsets = raw_timing.get("rowOffsetsSeconds")
            exposure_offsets = raw_timing.get("exposureOffsetsSeconds")
            if exposure_offsets is not None and (len(exposure_offsets) != 3 or
                                                  not all(math.isfinite(float(v)) for v in exposure_offsets)):
                raise CalibrationBridgeError("Exposure offsets must be [start,mid,end] finite seconds.")
            if exposure_offsets is not None and not float(exposure_offsets[0]) <= float(exposure_offsets[1]) <= float(exposure_offsets[2]):
                raise CalibrationBridgeError("Exposure start/mid/end offsets must be ordered.")
            if exposure_offsets is not None and not raw_timing.get("timestampReference"):
                raise CalibrationBridgeError("Exposure offsets need an explicit timestamp reference.")
            kind = str(raw_timing.get("rowTimingKind", "unavailable"))
            if kind == "row-table" and (not row_offsets or not raw_timing.get("rowCoordinateDomain")):
                raise CalibrationBridgeError("Row timing table needs row offsets and its coordinate domain.")
            if kind not in ("global", "row-table", "unavailable"):
                raise CalibrationBridgeError(f"Unsupported row timing kind: {kind}.")
            fps = raw_timing.get("nominalFps")
            exposure = raw_timing.get("exposureDurationSeconds")
            timing = TimingProvider(timing_record,
                _finite_number(fps, "nominal fps", positive=True) if fps is not None else None,
                _finite_number(exposure, "exposure duration", positive=True) if exposure is not None else None,
                raw_timing.get("timestampReference"),
                tuple(float(v) for v in exposure_offsets) if exposure_offsets is not None else None,
                kind, tuple(float(v) for v in row_offsets) if row_offsets is not None else None,
                raw_timing.get("rowCoordinateDomain"),
                _finite_number(raw_timing.get("rowOffsetsOrigin", 0.0), "row timing coordinate origin"),
                _finite_number(raw_timing.get("rowOffsetsStep", 1.0), "row timing coordinate step", positive=True))
        except (CalibrationBridgeError, KeyError, TypeError, ValueError) as error:
            timing_record = ComponentRecord(**{**timing_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                                "notes": timing_record.notes + (str(error),)})
    records.append(timing_record)

    raw_shading = component("shading")
    shading_record = _record("shading", raw_shading, source=source,
                             pointer="/components/shading", mode=mode,
                             processing_profile_id=processing_id)
    shading: SpatialGainMap | None = None
    if shading_record.status not in (ComponentStatus.ABSENT, ComponentStatus.UNSUPPORTED):
        try:
            if raw_shading.get("kind") != "spatial-gain-map":
                raise CalibrationBridgeError(f"Unsupported shading provider: {raw_shading.get('kind')!r}.")
            gain_map = tuple(tuple(_finite_number(v, "shading gain", positive=True) for v in row)
                             for row in raw_shading["gainMap"])
            shading = SpatialGainMap(shading_record, gain_map,
                str(raw_shading.get("coordinateDomain", data.get("imageDomain", "native"))),
                str(raw_shading.get("radiometricDomain", "relative-linear")),
                tuple(float(v) for v in raw_shading.get("originXY", (0.0, 0.0))),
                tuple(float(v) for v in raw_shading.get("spacingXY", (1.0, 1.0))),
                str(raw_shading.get("normalization", "unspecified")),
                str(raw_shading.get("target", "unspecified")))
        except (CalibrationBridgeError, KeyError, TypeError, ValueError) as error:
            shading_record = ComponentRecord(**{**shading_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                                 "notes": shading_record.notes + (str(error),)})
    records.append(shading_record)

    raw_noise = component("noise")
    noise_record = _record("noise", raw_noise, source=source,
                           pointer="/components/noise", mode=mode,
                           processing_profile_id=processing_id)
    noise: NoiseProvider | None = None
    if noise_record.status not in (ComponentStatus.ABSENT, ComponentStatus.UNSUPPORTED):
        try:
            kind = str(raw_noise.get("kind", "constant"))
            stencil = raw_noise.get("featureStencil")
            gradient_units = str(raw_noise.get("gradientUnits", "normalized-code-per-pixel"))
            if kind == "constant":
                noise = ConstantNoise(noise_record, float(raw_noise.get("residualLocation", 0.0)),
                                      float(raw_noise["alpha"]), float(raw_noise["beta"]),
                                      stencil, gradient_units,
                                      str(raw_noise.get("featureBorder", "not-used-constant-model")))
            elif kind == "smooth-conditional":
                if not raw_noise.get("featureStencil") or not raw_noise.get("featureBorder"):
                    raise CalibrationBridgeError("Conditional noise needs an explicit feature stencil and border convention.")
                noise = SmoothConditionalNoise(noise_record,
                    tuple(float(v) for v in raw_noise["locationCoefficients"]),
                    tuple(float(v) for v in raw_noise["logAlphaCoefficients"]),
                    tuple(float(v) for v in raw_noise["logBetaCoefficients"]), stencil, gradient_units,
                    str(raw_noise["featureBorder"]))
            elif kind == "exported-ggd":
                noise = ExportedGgdNoise(noise_record, _freeze(raw_noise["model"]), stencil, gradient_units,
                    differentiability=str(raw_noise.get("differentiability", "piecewise-smooth")),
                    location_reference=str(raw_noise.get("locationReference", "exported residual reference")))
            else:
                raise CalibrationBridgeError(f"Unsupported conditional-noise provider: {kind}.")
        except (CalibrationBridgeError, KeyError, TypeError, ValueError) as error:
            noise_record = ComponentRecord(**{**noise_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                               "notes": noise_record.notes + (str(error),)})
    records.append(noise_record)

    focus = data.get("focusDistanceDiopters")
    return CalibrationProfileBundle(
        PROFILE_SCHEMA, str(data.get("id", "unnamed-profile")), mode, image_size,
        str(data.get("imageDomain", "native")), data.get("captureProfileId"), processing_id,
        str(intensity.get("channel", "Y")), str(intensity.get("colorSpace", "normalized-luma-code")),
        code_range, bit_depth, quantization_step,
        _finite_number(focus, "focus distance") if focus is not None else None,
        crop_id, stabilization_id, geometry, response, psf, timing, shading, noise, tuple(records),
        _status(data.get("status"), default="provisional"),
        encoding_is_explicit=encoding_is_explicit,
        encoding_notes=tuple(encoding_notes),
    )


def load_mock_profile(path: str | Path) -> CalibrationProfileBundle:
    """Load a deterministic, repository-owned profile fixture."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CalibrationBridgeError(f"Could not read profile fixture {path}: {error}") from error
    return _profile_from_canonical(data, source=str(Path(path)))


def _pointer(data: Mapping[str, Any], pointer: str) -> Any:
    value: Any = data
    if pointer in ("", "/"):
        return value
    for raw in pointer.lstrip("/").split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    return value


def _export_component(data: Mapping[str, Any], pointer: str | None,
                      fallback_pointer: str) -> tuple[Mapping[str, Any] | None, str]:
    actual_pointer = pointer or fallback_pointer
    value = _pointer(data, actual_pointer)
    return (value if isinstance(value, Mapping) else None), actual_pointer


def _capture_settings(profile: Mapping[str, Any], temporal: Mapping[str, Any] | None,
                      mode: str) -> CaptureSettings:
    notes: list[str] = []

    def seconds_from_ns(key: str) -> float | None:
        value = profile.get(key)
        if value is None:
            return None
        try:
            return _finite_number(value, key, positive=True) * 1e-9
        except (CalibrationBridgeError, TypeError, ValueError):
            notes.append(f"{key} was present but not a positive finite nanosecond value.")
            return None

    def positive_int(key: str) -> int | None:
        value = profile.get(key)
        if value is None:
            return None
        try:
            number = _finite_number(value, key, positive=True)
            if not number.is_integer():
                raise CalibrationBridgeError(f"{key} must be an integer.")
            return int(number)
        except (CalibrationBridgeError, TypeError, ValueError):
            notes.append(f"{key} was present but not a positive integer.")
            return None

    fps_range = None
    raw_fps_range = profile.get("fpsRange")
    if raw_fps_range is not None:
        try:
            values = tuple(_finite_number(value, "fpsRange", positive=True) for value in raw_fps_range)
            if len(values) != 2 or values[0] > values[1]:
                raise CalibrationBridgeError("fpsRange must be an increasing [lower,upper] pair.")
            fps_range = values
        except (CalibrationBridgeError, TypeError, ValueError):
            notes.append("fpsRange was present but invalid; the original value remains in source_metadata.")

    def image_size(key: str) -> tuple[int, int] | None:
        value = profile.get(key)
        if value is None:
            return None
        try:
            if isinstance(value, Mapping):
                pair = (value["width"], value["height"])
            else:
                pair = tuple(value)
            if len(pair) != 2:
                raise CalibrationBridgeError(f"{key} must have width and height.")
            dimensions = tuple(_finite_number(v, key, positive=True) for v in pair)
            if any(not v.is_integer() for v in dimensions):
                raise CalibrationBridgeError(f"{key} dimensions must be integers.")
            return int(dimensions[0]), int(dimensions[1])
        except (CalibrationBridgeError, KeyError, TypeError, ValueError):
            notes.append(f"{key} was present but invalid; the original value remains in source_metadata.")
            return None

    summary = profile.get("appliedExposureSummary")
    if summary is not None and not isinstance(summary, Mapping):
        notes.append("appliedExposureSummary was not an object; the original value remains in source_metadata.")
        summary = None
    measured_fps = profile.get("measuredSensorFps")
    if measured_fps is not None:
        try:
            measured_fps = _finite_number(measured_fps, "measuredSensorFps", positive=True)
        except (CalibrationBridgeError, TypeError, ValueError):
            notes.append("measuredSensorFps was present but invalid; it is not used as nominal fps.")
            measured_fps = None

    return CaptureSettings(
        mode=mode,
        source_profile_id=str(profile["profile"]) if profile.get("profile") is not None else None,
        requested_tracking_exposure_s=seconds_from_ns("trackingExposureTimeNsRequested"),
        applied_exposure_s=seconds_from_ns("exposureTimeNs"),
        applied_iso=positive_int("iso"),
        frame_duration_s=seconds_from_ns("frameDurationNs"),
        fps_range=fps_range,
        measured_sensor_fps=measured_fps,
        high_speed_recording=profile.get("highSpeedRecording") if isinstance(profile.get("highSpeedRecording"), bool) else None,
        recording_size_wh=image_size("recordingSize"),
        still_size_wh=image_size("stillSize"),
        source_metadata=_freeze(profile),
        temporal_metadata=_freeze(temporal or {}),
        source="monitor-camera-calibration/v1 mode profile",
        notes=tuple(notes),
    )


def adapt_monitor_calibration(
    calibration: Mapping[str, Any], *, mode: str = "720p240", intensity_channel: str | None = None,
    processing_profile_id: str | None = None, response_channel: str | None = None,
) -> CalibrationProfileBundle:
    """Adapt current monitor-camera export fields without assuming future keys.

    The response is per RGB channel. It is intentionally not selected for scalar
    luma unless the caller names a matching channel explicitly.
    """
    if calibration.get("schema") != CALIBRATION_SCHEMA:
        return _unsupported_profile(str(calibration.get("schema", "missing-schema")),
                                    f"Unsupported calibration schema {calibration.get('schema')!r}.")
    use_renderer_index = mode == "720p240"
    index = calibration.get("rendererModels")
    if use_renderer_index and index is not None and (
            not isinstance(index, Mapping) or index.get("schema") != RENDERER_INDEX_SCHEMA):
        return _unsupported_profile(str(index.get("schema") if isinstance(index, Mapping) else type(index).__name__),
                                    "Unsupported renderer-model index schema.")
    if use_renderer_index and index is not None and not isinstance(index.get("models"), Mapping):
        return _unsupported_profile(RENDERER_INDEX_SCHEMA,
                                    "Renderer-model index is missing its models object.")
    modes = calibration.get("modes") or {}
    if not isinstance(modes, Mapping):
        return _unsupported_profile(CALIBRATION_SCHEMA, "Calibration modes must be an object.")
    mode_data = modes.get(mode)
    if not isinstance(mode_data, Mapping):
        return _unsupported_profile(CALIBRATION_SCHEMA, f"Calibration export has no mode {mode!r}.")
    index_models = ((index or {}).get("models") or {}) if use_renderer_index and isinstance(index, Mapping) else {}
    if not isinstance(index_models, Mapping):
        index_models = {}
    index_pointer_errors: dict[str, str] = {}
    index_absences: dict[str, str] = {}
    raw_noise_export = mode_data.get("noiseModel") or {}
    raw_noise_profiles = ((raw_noise_export.get("processingProfile") or {}).get("separateAppliedProfiles") or ())

    def indexed(name: str, fallback: str) -> tuple[Mapping[str, Any] | None, str]:
        entry = index_models.get(name) if isinstance(index_models, Mapping) else None
        if use_renderer_index and index is not None and entry is None:
            direct_value = _pointer(calibration, fallback)
            if isinstance(direct_value, Mapping) and _status(direct_value.get("status")) != ComponentStatus.ABSENT:
                index_pointer_errors[name] = (
                    f"Renderer index omits {name!r} although data exist at {fallback}; direct-path values are not trusted.")
            else:
                index_absences[name] = f"Renderer index has no {name!r} model entry."
            return None, fallback
        if entry is not None and not isinstance(entry, Mapping):
            index_pointer_errors[name] = "Renderer index model entry must be an object."
            return None, fallback
        pointer = entry.get("jsonPointer") if isinstance(entry, Mapping) else None
        if entry is not None and (not isinstance(pointer, str) or not pointer):
            if _status(entry.get("status"), default="absent") != ComponentStatus.ABSENT:
                index_pointer_errors[name] = "Renderer index model has no valid jsonPointer."
            return None, fallback
        if pointer:
            value = _pointer(calibration, pointer)
            if not isinstance(value, Mapping):
                if _status(entry.get("status"), default="absent") != ComponentStatus.ABSENT:
                    index_pointer_errors[name] = f"Renderer index pointer {pointer!r} did not resolve to a model object."
                return None, pointer
            return value, pointer
        return _export_component(calibration, None, fallback)

    solution, geom_pointer = indexed("cameraGeometry", f"/modes/{mode}/solution")
    image_size = mode_data.get("imageSize") or ((solution or {}).get("imageSize"))
    try:
        invalid_size = (not isinstance(image_size, (list, tuple)) or len(image_size) != 2 or
                        any(isinstance(v, bool) or int(v) != float(v) or int(v) <= 0 for v in image_size))
    except (TypeError, ValueError, OverflowError):
        invalid_size = True
    if invalid_size:
        return _unsupported_profile(CALIBRATION_SCHEMA,
                                    f"Calibration export mode {mode!r} has no valid image dimensions.")
    profile_data = mode_data.get("profile") or {}
    if not isinstance(profile_data, Mapping):
        return _unsupported_profile(CALIBRATION_SCHEMA, f"Calibration mode {mode!r} has invalid profile metadata.")
    resolved_intensity_channel = intensity_channel or "Y"
    encoding_notes = (
        "Calibration export has no structured input channel, color-space, code-range, bit-depth, or quantization record.",
        f"The adapter exposes {resolved_intensity_channel} normalized-code placeholders for the shared contract; callers must state the input encoding before selecting response/noise models.",
    )
    processing_id = processing_profile_id
    capture_profile_id = str(profile_data.get("profile") or mode)
    image_domain = "native"
    convention = str((index.get("coordinateConvention", "") if use_renderer_index and isinstance(index, Mapping)
                      else mode_data.get("coordinateConvention", "")))
    if convention:
        if "distorted" in convention:
            image_domain = "native"
        elif "rectified" in convention:
            image_domain = "rectified"
    if not processing_id and len(raw_noise_profiles) == 1 and raw_noise_export.get("status") != "separate-profiles":
        processing_id = str(raw_noise_profiles[0])
    elif not processing_id and raw_noise_export.get("status") == "separate-profiles":
        processing_id = None
    elif not processing_id:
        processing_id = profile_data.get("processingProfileId")

    geom_raw = dict(solution or {})
    has_camera_matrix = isinstance(solution, Mapping) and solution.get("cameraMatrix") is not None
    has_distortion = (isinstance(solution, Mapping) and
                      ("distortionOpenCV" in solution or solution.get("distortionModel") == "none"))
    if has_camera_matrix:
        geometry_status = "validated" if solution.get("meetsTarget") is True else "provisional"
        geometry_notes = ["Camera intrinsics are in pixel units; OpenCV distortion coefficient order is retained."]
        if solution.get("meetsTarget") is not True:
            geometry_notes.append("Geometry did not meet its held-out target and remains provisional.")
        if not has_distortion:
            geometry_status = "unsupported"
            geometry_notes.append(
                "A camera matrix was exported without distortion coefficients or an explicit no-distortion declaration.")
        else:
            geometry_notes.append("Distortion is explicitly declared absent." if solution.get("distortionModel") == "none"
                                  else "Distortion coefficients use OpenCV order.")
        validity = []
        for key in ("fitRmsPx", "targetRmsPx", "worstHeldOutRmsPx", "meetsTarget"):
            if solution.get(key) is not None:
                validity.append(f"{key}={solution[key]}")
        geom_raw.update({"status": geometry_status, "coordinateDomain": image_domain,
                         "units": "cameraMatrix pixels; distortion dimensionless",
                         "validity": "; ".join(validity), "notes": tuple(geometry_notes)})
    elif solution is not None:
        geom_raw.update({"status": "unsupported", "coordinateDomain": image_domain,
                         "notes": ("A solution record is present but has no cameraMatrix.",)})
    else:
        geom_raw.update({"status": "absent", "coordinateDomain": image_domain,
                         "notes": ("No solved camera geometry was exported.",)})
    geometry_record = _record("geometry", geom_raw, source="monitor-camera-calibration/v1",
                              pointer=geom_pointer, mode=mode, default_status="absent")
    stabilization_value = profile_data.get("videoStabilizationMode")
    stabilization_id = str(stabilization_value) if stabilization_value is not None else None
    geometry = None
    if has_camera_matrix and has_distortion and geometry_record.status not in (
            ComponentStatus.ABSENT, ComponentStatus.UNSUPPORTED):
        try:
            matrix = solution.get("cameraMatrix")
            distortion = solution.get("distortionOpenCV", ())
            raw_native_to_rectified = solution.get("nativeToRectified")
            native_to_rectified = (_tuple_matrix(raw_native_to_rectified, (3, 3), "nativeToRectified")
                                   if raw_native_to_rectified is not None else None)
            raw_source_rows = solution.get("sourceRowLookup")
            source_row_lookup = (tuple(tuple(_finite_number(v, "source row") for v in row)
                                       for row in raw_source_rows) if raw_source_rows is not None else None)
            raw_source_map = solution.get("sourceCoordinateMap")
            source_coordinate_map = (tuple(tuple(tuple(_finite_number(v, "source coordinate") for v in point)
                                                for point in row) for row in raw_source_map)
                                     if raw_source_map is not None else None)
            if source_coordinate_map and any(len(point) != 2 for row in source_coordinate_map for point in row):
                raise CalibrationBridgeError("Source-coordinate map entries must be [x,y] pairs.")
            raw_map_origin = solution.get("sourceRowLookupOriginXY", (0, 0))
            if (len(raw_map_origin) != 2 or any(isinstance(v, bool) or int(v) != float(v) for v in raw_map_origin)
                    or any(int(v) < 0 for v in raw_map_origin)):
                raise CalibrationBridgeError("Source-row map origin must be a nonnegative integer [x,y].")
            source_map_origin = tuple(int(v) for v in raw_map_origin)
            for lookup in (source_row_lookup, source_coordinate_map):
                if lookup is not None:
                    lookup_height = len(lookup)
                    lookup_width = len(lookup[0]) if lookup else 0
                    if not lookup_height or not lookup_width or any(len(row) != lookup_width for row in lookup):
                        raise CalibrationBridgeError("Source-coordinate lookup must be a nonempty rectangular grid.")
                    if (source_map_origin[0] + lookup_width > int(image_size[0]) or
                            source_map_origin[1] + lookup_height > int(image_size[1])):
                        raise CalibrationBridgeError("Source-coordinate lookup lies outside its image domain.")
            camera_matrix = _tuple_matrix(matrix, (3, 3), "cameraMatrix")
            if (camera_matrix[0][0] <= 0 or camera_matrix[1][1] <= 0 or
                    abs(float(np.linalg.det(np.asarray(camera_matrix)))) < 1e-12):
                raise CalibrationBridgeError("cameraMatrix must be invertible with positive focal lengths.")
            if native_to_rectified is not None and abs(float(np.linalg.det(np.asarray(native_to_rectified)))) < 1e-12:
                raise CalibrationBridgeError("nativeToRectified must be invertible.")
            geometry = GeometryProvider(geometry_record, (int(image_size[0]), int(image_size[1])),
                image_domain, camera_matrix,
                tuple(_finite_number(v, "distortion coefficient") for v in distortion),
                crop_id=str(profile_data.get("cropRegion")) if profile_data.get("cropRegion") is not None else None,
                stabilization_id=stabilization_id, native_to_rectified=native_to_rectified,
                source_row_lookup=source_row_lookup, source_coordinate_map=source_coordinate_map,
                source_map_origin_xy=source_map_origin,
                source_map_domain=solution.get("sourceRowLookupDomain", image_domain),
                rectification_id=solution.get("rectificationId"))
        except (CalibrationBridgeError, TypeError, ValueError) as error:
            geometry_record = ComponentRecord(**{**geometry_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                                  "notes": geometry_record.notes + (str(error),)})

    response_data, response_pointer = indexed("cameraResponse", f"/modes/{mode}/photometricResponse/exposureBracketResponse/rendererCurve")
    response: ResponseCurve | None = None
    if response_data is None:
        response_record = ComponentRecord("response", ComponentStatus.ABSENT, "monitor-camera-calibration/v1",
            response_pointer, mode=mode, processing_profile_id=processing_id,
            notes=("No camera response LUT is present in this calibration export.",) + encoding_notes)
    elif response_channel not in ("R", "G", "B"):
        response_record = ComponentRecord("response", ComponentStatus.UNSUPPORTED, "monitor-camera-calibration/v1",
            response_pointer, units="normalized-code", mode=mode, processing_profile_id=processing_id,
            notes=("Exported response is per RGB channel; select R, G or B explicitly. It is not a scalar-luma response.",
                   "The end-to-end displayed-code response is not used as camera linearization.") + encoding_notes)
    else:
        response_status = _status(response_data.get("status"), default="provisional")
        channel_data = (response_data.get("forwardAndInverseLuts256") or {}).get(response_channel)
        response_record = ComponentRecord("response", response_status, "monitor-camera-calibration/v1",
            response_pointer, units="normalized relative-linear to normalized recorded code",
            radiometric_domain="relative-linear-to-recorded-code", mode=mode,
            processing_profile_id=processing_id,
            notes=("Camera-response scope is the calibrated channel and capture/processing profile; it is not an RGB-to-luma transform.",) + encoding_notes)
        if not isinstance(channel_data, Mapping):
            response_record = ComponentRecord(**{**response_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                                   "notes": response_record.notes + (f"No {response_channel} LUT was exported.",)})
        else:
            try:
                raw_forward = channel_data["forwardLinearToRecordedCode"]
                raw_inverse = channel_data["inverseRecordedCodeToRelativeLinear"]
                if len(raw_forward) != 256 or len(raw_inverse) != 256:
                    raise CalibrationBridgeError("forwardAndInverseLuts256 must contain exactly 256 samples per axis.")
                forward = tuple(float(v) / 255.0 for v in raw_forward)
                inverse = tuple(float(v) for v in raw_inverse)
                response = ResponseCurve.lut(response_record, linear_samples=tuple(i / (len(forward)-1) for i in range(len(forward))),
                    code_samples=forward, channel=response_channel, color_space="normalized-recorded-channel-code",
                    code_domain=tuple(float(v) / 255.0 for v in channel_data.get("validRecordedCodeRange", [0, 255])),
                    black_level=float(channel_data.get("blackCode", forward[0] * 255.0)) / 255.0,
                    inverse_samples=inverse, inverse_code_axis=tuple(i / (len(inverse)-1) for i in range(len(inverse))),
                    inverse_tolerance=0.02)
            except (CalibrationBridgeError, KeyError, TypeError, ValueError, ZeroDivisionError) as error:
                response_record = ComponentRecord(**{**response_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                                       "notes": response_record.notes + (str(error),)})

    psf_data, psf_pointer = indexed("effectivePsf", f"/modes/{mode}/effectivePsf")
    psf: GaussianPsf | None = None
    if psf_data is None:
        psf_record = ComponentRecord("psf", ComponentStatus.ABSENT, "monitor-camera-calibration/v1",
                                     psf_pointer, mode=mode, notes=("No effective PSF is exported.",))
    else:
        included = psf_data.get("includedComponents")
        if included is None:
            description = str(psf_data.get("includedSampling", "")).lower()
            inferred = []
            for name, tokens in (("display", ("display",)), ("sampling", ("sampling", "projective interpolation")),
                                 ("isp", ("isp",)), ("codec", ("codec", "h.264", "h264"))):
                if any(token in description for token in tokens):
                    inferred.append(name)
            included = tuple(inferred)
        if not included:
            included = ()
        included = tuple(str(v) for v in included)
        psf_record = ComponentRecord("psf", _status(psf_data.get("status"), default="provisional"),
            "monitor-camera-calibration/v1", psf_pointer, units="px^2", coordinate_domain=str(psf_data.get("coordinateDomain", "unknown")),
            radiometric_domain="normalized-code", mode=mode,
            notes=(str(psf_data.get("scope", "Effective monitor-camera PSF; not camera-only.")),
                   "Included effects: " + (", ".join(included) if included else "not specified") + "."))
        try:
            covariance = _tuple_matrix(psf_data["covariancePx2"], (2, 2), "covariancePx2")
            sampling_known = psf_data.get("pixelAreaIntegration") is not None and psf_data.get("samplingConvention") is not None
            psf = GaussianPsf(psf_record, covariance, str(psf_data.get("coordinateDomain", "unknown")),
                "normalized-code", psf_data.get("pixelAreaIntegration"),
                tuple(str(v) for v in included),
                False, 3.0, str(psf_data.get("samplingConvention", "unspecified")))
            if not sampling_known:
                psf_record = ComponentRecord(**{**psf_record.__dict__, "status": ComponentStatus.PROVISIONAL,
                    "notes": psf_record.notes + ("Pixel-area integration/sampling convention is incomplete; choose an approximation before rendering.",)})
                psf = GaussianPsf(psf_record, covariance, psf.coordinate_domain, psf.radiometric_domain,
                                  psf.pixel_area_integration, psf.included_components, False, 3.0, "unspecified")
        except (CalibrationBridgeError, KeyError, TypeError, ValueError) as error:
            psf_record = ComponentRecord(**{**psf_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                                             "notes": psf_record.notes + (str(error),)})

    timing_data, timing_pointer = indexed("exposureTiming", f"/modes/{mode}/temporalCameraCalibration")
    capture_settings = _capture_settings(profile_data, timing_data, mode)
    # A measured sensor rate or exact FPS range is metadata. Never infer it
    # from the mode label, and never turn it into exposure/row offsets.
    nominal_fps = capture_settings.nominal_fps
    if timing_data is None:
        timing_record = ComponentRecord("timing", ComponentStatus.ABSENT, "monitor-camera-calibration/v1",
            timing_pointer, units="seconds", mode=mode, processing_profile_id=processing_id,
            notes=("No temporal calibration summary was exported.",
                   "Mode-level requested/applied settings are preserved separately and are not a per-frame timing join."))
    else:
        raw_timing_model = timing_data.get("timingModel") or {}
        if not isinstance(raw_timing_model, Mapping):
            timing_model: Mapping[str, Any] = {}
            timing_status = ComponentStatus.UNSUPPORTED
            timing_notes = ("Exported timingModel must be an object.",)
        else:
            timing_model = raw_timing_model
            timing_status = _status(timing_model.get("status"), default="absent")
            timing_notes = (str(timing_model.get(
                "reason", "Exposure timestamp correspondence is not established.")),)
        temporal_summary = []
        for key in ("status", "sampledCaptureResultCount", "exposureDurationNsP10P50P90",
                    "frameDurationNsP10P50P90", "rollingShutterSkewNsP10P50P90",
                    "sensorTimestampSource"):
            if timing_data.get(key) is not None:
                temporal_summary.append(f"{key}={timing_data[key]}")
        timing_record = ComponentRecord("timing", timing_status, "monitor-camera-calibration/v1",
            timing_pointer, units="seconds", coordinate_domain=timing_model.get("rectifiedCoordinates"),
            mode=mode, processing_profile_id=processing_id,
            notes=timing_notes + tuple(temporal_summary) + (
                "Nominal fps is metadata only and is not converted into exposure timing.",
                "Sensor timestamps, exposure summaries, and encoded-frame timestamps are not joined per frame."))
    timing = TimingProvider(timing_record, nominal_fps, None, None, None, "unavailable")

    shading_data, shading_pointer = indexed("spatialShading", f"/modes/{mode}/shadingCalibration")
    shading: SpatialGainMap | None = None
    if shading_data is None or str(shading_data.get("status", "")).lower() in ("unavailable", "pending"):
        reason = (str(shading_data.get("reason")) if shading_data and shading_data.get("reason") else
                  "No spatial shading model is exported.")
        shading_record = ComponentRecord("shading", ComponentStatus.ABSENT, "monitor-camera-calibration/v1",
                                         shading_pointer, mode=mode, notes=(reason,))
    else:
        # Current export has a potentially ambiguous screen/camera decomposition;
        # it is not interpreted as one generic gain map.
        shading_record = ComponentRecord("shading", ComponentStatus.UNSUPPORTED, "monitor-camera-calibration/v1",
            shading_pointer, units="gain", mode=mode, processing_profile_id=processing_id,
            notes=("Current screenMap/cameraMap decomposition is not a generic per-pixel camera gain provider.",
                   "Shading is query-only and must not be applied to an already processed background or local outgoing radiance."))

    noise_data, noise_pointer = indexed("conditionalNoise", f"/modes/{mode}/noiseModel")
    noise: NoiseProvider | None = None
    if noise_data is None:
        noise_record = ComponentRecord("noise", ComponentStatus.ABSENT, "monitor-camera-calibration/v1",
                                       noise_pointer, mode=mode, notes=("No conditional-noise model is exported.",))
    else:
        if noise_data.get("status") == "separate-profiles":
            profile_models = noise_data.get("byProcessingProfile") or {}
            if processing_profile_id is None:
                selected_noise = None
                note = "Select a processing_profile_id from byProcessingProfile before importing conditional noise."
            else:
                selected_noise = profile_models.get(processing_profile_id)
                note = ""
            if selected_noise is None:
                noise_record = ComponentRecord("noise", ComponentStatus.UNSUPPORTED, "monitor-camera-calibration/v1",
                    noise_pointer, units="normalized-code", mode=mode, processing_profile_id=processing_profile_id,
                    notes=(note or f"No conditional-noise model for processing profile {processing_profile_id!r}.",))
                selected_noise = None
            else:
                noise_data = selected_noise
        else:
            selected_noise = noise_data
        if selected_noise is not None:
            noise_status = _status(selected_noise.get("status"), default="provisional")
            noise_processing = selected_noise.get("processingProfile") or {}
            profiles = noise_processing.get("separateAppliedProfiles") or ()
            if processing_profile_id is None and len(profiles) > 1:
                noise_record = ComponentRecord("noise", ComponentStatus.UNSUPPORTED, "monitor-camera-calibration/v1",
                    noise_pointer, units="normalized-code", mode=mode,
                    notes=("Conditional noise has multiple processing profiles; select one explicitly.",))
                selected_noise = None
            elif processing_profile_id and profiles and processing_profile_id not in profiles:
                noise_record = ComponentRecord("noise", ComponentStatus.UNSUPPORTED, "monitor-camera-calibration/v1",
                    noise_pointer, units="normalized-code", mode=mode, processing_profile_id=processing_profile_id,
                    notes=("Selected processing profile is absent from the conditional-noise export.",))
                selected_noise = None
            if selected_noise is not None:
                conditioning = selected_noise.get("conditioning") or {}
                operator = conditioning.get("gradientOperator") or {}
                stencil = operator.get("stencil")
                gradient_units = str(operator.get("units", "normalized-code-per-pixel"))
                noise_record = ComponentRecord("noise", noise_status, "monitor-camera-calibration/v1",
                    noise_pointer, units="normalized-code residual location and scale",
                    coordinate_domain=operator.get("coordinates", "upright decoded camera luma pixels"),
                    radiometric_domain="normalized-luma-code", mode=mode,
                    processing_profile_id=processing_profile_id or (profiles[0] if len(profiles) == 1 else None),
                    notes=(str(selected_noise.get("model", "conditional GGD")),
                       f"Feature stencil: {operator.get('stencil', 'missing')}; border: {operator.get('border', 'missing')}; units: {operator.get('units', 'missing')}.",
                           "GGD location is residual location relative to the exported leave-one-frame-out temporal-median reference, not background peak."))
                if (selected_noise.get("distribution") != "generalized-gaussian" or not selected_noise.get("parameters")
                        or not stencil or not operator.get("border") or not operator.get("units")):
                    noise_record = ComponentRecord(**{**noise_record.__dict__, "status": ComponentStatus.UNSUPPORTED,
                        "notes": noise_record.notes + ("Conditional-noise export is missing a GGD table or feature stencil/units/border contract.",)})
                else:
                    frozen_model = _freeze(selected_noise)
                    noise = ExportedGgdNoise(noise_record, frozen_model, stencil, gradient_units, str(operator["border"]),
                        differentiability="piecewise-smooth; sparse-neighborhood and nearest-cell fallback are explicit")

    index_components = {
        "geometry": "cameraGeometry", "response": "cameraResponse", "psf": "effectivePsf",
        "timing": "exposureTiming", "shading": "spatialShading", "noise": "conditionalNoise",
    }

    def finalize_component(record: ComponentRecord, name: str) -> ComponentRecord:
        record = _include_index_provenance(record, index_models.get(index_components[name]))
        pointer_error = index_pointer_errors.get(index_components[name])
        if pointer_error:
            record = replace(record, status=ComponentStatus.UNSUPPORTED,
                             notes=record.notes + (pointer_error,))
        elif index_absences.get(index_components[name]):
            record = replace(record, notes=record.notes + (index_absences[index_components[name]],))
        return record

    geometry_record = finalize_component(geometry_record, "geometry")
    response_record = finalize_component(response_record, "response")
    psf_record = finalize_component(psf_record, "psf")
    timing_record = finalize_component(timing_record, "timing")
    shading_record = finalize_component(shading_record, "shading")
    noise_record = finalize_component(noise_record, "noise")
    geometry = replace(geometry, record=geometry_record) if geometry is not None else None
    response = replace(response, record=response_record) if response is not None else None
    psf = replace(psf, record=psf_record) if psf is not None else None
    timing = replace(timing, record=timing_record) if timing is not None else None
    shading = replace(shading, record=shading_record) if shading is not None else None
    noise = replace(noise, record=noise_record) if noise is not None else None
    records = (geometry_record, response_record, psf_record, timing_record, shading_record, noise_record)
    focus = profile_data.get("focusDistanceDiopters")
    focus = _finite_number(focus, "focus distance") if focus is not None else None
    # Keep exported calibration statuses provisional unless the export names an explicit validation pass.
    profile_status = ComponentStatus.PROVISIONAL
    return CalibrationProfileBundle(PROFILE_SCHEMA, f"{calibration.get('cameraId', 'camera')}:{mode}", mode,
        (int(image_size[0]), int(image_size[1])), image_domain, capture_profile_id, processing_id,
        resolved_intensity_channel,
        "normalized-luma-code" if resolved_intensity_channel == "Y" else f"normalized-{resolved_intensity_channel}-code",
        (0.0, 1.0), 8, 1.0 / 255.0, focus,
        str(profile_data.get("cropRegion")) if profile_data.get("cropRegion") is not None else None,
        stabilization_id, geometry, response, psf, timing,
        shading, noise, records, profile_status,
        capture_settings=capture_settings, encoding_is_explicit=False,
        encoding_notes=encoding_notes)


def _unsupported_profile(source_schema: str, reason: str) -> CalibrationProfileBundle:
    records = tuple(ComponentRecord(name, ComponentStatus.UNSUPPORTED, source_schema,
                                    notes=(reason,)) for name in ("geometry", "response", "psf", "timing", "shading", "noise"))
    return CalibrationProfileBundle(PROFILE_SCHEMA, "unsupported-calibration", "unknown", (0, 0), "unknown", None,
        None, "Y", "normalized-luma-code", (0.0, 1.0), 8, 1.0 / 255.0, None, None, None,
        None, None, None, None, None, None, records, ComponentStatus.UNSUPPORTED, reason)


def convert_code_values(values: Any, source_range: Sequence[float], target_range: Sequence[float]) -> Any:
    """Apply an explicit affine code-range conversion to scalar or NumPy values."""
    source = _domain_pair(source_range, "source code range")
    target = _domain_pair(target_range, "target code range")
    scale = (target[1] - target[0]) / (source[1] - source[0])
    converted = (np.asarray(values, dtype=np.float64) - source[0]) * scale + target[0]
    if np.ndim(values) == 0:
        return float(converted)
    return converted


def global_pixel_xy(local_xy: Sequence[float], roi_origin_xy: Sequence[float]) -> tuple[float, float]:
    """Convert ROI-local integer-center coordinates to full-image coordinates."""
    if len(local_xy) != 2 or len(roi_origin_xy) != 2:
        raise CalibrationBridgeError("Pixel and ROI origin must each contain [x,y].")
    x, y = (_finite_number(v, "ROI pixel coordinate") for v in local_xy)
    ox, oy = (_finite_number(v, "ROI origin") for v in roi_origin_xy)
    return x + ox, y + oy


def convert_ggd_affine(location: float, alpha: float, beta: float,
                       source_range: Sequence[float], target_range: Sequence[float]) -> tuple[float, float, float]:
    """Convert a GGD under a positive affine code transform; beta is invariant."""
    source = _domain_pair(source_range, "source code range")
    target = _domain_pair(target_range, "target code range")
    location, alpha, beta = (_finite_number(location, "GGD location"),
                             _finite_number(alpha, "GGD alpha", positive=True),
                             _finite_number(beta, "GGD beta", positive=True))
    scale = (target[1] - target[0]) / (source[1] - source[0])
    mapped_location = (location - source[0]) * scale + target[0]
    return mapped_location, alpha * scale, beta


def validate_compatibility(input_spec: Mapping[str, Any], profile: CalibrationProfileBundle,
                           model: Mapping[str, Any]) -> CompatibilityReport:
    """Check input/profile/model agreement before selecting calibration providers."""
    errors: list[str] = []
    fallbacks: list[str] = []
    if profile.status == ComponentStatus.UNSUPPORTED:
        errors.append(profile.unsupported_reason or "Camera profile schema is unsupported.")
        return CompatibilityReport(False, tuple(errors), (), profile.provenance())
    if not profile.encoding_is_explicit:
        required_encoding = ("channel", "colorSpace", "codeRange", "originalBitDepth", "quantizationStep")
        missing_encoding = [key for key in required_encoding if key not in input_spec]
        if missing_encoding:
            errors.append(
                "Calibration export does not declare image encoding; explicitly provide "
                + ", ".join(missing_encoding) + " before compatibility can be confirmed.")
    expected_size = input_spec.get("fullImageSize", input_spec.get("imageSize"))
    if expected_size is not None and tuple(int(v) for v in expected_size) != profile.image_size:
        errors.append(f"Image size {tuple(expected_size)} does not match calibration {profile.image_size}.")
    input_domain = input_spec.get("imageDomain", profile.image_domain)
    if input_domain != profile.image_domain:
        errors.append(f"Image coordinate domain {input_domain!r} does not match {profile.image_domain!r}.")
    input_range = input_spec.get("codeRange", (0.0, 1.0))
    try:
        if tuple(float(v) for v in input_range) != profile.code_range:
            errors.append(f"Input code range {tuple(input_range)} does not match {profile.code_range}; apply an explicit affine conversion first.")
    except (TypeError, ValueError):
        errors.append("Input code range is invalid.")
    input_channel = input_spec.get("channel", profile.intensity_channel)
    if input_channel != profile.intensity_channel:
        errors.append(f"Input channel {input_channel!r} does not match calibration channel {profile.intensity_channel!r}.")
    input_color_space = input_spec.get("colorSpace", profile.color_space)
    if input_color_space != profile.color_space:
        errors.append(f"Input color space {input_color_space!r} does not match {profile.color_space!r}.")
    input_bit_depth = input_spec.get("originalBitDepth")
    if input_bit_depth is not None and input_bit_depth != profile.bit_depth:
        errors.append(f"Input original bit depth {input_bit_depth!r} does not match {profile.bit_depth}.")
    input_quantization = input_spec.get("quantizationStep")
    if input_quantization is not None:
        try:
            if not math.isclose(float(input_quantization), profile.quantization_step, rel_tol=0.0, abs_tol=1e-12):
                errors.append(
                    f"Input quantization step {input_quantization!r} does not match {profile.quantization_step}.")
        except (TypeError, ValueError):
            errors.append("Input quantization step is invalid.")
    for key, actual, label in (("captureProfileId", profile.capture_profile_id, "capture profile"),
                               ("processingProfileId", profile.processing_profile_id, "processing profile"),
                               ("cropId", profile.crop_id, "crop"),
                               ("stabilizationId", profile.stabilization_id, "stabilization")):
        supplied = input_spec.get(key)
        same_identity = (str(supplied) == str(actual) if key in ("cropId", "stabilizationId")
                         else supplied == actual)
        if supplied is not None and actual is not None and not same_identity:
            errors.append(f"Input {label} {supplied!r} does not match calibration {actual!r}.")
    focus = input_spec.get("focusDistanceDiopters")
    if focus is not None and profile.focus_distance_diopters is not None:
        tolerance = float(input_spec.get("focusToleranceDiopters", 0.06))
        if abs(float(focus) - profile.focus_distance_diopters) > tolerance:
            errors.append("Input focus distance differs from the calibrated focus profile.")
    if input_spec.get("roiOriginXY") is not None and input_spec.get("fullImageSize") is None:
        errors.append("ROI input must carry fullImageSize so calibration lookups remain in global image coordinates.")

    selected = {
        "geometry": model.get("geometryId"), "response": model.get("responseId"),
        "psf": model.get("psfId"), "timing": model.get("timingId"),
        "shading": model.get("shadingId"), "noise": model.get("noiseId"),
    }
    selected_names = [name for name, identifier in selected.items() if identifier is not None]
    if selected_names:
        if expected_size is None:
            errors.append("A selected camera provider requires the full image dimensions.")
        if "imageDomain" not in input_spec:
            errors.append("A selected camera provider requires an explicit imageDomain.")
        if profile.capture_profile_id is not None and input_spec.get("captureProfileId") is None:
            errors.append("A selected camera provider requires an explicit captureProfileId.")
        for key, actual, label in (("cropId", profile.crop_id, "cropId"),
                                   ("stabilizationId", profile.stabilization_id, "stabilizationId"),
                                   ("focusDistanceDiopters", profile.focus_distance_diopters,
                                    "focusDistanceDiopters")):
            if actual is not None and input_spec.get(key) is None:
                errors.append(f"A selected camera provider requires an explicit {label}.")
    processing_bound_components = {"response", "psf", "timing", "shading", "noise"}
    if (profile.processing_profile_id is not None and
            any(name in processing_bound_components for name in selected_names) and
            input_spec.get("processingProfileId") is None):
        errors.append("The selected camera provider requires an explicit processingProfileId.")
    providers = {"geometry": profile.geometry, "response": profile.response, "psf": profile.psf,
                 "timing": profile.timing, "shading": profile.shading, "noise": profile.noise}
    explicit_fallbacks = set(model.get("allowExperimentalFallbacks", ()))
    for name, identifier in selected.items():
        if identifier is None:
            continue
        provider = providers[name]
        record = profile.component(name)
        if provider is None:
            errors.append(f"Model selected {name} provider {identifier!r}, but that component is unavailable.")
            continue
        if record.status == ComponentStatus.ABSENT:
            errors.append(f"Model selected {name} provider {identifier!r}, but its calibration result is absent/unavailable.")
            continue
        if record.status in (ComponentStatus.PROVISIONAL, ComponentStatus.UNSUPPORTED):
            if name in explicit_fallbacks and record.status == ComponentStatus.PROVISIONAL:
                fallbacks.append(f"{name}:{identifier}:{record.status.value}")
            else:
                errors.append(f"Selected {name} provider {identifier!r} is {record.status.value}; explicitly list it in allowExperimentalFallbacks to proceed.")
        if name == "response" and getattr(provider, "channel", None) != input_channel:
            errors.append("Selected response channel does not match the input image channel.")
        if name == "noise" and getattr(provider, "feature_stencil", None):
            requested_stencil = model.get("noiseFeatureStencil")
            if requested_stencil != provider.feature_stencil:
                errors.append("Selected conditional-noise provider requires an explicit matching noiseFeatureStencil.")
            if model.get("noiseFeatureBorder") != provider.feature_border:
                errors.append("Selected conditional-noise provider requires an explicit matching noiseFeatureBorder.")
            if model.get("noiseGradientUnits") != provider.gradient_units:
                errors.append("Selected conditional-noise provider requires matching noiseGradientUnits.")
        if name == "shading":
            if input_spec.get("backgroundAlreadyProcessed") or model.get("backgroundAlreadyProcessed"):
                errors.append("Shading cannot be applied to an already processed background.")
            if model.get("shadingApplicationSemantics") != "foreground-linear-normalization":
                errors.append("Shading is query-only until the model selects foreground-linear-normalization semantics explicitly.")
            if model.get("localAppearanceAbsorbsCameraGain", False):
                errors.append("Local appearance coefficients already absorb camera gain; applying shading would double-count gain.")
            if input_domain != provider.coordinate_domain:
                errors.append("Shading map coordinate domain does not match the input image.")
            if model.get("shadingRadiometricDomain", provider.radiometric_domain) != provider.radiometric_domain:
                errors.append("Shading map radiometric domain does not match the selected model.")
        if name == "psf":
            psf = provider
            requested_sampling = model.get("psfSamplingPolicy")
            if psf.pixel_area_integration is None or psf.sampling_convention == "unspecified":
                if requested_sampling not in ("point-sampled", "pixel-integrated"):
                    errors.append("PSF sampling convention is incomplete; choose psfSamplingPolicy explicitly.")
                else:
                    fallbacks.append(f"psf-sampling:{requested_sampling}:approximation")
            elif requested_sampling is not None and requested_sampling != psf.sampling_convention:
                errors.append("Requested PSF sampling policy differs from the calibration convention.")
            modeled_effects = set(model.get("modeledImageFormationEffects", ()))
            double_counted = modeled_effects.intersection(psf.included_components)
            if double_counted and not model.get("allowDoubleCountedPsfApproximation", False):
                errors.append(f"PSF already includes {sorted(double_counted)}; disable those effects or explicitly select an approximation.")
            if input_domain != psf.coordinate_domain:
                if "psf-domain" in explicit_fallbacks:
                    fallbacks.append(f"psf-domain:{input_domain}-to-{psf.coordinate_domain}:approximation")
                else:
                    errors.append(f"PSF coordinate domain {psf.coordinate_domain!r} does not match input {input_domain!r}.")
            requested_radiometry = model.get("psfRadiometricDomain", psf.radiometric_domain)
            if requested_radiometry != psf.radiometric_domain:
                errors.append("PSF radiometric domain does not match the renderer's selected domain.")
    return CompatibilityReport(not errors, tuple(errors), tuple(fallbacks), profile.provenance())
