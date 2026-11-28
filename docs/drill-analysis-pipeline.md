# Review native drill datasets

Run these commands from the repository root with Python, PyAV, NumPy, SciPy, OpenCV with SIFT, and Node available. Each recording keeps its own camera fit and original frame timestamps. The joint model shares robot geometry, table geometry, and bounce parameters across the training recordings.

For the November 24 capture, the decoded observations and table controls already exist. You can rebuild the joint results and both viewers from those files.

```bash
dataset=artifacts/drill-datasets/2026-11-24
analysis=${dataset}-analysis
fit=${dataset}-joint-fit
review=${dataset}-review
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

python -m tools.fit_joint_drill_dataset "$analysis" "$fit" --per-run 12 --budgets 12 15 35 --workers 7 \
  --hold-out 1795553273904 --hold-out 1795553953929
python -m tools.build_drill_review "$dataset" "$analysis"
python -m tools.build_drill_joint_review "$dataset" "$analysis" "$fit" "$review"
python -m tools.drill_detection_diagnostics "$dataset" "$analysis" --workers 7
python -m tools.serve_drill_review artifacts/drill-datasets
```

Open [the recording index](http://127.0.0.1:8893/2026-11-24-review/). The joint viewer shows shots with a fitted tabletop bounce. The full-recording player covers every served-ball event. Hover over a detection in the joint viewer for a crop from the original MP4. Click it to seek to that frame and open the detection inspector. The inspector uses the tracker background saved by the diagnostic preparation command and decodes the observed frames on demand.

The full-recording player includes a [short rebound and edge prediction filter](http://127.0.0.1:8893/2026-11-24-analysis/review.html?filter=edge).
Short rebound fits use the bounce model to constrain outgoing velocity.
Edge predictions extrapolate an incoming fit and are marked separately. Both
are visible in the full-recording player and are excluded from the shared
robot and table calibration. To retry existing shots with saved camera
calibration, run `python -m tools.fit_drill_trajectories "$dataset" "$analysis" "$analysis/table-controls.json" --retry-unfitted --workers 7`,
then rebuild the viewers.

To start from another raw dataset, first decode its frames and fit its trajectories. Supply a table-controls JSON for that capture setup. The November 24 file at `artifacts/drill-datasets/2026-11-24-analysis/table-controls.json` shows the format. Pick holdout recording tokens from the source directory names and use the same holdouts for both robot fits.

```bash
python -m tools.analyze_drill_dataset "$dataset" "$analysis" --workers 7
python -m tools.fit_drill_trajectories "$dataset" "$analysis" "$analysis/table-controls.json" --workers 7
python -m tools.fit_drill_robot_table "$dataset" "$analysis" --hold-out 1795553273904 --hold-out 1795553953929
```

Then run the joint and review commands above with the new paths and holdouts. The local server supports byte ranges so opening a crop or seeking in a video can fetch only the relevant data.

## Audio impact proposals

Install CPU PyTorch and the audio dependencies in the same Python environment as
the estimation tools. The model files and inference source from the v1 audio
package live in `vendor/table_tennis_audio`.

```bash
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install soundfile joblib 'scikit-learn==1.8.0'
```

Enable **Audio impact proposals** in the Estimation workspace, or add
`--audio-impact` to `tools.fit_drill_trajectories`. Use `--retry-unfitted` on
a copy of a completed estimate to keep its camera poses and full bounce fits
while retrying weaker shots. Each recording writes `audio-impact-proposals.json`
with the clock mapping, original shortlist, dense CNN response over each shot's
audio window, and cues that initialized an accepted image fit. The local audio
engine uses the Nov 24/25 candidate checkpoints when present and falls back to
the packaged model otherwise. The sound delay is computed from the proposed
table contact to the camera center, which serves as a proxy for the phone
microphone.

For the older single-shot recordings, pass `--audio-recordings PATH/720p240`
to `tools.ransac_ball_trajectories`. It adds audio-seeded trials to the existing
visual trials. The legacy timestamp mapping has a wider tolerance because the
encoder rebased video timestamps. Drill RANSAC reads the dense response at each
hypothesis's predicted microphone-arrival time, including sound travel and
clock correction. This is a bounded soft term in trajectory scoring and
least-squares refinement. With `--sampler prosac`, it also scales impact-time
seed draws from 25% to 100% of the visual budget; visual detector-quality
PROSAC ordering remains active. Weak audio leaves a nonzero visual exploration
budget. CNN scores are uncalibrated, so they guide and rank fits rather than
serving as absolute probabilities or hard gates.

For the refinement slider, run the estimator with SciPy 1.16 or later. The
trajectory fitter records the starting state and each optimizer callback for
accepted fits. The joint fit records the selected start's shared solver
iterations for its training shots and the per-shot iterations with fixed
calibration for the other shots. The viewer loads these traces for the selected
shot. Archived estimates still show the stages that were saved at the time.

The paired signed detector seeds trajectories from both contrast polarities.
It merges nearby opposite lobes before tracking, then compares shaded,
motion-blurred sphere fits around the seed. Local refinement uses
noise-normalized evidence, short past/future background samples outside the
ball footprint, camera-based size bounds, and a white-stripe shadow check.
The review inspector shows the signed masks and the residual from the saved
direct fit. The **Rejected shadows** layer shows centers discarded by the
stripe check. A new estimate is required to see those detector changes.
The analyzer also saves every per-frame proposal to `candidate-proposals.json`.
The review's **Unlinked detector proposals** layer shows all candidate boxes at
the selected frame by signed evidence strength. Candidates are not associated
across frames at this stage; trajectory RANSAC performs that later. The older
linked observations can be enabled separately as a reference layer. Proposal
strength is a ranking signal, not a probability.

## Local dataset workspace

Start the catalog from the repository root with the same Python environment as the pipeline.

```bash
python -m tools.drill_viewer serve
```

Open [the estimation workspace](http://127.0.0.1:8896/). The default data directory is `~/table-tennis-data`. Set `TT_STUDIO_DATA_ROOT` or pass `--workspace /path/to/data` before the subcommand to choose another directory. The repository also ignores `table-tennis-data/` and the legacy `artifacts/drill-datasets/` directory. Use `serve --no-runner` to browse and import with estimation disabled.

Use **Import dataset** for a directory containing the native `drill-run-*` recordings. Use **Import existing estimate** for the corresponding analysis directory with the per-recording observations, trajectories, camera, and reference image. Existing joint 3D review and fit folders can be attached to that estimate. The CLI exposes the same operations, and `import-estimate --dataset ID --dataset OTHER_ID` records additional datasets used for a joint fit. The first ID determines playback. Existing generated joint review folders use relative links and expect their original sibling directory names.

Imports create links to the source folders. Keep those folders accessible or replace the links with copies of the corresponding directories before moving a workspace to another machine. Each entry lives under `datasets/<id>/manifest.json` or `estimates/<id>/manifest.json`. Schema version 1 stores paths relative to the entry, dataset IDs on the estimate, and a SHA-256 inventory of each recording on the dataset. Existing output files retain their native format. Unsupported manifests and missing references appear in the catalog.

Select a dataset to populate matching estimate folders and saved table controls. The catalog discovers raw dataset folders beside registered recordings and under the legacy drill dataset directory. Use **Run estimation** with a saved table controls choice or supply a custom JSON path. The native workspace workflow detects bright and dark motion proposals, links them in time, then refines each linked detection with signed scoring and a shaded sphere rendered through the exposure. It saves the directly fitted model and the background used by the fit, then fits the camera and trajectories using the refined centers and builds the full recording review. The inspector uses the same renderer, background correction, and model parameters as the optimizer. Legacy estimates display the observed and background panels with a notice when no direct fit was saved. It verifies recording hashes before starting. The worker limit defaults to six and can be set from one to twelve. The workspace runs one estimation at a time and saves each attempt separately with its settings, calibration, code fingerprints, and log. Completed runs are available for viewing and side-by-side comparison. Cancelled and failed runs retain their logs and any intermediate outputs. Imported joint fits are reviewable from the catalog.


The matching main camera mode at 720p/240 fps uses the November 18 monitor
intrinsics and OpenCV distortion in `tools/drill_monitor_intrinsics.json`.
Each recording still fits its table pose from the table controls. The fit
uses undistorted control pixels, and trajectory projections and overlays
use the original video pixel coordinates with distortion applied.
### Image-verified rebound recovery

The estimation workspace runs image-verified rebound recovery after the
four-stage trajectory fit. It projects each full fitted rebound past its last
supported frame and checks for the expected blurred ball against a locally
corrected background. At least three frames must pass image validation to add a
continuation. Recovery stops at a sustained miss, a gap over 40 ms, or when the
projection leaves the visible flight. The fitted impact and flight parameters
are preserved. The review shows the added frame count, and
`rebound-recovery.json` records the attempted detections.

To apply just this stage to an existing native analysis, run
`python -m tools.recover_drill_rebound "$dataset" "$analysis" --workers 6` and
rebuild the review.

### Historical trajectory stage benchmark

Normal trajectory, RANSAC review, and joint fits use all eligible frames.
Set `DRILL_FRAME_HOLDOUT=5` to reserve every fifth frame for a diagnostic
comparison. The stage benchmark enables this split in addition to its
separate test fold. Recording-level holdouts for shared calibration use
`--hold-out`.

Run the saved 40-shot, 720p/240 fps clips through a common calibrated camera and
four-stage physics fit. The default benchmark runs the November 24 linker as
the baseline, RANSAC association, RANSAC impact seeding, trajectory-guided image
recovery, incoming direct alignment, both RANSAC changes, both RANSAC changes
with recovery, and all four changes.

```bash
python -m tools.benchmark_trajectory_stages \
  artifacts/camera-pipeline/matched-randomized-40-20261118 \
  artifacts/camera-pipeline/matched-randomized-40-20261118/trajectory-stage-benchmark-new \
  --workers 8
```

Use a new output directory. For a smoke run add `--shots 1 16 32` and
`--direct-evaluations 4`. The full run defaults to 18 solver evaluations per
direct-alignment level. The audio proposal model is enabled by default.
Use `--no-audio` for an image-only run.

The input candidate pool and background models are frozen. Frames with
`frame % 5 == 1` are omitted from association and all refinement variants. A
single retained candidate on a reserved frame supplies a reference center.
Each ablation reports RMS on the same reference frames as its paired baseline
and reports supported bounces and scored frame counts alongside RMS.
The reference centers come from the saved detector and measure reprojection
agreement. The November 24 exports contain linked detections, so this
benchmark uses the 40-shot dataset to give both association methods the same
multi-candidate input.

The output includes `summary.json` and per-shot JSON with reference points,
hypotheses, fit samples, recovery decisions and coarse-to-fine image costs.
RANSAC impact hypotheses are extra seeds tried after the existing visual
seeds and before the audio and weak-flight fallbacks. Direct refinement uses
the historical incoming image objective and reports changes in impact height.

