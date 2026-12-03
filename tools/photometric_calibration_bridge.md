# Photometric calibration bridge

`photometric_calibration_bridge.py` is the downstream provider boundary for
single-detection image models. `CameraProfile` is the type from
`photometric_refinement_contract.py`; the bridge returns a
`CalibrationProfileBundle` that carries that canonical profile in
`.camera_profile` alongside concrete provider instances. It adapts the existing
`monitor-camera-calibration/v1` export and also loads small deterministic
`photometric-calibration-bundle/v1` fixtures. It exposes the canonical
`photometric-camera-profile/v1` through `.camera_profile`. It does not modify
or run the standalone calibration fitter.

## Stable interfaces

- `CalibrationProfileBundle` is frozen and stores the mode, capture and
  processing identities, concrete providers, normalized intensity convention,
  immutable component provenance, and `CaptureSettings` with requested and
  applied mode-level settings. Its `.camera_profile` property returns
  the frozen canonical `CameraProfile` reference type from the shared contract;
  the shared profile carries the capture identity, encoding, and component refs.
- Exported v1 reports do not currently declare a structured image encoding.
  The bridge marks its normalized-code fields as placeholders, includes that
  provenance in the shared response ref, and requires callers to pass channel,
  color space, code range, original bit depth, and quantization step through
  `validate_compatibility` before confirming input compatibility.
- `GeometryProvider` exposes pixel-coordinate mapping, camera rays, and optional
  source-row lookup. Pixel coordinates use top-left pixel centers. Callers must
  pass their domain; native and rectified coordinates are never interchanged
  implicitly.
- `ResponseCurve` implements `encode(relative_linear)` and `decode(code)` for
  identity, explicit power-law/black-offset, and monotone LUT curves. The
  default out-of-support policy is an error. Callers can explicitly request
  `outside="clip"`, `"invalid"`, or `"linear-extrapolate"`; extrapolated values
  are marked. `derivative_encode` is analytic for power law and piecewise for a
  LUT. External code values use normalized [0,1] units.
- `GaussianPsf` exposes covariance and a normalized identity/isotropic/anisotropic
  Gaussian kernel. Its record declares coordinate and radiometric domains,
  pixel-area integration, sampling convention, and already included image
  formation effects. An incomplete sampling convention requires an explicit
  `sampling_policy`/compatibility choice before use.
- `TimingProvider` returns exposure offsets only when supplied. Nominal frame
  rate is metadata and never becomes exposure timing. `CaptureSettings` keeps
  requested tracking exposure separate from applied profile exposure; those
  values and aggregate temporal summaries are not treated as per-frame timing.
  Row timing requires an explicit row lookup or sampling map; native image Y is
  never assumed to be the sensor row.
- `SpatialGainMap` is an optional immutable bilinear gain-map provider. It
  declares image/radiometric domains, grid origin/spacing, normalization, target,
  and provenance. It only answers gain queries; compatibility blocks applying
  it to an already processed background or to a model whose local appearance
  parameters already absorb camera gain. A renderer must explicitly select
  foreground-linear normalization semantics before using it.
- `ConstantNoise`, `SmoothConditionalNoise`, and `ExportedGgdNoise` implement the
  same `predict(expected_code, gx, gy)` protocol. The exported GGD adapter calls
  `tools.monitor_photometric_models.evaluate_noise_model` so its interpolation
  and sparse-cell fallback stay identical to calibration. It converts luma
  location/scale from 8-bit codes into normalized code; beta is dimensionless.
  It preserves the evaluator fallback and identifies its piecewise-smooth
  support behavior. Conditional providers declare feature ranges, gradient
  units, stencil, and border convention; compatibility requires an explicit
  matching feature contract.
- `validate_compatibility(input, profile, model)` checks dimensions, coordinate
  domain, code range, channel/color space, crop/stabilization and capture or
  processing identity. Provisional providers require an explicit entry in
  `allowExperimentalFallbacks`. PSF sampling and already included effects are
  checked to prevent silent double counting. Selecting a provider also requires
  explicit full-image dimensions, image domain, and capture identity; response,
  PSF, timing, shading, or noise selection requires processing identity when
  that provider is tied to one. Any exported crop, stabilization, or focus
  identity must also be supplied when selecting a provider.
- `convert_code_values` and `convert_ggd_affine` perform explicit affine code
  conversion. Both GGD location and alpha are scaled; beta is unchanged. Do not
  transform a GGD through nonlinear gamma as if it remained a GGD.

Example:

```python
from tools.photometric_calibration_bridge import adapt_monitor_calibration, validate_compatibility

bundle = adapt_monitor_calibration(export, mode="720p240", intensity_channel="Y")
profile = bundle.camera_profile
compat = validate_compatibility(
    {"imageSize": [1280, 720], "imageDomain": "native", "channel": "Y",
     "colorSpace": "normalized-luma-code", "codeRange": [0, 1],
     "originalBitDepth": 8, "quantizationStep": 1 / 255,
     "captureProfileId": bundle.capture_profile_id,
     "cropId": bundle.crop_id, "stabilizationId": bundle.stabilization_id,
     "focusDistanceDiopters": bundle.focus_distance_diopters},
    bundle,
    {"geometryId": "camera", "allowExperimentalFallbacks": ["geometry"]},
)
# Pass `profile` to renderer/refiner APIs; retain `bundle` for provider queries.
```

## Current export boundary and limitations

The adapter verifies the base `monitor-camera-calibration/v1` schema and, when
present, the optional `monitor-camera-renderer-models/v1` index. It follows
index pointers and uses only the documented v1 direct paths when the index is
absent. Unknown top-level or index schemas produce an unsupported profile
rather than guessed fields. The current exporter source writes the index and
reference evaluator contract, but the saved calibration reports in this
workspace predate that index and contain only direct v1 fields.

The saved reports were enumerated and adapted in both modes. None contains a
renderer index or response, PSF, timing, shading, or noise model fields. Two
reports (`20261118-134359` and `20261118-152854`) contain direct solved geometry
for 720p240 and full-res; both fail their held-out target and remain
provisional. The inspected report
`artifacts/monitor-calibration/20261118-152730/calibration.json` has
`solution: null`, so its geometry is absent. Mode dimensions and capture
settings remain separate. The bridge does not derive mode geometry from
sensor `cameraMetadata`, which lacks the mode's output mapping and solved
projection. Synthetic export tests exercise the current index and direct v1
paths; stored reports verify the legacy no-index behavior.

- Where a solved geometry record is exported, it uses
  `solution.cameraMatrix`, `distortionOpenCV`, `imageSize`, and `meetsTarget`.
  The video refit described by the shared contract has 1.554 px held-out RMS
  against a 0.5 px target, so it remains provisional. Such a solution describes
  distorted image pixels; a native-to-rectified mapping and sensor-row sampling
  map are not currently exported.
- Where exported, the exposure `rendererCurve` has separate R/G/B LUTs. The
  adapter will not silently treat an RGB channel curve as decoded H.264 luma. Pass
  `response_channel="R"`, `"G"`, or `"B"` only when the input uses that channel
  and matching processing profile. The end-to-end displayed-code response is
  never used as camera linearization.
- Where exported, effective PSF covariance can be read from
  `effectivePsf.covariancePx2`, but
  the model definition is locally rectified and combines display, sampling,
  ISP, and codec effects. Pixel-area integration and a full-frame mapping are
  not stated. It remains provisional and requires explicit coordinate and
  sampling approximation selection; do not treat it as a camera-only optical
  PSF or combine it with the same blur components twice.
- Where exported, `temporalCameraCalibration` retains sampled exposure, frame,
  rolling-shutter, and sensor timestamp metadata. Its renderer `timingModel` reports
  unavailable because sensor-to-encoded-frame correspondence and sensor-row to
  output-row mapping are unvalidated. For a 240 fps mode with a timing record,
  the bridge retains nominal fps only; per-frame exposure timing and row timing
  remain unavailable.
- Conditional GGD may be exported as `separate-profiles`. Select an exact
  `processing_profile_id`; the evaluator uses predicted luma in 0..255 and
  signed normalized X/Y gradients with the exported Sobel stencil. Its `mu` is
  residual location against the leave-one-frame-out temporal-median reference,
  not background peak/location. Current pose-held-out estimates are still
  provisional for real-scene use.
- When the fitted shading decomposition is exported, it is marked unsupported
  as a generic camera gain map because it has a scale ambiguity.
  The synthetic `SpatialGainMap` interface is available for future exports with
  explicit generic semantics. It is not automatically applied to backgrounds
  or foreground radiance.

The current `rendererModels/v1` index points to fitted geometry, response, PSF,
timing, shading, and noise records, but several fields needed for safe provider
use are still missing from the exports: structured image channel/range/bit-depth
identity; native-to-rectified and sensor-row mappings; PSF pixel integration,
sampling, and full-frame coordinate semantics; and a validated per-frame
sensor-to-encoded-frame timing join. The timing summary retains requested/applied
settings and aggregate sensor/encoded diagnostics, but does not establish a
per-frame join. The shading decomposition remains ambiguous. The bridge imports
only model records whose semantics are explicit and leaves incomplete providers
unavailable or provisional.

The checked-in fixtures are synthetic and not user captures. They establish
interfaces and numeric conventions only; they do not establish physical camera
accuracy. Completing the generic fields above lets the adapter import those
models without changing renderer, score, or solver interfaces.

## Verification

- `python3 -m pytest -q tools/test_photometric_calibration_bridge.py tools/test_photometric_refinement_contract.py` — 31 passed.
- `conda run -n c4 python -m pytest -q tools/test_photometric_calibration_bridge.py tools/test_photometric_refinement_contract.py` — 31 passed.
- `conda run -n c4 python -m pytest -q tools/test_monitor_photometric_models.py` — 46 passed.
- `python3 -m py_compile tools/photometric_calibration_bridge.py` and parsing all seven fixture JSON files — passed.
- A read-only adapter smoke check loaded all 11 saved `monitor-camera-calibration/v1` reports across 22 modes: geometry was absent in 16 modes, provisional in 4, and unsupported in 2; no mode provided usable per-frame exposure timing. Capture settings were retained in 20 modes.

## Fixtures

`tools/fixtures/photometric_refinement/` contains ideal identity, nonlinear
black-offset response plus optical Gaussian/pixel integration, anisotropic PSF
plus row timing/conditional noise, a provisional effective rectified fallback,
malformed/mismatched examples, a separate full-resolution JPEG profile, and an
unsupported export-schema case. The fields are deterministic and small; the
4×4 row-map fixture deliberately isolates coordinate-map behavior. Synthetic
high-speed H.264, ordinary YUV, and full-resolution still profiles remain
separate.
