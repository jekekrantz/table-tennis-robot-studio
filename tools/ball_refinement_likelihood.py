"""Composable data likelihoods for single-candidate ball refinement.

This module owns statistical scoring only. It does not render a ball, fit the
camera calibration, select detections, or optimize geometry. Image values are
normalized to [0, 1] with source bit depth and representation carried explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
from typing import Any, Callable, Mapping, Protocol

import numpy as np
from scipy.special import digamma, gammainc, gammaln


Array = np.ndarray


def _finite_positive(value: Any, name: str) -> Array:
    result = np.asarray(value, dtype=np.float64)
    if not np.all(np.isfinite(result)) or np.any(result <= 0):
        raise ValueError(f"{name} must contain finite values greater than zero.")
    return result


def _broadcast_field(value: Any, shape: tuple[int, ...], name: str,
                     *, positive: bool = False, finite: bool = True) -> Array:
    result = np.asarray(value, dtype=np.float64)
    try:
        result = np.broadcast_to(result, shape)
    except ValueError as exc:
        raise ValueError(f"{name} must be scalar or broadcastable to image shape {shape}.") from exc
    if finite and not np.all(np.isfinite(result)):
        raise ValueError(f"{name} must be finite on the full image array.")
    if positive and np.any(result <= 0):
        raise ValueError(f"{name} must be greater than zero.")
    return result


def _power_term(residual: Array, alpha: Array, beta: Array) -> Array:
    """Compute (abs(residual) / alpha)**beta without overflowing the ratio first."""
    magnitude = np.abs(residual)
    out = np.zeros(np.broadcast_shapes(magnitude.shape, alpha.shape, beta.shape), dtype=np.float64)
    magnitude, alpha, beta = np.broadcast_arrays(magnitude, alpha, beta)
    nonzero = magnitude > 0
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        log_power = beta[nonzero] * (np.log(magnitude[nonzero]) - np.log(alpha[nonzero]))
        out[nonzero] = np.exp(log_power)
    return out


def ggd_log_normalizer(alpha: Any, beta: Any) -> Array:
    """Log normalizer for the symmetric generalized Gaussian density."""
    alpha = np.asarray(alpha, dtype=np.float64)
    beta = np.asarray(beta, dtype=np.float64)
    alpha, beta = np.broadcast_arrays(alpha, beta)
    _finite_positive(alpha, "alpha")
    _finite_positive(beta, "beta")
    return math.log(2.0) + np.log(alpha) + gammaln(1.0 / beta) - np.log(beta)


def ggd_nll(observed: Any, location: Any, alpha: Any, beta: Any,
            *, reduction: str = "sum") -> Array | float:
    """Normalized continuous-density GGD NLL in the input code units.

    This is the true, unsmoothed objective. No sample-count multiplier or
    per-detection scale fitting is applied.
    """
    z, loc, scale, shape = np.broadcast_arrays(
        np.asarray(observed, dtype=np.float64), np.asarray(location, dtype=np.float64),
        np.asarray(alpha, dtype=np.float64), np.asarray(beta, dtype=np.float64))
    if not np.all(np.isfinite(z)) or not np.all(np.isfinite(loc)):
        raise ValueError("Observed values and likelihood locations must be finite.")
    _finite_positive(scale, "alpha")
    _finite_positive(shape, "beta")
    terms = _power_term(z - loc, scale, shape) + ggd_log_normalizer(scale, shape)
    if reduction == "none":
        return terms
    if reduction == "sum":
        return float(np.sum(terms))
    if reduction == "mean":
        return float(np.mean(terms)) if terms.size else math.nan
    raise ValueError(f"Unsupported reduction: {reduction}")


def ggd_smoothed_nll(observed: Any, location: Any, alpha: Any, beta: Any,
                     *, epsilon: float, reduction: str = "sum") -> Array | float:
    """Smooth absolute residual power for optimization experiments only.

    The power term uses ``sqrt((observed-location)^2 + epsilon^2)``. The
    unchanged normalizer does not make this a probability density, so candidate
    scores must continue to use :func:`ggd_nll`.
    """
    if not np.isfinite(epsilon) or epsilon <= 0:
        raise ValueError("epsilon must be positive finite.")
    z, loc, scale, shape = np.broadcast_arrays(
        np.asarray(observed, dtype=np.float64), np.asarray(location, dtype=np.float64),
        np.asarray(alpha, dtype=np.float64), np.asarray(beta, dtype=np.float64))
    if not np.all(np.isfinite(z)) or not np.all(np.isfinite(loc)):
        raise ValueError("Observed values and likelihood locations must be finite.")
    _finite_positive(scale, "alpha")
    _finite_positive(shape, "beta")
    residual = z - loc
    smooth_magnitude = np.sqrt(residual * residual + epsilon * epsilon)
    terms = _power_term(smooth_magnitude, scale, shape) + ggd_log_normalizer(scale, shape)
    if reduction == "none":
        return terms
    if reduction == "sum":
        return float(np.sum(terms))
    if reduction == "mean":
        return float(np.mean(terms)) if terms.size else math.nan
    raise ValueError(f"Unsupported reduction: {reduction}")


def ggd_pdf(values: Any, location: Any, alpha: Any, beta: Any) -> Array:
    """Generalized-Gaussian probability density, in inverse input-code units."""
    return np.exp(-np.asarray(ggd_nll(values, location, alpha, beta, reduction="none")))


def ggd_cdf(values: Any, location: Any, alpha: Any, beta: Any) -> Array:
    """Generalized-Gaussian CDF. Quantized-bin probabilities are not used by default."""
    x, loc, scale, shape = np.broadcast_arrays(
        np.asarray(values, dtype=np.float64), np.asarray(location, dtype=np.float64),
        np.asarray(alpha, dtype=np.float64), np.asarray(beta, dtype=np.float64))
    if np.any(~np.isfinite(loc)):
        raise ValueError("GGD location must be finite.")
    _finite_positive(scale, "alpha")
    _finite_positive(shape, "beta")
    z = np.power(np.abs(x - loc) / scale, shape)
    regularized = gammainc(1.0 / shape, z)
    return np.where(x < loc, 0.5 * (1.0 - regularized), 0.5 * (1.0 + regularized))


def ggd_variance(alpha: Any, beta: Any) -> Array:
    """Variance of the GGD parameterization; alpha is scale, not standard deviation."""
    scale, shape = np.broadcast_arrays(np.asarray(alpha, dtype=np.float64),
                                       np.asarray(beta, dtype=np.float64))
    _finite_positive(scale, "alpha")
    _finite_positive(shape, "beta")
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        result = np.exp(2.0 * np.log(scale) + gammaln(3.0 / shape) - gammaln(1.0 / shape))
    return result


def ggd_scale_from_variance(variance: Any, beta: Any) -> Array:
    """Convert variance to GGD scale using the specified shape parameter."""
    var, shape = np.broadcast_arrays(np.asarray(variance, dtype=np.float64),
                                     np.asarray(beta, dtype=np.float64))
    _finite_positive(var, "variance")
    _finite_positive(shape, "beta")
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        return np.exp(0.5 * (np.log(var) + gammaln(1.0 / shape) - gammaln(3.0 / shape)))


def ggd_nll_derivatives(observed: Any, location: Any, alpha: Any, beta: Any,
                        *, smoothing_epsilon: float | None = None) -> dict[str, Array]:
    """Per-sample partial derivatives of normalized NLL w.r.t. location, alpha, beta.

    With beta < 1 the true location derivative is singular at an exact match;
    the returned location derivative there is NaN. Set ``smoothing_epsilon`` to
    obtain a smooth optimization surrogate derivative matching
    :func:`ggd_smoothed_nll`, while continuing to score candidates with
    :func:`ggd_nll`.
    """
    z, loc, scale, shape = np.broadcast_arrays(
        np.asarray(observed, dtype=np.float64), np.asarray(location, dtype=np.float64),
        np.asarray(alpha, dtype=np.float64), np.asarray(beta, dtype=np.float64))
    if not np.all(np.isfinite(z)) or not np.all(np.isfinite(loc)):
        raise ValueError("Observed values and likelihood locations must be finite.")
    _finite_positive(scale, "alpha")
    _finite_positive(shape, "beta")
    if smoothing_epsilon is not None and (not np.isfinite(smoothing_epsilon) or smoothing_epsilon <= 0):
        raise ValueError("smoothing_epsilon must be positive finite when supplied.")
    residual = z - loc
    magnitude = np.abs(residual)
    if smoothing_epsilon is not None:
        magnitude_for_power = np.sqrt(residual * residual + smoothing_epsilon * smoothing_epsilon)
    else:
        magnitude_for_power = magnitude
    power = _power_term(magnitude_for_power, scale, shape)
    ratio_log = np.zeros_like(magnitude_for_power)
    nonzero = magnitude_for_power > 0
    ratio_log[nonzero] = np.log(magnitude_for_power[nonzero]) - np.log(scale[nonzero])
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        d_location = -(shape / scale) * np.sign(residual) * np.power(
            magnitude / scale, shape - 1.0)
        d_alpha = (1.0 - shape * power) / scale
        d_beta = power * ratio_log - digamma(1.0 / shape) / (shape * shape) - 1.0 / shape
    exact_match = magnitude == 0
    d_location = np.asarray(d_location)
    d_location[exact_match & (shape > 1.0)] = 0.0
    d_location[exact_match & (shape == 1.0)] = 0.0  # symmetric subgradient
    d_location[exact_match & (shape < 1.0)] = np.nan
    if smoothing_epsilon is not None:
        smooth_power = _power_term(magnitude_for_power, scale, shape)
        d_location = -(shape / scale) * np.power(
            magnitude_for_power / scale, shape - 2.0) * (residual / scale)
        d_location = np.where(exact_match, 0.0, d_location)
        power = smooth_power
        d_alpha = (1.0 - shape * power) / scale
        d_beta = power * ratio_log - digamma(1.0 / shape) / (shape * shape) - 1.0 / shape
    return {"location": d_location, "alpha": d_alpha, "beta": d_beta}


@dataclass(frozen=True)
class CodeDomain:
    """Metadata for normalized recorded-code values; no implicit gamma conversion."""

    minimum: float = 0.0
    maximum: float = 1.0
    bit_depth: int | None = None
    quantization_step: float | None = None
    representation: str = "normalized-luma-code"

    def __post_init__(self) -> None:
        if not (np.isfinite(self.minimum) and np.isfinite(self.maximum)
                and self.maximum > self.minimum):
            raise ValueError("CodeDomain requires finite maximum > minimum.")
        if self.minimum != 0.0 or self.maximum != 1.0:
            raise ValueError("Likelihood inputs must be explicitly normalized to code range [0, 1].")
        if self.bit_depth is not None and (
                isinstance(self.bit_depth, bool) or int(self.bit_depth) != self.bit_depth
                or self.bit_depth <= 0):
            raise ValueError("bit_depth must be a positive integer when supplied.")
        if self.quantization_step is not None and (
                not np.isfinite(self.quantization_step) or self.quantization_step <= 0):
            raise ValueError("quantization_step must be positive finite when supplied.")
        if not self.representation:
            raise ValueError("representation must name the recorded code/color-space representation.")


@dataclass(frozen=True)
class DetectionLikelihoodInput:
    """Fixed scoring-window observations and per-pixel background GGD statistics."""

    observed_code: Any
    background_location_code: Any
    background_alpha_code: Any
    background_beta: Any
    valid_mask: Any | None = None
    background_count: Any | None = None
    saturated_mask: Any | None = None
    clip_bounds: tuple[float, float] | None = None
    code_domain: CodeDomain = field(default_factory=CodeDomain)
    roi_origin_xy: tuple[int, int] = (0, 0)
    image_domain: str = "rectified"
    capture_profile_id: str | None = None
    background_gradient_x: Any | None = None
    background_gradient_y: Any | None = None
    background_padded_code: Any | None = None
    background_scoring_slice: tuple[slice, slice] | None = None

    @property
    def shape(self) -> tuple[int, int]:
        observed = np.asarray(self.observed_code)
        if observed.ndim != 2:
            raise ValueError("observed_code must be a two-dimensional [y, x] scoring window.")
        return observed.shape

    def arrays(self) -> tuple[Array, Array, Array, Array]:
        shape = self.shape
        mask = self.score_mask()
        observed = _broadcast_field(self.observed_code, shape, "observed_code", finite=False)
        background_location = _broadcast_field(self.background_location_code, shape,
                                               "background_location_code", finite=False)
        background_alpha = _broadcast_field(self.background_alpha_code, shape,
                                            "background_alpha_code", finite=False)
        background_beta = _broadcast_field(self.background_beta, shape,
                                           "background_beta", finite=False)
        for values, name, positive in (
                (background_location, "background_location_code", False),
                (background_alpha, "background_alpha_code", True),
                (background_beta, "background_beta", True)):
            if not np.all(np.isfinite(values[mask])) or (positive and np.any(values[mask] <= 0)):
                qualifier = "finite and positive" if positive else "finite"
                raise ValueError(f"{name} must be {qualifier} on valid scoring pixels.")
        # Invalid/occluded entries are never scored. Substitute harmless values
        # there so vectorized probability calculations do not fail on NaNs.
        observed = np.where(mask, observed, 0.0)
        background_location = np.where(mask, background_location, 0.0)
        background_alpha = np.where(mask, background_alpha, 1.0)
        background_beta = np.where(mask, background_beta, 2.0)
        return observed, background_location, background_alpha, background_beta

    def score_mask(self) -> Array:
        observed = np.asarray(self.observed_code, dtype=np.float64)
        if observed.ndim != 2:
            raise ValueError("observed_code must be a two-dimensional [y, x] scoring window.")
        if self.valid_mask is None:
            mask = np.isfinite(observed)
        else:
            mask = np.asarray(self.valid_mask, dtype=bool)
            if mask.shape != observed.shape:
                raise ValueError("valid_mask must match the fixed scoring-window shape.")
            if np.any(mask & ~np.isfinite(observed)):
                raise ValueError("observed_code is non-finite at a pixel marked valid.")
        if self.saturated_mask is not None:
            saturated = np.asarray(self.saturated_mask, dtype=bool)
            if saturated.shape != observed.shape:
                raise ValueError("saturated_mask must match the fixed scoring-window shape.")
            mask = mask & ~saturated
        if self.clip_bounds is not None:
            low, high = map(float, self.clip_bounds)
            if not (np.isfinite(low) and np.isfinite(high) and low < high):
                raise ValueError("clip_bounds must be finite and increasing.")
            mask = mask & (observed > low) & (observed < high)
        if np.any(mask & ((observed < self.code_domain.minimum)
                          | (observed > self.code_domain.maximum))):
            raise ValueError("Valid observations fall outside the declared CodeDomain.")
        if not np.any(mask):
            raise ValueError("The fixed scoring window contains no valid unsaturated pixels.")
        return mask

    def background_render(self) -> "LikelihoodRender":
        _, background, _, _ = self.arrays()
        padded = self.background_padded_code
        score_slice = self.background_scoring_slice
        if padded is not None:
            padded = np.asarray(padded, dtype=np.float64)
            if score_slice is None:
                raise ValueError("background_scoring_slice is required with background_padded_code.")
            core = padded[score_slice]
            if core.shape != self.shape or not np.allclose(
                    core[self.score_mask()], background[self.score_mask()], rtol=0.0, atol=1e-8):
                raise ValueError("background_padded_code crop must equal background_location_code.")
        return LikelihoodRender(
            predicted_code=background, effective_coverage=np.zeros(self.shape),
            gradient_x=self.background_gradient_x, gradient_y=self.background_gradient_y,
            padded_predicted_code=padded, scoring_slice=score_slice)


@dataclass(frozen=True)
class LikelihoodRender:
    """Renderer output on one fixed score window, optionally with its padded prediction."""

    predicted_code: Any
    effective_coverage: Any = 1.0
    gradient_x: Any | None = None
    gradient_y: Any | None = None
    padded_predicted_code: Any | None = None
    scoring_slice: tuple[slice, slice] | None = None

    def arrays(self, shape: tuple[int, int], mask: Array) -> tuple[Array, Array]:
        predicted = _broadcast_field(self.predicted_code, shape, "predicted_code", finite=False)
        coverage = _broadcast_field(self.effective_coverage, shape, "effective_coverage", finite=False)
        if not (np.all(np.isfinite(predicted[mask])) and np.all(np.isfinite(coverage[mask]))):
            raise ValueError("predicted_code and effective_coverage must be finite on valid scoring pixels.")
        if np.any((coverage[mask] < -1e-9) | (coverage[mask] > 1.0 + 1e-9)):
            raise ValueError("effective_coverage must be between zero and one.")
        predicted = np.where(mask, predicted, 0.0)
        coverage = np.where(mask, np.clip(coverage, 0.0, 1.0), 0.0)
        if (self.gradient_x is None) != (self.gradient_y is None):
            raise ValueError("gradient_x and gradient_y must be supplied together.")
        if self.gradient_x is not None:
            gx = _broadcast_field(self.gradient_x, shape, "gradient_x", finite=False)
            gy = _broadcast_field(self.gradient_y, shape, "gradient_y", finite=False)
            if not (np.all(np.isfinite(gx[mask])) and np.all(np.isfinite(gy[mask]))):
                raise ValueError("Conditional gradients must be finite on valid scoring pixels.")
        if self.padded_predicted_code is not None:
            padded = np.asarray(self.padded_predicted_code, dtype=np.float64)
            if padded.ndim != 2 or self.scoring_slice is None:
                raise ValueError("Padded predictions require a 2-D array and scoring_slice.")
            core = padded[self.scoring_slice]
            if core.shape != shape or not np.allclose(core[mask], predicted[mask], rtol=0.0, atol=1e-8):
                raise ValueError("padded prediction crop must equal predicted_code on valid pixels.")
        return predicted, np.clip(coverage, 0.0, 1.0)

    def with_arrays(self, *, predicted_code: Array | None = None,
                    effective_coverage: Array | None = None) -> "LikelihoodRender":
        predicted = np.asarray(self.predicted_code if predicted_code is None else predicted_code,
                               dtype=np.float64)
        coverage = np.asarray(self.effective_coverage if effective_coverage is None
                              else effective_coverage, dtype=np.float64)
        padded = self.padded_predicted_code
        if padded is not None and predicted_code is not None:
            padded = np.array(padded, dtype=np.float64, copy=True)
            padded[self.scoring_slice] = predicted
        # A supplied gradient belongs to the old image. The padded image, when
        # present, is authoritative and will be differentiated again by L4.
        gx = self.gradient_x if padded is None else None
        gy = self.gradient_y if padded is None else None
        return LikelihoodRender(predicted, coverage, gx, gy, padded, self.scoring_slice)


@dataclass(frozen=True)
class NoiseFeatureSpec:
    """Conditional-noise feature units and the declared stencil applied to predictions."""

    stencil: str = "sobel3"
    intensity_range: tuple[float, float] = (0.0, 1.0)
    gradient_units: str = "normalized-code-per-pixel"
    gradient_range: tuple[float, float] | None = (-1.0, 1.0)

    def __post_init__(self) -> None:
        if self.stencil not in ("sobel3", "central2"):
            raise ValueError("Noise feature stencil must be 'sobel3' or 'central2'.")
        if self.gradient_units not in ("normalized-code-per-pixel", "code-per-pixel"):
            raise ValueError("Unsupported conditional-noise gradient units.")
        low, high = self.intensity_range
        if not (np.isfinite(low) and np.isfinite(high) and high > low):
            raise ValueError("intensity_range must be finite and increasing.")
        if self.gradient_range is not None:
            low, high = self.gradient_range
            if not (np.isfinite(low) and np.isfinite(high) and high > low):
                raise ValueError("gradient_range must be finite and increasing.")


@dataclass(frozen=True)
class ConditionalNoiseField:
    """Provider output. residual_location is bias around predicted_code, in code units."""

    residual_location: Any
    alpha: Any
    beta: Any
    support: Any | None = None
    diagnostics: Mapping[str, Any] = field(default_factory=dict)


class ConditionalNoiseProvider(Protocol):
    feature_spec: NoiseFeatureSpec

    def evaluate(self, predicted_intensity: Array, gradient_x: Array,
                 gradient_y: Array) -> ConditionalNoiseField: ...


def _gradient_features(padded: Array, score_slice: tuple[slice, slice],
                       code_domain: CodeDomain, spec: NoiseFeatureSpec) -> tuple[Array, Array, Array]:
    if len(score_slice) != 2:
        raise ValueError("scoring_slice must contain y and x slices.")
    ys, xs = score_slice
    if any(item.step not in (None, 1) for item in (ys, xs)):
        raise ValueError("scoring_slice may not have a step.")
    y0, y1, _ = ys.indices(padded.shape[0])
    x0, x1, _ = xs.indices(padded.shape[1])
    if y1 <= y0 or x1 <= x0:
        raise ValueError("scoring_slice is empty.")
    if y0 < 1 or x0 < 1 or y1 >= padded.shape[0] or x1 >= padded.shape[1]:
        raise ValueError("Conditional gradients require a one-pixel predicted-image halo.")
    normalized = (padded - code_domain.minimum) / (code_domain.maximum - code_domain.minimum)
    intensity_low, intensity_high = spec.intensity_range
    intensity = intensity_low + normalized[y0:y1, x0:x1] * (intensity_high - intensity_low)
    source = normalized if spec.gradient_units == "normalized-code-per-pixel" else padded
    if spec.stencil == "central2":
        gx = (source[y0:y1, x0 + 1:x1 + 1] - source[y0:y1, x0 - 1:x1 - 1]) * 0.5
        gy = (source[y0 + 1:y1 + 1, x0:x1] - source[y0 - 1:y1 - 1, x0:x1]) * 0.5
    else:
        left = source[y0 - 1:y1 - 1, x0 - 1:x1 - 1] \
            + 2.0 * source[y0:y1, x0 - 1:x1 - 1] \
            + source[y0 + 1:y1 + 1, x0 - 1:x1 - 1]
        right = source[y0 - 1:y1 - 1, x0 + 1:x1 + 1] \
            + 2.0 * source[y0:y1, x0 + 1:x1 + 1] \
            + source[y0 + 1:y1 + 1, x0 + 1:x1 + 1]
        # The vertical Sobel expression is assembled explicitly so its stencil
        # and divisor match the horizontal 3x3 kernel exactly.
        gy_top = source[y0 - 1:y1 - 1, x0 - 1:x1 + 1]
        gy_bottom = source[y0 + 1:y1 + 1, x0 - 1:x1 + 1]
        gx = (right - left) / 8.0
        gy = ((gy_bottom[:, 0:-2] + 2.0 * gy_bottom[:, 1:-1] + gy_bottom[:, 2:])
              - (gy_top[:, 0:-2] + 2.0 * gy_top[:, 1:-1] + gy_top[:, 2:])) / 8.0
    return intensity, gx, gy


def conditional_features(data: DetectionLikelihoodInput, render: LikelihoodRender,
                         feature_spec: NoiseFeatureSpec) -> tuple[Array, Array, Array]:
    """Return predicted-only conditional features in provider-declared units."""
    shape = data.shape
    predicted, _ = render.arrays(shape, data.score_mask())
    if render.padded_predicted_code is not None:
        return _gradient_features(np.asarray(render.padded_predicted_code, dtype=np.float64),
                                  render.scoring_slice, data.code_domain, feature_spec)
    if render.gradient_x is not None:
        lo, hi = feature_spec.intensity_range
        normalized = (predicted - data.code_domain.minimum) / (
            data.code_domain.maximum - data.code_domain.minimum)
        intensity = lo + normalized * (hi - lo)
        gx = _broadcast_field(render.gradient_x, shape, "gradient_x", finite=False)
        gy = _broadcast_field(render.gradient_y, shape, "gradient_y", finite=False)
        mask = data.score_mask()
        intensity = np.where(mask, intensity, 0.0)
        gx, gy = np.where(mask, gx, 0.0), np.where(mask, gy, 0.0)
        return intensity, gx, gy
    raise ValueError("Conditional noise needs predicted gradients or a padded predicted image.")


@dataclass(frozen=True)
class LikelihoodParameters:
    location: Array
    alpha: Array
    beta: Array
    diagnostics: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LikelihoodEvaluation:
    model_id: str
    data_nll: float
    mean_nll: float
    pixel_count: int
    per_pixel_nll: Array | None = None
    partial_derivatives: Mapping[str, Array] | None = None
    distribution_summary: Mapping[str, float] = field(default_factory=dict)
    diagnostics: Mapping[str, Any] = field(default_factory=dict)
    score_mask_sha256: str = ""


@dataclass(frozen=True)
class LikelihoodPairEvaluation:
    model_id: str
    background_only: LikelihoodEvaluation
    detection: LikelihoodEvaluation
    likelihood_improvement: float
    diagnostics: Mapping[str, Any] = field(default_factory=dict)


class LikelihoodModel:
    """Interchangeable probability model; priors and optimization are caller-owned."""

    model_id = "abstract"

    def distribution(self, data: DetectionLikelihoodInput,
                     render: LikelihoodRender) -> LikelihoodParameters:
        raise NotImplementedError

    def distribution_pair(self, data: DetectionLikelihoodInput,
                          background_render: LikelihoodRender,
                          detection_render: LikelihoodRender
                          ) -> tuple[LikelihoodParameters, LikelihoodParameters]:
        return self.distribution(data, background_render), self.distribution(data, detection_render)


class FixedGaussianLikelihood(LikelihoodModel):
    """L0: homoscedastic Gaussian with a fixed standard deviation in code units."""

    model_id = "l0_fixed_gaussian"

    def __init__(self, sigma_code: float):
        self.sigma_code = float(_finite_positive(sigma_code, "sigma_code"))

    def distribution(self, data: DetectionLikelihoodInput,
                     render: LikelihoodRender) -> LikelihoodParameters:
        predicted, _ = render.arrays(data.shape, data.score_mask())
        alpha = math.sqrt(2.0) * self.sigma_code
        return LikelihoodParameters(predicted, np.full(data.shape, alpha),
                                    np.full(data.shape, 2.0),
                                    {"sigma_code": self.sigma_code})


class PerPixelGaussianLikelihood(LikelihoodModel):
    """L1: Gaussian whose variance comes from each background GGD variance."""

    model_id = "l1_per_pixel_gaussian"

    def distribution(self, data: DetectionLikelihoodInput,
                     render: LikelihoodRender) -> LikelihoodParameters:
        predicted, _ = render.arrays(data.shape, data.score_mask())
        _, _, bg_alpha, bg_beta = data.arrays()
        variance = ggd_variance(bg_alpha, bg_beta)
        alpha = ggd_scale_from_variance(variance, 2.0)
        return LikelihoodParameters(predicted, alpha, np.full(data.shape, 2.0),
                                    {"variance_source": "background GGD variance"})


class FixedBackgroundGGDLikelihood(LikelihoodModel):
    """L2: fixed measured-background GGD centered at the rendered code."""

    model_id = "l2_fixed_background_ggd"

    def distribution(self, data: DetectionLikelihoodInput,
                     render: LikelihoodRender) -> LikelihoodParameters:
        predicted, _ = render.arrays(data.shape, data.score_mask())
        _, _, bg_alpha, bg_beta = data.arrays()
        return LikelihoodParameters(predicted, bg_alpha, bg_beta,
                                    {"noise_model": "fixed background GGD"})


def _resolve_nonnegative_field(value: Any | Callable[[Array], Any], intensity: Array,
                               shape: tuple[int, int], name: str) -> Array:
    result = value(intensity) if callable(value) else value
    field = _broadcast_field(result, shape, name)
    if np.any(field < 0):
        raise ValueError(f"{name} must be nonnegative.")
    return field


class CoverageAwareGGDLikelihood(LikelihoodModel):
    """L3: coverage-aware variance with an explicitly heuristic shape blend."""

    model_id = "l3_coverage_aware_ggd"

    def __init__(self, *, camera_variance: float | Array | Callable[[Array], Any] = 0.0,
                 foreground_beta: float = 2.0,
                 foreground_extra_variance: float | Array = 0.0,
                 variance_floor: float = 1e-12,
                 beta_bounds: tuple[float, float] = (0.25, 8.0)):
        self.camera_variance = camera_variance
        self.foreground_beta = float(_finite_positive(foreground_beta, "foreground_beta"))
        self.foreground_extra_variance = foreground_extra_variance
        self.variance_floor = float(_finite_positive(variance_floor, "variance_floor"))
        self.beta_bounds = tuple(map(float, beta_bounds))
        if not (0 < self.beta_bounds[0] <= self.beta_bounds[1]):
            raise ValueError("beta_bounds must be positive and increasing.")
        if not self.beta_bounds[0] <= self.foreground_beta <= self.beta_bounds[1]:
            raise ValueError("foreground_beta must be inside beta_bounds.")

    def distribution(self, data: DetectionLikelihoodInput,
                     render: LikelihoodRender) -> LikelihoodParameters:
        predicted, coverage = render.arrays(data.shape, data.score_mask())
        _, bg_location, bg_alpha, bg_beta = data.arrays()
        bg_variance = ggd_variance(bg_alpha, bg_beta)
        camera_bg = _resolve_nonnegative_field(self.camera_variance,
                                               bg_location,
                                               data.shape, "camera_variance(background)")
        camera_pred = _resolve_nonnegative_field(self.camera_variance, predicted,
                                                 data.shape, "camera_variance(predicted)")
        extra = _broadcast_field(self.foreground_extra_variance, data.shape,
                                 "foreground_extra_variance")
        if np.any(extra < 0):
            raise ValueError("foreground_extra_variance must be nonnegative.")
        variance = ((1.0 - coverage) ** 2 * np.maximum(bg_variance - camera_bg, 0.0)
                    + camera_pred + coverage ** 2 * extra)
        variance = np.maximum(variance, self.variance_floor)
        beta = np.clip((1.0 - coverage) * bg_beta + coverage * self.foreground_beta,
                       *self.beta_bounds)
        alpha = ggd_scale_from_variance(variance, beta)
        return LikelihoodParameters(predicted, alpha, beta,
                                    {"variance_model": "(1-m)^2 max(Vbg-Vcam_bg,0) + Vcam_pred + m^2 Vball_extra",
                                     "shape_interpolation": "linear coverage blend heuristic",
                                     "camera_variance_source": "configured mock/provider",
                                     "sample_count_scales_observation_noise": False})


def _provider_field(provider: ConditionalNoiseProvider | None,
                    data: DetectionLikelihoodInput, render: LikelihoodRender
                    ) -> tuple[Array, Array, Array, Array, Mapping[str, Any]]:
    shape = data.shape
    if provider is None:
        zeros = np.zeros(shape, dtype=np.float64)
        return zeros, np.ones(shape), np.full(shape, 2.0), np.zeros(shape, dtype=bool), {
            "provider_status": "unavailable"}
    intensity, gx, gy = conditional_features(data, render, provider.feature_spec)
    provided = provider.evaluate(intensity, gx, gy)
    location = _broadcast_field(provided.residual_location, shape, "residual_location",
                                finite=False)
    alpha = _broadcast_field(provided.alpha, shape, "conditional alpha", finite=False)
    beta = _broadcast_field(provided.beta, shape, "conditional beta", finite=False)
    support = (np.ones(shape, dtype=bool) if provided.support is None
               else np.broadcast_to(np.asarray(provided.support, dtype=bool), shape).copy())
    support &= np.isfinite(location) & np.isfinite(alpha) & np.isfinite(beta) & (alpha > 0) & (beta > 0)
    return location, alpha, beta, support, dict(provided.diagnostics)


class ConditionalGGDLikelihood(LikelihoodModel):
    """L4: conditional GGD plus an endpoint-preserving scene-specific correction."""

    model_id = "l4_conditional_ggd"

    def __init__(self, provider: ConditionalNoiseProvider | None, *,
                 correction: str = "endpoint_preserving", coverage_power: float = 2.0,
                 foreground_extra_variance: float | Array = 0.0,
                 variance_floor: float = 1e-12,
                 beta_bounds: tuple[float, float] = (0.25, 8.0),
                 fallback_model: str | LikelihoodModel = "l3"):
        if correction not in ("endpoint_preserving", "conservative_excess"):
            raise ValueError("correction must be endpoint_preserving or conservative_excess.")
        self._fallback_instance: LikelihoodModel | None = None
        if isinstance(fallback_model, LikelihoodModel):
            if fallback_model.model_id not in (FixedBackgroundGGDLikelihood.model_id,
                                               CoverageAwareGGDLikelihood.model_id):
                raise ValueError("Conditional fallback instance must be an L2 or L3 likelihood.")
            self._fallback_instance = fallback_model
            self.fallback_model = fallback_model.model_id
        elif fallback_model in ("l2", "l3"):
            self.fallback_model = fallback_model
        else:
            raise ValueError("fallback_model must be 'l2', 'l3', or a configured L2/L3 model.")
        self.provider = provider
        self.correction = correction
        self.coverage_power = float(_finite_positive(coverage_power, "coverage_power"))
        self.foreground_extra_variance = foreground_extra_variance
        self.variance_floor = float(_finite_positive(variance_floor, "variance_floor"))
        self.beta_bounds = tuple(map(float, beta_bounds))
        if not (0 < self.beta_bounds[0] <= self.beta_bounds[1]):
            raise ValueError("beta_bounds must be positive and increasing.")

    def _fallback(self, data: DetectionLikelihoodInput, render: LikelihoodRender,
                  reason: str) -> LikelihoodParameters:
        if self._fallback_instance is not None:
            result = self._fallback_instance.distribution(data, render)
        elif self.fallback_model == "l2":
            result = FixedBackgroundGGDLikelihood().distribution(data, render)
        else:
            result = CoverageAwareGGDLikelihood().distribution(data, render)
        return LikelihoodParameters(result.location, result.alpha, result.beta,
                                    {**result.diagnostics, "fallback": self.fallback_model,
                                     "fallback_reason": reason})

    def distribution(self, data: DetectionLikelihoodInput,
                     render: LikelihoodRender) -> LikelihoodParameters:
        background = data.background_render()
        return self.distribution_pair(data, background, render)[1]

    def distribution_pair(self, data: DetectionLikelihoodInput,
                          background_render: LikelihoodRender,
                          detection_render: LikelihoodRender
                          ) -> tuple[LikelihoodParameters, LikelihoodParameters]:
        shape = data.shape
        bg_pred, _ = background_render.arrays(shape, data.score_mask())
        pred, coverage = detection_render.arrays(shape, data.score_mask())
        if self.provider is None:
            return (self._fallback(data, background_render, "provider-unavailable"),
                    self._fallback(data, detection_render, "provider-unavailable"))
        try:
            gen_bg_loc, gen_bg_alpha, gen_bg_beta, support_bg, diag_bg = _provider_field(
                self.provider, data, background_render)
            gen_pred_loc, gen_pred_alpha, gen_pred_beta, support_pred, diag_pred = _provider_field(
                self.provider, data, detection_render)
        except (ValueError, TypeError, FloatingPointError, RuntimeError) as exc:
            reason = f"conditional-features-unavailable:{type(exc).__name__}"
            return (self._fallback(data, background_render, reason),
                    self._fallback(data, detection_render, reason))
        shared_support = support_bg & support_pred
        _, _, bg_alpha, bg_beta = data.arrays()
        bg_variance = ggd_variance(bg_alpha, bg_beta)
        safe_bg_alpha = np.where(support_bg, gen_bg_alpha, 1.0)
        safe_bg_beta = np.where(support_bg, gen_bg_beta, 2.0)
        safe_pred_alpha = np.where(support_pred, gen_pred_alpha, 1.0)
        safe_pred_beta = np.where(support_pred, gen_pred_beta, 2.0)
        gen_bg_variance = ggd_variance(np.maximum(safe_bg_alpha, self.variance_floor),
                                       np.maximum(safe_bg_beta, self.beta_bounds[0]))
        gen_pred_variance = ggd_variance(np.maximum(safe_pred_alpha, self.variance_floor),
                                         np.maximum(safe_pred_beta, self.beta_bounds[0]))
        extra = _broadcast_field(self.foreground_extra_variance, shape,
                                 "foreground_extra_variance")
        if np.any(extra < 0):
            raise ValueError("foreground_extra_variance must be nonnegative.")

        def make_fields(code: Array, m: Array,
                        use_detection_prediction: bool) -> LikelihoodParameters:
            weight = np.power(1.0 - m, self.coverage_power)
            if use_detection_prediction:
                predicted_noise_loc = gen_pred_loc
                predicted_noise_variance = gen_pred_variance
                predicted_noise_beta = gen_pred_beta
            else:
                predicted_noise_loc = gen_bg_loc
                predicted_noise_variance = gen_bg_variance
                predicted_noise_beta = gen_bg_beta
            location = code + predicted_noise_loc - weight * gen_bg_loc
            beta_log = (np.log(np.maximum(predicted_noise_beta, self.beta_bounds[0]))
                        + weight * (np.log(bg_beta) - np.log(np.maximum(gen_bg_beta,
                                                                        self.beta_bounds[0]))))
            beta = np.clip(np.exp(beta_log), *self.beta_bounds)
            if self.correction == "endpoint_preserving":
                variance = (predicted_noise_variance * np.exp(
                    weight * (np.log(np.maximum(bg_variance, self.variance_floor))
                              - np.log(np.maximum(gen_bg_variance, self.variance_floor))))
                            + m * m * extra)
            else:
                variance = (predicted_noise_variance
                            + weight * np.maximum(bg_variance - gen_bg_variance, 0.0)
                            + m * m * extra)
            variance = np.maximum(variance, self.variance_floor)
            alpha = ggd_scale_from_variance(variance, beta)
            fallback = self._fallback(data,
                                      background_render if not use_detection_prediction
                                      else detection_render,
                                      "conditional-support-unavailable")
            location = np.where(shared_support, location, fallback.location)
            alpha = np.where(shared_support, alpha, fallback.alpha)
            beta = np.where(shared_support, beta, fallback.beta)
            valid_count = int(np.count_nonzero(shared_support & data.score_mask()))
            pixel_count = int(np.count_nonzero(data.score_mask()))
            return LikelihoodParameters(location, alpha, beta, {
                "correction": self.correction,
                "coverage_weight": "(1-m)^coverage_power",
                "coverage_power": self.coverage_power,
                "generic_provider_status": "available" if valid_count else "no-supported-pixels",
                "generic_supported_pixels": valid_count,
                "generic_unsupported_pixels": pixel_count - valid_count,
                "fallback": self.fallback_model if valid_count < pixel_count else None,
                "background_provider": dict(diag_bg),
                "prediction_provider": dict(diag_pred),
                "background_endpoint_exact": self.correction == "endpoint_preserving",
                "foreground_extra_variance": "m^2 * configured value",
            })

        bg_cov = np.zeros(shape, dtype=np.float64)
        bg_fields = make_fields(bg_pred, bg_cov, False)
        det_fields = make_fields(pred, coverage, True)
        return bg_fields, det_fields


LIKELIHOOD_REGISTRY: dict[str, type[LikelihoodModel]] = {
    FixedGaussianLikelihood.model_id: FixedGaussianLikelihood,
    PerPixelGaussianLikelihood.model_id: PerPixelGaussianLikelihood,
    FixedBackgroundGGDLikelihood.model_id: FixedBackgroundGGDLikelihood,
    CoverageAwareGGDLikelihood.model_id: CoverageAwareGGDLikelihood,
    ConditionalGGDLikelihood.model_id: ConditionalGGDLikelihood,
}


def make_likelihood(model_id: str, **kwargs: Any) -> LikelihoodModel:
    """Construct an interchangeable likelihood by its stable model ID."""
    try:
        constructor = LIKELIHOOD_REGISTRY[model_id]
    except KeyError as exc:
        raise ValueError(f"Unknown likelihood model ID: {model_id}") from exc
    return constructor(**kwargs)  # type: ignore[call-arg,return-value]


def _score_one(data: DetectionLikelihoodInput, model: LikelihoodModel,
               parameters: LikelihoodParameters, *, return_per_pixel: bool,
               return_derivatives: bool) -> LikelihoodEvaluation:
    observed, _, _, _ = data.arrays()
    mask = data.score_mask()
    terms = np.asarray(ggd_nll(observed, parameters.location, parameters.alpha,
                               parameters.beta, reduction="none"), dtype=np.float64)
    selected = terms[mask]
    if not np.all(np.isfinite(selected)):
        raise FloatingPointError(f"{model.model_id} produced a non-finite NLL on valid pixels.")
    per_pixel = None
    if return_per_pixel:
        per_pixel = np.full(data.shape, np.nan, dtype=np.float64)
        per_pixel[mask] = selected
    derivatives = None
    if return_derivatives:
        all_derivatives = ggd_nll_derivatives(observed, parameters.location,
                                              parameters.alpha, parameters.beta)
        derivatives = {name: np.where(mask, value, np.nan)
                       for name, value in all_derivatives.items()}
    mask_hash = hashlib.sha256(np.ascontiguousarray(mask).view(np.uint8)).hexdigest()
    background_count_summary = None
    if data.background_count is not None:
        count = _broadcast_field(data.background_count, data.shape, "background_count", finite=False)
        if not np.all(np.isfinite(count[mask])) or np.any(count[mask] < 0):
            raise ValueError("background_count must be finite and nonnegative on valid scoring pixels.")
        background_count_summary = {"minimum": float(np.min(count[mask])),
                                    "median": float(np.median(count[mask])),
                                    "maximum": float(np.max(count[mask]))}
    summary = {"alpha_mean": float(np.mean(parameters.alpha[mask])),
               "alpha_median": float(np.median(parameters.alpha[mask])),
               "beta_mean": float(np.mean(parameters.beta[mask])),
               "beta_median": float(np.median(parameters.beta[mask]))}
    return LikelihoodEvaluation(
        model_id=model.model_id, data_nll=float(np.sum(selected)),
        mean_nll=float(np.mean(selected)), pixel_count=int(mask.sum()),
        per_pixel_nll=per_pixel, partial_derivatives=derivatives,
        distribution_summary=summary,
        diagnostics={**dict(parameters.diagnostics),
                     "nll_kind": "normalized continuous density in declared code units",
                     "quantization_step_recorded_only": data.code_domain.quantization_step,
                     "bit_depth": data.code_domain.bit_depth,
                     "code_representation": data.code_domain.representation,
                     "sample_count_changes_observation_variance": False,
                     "roi_origin_xy": tuple(data.roi_origin_xy),
                     "image_domain": data.image_domain,
                     "capture_profile_id": data.capture_profile_id,
                     "scored_pixel_count": int(mask.sum()),
                     "excluded_pixel_count": int(mask.size - mask.sum()),
                     "background_count_summary": background_count_summary,
                     "background_count_used_as_noise_multiplier": False},
        score_mask_sha256=mask_hash)


def score_likelihood(data: DetectionLikelihoodInput, model: LikelihoodModel,
                     render: LikelihoodRender, *, return_per_pixel: bool = False,
                     return_derivatives: bool = False) -> LikelihoodEvaluation:
    """Evaluate one hypothesis on the input's fixed valid scoring set."""
    parameters = model.distribution(data, render)
    return _score_one(data, model, parameters, return_per_pixel=return_per_pixel,
                      return_derivatives=return_derivatives)


def score_hypotheses(data: DetectionLikelihoodInput, model: LikelihoodModel,
                     detection_render: LikelihoodRender, *,
                     background_render: LikelihoodRender | None = None,
                     return_per_pixel: bool = False,
                     return_derivatives: bool = False) -> LikelihoodPairEvaluation:
    """Compare background-only H0 with detection H1 using one fixed score mask."""
    background = data.background_render() if background_render is None else background_render
    mask = data.score_mask()
    if isinstance(model, ConditionalGGDLikelihood):
        _, background_location, _, _ = data.arrays()
        h0_predicted, h0_coverage = background.arrays(data.shape, mask)
        if (np.any(np.abs(h0_coverage[mask]) > 1e-9)
                or not np.allclose(h0_predicted[mask], background_location[mask],
                                   rtol=0.0, atol=1e-8)):
            raise ValueError("H0 must render the measured background location with zero coverage.")
    background_parameters, detection_parameters = model.distribution_pair(
        data, background, detection_render)
    h0 = _score_one(data, model, background_parameters,
                    return_per_pixel=return_per_pixel, return_derivatives=return_derivatives)
    h1 = _score_one(data, model, detection_parameters,
                    return_per_pixel=return_per_pixel, return_derivatives=return_derivatives)
    if h0.score_mask_sha256 != h1.score_mask_sha256 or h0.pixel_count != h1.pixel_count:
        raise AssertionError("H0 and H1 must use the exact same fixed scoring pixels.")
    return LikelihoodPairEvaluation(
        model_id=model.model_id, background_only=h0, detection=h1,
        likelihood_improvement=h0.data_nll - h1.data_nll,
        diagnostics={"same_score_mask": True, "score_mask_sha256": h0.score_mask_sha256,
                     "score_window_shape_yx": tuple(mask.shape),
                     "score_is_calibrated_probability": False,
                     "prior_terms_included": False})


def finite_difference_render_gradient(data: DetectionLikelihoodInput,
                                      model: LikelihoodModel,
                                      render: LikelihoodRender, *,
                                      variable: str = "predicted_code",
                                      epsilon: float = 1e-5) -> Array:
    """Expensive finite-difference reference for a model objective.

    Computes d(total NLL)/d each predicted-code or coverage pixel. For L4 this
    also rebuilds conditional gradient features from the renderer's padded
    prediction. It is intended for small fixtures/gradient checks, not fitting.
    """
    if variable not in ("predicted_code", "effective_coverage"):
        raise ValueError("variable must be predicted_code or effective_coverage.")
    if not np.isfinite(epsilon) or epsilon <= 0:
        raise ValueError("epsilon must be positive finite.")
    if isinstance(model, ConditionalGGDLikelihood) and render.padded_predicted_code is None:
        raise ValueError("L4 finite differences require padded_predicted_code so gradients can be rebuilt.")
    predicted = _broadcast_field(render.predicted_code, data.shape, "predicted_code")
    coverage = _broadcast_field(render.effective_coverage, data.shape, "effective_coverage")
    mask = data.score_mask()
    gradient = np.zeros(data.shape, dtype=np.float64)
    for y, x in zip(*np.nonzero(mask)):
        if variable == "predicted_code":
            plus_values = np.array(predicted, copy=True)
            minus_values = np.array(predicted, copy=True)
            plus_values[y, x] += epsilon
            minus_values[y, x] -= epsilon
            plus = render.with_arrays(predicted_code=plus_values)
            minus = render.with_arrays(predicted_code=minus_values)
            step = 2.0 * epsilon
        else:
            lo = max(0.0, coverage[y, x] - epsilon)
            hi = min(1.0, coverage[y, x] + epsilon)
            if hi <= lo:
                continue
            plus_values = np.array(coverage, copy=True)
            minus_values = np.array(coverage, copy=True)
            plus_values[y, x], minus_values[y, x] = hi, lo
            plus = render.with_arrays(effective_coverage=plus_values)
            minus = render.with_arrays(effective_coverage=minus_values)
            step = hi - lo
        fp = score_likelihood(data, model, plus).data_nll
        fm = score_likelihood(data, model, minus).data_nll
        gradient[y, x] = (fp - fm) / step
    return gradient
