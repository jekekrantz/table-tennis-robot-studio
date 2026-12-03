# Ball refinement likelihood work package

This note documents the likelihood and noise layer for single-candidate ball
refinement. The module scores a renderer hypothesis; it does not detect balls,
render appearance, optimize geometry, fit camera calibration, estimate
trajectories, or estimate spin.

## Modules and stable model IDs

`tools/ball_refinement_likelihood.py` exports the common interfaces. Select a
model by `model_id` with `make_likelihood()` or instantiate its class directly.
Each model returns a normalized continuous-density NLL, and `score_hypotheses()`
evaluates background-only H0 and candidate H1 over the same fixed mask.

| ID | Model | Behavior |
|---|---|---|
| `l0_fixed_gaussian` | `FixedGaussianLikelihood` | Fixed Gaussian standard deviation in declared code units. |
| `l1_per_pixel_gaussian` | `PerPixelGaussianLikelihood` | Gaussian variance converted from each background GGD. |
| `l2_fixed_background_ggd` | `FixedBackgroundGGDLikelihood` | Background alpha/beta centered at rendered code; full-occlusion ablation. |
| `l3_coverage_aware_ggd` | `CoverageAwareGGDLikelihood` | Coverage-aware variance plus an explicitly heuristic beta blend. |
| `l4_conditional_ggd` | `ConditionalGGDLikelihood` | Conditional GGD features with endpoint-preserving or conservative scene correction. |

The registry IDs are versioned interface names. Priors remain separate from
`data_nll`; the work package does not provide an optimizer. `likelihood_improvement`
is `NLL(H0) - NLL(H1)`. It is not a calibrated probability, likelihood-ratio
test, or chi-square statistic.

Construct one input and renderer output, then swap only the model during
ablations:

```python
model = make_likelihood("l4_conditional_ggd", provider=noise_provider)
pair = score_hypotheses(data, model, rendered_candidate)
```

## Shared input/output contract

`DetectionLikelihoodInput` carries an `[y, x]` score window with observed code,
background location, per-pixel GGD scale `alpha` and shape `beta`, and a fixed
validity/saturation policy. External image codes and GGD scales are normalized
to `[0, 1]`; `CodeDomain` records source bit depth, normalized quantization step,
and the code/color-space representation. Convert raw ranges and color spaces at
the camera-profile boundary. No gamma or luma conversion is inferred here.
Background sample count is diagnostic metadata only and never multiplies or
changes the noise of a new observed pixel. `roi_origin_xy`, `image_domain`, and
`capture_profile_id` are propagated to score diagnostics.

`LikelihoodRender` carries predicted recorded code and effective coverage. L4
also needs predicted-only signed gradients, or a padded predicted image plus the
scoring crop. For the latter, gradients are computed with the provider's declared
`NoiseFeatureSpec` (`sobel3` or `central2`, code-intensity range, gradient units
and optional feature bounds). A one-pixel halo is required. H0 features come from
the measured background location and its own padded support or explicit gradient
arrays. Missing conditional features cause both hypotheses to use the configured
L3/L2 fallback, preserving the pair's model consistency.

`score_hypotheses()` returns both normalized NLLs, the data-only improvement,
pixel counts, a mask hash proving the same scored pixels were used, and fallback
and calibration diagnostics. Use `return_per_pixel=True` or
`return_derivatives=True` for diagnostic arrays. Per-pixel derivatives are
partials with respect to GGD location, scale and shape. For a renderer-image
gradient that includes changes in conditional features and coverage, use the
small-image reference `finite_difference_render_gradient()`; it is deliberately
expensive and is not an optimizer API.

## Implemented statistical models

The normalized generalized-Gaussian density uses

`NLL = |(z-location)/alpha|^beta + log(2 alpha) + lgamma(1/beta) - log(beta)`.

`alpha` is scale, not standard deviation. Variance conversions use
`alpha^2 Gamma(3/beta) / Gamma(1/beta)`. The implementation includes vectorized
PDF/CDF, stable log-domain residual powers, exact parameter partials, and a
smoothed optimization surrogate. Candidate reporting always uses the true NLL;
the smoothed objective is labeled separately and is not a density.

L3 uses

`V = (1-m)^2 max(Vbg - Vcam_bg, 0) + Vcam_pred + m^2 Vball_extra`.

The camera variance provider defaults to zero and may be a scalar, array, or
callable on predicted code. Beta is linearly blended between background and
foreground shapes as a documented heuristic. L3 exactly recovers the background
variance at H0 when the configured camera floor is equal at background and
prediction and `Vbg >= Vcam_bg`.

L4 evaluates a `ConditionalNoiseProvider` only on predicted recorded intensity
and predicted-image gradients. Provider `residual_location` is a residual bias
around predicted code; measured background location is not biased a second time.
The preferred endpoint-preserving correction uses `w=(1-m)^2`:

* `location = predicted_code + bgen(predicted) - w*bgen(background)`
* `log(V) = log(Vgen_pred) + w*(log(Vbg) - log(Vgen_bg))`
* `log(beta) = log(beta_gen_pred) + w*(log(beta_bg) - log(beta_gen_bg))`

The separate `conservative_excess` variant adds only positive background excess
variance and is not endpoint-exact when the generic model predicts more variance
than measured background. Optional extra foreground variance is added as
`m^2 * Vball_extra`. Unsupported provider pixels fall back to L3 (default) or L2;
callers may pass a configured L2/L3 model instance to carry a camera-noise floor
into fallback. Fallbacks are reported in diagnostics. Providers must mark
out-of-domain observations unsupported.

`MonitorNoiseTableProvider` in `tools/ball_refinement_noise_adapters.py` is an
isolated adapter for existing monitor-calibration GGD tables. It vectorizes the
existing intensity/signed-gradient table interpolation and sparse-neighbor
fallback. It converts monitor 8-bit residual location/scale to normalized units
and marks out-of-domain features unsupported so L4 can fall back. The
calibration fitter and calibration tool remain unchanged.

## Observation and uncertainty limitations

The baseline is a continuous density evaluated only on the fixed valid,
unsaturated mask. Quantization step and bit depth are recorded, but quantized-bin
probabilities and censored endpoint likelihoods are not implemented. Supply
`saturated_mask` or `clip_bounds` to exclude clipped pixels consistently from
H0 and H1. Continuous-density NLL changes by a constant under code-unit changes;
compare models only in the same declared code domain.

The independent-pixel sum is a composite likelihood for processed images with
spatial or temporal correlation. No effective sample count, block correction,
or calibrated covariance is invented. H0/H1 score improvement is useful for
model comparisons on a fixed window, but requires empirical calibration before
probability interpretation. No real-camera accuracy claim is made.

## Runtime characteristics

Normal scoring paths use vectorized image arrays and scale linearly with the
number of score-window pixels. The conditional monitor-table adapter evaluates
at most eight interpolation neighbors per pixel. The NumPy implementation
materializes per-pixel parameter fields and NLL terms, so peak memory is linear
in score-window size; tiling is an integration option if ROI sizes make that cost
significant. `finite_difference_render_gradient()` performs two whole-window
evaluations per perturbed pixel (quadratic total work in pixel count) and is
intended only for small synthetic fixtures. No production runtime benchmark has
been run.

## Integration requirements

The renderer should pass the same fixed score window, validity mask, padding,
background peak and calibration profile into each likelihood hypothesis. For L4,
both H0 and H1 must use the same provider, feature units and declared stencil.
`MonitorNoiseTableProvider` expects the existing table's normalized-gradient
convention and selects a processing profile explicitly for split-profile exports.
Calibration status and provenance still belong to the camera-profile bridge.

Run the synthetic acceptance suite with:

```sh
python3 -m pytest -q tools/test_ball_refinement_likelihood.py
```
