# Agent 07 handoff: photometric refinement integration owner

**Prepared:** 2026-12-03
**Audience:** integration/orchestrator agent without repository access
**Scope:** shared contract, fixture, existing-API boundary, and integration status
**Status:** shared contract committed and verified; end-to-end adapters remain.

## Summary

The assigned work package is the lead/integration-owner checklist, not one of the model implementation packages. It establishes a canonical interface and mock profile for one already-detected ball, documents the existing candidate and GGD boundaries, and identifies the integration work needed across the independently implemented packages.

The implementation commit is **`e42dc59645` — `Add photometric refinement integration contract`** on branch `codex/calibration-original-still`. It contains exactly four files:

- `tools/photometric_refinement_contract.py` — canonical types, validation, model registry, adapters and protocols.
- `tools/test_photometric_refinement_contract.py` — nine synthetic contract tests.
- `fixtures/photometric-refinement/shared-contract-v1.json` — small 9×9 disk fixture with mock profile and unavailable timing.
- `docs/photometric-refinement-integration.md` — repository boundary, frozen conventions and remaining gates.

This separate handoff file is committed after the implementation commit. The change does not add a detector, trajectory tracker, image renderer, noise fitter or nonlinear optimizer. It does not modify the calibration tool or any other package implementation.

## Canonical interface delivered

The public contract is `photometric-refinement/v1` with independently versioned input, camera-profile, fixture and result schemas. Important types include:

- `DetectionInput`, `ROI`, `CandidateSeed`, `FrameMetadata` and `ObservationPolicy` for one candidate and a fixed ROI, fixed validity mask, global image geometry, image domain and explicit saturation/occlusion/border policy.
- `ImageEncoding`, immutable `CameraProfile`, and immutable `ComponentRef` values for geometry, response, PSF, noise and timing, each with version, provenance and one of `validated`, `provisional`, `mock` or `unavailable` status.
- `ModelSpec` and `ModelRegistry` for composable geometry, SH basis, exposure, PSF, compositor, response and likelihood IDs. Built-in smoke presets are B0 and B1; custom registered alternatives remain swappable. Effective-affine geometry that absorbs motion cannot be combined with explicit exposure blur.
- Typed provider protocols and result values for geometry, exposure, response, PSF, noise, rendering, likelihood and refinement.
- `DetectionResult` and `ShapeSummary`, including versioned JSON output, separate objective terms, uncertainty diagnostics and apparent shape `S=A*A^T` in px². Area-equivalent radius is `det(S)^(1/4)`; it is not a physical 3D radius.

The code conventions are ROI arrays `[y,x]`, global full-image pixel coordinates `(x,y)`, and external luma code in normalized `[0,1]`. Background peak/location is separate from the conditional residual location. GGD location and scale use normalized code units; beta is dimensionless. Foreground basis coefficients use relative linear-light units, with explicit response `encode`/`decode` and no implicit gamma. SH0/SH1/SH2 order and signs follow the shared contract; fractional coverage multiplies each basis channel.

`ExposureSamples` uses normalized exposure-phase coordinates and may carry absolute offsets in seconds. A local displacement fit can use phase samples when exposure duration is unavailable. Row-timing offsets remain unavailable unless measured; nominal FPS never fills them in. The observed background is already processed. PSF/exposure operators apply to the foreground prediction and must not blur that observed background a second time.

## Existing repository API boundary

The contract was based on repository inspection, not on treating current predictors as equivalent:

- `tools/drill_signed_ball_proposals.py` returns existing Python candidate rows `[cx,cy,width,height,area,score]`. `candidate_seed_from_signed_proposal` adapts these without adding another detector.
- `tools/ball_detection_candidates.h` emits C++ candidate fields for center, minor/major diameter, angle, score and polarity. `candidate_seed_from_cpp_fields` preserves principal-axis orientation in `CandidateSeed`.
- `tools/monitor_photometric_models.evaluate_noise_model` supplies conditional GGD `(mu,alpha,beta)` in 8-bit luma units. `normalize_ggd_code_units` divides mu and alpha by 255 and leaves beta unchanged. The residual mu is not the measured background peak.
- `tools/robust_background.py:Background.predict` returns mean, variance, support and asymmetric scales. Those are not a GGD parameter map and must not be reinterpreted as alpha/beta.
- The Agent 06 bridge now wraps the shared `CameraProfile`, and its noise adapter imports the existing scalar evaluator while preserving its fallback behavior. Real exports remain provisional or unavailable where their range, mapping, PSF, noise or per-frame timing semantics are not validated.

## Verification

Commands run for the shared contract:

```sh
python -m pytest -q tools/test_photometric_refinement_contract.py
python -m py_compile tools/photometric_refinement_contract.py tools/test_photometric_refinement_contract.py
python -m json.tool fixtures/photometric-refinement/shared-contract-v1.json >/dev/null
```

Results: **9 passed**; compilation and JSON parsing passed. The wider contract-plus-calibration-bridge check also passed:

```sh
PYTHONPATH=/tmp/tt-table-sfm-venv/lib/python3.11/site-packages \
  python -m pytest -q tools/test_photometric_calibration_bridge.py \
  tools/test_photometric_refinement_contract.py
```

Result: **31 passed**. The interpreter path supplies OpenCV for existing calibration tests; the system Python in this environment does not have `cv2` installed. A separate GGD-focused monitor test selection passed **9 tests**. In an earlier full monitor-photometric run, 30 tests passed and the anisotropic PSF covariance-recovery test failed; that code was not changed by this package. Agent 06's handoff reports its expanded monitor suite separately, so use its command/environment for the current calibration baseline.

## Other package snapshot and current gaps

Several independent packages are now present, but their wrappers and IDs do not yet all implement the same concrete Python API. The following commit/test states were visible when this handoff was written; the package-specific handoffs carry the full claims and commands.

| Package | Snapshot | Integration state |
|---|---|---|
| 01 geometry/exposure | Commit `69a1546d47`; handoff reports 22 focused tests and 34 combined tests passed | Geometry IDs such as `circle-v1` and `exposure-line-v1`; its vectorized, multi-argument evaluator differs from the canonical scalar `GeometryProvider` protocol. |
| 02 forward renderer | Commit `0ac4194da7`; handoff reports 20 isolated tests passed | Own `RendererModelSpec`, `RenderResult`, registry and provider method shapes. Its handoff enumerates mapping needs for input, geometry, exposure, PSF, profile, IDs and output. |
| 03 likelihood/noise | Commit `161ac5b6bd`; handoff reports 32 focused / 63 combined tests passed | Own `DetectionLikelihoodInput`, `LikelihoodRender` and model IDs `l0`–`l4`; callback differs from shared `Likelihood.evaluate`. |
| 04 detection refinement | Commit `d60fc7551d`; handoff reports 21 tests passed | Generic optimizer uses its own `DetectionInput`, parameter schema and `(input, render, camera, config)` likelihood callback. Map to the canonical input/result types; do not duplicate its optimizer. |
| 05 independent validation | Files were staged by their owner in the shared index at this handoff snapshot; not in the 07 commits | Independent synthetic generator and benchmark report smoke behavior through a candidate-seed mock. Handoff reports 14 tests passed; the smoke report is explicitly mock-only and provides no fit-accuracy evidence. |
| 06 calibration bridge | Commit `aa822ea8bf`; handoff reports 31 bridge/contract tests and 46 monitor-model tests passed | Exposes a `CalibrationProfileBundle` and the canonical `CameraProfile`; safe provider compatibility still requires explicit domain, profile and provisional-fallback selection. |
| 07 shared integration contract | Commit `e42dc59645` | Types and fixture are ready; end-to-end adapters and merge gates remain. |

The exact model/provider IDs also differ by package. Examples: canonical `uniform-line-exact` vs. geometry `exposure-line-v1` vs. renderer `uniform-line`; canonical `locally-constant-observed-background` vs. renderer `locally-constant-background`; canonical likelihood IDs vs. likelihood `l0_fixed_gaussian` through `l4_conditional_ggd`. Build explicit ID and field adapters. Do not rename or silently translate semantics across package boundaries.

The working tree contains unrelated calibration/drill edits and additional uncommitted package files. The 07 implementation commit was path-limited and does not include them. Keep that boundary when merging or committing the remaining packages.

## Orchestrator next steps

1. Treat `tools/photometric_refinement_contract.py` as the canonical lead-owned contract. Decide whether thin adapters are sufficient or propose a small versioned contract edit if an implementation genuinely needs different semantics.
2. Integrate in dependency order: geometry/profile → renderer → likelihood → refiner → independent validation. Preserve the fixed ROI/mask, normalized units, profile statuses, and explicit unavailable timing across every adapter.
3. Use B0 first, then B1 when exact line exposure is wired. Resolve ID mappings centrally; reject double counting of effective shape and explicit motion.
4. Run the existing package tests, then a shared-input end-to-end synthetic recovery suite for stationary/moving disks, subpixel center/radius, identity/nonlinear response, fixed Gaussian/GGD, weak directions, invalid/empty/occluded cases and model ablations.
5. Report runtime and uncertainty limitations; synthetic results validate implementation paths, not camera calibration or real-world localization accuracy. No new user capture is required for the mock integration stage.

**No user decision is required to proceed.** The next work is repository-side adapter and acceptance testing owned by the orchestrator/integration stage.
