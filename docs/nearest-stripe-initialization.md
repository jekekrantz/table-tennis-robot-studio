# Gravity-guided nearest-stripe initialization

This is a tested M2 initializer, not an accepted full camera calibration. It uses one saved, rectified exposure and the reported intrinsics; HDR, frame alignment and transient masks are absent.

## Algorithm

1. Detect long image edges with OpenCV LSD. Pair edges with overlapping spans, compatible directions, a bright approximately neutral band, opposite gradient polarity, and an inward flank matching the central tabletop's robust Lab appearance. Gravity projected at the candidate orders the two boundaries and favors the near/lower side. Retain multiple candidates.
2. Convert each boundary to a camera-ray plane: `a = K^T l`. With table-up `n`, the stripe direction is parallel to `n × (a_outer + a_inner)`. Test both axis signs; keep the positive-height solution with the camera outside the near long side.
3. Assign the near stripe's boundaries to world `y=-W/2` and `y=-W/2+0.020`. Solve the two line-plane equations for translation. This recovers height and side distance, leaving translation along the stripe free. Enforce the user bounds 0.13–1.20m above the tabletop.
4. Search image lines compatible with the now-known orthogonal direction. A possible net-top line at 150mm supplies the third translation equation. Its endpoints are never assumed to span the whole net. Keep a few assignments; if none is compatible, retain several along-stripe hypotheses instead of inventing a constraint.
5. Project the opposite perimeter, 3mm center stripe and net tape. Search narrow, uncertainty-derived corridors with one common cross-line offset per complete marking. Rank by independent support, near-stripe quality and the user's placement preference. Output hypotheses and explicit support diagnostics; do not accept a pose merely because a stripe was found.

## Pixel uncertainty and corridors

The prototype assumes an independent Gaussian normal-position error for each fitted edge. The default standard deviation is **0.5 processing pixels**, configurable using `--edge-sigma`. This is a declared assumption, not an empirically calibrated detector variance. Each line's offset error is shared along its span.

For width `w = edge_inner - edge_outer`, independent offsets give `sigma_w² = sigma_outer² + sigma_inner²`. Correlated edges would additionally require `-2 cov(outer,inner)`.

The initializer finite-differences the complete line-plane solve and marking projection with respect to both edge offsets. It propagates `C_out = J C_edges J^T`, retaining height/distance covariance and projecting uncertainty onto each marking's image normal. A search corridor uses three standard deviations over the visible marking samples, plus 0.5px raster margin. A corridor wider than 25% of the image is reported uninformative rather than silently clipped into false confidence. Widths with relative sigma above 25% are labeled weak.

This is a local linear approximation. Edge-angle uncertainty, gravity uncertainty, intrinsics/distortion errors, uncertain paint width and incorrect feature assignment are not included. For barely resolved stripes, inverse-width geometry can be non-Gaussian; the weak classification must not be interpreted as certified metric accuracy. A later calibrated detector covariance can replace the assumed edge sigma without changing the propagation.

## Tests and results

- Exact line geometry recovers height and side distance to numerical precision at four heights and rolls -20/0/+20 degrees (12 cases).
- Rendered detection tests cover perspective, roll, sensor noise and four poses.
- Blank images and a single edge do not invent a metric stripe.
- A bright floor distractor is rejected by the inward tabletop-appearance check.
- A 600-sample independent Gaussian Monte Carlo check agrees with the propagated image and height standard deviations within the test's 12% tolerance. Doubling input sigma doubles propagated sigma.
- The gravity adapter now has an explicit test against a vertical segment projected by the deployed JS projector. This exposed and fixed an X/roll-sign mismatch in the earlier Python adapter. Earlier fit outputs using the old gravity vector remain historical, unaccepted results.

Saved phone test: `artifacts/camera-pipeline/m2-nearest-stripe-final-test-20261116/report.json` and `hypothesis.png`. It finds the actual near tabletop stripe, 6.63px wide at 1280px processing width. With assumed 0.5px edge sigma: width sigma 0.71px, height 0.344m with sigma 0.033m, side distance 0.931m with sigma 0.090m. Predicted opposite-side and net search half-widths are approximately 28px and 10px respectively. These are conditional estimates, not independent ground truth.

The complete focused suite passed 40 tests. The existing refiner can consume these hypotheses using `--nearest-stripe-only`; its output remains unvalidated and is not evidence that M2's full calibration acceptance has passed. The camera moved after this saved bracket; live geometry requires a fresh capture.

## Reproduce

```sh
/tmp/tt-table-sfm-venv/bin/python -m unittest tools.test_nearest_stripe_initialization tools.test_camera_geometry
/tmp/tt-table-sfm-venv/bin/python tools/nearest_stripe_initialization.py artifacts/camera-pipeline/m1-practical-20261116/pragmatic-bracket-20261116.json --edge-sigma .5 --output /tmp/ttr-nearest-stripe-review
```

Choose a fresh output directory; saved source captures are immutable.

## Historical annotated-set benchmark

The frozen benchmark is in `artifacts/camera-pipeline/m2-nearest-stripe-annotated-final-20261116/`. Of 22 annotated views, 14 match the prototype's side-placement assumptions. The top-ranked near boundary is within 10 source pixels in 12/14, with median height/side-distance errors of 2.30/2.09cm. Two center-stripe/perimeter confusions cause severe errors (up to 48.3cm/1.82m) despite being marked weak. The original images are rectified with their own calibrated fisheye model, and gravity is supplied from reference poses. This favorable initializer-only benchmark is not full calibration acceptance or a surveyed physical accuracy test.

## Width measurement evaluated separately

All 22 annotated views were tested at the pre-pose scan stage, including end views. For the 17 images with a reference-associated nearest-perimeter pair, median absolute width error is 0.271px (2.28% relative) at 1280px processing width. Width sigma under the assumed independent 0.5px edge errors is 0.707px; 16/17 per-image median errors are inside 1 sigma. Five scan/association failures remain. This isolates measurement using reference-guided association and does not imply autonomous stripe selection. See `artifacts/camera-pipeline/m2-stripe-width-ground-truth-20261116/README.md`.
