"""Composable forward image formation for single-detection refinement.

This module owns the raster/exposure/PSF/compositing/response layer (work pack
02). Geometry and camera profiles are providers: this file deliberately does
not own their calibration or parameterization. Arrays use ``[y, x]`` indexing,
integer pixel centers, normalized code values, and global image coordinates at
the geometry-provider boundary.

The renderer first integrates geometry on a deterministic subpixel lattice
and over exposure. Production local-background mode then filters the
premultiplied mask/bases, averages pixel area, composites against the
already-processed background location, and encodes once. Sharp-reference mode
composites against a synthetic latent background before spatial filtering and
pixel averaging. The production path never filters its background a second
time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, runtime_checkable

import numpy as np


Array = np.ndarray


@dataclass(frozen=True)
class GeometryEvaluation:
    """Pointwise geometry at requested image coordinates.

    ``coverage`` is fractional opacity. ``normal`` is optional and uses the
    documented camera-local convention (x right, y down, z toward camera).
    ``basis`` is optional and, when supplied, is premultiplied by coverage;
    its channel zero must equal coverage. If absent, the renderer builds the
    versioned SH basis from ``normal``.
    """

    coverage: Array
    normal: Array | None = None
    basis: Array | None = None


@runtime_checkable
class GeometryProvider(Protocol):
    """Geometry-owned interface expected by work pack 02.

    ``time_offset`` is normalized exposure time in [-0.5, 0.5]. The provider
    maps ``exposure_displacement_xy`` (pixels over the full exposure) into its
    geometry state. No frame rate or exposure duration is inferred here.
    """

    def evaluate_canonical(
        self,
        points_xy: Array,
        time_offset: float,
        geometry_state: Any,
        exposure_displacement_xy: tuple[float, float],
        basis_id: str,
    ) -> GeometryEvaluation: ...


@runtime_checkable
class ResponseModel(Protocol):
    """Camera response provider; code is normalized and input is linear light."""

    @property
    def response_id(self) -> str: ...

    def encode(self, relative_linear: Array) -> Array: ...

    def decode(self, code: Array) -> Array: ...

    def derivative(self, relative_linear: Array) -> Array: ...


@runtime_checkable
class ExposureOperator(Protocol):
    @property
    def exposure_id(self) -> str: ...

    def nodes(self, temporal_samples: int) -> tuple[Array, Array]: ...

    def covariance_px2(self, displacement_xy: tuple[float, float]) -> Array: ...


@runtime_checkable
class CameraProfile(Protocol):
    """Small view of the immutable camera profile owned by work pack 06."""

    @property
    def profile_id(self) -> str: ...

    @property
    def response_id(self) -> str: ...

    def response_for(self, response_id: str) -> ResponseModel: ...


@runtime_checkable
class SpatialOperator(Protocol):
    """Shift-invariant operator applied before pixel-area integration.

    ``support_radius_px`` returns a halo in native image pixels. ``domain``
    identifies signal space so encoded-domain kernels are not moved into the
    linear-light renderer silently.
    """

    @property
    def operator_id(self) -> str: ...

    @property
    def is_opacity_preserving(self) -> bool: ...

    @property
    def domain(self) -> str: ...

    def support_radius_px(self, sampling_scale: int) -> int: ...

    def apply(self, image: Array, sampling_scale: int) -> Array: ...


@runtime_checkable
class BackgroundCompositor(Protocol):
    @property
    def compositor_id(self) -> str: ...


@dataclass(frozen=True)
class DetectionInput:
    """Renderer view of the shared DetectionInput contract.

    Inputs are grayscale normalized code arrays in the same image domain and
    have shape [height, width]. The optional sharp background is used only by
    the synthetic/reference compositor. ``scoring_window_xyxy`` is half-open,
    patch-local (x0, y0, x1, y1), and is passed through unchanged.
    """

    observed_code: Array
    background_location_code: Array
    roi_origin_xy: tuple[int, int] = (0, 0)
    valid_mask: Array | None = None
    scoring_window_xyxy: tuple[int, int, int, int] | None = None
    sharp_background_linear: Array | None = None
    image_domain: str = "rectified"
    capture_profile_id: str | None = None
    full_image_size_wh: tuple[int, int] | None = None


@dataclass(frozen=True)
class RendererModelSpec:
    """Interchangeable renderer component IDs and fixed integration settings."""

    geometry_id: str
    basis_id: str
    exposure_id: str
    psf_id: str
    background_compositor_id: str
    response_id: str | None = None
    supersampling: int = 4
    temporal_samples: int = 257
    gaussian_truncation_sigma: float = 4.0
    max_operator_support_px: int = 128
    exposure_displacement_bound_px: float | None = None


@dataclass(frozen=True)
class RendererState:
    """Minimal renderer state adapter for the shared ParamState contract."""

    geometry_state: Any
    appearance_coefficients: Array
    exposure_displacement_xy: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True)
class RenderFlags:
    include_basis_images: bool = True
    include_appearance_jacobian: bool = False
    feature_padding_px: int = 0


@dataclass(frozen=True)
class RenderResult:
    predicted_linear: Array
    predicted_code: Array
    effective_coverage: Array
    foreground_linear: Array
    basis_images: Array | None
    valid_mask: Array
    scoring_window_xyxy: tuple[int, int, int, int]
    roi_origin_xy: tuple[int, int]
    response_id: str
    profile_id: str
    diagnostics: Mapping[str, Any]
    appearance_jacobian_linear: Array | None = None
    appearance_jacobian_code: Array | None = None
    padded_predicted_code: Array | None = None
    padded_roi_origin_xy: tuple[int, int] | None = None


@dataclass(frozen=True)
class StateJacobian:
    by_parameter_linear: Mapping[str, Array]
    by_parameter_code: Mapping[str, Array]


@dataclass(frozen=True)
class IdentityResponse:
    """Identity response with explicit normalized clipping bounds."""

    response_id: str = "identity"
    code_min: float = 0.0
    code_max: float = 1.0

    def __post_init__(self) -> None:
        if not self.response_id or not (0 <= self.code_min < self.code_max <= 1):
            raise ValueError("identity response requires an ID and valid normalized code bounds")

    def encode(self, relative_linear: Array) -> Array:
        return np.clip(np.asarray(relative_linear, dtype=np.float64), self.code_min, self.code_max)

    def decode(self, code: Array) -> Array:
        values = np.asarray(code, dtype=np.float64)
        if np.any((values < self.code_min) | (values > self.code_max)):
            raise ValueError("code values fall outside the response clipping bounds")
        return values

    def derivative(self, relative_linear: Array) -> Array:
        values = np.asarray(relative_linear, dtype=np.float64)
        return ((values >= self.code_min) & (values <= self.code_max)).astype(np.float64)


@dataclass(frozen=True)
class PowerLawResponse:
    """Explicit offset/range power-law response; no implicit gamma assumption."""

    gamma: float
    linear_max: float = 1.0
    code_min: float = 0.0
    code_max: float = 1.0
    response_id: str = "power-law"

    def __post_init__(self) -> None:
        if not np.isfinite(self.gamma) or self.gamma <= 0:
            raise ValueError("gamma must be positive and finite")
        if not np.isfinite(self.linear_max) or self.linear_max <= 0:
            raise ValueError("linear_max must be positive and finite")
        if not (0 <= self.code_min < self.code_max <= 1):
            raise ValueError("response code bounds must lie in [0,1]")
        if not self.response_id:
            raise ValueError("response_id must be nonempty")

    def encode(self, relative_linear: Array) -> Array:
        x = np.asarray(relative_linear, dtype=np.float64)
        unit = np.clip(x / self.linear_max, 0.0, 1.0)
        return self.code_min + (self.code_max - self.code_min) * np.power(unit, self.gamma)

    def decode(self, code: Array) -> Array:
        y = np.asarray(code, dtype=np.float64)
        if np.any((y < self.code_min) | (y > self.code_max)):
            raise ValueError("code values fall outside the response clipping bounds")
        unit = (y - self.code_min) / (self.code_max - self.code_min)
        return self.linear_max * np.power(unit, 1.0 / self.gamma)

    def derivative(self, relative_linear: Array) -> Array:
        x = np.asarray(relative_linear, dtype=np.float64)
        unit = np.maximum(x / self.linear_max, 0.0)
        slope = (self.code_max - self.code_min) * self.gamma / self.linear_max
        with np.errstate(divide="ignore", invalid="ignore"):
            result = slope * np.power(unit, self.gamma - 1.0)
        if self.gamma > 1:
            result = np.where(unit == 0, 0.0, result)
        result = np.where((x < 0.0) | (x >= self.linear_max), 0.0, result)
        return result


@dataclass(frozen=True)
class LUTResponse:
    """Monotone, piecewise-linear response LUT in normalized coordinates."""

    linear_knots: Array = field(repr=False)
    code_knots: Array = field(repr=False)
    response_id: str = "response-lut"

    def __post_init__(self) -> None:
        linear = np.array(self.linear_knots, dtype=np.float64, copy=True)
        code = np.array(self.code_knots, dtype=np.float64, copy=True)
        if linear.ndim != 1 or code.shape != linear.shape or len(linear) < 2:
            raise ValueError("response LUTs must be matching one-dimensional arrays with at least two knots")
        if not (np.isfinite(linear).all() and np.isfinite(code).all()):
            raise ValueError("response LUT knots must be finite")
        if np.any(np.diff(linear) <= 0) or np.any(np.diff(code) <= 0):
            raise ValueError("response LUT knots must be strictly increasing")
        if linear[0] < 0 or linear[-1] > 1 or code[0] < 0 or code[-1] > 1:
            raise ValueError("response LUT knots must lie in [0,1]")
        if not self.response_id:
            raise ValueError("response_id must be nonempty")
        linear.setflags(write=False)
        code.setflags(write=False)
        object.__setattr__(self, "linear_knots", linear)
        object.__setattr__(self, "code_knots", code)

    def encode(self, relative_linear: Array) -> Array:
        return np.interp(np.asarray(relative_linear, dtype=np.float64), self.linear_knots, self.code_knots)

    def decode(self, code: Array) -> Array:
        return np.interp(np.asarray(code, dtype=np.float64), self.code_knots, self.linear_knots)

    @property
    def code_min(self) -> float:
        return float(self.code_knots[0])

    @property
    def code_max(self) -> float:
        return float(self.code_knots[-1])

    def derivative(self, relative_linear: Array) -> Array:
        x = np.asarray(relative_linear, dtype=np.float64)
        index = np.clip(np.searchsorted(self.linear_knots, x, side="right") - 1,
                        0, len(self.linear_knots) - 2)
        slope = np.diff(self.code_knots) / np.diff(self.linear_knots)
        return np.where((x < self.linear_knots[0]) | (x > self.linear_knots[-1]), 0.0, slope[index])


@dataclass(frozen=True)
class NoExposure:
    exposure_id: str = "none"

    def nodes(self, temporal_samples: int) -> tuple[Array, Array]:
        return np.asarray([0.0]), np.asarray([1.0])

    def covariance_px2(self, displacement_xy: tuple[float, float]) -> Array:
        return np.zeros((2, 2), dtype=np.float64)


@dataclass(frozen=True)
class UniformLineExposure:
    """Uniform global-shutter line integral by fixed midpoint quadrature."""

    exposure_id: str = "uniform-line"

    def nodes(self, temporal_samples: int) -> tuple[Array, Array]:
        if temporal_samples < 1:
            raise ValueError("temporal_samples must be at least one")
        tau = (np.arange(temporal_samples, dtype=np.float64) + 0.5) / temporal_samples - 0.5
        return tau, np.full(temporal_samples, 1.0 / temporal_samples, dtype=np.float64)

    def covariance_px2(self, displacement_xy: tuple[float, float]) -> Array:
        return np.zeros((2, 2), dtype=np.float64)


@dataclass(frozen=True)
class GaussianMomentExposure:
    """Gaussian approximation with the uniform-line covariance dd^T/12."""

    exposure_id: str = "gaussian-moment"

    def nodes(self, temporal_samples: int) -> tuple[Array, Array]:
        return np.asarray([0.0]), np.asarray([1.0])

    def covariance_px2(self, displacement_xy: tuple[float, float]) -> Array:
        d = np.asarray(displacement_xy, dtype=np.float64)
        return np.outer(d, d) / 12.0


@dataclass(frozen=True)
class IdentityPSF:
    operator_id: str = "identity"
    is_opacity_preserving: bool = True
    domain: str = "linear-light"

    def support_radius_px(self, sampling_scale: int) -> int:
        return 0

    def apply(self, image: Array, sampling_scale: int) -> Array:
        return np.asarray(image, dtype=np.float64)


@dataclass(frozen=True)
class GaussianPSF:
    """Gaussian PSF with covariance in native image-pixel coordinates."""

    covariance: Array = field(repr=False)
    operator_id: str = "gaussian"
    truncation_sigma: float = 4.0
    domain: str = "linear-light"
    is_opacity_preserving: bool = True

    def __post_init__(self) -> None:
        covariance = np.array(self.covariance, dtype=np.float64, copy=True)
        if covariance.shape != (2, 2) or not np.isfinite(covariance).all():
            raise ValueError("PSF covariance must be a finite 2x2 matrix")
        covariance = 0.5 * (covariance + covariance.T)
        eigenvalues = np.linalg.eigvalsh(covariance)
        if eigenvalues.min() < -1e-10:
            raise ValueError("PSF covariance must be positive semidefinite")
        if self.truncation_sigma < 2.0 or not np.isfinite(self.truncation_sigma):
            raise ValueError("truncation_sigma must be finite and at least 2")
        if self.domain != "linear-light":
            raise ValueError("this renderer stage accepts only linear-light PSFs; encoded/effective PSFs need a post-response operator")
        covariance.setflags(write=False)
        object.__setattr__(self, "covariance", covariance)

    @classmethod
    def isotropic(cls, sigma_px: float, operator_id: str | None = None) -> "GaussianPSF":
        if sigma_px < 0 or not np.isfinite(sigma_px):
            raise ValueError("sigma_px must be finite and nonnegative")
        sigma2 = float(sigma_px) ** 2
        return cls(np.eye(2) * sigma2,
                   operator_id or f"gaussian-isotropic:{float(sigma_px):.8g}px")

    @classmethod
    def anisotropic(cls, sigma_x: float, sigma_y: float, angle_rad: float,
                    operator_id: str = "gaussian-anisotropic") -> "GaussianPSF":
        if min(sigma_x, sigma_y) < 0 or not np.isfinite([sigma_x, sigma_y, angle_rad]).all():
            raise ValueError("anisotropic PSF parameters must be finite with nonnegative sigmas")
        c, s = np.cos(angle_rad), np.sin(angle_rad)
        rotation = np.asarray([[c, -s], [s, c]])
        covariance = rotation @ np.diag([sigma_x ** 2, sigma_y ** 2]) @ rotation.T
        return cls(covariance, operator_id)

    def support_radius_px(self, sampling_scale: int) -> int:
        return _gaussian_support_radius(self.covariance, sampling_scale, self.truncation_sigma)

    def apply(self, image: Array, sampling_scale: int) -> Array:
        return _gaussian_blur_fft(image, self.covariance, sampling_scale, self.truncation_sigma)


@dataclass(frozen=True)
class LocallyConstantBackground:
    compositor_id: str = "locally-constant-background"
    is_approximate: bool = True

    def compose_local(self, background_linear: Array, coverage: Array,
                      basis_images: Array, coefficients: Array) -> Array:
        foreground = np.einsum("hwk,k->hw", basis_images, coefficients)
        return (1.0 - coverage) * background_linear + foreground


@dataclass(frozen=True)
class SharpReferenceBackground:
    compositor_id: str = "sharp-reference-background"
    is_approximate: bool = False

    def compose_sharp(self, sharp_background_linear: Array, coverage: Array,
                      basis_images: Array, coefficients: Array) -> Array:
        foreground = np.einsum("hwk,k->hw", basis_images, coefficients)
        return (1.0 - coverage) * sharp_background_linear + foreground


class RendererRegistry:
    """Stable-ID registry; providers can be replaced without changing render code."""

    def __init__(self) -> None:
        self.geometries: dict[str, GeometryProvider] = {}
        self.exposures: dict[str, Any] = {}
        self.psfs: dict[str, SpatialOperator] = {}
        self.compositors: dict[str, Any] = {}

    @staticmethod
    def _register(group: dict[str, Any], key: str, value: Any) -> None:
        if not key or key in group:
            raise ValueError(f"empty or duplicate renderer component ID: {key!r}")
        group[key] = value

    def register_geometry(self, geometry_id: str, provider: GeometryProvider) -> None:
        self._register(self.geometries, geometry_id, provider)

    def register_exposure(self, exposure: Any) -> None:
        self._register(self.exposures, exposure.exposure_id, exposure)

    def register_psf(self, psf: SpatialOperator) -> None:
        self._register(self.psfs, psf.operator_id, psf)

    def register_compositor(self, compositor: Any) -> None:
        self._register(self.compositors, compositor.compositor_id, compositor)

    @classmethod
    def with_core_operators(cls) -> "RendererRegistry":
        registry = cls()
        registry.register_exposure(NoExposure())
        registry.register_exposure(UniformLineExposure())
        registry.register_exposure(GaussianMomentExposure())
        registry.register_psf(IdentityPSF())
        registry.register_compositor(LocallyConstantBackground())
        registry.register_compositor(SharpReferenceBackground())
        return registry


def sh_basis_from_normals(normal: Array, coverage: Array, basis_id: str) -> Array:
    """Build coverage-premultiplied SH0/1/2 channels in the shared order."""
    n = np.asarray(normal, dtype=np.float64)
    m = np.asarray(coverage, dtype=np.float64)
    if n.shape != m.shape + (3,):
        raise ValueError("normal must have shape coverage.shape + (3,)")
    n = np.nan_to_num(n, nan=0.0, posinf=0.0, neginf=0.0)
    nx, ny, nz = n[..., 0], n[..., 1], n[..., 2]
    channels = [np.ones_like(m)]
    if basis_id in ("sh1", "sh2"):
        channels.extend([nx, ny, nz])
    elif basis_id != "sh0":
        raise ValueError(f"unsupported basis ID {basis_id!r}; expected sh0, sh1, or sh2")
    if basis_id == "sh2":
        channels.extend([nx * ny, nx * nz, ny * nz, nx * nx - ny * ny, 3.0 * nz * nz - 1.0])
    return np.stack(channels, axis=-1) * m[..., None]


def _gaussian_blur_fft(image: Array, covariance_px2: Array, sampling_scale: int,
                       truncation_sigma: float,
                       fixed_support_px: int | None = None) -> Array:
    """Apply a normalized sampled Gaussian using FFT convolution.

    Covariance is scaled into the high-resolution raster. The finite kernel is
    truncated at ``truncation_sigma`` times the largest standard deviation and
    explicitly normalized to unit mass. FFT convolution keeps the cost bounded
    for long motion kernels; the renderer supplies a matching spatial halo and
    crops it after filtering.
    """
    values = np.asarray(image, dtype=np.float64)
    covariance = np.asarray(covariance_px2, dtype=np.float64) * (sampling_scale ** 2)
    eigenvalues = np.linalg.eigvalsh(covariance)
    if eigenvalues.max() <= 1e-16:
        return values
    fixed_radius = (int(fixed_support_px * sampling_scale)
                    if fixed_support_px is not None else None)
    if abs(covariance[0, 1]) <= 1e-14:
        # Axis-aligned isotropic/anisotropic kernels are exactly separable.
        kernel_x = _sampled_1d_gaussian(covariance[0, 0], truncation_sigma, fixed_radius)
        kernel_y = _sampled_1d_gaussian(covariance[1, 1], truncation_sigma, fixed_radius)
        return _circular_convolve_axis(
            _circular_convolve_axis(values, kernel_x, axis=1), kernel_y, axis=0)
    # A rotated rank-one motion covariance needs a very small normal variance
    # to form a stable sampled line kernel. The added variance is below 0.006
    # native px^2 at the default 4x raster and is reported to callers.
    if eigenvalues.min() <= 1e-14:
        covariance = covariance + np.eye(2) * (0.15 ** 2)
        eigenvalues = np.linalg.eigvalsh(covariance)
    radius = (fixed_radius if fixed_radius is not None else
              int(np.ceil(truncation_sigma * np.sqrt(eigenvalues.max()))))
    if radius == 0:
        return values
    coords = np.arange(-radius, radius + 1, dtype=np.float64)
    xx, yy = np.meshgrid(coords, coords)
    points = np.stack([xx, yy], axis=-1)
    inverse = np.linalg.inv(covariance)
    exponent = -0.5 * np.einsum("...i,ij,...j->...", points, inverse, points)
    kernel = np.exp(np.maximum(exponent, -745.0))
    mass = float(kernel.sum())
    if not np.isfinite(mass) or mass <= 0:
        raise ValueError("Gaussian kernel normalization failed")
    kernel /= mass

    h, w = values.shape[:2]
    if kernel.shape[0] > h or kernel.shape[1] > w:
        raise ValueError("Gaussian support exceeds expanded renderer image; increase ROI or reduce blur")
    periodic_kernel = np.zeros((h, w), dtype=np.float64)
    kh, kw = kernel.shape
    periodic_kernel[:kh, :kw] = kernel
    periodic_kernel = np.roll(periodic_kernel, (-radius, -radius), axis=(0, 1))
    transfer = np.fft.fft2(periodic_kernel)
    axes = (0, 1)
    spectrum = np.fft.fft2(values, axes=axes)
    if values.ndim == 3:
        transfer = transfer[..., None]
    blurred = np.fft.ifft2(spectrum * transfer, axes=axes).real
    return np.asarray(blurred, dtype=np.float64)


def _gaussian_support_radius(covariance_px2: Array, sampling_scale: int,
                             truncation_sigma: float) -> int:
    covariance = np.asarray(covariance_px2, dtype=np.float64) * (sampling_scale ** 2)
    eigenvalues = np.linalg.eigvalsh(covariance)
    if eigenvalues.max() <= 1e-16:
        return 0
    if eigenvalues.min() <= 1e-14 and abs(covariance[0, 1]) > 1e-14:
        covariance = covariance + np.eye(2) * (0.15 ** 2)
    highres_radius = int(np.ceil(truncation_sigma * np.sqrt(np.linalg.eigvalsh(covariance).max())))
    return int(np.ceil(highres_radius / sampling_scale))


def _sampled_1d_gaussian(variance: float, truncation_sigma: float,
                         fixed_radius: int | None = None) -> Array:
    if variance <= 1e-16 and fixed_radius is None:
        return np.ones(1, dtype=np.float64)
    radius = (fixed_radius if fixed_radius is not None else
              int(np.ceil(truncation_sigma * np.sqrt(variance))))
    if variance <= 1e-16:
        kernel = np.zeros(2 * radius + 1, dtype=np.float64)
        kernel[radius] = 1.0
        return kernel
    x = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (x * x) / variance)
    kernel /= kernel.sum()
    return kernel


def _circular_convolve_axis(values: Array, kernel: Array, axis: int) -> Array:
    """Normalized 1D convolution along one axis using NumPy's FFT only.

    The image is expanded by at least the finite kernel support before calling
    this helper, so periodic wrap is confined to the unused outer halo.
    """
    values = np.asarray(values, dtype=np.float64)
    kernel = np.asarray(kernel, dtype=np.float64)
    length = values.shape[axis]
    if len(kernel) > length:
        raise ValueError("separable kernel support exceeds expanded renderer image")
    radius = (len(kernel) - 1) // 2
    periodic_kernel = np.zeros(length, dtype=np.float64)
    periodic_kernel[:len(kernel)] = kernel
    periodic_kernel = np.roll(periodic_kernel, -radius)
    reshape = [1] * values.ndim
    reshape[axis] = length
    transfer = np.fft.fft(periodic_kernel).reshape(reshape)
    return np.fft.ifft(np.fft.fft(values, axis=axis) * transfer, axis=axis).real


def _pixel_average(highres: Array, sampling_scale: int) -> Array:
    h, w = highres.shape[:2]
    if h % sampling_scale or w % sampling_scale:
        raise ValueError("high-resolution raster dimensions must be divisible by sampling scale")
    if highres.ndim == 2:
        return highres.reshape(h // sampling_scale, sampling_scale,
                               w // sampling_scale, sampling_scale).mean(axis=(1, 3))
    k = highres.shape[2]
    return highres.reshape(h // sampling_scale, sampling_scale,
                           w // sampling_scale, sampling_scale, k).mean(axis=(1, 3))


def _crop_native(image: Array, margin: int, height: int, width: int) -> Array:
    return image[margin:margin + height, margin:margin + width, ...]


def _expected_basis_channels(basis_id: str) -> int:
    try:
        return {"sh0": 1, "sh1": 4, "sh2": 9}[basis_id]
    except KeyError as exc:
        raise ValueError(f"unsupported basis ID {basis_id!r}; expected sh0, sh1, or sh2") from exc


class ForwardRenderer:
    """Renderer implementation behind the shared ``render(...)`` interface."""

    def __init__(self, registry: RendererRegistry) -> None:
        self.registry = registry

    def render(self, input: DetectionInput, camera: CameraProfile,
               model: RendererModelSpec, state: RendererState,
               flags: RenderFlags = RenderFlags()) -> RenderResult:
        height, width = _validate_input(input)
        if model.supersampling < 2:
            raise ValueError("supersampling must be at least two for area-integrated silhouettes")
        if model.temporal_samples < 1:
            raise ValueError("temporal_samples must be at least one")
        if model.temporal_samples > 4097:
            raise ValueError("temporal_samples exceeds the supported fixed-quadrature cap of 4097")
        if flags.feature_padding_px < 0:
            raise ValueError("feature_padding_px cannot be negative")
        if model.max_operator_support_px < 0:
            raise ValueError("max_operator_support_px cannot be negative")
        if model.gaussian_truncation_sigma < 2 or not np.isfinite(model.gaussian_truncation_sigma):
            raise ValueError("gaussian_truncation_sigma must be finite and at least 2")

        geometry = _get(self.registry.geometries, model.geometry_id, "geometry")
        exposure = _get(self.registry.exposures, model.exposure_id, "exposure")
        psf = _get(self.registry.psfs, model.psf_id, "PSF")
        compositor = _get(self.registry.compositors, model.background_compositor_id, "compositor")
        response_id, response = _resolve_response(camera, model.response_id)
        profile_id = str(getattr(camera, "profile_id", "unknown-profile"))
        if input.capture_profile_id and input.capture_profile_id != profile_id:
            raise ValueError("input capture_profile_id does not match the selected camera profile")
        camera_domain = getattr(camera, "image_domain", None)
        if camera_domain and camera_domain != input.image_domain:
            raise ValueError("input and camera profile image domains do not match")
        if not bool(getattr(psf, "is_opacity_preserving", False)):
            raise ValueError("pre-composite PSF must preserve nonnegative opacity; signed sharpening kernels are unsupported")
        if getattr(psf, "domain", "linear-light") != "linear-light":
            raise ValueError("pre-composite PSF must be defined in linear light; encoded-domain kernels need a post-response operator")
        if getattr(geometry, "motion_is_embedded", False) and model.exposure_id != "none":
            raise ValueError("geometry already embeds motion; explicit exposure would double-count blur")

        coefficients = np.asarray(state.appearance_coefficients, dtype=np.float64)
        expected_channels = _expected_basis_channels(model.basis_id)
        if coefficients.ndim != 1 or len(coefficients) != expected_channels:
            raise ValueError(f"{model.basis_id} requires {expected_channels} appearance coefficients")
        if not np.isfinite(coefficients).all():
            raise ValueError("appearance coefficients must be finite")
        displacement = np.asarray(state.exposure_displacement_xy, dtype=np.float64)
        if displacement.shape != (2,) or not np.isfinite(displacement).all():
            raise ValueError("exposure displacement must be a finite (dx,dy) pair")
        motion_length = float(np.linalg.norm(displacement))
        displacement_bound = model.exposure_displacement_bound_px
        if displacement_bound is not None and (not np.isfinite(displacement_bound) or displacement_bound < 0):
            raise ValueError("exposure_displacement_bound_px must be finite and nonnegative")
        if (model.exposure_id == "gaussian-moment" and displacement_bound is not None and
                motion_length > displacement_bound + 1e-12):
            raise ValueError("exposure displacement exceeds the model's fixed Gaussian support bound")

        sampling = model.supersampling
        gaussian_motion_covariance = np.asarray(exposure.covariance_px2(tuple(displacement)), dtype=np.float64)
        if gaussian_motion_covariance.shape != (2, 2):
            raise ValueError("exposure covariance must be 2x2")
        support_motion_covariance = gaussian_motion_covariance
        if model.exposure_id == "gaussian-moment" and displacement_bound is not None:
            support_motion_covariance = np.eye(2) * (displacement_bound ** 2 / 12.0)
        if isinstance(psf, GaussianPSF):
            gaussian_covariance = psf.covariance + gaussian_motion_covariance
            extra_spatial = None
            gaussian_truncation = max(psf.truncation_sigma, model.gaussian_truncation_sigma)
            support_radius = _gaussian_support_radius(
                psf.covariance + support_motion_covariance, sampling, gaussian_truncation)
            gaussian_kernel_support_px = support_radius
        else:
            custom_radius = psf.support_radius_px(sampling)
            if isinstance(custom_radius, bool) or int(custom_radius) != custom_radius or custom_radius < 0:
                raise ValueError("spatial operator support radius must be a nonnegative integer")
            gaussian_covariance = gaussian_motion_covariance
            extra_spatial = psf
            support_radius = int(custom_radius) + _gaussian_support_radius(
                support_motion_covariance, sampling, model.gaussian_truncation_sigma)
            gaussian_kernel_support_px = _gaussian_support_radius(
                support_motion_covariance, sampling, model.gaussian_truncation_sigma)
            gaussian_truncation = model.gaussian_truncation_sigma

        if support_radius > model.max_operator_support_px:
            raise ValueError(
                f"spatial operator support {support_radius}px exceeds configured cap "
                f"{model.max_operator_support_px}px; raise the cap deliberately or use another model")

        total_pad = support_radius + flags.feature_padding_px
        origin_x, origin_y = input.roi_origin_xy
        coordinates = _subpixel_grid(height, width, total_pad, sampling, origin_x, origin_y)
        high_h, high_w = coordinates.shape[:2]
        nodes, weights = exposure.nodes(model.temporal_samples)
        nodes = np.asarray(nodes, dtype=np.float64)
        weights = np.asarray(weights, dtype=np.float64)
        if (nodes.ndim != 1 or weights.shape != nodes.shape or len(nodes) == 0 or
                not np.isfinite(nodes).all() or not np.isfinite(weights).all() or
                np.any(nodes < -0.5 - 1e-12) or np.any(nodes > 0.5 + 1e-12) or
                np.any(weights < 0.0) or not np.isclose(weights.sum(), 1.0, atol=1e-12, rtol=0.0)):
            raise ValueError("exposure quadrature must have finite nodes in [-0.5,0.5] and normalized nonnegative weights")
        coverage_high = np.zeros((high_h, high_w), dtype=np.float64)
        basis_high = np.zeros((high_h, high_w, expected_channels), dtype=np.float64)
        for tau, weight in zip(nodes, weights):
            evaluation = geometry.evaluate_canonical(
                coordinates, float(tau), state.geometry_state,
                (float(displacement[0]), float(displacement[1])), model.basis_id)
            coverage, basis = _evaluate_geometry(evaluation, model.basis_id, expected_channels)
            if coverage.shape != (high_h, high_w):
                raise ValueError("geometry provider returned arrays with a shape different from points_xy")
            coverage_high += float(weight) * coverage
            basis_high += float(weight) * basis

        # Preserve the integrated (pre-spatial-operator) images for the sharp
        # reference compositor. Filtering mask/basis separately is only exact
        # for the locally-constant-background approximation.
        coverage_integrated = coverage_high
        basis_integrated = basis_high

        if np.any(coverage_high < -1e-6) or np.any(coverage_high > 1.0 + 1e-6):
            raise ValueError("integrated geometry coverage fell outside [0,1]")
        coverage_high = np.clip(coverage_high, 0.0, 1.0)

        # Gaussian spatial operators commute under this global-shutter model.
        # Combine covariance once; non-Gaussian profile operators remain plug-ins.
        if np.any(gaussian_covariance):
            coverage_high = _gaussian_blur_fft(
                coverage_high, gaussian_covariance, sampling, gaussian_truncation,
                fixed_support_px=gaussian_kernel_support_px)
            basis_high = _gaussian_blur_fft(
                basis_high, gaussian_covariance, sampling, gaussian_truncation,
                fixed_support_px=gaussian_kernel_support_px)
        if extra_spatial is not None:
            coverage_high = extra_spatial.apply(coverage_high, sampling)
            basis_high = extra_spatial.apply(basis_high, sampling)
        if coverage_high.shape != (high_h, high_w) or basis_high.shape != (high_h, high_w, expected_channels):
            raise ValueError("spatial operator changed the coverage/basis image shape")
        coverage_high, basis_high = _validate_spatial_result(coverage_high, basis_high)

        local_composition = getattr(compositor, "compose_local", None)
        sharp_composition = getattr(compositor, "compose_sharp", None)
        if callable(local_composition):
            coverage_native = _pixel_average(coverage_high, sampling)
            basis_native = _pixel_average(basis_high, sampling)
            native_background = response.decode(input.background_location_code)
            native_background = np.pad(
                native_background,
                ((total_pad, total_pad), (total_pad, total_pad)),
                mode="edge")
            native_foreground = np.einsum("hwk,k->hw", basis_native, coefficients)
            predicted_native = np.asarray(local_composition(
                native_background, coverage_native, basis_native, coefficients), dtype=np.float64)
            if (predicted_native.shape != native_background.shape or
                    predicted_native.shape != (height + 2 * total_pad, width + 2 * total_pad) or
                    not np.isfinite(predicted_native).all()):
                raise ValueError("background compositor returned an invalid linear prediction")
            edge_diagnostics = _background_edge_diagnostics(native_background, coverage_native)
        elif callable(sharp_composition):
            if input.sharp_background_linear is None:
                raise ValueError("sharp-reference compositor requires sharp_background_linear")
            sharp = np.asarray(input.sharp_background_linear, dtype=np.float64)
            if not np.isfinite(sharp).all():
                raise ValueError("sharp reference background must be finite")
            padded_sharp = np.pad(sharp, ((total_pad, total_pad), (total_pad, total_pad)), mode="edge")
            sharp_high = np.repeat(np.repeat(padded_sharp, sampling, axis=0), sampling, axis=1)
            composite_high = np.asarray(sharp_composition(
                sharp_high, coverage_integrated, basis_integrated, coefficients), dtype=np.float64)
            # The reference path filters the synthetic latent composite, never
            # the already-processed production background-location input.
            if np.any(gaussian_covariance):
                composite_high = _gaussian_blur_fft(
                    composite_high, gaussian_covariance, sampling, gaussian_truncation,
                    fixed_support_px=gaussian_kernel_support_px)
            if extra_spatial is not None:
                composite_high = extra_spatial.apply(composite_high, sampling)
            predicted_all = _pixel_average(composite_high, sampling)
            coverage_native = _pixel_average(coverage_high, sampling)
            basis_native = _pixel_average(basis_high, sampling)
            predicted_native = predicted_all
            if predicted_native.shape != (height + 2 * total_pad, width + 2 * total_pad):
                raise ValueError("sharp compositor changed the image shape")
            native_foreground = np.einsum("hwk,k->hw", basis_native, coefficients)
            edge_diagnostics = {
                "edge_crossing_risk": False,
                "edge_pixels_in_coverage": 0,
                "max_background_gradient_linear_per_px": 0.0,
                "meaning": "sharp-background reference compositor used",
            }
        else:
            raise ValueError(f"unsupported compositor implementation {type(compositor).__name__}")

        # Crop the operator halo, keeping optional feature context around the
        # fixed input patch. Pixel integration happened before this native crop.
        native_predicted = _crop_native(predicted_native, support_radius,
                                        height + 2 * flags.feature_padding_px,
                                        width + 2 * flags.feature_padding_px)
        native_coverage = _crop_native(coverage_native, support_radius,
                                       height + 2 * flags.feature_padding_px,
                                       width + 2 * flags.feature_padding_px)
        native_basis = _crop_native(basis_native, support_radius,
                                    height + 2 * flags.feature_padding_px,
                                    width + 2 * flags.feature_padding_px)
        native_foreground = _crop_native(native_foreground, support_radius,
                                         height + 2 * flags.feature_padding_px,
                                         width + 2 * flags.feature_padding_px)
        feature_pad = flags.feature_padding_px
        output_slice = (slice(feature_pad, feature_pad + height),
                        slice(feature_pad, feature_pad + width))
        predicted_linear = native_predicted[output_slice]
        encoded_native = np.asarray(response.encode(native_predicted), dtype=np.float64)
        if encoded_native.shape != native_predicted.shape or not np.isfinite(encoded_native).all():
            raise ValueError("camera response returned a nonfinite code image or changed its shape")
        if np.any((encoded_native < -1e-8) | (encoded_native > 1.0 + 1e-8)):
            raise ValueError("camera response returned code values outside normalized [0,1]")
        predicted_code = encoded_native[output_slice]
        effective_coverage = native_coverage[output_slice]
        foreground_linear = native_foreground[output_slice]
        basis_images = native_basis[output_slice] if flags.include_basis_images else None
        valid_mask = (np.ones((height, width), dtype=bool) if input.valid_mask is None
                      else np.asarray(input.valid_mask, dtype=bool).copy())
        appearance_jacobian_linear = native_basis[output_slice].copy() if flags.include_appearance_jacobian else None
        response_slope = _response_derivative(response, predicted_linear)
        appearance_jacobian_code = (
            native_basis[output_slice] * response_slope[..., None]
            if flags.include_appearance_jacobian and response_slope is not None else None)

        padded_code = encoded_native if feature_pad else None
        padded_origin = (origin_x - feature_pad, origin_y - feature_pad) if feature_pad else None
        sample_step_highres = (motion_length * sampling / max(1, len(nodes))
                               if model.exposure_id == "uniform-line" else 0.0)
        score_window = input.scoring_window_xyxy or (0, 0, width, height)
        sx0, sy0, sx1, sy1 = score_window
        score_clearance = min(sx0, sy0, width - sx1, height - sy1)
        diagnostics = {
            "status": "ok",
            "model_ids": {
                "geometry": model.geometry_id,
                "basis": model.basis_id,
                "exposure": model.exposure_id,
                "psf": model.psf_id,
                "compositor": model.background_compositor_id,
                "response": response_id,
            },
            "profile_id": profile_id,
            "image_domain": input.image_domain,
            "capture_profile_id": input.capture_profile_id,
            "calibration_component_provenance": getattr(camera, "component_provenance", {}),
            "psf_domain": getattr(psf, "domain", "linear-light"),
            "geometry_provenance": getattr(geometry, "provenance", "provider-defined"),
            "psf_provenance": getattr(psf, "provenance", "provider-defined"),
            "response_provenance": getattr(response, "provenance", "provider-defined"),
            "response_clipping_bounds": [
                float(getattr(response, "code_min", 0.0)),
                float(getattr(response, "code_max", 1.0)),
            ],
            "supersampling": sampling,
            "temporal_samples_used": int(len(nodes)),
            "exposure_displacement_xy_px": displacement.tolist(),
            "exposure_blur_sign_ambiguous": model.exposure_id in ("uniform-line", "gaussian-moment"),
            "zero_blur_orientation_unobservable": bool(
                model.exposure_id == "gaussian-moment" and motion_length <= 1e-12),
            "temporal_sample_step_highres_px": sample_step_highres,
            "temporal_sampling_limited": bool(sample_step_highres > 1.0),
            "spatial_operator_support_px": int(support_radius),
            "support_padding_state_dependent": bool(
                model.exposure_id == "gaussian-moment" and displacement_bound is None and motion_length > 0),
            "exposure_displacement_bound_px": displacement_bound,
            "gaussian_operator_dc_gain": 1.0,
            "gaussian_truncation_sigma": gaussian_truncation,
            "psf_and_motion_covariance_px2": gaussian_covariance.tolist(),
            "rank_one_gaussian_regularization_px2": (
                0.15 ** 2 / sampling ** 2
                if (np.linalg.eigvalsh(gaussian_covariance).min() <= 1e-14 and
                    abs(gaussian_covariance[0, 1]) > 1e-14) else 0.0),
            "background_compositor_is_approximate": bool(getattr(compositor, "is_approximate", False)),
            "background_not_reblurred": callable(local_composition),
            "boundary_model_mismatch": edge_diagnostics,
            "scoring_window_halo_clearance_px": int(score_clearance),
            "sharp_reference_background_padding_risk": bool(
                callable(sharp_composition) and score_clearance < support_radius),
            "linear_values_outside_normalized_range": int(np.count_nonzero(
                (predicted_linear < 0.0) | (predicted_linear > 1.0))),
            "predicted_code_at_clipping_bound_count": int(np.count_nonzero(
                (predicted_code <= float(getattr(response, "code_min", 0.0))) |
                (predicted_code >= float(getattr(response, "code_max", 1.0))))),
            "score_window_and_mask_fixed": True,
            "roi_coordinates_global_xy": True,
        }
        if flags.include_appearance_jacobian and response_slope is None:
            diagnostics["appearance_code_jacobian_status"] = "response derivative unavailable"
        if not np.any(displacement) and model.exposure_id != "none":
            diagnostics["motion_orientation_unobservable"] = True

        return RenderResult(
            predicted_linear=predicted_linear,
            predicted_code=predicted_code,
            effective_coverage=effective_coverage,
            foreground_linear=foreground_linear,
            basis_images=basis_images,
            valid_mask=valid_mask,
            scoring_window_xyxy=score_window,
            roi_origin_xy=(int(origin_x), int(origin_y)),
            response_id=response_id,
            profile_id=profile_id,
            diagnostics=diagnostics,
            appearance_jacobian_linear=appearance_jacobian_linear,
            appearance_jacobian_code=appearance_jacobian_code,
            padded_predicted_code=padded_code,
            padded_roi_origin_xy=padded_origin,
        )

    def finite_difference_state_jacobian(
        self,
        input: DetectionInput,
        camera: CameraProfile,
        model: RendererModelSpec,
        perturbations: Mapping[str, tuple[RendererState, RendererState, float]],
    ) -> StateJacobian:
        """Numerical reference Jacobian for caller-supplied fixed-support states.

        Each mapping value is ``(minus_state, plus_state, parameter_step)``.
        Geometry/parameter layouts remain owned by the shared contract. This
        helper keeps input, model, ROI, mask and scoring set identical across
        both renders and returns derivatives of linear and encoded prediction.
        """
        by_linear: dict[str, Array] = {}
        by_code: dict[str, Array] = {}
        for name, (minus_state, plus_state, step) in perturbations.items():
            if not np.isfinite(step) or step <= 0:
                raise ValueError(f"finite-difference step for {name!r} must be positive")
            minus = self.render(input, camera, model, minus_state,
                                RenderFlags(include_basis_images=False))
            plus = self.render(input, camera, model, plus_state,
                               RenderFlags(include_basis_images=False))
            if (minus.predicted_code.shape != plus.predicted_code.shape or
                    not np.array_equal(minus.valid_mask, plus.valid_mask) or
                    minus.scoring_window_xyxy != plus.scoring_window_xyxy or
                    minus.roi_origin_xy != plus.roi_origin_xy):
                raise RuntimeError("finite-difference render changed fixed support or scoring set")
            by_linear[name] = (plus.predicted_linear - minus.predicted_linear) / (2.0 * step)
            by_code[name] = (plus.predicted_code - minus.predicted_code) / (2.0 * step)
        return StateJacobian(by_linear, by_code)


def _validate_input(input: DetectionInput) -> tuple[int, int]:
    observed = np.asarray(input.observed_code)
    background = np.asarray(input.background_location_code)
    if observed.ndim != 2 or background.shape != observed.shape:
        raise ValueError("observed_code and background_location_code must be matching [y,x] arrays")
    if observed.size == 0 or not np.isfinite(observed).all() or not np.isfinite(background).all():
        raise ValueError("input images must be nonempty and finite")
    for label, values in (("observed_code", observed), ("background_location_code", background)):
        if np.any((values < 0.0) | (values > 1.0)):
            raise ValueError(f"{label} must use normalized [0,1] code values")
    if input.valid_mask is not None and np.shape(input.valid_mask) != observed.shape:
        raise ValueError("valid_mask shape must match input image arrays")
    if input.valid_mask is not None:
        mask_values = np.asarray(input.valid_mask)
        if mask_values.dtype != np.bool_ and not np.isin(mask_values, [0, 1]).all():
            raise ValueError("valid_mask must be boolean or contain only 0/1")
    if (len(input.roi_origin_xy) != 2 or
            any(isinstance(v, bool) or int(v) != v for v in input.roi_origin_xy)):
        raise ValueError("roi_origin_xy must contain integer global x,y coordinates")
    if not isinstance(input.image_domain, str) or not input.image_domain:
        raise ValueError("image_domain must be an explicit nonempty string")
    h, w = observed.shape
    window = input.scoring_window_xyxy or (0, 0, w, h)
    x0, y0, x1, y1 = window
    if any(isinstance(v, bool) or int(v) != v for v in window):
        raise ValueError("scoring_window_xyxy values must be integer pixel coordinates")
    if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
        raise ValueError("scoring_window_xyxy must be a nonempty half-open window inside the input patch")
    if input.sharp_background_linear is not None and np.shape(input.sharp_background_linear) != observed.shape:
        raise ValueError("sharp_background_linear shape must match input image arrays")
    if input.sharp_background_linear is not None and not np.isfinite(input.sharp_background_linear).all():
        raise ValueError("sharp_background_linear must be finite")
    if input.sharp_background_linear is not None and np.any(np.asarray(input.sharp_background_linear) < 0):
        raise ValueError("sharp_background_linear must be nonnegative radiance")
    if input.full_image_size_wh is not None:
        if (len(input.full_image_size_wh) != 2 or
                any(isinstance(v, bool) or int(v) != v or v <= 0 for v in input.full_image_size_wh)):
            raise ValueError("full_image_size_wh must be a positive (width,height) pair")
        full_width, full_height = input.full_image_size_wh
        origin_x, origin_y = input.roi_origin_xy
        if origin_x < 0 or origin_y < 0 or origin_x + w > full_width or origin_y + h > full_height:
            raise ValueError("input ROI origin and shape fall outside full_image_size_wh")
    return h, w


def _subpixel_grid(height: int, width: int, pad: int, scale: int,
                   origin_x: int, origin_y: int) -> Array:
    offset = (np.arange(scale, dtype=np.float64) + 0.5) / scale - 0.5
    x_native = np.arange(-pad, width + pad, dtype=np.float64) + origin_x
    y_native = np.arange(-pad, height + pad, dtype=np.float64) + origin_y
    x = (x_native[:, None] + offset[None, :]).reshape(-1)
    y = (y_native[:, None] + offset[None, :]).reshape(-1)
    xx, yy = np.meshgrid(x, y)
    return np.stack([xx, yy], axis=-1)


def _evaluate_geometry(evaluation: GeometryEvaluation, basis_id: str,
                       expected_channels: int) -> tuple[Array, Array]:
    coverage = np.asarray(evaluation.coverage, dtype=np.float64)
    if coverage.ndim != 2 or not np.isfinite(coverage).all():
        raise ValueError("geometry coverage must be a finite [y,x] array")
    if evaluation.basis is not None:
        basis = np.asarray(evaluation.basis, dtype=np.float64)
        if basis.shape != coverage.shape + (expected_channels,) or not np.isfinite(basis).all():
            raise ValueError("geometry basis image has the wrong shape or contains nonfinite values")
        if not np.allclose(basis[..., 0], coverage, rtol=0, atol=1e-6):
            raise ValueError("basis channel zero must be coverage")
    elif evaluation.normal is not None:
        basis = sh_basis_from_normals(evaluation.normal, coverage, basis_id)
    else:
        raise ValueError("geometry provider must return basis images or surface normals")
    if np.any(coverage < -1e-6) or np.any(coverage > 1.0 + 1e-6):
        raise ValueError("pointwise geometry coverage must lie in [0,1]")
    return np.clip(coverage, 0.0, 1.0), basis


def _validate_spatial_result(coverage: Array, basis: Array) -> tuple[Array, Array]:
    coverage = np.asarray(coverage, dtype=np.float64)
    basis = np.asarray(basis, dtype=np.float64)
    if not np.isfinite(coverage).all() or not np.isfinite(basis).all():
        raise ValueError("spatial operator returned nonfinite image values")
    if np.min(coverage) < -1e-4 or np.max(coverage) > 1.0 + 1e-4:
        raise ValueError("spatial operator produced substantial out-of-range opacity")
    if not np.allclose(basis[..., 0], coverage, rtol=0.0, atol=1e-4):
        raise ValueError("spatial operator must preserve basis[0] == coverage")
    coverage = np.clip(coverage, 0.0, 1.0)
    basis = basis.copy()
    basis[..., 0] = coverage
    return coverage, basis


def _background_edge_diagnostics(background_linear: Array, coverage: Array) -> dict[str, Any]:
    gy = np.zeros_like(background_linear)
    gx = np.zeros_like(background_linear)
    if background_linear.shape[0] > 1:
        gy = np.gradient(background_linear, axis=0)
    if background_linear.shape[1] > 1:
        gx = np.gradient(background_linear, axis=1)
    gradient = np.hypot(gx, gy)
    support = coverage > 1e-3
    # 1% relative radiance per pixel is a visible edge-risk threshold, not an
    # estimate of compositor bias; the local model cannot recover sharp truth.
    edge = support & (gradient > 0.01)
    return {
        "edge_crossing_risk": bool(np.any(edge)),
        "edge_pixels_in_coverage": int(np.count_nonzero(edge)),
        "max_background_gradient_linear_per_px": float(np.max(gradient[support])) if np.any(support) else 0.0,
        "edge_risk_threshold_linear_per_px": 0.01,
        "meaning": "processed-background gradient indicates possible local-compositor mismatch; bias is not measured",
    }


def _get(group: Mapping[str, Any], key: str, kind: str) -> Any:
    try:
        return group[key]
    except KeyError as exc:
        raise ValueError(f"unknown {kind} ID {key!r}") from exc


def _resolve_response(camera: CameraProfile, requested_id: str | None) -> tuple[str, ResponseModel]:
    response_id = requested_id or getattr(camera, "response_id", None)
    if not response_id:
        raise ValueError("a response ID is required from the model or camera profile")
    resolver = getattr(camera, "response_for", None)
    if callable(resolver):
        response = resolver(response_id)
    else:
        response = getattr(camera, "response", None)
        if response is None or getattr(response, "response_id", None) != response_id:
            raise ValueError(f"camera profile does not provide response {response_id!r}")
    if not callable(getattr(response, "encode", None)) or not callable(getattr(response, "decode", None)):
        raise TypeError("camera response provider must implement encode and decode")
    actual_id = getattr(response, "response_id", response_id)
    if actual_id != response_id:
        raise ValueError(f"camera profile resolved response {actual_id!r} for requested ID {response_id!r}")
    return str(response_id), response


def _response_derivative(response: ResponseModel, relative_linear: Array) -> Array | None:
    derivative = getattr(response, "derivative", None)
    if not callable(derivative):
        return None
    values = np.asarray(derivative(relative_linear), dtype=np.float64)
    if values.shape != np.shape(relative_linear) or not np.isfinite(values).all():
        return None
    return values
