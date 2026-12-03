"""Shared, versioned interfaces for single-detection photometric refinement.

This module owns contracts and lightweight validation only.  It deliberately
does not implement detection, rendering, likelihood fitting, or optimization.
Pixel arrays are ROI-local ``[y, x]`` arrays; all points in metadata are in
full-image ``(x, y)`` pixel coordinates.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Protocol, runtime_checkable
import json
import math

import numpy as np


CONTRACT_VERSION = "photometric-refinement/v1"
INPUT_SCHEMA = "photometric-refinement-input/v1"
PROFILE_SCHEMA = "photometric-camera-profile/v1"
FIXTURE_SCHEMA = "photometric-refinement-synthetic-fixture/v1"
RESULT_SCHEMA = "photometric-detection-result/v1"
SH_BASIS_IDS = {
    "sh0": ("1",),
    "sh1": ("1", "nx", "ny", "nz"),
    "sh2": ("1", "nx", "ny", "nz", "nx*ny", "nx*nz", "ny*nz", "nx^2-ny^2", "3*nz^2-1"),
}

ComponentStatus = Literal["validated", "provisional", "mock", "unavailable"]
ImageDomain = Literal["native", "rectified"]
_STATUSES = {"validated", "provisional", "mock", "unavailable"}


def _finite_pair(value, name: str) -> tuple[float, float]:
    pair = tuple(float(item) for item in value)
    if len(pair) != 2 or not all(math.isfinite(item) for item in pair):
        raise ValueError(f"{name} must contain two finite values")
    return pair


def _finite_triple(value, name: str) -> tuple[float, float, float]:
    triple = tuple(float(item) for item in value)
    if len(triple) != 3 or not all(math.isfinite(item) for item in triple):
        raise ValueError(f"{name} must contain three finite values")
    return triple


@dataclass(frozen=True)
class ImageEncoding:
    """External code-value interpretation; values crossing this API are [0,1].

    A response provider explicitly decodes those code values into relative linear
    light and encodes predictions back; no transfer curve is assumed here.
    """

    domain: ImageDomain
    color_space: str = "effective-luma-code"
    original_bit_depth: int = 8
    quantization_step: float = 1.0 / 255.0
    clipping_bounds: tuple[float, float] = (0.0, 1.0)

    def __post_init__(self):
        if self.domain not in {"native", "rectified"}:
            raise ValueError("image domain must be 'native' or 'rectified'")
        if not self.color_space:
            raise ValueError("color_space must be explicit")
        if (isinstance(self.original_bit_depth, bool) or int(self.original_bit_depth) != self.original_bit_depth
                or self.original_bit_depth <= 0):
            raise ValueError("original_bit_depth must be a positive integer")
        if not math.isfinite(self.quantization_step) or self.quantization_step <= 0:
            raise ValueError("quantization_step must be positive and finite")
        bounds = tuple(float(v) for v in self.clipping_bounds)
        if len(bounds) != 2 or bounds != (0.0, 1.0):
            raise ValueError("normalized external code bounds must be [0,1]")
        object.__setattr__(self, "clipping_bounds", bounds)


@dataclass(frozen=True)
class ComponentRef:
    """One profile component and the evidence status for this exact version."""

    component_id: str
    version: str
    status: ComponentStatus
    provenance: str
    note: str = ""

    def __post_init__(self):
        if not self.component_id or not self.version or not self.provenance:
            raise ValueError("component id, version, and provenance are required")
        if self.status not in _STATUSES:
            raise ValueError(f"unsupported component status: {self.status}")


@dataclass(frozen=True)
class CameraProfile:
    """Immutable references to camera-model providers and their evidence."""

    profile_id: str
    version: str
    image_encoding: ImageEncoding
    geometry: ComponentRef
    response: ComponentRef
    psf: ComponentRef
    noise: ComponentRef
    timing: ComponentRef

    def __post_init__(self):
        if not self.profile_id or not self.version:
            raise ValueError("camera profile id and version are required")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PROFILE_SCHEMA,
            "profileId": self.profile_id,
            "version": self.version,
            "imageEncoding": {
                "domain": self.image_encoding.domain,
                "colorSpace": self.image_encoding.color_space,
                "originalBitDepth": self.image_encoding.original_bit_depth,
                "quantizationStep": self.image_encoding.quantization_step,
                "clippingBounds": list(self.image_encoding.clipping_bounds),
            },
            "components": {
                key: {
                    "id": component.component_id,
                    "version": component.version,
                    "status": component.status,
                    "provenance": component.provenance,
                    "note": component.note,
                }
                for key, component in (
                    ("geometry", self.geometry),
                    ("response", self.response),
                    ("psf", self.psf),
                    ("noise", self.noise),
                    ("timing", self.timing),
                )
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CameraProfile":
        if data.get("schema") != PROFILE_SCHEMA:
            raise ValueError("unsupported camera profile schema")
        encoding = data["imageEncoding"]
        components = data["components"]

        def component(key: str) -> ComponentRef:
            value = components[key]
            return ComponentRef(
                component_id=value["id"], version=value["version"],
                status=value["status"], provenance=value["provenance"],
                note=value.get("note", ""),
            )

        return cls(
            profile_id=data["profileId"], version=data["version"],
            image_encoding=ImageEncoding(
                domain=encoding["domain"], color_space=encoding["colorSpace"],
                original_bit_depth=int(encoding["originalBitDepth"]),
                quantization_step=float(encoding["quantizationStep"]),
                clipping_bounds=tuple(encoding["clippingBounds"]),
            ),
            geometry=component("geometry"), response=component("response"),
            psf=component("psf"), noise=component("noise"), timing=component("timing"),
        )


@dataclass(frozen=True)
class ROI:
    """Fixed ROI support and scoring window. Window coordinates are ROI-local xyxy."""

    origin_xy: tuple[int, int]
    size_wh: tuple[int, int]
    full_image_size_wh: tuple[int, int]
    scoring_window_xyxy: tuple[int, int, int, int]
    support_padding_ltrb: tuple[int, int, int, int] = (0, 0, 0, 0)

    def __post_init__(self):
        if len(self.origin_xy) != 2 or any(isinstance(v, bool) or int(v) != v for v in self.origin_xy):
            raise ValueError("ROI origin must be integer full-image (x,y)")
        if len(self.size_wh) != 2 or any(isinstance(v, bool) or int(v) != v or int(v) <= 0 for v in self.size_wh):
            raise ValueError("ROI size must be positive integer (width,height)")
        if len(self.full_image_size_wh) != 2 or any(
            isinstance(v, bool) or int(v) != v or int(v) <= 0 for v in self.full_image_size_wh
        ):
            raise ValueError("full image size must be positive integer (width,height)")
        x, y = map(int, self.origin_xy)
        width, height = map(int, self.size_wh)
        full_width, full_height = map(int, self.full_image_size_wh)
        if x >= full_width or y >= full_height or x + width <= 0 or y + height <= 0:
            raise ValueError("ROI support must overlap the full image")
        if len(self.scoring_window_xyxy) != 4:
            raise ValueError("scoring window must be (x0,y0,x1,y1)")
        if any(isinstance(v, bool) or int(v) != v for v in self.scoring_window_xyxy):
            raise ValueError("scoring window coordinates must be integers")
        x0, y0, x1, y1 = map(int, self.scoring_window_xyxy)
        width, height = map(int, self.size_wh)
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise ValueError("scoring window must be a non-empty window inside the ROI")
        if len(self.support_padding_ltrb) != 4:
            raise ValueError("support padding must be (left,top,right,bottom)")
        if any(isinstance(v, bool) or int(v) != v for v in self.support_padding_ltrb):
            raise ValueError("support padding must use integer pixels")
        left, top, right, bottom = map(int, self.support_padding_ltrb)
        if min(left, top, right, bottom) < 0:
            raise ValueError("support padding must be non-negative")
        if x0 < left or y0 < top or width - x1 < right or height - y1 < bottom:
            raise ValueError("ROI does not contain its declared support padding")


@dataclass(frozen=True)
class CandidateSeed:
    """Existing candidate detector output reduced to a single-detection seed."""

    center_xy: tuple[float, float]
    extent_xy: tuple[float, float] | None = None
    score: float | None = None
    polarity: int | None = None
    orientation_radians: float | None = None
    source_id: str = ""

    def __post_init__(self):
        object.__setattr__(self, "center_xy", _finite_pair(self.center_xy, "candidate center"))
        if self.extent_xy is not None:
            extent = _finite_pair(self.extent_xy, "candidate extent")
            if min(extent) <= 0:
                raise ValueError("candidate extents must be positive")
            object.__setattr__(self, "extent_xy", extent)
        if self.score is not None and not math.isfinite(self.score):
            raise ValueError("candidate score must be finite")
        if self.polarity not in (None, -1, 1):
            raise ValueError("candidate polarity must be -1, +1, or unavailable")
        if self.orientation_radians is not None and not math.isfinite(self.orientation_radians):
            raise ValueError("candidate orientation must be finite radians")


def candidate_seed_from_signed_proposal(proposal, *, polarity: int | None = None,
                                        source_id: str = "drill-signed") -> CandidateSeed:
    """Adapt ``[cx,cy,width,height,area,score]`` from the existing Python proposal path."""
    values = tuple(float(value) for value in proposal)
    if len(values) < 6:
        raise ValueError("signed proposal must contain center, extent, area, and score")
    cx, cy, width, height, _, score = values[:6]
    return CandidateSeed((cx, cy), (width, height), score, polarity,
                         orientation_radians=None, source_id=source_id)


def candidate_seed_from_cpp_fields(center_x: float, center_y: float, diameter: float,
                                   major_diameter: float, angle_radians: float, score: float,
                                   polarity: int = 0, source_id: str = "cpp-candidate") -> CandidateSeed:
    """Adapt one C++ ``Candidate`` record without dropping its oriented extent."""
    return CandidateSeed(
        (center_x, center_y), (major_diameter, diameter), score,
        None if polarity == 0 else polarity, angle_radians, source_id,
    )


@dataclass(frozen=True)
class FrameMetadata:
    """Measured timing only. Missing timestamps and row timing stay unavailable."""

    timestamp_seconds: float | None = None
    timestamp_reference: str | None = None
    exposure_duration_seconds: float | None = None
    row_readout_seconds: float | None = None
    provenance: str = "unavailable"

    def __post_init__(self):
        for name in ("timestamp_seconds", "exposure_duration_seconds", "row_readout_seconds"):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or (name != "timestamp_seconds" and value < 0)):
                raise ValueError(f"{name} must be finite and non-negative when present")
        if self.timestamp_seconds is not None and not self.timestamp_reference:
            raise ValueError("timestamp_reference is required when a timestamp is supplied")
        if not self.provenance:
            raise ValueError("frame metadata provenance must be explicit")


@dataclass(frozen=True)
class ObservationPolicy:
    """Explicit, stable policy identifiers for fixed support and exceptional pixels."""

    valid_mask_policy_id: str
    saturated_pixel_policy: Literal["exclude", "censored-likelihood", "include", "unavailable"]
    occluded_pixel_policy: Literal["exclude", "model-separately", "unavailable"]
    background_border_policy: Literal[
        "already-processed-observed", "known-latent-reference", "unavailable"
    ]
    provenance: str

    def __post_init__(self):
        if not self.valid_mask_policy_id or not self.provenance:
            raise ValueError("mask policy ID and provenance are required")
        if self.saturated_pixel_policy not in {"exclude", "censored-likelihood", "include", "unavailable"}:
            raise ValueError("unsupported saturated-pixel policy")
        if self.occluded_pixel_policy not in {"exclude", "model-separately", "unavailable"}:
            raise ValueError("unsupported occluded-pixel policy")
        if self.background_border_policy not in {
            "already-processed-observed", "known-latent-reference", "unavailable"
        }:
            raise ValueError("unsupported background border policy")


@dataclass(frozen=True)
class DetectionInput:
    """One existing detection plus its observed patch, background peak and GGD maps."""

    observed_code: np.ndarray
    background_location_code: np.ndarray
    residual_location_code: np.ndarray
    residual_alpha_code: np.ndarray
    residual_beta: np.ndarray
    valid_mask: np.ndarray
    roi: ROI
    image_domain: ImageDomain
    capture_profile_id: str
    candidate: CandidateSeed
    observation_policy: ObservationPolicy
    background_count: np.ndarray | None = None
    frame_metadata: FrameMetadata = FrameMetadata()
    initial_radius_px: float | None = None
    initial_exposure_displacement_xy: tuple[float, float] | None = None

    def __post_init__(self):
        if self.image_domain not in {"native", "rectified"}:
            raise ValueError("image_domain must be native or rectified")
        if not self.capture_profile_id:
            raise ValueError("capture_profile_id is required")
        width, height = self.roi.size_wh
        shape = (height, width)
        arrays = {}
        for name in (
            "observed_code", "background_location_code", "residual_location_code",
            "residual_alpha_code", "residual_beta", "valid_mask",
        ):
            array = np.asarray(getattr(self, name))
            if array.shape != shape:
                raise ValueError(f"{name} shape {array.shape} does not match ROI [y,x] shape {shape}")
            arrays[name] = array
        if arrays["valid_mask"].dtype != np.bool_:
            raise ValueError("valid_mask must be boolean")
        valid = arrays["valid_mask"]
        if not valid.any():
            raise ValueError("valid_mask must include at least one pixel")
        origin_x, origin_y = self.roi.origin_xy
        full_width, full_height = self.roi.full_image_size_wh
        local_y, local_x = np.indices(shape)
        inside_full_image = (
            (local_x + origin_x >= 0) & (local_x + origin_x < full_width)
            & (local_y + origin_y >= 0) & (local_y + origin_y < full_height)
        )
        if np.any(valid & ~inside_full_image):
            raise ValueError("pixels outside the full image must be invalid in valid_mask")
        for name in ("observed_code", "background_location_code"):
            value = arrays[name][valid]
            if not np.isfinite(value).all() or np.any((value < 0) | (value > 1)):
                raise ValueError(f"{name} must be finite normalized code values in [0,1] on valid pixels")
        residual_location = arrays["residual_location_code"][valid]
        if not np.isfinite(residual_location).all() or np.any((residual_location < -1) | (residual_location > 1)):
            raise ValueError("residual_location_code must be a finite signed normalized code offset in [-1,1]")
        for name in ("residual_alpha_code", "residual_beta"):
            value = arrays[name][valid]
            if not np.isfinite(value).all() or np.any(value <= 0):
                raise ValueError(f"{name} must be positive and finite on valid pixels")
        if self.background_count is not None:
            count = np.asarray(self.background_count)
            if count.shape != shape:
                raise ValueError("background_count shape must match the ROI")
            values = count[valid]
            if not np.isfinite(values).all() or np.any(values < 0):
                raise ValueError("background_count must be finite and non-negative on valid pixels")
        if self.initial_radius_px is not None and (
            not math.isfinite(self.initial_radius_px) or self.initial_radius_px <= 0
        ):
            raise ValueError("initial_radius_px must be positive and finite")
        if self.initial_exposure_displacement_xy is not None:
            object.__setattr__(self, "initial_exposure_displacement_xy",
                               _finite_pair(self.initial_exposure_displacement_xy, "exposure displacement"))

    def to_dict(self) -> dict[str, Any]:
        """JSON fixture encoding; production callers should pass arrays in memory."""
        return {
            "schema": INPUT_SCHEMA,
            "observedCode": np.asarray(self.observed_code).tolist(),
            "backgroundLocationCode": np.asarray(self.background_location_code).tolist(),
            "residualLocationCode": np.asarray(self.residual_location_code).tolist(),
            "residualAlphaCode": np.asarray(self.residual_alpha_code).tolist(),
            "residualBeta": np.asarray(self.residual_beta).tolist(),
            "backgroundCount": None if self.background_count is None else np.asarray(self.background_count).tolist(),
            "validMask": np.asarray(self.valid_mask).tolist(),
            "roi": {
                "originXY": list(self.roi.origin_xy), "sizeWH": list(self.roi.size_wh),
                "fullImageSizeWH": list(self.roi.full_image_size_wh),
                "scoringWindowXYXY": list(self.roi.scoring_window_xyxy),
                "supportPaddingLTRB": list(self.roi.support_padding_ltrb),
            },
            "imageDomain": self.image_domain,
            "captureProfileId": self.capture_profile_id,
            "observationPolicy": {
                "validMaskPolicyId": self.observation_policy.valid_mask_policy_id,
                "saturatedPixelPolicy": self.observation_policy.saturated_pixel_policy,
                "occludedPixelPolicy": self.observation_policy.occluded_pixel_policy,
                "backgroundBorderPolicy": self.observation_policy.background_border_policy,
                "provenance": self.observation_policy.provenance,
            },
            "candidate": {
                "centerXY": list(self.candidate.center_xy),
                "extentXY": None if self.candidate.extent_xy is None else list(self.candidate.extent_xy),
                "score": self.candidate.score,
                "polarity": self.candidate.polarity,
                "orientationRadians": self.candidate.orientation_radians,
                "sourceId": self.candidate.source_id,
            },
            "frameMetadata": {
                "timestampSeconds": self.frame_metadata.timestamp_seconds,
                "timestampReference": self.frame_metadata.timestamp_reference,
                "exposureDurationSeconds": self.frame_metadata.exposure_duration_seconds,
                "rowReadoutSeconds": self.frame_metadata.row_readout_seconds,
                "provenance": self.frame_metadata.provenance,
            },
            "initialRadiusPx": self.initial_radius_px,
            "initialExposureDisplacementXY": self.initial_exposure_displacement_xy,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DetectionInput":
        if data.get("schema") != INPUT_SCHEMA:
            raise ValueError("unsupported detection input schema")
        roi = data["roi"]
        candidate = data["candidate"]
        timing = data.get("frameMetadata") or {}
        observation_policy = data["observationPolicy"]
        return cls(
            observed_code=np.asarray(data["observedCode"], dtype=np.float64),
            background_location_code=np.asarray(data["backgroundLocationCode"], dtype=np.float64),
            residual_location_code=np.asarray(data["residualLocationCode"], dtype=np.float64),
            residual_alpha_code=np.asarray(data["residualAlphaCode"], dtype=np.float64),
            residual_beta=np.asarray(data["residualBeta"], dtype=np.float64),
            background_count=None if data.get("backgroundCount") is None else np.asarray(data["backgroundCount"]),
            valid_mask=np.asarray(data["validMask"]),
            roi=ROI(tuple(roi["originXY"]), tuple(roi["sizeWH"]),
                    tuple(roi["fullImageSizeWH"]), tuple(roi["scoringWindowXYXY"]),
                    tuple(roi["supportPaddingLTRB"])),
            image_domain=data["imageDomain"], capture_profile_id=data["captureProfileId"],
            observation_policy=ObservationPolicy(
                observation_policy["validMaskPolicyId"],
                observation_policy["saturatedPixelPolicy"],
                observation_policy["occludedPixelPolicy"],
                observation_policy["backgroundBorderPolicy"],
                observation_policy["provenance"],
            ),
            candidate=CandidateSeed(
                tuple(candidate["centerXY"]),
                None if candidate.get("extentXY") is None else tuple(candidate["extentXY"]),
                candidate.get("score"), candidate.get("polarity"),
                candidate.get("orientationRadians"), candidate.get("sourceId", ""),
            ),
            frame_metadata=FrameMetadata(
                timing.get("timestampSeconds"), timing.get("timestampReference"),
                timing.get("exposureDurationSeconds"), timing.get("rowReadoutSeconds"),
                timing.get("provenance", "unavailable"),
            ),
            initial_radius_px=data.get("initialRadiusPx"),
            initial_exposure_displacement_xy=data.get("initialExposureDisplacementXY"),
        )


@dataclass(frozen=True)
class ModelSpec:
    """Composable stable IDs; implementations are injected by component registries."""

    model_id: str
    geometry_id: str
    basis_id: str
    exposure_id: str
    psf_id: str
    compositor_id: str
    response_id: str
    likelihood_id: str
    parameter_layout_version: str = "parameters/v1"
    prior_ids: tuple[str, ...] = ()
    options: tuple[tuple[str, str | int | float | bool], ...] = ()

    def __post_init__(self):
        keys = [key for key, _ in self.options]
        if len(set(keys)) != len(keys) or any(not key for key in keys):
            raise ValueError("model options must have unique non-empty keys")
        if any(isinstance(value, float) and not math.isfinite(value) for _, value in self.options):
            raise ValueError("numeric model options must be finite")


@dataclass(frozen=True)
class ComponentDescriptor:
    component_id: str
    includes_temporal_blur: bool = False


class ModelRegistry:
    """A shared composition registry; new alternatives register by stable ID."""

    _FIELDS = ("geometry_id", "basis_id", "exposure_id", "psf_id",
               "compositor_id", "response_id", "likelihood_id")

    def __init__(self):
        self._components: dict[str, dict[str, ComponentDescriptor]] = {field: {} for field in self._FIELDS}
        self._models: dict[str, ModelSpec] = {}

    def register_component(self, field: str, descriptor: ComponentDescriptor) -> None:
        if field not in self._components:
            raise ValueError(f"unknown model component field: {field}")
        if not descriptor.component_id:
            raise ValueError("component id is required")
        entries = self._components[field]
        if descriptor.component_id in entries:
            raise ValueError(f"duplicate {field} component: {descriptor.component_id}")
        entries[descriptor.component_id] = descriptor

    def register(self, model: ModelSpec) -> None:
        if not model.model_id or not model.parameter_layout_version:
            raise ValueError("model id and parameter layout version are required")
        if model.model_id in self._models:
            raise ValueError(f"duplicate model id: {model.model_id}")
        chosen = {}
        for field in self._FIELDS:
            component_id = getattr(model, field)
            descriptor = self._components[field].get(component_id)
            if descriptor is None:
                raise ValueError(f"unregistered {field} component: {component_id}")
            chosen[field] = descriptor
        if chosen["geometry_id"].includes_temporal_blur and model.exposure_id != "none":
            raise ValueError("effective-blur geometry cannot be combined with explicit exposure blur")
        if model.exposure_id != "none" and model.geometry_id == "effective-affine-disk":
            raise ValueError("effective-affine geometry and explicit exposure would count blur twice")
        self._models[model.model_id] = model

    def get(self, model_id: str) -> ModelSpec:
        try:
            return self._models[model_id]
        except KeyError as error:
            raise KeyError(f"unknown photometric model id: {model_id}") from error

    def model_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._models))


def default_model_registry() -> ModelRegistry:
    registry = ModelRegistry()
    components = {
        "geometry_id": (ComponentDescriptor("circle"),
                        ComponentDescriptor("effective-affine-disk", includes_temporal_blur=True),
                        ComponentDescriptor("perspective-sphere")),
        "basis_id": tuple(ComponentDescriptor(f"sh{order}") for order in range(3)),
        "exposure_id": tuple(ComponentDescriptor(value) for value in (
            "none", "uniform-line-exact", "uniform-line-gaussian")),
        "psf_id": tuple(ComponentDescriptor(value) for value in (
            "identity", "fixed-gaussian-isotropic", "fixed-gaussian-anisotropic")),
        "compositor_id": tuple(ComponentDescriptor(value) for value in (
            "locally-constant-observed-background", "reference-sharp-background")),
        "response_id": tuple(ComponentDescriptor(value) for value in (
            "identity", "power-offset", "lut")),
        "likelihood_id": tuple(ComponentDescriptor(value) for value in (
            "fixed-gaussian", "background-ggd", "coverage-aware-ggd", "conditional-ggd")),
    }
    for field, descriptors in components.items():
        for descriptor in descriptors:
            registry.register_component(field, descriptor)
    registry.register(ModelSpec(
        "B0", "circle", "sh0", "none", "identity",
        "locally-constant-observed-background", "identity", "fixed-gaussian",
    ))
    registry.register(ModelSpec(
        "B1", "circle", "sh1", "uniform-line-exact", "identity",
        "locally-constant-observed-background", "identity", "fixed-gaussian",
    ))
    return registry


def appearance_basis_values(normal_xyz, basis_id: str, coverage: float = 1.0) -> tuple[float, ...]:
    """Return the versioned, unnormalized SH basis multiplied by coverage.

    Local view axes are x right, y down, z toward camera. This convention is
    intentionally not presented as a world-frame handedness guarantee.
    """
    if basis_id not in SH_BASIS_IDS:
        raise ValueError(f"unknown appearance basis: {basis_id}")
    nx, ny, nz = _finite_triple(normal_xyz, "normal")
    if not math.isfinite(coverage) or not 0 <= coverage <= 1:
        raise ValueError("coverage must be finite in [0,1]")
    normal_length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if not math.isclose(normal_length, 1.0, rel_tol=1e-5, abs_tol=1e-5):
        raise ValueError("surface normal must be unit length")
    values = (1.0, nx, ny, nz, nx * ny, nx * nz, ny * nz,
              nx * nx - ny * ny, 3 * nz * nz - 1)
    return tuple(float(coverage * value) for value in values[:len(SH_BASIS_IDS[basis_id])])


@dataclass(frozen=True)
class ShapeSummary:
    """The symmetric matrix S=A*A^T in squared pixels for a unit-disk map A."""

    matrix_px2: tuple[tuple[float, float], tuple[float, float]]

    def __post_init__(self):
        matrix = np.asarray(self.matrix_px2, dtype=float)
        if matrix.shape != (2, 2) or not np.isfinite(matrix).all():
            raise ValueError("apparent shape matrix must be finite 2x2")
        if not np.allclose(matrix, matrix.T, atol=1e-10, rtol=0):
            raise ValueError("apparent shape matrix must be symmetric")
        if np.linalg.eigvalsh(matrix).min() <= 0:
            raise ValueError("apparent shape matrix must be positive definite")

    @property
    def area_equivalent_radius_px(self) -> float:
        matrix = np.asarray(self.matrix_px2, dtype=float)
        return float(np.linalg.det(matrix) ** 0.25)

    @property
    def semi_axes_px(self) -> tuple[float, float]:
        values = np.linalg.eigvalsh(np.asarray(self.matrix_px2, dtype=float))
        return tuple(float(value) for value in np.sqrt(values[::-1]))


@dataclass(frozen=True)
class GeometryEvaluation:
    """Coverage and view-convention surface sample for one image location."""

    coverage: float
    normal_xyz: tuple[float, float, float]
    basis_values: tuple[float, ...]

    def __post_init__(self):
        normal = tuple(float(value) for value in self.normal_xyz)
        bases = tuple(float(value) for value in self.basis_values)
        if not math.isfinite(self.coverage) or not 0 <= self.coverage <= 1:
            raise ValueError("geometry coverage must be finite in [0,1]")
        if len(normal) != 3 or not all(math.isfinite(value) for value in normal):
            raise ValueError("normal must be finite (nx,ny,nz)")
        if not all(math.isfinite(value) for value in bases):
            raise ValueError("appearance basis values must be finite")
        if bases and not math.isclose(bases[0], self.coverage, rel_tol=0, abs_tol=1e-8):
            raise ValueError("the first appearance basis value must equal fractional coverage")
        object.__setattr__(self, "normal_xyz", normal)
        object.__setattr__(self, "basis_values", bases)


@dataclass(frozen=True)
class ExposureSamples:
    """Exposure-phase samples and normalized weights, optionally mapped to seconds."""

    phase_fractions: tuple[float, ...]
    weights: tuple[float, ...]
    time_offsets_seconds: tuple[float, ...] | None = None

    def __post_init__(self):
        phases = tuple(float(value) for value in self.phase_fractions)
        weights = tuple(float(value) for value in self.weights)
        if not phases or len(phases) != len(weights):
            raise ValueError("exposure samples need matching non-empty phase and weight arrays")
        if not all(math.isfinite(value) for value in phases + weights):
            raise ValueError("exposure samples must be finite")
        if any(value < -0.5 or value > 0.5 for value in phases):
            raise ValueError("exposure phase fractions must lie in [-0.5,0.5]")
        if len(phases) > 1 and any(right <= left for left, right in zip(phases, phases[1:])):
            raise ValueError("exposure phase fractions must increase")
        if any(value < 0 for value in weights) or not math.isclose(sum(weights), 1.0, abs_tol=1e-8):
            raise ValueError("exposure sample weights must be non-negative and sum to one")
        if self.time_offsets_seconds is not None:
            times = tuple(float(value) for value in self.time_offsets_seconds)
            if len(times) != len(phases) or not all(math.isfinite(value) for value in times):
                raise ValueError("absolute exposure times must match phases and be finite")
            if len(times) > 1 and any(right <= left for left, right in zip(times, times[1:])):
                raise ValueError("absolute exposure times must increase")
            object.__setattr__(self, "time_offsets_seconds", times)
        object.__setattr__(self, "phase_fractions", phases)
        object.__setattr__(self, "weights", weights)


@dataclass(frozen=True)
class NoiseParameters:
    """Conditional residual GGD parameters, separate from background peak."""

    residual_location_code: np.ndarray
    residual_alpha_code: np.ndarray
    residual_beta: np.ndarray
    fallback: str = "none"

    def __post_init__(self):
        location = np.asarray(self.residual_location_code, dtype=np.float64)
        alpha = np.asarray(self.residual_alpha_code, dtype=np.float64)
        beta = np.asarray(self.residual_beta, dtype=np.float64)
        if location.shape != alpha.shape or location.shape != beta.shape:
            raise ValueError("conditional GGD parameter maps must have matching shapes")
        if not (np.isfinite(location).all() and np.isfinite(alpha).all() and np.isfinite(beta).all()):
            raise ValueError("conditional GGD parameter maps must be finite")
        if np.any((location < -1) | (location > 1)) or np.any(alpha <= 0) or np.any(beta <= 0):
            raise ValueError("conditional GGD location must be signed normalized code; scale and shape positive")
        if not self.fallback:
            raise ValueError("noise fallback status must be explicit")
        object.__setattr__(self, "residual_location_code", location)
        object.__setattr__(self, "residual_alpha_code", alpha)
        object.__setattr__(self, "residual_beta", beta)


def normalize_ggd_code_units(residual_location, alpha, beta, *, source_code_max: float = 255.0,
                             fallback: str = "none") -> NoiseParameters:
    """Normalize GGD location/scale; beta is dimensionless and stays unchanged."""
    if not math.isfinite(source_code_max) or source_code_max <= 0:
        raise ValueError("source_code_max must be positive and finite")
    location = np.asarray(residual_location, dtype=np.float64)
    scale = np.asarray(alpha, dtype=np.float64)
    shape = np.asarray(beta, dtype=np.float64)
    return NoiseParameters(location / source_code_max, scale / source_code_max, shape, fallback)


@dataclass(frozen=True)
class RenderOutput:
    """Predictions in relative linear light and normalized code-value units."""

    predicted_linear: np.ndarray
    predicted_code: np.ndarray
    effective_coverage: np.ndarray
    # Foreground radiance / basis coefficients are relative linear-light units.
    foreground_linear: np.ndarray
    basis_images: Mapping[str, np.ndarray]
    status: str = "ok"


@dataclass(frozen=True)
class LikelihoodOutput:
    nll: float
    data_nll: float
    observation_location_code: np.ndarray
    residual_alpha_code: np.ndarray
    residual_beta: np.ndarray
    per_pixel_nll: np.ndarray | None = None
    diagnostics: Mapping[str, Any] | None = None

    def __post_init__(self):
        if not math.isfinite(self.nll) or not math.isfinite(self.data_nll):
            raise ValueError("likelihood objective values must be finite")


@dataclass(frozen=True)
class ParameterValue:
    name: str
    value: float
    unit: str
    lower_bound: float | None = None
    upper_bound: float | None = None

    def __post_init__(self):
        if not self.name or not self.unit or not math.isfinite(self.value):
            raise ValueError("parameter name, unit, and finite value are required")
        if self.lower_bound is not None and not math.isfinite(self.lower_bound):
            raise ValueError("parameter lower bound must be finite")
        if self.upper_bound is not None and not math.isfinite(self.upper_bound):
            raise ValueError("parameter upper bound must be finite")
        if (self.lower_bound is not None and self.upper_bound is not None
                and self.lower_bound > self.upper_bound):
            raise ValueError("parameter lower bound must not exceed its upper bound")
        if self.lower_bound is not None and self.value < self.lower_bound:
            raise ValueError(f"parameter {self.name} is below its lower bound")
        if self.upper_bound is not None and self.value > self.upper_bound:
            raise ValueError(f"parameter {self.name} exceeds its upper bound")


@dataclass(frozen=True)
class ParamState:
    model_id: str
    parameter_layout_version: str
    values: tuple[ParameterValue, ...]

    def __post_init__(self):
        names = [value.name for value in self.values]
        if not self.model_id or not self.parameter_layout_version or len(set(names)) != len(names):
            raise ValueError("parameter state needs model/layout IDs and unique parameter names")


@dataclass(frozen=True)
class FitUncertainty:
    geometry_covariance: tuple[tuple[float, ...], ...] | None = None
    rank: int | None = None
    condition_number: float | None = None
    weak_directions: tuple[str, ...] = ()

    def __post_init__(self):
        if self.rank is not None and self.rank < 0:
            raise ValueError("uncertainty rank must be non-negative")
        if self.condition_number is not None and (
            not math.isfinite(self.condition_number) or self.condition_number < 0
        ):
            raise ValueError("condition number must be finite and non-negative")
        if self.geometry_covariance is not None:
            covariance = np.asarray(self.geometry_covariance, dtype=float)
            if covariance.ndim != 2 or covariance.shape[0] != covariance.shape[1] or not np.isfinite(covariance).all():
                raise ValueError("geometry covariance must be finite and square")


@dataclass(frozen=True)
class DetectionResult:
    """Versioned refined detection with apparent (not physical) silhouette shape."""

    center_xy: tuple[float, float]
    center_time_convention: str
    apparent_shape: ShapeSummary
    model_id: str
    camera_profile_id: str
    basis_id: str
    parameters: tuple[ParameterValue, ...]
    objective_components: Mapping[str, float]
    background_only_nll: float
    ball_data_nll: float
    likelihood_improvement: float
    uncertainty: FitUncertainty
    exposure_displacement_xy: tuple[float, float] | None = None
    exposure_displacement_sign_status: str = "unavailable"
    appearance_coefficients: tuple[float, ...] = ()
    priors: Mapping[str, float] | None = None
    fit_diagnostics: Mapping[str, Any] | None = None
    quality_flags: tuple[str, ...] = ()
    calibration_fallback_flags: tuple[str, ...] = ()
    original_patch_reference: str | None = None
    local_information: Mapping[str, Any] | None = None
    result_schema: str = RESULT_SCHEMA

    def __post_init__(self):
        object.__setattr__(self, "center_xy", _finite_pair(self.center_xy, "result center"))
        if not self.center_time_convention or not self.model_id or not self.camera_profile_id or not self.basis_id:
            raise ValueError("result time convention and model/profile/basis IDs are required")
        if not all(math.isfinite(value) for value in (
            self.background_only_nll, self.ball_data_nll, self.likelihood_improvement,
        )):
            raise ValueError("result objective values must be finite")
        if self.exposure_displacement_xy is not None:
            object.__setattr__(self, "exposure_displacement_xy",
                               _finite_pair(self.exposure_displacement_xy, "exposure displacement"))
        if self.exposure_displacement_sign_status not in {"unavailable", "ambiguous", "resolved", "zero"}:
            raise ValueError("unknown exposure displacement sign status")
        if not all(math.isfinite(value) for value in self.appearance_coefficients):
            raise ValueError("appearance coefficients must be finite")
        if not all(math.isfinite(value) for value in self.objective_components.values()):
            raise ValueError("objective components must be finite")

    @property
    def area_equivalent_radius_px(self) -> float:
        return self.apparent_shape.area_equivalent_radius_px

    @property
    def semi_axes_px(self) -> tuple[float, float]:
        return self.apparent_shape.semi_axes_px

    def to_dict(self) -> dict[str, Any]:
        """Versioned result serialization; diagnostic mappings must be JSON-ready."""
        return {
            "schema": self.result_schema,
            "centerXY": list(self.center_xy),
            "centerTimeConvention": self.center_time_convention,
            "apparentShapeMatrixPx2": [list(row) for row in self.apparent_shape.matrix_px2],
            "areaEquivalentRadiusPx": self.area_equivalent_radius_px,
            "semiAxesPx": list(self.semi_axes_px),
            "exposureDisplacementXY": None if self.exposure_displacement_xy is None else list(self.exposure_displacement_xy),
            "exposureDisplacementSignStatus": self.exposure_displacement_sign_status,
            "basisId": self.basis_id,
            "appearanceCoefficients": list(self.appearance_coefficients),
            "parameters": [
                {"name": item.name, "value": item.value, "unit": item.unit,
                 "lowerBound": item.lower_bound, "upperBound": item.upper_bound}
                for item in self.parameters
            ],
            "objectiveComponents": dict(self.objective_components),
            "backgroundOnlyNll": self.background_only_nll,
            "ballDataNll": self.ball_data_nll,
            "likelihoodImprovement": self.likelihood_improvement,
            "priors": None if self.priors is None else dict(self.priors),
            "fitDiagnostics": self.fit_diagnostics,
            "uncertainty": {
                "geometryCovariance": self.uncertainty.geometry_covariance,
                "rank": self.uncertainty.rank,
                "conditionNumber": self.uncertainty.condition_number,
                "weakDirections": list(self.uncertainty.weak_directions),
            },
            "qualityFlags": list(self.quality_flags),
            "calibrationFallbackFlags": list(self.calibration_fallback_flags),
            "originalPatchReference": self.original_patch_reference,
            "localInformation": self.local_information,
            "modelId": self.model_id,
            "cameraProfileId": self.camera_profile_id,
        }


@runtime_checkable
class GeometryProvider(Protocol):
    geometry_id: str

    def evaluate_canonical(self, point_xy: np.ndarray, exposure_phase_fraction: float,
                           time_offset_seconds: float | None,
                           state: Mapping[str, float]) -> GeometryEvaluation: ...


@runtime_checkable
class ResponseProvider(Protocol):
    response_id: str

    def encode(self, relative_linear: np.ndarray) -> np.ndarray: ...
    def decode(self, code: np.ndarray) -> np.ndarray: ...


@runtime_checkable
class NoiseProvider(Protocol):
    noise_id: str

    def evaluate(self, predicted_code: np.ndarray, gradient_x: np.ndarray,
                 gradient_y: np.ndarray) -> NoiseParameters: ...


@runtime_checkable
class PSFProvider(Protocol):
    psf_id: str

    def apply_to_foreground(self, foreground: np.ndarray, image_origin_xy: tuple[int, int],
                            image_domain: ImageDomain) -> np.ndarray: ...


@runtime_checkable
class TimingProvider(Protocol):
    timing_id: str

    def time_offset_for_row(self, frame: FrameMetadata, full_image_y: float) -> float | None: ...


@runtime_checkable
class ExposureProvider(Protocol):
    exposure_id: str

    def samples(self, frame: FrameMetadata) -> ExposureSamples | None: ...


@runtime_checkable
class Renderer(Protocol):
    def render(self, data: DetectionInput, profile: CameraProfile, model: ModelSpec,
               state: ParamState) -> RenderOutput: ...


@runtime_checkable
class Likelihood(Protocol):
    likelihood_id: str

    def evaluate(self, data: DetectionInput, render: RenderOutput,
                 profile: CameraProfile) -> LikelihoodOutput: ...


@runtime_checkable
class Refiner(Protocol):
    def refine(self, data: DetectionInput, profile: CameraProfile, model: ModelSpec,
               options: Mapping[str, Any] | None = None) -> DetectionResult: ...


def validate_profile_binding(data: DetectionInput, profile: CameraProfile) -> None:
    """Reject wrong capture profile/domain instead of silently mixing pipelines."""
    if data.capture_profile_id != profile.profile_id:
        raise ValueError(f"input profile {data.capture_profile_id!r} does not match {profile.profile_id!r}")
    if data.image_domain != profile.image_encoding.domain:
        raise ValueError("detection and camera profile image domains differ")


def load_synthetic_fixture(path: str | Path) -> tuple[CameraProfile, DetectionInput, Mapping[str, Any]]:
    payload = json.loads(Path(path).read_text())
    if payload.get("schema") != FIXTURE_SCHEMA:
        raise ValueError("unsupported synthetic fixture schema")
    profile = CameraProfile.from_dict(payload["cameraProfile"])
    data = DetectionInput.from_dict(payload["detectionInput"])
    validate_profile_binding(data, profile)
    return profile, data, payload["truth"]
