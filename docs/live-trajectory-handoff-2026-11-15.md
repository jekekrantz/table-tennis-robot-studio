# Live trajectory analysis handoff — 2026-11-15

## Goal and non-negotiable modeling choice

Estimate a white ball's position, speed, rotation and bounces in table
coordinates from a stationary Samsung A34 and Nova robot. Use the repository's
existing `ball-trajectory-model.js` (gravity, drag, Magnus, RK4 and table
contact), not independently optimized per-frame 3D points. Refine the projected
physical trajectory directly against stable before/after imagery, including the
exposure-length motion capsule.

Do not report speed or spin just because an optimizer returned a value. Gate
results using conditioning/covariance, direct-image evidence, physical
feasibility and repeated-shot consistency. At 30 fps, spin is weakly observable
and should remain null or be labelled command-conditioned/trajectory-informed
unless the images genuinely constrain it.

## Physical/device state at handoff

- Samsung A34 on a tripod, main rear camera.
- Wireless ADB was `192.168.1.189:33067`; it may change.
- Android package: `studio.tabletennis.robot`.
- Robot: `NOVA_O38241000091`, serial `O38241000091`.
- Robot was authenticated and Ready, not firing. Camera was open, not recording.
- Phone and robot moved since the earlier session; old extrinsics were discarded.
- Robot placement is only approximate and has not been surveyed against the table.
- Net was adjusted to 150 mm at both ends.
- Partial table view is intentional: centre/split, near long edge and dark fascia,
  net top, and the expected landing region are visible.

Keep the robot's physical power switch accessible during experiments.

## Camera mode and measured capture settings

The requested mode was main rear 1920x1080/60. Camera2 exposes ordinary
1920x1080 at no more than 30 fps (about 33.333 ms minimum frame duration).
Constrained high-speed modes are 1280x720/240 and 640x480/240. The prototype
therefore records honest 1920x1080/30 rather than fake duplicated 60 fps frames.
High speed must remain an explicit future mode.

Main dataset applied settings:

- frame duration about 33.35 ms;
- exposure 20.002 ms across all 2,101 reported frames;
- median ISO 162;
- fixed focus 1.391614 diopters;
- 2,101 Camera2 results, zero reported metadata drops;
- 70 IMU batches, zero reported drops.

The requested shorter exposure was not honored because this Camera2 path lacks
manual-sensor control. Fast balls are therefore elongated streaks; direct
alignment must model an exposure capsule, not expect a round blob.

## Camera-to-table calibration

A gravity/roll convention bug was fixed in `camera-extrinsic-calibration.js`.
Android roll now uses `Math.atan2(camera[0], camera[1])`. The updated self-test
passes.

After that correction, the automatic photometric optimizer found plausible
yaw/roll but placed the table about 600 pixels too low because the white wall
dominated its adaptive appearance model. That candidate was rejected.

Working provisional line-based pose:

```json
{
  "alongM": 0.715,
  "distanceM": 0.856,
  "heightAboveTableM": 0.338,
  "yawDeg": -30.67,
  "downDeg": 19.437,
  "rollDeg": -4.801,
  "cameraSide": "right",
  "fovScale": 1.0,
  "netTopThicknessM": 0.004
}
```

Working 1920x1080 stream intrinsics:

```json
{
  "fx": 1394.999904,
  "fy": 1395.0,
  "cx": 960.0,
  "cy": 540.0,
  "sourceIntrinsicCalibration": [2906.2498, 2906.25, 2000.0, 1500.0, 0.0],
  "sourceActiveArray": [0, 0, 4000, 3000],
  "streamCrop": [0, 375, 4000, 2625],
  "distortion": [0, 0, 0, 0, 0]
}
```

This projection visually agrees with the visible edges/split/net well enough to
proceed, but is not surveyed ground truth. Joint trajectory optimization should
allow a small, strongly regularized camera correction.

Configuration file:
`artifacts/live-ball-experiments/2026-11-15-main1080-session/medium-no-spin-fit-config.json`.

## Capture/timing implementation

Experiment capture now retains synchronized MP4, raw WAV/PCM, acoustic impact
candidates, Camera2 results/timestamps, IMU, requested and accepted Nova
commands, robot ball-counter events, authored speed/spin/elevation/aim, wheel
commands, existing-model landing/time/net-clearance predictions, transport and
command round-trip timing.

`app.js` now records `shot-command-requested` and `shot-command-accepted` for
finite and continuous Nova paths. Preserve their physics-model snapshots.

New utilities:

- `tools/pull_webview_artifact.py`: retrieve retained IndexedDB artifacts via CDP;
- `tools/extract_shot_timeline.py`: synchronized command/robot/video CSV;
- `tools/render_dataset_contact_sheet.py`: labelled shot contact sheet;
- `tools/analyze_experiment_dataset.py`: split/analyze every commanded shot.

## Main 20-shot dataset

Session: `shot-analysis-1794759680908-3hhcu6`.

Directory:
`artifacts/live-ball-experiments/2026-11-15-main1080-session/`.

Primary files:

- `shot-analysis-1794759680908-3hhcu6-clip-001.mp4`: H.264 1920x1080,
  about 69.93 s, 104,959,291 bytes;
- `shot-analysis-1794759680908-3hhcu6-clip-001.wav`;
- `shot-analysis-1794759680908-3hhcu6-clip-001-audio.json`;
- `shot-analysis-1794759680908-3hhcu6-log.json`;
- `shot-analysis-1794759680908-3hhcu6-shot-timeline.csv`;
- `shot-analysis-1794759680908-3hhcu6-contact-sheet.jpg`;
- pre/post sequence JPEGs and `README.md`.

Integrity:

- 20 requested commands, 20 accepted commands, 20 robot ball events;
- completed 20/20, no capture errors;
- accepted-command to robot event: 1,078–1,292 ms, median 1,177 ms;
- command round trip: 51.7–353.9 ms, median 90.3 ms.

Ten deterministic conditions were repeated twice: short no-spin, medium
no-spin, short underspin left/right, deep underspin centre, topspin left/right,
heavy topspin centre and fast deep left/right.

Checksums:

```text
MP4 e01e88edbec339f4696d03be58929b059211ae5531856f555add4878875a2a89
WAV 593f3e26434ce91e9c65f4fb3d1a9a61977464f7617e9314cd939faff8a66f8c
LOG d96fca4df05153d9bd5fdea76452f9ca1a4687c53a5a3fbc8e4ee5896f36f943
```

Shot MP4 times are approximately 44.163–68.184 s because of long pre-roll.
The timeline derives them from Camera2 sensor timestamps plus epoch anchors.

## Tracking status

`tools/analyze_ball_capture.py` uses a stable median background, semi-dense
foreground components and constant-velocity linking. Its CSV contains
full-resolution coordinates although detection normally runs at width 960.

Initial batch: 14/20 tracks. All six failures were fast/heavy shots. Gates were
made streak-aware: larger jump/prediction gates, three allowed misses, and short
large-displacement seeds. The physical direct fit remains responsible for
accepting or rejecting weak seeds.

Current result: 20/20 have 2D initializations.

Outputs:
`artifacts/live-ball-experiments/2026-11-15-main1080-session/dataset-tracking-streak-aware/`.

Statistics:

- observations min/median/max: 3 / 13 / 19;
- coverage min/median/max: 0.667 / 0.875 / 1.0;
- five weak shots have only 3–4 centroids;
- simple image-y bounce detection finds only 8/20 bounces and is not final;
- high-speed left shots consistently provide only 3–4 points before occlusion.

Those weak tracks are initialization evidence only. Use the physical corridor
and direct capsule evidence; do not fabricate centres or infer spin from them.

## Physical direct fitter status

`tools/fit_physics_ball_trajectory.py` calls the exact shared model through
`tools/trajectory_model_server.js`. It builds stable before/after backgrounds,
renders exposure start/middle/end, scores capsule evidence, uses apparent 40 mm
ball diameter as weak depth evidence, estimates covariance/weak eigenvectors,
renders overlays and rejects underconstrained estimates.

Pilot outputs are in `pilot-001-physics-direct-fit/`. The fit was correctly
rejected: it hit a speed bound, covariance condition number was about 23.7
million, and the weakest direction was almost entirely spin. Speed/spin report
fields stayed null because the robot origin was still the uncalibrated default.

Fix these defects before dataset-wide fitting:

1. `self.audio_bounce_time = 2.321198116` is pilot-specific. Read optional
   `capture.audioBounceTimeSec`; omit the residual without a reliable event.
2. Launch-time bounds `[1.78, 2.15]` are pilot-specific. Center them around each
   clip's launch prior.
3. The fitter handles one shot/config and cannot estimate shared robot pose.
4. Commands are priors, not physical ground truth.
5. Robustly classify audio; robot mechanism noise is not automatically a bounce.

## Required next implementation

Build a robust joint optimizer over all 20 shots.

Shared variables:

- robot base table-relative x/y/z and yaw/pitch/roll;
- small strongly regularized camera-pose correction;
- optional regularized command-to-physical speed/spin scale and bias;
- a global timing offset only if timestamp evidence justifies it.

Per-shot nuisance variables:

- release-time offset;
- small bounded speed/elevation/aim corrections;
- bounded spin correction only when observable;
- optional appearance/amplitude nuisance parameters.

Evidence/residuals:

- projected centres and exposure capsules;
- smear orientation/length;
- apparent ball diameter;
- foreground, brightness and gradient evidence;
- negative evidence where the projected ball is absent;
- robustly associated acoustic bounce timing;
- existing table-contact physics and feasibility;
- command, camera and robot priors;
- repeated-condition consistency without forcing repetitions identical.

Use robust observation-level and shot-level losses. Down-weight short tracks;
reject outlier frames/shots. Multi-start along weak normal-matrix eigenvectors is
appropriate. Save conditioning, covariance/eigenvalues and acceptance reasons.

After shared pose convergence:

1. run per-shot coarse-to-fine direct refinement;
2. save before/after overlays and stable-background evidence;
3. save per-pyramid-level costs/KPIs if pyramids are used;
4. compare repeated conditions;
5. compare measured landing/bounce/timing with existing robot predictions;
6. report uncertainty and keep spin null when weakly constrained.

Python/SciPy/OpenCV is appropriate for this prototype. Native porting comes
later. Do not fire another batch until this dataset identifies whether the main
remaining error is robot pose, camera pose, timing, association or model mismatch.

## Verification and repository caution

Passed at handoff:

```text
camera extrinsic calibration self-test: PASS
continuous runtime self-test: PASS
developer shot analysis self-test: PASS
ball trajectory model self-test: PASS
Android :app:assembleDebug: PASS
new Python analysis tools compile: PASS
git diff --check: PASS
```

The worktree is intentionally dirty with extensive user work and valuable
untracked datasets/calibration artifacts. Preserve unrelated changes. Do not
reset, clean or discard them.

Key files:

- `camera-extrinsic-calibration.js` and its self-test;
- `ball-trajectory-model.js` and its self-test;
- `tools/trajectory_model_server.js`;
- `tools/analyze_ball_capture.py`;
- `tools/analyze_experiment_dataset.py`;
- `tools/fit_physics_ball_trajectory.py`;
- `tools/extract_shot_timeline.py`;
- `tools/pull_webview_artifact.py`;
- `app.js`;
- `android/app/src/main/java/studio/tabletennis/robot/NativeCameraManager.java`;
- `NativeCaptureMetadataManager.java` and `NativePcmRecorder.java` in that folder.

## Recommended first actions

1. Read this file and the dataset `README.md`.
2. Inspect `git status --short`; preserve unrelated work.
3. Fix pilot-specific bounce/launch assumptions and add a regression test.
4. Implement the joint robust robot/camera pose fit using the stronger tracks,
   with weak-track down-weighting and shot-level outlier handling.
5. Evaluate repeated-shot consistency before requesting more physical shots.
6. Save machine-readable costs/covariance/acceptance reasons and visual overlays.
