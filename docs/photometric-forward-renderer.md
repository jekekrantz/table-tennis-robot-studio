# Photometric forward renderer (work pack 02)

## Scope and ownership

The implementation is in [`tools/photometric_forward_renderer.py`](../tools/photometric_forward_renderer.py), with deterministic synthetic acceptance coverage in [`tools/test_photometric_forward_renderer.py`](../tools/test_photometric_forward_renderer.py). It owns point sampling, exposure integration, spatial PSF operators, compositing, response invocation, renderer diagnostics, appearance derivatives, and a finite-difference reference for caller-supplied state perturbations.

Geometry parameterization remains with work pack 01. The immutable camera profile and its calibrated component status/provenance remain with work pack 06. Likelihood fitting, optimizer, covariance estimation, and candidate detection remain outside this module. Existing specialized renderers were left untouched.

## Interface and registration

`ForwardRenderer.render(input, camera, model, state, flags)` returns a `RenderResult` containing linear and encoded predictions, effective coverage, premultiplied foreground, optional basis images and appearance Jacobians, the unchanged validity mask and scoring window, profile/model IDs, and diagnostics. The Python dataclasses are a renderer adapter for the language-neutral shared contract; the lead can map the shared `DetectionInput`, `CameraProfile`, `ModelSpec`, and `ParamState` types without changing rendering algorithms.

The `RendererRegistry` resolves stable geometry, exposure, PSF, and compositor IDs. Geometry providers implement `evaluate_canonical(points_xy, time_offset, geometry_state, exposure_displacement_xy, basis_id)` and return coverage plus either normals or premultiplied basis images. Camera profiles implement `response_for(response_id)`. Spatial and compositor alternatives follow small protocols, so geometry, response, exposure, PSF, and compositing implementations can be replaced independently.

Minimal setup:

```python
registry = RendererRegistry.with_core_operators()
registry.register_geometry("sphere-v1", sphere_geometry_provider)
psf = GaussianPSF.isotropic(0.9)
registry.register_psf(psf)
renderer = ForwardRenderer(registry)

model = RendererModelSpec(
    geometry_id="sphere-v1", basis_id="sh1", exposure_id="uniform-line",
    psf_id=psf.operator_id,
    background_compositor_id="locally-constant-background",
    response_id=camera_profile.response_id,
    supersampling=4, temporal_samples=257,
)
result = renderer.render(detection_input, camera_profile, model, param_state)
```

Map arrays as `[y,x]`, use integer pixel centers, and pass geometry coordinates in the same explicit `image_domain` as the observation/background. `roi_origin_xy` is the patch origin in global image coordinates. When supplied, `capture_profile_id` must match the selected profile, and `full_image_size_wh` is checked against the ROI. The renderer never rectifies or resamples the observed/background images.

## Image formation

The raster uses a fixed supersampling lattice (default 4× per axis, minimum 2×). Exposure and geometry are integrated before the PSF; the optical/effective-linear PSF is applied before pixel-area averaging; camera encoding runs once on the final linear prediction. SH basis order matches the shared contract: SH0 `[1]`, SH1 `[1,nx,ny,nz]`, and SH2 appends `[nx*ny,nx*nz,ny*nz,nx²-ny²,3*nz²-1]`. Channel zero is coverage, and signed higher-order bases are not clamped.

Built-in model IDs:

- Exposure: `none`, `uniform-line`, `gaussian-moment`.
- PSF: `identity`, plus registered isotropic or full-covariance `GaussianPSF` instances.
- Compositor: `locally-constant-background`, `sharp-reference-background`.
- Response: `identity`, explicit offset/range `PowerLawResponse`, or monotone piecewise-linear `LUTResponse` supplied by the camera profile.

The uniform line exposure uses a fixed midpoint quadrature count from `RendererModelSpec.temporal_samples`; it does not adapt as a parameter moves. The default 257 samples can be increased up to 4097, and diagnostics report the largest temporal step in high-resolution pixels. Values above 1 indicate that the selected fixed quadrature may undersample the motion path. The Gaussian motion option uses covariance `d dᵀ / 12`. Its sign is ambiguous, and zero displacement has no observable orientation.

Gaussian kernels use normalized finite sampled kernels, truncated at the configured sigma support (4σ by default). Axis-aligned kernels use separable 1D convolution; rotated kernels use FFT convolution. The renderer expands the evaluated geometry/background by the operator halo, then crops back to the fixed ROI and optional feature padding. Operator support is capped at 128 native pixels by default; raise `max_operator_support_px` explicitly for larger PSF or moment-matched blur. A rotated rank-one Gaussian receives a small subpixel normal variance for a stable discrete kernel; its native-pixel variance is included in diagnostics. Gaussian operators preserve DC gain and their sampled moments are covered by tests.

### Background compositing

The production compositor decodes the already-processed background location and predicts

`(1 - K*m) * Bobs + Σ cⱼ K*Fⱼ`

where `K` is the selected linear-light operator and `Fⱼ` are premultiplied basis images. It does not convolve the background a second time. This approximation is exact for locally constant linear background, but differs at sharp edges. `boundary_model_mismatch` reports the number and maximum gradient of covered background pixels above 0.01 relative radiance per pixel; that is an edge-risk indicator, not an estimate of bias.

The sharp-reference compositor requires synthetic `sharp_background_linear` and filters the full latent composite. It is the reference path for edge-crossing experiments. Its source is edge-extended outside the supplied patch; `sharp_reference_background_padding_risk` is true when the scoring window is closer to the patch edge than the operator support. Supply a padded patch with the scoring window well inside that halo for reference comparisons.

## Derivatives

For fixed rendered geometry, the linear appearance Jacobian is the integrated basis image. The code-space Jacobian multiplies that by the response derivative. `PowerLawResponse` uses its explicit derivative with zero slope outside unclipped linear range; `LUTResponse` uses the selected piecewise-linear segment slope. At a LUT knot the derivative is one-sided by convention.

`finite_difference_state_jacobian(...)` accepts caller-created minus/plus `RendererState` values and a parameter step. It renders both against the same input/model/ROI/mask/scoring window and returns linear and code-space derivatives. This is the numerical reference for work pack 04; geometry-state perturbation conventions remain owned by the shared parameter schema. Geometry providers should return integrated fractional coverage or their own derivatives where available; binary pixel-center coverage is rejected as the production sampling configuration (`supersampling < 2`).

## Boundaries and integration requirements

- This first implementation is grayscale luma only. It does not assume sRGB or gamma 2.2; response encode/decode is explicit. RGB linearization, rolling shutter, native-to-rectified mapping, and calibrated empirical kernels need provider extensions.
- PSFs are applied in linear light before compositing. A measured encoded-domain or rectification-domain kernel must not be registered as this physical PSF. The constructor rejects non-linear-light `GaussianPSF`; add a separate post-response/effective-domain operator if that approximation is needed.
- A pre-composite spatial operator must declare `is_opacity_preserving=True`. Signed ISP sharpening kernels are rejected at the opacity stage; they need a separate post-composite processing model.
- Exact uniform exposure supports arbitrary displacement within the fixed 4097-node quadrature limit and reports temporal under-sampling. Gaussian support is limited by the configured operator-support cap. No frame rate or exposure time is inferred.
- All input code arrays must be normalized `[0,1]`, finite, and from one image domain. Renderer input `observed_code` is carried for contract compatibility and validation; rendering itself consumes the background location, geometry, profile response, and model state.
- A Gaussian-moment fit should use fixed quadrature, operator IDs, response, image domain, and ROI across comparisons. Set `exposure_displacement_bound_px` from the fit prior to keep its Gaussian kernel support fixed; states beyond the bound are rejected. Without the bound, diagnostics mark operator padding as state-dependent. `max_operator_support_px` remains the hard cap.
- Calibration values from the current monitor pipeline remain provisional. The renderer makes no physical-camera accuracy claim until work pack 06 supplies validated exports and work pack 05 evaluates held-out truth.

## Verification

Run the isolated tests with:

```sh
python -m pytest -q tools/test_photometric_forward_renderer.py
```

The tests cover no-ball background round-trip without a second blur, full/partial coverage, nonlinear-response ordering, SH channel order, area convergence, exact-line reversal and mass, Gaussian covariance/moments, constant-background agreement between compositors, edge-crossing mismatch diagnostics, fixed-support derivatives, feature padding/global origin, LUT/black-offset/saturation behavior, and rejection of signed or encoded-domain PSFs. The isolated suite passed 20 tests on 2026-12-03.
