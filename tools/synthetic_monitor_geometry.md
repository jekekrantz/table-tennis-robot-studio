# Synthetic curved monitor geometry

This tool has two related purposes:

1. Exercise the existing calibration optimizer with known curved-screen 3D points and projected 2D image coordinates.
2. Render arbitrary supplied images as captures from virtual camera poses looking at a flat or cylindrical monitor.

It uses the production `fit()` and `quality()` functions in `monitor_camera_calibration.py`; the optimizer tests do not substitute a separate fit implementation.

## Run the optimizer checks

```sh
tools/project-env run python -m pytest -q \
  tools/test_synthetic_monitor_geometry.py \
  tools/test_monitor_marker_template_refinement.py
```

Run the deterministic seven-position fixture as a report:

```sh
tools/project-env run python tools/synthetic_monitor_geometry.py fit-fixture --noise-px 0
tools/project-env run python tools/synthetic_monitor_geometry.py fit-fixture --noise-px 0.2
```

`--noise-px` is the standard deviation of independent Gaussian error on each measured corner coordinate, in camera pixels. The exact case has no coordinate perturbation. The 0.2 px case adds noise independently to X and Y. Both cases use a 3800 mm radius, 798 × 335 mm physical display, seven distinct views, and a 13 × 9 grid of square features spanning the screen. The poses place features near all four camera-image edges, so the complete production coverage gate is exercised along with RMS. The generated XYZ corners use the same curved-surface coordinate function as real calibration. The synthetic 1280 × 720 camera has known intrinsics and OpenCV distortion.

The report includes the training reprojection RMS, production grouped held-out RMS per pose and worst pose, fitted camera parameters, and differences from the known camera. It also reports `groundTruthHeldOutRmsPx` and `worstGroundTruthHeldOutRmsPx`: for each held-out pose, intrinsics are fitted from the other poses, pose is estimated from alternating marker quads using the simulated measurements, and the remaining quads are scored against their unperturbed projected coordinates. This separates calibration error from the injected measurement noise. `meetsRmsTarget` checks the worst clean-coordinate held-out RMS against 0.5 px. `fullQualityMeetsTarget` is the stricter production quality result, which also checks camera coverage, image-edge counts, view-angle spread and distortion stability. A fixture can prove optimizer RMS accuracy while failing one of those capture-coverage requirements; the report keeps the two outcomes separate.

The exact and noisy tests validate the projection and optimizer stages. They bypass optical image formation and corner detection, so they do not prove that a real detector can measure corners to 0.2 px or that the physical camera/display follows this model.

Verification on 2026-12-03: `tools/project-env run python -m pytest -q tools/test_synthetic_monitor_geometry.py tools/test_monitor_optical_layers.py` passed all 13 tests with the edge-coverage assertions enabled. The exact fixture reported 0.00002 px fit RMS and 0.00002 px worst clean-coordinate held-out RMS; the 0.2 px per-coordinate noise fixture reported 0.282 px fit RMS, 0.309 px worst measured held-out RMS and 0.044 px worst clean-coordinate held-out RMS. The full production quality gate passed for both fixtures.

The image-level synthetic test also renders the real curved-monitor ArUco target, sends it through the production burst selector, and fits the known marker patch image. It checks that the fitted corners are closer to the exact projections. A separate marker fixture adds blur, noise, and a gain/offset change around a known 0.6 px inward corner bias; the local affine template fit must recover the true corners within 0.5 px. These tests validate the image-refinement algorithm under controlled pixel formation, not the phone's full ISP or the real monitor capture.

## Render captures from an image

Create a JSON configuration. `display.pixels` must match the supplied image dimensions. All physical lengths are in millimeters, image coordinates use a top-left origin, and display Y increases downward.

```json
{
  "schema": "curved-monitor-render/v1",
  "display": {
    "physicalSizeMm": [798, 335],
    "radiusMm": 3800,
    "pixels": [3440, 1440],
    "opticalLayers": [
      {"thicknessMm": 0.5, "refractiveIndex": 1.5}
    ]
  },
  "camera": {
    "imageSize": [1280, 720],
    "cameraMatrix": [[1000, 0, 639.5], [0, 1020, 359.5], [0, 0, 1]],
    "distortionOpenCV": [-0.06, 0.015, 0.0004, -0.0003, 0]
  },
  "views": [
    {
      "name": "front",
      "cameraPositionMm": [0, 0, -900],
      "aimPointMm": [0, 0, 0]
    },
    {
      "name": "left-tilt",
      "cameraPositionMm": [-250, 80, -1000],
      "aimPointMm": [0, 0, 0],
      "sigmaPx": 0.6,
      "noiseSigma": 1.5,
      "gain": 1.0,
      "offset": 0
    }
  ]
}
```

Render the views with:

```sh
tools/project-env run python tools/synthetic_monitor_geometry.py render \
  path/to/image-shown-on-monitor.png \
  --config path/to/renderer-config.json \
  --output-dir /tmp/curved-monitor-captures
```

The input can be an 8-bit grayscale, BGR, or BGRA image. `cameraPositionMm` and `aimPointMm` specify each camera pose in the display frame; alternatively, provide OpenCV `rotationVector` and `translationVector`. The virtual camera uses the configured image size, intrinsics and distortion. `radiusMm: 0` selects a flat display. Positive radius values use the same cylinder convention as calibration.

Optional `display.opticalLayers` entries model homogeneous, contiguous transparent layers between the pixel plane and air. List layers from the pixel plane outward; each entry supplies `thicknessMm` and `refractiveIndex`. The renderer traces Snell refraction through parallel planes for a flat display and concentric cylindrical shells for a curved display. Leave the array empty when no layer model is justified. The renderer manifest stores the layer assumptions. This models geometric refraction only; it does not simulate anti-glare microtexture, scattering, polarization, or reflection.

Per-view `sigmaPx` adds an isotropic Gaussian blur after geometric sampling. `noiseSigma` adds independent Gaussian code-value noise, while `gain`, `offset`, and `background` allow simple output-level variation. These are explicit test effects and do not claim to model the phone's ISP.

Each output is a PNG named `capture-NN-name.png`. `render-manifest.json` records camera/display geometry, source-image SHA-256, poses, optional effects and the number of camera pixels mapping onto the screen. The ray-map tests check that known points projected forward through OpenCV map back to their source-image coordinates through the renderer's inverse ray calculation.

## Renderer model and limits

For every camera output pixel, the renderer removes configured OpenCV lens distortion, transforms its ray into monitor coordinates, intersects the ray with the cylindrical or flat display, and samples the supplied image with bilinear interpolation. This is the inverse of projecting the curved display surface into the camera and preserves the screen curvature across the field of view.

The renderer does not model monitor gamma/EOTF, monitor spatial nonuniformity, anti-glare scattering, camera demosaicing or ISP, rolling shutter, compression, exposure-dependent clipping, or the calibrated conditional noise model. Optical layer thickness and refractive index are user-supplied hypotheses unless measured independently. Those effects should be added only through independently measured models. Renderer accuracy proves the implemented coordinate transform and software path; it does not establish physical-device accuracy.

## Direct image alignment fixture

`synthetic_monitor_alignment_dataset.py` renders 21 known textures at each of three virtual tripod positions. Each texture has a stationary burst, a full-resolution average, a fixed scoring mask, and an exact target. The `supersampled-2x` capture mode renders twice the camera resolution, applies blur there, then downsamples by area averaging. The fitter predicts with one sample per camera pixel, so this fixture tests a sampling and blur mismatch. Both paths still use the same curved-display ray geometry; it is not an independent optical model. Zero-noise captures retain float32 values in the burst archive, avoiding an integer-quantization floor. Noisy captures store 8-bit frames.

Reproduce the wide-start noisy fit:

```sh
tools/project-env run python tools/synthetic_monitor_alignment_dataset.py \
  --output /tmp/monitor-direct-super2-noisy --display-size 480 200 \
  --camera-size 320 180 --poses 3 --frames 8 \
  --frame-noise-sigma 2 --capture-renderer supersampled-2x
tools/project-env run python tools/fit_synthetic_monitor_alignment.py \
  /tmp/monitor-direct-super2-noisy --output /tmp/monitor-direct-super2-fit \
  --initial-intrinsics 282 249 171.5 82 --coarse-to-fine
tools/project-env run python tools/serve_monitor_alignment_viewer.py \
  /tmp/monitor-direct-super2-noisy /tmp/monitor-direct-super2-fit/fit.json
```

With `--frame-noise-sigma 0 --frames 2`, the same commands produce the exact measurement fixture. At 320 × 180 pixels, the wide start has 15.11 px RMS displacement of a projected monitor grid. Direct joint fitting of six bands got stuck at 7.71 px and 37.44 code held-out texture RMS; the finest band alone got stuck at 12.62 px and 50.46 codes. Fitting the coarsest band first reached 0.14 px, and the subsequent joint fit reached 0.034 px and 0.98 codes in 6.67 seconds. The 8-frame noisy version reached 0.032 px and 1.32 codes in 6.59 seconds; burst mean noise relative to the synthetic truth was 0.87 codes. These are one deterministic seed and one starting error, so they establish a reproducible failure and recovery, not a general convergence rate.

The viewer combines the coarse and joint optimizer histories, labels the stage-specific training loss, and shows held-out texture image RMS and synthetic truth-grid overlay displacement separately. The regression test `tools/test_synthetic_monitor_alignment.py` covers exact and noisy supersampled captures and the wide-start staged recovery. The baseline fitter uses known poses and refines four shared intrinsics. The optional pose fit is described below. Flat-field response and shading models are now reused in the direct renderer when their applied processing profile matches the capture; exposure/ISO variation, GGD likelihood in the direct objective, independent holdout poses, and real-data validation remain open work.

For a true spatial image pyramid, add `--image-pyramid`; this combines camera-image resolution with monitor-texture frequency. The default levels are `--pyramid-factors 4 2 1`. Measured frames and burst averages are antialiased with `INTER_AREA`, masks use nearest-neighbor resampling, and camera intrinsics are rescaled with pixel-center coordinates. The fitter introduces the selected monitor bands gradually: for six bands the default stages use bands 1–2 at 4× downsampling, 1–3 at 2×, and all six at full resolution. Each level initializes the next, and the final optimizer stage always uses the original full-resolution data. Example:

```sh
tools/project-env run python tools/fit_synthetic_monitor_alignment.py \
  /tmp/monitor-direct-super2-noisy --output /tmp/monitor-direct-pyramid-fit \
  --initial-intrinsics 282 249 171.5 82 --image-pyramid --pyramid-factors 4 2 1
```

Intermediate reports are written under `pyramid-<factor>x/`; the root `fit.json` and review viewer use full-resolution camera parameters and include the per-level image size and KPIs. Synthetic exact curved-monitor coverage is in `test_image_pyramid_recovers_curved_monitor_geometry_and_viewer_uses_full_res_units`.

On the noisy 24-pose fixture (20 training poses, four untouched poses, 720 captures), a fixed-pose direct fit from `[282, 249, 171.5, 82]` remained in a poor basin: 14.46 px pooled / 15.15 px worst all-pose truth-grid RMS, 14.36 / 14.71 px on held-out poses, and 45.29 smooth / 109.52 sharp held-out image RMS in 41.8 s. The scheduled 4×→2×→1× spatial and pattern-frequency pyramid recovered camera intrinsics to `[262.447, 267.532, 159.501, 89.502]`; it reached 0.397 / 0.466 px pooled / worst truth-grid RMS, 0.386 / 0.456 px held-out-pose RMS, and 4.85 / 16.71 codes smooth / sharp held-out image RMS in 46.1 s. The extra coarse stages cost 4.3 s here. A free training-pose fit without a pose prior lowered image error but left 21.14 px held-out geometry, exposing principal-point/extrinsic ambiguity. Adding `--pose-prior-sigma 0.002 0.002 0.002 2 2 2 --pose-prior-weight-code 3` resolved that tradeoff: camera parameters reached `[262.481, 267.529, 159.481, 89.512]`, pooled / worst truth-grid RMS was 0.170 / 0.479 px, held-out-pose RMS was 0.388 / 0.479 px, and held-out smooth / sharp image RMS was 1.18 / 2.85 codes in 90.2 s. The prior is centered on the original marker poses at every pyramid stage. These are synthetic results, not physical-camera accuracy claims.

On the current real 15-pose / 30-capture dataset at 960 × 540, the matched direct fit and scheduled 2×→1× pyramid used the same six bands, 11 training poses, four held-out poses, view-response correction, stride 16 and eight-evaluation budget. Direct finished in 31.3 s with held-out overlay-grid RMS 0.206 / 0.229 px pooled / worst, held-out texture RMS 30.106 codes and held-out-pose image RMS 34.893 codes. The pyramid finished in 46.4 s at 0.206 / 0.229 px, 30.106 codes and 34.893 codes, respectively: no measurable real-data gain at this already good starting point. The matched marker-only refit uses the same 11/4 pose split, fitting on training captures then estimating each held-out pose from alternating complete markers. It gets 0.415 px in-sample training calibration RMS and 0.626 / 0.765 px pooled / worst held-out marker RMS; the held-out worst is pose 15. The saved marker correspondences under the accepted keypoint intrinsics give 1.696 / 2.879 px training and 2.343 / 2.875 px held-out pooled / worst pose reprojection RMS, for context. The earlier 0.362 / 0.560 px keypoint result is historical context from a separate model-selection run. Reports are `keypoint-baseline-matched-split.json`, `real-fit-pyramid-benchmark-direct/fit.json`, and `real-fit-pyramid-benchmark-band-scheduled-2x1/fit.json` beneath the captured dataset folder.

For pose refinement, `estimate_matched_monitor_calibration_uncertainty.py` bootstraps complete four-corner marker groups within each training capture, refits the marker camera model, and separately bootstraps each pose's marker groups. It adds repeated-capture pose dispersion when repeated images exist and recommends a diagonal global pose prior from the training-pose 75th percentile. On this 11/4 split, all 100 camera bootstraps converged; robust intrinsic sigmas were 0.190, 0.180, 0.202, and 0.137 px for fx, fy, cx, and cy. The recommended pose-prior sigmas were `[0.000464, 0.000244, 0.000201]` radians and `[0.0737, 0.0430, 0.0994]` mm for rotation-vector and translation components. Treat these as empirical regularization scales, not ground-truth confidence intervals: most poses have only two captures, and the marker-only camera fit has 0.410 px median / 0.431 px 95th-percentile calibration RMS.

Using those sigmas with `--fit-poses --pose-prior-weight-code 3`, the matched fixed-pose direct fit took 31.3 s and reached 30.106-code held-out texture RMS and 0.206 / 0.229 px held-out marker-referenced overlay-grid RMS. The free-pose fit took 73.6 s, reached 30.222 codes and 0.202 / 0.224 px, respectively; its training grid RMS changed from 0.184 / 0.199 px to 0.203 / 0.289 px pooled / worst. The matched free-pose 2×→1× pyramid took 95.5 s, reached 30.215-code held-out texture RMS, 34.895-code held-out-pose image RMS, and 0.187 / 0.206 px held-out marker-referenced grid RMS. Its training grid RMS was 0.197 / 0.284 px. Thus the pyramid improved held-out geometry by about 0.019 px over the fixed-pose direct baseline at the cost of 64 s, with essentially unchanged held-out photometric error; this is a small geometric gain, not evidence that the image pyramid materially improves photometric consistency on real captures. All real “grid RMS” values here are discrepancies against the accepted keypoint-calibration marker-PnP reference, not independent physical truth. Outputs are `keypoint-uncertainty-matched-split.json`, `real-fit-empirical-pose-prior-direct/fit.json`, and `real-fit-empirical-pose-prior-pyramid-2x1/fit.json` beneath the captured dataset folder.

### Reusing calibrated response and shading

Prepared direct datasets carry profile-matched flat-field models from `shadingCalibration`. The shared renderer applies the measured display-code response and screen shading in display coordinates, resamples through the curved-monitor camera map, then applies camera shading, black level, and the effective Gaussian PSF. The fitter and viewer use the same forward function, and the fit report records which processing profiles used a model. Missing or mismatched profiles retain the image-only response path.

The synthetic renderer accepts the same model schema so geometry can be tested with nonlinear display response and spatial screen/camera gain maps. `test_direct_fit_and_viewer_reuse_calibrated_flat_field_forward_model` starts with perturbed intrinsics and per-pose extrinsics, then reduces training image RMS from 3.93 to 0.072 codes and projected-grid error from 0.629 to 0.0098 px in 9.3 s; the viewer uses the same forward model. This validates model plumbing and optimization under known synthetic effects. It does not validate the fitted flat-field model against a physical camera or prove the response curve is a camera radiance linearization.

The progressive pattern set contains 21 lower-contrast smooth patterns and nine high-contrast sharp variants at the finer three frequency bands. The default stage order is broad smooth, overlapping smooth bands, all smooth bands, then sharp detail. Each stage initializes from the preceding solution. Sharp-pattern variants 1 and 2 enter training only in the last stage; variant 3 and the held-out whole poses remain scoring data. The synthetic 12-position run uses ten training poses and two held-out poses. On that run the first sparse-Jacobian attempt failed because its relative finite-difference perturbations were smaller than the image-map quantization. Grouping explicit absolute perturbations by independent pose axis restored the useful finite differences: the broad stage reached 1.16 code training RMS and 2.42 code held-out smooth RMS in 16.3 seconds, compared with about 55 seconds for the previous ungrouped Jacobian.

### Perturbed marker poses and shared intrinsics

The synthetic dataset can now perturb the initial marker pose with `--pose-error-scale` and scale the initial intrinsics error with `--camera-error-scale`. The fitter's `--fit-poses` option estimates three rotation and three translation values per pose along with shared `fx`, `fy`, `cx`, and `cy`. The scoring mask remains fixed from the start. `--intrinsics-prior-sigma FX FY CX CY` and `--intrinsics-prior-weight-code W` optionally constrain the shared intrinsics to the marker result; the reported image RMS excludes this penalty, while the objective curve includes it. `--pose-prior-sigma RX RY RZ TX TY TZ` and `--pose-prior-weight-code W` similarly constrain fitted poses to the original dataset marker estimates; rotation standard deviations are radians and translation standard deviations are millimeters. The same pose prior center is retained across pyramid and progressive stages. The prior standard deviations must ultimately come from marker-fit uncertainty, rather than the synthetic values below.

On a noisy three-pose fixture with initial pose perturbations and the original 2% focal-length starting error, keeping marker poses fixed left 9.26 code held-out texture RMS and 0.764 px projected-grid displacement. Joint pose-plus-intrinsics fitting reduced these to 1.31 codes and 0.044 px in 47.7 seconds. However, the fitted intrinsics alone caused 0.757 px grid displacement at the true poses, while fitted pose alone caused 0.752 px; those errors largely cancel in the three fitted views. This is a concrete identifiability warning: a low combined overlay error at training poses does not prove that the shared intrinsics will transfer to a new pose.

The 24-pose noisy fixture captures 720 patterns with 20 training and four distributed held-out poses. Its four-stage progressive fit took 108.4 seconds. Smooth held-out texture RMS fell from 2.19 codes after the broad stage to 1.19 codes after all smooth bands. Held-out sharp RMS fell from 9.79 to 7.59, then increased to 7.80 when sharp patterns entered training; training RMS rose to 4.41. Held-out pose RMS using the untouched marker pose estimate changed from 11.46 to 11.69 codes; using true held-out extrinsics it was 7.99 codes. Training-view overlay grid error is 0.041 px and held-out marker-pose grid error 0.426 px. Shared intrinsics-only and fitted-pose-only errors are about 0.28 and 0.30 px, so some cancellation remains even with 20 positions.

### Boundary residual experiment

The residual viewer showed a bright rectangular contour at the monitor edge. The scoring support was an initial-projection mask eroded by four pixels, so the optimizer did not score the outer edge. On the 24-pose synthetic data, smooth-pattern residual RMS was 7.7 codes in the 2–4 px band outside that support, versus 2.7 codes in the first 2 px inside and 2.2 codes deeper than 16 px. This confirms that the visible contour is concentrated at the projected monitor boundary.

The fitter now accepts `--boundary-band-px N` to dilate this fixed support by a selected margin while keeping the sample region fixed throughout optimization. A matched 4 px experiment took 123 s versus 108 s for the baseline. After local pose refinement, smooth boundary-ring RMS improved slightly from 4.59 to 4.47 codes and sharp boundary-ring RMS from 9.46 to 9.37, while smooth and sharp core RMS were nearly unchanged. Mean local truth-grid error shifted from 0.0387 to 0.0417 px, and unseen-pattern RMS from 5.62 to 5.81 codes. The small edge improvement does not justify making the broader support the default: this naive pixel term appears to trade away a little overall geometry/photometric agreement. A better next model should treat the projected screen outline as an explicit geometric observation or boundary likelihood, rather than merely adding more pixels to the image loss.

That contour observation is now implemented experimentally for per-pose local refinement. It averages the twelve smooth training captures for a pose, estimates a screen silhouette with Otsu thresholding and the largest connected component, then samples the signed-distance field at projected points along the known curved-display perimeter. It uses no synthetic truth masks. On the four held-out poses, the image-derived silhouette has 0.993–0.996 IoU against synthetic truth. A weight sweep (0, 8, 24 and 64 code units per pixel of contour distance) showed a consistent tradeoff: weight 8 changed mean boundary error only 0.643→0.638 px and mean unseen-pattern RMS 5.62→5.63 codes; weight 24 reduced boundary error to 0.610 px while unseen RMS rose to 5.88 and mean truth-grid error to 0.067 px; weight 64 reduced boundary error to 0.567 px while unseen RMS rose to 7.29 and grid error to 0.156 px. Keep `--local-boundary-weight-code-per-px` at its default zero unless the application explicitly prefers edge silhouette agreement over texture and whole-screen alignment. The segmentation has so far only been tested on the synthetic dark-background fixture.

The viewer now reports projected-outline signed-distance RMS in pixels at the selected optimizer iteration, alongside the image RMS for the inner edge, core, and outside-edge regions. The fitter also has an experimental shared-objective option, `--screen-boundary-weight-code-per-px W`. This estimates the silhouette from the training captures, samples the curved display perimeter against its signed-distance field, and adds that as a separately normalized geometric residual. It does not use a truth mask. Weight zero preserves the image-only fit.

Silhouette preparation now compares Otsu masks from mean brightness and robust across-pattern variation, preferring the candidate whose bounding-box aspect better matches the monitor. When marker projection leaves enough background visible, per-capture background offsets are removed outside the predicted footprint before estimating variation. This addresses bright, spatially nonuniform backgrounds and mild per-capture background shifts. If neither signal separates the screen, the dataset records the mask as unavailable and does not invent an edge observation. Synthetic tests cover a bright gradient, varying background levels, and a flat lossless stream with no usable boundary evidence. This still assumes the marker-projected footprint is close enough to identify background pixels and does not model arbitrary spatially changing illumination fields.

On a deterministic four-pose noisy supersampled fixture with three training poses and perturbed initial poses, the initial image-derived outline distance was 1.091 px RMS. Weights 0.5, 1, and 2 reduced it to 0.739, 0.730, and 0.705 px. Held-out photometric RMS remained about 6.06–6.12 codes and fitted-view truth-grid error about 0.488–0.494 px, with roughly 7.8 seconds per fit. This supports the term as a useful edge diagnostic and optimization signal, but does not yet justify a nonzero default: the sample is small, fitted-view geometric accuracy changed little, and the silhouette extraction assumes the monitor is the largest bright component against a darker background. The synthetic regression `test_shared_fit_can_use_observed_outline_as_an_independent_term` covers the optional shared term.

### Shared residual-flow diagnostic

`monitor_shared_flow.py` estimates measured-to-predicted Farneback flow independently for twelve smooth training variants at a pose, combines the vectors by a per-pixel component median, then applies normalized Gaussian smoothing within the fixed scoring support. The returned field is backward flow: the predicted image is sampled at output coordinate plus the field. `analyze_monitor_shared_flow.py` applies that one field to held-out captures at the same pose and saves vector fields, color previews, per-capture scores, and `shared-flow-report.json`. This is a diagnostic/correction preview, not a calibration update.

On the 24-pose fixture at the final progressive fit, four held-out poses had a median shared-flow magnitude of 0.31–0.46 px, compared with about 0.03–0.05 px on fitted training poses. The p95 disagreement between pattern-specific flow fields stayed near 0.04 px. Applying the shared field to held-out patterns pooled across the four held-out poses reduced smooth RMS from 5.57 to 1.33 codes and sharp RMS from 19.69 to 7.38 codes. This large common correction across unseen textures indicates that marker-start pose error is a substantial part of their residual; the remaining sharp error shows flow does not explain the photometric/sampling mismatch. It is not evidence that the underlying calibration parameters should be changed by this field.

The review viewer's “Shared residual flow” layer computes the field for the selected pose and optimizer iteration. Its KPIs show flow magnitude, cross-pattern disagreement, and the selected pattern's before/after RMS under the common warp. Held-out poses now fall back to their recorded initial marker pose in the viewer, matching the fit report; they no longer silently use the synthetic nominal pose.

To match deployment more closely, the fit separately refines each held-out pose using only its smooth texture variants 1 and 2, keeping the shared camera fixed. It then scores the remaining smooth and sharp patterns. Across the four held-out poses, this local pose step reduced mean all-unseen texture RMS from 14.20 to 5.62 codes and mean truth-grid displacement from 0.422 to 0.039 px, at about 1.7 seconds per pose. The sharp subset alone remains at 7.86 codes on average; held-out smooth texture error is about 1.20 codes. Three local optimizers reached their 24-evaluation limit, so these are bounded-run results, not necessarily converged minima. They show strong pose-correction benefit, while fine-pattern photometric mismatch remains.

With a closer starting marker solution (`--camera-error-scale 0.1`) and the same pose perturbations, an illustrative prior of `[0.8, 0.8, 0.3, 0.3]` pixels and 1 code RMS per standard deviation gave 1.48 code held-out texture RMS, 0.061 px combined overlay displacement, and 0.312 px intrinsics-only displacement in 29.0 seconds. Without the prior, the corresponding values were 1.38 codes, 0.044 px, and 0.400 px in 34.2 seconds. The prior reduces intrinsics drift at a cost in fitted-view image agreement. These are synthetic truth diagnostics, not a basis for selecting the real calibration without held-out physical poses and marker uncertainty.
