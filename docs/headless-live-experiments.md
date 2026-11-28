# Headless Android live experiments

`tools/control_live_experiment.py` controls the debug Android build through ADB and the
WebView debugging protocol. It does not navigate the app UI or inspect screenshots.
The app exposes only the experiment operations needed by this tool under
`TableTennisRobotStudio.automation`.

The automation path:

- reconnects to the previously used Nova, or the sole Nova found in a headless scan;
- starts the same native Camera2, PCM audio, robot playback, and session logger used by
  the app UI;
- defaults to a 200-shot upper bound skewed 80% toward fast, topspin, or heavy-spin
  conditions;
- compares served-ball timestamps with live acoustic impact candidates;
- stops after three consecutive shots without a candidate in the expected impact window;
- writes the manifest into private `developer-captures` storage and pulls every matching
  MP4, WAV, audio JSON, still, and session JSON directly with `adb exec-out run-as`.

Build the current debug APK before running. The tool installs it automatically. With
wireless debugging enabled, it also discovers the current ADB port automatically:

```bash
python3 tools/control_live_experiment.py connect
python3 tools/control_live_experiment.py run \
  --output artifacts/live-ball-experiments/main4k-extended
```

Useful diagnostics and recovery commands:

```bash
python3 tools/control_live_experiment.py status --serial PHONE_IP:ADB_PORT
python3 tools/control_live_experiment.py stop --serial PHONE_IP:ADB_PORT
python3 tools/control_live_experiment.py download --serial PHONE_IP:ADB_PORT \
  --session-id shot-analysis-SESSION_ID --output artifacts/live-ball-experiments/recovered
```

The acoustic decision defaults are intentionally exposed as CLI arguments. Each decision
and the precise candidate timestamps are retained in `host-run-summary.json`; do not treat
the initial thresholds as validated until they have been checked against the downloaded
audio and video on the target setup.

## Single-shot development checkpoint (2026-11-17)

Use `tools/capture_single_tracking_shot.py --serial ENDPOINT --configuration TRACKING_CONFIGURATION_JSON --output FRESH_DIRECTORY` only when the physical setup is ready. It starts240fps+PCM, waits2s, compiles one slow no-spin shot using the existing app planner and sends exactly one Start. It saves packet bytes, commanded/compiled parameters, robot telemetry/ball event times, a native clock anchor and calibration snapshots. An ambiguous transport result is never automatically retried. This helper assumes the current validated device profile layout1280x720/240fps; it is a development tool, not a general profile selector.

Current local pilot is `artifacts/camera-pipeline/single-tracking-pilot-20261117/`. See `assessment.json` before using its estimates. `tools/analyze_tracking_background.py VIDEO --output FRESH_DIRECTORY` streams a robust96-sample pre/post pixel background fit and exports exact-PTS CSV tracklets, background/noise arrays and thin hollow-marker images. Feed that CSV and `--background-model background.npz` into the existing physical fitter at the same work width. The fitter now separates conditional parameter covariance from validated speed/spin and rejects video-writer failures. The review movie uses rounded FPS; numerical fits use stored observation timestamps.

Headless calibration and sweep explicitly enter the existing native analysis landscape/keep-awake mode. Previously only the normal analysis UI set that flag, allowing unattended CDP jobs to lock/doze. This does not override manual screen locking.

Physical fitting defaults to the first conservative contiguous model interval over the table footprint (20mm inset during support selection). It robustly initializes, removes unsupported observations, refits, and prevents the direct optimizer from taking retained samples outside the table. Later reentry after a catch-net/wall collision is excluded. Save `support-selection.json` and `trajectory-samples.json`; the review movie removes predictions outside the support interval. `--include-off-table` is an explicit diagnostic override. The current automatic table-only pilot is in `physics-fit-over-table/`; earlier manual-window runs are ablations, not the current output.

## Rich review and exposure sweep (2026-11-17)

Install the pinned Python requirements (PyAV supplies exact timestamp-preserving encoding; Matplotlib supplies the temporal figures). After a table-only fit, run:

```sh
python tools/render_tracking_review.py DATASET --fit-dir physics-fit-audio --output FRESH_REVIEW_DIRECTORY
```

Or add `--review-dataset DATASET` to `fit_physics_ball_trajectory.py`; it generates the review below the fit directory and copies the movie to the usual `physics-fit-overlay.mp4`. `frames/frame-000000.jpg` uses zero-based source-frame indices. `frame-states.jsonl` contains both model states, measured residuals, tracking gates, exposure endpoints and audio samples/statistics. `validation.json` checks frame/image count and source PTS preservation. Each trajectory has its own speed/spin/tracking/residual temporal PNG. Green/red hollow rings describe per-frame agreement with the image fit (3sigma center/log-diameter gate), not ground-truth accuracy. Perpendicular bars are the applied exposure endpoints under the fitter's midpoint convention. Rolling-shutter row timing is still pending.

Camera-only3/4ms comparison uses:

```sh
python tools/capture_tracking_setup.py --serial ENDPOINT --focus DIOPTERS --audio --duration-ms 5000 --exposures-us 3000 4000 --match-brightness --output FRESH_DATASET
```

ISO scales inversely from the reference1ms/ISO4000 product, giving1333/1000. Inspect requested/applied metadata and clipping before shooting. The single-shot helper now accepts `--speed-mps`, `--spin-rps`, `--elevation-deg`, checks a nominal net crossing using the shared physics before capture, refreshes the robot connection before Start, verifies active Camera2 controls, and resets prior global shot state. Intentional net-contact diagnostics require `--allow-net-contact`; ambiguous Start is never retried.

`prepare_single_tracking_analysis.py DATASET` builds physical inputs from the stored command, clock anchor and calibration snapshots. `associate_tracking_audio.py DATASET --fit-dir IMAGE_FIT` associates a strong PCM peak near the image-predicted impact, subtracts an assumed343m/s propagation delay and writes `physics-config-audio.json` for joint fitting. The20ms uncertainty explicitly covers unverified encoder offset; association is image-guided, not independent timing ground truth. Inconsistent/bound-hit image fits abstain. Retain image-only and joint results separately.

Review figures also include `robot-position.png` / `estimate-position.png` in table XYZ. Common event bars come from the image/audio estimate: fire notification received time, projected sphere entering the image, table contact, first XY table exit and a candidate unexpected velocity change in the raw image track. See `events.json` for event definitions/uncertainty and extrapolation flags; fit termination is not evidence of collision. `--plots-only` updates these figures in an existing matching review while preserving its movie/frames. `tools/tracking_review_events.py` and its tests cover circle visibility, footprint exits, unexplained velocity reversal and no fabricated collision at fit end.

Latest selected profile is4ms/ISO1000 at240fps, saved in `artifacts/camera-pipeline/exposure-noise-comparison-20261117/selected-tracking-configuration.json`. The cleared9m/s/+25rps/6deg shot is an additional positive stress fixture; the0deg net-contact shot is deliberately retained as a rejected case. Current rich image/audio results are under each valid dataset's `physics-fit-audio/review-final/`. These are candidate trajectories with provisional extrinsics, not physical-accuracy acceptance.

## Record a drill run

The recording card at the bottom of the Android **Run drill** screen remembers
whether recording is on, along with the selected streams and video profile.
If you saved stream choices before the app remembered the on/off setting, turn
recording on once with **Record all** or **Record selected**.
**Record all** enables all streams.
**Don’t record** disarms capture while retaining those choices. **Record selected**
reuses a saved subset. With recording
armed, both **Play** and **Play one pass** start the selected streams before starting Nova. The
card offers **Export last recording** after the run is saved.

Open **Nova → Recording storage** in the Android app to select a folder or use
automatic storage. Automatic puts drill files on a writable, mounted SD card
when available, with internal app storage as the fallback. A selected folder
receives a ZIP after every run. The recorder uses automatic storage for its
working files and removes those files after the ZIP is saved. If the folder
becomes unavailable while saving, the working files remain available for export.

The debug app exposes the same recorder through automation. To capture the
currently selected drill continuously, or select a particular drill by ID:

```bash
python3 tools/control_live_experiment.py drill-start --video-profile 720p240
python3 tools/control_live_experiment.py drill-start --drill-source user --drill-id ID --finite-sets 3 --video-profile 4k30
python3 tools/control_live_experiment.py drill-status
python3 tools/control_live_experiment.py drill-stop
python3 tools/control_live_experiment.py drill-download --output artifacts/my-drill-run
```

Add `--streams video audio shots imu photo` with just the streams you want.
For an IMU test with no Nova connection or shots, use
`drill-start --capture-test-ms 3000 --streams imu`.
These commands use the installed debug APK. You can also call
`TableTennisRobotStudio.automation.startDrillRecording(options)` directly.
It returns an operation ID without waiting for the drill to finish. Options
include `profile`, `streams` (an object of booleans), `finiteSets`, `drillId`,
`drillSource`, `cameraId`, and `cameraSettings` (`exposureTimeUs`, `iso`,
`focusDistanceDiopters`, and `aeCompensation`). Use
`captureOnly: true, durationMs: 3000` for a media test.
To retrieve an earlier run, pass its operation ID to `drill-download --session-id`.

The manifest identifies the saved files and describes clock anchors, applied
settings, and interruptions. Camera2 results and shot events stream to JSONL
sidecars during capture. The MP4 timestamp CSV preserves encoded sample
timestamps. The frame-alignment CSV links those samples to camera result rows
when their consecutive timestamp intervals agree, starting with the first
sample and first result. The manifest reports any unmatched samples. The
WAV sidecar contains hardware sample-clock anchors and observed input-route,
format, and processing changes. The calibration photo is the original Camera2
JPEG with its timestamp-matched settings in the manifest and, when available,
a sidecar of IMU samples taken around the still.

The **IMU** option records the phone's accelerometer, gyroscope, and other
available motion sensors before playback starts and through the end of the
run. The `imu.jsonl` sidecar contains batches of sensor samples, with Android
elapsed-realtime timestamps in nanoseconds. The manifest includes the sensor
catalog, sample layout, requested sampling period, and sample and drop counts.
