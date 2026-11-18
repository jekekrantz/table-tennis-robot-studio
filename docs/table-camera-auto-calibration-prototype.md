# Camera-to-table auto-calibration prototype

This research script reconstructs a shared camera and relative camera poses,
fits the official table geometry into that reconstruction, and emits a
camera-to-table transform and visual audit for every image.

It is intentionally Python-only.  It establishes the model, observability,
metrics, and visual diagnostics before a smaller implementation is ported to
the native Android capture pipeline.

## Official geometry

The model uses the 2026 ITTF Laws of Table Tennis:

- playing surface: 2.74 m × 1.525 m, horizontal and 0.76 m above the floor;
- white side and end lines: 20 mm wide;
- doubles centre line: 3 mm wide;
- net and upright posts: 152.5 mm above the playing surface;
- post outside limit: 152.5 mm outside each side line (specification reference
  only; the current estimator does not score or depend on the outside-post
  extension).

The rendered top tape uses the current equipment range's 15 mm upper bound
(the allowed height is 12–15 mm).  This is distinct from the sub-2 mm mesh
thread and from an infinitely thin geometric line.

Primary specifications:

- [ITTF Statutes 2026, Laws 2.1–2.2](https://documents.ittf.sport/sites/default/files/public/2026-02/2026_Statutes_v1_consolidated_tc.pdf)
- [ITTF Technical Leaflet T2, net dimensions](https://documents.ittf.sport/sites/default/files/public/2020-10/2020_BoD_documents_2.pdf)

## Reproduce

```bash
python3 -m venv /tmp/table-calibration-venv
/tmp/table-calibration-venv/bin/pip install -r tools/table-camera-calibration-requirements.txt
/tmp/table-calibration-venv/bin/gdown --folder --continue \
  'https://drive.google.com/drive/folders/148kF7yTKI1S0AYFZj4VRG7YysQ309xSa?usp=sharing' \
  --output /tmp/table-calibration-images
/tmp/table-calibration-venv/bin/python tools/table_camera_calibration_prototype.py \
  /tmp/table-calibration-images /tmp/table-calibration-run
```

Use `--reuse-sfm` after the first run.  The expensive reconstruction is then
retained while the table fit, per-image solves, metrics, and renderings are
regenerated.  `--sfm-dir /path/to/work` keeps the large COLMAP database outside
the output/artifact directory.

When Camera2 intrinsics are available, pass them as fixed inputs rather than
estimating them:

```bash
--camera-params fx,fy,cx,cy,k1,k2,p1,p2
```

With that option, COLMAP focal-length and distortion refinement is disabled as
well as the downstream extrinsic solver treating them as constants.

## Outputs

- `summary.json`: reconstruction evidence, fitted intrinsics, official model,
  table frame, and aggregate calibration KPIs;
- `sfm_camera_poses.json`: relative camera poses for all registered images;
- `per_image_metrics.csv`: observed-edge, visibility, score, and camera-pose
  diagnostics after coarse-to-fine direct refinement;
- `sampled_per_image_metrics.csv`: the same KPIs before direct refinement;
- `camera_to_table_poses.json`: the portable extrinsic result for every view;
- `refined_camera_to_table_poses.json`: directly refined per-view extrinsics;
- `sampled_overlays/*.jpg` and `sampled_overlay_contact_sheet.jpg`: preserved
  projections from the sampled/SfM stage, before direct alignment;
- `direct_candidate_overlays/*.jpg`, its contact sheet, CSV, and pose JSON:
  every coarse-to-fine result before the coherence acceptance gate;
- `overlays/*.jpg`: every source image with the estimated table lines, centre
  line, net tape, and posts; independent-test mode adds the batch reference in
  dashed magenta;
- `overlay_contact_sheet.jpg`: a compact qualitative audit of all images;
- `sfm/`: the COLMAP database and sparse reconstruction unless an external
  `--sfm-dir` is used.

The default result is a **multi-view batch calibration**.  SfM supplies relative
camera poses; a dominant textured horizontal layer supplies gravity/table plane;
then a sampled global similarity alignment is refined directly at multiple
image scales.  Nine nearby starts are refined at the medium scale and the best
four are ranked again at the finest scale.  The sampled projection is never
overwritten, so both stages can be inspected and compared.  A direct candidate
is promoted only if raw and clear-surface perimeter residuals remain coherent;
supported centre-stripe and table-seam residuals may not regress materially.
Rejected candidates remain in `direct_candidate_*`, while the final output
retains the sampled pose.  On this dataset 18/64 direct candidates passed.

The direct surface score treats the 20 mm perimeter and 3 mm doubles marking as
bright stripes, not generic edges.  Its matched kernel requires two
opposite-polarity transitions at the pose-predicted pixel separation, a bright
band between them, and darker table support.  One cross-stripe offset is shared
by the complete physical side so it cannot hop between unrelated book edges.
The join between the two movable table halves is also scored as a supported
surface edge.  An eroded, image-adaptive clear-table mask removes textured book
regions plus a safety margin from the objective.

The net, top tape, and posts are currently **overlay/evaluation only**, not pose
evidence.  Measurements of this dataset found a non-regulation asymmetric net:
15.6 cm at the window side, 14.7 cm at centre, and 14.3 cm at the far side
(approximately ±1.5 mm measurement accuracy).  Forcing a straight 15.25 cm net
into the pose objective would bias the extrinsics.  These measurements are
stored in `summary.json`; a later nuisance model can fit slant and sag after the
table-surface pose is stable.

## Dataset camera-model comparison

The supplied processed JPEGs do not contain the Camera2 calibration that will
be available in deployment.  Seven shared COLMAP models were therefore tested
with identical tracks.  `FULL_OPENCV` obtained a low residual only through
implausibly large coefficients and was rejected.  Fresh remapping of the three
finalists from identical SIFT features/matches produced:

- `RADIAL`: 15,019 points / 66,755 observations / 1.2812 px mean error;
- `OPENCV`: 15,029 / 66,766 / 1.2745 px;
- `THIN_PRISM_FISHEYE`: 14,962 / 66,647 / 1.2635 px.

The thin-prism model retained 99.82% as many observations as OPENCV and also
won the 44-view held-out physical table test (1.73 px median perimeter residual
versus 1.90 px for OPENCV).  It is selected for this dataset only and requires a
focal-length prior to initialize mapping.  The comparison artifacts preserve
per-model residual percentiles/outlier counts, held-out surface KPIs, and remap
track counts.  Native deployment must use the Android intrinsics for the exact
physical lens, crop, and processed image stream instead of this inferred model.

`--evaluate-independent` additionally runs the experimental single-image plus
gravity global search.  It deliberately does not receive the SfM translation or
yaw.  This stress test is not the default result because unrelated long edges
in this indoor scene can still win the coarse search.  It combines explicit
paired-stripe quadrilateral/PnP hypotheses with broad pose sampling, retains a
diverse beam of ten high-scoring candidates, refines all ten at medium scale,
and ranks up to five again at fine scale.  Its sampled and refined overlays plus
magenta-dashed batch references and error KPIs make
remaining failures inspectable rather than hiding them.  A later native port
should not adopt that initializer until its failure rate is reduced.

The independent deployment profile uses these practical capture constraints:

- camera centre is at most 6 m from table centre and outside a long side;
- table centre projects within the central 68% × 70% of the image;
- the camera faces the table;
- at least 72% of a representative centre-line serve/loop arc across both
  halves remains inside the image.

This deliberately targets a roughly side-on phone aimed at the table.  It does
not claim to solve arbitrary room photographs or end-on/away-facing cameras.

Intrinsics are fixed inputs to the extrinsic solve.  COLMAP refines one shared
camera here only because the supplied JPEG files do not carry the full Camera2
calibration/distortion metadata.  Android deployment should use the selected
physical lens's `LENS_INTRINSIC_CALIBRATION` and `LENS_DISTORTION` values (and
the exact applied crop/zoom geometry) instead.

The generated KPIs are software/dataset validation, not a physical accuracy
claim.  The SfM reference itself is relative, and the table alignment is fitted
from the same images.  Controlled surveyed camera poses remain necessary before
shipping an accuracy guarantee.

## Mobile partial-view observations (2026-11-15)

The live tripod setup establishes additional prototype constraints for views
where neither end of the table is visible:

- Android Camera2 intrinsics and the exact crop are fixed inputs. Pitch and roll
  come from the stationary phone's gravity vector; image evidence should not be
  allowed to replace them with a false wall/background solution.
- The table centre, part of the near long edge, the table-halves seam, the
  longitudinal centre stripe, and the net top are expected to be visible. Full
  perimeter visibility is not required.
- Tabletop hue is not fixed. A tabletop is expected to be dark and mostly
  single-coloured, with robust losses tolerating rackets, phones, dirt, wear,
  shadows, highlights, and other sparse contamination.
- Nothing is assumed about the scene beyond the far edge. In the current setup
  it is a white wall, but calibration must not depend on that background.
- The near side exposes at least 20 mm of dark, non-white fascia immediately
  below the surface edge. Its hue may differ from the tabletop. Branding can
  contain a few white details but is normally absent from the first 10--20 mm,
  so score that narrow top fascia band and trim outliers rather than treating the
  whole apron as uniformly dark.
- The current physical net top is 150 mm above the surface on both sides. The
  regulation default remains 152.5 mm for other installations. The white net
  top is a thin taped/string ribbon, not a cylinder; treat its 0--4 mm depth as
  a nuisance parameter and keep it secondary to table-plane evidence.

## Ground-truth annotation tool

Run the local editor with the same Python environment used by the prototype:

```bash
/tmp/tt-table-sfm-venv/bin/python tools/table_calibration_annotation_server.py \
  /tmp/table-calibration-images \
  artifacts/table-camera-calibration-prototype
```

Then open `http://127.0.0.1:8765`. The editor shows one full-resolution image
at a time using contain-fit scaling: it never crops the source. The supplied
JPEGs are 3264×2448 (4:3), which is displayed alongside the frame counter. The
mouse wheel zooms about the pointer, background-drag, Space-drag, or middle-drag pans, and
Left/Right changes image. Corrections remain in original-image pixel
coordinates at every zoom level.

Each frame has ten independently controlled image lines: four outside perimeter
boundaries, four inside perimeter boundaries, the doubles centre line, and the
table-halves seam. Every line has two draggable control points. Corners are not
controls: the eight perimeter corners and four middle-line endpoints are
derived from intersections after every edit.

On frame load, each finite line is clipped by both its relevant derived
intersections and the image rectangle. Its controls initialize at one-quarter
and three-quarters along that visible clipped segment. Thus a partly off-screen
line gets two well-spaced on-image controls rather than controls collapsed onto
the image boundary. A segment with no part inside the image has no valid visible
control location, so its controls remain on the finite off-image segment.

Dragging the image background pans the viewport and never changes the
calibration geometry. Only dragging a line's two control handles changes that
line. Line edits save corrected intersection points and mark the previous fit stale. They do
not automatically recompute calibration. `R`, Enter, or the explicit Update
button refits the six-degree-of-freedom extrinsic with fixed intrinsics using
the reliable line controls. `Shift+R` jointly refits every annotated image
against the fixed SfM camera arrangement. `G` toggles the per-image fitted
projection, `Shift+G` toggles the joint fitted projection, `M` marks the frame
reviewed, Escape resets to the proposed estimate, and `0` fits the image to the
viewport.

Each line and each of its two controls can be marked unreliable in the
Reliability panel. Double-clicking a control marks that control unreliable;
double-clicking the rendered line away from its controls marks the whole line
unreliable. An unreliable line is rendered dimmed and dashed; an
unreliable control is crossed out. These choices are saved and undoable, and
excluded controls do not contribute to the refit objective. A refit requires
at least eight reliable controls spanning at least four lines.

Every control also has an isotropic annotation-noise estimate, stored as a
one-standard-deviation radius in original-image pixels and clamped to a minimum
of 1 px. Hold Ctrl (or Command) while dragging either the covariance ring or
its center marker to resize the estimate. Clicking or dragging the ring without
the modifier never changes covariance. The center marker stays visible above the ring as a
small contrasting dot so the exact annotated image location remains clear.
Larger circles down-weight that control: its 2D residual is divided by the
specified standard deviation before robust least-squares optimization. The UI
continues to report unweighted pixel RMS for geometric interpretation and also
reports normalized weighted RMS in standard-deviation units. A control starts
with an unset 4 px display circle and is excluded from every fit until the user
manually Ctrl-drags its covariance. Covariance edits are saved and undoable
without automatically running either fit.

Whenever a frame is entered, controls whose covariance is still unset are
repositioned from the latest all-image fitted projection. If no all-image fit
exists in the active run, the proposed projection supplies their default
positions. Saved manually set controls are never replaced by this initialization.
Editing marks the joint result stale but retains its projection for this default
initialization until the user explicitly runs the all-image fit again.

The pose refit is driven by the included reliable line controls, not the twelve
derived intersections. Each included control contributes its shortest 2D residual to
the corresponding distortion-aware projected physical line. This avoids
ill-conditioned off-screen corners: a small angular annotation difference can
move an extrapolated intersection by hundreds of pixels even when the visible
line is correct. Derived corners remain stored as ground-truth geometry and as
the world-line connectivity, but they do not drive the pose objective.

The per-image fit estimates one independent six-degree-of-freedom
camera-to-table pose for the current annotation. The all-image fit is a distinct
shared solution: it keeps every SfM world-to-camera pose fixed and optimizes one
table-to-SfM transform (rotation, translation, and world-units-per-metre scale)
against all usable annotated frames. It then derives a mutually consistent
camera-to-table pose and KPI set for every included image. At least two
annotated frames with eight covariance-set, reliable controls each are required.

`Archive and start new run` creates a timestamped JSON copy under
`artifacts/table-camera-calibration-prototype/annotation-runs/` before replacing
the active annotation file with an empty named run. This is an explicit,
confirmed action; navigating, fitting, and editing never start a new run.

Every line-control drag, covariance edit, reliability change, and reset is one history action.
Undo/redo are kept independently per image for
the current editor session and are available through the buttons, `Ctrl+Z`,
`Ctrl+Y`, and `Ctrl+Shift+Z`. Undo and redo save corrected points but, like all
other annotation edits, never trigger extrinsic recomputation.

Corrections, review state, fitted poses, and per-frame KPIs are written
atomically to `ground_truth_annotations.json` in the artifact directory. The
interface and server log report proposed/refitted RMS reprojection error,
maximum error, camera-centre change, rotation change, and aggregate medians for
reviewed frames.
