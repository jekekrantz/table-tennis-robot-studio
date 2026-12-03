# Agent 02 handoff: photometric forward renderer

**Prepared:** 2026-12-03

**Audience:** integration/orchestrator agent without repository access

**Scope:** work pack 02 from `photometric_refinement_workpacks/02_forward_renderer.md`

**Status:** renderer implementation and isolated synthetic suite are complete; adaptation to the repository's shared `photometric_refinement_contract.py` is still integration work.

## Summary

This package adds a composable single-detection renderer. It owns raster sampling, global-shutter exposure integration, linear-light PSF application, foreground/background compositing, response invocation, renderer diagnostics, appearance derivatives, and a finite-difference reference for named state perturbations supplied by a caller.

It does not own sphere/ellipse parameterization, camera calibration/profile construction, conditional-noise fitting, likelihood evaluation, candidate detection, optimization, or trajectory/spin estimation. Existing specialized ball renderers and the monitor calibration tool were not modified.

## Files in this package

- `tools/photometric_forward_renderer.py` — implementation and provider interfaces.
- `tools/test_photometric_forward_renderer.py` — deterministic synthetic acceptance suite.
- `docs/photometric-forward-renderer.md` — model semantics, limits, usage and integration notes.
- `handoffs/agent-02-forward-renderer.md` — this orchestrator handoff.

The repository currently has many unrelated modified and untracked files. Stage only these four paths for the Agent 02 commit. In particular, do not include the other files under `handoffs/`, `tools/photometric_refinement_contract.py`, `tools/photometric_detection_refinement.py`, or other agent-owned work unless their owners explicitly request it.

## Renderer interface

The work-pack API is:

```python
ForwardRenderer.render(input, camera, model, state, flags) -> RenderResult
```

The module-local data adapters are:

- `DetectionInput`: observed/background code arrays, global ROI origin, fixed validity mask and scoring window, image domain/profile identifiers, optional full-frame size, and optional synthetic sharp linear background.
- `RendererModelSpec`: stable geometry, basis, exposure, PSF, compositor and response IDs; fixed supersampling and temporal quadrature; Gaussian truncation/support settings; optional Gaussian-motion displacement bound.
- `RendererState`: opaque geometry state, linear appearance coefficient vector, and full-exposure displacement `(dx,dy)` in pixels.
- `RenderFlags`: optional basis/appearance Jacobians and output context padding.
- `RenderResult`: predicted linear/code images, effective coverage, premultiplied foreground, basis images, unchanged valid mask/scoring window and ROI origin, profile/model IDs, diagnostics and optional feature padding.

Providers/components are deliberately separable:

- `GeometryProvider.evaluate_canonical(points_xy, time_offset, geometry_state, exposure_displacement_xy, basis_id)` evaluates a vectorized point grid. Coordinates are global `(x,y)` and phase is normalized to `[-0.5,0.5]`.
- `ResponseModel` exposes explicit `encode`, `decode`, ID and derivative. Implementations are identity, offset/range power law, and monotone piecewise-linear LUT.
- Exposure operators are `none`, fixed-count `uniform-line`, and `gaussian-moment`.
- PSF operators include identity and registered isotropic/full-covariance Gaussian PSFs. Gaussian kernels are normalized and truncated; diagonal kernels use separable convolution, rotated kernels use FFT convolution.
- Compositors are `locally-constant-background` and `sharp-reference-background`; custom compositor objects can supply the corresponding method.
- `RendererRegistry` registers stable IDs and resolves alternatives without a renderer branch per model combination.

SH channels follow the shared unnormalized order: SH0 `[1]`, SH1 `[1,nx,ny,nz]`, and SH2 appends `[nx*ny,nx*nz,ny*nz,nx²-ny²,3*nz²-1]`. Channel zero is coverage. Signed higher-order basis channels are preserved.

## Image-formation behavior

1. Sample geometry on a deterministic subpixel lattice. Supersampling defaults to 4× per axis and values below 2 are rejected.
2. Integrate exposure. `uniform-line` uses a fixed midpoint-node count (default 257, maximum 4097); the count does not adapt as parameters move. `gaussian-moment` uses covariance `d dᵀ/12`.
3. Apply PSF/motion operators in linear light before pixel-area averaging. The Gaussian operator support is capped at 128 native pixels by default. A `exposure_displacement_bound_px` fixes Gaussian-motion support across fit states and is enforced; without it diagnostics flag state-dependent support. Temporal sampling diagnostics flag a maximum high-resolution node spacing above one sample pixel.
4. Production local-background mode decodes the processed background location and predicts `(1 - K*m)*Bobs + Σ cⱼ K*Fⱼ`. It never filters the observed/background-location image a second time. An edge-gradient diagnostic indicates possible approximation mismatch; it does not estimate bias.
5. Sharp-reference mode composites against `sharp_background_linear` before PSF and pixel averaging. It is for synthetic truth/edge-crossing comparison. Edge extrapolation outside the supplied patch is reported as a padding risk when the scoring window is too close to the patch boundary.
6. Apply response encoding once after the linear prediction is complete. There is no implicit gamma/sRGB assumption.

`finite_difference_state_jacobian` takes caller-created minus/plus `RendererState` pairs and returns central differences in linear and code space, with the input, ROI, mask and scoring window held fixed. Appearance derivatives are analytic: integrated bases in linear space and response-derivative times bases in code space. At LUT knots the derivative convention is one-sided.

## Required adapter to the current shared contract

The current worktree now contains `tools/photometric_refinement_contract.py`. The renderer was implemented against the language-neutral work-pack contract before this Python contract appeared, so the two APIs are **not directly interchangeable yet**. Preserve shared names/conventions and add an adapter or a small versioned contract change; do not silently change the canonical types.

Known mapping work:

1. **Detection input.** Canonical `DetectionInput` additionally owns `ROI`, candidate, frame metadata, observation policy, and residual GGD maps. The renderer adapter currently accepts its own compact grayscale input with `roi_origin_xy` and half-open `scoring_window_xyxy`; it ignores GGD maps/candidate and only consumes `observed_code`, `background_location_code`, mask/ROI/domain/profile. The canonical `ROI` permits support extending past a full-frame edge; the renderer's `full_image_size_wh` validation currently expects its compact input patch to lie inside the full frame. An adapter must handle clipped physical-edge ROIs explicitly and keep invalid outside-frame pixels false.
2. **Geometry.** Canonical `GeometryProvider.evaluate_canonical(point_xy, exposure_phase_fraction, time_offset_seconds, state)` is scalar-point and named-state based, returning scalar coverage/normal/basis. This renderer calls once per exposure node with a vectorized `[y,x,2]` point grid and a separate displacement plus basis ID. Vectorize/wrap the canonical evaluator, map named state fields and preserve fractional coverage; do not create an alternate geometry model in Agent 02.
3. **Exposure.** Canonical `ExposureProvider.samples(frame)` returns phase fractions, weights and optional measured seconds. The renderer uses `nodes(temporal_samples)` and a separate covariance method. Add a bridge that consumes canonical `ExposureSamples`, preserves its fixed nodes/weights, and uses the Gaussian moment model only when selected. Keep timing unavailable when unmeasured.
4. **PSF.** Canonical `PSFProvider.apply_to_foreground(foreground, image_origin_xy, image_domain)` differs from `SpatialOperator.apply(image, sampling_scale)`. The renderer needs a declared opacity-preserving operator that can be applied consistently to coverage and every premultiplied basis, as well as a native-pixel support radius and explicit signal domain. The canonical PSF contract currently applies to foreground; integration must reconcile how the same physical PSF is applied to coverage/background terms without blurring the already-processed background twice.
5. **Camera response/profile.** Canonical `CameraProfile` contains a `ComponentRef` for response; it does not implement `response_for(response_id)`. Bind the referenced response component to a concrete `ResponseModel` in an adapter and preserve profile ID, domain, status and provenance. Response encode/decode behavior itself matches.
6. **Model/state IDs.** Canonical `ModelSpec` includes model/layout/likelihood IDs and calls its compositor field `compositor_id`. The renderer model uses `background_compositor_id` and does not own the likelihood ID. Map the canonical IDs explicitly. Current canonical defaults use IDs `uniform-line-exact`, `fixed-gaussian-isotropic`, and `locally-constant-observed-background`; renderer IDs are `uniform-line`, registered Gaussian IDs such as `gaussian-isotropic:0.9px`, and `locally-constant-background`.
7. **Output.** Canonical `Renderer.render(data, profile, model, state)` returns `RenderOutput` with `basis_images` as a mapping. The module returns `RenderResult` with basis images as an `[H,W,K]` array plus diagnostics/Jacobians. The adapter should map fields and choose stable basis-channel keys; diagnostics can be retained in an integration-side record if the shared `RenderOutput` remains unchanged.
8. **Response-domain PSF.** This implementation accepts only pre-composite linear-light, opacity-preserving PSFs and rejects encoded/effective-code kernels and signed sharpening filters. The provisional effective 0.9 px monitor/capture kernel must remain distinguished from a physical optical PSF; add a separate post-response/effective-domain path only if its domain and background semantics are explicit.

Suggested first integration is canonical B0 (circle/SH0/no exposure/identity PSF/local processed background/identity response), then B1 with canonical fixed-node exact uniform exposure. Use the existing synthetic fixture and a vectorized geometry mock first. The renderer's module-local tests are not end-to-end shared-contract tests.

## Verification

Run from the repository root:

```sh
python -m py_compile tools/photometric_forward_renderer.py tools/test_photometric_forward_renderer.py
python -m pytest -q tools/test_photometric_forward_renderer.py
```

Most recent isolated result: **20 passed**. Coverage includes no-ball round-trip/no-background-reblur, opaque and fractional compositing, nonlinear response order, SH order, supersampling convergence, line-exposure reversal/mass, Gaussian covariance/moments/zero limits, fixed Gaussian-motion support bound, local-vs-sharp compositors on constant and edge-crossing backgrounds, finite-difference and appearance derivatives, fixed ROI/mask/scoring window, feature padding/global coordinates, response LUT/black offset/saturation, and rejection of signed or encoded-domain PSFs.

Neighboring existing area-light and monitor-photometric tests did not collect in the default Python environment because `cv2` is unavailable. The standalone material-model subset passed 4 tests with its optional area-light integration test deselected. No camera-accuracy or physical-footage result is claimed.

## Commit boundary

This handoff is intended to be committed with the four Agent 02 files listed above. Other untracked files and other agents' handoffs in the shared repository are outside that commit. The user-facing chat completion message reports the final commit hash.
