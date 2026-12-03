# Agent 01 handoff: geometry, shape, and exposure parameterizations

**For:** the integration/orchestrator agent (may not have this checkout mounted)

**Repository:** `/home/ekz/table-tennis-robot-studio`

**Work package:** 01, from `01_geometry_and_parameterizations.md`

**Status:** implementation and focused verification complete; provider adaptation and end-to-end integration remain for the orchestrator.

## 1. Ownership and commit contents

This work implements only geometry/exposure parameterizations. It adds:

- `tools/photometric_geometry.py` — continuous geometry providers, exposure geometry, and rolling-shutter timing helpers.
- `tools/test_photometric_geometry.py` — 22 deterministic unit tests, including synthetic pinhole-camera rays.
- `tools/photometric_geometry.md` — model IDs, semantics, examples, validation command, and limits.
- `handoffs/agent-01-geometry-exposure.md` — this integration handoff.

These four paths are committed together. Existing worktree changes in camera calibration, Android capture, detector experiments, and the other photometric work packages were not staged or committed by this change. Do not use `git add -A` in this checkout without reviewing the other agents' work.

## 2. Implemented geometry interfaces

`geometry_provider(model_id, ...)` registers the following choices. All image-space queries use continuous full-image `(x,y)` pixel-center coordinates, x right/y down. Local disk normals use x right/y down/z toward camera.

| Provider ID | State/layout | Semantics and support |
| --- | --- | --- |
| `circle-v1` | `ShapeState(center_xy, radius_px)`; vector `(center_x, center_y, log_radius)` | Hard circular support. Radius is positive by construction. |
| `affine-effective-v1` | `ShapeState(center_xy, radius_px, anisotropy_a, anisotropy_b)`; vector adds the two anisotropy values | Effective observed ellipse. It absorbs apparent blur and rejects an additional explicit exposure model. |
| `affine-pre-exposure-v1` | Same affine state/vector | Shape before explicit motion. Compatible with line or Gaussian motion models. |
| `perspective-sphere-v1` | `PerspectiveSphereState(center_projection_xy, depth_m)`; vector `(center_projection_x, center_projection_y, log_depth)` | Static exact ray/sphere intersection, physical radius fixed at 0.020 m. Requires ray and projection callbacks from the calibration adapter. Explicit exposure motion is rejected. |

Affine disks use `A = r exp(Q)`, `Q=[[a,b],[b,-a]]`. The small-anisotropy series is used near zero; there is no angle singularity at the circle. Each affine optimizer coordinate is bounded to `[-2,2]`. `ellipse_metrics` reports `S=A A^T`, `sqrt(abs(det(A)))`, and descending semiaxes. No area-conservation constraint is imposed. Affine appearance normals are evaluated in warped canonical-disk coordinates and are empirical texture coordinates, not physical ellipsoid normals.

`evaluate_canonical(point_xy, time_offset_s, state, ...)` returns hard support, canonical coordinates, an optional normal, and requested basis values. The point query is continuous and does not rasterize pixels. Its SH IDs are `sh0-v1`, `sh1-v1`, and `sh2-v1`; values follow the shared unnormalized order and are zero outside support. `finite_difference_canonical_jacobian` is a numerical reference for the smooth canonical-coordinate map only; the hard boundary has no classical derivative.

The perspective provider chooses the nearest positive ray/sphere intersection and returns the camera-local physical normal. Its projected silhouette is computed from a dense tangent contour; `support_bounds` dilates by a configurable pixel margin (default 1 px). The camera adapter must validate that margin for its distortion model. The projected silhouette center can differ from the projected 3D sphere center off-axis.

## 3. Implemented exposure and rolling-shutter interfaces

`exposure_provider(model_id)` supplies:

- `exposure-none-v1`: zero center offset.
- `exposure-line-v1`: total pixel displacement `d` over the exposure. With exposure duration `T`, the center offset at time offset `t` is `d*t/T`; midpoint quadrature offsets span `tau` in `[-0.5,0.5]`. Symmetric exposure is invariant to direction reversal. Support bounds include path extent and optional row-time interval.
- `exposure-gaussian-motion-v1`: uses covariance `dd^T/12`, leaves the mean center unchanged, and exposes the isolated-disk relation `S_eff = S + dd^T/3`. Its support is explicitly an N-sigma truncation because Gaussian support is infinite.

`UniformLineExposure.small_nonzero_seed` supplies a deterministic small optimizer seed where the symmetric blur derivative is flat at zero. `seed_from_motion_covariance` extracts a principal-axis displacement from a `dd^T/12` estimate and uses a sign convention for reporting only; covariance cannot recover direction sign.

`RollingShutterTiming` requires an explicit source-sensor scan axis/origin/extent/readout duration and reference timestamp. The default reference is the middle of the scan, corresponding to midpoint exposure at the center row. Each point/subpixel time is computed from its source coordinate or an output-to-source callback; timing is never inferred from FPS. Missing timing or mapping returns `unavailable`; an out-of-scan source coordinate returns `invalid`. A local source-from-output Jacobian maps the time gradient through rectification.

`local_inverse_warp_matrix` implements `W^-1 = I - v grad(t_mid)^T` and rejects near-singular or ill-conditioned transforms. `local_inverse_warp_point` applies the matching local first-order correction. The exact source-coordinate timing operator should be preferred when calibration mapping is available.

## 4. Important integration mismatch to resolve

The geometry provider in this package follows the assigned work-package shape: a single point query, time in seconds, and a `ShapeState`/`PerspectiveSphereState`; exposure is a separate provider. The renderer API present in the worktree when this handoff was written has a different interface:

```python
# tools/photometric_forward_renderer.py
evaluate_canonical(points_xy, time_offset, geometry_state,
                   exposure_displacement_xy, basis_id)
```

That renderer passes vectorized points and normalized `time_offset` in `[-0.5,0.5]`; its state carries `exposure_displacement_xy`. The shared protocol in `tools/photometric_refinement_contract.py` also differs, accepting a single point plus `exposure_phase_fraction`, `time_offset_seconds`, and a mapping state. Its current default registry uses IDs such as `circle`, `effective-affine-disk`, `perspective-sphere`, `sh0`, `none`, `uniform-line-exact`, and `uniform-line-gaussian`. Those files were outside this package's ownership and were not changed here.

Before end-to-end integration, add a narrow adapter or versioned interface update. A renderer adapter can:

1. Convert its mapping state to a provider state (`ShapeState` or `PerspectiveSphereState`).
2. Map IDs at the boundary, for example `circle` ↔ `circle-v1`, `sh0` ↔ `sh0-v1`, `uniform-line-exact` ↔ `exposure-line-v1`, and `uniform-line-gaussian` ↔ `exposure-gaussian-motion-v1`.
3. Convert normalized line time `tau` to seconds with `time_offset_s = tau * exposure_duration_seconds`; create `ExposureState(exposure_displacement_xy)` and pass `UniformLineExposure` for explicit line exposure.
4. Evaluate the provider over the renderer's point array (initially by a simple pointwise adapter; vectorize only after correctness is established), then return coverage and normals or bases in the renderer's expected array shape. Outside-support basis values are already zero; renderer basis channel zero must be coverage.
5. For Gaussian motion, query geometry at the mean center and pass motion covariance to the renderer's Gaussian operator. Do not also shift the center along explicit line samples.

The current static perspective provider cannot serve B5's moving-sphere case. A separate perspective motion state with camera-space velocity/depth motion is required before combining exact perspective geometry and exposure; no velocity parameter should be introduced implicitly.

## 5. Verification evidence

From the repository root:

```sh
python -m unittest tools.test_photometric_geometry
/tmp/tt-table-sfm-venv/bin/python -m unittest \
  tools.test_photometric_geometry \
  tools.test_camera_geometry \
  tools.test_rolling_shutter_model
/tmp/tt-table-sfm-venv/bin/python -m py_compile \
  tools/photometric_geometry.py tools/test_photometric_geometry.py
```

Results at handoff: **22 focused tests passed; 34 combined tests passed; compilation passed.** The default Anaconda interpreter lacks `cv2`, so the neighboring camera and rolling-shutter tests were run using the repository's `/tmp/tt-table-sfm-venv` Python, which has OpenCV installed. The focused geometry tests also pass with the default interpreter.

Synthetic checks cover circle/zero-anisotropy equivalence, affine determinant/orientation/semiaxes and inverse stability, canonical-coordinate finite differences, basis order/parity/masking, support bounds, path endpoints/reversal, motion covariance and effective-shape relation, nonzero seeding, exact source-row timing, rectification gradients, local rolling-shutter shear/stretch and singularity, and perspective ray intersection/silhouette against analytic or independent references. No real-camera accuracy is claimed.

## 6. Orchestrator next steps

1. Review the four committed files and map the provider IDs/state layouts to the shared registry. Preserve versioned semantics rather than silently changing this module's standalone IDs.
2. Resolve the protocol mismatch above with Agent 00/02; keep geometry/exposure interchangeable and preserve the common coordinate/time conventions.
3. Wire calibration bridge callbacks only when available. Mark synthetic ray/project fixtures as mock and preserve component provenance/status in `CameraProfile`.
4. Start integration with B0, then B1 once the adapter and renderer agree. Keep the scoring ROI/mask fixed across candidates and avoid adding any new detector or optimizer behavior in this work package.
5. Add camera-space velocity only as an explicit perspective-motion variant if B5 is pursued. Re-run the synthetic end-to-end harness after the renderer, likelihood, and refinement packages are connected.

No calibration tool, detector, likelihood, renderer, solver, or unrelated worktree file was edited by this package.
