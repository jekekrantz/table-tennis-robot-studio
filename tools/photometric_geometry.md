# Photometric refinement geometry providers

`photometric_geometry.py` implements the geometry and exposure-geometry layer
for a single candidate. It is intentionally independent of the existing
trajectory/projected-ball renderers. It does not own image sampling, optical
PSF, compositing, likelihood, calibration loading, or solver state.

## Shared coordinates and queries

- Points are continuous image pixel-center coordinates, with x right and y
  down. Geometry is evaluated in the same coordinates supplied by the caller;
  a rectified/native conversion must be explicit in the camera adapter.
- Camera-local normals use x right, y down, z toward the camera. The y axis is
  a view convention and should not be assumed to define a right-handed world
  frame.
- `GeometryProvider.evaluate_canonical(point_xy, time_offset_s, state, ...)`
  returns the normalized disk coordinate, hard support coverage, sphere normal,
  and requested SH basis samples. It is a continuous point query, not a
  pixel-center rasterizer. The hard support indicator has no classical
  derivative at its boundary.
- SH identifiers are `sh0-v1`, `sh1-v1`, and `sh2-v1`; order is exactly the
  shared contract: `[1]`, `[1,nx,ny,nz]`, then
  `[nx*ny,nx*nz,ny*nz,nx^2-ny^2,3*nz^2-1]`. Basis samples outside the disk are
  zero.
- `ShapeState` stores center in px, positive radius in px, and optional affine
  deformation coordinates. Optimizer vectors use `(center_x, center_y,
  log_radius)` for circles and append `(anisotropy_a, anisotropy_b)` for affine
  disks. Deformation defaults to zero. Schema metadata supplies units, bounds,
  and numerical scales; the center bounds are intentionally unbounded here and
  should be limited by the caller's fixed ROI or priors.

## Model registry

| ID | Meaning | Explicit exposure allowed |
| --- | --- | --- |
| `circle-v1` | Circular disk, positive radius through `log_radius` | yes |
| `affine-effective-v1` | SPD affine disk describing the effective observed ellipse | no; it already absorbs apparent motion |
| `affine-pre-exposure-v1` | SPD affine disk before exposure motion | yes |
| `perspective-sphere-v1` | Exact ray intersection with a fixed 20 mm radius sphere | no; 3D exposure velocity is a separate model |
| `exposure-none-v1` | Zero displacement | yes |
| `exposure-line-v1` | Uniform straight-line exposure path | yes |
| `exposure-gaussian-motion-v1` | Moment-matched Gaussian motion operator | yes |

The affine transform is `A = r exp(Q)`, with
`Q=[[a,b],[b,-a]]`. Its determinant is `r^2`; no additional area-conservation
constraint is applied. `ellipse_metrics` reports `S=A A^T`, area-equivalent
radius `sqrt(abs(det(A)))`, and descending semiaxes. Anisotropy is bounded per
parameter to `[-2,2]`, avoiding a singular rotation at the circle while
maintaining a numerically manageable condition range.

For affine disks, normals are evaluated in the warped canonical disk
coordinates. These are empirical appearance/texture coordinates, not physical
ellipsoid normals.

The uniform path state is total displacement `d` in px during the exposure.
For `tau` in `[-0.5, 0.5]`, its center offset is `d*tau`; when queried in seconds
it is `d*time_offset_s/exposure_seconds`. Symmetric exposure therefore has the
same sample set after replacing `d` by `-d`; the sign is not forced inside the
optimizer. `small_nonzero_seed` handles the zero-displacement flat first
derivative, and `seed_from_motion_covariance` provides a principal-axis seed
from an estimated `dd^T/12` covariance. A covariance cannot recover the sign.

`UniformLineExposure.covariance_px2` returns `dd^T/12`. The Gaussian
approximation uses that covariance and, under the isolated uniform-disk
assumption, maps pre-exposure shape to `S_eff = S + dd^T/3`. Its finite support
helper is explicitly an N-sigma truncation because a Gaussian has infinite
support. `validate_model_combination` rejects adding explicit motion to the
effective-affine model, which would count apparent motion twice.

## Rolling shutter

`RollingShutterTiming` requires an explicit source-sensor scan axis, first-read
coordinate, scan extent, readout duration, and reference timestamp. The default
reference coordinate is the middle of the scan, so the timestamp convention is
the exposure midpoint at that row. `sample_time` accepts either a source
coordinate or an output-to-source mapping callback for each pixel/subpixel.
This lets rectified output samples follow their source sensor position;
callers must use the actual calibration mapping, not infer timing from nominal
FPS. Missing timing or mapping returns an `unavailable` result, and a source
coordinate outside the timed sensor scan returns `invalid`.

For constant projected velocity, `output_time_gradient` maps source timing
through the local source-from-output Jacobian. `local_inverse_warp_matrix`
implements `W^-1 = I - v grad(t_mid)^T`; it rejects near-singular or
ill-conditioned mappings. `local_inverse_warp_point` applies the matching
first-order local coordinate correction. Exact per-sample timing remains the
preferred path when source timing is known.

## Minimal use

```python
from tools.photometric_geometry import (
    AffineDiskGeometry, ShapeState, UniformLineExposure, ExposureState,
)

shape = ShapeState(center_xy=(640.0, 360.0), radius_px=7.0)
geometry = AffineDiskGeometry("affine-pre-exposure-v1")
motion = UniformLineExposure()
motion_state = ExposureState((2.5, -0.8))
sample = geometry.evaluate_canonical(
    (642.0, 359.0), time_offset_s=0.001, state=shape,
    exposure=motion, exposure_state=motion_state, exposure_seconds=0.004,
)
```

## Integration boundary and limitations

- The downstream renderer should use these providers by stable model ID and
  retain a fixed scoring ROI/mask across model comparisons. It owns spatial and
  exposure sampling, PSF order, fractional coverage, and gradients of rendered
  images. With exact rolling shutter, it should evaluate row-dependent exposure
  times after spatial optical integration; a local affine warp must be labeled
  as an approximation.
- A local finite-difference reference is available for smooth canonical
  coordinates. It deliberately does not differentiate the hard disk boundary.
- `perspective-sphere-v1` needs an immutable calibrated ray/projection adapter.
  Its state is projected center plus positive distance along that calibrated
  ray; the sphere radius is fixed at 0.020 m. The projected silhouette center
  can differ from the projected 3D sphere center off-axis. Its support bound is
  a densely sampled tangent contour dilated by a caller-set pixel margin; the
  camera adapter must bound this margin for its distortion model. A 3D
  velocity/exposure provider is not included yet, and explicit line exposure is
  rejected for this static geometry ID.
- No physical-depth result is implied by local pixel-radius models.
- This module makes no claim about camera calibration quality or real footage
  accuracy. It can be exercised with deterministic synthetic coordinates and
  timing fixtures without device data.

Run the focused checks from the repository root:

```sh
python -m unittest tools.test_photometric_geometry
```
