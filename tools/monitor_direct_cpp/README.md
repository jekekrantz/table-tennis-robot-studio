# Native direct monitor alignment

This optional backend runs the shared-intrinsics and per-pose least-squares or
conditional GGD likelihood fit in C++ with Ceres. The Python wrapper loads
captures, builds sparse measurement
arrays, and writes the existing diagnostics; repeated projection, curved-screen
ray tracing, image sampling, residual formation, and nonlinear optimization run
in native code. Ceres parallelizes independent capture residual blocks on CPU
threads. This backend does not currently use CUDA.

Build it with:

```sh
tools/build_monitor_direct_cpp.sh
```

Select it with `--optimizer-backend cpp`; `--optimizer-threads 0` selects a
thread count from training captures and available hardware. The C++ backend
supports least-squares image residuals and conditional GGD likelihood fitting,
the screen-outline normal-distance term, optional camera priors, and optional
per-pose optimization with marker pose priors. GGD residuals use the fitted
conditional intensity/X-gradient/Y-gradient table and quantized GGD bin
likelihood. It records every Ceres iteration for the alignment viewer. Held-out
local pose refinement must be disabled with `--skip-heldout-local`.

The native optimizer still rejects local held-out boundary refinement,
edge-response models, optical display layers, and a center-angle view-response
model combined with fitted poses. Fixed local-angle black-shift and contrast-
gain models are supported in the C++ camera-ray renderer and are evaluated at
each blur sample before camera shading and blur, matching the Python forward
model. Unsupported options are not silently dropped by the native backend.
The fit CLI defaults
to `--optimizer-backend auto`: it selects Ceres for supported least-squares or
GGD fits when the extension is built, and otherwise uses SciPy. Pass `scipy` or
`cpp` to force a backend; the fit report records both the requested and
selected backend. Held-out local pose refinement may still run in SciPy after
a native global fit.

The `--ggd-likelihood-backend` option controls the standalone conditional
likelihood kernels used by diagnostics and defaults to `auto`; it selects the
native implementation when built and otherwise uses the Python reference.
Pass `python` or `cpp` to force a path for parity checks. The Ceres optimizer
also evaluates GGD residuals natively, so model lookup, image formation,
quantized bin likelihood, and parameter updates run in the C++ solve. On the
two-pose synthetic GGD optimizer fixture (320x180, stride 16, three Ceres
iterations, four threads), the native solve took about 3.5 s, reduced training
NLL from 3.09 to 2.33 nats per frame-observation, reduced held-out NLL from
24.98 to 2.85, and reached 0.053 px overlay-grid RMS. This is a deliberately
short synthetic fit and ends at the configured iteration limit; it is not a
convergence or real-data accuracy claim. The synthetic GGD optimizer and
native likelihood parity suite passes (5 tests).

Validation on generated exact curved-monitor data recovered a 0.00061 px pooled
overlay-grid RMS from a deliberately offset initialization. The synthetic fit
took 26.8 seconds end to end; a matched SciPy run took 30.4 seconds, so the small
synthetic timing difference is not meaningful.

A separate three-pose, 30-pattern coarse-to-joint synthetic regression starts
from a wide intrinsics error and checks exact and noisy supersampled captures.
Using SciPy at score stride 8 passed both cases in 70.1 s total: exact data
reached 0.0000019 px overlay-grid RMS and 0.00068 code held-out image RMS; the
noisy case reached 0.00345 px and 0.889 code respectively. The same test at
stride 4 took 306 s. A four-thread Ceres run at stride 4 took 503.7 s and missed
the exact fixture's strict 0.01 code held-out limit (0.0228 code), so it is not
selected for this pattern-heavy regression. The native Ceres backend remains
useful on the current real-data solve, where its matched run was faster than
SciPy. Results and rendered previews are saved under
`artifacts/monitor-calibration/synthetic-exact-noisy-stride8-20261204/`.

On the current 15-pose real full-resolution JPEG dataset, a matched split of 11
training and four held-out poses used stride 16 and the same shared center-angle
response model. Ceres used four threads and eight maximum iterations, took 15.1
s end to end (4.73 s in the reported solver history), and reached 29.83 code
training RMS, 30.11 code held-out texture RMS, 0.176 px training overlay-grid
RMS, and 0.196 px held-out-pose overlay-grid RMS (worst held-out pose 0.217 px).
A matched one-thread Ceres run converged in the same four iterations to
identical reported image and overlay metrics; solver time was 15.61 s and
end-to-end time was 47.31 s. This single-run comparison indicates a 3.3x solver
speedup and 3.1x end-to-end speedup with four threads on this workload; repeat
timings are still needed to quantify run-to-run variance. The one-thread report
is saved under
`artifacts/monitor-calibration/real-marker-direct-33ms-20261204/real-fit-native-ceres-1thread-stride16-nfev8-matched-response/`.

The matched stored SciPy run took 98.7 s, with 30.34 code held-out texture RMS,
0.247 px training overlay-grid RMS, and 0.666 px held-out-pose overlay-grid RMS.
Ceres iterations and SciPy function evaluations are different stopping units,
so this is a quality/runtime comparison rather than an iteration-for-iteration
match. This is
real-data development evidence, not untouched final validation; the JPEG source
profile is also distinct from the 720p240 production path.

A four-pose synthetic local-angle check uses three training poses and one
held-out pose, with exact (noise-free) captures, a 0.4 px blur sigma, and a
deliberately offset camera initialization. Two-thread Ceres with the known
black-shift/contrast-gain model reduced held-out image RMS from 4.20 codes for
the identity-response fit to 0.182 codes, and held-out truth-grid RMS from
0.0293 px to 0.00111 px. The angle-aware solve took 0.11 s in this small
fixture; the identity solve took 0.07 s. It reached near-zero residual in the
configured three iterations and reported `NO_CONVERGENCE`, so the short run is
a parity/recovery check rather than a convergence benchmark. The synthetic
renderer and fitter share the same response model; this does not establish a
physical X34A response.

A second scenario uses a supersampled-2x renderer, 2-code per-frame noise, and
eight-frame averages. Both Ceres fits converged in five iterations. The
angle-aware fit reached 0.906 code held-out RMS and 0.00666 px truth-grid RMS,
compared with 3.77 codes and 0.0257 px for the identity-response fit, about
76% lower held-out image RMS and 74% lower truth-grid RMS. The angle-aware run
took 0.94 s and the identity run 0.58 s. This tests transfer across sampling
and measurement noise while keeping the response model known to the renderer;
it still does not establish a physical monitor response. Reproduce both
captures, fit reports, and visual comparisons with:

```sh
PYTHONPATH=tools:. tools/project-env run python tools/evaluate_native_local_angle_response.py \
  --output artifacts/monitor-calibration/synthetic-native-local-angle-20261204
```

The exact-case report and image are `validation.json` and
`heldout-local-angle-comparison.png`. The supersampled/noisy case has its own
report and image in `supersampled-noisy/validation.json` and
`supersampled-noisy/heldout-supersampled-noisy-comparison.png`.

A synthetic paired black/white boundary test confirms that Ceres receives the
same initial objective as the Python reference to within 1e-4 relative error.
On real captures, current texture-derived boundary observations did not improve
their edge RMS at weight 0.5 (0.707 to 0.711 px), while whole-surface overlay
RMS changed only from 0.176 to 0.174 px. This is a reason to capture dedicated
boundary patterns and judge their effect alongside held-out texture and pose
KPIs; the residual's presence alone does not establish that it helps a real fit.
