# Handoff: independent photometric refinement validation (work package 05)

**For:** the integration/orchestrator agent, which may not have this checkout mounted
**Repository:** `/home/ekz/table-tennis-robot-studio`
**Status:** work package 05 implemented and verified. Its files are committed separately from other work in the checkout as `Add independent photometric refinement validation`. The adapter to the concurrently added shared-contract/refiner modules remains pending.

## 1. Assignment and ownership

The user authorized implementing the assigned work package and running its tests. The two supplied documents were implementation instructions:

- `05_independent_validation_and_benchmarks.md` assigns independent synthetic truth, controlled fixtures, the benchmark/ablation harness, and reporting to work package 05. It explicitly reserves the production renderer, fitter, calibration application, and calibration tool for their owners.
- `00_README_and_shared_contract.md` defines the common coordinate, radiometric, noise, timing, geometry, model-spec, result, and integration conventions.

The implementation follows those boundaries. It adds a new validation package, its tests, documentation, and generated validation artifacts. It does not edit production renderer/fitter/calibration files or the pre-existing unrelated changes in the working tree. Synthetic fixtures were used while the calibration/refinement components remain in progress.

## 2. What was added

- `tools/photometric_refinement_validation/truth.py` — independent synthetic scene generation and fixture export.
- `tools/photometric_refinement_validation/benchmark.py` — fixed suites, model/ablation specifications, a candidate-seed mock, plugin adapter, metrics, and report writers.
- `tools/photometric_refinement_validation/__main__.py` — CLI for smoke/random runs, ablations, plugin loading, fixture export, and report generation.
- `tools/photometric_refinement_validation/__init__.py` — package exports.
- `tools/test_photometric_refinement_validation.py` — 14 acceptance tests.
- `docs/photometric-refinement-validation.md` — implementation, interface, command, limitation, and integration notes.
- `evaluation/photometric_refinement/seed_split_manifest.json` — fixed development/held-out seeds.
- `evaluation/photometric_refinement/smoke-candidate-baseline.json` and `.csv` — 18-case smoke report.
- `evaluation/photometric_refinement/smoke_fixtures/` — 18 reproducible `.npz` fixture bundles and their JSON truth/profile sidecars.

The saved smoke report’s refiner is intentionally the candidate-seed baseline. Its center-error median of about `0.9014 px` is the magnitude of the configured initial offset `(0.75, -0.5) px`; the baseline performs no fitting. Its report status is `mock-adapter-only`, with zero fit successes and zero fit failures. It provides contract and report smoke coverage, not model accuracy evidence.

## 3. Truth generator and fixture contract

`make_fixture(FixtureSpec, seed, supersample)` creates deterministic luma patches with integer pixel centers and `[y,x]` array order. It retains full-image ROI origin, patch dimensions, fixed scoring window, declared PSF support, image domain, exact exposure length, candidate seeds, clipping policy, and truth metadata.

The independent truth pipeline is:

1. Make a sharp stationary background: flat, gradient, oriented contrast edge, or texture.
2. Evaluate a canonical disk/sphere surface and SH0/SH1/SH2 appearance. Optional truth variants include affine shape, perspective sphere shading, a seam/logo mark, non-Lambertian/high-frequency shading, partial occlusion, and radius change during exposure.
3. Compose foreground occlusion over the **sharp** background in relative linear light for each exposure-time sample. This avoids using a production approximate compositor as truth.
4. Integrate the exact configured exposure interval with a uniform straight-line displacement. Optional rolling shutter offsets each row’s exposure midpoint.
5. Apply an independently normalized Gaussian PSF and sensor-pixel integration. Spatial PSF variation is available as a blend of two normalized kernels.
6. Apply explicit power-law/offset response, clipping, quantization, and noise.

The time and spatial integrals use configurable finite quadrature; tests check convergence as sample resolution increases. The scene pipeline is independent of the production renderer and does not import `tools/ball_image_model.py`.

Appearance bases follow the shared order exactly: SH0 `[1]`; SH1 `[1, nx, ny, nz]`; SH2 appends `[nx*ny, nx*nz, ny*nz, nx^2-ny^2, 3*nz^2-1]`. The truth sidecar records affine map `A` from unit disk to image pixels and apparent shape matrix `S=A*A^T` in px². A result's `apparentShapeMatrix` uses the contract's `S` convention; the candidate mock emits `r² I`, not `A`.

Input fields follow the shared logical contract in mapping form: `observedCode`, `backgroundLocationCode`, `backgroundAlphaCode`, `backgroundBeta`, optional `backgroundCount`, `validMask`, `roiOriginXY`, `scoringWindow`, `fullImageSize`, `imageDomain`, candidate center/radius/blur seeds, and frame metadata. Image-code and GGD units are normalized code values. The exported GGD convention is:

`p(e) = beta / (2 * alpha * Gamma(1/beta)) * exp(-(|e| / alpha)^beta)`.

Background-only GGD maps and repeated background observations are available. The generated observation may add coverage-dependent scene variability, outliers, global brightness offsets, or synthetic block artifacts. These generic perturbations are explicitly labeled as synthetic, not as a camera ISP simulation. Missing-calibration fixtures pass fallback input maps with unavailable profile parameters withheld; truth remains separately available to the evaluator.

PSF convolution reflects at the generated ROI boundary. A fixed interior scoring window excludes the configured support. Keep the fixture mask, scoring window, and ROI fixed across model comparisons.

## 4. Refiner and model interfaces

The plugin loader accepts `package.module:factory_name`. The factory returns an object with:

```python
refine(detection_input, camera_profile, model_spec, options) -> DetectionResult
```

The three inputs are plain mappings. A result can be a mapping or an object exposing shared result fields such as `centerXY`, `areaEquivalentRadiusPx`, `semiAxesPx`, `exposureDisplacementXYPx`, `predictedCode`, `effectiveCoverage`, `foregroundLinear`, `fitDiagnostics`, `objectiveComponents`, and `uncertainty`. Unavailable/unsupported model variants are retained as explicit per-case errors.

The model registry defines B0–B5 and keeps geometry, appearance, exposure, PSF, compositor, response, and likelihood as independent IDs. The one-factor ablation menu covers:

- circle/effective affine/perspective geometry and circle/line/moment-matched exposure;
- SH0/SH1/SH2 appearance;
- identity/Gaussian PSF and response variants;
- approximate/reference background compositing;
- Gaussian, fixed GGD, coverage-aware GGD, and conditional-noise likelihood IDs;
- shape-motion combinations with and without a strong coupling prior;
- solver and initialization-budget variants.

The ablation menu was executed against the mock only to verify CLI/report behavior. It has not produced comparative model results.

Metrics include signed x/y and norm center error, area-equivalent radius and semiaxis error, sign-ambiguous exposure-displacement error, effective coverage and foreground-prediction errors, photometric error, and a common normalized reference GGD NLL. The NLL uses known synthetic observation maps with moment-matched scale for added scene variability and a common scoring mask. Result-provided `residualLocationCode` is used when present; its default is zero. Model objective components remain separately reported.

The harness also records fit status, evaluation count, available covariance rank/conditioning and empirical ellipse coverage, cold-first/warm runtime, and Python-traced peak allocation. The latter excludes NumPy/SciPy native allocations. H0 false-positive rate is available if a plugin returns `nullPValue`. ROC AUC and average precision require scores on both positive and hard-negative fixtures and are labeled ranking metrics, never calibrated probabilities. Pareto reporting compares production outputs across center, radius, blur, and runtime; mock outputs are excluded.

## 5. Verification evidence

Commands run successfully:

```bash
python -m py_compile tools/photometric_refinement_validation/*.py \
  tools/test_photometric_refinement_validation.py
python -m pytest -q tools/test_photometric_refinement_validation.py
```

Test result: **14 passed**. The successful run used the local `c3` Conda interpreter (NumPy 1.26.4, SciPy 1.11.4). The host base interpreter currently pairs NumPy 2.4.6 with SciPy 1.11.4 and fails during SciPy import because of the binary ABI mismatch; use the compatible project environment when reproducing. Coverage includes analytic disk area/center/moments, line-motion moments, linear-light mixture before nonlinear response, normalized PSF and constant-field preservation, spatial and temporal convergence, deterministic fixture/export behavior, GGD scale/shape sampling, no-calibration leakage, fixed/disjoint seed groups, candidate-baseline reporting, result-array/NLL/uncertainty scoring, and smoke-matrix coverage.

CLI runs also completed:

- 18 fixed smoke fixtures, candidate-seed mock, with NPZ/JSON fixture export and JSON/CSV reports.
- 32 random development fixtures at `--supersample 3`.
- 32 random held-out fixtures at `--supersample 3`.
- The one-factor ablation menu over the smoke set using the candidate-seed mock.

The two random-run reports and the mock ablation-run report were written under `/tmp` for execution checks; only the 18-case smoke artifacts are saved under `evaluation/photometric_refinement/`.

Reproduce the saved smoke output with:

```bash
python -m tools.photometric_refinement_validation \
  --suite smoke \
  --emit-fixtures evaluation/photometric_refinement/smoke_fixtures \
  --manifest evaluation/photometric_refinement/seed_split_manifest.json \
  --output evaluation/photometric_refinement/smoke-candidate-baseline
```

For a real integration, provide the plugin explicitly and use separate development and held-out runs. Example:

```bash
python -m tools.photometric_refinement_validation \
  --suite random --seed-group development --count 128 \
  --refiner package.module:factory --models B0,B1,B2,B3,B4,B5 \
  --output evaluation/photometric_refinement/development

python -m tools.photometric_refinement_validation \
  --suite random --seed-group heldout --count 128 \
  --refiner package.module:factory --models B0,B1,B2,B3,B4,B5 \
  --output evaluation/photometric_refinement/heldout

python -m tools.photometric_refinement_validation \
  --suite random --seed-group development --count 128 \
  --refiner package.module:factory --ablation \
  --output evaluation/photometric_refinement/ablation
```

The seed manifest fixes development seeds at `51031, 51047, 51059` and held-out seeds at `91009, 91027, 91039`. The smoke cases have fixed seeds `72001 + 31*i` in fixture order.

## 6. Current checkout state, limits, and next actions

When WP05 was first implemented, no production-refiner plugin was available; the candidate-seed baseline was used as instructed. On the latest checkout inspection (2026-12-03), other untracked photometric components are present. They were not authored by this WP05 change, staged, or included in its commit. Relevant paths include:

- `tools/photometric_refinement_contract.py` and `tools/monitor_calibration_contract.py` — current shared typed contracts and calibration bridge.
- `tools/photometric_geometry.py` — geometry and exposure providers.
- `tools/photometric_forward_renderer.py` — forward renderer.
- `tools/ball_refinement_likelihood.py` and `tools/ball_refinement_noise_adapters.py` — likelihoods and calibration noise adapter.
- `tools/photometric_detection_refinement.py` — refinement implementation; currently exposes a module-level `refine(...)` function and its own `DetectionInput` class.
- `docs/photometric-refinement-integration.md`, `docs/photometric-forward-renderer.md`, related tests, and `tools/fixtures/photometric_refinement/` — adjacent integration material.

These modules are untracked at handoff time, and their owner/merge state should be confirmed before treating them as stable dependencies. The WP05 CLI plugin loader expects `package.module:factory_name` returning an object with `.refine(detection_input, camera_profile, model_spec, options)`. It does not call the module-level refiner directly. A small explicit adapter is required before an end-to-end model run.

There is also a schema conversion gap to resolve in that adapter. WP05 fixtures expose plain camelCase mappings with fields such as `imageDomain: "rectified-luma-normalized-code"`, top-level `roiOriginXY`/`scoringWindow`, `backgroundAlphaCode`/`backgroundBeta`, and `candidateExposureDisplacementXY`. The newer typed shared contract uses `imageDomain: "rectified"` or `"native"`, a nested `roi`, residual location/scale/shape fields, nested candidate/frame metadata, and explicit observation policy. The refiner's own `DetectionInput.from_mapping` has another accepted mapping shape. Do not silently rename or reinterpret these fields: write a versioned adapter, preserve the GGD location/scale units and profile status, and add round-trip tests.

The candidate-seed report remains a no-fit smoke run; its center median is the known configured seed offset, not a production refinement metric. No real recording was used to claim absolute accuracy, and no new capture is needed for this work package. Camera response is a configurable power law rather than a measured LUT; scalar luma does not model arbitrary RGB response; rolling shutter is a sampled row-midpoint model; spatially varying PSF and codec-like artifacts are synthetic approximations; finite quadrature is not an analytic pixel/exposure integral.

Recommended next steps when the production owner publishes the implementation:

1. Confirm ownership/readiness and commit boundaries for the untracked geometry, renderer, likelihood, calibration bridge, and refiner modules. Keep them out of the WP05 commit unless their owners explicitly request a combined integration commit.
2. Add a narrow, versioned factory adapter from the WP05 fixture mappings to the selected typed input/profile/model/result API. Keep synthetic truth independent from production code and convert values explicitly.
3. Run the 18-case smoke suite through the adapter. Verify result shapes, full-image coordinates, fixed masks, profile IDs, calibration fallback flags, and scoring-window alignment.
4. Run development seeds for model and threshold selection. Record unsupported model variants as such and inspect errors, covariance rank flags, runtime, NLL, and hard-negative behavior.
5. Freeze choices, then evaluate the held-out seed group exactly once. Report Pareto trade-offs rather than selecting on one photometric score.
6. Integrate real calibration exports only after the calibration owner supplies validated response/PSF/noise/timing fields. Keep calibration mock status separate from real capture evidence.
7. If real clips have no synchronized localization truth, report residuals, fit consistency, rejection, and overlays only; do not describe those as absolute localization accuracy.

The WP05 commit contains only the handoff, WP05 package/tests/docs, and WP05 synthetic reports/fixtures. Other checkout changes remain untouched.
