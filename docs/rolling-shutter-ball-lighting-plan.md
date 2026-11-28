# Rolling-shutter and ball-lighting improvements

Status: core offline experiments implemented and evaluated. Per-frame2D center offsets correct imperfect trajectory positions; the follow-up shared physical refit is a rejected diagnostic because its photometric KPI worsened. Read the results below before repeating experiments or extending model complexity.

## Implemented results and fast handoff

- Latest requested reference stage: `tools/refine_per_frame_position_reference.py` / `report_per_frame_position_reference.py` directly refine each frame's image position after existing center initialization and fixed global lighting. CSV/viewer/arrays: `artifacts/camera-pipeline/per-frame-direct-position-reference-20261117`.441 positions,≈0.37px median extra movement,≈1% lower intensity residual on54 evaluation-block frames; per-frame positions fit their own images. Exact-SAD acceptance, conditional covariance,9×9 local cost surfaces and quality flags are saved. This is distinct from shared physical-trajectory fitting and from manual ground truth.33 Python tests and all441 numeric exports pass.

- Input cache: `artifacts/camera-pipeline/ball-rendering-cache-20261117` (441 frames,2.8GB). Experiment output/viewer: `artifacts/camera-pipeline/ball-rendering-models-20261117` (7.9GB). Report: that directory's `README.md`; numeric validation: `validation.json`.
- `tools/rolling_shutter_model.py`: true per-pixel scan timing, exposure integration, world-up and soft-overhead diffuse bases. `tools/cache_ball_rendering_patches.py`: immutable fixed-coordinate observed/background patches, signed **observed-minus-background**, dense fitted-trajectory times and memory-mappable32-timestamp empty-residual stacks.
- `tools/evaluate_ball_rendering_models.py`: six scan hypotheses and position correction (12 workers,206s first pass). `tools/refine_ball_lighting_models.py`: two additional illumination/center alternations on global shutter and the development-selected scan hypothesis. No video decoding/background training is repeated.
- Final evaluation uses54 temporal test-block frames; per-frame centers still fit those measured images. Global timing/light choices fit129 training frames,57 guard frames excluded. Same final reference mask and noise baseline across models: original6.04× noise; position-corrected R0/L0 4.14×; overhead+front-fill selected model3.86×. Overhead-only4.53× is worse. Scan-only improvements after position correction are negligible; skew/scan direction are **not identified**. The empirical reverse-y winner is not a physical calibration result.
- `tools/refit_rendered_ball_trajectory.py` tried the shared drag/Magnus/contact model on corrected training centers with the audio factor. Test center disagreement1.4–2.5px, but rendering worsened5.95→6.94× noise. Retain that center-only failure for diagnosis.
- **Subsequent direct physical intensity alignment is now implemented:** `tools/direct_physical_ball_alignment.py`, `tools/evaluate_direct_physical_alignment.py`, `tools/report_direct_physical_alignment.py`. It minimizes cached `(observed-background) - (ballIntensity-background*coverage)` over the five shared trajectory parameters with row exposure, half/full-resolution pyramids and audio. All240 supported frames: original6.89→center6.79→direct6.22× matched noise; free-center reference4.44×. Fit time≤56s for four clips in parallel. Report: `artifacts/camera-pipeline/direct-physical-intensity-alignment-20261117-all-supported/README.md`;441 saved frame/pyramid comparisons. This is in-sample reconstruction. Blocked train-only validation worsens5.95→7.41×, including a fast-shot split with no post-bounce training frames; retain that failure separately. Do not repeat direct-stage implementation or claim independent physical accuracy.31 Python tests and the shared-physics JS test pass.
- All raw/corrected bases, original/corrected footprint windows, observed-minus-model residuals, source observed-minus-background patches, row-time maps, light-basis maps and costs are saved. Continuous skew fitting, calibrated position covariance, absolute AV timing and optional gamma/PSF/flicker/velocity models remain pending.
- `tools/rescore_cached_ball_models.py` rescored441 frames in1.30s with frozen geometry: change lighting coefficients without rendering, decoding or image extraction. `tools/report_ball_rendering_models.py --reuse-export` rebuilds summaries/viewer without rendering unchanged geometry.
-27 relevant unit tests pass;64→128 temporal sampling changes the checked KPI by at most0.0023%. All441 exported patch identities, matched masks/noise and fast rescoring were verified.

```sh
OPENBLAS_NUM_THREADS=1 /tmp/tt-table-sfm-venv/bin/python -m tools.rescore_cached_ball_models artifacts/camera-pipeline/ball-rendering-models-20261117 --dataset slow4ms --model RyReverse-L2 --coefficients 90 30 80 --output /tmp/lighting-trial.csv
```

The following sections retain the model design and remaining acceptance criteria.

## Verified starting point

- Input: four saved1280×720/240fps clips, exposures1/3/4ms. Use the retained `physics-fit-audio/physics-fit.json:directFit.parameters`, never the robot-command trajectory. Geometry, intrinsic/extrinsic calibration and40mm ball diameter remain anchored initially.
- All four sidecars contain708 reported capture results with `rollingShutterSkewNs=3413975` (3.413975ms). This is a measured metadata value, not a fitted image readout time. Results are sampled rather than one record per encoded frame; metadata-to-encoded-frame association remains provisional.
- Camera0 reports a4000×3000 active array, sensor orientation90°, and4000×3000 crop rectangles despite16:9 output. Establish actual sensor-to-encoded-image crop/rotation mapping before interpreting skew. A centered16:9 crop would suggest a0.75 scale and2.560481ms viewport skew, but that is only a hypothesis to test, not a known mapping.
- Current renderer in `tools/ball_image_model.py` integrates one common exposure interval for every pixel. Its two brightness bases are uniform coverage and `sqrt(1-r²/R²)`, effectively ambient plus camera-facing diffuse shading. It does not model a world-vertical light.
- Current exact-mask KPI: footprint+12px;245 complete held-out masks yield7.12× matched empty noise. Four additional image-boundary-clipped held-out masks are retained diagnostically. Reuse the441 saved frame patches and32 empty timestamps per clip; do not repeat background discovery or acquire new fan footage.
- Existing absolute video/audio alignment is unverified. Keep the current20ms audio uncertainty; image fits do not independently validate absolute timing.

Android semantics: `SENSOR_TIMESTAMP` refers to first active-array row exposure start. `SENSOR_ROLLING_SHUTTER_SKEW` spans first to one-past-last active-array row exposure starts; the output viewport may require scaling. Source: [Android CaptureResult](https://developer.android.com/reference/android/hardware/camera2/CaptureResult#SENSOR_ROLLING_SHUTTER_SKEW).

## Fixed comparison protocol

1. Use existing background/inpainting and matched-noise evaluator. No ball pixels fit the background or local annulus correction.
2. Split complete fit-support frames into contiguous temporal blocks, stratified before/near/after bounce. Use fixed group IDs, with a guard of at least2 neighboring frames at split boundaries. Choose timing/lighting complexity on development blocks and score global models on held-out blocks. Also do leave-one-clip-out checks where scan settings/scene genuinely match. Keep partial, occluded and outside-support cases as labeled diagnostics.
3. Per-frame position is intentionally fitted on its own measured image, including evaluation frames. Thus report **in-sample position-corrected residuals**, not fully held-out reconstruction accuracy. Global scan/light settings remain withheld from evaluation blocks. For an extra check, split mask pixels into spatial blocks, fit position using3/4 and score the remaining1/4; repeat all four partitions. This is a sensitivity test, not independent ground truth, since ISP pixels are correlated.
4. Freeze comparison masks, inpainting, and radiance bases during each position search. Build one shared search mask covering the union of allowed translated/swept hypotheses plus12px. The annulus starts outside this union, not inside scored pixels. Recompute all32 matched empty scores on that identical mask. Do not compare raw sums across different areas.
5. After model selection, export the requested final corrected footprint+12px KPI. Re-score **every compared model**, including the old baseline, on that same final reference mask and identical empty controls. Save search-mask and final-mask results separately. Record image clipping and abstain from complete-mask aggregates if any required area leaves the image.
6. Primary metrics: summed absolute residual, matched empty mean/p95, excess, ratio, MAE, per-frame center correction and fit support. Show both raw trajectory positions and corrected positions. Keep fixed-trajectory comparisons as an ablation so position correction cannot conceal model deficiencies.

## Milestone1 — Row exposure timing and rolling-shutter renderer [~]

Implement in `tools/ball_image_model.py`, with timing/mapping helpers in a new `tools/rolling_shutter_model.py`. Retain the current global-shutter renderer unchanged as baseline R0.

Let `u(x,y)` be the normalized active-sensor row corresponding to an encoded image pixel, obtained from crop/rotation mapping. It need not be encoded image y. Use:

```
pixelMidpoint = framePTS + clipTimeOffset + reportedSkew * (u(x,y) - uReference)
pixelInterval = [pixelMidpoint - exposure/2, pixelMidpoint + exposure/2]
```

`uReference` is fixed, initially the viewport center. `clipTimeOffset` reconciles the existing fitted timestamp convention with this reference; it does not claim absolute first-row/AV calibration. If timing is expressed directly relative to first-row exposure start, add exposure/2 explicitly. Never silently treat PTS as a known exposure midpoint.

For each pixel/row, integrate projected sphere coverage and shading over **that pixel's own interval**. Query the existing physical model through contact-aware subframe sampling; do not shear a completed global-shutter bitmap. Exposure spanning table contact must use the pre/post-contact states. Apply optical PSF after spatiotemporal image formation. Cache projected states/normals and interpolate only with a checked time error bound; start with64 samples and verify32/64/128 convergence.

Models, in order:

- **R0:** existing common exposure; no rolling shutter.
- **R1:** row timing from reported3.413975ms and established sensor/output mapping; no fitted skew.
- **R2:** viewport-scale alternatives justified by unresolved mapping. Include2.560481ms and3.413975ms effective skews only as explicit crop hypotheses if mapping remains unknown.
- **R3:** one effective skew per camera mode, profiled over0..one frame duration, seeded at metadata hypotheses; refine a shared scalar only if held-out shape residuals identify it. Resolve scan axis/sign from actual transforms; compare categorical alternatives only when the transform is genuinely unknown. Never fit scan direction/skew independently per frame.

Compute expected row time spread **across the ball**, and predicted deformation in pixels, for each frame. A large sensor skew can shift the apparent center with image location while producing only a small local shear. Do not assume all slanting or cut-off edges are rolling shutter. Occlusion, temporal noise reduction, clipping and time-varying illumination are competing causes.

Acceptance/tests: zero skew equals R0; static sphere unchanged; synthetic horizontal/vertical/diagonal motion with known scan direction/skew; cropped/rotated outputs and reversed scan; exposure spanning bounce; partial visibility. Confirm64→128 sample changes below0.5% in absolute-sum cost on representative fixtures, or increase sampling. Save a row exposure-time map, predicted silhouette differences and skew-cost profile. A flat profile is “unidentified”, not a precise readout estimate. Seek a held-out improvement of at least5% over the position-corrected R0 before promoting extra scan parameters; keep metadata-fixed compensation even if its expected shape effect is below measurement resolution.

## Milestone2 — Correct poor per-frame positions [~]

Run alongside R0/R1/R2 comparisons, with equal optimization freedom for each renderer. This is required, not optional evidence-only output.

- Fit a2D image-center correction `d_i=(dx,dy)` for each frame while initially preserving diameter/depth and the physical model's exposure-time displacement. Apply `d_i` to projected centers **before row exposure integration**. Never translate the background, and do not shift a completed rolling-shutter image: moving the ball vertically changes the row timing it experiences.
- Coarse search: offsets within a16px-radius disk,2px spacing, initially on half-resolution patches. Retain the best3 separated candidates and refine at full resolution. Optimize the exact absolute-sum KPI, using a smooth Charbonnier surrogate with epsilon0.5Y for numerical refinement; accept only when the exact absolute sum improves. Save costs at both pyramid levels.
- Fix light coefficients while searching center; then alternate center/global appearance fits for at most3 outer passes. Stop when median center change<0.1px and relative exact-cost change<0.2%. A boundary hit or ambiguous separated minima triggers a larger **common** search mask/window for all variants, or a low-confidence flag; it never silently clamps to a confident center.
- Output original projected center, corrected center at the explicit reference timestamp, correction vector, local cost surface/conditional uncertainty, best/second-best minima, boundary/occlusion flags and before/after images. Do not impose temporal smoothing that would force centers back onto a known-poor trajectory. Later physical refitting may reject outlier measurements using these uncertainties.
- Free per-frame centers absorb part of any global timestamp/readout-induced center shift. Therefore they cannot establish absolute clip timing or uniquely identify skew from center motion; use silhouette shape and shared-model checks for those claims. Keep `clipTimeOffset` fixed during the free-center shape experiment. Profile it separately with the shared physical trajectory if needed.
- Corrections are valid image-space measurements, not independent3D states. Keep both raw and corrected tracks. Then robustly refit the shared drag/Magnus/contact trajectory to corrected centers plus audio, and compare its rendered residual with the free-center lower bound.

Tests: recover known center shifts with clean and blurred balls; changing pixels outside the frozen mask cannot alter the KPI; no-background translation; corrected silhouette remains in supported ROI; missing ball cannot improve score simply by moving the rendered ball outside it. Check fit/validation separation and full-resolution pixel scaling.

## Milestone3 — Simple overhead lighting [~]

Implement normal-based brightness bases in `tools/ball_image_model.py`. Generate visible-sphere normals at each temporal sample and transform them to table/world coordinates with the existing camera extrinsics. World up comes from the table normal; “image up” is not generally overhead illumination. A Lambertian basis for light direction l is `max(0,n·l)`, with nonnegative bounded coefficients and ambient fill. Share coefficients across a clip/exposure profile; do not let each frame invent its own lighting pattern.

Start after the rolling-shutter experiment, holding its selected timing fixed:

- **L0:** current ambient + camera-facing diffuse term, unchanged reference.
- **L1:** ambient + fixed world-up directional diffuse light (two amplitudes). This is the first requested overhead-light experiment; it can have the same coefficient count as L0.
- **L2:** ambient + world-up light + camera-facing fill (three amplitudes), representing overhead direct light plus indirect/front fill.
- **L3:** soft overhead area-light approximation: average3–5 fixed nearby upward light directions, plus ambient fill. Fix spread initially; this softens the terminator without per-pixel free shading.
- **L4, conditional:** ambient + one shared tilted upper-hemisphere direction if L1/L2 retain a consistent lateral gradient. Constrain it above the table and select it on development blocks. Add a second fixed directional component only if the one-light models demonstrably fail. Do not begin with arbitrary multi-light locations or per-frame brightness fields.

Compare models with identical center freedom and frozen masks; also show fixed-center ablations. Fit amplitudes robustly across development frames, then freeze them for held-out frames (allowing their explicitly reported position correction). Do not fit a light model directly to residual pixels outside the modeled ball and interpret that as illumination on the sphere.

Tests: ambient-only sphere uniform; overhead highlight direction follows world-up under camera roll; normals rotate correctly; nonnegative brightness and valid compositing; soft source converges as samples increase; physically stationary sphere does not change brightness merely because time advances. Near/above-bounce, stripe/background crossings and partially shadowed balls must be shown separately. Promote L1/L2 if held-out exact residual improves at least5% consistently without just exploiting position shifts. Do not demand the noise floor if unmodeled occlusion/ISP errors remain.

## Milestone4 — Only if structured residual remains [ ]

Try these individually, after R and overhead L results are understood:

1. **Response curve:** current integration blends decoded luma directly. Compare the existing approximation with integration in an approximate linear-light space followed by one fixed response curve. Inspect codec color-transfer metadata; do not assert Y-plane inverse gamma is exact sensor radiometry. Fit at most one shared response exponent on development data, not one per frame.
2. **PSF:** current sigma0.65px is fixed. Test a small shared grid, e.g.0.4/0.65/0.9/1.2px, for edge softness; do not change the40mm physical diameter to compensate for shading.
3. **Flickering direct light:** the background already contains apparent~100Hz variation. If ball residual brightness is phase-correlated, modulate direct illumination during exposure using that frequency and scene-shared phase/amplitude. Combine this with row timing; do not add free per-frame bands/cutoffs.
4. **Within-exposure motion correction:** if centers fit but streak length/direction remains wrong, add a small2D velocity correction, `d_i + dv_i*(t-tReference)`, initially with a strong bound/prior and shared-trajectory refit. This corrects poor trajectory motion, rather than asking lights to explain wrong blur. Keep it separate from the requested center correction and from scan calibration.
5. **Occlusion/ISP:** persistent sharp cutoffs may be net/table occlusion or temporal processing. Label these frames and test visibility/temporal effects explicitly; do not fit arbitrary alpha cutouts that would make the KPI easy to game.

## Deliverables / handoff [~]

- New orchestration: `tools/evaluate_ball_rendering_models.py`; new tests: `tools/test_rolling_shutter_model.py` and extensions to ball-image/KPI tests. Reuse cached patches/backgrounds, the shared model bridge and matched-noise scorer.
- Fresh artifact directory per experiment. Record source fit, timing/mapping assumptions, sample count, scan model, lighting bases/coefficients, pixel response, PSF, position corrections, split IDs, seed and masks.
- Per frame/model: observed patch; before/after rendered intensity; alpha/visibility; row-time and light-normal maps; residual before/after position correction and before/after overhead lighting; matched empty residual/noise/excess maps; summed KPI/ratio; cost surface and pyramid-level costs. Keep no-improvement/worst/occluded/boundary cases visible in the existing style of viewer.
- Summary: raw fixed-trajectory, corrected-per-frame and physically-refitted trajectories as separate series; R0–R3 first, then L0–L4 on selected R, then a small joint2×2 scan/light interaction check. No exhaustive cross-product of optional models.
- Escalate ambiguous crop/rotation, skew/timing identifiability, multi-modal position fits and unexplained hard clipping before extending model complexity. No claim of measured speed/spin/readout precision from a lower rendering residual alone.

## Finite overhead fixture follow-up, 2026-11-17

Completed: [study and reproducible results](../artifacts/camera-pipeline/area-light-occlusion-tests-20261117/README.md). A large flat circular lamp above the trajectory beginning motivates finite disk illumination, not free per-frame brightness. Opaque visibility is exposure integrated already; do not add an opacity multiplier. Shared training-only light coefficients plus bounded center refitting improve54 evaluation-frame pooled residual/noise3.820→2.746×. Fixed centers improve to3.615×. Exact perspective geometry alone and approximate linearized-Y compositing do not help independently. Lamp dimensions are tested hypotheses, not measured fixture calibration.

The existing linked inspector includes a finite-disk candidate alongside the previous model. Its source3D trajectory remains the original physical fit, while the image path uses the selected2D reference. Candidate centers/arrays are separate from the previous reference CSV. Per-frame alpha, rendered intensity, observed-minus-background and before/after residuals are cached for all441 frames. Remaining above-noise errors should be investigated using these patches rather than new acquisition or repeating this ablation.

## Continuous horizontal diffuse disk — single-frame first step

The user confirmed a horizontal diffuse circular emitter. `fit_continuous_ball_light.py` now optimizes x/y/height/radius and ambient/disk/front weights with explicit numerical gradients and fixed centers. Frame785 residual/noise2.640→2.309×;48→96 emitter samples changes it to2.310×. Radius reaches its1.2m bound; geometry is weakly identifiable and must not be reported as a measured fixture. [Artifacts and exact command](../artifacts/camera-pipeline/continuous-light-frame785-20261117/README.md). The fitter already accepts multiple frame IDs and shares all seven lighting parameters, ready for the later requested joint-shot fit. Preserve masks/background/positions for that first joint ablation.

## Measured emitter and analytic gradients

Fixture: approximately2.28m above floor,37cm diameter, horizontal diffuse slightly domed/mushroom top, some upward ceiling spill. Use1.52m above table and0.185m radius, fixed. New analytic XY/light-strength Jacobians fit five parameters in5.13s on frame785, residual/noise2.652→2.317×; doubled integration2.3172×. [Exact artifacts](../artifacts/camera-pipeline/measured-light-frame785-analytic64-20261117/README.md). Integration samples are not a parameter search. Uniform ambient absorbs part of indirect ceiling spill; defer dome parameters and only test broad directional ceiling fill after joint-shot residual inspection.

## Directional ambient instead of equal light from all directions

User: ceiling and walls much brighter than table. Tested broad world-oriented first-order irradiance `A+v·n`, guaranteed nonnegative by `A>=||v||`. Replace camera-facing fill, retain measured direct disk, fit analytic gradients with fixed image geometry. Frame7852.317→2.258×noise; only2.53% improvement with two extra parameters. [Results](../artifacts/camera-pipeline/directional-ambient-frame785-20261117/README.md). Joint-shot/held-out validation remains required; do not infer measured room-light intensities from output-luma coefficients.

## Shared-shot light and separate material ablation

Completed24-fit/12-held-out fast4ms shot experiment with fixed centers and measured lamp. Both light families are refitted on the same development frames: uniform/front3.7076× → directional3.6864× on test; tiny improvement. Joint direction differs from single-frame, so do not claim recovered room light intensities. Shared material fitting with light frozen: rough-only→Lambert, broad highlight3.6599×, combined3.6634×. Simplified Oren-Nayar eq30 is integrated over both direct lamp and the reconstructed environment; Blinn highlight is additive/empirical with exponent16, not a calibrated energy-conserving BRDF. [Full results, all76 frame panels and cache](../artifacts/camera-pipeline/ball-material-shading-shot-20261117/README.md). Major residual remains unexplained; do not interpret small appearance gains as physical tracking accuracy.

## Alternating light and direct alignment — 2026-11-18

Completed three measured-lamp/directional-ambient ↔ per-frame2D direct alignment rounds.24 development frames fit light;12 evaluation frames fit only their own centers. Evaluation3.6864→3.3425×noise,9.33%; initial center-only pass3.4392×. Half/full pyramids, fixed background/masks/noise, original±3px anchors, robust+SAD monotonic acceptance and protected annulus. All532 stage/frame residual identities verified,36 tests pass. Median total center shift1.105px; last step0.280px, so3 rounds reached a limit rather than convergence. [Full inspector/results](../artifacts/camera-pipeline/alternating-light-direct-alignment-20261118/README.md). Actual physical trajectory remains the source model, not these2D references.

Onset783–785 and impact838–840 retain the largest excess. Additional Gaussian blur on the cached signal does not help; it does not exclude other PSF/ISP/row/exposure/size errors. Approximate mirrored-ball diagnostics localize the known reflection:5.4% of near-impact excess lies in a separate reflection-only region, excluding overlap/out-of-halo contributions. This is not a fitted reflection correction or its total contribution. See the blur/reflection artifact folders referenced in IMPLEMENTATION_PLAN.md.
