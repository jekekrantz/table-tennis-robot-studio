"""Independent, deterministic synthetic truth for single-ball refinement.

This module intentionally does not import the production renderer, fitter,
camera-calibration tool, or production ball image model.  It constructs a
sharp scene at high spatial resolution, occludes the background with the
foreground before filtering, integrates exposure, applies an optical PSF,
integrates sensor pixels, then applies response, quantization, and noise.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from pathlib import Path
from typing import Any
import json

import numpy as np
from scipy.ndimage import convolve
from scipy.special import gamma as gamma_function


TRUTH_SCHEMA = "photometric-synthetic-truth-v1"
INPUT_SCHEMA = "photometric-detection-input-v1"
PROFILE_SCHEMA = "photometric-camera-profile-v1"
MODEL_SCHEMA = "photometric-model-spec-v1"


@dataclass(frozen=True)
class FixtureSpec:
    """One reproducible rendering condition; arrays use [y, x] order.

    Pixel centers are integer coordinates. ``patch_width`` and
    ``patch_height`` describe the ROI dimensions; ``roi_origin_xy`` is its
    integer full-image origin. Blur displacement is the signed center-to-center
    motion over the exact exposure duration. Its direction is unobservable for
    a symmetric line exposure, so evaluation uses unsigned error.
    """

    case_id: str = "stationary-flat-8px"
    patch_width: int = 64
    patch_height: int = 64
    roi_origin_xy: tuple[int, int] = (256, 192)
    full_image_size: tuple[int, int] = (1280, 720)  # width, height
    diameter_px: float = 8.0
    center_offset_from_patch_center_xy: tuple[float, float] = (0.0, 0.0)
    subpixel_center_xy: tuple[float, float] = (0.0, 0.0)
    candidate_offset_xy: tuple[float, float] = (0.75, -0.5)
    candidate_radius_scale: float = 1.15
    candidate_blur_px: tuple[float, float] | None = None
    ball_present: bool = True
    exposure_seconds: float = 0.004
    displacement_px: tuple[float, float] = (0.0, 0.0)
    exposure_samples: int = 9
    rolling_shutter_span_exposure: float = 0.0
    radius_change_fraction: float = 0.0
    background_kind: str = "gradient"  # flat, gradient, edge, texture
    background_level: float = 0.42
    background_gradient_xy: tuple[float, float] = (0.0015, -0.0008)
    background_edge_angle_deg: float = 0.0
    background_edge_offset_px: float = 0.0
    background_edge_contrast: float = 0.36
    ball_contrast: float = 0.30
    shape_aspect_ratio: float = 1.0
    shape_angle_deg: float = 0.0
    perspective_distance_over_radius: float | None = None
    appearance_order: int = 1  # SH0, SH1, or SH2
    appearance_tilt_xyz: tuple[float, float, float] = (0.025, -0.018, 0.065)
    appearance_sh2: tuple[float, float, float, float, float] = (
        0.012, -0.008, 0.007, 0.006, -0.005
    )
    nonlambertian_amplitude: float = 0.0
    high_frequency_shading_amplitude: float = 0.0
    logo_seam_amplitude: float = 0.0
    logo_seam_angle_deg: float = 0.0
    occlusion_fraction: float = 0.0
    psf_covariance_px2: tuple[tuple[float, float], tuple[float, float]] = (
        (0.81, 0.0), (0.0, 0.81)
    )
    psf_spatial_variation_fraction: float = 0.0
    response_gamma: float = 1.0
    response_offset: float = 0.0
    response_gain: float = 1.0
    quantization_bits: int = 8
    noise_family: str = "ggd"  # ggd, gaussian, heteroscedastic
    noise_alpha_code: float = 1.8 / 255.0
    noise_beta: float = 1.5
    scene_variability_fraction: float = 0.20
    background_replicates: int = 4
    outlier_probability: float = 0.0
    correlated_displacement_std_px: float = 0.0
    correlated_brightness_std_code: float = 0.0
    codec_block_std_code: float = 0.0
    calibration_available: bool = True

    def __post_init__(self) -> None:
        if self.patch_width < 24 or self.patch_height < 24:
            raise ValueError("Synthetic patches must be at least 24 by 24 pixels.")
        if self.diameter_px <= 0 or self.exposure_seconds <= 0:
            raise ValueError("Diameter and exact exposure duration must be positive.")
        if self.candidate_radius_scale <= 0:
            raise ValueError("Candidate radius scale must be positive.")
        if self.exposure_samples < 1:
            raise ValueError("At least one exposure integration sample is required.")
        if self.shape_aspect_ratio <= 0 or self.response_gamma <= 0:
            raise ValueError("Shape aspect ratio and response gamma must be positive.")
        if (self.perspective_distance_over_radius is not None
                and self.perspective_distance_over_radius <= 1.001):
            raise ValueError("Perspective sphere distance/radius must be greater than one.")
        if not 0.0 <= self.psf_spatial_variation_fraction < 0.9:
            raise ValueError("Spatial PSF variation fraction must be in [0, 0.9).")
        if self.appearance_order not in (0, 1, 2):
            raise ValueError("Appearance order must be SH0, SH1, or SH2.")
        if self.background_kind not in ("flat", "gradient", "edge", "texture"):
            raise ValueError(f"Unsupported background kind: {self.background_kind}")
        if self.noise_family not in ("ggd", "gaussian", "heteroscedastic"):
            raise ValueError(f"Unsupported noise family: {self.noise_family}")
        if self.noise_alpha_code < 0 or self.noise_beta <= 0:
            raise ValueError("Noise scale must be nonnegative and GGD shape positive.")
        if not 0 <= self.occlusion_fraction < 1:
            raise ValueError("Occlusion fraction must lie in [0, 1).")
        if not 0 <= self.outlier_probability <= 1:
            raise ValueError("Outlier probability must lie in [0, 1].")
        covariance = np.asarray(self.psf_covariance_px2, dtype=np.float64)
        if covariance.shape != (2, 2) or not np.isfinite(covariance).all():
            raise ValueError("PSF covariance must be a finite 2 by 2 matrix.")
        if not np.allclose(covariance, covariance.T, atol=1e-12):
            raise ValueError("PSF covariance must be symmetric.")
        if np.min(np.linalg.eigvalsh(covariance)) < -1e-12:
            raise ValueError("PSF covariance must be positive semidefinite.")
        if np.any(covariance > 0) and np.min(np.linalg.eigvalsh(covariance)) <= 0:
            raise ValueError("An anisotropic PSF must have positive eigenvalues.")
        if self.psf_sigma_max_px * 8 + 4 >= min(self.patch_width, self.patch_height):
            raise ValueError("Patch is too small for the selected PSF support.")
        ox, oy = self.roi_origin_xy
        fw, fh = self.full_image_size
        if ox < 0 or oy < 0 or ox + self.patch_width > fw or oy + self.patch_height > fh:
            raise ValueError("ROI must fit within the declared full image.")

    @property
    def psf_sigma_max_px(self) -> float:
        return math.sqrt(float(np.max(np.linalg.eigvalsh(
            np.asarray(self.psf_covariance_px2, dtype=np.float64)
        ))))


@dataclass
class SyntheticFixture:
    """Generated input, mock profile and independent truth for one case."""

    spec: FixtureSpec
    seed: int
    detection_input: dict[str, Any]
    camera_profile: dict[str, Any]
    model_spec: dict[str, Any]
    truth: dict[str, Any]
    arrays: dict[str, np.ndarray]


def gaussian_psf_kernel(covariance_px2: Any, supersample: int = 1,
                        truncate_sigma: float = 4.0) -> np.ndarray:
    """Return a normalized sampled Gaussian PSF kernel.

    Covariance is expressed in squared sensor pixels while kernel offsets are
    sampled on the supersampled plane. This evaluator does not call production
    PSF or image-filter helpers.
    """
    if supersample < 1:
        raise ValueError("Supersampling factor must be positive.")
    covariance = np.asarray(covariance_px2, dtype=np.float64)
    if covariance.shape != (2, 2) or not np.allclose(covariance, covariance.T):
        raise ValueError("PSF covariance must be a symmetric 2 by 2 matrix.")
    eigenvalues = np.linalg.eigvalsh(covariance)
    if np.max(eigenvalues) <= 1e-15:
        return np.ones((1, 1), dtype=np.float64)
    if np.min(eigenvalues) <= 0:
        raise ValueError("Nonzero Gaussian PSF covariance must be positive definite.")
    radius = int(math.ceil(truncate_sigma * math.sqrt(float(np.max(eigenvalues))) * supersample))
    offsets = np.arange(-radius, radius + 1, dtype=np.float64) / supersample
    yy, xx = np.meshgrid(offsets, offsets, indexing="ij")
    points = np.stack((xx, yy), axis=-1)
    precision = np.linalg.inv(covariance)
    exponent = np.einsum("...i,ij,...j->...", points, precision, points)
    kernel = np.exp(-0.5 * exponent)
    kernel /= np.sum(kernel)
    return kernel


def _encode(linear: np.ndarray, spec: FixtureSpec) -> tuple[np.ndarray, np.ndarray]:
    unclipped = spec.response_offset + spec.response_gain * np.power(
        np.clip(linear, 0.0, 1.0), spec.response_gamma
    )
    clipped = (unclipped < 0.0) | (unclipped > 1.0) | (linear < 0.0) | (linear > 1.0)
    code = np.clip(unclipped, 0.0, 1.0)
    levels = (1 << spec.quantization_bits) - 1
    return np.rint(code * levels) / levels, clipped


def _background_at(spec: FixtureSpec, x: np.ndarray, y: np.ndarray,
                   center_xy: tuple[float, float]) -> np.ndarray:
    cx, cy = center_xy
    gx, gy = spec.background_gradient_xy
    background = np.full(np.broadcast(x, y).shape, spec.background_level, dtype=np.float64)
    if spec.background_kind != "flat":
        background = background + gx * (x - cx) + gy * (y - cy)
    if spec.background_kind == "edge":
        angle = math.radians(spec.background_edge_angle_deg)
        signed = (x - cx) * math.cos(angle) + (y - cy) * math.sin(angle)
        background = background + np.where(
            signed >= spec.background_edge_offset_px,
            0.5 * spec.background_edge_contrast,
            -0.5 * spec.background_edge_contrast,
        )
    elif spec.background_kind == "texture":
        lx, ly = x - cx, y - cy
        checker = np.sign(np.sin(0.42 * lx) * np.sin(0.37 * ly))
        background = background + 0.025 * np.sin(0.19 * lx) + 0.018 * np.cos(0.23 * ly) + 0.018 * checker
    return np.clip(background, 0.015, 0.985)


def _subpixel_grid(spec: FixtureSpec, supersample: int) -> tuple[np.ndarray, np.ndarray]:
    dx = (np.arange(supersample, dtype=np.float64) + 0.5) / supersample - 0.5
    width_positions = np.arange(spec.patch_width, dtype=np.float64)[:, None] + dx[None, :]
    height_positions = np.arange(spec.patch_height, dtype=np.float64)[:, None] + dx[None, :]
    x = np.broadcast_to(width_positions[None, None, :, :],
                        (spec.patch_height, supersample, spec.patch_width, supersample))
    y = np.broadcast_to(height_positions[:, :, None, None],
                        (spec.patch_height, supersample, spec.patch_width, supersample))
    x = x.reshape(spec.patch_height * supersample, spec.patch_width * supersample)
    y = y.reshape(spec.patch_height * supersample, spec.patch_width * supersample)
    return x, y


def _shape_matrix(spec: FixtureSpec, radius: float) -> np.ndarray:
    theta = math.radians(spec.shape_angle_deg)
    rotation = np.array([[math.cos(theta), -math.sin(theta)],
                         [math.sin(theta), math.cos(theta)]], dtype=np.float64)
    scales = np.diag([radius * math.sqrt(spec.shape_aspect_ratio),
                      radius / math.sqrt(spec.shape_aspect_ratio)])
    return rotation @ scales


def _appearance_coefficients(spec: FixtureSpec, background_center: float) -> np.ndarray:
    base = float(np.clip(background_center + spec.ball_contrast, 0.01, 0.99))
    coefficients = [base]
    if spec.appearance_order >= 1:
        coefficients.extend(spec.appearance_tilt_xyz)
    if spec.appearance_order >= 2:
        coefficients.extend(spec.appearance_sh2)
    return np.asarray(coefficients, dtype=np.float64)


def _foreground(spec: FixtureSpec, u: np.ndarray, v: np.ndarray,
                coefficients: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    radial2 = u * u + v * v
    inside = radial2 <= 1.0
    nz = np.sqrt(np.maximum(0.0, 1.0 - radial2))
    nx, ny = u, v
    if spec.perspective_distance_over_radius is not None:
        distance = float(spec.perspective_distance_over_radius)
        scale = 1.0 / math.sqrt(distance * distance - 1.0)
        qx, qy = u * scale, v * scale
        q2 = qx * qx + qy * qy
        discriminant = np.maximum(0.0, distance * distance - (1.0 + q2) * (distance * distance - 1.0))
        ray_distance = (distance - np.sqrt(discriminant)) / (1.0 + q2)
        nx, ny, nz = ray_distance * qx, ray_distance * qy, distance - ray_distance
        normal_length = np.sqrt(nx * nx + ny * ny + nz * nz)
        nx, ny, nz = nx / normal_length, ny / normal_length, nz / normal_length
    basis = [np.ones_like(u)]
    if spec.appearance_order >= 1:
        basis.extend((nx, ny, nz))
    if spec.appearance_order >= 2:
        basis.extend((nx * ny, nx * nz, ny * nz, nx * nx - ny * ny, 3.0 * nz * nz - 1.0))
    radiance = np.zeros_like(u, dtype=np.float64)
    for coefficient, value in zip(coefficients, basis):
        radiance += coefficient * value
    if spec.nonlambertian_amplitude:
        radiance += spec.nonlambertian_amplitude * np.exp(
            -((u - 0.22) ** 2 + (v + 0.16) ** 2) / 0.025
        )
    if spec.high_frequency_shading_amplitude:
        radiance += spec.high_frequency_shading_amplitude * np.cos(15.0 * u) * np.sin(13.0 * v)
    if spec.logo_seam_amplitude:
        angle = math.radians(spec.logo_seam_angle_deg)
        distance = -math.sin(angle) * u + math.cos(angle) * v
        radiance += spec.logo_seam_amplitude * (np.abs(distance) < 0.025)
    return np.clip(radiance, 0.0, 1.0), inside


def _ggd_sample(rng: np.random.Generator, alpha: np.ndarray,
                beta: np.ndarray) -> np.ndarray:
    positive = rng.gamma(shape=1.0 / beta, scale=1.0, size=beta.shape) ** (1.0 / beta)
    sign = np.where(rng.random(beta.shape) < 0.5, -1.0, 1.0)
    return sign * alpha * positive


def _noise_sample(rng: np.random.Generator, spec: FixtureSpec,
                  alpha: np.ndarray, beta: np.ndarray) -> np.ndarray:
    # beta=2 is Gaussian under the same exported GGD scale convention; keep
    # alpha semantics stable across the selectable noise families.
    return _ggd_sample(rng, alpha, beta)


def _pixel_integrate(image: np.ndarray, supersample: int) -> np.ndarray:
    h, w = image.shape
    return image.reshape(h // supersample, supersample, w // supersample, supersample).mean(axis=(1, 3))


def _optical_filter(image: np.ndarray, covariance: np.ndarray,
                    supersample: int, variation_fraction: float = 0.0) -> np.ndarray:
    if variation_fraction <= 0.0 or float(np.max(covariance)) <= 1e-15:
        kernel = gaussian_psf_kernel(covariance, supersample)
        if kernel.shape == (1, 1):
            return image
        return convolve(image, kernel, mode="reflect")
    low_covariance = covariance * (1.0 - variation_fraction) ** 2
    high_covariance = covariance * (1.0 + variation_fraction) ** 2
    low = convolve(image, gaussian_psf_kernel(low_covariance, supersample), mode="reflect")
    high = convolve(image, gaussian_psf_kernel(high_covariance, supersample), mode="reflect")
    weight = np.linspace(0.0, 1.0, image.shape[1], dtype=np.float64)[None, :]
    return low * (1.0 - weight) + high * weight


def make_fixture(spec: FixtureSpec, seed: int, supersample: int = 8) -> SyntheticFixture:
    """Render a deterministic fixture with independent supersampled truth.

    The frame timestamp is the exposure midpoint at the center row. The line
    displacement is the total center movement from exposure start to end.
    Rolling shutter shifts each row's exposure midpoint independently; the
    resulting instantaneous scene is optically filtered after row integration.
    """
    if supersample < 1:
        raise ValueError("Supersampling factor must be positive.")
    rng = np.random.default_rng(int(seed))
    covariance = np.asarray(spec.psf_covariance_px2, dtype=np.float64)
    yy, xx = np.mgrid[0:spec.patch_height, 0:spec.patch_width].astype(np.float64)
    cx = ((spec.patch_width - 1) / 2.0 + spec.center_offset_from_patch_center_xy[0]
          + spec.subpixel_center_xy[0])
    cy = ((spec.patch_height - 1) / 2.0 + spec.center_offset_from_patch_center_xy[1]
          + spec.subpixel_center_xy[1])
    nominal_center_local = np.array([cx, cy], dtype=np.float64)
    nuisance_shift = rng.normal(0.0, spec.correlated_displacement_std_px, size=2)
    center_local = nominal_center_local + nuisance_shift
    center_global = center_local + np.asarray(spec.roi_origin_xy, dtype=np.float64)

    high_x, high_y = _subpixel_grid(spec, supersample)
    background_sharp = _background_at(spec, high_x, high_y, (cx, cy))
    bg_linear_clean = _pixel_integrate(
        _optical_filter(background_sharp, covariance, supersample,
                        spec.psf_spatial_variation_fraction), supersample
    )
    bg_code_clean, background_clipped = _encode(bg_linear_clean, spec)

    center_bg = float(_background_at(spec, np.asarray(cx), np.asarray(cy), (cx, cy)))
    coefficients = _appearance_coefficients(spec, center_bg)
    shape_base = _shape_matrix(spec, spec.diameter_px / 2.0)
    inverse_base = np.linalg.inv(shape_base)
    scene_sum = np.zeros_like(background_sharp, dtype=np.float64)
    coverage_sum = np.zeros_like(background_sharp, dtype=np.float64)
    foreground_radiance_sum = np.zeros_like(background_sharp, dtype=np.float64)
    exposure_samples = int(spec.exposure_samples)
    if exposure_samples == 1:
        exposure_times = np.asarray([0.0])
    else:
        exposure_times = (np.arange(exposure_samples, dtype=np.float64) + 0.5) / exposure_samples - 0.5

    yy_rows = np.linspace(-0.5, 0.5, spec.patch_height * supersample, endpoint=False) + 0.5 / (2 * supersample)
    row_time = yy_rows * spec.rolling_shutter_span_exposure
    displacement = np.asarray(spec.displacement_px, dtype=np.float64)
    for t in exposure_times:
        center_x = center_local[0] + displacement[0] * (t + row_time)
        center_y = center_local[1] + displacement[1] * (t + row_time)
        radius_scale = 1.0 + spec.radius_change_fraction * t
        if radius_scale <= 0:
            raise ValueError("Radius change would create a nonpositive silhouette.")
        transform = shape_base * radius_scale
        inverse = inverse_base / radius_scale
        dx = high_x - center_x[:, None]
        dy = high_y - center_y[:, None]
        u = inverse[0, 0] * dx + inverse[0, 1] * dy
        v = inverse[1, 0] * dx + inverse[1, 1] * dy
        foreground_radiance, inside = _foreground(spec, u, v, coefficients)
        if spec.occlusion_fraction > 0:
            # A static, sharp horizontal occluder hides a known lower fraction
            # of the ball. It is composed before the optical PSF.
            occluder_y = cy + spec.diameter_px * (0.5 - spec.occlusion_fraction)
            inside &= high_y <= occluder_y
        if spec.ball_present:
            composite = background_sharp * (~inside) + foreground_radiance * inside
        else:
            inside = np.zeros_like(inside)
            composite = background_sharp
        scene_sum += composite
        coverage_sum += inside
        foreground_radiance_sum += foreground_radiance * inside

    scene_sharp_time_average = scene_sum / exposure_samples
    coverage_sharp_time_average = coverage_sum / exposure_samples
    foreground_radiance_time_average = foreground_radiance_sum / exposure_samples
    scene_optical = _optical_filter(scene_sharp_time_average, covariance, supersample,
                                    spec.psf_spatial_variation_fraction)
    coverage_optical = _optical_filter(coverage_sharp_time_average, covariance, supersample,
                                       spec.psf_spatial_variation_fraction)
    observed_linear = _pixel_integrate(scene_optical, supersample)
    effective_coverage = np.clip(_pixel_integrate(coverage_optical, supersample), 0.0, 1.0)
    pre_psf_coverage = np.clip(_pixel_integrate(coverage_sharp_time_average, supersample), 0.0, 1.0)
    foreground_weighted = _pixel_integrate(foreground_radiance_time_average, supersample)
    foreground_radiance = np.divide(foreground_weighted, pre_psf_coverage,
                                    out=np.zeros_like(foreground_weighted),
                                    where=pre_psf_coverage > 1e-8)
    foreground_contribution = observed_linear - bg_linear_clean
    observed_code_clean, observed_clipped = _encode(observed_linear, spec)

    # The maps describe the background-only distribution in normalized code
    # units. Spatial variation is known by construction, never learned from
    # camera captures.
    gy_code, gx_code = np.gradient(bg_code_clean)
    gradient = np.hypot(gx_code, gy_code)
    alpha_map = np.full_like(bg_code_clean, spec.noise_alpha_code, dtype=np.float64)
    beta_map = np.full_like(bg_code_clean, spec.noise_beta, dtype=np.float64)
    if spec.noise_family == "heteroscedastic":
        alpha_map *= 1.0 + 0.35 * np.abs(bg_code_clean - 0.5) + 5.0 * gradient
        beta_map = np.clip(
            spec.noise_beta * (1.0 + 0.20 * (bg_code_clean - 0.5) + 0.5 * gradient),
            0.65, 3.5,
        )
    elif spec.noise_family == "gaussian":
        beta_map.fill(2.0)
    background_variance = alpha_map ** 2 * gamma_function(3.0 / beta_map) / gamma_function(1.0 / beta_map)
    if spec.calibration_available:
        input_alpha = alpha_map.copy()
        input_beta = beta_map.copy()
        input_profile_status = "mock"
    else:
        # A deterministic generic fallback, explicitly flagged unavailable in
        # the profile, gives the harness a missing-calibration stress case.
        input_alpha = np.full_like(alpha_map, 2.0 / 255.0)
        input_beta = np.full_like(beta_map, 2.0)
        input_profile_status = "unavailable"

    observation_noise = _noise_sample(rng, spec, alpha_map, beta_map)
    scene_alpha = alpha_map * spec.scene_variability_fraction * effective_coverage
    if np.any(scene_alpha > 0):
        observation_noise += rng.normal(0.0, scene_alpha, size=scene_alpha.shape)
    observation_beta = beta_map.copy()
    observation_variance = background_variance + scene_alpha ** 2
    observation_alpha = np.sqrt(
        observation_variance * gamma_function(1.0 / beta_map) / gamma_function(3.0 / beta_map)
    )
    correlated_brightness = float(rng.normal(0.0, spec.correlated_brightness_std_code))
    observation_noise += correlated_brightness
    if spec.codec_block_std_code > 0:
        block_h = math.ceil(spec.patch_height / 8)
        block_w = math.ceil(spec.patch_width / 8)
        block_noise = rng.normal(0.0, spec.codec_block_std_code, size=(block_h, block_w))
        observation_noise += np.repeat(np.repeat(block_noise, 8, axis=0), 8, axis=1)[:spec.patch_height, :spec.patch_width]
    outlier_mask = rng.random(observed_code_clean.shape) < spec.outlier_probability
    if np.any(outlier_mask):
        observation_noise[outlier_mask] += rng.choice((-1.0, 1.0), size=np.count_nonzero(outlier_mask)) * 0.20
    levels = (1 << spec.quantization_bits) - 1
    noisy_code_unclipped = observed_code_clean + observation_noise
    noise_clipped = (noisy_code_unclipped < 0.0) | (noisy_code_unclipped > 1.0)
    observed_clipped = observed_clipped | noise_clipped
    observed_code = np.rint(np.clip(noisy_code_unclipped, 0.0, 1.0) * levels) / levels

    background_replicates = []
    for _ in range(spec.background_replicates):
        replicate_noise = _noise_sample(rng, spec, alpha_map, beta_map)
        replicate = np.rint(np.clip(bg_code_clean + replicate_noise, 0.0, 1.0) * levels) / levels
        background_replicates.append(replicate)
    if background_replicates:
        background_replicates_array = np.stack(background_replicates).astype(np.float32)
    else:
        background_replicates_array = np.empty((0, spec.patch_height, spec.patch_width), dtype=np.float32)

    support = int(math.ceil(4.0 * spec.psf_sigma_max_px + 2.0))
    scoring_window = [support, support,
                      spec.patch_width - support, spec.patch_height - support]
    valid_mask = np.ones_like(observed_code, dtype=bool)
    roi_global_origin = [int(spec.roi_origin_xy[0]), int(spec.roi_origin_xy[1])]
    candidate_center = center_global + np.asarray(spec.candidate_offset_xy, dtype=np.float64)
    shape_matrix = shape_base
    shape_covariance = shape_matrix @ shape_matrix.T
    semi_axes = np.sqrt(np.maximum(np.linalg.eigvalsh(shape_covariance), 0.0))[::-1]
    blur_seed = spec.candidate_blur_px
    if blur_seed is None and spec.displacement_px != (0.0, 0.0):
        blur_seed = None

    detection_input = {
        "schemaVersion": INPUT_SCHEMA,
        "observedCode": observed_code.astype(np.float32),
        "backgroundLocationCode": bg_code_clean.astype(np.float32),
        "backgroundAlphaCode": input_alpha.astype(np.float32),
        "backgroundBeta": input_beta.astype(np.float32),
        "backgroundCount": (np.full_like(observed_code, spec.background_replicates, dtype=np.float32)
                             if spec.background_replicates > 0 else None),
        "validMask": valid_mask,
        "roiOriginXY": roi_global_origin,
        "scoringWindow": scoring_window,
        "roiPaddedSupportPx": support,
        "roiPaddingPolicy": "reflect at ROI convolution boundary; scored pixels exclude the declared PSF support",
        "validityAndClippingPolicy": "all in-ROI pixels remain valid; clipping is recorded and handled by the selected likelihood",
        "fullImageSize": [int(spec.full_image_size[0]), int(spec.full_image_size[1])],
        "imageDomain": "rectified-luma-normalized-code",
        "captureProfileId": "synthetic-mock-profile-v1" if spec.calibration_available else "synthetic-profile-unavailable-v1",
        "candidateCenterXY": candidate_center.tolist(),
        "candidateRadiusPx": float((spec.diameter_px / 2.0) * spec.candidate_radius_scale),
        "candidateExposureDisplacementXY": list(blur_seed) if blur_seed is not None else None,
        "frameMetadata": {
            "exposureSeconds": float(spec.exposure_seconds),
            "centerTimeConvention": "exposure midpoint at center row",
            "frameTimestampSeconds": None,
            "timestampMappingStatus": "unavailable",
            "rollingShutterSpanExposure": (float(spec.rolling_shutter_span_exposure)
                                           if spec.calibration_available else None),
            "rollingShutterMappingStatus": "mock-known" if spec.calibration_available else "unavailable",
            "bitDepth": int(spec.quantization_bits),
            "quantizationStepCode": float(1.0 / levels),
            "clippingBoundsCode": [0.0, 1.0],
            "colorSpace": "synthetic scalar luma code",
        },
    }
    camera_profile = {
        "schemaVersion": PROFILE_SCHEMA,
        "profileId": detection_input["captureProfileId"],
        "status": "mock" if spec.calibration_available else "unavailable",
        "provenance": "synthetic-truth generator; not a camera measurement",
        "geometry": {"status": input_profile_status, "coordinateMode": "rectified",
                     "rollingShutterMapping": ("mock-known" if spec.calibration_available
                                                and spec.rolling_shutter_span_exposure else "unavailable")},
        "response": {"status": input_profile_status,
                     "id": "power-law-offset-mock" if spec.calibration_available else None,
                     "gamma": float(spec.response_gamma) if spec.calibration_available else None,
                     "gain": float(spec.response_gain) if spec.calibration_available else None,
                     "offset": float(spec.response_offset) if spec.calibration_available else None},
        "psf": {"status": input_profile_status,
                "id": (("spatially-varying-gaussian-mock" if spec.psf_spatial_variation_fraction
                       else "gaussian-covariance-mock") if spec.calibration_available else None),
                "covariancePx2": covariance.tolist() if spec.calibration_available else None,
                "spatialVariationFraction": (float(spec.psf_spatial_variation_fraction)
                                             if spec.calibration_available else None)},
        "noise": {"status": input_profile_status,
                  "id": f"{spec.noise_family}-mock" if spec.calibration_available else None,
                  "scaleUnits": "normalized-code-values",
                  "conditionalMapsProvided": bool(spec.calibration_available)},
        "timing": {"status": "mock" if spec.calibration_available else "unavailable",
                   "rollingShutterSpanExposure": (float(spec.rolling_shutter_span_exposure)
                                                   if spec.calibration_available else None)},
    }
    model_spec = {
        "schemaVersion": MODEL_SCHEMA,
        "modelId": "B1" if spec.displacement_px != (0.0, 0.0) else "B0",
        "geometryId": ("perspective-sphere" if spec.perspective_distance_over_radius is not None
                       else "circle" if abs(spec.shape_aspect_ratio - 1.0) < 1e-12
                       else "affine-disk"),
        "basisId": f"SH{spec.appearance_order}",
        "exposureId": "uniform-line" if spec.displacement_px != (0.0, 0.0) else "none",
        "psfId": "gaussian-covariance",
        "backgroundCompositorId": "local-blurred-background-approximation",
        "responseId": "power-law-offset",
        "likelihoodId": "background-ggd",
        "priors": {},
        "options": {"purpose": "synthetic benchmark input", "status": "mock"},
    }
    truth = {
        "schemaVersion": TRUTH_SCHEMA,
        "status": "synthetic-mock",
        "caseId": spec.case_id,
        "seed": int(seed),
        "supersample": int(supersample),
        "parameterTruth": {
            "ballPresent": bool(spec.ball_present),
            "centerXY": center_global.tolist(),
            "centerLocalXY": center_local.tolist(),
            "centerTimeConvention": "exposure midpoint at center row",
            "affineMapFromUnitDiskPx": shape_matrix.tolist(),
            "apparentShapeMatrixPx2": shape_covariance.tolist(),
            "areaEquivalentRadiusPx": float(math.sqrt(abs(np.linalg.det(shape_matrix)))),
            "semiAxesPx": semi_axes.tolist(),
            "diameterPx": float(spec.diameter_px),
            "exposureDisplacementXYPx": list(map(float, spec.displacement_px)),
            "exposureDisplacementNormPx": float(np.linalg.norm(spec.displacement_px)),
            "exposureSeconds": float(spec.exposure_seconds),
            "blurToDiameter": float(np.linalg.norm(spec.displacement_px) / spec.diameter_px),
            "appearanceBasisId": f"SH{spec.appearance_order}",
            "appearanceCoefficientsRelativeLinear": coefficients.tolist(),
            "opticalPsfCovariancePx2": covariance.tolist(),
            "psfSpatialVariationFraction": float(spec.psf_spatial_variation_fraction),
            "perspectiveDistanceOverRadius": spec.perspective_distance_over_radius,
            "response": {"id": "power-law-offset", "gamma": float(spec.response_gamma),
                         "gain": float(spec.response_gain), "offset": float(spec.response_offset)},
            "quantizationBits": int(spec.quantization_bits),
            "quantizationStepCode": float(1.0 / levels),
            "noiseFamily": spec.noise_family,
            "noiseAlphaCodeUnits": "normalized-code-values",
            "noiseBetaConvention": "p(e)=beta/(2*alpha*Gamma(1/beta))*exp(-(|e|/alpha)^beta)",
            "rollingShutterSpanExposure": float(spec.rolling_shutter_span_exposure),
            "foregroundClippedFraction": float(np.mean((scene_sharp_time_average <= 0) | (scene_sharp_time_average >= 1))),
            "observedClippedFraction": float(np.mean(observed_clipped)),
            "backgroundClippedFraction": float(np.mean(background_clipped)),
            "correlatedDisplacementXYPx": nuisance_shift.tolist(),
            "correlatedBrightnessOffsetCode": correlated_brightness,
            "outlierPixelCount": int(np.count_nonzero(outlier_mask)),
            "sceneVariabilityFractionOfBackgroundScale": float(spec.scene_variability_fraction),
            "syntheticArtifactSettings": {
                "outlierProbability": float(spec.outlier_probability),
                "codecBlockStdCode": float(spec.codec_block_std_code),
                "correlatedBrightnessStdCode": float(spec.correlated_brightness_std_code),
                "logoSeamAmplitude": float(spec.logo_seam_amplitude),
                "meaning": "generic synthetic perturbations; not a model of any specific camera ISP",
            },
            "roiOriginXY": roi_global_origin,
            "roiSizeWH": [int(spec.patch_width), int(spec.patch_height)],
            "scoringWindowXYXY": scoring_window,
            "generatedROI": {"originXY": roi_global_origin,
                             "sizeWH": [int(spec.patch_width), int(spec.patch_height)],
                             "paddedSupportPx": support,
                             "paddingPolicy": "reflect",
                             "fixedScoringWindowXYXY": scoring_window},
        },
        "spec": _jsonable(asdict(spec)),
    }
    arrays = {
        "observedCode": observed_code.astype(np.float32),
        "observedCodeClean": observed_code_clean.astype(np.float32),
        "backgroundLocationCode": bg_code_clean.astype(np.float32),
        "backgroundAlphaCode": alpha_map.astype(np.float32),
        "backgroundBeta": beta_map.astype(np.float32),
        "observationAlphaCode": observation_alpha.astype(np.float32),
        "observationBeta": observation_beta.astype(np.float32),
        "backgroundReplicatesCode": background_replicates_array,
        "effectiveCoverage": effective_coverage.astype(np.float32),
        "prePsfCoverage": pre_psf_coverage.astype(np.float32),
        "foregroundRadianceLinear": foreground_radiance.astype(np.float32),
        "foregroundContributionLinear": foreground_contribution.astype(np.float32),
        "observedLinear": observed_linear.astype(np.float32),
        "backgroundLinear": bg_linear_clean.astype(np.float32),
        "outlierMask": outlier_mask,
        "observedClippedMask": observed_clipped,
    }
    return SyntheticFixture(spec, int(seed), detection_input, camera_profile,
                            model_spec, truth, arrays)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise TypeError(f"Cannot serialize {type(value).__name__} to fixture JSON.")


def save_fixture(fixture: SyntheticFixture, destination: str | Path) -> tuple[Path, Path]:
    """Write an inspectable NPZ plus a versioned JSON sidecar without pickle."""
    path = Path(destination)
    if path.suffix != ".npz":
        path = path.with_suffix(".npz")
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path = path.with_suffix(".json")
    np.savez_compressed(path, **fixture.arrays)
    metadata = {
        "truth": fixture.truth,
        "detectionInputMetadata": {
            key: _jsonable(value) for key, value in fixture.detection_input.items()
            if not isinstance(value, np.ndarray)
        },
        "cameraProfile": fixture.camera_profile,
        "modelSpec": fixture.model_spec,
        "arrayNames": {key: {"shape": list(value.shape), "dtype": str(value.dtype)}
                       for key, value in fixture.arrays.items()},
    }
    metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
    return path, metadata_path
