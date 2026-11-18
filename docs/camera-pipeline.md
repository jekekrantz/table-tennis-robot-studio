# Headless camera pipeline

The camera workflow is driven from the host with ADB and CDP; it does not need app-screen navigation. `tools/sweep_camera_settings.py` discovers Camera2 modes, starts each sweep case, and polls operation state. The native bridge still owns camera resources. An operation has an ID, current phase, terminal status, result and error; cancellation requests stop an active recording and run the normal camera cleanup.

## Read video timing

`tools/video_timing.py` reads stream metadata and each decoded frame's actual best-effort PTS using `ffprobe`. It does not infer times from a nominal frame rate. PTS and durations are integer nanoseconds, including nonzero start times and variable intervals. Missing and non-increasing PTS are reported. Sensor timestamps, exposure and rolling skew stay null unless a validated capture-result association is added; container PTS is not claimed to be sensor time.

```sh
python3 tools/video_timing.py artifacts/camera-settings-sweeps/2026-11-16-full/example.mp4 --output /tmp/video-timing.json
```

The reader reports codec pixel range (`limited`, `full`, or `unspecified`) and rotation metadata. `normalize_luma` requires an explicit range and bit depth. Coordinate helpers map encoded pixels through display rotation and a declared sensor crop, and have round-trip tests. Sensor crop coordinates must come from capture metadata; the reader does not invent a crop or camera model.

## Runtime and reproducibility

On this host, `/tmp/tt-table-sfm-venv/bin/python` has Python 3.11.7, NumPy 2.4.6, SciPy 1.17.1, and OpenCV 5.0.0; PyAV is absent. The M0 reader uses the installed FFmpeg `ffprobe` 4.4.2 directly, so no packages were installed and PyAV is not needed for this path. Host runtime versions are recorded in each run manifest. Android debug builds use explicit `ANDROID_HOME` and `JAVA_HOME` in the build command/environment.

## Capture operation API

From the WebView bridge, `TableTennisRobotStudio.automation.startCameraSweepCase(options)` returns `{accepted, operationId, status}` immediately. Poll `cameraSweepStatus(operationId)` every 250–500 ms. `cancelCameraSweep(operationId)` requests cancellation and cleanup. The compatibility `runCameraSweepCase(options)` remains available for callers that can await its result. A short probe retains the complete scalar CaptureResult samples in its sidecar; high-speed metadata sampling stride is recorded and must not be mistaken for encoded frame rate.

## Timing record

The `frame-timing/v1` schema is in `schemas/frame-timing-v1.schema.json`. Every frame has an encoded index, integer PTS/duration where available, an explicit timestamp base, and nullable sensor association fields plus confidence/uncertainty. Rotation and display dimensions are separate from encoded dimensions. No fixed frame duration or exposure is substituted for missing values.

## Calibration still probe and bracket

`tools/capture_calibration.py probe` meters the visible scene, locks measured focus, requests a 100 ms / ISO 100 Camera2 JPEG, and verifies the capture-result controls and exact image/result timestamp match. Only after a successful probe, `tools/capture_calibration.py bracket --probe <probe-sidecar>` captures three complete 25/100/250 ms groups at ISO 100. The burst uses a JPEG-only ordinary capture session, retains original JPEGs, and records requested/applied controls, white-balance values, sensor orientation, crop, focus and a geometry profile hash. Calibration still failure is explicit and never falls back to a preview screenshot.

Both commands start an operation that the host polls; Ctrl-C requests cancellation. A completed still is kept if a later still or operation fails. The bracket action rejects a probe unless the 100 ms / ISO 100 controls were applied and the JPEG timestamp exactly matched `CaptureResult.SENSOR_TIMESTAMP`.

```sh
python tools/capture_calibration.py probe --output artifacts/camera-pipeline/<run-id>
python tools/capture_calibration.py bracket --probe artifacts/camera-pipeline/<run-id>/<probe-id>.json --output artifacts/camera-pipeline/<run-id>
```

## Sol checkpoint status (2026-11-16)

M1 acceptance is withheld; see `artifacts/camera-pipeline/sol-m1-review-20261116/REVIEW.md` for exact missing gates and the reproducible registration diagnostic. A completed capture operation currently certifies request/control completion, not calibration geometry or motion quality.

The bracket keeps one JPEG-only session. `--time-budget` accepts 4–30 seconds (default 12); 45% is a separate soft capture target. Short budgets target two repeat groups, other budgets three. Scheduling estimates latency and stops between complete groups when the next group will not fit, returning `incomplete`. A hard timer requests cancellation; native release during stalled startup remains unverified. Ctrl-C waits for cleanup and downloads completed originals. Canceled, error and incomplete CLI runs exit nonzero; output files reject overwrites.

Video `rotationDeg` is clockwise and matches FFmpeg autorotation. ffprobe display-matrix angles are negated when reading them. Sensor-crop helpers use pixel centers consistently. The original M0 manifest's rotation interpretation is superseded by `corrected-video-timing.json` in the Sol review artifacts.

## Practical prototype acceptance (user update, 2026-11-16)

The earlier strict M1 registration blocker is superseded. IMU stability and a robust SIFT similarity fit now provide the two requested motion sanity checks. SIFT keypoint residuals remain diagnostics. The host checks at least 30 inliers in four image tiles and estimated corner movement under 0.5% of the 1024px image width; missing evidence is reported as unavailable. Raw IMU samples are downloaded alongside each capture sidecar. See `artifacts/camera-pipeline/m1-practical-20261116/manifest.json` for the passing device run.

The probe remains 100ms/ISO100. The bracket now selects the lowest advertised ISO candidate that accommodates the metered exposure within 250ms, then clips/deduplicates a quarter/middle/quadruple shutter group and repeats it. `exposureSelection` records that decision. Capture completion and both sanity checks must pass for CLI exit zero. Pixel-based pilot feedback will use M2's exposure evidence; fault injection and stalled-startup hardening remain tracked in M9.

## Prepare and inspect a saved bracket

### Visualize table-line filter responses

`tools/opencv_table_line_response.py` first converts each source to grayscale,
then applies a multi-scale, multi-direction OpenCV matched-filter bank for
bright lines from narrow to wide. Wider filters receive additional weight, and
the response grows with grayscale intensity contrast. `line_response.png` uses
a fixed scale across images so stronger contrast remains visibly stronger
between captures. It highlights bright line-like markings for inspection; it
does not classify pixels as the table's inside lines.

The same run also writes `low_color_variance_n15.png`. This separate response
is high where each 15×15 neighborhood has low variance across its Lab color
channels, so broad same-color regions appear bright and color boundaries appear
dark. Set a different neighborhood size with `--variance-window N`; even values
are rounded up to the next odd size. The response is saved separately from the
line filter output.

For the saved extrinsic-calibration capture dataset in this checkout, run:

```sh
python3 tools/opencv_table_line_response.py \
  artifacts/camera-pipeline/m1-practical-20261116 \
  --output artifacts/camera-pipeline/m1-practical-20261116-line-responses
```

The output contains one subfolder per input JPEG (including the probe and
bracket images). For a later capture run, pass that run's folder as the input
and choose a new `--output` folder. OpenCV's Python package (`cv2`) and NumPy
must be installed in the Python environment used to run the script. Images are
processed in parallel using 28 worker processes by default; pass `--workers 4`
to use a different number.

```sh
/tmp/tt-table-sfm-venv/bin/python tools/prepare_table_calibration.py capture.json --output artifacts/camera-pipeline/<fresh-run>/calibration
/tmp/tt-table-sfm-venv/bin/python tools/pyramid_direct_autocalibration_experiment.py prepared artifacts/camera-pipeline/<fresh-run>/calibration/manifest.json artifacts/camera-pipeline/<fresh-run>/fit --time-budget 60
```

Preparation preserves full source dimensions in each denoised exposure and writes independent evidence at six widths up to 2048. A gradient-dependent variance term accommodates subpixel registration noise at real edges. Support/variance/transient masks remain separate from RGB; unsupported preview pixels retain a real reference pixel, and fitting excludes them. Fusion is for inspection only. Current M2 fits are rejected and must not be used as calibration; see `artifacts/camera-pipeline/m2-checkpoint-20261116/REVIEW.md`. The camera was moved after the saved captures, so any live geometry requires a new capture.

## Standard static-bracket rendering baseline

Use `--reference-preview-only` to compare the original middle-exposure JPEG against the median of its repeats. Use `--exposure-fusion-only` for stock OpenCV Mertens fusion of the unwarped per-exposure medians. Both inspection modes retain all pixels and skip transient masking. Example:

```sh
/tmp/tt-table-sfm-venv/bin/python tools/prepare_table_calibration.py capture.json --exposure-fusion-only --output artifacts/camera-pipeline/<fresh-run>/standard-fusion
```

The former custom fusion caused visible contrast/halo artifacts and was removed. Rendering is now a standard-library baseline; fitting still receives independent exposure evidence and remains unaccepted at the M2 checkpoint.

### Local stripe evidence experiment

`tools/opencv_local_stripe_response.py` converts the input to grayscale and
searches six stripe widths (1–12 processing pixels) and 18 orientations. It
combines positive contrast against **both** flanks, similar flank intensities,
low variation along the stripe, and smooth flanks. The maximum score across the
filter bank becomes the response. This suppresses isolated step edges and
textured surroundings, but cables, net tape and other smooth bright stripes
can still respond. Occlusion, shadows and unequal surroundings can reduce true
stripe evidence.

```sh
/tmp/tt-table-sfm-venv/bin/python tools/opencv_local_stripe_response.py \
  /tmp/table-calibration-images --output artifacts/local-stripe-response
```

The tool defaults to 28 processes and a 1024-pixel processing width. Use
`--workers` and `--max-width` to change them; `--max-width 0` retains original
resolution, which changes the physical sizes covered by the pixel-width bank.
Each source gets `grayscale.png`, `stripe_response.png`, a side-by-side
`comparison.jpg`, and the unscaled float response `stripe_response.npy`.
The PNG uses one fixed scale across images and clips at response 0.25; the NPY
retains the actual scores. All operations use bounded local neighborhoods;
there is no fitted table pose, table mask, learned classifier or color prior.

### Independent bright / gradient / dark region responses and reference labels

`tools/opencv_boundary_region_responses.py` evaluates three adjacent rectangular
regions after grayscale conversion. `--bright-width`, `--gradient-width` and
`--dark-width` control their widths in processing pixels. `--length` is their
common length along the boundary. `--angle 0` places bright on the left and dark
on the right; angles increase clockwise. All response pixels refer to the middle
region, so the three maps remain spatially aligned. No orientation search or
combination of the three scores is performed.

The bright response is mean intensity times `exp(-mean gradient / smooth-scale)`;
the dark response uses one minus mean intensity with the same smoothness factor.
The middle response is the positive part of the mean signed Sobel derivative
for intensity falling in the selected bright-to-dark direction:
`max(-mean(gx*cos(angle) + gy*sin(angle)), 0)`. Opposite edges are suppressed;
adding 180 degrees reverses the accepted direction. The two smoothness scores
still use gradient magnitude so texture of either polarity is penalized.
Defaults are widths 5/3/9,
length 15, smooth-scale 0.05, processing width 1024 and 28 worker processes.
The output includes the original color file, grayscale, independent component
PNGs, all three response previews, float arrays in `responses.npz`, and parameters.
Gradient PNG values have a fixed 4× display gain; raw values use normalized
intensity per pixel. Other response PNGs map [0,1] to [0,255].

```sh
/tmp/tt-table-sfm-venv/bin/python tools/opencv_boundary_region_responses.py \
  /tmp/table-calibration-images --output artifacts/boundary-region-responses \
  --bright-width 5 --gradient-width 3 --dark-width 9 --angle 0
/tmp/tt-table-sfm-venv/bin/python tools/table_edge_region_ground_truth.py \
  /tmp/table-calibration-images --output artifacts/boundary-region-ground-truth \
  --responses artifacts/boundary-region-responses \
  --bright-width 5 --gradient-width 3 --dark-width 9
```

The second script derives region labels directly from reviewed, reliable inner
stripe-edge control spans in `ground_truth_annotations.json`. The matching outer
edge determines which side contains the stripe. Each edge gets an integer mask
(0 unknown, 1 bright-side region, 2 gradient region, 3 dark-side region) and a color
overlay. These are geometric support regions for the proposed filter; fixed
widths can extend past a narrow stripe. They do not assert photometric truth.

For the KPI, `evaluation_labels.png` uses 0 ignore, 1 nearby negative and 2 edge
positive. Edge tolerance is at least 1.5 processing pixels and expands to the
annotated endpoint uncertainty. An additional uncertainty band and other
annotated lines are excluded from local negatives. Unannotated distant background
is ignored. `report.json` contains per-image average precision, best F1 and its
threshold, precision/recall, pixel counts and macro average precision for each
independent response, plus the annotation checksum. Best thresholds are measured
on these same images and are descriptive, not held-out validation.

References are finite straight annotation spans, not surveyed geometry or dense
visibility masks. Occlusion inside a span remains a limitation. The first run
uses 41 inner-edge spans from 11 reviewed images. The evaluator uses the supplied
response orientation; ground-truth direction is used only to construct labels.

Add `-v` to `opencv_boundary_region_responses.py` to open an OpenCV window as
soon as the first result completes. Any key advances to the next completed
result; Q, Escape or closing the window stops viewing while computation continues
and all results are saved. Results appear in completion order with 28 processes
by default. The comparison shows color / bright response on top and gradient /
dark response below. This option requires a graphical desktop and a GUI-enabled
OpenCV installation (not `opencv-python-headless`).

The ordered pattern is also saved as `boundary_response.png` and as
`boundary_response` in the NPZ: bright-region response × positive falling-gradient
response × dark-region response. All factors use the same orientation and anchor.
`boundary_comparison.jpg` shows the color input beside this combined response;
`-v` displays that comparison as results complete. The combined PNG uses the
same fixed 4× display gain as the gradient PNG. Individual maps remain available
for diagnosing which condition limits the combined score.

The live `-v` viewer now displays `all_responses.jpg`: color source, combined
response and bright-region response across the top; grayscale, directional
gradient response and dark-region response below. Each component is also saved
individually as before.

Combined-response previews use `--display-gain 32` by default to make the product
of the three factors visible. Increase it, for example to `--display-gain 100`,
for fainter responses. The PNG and live panels clip after applying this gain;
`responses.npz` retains the unchanged raw scores for KPI evaluation. This
supersedes the earlier 4× combined-preview gain.

The dark-region score now also multiplies by the fraction of its pixels that
are green/blue or very dark. This color condition uses the original color input;
intensity, gradients and smoothness still use grayscale. Float HSV defaults:
`--dark-hue-min 70 --dark-hue-max 280` degrees, with
`--dark-min-saturation 0.2`; alternatively any hue qualifies when its value is at
most `--dark-max-value 0.25`. Saturation and value are in [0,1].
`dark_color_support.png` and its NPZ entry expose this fraction independently.
The dark-region panel and combined response incorporate it. These broad color
bounds are adjustable heuristics; lighting and white balance affect acceptance.

Color support now uses continuous sigmoid scores instead of binary acceptance.
Hue score decays smoothly outside the green/blue interval using circular angular
distance; saturation and darkness use sigmoid midpoints at the existing options.
The smooth OR `1 - (1 - hue_score*saturation_score)*(1 - darkness_score)` is
averaged over the dark region. Tune `--dark-hue-softness 25` (degrees),
`--dark-saturation-softness 0.08` and `--dark-value-softness 0.08`; larger values
produce gentler transitions. The earlier binary-threshold description is
superseded. No hard color decision is used in the response.

### Soft tabletop appearance model

`tools/opencv_table_surface_response.py` produces a standalone surface score:
soft green/blue hue affinity × saturation affinity × moderate-darkness affinity
× local grayscale smoothness. White markings lose color/darkness support;
neutral black objects no longer qualify simply for being dark. Values are
continuous affinities, not calibrated probabilities. Component maps, raw NPZ
scores, original images and comparisons are saved. `-v` opens comparisons as
results complete; 28 worker processes are the default.

```sh
/tmp/tt-table-sfm-venv/bin/python tools/opencv_table_surface_response.py \
  /tmp/table-calibration-images --output artifacts/table-surface-response -v
```

Edit `models/table_surface_color.json` or pass `--model another-model.json` to
experiment. `--window 7` controls the local smoothness support. The JSON records
manufacturer sources reviewed for the green/blue appearance prior. Parameters
are hand-set, not fitted to online image pixels. This is an initial model based
on product references, not a trained semantic detector. Other smooth green/blue
objects can score highly; faded surfaces, warm white balance and highlights can
score too low. There are no dense surface/background annotations here to claim
segmentation accuracy. The boundary script now uses the same color model formula
with its existing CLI color options; its region smoothness remains separate.

### Fitted model from downloaded and annotated photographs

The standalone surface script now defaults to `models/table_surface_gmm.json`,
which is fitted to actual pixel samples. The earlier hand-set model remains
available via `--model models/table_surface_color.json`.

The dataset and audit trail are in `artifacts/table-surface-training/README.md`:
14 downloaded photos, 13 annotated (9 train, 4 held-out), source URLs and hashes,
original bytes, decoded images, sparse positive/negative polygons, label masks,
annotation contact sheets, comparisons and a fit report. The model fits separate
regularized diagonal Lab Gaussian mixtures to surface and background samples.
The held-out evaluation is on marked patches only, not dense segmentation.
Shadowed and warm-lit green surfaces remain difficult; appearance alone cannot
reliably distinguish a table from identically colored barriers or vegetation.

```sh
/tmp/tt-table-sfm-venv/bin/python tools/train_table_surface_model.py
/tmp/tt-table-sfm-venv/bin/python tools/opencv_table_surface_response.py \
  /tmp/table-calibration-images --output artifacts/table-surface-learned-response -v
/tmp/tt-table-sfm-venv/bin/python tools/opencv_boundary_region_responses.py \
  /tmp/table-calibration-images --output artifacts/boundary-learned-response \
  --surface-model models/table_surface_gmm.json -v
```

The explicit `--surface-model` option replaces the boundary filter's HSV color
term with the learned color affinity, averaged over the dark-side support.

### Interactive response powers

The boundary script's `-v` mode opens a response window and a controls window.
Bright, gradient and dark power sliders apply `response ** power` to the raw
[0,1] region scores, then multiply the transformed scores. Powers below 1 boost
weak responses; powers above 1 suppress them. Slider positions divided by 100
are the exponent, with a minimum exponent of 0.01. Powers persist when advancing
to the next completed image. Filters are not recomputed when dragging sliders.

The combined preview defaults to gamma 0.4 and automatic contrast, scaling by the
99.5th percentile of positive combined scores. The gain slider adjusts brightness
logarithmically; gain 32 is neutral with automatic contrast enabled. Disable Auto
contrast to use fixed scaling across images. Gamma below 1 lifts weak responses.
Auto contrast can amplify weak noise and makes different images appear similarly
bright; raw scores remain available for quantitative comparison. The color
overlay also highlights the combined response over the original source.

Press N/Space (or another navigation key) to advance; Q/Escape stops viewing.
Press S to save `power_settings.json`, `powered_boundary_response.npy` and
`tuned_preview.jpg` for the current image. Original `responses.npz` is preserved.
Existing static PNGs are the unpowered baseline; tuned output is saved separately.
The sliders require GUI-enabled OpenCV and a graphical desktop.

Each region now also has Low/High clamp sliders (positions / 1000, in raw score
units). The transform is `clip((raw - low)/(high - low), 0, 1) ** power` before
multiplying the three factors. Lowering High boosts moderate scores and makes
all scores above High equal, preventing extreme highlights from dominating the
product. Raising Low rejects weak evidence. A minimum interval of 0.001 is
enforced. Component panels display the actual clamped and powered factors,
without the former extra gradient display gain. S saves the clamp limits with
the power settings, transformed NPY and preview. Clamps persist between images.
