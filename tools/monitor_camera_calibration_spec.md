# Monitor Camera Calibration Specification

## Purpose

Calibrate the phone camera and its 720p/240 fps capture path for comparing rendered overlays against images of a monitor. Keep the captured targets, source videos, Camera2 settings, detected points, and derived results together so sessions can be combined and recalculated later.

This document describes the current implementation and calls out requirements that are still open. An implementation review should check the open requirements explicitly rather than infer that raw capture files imply a fitted calibration.

## Capture setup and computer/phone roles

- The computer displays one full-screen target at a time. During capture it should not show controls or status over the target.
- The Android companion owns camera preview, still capture, 240 fps video capture, and timestamped Camera2 result metadata.
- The computer controls target changes and capture order. It sends progress and move/hold instructions to the phone. The phone has no touch controls that change the calibration target or camera position.
- A capture is associated with a camera pose estimated from the visible ArUco target. Keep the tripod still while the phone records a target sequence.
- Record requested and applied exposure, ISO, focus, crop, stabilization, white-balance and color-correction settings wherever Camera2 reports them. Do not substitute requested values for applied values.
- Save a copy of every displayed target, every source video or JPEG, the per-capture sidecars, and detected point arrays.

## Calibration outputs

### Camera geometry

Fit separate camera matrices and OpenCV distortion coefficients for:

1. Full-resolution JPEG stills at the selected safe JPEG size.
2. The actual 1280 × 720 constrained-high-speed 240 fps stream, including its applied crop and stabilization settings.

The monitor target uses known ArUco marker corners on the measured flat or cylindrical display surface. Fit each mode independently. Report the camera matrix, distortion, image dimensions, fit RMS, held-out pose errors, image coverage, edge coverage, and distortion-map stability. A physical tripod position is the validation group. Multiple target layouts captured without moving the tripod stay in the same group.

When both camera models are available, report the ideal undistorted video-to-still pixel mapping. Keep actual distorted-pixel mapping dependent on each mode's own distortion model.

Validation holds out all observations at one physical position, estimates pose from one subset of markers, and evaluates the remaining marker corners. A validated solution needs at least four distinct positions. The default target is 0.5 px RMS per mode. Require coverage of all nine image regions, sufficient corners near every edge, tilted views, and bounded leave-one-pose-out undistortion-map change. Three positions remain provisional.

### Effective blur / PSF

For 720p/240 fps, estimate an effective isotropic Gaussian blur from matched ArUco marker patches in the marker-target video after mode-specific undistortion. Rectify each marker independently and fit translation, scale, gain, bias, and sigma so small geometry errors do not dominate the blur estimate. The separately captured oriented-edge chart is currently not an input to this estimator.

Report sigma in pixels and FWHM in pixels, where FWHM = 2.35482 × sigma. Label this as effective display, sampling, ISP, and codec blur for this capture mode. Do not call it a lens-only PSF. The estimator returns `status: estimated` if it finds usable views; that status is not a quality pass and currently has no minimum number of independent poses. The synthetic sampling calibration below checks estimator response, but does not independently validate physical blur on held-out targets or positions.

The legacy 720p240 marker session yields a marker-patch capture-chain estimate of pose-balanced sigma 0.873 px / FWHM 2.055 px from 911 patches in 40 clips across 19 physical positions. Its pose-bootstrap 95% interval is 0.825–0.892 px; principal sigmas are 0.826 and 0.876 px. Repeated clips at one tripod position are grouped before aggregation. This raw fit includes target/display sampling, projective rectification, phone ISP, temporal video sampling, and H.264; it is not lens-only blur.

A same-mode, pose-specific synthetic sampling calibration now renders each exact target through the calibrated curved-screen camera mapping at known Gaussian sigmas, then applies the production marker-patch estimator. Small nonmonotone response reversals from corner quantization are corrected with isotonic regression (maximum correction across poses: 0.0168 px). Inverting all 19 measured pose medians gives renderer-equivalent sigma 0.776 px, FWHM 1.828 px, and pose-bootstrap 95% interval 0.727–0.806 px (FWHM interval 1.711–1.899 px). This is an effective renderer-domain estimate of the additional spread needed to match the capture chain after modeled sampling. It still combines display response, unmodeled ISP/video effects, and pose/model error; it is not an isolated lens PSF. The report and plot are [`psf-renderer-sampling-calibration-pava-20261204.json`](../artifacts/monitor-calibration/psf-renderer-sampling-calibration-pava-20261204.json) and [pose calibration plot](../artifacts/monitor-calibration/psf-renderer-sampling-calibration-pava-20261204.png). Four inversion tests cover small and large reversals, out-of-range values, and insufficient curve spread.

The separate screen-boundary edge-spread estimate comes from a different path: full-resolution stills resized to 960×540, not the 1280×720/240-fps stream. That estimator reports 0.690 px raw and 0.441 px median after its sampling-baseline correction and strict edge-profile filter (6 of 15 poses; pose-bootstrap interval 0.361–0.522 px). These values are not a same-mode disagreement and should not be pooled with the 720p240 estimates. Neither path establishes a lens-only PSF; physical sharp-pattern repeats remain necessary to separate blur sources and validate transfer.

A matched Ceres blur sweep directly tested these settings on the resized-still dataset (11 training poses, four held-out poses, four threads, identical view-response model, bands, stride, and iteration limit). The dataset's existing 0.40 px sigma gave 30.110 codes held-out-pattern RMS, 34.893 codes whole-pose RMS, and 0.196 px pooled / 0.217 px worst-pose held-out marker-grid displacement in 15.38 s. The still-path edge estimate of 0.441 px was close: 30.192 / 34.886 codes and 0.205 / 0.227 px, in 35.58 s. Applying 0.776 px from the 720p240 stream as a cross-mode transfer diagnostic worsened those metrics to 31.660 / 35.394 codes and 0.223 / 0.246 px, and took 102.19 s. This supports retaining 0.40 px as the still-renderer setting for this dataset; it does not identify physical lens blur. The [comparison plot](../artifacts/monitor-calibration/real-marker-direct-33ms-20261205/real-fit-blur-sweep/blur-sweep.png), [summary JSON](../artifacts/monitor-calibration/real-marker-direct-33ms-20261205/real-fit-blur-sweep/blur-sweep.json), and [repeatable plotter](plot_monitor_blur_sweep.py) link the result to each full fit report.

An end-to-end synthetic marker-projector fixture now checks the full marker detection, projective patch warp, and covariance-fit path. A sharp target rendered with the same perspective sampling produces an apparent sigma around 0.39 px; after applying an additional known 0.6 px Gaussian blur, the fit recovers about 0.60 px. This is the method's sampling/rectification floor, so values around or below 0.4 px cannot be interpreted as physical lens blur without a matched sampling baseline. The regression is `test_end_to_end_marker_psf_includes_projective_sampling_floor` in [`test_monitor_photometric_models.py`](test_monitor_photometric_models.py).

### Gray-level photometric response

The marker target contains gray swatches between markers. Rectify each swatch using the nearest matched marker and fit an end-to-end displayed-code-to-captured-value response by RGB channel. Report effective gamma, inverse exponent, offset, gain, relative channel gain, inverse correction, and sampled response values. This fit currently operates on the median of eight sampled H.264 frames, not on the lossless YUV photometric sequence.

This response is for the full monitor-camera chain. It does not independently identify monitor EOTF and camera response.

### Exposure and ISO response

When the startup photometric/noise checkbox is enabled, capture short 240 fps clips with the marker chart held unchanged at up to the first three distinct camera positions. Include base-ISO samples from one sixteenth through full exposure and a separate equal-exposure-product pair at a higher ISO when supported. Keep per-frame exposure and ISO results. Compare the same swatch across settings; fit each patch's free amplitude so screen brightness variation does not masquerade as exposure response. A provisional black-offset power law and relative-linear forward/inverse LUTs are now exported from the fixed-ISO exposure samples. Monotonic-spline comparison, held-out exposure/patch/clip/pose validation and confidence intervals remain outstanding.

The marker gray-swatch response and blur estimate are captured even when the checkbox is off. The checkbox controls the extra exposure/ISO clips and the additional flat-field/edge sequence below.

### Local viewing-angle response

Model monitor response at each visible screen location using the angle between
the camera ray and the local curved-surface frame. For every rendered camera
pixel, intersect its ray with the calibrated display surface, compute the
signed horizontal angle against the local surface normal and horizontal
tangent, and compute the signed vertical angle against the vertical tangent.
Do not use one angle at the display center for the whole pose. On a curved
monitor, a stationary camera sees a range of local horizontal angles across the
screen.

Start with two smooth shared functions of the local angles: an additive black
level shift `B(a,b)` and a contrast gain `G(a,b)`. Anchor them at normal
incidence (`B(0,0)=0`, `G(0,0)=1`) and begin with low-order terms in `a`, `b`,
`a^2`, `b^2`, and `a*b`. Fit black fields to identify `B`, then use multiple
gray levels to identify `G`. Compare intermediate gray levels against that
affine response; add a small angle-by-gray-level term only if held-out data
shows that a single gain does not explain grayscale response. Apply the local
response after displayed-code response and screen shading, but before camera
shading and effective blur. Use a relative-linear prediction domain when the
camera response has been inverted; otherwise label the fit as code-domain and
preserve the exact forward-model order in reports.

The capture design must separate display-angle response from sensor shading.
Keep monitor output, exposure, ISO, focus, and other camera controls fixed for
the angle sweep. Capture black and several gray flats from centered, left,
right, higher, and lower camera positions. Add re-aimed views from nearly the
same camera center so a screen patch moves over the sensor with little change
in its local viewing angle. Across the combined views, require overlap where
the same screen patch is observed at different sensor positions and where
different screen patches are observed at similar sensor positions. Fit
camera-image shading from repeated same-pattern views separately; do not let
that correction absorb the cross-pose viewing-angle effect. Hold out complete
physical camera positions for validation.

Report local horizontal and vertical angle coverage, black-level shift and
contrast-gain surfaces with their units and normal-incidence reference,
sample counts by pose and displayed level, the camera-shading/view-angle
identifiability and coverage diagnostics, and held-out-pose photometric error.
Compare against the current per-pose affine and center-angle models, and
include zero-flow prediction error as a diagnostic so broad photometric changes
are not mistaken for geometry. Do not mark the model calibrated until it
improves held-out prediction without degrading geometric marker validation.

**Current implementation status:** the existing shared view-response utility
still provides the older one-center-angle baseline. A separate local-angle
utility now computes signed per-pixel surface angles, fits the anchored
black-shift/contrast-gain basis, and applies it in the synthetic renderer and
both SciPy and native Ceres direct fits. Ceres evaluates the fixed response at
each blur sample, before camera shading and blur. A four-pose synthetic test
with an exact response model reduced held-out image RMS from 4.20 to 0.182 code
and held-out truth-grid RMS from 0.0293 to 0.00111 px; the angle-aware solve
took 0.11 s on two threads. The Ceres run reached the configured iteration
limit, so this is a native implementation/recovery check, not a convergence or
physical accuracy claim. A second fixture rendered at 2× sampling and added
2-code per-frame noise before an eight-frame average. Both Ceres fits
converged; the angle model reached 0.906 code held-out RMS and 0.00666 px
truth-grid RMS, against 3.77 codes and 0.0257 px for the identity-response
fit. The production capture adapter now extracts black/gray samples with
per-pixel local surface viewing angles, alternates the anchored response with
the shared screen/sensor shading fit, and reports whole-pose held-out code
residuals. A real result remains unavailable when its required captures are
absent; when captures exist, it is `estimated` only if every physical-pose
fold scores and pooled held-out prediction improves over identity. This is
conditional on the marker-derived ray map and does not replace the crossed
design that changes sensor position while holding view angle steady. Treat
synthetic/native optimizer results as software validation, not physical
accuracy evidence. The reproducible synthetic comparison and
rendered outputs are in
[`synthetic-native-local-angle-20261204`](../artifacts/monitor-calibration/synthetic-native-local-angle-20261204/validation.json)
and
[`held-out local-angle preview`](../artifacts/monitor-calibration/synthetic-native-local-angle-20261204/heldout-local-angle-comparison.png).
The supersampled/noisy scenario and preview are in
[`its validation report`](../artifacts/monitor-calibration/synthetic-native-local-angle-20261204/supersampled-noisy/validation.json)
and
[`its held-out comparison`](../artifacts/monitor-calibration/synthetic-native-local-angle-20261204/supersampled-noisy/heldout-supersampled-noisy-comparison.png).

### Spatial screen/camera shading

The photometric sequence displays a black field (code 0) and six full-screen gray fields with code values 16, 48, 96, 144, 192, and 232. Capture the actual 1280×720 constrained-high-speed 240 fps H.264 path at the fixed base exposure and ISO for every field and the edge chart. Retain the target, production video, pose, applied profile and frame metadata. A normal-session lossless YUV capture is an additional diagnostic with its own profile; it cannot replace the production recording. Use overlapping camera poses so screen regions are observed at different camera-image locations. The black field provides an anchor for local angle black-level shift and camera black offset; it does not by itself separate them. The flat-field fitter estimates provisional screen and camera shading maps with explicit normalization and ambiguity notes.

**Current implementation status:** `monitor_photometric_models.fit_shading` decodes eligible flat-field captures, registers/samples them in screen and camera coordinates, and fits level response plus separate 64×36 screen and camera maps in log space. It uses a Laplacian smoothness penalty (weight 0.08) and fixes the multiplicative gauge by setting each map's mean log value to zero. It reports map overlap/coverage and leave-one-physical-pose-out prediction. The result is `estimated` only when held-out validation and cross-pose identifiability/coverage checks pass; otherwise it is `provisional` or `unavailable`. Synthetic tests cover known-map recovery and the single-pose ambiguity. No real `photometric-captures.json` or flat-field sequence is present in the available sessions, so real shading calibration remains unvalidated.

`fit_local_angle_response_from_captures` now consumes the same black and gray fields per processing profile. It derives signed horizontal/vertical local angles from each marker-PnP ray map and monitor surface, fits the normal-incidence black anchor and black-field angle polynomial, fits contrast change from gray fields, then alternates angle correction with the screen/sensor map fit. The response is applied to emitted signal before the camera shading map: `observed = blackCode + cameraMap*(signal + B(a,b) + signal*D(a,b))`, where `B(0,0)=0` and `D(0,0)=0`. Whole physical poses are held out; the report includes baseline/corrected code RMS, bias, tails, sample count, per-pose scores, and design conditioning. `localAngleResponseModel` is exported as its own renderer model and stays unavailable when captures are absent. A four-pose synthetic capture fixture reduced held-out RMS from 3.085 to 2.716 luma codes (12.0%); three of four pose folds improved while one slightly degraded, and pooled absolute bias decreased. This tests the capture fitter and fold logic, not the physical monitor response. The physical response remains unvalidated because available real sessions contain no captured black/gray sequence. The black capture anchors only the combined monitor/camera/encoder signal path; it does not separate monitor black lift from camera black offset.

[`Synthetic capture-fit validation report`](../artifacts/monitor-calibration/synthetic-capture-local-angle-20261204/validation.json)

### Intensity- and gradient-conditioned residual noise

The additional edge chart contains multiple intensity levels and horizontal, vertical, and diagonal step edges. For each field and edge chart at up to three distinct positions, capture a 1.5 second constrained-high-speed 240 fps H.264 production clip first. As a separate diagnostic, attempt a normal Camera2 session with a `YUV_420_888` `ImageReader`; save every acquired Y, U, and V plane buffer losslessly with its row stride, pixel stride, and sensor timestamp, using zlib compression. The `.zlib` file starts with the big-endian `YUV1` magic, width, and height. It then contains repeated big-endian frame timestamps and plane counts, followed by each plane's row stride, pixel stride, byte count, and exact buffer bytes. Record diagnostic failure without discarding the high-speed clip. Record ffprobe codec/profile/bitrate/pixel format/color tags and presentation timestamps when the executable is available. Preserve Camera2 capture-result timestamps and applied exposure, frame duration, rolling-shutter skew, sensor crop, active-array geometry and stabilization metadata.

The intended residual model is a generalized Gaussian distribution. Fit location, scale alpha, and shape beta conditioned on the expected captured intensity and signed horizontal and vertical gradients:

```text
alpha = alpha(I, gx, gy)
beta  = beta(I, gx, gy)
```

Allow X and Y responses to differ and allow their interaction. Do not reduce the predictor to gradient magnitude unless validation shows that the signed components and interaction add no useful predictive power. The predicted intensity and gradients should be computed from the rendered target after applying the fitted camera response and blur.

Estimate residuals against an aligned reference built from repeated frames, measure temporal correlation, and split validation by complete clips and physical poses. Report held-out negative log likelihood, interval coverage, and results by intensity/gradient region. Saturated, clipped, flickering, or badly aligned samples must be excluded or explicitly modeled. Keep per-channel fits initially and test whether cross-channel residual correlation requires a joint distribution.

**Current implementation status:** the fitter consumes decoded production video and fits a full normalized, quantized per-cell GGD likelihood conditioned on predicted intensity and signed X/Y gradients, using leave-one-out temporal references and leave-one-physical-pose-out NLL/interval coverage when enough poses exist. It compares constant, intensity-only, gradient-magnitude, signed-gradient GGD and directional-covariance Gaussian alternatives, and separates processing profiles. This remains a provisional scalar-luma model: the table is binned rather than a smooth tensor spline; clip-level bootstrap uncertainty, full temporal/cross-channel covariance and real-scene transfer remain incomplete. A separate provisional power-law camera response LUT is derived from fixed-ISO exposure bracketing; it has not passed spline or held-out validation. Exposure timing is reported as metadata-derived plus encoded-frame timing diagnostics; no validated per-pixel exposure timing map is currently exported. The available monitor sessions contain no photometric target manifest, so none of these models has been evaluated on physical photometric clips yet.

A deterministic synthetic recovery test varies both alpha and beta with intensity, signed X/Y gradients, and their interaction across four held-out poses. The binned fit recovered alpha and beta with 95th-percentile absolute errors of 0.328 and 0.126, and conditional GGD improved held-out NLL by 0.0309 nats/pixel over intensity-only GGD on 97.2% common support. Nominal 50/90/95% interval coverage was 0.500/0.898/0.949. An exploratory tensor-product B-spline candidate now projects full-likelihood cell estimates into a curvature-penalized surface. It has full held-out sample support and improves over intensity-only GGD, but its common-support held-out NLL (2.4356) is slightly worse than the binned conditional model (2.4327 nats/pixel). It remains a comparison candidate; the binned model stays the production default. Both results are synthetic only and do not establish physical-camera accuracy. See the [binned validation report](../artifacts/monitor-calibration/synthetic-conditional-ggd-20261205/validation.json), [smooth-surface comparison](../artifacts/monitor-calibration/synthetic-smooth-ggd-20261205/validation.json), and [fixture](test_monitor_photometric_models.py).

A second exploratory estimator fits the tensor spline jointly to the normalized GGD likelihood instead of projecting per-cell estimates. It caps fitting at 50,000 samples for continuous likelihood and 20,000 samples for each quantized cross-validation fit (the full-data diagnostic fit uses 50,000), with deterministic sample selection. For integer-code residuals, it minimizes quantized bin NLL; the likelihood is evaluated from exact GGD bin probabilities, with split-interval quadrature score derivatives for scale and shape and exact boundary derivatives for location. Continuous and quantized analytic gradients pass central finite-difference checks, including alpha 0.35–3.0 and beta 0.45–2.4. On two independent four-pose synthetic seeds with continuous intensity and signed X/Y gradients, 20,000 samples per pose, and residuals rounded to one luma code, joint fitting achieved held-out NLLs of 2.30492 and 2.29276 nats/pixel. The projected spline scored 2.30616 and 2.29390, the binned model 2.30792 and 2.29536, and intensity-only GGD 2.31355 and 2.29972. The joint fit improved over projection on every held-out pose in both seeds; 50/90/95% interval coverage was about 0.534–0.543/0.896–0.897/0.948. However, the projected spline recovered the known alpha and beta functions more closely: p95 absolute errors were about 0.184–0.204 for alpha and 0.062 for beta, versus 0.253–0.260 and 0.080 for the joint fit. Runtime was 43–45 seconds per 80,000-sample run. Keep both spline forms experimental and retain the binned model as production default until real clip/pose validation and broader robustness checks show that the small likelihood gain is useful. This is synthetic evidence only. Reports are [`seed 20261206`](../artifacts/monitor-calibration/synthetic-joint-smooth-ggd-quantized-20261206/validation.json), [`seed 20261207`](../artifacts/monitor-calibration/synthetic-joint-smooth-ggd-quantized-seed-20261207/validation.json), and the [repeatable evaluator](evaluate_joint_smooth_monitor_ggd.py).

A separate end-to-end alignment experiment passes the known conditional table into the native Ceres image objective. For each of three seeds, synthetic bursts used six frames per capture and six pattern bands; four poses trained the shared camera and poses 5–6 were completely held out. The injected independent-pixel GGD table made both `alpha` and `beta` depend on intensity, signed `gx`, signed `gy`, and their `gx×gy` interaction. Eight Ceres threads, the same capture seed, initialization, fit budget, and held-out-pattern scoring were used for each least-squares/GGD pair. The scorer evaluated both predictions under the same known quantized conditional likelihood:

| Noise seed | Held-out pattern NLL, LS | Held-out pattern NLL, GGD | GGD−LS NLL | GGD−LS RMS (codes) | LS / GGD runtime (s) |
|---:|---:|---:|---:|---:|---:|
| 20261207 | 2.21812 | 2.21423 | -0.00388 | -0.0064 | 16.5 / 69.0 |
| 20261208 | 2.19849 | 2.20623 | +0.00774 | +0.0240 | 16.6 / 66.0 |
| 20261209 | 2.20032 | 2.19620 | -0.00412 | -0.0097 | 16.6 / 64.5 |

Negative deltas favor GGD. The mean NLL delta was effectively zero (-0.00009 nats per frame observation), GGD won on two of three seeds, and its mean held-out RMS was 0.0026 codes worse. Training truth-grid RMS stayed near 0.02–0.03 px for both fits. GGD took 3.9–4.2× as long. It also produced lower whole-held-out-pose NLL and 0.18–0.43 px lower truth-grid RMS in these runs, but those poses retain deliberately perturbed marker-start extrinsics and were not locally refined, so that comparison is not independent geometric validation. These results confirm the conditional Ceres path runs with nonconstant alpha/beta, but do not show a repeatable same-pose texture-transfer advantage. Keep least squares as the faster baseline; retain conditional GGD as a separately scored candidate until more realistic noise, fitted rather than oracle tables, and real captures justify the extra cost. This experiment is synthetic-only. See the [three-seed aggregate](../artifacts/monitor-calibration/synthetic-ggd-conditional-alignment-20261206/seed-summary.json), [KPI chart](../artifacts/monitor-calibration/synthetic-ggd-conditional-alignment-20261206/seed-summary.png), the [first-seed preview](../artifacts/monitor-calibration/synthetic-ggd-conditional-alignment-20261206/ggd/fit-preview.png), each seed's [validation report](../artifacts/monitor-calibration/synthetic-ggd-conditional-alignment-20261206/validation.json), [second seed](../artifacts/monitor-calibration/synthetic-ggd-conditional-alignment-seed-20261207/validation.json), [third seed](../artifacts/monitor-calibration/synthetic-ggd-conditional-alignment-seed-20261208/validation.json), and the [reusable evaluator](evaluate_synthetic_ggd_alignment.py), [summarizer](summarize_synthetic_ggd_alignment.py), and [plotter](plot_synthetic_ggd_alignment_seeds.py).

#### Estimated-table alignment with exact synthetic references

The synthetic renderer now saves the continuous float32 image before camera-code quantization as `truthImagePath`, alongside the burst and rounded measurement. The estimated GGD table uses that exact reference when available, so residuals retain the sub-code phase needed by the quantized likelihood. On the first matched seed, fitting against only the rounded measurement had biased alpha high by 0.110 code on average; using the exact truth reference reduced that bias to -0.009 code. Across three seeds, weighted alpha MAE was 0.026–0.047 code (mean 0.0367), alpha bias was within 0.010 code, and weighted beta MAE was 0.0148–0.0195 (mean 0.0169). Thirty-six of 54 intensity/X-gradient/Y-gradient cells had enough training support; all other cells remain sparse and are interpolated by the optimizer's existing table evaluator.

The table was estimated only from four training poses and texture-01/02 captures (48 captures total); it was then fitted with native Ceres and scored on held-out textures at those poses. On the same held-out pixels and using each learned table for both fits:

| Noise seed | Alpha MAE (codes) | Beta MAE | GGD−LS pattern RMS (codes) | GGD−LS pattern NLL (nats/observation) | LS / GGD runtime (s) |
|---:|---:|---:|---:|---:|---:|
| 20261207 | 0.0260 | 0.0148 | -0.0030 | -0.00274 | 16.5 / 68.9 |
| 20261208 | 0.0471 | 0.0195 | +0.0348 | +0.01250 | 16.6 / 65.7 |
| 20261209 | 0.0371 | 0.0164 | -0.0147 | -0.00580 | 16.6 / 64.6 |

The mean RMS delta was +0.0057 code and mean NLL delta +0.00132, despite two of three seeds favoring GGD on both metrics. The median deltas were -0.0030 code and -0.00274 nats/observation. GGD took 3.9–4.2× as long. Its whole-held-out-pose scores were lower in these runs, but those poses retain intentionally perturbed starting extrinsics and are not an independent geometry test. The estimated table is now substantially better calibrated than the rounded-reference version, but it does not yield a repeatable same-pose alignment advantage. Keep least squares as the default and conditional GGD experimental. Exact float references, fits, common-likelihood scores, and the [aggregate KPI plot](../artifacts/monitor-calibration/synthetic-ggd-estimated-alignment-truth-20261204/seed-summary.png) are in the [three-seed report](../artifacts/monitor-calibration/synthetic-ggd-estimated-alignment-truth-20261204/seed-summary.json). See also the [exact-reference evaluator](evaluate_estimated_synthetic_ggd_alignment.py), [synthetic generator](synthetic_monitor_alignment_dataset.py), [known-noise runner](evaluate_synthetic_ggd_alignment.py), [summary tool](summarize_estimated_synthetic_ggd_alignment.py), and [plotter](plot_synthetic_ggd_alignment_seeds.py).

## Capture sequence

1. Show the generated ArUco target on the computer. Detect markers, estimate the phone pose, and wait for the existing calibration capture controller's stable-view condition. The phone status view carries progress/instructions; the computer target remains unobstructed.
2. At each accepted position, collect the mode captures: full-resolution JPEG still(s) and the base 1280 × 720, 240 fps H.264 clip. Save the exact displayed `target-NN.png`, each mode's `*-points.npz` (`object`, `image`, `size`, `pose` arrays), mode sidecars, and video/still media. A view's `pose` is the validation group identifier; multiple modes/layouts at one physical position share it.
3. If the startup checkbox is on, run the exposure/ISO bracket only for the first three distinct pose IDs. Keep the ArUco target unchanged throughout. The requested bracket consists of two shorter exposure times (approximately one quarter and one half of the base exposure, deduplicated and each bounded below to 100 µs) at base ISO, plus one approximately equal-exposure-product sample at the maximum supported ISO up to 4× base ISO. Each bracket clip is requested for 0.45 s. Persist the applied settings from Camera2, not just the requested settings.
4. Still at that pose, capture the optional photometric/noise sequence for the first three distinct positions. Generate exactly seven targets in order: six uniform `uint8` fields with codes `[16,48,96,144,192,232]`, followed by one 4-column × 3-row oriented-edge chart. The edge tile base codes, row-major, are `[32,80,128,176,224,56,104,152,200,40,120,216]`; orientations cycle vertical, horizontal, diagonal. For each tile, contrast is `min(96, max(24, min(base, 255-base)))`, with the tile split around its midpoint. Save the exact PNG before display, ask the phone to hold still, wait 350 ms after the display update, and request a 1.5 s capture at the base exposure, ISO, and focus.
5. For each of those seven targets, first capture a 1.5 s constrained-high-speed 240 fps H.264 production clip. Then attempt a separate normal Camera2 session with YUV_420_888 capture as an optional diagnostic. If it errors or yields fewer than ten frames, retain the reason and keep the production clip. Store the production video profile and frame metadata separately from the YUV diagnostic profile and metadata.
6. Write `photometric-captures.json` after every completed target with `status`, `pose`, and the ordered `captures` array. Each capture entry contains `target`, `targetPath`, production `videoPath`, capture and processing profiles, Camera2 frame metadata, ffprobe video metadata where available, separate diagnostic video/YUV paths and profiles, and any diagnostic error. If the sequence aborts, write `status: partial`, retain completed entries, and set `error`. In all cases restore the ArUco target before resuming the session; report restoration failure explicitly.
7. Resume guided position selection or unguided movement detection. A repeated pattern/layout at the same physical position remains in the existing pose group. On finish, write `calibration.json`, leaving original targets, captures, sidecars, point arrays, and partial manifests in place.

For routine fast capture, record one continuous 720p/240 fps H.264 clip per accepted pose. Show markers first, then 12 textures (two variants in each of six bands) and three boundary fields. A repeated display tag identifies each exact target. Discard frames near state transitions and select the middle 10 stable frames by default. Recover the ordered sequence when incidental tags are detected, and retain valid states if some cannot be read. Use the camera's native image axes for unguided pose estimation so arbitrary camera roll is preserved. Allow 20 with `--fast-frames 20`. Follow the direct targets with gray references at the base exposure and ISO, a shorter exposure at the same ISO, and an approximately matched exposure product at higher ISO when available. Change camera settings inside the same recording and retain the actual Camera2 applied settings. Save the original burst, the marker segment without re-encoding, the exact tagged images and hashes, and the half-open frame index ranges. Report missing target ranges and unsupported exposure changes explicitly. Fast capture collects 720p/240 fps data. The separate full photometric run provides both camera modes and the lossless reference data.

With `--full-photometric`, capture 30 multi-scale texture targets plus three explicit screen-boundary targets at each of the selected first three accepted poses. The texture order is 18 smooth textures (three variants at each of six overlapping bands), three selected inverted pairs, then nine sharper textures from bands 4–6. Append a uniform code-16 dark field, a uniform code-240 bright field, and a color-coded perimeter target: red top, green right, blue bottom, and white left, each against a code-128 interior. The perimeter is 2.5% of display height and 1.2% of display width, with a minimum thickness of two display pixels. The two uniform fields reveal emissive-screen pixels against static bezel/room illumination; the oriented color border identifies sides and remains useful after conversion to luma. Save each exact target PNG and SHA-256 before display. For each target, record a 0.75 s 240 fps H.264 production clip and then attempt a separate 0.70 s Camera2 lossless YUV diagnostic. Require at least 10 diagnostic frames; if the diagnostic fails, retain the production clip and record the reason. Persist `direct-alignment-targets/patterns.json` and `direct-alignment-captures.json` incrementally, preserve partial results on capture errors, and restore the marker target. In unguided mode, detected motion invalidates the entire attempt. Preserve the rejection reason and wait for a fresh one-second hold. Boundary extraction must prefer these dedicated captures when available and must not mix a black/white pair by averaging it before edge localization.

Convert saved sequences to the direct-fit schema with:

```bash
tools/project-env run python tools/prepare_monitor_alignment_dataset.py \
  SESSION/calibration.json SESSION/direct-alignment-dataset
```

The converter verifies target hashes and uses lossless YUV only if every included target has a valid archive, matching calibrated image dimensions, and compatible applied camera settings. Otherwise it uses the H.264 fallback for every pattern in the dataset, avoiding a mixed-processing fit. It samples the central 15–85% of each H.264 clip, stores selected luma frames plus a per-pixel trimmed mean, and derives initial per-pose extrinsics from the saved 720p240 marker points. It writes fixed scoring masks from the marker projection and a separate image-derived screen-footprint mask. In the generated dataset the marker intrinsics and PnP extrinsics are reference estimates, not ground truth. The direct-fit runner can consume the dataset and labels geometry changes relative to that marker reference; it must not report those values as absolute geometric truth. Original clips and exact target images remain referenced in the source session.

Each prepared capture's `processingProfileId` now follows the decoder actually used. H.264 observations use the `high-speed-h264` profile and video applied settings; lossless YUV observations use `lossless-yuv420-diagnostic` and the diagnostic Camera2 settings. This keeps response and conditional-noise calibration tied to its source processing path, including the all-or-nothing fallback. Regression coverage verifies exact-profile selection, shading precedence, and that H.264 and YUV identities remain distinct.

Guided mode proposes useful positions and accepts stable captures. `--unguided` mode accepts a novel, pose-estimable view after it has remained stable and suppresses duplicate views. Both modes use the same capture records and validation grouping.

## Direct-fit review viewer

`tools/serve_monitor_alignment_viewer.py` serves the local fit viewer. It supports capture sorting by final image RMS, 0–4 px/0–8 px edge RMS, and outline alignment; pose and pattern selection; global versus per-pose local fit; measured/predicted, signed/scored/excluded residual, absolute loss, shared-flow, scoring-mask, and boundary layers; and iteration stepping with a clickable training-loss curve. View modes are native camera, camera crop fit to the monitor region, and a head-on monitor-space unwrap. The unwrap projects output monitor pixels through the selected curved-screen pose and camera model, with neutral gray for screen regions outside the camera field of view.

The viewer has a separate exposure/ISO selector. Selecting a setting filters the pose and pattern lists to captures with those applied Camera2 values; `All exposure / ISO settings` restores the full dataset. The `Compare exposure / ISO` layout pairs the selected capture with another capture from the same physical pose and exact displayed target, and requires a different applied exposure/ISO pair. It shows both measured burst averages, a signed raw A−B difference at a fixed ±25.5-code scale, each capture's model-residual RMS/bias, and the scored-pixel A−B RMS/bias/95th-percentile difference. Pair KPIs use the shared pose scoring mask; comparisons are rejected if target identity or image dimensions do not match. The selected measured values are exposed in viewer state so comparisons do not infer settings from filenames. Scalar RMS/bias/tail KPIs, the clickable iteration curve, and a scored-residual histogram are available. The manual objective-slice control computes quarter-resolution, fixed-mask photometric RMS over two shared camera intrinsics at a time, with all other fitted parameters frozen; it visualizes the local basin around the selected fit. A real-pose image-space residual is diagnostic; only a measured boundary observation or synthetic truth is a reference for boundary alignment.

Each prepared acquisition has a unique `patternId`/`captureId`, while `targetPatternId` preserves the displayed target identity. This is required when the same target is repeated at different exposure/ISO settings; otherwise viewer records keyed by `(pose, patternId)` would overwrite one another. The unique key preserves the target's final name suffix, so smooth/sharp variant selection continues to work.

Direct, progressive, coarse-to-fine, and image-pyramid fits accept `--holdout-exposure-iso EXPOSURE_NS ISO`. The selected applied pair is excluded from fitting and reported separately with capture count, RMS, and signed bias; the viewer summary includes those KPIs. This measures transfer to a held-out camera setting but does not fit an exposure-specific correction. Synthetic leakage checks cover the direct and image-pyramid paths. No physical exposure-bracketed direct-alignment set is available for transfer validation.

A two-pose synthetic equal-exposure-product stress test used 8 ms / ISO 400 training captures and a held-out 4 ms / ISO 800 pair. The injected alternate-setting response was gain 0.8 plus a +12-code black offset. With no setting correction, held-out same-setting patterns reached 0.041 code RMS, but the held-out exposure/ISO pair remained at 15.42 codes RMS and +13.79-code bias. Then an oracle flat-field response was supplied for the held-out processing profile through the existing `photometricModelsByProfile` renderer input. On the same held-out direct textures, RMS fell to 0.286 codes and bias to +0.012 codes. The corrected and uncorrected fits had identical camera parameters and truth-grid error (0.00039 px pooled / 0.00040 px worst pose); the profile-aware fit took 1.62 s on Ceres with four threads. This confirms that profile-specific photometric response can correct the image transfer without moving geometry. The response is supplied from known synthetic truth, not learned from capture data; estimating it from the planned flat/gray exposure captures remains work. The real dataset still contains only 33.334 ms / ISO 100, so real exposure transfer is unvalidated. Report and previews: [`validation.json`](../artifacts/monitor-calibration/synthetic-exposure-profile-calibration-final-v2-20261204/validation.json), [`uncorrected exposure residual`](../artifacts/monitor-calibration/synthetic-exposure-profile-calibration-final-v2-20261204/heldout-exposure-example-uncorrected.png), [`profile-calibrated exposure residual`](../artifacts/monitor-calibration/synthetic-exposure-profile-calibration-final-v2-20261204/heldout-exposure-example-profile-calibrated.png), [`KPI chart`](../artifacts/monitor-calibration/synthetic-exposure-profile-calibration-final-v2-20261204/exposure-holdout-kpis.png), and [`repeatable evaluator`](evaluate_synthetic_monitor_exposure_holdout.py).

A four-pose combined-stressor run added an injected gamma of 1.35, 0.8 px effective blur, 2-code per-frame noise across eight-frame bursts, and camera/pose initialization errors. Separate gray fields estimated per-channel gamma as 1.348/1.347/1.350. On the held-out 4 ms / ISO 800 direct textures, applying this response reduced image RMS from 18.02 to 5.43 codes, close to the known-response control at 5.42 codes; calibrated and uncalibrated geometry parameters were identical. The held-out physical pose still had 0.971 px truth-grid RMS (1.060 px worst), above the 0.5 px target. This confirms response transfer under this synthetic stress combination but does not pass geometric accuracy. The report and visual artifacts are in [`synthetic-exposure-profile-combined-noise-v5-20261204`](../artifacts/monitor-calibration/synthetic-exposure-profile-combined-noise-v5-20261204/), including the [`held-out exposure KPI chart`](../artifacts/monitor-calibration/synthetic-exposure-profile-combined-noise-v5-20261204/exposure-holdout-kpis.png). The failed serialization attempts are marked incomplete in their own output folders and are not validation evidence.

`estimate_effective_photometry` now also exports a provisional grayscale renderer LUT for each exact `high-speed-h264|...` processing profile represented by the gray swatches. The dataset converter uses that response only for an exact profile match and only when a full flat-field shading model is unavailable; this avoids applying the gray response and a second level response on top of it. A synthetic calibration-transfer run fitted black level, gain, and gamma from independent uniform gray-field samples at 15 displayed codes over four pose groups, with 0.2-code sample noise. It did not use any direct texture samples to fit the response. On the held-out 4 ms / ISO 800 textures, RMS fell from 15.421 to 0.288 codes and signed bias from +13.791 to +0.035 codes, near the 0.286-code oracle result. The estimate recovered a black level of 11.943 and full-scale response of 204.028 codes against injected truth 12 and 204. Camera parameters were identical to the uncorrected fit; truth-grid error remained 0.000390 / 0.000400 px. Ceres converged in four iterations using four threads, taking 1.55 s for the gray-calibrated fit. This validates the software path on synthetic data, not physical exposure transfer; the real session has no matched gray-field exposure captures. The [validation report](../artifacts/monitor-calibration/synthetic-exposure-gray-field-profile-transfer-v2-20261204/validation.json), [gray-calibrated residual image](../artifacts/monitor-calibration/synthetic-exposure-gray-field-profile-transfer-v2-20261204/heldout-exposure-example-gray-calibrated.png), and [regression test](test_monitor_profiled_response_transfer.py) preserve the result.

A nonlinear transfer fixture injected an exposure-profile gamma of 1.35. Four separate gray-field pose groups estimated per-channel gamma as 1.348, 1.347, and 1.350. On unseen held-out textures, the gray-fitted LUT reduced RMS from 34.733 to 0.485 codes and bias from +34.268 to +0.324 codes; the oracle LUT reached 0.430 codes RMS. Geometry parameters remained unchanged, with 0.000390 / 0.000400 px pooled / worst truth-grid error. The Ceres fit converged in four iterations using four threads in 1.60 s. This adds synthetic evidence that the response path handles nonlinear gamma, while real gamma and exposure transfer remain unvalidated. See the [gamma 1.35 report](../artifacts/monitor-calibration/synthetic-exposure-gray-field-gamma135-final-20261204/validation.json) and [residual preview](../artifacts/monitor-calibration/synthetic-exposure-gray-field-gamma135-final-20261204/heldout-exposure-example-gray-calibrated.png).

A harder gamma-2.2 exposure fixture estimated per-channel gamma as 2.200, 2.197, and 2.204 from the same four-pose, 15-level gray-field design. The held-out texture RMS fell from 67.76 to 1.01 codes, with the oracle at 1.00 code; fitted bias was +0.75 code. The approximately one-code floor is also present with the oracle and reflects this quantized synthetic capture path, so the fitted response reaches the available image precision in this case. Camera parameters and truth-grid metrics were unchanged; Ceres converged in four iterations with four threads in 1.61 s. Report and [residual preview](../artifacts/monitor-calibration/synthetic-exposure-gray-field-gamma220-20261204/validation.json) / [image](../artifacts/monitor-calibration/synthetic-exposure-gray-field-gamma220-20261204/heldout-exposure-example-gray-calibrated.png).

Each direct-fit report now records `withinPosePatternSplit`: per-pose training and held-out pattern IDs plus capture counts. By default, smooth `texture-01/02` captures fit each training pose; other patterns from the same pose are held out. Sharp `sharp-01/02` patterns join the fit only when explicitly enabled. A synthetic regression corrupts only same-pose held-out observations and verifies that the optimized camera parameters and training loss do not change while held-out loss does, checking that the holdout is not leaking into the fit.

Shared-flow transfer has a 24-pose synthetic evaluation. For each pose, Farneback flow is estimated from 12 smooth training textures and applied to 18 unseen smooth/sharp captures. Pooled unseen smooth RMS fell from 2.486 to 1.116 code (55%); sharp RMS fell from 10.509 to 7.215 code (31%). Most poses had p95 flow magnitudes of 0.07–0.13 px and p95 cross-pattern spread around 0.03–0.04 px. Four difficult poses had p95 magnitudes of 0.56–0.85 px and smooth residual RMS fell from 4.64–6.23 to 1.27–1.39 code. This shows that a low-frequency warp shared across training textures explains part of the unseen residual. It remains a diagnostic: an unconstrained warp can absorb photometric and sampling errors as well as geometry, so these image-code improvements do not establish lower true pose error. The per-pose report and [pose 6 flow preview](../artifacts/monitor-calibration/synthetic-direct-progressive-24pose-localvalidation-20261204/shared-flow/pose-06-shared-flow.png) preserve the breakdown.

A real-data, all-pose flow evaluation used the matched 11-training/4-held-out pose fit. Fourteen poses had one unseen texture; one pose had no capture outside the flow-training pattern set. Flow was estimated from one training texture at 14 poses and two textures at one pose, then applied to the same-pose held-out capture. Pooled held-out RMS increased from 31.29 to 31.93 codes, with only 3 of 14 evaluated poses improving. Cross-pattern disagreement is not measurable for the single-texture flow fields, so the viewer now reports it as unavailable instead of a misleading zero. This evidence supports keeping real flow diagnostic and visualized, not applying it as an automatic correction. The per-pose report and flow fields are in [the real all-pose evaluation](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/real-fit-native-ceres-stride16-nfev8-matched-response/shared-flow-all-poses/shared-flow-report.json). The [pose-1 flow metric JSON](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/real-fit-native-ceres-stride16-nfev8-matched-response/pose01-heldout-flow-metrics.json) and [monitor-crop visualization](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/real-fit-native-ceres-stride16-nfev8-matched-response/pose01-heldout-flow-crop.png) preserve the observed behavior.

### Ceres thread scaling and GGD-alignment fixture

The native Ceres backend was compared at 2/8 threads on the same real direct-alignment fit (11 training poses, four held-out poses, fixed dataset and initialization). Runtime fell from 20.41 s to 13.17 s (1.55× speedup); final cost, training and held-out image RMS, and training/held-out marker-grid RMS were identical in the saved reports. On the six-pose synthetic GGD fixture, the GGD optimizer took 131.55 s at four threads and 70.47 s at eight threads (1.87×). Scoring the 8-thread result on the same held-out pixels and common known-GGD likelihood reproduced the four-thread result to numerical precision: same-pose held-out RMS 1.5563 codes and NLL 2.5356 nats/frame observation. This makes Ceres multithreading worthwhile for these CPU fits, though the synthetic GGD case remains above the one-to-two-minute development-run target.

That fixture uses an 0.8 px renderer sigma and a constant known GGD (`alpha=1.5` codes, `beta=0.8`), with four of six poses used for fitting and two complete poses held out. GGD and least squares reached comparable same-pose held-out texture scores: under the common known-GGD scorer, least squares was 1.5395 codes RMS / 2.5320 nats per observation, while GGD was 1.5563 / 2.5356. GGD's optimized held-out-pose truth-grid RMS was 3.90 px versus 4.30 px for least squares, but those held-out poses intentionally retain erroneous marker-start extrinsics and were not locally refined; they do not establish a general held-out-pose advantage. The experiment validates the constant-GGD optimizer path and thread scaling only. It does not test learned intensity/gradient-dependent alpha and beta inside the alignment objective, nor physical camera noise. See the [fit comparison](../artifacts/monitor-calibration/synthetic-ggd-alignment-robustness-20261205/validation.json), [common-likelihood score](../artifacts/monitor-calibration/synthetic-ggd-alignment-robustness-20261205/common-likelihood-score.json), [8-thread preview](../artifacts/monitor-calibration/synthetic-ggd-alignment-robustness-20261205/ggd-threads8/fit-preview.png), and [repeatable scorer](score_synthetic_ggd_alignment.py).

## Dataset reuse

The combiner accepts session directories or their `calibration.json` files. It reloads saved point arrays and sidecars, assigns globally distinct position groups across source sessions, refits the two camera modes, and recomputes the supported PSF and gray-swatch response outputs. It preserves source sessions and writes a new output directory. A combined result can be combined again with new sessions through its source lineage.

Require compatible camera identity/intrinsic metadata, monitor name and physical geometry, image dimensions, camera crop/stabilization profile, and focus. Exposure and ISO may vary. Load the photometric and direct-alignment sequence manifests and preserve paths to source clips, lossless-YUV diagnostics, exact targets, and target hashes when combining. Re-run the direct dataset converter after combining to produce one pose-grouped optimizer input.

**Current status:** the combiner reloads photometric manifests and refits the currently supported shading and conditional GGD models from original production videos and YUV diagnostics, keeping processing profiles separate. It also recomputes camera geometry and marker-chart effective PSF when marker source files are present, and displayed-code response when the saved targets contain usable gray patches. Camera response validation, temporal timing model, oriented-edge PSF, dynamic image formation and real-scene transfer remain unsupported. Sessions without marker videos and targets can contribute geometry points only; sessions without optional flat-field/edge manifests cannot refit those sequence-based models.

New captures are copied into the session folder before the Android copy is deleted. The desktop asks the companion for a SHA-256, streams the file to a temporary path, verifies the digest, atomically renames the verified copy, and only then requests deletion of the device copy. `media-transfers.json` records size, digest and deletion outcome. `dataset-integrity.json` is updated after each completed calibration view and covers that view's media, points, sidecars and displayed target plus the current calibration and transfer manifests. The combiner verifies every indexed path, size and digest before refitting. Older sessions without these manifests are accepted as `legacy-unverified`.

## Implementation handoff: required algorithms and data contracts

This section is the concrete work order for the next implementation agent. Keep capture and fitting separate: capture must preserve enough inputs to refit; calibration output must distinguish a fitted result from raw data being present.

### 1. Camera geometry and pose-group validation

- Refit the two modes independently with `cv2.calibrateCamera`, using the saved object/image point arrays and each mode's actual image size. Current fit flags are `CALIB_USE_INTRINSIC_GUESS | CALIB_FIX_K3`; preserve those unless an experiment documents a better model.
- The saved pixel coordinate convention is top-left pixel center `(0,0)`. Report `cameraMatrix`, OpenCV distortion coefficients, `imageSize`, `fitRmsPx`, and, for validated solutions, `pooledHeldOutRmsPx` across all held-out corners, `worstHeldOutRmsPx`, per-held-out-pose RMS/corner count, 3×3 image-zone coverage, L/T/R/B edge counts, view-normal spread, and leave-one-pose-out 95th-percentile undistortion-map drift.
- A validation group is one physical tripod/camera position. Never split individual corners, markers, or repeated target layouts into different groups. For each held-out position, fit geometry without that position; estimate its pose using alternating marker groups; score the withheld corners.
- Existing marker-capture pass criteria are: at least four positions; worst held-out RMS ≤ requested threshold (default 0.5 px); all 9 image zones occupied; at least 8 corners in each edge band; normal spread ≥20°; and map drift ≤`max(1 px, 2 × target RMS)`. Three positions return a provisional fit only. The report's `meetsTarget` is false for three positions. These criteria assess the marker solution and capture coverage; they are not the sole acceptance test for direct photometric refinement.
- If full-resolution and 720p240 solutions both exist, `videoToStillUndistortedPixels = K_still × inverse(K_video)` maps ideal undistorted video pixels into ideal undistorted still pixels. It does not map distorted pixels; use each mode's distortion model for those.

### 2. Effective blur estimator contract

- Input: each 720p240 marker target PNG and its associated 1280×720 H.264 marker video, plus the fitted 720p240 intrinsics/distortion.
- Decode eight frames sampled from 25% through 85% of the clip. Undistort each frame, take the temporal median, convert to grayscale, and detect the same ArUco dictionary (`DICT_5X5_250`) in target and capture.
- Match by marker ID. For every match, perspective-warp the expected target marker into the observed marker quadrilateral. Build a square local patch with marker side plus 0.45 marker-side margins, clipped to image bounds; ignore markers smaller than 8 px and patches not at least 16 px. At most 24 evenly spaced common marker IDs are used per view.
- Fit parameters `[sigma, dx, dy, scale, gain, bias]` by bounded nonlinear least squares. Initialize `[0.5,0,0,1,1,0]`; bounds are sigma `[0,2] px`, translation `[-1.5,1.5] px`, scale `[0.9,1.1]`, gain `[0.4,1.8]`, bias `[-100,100]` 8-bit codes. The expected patch is translated/scaled, Gaussian blurred with `sigma`, then transformed by gain/bias. Minimize `(prediction-observation)/255`; current max evaluations 25. Reject fit residual RMS ≥0.24 in normalized 0–1 units.
- A view contributes only with at least 8 accepted markers. Its sigma is the marker median. The final sigma is the median across contributing views; FWHM is `2*sqrt(2*ln(2))*sigma` (approximately `2.35482*sigma`). Preserve per-view and per-feature spread and residual metrics.
- The current implementation's output keys are `status`, `model`, `sigmaPx`, `fwhmPx`, `fwhmDefinition`, `kernelSupportRadiusPx`, `viewMedianSigmaP10P90Px`, `views`, `features`, `medianFeatureFitResidualFraction`, `method`, and `scope`. A production implementation should add source clip IDs, valid/rejected feature counts and reasons, plus a confidence interval bootstrapped by view. Do not infer a lens-only PSF from this effective capture-chain value.

### 3. Gray-code response and exposure fit

- The marker-target's nominal gray levels are `PHOTOMETRIC_LEVELS = [16,32,48,64,80,96,112,128,144,160,176,192,208,220,232]`. In each view, rectify each swatch using its nearest common marker transform and use the central half of the patch. A level needs at least 3 samples and a view needs at least 8 valid levels.
- For each view and RGB output channel, fit `y = offset + gain * (code/255)^gamma`. Current bounds: offset `[-32,100]` codes, gain `[40,400]`, gamma `[0.35,4]`; robust loss is soft-L1. Aggregate per-view parameters with medians and report P10/P90 spreads. Relative channel gain is each channel gain divided by mean RGB gain; inverse correction is its reciprocal. Include measured response medians and patch counts by input code.
- For exposure response, use Camera2-applied exposure and ISO, and define `e = (exposureNs*ISO)/(baseExposureNs*baseISO)`. For each physical patch independently fit a free amplitude `A`; jointly fit channel black level `b` and exponent `q` in `y = b + A*e^q`. The free `A` absorbs monitor patch brightness. Existing code requires at least 20 patches with 3 distinct exposure ratios per channel; robust loss soft-L1; black bounds `[-40,80]`, exponent `[0.15,2.5]`. Report equal-EV pair absolute residual median when present.
- Keep `displayed-code response` and `exposure response` as separate outputs: the former combines monitor EOTF and camera/ISP response; the latter estimates sensitivity with screen radiance held fixed. Neither alone identifies all physical stages.

### 4. Photometric sequence files and lossless YUV decoder

- The current per-pose folder contains `photometric-target-flat-000.png`, `photometric-target-flat-016.png` through `photometric-target-flat-232.png`, `photometric-target-edges.png`, the capture video, same-basename Camera2 JSON sidecar, optional `*-yuv420.zlib`, and `photometric-captures.json`. Preserve names as manifest paths, not only basenames, so session combination can resolve them.
- `.zlib` is one zlib/DEFLATE stream containing big-endian integers. Decompress first, then parse: 32-bit magic `0x59555631` (`YUV1`), 32-bit width, 32-bit height; then repeat until EOF: 64-bit sensor timestamp ns, 32-bit plane count, then for each plane 32-bit row stride, 32-bit pixel stride, 32-bit byte length, followed by exactly that many bytes. Java `DataOutputStream` uses big-endian byte order. Preserve the raw plane buffer bytes and strides; do not assume tightly packed rows or pixel stride 1 for chroma.
- This represents losslessly compressed *Camera2 YUV_420_888 output planes*. It is already processed by the phone ISP; it is not RAW Bayer sensor data. The H.264 file is only a concurrent/fallback reference and is lossy.
- `monitor_photometric_models.decode_yuv420_zlib` implements the decoder and validates the magic, dimensions, three plane descriptors, positive strides/lengths, buffer coverage, truncation, and strictly increasing timestamps. It preserves all three planes' bytes and layout while yielding sampled Y frames. Remaining: define and validate a Y/chroma conversion convention before fitting chroma or color response; never treat YUV as RGB or compare luma codes to the RGB gamma fit.
- For every target, store requested settings and Camera2-applied settings (exposure time ns, sensitivity ISO, frame duration, focus distance, crop region, stabilization, white balance/color correction where available), actual frame count, timestamps, selected source (`lossless-yuv` or `h264-fallback`), and fallback cause. Preserve partial target sequences and per-target errors.

### 5. Remaining shading and noise model work

The baseline shading and conditional GGD fitters already exist; do not rebuild them from scratch. `fit_shading` estimates separate normalized screen and camera maps from eligible flat fields. `fit_noise_ggd` fits a normalized quantized, binned scalar-luma GGD conditioned on predicted intensity and signed X/Y gradients, with temporal leave-one-out references and pose-held-out validation when enough independent poses exist. The remaining items below describe additional validation and model capacity needed to meet the full goal. There are currently no physical photometric manifests/clips in the available sessions, so software implementation and synthetic recovery do not count as physical-camera validation.

- **Shading: validate the existing estimator on physical multi-pose flat fields.** It decodes eligible captures, registers/samples them in screen and camera coordinates, estimates response plus separate smooth maps, normalizes their scale gauge, and reports overlap, coverage, and leave-one-pose-out prediction. Continue to reject display transitions and motion/exposure drift; retain residual maps and the map coordinate/normalization metadata. Six brightness levels help separate additive black offset from multiplicative shading. Never claim monitor-versus-camera separation without overlap of screen positions at differing sensor positions. The fitter's synthetic recovery and single-pose ambiguity tests do not substitute for the missing crossed physical capture design.
- **Noise: extend the existing binned scalar baseline and validate it on physical clips.** After geometry, response, blur, registration, and shading correction, define residual `r = captured - expected`. Keep a location `mu` as well as `alpha>0` and `beta>0`; don't force zero-mean residuals if measured bias remains. For a generalized Gaussian, use

  ```text
  p(r | x) = beta(x) / (2 alpha(x) Gamma(1/beta(x)))
             * exp(-(abs(r-mu(x))/alpha(x))^beta(x))
  ```

  Here `x` includes expected intensity `I` normalized to `[0,1]`, signed `gx` and `gy` gradients (define units and normalize them), and interactions. Fit separate X/Y directional terms and their interaction; test whether RGB/channel or cross-channel residuals need a joint model. A practical first model is a smooth tensor-product spline for `log(alpha)` and `log(beta)` over `(I,gx,gy)` with shrinkage, plus conditional `mu`; compare against a simpler intensity-only baseline. Enforce positivity through log parameters. Use the summed negative log likelihood with the complete GGD normalization term, not just an absolute-error objective.
- Build expected images from exact displayed PNGs passed through the fitted displayed-code response, effective blur, and shading model. Register frames before residual computation. Mask saturated/clipped pixels, display transitions, compression fallback when fitting the lossless noise model, unstable/moving frames, and invalid geometric regions; count and report every exclusion reason. Estimate temporal residual autocorrelation from repeated frames; if substantial, use block uncertainty/likelihood or state the independence approximation.
- Split by complete pose and clip before model selection. Report held-out NLL in nats/pixel, held-out NLL improvement over intensity-only baseline, 50/90/95% central interval coverage, alpha/beta/location maps or evaluable parameter grids, and sample counts/NLL by intensity and signed-gradient bins. Bootstrap confidence intervals by held-out pose/clip, not by pixel.

### 6. Output schema additions

Continue using `monitor-camera-calibration/v1` for existing reports. Add explicit top-level model results under the 720p240 mode; each result must have `status` (`estimated`, `provisional`, `unavailable`, or `pending`), `model`, `units`, `scope`, `sourceDatasetIds`, `sourceClipCount`, `sourceFrameCount`, `fitDiagnostics`, and `validation`. Use null values plus a `reason` for unavailable measurements; do not omit a requested calibration without explanation. Suggested fields:

```json
{
  "effectivePsf": {"sigmaPx": 0.0, "fwhmPx": 0.0, "confidenceIntervalPx": [0.0, 0.0]},
  "photometricResponse": {"channels": {}, "responseSamples": [], "exposureBracketResponse": {}},
  "shading": {"screenMapPath": null, "cameraMapPath": null, "normalization": {}, "heldOutError": null},
  "noiseModel": {"distribution": "generalized-gaussian", "conditioning": ["intensity", "gx", "gy", "gx*gy"], "channels": {}, "heldOutNll": null, "intervalCoverage": {}}
}
```

The snippet is a key sketch, not permission to report placeholder zeros as measurements. Store maps as sidecar arrays (for example NPZ) with shape/dtype/coordinate metadata in JSON. Include schema version for the model subdocument if its format changes.

### 7. Dataset combination behavior

- Input is one or more session directories or `calibration.json` files. Reject incompatible schema, camera metadata, display geometry, mode image dimensions, crop/lens/stabilization profile, or focus drift above 0.06 diopters. Exposure and ISO are allowed to vary and must remain attached to each clip.
- Combined reports flatten `combinedFrom` lineage back to original source session paths and assign nonoverlapping pose IDs. Resolve all associated media relative to its original session. Never rewrite, move, or delete source material. Output must be a new directory outside every source.
- Recompute geometry, effective PSF, marker-target gray response, exposure response, shading, and noise whenever their raw inputs are available. The shading/noise fitters already consume eligible photometric manifests and source videos/YUV; preserve their profile-specific outputs and validation diagnostics. The currently available legacy sessions have no photometric target manifest, so report those physical measurements as unavailable/pending with the reason. A manifest reference alone is not a recomputation.

### 8. Acceptance checks for the handoff implementation

1. A fixture with a synthetic known Gaussian blur and subpixel translation/scale/brightness changes recovers sigma within a documented tolerance; a sharp fixture returns sigma near zero; insufficient features return unavailable, not estimated.
2. Gamma fixtures with known per-channel offset/gain/exponent recover those values; exposure fixtures with varied patch brightness recover common exponent because each patch has a free amplitude. A missing applied ISO/exposure value is excluded with a reason.
3. YUV parser round-trips fixtures with padded Y rows and interleaved chroma pixel stride, rejects truncation/bad magic, and verifies all timestamps/frame counts against the manifest.
4. Capture simulation or device run demonstrates the sequence target order, requested settings, lossless-YUV success path, low-frame/error fallback path, partial manifest, and ArUco target restoration. No real-device verification should be claimed without a connected device run.
5. Shading synthetic fixtures recover known screen/camera maps up to the documented normalization and demonstrate that a single pose is non-identifiable. Held-out poses must not leak into fitting or hyperparameter selection.
6. GGD synthetic fixtures with parameters varying by intensity and signed X/Y gradients recover conditional parameters and beat the intensity-only baseline on held-out clips. Check NLL against the normalized PDF and report coverage/calibration.
7. Combiner fixtures prove all clips/targets/YUV references resolve after combining raw sessions and combined lineage; source folders remain byte-for-byte unchanged; invalid compatibility is rejected with a precise error.
8. Re-run existing static checks/builds for changed layers, record exact commands/results, and keep physical-device verification status separate from software validation.

## Output and provenance requirements

Every reported estimate should include its status (`estimated`, `unavailable`, or `provisional`), model, units, source view/clip counts, and method. Save enough provenance to reproduce it, including source dataset paths, point arrays, exact displayed targets, video clips, applied Camera2 metadata, and calibration software schema/version. Missing inputs or unsupported camera settings should produce an explicit unavailable result with a reason.

## Audit checklist

- [ ] Full-resolution and 720p/240 fps intrinsics/distortion are fit independently at their actual image sizes and crops.
- [ ] Held-out geometry checks split by physical position, not by individual marker or layout alone.
- [ ] Reported sigma/FWHM is effective capture-chain blur and states its scope.
- [ ] Gray-level response includes per-channel samples and applied exposure metadata.
- [ ] Exposure/ISO response uses applied settings and same-target comparisons.
- [ ] Flat-field sequence spans overlapping poses and estimates screen/camera shading with held-out validation.
- [ ] GGD alpha and beta are functions of intensity, gx, and gy, with X/Y asymmetry and interaction tested.
- [ ] Noise validation splits by clip and pose and reports likelihood, coverage, temporal correlation, and conditioning-region diagnostics.
- [ ] Raw targets, clips, sidecars, point arrays, manifests, and source lineage survive dataset combination.
- [ ] UI coordination keeps the desktop target unobstructed and reports capture stage/progress on the phone.

## Research notes: cover optics and direct image alignment

These are investigation ideas, not implemented corrections or measured properties of the Acer X34A.

### Monitor geometry prior and real-data sensitivity

The saved calibration identifies the display as Acer X34A, 3440×1440, with
XRandR/EDID dimensions 798×335 mm and a nominal 3800 mm radius. Acer's exact
part-number page confirms `UM.CX0EE.A01`, curved construction, and 3440×1440
resolution, but does not publish active-area dimensions or curvature. [Acer's parts
list] names LG Display panel `LM340UW2-SSA1` for the X34 family. The [exact
X34A retail listing] gives 3800 mm curvature; the [panel specification] gives
0.2325 mm pitch and 799.8×334.8 mm active area. Use one shared X/Y pixel-pitch prior of
0.2325±0.001 mm and a truncated-positive radius prior of 3800±150 mm. The
150 mm sigma is an intentionally weak experiment scale, not a manufacturer
tolerance. Keep the saved
EDID dimensions as measured evidence and report the 1.8 mm horizontal
disagreement; do not silently replace it with panel dimensions. The prior
definition is in [`monitor_geometry_prior.json`](monitor_geometry_prior.json).
The curvature source is a retailer listing, and Acer does not publish a
unit-specific curvature survey, so the prior must stay weaker than direct
per-unit measurement. The panel active area is a secondary module listing.
The listings also do not identify a cover layer or its thickness.

Acer's X34 family quick-start guide independently lists 0.233 mm pitch,
799.8×334.8 mm maximum screen size, 300 cd/m² typical brightness, and
172°/178° viewing angles at a contrast ratio of at least 10:1. This is useful
manufacturer evidence for the nominal geometry, but it is family-level data,
not an exact X34A unit survey. TFTCentral measured one related X34 sample at
36 white-field locations (center set to 120 cd/m²); the upper corners were up
to 29% darker, with most of the panel within 10%. That is a spatial uniformity
measurement from one sample, not a local viewing-angle response measurement.
Tom's Hardware reports visible luminance falloff, slight horizontal contrast
shift at wide angles, and stronger tint/light loss from above, but gives no
numeric angle-response table. Thus the online data supports a weak geometry
prior and the expectation that angle and spatial shading may matter, but it
does not support numeric priors for the local-angle gain or black-shift
coefficients. Keep those functions anchored at identity and constrain them
with captured multi-pose data rather than importing a guessed curve. The
structured source record is in
[`monitor_geometry_prior.json`](monitor_geometry_prior.json).

[Acer's parts list]: https://community.acer.com/api/v2/media/download-by-url?url=https%3A%2F%2Fus.v-cdn.net%2F6029997%2Fuploads%2FDSIFNBHWB0FG%2Fpredator-x34-monitor-acer-parts-26-part-numbers-list.pdf#page=1
[Acer's exact part-number specifications]: https://www.acer.com/ro-ro/predator/monitors/x34/pdp/UM.CX0EE.A01
[exact X34A retail listing]: https://business.currys.co.uk/catalogue/computing/pc-monitors/acer-predator-x34a-wqhd-34-curved-led-gaming-monitor/N164019W
[panel specification]: https://www.panelook.com/LM340UW2-SSA1_LG%20Display_34_LCM_parameter_24431.html
[Acer X34 family specifications]: https://global-download.acer.com/GDFiles/Document/QuickStartGuide/QuickStartGuide_Acer_1.1_A_A.pdf?BC=ACER&LC=en&OS=ALL&SC=PA_6&Step3=X34&acerid=636723129332596755#page=6
[TFTCentral X34 uniformity and viewing-angle measurements]: https://tftcentral.co.uk/reviews/acer_predator_x34.htm
[Tom's Hardware X34 viewing-angle measurements]: https://www.tomshardware.com/reviews/acer-predator-x34-34-inch-wqhd-curved-g-sync-monitor,4539-7.html

A fixed-radius real-data sweep used the same 11 training and 4 held-out poses,
shared center-angle photometric model, stride 16, eight Ceres iterations and
four CPU threads. At 3500, 3700, 3800, 3900 and 4100 mm, held-out texture RMS
was respectively 31.24, 30.17, 30.11, 30.37 and 31.59 code. Held-out-pose
overlay RMS was 0.209, 0.131, 0.196, 0.265 and 0.384 px (worst pose 0.223,
0.135, 0.217, 0.293 and 0.417 px). The 3800 mm candidate gave the best held-out
texture metric, while 3700 mm gave the best held-out geometry metric. This is
a fixed-value sensitivity sweep, not a continuous radius fit or an independent
final test. 3700 mm is only 0.67 prior standard deviations below the nominal
radius, so the held-out geometry preference is compatible with the deliberately
broad prior; it does not establish that the monitor's true radius is 3700 mm.
Runs reached their configured iteration limits; the metrics are provisional
and radius selection should not be made from them alone. They show
that the fixed radius hypothesis changes the real-data result and that
geometry and photometry trade off. The prior is reported separately from the
image objective. The complete comparison is
[`geometry-prior-comparison.json`](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/geometry-prior-comparison.json), generated by
[`evaluate_monitor_geometry_prior.py`](evaluate_monitor_geometry_prior.py), with
the [radius sensitivity plot](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/geometry-prior-sensitivity.png).

Follow-up fixed-radius sweeps refined the geometry minimum around this range.
With the same 11/4 pose split, the 3675 mm candidate reached 0.1173 px pooled
and 0.1177 px worst-pose held-out overlay-grid RMS. The 3660 and 3690 mm
candidates scored 0.1218 and 0.1229 px pooled, respectively; thus the nearby
tested values are within 0.006 px of the best observed score. The corresponding
held-out pose photometric RMS was 35.018 codes at 3675 mm and 35.070/34.979 at
3660/3690 mm. This favors a broad experiment region around 3.67 m for this
split, but the marker-derived overlays are not independent geometric ground
truth, and camera/pose/model errors can shift the apparent optimum. Keep the
published 3800±150 mm as the external prior; do not recenter it from this
single local validation minimum. Detailed runs are in
[`geometry-prior-finer-20261204`](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/geometry-prior-finer-20261204/),
[`geometry-prior-localmin-20261204`](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/geometry-prior-localmin-20261204/),
and [`monitor-geometry-prior-experiment-20261204.md`](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/monitor-geometry-prior-experiment-20261204.md).

A second sweep held the radius at 3800 mm and varied the shared pixel pitch,
scaling both active width and height together. The EDID 798×335 mm baseline
reproduced 0.196 px pooled / 0.217 px worst-pose held-out overlay RMS and
30.11 code held-out texture RMS. The panel-module nominal size 799.8×334.8 mm
gave 0.545 / 0.564 px and 30.83 code. The nominal pitch prior's −1σ and +1σ
sizes (796.36×333.36 mm and 803.24×336.24 mm) gave respectively 1.012 / 1.081
px and 1.703 / 1.795 px held-out overlay RMS. This shows strong sensitivity to
physical pixel scale; for this particular setup, the saved EDID size is the
better starting geometry than the secondary module listing. It does not
establish that EDID dimensions are physically exact: the sweep uses the same
marker-derived pose split and limited optimizer budget, and geometry can trade
against camera intrinsics and pose. The size candidates and Ceres fit reports
are in [`geometry-size-prior-20261204`](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/geometry-size-prior-20261204/), with a combined
[`radius and size sensitivity plot`](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/monitor-geometry-prior-sensitivity.png).
The image optimizer now supports an optional Gaussian prior on horizontal
monitor radius in the native Ceres backend. The radius is a shared parameter
for all captures, while the screen's physical width and height remain fixed.
The prior is reported in each `fit.json`, including its mean, standard
deviation, strength, fitted radius, and standardized residual. It is not
available in staged image-pyramid/progressive fits yet. Continuous-fit
initialization sensitivity was checked on the same real dataset and 11/4 pose
split. Starting at the published 3800 mm mean with a 3800±150 mm prior and
weight 1 returned 3800.1 mm; held-out pose photometric RMS was 34.893 codes
and overlay-grid RMS was 0.195 px, matching the fixed-3800 mm experiment. A
3600 mm start converged to 3650.8 mm with the same prior, with 35.095 codes
and 0.352 px held-out. Increasing prior weight to 4 moved that solution to
3678.1 mm and improved held-out scores to 35.013 codes and 0.311 px. Starting
at 3675 mm with weight 1 converged to 3693.0 mm and scored 34.975 codes and
0.292 px. The start-radius runs demonstrate local-minimum sensitivity: the
soft prior alone does not make joint radius/intrinsics fitting reliably
independent of initialization. For now, keep 3800±150 mm as the nominal prior,
use the fixed-radius sweep to initialize near the data-supported basin, and
compare held-out geometry and photometry separately. Details are in
[`geometry-prior-ceres-20261204`](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/geometry-prior-ceres-20261204/).

This experiment uses the smooth-pattern captures actually present in the
dataset (the CLI selected-band list is wider than the recorded pattern set).
The saved continuous fits use Ceres with four threads and up to eight
iterations, and held-out poses 12–15 were not used for optimization. They
disable held-out local pose refinement so the image metrics remain global.
The same pose split's fixed-radius validation favored 3675 mm for the
marker-derived overlay grid (0.1173 px vs 0.1963 px at 3800 mm), while held-out
photometry slightly favored 3800 mm (34.893 vs 35.018 codes). That tension is
why the online nominal remains a prior rather than a hard constraint or a
recentered manufacturing value.

### Display cover layers

The Acer parts list identifies the X34 family's LCD panel as LG Display `LM340UW2-SSA1`, Acer part `KL.34008.002`; Acer's X34 support page lists the X34 A manual. These primary Acer sources identify the part but do not describe the front optical stack. I did not find an accessible manufacturer document establishing whether this particular unit has an additional front plate, what materials are in the pixel-to-surface path, or the effective optical thickness. Do not assume the presence or thickness of a separate cover. See the [Acer X34 parts list](https://community.acer.com/api/v2/media/download-by-url?url=https%3A%2F%2Fus.v-cdn.net%2F6029997%2Fuploads%2FDSIFNBHWB0FG%2Fpredator-x34-monitor-acer-parts-26-part-numbers-list.pdf#page=1) and [Acer X34 support page](https://www.acer.com/us-en/support/product-support/X34/).

Refraction through a transparent stack can shift apparent pixel position as incidence angle changes. An exact flat-slab calculation with assumed `n=1.5`, 470 mm camera distance and the saved 720p focal length of 1051 px predicts image shifts of about 0.13 px per millimeter at 10 degrees, 0.26 px/mm at 20 degrees, 0.38 px/mm at 30 degrees, and 0.52 px/mm at 45 degrees. These are sensitivity values, not measured X34A properties. A sub-millimeter stack would likely contribute less than 0.5 px at ordinary angles, but could approach that target at a steep angle.

Anti-glare texture can scatter light and broaden or make the effective PSF anisotropic; coatings and separated interfaces can also change reflections, contrast, and ghosting. The front-of-screen stack is discussed in the [SID display technology review](https://sid.onlinelibrary.wiley.com/doi/full/10.1002/j.2637-496X.2012.tb00537.x), while the effect of cover thickness and viewing angle on parallax is demonstrated for touch displays in [EyePACT](https://www.mmi.ifi.lmu.de/pubdb/publications/pub/khamis2017imwut/khamis2017imwut.pdf). Those sources establish plausible mechanisms, not the construction of this particular monitor.

The synthetic [curved-monitor renderer](synthetic_monitor_geometry.md) now accepts optional homogeneous optical layers, using Snell refraction through concentric shells for the curved display and parallel planes for a flat one. A 1 mm, `n=1.5` example shifts the inferred screen coordinate by about 0.47 display pixels for a 45-degree ray. The renderer manifest preserves these hypothetical parameters. This model does not simulate anti-glare microtexture or scattering, and the layer defaults to absent.

A real-data sensitivity sweep used effective thicknesses 0, 0.5, 1, 2, 3, and 4 mm at fixed `n=1.5`, with the radius fixed at 3675 mm. Grouped leave-one-position-out marker fits selected zero additional thickness in all 19 folds; pooled/worst held-out marker RMS was 0.324/0.613 px, identical to the zero-thickness control. Because no X34A-specific stack data was found, the candidate grid is exploratory and is not a thickness prior. This result shows no measurable benefit from this simple refraction term in the available marker data; it does not establish that the screen has no cover layers. See the [full run](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/optical-layer-prior-sensitivity-3675.json) and [monitor geometry experiment notes](../artifacts/monitor-calibration/real-marker-direct-33ms-20261204/monitor-geometry-prior-experiment-20261204.md).

To determine whether this matters for our setup, capture the same sharp patterns at centered and lateral camera positions, then compare residual direction and magnitude against incidence angle and screen position. Estimate edge-spread/PSF changes at each view. Only add an optical-stack or effective pixel-surface term to production calibration if it reduces held-out-pose error; otherwise let the measured camera-to-display mapping absorb stable effects without claiming a physical glass model.

### Direct photometric image alignment

Candidate procedure: display multiple known patterns and record a **stationary → moving → stationary** tripod sequence. At each stationary interval, wait for stabilization and automatically capture repeated frames. Use the same displayed patterns before and after the move to estimate repeatability and detect photometric drift. Between intervals, the phone reports the next view while the computer shows only the target.

Candidate estimator: render the displayed pattern through the curved-monitor surface, camera geometry, blur, and photometric response. Jointly refine camera pose and small per-pattern translation/scale nuisance terms against the captured image residual. Retain the nuisance terms in the report so they cannot silently hide a geometry bias. Use stationary repeats to estimate noise and separate settling or exposure drift from view-dependent residuals; validate on held-out patterns and physical positions. Begin with a low-dimensional robust loss, then evaluate the previously specified intensity- and signed-gradient-conditioned generalized-Gaussian residual model after response and blur are calibrated.

Evaluate the refinement for its intended use: alignment of rendered overlays on unseen images. Show held-out image RMS, bias, tails, residual structure, likelihood calibration, and the displacement needed to align rendered and captured edges. Split holdouts by texture, exposure/ISO setting, and physical pose; measure repeatability and runtime. In synthetic scenes, report truth parameter and pixel-map errors as diagnostics, including exact and noisy cases and renders made with a different sampling or image-formation path. On real captures, report pooled and worst-pose marker RMS alongside the image results. Do not select or reject a direct fit from one geometric RMS threshold or from training photometric loss alone. If image agreement improves while marker RMS worsens, inspect the affected views, nuisance shifts, and residual flow before deciding whether the overlay is better.

Real-data validation is **partial and provisional**. The matched split uses the 2026-11-18 legacy capture session: poses 1–11 (21 views) for fitting and poses 12–15 (9 views) held out. The matched accepted-keypoint baseline has 0.406 px pooled / 0.570 px worst-pose training RMS and 0.609 / 0.751 px held-out RMS. The native Ceres response fit uses stride 16 and eight configured iterations; held-out smooth-image RMS was 30.11 camera-code values, versus 30.24 at initialization. A matched one-pass thread sweep at 1, 2, 4, and 8 CPU threads took 47.31, 20.41, 15.06, and 13.17 s wall time (15.61, 8.20, 4.73, and 2.97 s Ceres iteration-history time). Every run converged in four iterations and produced bit-identical reported camera and pose parameters, image RMS, and overlay metrics. Eight threads reduced total time by 12.6% relative to four and solver time by 37.1%; four threads reduced total time by 68.2% relative to one. The eight-thread run took about 1.20 s per training pose. This is one timing pass on the current host, so thread scaling should be treated as provisional. Its optimizer mapping differs from the accepted marker-PnP reference by 0.196 px pooled / 0.217 px worst-pose across held-out poses. This overlay displacement is a consistency diagnostic against marker-derived poses, **not** an independent measurement of true overlay accuracy. A center-angle fit without the same response modeling reported 38.09 held-out code RMS and 0.218 / 0.241 px held-out reference displacement; because the photometric models differ, this is not an isolated geometry comparison.

The legacy session has no photometric-capture manifest, repeated stationary pattern bursts, or exposure/ISO bracket, so it cannot validate calibrated response, blur, shading, or noise, nor same-pose held-out-pattern/exposure generalization. The current real split only tests unseen physical poses; it does not establish absolute subpixel accuracy or the requested 0.5 px real-world result. Those acceptance claims require the newer manifested capture procedures and independent repeated/held-out observations. The underlying reports are `keypoint-baseline-matched-split.json`, `real-fit-native-ceres-stride16-nfev8-matched/fit.json`, `real-fit-native-ceres-stride16-nfev8-matched-response/fit.json`, and the two- and eight-thread reruns under `ceres-thread-sweep/` in `artifacts/monitor-calibration/real-marker-direct-33ms-20261204/`.
