# Independent photometric refinement validation

This module implements work package 05 from the photometric refinement workpacks. It owns synthetic truth, controlled fixtures, seeded benchmarks, ablation specifications, and reporting. It does not own or modify the production renderer, fitter, calibration application, candidate detector, or trajectory code.

## Implementation

`tools/photometric_refinement_validation/truth.py` renders scalar luma fixtures independently of the production image model. The pipeline is:

1. Construct a sharp stationary background and a canonical sphere/disk foreground.
2. Occlude the sharp background with foreground coverage at each exposure integration sample. Mixed pixels are composed in relative linear light.
3. Average the exact configured exposure interval, including optional row dependent rolling shutter timing.
4. Apply an independently normalized Gaussian PSF, including optional spatial variation, and integrate high resolution samples into sensor pixels.
5. Apply an explicit power law/offset response, clipping, quantization, camera noise, and separately labelled synthetic scene or codec perturbations.

Fixtures retain both pre exposure silhouette truth and exposure displacement. The generated detection input uses the shared contract field names, `[y,x]` array order, global ROI origin, fixed scoring window, explicit code domain, exact exposure length, clipping policy, and profile status. GGD alpha is expressed in normalized code units using `p(e)=beta/(2*alpha*Gamma(1/beta))*exp(-(|e|/alpha)^beta)`. Background-only location, conditional alpha/beta maps, sample counts, and optional repeated background observations are supplied. Missing calibration fixtures carry generic fallback maps with `status: unavailable`; those values remain synthetic.

The truth generator uses its own analytic sphere basis, subpixel and temporal integration grids, response, and PSF kernel. It does not call production sampling or compositor routines. PSF filtering reflects at the generated ROI boundary; a fixed interior scoring window excludes the configured PSF support. A model plugin must retain the provided ROI and mask while comparing models.

Appearance bases use the shared SH order: SH0 `[1]`, SH1 `[1, nx, ny, nz]`, and SH2 appends `[nx*ny, nx*nz, ny*nz, nx^2-ny^2, 3*nz^2-1]`. Truth sidecars record the unit-disk affine map `A` and apparent shape matrix `S=A*A^T` in px². A result's `apparentShapeMatrix` is `S`; the candidate-seed mock returns `r² I`.

## Files and interfaces

- `tools/photometric_refinement_validation/truth.py`: `FixtureSpec`, `SyntheticFixture`, `make_fixture`, and NPZ plus JSON fixture export.
- `tools/photometric_refinement_validation/benchmark.py`: fixed smoke/random suites, development/held out split, B0–B5 model presets, one factor ablation menu, mock candidate baseline, plugin loading, metrics, and CSV/JSON reporting.
- `tools/photometric_refinement_validation/__main__.py`: runnable command line entry point.
- `tools/test_photometric_refinement_validation.py`: acceptance tests for analytic disk and motion moments, nonlinear response ordering, PSF normalization, integration convergence, deterministic fixtures, split stability, baseline metrics, and report output.
- `evaluation/photometric_refinement/seed_split_manifest.json`: fixed random seed groups; held out seeds are reserved for final model selection.
- `evaluation/photometric_refinement/smoke-candidate-baseline.json` and `.csv`: current contract smoke report. `smoke_fixtures/` contains the exact generated fixture arrays and sidecars used for that report.

A refiner plugin is loaded as `package.module:factory_name`. The factory returns an object with:

```python
refine(detection_input, camera_profile, model_spec, options) -> DetectionResult
```

`detection_input`, `camera_profile`, and `model_spec` are plain Python mappings that follow the shared logical contract. A result may be a mapping or an object exposing the shared result fields such as `centerXY`, `areaEquivalentRadiusPx`, `semiAxesPx`, `exposureDisplacementXYPx`, `predictedCode`, `effectiveCoverage`, `fitDiagnostics`, and `uncertainty`. Unsupported model IDs are written as per-case errors instead of being silently dropped. The harness keeps model IDs stable while varying geometry, exposure, appearance, PSF, compositor, response, likelihood, solver, and initialization options.

## Commands

Run the contract smoke benchmark and preserve its fixtures:

```bash
python -m tools.photometric_refinement_validation \
  --suite smoke \
  --emit-fixtures evaluation/photometric_refinement/smoke_fixtures \
  --output evaluation/photometric_refinement/smoke-candidate-baseline
```

Run the tests:

```bash
python -m pytest -q tools/test_photometric_refinement_validation.py
```

Once a production refiner implements the plugin contract, run development and held out suites separately:

```bash
python -m tools.photometric_refinement_validation \
  --suite random --seed-group development --count 128 \
  --refiner package.module:factory \
  --models B0,B1,B2,B3,B4,B5 \
  --output evaluation/photometric_refinement/development

python -m tools.photometric_refinement_validation \
  --suite random --seed-group heldout --count 128 \
  --refiner package.module:factory \
  --models B0,B1,B2,B3,B4,B5 \
  --output evaluation/photometric_refinement/heldout

python -m tools.photometric_refinement_validation \
  --suite random --seed-group development --count 128 \
  --refiner package.module:factory --ablation \
  --output evaluation/photometric_refinement/ablation
```

The suite manifest and full fixture parameters, including seeds, are embedded in every JSON report. Use the same `--supersample` setting when reproducing a report. `--manifest PATH` writes a copy of the fixed development/held out split. `--emit-fixtures DIR` stores generated arrays as compressed NPZ plus a versioned JSON sidecar.

## Metrics and limitations

The report includes signed x/y and norm center error, apparent radius and semiaxis error, unsigned exposure displacement error, coverage and foreground prediction error where a plugin returns images, a common moment matched observation GGD NLL, fit status, H0 false-positive rate when the plugin returns null p-values, covariance coverage/rank diagnostics, model evaluation counts, separate cold/warm timing, Python traced peak allocation, and grouping by diameter, blur-to-diameter, contrast, background edge, noise, and response mismatch. Detection ROC/PR is emitted only when the plugin supplies scores for both positive and hard-negative fixtures; these are ranking metrics, never calibrated probabilities. The Pareto report retains nondominated production variants across center, radius, blur, and runtime rather than naming a single winner by photometric score.

Current report numbers come only from the explicitly labelled candidate-seed baseline. That adapter returns the initial candidate unchanged and does not fit pixels, so it cannot validate B0–B5, likelihoods, model selection, runtime budgets, or detection quality. The renderer/fitter plugin has not yet been integrated. No real-camera or real-recording accuracy claim is made; real recordings without synchronized localization truth can only support residual and consistency diagnostics.

Synthetic limits are recorded in fixture metadata: response is a configurable scalar power law rather than a measured camera LUT; spatial and temporal high resolution are finite quadrature rather than analytic integrals; rolling shutter uses a row midpoint offset with sampled per-row exposure integration; spatial PSF variation blends two normalized Gaussian filters; generic block/outlier/brightness perturbations are not an ISP simulation; and luma does not model arbitrary RGB response. The common NLL uses the known generating noise maps with a moment matched GGD for added scene variability; outliers and correlated artifacts remain deliberate mismatch cases. The fixed report intentionally has no plot because the current baseline has no fitted model comparison to visualize.

## Integration requirements

The lead can connect a production refiner by adding a small plugin factory and passing the same held-out fixture inputs. Keep synthetic truth independent from the production renderer, honor each fixed scoring window and mask, preserve `status: mock` / `unavailable` provenance, and report any unavailable model IDs. Convert the plain mappings to shared concrete types in that adapter only. If a concrete interface has changed, version the adapter rather than changing fixture truth. Use real exported calibration profiles only once available and validated; mock profiles remain explicitly synthetic.
