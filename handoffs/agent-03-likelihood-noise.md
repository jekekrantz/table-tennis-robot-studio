# Agent 03 handoff: likelihood and background/foreground noise

**Prepared:** 2026-12-03
**Audience:** integration/orchestrator agent without repository access
**Status:** standalone likelihood implementation and synthetic tests are complete. Provider-to-refiner integration remains outstanding.

## Summary

Agent 03 added a NumPy/SciPy likelihood layer for one candidate in normalized
recorded-luma code units. It implements the shared L0-L4 statistical menu,
conditional predicted-image feature evaluation, scene-specific noise
corrections, H0/H1 scoring over one immutable score mask, and NLL derivatives.
It does not detect candidates, render the ball, fit camera calibration, or
optimize geometry. It makes no real-camera accuracy claim.

The implementation added the following files:

- `tools/ball_refinement_likelihood.py` — GGD primitives, input/render types,
  likelihood models, registry, scoring and derivative APIs.
- `tools/ball_refinement_noise_adapters.py` — isolated adapter for existing
  monitor-calibration conditional GGD table exports.
- `tools/test_ball_refinement_likelihood.py` — synthetic formula, endpoint,
  fallback, fixed-mask, unit, and gradient tests.
- `docs/ball-refinement-likelihood.md` — model formulas, decisions, limitations,
  runtime properties, and integration guidance.
- This handoff: `handoffs/agent-03-likelihood-noise.md`.

No calibration fitter or pre-existing implementation file was edited. The
worktree contained many unrelated modified/untracked files; only the five files
above should be staged for this work package.

## Implemented public API

The main types and entry points are:

```python
from tools.ball_refinement_likelihood import (
    DetectionLikelihoodInput, LikelihoodRender, make_likelihood,
    score_hypotheses,
)

data = DetectionLikelihoodInput(
    observed_code=observed,                     # [y,x], normalized [0,1]
    background_location_code=background_peak,   # scalar or [y,x]
    background_alpha_code=background_alpha,     # same code units, > 0
    background_beta=background_beta,             # > 0, dimensionless
    valid_mask=fixed_mask,
    code_domain=...,                             # bit depth, quantization, representation
)
render = LikelihoodRender(
    predicted_code=predicted_code,
    effective_coverage=coverage,
    padded_predicted_code=predicted_with_halo,
    scoring_slice=(slice(y0, y1), slice(x0, x1)),
)
model = make_likelihood("l4_conditional_ggd", provider=noise_provider)
pair = score_hypotheses(data, model, render)
```

The valid mask describes the fixed scoring window. Optional `saturated_mask`
and `clip_bounds` exclude observations consistently from H0 and H1. `roi_origin_xy`,
`image_domain`, `capture_profile_id`, original bit depth, quantization step,
code representation and per-pixel background sample counts are retained in
diagnostics. Code arrays and GGD location/scale must already be normalized to
`[0,1]`; conversion is explicit at the camera/profile boundary.

`score_hypotheses()` returns `background_only` and detection `LikelihoodEvaluation`s,
the data-only improvement `NLL(H0)-NLL(H1)`, a SHA-256 hash of the shared mask,
per-pixel count and model/fallback diagnostics. It does not include priors; Agent
04 owns priors. The improvement is not a probability or a calibrated likelihood
ratio.

Stable model IDs are:

| ID | Behavior |
|---|---|
| `l0_fixed_gaussian` | Fixed Gaussian standard deviation in normalized code units. |
| `l1_per_pixel_gaussian` | Gaussian variance converted from each background GGD. |
| `l2_fixed_background_ggd` | Measured background alpha/beta centered on rendered code. |
| `l3_coverage_aware_ggd` | Coverage-aware camera/background/foreground variance with heuristic beta blend. |
| `l4_conditional_ggd` | Conditional GGD plus endpoint-preserving or conservative scene correction. |

The module also exports `ggd_nll`, PDF/CDF, variance/scale conversions,
`ggd_nll_derivatives`, `ggd_smoothed_nll`, and
`finite_difference_render_gradient`. Per-pixel parameter derivatives are exact
partials with respect to location, alpha and beta. The finite-difference image
gradient recomputes L4 features from a padded render, but is deliberately
expensive and only intended for small fixtures.

## Statistical decisions

The true continuous-density objective includes the complete GGD normalizer:

```text
NLL = |(z-location)/alpha|^beta + log(2*alpha) + lgamma(1/beta) - log(beta)
V   = alpha^2 * Gamma(3/beta) / Gamma(1/beta)
```

`alpha` is GGD scale, not standard deviation. There is no sample-count
multiplier and no free per-detection scale. Background count is summary metadata
only. True NLL stays separate from the optional smoothed optimization surrogate.

L3 implements
`V=(1-m)^2 max(Vbg-Vcam_bg,0)+Vcam_pred+m^2 Vball_extra`; camera variance can be
a scalar, map or intensity callback. Its beta blend is explicitly heuristic.
L4 evaluates only predicted recorded intensity and predicted-image gradients.
Provider residual location is bias around predicted code. The preferred
endpoint-preserving correction uses `w=(1-m)^2` and transfers background
variance, shape and residual bias so H0 exactly recovers the measured background
when numerical floors/bounds do not intervene. A separate conservative-excess
variant is available and is not endpoint-exact when generic background variance
exceeds measured background variance. Unsupported conditional pixels fall back
to L3 by default or L2. A caller may pass a configured L2/L3 instance to keep a
camera variance floor on fallback.

The monitor-table adapter consumes the current table layout
`intensity x gx x gy x (mu,alpha,beta)`, interpolates up to eight neighbors per
pixel, uses deterministic nearest-populated-cell fallback for sparse cells, maps
8-bit fitted location/scale to normalized units, and marks out-of-domain features
unsupported. Split-profile tables require explicit profile selection.

## Test evidence

Completed checks:

```sh
python3 -m pytest -q tools/test_ball_refinement_likelihood.py
# 32 passed

/tmp/monitor-calib-venv/bin/python -m pytest -q \
  tools/test_ball_refinement_likelihood.py tools/test_monitor_photometric_models.py
# 63 passed
```

Compilation of the implementation, adapter and test module passed, as did a
whitespace check. The default `python3` environment lacks `cv2`, so the existing
monitor-calibration suite was run through `/tmp/monitor-calib-venv` where its
dependencies are available. No production runtime benchmark was run.

The synthetic suite covers normalized PDF integration and SciPy density
agreement, beta=2 Gaussian identity, variance round-trip and code-unit scaling,
beta<1 zero-residual stability, finite-difference parameter derivatives,
L0-L3 and L4 H0/H1 mask equality, saturation exclusion, invalid masked pixels,
L3 endpoint/camera-floor/partially occluded edge variance, L4 endpoint bias and
scale correction, conservative-vs-endpoint behavior, missing/unsupported
calibration fallback, predicted-only gradient features, finite-difference image
gradient, monitor-table interpolation/domain support, and stability of padded
feature scoring outside the declared stencil.

## Integration boundary and required adapter

The current worktree now also contains `tools/photometric_refinement_contract.py`
and `tools/photometric_detection_refinement.py`. This Agent 03 module is
standalone and does **not yet** implement either module's `Likelihood` protocol.
The worktree currently has two callback shapes:

- Shared contract: `evaluate(data, render, profile) -> LikelihoodOutput` in
  `tools/photometric_refinement_contract.py`.
- Agent 04 refiner: `evaluate(input, render, camera, config) -> scalar/result` in
  `tools/photometric_detection_refinement.py`.

The orchestrator should choose a canonical interface and add a thin adapter;
do not fork the math or copy the optimizer. Map the fixed `scoring_mask` plus
optional `scoring_window` into `DetectionLikelihoodInput.valid_mask`. Map
`RenderOutput.predicted_code`, `effective_coverage`, and its padded prediction
into `LikelihoodRender`; compute the exact `scoring_slice` from ROI/padding
origins. For `LikelihoodOutput`, use the model distribution's `location` as
`observation_location_code` and its `alpha`/`beta` as residual GGD maps; use
`data_nll` for both likelihood NLL fields because priors belong to Agent 04.
Return per-pixel NLL only when requested. Preserve data-only NLL and keep all
priors/penalties separate.

`ConditionalNoiseProvider.evaluate(predicted_intensity,gx,gy)` has the same
semantics as contract `NoiseProvider.evaluate(predicted_code,gx,gy)`; only the
result type/name differs (`ConditionalNoiseField` versus `NoiseParameters`). A
small provider-result adapter can map residual location, alpha, beta, support
and fallback diagnostics. The monitor table adapter is reusable as that provider
once its profile/units are selected. Do not feed observed noisy gradients to
L4. H0 also needs background-prediction gradients from a padded background
support; if that support is unavailable, the configured L3/L2 fallback is used
for both hypotheses.

End-to-end integration still needs: the canonical adapter above; exact score
window and padded-origin mapping; camera-profile status/provenance propagation;
provider gradient checks through renderer parameter derivatives; likelihood
ablations through the refiner; and the shared synthetic recovery acceptance
tests. Quantized-bin/censored endpoint probabilities, correlated-pixel
uncertainty corrections and real-camera validation are not implemented. Current
scores use a continuous density over valid unsaturated pixels and an
independent-pixel composite likelihood assumption.

## Commit

Commit ID will be recorded in the user-facing completion message after the
five-file work-package commit is created.
