# Table tennis audio event dataset

The dataset pairs 40 original phone microphone recordings with fitted ball flight, table impact and robot release labels from the matched 720p/240 fps session. It contains two label sets for the **same 40 recordings**. Recordings include the periods before and after the shot so they can also support background and false-positive analysis.

- **Shared bounce** uses one restitution offset and one friction coefficient across the session.
- **Per-shot bounce** uses regularized coefficients fitted separately for each shot. The table plane, robot calibration and flight parameters are shared between the variants.

## Files

- `dataset.json` lists the schema, the label indexes and the split assignment.
- `shared-bounce/index.json` and `per-shot-bounce/index.json` list the audio, label and full trajectory paths for each shot. All paths are relative to this dataset directory.
- `recordings/shot-NN/audio.wav` is the original PCM16 WAV. `recording.json` provides the sample clock, original image-and-audio contact anchor, original audio cue, command parameters, command packet bytes and predicted robot release state.
- Each recording directory also includes the original command and capture manifest, camera and audio device metadata, audio association and video frame timestamps.
- Each variant has one label JSON and one trajectory JSON per shot. Trajectories contain camera-relative incoming and outgoing position, velocity, spin and image projections. The original source video is identified by its capture ID in the recording metadata.
- `calibration/` contains the camera model, gravity axes, table plane, shared robot calibration and flight settings, and the per-shot contact-fit report.

## Event labels and clocks

`fittedImpact` is the fitted collision used by the flight and rebound model. It includes the ball center, its projection onto the table surface, position and distance relative to the phone, incoming and outgoing velocities and spins, angle to the surface, tangential and normal speeds, contact slip, restitution and friction. The radius-corrected signed plane error is positive above the table. The bounce fit weights plane contact as a constraint with uncertainty, so its collision time and the exact plane intersection can differ.

`planeIntersection` is the incoming solution's crossing of the ball-center plane, one ball radius above the fitted table. It includes the crossing time, surface point and estimated incoming state. The search spans ±60 ms around fitted impact. A missing crossing is represented by `null`. When the root is after fitted impact, the label extrapolates incoming flight through the collision and marks that assumption.

`estimatedLaunch` is the closest point on the incoming trajectory to the robot calibration's predicted release point. The search covers the 250 ms before the first observed incoming point. If the fit provides an explicit launch time, the label uses that time and reports the distance to the modeled wheel exit. Use the reported closest distance and boundary indicator to assess each label. The command log includes request time, matching outgoing packet trace entries and the captured shot clock anchor. The mapped command time inherits the capture pipeline's provisional clock association. The recorded Bluetooth send and the physical release are separate events.

Time in `*VideoSeconds` is measured from the start of the normalized video timestamps. WAV positions are zero-based sample frames. For an event at time `t`, the estimated microphone arrival sample is

```text
(t + sourceDistanceM / speedOfSoundMps - audioSampleZeroVideoSeconds) × hardwareRateHz
```

The dataset stores this as a fractional sample index. Use the table surface point for impact propagation and the estimated release center for launch propagation. Distances use the camera optical center as a proxy for the microphone. The actual microphone offset, audio processing delay and absolute audio/video clock offset remain uncalibrated. Use the WAV sample rate for playback and frequency features. Use the stored hardware rate and time origin for timestamp conversion.

Coordinates use metric, right-handed camera-relative gravity axes. The camera center is the origin and +Z points up. The table plane follows `normalCameraGravity · positionM = surfaceOffsetM`. Image coordinates are pixels in the original 1280 × 720 tracking image. Velocity is in m/s, spin in rev/s, angles in degrees and friction and restitution are dimensionless. The base restitution term and the outgoing/incoming normal speed ratio are different fields because the bounce model applies additional velocity corrections.

## Training and evaluation

Use the supplied recording-level split (30 train, 5 validation, 5 test). Keep all windows and both bounce variants for a shot in that split. The two variants are alternative annotations and share the same PCM samples. Validation and test belong to the same session as training. Split members outside training were withheld from estimating shared parameters, while each shot's local trajectory was fitted from that shot's detections.

Read `labelSource` in `dataset.json` for the label provenance. The original export used image and audio impact cues. The images-only export uses the visual change in direction and geometric endpoints. The paired comparison starts with the same visual inputs and adds the recorded acoustic cue. In all exports, the sample clock comes from the device timestamps. Evaluation against these labels measures agreement with the labeling process. An independent impact reference is needed to measure absolute audio timing accuracy. Launch times, spin, friction, restitution and plane coordinates are inferred. The recording's original audio cue fields include the selected peak and possible cue provenance, and should be excluded from model inputs if they reveal the target. Start with a wider search window around a predicted sample and inspect the fitted contact, plane intersection and original cue before tightening supervision.

To reproduce the original export from the repository root, run `python -m tools.export_audio_shot_dataset artifacts/camera-pipeline/matched-randomized-40-20261118`.

For the endpoint variants, run `python -m tools.fit_visual_endpoint_trajectories DATASET` first. Then run `python -m tools.fit_joint_robot_table DATASET --visual-endpoints` once for shared coefficients and again with `--per-shot-contact`. To produce the matched audio comparison, add `--with-audio-cue` to both joint fit commands. Export either run by passing its directory under `visual-endpoint-fit-720p240` as `--fit-root`, a new directory as `--output`, and the corresponding `--label-source` to the exporter.
