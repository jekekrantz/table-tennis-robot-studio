# JavaScript prototype refinement

Implemented2026-11-17. The Android Auto-calibrate path now uses `camera-prototype-refinement.js` after RANSAC. The previous mixed appearance-score/coordinate-sweep refiner is no longer used by that path. No phone connection was needed to build or test this change.

## Preserved reference behavior

The image objective ports `table_camera_calibration_prototype.score_projected_groups`: physical20mm/3mm stripe widths, paired signed gradients, flank contrast, robust trimming, one common offset per stripe, connected-side support, clear-surface seam support, interior probability, projected area and visibility factors. Net geometry remains outside this surface objective; RANSAC still includes the net tape.

The optimizer ports bounded Powell with bounded Brent line minimization, retaining the best evaluated point. It uses the original normalized table-centre/height/yaw parameters, finite-difference Hessian/direction sampling, diverse candidate beam and cross-level validation/side-consistency selection. The reference's eigenvector ordering is preserved literally. RANSAC replaces the older global/multiview initialization; its candidates seed the beam, so the legacy special-case multiview DE branch and its anchor gate do not apply.

Profile: six original widths408,612,816,1088,1360,1632; triangular linear interpolation through816 and bilinear thereafter; Powell maxiter28, xtol2e-4, ftol2e-5; beam6; two direction probes with radii1.5,3,6 and half-length Powell refinements. An additional level uses the original still width (3840 in current data). Widths are deduplicated/capped when the source is smaller.

`objective()` also implements the reference global centring/nominal-trajectory priors. The app explicitly sets `globalPriors:false` for the user-authorized partial view and uses the unchanged surface score with physical bounds: the global nominal full-table trajectory prior rejects this saved partial view before inspecting stripes. This is an explicit placement-prior setting, not a replacement image loss. Both choices are available to offline callers.

## App/native boundary

Android `NativeCalibrationFeatures.java` builds the feature maps using the same OpenCV operations as `load_feature_map`: area resize, Gaussian17 local luminance subtraction, Scharr/96th-percentile normalization, seeded five-cluster Lab k-means, surface probability, Gaussian3 texture and morphology5/9 clear mask. Optimization and scoring run in JavaScript. This reuses the packaged OpenCV dependency; it does not embed Python in the app.

The refiner uses the rectified middle-exposure still, matching the single-image reference prototype. The other two bracket frames are retained only during capture and are not fused into this objective.

The native bridge `prepareNativeCalibrationFeatures` returns dimensions, scale and a binary-file URL. File layout is five consecutive little-endian float32 planes: gray, gradient_x, gradient_y, table_probability, surface_clear. The app reads typed arrays, deletes the feature file after reading, and retains rectified source PNGs only until fitting finishes. Feature preparation is on a worker thread. Stage costs/parameters/parts, Hessian directions and cross-level selection are saved in calibration diagnostics. Source-resolution landmarks/overlay use the fitted pose and fixed K.

Native feature preparation and all seven JS refinement levels have now executed on the Samsung A34 (initial run115.97s; subsequent ungated run105.46s). Pixel-level native/Python feature equivalence and peak memory remain unmeasured. The numerical parity below uses the Python-generated feature maps to isolate the JavaScript port from that unverified native boundary.

## Verification and saved data

`artifacts/camera-pipeline/javascript-prototype-parity-20261117/` contains original Python feature planes, six pose fixtures and reference score terms. Every exported JavaScript score term differs by less than6.96e-8. At the JavaScript Powell solution, the Python objective gives -0.5475049634 versus JavaScript -0.5475049553 (absolute difference8.18e-9). The non-smooth objective takes different floating-point optimization paths: Python's single-start saved local result was -0.4889208392. This is objective parity, not bitwise optimizer-path or physical-accuracy equivalence. Analytic coupled-direction, coordinate round-trip and curvature tests also pass.

`javascript-prototype-full-pyramid-20261117/` contains all seven actual feature levels and an offline JavaScript RANSAC-seeded beam run, including costs/parts/parameters/covariance probes, final selection and per-level before/after JPEGs plus metrics. Latest run took20.43s on this computer. The first exploratory port output is archived separately; it predates restored reference beam diversity/eigenvector ordering/side-consistency selection. These are desktop times, not Android timings.

The headless app smoke test exercises the real app/native-event protocol with mocked camera/features and a reduced optimizer work budget, including persistence and cleanup. It does not substitute for actual JNI/feature-map/device validation.

```sh
node camera-prototype-refinement-selftest.js
# Explicit real-image parity fixture:
node camera-prototype-refinement-selftest.js artifacts/camera-pipeline/javascript-prototype-parity-20261117
python3 tools/test_app_ransac_integration.py --output /tmp/prototype-app-smoke.json
node tools/run_javascript_prototype_refinement.js \
  artifacts/camera-pipeline/javascript-prototype-full-pyramid-20261117 \
  artifacts/camera-pipeline/app-full-resolution-20261117/settings.json
```

Large real-image fixtures are local artifacts. The JS self-test still runs analytic/geometry tests without those artifacts and reports `realImageParity:false`; an explicitly requested missing fixture fails. To export a fresh reference directory, use `tools/export_prototype_parity_fixture.py OUTPUT --pyramid` with the existing calibration Python environment. Its source input paths currently identify the saved current-view fixture.

Next device check: compare native feature planes to the saved Python planes on the same rectified image, then inspect the app's fitted overlay and measure runtime/memory. Keep that check focused; do not restart SfM, camera sweeps or change the objective based on a port discrepancy. The phone returned, and the current APK was installed on2026-11-17. Guarded on-device calibration is saved in `artifacts/camera-pipeline/javascript-phone-guarded-calibration-20261117/`. It retained the initial RANSAC pose because every proposed direct improvement failed the evidence guard. This is a usable provisional initializer, not a successful precision-refinement or physical-accuracy claim.

## Current device findings (2026-11-17)

The saved wrong-scale regression and exact rectified still are in `javascript-phone-recalibration-20261117/`; the guarded desktop replay, costs and before/after images at every level are in `javascript-phone-recalibration-guard-20261117/`. Do not repeat initialization exploration: RANSAC found the sensible basin; the surface score preferred a false scale after losing net/seam support. The evidence guard makes this an explicit sampled fallback. A later refinement improvement must preserve measured line support and be compared on these exact fixtures.

Headless calibration/sweep entry points now call the existing native landscape/keep-screen-on method. Previously only the normal analysis screen did so; unattended CDP capture could let Android lock/doze and stall camera opening. The flag is held for the Studio analysis session, without changing the global Android timeout.

A later valid-intermediate retention experiment is saved in `javascript-supported-intermediates-20261117/`. It returned the same sampled pose and took30.82s versus16.98s with final-candidate gating, so it was removed. Do not repeat it without a new hypothesis.
