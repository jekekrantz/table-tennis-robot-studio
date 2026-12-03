# Agent 04 handoff: photometric detection refinement

**Prepared:** 2026-12-03
**Audience:** integration/orchestrator agent without repository access
**Status:** implementation is present; synthetic interface suite passes; real provider integration remains outstanding.

## Summary

Agent 04's single-candidate refinement layer is implemented in `tools/photometric_detection_refinement.py`. It accepts an already supplied detection candidate and immutable background/noise inputs, constructs deterministic candidate initializations, optimizes the composed model through caller-supplied providers, serializes a versioned result, and optionally estimates local uncertainty.

The implementation is deliberately provider-driven. It does **not** implement candidate detection, sphere/ellipse geometry, image rendering, camera response, PSF/motion rendering, conditional noise fitting, trajectory fitting, or camera calibration. The tests use small synthetic/mock renderer and likelihood providers. They establish interface and optimizer behavior, not physical accuracy.

Only the following three work-package files were added; no pre-existing files were edited:

- `tools/photometric_detection_refinement.py` — implementation and public types.
- `tools/test_photometric_detection_refinement.py` — deterministic synthetic interface tests.
- `docs/photometric-detection-refinement.md` — usage, provider contracts, and limitations.

This handoff is saved at `handoffs/agent-04-detection-refinement.md`.

## Entry point and minimal invocation

```python
from tools.photometric_detection_refinement import DetectionInput, refine

detection = DetectionInput(
    observed_code=observed_roi,                    # [y, x], normalized [0, 1]
    background_location_code=background_location,  # scalar or [y, x]
    background_alpha_code=background_alpha,        # scalar or [y, x], > 0
    background_beta=background_beta,                # scalar or [y, x], > 0
    valid_mask=valid_mask,
    roi_origin_xy=(roi_x, roi_y),                   # full-image pixel coordinates
    full_image_size=(image_width, image_height),
    candidate_center_xy=(candidate_x, candidate_y), # full-image pixel coordinates
    image_domain="rectified",                       # explicitly native or rectified
    candidate_radius_px=estimated_radius,            # optional
    candidate_radius_bounds_px=(min_radius, max_radius),
    candidate_center_bounds_xy=(xmin, ymin, xmax, ymax),
)

result = refine(detection, camera_profile, model_spec, {
    "optimizer": "auto",
    "max_evaluations": 600,
    "compute_uncertainty": True,
})
payload = result.to_dict()  # or result.to_json()
```

`DetectionInput.from_mapping(...)` accepts the shared contract's camelCase names as well as Python snake_case names. `full_image_size` is `(width, height)`. Image arrays are ROI-local `[y, x]`; `roi_origin_xy`, candidate center and returned center are full-image XY pixels. A `scoring_window`, when present, is ROI-local `(x0, y0, x1, y1)` with exclusive upper edges. Observed code, background location, and background scale use normalized code units `[0,1]`; GGD scale and location are not converted implicitly. `image_domain` must explicitly be `"native"` or `"rectified"`.

Optional metadata retained for diagnostics/result serialization includes original bit depth, quantization step, clipping bounds, color-space and representation labels, capture profile ID, frame metadata, background sample count, candidate extent/blur seed, and original patch reference. The fitter does not perform coordinate-domain conversion or infer missing photometric metadata.

## Provider integration contract

The `model_spec` can contain direct provider objects (`geometry`, `renderer`, `likelihood`, `appearance`, `exposure`) or a `registry` mapping IDs to providers, selected by fields such as `renderer_id` and `likelihood_id`. The minimum combined model callbacks are:

```python
model.initial_state(input, camera, seed_dict) -> mapping_or_state
model.parameter_schema(input, camera, state) -> sequence[ParameterSpec_or_mapping]
renderer.render(input, camera, model, state, flags) -> render_result
likelihood.evaluate(input, render_result, camera, config) -> scalar_or_result
```

Provider-specific initialization can also be supplied by the individual components. Geometry or model may provide:

```python
model.center_bounds(input, camera) -> (xmin, ymin, xmax, ymax)  # optional, full-image
model.support_bounds(input, camera) -> (x0, y0, x1, y1)        # full-image, exclusive upper bounds
model.check_feasible(input, camera, state) -> bool_or_mapping  # optional
model.evaluate_constraints(input, camera, state) -> terms      # optional
model.evaluate_priors(input, camera, state) -> terms            # optional
```

`geometry.center_bounds` and `geometry.support_bounds` are accepted when the model itself does not provide them. Explicit candidate center/radius limits and provider bounds are intersected. Center search is held at the candidate center if neither the caller nor a geometry provider widens it. There is no default apparent ball diameter. Radius initialization is derived from candidate radius/bounds/extent and then constrained by provider parameter limits.

Support must be complete for every geometry, exposure, and PSF value allowed during fitting. Either `support_bounds` must fit in the fixed ROI (after clipping at the physical image edge) or each render must explicitly say `support_complete=True`. Missing or clipped support is reported as `insufficient_support`; the optimizer does not accept a silently cropped ball. Render results may also report `effective_coverage`, diagnostics, and invalid/insufficient-support status.

Renderer calls use `flags={"background_only": True}` for the baseline and empty flags for a candidate. Candidate render `predicted_code` must match the fixed ROI and be finite in normalized `[0,1]` units. The likelihood receives a shared config containing:

- `scoring_mask`: fixed intersection of valid pixels and optional scoring window;
- `scoring_window`;
- `fixed_sample_count`;
- `objective="full_normalized_nll"`.

The likelihood must score the **complete normalized conditional density in nats**, including all rendered-intensity-dependent noise terms. It must not change its sample count as the model moves. If it reports a sample count, it is checked against the fixed count. For intensity/gradient-conditioned noise, the likelihood provider owns the complete derivatives/terms; the refiner does not replace them with a mean-only surrogate.

### Parameter schema

Each `ParameterSpec` is a named scalar state path such as `geometry.center_x`, `geometry.radius_px`, `exposure.displacement_x`, or a named appearance coefficient. Fields are:

```text
name, initial, lower, upper, scale, block, transform,
frozen, profiled, prior_mean, prior_sigma
```

`transform` is currently `identity` or `log`. Bounds, scale-normalized coordinates, fixed/frozen subsets, optional warm starts, and deterministic evaluation budget are handled generically. Gaussian priors contribute `0.5 * ((value - mean) / sigma)^2` in NLL units; `options.priors` can supply/override per-parameter priors. Provider priors and feasibility checks can be composed. A schema must remain stable across seed hypotheses.

## What the refiner does

1. Validates image arrays, metadata, bounds, normalized units and the fixed scoring mask. Invalid input is distinguished from a rejected candidate.
2. Checks support before fitting and evaluates the background-only likelihood on the same scoring pixels used by every candidate evaluation.
3. Creates a bounded, deterministic set of candidate starts. Signed background residuals and GGD surprise generate both positive- and negative-contrast proposals. Moments and elongation only seed center/radius/blur; the rendered objective determines the result. Explicit displacement parameters receive nonzero initial values when bounded because symmetric blur can have zero derivative at the origin. Symmetric-exposure direction sign remains ambiguous.
4. Optimizes the likelihood plus priors using named parameter blocks. `optimizer="auto"` selects L-BFGS-B when the model supplies `objective_gradient(...)`; otherwise it selects Powell. Explicit L-BFGS-B without provider gradient uses SciPy's numerical gradient. Both optimize the same normalized objective.
5. Keeps the best feasible state when a solver fails or the shared evaluation budget is exhausted. It checks solver status and probes neighboring objective values after a reported success so parameter stagnation on a flat rasterization plateau is not called convergence.
6. Keeps plausible alternative local minima and marks ambiguity instead of fabricating a probability.
7. Optionally estimates local observed curvature and marginalized geometry information.

## Optional appearance profiling

`RefinementOptions.appearance_strategy` supports `joint` (default), `profile_linear_gaussian`, `fixed_ggd_irls`, or `auto`. A model enabling profiling supplies:

```python
model.appearance_system(input, camera, model, state, render, scoring_mask) -> mapping
```

The mapping describes a linear-in-appearance system with named coefficients and either a masked design matrix/target or basis images plus a base prediction. For fixed Gaussian noise, the conditional solve supports weights/precision or sigma, Gaussian coefficient priors, box bounds, and sampled radiance-positivity constraints. It uses augmented SVD least squares or bounded/constrained solves and is the exact conditional minimizer for the supplied linear/Gaussian problem.

For fixed GGD, the conditional solve uses smoothed/capped IRLS. Every accepted step must reduce the true normalized GGD NLL plus priors; IRLS is still approximate, especially for `beta < 1`. It reports diagnostics and can stop at a local minimum. `auto` enables profiling only when the model declares the strategy and coefficient ownership callbacks; otherwise it stays joint. The renderer is called again with solved coefficients before the outer likelihood is evaluated.

Profiling is not a general replacement for the joint objective. It is not exact for nonlinear response, changing noise parameters, or other appearance-dependent terms unless the provider's declared system truly represents them.

## Result semantics

`DetectionResult.to_dict()` / `.to_json()` emit schema `detection-result-v1`. Important fields include:

- `status` and `validity` (distinguish invalid input, insufficient support, rejected, feasible, and nonconverged outcomes);
- `center_xy`, `center_time_convention` (default is exposure midpoint at center row);
- `shape_matrix_px2`, `shape_interpretation`, `semi_axes_px`, `area_equivalent_radius_px`;
- optional `exposure_displacement_xy` and sign ambiguity;
- `basis_id`, fitted `appearance_coefficients`, named `parameter_values`;
- `background_only_nll`, `ball_data_nll`, `likelihood_improvement`, `prior_terms`, and total `objective_value`;
- diagnostics, uncertainty, quality flags, model/profile IDs, calibration fallback flags, and original patch reference.

Shape uses `S=A*A^T` in square-pixel units. Semiaxes are square roots of its eigenvalues; area-equivalent radius is `det(S)^(1/4)`. It is an apparent image-space quantity, not a physical 3D radius/depth observation. Unless the provider explicitly declares pre-exposure/effective interpretation, output marks it `provider-defined`.

`likelihood_improvement = background_only_nll - ball_data_nll` is an **unpenalized data-NLL difference**, not a calibrated probability or chi-square score. Priors are reported separately. Multimodal alternatives stay separate from local covariance.

## Local uncertainty and limits

When requested, uncertainty uses finite-difference observed curvature, separates data-only and posterior information, and marginalizes appearance/exposure nuisance blocks with a rank-aware Schur complement. It reports weak/null directions, bounds and PSD/rank limitations; it does not add arbitrary damping to make weak directions look precise. An optional `local_gauss_newton_information(...)` provider callback is compared diagnostically against observed curvature, not substituted for it.

This remains a local approximation under per-pixel composite-likelihood independence. It is **not calibrated** without empirical coverage or a justified bootstrap/sandwich estimator. Geometry uncertainty does not cover multimodality; alternative minima are reported separately. Full Hessian evaluation can use up to `uncertainty_max_evaluations`; uncertainty can be disabled or that cap raised.

## Verification completed

Commands run in the repository:

```sh
python -m py_compile tools/photometric_detection_refinement.py tools/test_photometric_detection_refinement.py
python -m pytest -q tools/test_photometric_detection_refinement.py
```

Result: **21 passed**. The suite covers shared-contract mapping and explicit metadata, positive and negative contrast, deterministic signed seeds, fixed scoring mask and versioned serialization, nonzero blur initialization, known symmetric motion with sign ambiguity, clipped support, invalid noise versus rejection, uncertainty and rank-deficiency diagnostics, provider gradient path, Powell/L-BFGS-B objective agreement, best-state return on budget exhaustion, raster plateau nonconvergence, frozen parameters, registry-backed components, exact Gaussian profiling versus joint fitting, constrained/regularized Gaussian appearance solve, and GGD IRLS true-objective acceptance/decrease.

Python compilation and a duplicate member/constant-dict-key AST check also passed. The existing monitor calibration pytest could not be collected in the default Python environment because `cv2` is missing. Separately, a direct check using the project environment confirmed the repository normalized GGD NLL agrees with SciPy's generalized-normal density. No ruff/linter result is claimed.

## Integration requirements and remaining work

The refiner is an interface/optimizer implementation using mock providers, not the integrated detection system. The orchestrator should:

1. Keep the shared coordinate, normalized-code, GGD-unit, support, and fixed-score-window conventions from `00_README_and_shared_contract.md`. Propose a versioned contract edit before changing them.
2. Wire in immutable camera profile/adapters from Agent 06 and geometry from Agent 01. Mark profile components as validated, provisional, mock, or unavailable; do not imply the known monitor sigma/response or held-out geometry are validated calibration.
3. Integrate Agent 02 rendering with complete support/coverage and `predicted_code` on the fixed ROI. Verify gradients in physical and optimizer-scaled parameter coordinates where analytic derivatives are provided.
4. Integrate Agent 03 likelihood with complete normalized conditional GGD NLL, all intensity/gradient-conditioned noise contributions, exact fixed pixel count, and appropriate analytic derivatives if available.
5. Start with B0 (circle/no exposure/SH0), then B1 (circle/exact line exposure/SH0 or SH1) as providers permit. Add more complex configurations only with explicit identifiability/regularization choices. Do not silently fit PSF or camera response per detection.
6. Have Agent 05's independent synthetic truth harness test end-to-end recovery. In particular add nonlinear response, stationary and moving disk, fixed Gaussian and GGD, multiple subpixel centers/radii, occlusion/low-contrast/empty cases, and model ablations. Compare profiled Gaussian versus joint fit and derivative/finite-difference checks. Run simulated covariance coverage only as an empirical evaluation; do not infer calibration from this suite.
7. Report runtime/evaluation counts and unsupported provider/model combinations after integration. The current unit tests do not provide real-footage performance or accuracy measurements.

Current ownership boundaries: this package owns candidate initialization, generic optimization, generic priors/constraints composition, fit result serialization, and local parameter uncertainty. It does not own another agent's calibration/geometry/render/likelihood module and does not require new footage or a device capture to integrate against deterministic mocks.
