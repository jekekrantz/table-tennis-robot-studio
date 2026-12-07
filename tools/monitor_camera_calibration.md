# Calibrate against the monitor

From the project directory, run:

```sh
./tools/run_monitor_camera_calibration.sh
```

The launcher installs its Python packages in a private virtual environment on first use. It needs Linux with X11, XRandR, Python with Tk and venv, and a recent Android platform-tools ADB. On Debian or Ubuntu the Python system packages are `python3-tk` and `python3-venv`.

Enable Android wireless debugging and pair the phone with this computer. Unlock it and grant camera permission to **Monitor Camera Calibration** if Android prompts. The desktop guide installs the standalone companion if missing. It has a separate Android package and shares only the Camera2 implementation with Studio. Use `--install` to reinstall the current build, or `--install /path/to/apk` to use another build of this companion. If ADB does not discover the phone, append `--serial IP:PORT` using the connection port shown in Android's Wireless debugging screen.

Start around 40 cm from the monitor with the whole tripod on the desk. Use landscape for guided capture. Unguided capture accepts any roll angle. The computer shows just the calibration pattern. Install `xdg-screensaver` so the guide can hold the monitor awake until the session ends. Read the live view, movement instructions and progress on the phone. Leave the phone untouched. Once enough markers are visible and the image is steady, the guide captures both modes. It then shifts the pattern automatically when that adds coverage, or shows you the next tripod move. A new position needs a visibly different view before capture starts. Move the whole tripod to the floor if you need more space.

After the first view, the guide estimates your phone’s position and tilt from the visible markers. It picks another view using predicted image coverage and how much that view would help constrain the camera model. It favors sideways moves at the current tripod height and asks for a height change only when easier nearby views are unlikely to give comparable information. Move the tripod as shown on the phone, then turn it toward the monitor. The phone shows the remaining tripod movement in centimeters and how many degrees to turn, tilt or roll. These estimates update as you move. The cyan GOAL outline is a suggestion. The amber LIVE outline shows the current view and turns green when it is close enough. The guide also accepts a nearby steady view that adds enough tilt. It considers 27 pattern layouts and can capture up to two extra layouts from the same position when they are predicted to fill coverage gaps. Those extra layouts count as one tripod position for validation.

For a session without pose guidance, run:

```sh
./tools/run_monitor_camera_calibration.sh --unguided
```

Click **Start calibration** and keep the calibration pattern on the monitor. Move the camera freely. When at least eight markers give a reliable pose, the phone shows a one-second countdown over its fullscreen preview. Movement or loss of tracking restarts the countdown. During recording, the phone shows progress through the active capture sequence and tells you when you can move again. If the phone detects movement during capture, or the marker position has changed when checked at the end, the entire attempt is rejected and the tool waits for another steady view. The session keeps a rejection reason in `rejected-attempts/`. A saved view is skipped unless the camera roll has changed enough or another marker pattern is needed there. Different rolls at the same camera position and aim stay grouped for held-out validation. Press **Escape** on the computer to finish or **Space** to pause or resume.

The mouse pointer is hidden over the fullscreen target. **Escape** closes the target immediately. If a pose still needs the target, capture stops and the previous poses stay saved. Follow the remaining calibration stages and final results in the terminal.

The default fast capture records one 720p/240 fps clip per position. It includes a marker view, 12 textures across six scales, three boundary targets, and up to three gray reference samples at different exposure and ISO settings if the phone confirms those settings in the same clip. The tool reads the displayed target IDs in the recording and selects the middle 10 steady frames from each target. It keeps the original clip and the exact targets and frame ranges. Use `--fast-frames 20` to hold each target longer and use 20 frames. Once the phone says you can move, it can process and transfer the previous pose as you reposition.

Uncheck **Capture the fast 240 fps direct-alignment burst** to record geometry in both camera modes. Use `--full-photometric` for the separate, longer reference session with both modes, exposure and ISO brackets, repeated flat fields and edges, all 33 direct targets, and lossless YUV diagnostics. Fast capture needs FFmpeg to save the leading marker state without re-encoding.

The phone shows the current quality for both modes. After four distinct views, it shows the worst held-out error, coverage and distortion-map stability in pixels. The guide keeps offering views after the target is met. You decide when to finish. On the computer, **Enter** accepts the current view as soon as the target is visible and steady, **Space** pauses or resumes, **Right Arrow** skips and **Escape** finishes. If the accepted view is effectively the same as one already captured, it counts under that tripod position. The guide avoids suggesting completed views and goals you skipped or overrode for the rest of the session. The terminal prints the session time, capture count, quality and coverage for both modes, and the saved report path.

The Acer X34A profile defaults to a 3800 mm horizontal radius and reads the active width and height from the display. To override it, use `--radius-mm` or `--screen-mm WIDTH HEIGHT`. Other monitors require a radius override, with `--radius-mm 0` for flat monitors. To estimate a radius, hold a straightedge across the screen, measure the distance between the two contact points and the gap at their midpoint, and use radius = chord² / (8 × gap) + gap / 2, with all lengths in mm.

By default the program meters still focus at the first usable burst and locks it across both modes. For a calibration that matches a specific capture profile, pass `--photo-focus` and `--video-focus` in diopters. A fixed tracking focus can require more distance so the monitor remains sharp. The video defaults to 4000 µs and ISO 1000. Change these with `--video-exposure-us` and `--video-iso` if the monitor is too dark or clipped.

Each successful capture updates `artifacts/monitor-calibration/<session>/calibration.json`. It contains independent OpenCV camera matrices and distortion coefficients at native pixel resolution, reported Camera2 crop and focus, and the ideal undistorted video-to-still pixel mapping when both solutions are available. Each fitted mode also includes `camera2MappingComparison`: the fitted matrix is compared with the matrix predicted by Camera2 intrinsic metadata under a centered output-aspect-crop assumption. Its `impliedEquivalentSensorWindowPx` is only the sensor-coordinate scale and offset that would produce the fitted matrix; it is not a measured sensor readout crop, binning mode, or ISP stabilization transform. This distinction matters especially for the constrained-high-speed 720p mode, whose sensor-to-output mapping is not independently known. The still mode uses the largest safe JPEG selected by the phone helper, and the output records the actual dimensions and advertised JPEG sizes.

When 720p240 camera fitting succeeds, the output includes `modes.720p240.effectivePsf`: an effective anisotropic Gaussian covariance fit to locally rectified marker features from captured target videos. It reports the covariance matrix, principal sigma/FWHM axes and an equivalent isotropic `sigmaPx`/`fwhmPx`. The output also includes `orientedEdgeMtf` when edge-chart production clips are available. It forms an oversampled ESF from the saved curved/flat-screen ray map, derives the LSF and MTF, reports MTF50/MTF10 in cycles per undistorted camera pixel, rejects edges without adequate subpixel-phase coverage, and compares individual sampled frames with their temporal-median estimate. Pose-level bootstrap intervals require at least three physical positions. Both estimates include display pixels, sampling, ISP and codec, so they are effective monitor-camera models rather than camera-only optical measurements; edge MTF is measured in decoded luma-code units, not linear light.

Photometric ray maps use the same top-left origin and down-positive display Y coordinate as the generated target images and saved marker points, including for the curved-screen intersection. This keeps flat-field, noise and edge samples aligned with native display pixels.

Each 720p240 export includes `rendererModels.evaluatorContract` (`monitor-camera-evaluator-contract/v1`). Its model index records status, model name, units, scope, source IDs and counts, fit diagnostics, validation, and a JSON pointer to the full result. The contract provides numeric response-LUT, GGD, and conditional-noise reference vectors. The response evaluators reject out-of-range values by default; clipping must be requested explicitly. These software vectors check evaluator behavior, not physical camera accuracy.

The same mode also reports `modes.720p240.photometricResponse`, an end-to-end displayed-code response. It is not the camera response function needed to linearize radiance. A startup checkbox enables an additional photometric and noise sequence at up to the first three distinct positions. At each position it makes two complete passes in this order: black field 0, gray fields 16, 48, 96, 144, 192, 232, then the oriented-edge chart; then the same eight targets again. Each repeat has a distinct target image, video filename, and manifest index so display drift and repeat uncertainty can be measured. For every target, the phone captures the production 1280×720 constrained-high-speed 240 fps H.264 clip first. It then attempts a separate ordinary Camera2 `YUV_420_888` diagnostic capture. Camera2 cannot combine the constrained-high-speed session and the ordinary YUV reader in one capture session, so the diagnostic clip has a separate capture and processing profile. Failure of the diagnostic capture does not replace or invalidate the production clip. A YUV file that has an error or fewer than ten frames remains indexed as `rejectedYuvPath` and is excluded from fitting; its H.264 production clip remains eligible. The fitter decodes the production H.264 footage; older datasets with only YUV captures remain labeled as a separate legacy profile. When `ffprobe` is installed, sidecars record codec, bitrate, pixel format, color tags, frame timestamps and frame-type counts. Camera2 sidecars retain sampled sensor timestamps, applied exposure/frame duration, rolling-shutter skew, crop and stabilization settings. The current frame metadata is sampled, so it cannot establish one-to-one encoded-frame correspondence or detect every missing frame.

The marker-chart exposure bracket captures fixed-base-ISO samples from one sixteenth to the full exposure duration plus a separate equal-exposure ISO diagnostic. The fitter compares an offset-linear response, an offset power law, and a regularized monotone response LUT using applied exposure time and fixed-ISO patch radiances. It reports held-out exposure-level metrics and, when at least three physical positions have brackets, leaves each whole pose and its clips out in turn; a held-out patch's amplitude comes only from its applied base-exposure sample. Model selection uses common pose-held-out support when available and otherwise remains explicitly provisional. The selected response is exported as forward/inverse relative exposure-transfer axes with `response(1)=1`, a measured support range and rejected extrapolation; patch-specific code prediction remains `blackCode + patchAmplitude × response(exposureRatio)`. The black offset and free patch amplitude are fit from data, while the absolute radiance and common scale remain unidentified. Equal-product ISO samples are reported separately and never enter the fixed-ISO curve. Real brackets and an untouched session-level test are still required before renderer use. This response is separate from the end-to-end displayed-code response and is not labeled an absolute camera radiance curve.

The conditional luma GGD fit uses decoded 240 fps clips, predicted target features, six intensity bins, and signed X/Y Sobel gradients in normalized luma-code-per-pixel units. It retains every selected frame, excludes predicted and observed clipping, compares leave-one-frame-out with leave-one-temporal-block-out references, and reports pose-held-out NLL, residual bias, conditioning support and central-interval coverage. The fitted likelihood treats each 8-bit residual as a 1-code observation interval; the exported continuous PDF remains available for continuous-valued use. Pose-held-out model comparison scores constant, intensity-only, intensity plus gradient magnitude, full signed-gradient GGD, and a Gaussian directional-gradient covariance model on their shared supported samples. A separate diagnostic registers each sampled frame to the predicted target with a global translation, estimates robust global luma gain/offset, and reports spatial and temporal residual correlations before and after those corrections. The GGD fit continues to use the original unwarped frames because resampling changes pixel-noise statistics; corrected residuals are diagnostic evidence for global motion or brightness drift. Its exported evaluator interpolates location linearly and scale/shape in log space between supported feature cells, with an explicit sparse-cell fallback. When the paired two-pass capture is present, `fitDiagnostics.independentRepeatReference` reports same-pose, same-target, same-profile disagreement between repeat temporal medians by intensity; that disagreement includes scene and ISP drift and is not labeled as per-reference sensor-noise variance. The current source dataset has no repeat indices, so this diagnostic remains unavailable until new sequences are captured. Different Camera2 processing profiles are fit separately; real-data validation remains provisional until suitable clips are captured. Current exposure and rolling-shutter metadata are preserved, but a renderer-ready exposure start/midpoint/end model has not been validated.

The flat-field fitter estimates additive black level, gray-level response, and separate multiplicative screen/camera maps in log space. Both maps are normalized by zero mean log gain, which fixes the global scale gauge but does not by itself identify their separation. The report now includes a bipartite overlap diagnostic and leave-one-physical-pose-out log-luma error; a single pose is explicitly marked non-identifiable, and a fitted result is called estimated only when multi-pose overlap supports a connected decomposition, both map grids have at least 60% observed-bin coverage, and every held-out pose can be scored. Smoothness regularization is not treated as evidence of physical identifiability.

Each high-speed photometric clip also receives a separate sensor/encoded-clock audit. It reports sampled Camera2 timestamp intervals, frame duration and shutter metadata beside encoded frame count, presentation-time span and approximate rate. The count ratio is explicitly approximate and is not labeled a dropped-frame rate; sensor-to-encoded-frame correspondence, exposure start/midpoint/end and row timing remain unavailable without a validated join and sensor-row mapping.

The default threshold is 0.5 px RMS per mode. Use `--photo-target` and `--video-target` to change it. The success check holds out each physical tripod position and requires all nine image regions, edge coverage, tilted views and stability of the undistortion map. A result from three positions is provisional. Additional patterns at a single position can improve coverage, while new tripod positions provide separate viewpoints. Run time depends on how many viewpoints and retries are needed.

Original media and observations are saved under the session directory in `artifacts/monitor-calibration/`. `/artifacts/` is Git-ignored to keep large camera data out of source control; ignored files remain on disk unless separately deleted. New sessions write `media-transfers.json` with device-to-host SHA-256 verification before deleting the phone copy, and append a `dataset-integrity.json` index after each completed capture. The combiner checks indexed file sizes and hashes before reading a session. Older sessions without the integrity index remain usable but are reported as legacy/unverified. Marker videos and targets can support geometry and effective-PSF refits; noise and shading refits also require the optional flat-field/edge captures.

Final fitting refreshes hashes for `calibration.json` and session-level NumPy sidecars so the final report remains covered by the integrity index. For indexed sessions, the combiner rejects missing, changed, duplicated, unsafe, or unindexed input paths before fitting.

### Desk space limits

Enter how far you can move from the first position, in centimeters. For example:

```sh
./tools/run_monitor_camera_calibration.sh --left-right-cm 15 20 --down-up-cm 0 0 --closer-back-cm 5 10
```

This allows 15 cm left, 20 cm right, 5 cm closer to the monitor and 10 cm farther away. The tripod stays at its starting height, but you can still tilt the phone. Leave out any pair you do not want to limit. The guide uses the first reliably tracked pose as the reference, so start where you measured your available space.

### Recompute from saved sessions

You can combine compatible session folders later without recapturing any views. The tool reads the saved point arrays, Camera2 sidecars, production photometric clips, optional YUV diagnostics and exposure-bracket clips, then refits the supported models from original source data. Each source session remains intact:

```sh
./tools/run_combine_monitor_calibrations.sh \
  artifacts/monitor-calibration/20261118-152854 \
  artifacts/monitor-calibration/20261118-153210
```

Pass `--output PATH` to choose the result folder, and `--photo-target` or `--video-target` to change the held-out RMS targets. The combined report records its source sessions. You can later pass that combined report or folder along with newly captured sessions; the tool expands the saved source list and recomputes from the original point arrays. Source sessions must have matching camera identity and intrinsic metadata, monitor geometry, image dimensions, crop and stabilization profile, and focus within 0.06 diopters. Exposure time and ISO may differ. At least four distinct physical positions across all selected sessions are needed for a fully validated held-out result; shared position numbers across sessions are kept separate.

### Synthetic geometry optimizer and renderer

Run the deterministic synthetic checks with the project environment:

```sh
tools/project-env run python -m pytest -q \
  tools/test_synthetic_monitor_geometry.py \
  tools/test_monitor_marker_template_refinement.py \
  tools/test_monitor_corner_bias.py \
  tools/test_monitor_corner_refinement.py
```

The exact-coordinate 3800 mm cylindrical fixture gives 0.00002 px fit RMS and 0.00001 px worst held-out RMS. With independent 0.2 px standard deviation on each measured coordinate, it gives 0.283 px fit RMS and 0.310 px worst held-out measurement RMS. Scoring held-out marker corners against the clean known projections gives 0.038 px worst-pose RMS in that noisy case, separating calibration error from injected coordinate noise. The 0.5 px clean-coordinate RMS check passes in both cases. The full production quality gate remains false because the fixture does not meet the real capture coverage and stability checks; the test keeps these separate. A second image-level test renders the generated ArUco target through the virtual curved monitor and checks detected corners against the exact projected coordinates.

When a display grid exceeds the 250-ID ArUco dictionary, the target generator now samples positions across both axes instead of truncating later rows. The Acer X34A setup currently produces 160 markers, so its target layout is unchanged.

The renderer accepts a supplied grayscale, BGR or BGRA image and a JSON camera/monitor/pose configuration. For example:

```sh
tools/project-env run python tools/synthetic_monitor_geometry.py render \
  path/to/monitor-image.png --config path/to/renderer-config.json \
  --output-dir /tmp/curved-monitor-captures
```

It ray-casts each distorted camera pixel onto the configured flat or cylindrical display and writes one PNG per pose plus `render-manifest.json`. Optional Gaussian blur, code-value noise, gain and offset support controlled image-formation tests. The detailed configuration and model limits are in [`synthetic_monitor_geometry.md`](synthetic_monitor_geometry.md). Synthetic measurements validate the optimizer and software renderer; they do not prove physical camera accuracy.

### Untouched final geometry validation

Use separate physical positions to make the final accuracy claim. First use development sessions to choose one distortion model and any capture settings. Then capture at least four new physical positions in a separate session. Do not use those final positions to choose the distortion model, adjust settings, or decide which result to report. Each physical position stays grouped as one test unit even when the guide captures multiple patterns there.

Run the final check with the same model you already chose from development data:

```sh
CAL_PY="${XDG_CACHE_HOME:-$HOME/.cache}/ttrs-monitor-calibration-v1/bin/python"
"$CAL_PY" tools/diagnose_monitor_calibration.py \
  --training-session artifacts/monitor-calibration/DEVELOPMENT_SESSION \
  --final-test-session artifacts/monitor-calibration/FINAL_SESSION \
  --model baseline_fix_k3 \
  --target 0.5 \
  --output /tmp/monitor-calibration-final-validation
```

Repeat either session option to include more raw sessions. Do not pass a combined report in place of its raw source folders. The validator fits intrinsics using training sessions only, then estimates each final pose from one alternating set of whole markers and scores the other set. It reports per-pose and pooled residuals and writes `independent_final_validation.json`. Four or more final positions are required before the result can pass; fewer positions are labeled provisional. A pass means every tested pose has held-out RMS at or below the requested threshold. A failed result is still useful evidence, but do not change the model and rerun on the same final positions as if they were untouched. Capture a new final set after changing the model or settings.

For this Acer X34A, keep the calibrated monitor radius at 3800 mm. The existing 19-position collection is development evidence because model and geometry investigations have already used it. It cannot serve as the untouched final set. A practical next collection is four additional varied development positions for model assessment, followed by four different final positions after freezing the model and settings. The final validation captures need the ordinary marker calibration only; enable the optional photometric sequence on the development positions where those measurements are wanted.

### Staged capture plan after software readiness

The current 19-position / 40-view data reproduce a worst-position held-out RMS of 3.012 px for full-resolution JPEG and 1.554 px for 720p240. This is the maximum of the physical-position held-out RMS values; each held-out pose is estimated from one alternating subset of its markers and scored on the other subset. Pooled held-out RMS is 1.835 px and 1.333 px, respectively. Neither mode meets 0.5 px. Removing distortion makes both worse. A simple two-term radial model changes the worst pose to 3.025 px / 1.553 px; the rational model improves it only to 2.943 px / 1.542 px, still well above target. The full-resolution error rises toward the image edge (radial-bin RMS 1.48 px near center to 2.20 px near the edge); the 720p240 error is more uniform (about 1.28–1.40 px). Median residual vectors have little global directional bias.

A fresh detection pass found all 40/40 saved views in both modes and matched every saved marker. Across views, the median per-view 95th-percentile corner shift was 0.000 px for stills and 0.077 px for 720p240; the largest per-view values were 0.484 px and 0.408 px. The video detector found 92 additional markers not present in the saved sets, but no saved markers were missing. This makes gross detection loss less likely; repeating the same detector cannot rule out a shared subpixel corner bias. Intrinsics were stable across pose folds (full-res ranges: fx 3.61 px, fy 3.82 px, cx 1.52 px, cy 1.09 px; 720p240: 1.61, 1.71, 0.73, 0.59 px). Four outer grouped-validation folds selected the rational model in every fold, yet outer worst-pose RMS remained 2.938 px / 1.540 px. Radius sensitivity also selected 3800 mm as the best tested candidate for both modes; changing the radius does not account for the remaining error. The likely issue is therefore a common measurement/projection floor rather than missed markers, unstable intrinsics, or an obviously wrong screen radius. The data do not uniquely separate shared corner bias, target/display mapping error, remaining lens-model error, or capture-chain effects. Keep this result exploratory; do not lower the threshold or use these positions as final validation.

### Corner-refiner and marker-bias study

The saved raw clips and stills can be reprocessed through the same burst selection and median-image path used by capture, then scored by physical-position-held-out folds:

```sh
tools/project-env run python tools/analyze_monitor_corner_refinement.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --refiner apriltag \
  --model rational_thin_prism_tilted \
  --radius-mm 3500 \
  --bias-correction \
  --bias-strength 0.8 \
  --output /tmp/monitor-corner-refinement-study.json
```

On the existing 19-position development session, raw AprilTag refinement reduced 720p240 grouped validation from 1.278/1.403 px pooled/worst with subpixel refinement to 1.014/1.135 px. The train-only local-edge correction estimates a repeatable inward shift: median horizontal/vertical coefficients were 0.690/0.595 px for AprilTag and 0.851/0.822 px for subpixel. At the recorded 3800 mm radius and correction strength 1.0, AprilTag reached 0.377 px pooled but 0.694 px worst pose. A radius sensitivity sweep found 0.421/0.595 px at 3500 mm and strength 1.0; strength 0.8 at 3500 mm gave 0.467/0.568 px. The worst result is still above the existing 0.5 px per-position gate.

The 3500 mm candidate falls within the rough 3500–3830 mm radius interval implied by the measured monitor chord and sag, but the radius and correction-strength sweeps use the same positions and are model-selection evidence, not final validation. Keep the configured nominal radius at 3800 mm until a new physical measurement or independent capture supports a change. The remaining largest error is the same held-out position under both camera modes. Do not select AprilTag, template corner fitting, a different radius, or a correction strength for deployment from these 19 positions alone. The reprocessing tool and synthetic tests keep these candidates measurable without changing the saved production point arrays.

A follow-up full-resolution reprocessing with AprilTag refinement at the nominal 3800 mm radius produced 1.723 px pooled / 2.379 px worst-position RMS. Applying the training-only local-edge correction reduced this to 0.984 / 1.921 px; pose 4 remained the outlier. Neither result meets the target. The same command supports `--mode full-res` for reproducing this pass.

The earlier eight-position session `20261118-134359` is not a valid external check for the current capture profile: it used a fixed focus distance of 2.932 D, while `20261118-152854` used 2.542 D. The calibration combiner correctly rejects these sessions as profile-incompatible. An exploratory cross-profile score was poor and is not evidence about accuracy at either fixed focus. Keep focus fixed and recorded for every dataset used to train or validate one mode; capture a new same-profile final set after freezing the model and correction.

### Image-template corner refinement (experimental)

The offline study now has a `template` refiner. It uses AprilTag detection to initialize a marker, extracts the selected burst reference image, builds the known DICT_5X5_250 marker image for that ID, and aligns the patch with an affine ECC fit. The affine fit estimates local translation, rotation, scale and shear while ECC tolerates a linear gain and offset. The source target image supplies the marker's actual 98, 112 or 133 px tile size. Low-correlation or over-3 px corrections are rejected. This method does not alter production captures or the saved point arrays.

Reproduce the candidate on the development session with:

```sh
tools/project-env run python tools/analyze_monitor_corner_refinement.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --refiner template \
  --model rational_tilted \
  --radius-mm 3500 \
  --bias-correction \
  --bias-strength 0.8 \
  --output /tmp/monitor-template-study.json
```

The curved virtual-monitor image test reduced detected-corner RMS from 0.212 px to 0.057 px on an exactly rendered target. Separate tests recover a known 0.6 px inward corner shift under blur, additive noise and a gain/offset change. On the existing 19-position 720p240 development session, using the nominal marker-width arc convention, rational-tilted lens model, 3500 mm radius and strength 0.8 gave 0.366 px pooled / 0.562 px worst-position RMS. Only poses 4 and 6 remained above 0.5 px; the worst pose is reproducible in both captures. A same-fold sweep selected strength 0.8 and found 3500 mm best for worst-position error, but the result still misses the gate and the folds were used during selection.

The exact-size sweep gave 0.562 px worst at 3500 mm, 0.566 at 3550 mm, 0.580 at 3600 mm and 0.690 at the configured 3800 mm. Interpreting the supplied physical width as a chord worsened the result at both 798 mm and the measured 801 mm chord. Keep the current arc convention and 3800 mm nominal setting until independent physical measurement and a fresh same-focus validation support a change. For full-resolution JPEGs, the same image-based fit plus correction at 3500 mm reached 1.089 / 1.681 px pooled / worst, so that mode remains far from target.

A local projective ECC fit (`--refiner template_homography`) was compared with the affine template fit on the same 19 positions. With rational-tilted distortion, 3500 mm radius and train-only bias strength 0.8, affine scored 0.366 / 0.562 px pooled / worst; homography scored 0.362 / 0.568 px. Its small pooled gain worsened the worst position, and synthetic known-projective patches were less accurate than the affine mode (0.44 px versus 0.21 px with blur/noise). Keep homography as an experimental comparison option; affine remains the selected localizer.

### Effective capture-chain PSF (experimental)

`estimate_effective_psf` fits an anisotropic Gaussian covariance to known marker patches in the 720p240 clips. It undistorts each sampled frame, locally rectifies a marker against its displayed target, and fits translation, scale, gain and bias alongside blur. The estimate includes monitor pixel sampling, projective interpolation, video sampling, the ISP and H.264 encode/decode. It is not a camera-lens-only PSF and should not be transferred unchanged to the full-resolution JPEG mode.

Reproduce the estimate on a saved session with:

```sh
tools/project-env run python tools/estimate_monitor_psf.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --output /tmp/monitor-effective-psf.json
```

For session `20261118-152854`, the fit used 40 clips and 911 marker patches. Equivalent isotropic sigma was 0.866 px (equivalent FWHM 2.040 px); the principal sigmas were 0.840 and 0.867 px, with view-level median sigma P10–P90 of 0.791–0.942 px. The nearly isotropic spread is consistent across views, but it describes the whole rendered-display/video capture chain rather than physical optics alone.

The optional `template_psf` corner refiner blurs the ideal marker by this camera-space sigma scaled into each marker's rectified template. At 3500 mm, rational-tilted distortion and train-only bias strength 0.8, it changed the sharp-template score from 0.366 / 0.562 px pooled / worst to 0.362 / 0.560 px. At the configured 3800 mm radius, it changed 0.320 / 0.690 px to 0.316 / 0.690 px. These same-session folds were already used for model selection; the worst pose remains above the 0.5 px target. Keep this option experimental and do not treat it as a validated accuracy gain.

For clarity, the saved baseline report's `fitRmsPx` is 1.322 px in-sample across the 40 720p240 captures. Recomputing grouped held-out validation on its saved points gives 1.333 px pooled across 7,976 held-out corners and 1.554 px for the worst position. The PSF-aware/template/bias candidate's 0.362 px pooled value is an experimental grouped cross-validation result on the same development positions, not an untouched final score. Calibration reports now include `pooledHeldOutRmsPx` alongside the worst-position value and expose both in the summary.

Two additional exploratory checks did not clear the 0.5 px worst-position gate. A quartic screen-depth adjustment `z += q * normalized_x^4` was scored at `q = -1.0, -0.5, 0.0, 0.5, 1.0 mm`, using the same 19 positions and train-only corner-bias correction. Zero sag remained best on worst-position RMS at 0.562 px. A +1 mm edge offset reduced pooled RMS to 0.332 px but increased worst-position RMS to 0.584 px; pose 4 remained the outlier. Comparing `rational_tilted` with `rational_thin_prism_tilted` at the zero-sag, 3500 mm candidate gave 0.366 / 0.562 px versus 0.367 / 0.570 px pooled / worst. These same-fold comparisons are exploratory and do not justify changing the nominal 3800 mm physical display model.

A cubic screen-depth term was added to test left/right asymmetry because the two outlier cameras were about +459 mm and -433 mm laterally from screen center. On the template-refined points, the best worst-pose result in a 3×3 grid of cubic `q3 = {-0.5, 0, +0.5}` mm and quartic `q4 = {0, +0.5, +1}` mm was 0.561 px at `q3=-0.5`, `q4=0`, only 0.0004 px below the symmetric baseline. That setting raised pose 6 from 0.504 to 0.513 px while barely changing pose 4; the asymmetric surface model does not resolve the outlier.

An orientation-conditioned bias model added `cos(2 angle)` and `sin(2 angle)` terms for the projected marker edge direction. It recovers a known synthetic angle-dependent bias below 0.10 px, but on real 720p240 data it changed template-refined pooled / worst-position RMS from 0.366 / 0.562 px to 0.365 / 0.563 px. It does not improve the worst pose and is not the selected correction.

Two further checks ruled out simple fitting-start and lens-order explanations. The mapped 720p Camera2 crop gives an initial focal length of 930 px; starting from that matrix or the previous 1280 px default converged to the same grouped score (1.324 / 1.543 px pooled / worst on the saved, subpixel-refined points) and median fitted focal lengths near 1052 / 1047 px. The 930 px matrix remains only a provisional crop hypothesis. Freeing `k3` in the rational thin-prism tilted model changed saved-point pooled / worst RMS from 0.576 / 0.853 px to 0.574 / 0.846 px with the train-only bias correction; that small change does not explain the template-refined pose-4 residual.

A grouped equidistant-fisheye fit on the saved subpixel points scored 1.325 / 1.543 px pooled / worst, essentially matching the rational-tilted model at 1.324 / 1.543 px. This camera model also does not explain the current residual floor.

Reproduce the quartic sweep with:

```sh
tools/project-env run python tools/analyze_monitor_corner_refinement.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --refiner template \
  --model rational_tilted \
  --radius-mm 3500 \
  --bias-correction \
  --bias-strength 0.8 \
  --sweep-quartic-sag-mm=-1.0 \
  --sweep-quartic-sag-mm=-0.5 \
  --sweep-quartic-sag-mm=0.5 \
  --sweep-quartic-sag-mm=1.0 \
  --output /tmp/monitor-corner-quartic-sweep.json
```

Include cubic asymmetry in the same sweep with:

```sh
tools/project-env run python tools/analyze_monitor_corner_refinement.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --refiner template \
  --model rational_tilted \
  --radius-mm 3500 \
  --bias-correction \
  --bias-strength 0.8 \
  --sweep-quartic-sag-mm=0.5 \
  --sweep-quartic-sag-mm=1.0 \
  --sweep-cubic-sag-mm=-0.5 \
  --sweep-cubic-sag-mm=0.5 \
  --output /tmp/monitor-corner-asymmetric-surface-sweep.json
```

The distortion-model comparison used the same corner and bias settings:

```sh
tools/project-env run python tools/analyze_monitor_corner_refinement.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --refiner template \
  --model rational_tilted \
  --sweep-model rational_thin_prism_tilted \
  --radius-mm 3500 \
  --bias-correction \
  --bias-strength 0.8 \
  --output /tmp/monitor-corner-model-sweep.json
```

To compare the orientation-conditioned and base bias models in one grouped run, add `--sweep-bias-orientation`:

```sh
tools/project-env run python tools/analyze_monitor_corner_refinement.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --refiner template \
  --model rational_tilted \
  --radius-mm 3500 \
  --bias-correction \
  --bias-strength 0.8 \
  --sweep-bias-orientation \
  --output /tmp/monitor-corner-orientation-sweep.json
```

Collect in two gates, and review the first before committing to the second:

1. **Development geometry and photometry:** use four new physical tripod positions, including a centered view and substantially different left/right azimuths. Keep the phone roughly 40 cm from the monitor and at one tripod height where possible; use lateral movement and tilt to vary the views. Aim the marker pattern at different parts of the display and image so the corners span center and edges and vary in scale and orientation. Keep the full tripod on the desk. These four poses supplement the existing 19 for model comparison and grouped inner validation. Preserve the Acer X34A curved-screen model at radius 3800 mm, native 3440×1440 pixels and measured 798×335 mm; do not fit it as a flat screen.
2. **Photometric/noise subset:** at the first three of those distinct positions, leave “Capture photometric and noise calibration sequence” enabled. Keep the displayed monitor mode/brightness and the phone’s crop, focus and stabilization fixed. Use the existing 720p240 profile (4 ms, ISO 1000, fixed focus near 2.542 diopters) and judge settings from the recorded applied metadata. Keep the phone still while each target is captured; the guide waits 350 ms after switching a target and records each production clip for 1.5 s. A YUV diagnostic uses a separate ordinary Camera2 session and may fail without invalidating the production H.264 capture.

At each of those three positions, the exact production target order is **flat 16, 48, 96, 144, 192, 232, oriented-edge chart**, then the same seven targets again. Each pass has its own files and repeat index. The edge chart has horizontal, vertical and diagonal edge tiles at several code levels. The exposure bracket then captures five fixed-ISO exposure times twice: 250, 500, 1000, 2000 and 4000 µs at ISO 1000, plus an equal-exposure-product ISO diagnostic twice. For the current 4 ms / ISO 1000 base profile, that diagnostic is 1250 µs / ISO 3200 if the phone reports ISO 3200 as available. The tool records the applied exposure and ISO, and computes that equal-product time from the actual base and supported ISO values. The equal-product samples remain outside the fixed-ISO response fit. Bracket clips are 0.45 s each; repeat indices allow the report to compare the same patch at the same applied settings.

The optional normal-session YUV archive is lossless diagnostic data; the model fit remains based on production H.264. Three photometric positions produce 42 production H.264 clips, 42 separately captured normal-session diagnostic MP4 clips, up to 42 YUV archives, and up to 36 short exposure-bracket clips. Allow about **4 GB of free host storage** for the three-position run: at 1280×720, 30 fps and 1.5 s, the uncompressed 4:2:0 YUV payload alone would be about 2.61 GB before compression. The saved manifest reports actual frames, settings and file sizes; use those rather than this planning estimate if the ordinary-session rate differs. Recorded clip time is about 2 minutes 22 seconds across the three photometric positions, before Camera2 reconfiguration, settling and the marker captures.

After the four development positions, compare the baseline, simple radial and rational geometry models with physical-pose grouped folds; keep the two camera modes separate. Inspect the new per-pose errors, corner counts, residual maps, conditioning and undistortion-map drift. Proceed to final validation only after choosing the model and settings. Then capture **four separate physical positions in a fresh session**, with the photometric option off. These positions are untouched until the chosen model is run through `diagnose_monitor_calibration.py`. A geometry pass requires every one of the four positions to meet the existing 0.5 px held-out RMS criterion and the validator’s coverage checks. If development still fails, stop and investigate the measured corner/target mapping errors before asking for the final set. If final validation fails, do not retune on those same positions; capture a new independent final set after changing the model or settings.

The flat fields and repeated oriented edges support response, shading, PSF/MTF and conditional-noise fitting. Three overlapping positions let the shading fitter test whether monitor and camera maps can be separated; if its overlap/coverage checks fail, it will export a provisional or unavailable result. The repeats quantify display/ISP/reference disagreement at the base profile and each repeated bracket setting. They do not prove moving-image noise validity or establish sensor-only optical blur. A natural static-scene transfer set is not part of this request; add one only if renderer use on natural scenes needs evidence beyond this monitor calibration. No new hardware is required.

### Effective optical-layer thickness experiment

`monitor_optical_layers.py` models one homogeneous layer as a concentric cylindrical shell between the display pixel surface and air. For each known display point and camera pose it solves Snell's law in the cylinder tangent and vertical directions, returning the air-side point that projects to the observed ray. It alternates this geometry with the existing intrinsic and pose fit. The unit test also checks the forward point against the synthetic renderer's inverse ray map and recovers a known 2.5 mm synthetic layer from exact coordinates.

Use the grouped estimator on a curved-display session:

```sh
tools/project-env run python tools/estimate_monitor_optical_layer.py \
  artifacts/monitor-calibration/20261118-152854 \
  --mode 720p240 \
  --refiner template \
  --model rational_tilted \
  --radius-mm 3800 \
  --index 1.5 \
  --thickness-mm 0 --thickness-mm 0.5 --thickness-mm 1 \
  --thickness-mm 1.5 --thickness-mm 2 --thickness-mm 3 --thickness-mm 4 \
  --bias-strength 0.8 \
  --output /tmp/monitor-optical-layer-estimate.json
```

For each held-out physical position, it selects thickness from the remaining positions' raw calibration fit, then learns marker-corner bias from those training positions and scores the held-out position. It reports the selected layer and a zero-thickness control. The assumed index is fixed; this is an effective thickness under that index, not a simultaneous index/thickness solution or a physical panel-stack measurement. Thickness remains correlated with display radius, intrinsic parameters and corner bias. Do not select or report the result from pooled training error alone.

On the existing 19-position 720p240 development session, using template-refined points, a rational-tilted lens model and index 1.5, the nominal 3800 mm radius selected 0.5–1.5 mm in 18 folds (median 1.0 mm) and 0 mm in one fold. Its corrected held-out score was 0.330 px pooled / 0.690 px worst; the zero-thickness control was 0.329 / 0.690 px. At a 3500 mm radius, all 19 folds selected 0 mm and scored 0.370 / 0.562 px. These same-session folds were already used for model development. The thickness estimate changes with the radius hypothesis and does not improve the held-out result, so keep optical-layer correction out of the default calibration. The current layer-aware renderer remains useful for controlled synthetic data, but these real captures do not support claiming or applying a nonzero physical glass thickness.

At 3500 mm, the 0.562 px worst-position residual occurs in both repeated views at that pose (0.578 and 0.539 px). In those held-out corner sets, vertical residuals correlate with normalized image Y at -0.62 and -0.69, while other positions show different slopes. This is a repeatable pose-specific residual pattern, not evidence for a single global Y correction; keep the next investigation grouped by physical position.

Additional grouped checks did not clear the gate. A vertical active-height sweep from 325 to 345 mm selected the recorded 335 mm in all 19 folds. A train-only polynomial image-coordinate residual warp gave about 0.369 px pooled but 0.568 px worst at degree 3, compared with about 0.370 / 0.562 px without the warp. Estimating one shared pose for paired held-out views worsened the score to 0.377 / 0.566 px; sharing training poses during intrinsic fitting left the score effectively unchanged. RANSAC pose solves were also worse at restrictive thresholds and remained near 0.56 px worst at permissive thresholds. These results do not support a global image warp, vertical-size adjustment, or shared-pose assumption as the missing correction.

A wider effective-radius sweep on the PSF-aware marker points tested 3000–3800 mm with 3500 mm as the reference. The best worst-pose score remained at 3500 mm (0.560 px); 3450 mm scored 0.563, 3550 mm 0.565, 3600 mm 0.578, and 3800 mm 0.690. Lower radii degraded quickly (3300 mm: 0.713; 3000 mm: 1.137). A separate symmetric vertical-bow experiment, `z += q_y * normalized_y^2`, swept `q_y` from -1 to +1 mm at 3500 mm. Its best tested value, +0.25 mm, changed pooled/worst RMS from 0.362 / 0.560 px to 0.371 / 0.556 px. The effect is small, worsens pooled error and does not clear the per-position target. A grouped lens-model comparison also kept `rational_tilted` best: 0.560 px worst, versus 0.568 for rational and rational thin-prism tilted, 0.577 for radial k1/k2, and 0.606 for thin-prism tilted. These exploratory same-session comparisons still leave pose 4 above 0.5 px.
