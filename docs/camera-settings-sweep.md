# Camera settings sweep

`tools/sweep_camera_settings.py` explores Camera2 settings without navigating the
app UI. It reads the selected camera's advertised profiles, records a short clip
for each generated case, and downloads both the MP4 and a JSON sidecar containing
the requested configuration and per-frame `CaptureResult` values.

Build the debug APK, enable wireless debugging, then run:

```bash
python3 tools/sweep_camera_settings.py run
```

For a shorter smoke sweep:

```bash
python3 tools/sweep_camera_settings.py run --quick
```

The default output is a timestamped directory under
`artifacts/camera-settings-sweeps/`. Important files are:

- `camera-sweep-summary.json`: ranked applied exposure, ISO, frame duration,
  sampled result rate, brightness and clipping measurements;
- `camera-sweep-summary.csv`: the same comparison for quick inspection;
- `camera-sweep-*-CASE.json`: full requested settings and per-frame results;
- `camera-sweep-*-CASE.mp4`: the corresponding encoded sample;
- `camera-metadata.json`: the characteristics used to generate the plan.

Use `plan` to inspect a connected phone without recording:

```bash
python3 tools/sweep_camera_settings.py plan
```

An existing output directory can be summarized again without a phone:

```bash
python3 tools/sweep_camera_settings.py summarize \
  --output artifacts/camera-settings-sweeps/RUN_DIRECTORY
```

The sweep intentionally tests ordinary 4K, 1080p and 720p recording, available
constrained-high-speed profiles, negative AE compensation, and manual exposure/ISO
probes in both ordinary and 720p high-speed capture. Manual probes are attempted even when the device does
not advertise `MANUAL_SENSOR`; the report classifies them as applied or
ignored/clamped from the returned results. A requested value is never reported as
an applied value.

Use `--match` to isolate part of the generated plan, for example:

```bash
python3 tools/sweep_camera_settings.py run --match high-speed-manual
```

The default ranking prefers the shortest median applied exposure. That finds
promising motion-blur settings, but it is not a complete image-quality metric.
Review brightness, clipping and the sample videos before choosing the final mode.
