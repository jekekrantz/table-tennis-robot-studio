# Camera/table calibration investigation, 2026-11-16

Status: substantial experimental recovery improvement; automatic calibration is **not yet reliable**. Production acceptance remains disabled. No phone capture or robot actions in this investigation; the practical image is the saved earlier tripod view, not the phone's current pose.

## Findings and implemented experiment

The recent Hough baseline selected the wrong table scale/orientation even where visible paint was clear. A correct pose scored better in 19/22 earlier diagnostics, pointing to initialization/pruning rather than image quality alone. Existing nearest-stripe initialization also imposed hard table-color/chroma cutoffs and could confuse the 3mm center stripe with a 20mm perimeter. Its along-table constraints interpreted orthogonal lines as net hypotheses, making whole-table verification essential.

`tools/metric_table_calibration.py` now enumerates parallel interpretation-plane assignments with known metric separation, then combines a perpendicular seam/end/net hypothesis to resolve translation. Gravity and intrinsics are fixed inputs; no reference translations/yaw enter generation. Candidates from the existing 20mm stripe initializer are retained as an independent source, with optional soft-color mode rather than hard rejection. No deploy-time code changed.

Rank physical paint centers against adjacent dark tabletop, weighted by visible sample count, including center stripe support. Enforce the user's center-in-image constraint. Use the 150mm net/tape as secondary evidence to distinguish net-as-perimeter assignments; do not use post extensions. This is presently a fixed-height tape approximation, not the earlier measured slanted-net fit. Score truncation, exact gravity, finite samples and hidden lines remain limitations.

Smoothing refinement preserves the current pose whenever Powell returns a worse result. This guard belongs to this new experiment; it is not evidence that the old deployed fitter had that same defect. Six actual image pyramid levels (160,240,360,540,900,1280 pixels wide) then fit signed gradient correspondences with a robust loss. Both the pixel optimization and final candidate retain evidence guards. A declining loss alone is not an acceptance certificate.

## Measurements

Frozen historical set: 22 annotated frames with calibrated fisheye rectification. Historical frames lack IMU, so reference gravity is an oracle substitute. Reference poses are annotation/SfM-constrained estimates, not surveyed truth. Evaluation measures visible reference inner-perimeter distance to finite predicted edges at 1280px width; median can hide a wrong end, so p95 is mandatory.

- Prior Hough: top median below 5px in 1/22, top p95 below 5px in 0/22; median across top per-image median errors 94.26px.
- New metric generation, frozen full run `sol-metric-lines-all-20261116`: top median below 5px in 13/22; top p95 below 5px in 9/22. This run predates center-in-image/net reranking and soft-color changes. Its old benchmark JSON mistakenly hashes/describes the Hough implementation; use this explicit version note. The benchmark now selects the correct algorithm filename/hash and this defect is fixed for subsequent runs.
- Reranking that frozen candidate pool with the center constraint, secondary net and six-level gradient refinement: `sol-metric-final-evaluation-20261116/report.json`. Top median below 5px in 13/22; p95 below 5px in 10/22. Median across per-image median errors 1.186px. This is a frozen-pool evaluation, **not a fresh benchmark of every latest initializer change**.
- Among the 14 side-placement frames in that evaluation: 12/14 median below 5px, 10/14 p95 below 5px. Serious remaining side-view failures: `092255` (36.75px median,89.46px p95) and `092337` (67.50px median,490.64px p95). End/near-end views remain less reliable. `092239` (5.08px p95) and `092317` (6.45px p95) also miss the strict p95 gate.
- Adding an observed-to-model stripe penalty worsened the same frozen-pool count to 12/22 median below 5px, without improving p95 count. Saved as `sol-metric-reciprocal-evaluation-20261116`; disabled by default, available only via `--reciprocal-weight`. Observed stripes include distractors; naive reciprocal matching is insufficient.
- Fresh targeted hard-case test with softened color gates: `sol-metric-hard-cases-20261116`. Correct-ish proposals are retained for `092255` and `092348` (best-retained median 1.92px and2.90px), but algorithm selection still chooses badly. Those best-retained values are oracle diagnostics, not successful automatic fits. `092337` remains a generation/refinement failure (best retained14.62px median).
- An additional targeted attempt applies secondary net evidence before seed pruning (`sol-metric-early-net-20261116`). It does not resolve the two hardest side views (top median36.75px and67.13px), and reduces good-basin retention on092348. Reverted this early-net ranking; secondary net verification remains after surface refinement. Full-set headline measurements above refer to their explicitly named frozen versions.

Saved practical partial view: `sol-metric-review-practical-20261116`. Uses the actual saved IMU and Camera2 K. The previous false candidate put the table edge on the net or the table center outside the image. Secondary net evidence instead selects the proposal matching near/far paint substantially better. It remains a proposal requiring inspection, not a metrologically verified pose. High-quality image evidence is available; remaining errors are geometric/scoring/assignment issues.

## Reproduce and inspect

From repository root:

```sh
/tmp/tt-table-sfm-venv/bin/python tools/metric_table_calibration.py \
  artifacts/camera-pipeline/m1-practical-20261116/pragmatic-bracket-20261116.json \
  --output /tmp/metric-table-fresh

/tmp/tt-table-sfm-venv/bin/python tools/evaluate_metric_table_calibration.py \
  artifacts/camera-pipeline/sol-metric-lines-all-20261116/report.json \
  --output /tmp/metric-frozen-evaluation-fresh

/tmp/tt-table-sfm-venv/bin/python tools/benchmark_generalized_hough.py \
  --metric-lines --output /tmp/metric-fresh-full-benchmark

/tmp/tt-table-sfm-venv/bin/python -m unittest \
  tools.test_metric_table_calibration tools.test_nearest_stripe_initialization \
  tools.test_generalized_hough_table
```

Practical output: `sampled.jpg`, `candidate-{0,1,2}.jpg` (paint boundaries red; net top cyan), `smoothing-*` diagnostics, and six `level-*/{before.jpg,after.jpg,metrics.json}`. Historical evaluation contains the same six gradient levels per image, initial/final overlays and JSON metrics. Preserve all experiment directories.

## Next focused design problem

Do not deploy the current rank as an accepted pose. Resolve correspondence/visibility before adding more arbitrary search iterations. Specifically inspect complete line-family coverage and finite end assignments in092255/092337, separate the seam from raised net, and distinguish absent predicted paint from occlusion. The two successful long-edge families alone can support a convincing but wrong end geometry. Evaluate uncertainty on gravity/K as well as scale: current fixed gravity is an explicit limitation, not a demonstrated explanation of remaining error. A complete validated current initializer rerun must follow any new assignment/ranking change. Retain net tilt/sag uncertainty and avoid over-weighting its appearance. Current phone geometry must be recaptured after its movement.
