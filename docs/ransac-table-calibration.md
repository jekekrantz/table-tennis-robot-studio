# Line RANSAC table calibration experiment

Implemented in `tools/ransac_table_calibration.py`; independent evaluations in `tools/run_ransac_table_benchmark.py`. The shared app port is `camera-line-ransac.js`. This remains experimental: offline reports return `accepted:false`, and the app retains a low-confidence prototype fit for inspection, without claiming validated physical accuracy.

User decision: RANSAC is the selected prototype initialization approach. Keep the other initializers as comparison baselines. Both the net tape and center stripe participate in minimal-sample assignment enumeration and full-image consensus; the tabletop seam is a separate marking. Current net geometry is straight, with tape boundaries at net height minus15mm and net height, without sag/endpoint tilt. The legacy prepared-fitter CLI remains separate; the Android Auto-calibrate path now uses RANSAC.

## App integration (2026-11-16)

Install the rebuilt debug APK, enable the developer shot-analysis camera, select the correct camera side and use **Auto-calibrate**. Keep the tripod still in a roughly level landscape side view. The table centre must be visible; complete corners need not be visible. Camera2 intrinsics, exposure ranges and measured gravity are required; this path fails explicitly instead of guessing intrinsics from FOV.

- Capture three unrotated full-resolution JPEGs at low ISO, with quarter/middle/fourfold shutter brackets (device-clipped, maximum250ms). This is exposure-bracket scoring, not radiometric HDR fusion. Preserve paired applied settings. Stabilization and hardware distortion correction are disabled in normal preview/still capture; reject a still reporting enabled correction. Constrained high-speed mode transfer remains separate work.
- `NativeCalibrationLines.java` uses packaged OpenCV4.10 to rectify each JPEG and detect segments at width1280 on a background thread. `CalibrationImageGeometry.java` adapts Camera2 corner coordinates and the centred output aspect crop to OpenCV pixel centres. Prefer capture-result intrinsics/distortion over static characteristics when supplied. Missing distortion coefficients remain an unvalidated zero-distortion assumption.
- The shared JavaScript solver runs300 sampled triples, robust local refits and retains up to16 diverse hypotheses. Refine supported side-view candidates at widths160,240,360,540,900,1280, then refine the best at up to2560px. Fixed intrinsics and IMU constrain every stage; direct steps may lose at most0.15 line-consensus score per level. Refinement uses the app's existing appearance cost, not the Python benchmark's signed-gradient implementation.
- Persist the selected pose, calibrated camera model, RANSAC input/assignments/candidates and per-level before/after costs/poses in the existing calibration/session log. The existing fitted projection toggle renders table stripes and net. Offscreen model corners are preserved. Raw temporary JPEG/rectified PNGs are deleted after decoding; offline benchmark runs still save image artifacts per level.
- A corrected right-handed camera basis and gravity-roll convention require a fresh calibration. Older projected-model settings are backed up in localStorage under the developer-settings key plus `-before-ransac`, then excluded from use. Manual landmark calibrations are retained.

Headless, through the existing debug WebView protocol, call:

```js
TableTennisRobotStudio.automation.startAutoCalibration({cameraId:"0"})
// Returns immediately. Poll until calibration.running is false:
TableTennisRobotStudio.automation.status().calibration
```

The automation uses the same capture/fit/persistence flow as the button. It rejects recording/dataset conflicts and reports errors in status; it neither connects to nor fires the robot. Camera ID is used when opening an inactive camera.

Port checks: independent synthetic metric recovery and RANSAC/app projection equivalence for both sides (including7degree roll), blank observations, intrinsic aspect crop, offscreen persistence, native pixel-centre conversion and existing geometry tests. Replaying the two difficult historical images with300 trials gave median/p95 errors0.304/1.480px and0.930/2.175px at1280px width; Node runtimes7.66s/8.65s. Saved inputs/results: `artifacts/camera-pipeline/app-ransac-port-20261116/`. These use reference-derived gravity; Android performance and accuracy require fresh physical-device validation. The saved practical partial view below remains a known failure.

Build verification: debug APK assembled and its packaged runtime matches the generated source bundle; OpenCV native libraries are included. A headless Chrome smoke test with mocked native capture ran the real app automation through three brackets, all six pyramid widths, persistence and preview restoration (`browser-integration.json` in the port artifacts). This does not test Camera2 hardware or JNI execution. Focused JS/native geometry/Python suites and UI structure checks pass. Android lint reports an existing `MainActivity.onBackPressed` GestureBackNavigation error (back-handler code unchanged); calibration sources introduce no reported lint errors. No ADB device was online, so this build was not installed or physically tested.

## Algorithm

1. Detect LSD line segments in an intrinsically rectified image. Cap selection by spatial tiles to retain short table features alongside books/windows/net. No reference position, yaw or annotations enter detection/generation.
2. Convert each segment to its interpretation plane `a = normalize(K.T @ image_line)`. With fixed table up n, the table-plane direction is `normalize(cross(n,a))`.
3. Draw weighted compatible triples: two parallel directions (within2.5degrees) plus a perpendicular direction (within3degrees). Fixed random seed permits exact reproduction; a trial cap is a work budget, not a claimed statistical confidence bound.
4. Enumerate possible assignments to perimeter inner/outer edges (20mm bands), center-stripe boundaries (3mm), seam and raised net tape boundaries. Both horizontal axis assignments are tried; the 180degree table identity remains ambiguous. No post extensions.
5. Gravity leaves yaw and table-relative translation/height. Parallel directions estimate yaw. For each assignment solve the 3x3 system for `(tx,ty,h)` with rows `[a dot R_x, a dot R_y, -a dot n]` and RHS `-value*(a dot R_cross_axis)-z*(a dot n)`. Reject ill-conditioned, below-plane, over6m and out-of-image-center hypotheses. Height range is currently0.13–1.20m, an explicit prototype limitation.
6. Score all observed segments against finite projected model segments, using five positions on each observation and a3px median-distance threshold at1280px image width. Fragments and inner/outer boundaries contribute to the same physical-marking group; group score is capped. Require support in both table directions; penalize unsupported visible perimeter groups. The cap bounds duplicate influence but does not yet estimate exact union coverage of overlapping fragments.
7. Retain spatially distinct hypotheses. Perform three LO-RANSAC rounds of robust all-inlier line fitting/reassociation. Preserve the prior hypothesis if the refit loses consensus. Rank by line consensus, using image appearance only to break equal consensus scores. An earlier additive appearance bonus could override better geometric agreement; it was replaced after the seed7 check.
8. Optional six-level direct refinement on the top three candidates at widths160,240,360,540,900,1280, with a robust signed-gradient loss and evidence guards. Preserve both the initial sample and final fit; save per-level sizes, counts, parameters and before/after pixel costs. Sample/consensus and direct optimization are distinct stages.

This is RANSAC over observations and latent model assignments, not random perturbation around a supplied ground-truth pose. Current consensus still accepts generic edges; stronger stripe-profile validation is needed for the practical partial view.

## Evaluation

Historical set:22 annotated photographs, frozen calibrated fisheye model. Since these photographs have no measured IMU, reference gravity is supplied as an oracle proxy. Reference translation/yaw/annotations are withheld from the algorithm. References are annotation/SfM-constrained image estimates, not surveyed physical truth. Errors below are in rectified1280px images and are visible reference inner-perimeter distances to finite candidate edges; p95 detects errors hidden by the median.

Earlier metric method:13/22 images below5px median;10/22 below5px p95.

RANSAC plus direct refinement,100 triples:

- Seed42:21/22 below5px median;13/22 below5px p95; median per-image median0.660px. Side subset14/14 below5px median,10/14 below5px p95. Median image runtime about3.6s with four independent workers.
- Seed7:22/22 below5px median;12/22 below5px p95; median per-image median0.752px. Side subset14/14 below5px median,8/14 below5px p95.
- Two previous severe side failures, seed42:092255 median36.75 ->0.230px and092337 median67.50 ->0.668px. Both pass p95<5px. They also recover in seed7 (median0.307px and1.287px).

Authoritative saved runs: `artifacts/camera-pipeline/ransac-consensus-seed42-20261116/` and `ransac-consensus-seed7-20261116/`. Final repeat with pixel-cost diagnostic fields: `ransac-lines-final-20261116/`. Intermediate additive-appearance/500-trial experiments are retained under other `ransac-lines-*` directories; do not combine their counts with final ranking results. Increasing trials alone did not fix incorrect ranking.

## Practical partial view remains a failure

`artifacts/camera-pipeline/ransac-consensus-practical-20261116/` uses a saved full-resolution ordinary-camera JPEG and its recorded IMU/metadata K (300triples, about4.5s). The top pose is visibly wrong: it aligns distractor line groups and puts some table edges on the floor. This view is not part of the historical22-image validation. The earlier metric method produced a better proposal there. Do not present the historical success as solving current live calibration. No new phone capture or robot operation occurred.

Next improvement should validate inlier assignments using the projected20mm stripe profile, polarity and local dark-table/fascia support, with explicit allowance for the far white wall. Diagnose missing versus wrongly ranked correct candidates on this view before raising trial counts. Then validate focus/intrinsics/gravity systematically. Historical performance alone does not establish reliability with incomplete boundaries.

## Commands

From `/home/ekz/table-tennis-robot-studio`:

```sh
node camera-line-ransac-selftest.js
node camera-extrinsic-calibration-selftest.js
# Requires local Chrome and Python websocket-client; no phone or GUI navigation.
python3 tools/test_app_ransac_integration.py \
  --output /tmp/app-ransac-smoke.json

/tmp/tt-table-sfm-venv/bin/python tools/run_ransac_table_benchmark.py \
  --workers 4 --trials 100 --seed 42 --direct-refine --output /tmp/ransac-fresh

/tmp/tt-table-sfm-venv/bin/python tools/ransac_table_calibration.py \
  artifacts/camera-pipeline/m1-practical-20261116/pragmatic-bracket-20261116.json \
  --trials 300 --output /tmp/ransac-practical-fresh

/tmp/tt-table-sfm-venv/bin/python -m unittest tools.test_ransac_table_calibration \
  tools.test_metric_table_calibration tools.test_nearest_stripe_initialization
```

Workers can be raised to24; default4 bounds memory. No GUI automation. Each image has a JSON report with sampled observed lines, model assignments, valid hypothesis count, all-inlier associations and multiple poses; sampled/final overlays and six-level diagnostics are retained when direct refinement runs. The prototype does not infer a calibrated confidence from its consensus score.


## 2026-11-17 live correction (supersedes earlier build-only status)

The built app was installed and exercised on the phone. A90°/270° IMU adapter X-sign inconsistency was found using the recorded horizontal vanishing ray and fixed. The renderer stays right-handed. Calibration coordinateVersion3 archives older projected poses under `-before-gravity-v3`; four-rotation and recorded-ray regression tests protect the correction. Gross table alignment improves, but three live fits still disagree by up to≈9.9px perimeter p95 at1280px width; M2 is not accepted. Evidence and next experiment are recorded in the latest IMPLEMENTATION_PLAN.md checkpoint and `artifacts/camera-pipeline/app-live-gravity-v3-20261117/`. Re-running the older practical view with this corrected adapter still fails, saved in `ransac-practical-gravity-v3-20261117/`. No trajectory-accuracy or240fps-transfer claim follows from these capture tests.
