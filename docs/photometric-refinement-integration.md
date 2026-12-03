# Photometric refinement integration contract

This document records the repository boundary for the single-detection inverse-renderer work. The shared Python contract is in `tools/photometric_refinement_contract.py`; it defines data and provider interfaces but intentionally does not implement a detector, renderer, likelihood optimizer, or tracking loop.

## Repository boundary

- The existing proposal sources remain responsible for finding candidates. Python candidates from `tools/drill_signed_ball_proposals.py` already include full-frame center/extent values; the C++ candidate record in `tools/ball_detection_candidates.h` contains center, minor/major diameter, angle, score and polarity. Convert one existing proposal into `CandidateSeed` and preserve full-image `(x,y)` coordinates.
- `candidate_seed_from_signed_proposal` adapts the existing Python `[cx,cy,width,height,area,score]` record. `candidate_seed_from_cpp_fields` keeps the C++ candidate's principal-axis major/minor diameters and angle instead of flattening them into an axis-aligned box. `CandidateSeed.extent_xy` means image-axis width/height when orientation is absent and principal major/minor diameters when `orientation_radians` is present.
- The current `tools/robust_background.py` predictor returns background mean, variance, support and asymmetric scales. Those are not a conditional GGD parameter map, so the integration layer must not reinterpret its variance or scales as GGD `alpha` and `beta`.
- `tools/monitor_photometric_models.py:evaluate_noise_model` evaluates the current conditional GGD table at one expected intensity and signed-gradient location and returns `mu`, `alpha`, `beta`, selected cell and fallback diagnostics. A caller can evaluate it over the fixed ROI to make residual-location, scale and shape maps. Its location and scale use decoded 8-bit luma units; `normalize_ggd_code_units` divides `mu` and `alpha` by 255, while `beta` stays dimensionless. The returned residual `mu` stays separate from `background_location_code`.
- The refinement input is one candidate, one observed ROI, the matching background peak/location, a fixed validity/scoring region and pixelwise conditional-noise maps. This does not add a competing candidate or tracking path.

## Frozen conventions

- Arrays are ROI-local `[y,x]`; all candidate and calibration lookup coordinates are full-image `(x,y)` pixel coordinates. `ROI.origin_xy` is the full-image location of array element `[0,0]`; `full_image_size_wh` identifies the source image, its scoring window is fixed ROI-local `xyxy`, and padding is recorded explicitly. Pixels outside the source image must be false in the validity mask.
- External luma code values and GGD scale/location are normalized to `[0,1]` code units. `background_location_code` is the background peak/location. `residual_location_code` is the conditional residual location relative to that peak, and must not be added twice. `residual_alpha_code` and `residual_beta` are the conditional GGD scale and shape. All arrays share the same ROI shape and valid mask.
- `ResponseProvider.decode` and `.encode` define the explicit code/relative-linear-light conversion. Foreground basis coefficients and `RenderOutput.foreground_linear` use relative linear-light units; normalized observed/background/predicted code maps use `[0,1]`. No gamma curve is implicit.
- `CameraProfile` references geometry, response, PSF, noise and timing components with independent IDs, versions, provenance and evidence status (`validated`, `provisional`, `mock` or `unavailable`). The synthetic profile marks only its timing component unavailable; it makes no camera-calibration claim.
- Real image-domain identifiers must match exactly (`native` or `rectified`). Rectification, luma conversion, bit depth, quantization step and clipping bounds belong to the capture profile and cannot be inferred by the refiner.
- `FrameMetadata` carries measured seconds only. A nominal frame rate does not populate exposure or row-readout timing. Uniform integration uses normalized exposure-phase samples, so local pixel displacement can still be fitted when exposure duration is unavailable; absolute-time and rolling-shutter mapping remain `None` unless measured.
- `ObservationPolicy` names the validity-mask, saturated-pixel, occlusion and background-border policies and includes their provenance. The fixed mask lives on `DetectionInput`, so a model cannot silently change its scored pixels.
- `ShapeSummary` stores `S=A*A^T` in px². Its area-equivalent radius is `det(S)^(1/4)` and its semi-axes are square roots of the eigenvalues.
- Appearance basis IDs use the unnormalized order `sh0=[1]`, `sh1=[1,nx,ny,nz]`, and `sh2` appends `[nx*ny,nx*nz,ny*nz,nx²-ny²,3*nz²-1]`. Local normal axes are x right, y down, z toward camera. Basis values include fractional coverage; signed terms are not individually clamped.
- `ModelSpec` selects geometry, SH basis, exposure, PSF, compositor, response and likelihood by stable component IDs. `ModelRegistry` provides B0/B1 and supports registered alternatives. An effective-affine geometry that already absorbs motion cannot be composed with explicit exposure blur.
- `GeometryProvider`, `ExposureProvider`, `PSFProvider`, `ResponseProvider`, `NoiseProvider`, `Renderer`, `Likelihood`, and `Refiner` are typed protocols. Renderer and likelihood results keep predicted appearance, coverage, residual GGD parameters, data NLL, diagnostics and fit result fields separate.
- The observed background location is already camera-processed. Exposure and PSF operators act on the foreground prediction; do not blur the observed background a second time. A reference sharp-background compositor is a separate synthetic/edge-aware model choice.

## Shared synthetic fixture and tests

`fixtures/photometric-refinement/shared-contract-v1.json` is a small quantized disk over a constant background. It provides a native-domain profile with mock identity response/PSF and mock Gaussian-as-GGD values (`beta=2`). Its geometry and appearance truth are for API/adapter tests only. No timing is fabricated. JSON array serialization is intended for small fixtures; production callers should pass NumPy arrays in memory.

Run the contract tests with:

```sh
python -m pytest tools/test_photometric_refinement_contract.py -q
```

## Remaining integration work

1. Geometry, rendering, likelihood, refinement and calibration-bridge implementations are now present in the repository. Their Python wrapper types and model/provider IDs are not yet all interchangeable with this canonical contract. Add thin adapters that map fields and IDs; do not copy the algorithms or silently fork the shared names and units.
2. The adapter from real capture/background data must construct one fixed ROI and fixed validity/scoring mask, evaluate the selected noise provider over that ROI, and carry the exact profile ID/domain. Invalid, clipped and occluded pixel policy must be explicit.
3. Keep the currently provisional response/PSF/noise/geometry exports marked provisional until their independent validation is complete. Do not infer rolling-shutter mapping from nominal FPS or use synthetic fit error as camera accuracy.
4. Acceptance still requires a shared-input end-to-end run: forward-model edge/exposure checks, known center/radius/displacement recovery, identity and nonlinear response, fixed Gaussian and GGD scoring, weak-parameter diagnostics, model ablations, and held-out synthetic mismatch/runtime reporting. The independent mock suites do not replace these integration gates.
