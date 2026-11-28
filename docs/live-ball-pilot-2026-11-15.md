# Live ball pilot — 2026-11-15

## Capture setup

- Samsung A34, tripod mounted, 1920×1080 at 30 fps.
- White ball, Nova single-shot pilot at 5.8 m/s and 0 rps.
- Camera-to-table fitting is limited to evidence on or inside the table boundary. The detector does not depend on net-post extensions outside the table.
- The fitted table pose remains provisional; this pilot validates capture, tracking and acoustic synchronization rather than centimetre-accurate world reconstruction.

## Camera result

The A34 camera used here does not expose Camera2 `MANUAL_SENSOR` for the selected stream. A requested 1 ms exposure was therefore not applied directly:

- First pilot, ordinary AE: approximately 20.0 ms exposure. The ball was visible, but motion blur and its table reflection sometimes merged into one foreground component.
- Second pilot, minimum AE exposure compensation: approximately 7.0 ms exposure at ISO 44. The ball was cleanly tracked through the useful view.

The application now applies minimum negative AE compensation whenever the tracking profile is active and manual sensor control is unavailable. Requested and applied values remain separate in diagnostics.

## Tracking and sound result

`tools/analyze_ball_capture.py` implements an inspectable offline prototype:

1. build a static median background from the tripod pre-roll;
2. find semi-dense changed components at half resolution;
3. connect candidates with a velocity-gated tracker that tolerates missed frames and bounce direction changes;
4. identify visual bounces from downward-to-upward image motion;
5. associate raw-microphone impact candidates on the Android boot-time clock.

For the second pilot:

- 28 detected positions across frames 61–89, 96.6% temporal coverage;
- first visible bounce at frame 69 / 2.297 s;
- first bounce sound at 2.321 s, 23.8 ms from the visual estimate;
- launch sound at 2.051 s, 20.1 ms from first visual detection;
- a second visual table contact at frame 85 / 2.830 s; no confident acoustic candidate was associated with it.

The reported timing differences are agreement between two detectors, not physical ground-truth errors. At 30 fps, visual event time alone is quantized to roughly 33 ms.

## Reproduce

```bash
/tmp/tt-table-sfm-venv/bin/python tools/analyze_ball_capture.py \
  artifacts/live-ball-pilot/single-002/source.mp4 \
  --audio-json artifacts/live-ball-pilot/single-002/source-audio.json \
  --output-dir artifacts/live-ball-pilot/single-002
```

The output directory contains the source media, trajectory CSV, JSON KPIs, background image, contact sheet and annotated overlay video.

