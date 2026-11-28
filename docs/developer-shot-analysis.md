# Developer shot-analysis capture

The experimental tools live under the persistent **DEV** button in the top bar.
Turn on **Development mode** there to enable camera alignment and standalone
dataset capture. Enabling it also turns on log, video/audio and image retention;
each artifact type can then be disabled individually. Development mode does not
alter normal drills, calibration, or the outcome-to-hardware solver.

## Current vertical slice

The shot-analysis window provides:

- the same safe Start/Stop drill path used by the ordinary Run button;
- immediate rear-camera capture with a 1080p/60 fps preference and an explicit
  video-only mode when microphone capture is disabled;
- switching among the cameras/lenses reported by Android;
- lens-specific projected-table geometry derived from Camera2 sensor size and
  the focal length reported by the first completed frame, with a 78° fallback
  only when the device omits optical metadata;
- approximate camera-distance, height-above-net and downward-pitch guides,
  initially set to 50 cm, 30 cm and 2°;
- native video-only H.264 plus a separate 48 kHz mono PCM WAV, with direct file
  and dataset-ZIP export;
- a single-ball pilot that records 0.75 seconds before and 1.25 seconds after one
  safely dispatched feed, with medium, short and fast/deep presets;
- a selectable 0.5–2.0 ms tracking exposure; on cameras with manual-sensor
  support the converged auto exposure is converted to a bounded manual ISO at
  the requested shutter time;
- monotonic timestamps for Nova state, log, active-shot and `0x05` served-ball
  events;
- per-presented-frame Camera2 metadata plus a semi-dense Y-plane brightness,
  clipping and percentile diagnostic at the negotiated analysis-stream size;
- monotonic AudioRecord timestamps, 10 ms RMS/peak envelopes and conservative
  acoustic-impact candidates in the audio sidecar;
- Android Camera2 characteristics for every lens, including intrinsic parameters
  when reported, distortion, sensor geometry, exposure/ISO ranges, focal lengths,
  apertures, stabilization modes and supported recording sizes;
- synchronized native Android accelerometer, gyroscope, gravity,
  linear-acceleration, magnetic-field and rotation-vector samples;
- manual still and empty-background reference capture;
- automatic camera-to-table extrinsic calibration from three stable full-resolution Camera2 stills,
  low-ISO exposure brackets, measured IMU gravity and native OpenCV line detection,
  with a manual six-landmark fallback;
- a direct projected model of the four 20 mm table-border lines, their inner
  edges, the centre line, net posts and the finite-width white net top string;
- a robust coarse-to-fine image-pyramid fit that combines edge-normal image
  gradients with estimated white-line and dark-table colour distributions;
- line RANSAC over perimeter stripes, centre stripe, seam and net tape, followed
  by multi-candidate refinement with fixed Camera2 intrinsics and IMU orientation;
- six pyramid widths160,240,360,540,900,1280, then one still decoded to at most
  2560px wide for final refinement. Progress, sampled candidates and per-level
  costs/poses are retained. RANSAC fits remain labeled low-confidence prototypes
  pending device validation; see `docs/ransac-table-calibration.md`;
- an image-to-table homography from the first four landmarks;
- a versioned JSON session log containing the active drill identity, selected
  model context, camera settings, calibration, events and frame timestamps; and
- independent opt-in retention for logs and images in browser IndexedDB, with
  native video/audio retained in the app's private capture storage.

Developer settings and camera landmarks use their own local-storage key and are
not part of portable drill exports. **Clear stored artifacts** deletes retained
IndexedDB captures and native capture files, but does not delete drills or the
saved table landmarks.
The compact **Capture session** disclosure contains raw recent events and file
downloads; its frame counter refers to recorded frame metadata, not live preview
frames. In the Android app, log and recording downloads use the system Save
dialog. **Download dataset files** creates one ZIP containing the JSON manifest
and all native media still available for the current session.

## Balanced dataset recorder

The capture window can build and run a versioned, deterministic dataset
protocol. Its default run contains 100 balls: ten conditions repeated ten times
at a fixed 1.25-second interval. The conditions cover short and medium no-spin,
short and deep underspin, ordinary and heavy topspin, fast/deep balls, and both
left/right placements.

Condition order uses a cyclic balanced rotation. Across ten repetitions, every
condition occupies every ordinal position once. This keeps the physical interval
constant while avoiding a permanent correlation between one condition and
warm-up, battery state or elapsed time.

**Record balanced dataset** performs one finite run:

1. It checks that the camera is active and microphone audio is present when
   requested. It also checks that Android reports enough free app storage for
   the selected run. Table/net landmarks improve interpretation but are optional.
2. It creates a temporary `Developer dataset · balanced trajectories` execution
   plan that is removed when capture ends; it never appears in My drills.
3. Recording and native motion capture start when the dataset button is pressed,
   covering robot connection and safety latency. It also captures a pre-sequence
   still, freezes variation and live tuning, and runs the exact protocol.
4. It joins every Nova served-ball event to the expected condition, repetition
   and compiled physical command.
5. It records one second of post-roll and a final still, then stops recording
   automatically and marks the run complete or stopped early.

The analysis window keeps the Android screen awake while it is open, preventing
an ordinary display timeout from interrupting a run. Canceling the Nova connection prompt, closing the analysis window, locking the
phone, or pressing the dataset button again now finalizes the partial recording
and resolves the dataset run instead of leaving it waiting indefinitely.

The repetition count is adjustable from 1–20 and the fixed interval from
0.70–2.00 seconds. Stop remains available during the run, and closing the
analysis window stops an active dataset run before closing the camera.

The JSON log is the replay manifest. It contains the full generated drill,
ordered schedule, authored parameters and modeled targets, current robot
pose/model, latest robot state, browser/hardware information, camera track
settings/constraints/capabilities, frame timestamps, raw robot events, and exact
compiled wheel/pitch/yaw/frequency records. Media and images share the JSON
session ID. **Download dataset files** downloads the manifest, recording and
captured pre/post stills.

Android sensor samples use the hardware `SensorEvent.timestamp` nanosecond clock
and include simultaneous `elapsedRealtime` and epoch anchors, so they can be
aligned with video-frame, robot-event and audio time. Rotation-vector sensors
provide phone-orientation observations, and the automatic fit rejects calibration
captures when gyroscope or linear-acceleration data indicate tripod motion.

The Android app owns the preview, video-only MP4/H.264 recorder, raw PCM/WAV
recorder and still capture. A single native preview component owns the clipped `SurfaceView` and
non-interactive guide overlay above the hardware WebView, so
Samsung devices do not have to reveal a surface through a transparent WebView.
The projected-table canvas is mirrored into a non-interactive native overlay;
touches still pass through to the web controls and landmark canvas. While the analysis panel scrolls, an animation-frame
sync keeps the native surface clipped to the camera stage and skips unchanged
Android layout updates. Camera startup is acknowledged only after Camera2
returns its first completed frame. Every completed recording frame has a Camera2 result row containing its
sensor timestamp, exposure time, ISO, frame duration, rolling-shutter skew,
focus distance, focal length, aperture, AE/AWB/AF state, crop region and colour
gains, stabilization state, distortion-correction mode, rotate/crop state,
zoom ratio, edge/noise processing and active physical lens ID. The shot-analysis
profile requests the highest supported recording rate up to 60 fps, a fixed lens
and 1× zoom, no stabilization, no automatic rotate/crop, fast distortion
correction, minimal edge enhancement and fast noise reduction. Before an
auto-calibration burst, AE/AWB and the converged focus distance are locked; the
tracking profile instead locks focus and white balance and, where supported,
uses the requested short manual exposure. These rows are drained into the JSON manifest once per second alongside
the motion sensors. The browser-hosted web app keeps its existing browser APIs;
camera dataset capture remains routed to the Android app.

Camera permission remains mandatory. If microphone permission is declined,
alignment and silent ad-hoc video remain available and the UI reports that
audio is off; a balanced dataset still refuses to start while its **Capture
microphone audio** option is enabled. Activity pause/lock closes Camera2 and
finalizes an active MP4, and the visible-page recovery path reopens the selected
lens rather than trusting stale JavaScript state.

## Capture workflow

1. Mount the phone in landscape on a fixed tripod beside the net, on either long
   side of the table. Move it far enough sideways to keep both end lines, both
   net posts, the table surface and useful space above the table visible. Aim
   approximately perpendicular to the long axis and avoid an extreme wide-angle
   lens when the phone offers a normal rear camera.
2. Open **DEV**, enable Development mode, and adjust retention if needed.
3. Choose **Open camera alignment** for an individual sequence, or **Set up
   dataset recording** for the standalone balanced protocol. The camera starts
   immediately.
4. Select whether the tripod is on the left or right long side, viewed from the
   robot toward the player. Changing sides resets the viewpoint calibration.
5. Select the closest camera lens, keep the table clear, then choose
   **Auto-calibrate table + camera**. Hold the tripod still while the progress
   indicator locks the camera, collects three full-resolution frames and fits
   from coarse to fine. Inspect the final
   projected white borders and net string. The projection can be hidden with
   **Show fitted table projection** after inspection.
6. If the result is ambiguous, improve lighting or use **Mark manually**. Tap
   the robot-end corners nearer and farther from the camera, then the player-end
   corners farther and nearer the camera. Finish with the nearer and farther
   net-post tops. The distance/height/pitch sliders remain useful for the manual
   projected guide.
7. With nobody in view, choose **Set empty background**.
8. Start with **Record + fire one ball**. Review a medium no-spin clip and its
   audio before trying the faster preset. For an ad-hoc sequence, start recording
   and start/stop the current drill. For a comparable corpus, use **Record
   balanced dataset** and let it finish.
9. Download the dataset files. Native recordings remain in private app storage
   until **Clear stored artifacts** is used; logs and images are also available
   through retained browser artifacts when enabled.

## Deliberate limitations

This release collects synchronized, inspectable evidence but does not yet:

- detect or track the ball in the image (the analysis stream currently records
  only exposure/brightness diagnostics);
- distinguish launcher, table-bounce, net and floor impacts; the WAV sidecar's
  acoustic candidates are onset proposals, not final classifications;
- replace factory camera intrinsics with a validated full lens calibration or
  solve airborne 3D position. Auto-calibration rectifies its stills using the
  reported Camera2 lens model; high-speed mode transfer remains unvalidated;
- estimate speed, net clearance, landing position or spin; or
- use captured data to create or command a Nova shot.

The next implementation stage should consume the recorded 2D observations and
event-time likelihoods through the existing drag/Magnus motion model. Until that
fit is validated against physical ground truth, the capture window must remain
developer-only and diagnostic.

## Camera configuration contract

Calibration is tied to the applied Camera2 geometry, not just the logical camera
ID. The saved signature includes the active physical camera, focal length, crop,
zoom, stabilization, distortion correction, rotate/crop mode, recording size and
still size. Reopening with a materially different signature clears the saved
calibration instead of silently reusing incompatible extrinsics.

The preferred JPEG stream is the largest recording-aspect-ratio size at or below
20 megapixels. If a device cannot configure preview plus that JPEG output, camera
startup retries without it and still capture falls back to the preview copy. The
capture source and actual dimensions are written into the session evidence and
shown with the calibration result.
