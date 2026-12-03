"""Single-candidate photometric detection refinement.

This module owns candidate initialization, bounded optimization, result assembly,
and local uncertainty. Geometry, rendering, camera response, and likelihood stay
in interchangeable provider implementations supplied by the caller.

The Python bridge contract is documented in
``docs/photometric-detection-refinement.md``. In short, ``model`` supplies a
geometry initializer and parameter schema plus interchangeable ``renderer``
and ``likelihood`` objects. Both operate on the fixed ROI carried by
``DetectionInput``; every objective evaluation scores the same validity mask.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field, is_dataclass
import json
import math
import time
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

import numpy as np
from scipy.optimize import lsq_linear, minimize
from scipy.special import gammaln


RESULT_SCHEMA_VERSION = "detection-result-v1"


@dataclass
class DetectionInput:
    """Observed patch and immutable background model, with coordinates in pixels.

    The arrays are ROI-local and indexed ``[y, x]``. ``roi_origin_xy`` is the
    full-image location of array element ``[0, 0]``. ``scoring_window`` is an
    optional ROI-local ``(x0, y0, x1, y1)`` rectangle with an exclusive upper
    bound. Candidate bounds are explicit caller constraints; no apparent ball
    diameter or motion is inferred from frame rate.
    """

    observed_code: Any
    background_location_code: Any
    background_alpha_code: Any
    background_beta: Any
    valid_mask: Any
    roi_origin_xy: tuple[int, int]
    full_image_size: tuple[int, int]
    candidate_center_xy: tuple[float, float]
    scoring_window: tuple[int, int, int, int] | None = None
    image_domain: str | None = None
    code_representation: str = "normalized_code"
    color_space: str = "luma-code"
    original_bit_depth: int | None = None
    quantization_step: float | None = None
    clipping_bounds: tuple[float, float] | None = None
    capture_profile_id: str | None = None
    background_count: Any | None = None
    candidate_radius_px: float | None = None
    candidate_radius_bounds_px: tuple[float, float] | None = None
    candidate_extent_xy: tuple[float, float] | None = None
    candidate_center_bounds_xy: tuple[float, float, float, float] | None = None
    candidate_blur_displacement_xy: tuple[float, float] | None = None
    frame_metadata: Mapping[str, Any] | None = None
    original_patch_ref: Any | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "DetectionInput":
        """Build from the shared-contract camelCase shape or Python field names."""
        aliases = {
            "observedCode": "observed_code",
            "backgroundLocationCode": "background_location_code",
            "backgroundAlphaCode": "background_alpha_code",
            "backgroundBeta": "background_beta",
            "backgroundCount": "background_count",
            "validMask": "valid_mask",
            "roiOriginXY": "roi_origin_xy",
            "scoringWindow": "scoring_window",
            "fullImageSize": "full_image_size",
            "imageDomain": "image_domain",
            "codeRepresentation": "code_representation",
            "colorSpace": "color_space",
            "originalBitDepth": "original_bit_depth",
            "quantizationStep": "quantization_step",
            "clippingBounds": "clipping_bounds",
            "captureProfileId": "capture_profile_id",
            "candidateCenterXY": "candidate_center_xy",
            "candidateRadiusPx": "candidate_radius_px",
            "candidateRadiusBoundsPx": "candidate_radius_bounds_px",
            "candidateExtentXY": "candidate_extent_xy",
            "candidateCenterBoundsXY": "candidate_center_bounds_xy",
            "candidateBlurDisplacementXY": "candidate_blur_displacement_xy",
            "frameMetadata": "frame_metadata",
            "originalPatchRef": "original_patch_ref",
        }
        values = {aliases.get(key, key): item for key, item in value.items()}
        return cls(**values)

    def arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray,
                              np.ndarray, np.ndarray | None]:
        observed = np.asarray(self.observed_code, dtype=np.float64)
        if observed.ndim != 2 or not observed.size:
            raise ValueError("observed_code must be a non-empty [y, x] array")
        shape = observed.shape

        def image(name: str, value: Any, dtype: Any = np.float64) -> np.ndarray:
            try:
                result = np.broadcast_to(np.asarray(value, dtype=dtype), shape)
            except ValueError as exc:
                raise ValueError(f"{name} must be scalar or match observed_code") from exc
            return result

        background = image("background_location_code", self.background_location_code)
        alpha = image("background_alpha_code", self.background_alpha_code)
        beta = image("background_beta", self.background_beta)
        valid = image("valid_mask", self.valid_mask, bool).astype(bool, copy=False)
        count = None if self.background_count is None else image(
            "background_count", self.background_count, np.float64)
        if not (len(self.roi_origin_xy) == 2 and len(self.full_image_size) == 2):
            raise ValueError("roi_origin_xy and full_image_size must be XY pairs")
        if len(self.candidate_center_xy) != 2 or not np.isfinite(self.candidate_center_xy).all():
            raise ValueError("candidate_center_xy must contain two finite coordinates")
        if self.image_domain not in ("rectified", "native"):
            raise ValueError("image_domain must explicitly be 'rectified' or 'native'")
        if not self.code_representation or not self.color_space:
            raise ValueError("code_representation and color_space must be explicit")
        if self.original_bit_depth is not None and int(self.original_bit_depth) <= 0:
            raise ValueError("original_bit_depth must be positive when supplied")
        if self.quantization_step is not None and (
                not np.isfinite(self.quantization_step) or self.quantization_step <= 0):
            raise ValueError("quantization_step must be positive and finite when supplied")
        if self.clipping_bounds is not None:
            if (len(self.clipping_bounds) != 2 or not np.isfinite(self.clipping_bounds).all() or
                    not 0 <= self.clipping_bounds[0] < self.clipping_bounds[1] <= 1):
                raise ValueError("clipping_bounds must be an ordered pair in [0, 1]")
        width, height = (int(self.full_image_size[0]), int(self.full_image_size[1]))
        ox, oy = (int(self.roi_origin_xy[0]), int(self.roi_origin_xy[1]))
        if width <= 0 or height <= 0 or ox < 0 or oy < 0 or ox + shape[1] > width or oy + shape[0] > height:
            raise ValueError("ROI must lie inside full_image_size")
        if self.scoring_window is not None:
            if len(self.scoring_window) != 4:
                raise ValueError("scoring_window must be (x0, y0, x1, y1)")
            x0, y0, x1, y1 = map(int, self.scoring_window)
            if not (0 <= x0 < x1 <= shape[1] and 0 <= y0 < y1 <= shape[0]):
                raise ValueError("scoring_window must be a non-empty ROI-local rectangle")
        if self.candidate_radius_px is not None and (
                not np.isfinite(self.candidate_radius_px) or self.candidate_radius_px <= 0):
            raise ValueError("candidate_radius_px must be positive and finite")
        if self.candidate_radius_bounds_px is not None:
            lo, hi = self.candidate_radius_bounds_px
            if not (np.isfinite(lo) and np.isfinite(hi) and 0 < lo <= hi):
                raise ValueError("candidate_radius_bounds_px must be positive and ordered")
        if self.candidate_extent_xy is not None and (
                len(self.candidate_extent_xy) != 2 or
                not np.isfinite(self.candidate_extent_xy).all() or
                min(self.candidate_extent_xy) <= 0):
            raise ValueError("candidate_extent_xy must contain positive half-extents")
        if self.candidate_center_bounds_xy is not None:
            if len(self.candidate_center_bounds_xy) != 4:
                raise ValueError("candidate_center_bounds_xy must be (xmin, ymin, xmax, ymax)")
            xmin, ymin, xmax, ymax = self.candidate_center_bounds_xy
            if not (np.isfinite([xmin, ymin, xmax, ymax]).all() and xmin <= xmax and ymin <= ymax):
                raise ValueError("candidate center bounds must be finite and ordered")
            cx, cy = self.candidate_center_xy
            if not (xmin <= cx <= xmax and ymin <= cy <= ymax):
                raise ValueError("candidate_center_xy must be inside candidate_center_bounds_xy")
        if self.candidate_blur_displacement_xy is not None and (
                len(self.candidate_blur_displacement_xy) != 2 or
                not np.isfinite(self.candidate_blur_displacement_xy).all()):
            raise ValueError("candidate_blur_displacement_xy must be a finite XY pair")
        finite_mask = valid
        if not (np.isfinite(observed[finite_mask]).all() and
                np.isfinite(background[finite_mask]).all() and
                np.isfinite(alpha[finite_mask]).all() and
                np.isfinite(beta[finite_mask]).all()):
            raise ValueError("valid pixels must have finite observations and background parameters")
        if (np.any((observed[finite_mask] < 0.0) | (observed[finite_mask] > 1.0)) or
                np.any((background[finite_mask] < 0.0) | (background[finite_mask] > 1.0))):
            raise ValueError("observed and background code values must be normalized to [0, 1]")
        if np.any(alpha[finite_mask] <= 0) or np.any(beta[finite_mask] <= 0):
            raise ValueError("background GGD alpha and beta must be positive on valid pixels")
        if count is not None and (not np.isfinite(count[finite_mask]).all() or np.any(count[finite_mask] < 0)):
            raise ValueError("background_count must be finite and non-negative on valid pixels")
        return observed, background, alpha, beta, valid, count

    def score_mask(self, valid_mask: np.ndarray | None = None) -> np.ndarray:
        if valid_mask is None:
            valid_mask = np.asarray(self.valid_mask, dtype=bool)
        mask = np.array(valid_mask, dtype=bool, copy=True)
        if self.scoring_window is not None:
            x0, y0, x1, y1 = map(int, self.scoring_window)
            window = np.zeros(mask.shape, dtype=bool)
            window[y0:y1, x0:x1] = True
            mask &= window
        return mask


@dataclass(frozen=True)
class SeedHypothesis:
    center_xy: tuple[float, float]
    radius_px: float | None = None
    blur_displacement_xy: tuple[float, float] | None = None
    polarity: int = 0
    source: str = "candidate"
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"center_xy": list(self.center_xy), "radius_px": self.radius_px,
                "blur_displacement_xy": (None if self.blur_displacement_xy is None else
                                           list(self.blur_displacement_xy)),
                "polarity": self.polarity, "source": self.source, "score": self.score}


@dataclass(frozen=True)
class ParameterSpec:
    """A named scalar parameter in model state, with optimizer scale and bounds."""

    name: str
    initial: float
    lower: float = -math.inf
    upper: float = math.inf
    scale: float = 1.0
    block: str = "nuisance"
    transform: str = "identity"
    frozen: bool = False
    profiled: bool = False
    prior_mean: float | None = None
    prior_sigma: float | None = None

    @classmethod
    def from_value(cls, value: Any, default_block: str = "nuisance") -> "ParameterSpec":
        if isinstance(value, cls):
            result = value
        else:
            fields = _as_mapping(value)
            name = str(fields["name"])
            inferred_block = name.split(".", 1)[0] if "." in name else default_block
            result = cls(
                name=name,
                initial=float(fields.get("initial", fields.get("value", 0.0))),
                lower=float(fields.get("lower", fields.get("lower_bound", -math.inf))),
                upper=float(fields.get("upper", fields.get("upper_bound", math.inf))),
                scale=float(fields.get("scale", 1.0)),
                block=str(fields.get("block", inferred_block)),
                transform=str(fields.get("transform", "identity")),
                frozen=bool(fields.get("frozen", False)),
                profiled=bool(fields.get("profiled", False)),
                prior_mean=(None if fields.get("prior_mean") is None else float(fields["prior_mean"])),
                prior_sigma=(None if fields.get("prior_sigma") is None else float(fields["prior_sigma"])),
            )
        if not result.name or not np.isfinite(result.initial):
            raise ValueError("parameter names and initial values must be valid")
        if math.isnan(result.lower) or math.isnan(result.upper) or result.lower > result.upper:
            raise ValueError(f"invalid bounds for parameter {result.name}")
        if not np.isfinite(result.scale) or result.scale <= 0:
            raise ValueError(f"parameter scale must be positive for {result.name}")
        if result.transform not in ("identity", "log"):
            raise ValueError(f"unsupported transform {result.transform!r} for {result.name}")
        if result.transform == "log" and (result.initial <= 0 or result.lower <= 0):
            raise ValueError(f"log-transformed parameter {result.name} requires positive initial/lower bound")
        if not result.lower <= result.initial <= result.upper:
            raise ValueError(f"initial value for {result.name} lies outside its bounds")
        if result.prior_sigma is not None and (not np.isfinite(result.prior_sigma) or result.prior_sigma <= 0):
            raise ValueError(f"prior_sigma must be positive for {result.name}")
        return result


@dataclass
class RefinementOptions:
    optimizer: str = "auto"
    appearance_strategy: str = "joint"
    max_evaluations: int = 600
    max_seed_hypotheses: int = 12
    seed_surprise_threshold_nats: float = 1.0
    rejection_threshold_nats: float = 0.0
    ambiguity_delta_nats: float = 1.0
    fit_tolerance: float = 1e-5
    freeze_parameters: tuple[str, ...] = ()
    warm_start: Mapping[str, float] | None = None
    priors: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    likelihood_config: Mapping[str, Any] = field(default_factory=dict)
    compute_uncertainty: bool = True
    uncertainty_max_evaluations: int = 512
    uncertainty_step: float = 0.02
    uncertainty_rank_tolerance: float = 1e-8
    plateau_probe_step: float = 0.05
    max_plateau_probes: int = 32
    max_iterations: int = 250
    appearance_irls_iterations: int = 30
    appearance_irls_smoothing: float = 1e-6
    appearance_irls_weight_cap: float = 1e8
    appearance_irls_tolerance: float = 1e-7
    verbose: int = 0

    @classmethod
    def from_value(cls, value: Any | None) -> "RefinementOptions":
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        fields = _as_mapping(value)
        aliases = {
            "maxEvaluations": "max_evaluations", "maxSeedHypotheses": "max_seed_hypotheses",
            "appearanceStrategy": "appearance_strategy",
            "seedSurpriseThresholdNats": "seed_surprise_threshold_nats",
            "rejectionThresholdNats": "rejection_threshold_nats",
            "ambiguityDeltaNats": "ambiguity_delta_nats", "fitTolerance": "fit_tolerance",
            "freezeParameters": "freeze_parameters", "warmStart": "warm_start",
            "likelihoodConfig": "likelihood_config", "computeUncertainty": "compute_uncertainty",
            "uncertaintyMaxEvaluations": "uncertainty_max_evaluations",
            "uncertaintyStep": "uncertainty_step", "maxIterations": "max_iterations",
            "plateauProbeStep": "plateau_probe_step", "maxPlateauProbes": "max_plateau_probes",
            "appearanceIrlsIterations": "appearance_irls_iterations",
            "appearanceIrlsSmoothing": "appearance_irls_smoothing",
            "appearanceIrlsWeightCap": "appearance_irls_weight_cap",
            "appearanceIrlsTolerance": "appearance_irls_tolerance",
        }
        fields = {aliases.get(key, key): item for key, item in fields.items()}
        return cls(**fields)

    def validate(self) -> None:
        if isinstance(self.freeze_parameters, str):
            self.freeze_parameters = (self.freeze_parameters,)
        else:
            self.freeze_parameters = tuple(self.freeze_parameters)
        if self.optimizer.lower() not in ("auto", "powell", "l-bfgs-b"):
            raise ValueError("optimizer must be auto, Powell, or L-BFGS-B")
        if self.appearance_strategy not in ("joint", "auto", "profile_linear_gaussian", "fixed_ggd_irls"):
            raise ValueError("appearance_strategy must be joint, auto, profile_linear_gaussian, or fixed_ggd_irls")
        for name in ("max_evaluations", "max_seed_hypotheses", "uncertainty_max_evaluations",
                     "max_iterations", "max_plateau_probes"):
            if int(getattr(self, name)) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.seed_surprise_threshold_nats < 0 or self.rejection_threshold_nats < 0:
            raise ValueError("surprise and rejection thresholds must be non-negative")
        if self.ambiguity_delta_nats < 0 or self.fit_tolerance <= 0:
            raise ValueError("ambiguity threshold must be non-negative and fit tolerance positive")
        if self.uncertainty_step <= 0 or self.uncertainty_rank_tolerance <= 0:
            raise ValueError("uncertainty step and rank tolerance must be positive")
        if self.plateau_probe_step <= 0:
            raise ValueError("plateau_probe_step must be positive")
        if self.appearance_irls_iterations <= 0 or self.appearance_irls_smoothing <= 0 or \
                self.appearance_irls_weight_cap <= 0 or self.appearance_irls_tolerance <= 0:
            raise ValueError("appearance IRLS controls must be positive")


@dataclass
class DetectionResult:
    status: str
    validity: str
    center_xy: tuple[float, float] | None = None
    center_time_convention: str = "midpoint of exposure at center row"
    shape_matrix_px2: list[list[float]] | None = None
    shape_interpretation: str | None = None
    area_equivalent_radius_px: float | None = None
    semi_axes_px: tuple[float, float] | None = None
    exposure_displacement_xy: tuple[float, float] | None = None
    exposure_displacement_sign: str | None = None
    basis_id: str | None = None
    appearance_coefficients: Any | None = None
    parameter_values: dict[str, float] = field(default_factory=dict)
    background_only_nll: float | None = None
    ball_data_nll: float | None = None
    likelihood_improvement: float | None = None
    prior_terms: dict[str, float] = field(default_factory=dict)
    objective_value: float | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)
    uncertainty: dict[str, Any] = field(default_factory=dict)
    quality_flags: list[str] = field(default_factory=list)
    model_id: str | None = None
    capture_profile_id: str | None = None
    calibration_fallback_flags: list[str] = field(default_factory=list)
    original_patch_ref: Any | None = None
    schema_version: str = RESULT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return _json_safe(asdict(self))

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, allow_nan=False, sort_keys=True)


@runtime_checkable
class Renderer(Protocol):
    def render(self, input: DetectionInput, camera: Any, model: Any,
               state: Any, flags: Mapping[str, Any]) -> Any: ...


@runtime_checkable
class Likelihood(Protocol):
    def evaluate(self, input: DetectionInput, render: Any, camera: Any,
                 config: Mapping[str, Any]) -> Any: ...


class _EvaluationBudgetExceeded(RuntimeError):
    pass


class _EvaluationBudget:
    def __init__(self, maximum: int):
        self.maximum = int(maximum)
        self.count = 0

    def consume(self) -> None:
        if self.count >= self.maximum:
            raise _EvaluationBudgetExceeded
        self.count += 1


class _ParameterCodec:
    def __init__(self, specs: Sequence[ParameterSpec], fixed_names: set[str], warm_start: Mapping[str, float] | None):
        self.specs = list(specs)
        self.names = [spec.name for spec in self.specs]
        unknown_frozen = set(fixed_names) - set(self.names)
        unknown_warm = set(warm_start or {}) - set(self.names)
        if unknown_frozen:
            raise ValueError(f"unknown frozen parameter names: {sorted(unknown_frozen)}")
        if unknown_warm:
            raise ValueError(f"unknown warm-start parameter names: {sorted(unknown_warm)}")
        self.p0 = np.asarray([float((warm_start or {}).get(spec.name, spec.initial)) for spec in self.specs])
        for i, spec in enumerate(self.specs):
            if not spec.lower <= self.p0[i] <= spec.upper:
                raise ValueError(f"warm start for {spec.name} is outside its bounds")
        self.transforms = [spec.transform for spec in self.specs]
        self.q0 = np.zeros(len(self.specs), dtype=np.float64)
        self.scales = np.asarray([spec.scale for spec in self.specs], dtype=np.float64)
        self.q_bounds: list[tuple[float, float]] = []
        active = []
        self.frozen_names = []
        for index, spec in enumerate(self.specs):
            if spec.transform == "log":
                self.q_bounds.append(((math.log(spec.lower) - math.log(self.p0[index])) / spec.scale,
                                      (math.log(spec.upper) - math.log(self.p0[index])) / spec.scale))
            else:
                self.q_bounds.append(((spec.lower - self.p0[index]) / spec.scale,
                                      (spec.upper - self.p0[index]) / spec.scale))
            if spec.frozen or spec.profiled or spec.name in fixed_names or spec.lower == spec.upper:
                self.frozen_names.append(spec.name)
                self.q_bounds[-1] = (0.0, 0.0)
            else:
                active.append(index)
        self.active_indices = np.asarray(active, dtype=np.int64)

    def decode(self, q: np.ndarray) -> np.ndarray:
        q = np.asarray(q, dtype=np.float64)
        values = self.p0 + q * self.scales
        log_indices = [i for i, transform in enumerate(self.transforms) if transform == "log"]
        if log_indices:
            values[log_indices] = self.p0[log_indices] * np.exp(q[log_indices] * self.scales[log_indices])
        return values

    def encode_initial(self, values: Sequence[float] | None = None) -> np.ndarray:
        values = self.p0 if values is None else np.asarray(values, dtype=np.float64)
        q = (values - self.p0) / self.scales
        for i, transform in enumerate(self.transforms):
            if transform == "log":
                q[i] = math.log(values[i] / self.p0[i]) / self.scales[i]
        return q

    def active_to_full(self, active_q: np.ndarray) -> np.ndarray:
        q = np.zeros(len(self.specs), dtype=np.float64)
        q[self.active_indices] = np.asarray(active_q, dtype=np.float64)
        return q

    def physical_jacobian(self, q: np.ndarray) -> np.ndarray:
        p = self.decode(q)
        result = self.scales.copy()
        for i, transform in enumerate(self.transforms):
            if transform == "log":
                result[i] *= p[i]
        return result


@dataclass
class _FitEvaluation:
    state: Any
    render: Any
    likelihood: Any
    parameter_values: dict[str, float]
    data_nll: float
    prior_penalty: float
    prior_terms: dict[str, float]
    objective: float
    support_complete: bool
    appearance_profile: dict[str, Any] = field(default_factory=dict)


def refine(input: DetectionInput | Mapping[str, Any], camera: Any, model: Any,
           options: RefinementOptions | Mapping[str, Any] | None = None) -> DetectionResult:
    """Refine one supplied detection candidate using a composed inverse renderer.

    ``model`` can be a model spec with ``geometry``, ``renderer`` and
    ``likelihood`` components or a registry-backed spec exposing those
    components by ID. The model provides ``initial_state(input, camera, seed)``
    and ``parameter_schema(input, camera, state)``. See the integration note for
    exact method signatures and return shapes.
    """
    started = time.perf_counter()
    if not isinstance(input, DetectionInput):
        try:
            input = DetectionInput.from_mapping(input)
        except (TypeError, ValueError) as exc:
            return _invalid_result(input, model, f"invalid_input: {exc}")
    options = RefinementOptions.from_value(options)
    options.validate()
    try:
        observed, background, alpha, beta, valid, background_count = input.arrays()
    except (TypeError, ValueError, OverflowError) as exc:
        return _invalid_result(input, model, f"invalid_input: {exc}")
    score_mask = input.score_mask(valid)
    if not np.any(score_mask):
        return _invalid_result(input, model, "invalid_input: fixed scoring mask has no valid pixels")
    score_count = int(np.count_nonzero(score_mask))
    if not _valid_center_inside_image(input.candidate_center_xy, input.full_image_size):
        return _invalid_result(input, model, "invalid_input: candidate center is outside the full image")

    try:
        support_status = _check_support(input, camera, model)
    except Exception as exc:
        return _invalid_result(input, model, f"support provider failed: {exc}", status="insufficient_support")
    if support_status[0] is False:
        return _invalid_result(input, model, support_status[1], status="insufficient_support")

    try:
        renderer = _component(model, "renderer", "renderer_id")
        likelihood = _component(model, "likelihood", "likelihood_id")
    except (KeyError, AttributeError, TypeError) as exc:
        return _invalid_result(input, model, f"invalid_model: {exc}")
    appearance_system_callback = _member(model, "appearance_system", None)
    if options.appearance_strategy in ("profile_linear_gaussian", "fixed_ggd_irls") and \
            not callable(appearance_system_callback):
        return _invalid_result(input, model,
                               "invalid_model: selected appearance profiling requires appearance_system(...)" )
    selected_appearance_strategy = options.appearance_strategy
    if selected_appearance_strategy == "auto":
        declared = str(_member(model, "appearance_profile_strategy", "")).lower()
        can_profile = (callable(appearance_system_callback) and
                       callable(_member(model, "profiled_appearance_parameters", None)) and
                       declared in ("profile_linear_gaussian", "fixed_ggd_irls"))
        # A profile system must declare both its coefficient ownership and
        # supported solver family; otherwise auto mode keeps the joint fit.
        selected_appearance_strategy = declared if can_profile else "joint"

    likelihood_config = dict(options.likelihood_config)
    likelihood_config.update({
        "scoring_mask": score_mask,
        "scoring_window": input.scoring_window,
        "fixed_sample_count": score_count,
        "objective": "full_normalized_nll",
    })
    try:
        background_render = _render(renderer, input, camera, model, {}, {"background_only": True})
        support_ok, support_reason = _render_support_status(
            background_render, input, model, score_mask, camera, support_status[0] is True)
        if not support_ok:
            return _invalid_result(input, model, support_reason, status="insufficient_support")
        background_eval = _likelihood(likelihood, input, background_render, camera, likelihood_config)
        _validate_likelihood_count(background_eval, score_count)
        background_nll = _nll(background_eval)
    except (ValueError, FloatingPointError, RuntimeError) as exc:
        return _invalid_result(input, model, f"background_evaluation_failed: {exc}")
    if not np.isfinite(background_nll):
        return _invalid_result(input, model, "background_evaluation_failed: non-finite background-only NLL")

    try:
        seeds = _initial_hypotheses(input, observed, background, alpha, beta, score_mask,
                                    options, model, camera)
    except (ValueError, FloatingPointError) as exc:
        return _invalid_result(input, model, f"initialization_failed: {exc}")
    if not seeds:
        return _invalid_result(input, model, "initialization_failed: no feasible seed hypotheses")

    budget = _EvaluationBudget(options.max_evaluations)
    feasible_solutions: list[dict[str, Any]] = []
    global_best: dict[str, Any] | None = None
    seed_diagnostics: list[dict[str, Any]] = []
    budget_exhausted = False
    chosen_optimizer = None
    layout_names: list[str] | None = None

    for seed_index, seed in enumerate(seeds):
        try:
            state = _initial_state(model, input, camera, seed)
            specs = _parameter_specs(model, input, camera, state)
            if not specs:
                raise ValueError("model parameter schema is empty")
            if selected_appearance_strategy != "joint":
                names_callback = _member(model, "profiled_appearance_parameters", None)
                profiled_names = (set(names_callback(input, camera)) if callable(names_callback) else
                                  {spec.name for spec in specs if spec.block.lower() == "appearance"})
                specs = [ParameterSpec(**{**asdict(spec),
                                          "profiled": spec.profiled or spec.name in profiled_names})
                         for spec in specs]
            else:
                # Schema markers identify coefficients a profile solver may
                # own; joint mode fits them as ordinary appearance parameters.
                specs = [ParameterSpec(**{**asdict(spec), "profiled": False}) for spec in specs]
            state = _apply_seed_to_state(state, seed, specs, model, input, camera)
            # Applying a nonzero blur seed may change an initial parameter value.
            specs = _refresh_spec_initials(specs, state)
            names = [spec.name for spec in specs]
            if layout_names is None:
                layout_names = names
            elif names != layout_names:
                raise ValueError("parameter schema changed between deterministic seed hypotheses")
            codec = _ParameterCodec(specs, set(options.freeze_parameters), options.warm_start)
            initial_q = codec.encode_initial()
            if len(codec.active_indices) == 0:
                active_q = np.zeros(0, dtype=np.float64)
            else:
                active_q = initial_q[codec.active_indices]
            per_start_best: dict[str, Any] | None = None
            optimizer_success = False
            optimizer_message = ""
            objective_cache: dict[bytes, _FitEvaluation | None] = {}

            def evaluate_full_q(q_full: np.ndarray) -> tuple[float, _FitEvaluation | None]:
                nonlocal global_best, per_start_best
                q_full = np.asarray(q_full, dtype=np.float64)
                key = q_full.tobytes()
                if key in objective_cache:
                    cached = objective_cache[key]
                    return (math.inf, None) if cached is None else (cached.objective, cached)
                budget.consume()
                values = codec.decode(q_full)
                parameter_values = dict(zip(codec.names, map(float, values)))
                try:
                    candidate_state = _state_with_values(model, state, parameter_values)
                    feasibility = _model_feasibility(model, input, camera, candidate_state)
                    if not feasibility[0]:
                        objective_cache[key] = None
                        return math.inf, None
                    render_result = _render(renderer, input, camera, model, candidate_state, {})
                    complete, _ = _render_support_status(
                        render_result, input, model, score_mask, camera, support_status[0] is True)
                    if not complete:
                        objective_cache[key] = None
                        return math.inf, None
                    profile_result = None
                    if selected_appearance_strategy != "joint":
                        profile_result = _profile_appearance(
                            input, camera, model, candidate_state, render_result, score_mask,
                            options, selected_appearance_strategy)
                        if profile_result is None:
                            if selected_appearance_strategy != "auto":
                                raise ValueError("appearance system is incompatible with the requested profiling strategy")
                            profile_result = {"strategy": "joint", "parameter_values": {},
                                              "diagnostics": {"fallback": "no compatible linear appearance system"}}
                        else:
                            parameter_values.update(profile_result["parameter_values"])
                            candidate_state = _state_with_values(model, candidate_state,
                                                                 profile_result["parameter_values"])
                            render_result = _render(renderer, input, camera, model, candidate_state, {})
                            complete, _ = _render_support_status(
                                render_result, input, model, score_mask, camera,
                                support_status[0] is True)
                            if not complete:
                                objective_cache[key] = None
                                return math.inf, None
                    likelihood_result = _likelihood(likelihood, input, render_result, camera, likelihood_config)
                    _validate_likelihood_count(likelihood_result, score_count)
                    nll = _nll(likelihood_result)
                    if not np.isfinite(nll):
                        objective_cache[key] = None
                        return math.inf, None
                    prior_terms, prior_penalty = _evaluate_priors(
                        model, input, camera, candidate_state, specs, parameter_values, options)
                    objective = float(nll + prior_penalty)
                    if not np.isfinite(objective):
                        objective_cache[key] = None
                        return math.inf, None
                    evaluated = _FitEvaluation(candidate_state, render_result, likelihood_result,
                                               parameter_values, float(nll), float(prior_penalty),
                                               prior_terms, objective, True,
                                               {} if profile_result is None else profile_result.get("diagnostics", {}))
                    objective_cache[key] = evaluated
                    candidate_record = {"evaluation": evaluated, "q": q_full.copy(), "codec": codec,
                                        "specs": specs, "seed": seed, "seed_index": seed_index}
                    if per_start_best is None or objective < per_start_best["evaluation"].objective:
                        per_start_best = candidate_record
                    if global_best is None or objective < global_best["evaluation"].objective:
                        global_best = candidate_record
                    return objective, evaluated
                except _EvaluationBudgetExceeded:
                    raise

            def objective_active(active_values: np.ndarray) -> float:
                full_q = codec.active_to_full(active_values)
                value, _ = evaluate_full_q(full_q)
                return value

            if len(codec.active_indices):
                has_analytic_gradient = callable(_member(model, "objective_gradient", None))
                requested_optimizer = options.optimizer.lower()
                method = ("L-BFGS-B" if requested_optimizer == "auto" and has_analytic_gradient else
                          "Powell" if requested_optimizer == "auto" else
                          "L-BFGS-B" if requested_optimizer == "l-bfgs-b" else "Powell")
                chosen_optimizer = method

                def jacobian_active(active_values: np.ndarray) -> np.ndarray:
                    q_full = codec.active_to_full(active_values)
                    _, evaluated = evaluate_full_q(q_full)
                    if evaluated is None:
                        return np.full(len(active_values), 1e8, dtype=np.float64)
                    callback = _member(model, "objective_gradient", None)
                    if not callable(callback):
                        # scipy's finite-difference jacobian is deliberately used
                        # for models that have not implemented derivative blocks.
                        raise RuntimeError("analytic gradient callback unavailable")
                    full_gradient = callback(input, camera, model, evaluated.state,
                                             evaluated.render, evaluated.likelihood,
                                             evaluated.parameter_values, specs)
                    grad = _gradient_vector(full_gradient, codec.names)
                    grad += _generic_prior_gradient(specs, evaluated.parameter_values, options)
                    physical_scale = codec.physical_jacobian(q_full)
                    return grad[codec.active_indices] * physical_scale[codec.active_indices]

                remaining = max(1, options.max_evaluations - budget.count)
                scipy_options: dict[str, Any]
                bounds = [codec.q_bounds[index] for index in codec.active_indices]
                if method == "Powell":
                    scipy_options = {"maxfev": remaining, "maxiter": options.max_iterations,
                                     "xtol": options.fit_tolerance, "ftol": options.fit_tolerance,
                                     "disp": bool(options.verbose)}
                    fit_result = minimize(objective_active, active_q, method="Powell", bounds=bounds,
                                          options=scipy_options)
                    optimizer_success = bool(fit_result.success)
                    optimizer_message = str(fit_result.message)
                else:
                    scipy_options = {"maxfun": remaining, "maxiter": options.max_iterations,
                                     "ftol": options.fit_tolerance, "gtol": options.fit_tolerance,
                                     "disp": bool(options.verbose)}
                    if has_analytic_gradient:
                        fit_result = minimize(objective_active, active_q, method="L-BFGS-B", jac=jacobian_active,
                                              bounds=bounds, options=scipy_options)
                    else:
                        fit_result = minimize(objective_active, active_q, method="L-BFGS-B", bounds=bounds,
                                              options=scipy_options)
                    optimizer_success = bool(fit_result.success)
                    optimizer_message = str(fit_result.message)
            else:
                objective_active(np.zeros(0, dtype=np.float64))
                optimizer_success = True
                optimizer_message = "all parameters frozen"
            if per_start_best is not None:
                per_start_best["optimizer_success"] = optimizer_success
                per_start_best["optimizer_message"] = optimizer_message
            if per_start_best is not None:
                evaluated = per_start_best["evaluation"]
                feasible_solutions.append({
                    "seed": seed, "parameter_values": evaluated.parameter_values,
                    "data_nll": evaluated.data_nll, "objective": evaluated.objective,
                    "state": evaluated.state, "evaluation": evaluated,
                    "seed_index": seed_index, "codec": codec, "specs": specs,
                    "q": per_start_best["q"],
                })
                seed_diagnostics.append({"seed_index": seed_index, "seed": seed.to_dict(),
                                         "status": "feasible", "data_nll": evaluated.data_nll,
                                         "objective": evaluated.objective,
                                         "stop_reason": ("converged" if optimizer_success else "not_converged"),
                                         "optimizer_message": optimizer_message})
            else:
                seed_diagnostics.append({"seed_index": seed_index, "seed": seed.to_dict(),
                                         "status": "no_feasible_state", "stop_reason": "no finite objective"})
        except _EvaluationBudgetExceeded:
            budget_exhausted = True
            seed_diagnostics.append({"seed_index": seed_index, "seed": seed.to_dict(),
                                     "status": "budget_exhausted", "stop_reason": "evaluation budget reached"})
            break
        except (ValueError, RuntimeError, TypeError, FloatingPointError) as exc:
            seed_diagnostics.append({"seed_index": seed_index, "seed": seed.to_dict(),
                                     "status": "invalid_model_or_fit", "message": str(exc)})

    if global_best is None:
        return _invalid_result(input, model, "no feasible state found within the evaluation budget",
                               status="nonconverged",
                               diagnostics={"seed_count": len(seeds), "seed_results": seed_diagnostics,
                                            "objective_evaluations": budget.count,
                                            "optimizer": chosen_optimizer,
                                            "runtime_seconds": time.perf_counter() - started})

    best_eval: _FitEvaluation = global_best["evaluation"]
    seed = global_best["seed"]
    improvement = float(background_nll - best_eval.data_nll)
    alternatives = _plausible_alternatives(feasible_solutions, best_eval.data_nll,
                                            options.ambiguity_delta_nats)
    ambiguous = _is_ambiguous(alternatives, best_eval.parameter_values)
    best_converged = bool(global_best.get("optimizer_success", False))
    plateau = {"checked": False, "objective_plateau": False,
               "flat_parameters": [], "evaluations": 0}
    if best_converged and len(global_best["codec"].active_indices):
        plateau = _probe_objective_plateau(
            input, camera, model, renderer, likelihood, likelihood_config, score_mask,
            best_eval, global_best["codec"], global_best["q"], options,
            selected_appearance_strategy)
        if plateau.get("best_probe") is not None:
            probe = plateau.pop("best_probe")
            if probe["evaluation"].objective < global_best["evaluation"].objective:
                global_best["evaluation"] = probe["evaluation"]
                global_best["q"] = probe["q"]
                best_eval = probe["evaluation"]
                improvement = float(background_nll - best_eval.data_nll)
                best_converged = False
                plateau["nearby_probe_improved_objective"] = True
        if plateau.get("objective_plateau"):
            best_converged = False
        if plateau.get("nearby_probe_improved_objective"):
            alternatives = _plausible_alternatives(feasible_solutions, best_eval.data_nll,
                                                    options.ambiguity_delta_nats)
            ambiguous = _is_ambiguous(alternatives, best_eval.parameter_values)
    # A finite best state is retained even when Powell/L-BFGS-B did not reach
    # its requested tolerance or the deterministic budget ended mid-search.
    status = "nonconverged" if budget_exhausted or not best_converged else (
        "rejected" if improvement <= options.rejection_threshold_nats else "feasible")
    validity = "best_feasible_state" if status == "nonconverged" else status
    result_geometry = _result_geometry(model, input, camera, best_eval.state,
                                       best_eval.render, best_eval.parameter_values, seed)
    quality_flags = []
    if ambiguous:
        quality_flags.append("ambiguous_multiple_minima")
    if status == "nonconverged":
        quality_flags.append("optimizer_nonconverged_best_feasible_retained")
    if plateau.get("objective_plateau"):
        quality_flags.append("objective_plateau_or_rasterization_flat_region")
    if best_eval.prior_penalty > 0:
        quality_flags.append("regularized_objective")
    if best_eval.data_nll > background_nll:
        quality_flags.append("ball_fit_worse_than_background_only")
    displacement = result_geometry.get("exposure_displacement_xy")
    if displacement is not None and np.linalg.norm(displacement) <= 1e-8:
        quality_flags.append("zero_blur_orientation_unobservable")
    elif displacement is not None:
        quality_flags.append("symmetric_exposure_displacement_sign_ambiguous")
    uncertainty = {"status": "not_computed"}
    uncertainty_evaluations = 0
    if options.compute_uncertainty:
        try:
            uncertainty, uncertainty_evaluations = _local_uncertainty(
                input, camera, model, renderer, likelihood, likelihood_config, score_mask,
                best_eval, global_best["codec"], global_best["q"],
                options, selected_appearance_strategy)
        except (ValueError, RuntimeError, TypeError, FloatingPointError, np.linalg.LinAlgError) as exc:
            uncertainty = {"status": "curvature_failed", "reason": str(exc), "calibrated": False}
        if uncertainty.get("status") not in ("ok", "partially_supported"):
            quality_flags.append("uncertainty_unavailable_or_weak")

    render_diagnostics = _mapping_or_empty(_member(best_eval.render, "diagnostics", {}))
    likelihood_diagnostics = _mapping_or_empty(_member(best_eval.likelihood, "diagnostics", {}))
    calibration_flags = _calibration_fallback_flags(camera, best_eval.render, best_eval.likelihood)
    saturation_count = None
    if input.clipping_bounds is not None:
        clip_low, clip_high = input.clipping_bounds
        saturation_count = int(np.count_nonzero(score_mask &
                                                ((observed <= clip_low) | (observed >= clip_high))))
    diagnostics = {
        "seed_count": len(seeds), "selected_seed": seed.to_dict(),
        "plausible_alternatives": alternatives,
        "ambiguous": ambiguous, "fixed_sample_count": score_count,
        "saturation_count": saturation_count,
        "background_count_available": background_count is not None,
        "image_domain": input.image_domain,
        "code_representation": input.code_representation,
        "color_space": input.color_space,
        "original_bit_depth": input.original_bit_depth,
        "quantization_step": input.quantization_step,
        "clipping_bounds": input.clipping_bounds,
        "frame_metadata": input.frame_metadata,
        "objective_evaluations": budget.count,
        "background_only_likelihood_evaluations": 1,
        "total_fit_evaluations": budget.count + int(plateau.get("evaluations", 0)) +
                                 int(uncertainty_evaluations),
        "uncertainty_evaluations": uncertainty_evaluations,
        "frozen_parameters": list(global_best["codec"].frozen_names),
        "optimizer": chosen_optimizer,
        "stop_reason": "evaluation_budget" if budget_exhausted else
                       ("all_parameters_frozen" if chosen_optimizer is None else
                        ("converged" if best_converged else "optimizer_not_converged")),
        "optimizer_message": global_best.get("optimizer_message", ""),
        "plateau_check": {key: value for key, value in plateau.items() if key != "best_probe"},
        "best_feasible_state": True,
        "support_check": support_status[1],
        "render": render_diagnostics,
        "likelihood": likelihood_diagnostics,
        "appearance_profile": best_eval.appearance_profile,
        "appearance_strategy": selected_appearance_strategy,
        "seed_results": seed_diagnostics,
        "runtime_seconds": time.perf_counter() - started,
        "likelihood_units": "nats",
        "likelihood_improvement_is_probability": False,
        "uncertainty_calibrated": False,
    }
    return DetectionResult(
        status=status, validity=validity,
        center_xy=result_geometry.get("center_xy"),
        center_time_convention=result_geometry.get("center_time_convention",
                                                   "midpoint of exposure at center row"),
        shape_matrix_px2=result_geometry.get("shape_matrix_px2"),
        shape_interpretation=result_geometry.get("shape_interpretation", "provider-defined"),
        area_equivalent_radius_px=result_geometry.get("area_equivalent_radius_px"),
        semi_axes_px=result_geometry.get("semi_axes_px"),
        exposure_displacement_xy=displacement,
        exposure_displacement_sign=("ambiguous" if displacement is not None else None),
        basis_id=_basis_id(model),
        appearance_coefficients=_appearance_coefficients(best_eval.state),
        parameter_values=best_eval.parameter_values,
        background_only_nll=background_nll, ball_data_nll=best_eval.data_nll,
        likelihood_improvement=improvement,
        prior_terms=best_eval.prior_terms, objective_value=best_eval.objective,
        diagnostics=diagnostics, uncertainty=uncertainty, quality_flags=quality_flags,
        model_id=_model_id(model), capture_profile_id=input.capture_profile_id,
        calibration_fallback_flags=calibration_flags,
        original_patch_ref=input.original_patch_ref,
    )


def _initial_hypotheses(input: DetectionInput, observed: np.ndarray, background: np.ndarray,
                        alpha: np.ndarray, beta: np.ndarray, score_mask: np.ndarray,
                        options: RefinementOptions, model: Any,
                        camera: Any) -> list[SeedHypothesis]:
    """Make a bounded deterministic set of signed-residual/GGD seed hypotheses."""
    height, width = observed.shape
    ox, oy = input.roi_origin_xy
    yy, xx = np.mgrid[0:height, 0:width]
    global_x = xx + ox
    global_y = yy + oy
    center_bounds = _model_center_bounds(input, camera, model)
    xmin, ymin, xmax, ymax = center_bounds
    candidate_center = tuple(map(float, input.candidate_center_xy))
    if not (xmin <= candidate_center[0] <= xmax and ymin <= candidate_center[1] <= ymax):
        raise ValueError("candidate center is outside the intersection of caller and geometry search bounds")
    search = score_mask & (global_x >= xmin) & (global_x <= xmax) & \
             (global_y >= ymin) & (global_y <= ymax)
    residual = observed - background
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        scaled = np.minimum(np.abs(residual[search]) / alpha[search], 1e6)
    if scaled.size:
        # The normalized GGD constant cancels against the background mode for
        # proposal ranking; this signed deviance term avoids treating the
        # nonzero density normalization itself as foreground evidence.
        log_deviance = beta[search] * np.log(np.maximum(scaled, 1e-300))
        deviance = np.exp(np.minimum(log_deviance, 700.0))
        surprise = np.maximum(0.0, deviance - options.seed_surprise_threshold_nats)
    else:
        surprise = np.zeros(0, dtype=np.float64)
    locations_y, locations_x = np.nonzero(search)
    weights_full = np.zeros(observed.shape, dtype=np.float64)
    if len(locations_x):
        weights_full[locations_y, locations_x] = surprise
    centers: list[tuple[tuple[float, float], int, float, str, np.ndarray | None]] = [
        (candidate_center, 0, 0.0, "candidate", None)]
    midpoint = ((xmin + xmax) * .5, (ymin + ymax) * .5)
    center_offsets = [midpoint, (xmin, midpoint[1]), (xmax, midpoint[1]),
                      (midpoint[0], ymin), (midpoint[0], ymax)]
    polarity_covariances: list[tuple[int, np.ndarray, np.ndarray, float]] = []
    for polarity in (1, -1):
        weights = weights_full * (residual > 0 if polarity > 0 else residual < 0)
        mass = float(np.sum(weights))
        if mass <= 1e-12:
            continue
        cx = float(np.sum(weights * global_x) / mass)
        cy = float(np.sum(weights * global_y) / mass)
        if xmin <= cx <= xmax and ymin <= cy <= ymax:
            centers.append(((cx, cy), polarity, mass, "positive-residual-centroid" if polarity > 0
                            else "negative-residual-centroid", weights))
            dx, dy = global_x - cx, global_y - cy
            covariance = np.asarray([[np.sum(weights * dx * dx), np.sum(weights * dx * dy)],
                                     [np.sum(weights * dx * dy), np.sum(weights * dy * dy)]]) / mass
            values, vectors = np.linalg.eigh(covariance)
            polarity_covariances.append((polarity, values, vectors, mass))
    for center in center_offsets:
        if np.linalg.norm(np.asarray(center) - candidate_center) > 1e-6:
            centers.append((tuple(map(float, center)), 0, 0.0, "caller-bounded-center-offset", None))

    radius_hypotheses: list[float | None]
    if input.candidate_radius_bounds_px is not None:
        lo, hi = input.candidate_radius_bounds_px
        radius_hypotheses = [float(lo), float((lo + hi) / 2.0), float(hi)] if hi > lo else [float(lo)]
    elif input.candidate_radius_px is not None:
        radius_hypotheses = [float(input.candidate_radius_px)]
    elif input.candidate_extent_xy is not None:
        rx, ry = input.candidate_extent_xy
        radius_hypotheses = [float(math.sqrt(rx * ry))]
    else:
        radius_hypotheses = [None]

    blur_hypotheses: list[tuple[float, float] | None] = []
    if input.candidate_blur_displacement_xy is not None:
        blur = tuple(map(float, input.candidate_blur_displacement_xy))
        blur_hypotheses.append(blur if np.linalg.norm(blur) > 0 else None)
    if not blur_hypotheses:
        # A weighted second moment gives an unsigned line-blur seed. The sign
        # remains ambiguous under symmetric exposure integration.
        for polarity, values, vectors, _ in polarity_covariances:
            length = math.sqrt(max(0.0, 12.0 * float(values[-1] - values[0])))
            if length > 0.5:
                direction = vectors[:, -1]
                blur_hypotheses.append(tuple(map(float, length * direction)))
                break
    if not blur_hypotheses:
        blur_hypotheses = [None]

    hypotheses: list[SeedHypothesis] = []
    # Each radius round retains the candidate and both signed centroids before
    # spending the remaining seed budget on bounded center offsets.
    for radius_index, radius in enumerate(radius_hypotheses):
        for center_index, (center, polarity, score, source, weights) in enumerate(centers):
            blur = blur_hypotheses[(radius_index + center_index) % len(blur_hypotheses)]
            hypotheses.append(SeedHypothesis(center, radius, blur, polarity, source, score))
            if len(hypotheses) >= options.max_seed_hypotheses:
                return _deduplicate_hypotheses(hypotheses)
    return _deduplicate_hypotheses(hypotheses)


def _deduplicate_hypotheses(hypotheses: Sequence[SeedHypothesis]) -> list[SeedHypothesis]:
    result: list[SeedHypothesis] = []
    seen = set()
    for seed in hypotheses:
        blur = None if seed.blur_displacement_xy is None else tuple(round(v, 4) for v in seed.blur_displacement_xy)
        key = (tuple(round(v, 4) for v in seed.center_xy),
               None if seed.radius_px is None else round(seed.radius_px, 4), blur, seed.polarity)
        if key not in seen:
            seen.add(key)
            result.append(seed)
    return result


def _initial_state(model: Any, input: DetectionInput, camera: Any, seed: SeedHypothesis) -> Any:
    callback = _member(model, "initial_state", None)
    if callback is None:
        callback = _member(model, "initialize_state", None)
    if callable(callback):
        state = callback(input, camera, seed.to_dict())
    else:
        state = {"geometry": {"center_xy": list(seed.center_xy),
                               "center_x": float(seed.center_xy[0]),
                               "center_y": float(seed.center_xy[1])},
                 "exposure": {}, "appearance": {}, "nuisance": {},
                 "seed_polarity": int(seed.polarity)}
        # Component-level initializers remain interchangeable when a model
        # spec does not provide a combined state initializer.
        for block in ("geometry", "exposure", "appearance", "nuisance"):
            component = _component_optional(model, block, f"{block}_id")
            initializer = _member(component, "initial_state", None) if component is not None else None
            if not callable(initializer):
                initializer = _member(component, "initialize_state", None) if component is not None else None
            if callable(initializer):
                value = initializer(input, camera, seed.to_dict())
                if isinstance(value, Mapping) and block in value:
                    value = value[block]
                state[block] = value
    if isinstance(state, Mapping):
        state = deepcopy(dict(state))
    if seed.radius_px is not None:
        _set_common_seed_value(state, ("geometry.radius_px", "geometry.radius", "radius_px"), seed.radius_px)
    return state


def _parameter_specs(model: Any, input: DetectionInput, camera: Any, state: Any) -> list[ParameterSpec]:
    callback = _member(model, "parameter_schema", None)
    if callable(callback):
        raw_specs = callback(input, camera, state)
        specs = [ParameterSpec.from_value(spec) for spec in raw_specs]
    else:
        specs = []
        for block in ("geometry", "exposure", "appearance", "nuisance"):
            component = _component_optional(model, block, f"{block}_id")
            schema = _member(component, "parameter_schema", None) if component is not None else None
            if not callable(schema):
                continue
            block_state = _get_path(state, block, state)
            for value in schema(input, camera, block_state):
                spec = ParameterSpec.from_value(value, default_block=block)
                if "." not in spec.name:
                    spec = ParameterSpec(**{**asdict(spec), "name": f"{block}.{spec.name}",
                                            "block": block})
                specs.append(spec)
    center_bounds = _model_center_bounds(input, camera, model)
    radius_bounds = input.candidate_radius_bounds_px
    constrained = []
    for spec in specs:
        leaf = spec.name.lower().split(".")[-1]
        lower, upper = spec.lower, spec.upper
        if spec.block.lower() == "geometry" and leaf in ("center_x", "x"):
            lower, upper = max(lower, center_bounds[0]), min(upper, center_bounds[2])
        elif spec.block.lower() == "geometry" and leaf in ("center_y", "y"):
            lower, upper = max(lower, center_bounds[1]), min(upper, center_bounds[3])
        elif spec.block.lower() == "geometry" and leaf in ("radius", "radius_px") and radius_bounds is not None:
            lower, upper = max(lower, radius_bounds[0]), min(upper, radius_bounds[1])
        if lower > upper:
            raise ValueError(f"caller and model bounds do not overlap for parameter {spec.name}")
        constrained.append(ParameterSpec(**{**asdict(spec), "lower": lower, "upper": upper}))
    specs = constrained
    names = [spec.name for spec in specs]
    if len(names) != len(set(names)):
        raise ValueError("parameter names must be unique")
    state_values = []
    for spec in specs:
        current = _get_path(state, spec.name, spec.initial)
        current = float(np.asarray(current).reshape(-1)[0])
        if current < spec.lower or current > spec.upper:
                            current = float(np.clip(current, spec.lower, spec.upper))
        state_values.append(current)
    return [ParameterSpec(**{**asdict(spec), "initial": value})
            for spec, value in zip(specs, state_values)]


def _refresh_spec_initials(specs: Sequence[ParameterSpec], state: Any) -> list[ParameterSpec]:
    result = []
    for spec in specs:
        value = _get_path(state, spec.name, spec.initial)
        value = float(np.asarray(value).reshape(-1)[0])
        value = float(np.clip(value, spec.lower, spec.upper))
        result.append(ParameterSpec(**{**asdict(spec), "initial": value}))
    return result


def _apply_seed_to_state(state: Any, seed: SeedHypothesis, specs: Sequence[ParameterSpec],
                         model: Any, input: DetectionInput, camera: Any) -> Any:
    state = deepcopy(state)
    seed_callback = _member(model, "apply_seed", None)
    if callable(seed_callback):
        state = seed_callback(input, camera, state, seed.to_dict())
    geometry = _component_optional(model, "geometry", "geometry_id")
    if seed.blur_displacement_xy is not None:
        displacement = seed.blur_displacement_xy
    else:
        blur_seed = _member(geometry, "seed_displacement", None)
        if not callable(blur_seed):
            exposure = _component_optional(model, "exposure", "exposure_id")
            blur_seed = _member(exposure, "seed_displacement", None)
        displacement = blur_seed(input, camera, seed.to_dict()) if callable(blur_seed) else None
    displacement_specs = [spec for spec in specs if _is_displacement_parameter(spec)]
    if displacement_specs:
        current = [_get_path(state, spec.name, spec.initial) for spec in displacement_specs]
        if displacement is None or np.linalg.norm(displacement) <= 1e-8:
            if any(abs(float(value)) > 1e-8 for value in current):
                return state
            # Seed explicit motion away from zero using only caller/provider
            # bounds. At zero, a symmetric blur model has zero first derivative.
            axis = _unsigned_blur_axis(input, seed)
            displacement = _nonzero_bounded_displacement(displacement_specs, axis)
        if displacement is not None:
            for spec in displacement_specs:
                axis = _axis_from_parameter(spec.name)
                if axis in (0, 1):
                    state = _set_path(state, spec.name, float(displacement[axis]))
    _ensure_seed_center(state, seed)
    return state


def _ensure_seed_center(state: Any, seed: SeedHypothesis) -> None:
    for path in ("geometry.center_xy", "center_xy"):
        existing = _get_path(state, path, None)
        if existing is not None:
            _set_path(state, path, list(seed.center_xy))
            break
    for path, value in (("geometry.center_x", seed.center_xy[0]), ("geometry.center_y", seed.center_xy[1])):
        if _get_path(state, path, None) is not None:
            _set_path(state, path, float(value))


def _nonzero_bounded_displacement(specs: Sequence[ParameterSpec], axis: np.ndarray) -> tuple[float, float] | None:
    result = np.zeros(2, dtype=np.float64)
    assigned = False
    for spec in specs:
        component = _axis_from_parameter(spec.name)
        if component not in (0, 1):
            continue
        if abs(float(axis[component])) < 1e-8:
            continue
        lo, hi = spec.lower, spec.upper
        if not (np.isfinite(lo) and np.isfinite(hi)):
            continue
        limit = max(abs(lo), abs(hi))
        if limit <= 0:
            continue
        proposal = 0.25 * limit * float(axis[component])
        proposal = float(np.clip(proposal, lo, hi))
        if abs(proposal) <= 1e-8:
            direction = 1.0 if hi >= abs(lo) else -1.0
            proposal = float(np.clip(direction * 0.25 * limit, lo, hi))
        result[component] = proposal
        assigned = True
    return tuple(map(float, result)) if assigned and np.linalg.norm(result) > 1e-8 else None


def _unsigned_blur_axis(input: DetectionInput, seed: SeedHypothesis) -> np.ndarray:
    # Use the per-pixel GGD surprise around the seed to estimate unsigned
    # elongation; if the residual is isotropic, provider bounds choose the X
    # direction deterministically.
    if seed.blur_displacement_xy is not None and np.linalg.norm(seed.blur_displacement_xy) > 1e-8:
        direction = np.asarray(seed.blur_displacement_xy, dtype=np.float64)
        return direction / np.linalg.norm(direction)
    return np.asarray([1.0, 0.0], dtype=np.float64)


def _is_displacement_parameter(spec: ParameterSpec) -> bool:
    name = spec.name.lower()
    return spec.block.lower() == "exposure" and any(token in name for token in
                                                     ("displacement", "blur", "motion"))


def _axis_from_parameter(name: str) -> int | None:
    leaf = name.lower().split(".")[-1]
    if leaf.endswith(("_x", ".x", "dx")) or leaf in ("x", "displacement_x", "blur_x"):
        return 0
    if leaf.endswith(("_y", ".y", "dy")) or leaf in ("y", "displacement_y", "blur_y"):
        return 1
    return None


def _state_with_values(model: Any, state: Any, values: Mapping[str, float]) -> Any:
    callback = _member(model, "state_with_parameters", None)
    if callable(callback):
        return callback(deepcopy(state), dict(values))
    result = deepcopy(state)
    for path, value in values.items():
        result = _set_path(result, path, float(value))
    return result


def _evaluate_priors(model: Any, input: DetectionInput, camera: Any, state: Any,
                     specs: Sequence[ParameterSpec], values: Mapping[str, float],
                     options: RefinementOptions) -> tuple[dict[str, float], float]:
    terms: dict[str, float] = {}
    for spec in specs:
        prior = options.priors.get(spec.name, {})
        mean = prior.get("mean", spec.prior_mean)
        sigma = prior.get("sigma", spec.prior_sigma)
        if mean is not None and sigma is not None:
            terms[f"gaussian:{spec.name}"] = 0.5 * ((values[spec.name] - float(mean)) / float(sigma)) ** 2
    model_penalty = 0.0
    callback = _member(model, "evaluate_priors", None)
    if callable(callback):
        result = callback(input, camera, state)
        if isinstance(result, Mapping):
            if "total" in result:
                model_penalty = float(result["total"])
                terms["model_priors"] = model_penalty
            else:
                model_terms = {str(key): float(value) for key, value in result.items()}
                terms.update({f"model:{key}": value for key, value in model_terms.items()})
                model_penalty = float(sum(model_terms.values()))
        else:
            model_penalty = float(result)
            terms["model_priors"] = model_penalty
    callback = _member(model, "evaluate_constraints", None)
    if callable(callback):
        result = callback(input, camera, state)
        if isinstance(result, Mapping):
            if not bool(result.get("feasible", True)):
                return {**terms, "constraint_violation": math.inf}, math.inf
            penalty = float(result.get("penalty", 0.0))
            if penalty:
                terms["constraint_penalty"] = penalty
                model_penalty += penalty
        elif result is False:
            return {**terms, "constraint_violation": math.inf}, math.inf
    gaussian_penalty = sum(value for key, value in terms.items() if key.startswith("gaussian:"))
    penalty = float(gaussian_penalty + model_penalty)
    if not np.isfinite(penalty):
        return terms, math.inf
    return terms, penalty


def _generic_prior_gradient(specs: Sequence[ParameterSpec], values: Mapping[str, float],
                            options: RefinementOptions) -> np.ndarray:
    gradient = np.zeros(len(specs), dtype=np.float64)
    for index, spec in enumerate(specs):
        prior = options.priors.get(spec.name, {})
        mean = prior.get("mean", spec.prior_mean)
        sigma = prior.get("sigma", spec.prior_sigma)
        if mean is not None and sigma is not None:
            gradient[index] = (values[spec.name] - float(mean)) / (float(sigma) ** 2)
    return gradient


def solve_linear_gaussian_appearance(
        design_matrix: Any, target: Any, weights: Any, *,
        prior_mean: Any | None = None, prior_precision: Any | None = None,
        lower_bounds: Any | None = None, upper_bounds: Any | None = None,
        positivity_matrix: Any | None = None, positivity_offset: Any | None = None,
        rank_tolerance: float | None = None) -> tuple[np.ndarray, dict[str, Any]]:
    """Exactly profile a fixed Gaussian linear appearance block.

    Solves ``0.5 * ||sqrt(W)(A c - y)||^2 + 0.5 * (c-m)^T P (c-m)``.
    Coefficient bounds and sampled linear radiance-positivity constraints are
    optional. The unconstrained solve uses stable SVD least squares; box-only
    constraints use ``lsq_linear``; additional linear constraints use SLSQP on
    the same quadratic objective.
    """
    a = np.asarray(design_matrix, dtype=np.float64)
    y = np.asarray(target, dtype=np.float64).reshape(-1)
    w = np.asarray(weights, dtype=np.float64).reshape(-1)
    if a.ndim != 2 or a.shape[0] != y.size or y.size != w.size or a.shape[1] == 0:
        raise ValueError("appearance system requires A[N,K], target[N], and weights[N]")
    if not (np.isfinite(a).all() and np.isfinite(y).all() and np.isfinite(w).all()) or np.any(w < 0):
        raise ValueError("appearance system contains non-finite values or negative weights")
    if not np.any(w > 0):
        raise ValueError("appearance system has no positive data weights")
    n, k = a.shape
    mean = np.zeros(k, dtype=np.float64) if prior_mean is None else np.broadcast_to(
        np.asarray(prior_mean, dtype=np.float64), (k,)).copy()
    precision = np.zeros((k, k), dtype=np.float64)
    if prior_precision is not None:
        raw_precision = np.asarray(prior_precision, dtype=np.float64)
        precision = np.diag(raw_precision) if raw_precision.ndim == 1 else raw_precision.reshape(k, k)
        precision = 0.5 * (precision + precision.T)
        if not np.isfinite(precision).all():
            raise ValueError("coefficient prior precision must be finite")
        eig, vec = np.linalg.eigh(precision)
        if np.min(eig) < -1e-10:
            raise ValueError("coefficient prior precision must be positive semidefinite")
        keep = eig > max(1e-14, float(np.max(eig)) * 1e-14)
        prior_factor = (np.sqrt(eig[keep])[:, None] * vec[:, keep].T) if np.any(keep) else np.zeros((0, k))
        prior_target = prior_factor @ mean
    else:
        prior_factor = np.zeros((0, k), dtype=np.float64)
        prior_target = np.zeros(0, dtype=np.float64)
    sqrt_w = np.sqrt(w)
    weighted_a = a * sqrt_w[:, None]
    weighted_y = y * sqrt_w
    augmented_a = np.vstack((weighted_a, prior_factor))
    augmented_y = np.concatenate((weighted_y, prior_target))

    lower = np.full(k, -np.inf) if lower_bounds is None else np.broadcast_to(
        np.asarray(lower_bounds, dtype=np.float64), (k,)).copy()
    upper = np.full(k, np.inf) if upper_bounds is None else np.broadcast_to(
        np.asarray(upper_bounds, dtype=np.float64), (k,)).copy()
    if np.any(np.isnan(lower)) or np.any(np.isnan(upper)) or np.any(lower > upper):
        raise ValueError("appearance coefficient bounds are invalid")
    constraints = None
    if positivity_matrix is not None:
        g = np.asarray(positivity_matrix, dtype=np.float64).reshape(-1, k)
        offset = np.zeros(g.shape[0], dtype=np.float64) if positivity_offset is None else np.broadcast_to(
            np.asarray(positivity_offset, dtype=np.float64), (g.shape[0],)).copy()
        if not (np.isfinite(g).all() and np.isfinite(offset).all()):
            raise ValueError("appearance positivity constraints must be finite")
        constraints = (g, offset)
    else:
        g, offset = None, None

    solution, _, data_rank, singular_values = np.linalg.lstsq(weighted_a, weighted_y,
                                                               rcond=rank_tolerance)
    if lower_bounds is not None or upper_bounds is not None:
        solution = np.clip(solution, lower, upper)
    if constraints is not None:
        from scipy.optimize import LinearConstraint
        def objective(c: np.ndarray) -> float:
            residual = augmented_a @ c - augmented_y
            return 0.5 * float(residual @ residual)
        def gradient(c: np.ndarray) -> np.ndarray:
            return augmented_a.T @ (augmented_a @ c - augmented_y)
        result = minimize(objective, solution, jac=gradient, method="SLSQP",
                          bounds=list(zip(lower, upper)),
                          constraints=[LinearConstraint(g, -offset, np.inf)],
                          options={"ftol": 1e-11, "maxiter": 300})
        solution = np.asarray(result.x, dtype=np.float64)
        if not result.success or np.min(g @ solution + offset) < -1e-7:
            raise RuntimeError(f"constrained appearance solve failed: {result.message}")
        method = "SLSQP-constrained-quadratic"
    elif lower_bounds is not None or upper_bounds is not None:
        result = lsq_linear(augmented_a, augmented_y, bounds=(lower, upper),
                            method="trf", tol=1e-12, max_iter=500)
        if not result.success:
            raise RuntimeError(f"bounded appearance solve failed: {result.message}")
        solution = np.asarray(result.x, dtype=np.float64)
        method = "bounded-QR-trust-region"
    else:
        solution, _, _, _ = np.linalg.lstsq(augmented_a, augmented_y, rcond=rank_tolerance)
        method = "augmented-SVD"
    nonzero = singular_values[singular_values > (singular_values[0] * (rank_tolerance or 1e-12)
                                                  if singular_values.size else 0.0)]
    condition = float(nonzero[0] / nonzero[-1]) if nonzero.size else None
    return solution, {"method": method, "data_rank": int(data_rank),
                      "coefficient_count": int(k), "condition_number": condition,
                      "regularized": bool(np.any(precision)),
                      "constrained": constraints is not None or lower_bounds is not None or upper_bounds is not None,
                      "objective": 0.5 * float(np.sum(w * np.square(a @ solution - y))) +
                                   0.5 * float((solution - mean) @ precision @ (solution - mean))}


def solve_fixed_ggd_appearance(
        design_matrix: Any, target: Any, alpha: Any, beta: Any, *,
        residual_location: Any | None = None, initial_coefficients: Any | None = None,
        prior_mean: Any | None = None, prior_precision: Any | None = None,
        lower_bounds: Any | None = None, upper_bounds: Any | None = None,
        positivity_matrix: Any | None = None, positivity_offset: Any | None = None,
        max_iterations: int = 30, smoothing: float = 1e-6,
        weight_cap: float = 1e8, tolerance: float = 1e-7) -> tuple[np.ndarray, dict[str, Any]]:
    """Approximate a fixed-GGD conditional appearance solve with IRLS.

    Every accepted update is checked against the complete normalized GGD NLL
    plus the coefficient prior. Smoothed/capped weights stabilize beta<1; that
    regime may still have multiple local minima and is reported as approximate.
    """
    a = np.asarray(design_matrix, dtype=np.float64)
    y = np.asarray(target, dtype=np.float64).reshape(-1)
    alpha = np.broadcast_to(np.asarray(alpha, dtype=np.float64), y.shape).copy()
    beta = np.broadcast_to(np.asarray(beta, dtype=np.float64), y.shape).copy()
    location = np.zeros_like(y) if residual_location is None else np.broadcast_to(
        np.asarray(residual_location, dtype=np.float64), y.shape).copy()
    if a.ndim != 2 or a.shape[0] != y.size or a.shape[1] == 0:
        raise ValueError("GGD appearance system requires A[N,K] and target[N]")
    if not (np.isfinite(a).all() and np.isfinite(y).all() and np.isfinite(alpha).all() and
            np.isfinite(beta).all() and np.isfinite(location).all()) or \
            np.any(alpha <= 0) or np.any(beta <= 0):
        raise ValueError("GGD appearance system has invalid data or noise parameters")
    if max_iterations <= 0 or smoothing <= 0 or weight_cap <= 0 or tolerance <= 0:
        raise ValueError("IRLS iterations, smoothing, weight cap, and tolerance must be positive")
    k = a.shape[1]
    mean = np.zeros(k, dtype=np.float64) if prior_mean is None else np.broadcast_to(
        np.asarray(prior_mean, dtype=np.float64), (k,)).copy()
    precision = np.zeros((k, k), dtype=np.float64)
    if prior_precision is not None:
        raw = np.asarray(prior_precision, dtype=np.float64)
        precision = np.diag(raw) if raw.ndim == 1 else raw.reshape(k, k)
        precision = 0.5 * (precision + precision.T)

    def true_objective(coefficients: np.ndarray) -> float:
        residual = y - a @ coefficients - location
        terms = (np.log(2.0) + np.log(alpha) + gammaln(1.0 / beta) - np.log(beta) +
                 np.power(np.abs(residual) / alpha, beta))
        prior = 0.5 * float((coefficients - mean) @ precision @ (coefficients - mean))
        return float(np.sum(terms) + prior)

    if initial_coefficients is None:
        weights = np.clip(2.0 / np.square(alpha), 1e-12, weight_cap)
        coefficients, _ = solve_linear_gaussian_appearance(
            a, y - location, weights, prior_mean=mean, prior_precision=precision,
            lower_bounds=lower_bounds, upper_bounds=upper_bounds,
            positivity_matrix=positivity_matrix, positivity_offset=positivity_offset)
    else:
        coefficients = np.asarray(initial_coefficients, dtype=np.float64).reshape(k).copy()
    lower = np.full(k, -np.inf) if lower_bounds is None else np.broadcast_to(
        np.asarray(lower_bounds, dtype=np.float64), (k,))
    upper = np.full(k, np.inf) if upper_bounds is None else np.broadcast_to(
        np.asarray(upper_bounds, dtype=np.float64), (k,))
    feasible = bool(np.all(coefficients >= lower) and np.all(coefficients <= upper))
    if positivity_matrix is not None:
        g = np.asarray(positivity_matrix, dtype=np.float64).reshape(-1, k)
        offset = np.zeros(g.shape[0]) if positivity_offset is None else np.broadcast_to(
            np.asarray(positivity_offset, dtype=np.float64), (g.shape[0],))
        feasible = feasible and bool(np.all(g @ coefficients + offset >= -1e-9))
    reinitialized = False
    if not feasible:
        weights = np.clip(2.0 / np.square(alpha), 1e-12, weight_cap)
        coefficients, _ = solve_linear_gaussian_appearance(
            a, y - location, weights, prior_mean=mean, prior_precision=precision,
            lower_bounds=lower_bounds, upper_bounds=upper_bounds,
            positivity_matrix=positivity_matrix, positivity_offset=positivity_offset)
        reinitialized = True
    current = true_objective(coefficients)
    initial_true_objective = current
    accepted_steps = 0
    stop_reason = "iteration_limit"
    for iteration in range(int(max_iterations)):
        residual = y - a @ coefficients - location
        power = np.power(np.square(residual) + smoothing * smoothing, 0.5 * beta - 1.0)
        weights = np.clip(beta * power / np.power(alpha, beta), 1e-12, weight_cap)
        proposal, solve_diagnostics = solve_linear_gaussian_appearance(
            a, y - location, weights, prior_mean=mean, prior_precision=precision,
            lower_bounds=lower_bounds, upper_bounds=upper_bounds,
            positivity_matrix=positivity_matrix, positivity_offset=positivity_offset)
        direction = proposal - coefficients
        step = 1.0
        accepted = False
        next_objective = current
        for _ in range(24):
            candidate = coefficients + step * direction
            candidate_objective = true_objective(candidate)
            if candidate_objective <= current + 1e-12:
                accepted = True
                next_objective = candidate_objective
                break
            step *= 0.5
        if not accepted:
            stop_reason = "true_objective_line_search_stalled"
            break
        accepted_steps += 1
        relative_change = float(np.linalg.norm(candidate - coefficients) /
                                max(1.0, np.linalg.norm(coefficients)))
        coefficients, current = candidate, next_objective
        if relative_change <= tolerance:
            stop_reason = "coefficient_tolerance"
            break
    diagnostics = {"method": "smoothed-capped-IRLS", "iterations": int(iteration + 1),
                   "accepted_steps": accepted_steps, "stop_reason": stop_reason,
                   "initial_true_nll_plus_prior": initial_true_objective,
                   "true_nll_plus_prior": current, "approximate": True,
                   "beta_below_one_present": bool(np.any(beta < 1.0)),
                   "true_objective_nonincreasing": True,
                   "initial_coefficients_reinitialized_for_constraints": reinitialized,
                   "last_linear_subproblem": solve_diagnostics}
    return coefficients, diagnostics


def _profile_appearance(input: DetectionInput, camera: Any, model: Any, state: Any,
                        render: Any, score_mask: np.ndarray, options: RefinementOptions,
                        strategy: str) -> dict[str, Any] | None:
    callback = _member(model, "appearance_system", None)
    if not callable(callback):
        return None
    system = callback(input, camera, model, state, render, score_mask)
    if not isinstance(system, Mapping):
        raise ValueError("appearance_system must return a mapping")
    family = str(system.get("family", "")).lower().replace("-", "_")
    response = str(system.get("response_family", "")).lower()
    if not bool(system.get("linear_in_appearance", False)) or response not in ("identity", "linear"):
        return None
    if strategy == "profile_linear_gaussian":
        if family not in ("fixed_gaussian", "gaussian"):
            return None
        actual_strategy = "profile_linear_gaussian"
    elif strategy == "fixed_ggd_irls":
        if family not in ("fixed_ggd", "ggd"):
            return None
        actual_strategy = "fixed_ggd_irls"
    else:
        if family in ("fixed_gaussian", "gaussian"):
            actual_strategy = "profile_linear_gaussian"
        elif family in ("fixed_ggd", "ggd"):
            actual_strategy = "fixed_ggd_irls"
        else:
            return None
    design, target = _appearance_design(input, render, score_mask, system)
    count, coefficient_count = design.shape
    names = list(system.get("parameter_names", []))
    if len(names) != coefficient_count:
        raise ValueError("appearance_system parameter_names must match its design-matrix columns")
    common = {
        "prior_mean": system.get("prior_mean"),
        "prior_precision": system.get("prior_precision"),
        "lower_bounds": system.get("lower_bounds"),
        "upper_bounds": system.get("upper_bounds"),
        "positivity_matrix": system.get("positivity_matrix"),
        "positivity_offset": system.get("positivity_offset"),
    }
    if actual_strategy == "profile_linear_gaussian":
        weights = system.get("weights")
        if weights is None and system.get("sigma") is not None:
            sigma = np.broadcast_to(np.asarray(system["sigma"], dtype=np.float64), (count,))
            weights = 1.0 / np.square(sigma)
        if weights is None:
            raise ValueError("fixed Gaussian appearance profiling requires precision weights or sigma")
        coefficients, diagnostics = solve_linear_gaussian_appearance(
            design, target, weights, **common)
    else:
        alpha = system.get("alpha")
        beta = system.get("beta")
        if alpha is None or beta is None:
            raise ValueError("fixed GGD appearance profiling requires alpha and beta")
        initial = system.get("initial_coefficients")
        if initial is None:
            initial = [float(_get_path(state, name, 0.0)) for name in names]
        coefficients, diagnostics = solve_fixed_ggd_appearance(
            design, target, alpha, beta,
            residual_location=system.get("residual_location"),
            initial_coefficients=initial, max_iterations=options.appearance_irls_iterations,
            smoothing=options.appearance_irls_smoothing,
            weight_cap=options.appearance_irls_weight_cap,
            tolerance=options.appearance_irls_tolerance, **common)
    return {"strategy": actual_strategy, "parameter_values": dict(zip(names, map(float, coefficients))),
            "diagnostics": {**diagnostics, "strategy": actual_strategy,
                            "coefficient_count": coefficient_count,
                            "sample_count": count,
                            "rank_deficient": bool(diagnostics.get("data_rank", coefficient_count) < coefficient_count)}}


def _appearance_design(input: DetectionInput, render: Any, score_mask: np.ndarray,
                       system: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    if system.get("design_matrix") is not None:
        design = np.asarray(system["design_matrix"], dtype=np.float64)
        target = np.asarray(system.get("target"), dtype=np.float64).reshape(-1)
    else:
        basis = system.get("basis_images", _member(render, "basis_images", None))
        if basis is None:
            raise ValueError("appearance_system requires design_matrix or renderer basis_images")
        basis = np.asarray(basis, dtype=np.float64)
        if basis.ndim != 3 or basis.shape[:2] != score_mask.shape:
            raise ValueError("basis_images must use [y, x, coefficient] with the fixed ROI shape")
        base_code = system.get("base_code", system.get("predicted_without_appearance",
                                                       _member(render, "predicted_without_appearance", None)))
        if base_code is None:
            raise ValueError("basis profiling requires predicted_without_appearance/base_code")
        base_code = np.broadcast_to(np.asarray(base_code, dtype=np.float64), score_mask.shape)
        observed = np.asarray(input.observed_code, dtype=np.float64)
        design = basis[score_mask].reshape(-1, basis.shape[-1])
        target = observed[score_mask] - base_code[score_mask]
    if design.ndim != 2 or design.shape[0] != np.count_nonzero(score_mask) or \
            target.size != design.shape[0]:
        raise ValueError("profiled design and target must contain exactly the fixed scoring pixels")
    if not np.isfinite(design).all() or not np.isfinite(target).all():
        raise ValueError("profiled design and target must be finite")
    return design, target


def _model_feasibility(model: Any, input: DetectionInput, camera: Any, state: Any) -> tuple[bool, str]:
    callback = _member(model, "check_feasible", None)
    if not callable(callback):
        return True, ""
    value = callback(input, camera, state)
    if isinstance(value, Mapping):
        return bool(value.get("feasible", True)), str(value.get("reason", "model feasibility constraint"))
    return bool(value), "model feasibility constraint"


def _render(renderer: Any, input: DetectionInput, camera: Any, model: Any,
            state: Any, flags: Mapping[str, Any]) -> Any:
    callback = _member(renderer, "render", None)
    if not callable(callback) and callable(renderer):
        callback = renderer
    if not callable(callback):
        raise TypeError("renderer must provide render(input, camera, model, state, flags)")
    result = callback(input, camera, model, state, flags)
    predicted = _member(result, "predicted_code", None)
    if predicted is None:
        predicted = _member(result, "predictedCode", None)
    if predicted is not None and np.asarray(predicted).shape != np.asarray(input.observed_code).shape:
        raise ValueError("renderer predicted_code must match the fixed ROI shape")
    if predicted is not None:
        predicted = np.asarray(predicted, dtype=np.float64)
        if not np.isfinite(predicted).all() or np.any((predicted < -1e-9) | (predicted > 1.0 + 1e-9)):
            raise ValueError("renderer predicted_code must be finite and normalized to [0, 1]")
    return result


def _likelihood(likelihood: Any, input: DetectionInput, render: Any, camera: Any,
                config: Mapping[str, Any]) -> Any:
    callback = _member(likelihood, "evaluate", None)
    if not callable(callback) and callable(likelihood):
        callback = likelihood
    if not callable(callback):
        raise TypeError("likelihood must provide evaluate(input, render, camera, config)")
    result = callback(input, render, camera, config)
    return result


def _nll(value: Any) -> float:
    if isinstance(value, (int, float, np.number)):
        return float(value)
    for key in ("nll", "total_nll", "totalNll", "negative_log_likelihood"):
        item = _member(value, key, None)
        if item is not None:
            return float(item)
    raise ValueError("likelihood result must expose a scalar nll")


def _validate_likelihood_count(value: Any, expected: int) -> None:
    diagnostics = _member(value, "diagnostics", {})
    count = _member(value, "sample_count", _member(value, "sampleCount", None))
    if count is None:
        count = _member(diagnostics, "sample_count", _member(diagnostics, "sampleCount", None))
    if count is not None and int(count) != int(expected):
        raise ValueError(f"likelihood changed the fixed scoring sample count ({count} != {expected})")


def _render_support_status(render: Any, input: DetectionInput, model: Any,
                           score_mask: np.ndarray, camera: Any,
                           provider_bounds_verified: bool = False) -> tuple[bool, str]:
    status = str(_member(render, "status", "ok")).lower()
    if status in ("invalid", "insufficient_support", "unsupported", "out_of_support"):
        return False, f"renderer status: {status}"
    complete = _member(render, "support_complete", _member(render, "supportComplete", None))
    complete_flag = None if complete is None else bool(complete)
    if complete_flag is False:
        return False, "renderer reported clipped or incomplete model support"
    coverage = _member(render, "effective_coverage", _member(render, "effectiveCoverage", None))
    if coverage is not None:
        coverage = np.asarray(coverage, dtype=np.float64)
        if coverage.shape != score_mask.shape:
            return False, "renderer effective coverage does not match the fixed ROI"
        # A provider's explicit support bounds are authoritative. Otherwise a
        # nonzero rendered silhouette on an ROI edge signals possible clipping.
        if not np.isfinite(coverage).all() or np.any((coverage < -1e-8) | (coverage > 1.0 + 1e-8)):
            return False, "renderer effective coverage must be finite and normalized to [0, 1]"
        if not provider_bounds_verified and complete_flag is not True:
            edge = np.zeros_like(score_mask)
            edge[[0, -1], :] = True
            edge[:, [0, -1]] = True
            if np.any(coverage[edge] > 1e-6):
                return False, "rendered silhouette reaches ROI boundary without a support-bounds provider"
    if complete_flag is None:
        if not provider_bounds_verified:
            check = _check_support(input, camera, model)
        else:
            check = (True, "fixed_roi_contains_allowed_support")
        if check[0] is not True:
            return False, "support check unavailable; provider must report full allowed support bounds"
    return True, "render_support_complete"


def _check_support(input: DetectionInput, camera: Any, model: Any) -> tuple[bool | None, str]:
    callback = _member(model, "support_bounds", None)
    if not callable(callback):
        geometry = _component_optional(model, "geometry", "geometry_id")
        callback = _member(geometry, "support_bounds", None)
    if not callable(callback):
        return None, "support_bounds_provider_unavailable"
    bounds = callback(input, camera)
    if bounds is None:
        return None, "support_bounds_provider_returned_none"
    if isinstance(bounds, Mapping):
        if str(bounds.get("status", "ok")).lower() in ("insufficient_support", "unsupported"):
            return False, str(bounds.get("reason", "provider reports insufficient support"))
        bounds = bounds.get("xyxy", bounds.get("bounds_xyxy"))
    if bounds is None or len(bounds) != 4:
        return None, "support_bounds_provider_returned_invalid_bounds"
    x0, y0, x1, y1 = map(float, bounds)
    if not np.isfinite([x0, y0, x1, y1]).all() or x1 < x0 or y1 < y0:
        return False, "support bounds are non-finite or invalid"
    ox, oy = input.roi_origin_xy
    h, w = np.asarray(input.observed_code).shape
    full_w, full_h = input.full_image_size
    # Part of a model beyond the physical image edge is naturally unobserved;
    # only ROI cropping within the image is forbidden.
    x0, x1 = max(0.0, x0), min(float(full_w), x1)
    y0, y1 = max(0.0, y0), min(float(full_h), y1)
    if x0 < ox - 1e-6 or y0 < oy - 1e-6 or x1 > ox + w + 1e-6 or y1 > oy + h + 1e-6:
        return False, "fixed ROI does not contain all allowed geometry/exposure/PSF support"
    return True, "fixed_roi_contains_allowed_support"


def _model_center_bounds(input: DetectionInput, camera: Any,
                         model: Any) -> tuple[float, float, float, float]:
    # Without scene constraints the candidate itself remains fixed. A caller
    # or geometry provider must widen this range to permit center search.
    callback = _member(model, "center_bounds", None)
    if not callable(callback):
        geometry = _component_optional(model, "geometry", "geometry_id")
        callback = _member(geometry, "center_bounds", None)
    provider_bounds = None
    if callable(callback):
        bounds = callback(input, camera)
        if bounds is not None:
            if len(bounds) != 4:
                raise ValueError("geometry center_bounds must be (xmin, ymin, xmax, ymax)")
            values = tuple(map(float, bounds))
            if not (np.isfinite(values).all() and values[0] <= values[2] and values[1] <= values[3]):
                raise ValueError("geometry center_bounds are invalid")
            provider_bounds = values
    cx, cy = input.candidate_center_xy
    caller_bounds = input.candidate_center_bounds_xy or (float(cx), float(cy), float(cx), float(cy))
    image_bounds = (0.0, 0.0, float(input.full_image_size[0] - 1),
                    float(input.full_image_size[1] - 1))
    caller_bounds = (max(float(caller_bounds[0]), image_bounds[0]),
                     max(float(caller_bounds[1]), image_bounds[1]),
                     min(float(caller_bounds[2]), image_bounds[2]),
                     min(float(caller_bounds[3]), image_bounds[3]))
    if caller_bounds[0] > caller_bounds[2] or caller_bounds[1] > caller_bounds[3]:
        raise ValueError("caller center bounds do not overlap the full image")
    if provider_bounds is None:
        return tuple(map(float, caller_bounds))
    bounds = (max(float(caller_bounds[0]), provider_bounds[0]),
              max(float(caller_bounds[1]), provider_bounds[1]),
              min(float(caller_bounds[2]), provider_bounds[2]),
              min(float(caller_bounds[3]), provider_bounds[3]))
    if bounds[0] > bounds[2] or bounds[1] > bounds[3]:
        raise ValueError("caller center bounds do not overlap geometry/scene center bounds")
    return bounds


def _result_geometry(model: Any, input: DetectionInput, camera: Any, state: Any,
                     render: Any, values: Mapping[str, float], seed: SeedHypothesis) -> dict[str, Any]:
    callback = _member(model, "result_geometry", None)
    if not callable(callback):
        geometry = _component_optional(model, "geometry", "geometry_id")
        callback = _member(geometry, "result_geometry", None)
    if callable(callback):
        result = _mapping_or_empty(callback(input, camera, state, render))
    else:
        result = {}
    center = result.get("center_xy")
    if center is None:
        center = result.get("centerXY")
    if result.get("shape_interpretation") is None:
        result["shape_interpretation"] = result.get("shapeInterpretation")
    if center is None:
        center = _state_center(state, values, seed.center_xy)
    shape = result.get("shape_matrix_px2", result.get("shapeMatrixPx2"))
    if shape is None:
        shape = _state_shape_matrix(state, values)
    result["center_xy"] = tuple(map(float, center)) if center is not None else None
    if result.get("shape_interpretation") is None:
        interpretation = _member(model, "shape_interpretation", None)
        if interpretation is None:
            interpretation = _member(_component_optional(model, "geometry", "geometry_id"),
                                     "shape_interpretation", None)
        result["shape_interpretation"] = str(interpretation or "provider-defined")
    if shape is not None:
        matrix = np.asarray(shape, dtype=np.float64).reshape(2, 2)
        matrix = 0.5 * (matrix + matrix.T)
        eig = np.linalg.eigvalsh(matrix)
        if np.all(np.isfinite(matrix)) and np.all(eig >= -1e-8):
            eig = np.maximum(eig, 0.0)
            result["shape_matrix_px2"] = matrix.tolist()
            result["semi_axes_px"] = tuple(map(float, np.sqrt(eig[::-1])))
            result["area_equivalent_radius_px"] = float(max(0.0, np.linalg.det(matrix)) ** 0.25)
    displacement = result.get("exposure_displacement_xy", result.get("exposureDisplacementXY"))
    if displacement is None:
        displacement = _state_displacement(state, values)
    result["exposure_displacement_xy"] = (None if displacement is None else
                                          tuple(map(float, displacement)))
    return result


def _state_center(state: Any, values: Mapping[str, float], fallback: tuple[float, float]) -> tuple[float, float]:
    for path in ("geometry.center_xy", "center_xy"):
        value = _get_path(state, path, None)
        if value is not None:
            array = np.asarray(value, dtype=np.float64).reshape(-1)
            if len(array) == 2 and np.isfinite(array).all():
                return float(array[0]), float(array[1])
    x = next((values[name] for name in ("geometry.center_x", "geometry.x", "center_x", "x") if name in values), None)
    y = next((values[name] for name in ("geometry.center_y", "geometry.y", "center_y", "y") if name in values), None)
    return (float(x), float(y)) if x is not None and y is not None else tuple(map(float, fallback))


def _state_shape_matrix(state: Any, values: Mapping[str, float]) -> np.ndarray | None:
    for path in ("geometry.shape_matrix_px2", "geometry.shape_matrix", "shape_matrix_px2"):
        value = _get_path(state, path, None)
        if value is not None:
            matrix = np.asarray(value, dtype=np.float64)
            if matrix.size == 4:
                return matrix.reshape(2, 2)
    radius = next((values[name] for name in ("geometry.radius_px", "geometry.radius", "radius_px", "radius")
                   if name in values), None)
    if radius is not None:
        return np.eye(2, dtype=np.float64) * float(radius) ** 2
    rx = next((values[name] for name in ("geometry.radius_x_px", "geometry.radius_x") if name in values), None)
    ry = next((values[name] for name in ("geometry.radius_y_px", "geometry.radius_y") if name in values), None)
    angle = next((values[name] for name in ("geometry.angle_rad", "geometry.angle") if name in values), 0.0)
    if rx is not None and ry is not None:
        c, s = math.cos(float(angle)), math.sin(float(angle))
        rotation = np.asarray([[c, -s], [s, c]])
        return rotation @ np.diag([float(rx) ** 2, float(ry) ** 2]) @ rotation.T
    return None


def _state_displacement(state: Any, values: Mapping[str, float]) -> tuple[float, float] | None:
    for path in ("exposure.displacement_xy", "exposure.blur_xy", "exposure.motion_xy"):
        value = _get_path(state, path, None)
        if value is not None:
            array = np.asarray(value, dtype=np.float64).reshape(-1)
            if len(array) == 2:
                return float(array[0]), float(array[1])
    x = next((values[name] for name in values if _axis_from_parameter(name) == 0 and
              _is_displacement_parameter_name(name)), None)
    y = next((values[name] for name in values if _axis_from_parameter(name) == 1 and
              _is_displacement_parameter_name(name)), None)
    if x is not None or y is not None:
        return float(x or 0.0), float(y or 0.0)
    return None


def _is_displacement_parameter_name(name: str) -> bool:
    lower = name.lower()
    return lower.startswith("exposure.") and any(token in lower for token in ("displacement", "blur", "motion"))


def _appearance_coefficients(state: Any) -> Any:
    for path in ("appearance.coefficients", "appearance.coefficient_vector", "coefficients"):
        value = _get_path(state, path, None)
        if value is not None:
            return _json_safe(value)
    appearance = _get_path(state, "appearance", None)
    if isinstance(appearance, Mapping):
        return _json_safe({key: value for key, value in appearance.items()
                           if isinstance(value, (int, float, np.number, list, tuple, np.ndarray))})
    return None


def _plausible_alternatives(solutions: Sequence[Mapping[str, Any]], best_nll: float,
                            delta: float) -> list[dict[str, Any]]:
    alternatives = []
    seen = set()
    for solution in sorted(solutions, key=lambda item: (item["data_nll"], item["seed_index"])):
        if solution["data_nll"] > best_nll + delta:
            continue
        values = solution["parameter_values"]
        signature = tuple(sorted((name, round(float(value), 4)) for name, value in values.items()))
        if signature in seen:
            continue
        seen.add(signature)
        alternatives.append({"seed": solution["seed"].to_dict(), "data_nll": float(solution["data_nll"]),
                             "nll_delta": float(solution["data_nll"] - best_nll),
                             "parameter_values": dict(values)})
    return alternatives[:8]


def _is_ambiguous(alternatives: Sequence[Mapping[str, Any]], best_values: Mapping[str, float]) -> bool:
    if len(alternatives) < 2:
        return False
    geometry = [name for name in best_values if name.split(".")[0] in ("geometry", "exposure")]
    for alternative in alternatives[1:]:
        values = alternative["parameter_values"]
        if any(abs(float(values.get(name, best_values[name])) - float(best_values[name])) > 0.5
               for name in geometry):
            return True
    return False


def _probe_objective_plateau(input: DetectionInput, camera: Any, model: Any,
                             renderer: Any, likelihood: Any,
                             likelihood_config: Mapping[str, Any], score_mask: np.ndarray,
                             best: _FitEvaluation, codec: _ParameterCodec,
                             base_q: np.ndarray, options: RefinementOptions,
                             appearance_strategy: str) -> dict[str, Any]:
    """Check actual nearby objective values so parameter plateaus are explicit."""
    diagnostics: dict[str, Any] = {"checked": True, "objective_plateau": False,
                                   "flat_parameters": [], "evaluations": 0}
    base_value = float(best.objective)
    tolerance = 1e-10 * max(1.0, abs(base_value))
    flat = []
    completed = 0
    best_probe = None
    q0 = np.asarray(base_q, dtype=np.float64)
    for index in codec.active_indices:
        low, high = codec.q_bounds[index]
        trial_values = []
        available = 0
        for direction in (-1.0, 1.0):
            q_value = q0[index] + direction * options.plateau_probe_step
            if q_value < low or q_value > high:
                continue
            available += 1
            if diagnostics["evaluations"] >= options.max_plateau_probes:
                break
            trial = q0.copy()
            trial[index] = q_value
            try:
                evaluated = _probe_fit_state(
                    input, camera, model, renderer, likelihood, likelihood_config,
                    score_mask, best, codec, trial, options, appearance_strategy)
            except (ValueError, RuntimeError, TypeError, FloatingPointError):
                evaluated = None
            diagnostics["evaluations"] += 1
            if evaluated is None:
                trial_values.append(math.inf)
                continue
            trial_values.append(evaluated.objective)
            if best_probe is None or evaluated.objective < best_probe["evaluation"].objective:
                best_probe = {"evaluation": evaluated, "q": trial}
        required = min(available, 2)
        if required == 0:
            continue
        if len(trial_values) == required:
            completed += 1
            if all(np.isfinite(value) and abs(float(value) - base_value) <= tolerance
                   for value in trial_values):
                flat.append(codec.names[index])
        if diagnostics["evaluations"] >= options.max_plateau_probes:
            break
    diagnostics["flat_parameters"] = flat
    diagnostics["checked_parameter_count"] = completed
    diagnostics["active_parameter_count"] = int(len(codec.active_indices))
    diagnostics["probe_step_scaled"] = options.plateau_probe_step
    diagnostics["objective_plateau"] = bool(
        completed == len(codec.active_indices) and completed > 0 and len(flat) == completed)
    if best_probe is not None and best_probe["evaluation"].objective < base_value - tolerance:
        diagnostics["best_probe"] = best_probe
    return diagnostics


def _probe_fit_state(input: DetectionInput, camera: Any, model: Any,
                     renderer: Any, likelihood: Any,
                     likelihood_config: Mapping[str, Any], score_mask: np.ndarray,
                     best: _FitEvaluation, codec: _ParameterCodec, q: np.ndarray,
                     options: RefinementOptions, appearance_strategy: str) -> _FitEvaluation | None:
    values = dict(zip(codec.names, map(float, codec.decode(q))))
    nonprofiled = {name: value for name, value in values.items()
                   if not next((spec.profiled for spec in codec.specs if spec.name == name), False)}
    state = _state_with_values(model, best.state, nonprofiled)
    feasible, _ = _model_feasibility(model, input, camera, state)
    if not feasible:
        return None
    rendered = _render(renderer, input, camera, model, state, {})
    complete, _ = _render_support_status(rendered, input, model, score_mask, camera,
                                          _check_support(input, camera, model)[0] is True)
    if not complete:
        return None
    profile = None
    if appearance_strategy != "joint":
        profile = _profile_appearance(input, camera, model, state, rendered, score_mask,
                                      options, appearance_strategy)
        if profile is not None:
            values.update(profile["parameter_values"])
            state = _state_with_values(model, state, profile["parameter_values"])
            rendered = _render(renderer, input, camera, model, state, {})
            complete, _ = _render_support_status(rendered, input, model, score_mask, camera,
                                                  _check_support(input, camera, model)[0] is True)
            if not complete:
                return None
    likelihood_result = _likelihood(likelihood, input, rendered, camera, likelihood_config)
    _validate_likelihood_count(likelihood_result, int(np.count_nonzero(score_mask)))
    data_nll = _nll(likelihood_result)
    prior_terms, prior_penalty = _evaluate_priors(model, input, camera, state,
                                                   codec.specs, values, options)
    return _FitEvaluation(state, rendered, likelihood_result, values, data_nll,
                          prior_penalty, prior_terms, data_nll + prior_penalty, True,
                          {} if profile is None else profile.get("diagnostics", {}))


def _local_uncertainty(input: DetectionInput, camera: Any, model: Any, renderer: Any,
                       likelihood: Any, likelihood_config: Mapping[str, Any], score_mask: np.ndarray,
                       best: _FitEvaluation, codec: _ParameterCodec, best_q: np.ndarray,
                       options: RefinementOptions,
                       appearance_strategy: str) -> tuple[dict[str, Any], int]:
    active = [index for index in codec.active_indices]
    if not active:
        return {"status": "no_free_parameters", "data_only": None, "posterior": None,
                "calibrated": False}, 0
    near_bound = []
    for index in active:
        q_value = float(best_q[index])
        low, high = codec.q_bounds[index]
        if q_value - options.uncertainty_step <= low or q_value + options.uncertainty_step >= high:
            near_bound.append(index)
    eligible = [index for index in active if index not in near_bound]
    if not eligible:
        return {"status": "bounds_active", "bound_parameters": [codec.names[i] for i in near_bound],
                "data_only": None, "posterior": None, "calibrated": False}, 0

    cache: dict[bytes, tuple[float, float] | None] = {}
    evaluations = 0
    base_q = np.asarray(best_q, dtype=np.float64)

    def evaluate(q: np.ndarray) -> tuple[float, float]:
        nonlocal evaluations
        q = np.asarray(q, dtype=np.float64)
        key = q.tobytes()
        if key in cache:
            result = cache[key]
            if result is None:
                raise _EvaluationBudgetExceeded
            return result
        if evaluations >= options.uncertainty_max_evaluations:
            cache[key] = None
            raise _EvaluationBudgetExceeded
        evaluations += 1
        values = dict(zip(codec.names, map(float, codec.decode(q))))
        fitted_values = {name: value for name, value in values.items()
                         if not next((spec.profiled for spec in codec.specs if spec.name == name), False)}
        state = _state_with_values(model, best.state, fitted_values)
        render_result = _render(renderer, input, camera, model, state, {})
        complete, _ = _render_support_status(render_result, input, model, score_mask,
                                              camera, _check_support(input, camera, model)[0] is True)
        if not complete:
            result = (math.inf, math.inf)
            cache[key] = result
            return result
        if appearance_strategy != "joint":
            profiled = _profile_appearance(input, camera, model, state, render_result,
                                           score_mask, options, appearance_strategy)
            if profiled is not None:
                values.update(profiled["parameter_values"])
                state = _state_with_values(model, state, profiled["parameter_values"])
                render_result = _render(renderer, input, camera, model, state, {})
                complete, _ = _render_support_status(render_result, input, model, score_mask,
                                                      camera, _check_support(input, camera, model)[0] is True)
                if not complete:
                    result = (math.inf, math.inf)
                    cache[key] = result
                    return result
        likelihood_result = _likelihood(likelihood, input, render_result, camera, likelihood_config)
        _validate_likelihood_count(likelihood_result, int(np.count_nonzero(score_mask)))
        data = _nll(likelihood_result)
        terms, prior = _evaluate_priors(model, input, camera, state, codec.specs, values, options)
        result = float(data), float(data + prior)
        cache[key] = result
        return result

    try:
        hdata = _numeric_hessian(lambda q: evaluate(q)[0], base_q, eligible, options.uncertainty_step)
        hpost = _numeric_hessian(lambda q: evaluate(q)[1], base_q, eligible, options.uncertainty_step)
    except _EvaluationBudgetExceeded:
        return {"status": "evaluation_budget", "bound_parameters": [codec.names[i] for i in near_bound],
                "data_only": None, "posterior": None, "calibrated": False,
                "independence_assumption": "per-pixel composite likelihood"}, evaluations
    except (ValueError, RuntimeError, TypeError, FloatingPointError) as exc:
        return {"status": "curvature_failed", "reason": str(exc),
                "bound_parameters": [codec.names[i] for i in near_bound],
                "data_only": None, "posterior": None, "calibrated": False}, evaluations
    data_info = _marginal_geometry_information(hdata, eligible, codec.specs, options.uncertainty_rank_tolerance)
    posterior_info = _marginal_geometry_information(hpost, eligible, codec.specs, options.uncertainty_rank_tolerance)
    status = "ok"
    if data_info["rank"] < len(data_info["parameter_names"]) or data_info["non_psd"]:
        status = "partially_supported"
    if not data_info["parameter_names"]:
        status = "no_geometry_parameters"
    jacobian = codec.physical_jacobian(base_q)
    data_info = _scale_uncertainty(data_info, eligible, codec.specs, jacobian)
    posterior_info = _scale_uncertainty(posterior_info, eligible, codec.specs, jacobian)
    gauss_newton = _compare_gauss_newton_curvature(
        input, camera, model, best, codec, base_q, eligible, data_info, options)
    return {
        "status": status,
        "method": "finite-difference observed curvature with nuisance Schur complement",
        "data_only": data_info,
        "posterior": posterior_info,
        "gauss_newton_comparison": gauss_newton,
        "bound_parameters": [codec.names[i] for i in near_bound],
        "frozen_parameters": list(codec.frozen_names),
        "rank_deficient": bool(data_info["rank"] < len(data_info["parameter_names"])),
        "non_psd": bool(data_info["non_psd"]),
        "calibrated": False,
        "independence_assumption": "per-pixel composite likelihood; empirical coverage not established",
        "multimodal_alternatives_reported_separately": True,
    }, evaluations


def _compare_gauss_newton_curvature(input: DetectionInput, camera: Any, model: Any,
                                    best: _FitEvaluation, codec: _ParameterCodec,
                                    base_q: np.ndarray, eligible: Sequence[int],
                                    observed_info: Mapping[str, Any],
                                    options: RefinementOptions) -> dict[str, Any]:
    callback = _member(model, "local_gauss_newton_information", None)
    if not callable(callback):
        return {"status": "unavailable"}
    try:
        supplied = callback(input, camera, model, best.state, best.render, best.likelihood,
                            best.parameter_values, codec.specs)
        names = codec.names
        if isinstance(supplied, Mapping):
            names = list(supplied.get("parameter_names", names))
            matrix = np.asarray(supplied["information"], dtype=np.float64)
        else:
            matrix = np.asarray(supplied, dtype=np.float64)
        if len(names) != len(codec.names) or matrix.shape != (len(names), len(names)):
            raise ValueError("Gauss-Newton information must be a full parameter matrix with named order")
        if names != codec.names:
            order = [names.index(name) for name in codec.names]
            matrix = matrix[np.ix_(order, order)]
        selected = matrix[np.ix_(eligible, eligible)]
        scales = codec.physical_jacobian(base_q)[np.asarray(eligible, dtype=np.int64)]
        q_information = selected * scales[:, None] * scales[None, :]
        geometry_info = _marginal_geometry_information(
            q_information, eligible, codec.specs, options.uncertainty_rank_tolerance)
        geometry_info = _scale_uncertainty(geometry_info, eligible, codec.specs,
                                           codec.physical_jacobian(base_q))
        observed = np.asarray(observed_info.get("information", []), dtype=np.float64)
        gauss_newton = np.asarray(geometry_info.get("information", []), dtype=np.float64)
        if observed.shape != gauss_newton.shape:
            raise ValueError("marginalized Gauss-Newton and observed information dimensions differ")
        relative = float(np.linalg.norm(observed - gauss_newton) /
                         max(np.linalg.norm(gauss_newton), 1e-12))
        return {"status": "compared", "parameter_names": geometry_info["parameter_names"],
                "relative_frobenius_difference": relative,
                "observed_information": observed.tolist(),
                "gauss_newton_information": gauss_newton.tolist(),
                "gauss_newton_rank": geometry_info["rank"],
                "gauss_newton_non_psd": geometry_info["non_psd"]}
    except (ValueError, KeyError, TypeError, np.linalg.LinAlgError) as exc:
        return {"status": "failed", "reason": str(exc)}


def _numeric_hessian(function: Any, base: np.ndarray, indices: Sequence[int], step: float) -> np.ndarray:
    indices = list(indices)
    n = len(indices)
    result = np.zeros((n, n), dtype=np.float64)
    f0 = float(function(base))
    steps = np.full(n, float(step), dtype=np.float64)
    for i, index in enumerate(indices):
        plus, minus = base.copy(), base.copy()
        plus[index] += steps[i]
        minus[index] -= steps[i]
        fp, fm = float(function(plus)), float(function(minus))
        result[i, i] = (fp - 2.0 * f0 + fm) / (steps[i] ** 2)
    for i, index_i in enumerate(indices):
        for j in range(i + 1, n):
            index_j = indices[j]
            pp, pm, mp, mm = base.copy(), base.copy(), base.copy(), base.copy()
            pp[index_i] += steps[i]; pp[index_j] += steps[j]
            pm[index_i] += steps[i]; pm[index_j] -= steps[j]
            mp[index_i] -= steps[i]; mp[index_j] += steps[j]
            mm[index_i] -= steps[i]; mm[index_j] -= steps[j]
            value = (float(function(pp)) - float(function(pm)) -
                     float(function(mp)) + float(function(mm))) / (4.0 * steps[i] * steps[j])
            result[i, j] = result[j, i] = value
    return 0.5 * (result + result.T)


def _marginal_geometry_information(hessian: np.ndarray, indices: Sequence[int],
                                   specs: Sequence[ParameterSpec], tolerance: float) -> dict[str, Any]:
    geometry_positions = [position for position, index in enumerate(indices)
                          if specs[index].block.lower() == "geometry"]
    nuisance_positions = [position for position, index in enumerate(indices) if position not in geometry_positions]
    names = [specs[indices[position]].name for position in geometry_positions]
    if not geometry_positions:
        return {"parameter_names": [], "information": [], "covariance": [], "eigenvalues": [],
                "rank": 0, "condition_number": None, "weak_directions": [], "non_psd": False}
    hgg = hessian[np.ix_(geometry_positions, geometry_positions)]
    if nuisance_positions:
        hgc = hessian[np.ix_(geometry_positions, nuisance_positions)]
        hcc = hessian[np.ix_(nuisance_positions, nuisance_positions)]
        h_eff = hgg - hgc @ np.linalg.pinv(hcc, rcond=tolerance) @ hgc.T
    else:
        h_eff = hgg.copy()
    h_eff = 0.5 * (h_eff + h_eff.T)
    eigenvalues, eigenvectors = np.linalg.eigh(h_eff)
    largest = max(float(np.max(np.abs(eigenvalues))), np.finfo(np.float64).tiny)
    cutoff = largest * tolerance
    supported = eigenvalues > cutoff
    non_psd = bool(np.any(eigenvalues < -cutoff))
    rank = int(np.count_nonzero(supported))
    covariance = np.zeros_like(h_eff)
    if rank:
        covariance = (eigenvectors[:, supported] / eigenvalues[supported]) @ eigenvectors[:, supported].T
    condition = (float(np.max(eigenvalues[supported]) / np.min(eigenvalues[supported]))
                 if rank and np.min(eigenvalues[supported]) > 0 else None)
    weak = []
    for i, value in enumerate(eigenvalues):
        if value <= cutoff:
            weak.append({"eigenvalue": float(value), "direction": eigenvectors[:, i].tolist()})
    return {"parameter_names": names, "information": h_eff.tolist(), "covariance": covariance.tolist(),
            "eigenvalues": eigenvalues.tolist(), "rank": rank, "condition_number": condition,
            "weak_directions": weak, "non_psd": non_psd,
            "full_geometry_covariance_valid": bool(rank == len(names) and not non_psd),
            "covariance_representation": "supported-subspace pseudoinverse; zeros on null directions are not zero uncertainty"}


def _scale_uncertainty(info: dict[str, Any], indices: Sequence[int], specs: Sequence[ParameterSpec],
                       physical_jacobian: np.ndarray) -> dict[str, Any]:
    names = info.get("parameter_names", [])
    if not names:
        return info
    name_to_index = {spec.name: i for i, spec in enumerate(specs)}
    scales = np.asarray([physical_jacobian[name_to_index[name]] for name in names], dtype=np.float64)
    covariance = np.asarray(info["covariance"], dtype=np.float64)
    covariance = covariance * scales[:, None] * scales[None, :]
    information = np.asarray(info["information"], dtype=np.float64)
    information = information / scales[:, None] / scales[None, :]
    info["covariance"] = covariance.tolist()
    info["information"] = information.tolist()
    info["units"] = "physical parameter units"
    return info


def _gradient_vector(value: Any, names: Sequence[str]) -> np.ndarray:
    if isinstance(value, Mapping):
        return np.asarray([float(value[name]) for name in names], dtype=np.float64)
    result = np.asarray(value, dtype=np.float64).reshape(-1)
    if result.size != len(names):
        raise ValueError("objective_gradient must return one physical gradient value per named parameter")
    return result


def _component(model: Any, attribute: str, id_attribute: str) -> Any:
    component = _component_optional(model, attribute, id_attribute)
    if component is None:
        if attribute == "renderer" and callable(_member(model, "render", None)):
            return model
        if attribute == "likelihood" and callable(_member(model, "evaluate", None)):
            return model
        raise AttributeError(f"model does not provide {attribute} or {id_attribute} in its registry")
    return component


def _component_optional(model: Any, attribute: str, id_attribute: str) -> Any | None:
    direct = _member(model, attribute, None)
    if direct is not None:
        return direct
    registry = _member(model, "registry", None)
    identifier = _member(model, id_attribute, None)
    if registry is None or identifier is None:
        return None
    if isinstance(registry, Mapping):
        return registry.get(identifier)
    resolver = _member(registry, "get", None)
    if callable(resolver):
        return resolver(identifier)
    resolver = _member(registry, "resolve", None)
    if callable(resolver):
        return resolver(identifier)
    return None


def _basis_id(model: Any) -> str | None:
    direct = _member(model, "basis_id", None)
    if direct is not None:
        return str(direct)
    ids = _member(model, "ids", None)
    if isinstance(ids, Mapping):
        return None if ids.get("basis") is None else str(ids["basis"])
    appearance = _component_optional(model, "appearance", "appearance_id")
    value = _member(appearance, "basis_id", None)
    return None if value is None else str(value)


def _model_id(model: Any) -> str | None:
    value = _member(model, "model_id", _member(model, "id", None))
    return None if value is None else str(value)


def _calibration_fallback_flags(camera: Any, render: Any, likelihood: Any) -> list[str]:
    flags = []
    for value in (camera, render, likelihood):
        fallbacks = _member(value, "calibration_fallback_flags", _member(value, "fallback_flags", []))
        if isinstance(fallbacks, str):
            fallbacks = [fallbacks]
        if fallbacks:
            flags.extend(map(str, fallbacks))
    return sorted(set(flags))


def _valid_center_inside_image(center: Sequence[float], size: Sequence[int]) -> bool:
    x, y = map(float, center)
    width, height = map(int, size)
    return 0 <= x <= width - 1 and 0 <= y <= height - 1


def _invalid_result(input: Any, model: Any, reason: str, status: str = "invalid",
                    diagnostics: Mapping[str, Any] | None = None) -> DetectionResult:
    return DetectionResult(status=status, validity=status,
                           center_xy=(tuple(map(float, input.candidate_center_xy))
                                      if isinstance(input, DetectionInput) else None),
                           diagnostics={"reason": str(reason), **dict(diagnostics or {})},
                           model_id=_model_id(model),
                           capture_profile_id=(input.capture_profile_id
                                               if isinstance(input, DetectionInput) else None),
                           original_patch_ref=(input.original_patch_ref
                                               if isinstance(input, DetectionInput) else None))


def _set_common_seed_value(state: Any, paths: Sequence[str], value: float) -> None:
    for path in paths:
        if _get_path(state, path, None) is not None:
            _set_path(state, path, float(value))
            return


def _set_path(state: Any, path: str, value: Any) -> Any:
    keys = path.split(".")
    if isinstance(state, Mapping):
        result = deepcopy(dict(state))
        cursor = result
        for key in keys[:-1]:
            child = cursor.get(key)
            if not isinstance(child, Mapping):
                child = {}
                cursor[key] = child
            else:
                cursor[key] = deepcopy(dict(child))
                child = cursor[key]
            cursor = child
        cursor[keys[-1]] = value
        return result
    result = deepcopy(state)
    cursor = result
    for key in keys[:-1]:
        child = getattr(cursor, key, None)
        if child is None:
            child = {}
            setattr(cursor, key, child)
        cursor = child
    setattr(cursor, keys[-1], value)
    return result


def _get_path(value: Any, path: str, default: Any = None) -> Any:
    current = value
    for key in path.split("."):
        if isinstance(current, Mapping):
            if key not in current:
                return default
            current = current[key]
        else:
            current = getattr(current, key, default)
            if current is default:
                return default
    return current


def _member(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _as_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "__dict__"):
        return vars(value)
    raise TypeError(f"expected a mapping or dataclass, got {type(value).__name__}")


def _mapping_or_empty(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    try:
        return _as_mapping(value)
    except TypeError:
        return {"value": value}


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.ndarray):
        return _json_safe(value.tolist())
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
