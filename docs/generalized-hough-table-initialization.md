# Experimental generalized Hough table initialization

Status: implemented and tested as an isolated M2 experiment; **not accepted** and not wired into the deployed initializer. Requested by the user on 2026-11-16. Existing functionality is unchanged.

## Model and votes

Use the known 2.740 × 1.525m rectangle, with the paint/surface interfaces 20mm inward from its perimeter. An interface is bright on its outward paint flank and darker on its inward surface flank. No paired stripe boundaries, measured stripe width, neutral-white cutoff or central-image table-color estimate is required. The current appearance model samples the local inward flank, not a dense segmentation of the entire interior. Net and center stripe are not template elements.

This is a perspective, gravity-constrained specialization of generalized Hough voting, not a call to a similarity-only image-template detector. Ballard's boundary-orientation/reference-offset formulation is the starting point: https://www.sciencedirect.com/science/article/pii/0031320381900091 .

Inputs: rectified single-exposure BGR image, its fixed K, table-up unit vector n. Camera tilt is fixed by gravity for initialization, leaving yaw ψ, height h and planar table-center translation (tx, ty). Keep h in [0.13, 1.20]m. Both rectangle orientation classes and the unresolved 180-degree identity ambiguity remain.

For image point p, ray r = K^-1 [p,1], intersect the horizontal plane one metre below the camera:

    q1 = -r / (n · r)

For hypothesized height h and yaw rotation R, an observed transition point and compatible model point m vote for:

    (tx, ty) = (R^T (h q1) - m).xy
    T_camera_from_table = [R | R (tx, ty, -h)]

LSD supplies single line fragments and their local bright/dark polarity. The interpretation plane of a fragment intersected with the horizontal plane supplies a yaw direction. An orientation histogram proposes six modes modulo 90 degrees, expanded into both rectangular axis assignments. Each observation point votes along every compatible finite model edge; inward normals must agree within 5 degrees. This is an explicit sparse R-table/pose accumulator, not ground-truth-seeded pose fitting.

Prototype grid: 29 heights; translations ±8m at 8cm spacing; Gaussian accumulator smoothing of 0.8 cells; two peaks per yaw/height slice. Exclude camera centers horizontally inside the table footprint for this side-placement experiment. The envelope, feature cap (180 fragments), quantization and pruning are explicit prototype limitations, not measured uncertainty bounds.

Verify/rank seeds with projected paint-minus-local-inward luminance contrast across every sampled visible edge, including missing support. A dilated paint lookup is used only for coarse seed ranking because the coarse grid exceeds paint width. Bounded Powell refinement of 18 seeds uses the original unmodified image. Retain 12 candidates, always `accepted:false`. Soft side placement contributes only 0.025 to the final score. K/gravity covariance propagation and IMU-constrained full refinement remain outside this experiment.

## Validation and outcome

Reproduce from repository root:

```sh
/tmp/tt-table-sfm-venv/bin/python -m unittest tools.test_generalized_hough_table tools.test_nearest_stripe_initialization tools.test_camera_geometry tools.test_prepared_fitter
/tmp/tt-table-sfm-venv/bin/python tools/benchmark_generalized_hough.py --output /tmp/ttr-ghough-fresh-output
```

The synthetic tests verify R-table offset geometry, warm-paint inward polarity, blank-image abstention and metric candidate recovery from a complete rectangle. Combined focused suite: 20 tests pass.

Frozen real-data evidence: `artifacts/camera-pipeline/m2-generalized-hough-annotated-20261116/`. All 22 annotated frames use their calibrated fisheye rectification and **oracle reference gravity**, since historical frames have no saved IMU. Reference translations/yaw/annotations are withheld from candidate generation. References are annotation/SfM estimates, not surveyed physical truth. Runtime median 1.09s/image.

Reference-visible inner-perimeter points are measured against finite candidate edges at 1280px processing width. This handles the out-of-frame-nearest-edge benchmark problem by evaluating only visible reference samples. It is a one-way boundary metric, and a low median may hide substantial end-edge error. It is not directly comparable with the earlier paired-width or nearest-long-side benchmark.

- Median boundary distance below 5px: top candidate 1/22; any retained candidate 4/22.
- P95 boundary distance below 5px: top candidate 0/22; any retained candidate 0/22.
- Median top-candidate median boundary distance: 94.26px.
- Evaluating the reference pose with exactly the same final image score beats the selected candidate in 19/22 images. This isolates a substantial candidate-generation/coarse-ranking/local-recovery problem; improving the final score alone cannot solve all of it.
- `20261113_092239-overlay.jpg` shows a selected distractor using the net as a perimeter. `20261113_092239-best-retained.jpg` is much closer along the long sides (median 0.67px), but its end boundaries visibly disagree, explaining why the median alone is misleading.

## Checkpoint for Sol

Two iterations were preserved: the five-image initial pilot and a second run adding coarse paint tolerance, sampling closer to single transitions, preserving more scale/position basins and excluding camera centers inside the footprint. The synthetic solver passes; the annotated full-table criterion still fails. Stop parameter tuning here, per the plan's two-attempt checkpoint.

Next design question: how to preserve the constraint ridges from individual edges until independent perpendicular/parallel evidence intersects them, rather than prune broad single-edge ridges to two peaks per scale. Also inspect segment-cap losses and whether a spatial interior appearance term would disambiguate net/background edges. These are hypotheses to evaluate, not proven root causes or authorization to redesign other milestones. Keep multiple candidates and symmetry; do not claim that the warm-color/stripe-pair failure modes have been solved by this experiment.
