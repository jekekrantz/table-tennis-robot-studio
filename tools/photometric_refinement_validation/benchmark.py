"""Seeded synthetic suites, shared-contract adaptation, and benchmark reports."""
from __future__ import annotations

import csv
import importlib
import json
import math
import statistics
import time
import tracemalloc
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .truth import FixtureSpec, SyntheticFixture, make_fixture


BENCHMARK_SCHEMA = "photometric-refinement-benchmark-v1"
SPLIT_MANIFEST = {
    "schemaVersion": "photometric-seed-split-v1",
    "splitId": "photometric-refinement-fixed-split-v1",
    "developmentSeeds": [51031, 51047, 51059],
    "heldOutSeeds": [91009, 91027, 91039],
    "policy": "Held-out seeds are reserved for final model selection and must not tune model or thresholds.",
}

MODEL_PRESETS: dict[str, dict[str, Any]] = {
    "B0": {"geometryId": "circle", "exposureId": "none", "basisId": "SH0"},
    "B1": {"geometryId": "circle", "exposureId": "uniform-line", "basisId": "SH1"},
    "B2": {"geometryId": "affine-effective", "exposureId": "none", "basisId": "SH1"},
    "B3": {"geometryId": "circle", "exposureId": "moment-matched-gaussian", "basisId": "SH1"},
    "B4": {"geometryId": "affine-physical", "exposureId": "uniform-line", "basisId": "SH1"},
    "B5": {"geometryId": "perspective-sphere", "exposureId": "uniform-line", "basisId": "SH2"},
}


def model_matrix(model_ids: list[str], psf_id: str = "gaussian-covariance",
                 compositor_id: str = "local-blurred-background-approximation",
                 response_id: str = "power-law-offset",
                 likelihood_id: str = "background-ggd") -> list[dict[str, Any]]:
    """Expand named presets without coupling the renderer, fitter, or likelihood."""
    models = []
    for model_id in model_ids:
        if model_id in MODEL_PRESETS:
            base = dict(MODEL_PRESETS[model_id])
        elif model_id == "candidate-baseline":
            base = {"geometryId": "none", "exposureId": "none", "basisId": "none"}
        else:
            raise ValueError(f"Unknown model id {model_id!r}; choose B0-B5 or candidate-baseline.")
        base.update({"modelId": model_id, "psfId": psf_id,
                     "backgroundCompositorId": compositor_id,
                     "responseId": response_id, "likelihoodId": likelihood_id,
                     "schemaVersion": "photometric-model-spec-v1",
                     "priors": {}, "options": {"benchmarkPreset": True}})
        models.append(base)
    return models


def one_factor_ablation_matrix() -> list[dict[str, Any]]:
    """Stable comparison menu; execution requires a refiner that supports IDs."""
    base = model_matrix(["B1"])[0]
    variants = [dict(base, modelId="B1-reference")]
    for key, values in (
        ("geometryId", ("circle", "affine-effective", "perspective-sphere")),
        ("exposureId", ("none", "uniform-line", "moment-matched-gaussian")),
        ("basisId", ("SH0", "SH1", "SH2")),
        ("psfId", ("identity", "gaussian-covariance")),
        ("responseId", ("identity", "power-law-offset")),
        ("backgroundCompositorId", ("local-blurred-background-approximation",
                                     "reference-sharp-background")),
        ("likelihoodId", ("fixed-gaussian", "background-ggd", "coverage-aware-ggd",
                           "conditional-noise-scene-correction")),
    ):
        for value in values:
            item = dict(base)
            item[key] = value
            item["modelId"] = f"ablate-{key}-{value}"
            item["ablationFactor"] = key
            item["ablationValue"] = value
            variants.append(item)
    # Explicit shape/motion alternatives named by the shared contract.
    shape_motion = (
        ("circle-no-motion", "circle", "none", "SH1", {}),
        ("effective-affine", "affine-effective", "none", "SH1", {}),
        ("circle-explicit-line", "circle", "uniform-line", "SH1", {}),
        ("circle-moment-matched-gaussian", "circle", "moment-matched-gaussian", "SH1", {}),
        ("affine-plus-line-strong-prior", "affine-physical", "uniform-line", "SH1",
         {"shapeMotionCoupling": "strong-prior"}),
        ("perspective-sphere-line", "perspective-sphere", "uniform-line", "SH2", {}),
    )
    for model_id, geometry, exposure, basis, priors in shape_motion:
        item = dict(base)
        item.update({"modelId": f"ablate-shape-motion-{model_id}",
                     "geometryId": geometry, "exposureId": exposure,
                     "basisId": basis, "priors": priors,
                     "ablationFactor": "shape-motion"})
        variants.append(item)
    # Solver and initialization comparisons are options, because those choices
    # belong to the refiner and must not become geometry/renderer subclasses.
    for solver_id in ("trust-region", "derivative-free", "alternating"):
        item = dict(base)
        item.update({"modelId": f"ablate-solver-{solver_id}", "solverId": solver_id,
                     "ablationFactor": "solver"})
        variants.append(item)
    for initializer, budget in (("candidate-only", 1), ("coarse-grid", 8),
                                ("multi-hypothesis", 24)):
        item = dict(base)
        item.update({"modelId": f"ablate-init-{initializer}-{budget}",
                     "initializationId": initializer,
                     "options": {"initializationBudget": budget},
                     "ablationFactor": "initialization"})
        variants.append(item)
    return variants


class Refiner(Protocol):
    def refine(self, detection_input: dict[str, Any], camera_profile: dict[str, Any],
               model_spec: dict[str, Any], options: dict[str, Any]) -> Any: ...


class CandidateBaselineRefiner:
    """Contract smoke adapter: returns the supplied candidate unchanged.

    It is not a photometric fitter and its metrics are only a candidate-seed
    baseline. The status/flags make that distinction explicit in every row.
    """

    def refine(self, detection_input: dict[str, Any], camera_profile: dict[str, Any],
               model_spec: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        radius = float(detection_input.get("candidateRadiusPx") or 0.0)
        return {
            "centerXY": list(detection_input["candidateCenterXY"]),
            "centerTimeConvention": "exposure midpoint at center row",
            "apparentShapeMatrix": [[radius * radius, 0.0], [0.0, radius * radius]],
            "areaEquivalentRadiusPx": radius,
            "semiAxesPx": [radius, radius],
            "exposureDisplacementXYPx": detection_input.get("candidateExposureDisplacementXY"),
            "fitScore": None,
            "fitSuccess": None,
            "resultStatus": "candidate-seed-baseline-not-fitted",
            "modelId": model_spec["modelId"],
            "profileId": camera_profile["profileId"],
            "fitDiagnostics": {
                "success": False,
                "reason": "mock adapter; no production refiner was loaded",
                "evaluations": 0,
                "mock": True,
            },
            "uncertainty": {"status": "unavailable", "centerCovariancePx2": None},
        }


def load_refiner(factory_spec: str | None) -> Refiner:
    """Load ``module:factory``; without it, use the explicit seed baseline."""
    if not factory_spec:
        return CandidateBaselineRefiner()
    if ":" not in factory_spec:
        raise ValueError("Refiner plugin must be written as module.path:factory_name.")
    module_name, factory_name = factory_spec.split(":", 1)
    module = importlib.import_module(module_name)
    factory = getattr(module, factory_name)
    instance = factory() if callable(factory) else factory
    if not callable(getattr(instance, "refine", None)):
        raise TypeError("Refiner plugin must expose refine(input, camera, model, options).")
    return instance


def smoke_suite() -> list[tuple[FixtureSpec, int]]:
    """Small, fixed, stratified suite spanning the requested stress families."""
    cases = [
        FixtureSpec(case_id="d04-zero-flat", diameter_px=4, displacement_px=(0.0, 0.0),
                    background_kind="flat", ball_contrast=0.36, subpixel_center_xy=(0.0, 0.0)),
        FixtureSpec(case_id="d06-halfpx-gradient", diameter_px=6, displacement_px=(0.5, 0.0),
                    background_kind="gradient", ball_contrast=-0.32, subpixel_center_xy=(0.25, -0.25)),
        FixtureSpec(case_id="d08-onepx-texture", diameter_px=8, displacement_px=(0.0, 1.0),
                    background_kind="texture", ball_contrast=0.24, response_gamma=0.82),
        FixtureSpec(case_id="d10-two-px-edge", diameter_px=10, displacement_px=(1.414, 1.414),
                    background_kind="edge", background_edge_angle_deg=42,
                    background_edge_offset_px=-0.5, ball_contrast=-0.25, response_gamma=1.18),
        FixtureSpec(case_id="d15-four-px-negative", diameter_px=15, displacement_px=(4.0, 0.0),
                    background_kind="gradient", ball_contrast=-0.30),
        FixtureSpec(case_id="d20-eight-px-positive", diameter_px=20, displacement_px=(0.0, 8.0),
                    background_kind="edge", background_edge_angle_deg=90,
                    ball_contrast=0.27, psf_covariance_px2=((1.21, 0.0), (0.0, 0.64))),
        FixtureSpec(case_id="d08-sixteen-px-motion", diameter_px=8, displacement_px=(12.0, 10.583005),
                    exposure_samples=13, background_kind="edge", background_edge_angle_deg=25,
                    ball_contrast=0.20, candidate_blur_px=(1.0, 0.0)),
        FixtureSpec(case_id="d20-twentyfour-px-motion", diameter_px=20, displacement_px=(0.0, 24.0),
                    exposure_samples=17, background_kind="gradient", ball_contrast=-0.24,
                    response_gamma=0.9),
        FixtureSpec(case_id="affine-sh2-occluded", diameter_px=10, displacement_px=(3.0, -2.0),
                    shape_aspect_ratio=1.22, shape_angle_deg=31, appearance_order=2,
                    occlusion_fraction=0.18, background_kind="texture", ball_contrast=0.25),
        FixtureSpec(case_id="near-zero-contrast", diameter_px=8, ball_contrast=0.006,
                    background_kind="edge", background_edge_angle_deg=117,
                    displacement_px=(2.0, 0.0), noise_family="heteroscedastic"),
        FixtureSpec(case_id="noise-outliers-response", diameter_px=6, displacement_px=(0.0, 4.0),
                    ball_contrast=-0.26, response_gamma=1.2, noise_family="heteroscedastic",
                    outlier_probability=0.006, correlated_brightness_std_code=0.003,
                    codec_block_std_code=0.001),
        FixtureSpec(case_id="missing-calibration", diameter_px=10, displacement_px=(5.0, 0.0),
                    background_kind="gradient", calibration_available=False),
        FixtureSpec(case_id="hard-negative-edge", diameter_px=8, ball_present=False,
                    displacement_px=(0.0, 0.0), background_kind="edge",
                    background_edge_angle_deg=55, ball_contrast=-0.25),
        FixtureSpec(case_id="hard-negative-texture", diameter_px=15, ball_present=False,
                    displacement_px=(0.0, 0.0), background_kind="texture",
                    noise_family="heteroscedastic", outlier_probability=0.001),
        FixtureSpec(case_id="roi-border-support", diameter_px=6,
                    center_offset_from_patch_center_xy=(-22.5, 0.0),
                    displacement_px=(0.5, 0.0), background_kind="gradient",
                    noise_alpha_code=1.2 / 255.0),
        FixtureSpec(case_id="bright-clipping", diameter_px=8,
                    background_kind="flat", background_level=0.91,
                    ball_contrast=0.15, response_gain=1.08,
                    response_gamma=0.94, noise_family="heteroscedastic"),
        FixtureSpec(case_id="dark-clipping", diameter_px=8,
                    background_kind="flat", background_level=0.045,
                    ball_contrast=-0.08, response_offset=0.015,
                    noise_family="ggd"),
        FixtureSpec(case_id="rolling-perspective-varying-psf", diameter_px=10,
                    displacement_px=(5.0, -2.0), rolling_shutter_span_exposure=0.65,
                    perspective_distance_over_radius=14.0, appearance_order=2,
                    logo_seam_amplitude=0.07, logo_seam_angle_deg=27.0,
                    psf_spatial_variation_fraction=0.18,
                    background_kind="edge", background_edge_angle_deg=72.0),
    ]
    return [(spec, 72001 + i * 31) for i, spec in enumerate(cases)]


def random_suite(count: int, seed_group: str) -> list[tuple[FixtureSpec, int]]:
    if count < 1:
        raise ValueError("Random suite count must be at least one.")
    keys = {"development": "developmentSeeds", "heldout": "heldOutSeeds"}
    if seed_group not in keys:
        raise ValueError("Seed group must be development or heldout.")
    seeds = SPLIT_MANIFEST[keys[seed_group]]
    seed_seq = np.random.SeedSequence(seeds)
    case_seeds = seed_seq.generate_state(count, dtype=np.uint32)
    rng = np.random.default_rng(seed_seq)
    diameters = np.asarray((4, 6, 8, 10, 15, 20), dtype=np.float64)
    blur_norms = np.asarray((0, 0.5, 1, 2, 4, 8, 16, 24), dtype=np.float64)
    backgrounds = ("flat", "gradient", "edge", "texture")
    cases = []
    for index in range(count):
        diameter = float(rng.choice(diameters))
        blur = float(rng.choice(blur_norms))
        angle = float(rng.uniform(0.0, 2.0 * math.pi))
        displacement = (blur * math.cos(angle), blur * math.sin(angle))
        seed_kind = str(rng.choice(("missing", "near-correct", "wrong")))
        if seed_kind == "missing":
            blur_seed = None
        elif seed_kind == "near-correct":
            blur_seed = tuple(np.asarray(displacement) + rng.normal(0.0, 0.35, size=2))
        elif blur > 0.5:
            wrong_angle = angle + math.radians(float(rng.choice((25.0, 60.0, 110.0))))
            wrong_magnitude = blur * float(rng.choice((0.3, 0.55, 1.6)))
            blur_seed = (wrong_magnitude * math.cos(wrong_angle),
                         wrong_magnitude * math.sin(wrong_angle))
        else:
            blur_seed = (float(rng.choice((-1.0, 1.0))), 0.0)
        kind = str(rng.choice(backgrounds))
        present = bool(rng.random() >= 0.12)
        contrast = float(rng.choice((-1.0, 1.0)) * rng.choice((0.006, 0.12, 0.24, 0.34)))
        aspect = float(rng.choice((1.0, 1.0, 1.0, 0.78, 1.22)))
        psf_sigma_x = float(rng.choice((0.0, 0.7, 0.9, 1.1, 1.4)))
        psf_sigma_y = (0.0 if psf_sigma_x == 0.0 else
                       float(rng.choice((psf_sigma_x, psf_sigma_x, 0.7, 1.25))))
        gamma = float(rng.choice((0.8, 0.9, 1.0, 1.0, 1.12, 1.25)))
        spec = FixtureSpec(
            case_id=f"{seed_group}-{index:04d}",
            diameter_px=diameter,
            subpixel_center_xy=(float(rng.uniform(-0.49, 0.49)),
                                float(rng.uniform(-0.49, 0.49))),
            candidate_offset_xy=(float(rng.normal(0.0, 1.25)), float(rng.normal(0.0, 1.25))),
            candidate_radius_scale=float(rng.uniform(0.65, 1.6)),
            candidate_blur_px=blur_seed,
            ball_present=present,
            displacement_px=displacement,
            exposure_samples=17 if blur > 8 else 9,
            rolling_shutter_span_exposure=float(rng.choice((0.0, 0.0, 0.0, 0.25, 0.75))),
            background_kind=kind,
            background_edge_angle_deg=float(rng.uniform(0.0, 180.0)),
            background_edge_offset_px=float(rng.uniform(-2.0, 2.0)),
            background_level=float(rng.choice((0.06, 0.20, 0.42, 0.70, 0.92))),
            ball_contrast=contrast,
            shape_aspect_ratio=aspect,
            shape_angle_deg=float(rng.uniform(0.0, 180.0)),
            perspective_distance_over_radius=(float(rng.choice((8.0, 16.0, 32.0)))
                                              if rng.random() < 0.12 else None),
            appearance_order=int(rng.choice((0, 1, 1, 2))),
            nonlambertian_amplitude=float(rng.choice((0.0, 0.0, 0.015))),
            high_frequency_shading_amplitude=float(rng.choice((0.0, 0.0, 0.01))),
            logo_seam_amplitude=float(rng.choice((0.0, 0.0, 0.06, -0.06))),
            logo_seam_angle_deg=float(rng.uniform(0.0, 180.0)),
            occlusion_fraction=float(rng.choice((0.0, 0.0, 0.0, 0.12, 0.22))),
            psf_covariance_px2=((psf_sigma_x ** 2, 0.0), (0.0, psf_sigma_y ** 2)),
            psf_spatial_variation_fraction=float(rng.choice((0.0, 0.0, 0.12, 0.25))),
            response_gamma=gamma,
            response_offset=float(rng.choice((0.0, 0.0, 0.01))),
            response_gain=float(rng.choice((1.0, 1.0, 1.05))),
            radius_change_fraction=float(rng.choice((0.0, 0.0, -0.12, 0.12))),
            noise_family=str(rng.choice(("ggd", "gaussian", "heteroscedastic"))),
            noise_alpha_code=float(rng.uniform(0.8, 3.2) / 255.0),
            noise_beta=float(rng.uniform(0.9, 2.8)),
            scene_variability_fraction=float(rng.uniform(0.0, 0.45)),
            outlier_probability=float(rng.choice((0.0, 0.0, 0.0005, 0.003))),
            correlated_displacement_std_px=float(rng.choice((0.0, 0.0, 0.08))),
            correlated_brightness_std_code=float(rng.choice((0.0, 0.0, 0.0015))),
            codec_block_std_code=float(rng.choice((0.0, 0.0, 0.0008))),
            calibration_available=bool(rng.random() >= 0.08),
        )
        cases.append((spec, int(case_seeds[index])))
    return cases


def _result_field(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)


def _quantile(values: list[float], q: float) -> float | None:
    return float(np.quantile(np.asarray(values, dtype=np.float64), q)) if values else None


def _milliseconds(values: list[float], q: float) -> float | None:
    value = _quantile(values, q)
    return 1000.0 * value if value is not None else None


def _unsigned_blur_error(estimate: Any, truth: Any) -> float | None:
    if estimate is None or truth is None:
        return None
    estimated = np.asarray(estimate, dtype=np.float64).reshape(2)
    actual = np.asarray(truth, dtype=np.float64).reshape(2)
    if not np.isfinite(estimated).all():
        return None
    if np.linalg.norm(actual) < 1e-10:
        return float(np.linalg.norm(estimated))
    return float(min(np.linalg.norm(estimated - actual), np.linalg.norm(estimated + actual)))


def _uncertainty_metrics(uncertainty: Any, center_error: np.ndarray | None) -> dict[str, Any]:
    if not isinstance(uncertainty, dict) or center_error is None:
        return {"rankStatus": None, "ellipseCoverage": {"50": None, "90": None, "95": None}}
    covariance = uncertainty.get("centerCovariancePx2")
    rank_status = uncertainty.get("rankStatus", uncertainty.get("status"))
    output = {"rankStatus": rank_status,
              "ellipseCoverage": {"50": None, "90": None, "95": None}}
    if covariance is None:
        return output
    try:
        cov = np.asarray(covariance, dtype=np.float64).reshape(2, 2)
        if not np.isfinite(cov).all() or np.linalg.matrix_rank(cov) < 2:
            output["rankStatus"] = "rank-deficient-or-invalid"
            return output
        mahalanobis = float(center_error @ np.linalg.inv(cov) @ center_error)
        thresholds = {"50": 1.38629436112, "90": 4.605170186, "95": 5.991464547}
        output["ellipseCoverage"] = {key: bool(mahalanobis <= threshold)
                                     for key, threshold in thresholds.items()}
        output["mahalanobisSquared"] = mahalanobis
    except (ValueError, np.linalg.LinAlgError):
        output["rankStatus"] = "rank-deficient-or-invalid"
    return output


def _score_record(fixture: SyntheticFixture, model: dict[str, Any], result: Any,
                  runtime_seconds: float, peak_python_bytes: int) -> dict[str, Any]:
    truth = fixture.truth["parameterTruth"]
    ball_present = bool(truth["ballPresent"])
    estimated_center = _result_field(result, "centerXY")
    center_error_xy = None
    if ball_present and estimated_center is not None:
        center_error_xy = np.asarray(estimated_center, dtype=np.float64) - np.asarray(truth["centerXY"])
        if center_error_xy.shape != (2,) or not np.isfinite(center_error_xy).all():
            center_error_xy = None
    center_error = float(np.linalg.norm(center_error_xy)) if center_error_xy is not None else None
    estimated_radius = _result_field(result, "areaEquivalentRadiusPx")
    radius_error = (float(estimated_radius) - float(truth["areaEquivalentRadiusPx"])
                    if ball_present and estimated_radius is not None else None)
    estimated_axes = _result_field(result, "semiAxesPx")
    axes_error = None
    if ball_present and estimated_axes is not None:
        axes = np.asarray(estimated_axes, dtype=np.float64).reshape(-1)
        actual_axes = np.asarray(truth["semiAxesPx"], dtype=np.float64)
        if axes.shape == actual_axes.shape and np.isfinite(axes).all():
            axes_error = (axes - actual_axes).tolist()
    blur_error = (_unsigned_blur_error(_result_field(result, "exposureDisplacementXYPx"),
                                       truth["exposureDisplacementXYPx"])
                  if ball_present else None)

    valid = np.asarray(fixture.detection_input["validMask"], dtype=bool)
    x0, y0, x1, y1 = fixture.detection_input["scoringWindow"]
    scoring = np.zeros_like(valid)
    scoring[y0:y1, x0:x1] = True
    mask = valid & scoring
    predicted = _result_field(result, "predictedCode")
    pred_coverage = _result_field(result, "effectiveCoverage")
    pred_foreground = _result_field(result, "foregroundLinear")
    pred_foreground_component = _result_field(result, "foregroundContributionLinear")
    observed = fixture.detection_input["observedCode"]
    coverage_rmse = None
    foreground_rmse = None
    foreground_radiance_rmse = None
    foreground_contribution_rmse = None
    if pred_coverage is not None:
        pc = np.asarray(pred_coverage, dtype=np.float64)
        gt = fixture.arrays["effectiveCoverage"].astype(np.float64)
        if pc.shape == gt.shape:
            coverage_rmse = float(np.sqrt(np.mean((pc[mask] - gt[mask]) ** 2)))
            foreground = mask & (gt > 0.02)
            if np.any(foreground):
                foreground_rmse = float(np.sqrt(np.mean((pc[foreground] - gt[foreground]) ** 2)))
    if pred_foreground is not None:
        pred_fg = np.asarray(pred_foreground, dtype=np.float64)
        gt_fg = fixture.arrays["foregroundRadianceLinear"].astype(np.float64)
        fg_mask = mask & (fixture.arrays["prePsfCoverage"] > 0.02)
        if pred_fg.shape == gt_fg.shape and np.any(fg_mask) and np.isfinite(pred_fg[fg_mask]).all():
            foreground_radiance_rmse = float(np.sqrt(np.mean((pred_fg[fg_mask] - gt_fg[fg_mask]) ** 2)))
    if pred_foreground_component is not None:
        pred_fg = np.asarray(pred_foreground_component, dtype=np.float64)
        gt_fg = fixture.arrays["foregroundContributionLinear"].astype(np.float64)
        if pred_fg.shape == gt_fg.shape and np.isfinite(pred_fg[mask]).all():
            foreground_contribution_rmse = float(np.sqrt(np.mean((pred_fg[mask] - gt_fg[mask]) ** 2)))
    photometric_rmse = None
    if predicted is not None:
        pc = np.asarray(predicted, dtype=np.float64)
        if pc.shape == observed.shape and np.isfinite(pc[mask]).all():
            photometric_rmse = float(np.sqrt(np.mean((pc[mask] - observed[mask]) ** 2)))
    nll = None
    if predicted is not None:
        nll_full = _nll_terms(observed, predicted,
                              fixture.arrays["observationAlphaCode"],
                              fixture.arrays["observationBeta"],
                              _result_field(result, "residualLocationCode", 0.0))
        ball_mask = mask & (fixture.arrays["effectiveCoverage"] > 0.02)
        background_mask = mask & (fixture.arrays["effectiveCoverage"] <= 0.02)
        nll = {
            "all": float(np.mean(nll_full[mask])),
            "ball": float(np.mean(nll_full[ball_mask])) if np.any(ball_mask) else None,
            "background": float(np.mean(nll_full[background_mask])) if np.any(background_mask) else None,
            "units": "nats per pixel; normalized moment-matched observation GGD convention",
            "comparison": "same held-out synthetic alpha/beta maps and fixed scoring mask for every model",
            "sceneCorrection": bool(fixture.spec.scene_variability_fraction > 0),
        }
    diagnostics = _result_field(result, "fitDiagnostics", {}) or {}
    fit_success = _result_field(result, "fitSuccess", diagnostics.get("success") if isinstance(diagnostics, dict) else None)
    detection_score = _result_field(result, "detectionScore", _result_field(result, "fitScore"))
    uncertainty = _result_field(result, "uncertainty", {}) or {}
    calibration_fallback_flags = _result_field(result, "calibrationFallbackFlags")
    if calibration_fallback_flags is None:
        calibration_fallback_flags = _result_field(result, "fallbackFlags")
    return {
        "caseId": fixture.spec.case_id,
        "seed": fixture.seed,
        "seedGroup": fixture.truth.get("seedGroup", "development"),
        "modelId": model["modelId"],
        "backend": _result_field(result, "resultStatus", "refiner-result"),
        "mock": bool((diagnostics or {}).get("mock", False)) if isinstance(diagnostics, dict) else False,
        "ballPresent": ball_present,
        "detectionScore": float(detection_score) if detection_score is not None and np.isscalar(detection_score) else None,
        "diameterPx": float(truth["diameterPx"]),
        "blurNormPx": float(truth["exposureDisplacementNormPx"]),
        "blurToDiameter": float(truth["blurToDiameter"]),
        "contrast": float(fixture.spec.ball_contrast),
        "backgroundKind": fixture.spec.background_kind,
        "backgroundEdge": fixture.spec.background_kind == "edge",
        "noiseFamily": fixture.spec.noise_family,
        "responseGamma": float(fixture.spec.response_gamma),
        "calibrationStatus": fixture.camera_profile["status"],
        "profileId": _result_field(result, "profileId", fixture.camera_profile["profileId"]),
        "calibrationFallbackFlags": calibration_fallback_flags,
        "objectiveComponents": _result_field(result, "objectiveComponents"),
        "centerEstimateXY": (np.asarray(estimated_center, dtype=np.float64).tolist()
                              if estimated_center is not None else None),
        "centerErrorXpx": float(center_error_xy[0]) if center_error_xy is not None else None,
        "centerErrorYpx": float(center_error_xy[1]) if center_error_xy is not None else None,
        "centerErrorNormPx": center_error,
        "radiusErrorPx": radius_error,
        "semiAxesErrorPx": axes_error,
        "unsignedBlurErrorPx": blur_error,
        "coverageRmse": coverage_rmse,
        "foregroundCoverageRmse": foreground_rmse,
        "foregroundRadianceRmseLinear": foreground_radiance_rmse,
        "foregroundContributionRmseLinear": foreground_contribution_rmse,
        "photometricRmseCode": photometric_rmse,
        "nll": nll,
        "likelihoodImprovement": _result_field(result, "likelihoodImprovement"),
        "nullPValue": _result_field(result, "nullPValue"),
        "backgroundOnlyNll": _result_field(result, "backgroundOnlyNll"),
        "ballDataNll": _result_field(result, "ballDataNll"),
        "fitSuccess": bool(fit_success) if fit_success is not None else None,
        "evaluationCount": (diagnostics.get("evaluations")
                            if isinstance(diagnostics, dict) else None),
        "uncertainty": _uncertainty_metrics(_result_field(result, "uncertainty"), center_error_xy),
        "runtimeSeconds": float(runtime_seconds),
        "peakPythonAllocationBytes": int(peak_python_bytes),
        "candidateErrorPx": float(np.linalg.norm(fixture.spec.candidate_offset_xy)),
        "candidateBlurSeedXY": fixture.detection_input["candidateExposureDisplacementXY"],
        "candidateBlurSeedUnsignedErrorPx": _unsigned_blur_error(
            fixture.detection_input["candidateExposureDisplacementXY"],
            truth["exposureDisplacementXYPx"]),
        "uncertaintyStatus": uncertainty.get("status") if isinstance(uncertainty, dict) else None,
        "covarianceRank": uncertainty.get("rank") if isinstance(uncertainty, dict) else None,
        "covarianceConditionNumber": uncertainty.get("conditionNumber") if isinstance(uncertainty, dict) else None,
        "weakDirections": uncertainty.get("weakDirections") if isinstance(uncertainty, dict) else None,
        "truthStatus": fixture.truth["status"],
    }


def _nll_terms(observed: np.ndarray, predicted: Any,
               alpha: np.ndarray, beta: np.ndarray, residual_location: Any = 0.0) -> np.ndarray:
    residual = (observed.astype(np.float64) - np.asarray(predicted, dtype=np.float64)
                - np.asarray(residual_location, dtype=np.float64))
    a = np.maximum(np.asarray(alpha, dtype=np.float64), 1e-12)
    b = np.maximum(np.asarray(beta, dtype=np.float64), 1e-6)
    lgamma = np.frompyfunc(math.lgamma, 1, 1)(1.0 / b).astype(np.float64)
    return np.log(2.0) + np.log(a) + lgamma - np.log(b) + (np.abs(residual) / a) ** b


def _group_name(row: dict[str, Any], key: str) -> str:
    if key == "diameter":
        return f"{row['diameterPx']:g}px"
    if key == "blurToDiameter":
        value = row["blurToDiameter"]
        return "0" if value == 0 else "0-0.1" if value < 0.1 else "0.1-0.5" if value < 0.5 else "0.5-1" if value < 1 else ">=1"
    if key == "contrast":
        value = abs(row["contrast"])
        return "near-zero" if value < 0.02 else "low" if value < 0.18 else "high"
    if key == "background":
        return "edge" if row["backgroundEdge"] else row["backgroundKind"]
    if key == "noiseResponseMismatch":
        return f"{row['noiseFamily']}/gamma-{row['responseGamma']:.2f}"
    raise KeyError(key)


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    valid_centers = [row for row in rows if row["centerErrorNormPx"] is not None]
    output: dict[str, Any] = {
        "caseCount": len(rows),
        "positiveCount": sum(bool(row["ballPresent"]) for row in rows),
        "hardNegativeCount": sum(not bool(row["ballPresent"]) for row in rows),
        "fitSuccessCount": sum(row["fitSuccess"] is True for row in rows),
        "fitFailureCount": sum(row["fitSuccess"] is False for row in rows),
        "centerErrorNormPx": {
            "count": len(valid_centers),
            "signedBiasXpx": (float(np.mean([row["centerErrorXpx"] for row in valid_centers]))
                              if valid_centers else None),
            "signedBiasYpx": (float(np.mean([row["centerErrorYpx"] for row in valid_centers]))
                              if valid_centers else None),
            "p50": _quantile([row["centerErrorNormPx"] for row in valid_centers], 0.50),
            "p90": _quantile([row["centerErrorNormPx"] for row in valid_centers], 0.90),
            "p95": _quantile([row["centerErrorNormPx"] for row in valid_centers], 0.95),
        },
        "radiusErrorPx": {"p50": _quantile([abs(r["radiusErrorPx"]) for r in rows if r["radiusErrorPx"] is not None], 0.5),
                          "p95": _quantile([abs(r["radiusErrorPx"]) for r in rows if r["radiusErrorPx"] is not None], 0.95)},
        "unsignedBlurErrorPx": {"p50": _quantile([r["unsignedBlurErrorPx"] for r in rows if r["unsignedBlurErrorPx"] is not None], 0.5),
                                "p95": _quantile([r["unsignedBlurErrorPx"] for r in rows if r["unsignedBlurErrorPx"] is not None], 0.95)},
        "runtimeMs": {"p50": _milliseconds([r["runtimeSeconds"] for r in rows], 0.5),
                      "p95": _milliseconds([r["runtimeSeconds"] for r in rows], 0.95)},
        "runtimeByWarmColdMs": {
            state: {"p50": _milliseconds([r["runtimeSeconds"] for r in rows if r.get("warmCold") == state], 0.5),
                    "p95": _milliseconds([r["runtimeSeconds"] for r in rows if r.get("warmCold") == state], 0.95)}
            for state in ("cold-first-call", "warm")
        },
        "pythonAllocationBytes": {
            "p50": _quantile([float(r["peakPythonAllocationBytes"]) for r in rows if r.get("peakPythonAllocationBytes") is not None], 0.5),
            "p95": _quantile([float(r["peakPythonAllocationBytes"]) for r in rows if r.get("peakPythonAllocationBytes") is not None], 0.95),
        },
        "evaluationCount": {"p50": _quantile([float(r["evaluationCount"]) for r in rows if r["evaluationCount"] is not None], 0.5),
                            "p95": _quantile([float(r["evaluationCount"]) for r in rows if r["evaluationCount"] is not None], 0.95)},
        "referenceNll": {
            "p50": _quantile([r["nll"]["all"] for r in rows if r.get("nll") is not None], 0.5),
            "p95": _quantile([r["nll"]["all"] for r in rows if r.get("nll") is not None], 0.95),
        },
        "foregroundPredictionRmseLinear": {
            "p50": _quantile([r["foregroundRadianceRmseLinear"] for r in rows if r.get("foregroundRadianceRmseLinear") is not None], 0.5),
            "p95": _quantile([r["foregroundRadianceRmseLinear"] for r in rows if r.get("foregroundRadianceRmseLinear") is not None], 0.95),
        },
        "limitations": ["Scores are synthetic and mock-labelled.",
                        "No calibrated detection probability is reported.",
                        "Python allocation tracing excludes NumPy/SciPy native allocations."],
    }
    for category in ("diameter", "blurToDiameter", "contrast", "background", "noiseResponseMismatch"):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            groups[_group_name(row, category)].append(row)
        output.setdefault("groups", {})[category] = {
            name: {
                "caseCount": len(group),
                "centerErrorP50Px": _quantile([r["centerErrorNormPx"] for r in group if r["centerErrorNormPx"] is not None], 0.5),
                "centerErrorP95Px": _quantile([r["centerErrorNormPx"] for r in group if r["centerErrorNormPx"] is not None], 0.95),
                "unsignedBlurErrorP50Px": _quantile([r["unsignedBlurErrorPx"] for r in group if r["unsignedBlurErrorPx"] is not None], 0.5),
                "runtimeP95Ms": _milliseconds([r["runtimeSeconds"] for r in group], 0.95),
            } for name, group in sorted(groups.items())
        }
    scored = [row for row in rows if row["detectionScore"] is not None]
    labels = [row["ballPresent"] for row in scored]
    if scored and any(labels) and not all(labels):
        output["detectionRanking"] = ranking_metrics(
            np.asarray([row["detectionScore"] for row in scored], dtype=np.float64),
            np.asarray(labels, dtype=bool),
        )
    else:
        output["detectionRanking"] = {
            "rocAuc": None, "averagePrecision": None,
            "status": "unavailable; require both positive and hard-negative scores",
            "calibratedProbability": False,
        }
    negatives = []
    for row in rows:
        value = row.get("nullPValue")
        if not row["ballPresent"] and value is not None and np.isscalar(value) and np.isfinite(value):
            negatives.append(row)
    false_positives = [r for r in negatives if float(r["nullPValue"]) < 0.05]
    output["h0Consistency"] = {
        "status": "scored" if negatives else "unavailable; refiner must report nullPValue for hard negatives",
        "hardNegativeCount": len(negatives),
        "falsePositiveCountAtAlpha05": len(false_positives),
        "falsePositiveRateAtAlpha05": len(false_positives) / len(negatives) if negatives else None,
        "alpha": 0.05,
    }
    uncertainty_values: dict[str, Any] = {}
    for level in ("50", "90", "95"):
        known = [r["uncertainty"]["ellipseCoverage"][level] for r in rows
                 if r.get("uncertainty", {}).get("ellipseCoverage", {}).get(level) is not None]
        uncertainty_values[level] = {
            "count": len(known),
            "coveredCount": sum(value is True for value in known),
            "empiricalCoverage": (sum(value is True for value in known) / len(known) if known else None),
        }
    output["uncertaintyCoverage"] = uncertainty_values
    def rank_deficient(row: dict[str, Any]) -> bool:
        rank = row.get("covarianceRank")
        try:
            if rank is not None and float(rank) < 2:
                return True
        except (TypeError, ValueError):
            if str(rank).lower() in ("rank-deficient", "deficient"):
                return True
        return row.get("uncertainty", {}).get("rankStatus") == "rank-deficient-or-invalid"
    output["rankDeficientCount"] = sum(rank_deficient(r) for r in rows)
    return output


def pareto_summary(by_model: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return nondominated production variants across localization, size, blur, runtime."""
    production_ids = [model_id for model_id in by_model
                      if any(row["modelId"] == model_id and row.get("backend") != "refiner-error"
                             and not row.get("mock", False) for row in rows)]
    required = ("centerErrorNormPx.p50", "radiusErrorPx.p95",
                "unsignedBlurErrorPx.p95", "runtimeMs.p95")
    vectors: dict[str, list[float]] = {}
    excluded = {}
    for model_id in production_ids:
        summary = by_model[model_id]
        values = [summary["centerErrorNormPx"]["p50"],
                  summary["radiusErrorPx"]["p95"],
                  summary["unsignedBlurErrorPx"]["p95"],
                  summary["runtimeMs"]["p95"]]
        if any(value is None or not np.isfinite(value) for value in values):
            excluded[model_id] = "missing one or more Pareto objective metrics"
        else:
            vectors[model_id] = [float(value) for value in values]
    front = []
    for model_id, values in vectors.items():
        dominated = any(
            other_id != model_id
            and all(a <= b for a, b in zip(other, values))
            and any(a < b for a, b in zip(other, values))
            for other_id, other in vectors.items()
        )
        if not dominated:
            front.append(model_id)
    return {
        "status": "no production model comparison yet" if not production_ids else "computed on complete objective rows",
        "objectives": list(required),
        "minimizeAll": True,
        "paretoFrontModelIds": sorted(front),
        "excludedModels": excluded,
        "note": "Candidate-baseline and mock runs are excluded; the front is a set of trade-offs, not a single winner.",
    }


def ranking_metrics(scores: np.ndarray, labels: np.ndarray) -> dict[str, Any]:
    """Ranking-only ROC AUC and average precision; these are not probabilities."""
    scores = np.asarray(scores, dtype=np.float64).reshape(-1)
    labels = np.asarray(labels, dtype=bool).reshape(-1)
    finite = np.isfinite(scores)
    scores, labels = scores[finite], labels[finite]
    positives = int(np.count_nonzero(labels))
    negatives = len(labels) - positives
    if not positives or not negatives:
        return {"rocAuc": None, "averagePrecision": None,
                "status": "requires positive and negative examples", "calibratedProbability": False}
    order = np.argsort(scores, kind="mergesort")
    ranks = np.empty(len(scores), dtype=np.float64)
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and scores[order[j]] == scores[order[i]]:
            j += 1
        ranks[order[i:j]] = (i + 1 + j) / 2.0
        i = j
    auc = (float(np.sum(ranks[labels]) - positives * (positives + 1) / 2.0)
           / (positives * negatives))
    descending = np.argsort(-scores, kind="mergesort")
    sorted_labels = labels[descending].astype(np.int64)
    cumulative = np.cumsum(sorted_labels)
    precision = cumulative / np.arange(1, len(labels) + 1)
    average_precision = float(np.sum(precision * sorted_labels) / positives)
    return {"rocAuc": auc, "averagePrecision": average_precision,
            "positiveCount": positives, "negativeCount": negatives,
            "status": "ranking metrics only; scores are not calibrated probabilities",
            "calibratedProbability": False}


def run_benchmark(fixtures: list[SyntheticFixture], refiner: Refiner,
                  models: list[dict[str, Any]], seed_group: str,
                  options: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows = []
    model_status = {}
    options = dict(options or {})
    for model in models:
        model_id = model["modelId"]
        variant_rows = []
        for index, fixture in enumerate(fixtures):
            tracemalloc.start()
            start = time.perf_counter()
            try:
                result = refiner.refine(fixture.detection_input, fixture.camera_profile, model, options)
            except Exception as error:  # Keep unsupported variants visible in the report.
                elapsed = time.perf_counter() - start
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                row = {
                    "caseId": fixture.spec.case_id,
                    "seed": fixture.seed,
                    "seedGroup": seed_group,
                    "modelId": model_id,
                    "backend": "refiner-error",
                    "error": f"{type(error).__name__}: {error}",
                    "ballPresent": fixture.spec.ball_present,
                    "diameterPx": fixture.spec.diameter_px,
                    "blurNormPx": float(np.linalg.norm(fixture.spec.displacement_px)),
                    "blurToDiameter": float(np.linalg.norm(fixture.spec.displacement_px) / fixture.spec.diameter_px),
                    "contrast": fixture.spec.ball_contrast,
                    "backgroundKind": fixture.spec.background_kind,
                    "backgroundEdge": fixture.spec.background_kind == "edge",
                    "noiseFamily": fixture.spec.noise_family,
                    "responseGamma": fixture.spec.response_gamma,
                    "calibrationStatus": fixture.camera_profile["status"],
                    "centerErrorNormPx": None,
                    "runtimeSeconds": elapsed,
                    "peakPythonAllocationBytes": int(peak),
                    "fitSuccess": False,
                }
            else:
                elapsed = time.perf_counter() - start
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                row = _score_record(fixture, model, result, elapsed, int(peak))
                row["seedGroup"] = seed_group
                row["warmCold"] = "cold-first-call" if index == 0 else "warm"
            rows.append(row)
            variant_rows.append(row)
        failed = sum(row.get("backend") == "refiner-error" for row in variant_rows)
        successful_rows = [row for row in variant_rows if row.get("backend") != "refiner-error"]
        all_mock = bool(successful_rows) and all(row.get("mock", False) for row in successful_rows)
        model_status[model_id] = {
            "status": ("unsupported-or-failed" if failed else
                       "mock-adapter-only" if all_mock else "executed"),
            "failedCaseCount": failed,
            "mockCaseCount": sum(bool(row.get("mock", False)) for row in successful_rows),
            "caseCount": len(variant_rows),
        }
    grouped = {}
    for model_id in dict.fromkeys(row["modelId"] for row in rows):
        selected = [row for row in rows if row["modelId"] == model_id and row.get("backend") != "refiner-error"]
        grouped[model_id] = summarize_rows(selected) if selected else {"caseCount": 0}
    return rows, {"byModel": grouped, "modelStatus": model_status,
                  "pareto": pareto_summary(grouped, rows)}


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if value is None or isinstance(value, (str, bool, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    raise TypeError(f"Cannot serialize report value {type(value).__name__}.")


def write_report(destination: str | Path, rows: list[dict[str, Any]], summary: dict[str, Any],
                 metadata: dict[str, Any]) -> tuple[Path, Path]:
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".json":
        json_path = path
        csv_path = path.with_suffix(".csv")
    else:
        json_path = path.with_suffix(".json")
        csv_path = path.with_suffix(".csv")
    report = {
        "schemaVersion": BENCHMARK_SCHEMA,
        "metadata": metadata,
        "summary": summary,
        "records": rows,
        "limitations": [
            "All generated images are synthetic and mock-labelled; no real-camera measurement is implied.",
            "A candidate-baseline run is not a photometric refinement result.",
            "Detection ROC/PR, when available, are ranking metrics and are not calibrated probabilities.",
            "Peak allocation bytes cover Python-traced allocations only, not NumPy/SciPy native memory.",
        ],
    }
    json_path.write_text(json.dumps(_jsonable(report), indent=2, sort_keys=True) + "\n")
    scalar_rows = []
    for row in rows:
        scalar_rows.append({key: (json.dumps(_jsonable(value), sort_keys=True)
                                  if isinstance(value, (dict, list)) else value)
                            for key, value in row.items()})
    columns = list(dict.fromkeys(key for row in scalar_rows for key in row))
    with csv_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore",
                                lineterminator="\n")
        writer.writeheader()
        writer.writerows(scalar_rows)
    return json_path, csv_path
