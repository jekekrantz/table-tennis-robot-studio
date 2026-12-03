# Photometric detection refinement

`tools/photometric_detection_refinement.py` implements the Agent 04 single-candidate refinement layer. It owns seed generation, bounded joint optimization, prior composition, fit result serialization, and local parameter uncertainty. It does not own candidate detection, sphere geometry, image rendering, camera response, blur/PSF, conditional noise fitting, trajectory fitting, or camera calibration.

## Invocation

```python
from tools.photometric_detection_refinement import DetectionInput, refine

result = refine(detection_input, camera_profile, model_spec, {
    "optimizer": "auto",              # analytic L-BFGS-B when supplied; else Powell
    "max_evaluations": 600,
    "compute_uncertainty": True,
})
serialized = result.to_json()
```

`DetectionInput` accepts the Python snake_case names or the shared contract's camelCase names. The image planes are ROI-local `[y, x]` arrays; `roi_origin_xy` and candidate centers are full-image XY pixel coordinates. Set `image_domain` explicitly to `"rectified"` or `"native"`; the refiner assumes the observed and background arrays already share that domain. Observed and background code values must be normalized to `[0,1]`; GGD scale/location and variance use those same units. Optional bit depth, quantization step, clipping bounds, color-space, representation, frame metadata, and patch provenance are preserved in diagnostics. `scoring_window` is an optional ROI-local `(x0, y0, x1, y1)` rectangle with an exclusive upper edge. Its intersection with `valid_mask` is fixed and is passed as `config["scoring_mask"]` to every likelihood call.

Candidate and scene constraints belong to the caller or geometry provider. Set `candidate_center_bounds_xy` and `candidate_radius_bounds_px` when search is permitted. If center bounds are absent, the refiner uses `model.center_bounds(input, camera)`, `model.geometry.center_bounds(input, camera)`, or holds the candidate center fixed. Radius initialization comes from the candidate's radius, radius bounds, or half-extents; the refiner has no default apparent diameter. Exposure displacement seeds use candidate metadata, a signed-residual second moment, an exposure provider's `seed_displacement`, or a nonzero fraction of the finite parameter bounds. The symmetric-exposure sign remains ambiguous.

## Provider bridge

The model may hold direct components (`geometry`, `renderer`, `likelihood`, `appearance`, `exposure`) or a `registry` mapping component IDs to implementations. `renderer_id`, `likelihood_id`, and the other `*_id` fields select registry entries. The model also supplies:

```python
initial_state(input, camera, seed_dict) -> mapping_or_state
parameter_schema(input, camera, state) -> sequence[ParameterSpec_or_mapping]
support_bounds(input, camera) -> (x0, y0, x1, y1)  # full-image, exclusive upper bounds
```

If the model has no combined `initial_state`, per-component `initial_state(input, camera, seed_dict)` or `initialize_state(...)` callbacks populate each component block. A direct or geometry-component parameter schema is also accepted.

`geometry.support_bounds(input, camera)` is accepted when the model does not expose the method. These bounds cover every allowed geometry, exposure, and PSF support for the supplied parameter limits. They must fit in the fixed ROI after clipping to the physical image boundary. Alternatively, each rendered result may explicitly set `support_complete=True`. Missing or incomplete support information returns `insufficient_support`; the fitter does not silently clip an allowed ball.

Each parameter schema entry names a scalar state path such as `geometry.center_x`, `geometry.radius_px`, `exposure.displacement_x`, or a named scalar appearance coefficient. It may set `initial`, finite or infinite `lower`/`upper`, `scale`, `block`, `transform` (`identity` or `log`), `frozen`, `profiled`, `prior_mean`, and `prior_sigma`. Explicit candidate center/radius limits are intersected with provider parameter bounds. Gaussian priors contribute `0.5*((value-mean)/sigma)^2` in NLL units. `options.priors` can supply or override the same Gaussian prior by parameter name. Providers can add composable regularization with `evaluate_priors(input, camera, state)` and hard constraints with `check_feasible(...)` or `evaluate_constraints(...)`.

The renderer call is `renderer.render(input, camera, model, state, flags)`. The background-only baseline uses `flags={"background_only": True}`. Candidate renders return `predicted_code` on the full fixed ROI, optional `effective_coverage`, `diagnostics`, and either `support_complete=True` or rely on provider `support_bounds`. A provider may return status `insufficient_support` or `invalid` to reject that trial while retaining other feasible states.

The likelihood call is `likelihood.evaluate(input, render, camera, config)`. It returns a scalar or an object/mapping with scalar `nll`, in **nats**, including the complete normalized conditional density and every rendered-intensity-dependent noise term. The refiner optimizes this true NLL plus priors and checks candidate acceptance against the true objective. The shared `config` contains the fixed `scoring_mask`, `scoring_window`, `fixed_sample_count`, and `objective="full_normalized_nll"`.

## Appearance profiling

`appearance_strategy` can be `joint` (default), `profile_linear_gaussian`, `fixed_ggd_irls`, or `auto`. A profile provider implements:

```python
appearance_system(input, camera, model, state, render, scoring_mask) -> mapping
```

It returns `linear_in_appearance=True`, `response_family="identity"` or `"linear"`, a `family` (`fixed_gaussian` or `fixed_ggd`), `parameter_names`, and either a masked `design_matrix[N,K]` plus residual `target[N]`, or `basis_images[H,W,K]` plus `predicted_without_appearance`. Gaussian systems supply precision `weights[N]` (the quadratic objective is `0.5 * sum(weights * residual**2)`) or `sigma[N]`; GGD systems supply fixed `alpha[N]`, `beta[N]`, and optional residual location. Coefficient Gaussian priors, box bounds, and sampled linear positivity constraints are optional. Coefficients owned by the profile solver can be marked `profiled=True` in their schema. Explicit profile modes freeze appearance parameters and set their values with the conditional solve. In `auto`, profiling is enabled only when the model also declares `appearance_profile_strategy` and `profiled_appearance_parameters(input, camera)`; otherwise the ordinary joint fit remains active.

`solve_linear_gaussian_appearance(...)` uses augmented SVD least squares, bounded least squares, or a constrained quadratic solve. This is the exact conditional minimizer for the supplied linear/Gaussian system. `solve_fixed_ggd_appearance(...)` uses smoothed/capped IRLS; accepted iterations must decrease the complete normalized GGD NLL plus priors. It is an approximation, especially for `beta < 1`, and reports its line-search stop reason. When profiled coefficients are active, the renderer is called again with the solved coefficients before the outer likelihood is evaluated.

An optional `model.objective_gradient(input, camera, model, state, render, likelihood_result, parameter_values, specs)` returns one physical-coordinate gradient per named parameter for data NLL plus model-defined terms. The refiner adds its own Gaussian-prior gradient and scales the gradient into optimizer coordinates. Without this callback, `auto` selects bounded Powell; explicit `L-BFGS-B` uses SciPy's numerical gradient. Both optimize the same normalized objective.

An optional `model.local_gauss_newton_information(input, camera, model, state, render, likelihood_result, parameter_values, specs)` returns a full physical-coordinate information matrix in `specs` order. The refiner transforms and marginalizes it, then reports its difference from finite-difference observed curvature. This is diagnostic only; it does not replace the observed-curvature result.

Optional `model.result_geometry(input, camera, state, render)` can provide the center, `shape_matrix_px2`, `shape_interpretation` (`pre-exposure` or `effective`), and exposure displacement. Otherwise center and circular/affine shape are read from conventional geometry state paths and named parameters; interpretation is marked `provider-defined` unless the model declares it. Shape output follows `S=A*A^T`, semiaxes are square roots of its eigenvalues, and area-equivalent radius is `det(S)^(1/4)`. It is an apparent image-space measurement, not a physical depth observation.

## Result, solver, and uncertainty

`DetectionResult.to_dict()` / `.to_json()` serialize version `detection-result-v1`. The result separates `invalid`, `insufficient_support`, `rejected`, `feasible`, and `nonconverged`. A best feasible state is returned after a failed or budget-limited solver run. `likelihood_improvement = background_only_nll - ball_data_nll` is an unpenalized data-NLL difference, not a probability. Similar local minima are retained in diagnostics and set an ambiguity flag; no probability is invented.

The optimizer uses named parameter blocks, scale-normalized coordinates, hard bounds, frozen subsets, warm-start values, deterministic seed ordering, and a shared candidate-evaluation budget. Signed residuals are weighted by GGD deviance relative to the background to form positive and negative center seeds. Radius hypotheses use caller limits. Bounded center offsets and covariance/elongation moments only seed fitting; they do not replace the rendered objective. Explicit motion fitting receives nonzero starts when bounded displacement parameters are present, since a symmetric blur renderer can have zero derivative at the origin.

After solver success, the refiner probes actual neighboring objective values in normalized parameter coordinates. A flat local rasterization plateau is flagged and returned as nonconverged with the best feasible state, even if a solver reports success from parameter stagnation.

Local uncertainty uses finite-difference observed curvature, separates data-only and posterior information, and marginalizes appearance/exposure nuisance blocks with a rank-aware Schur complement. It reports weak/null directions, bounds, PSD failures, and covariance only on supported geometry subspaces. This is a local approximation under a per-pixel composite-likelihood independence assumption; it is **not calibrated** until empirical coverage or a justified bootstrap/sandwich estimator is available. Multimodal alternatives stay separate from the local covariance.

## Verification and integration needs

Run the deterministic synthetic interface suite with:

```sh
python -m pytest -q tools/test_photometric_detection_refinement.py
```

The suite uses a small smooth synthetic disk solely as a mocked renderer/likelihood fixture. Integration still requires the shared geometry, renderer, likelihood, and camera-profile adapters from workpacks 01–03/06. Those providers must implement their own render derivatives and the complete normalized conditional GGD NLL, including scale/shape/bias dependence when the likelihood is intensity- or gradient-conditioned. The tests do not establish physical camera accuracy, calibration validity, noise-model calibration, or real-footage detection performance. Full observed Hessians may consume up to `uncertainty_max_evaluations`; callers can disable uncertainty or raise that deterministic cap.
