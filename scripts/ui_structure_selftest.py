#!/usr/bin/env python3
from pathlib import Path
import re

root = Path(__file__).resolve().parent.parent
html = (root / "index.html").read_text(encoding="utf-8")
app = (root / "app.js").read_text(encoding="utf-8")
css = (root / "styles.css").read_text(encoding="utf-8")
visual_harness = (root / "visual-harness.html").read_text(encoding="utf-8")
visual_script = (root / "scripts" / "render_mobile_fixtures.py").read_text(encoding="utf-8")
features = (root / "studio-features.js").read_text(encoding="utf-8")
core = (root / "studio-features-core.js").read_text(encoding="utf-8")
ble = (root / "pongbot-ble.js").read_text(encoding="utf-8")
ids = set(re.findall(r'\bid="([^"]+)"', html))

robot_svg_options = sorted((root / "artifacts" / "robot-silhouettes").glob("nova-side-*.svg"))
if len(robot_svg_options) != 5:
    raise SystemExit(f"Expected five Nova side-profile SVG candidates, found {len(robot_svg_options)}")
for robot_svg in robot_svg_options:
    source = robot_svg.read_text(encoding="utf-8")
    if "<svg" not in source or "viewBox=" not in source or "role=\"img\"" not in source:
        raise SystemExit(f"Invalid accessible robot SVG candidate: {robot_svg.name}")

# Core guided calibration and navigation controls.
for expected in [
    "calibrationGuidedPanel", "guidedPlacementTable", "guidedPlacementGround",
    "guidedDistanceInput", "guidedNetHeightInput", "guidedSaveNextBtn",
    "guidedComputeBtn", "guidedSpeedMinInput", "guidedSpeedMaxInput",
    "guidedFeedBtn", "guidedRepeatCountInput", "guidedNozzleXInput",
    "guidedMeasurementOffsetInput", "guidedExportMeasurementsBtn",
    "resetLiveTuningBtn", "saveEffectiveDrillBtn", "updateRobotPoseBtn",
    "poseCalibrationDialog", "poseCalibrationTableSvg", "poseCalibrationSideSvg", "poseCalibrationGuide",
    "placementChoiceDialog", "poseTopViewBtn", "poseSideViewBtn",
    "poseCalibrationConfidence", "savePoseCalibrationBtn", "cancelPoseCalibrationBtn",
    "trainingLibraryTab", "trainingPanel", "libraryBrowserPanel", "runTrainingCard",
    "builtInLibraryTab", "myDrillsLibraryTab", "libraryBreadcrumb", "librarySearchInput",
    "newFolderBtn", "copyBuiltInBtn", "moveDrillBtn", "folderDialog", "moveDrillDialog",
    "libraryScreen", "runScreen", "editorScreen", "robotScreen",
    "addNodeDialog", "drillDetailsDialog", "addNodeMenuBtn", "runEditDrillBtn",
    "addServeBtn",
    "editorRunBtn", "robotDiagnosticsBtn", "robotDialogContext",
    "robotDialogConnectBtn",
    "fullscreenBtn", "aiGlobalBtn", "robotIdleStopInput", "robotIdleStopStatus",
    "robotIdleDisconnectInput", "robotIdleStatus",
    "androidAppDownloadCard", "androidAppDownloadBtn",
    "playerModelSelect", "playerTimingSpeed", "newPlayerModelBtn",
    "duplicatePlayerModelBtn", "deletePlayerModelBtn",
    "inspectorBackBtn", "inspectorDeleteBtn", "inspectorNameField", "inspectorAiMount",
]:
    if expected not in ids:
        raise SystemExit(f"Missing required UI control: {expected}")

for token in ('function toggleFullscreen()', 'requestFullscreen || root.webkitRequestFullscreen',
              'document.addEventListener("fullscreenchange", updateFullscreenButton)'):
    if token not in app:
        raise SystemExit(f"Missing full-screen behavior: {token}")

for token in (
    'function isNativeAndroidHost()',
    'function offerAndroidAppForCamera()',
    'Use the Android app for camera capture',
    'downloads/table-tennis-robot-studio-android-preview.apk',
):
    if token not in app and token not in html:
        raise SystemExit(f"Missing browser-to-Android camera routing: {token}")

if 'data-player-model-field="spinChangeRecognitionSeconds"' not in html:
    raise SystemExit("Missing advanced spin-change recognition setting")

# Production uses one generated runtime bundle so a partial GitHub Pages upload cannot
# mix a new app shell with missing/old dependency files. Source files stay separate for
# development/tests and scripts/build_runtime_bundle.py verifies bundle freshness.
if not re.search(r'<script src="runtime\.bundle\.js\?v=[A-Za-z0-9._-]+" onerror="globalThis\.__TTRS_BUNDLE_LOAD_ERROR = true"></script>', html):
    raise SystemExit("index.html must load the versioned runtime.bundle.js")
for obsolete_script in (
    "pongbot-protocol.js", "pongbot-ble.js", "robot-geometry.js", "launch-model.js",
    "guided-calibration.js", "drill-adjustments.js", "table-bounce.js",
    "studio-features-core.js", "app.js", "vendor/qrcode.min.js",
    "studio-features.js",
):
    if f'<script src="{obsolete_script}"></script>' in html:
        raise SystemExit(f"production index must not load {obsolete_script} separately")
if "deploy the complete release" not in html.lower():
    raise SystemExit("runtime bundle fallback must explain incomplete deployments")

for token in ('type === "serve"', 'function makeServe', 'trajectoryOptionsForNode',
              'firstBounceValid', 'netValid', 'secondBounceValid',
              'Valid modeled serve', 'addNode(type, draft)'):
    if token not in app:
        raise SystemExit(f"Missing first-class Serve integration: {token}")
for token in (
    'const mostRecentlyCreatedNode = drill.nodes.at(-1) || null;',
    'if (node.type === "serve") {',
    'drill.startNodeId = node.id;',
    'if (previousStartNode) connect(node, previousStartNode);',
    'connect(mostRecentlyCreatedNode, node, "branch");',
    'openAddNodeMenu();',
):
    if token not in app:
        raise SystemExit(f"Missing low-friction drill creation behavior: {token}")
if '["shot", "serve", "random", "drill", "counter"]' not in app:
    raise SystemExit("Serve must be accepted by saved/imported drill sanitization")
if "['shot','serve','random','drill','counter']" not in core:
    raise SystemExit("Serve must be accepted by portable drill validation")
for token in ("postBouncePoints", "secondBounce", "postBounceClipped", "thirdArcPoints", "thirdBounce", "thirdArcClipped",
              'SECOND_BOUNCE_COLOR = "#ff79c6"', 'THIRD_BOUNCE_COLOR = "#ffd166"', "trajectory-bounce-legend"):
    if token not in app:
        raise SystemExit(f"Missing post-bounce trajectory integration: {token}")
for token in ('drillVisible = !calibrationOpen && !poseOpen', 'context.localContext.push(`Browsing:', 'contextualDrill(context)', 'APP_CAPABILITIES', 'Ask about drills or the library'):
    if token not in app and token not in features and token not in core:
        raise SystemExit(f"Missing screen-aware AI context behavior: {token}")
for token in ('resolveAssistantIntent', 'open_builtin_drill', 'getAiActionCatalog', 'performAiAction', 'data-modal-ai'):
    if token not in app and token not in features and token not in core:
        raise SystemExit(f"Missing allow-listed AI navigation behavior: {token}")
if 'library.robotSettings.disconnectAfterIdleMinutes' not in app:
    raise SystemExit("Robot AI context must use the persisted idle-disconnect setting")
if 'Math.abs(table.netHeight - regulationTable().netHeight) > 1e-6' not in app:
    raise SystemExit("default regulation net height label must stay hidden in trajectory views")

for svg_id in ("poseSvg", "calibrationSideTrajectory", "tableDimensionSvg"):
    if not re.search(rf'<svg id="{svg_id}"[^>]*hidden', html):
        raise SystemExit(f"{svg_id} must remain hidden")

# Fixed measured geometry / base-back coordinate convention.
for token in (
    'value="base_back"',
    'id="guidedNozzleXInput" type="number" step="0.1" value="0"',
    'Base back from near edge',
    'Measurement offset',
):
    if token not in html:
        raise SystemExit(f"Missing base-back calibration convention: {token}")
for token in (
    'geometryReference: ROBOT_GEOMETRY_REFERENCE',
    'pose: { x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table" }',
    'robotPose: { x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table" }',
    'x: clamp(els.drillRobotXInput.value, -3.5, 4.2, 0)',
    'RobotGeometry.releasePoint',
    'RobotGeometry.launchFrame',
    'RobotGeometry.constants.NOVA_LENGTH_M',
    'RobotGeometry.constants.NOVA_WIDTH_M',
    'RobotGeometry.constants.NOVA_HEIGHT_M',
    'data-pose-installation="floorHeightCm"',
    'data-pose-installation="xCm"',
    'data-pose-installation="leftEdgeCm"',
    'step="0.25" value="${leftEdgeCm}" data-pose-installation="leftEdgeCm"',
):
    if token not in app:
        raise SystemExit(f"Missing fixed-pivot/base-back model integration: {token}")
for obsolete in (
    'const DEFAULT_NOVA_NOZZLE_HEIGHT_M = 0.225;',
    'pose: { x: 0.265, y: 0, yawDeg: 0 }',
    'robotPose: { x: 0.265, y: 0, yawDeg: 0 }',
):
    if obsolete in app:
        raise SystemExit(f"Obsolete fixed-nozzle convention remains: {obsolete}")

# One global affine raw -> launch-speed model.
for token in (
    'Global speed line:', 'slopeMpsPerRaw', 'interceptMps',
    'the same affine line is extrapolated',
    'Global linear raw wheel input → launch speed',
):
    if token not in app:
        raise SystemExit(f"Missing affine speed-model behavior: {token}")
for forbidden in ('USER_SEED_SPEED_MAP', 'LOCAL_EXIT_SPEED_MAP', 'speedFromMap(', 'result.speedMap'):
    if forbidden in app:
        raise SystemExit(f"Piecewise speed model leaked into app.js: {forbidden}")

# Calibration robustness / export.
for token in (
    "Robust fit diagnostics", "Residual by elevation", "Residual by wheel input",
    "guidedDownloadResidualsBtn", "measurementSigmaM", "MAD-rejected",
    "exportGuidedMeasurements", "measurementOffsetCm",
):
    if token not in app and token not in (root / "guided-calibration.js").read_text(encoding="utf-8"):
        raise SystemExit(f"Missing robust calibration/export behavior: {token}")

# Shot editor and semantic presentation.
for token in ('intuitiveRangeHtml("speed", selections.speed, domains.speed, "manual")',
              'intuitiveRangeHtml("spin", selections.spin, domains.spin, "manual")',
              'intuitiveRangeHtml("elevation", selections.elevation, domains.elevation, "manual")',
              'intuitiveRangeHtml("aim", selections.aim, domains.aim, "manual")',
              'applyManualShot(node)', 'bindManualShotInspector(node)',
              'intuitiveLandingSvg(node, prediction, null, serve, variation, true)',
              'trajectoryPlanWarning(node.label, prediction)'):
    if token not in app:
        raise SystemExit(f"Missing shot-editor behavior: {token}")
for token in ('data-shot-editor-mode="intuitive"', 'data-shot-editor-mode="manual"',
              'intuitiveLandingTable',
              'maxlength="5"', 'class="dual-range"', 'applyIntuitiveShot(node)',
              'candidatePrediction?.secondBounce', 'landing-target-rectangle',
              'depth: Object.freeze({ label: "From net"', 'lateral: Object.freeze({ label: "From center"',
              'function envelopeDomains', 'defaultIntuitiveVariation(node)',
              'if (!receiverPredictionValid(node, prediction))',
              'landing-robot-strip',
              'landing-target-hatch', 'landing-table-edge', 'manual-shot-editor',
              'intervalSideTrajectorySvg(node, variation)',
              'data-interactive-landing="true"', 'bindInteractiveLandingTable(node)',
              'data-landing-drag="nw"', 'data-landing-drag="ne"',
              'data-landing-drag="sw"', 'data-landing-drag="se"',
              'Math.min(next.depth, fixedDepth)', 'Math.max(next.lateral, fixedLateral)',
              'controls = { ...(intuitivePlacementFromTable() || {}), ...controls }',
              'landing-bounce-distribution', 'interval-bounce-band ${kind} arc-${arc}',
              'surfaceY+offset', 'bounceBaseline = 21',
              'table.length + .2', 'interval-metric-summary',
              '<dt>Net clearance</dt>', '<dt>Post bounce height</dt>',
              '<dt>Second bounce</dt>',
              'node.type === "serve" ? prediction.thirdArcPoints',
              'data-camera-lock="top"', 'data-camera-lock="side"',
              'bindTrajectoryViewCameras(node)', 'pointers.size >= 2',
              'state.scale * Math.exp(-event.deltaY * .0015)',
              'prediction.thirdBounce : prediction.secondBounce',
              'interval-side-band outer',
              'novaFeasiblePrediction(params', 'novaFeasibleBounds(library.calibration)',
              'LaunchModel.maxSpinRpsAtExitSpeed'):
    if token not in app:
        raise SystemExit(f"Missing intuitive shot-editor behavior: {token}")
for obsolete in ('<strong>Feasible side view</strong>', '2nd receiver bounce:'):
    if obsolete in app:
        raise SystemExit(f"Obsolete side-view caption remains: {obsolete}")
if 'if (isBallNodeType(type)) {' not in app or 'addNode(type);' not in app:
    raise SystemExit("Adding a ball must go directly to the intuitive shot editor")
for token in ('.shot-editor-tabs', '.intuitive-landing-table', '.interval-side-figure',
              '.interval-side-representative', '.interval-side-band.outer',
              '.landing-range-handle', '.landing-bounce-distribution',
              '.interval-bounce-band.outer', '.interval-metric-summary',
              '.view-lock-button', '.camera-unlocked', '.interval-metric-summary > div',
              '.dual-range', '.interval-value'):
    if token not in css:
        raise SystemExit(f"Missing intuitive shot-editor styling: {token}")
for token in ('-webkit-appearance:none', 'grid-template-columns:52px minmax(0,1fr) 52px', 'max-width:100%'):
    if token not in css:
        raise SystemExit(f"Missing mobile dual-range containment: {token}")
for token in ('--dual-range-track-height:4px', '--dual-range-thumb-size:20px',
              'top:calc(50% - var(--dual-range-track-height) / 2)',
              'margin-top:calc((var(--dual-range-track-height) - var(--dual-range-thumb-size)) / 2)',
              'box-sizing:border-box'):
    if token not in css:
        raise SystemExit(f"Dual-range thumbs must remain vertically centered: {token}")
if 'point[other] >= selections[other][0]' in app:
    raise SystemExit("Shot interval domains must not be conditioned on the other selected intervals")
if 'landing-trajectory-sample' in app or 'landing-trajectory-representative' in app:
    raise SystemExit("The compressed top view must not draw misleading trajectory paths")
if 'difficult to sample' in app or 'Narrow one or more intervals' in app:
    raise SystemExit("Broad allowed intervals must be internally compressed rather than rejected")
if 'id="inspectorCloseBtn"' in html or '<strong>Details</strong>' in html:
    raise SystemExit("Shot inspector must use one hierarchical back/name/AI header")
for token in (
    'aria-label="Save and close drill"',
    'aria-label="Save and close node"',
    '"Remove this node?"',
    'const singleSuccessor = outgoingEdges.length === 1',
    'target: singleSuccessor.target',
    'function ballOutputHtml',
    'Drill START points to',
    'Add input from',
    'Choose END in an output to finish the set.',
    'function availableOutputSlot',
    'function syncVisualViewportHeight',
    'window.visualViewport?.addEventListener("resize", syncVisualViewportHeight)',
    'function renderInspectorWithoutJumping',
    'trajectoryPlotBoundsByNodeId.get(node.id)',
):
    if token not in app and token not in html:
        raise SystemExit(f"Missing direct node editing/mobile editor behavior: {token}")
for token in (
    '--app-viewport-height', '.save-done-button', '.inspector-delete-button',
    '.incoming-connection-row', 'overflow-y:auto',
):
    if token not in css:
        raise SystemExit(f"Missing direct node editing/mobile editor style: {token}")
for token in (
    'if (textSource && !commitChange)',
    '(source === minText ? minRange : maxRange).value',
    'input.addEventListener("change", commitText)',
    'if (event.key !== "Enter") return;',
):
    if token not in app:
        raise SystemExit(f"Range text entry must defer interval correction until commit: {token}")
for token in (
    "returnView: 'library'",
    "aiState.returnView=context.screen==='Run drill'?'run'",
    "api.navigateApp(target,{push:false,allowBuiltInEditor:true})",
):
    if token not in features:
        raise SystemExit(f"AI apply must return to the invoking workflow: {token}")
for token in ('liveTuningInlineHtml(p, node.type)', 'testShotVariationBtn', 'variationDepthField'):
    if token in app:
        raise SystemExit(f"Obsolete manual shot-editor clutter remains: {token}")
if 'distanceTrajectorySvg(' in app:
    raise SystemExit("Obsolete one-dimensional landing-distance visualization remains")
if 'params: { speedMps: 6.26, spinRps: 10, elevationDeg: 10.3, aimDeg: 0 }' not in app:
    raise SystemExit("New-shot default must use the re-solved safe light-topspin ball")
if 'let prediction = novaFeasiblePrediction(params, null, trajectoryOptionsForNode(node));' not in app:
    raise SystemExit("Default intuitive intervals must use the same Nova-representable trajectory as validation")
for token in ('depthCm: 15, lateralCm: 18, clearanceCm: 3, speedMps: .8, spinRps: 10',
              'depthMinCm: Math.max(0, depthCm - spread.depthCm)',
              'speed: { minMps: params.speedMps - spread.speedMps, maxMps: params.speedMps + spread.speedMps }'):
    if token not in app:
        raise SystemExit("New shots must start with forgiving, non-zero outcome intervals")
if 'const prediction = novaFeasiblePrediction(p, null, options) || predictTrajectory(p, null, options);' not in app:
    raise SystemExit("Intuitive shot display must prefer the Nova-representable trajectory")
if 'params: { speedMps: 5.0, spinRps: -8, elevationDeg: -16.0, aimDeg: 0 }' not in app:
    raise SystemExit("New-serve default must model two legal table bounces with a post-bounce net crossing")

# Continuous playback: one active record slot, advanced by real ball events.
for token in (
    'function compilePlaybackWindow', 'NOVA_SEQUENCE_RECORD_LIMIT = 9', 'NOVA_STREAM_COMBO_LIMIT = 255',
    'maxRecords = NOVA_SEQUENCE_RECORD_LIMIT', 'maxBatchSize: 1',
    'Protocol.buildLiveAdjustPacket(records)', 'mode: 3, value: 0',
    'value: segment.batches.length', 'robot.updateActiveSequence(',
    'robot.waitForBallEvent(', 'next streaming shot', 'nextCarryDelay',
    'flushImmediateLiveRetune', 'enqueuePlaybackUpdate',
):
    if token not in app:
        raise SystemExit(f"Missing continuous playback behavior: {token}")
if 'playbackResponsiveTuning' in app:
    raise SystemExit("Obsolete one-ball responsive tuning mode remains")
for token in ("adjustedShotForRuntime", "tunedDelaySeconds", "Live tuning is active", "source drill stays unchanged"):
    if token not in app and token not in html:
        raise SystemExit(f"Missing live tuning integration: {token}")
if 'id="liveTuningDialog"' in html or '>Details</button>' in html:
    raise SystemExit("Player tuning must not duplicate its controls in a Details dialog")
for token in ('data-tuning-range="pacePct"', 'data-tuning-range="clearancePct"',
              'data-tuning-range="speedPct"', 'data-tuning-range="spinPct"',
              'data-tuning-delta="1"', 'type="range" min="-50" max="100" step="1"',
              'class="info-disclosure"'):
    if token not in html:
        raise SystemExit(f"Missing compact live-tuning control: {token}")
for token in ('LIVE_TUNING_STORAGE_KEY', 'saveLiveTuningPreference', 'loadLiveTuningPreference'):
    if token not in app:
        raise SystemExit(f"Live tuning must persist outside drill storage: {token}")
for token in ('function trajectoryPlanWarning', 'function trajectoryLandingOutcome',
              'modeled to hit the net', 'modeled to land before crossing the net',
              'Predicted long', 'Predicted off the side',
              'const trajectoryWarning',
              'trajectoryWarnings', 'Play despite trajectory warning?', 'Play anyway',
              'This is a model warning, not an invalid Nova command'):
    if token not in app:
        raise SystemExit(f"Missing non-blocking trajectory feedback: {token}")
if 'if (!adjusted.feasible) errors.push' in app or 'if (variation.error) errors.push' in app:
    raise SystemExit("Modeled trajectory feasibility must warn rather than block a representable command")

# Robot position is set directly on a table, then refined from observed first bounces.
for token in (
    'data-pose-drag="position"', 'data-pose-drag="rotation"',
    'Zoomable equal-scale landing view', 'recordPoseObservationFromMap', 'MANUAL_POSE_PRIOR',
    'PoseCalibration.estimatePoseObservation', 'pose-observation-map',
    'PoseCalibration.planCalibrationSequence', 'PoseCalibration.feedbackMeasurementNoise',
    'pose-table-markings', 'pose-net-mesh', 'pose-observation-grid',
    'pose-expected-region', 'PoseCalibration.expectedLandingCovariance',
    'beginPoseMeasurementGesture', 'All numbers are centimetres',
    'horizontalPlacement', 'verticalPlacement', 'Fire calibration shot',
):
    if token not in app:
        raise SystemExit(f"Missing interactive pose-calibration behavior: {token}")
for obsolete in (
    'poseUncertaintyXInput', 'poseLandingNoiseInput', 'poseMeasurementNoiseInput',
    'generatePoseVerificationBtn', 'markPoseVerifiedBtn', 'poseVerificationPlan',
    'data-pose-category', 'recordPoseCategory', 'pose-miss-actions',
    'data-pose-map-zoom', 'pose-map-controls', 'pose-reference-summary',
    'pose-observation-heading', 'pose-expected-point',
    'data-pose-action="retry"', 'Fire that ball again',
    'Fire when ready', 'Connect & fire when ready', 'clearOfBall',
):
    if obsolete in app or f'id="{obsolete}"' in html:
        raise SystemExit(f"Obsolete manual pose-calibration control remains: {obsolete}")

# Connection friction / lifecycle safety / copy-on-edit.
for token in (
    'function requestRobotConnection', 'browserBluetoothInstructions',
    'Connect once and the app will continue automatically', 'emergencyPageExit',
    'robot?.emergencyShutdown?.()', 'Copy this drill to edit it?',
    'disconnectRobotAfterIdle', 'enterRobotIdleState', 'disconnectAfterIdleMinutes',
    'stopRobotAfterShotIdle', 'stopAfterNoShotMinutes', 'robot.addEventListener("ball", noteRobotShot)',
):
    if token not in app:
        raise SystemExit(f"Missing low-friction connection/safety/edit behavior: {token}")
for token in ('emergencyShutdown()', 'best-effort STOP queued', 'stopForIdle()', 'Sending idle STOP'):
    if token not in ble:
        raise SystemExit(f"Missing BLE page-exit safety behavior: {token}")

# Feature modules: sharing + AI.
for token in (
    'table-tennis-robot-studio/drill', 'makeShareUrl', 'parseShareHash',
):
    if token not in core:
        raise SystemExit(f"Missing feature-core primitive: {token}")
for token in (
    'Share drill', 'AI assist', 'Copy AI request', 'Show QR code', 'SpeechRecognition',
    'promptRequestsFreshDrill', "proposalIntent==='create'", 'Create drill',
    'promptRequestsAppHelp', 'Context used for this request', 'aiGlobalBtn',
):
    if token not in features:
        raise SystemExit(f"Missing integrated feature UI: {token}")

# Library/navigation semantics.
if 'libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: trainingProgress.lastPathId };' not in app:
    raise SystemExit("The app must start in guided training and resume the last opened skill path")
for token in (
    'const TRAINING_PATHS', 'function renderTrainingPanel()', 'function renderRunTrainingCard(',
    'function openTrainingStage(', 'TRAINING_PROGRESS_STORAGE_KEY',
    'What to do', 'Start practice', 'Complete step', 'Not yet',
    '"forehand-loop"', '"forehand-opening"', '"backhand-flip"',
):
    if token not in app:
        raise SystemExit(f"Missing guided skill progression behavior: {token}")
for token in ('.training-lesson {', 'body.training-lesson-open', '.training-lesson-section p', '.training-lesson-actions .button'):
    if token not in css:
        raise SystemExit(f"Missing full-page skill lesson styling: {token}")
for token in ('className = "library-parent-item"', 'Parent folder', 'path.at(-2)'):
    if token not in app:
        raise SystemExit(f"Missing explicit parent-folder navigation: {token}")
if '.screen-back-button { min-width:48px; min-height:48px; }' not in css:
    raise SystemExit("Back controls must retain a large touch target")
for name in (
    "Drill: Forehand / backhand alternating", "Drill: 2-2 forehand / backhand",
    "Drill: Falkenberg", "Drill: Three spots random", "Shot: No-spin center",
    "Shot: Heavy topspin center", "Shot: Backspin center", "Shot: Short underspin to forehand",
    "Shot: Long wide topspin to backhand", "Match: Short forehand underspin → wide recovery",
    "Match: Short backhand underspin → forehand recovery", "Match: Short receive → random long attack",
    "Match: Backhand exchange → switch", "Match: Weighted rally", "Match: Random pattern mix",
    "Drill: Variable topspin rally", "Drill: Variable short receive",
    "Push: Backhand consistency", "Push: Forehand / backhand alternating",
    "Push: Random placement",
    "Serve: Short backspin to backhand", "Serve: Short no-spin to middle",
    "Serve: Fast long topspin to backhand", "Serve receive: Short backspin → third-ball attack",
    "Serve receive: Fast long → backhand pressure", "Serve receive: Backspin / no-spin recognition",
    "Serve receive: Short or fast-long random", "Serve receive: Mixed serve + random third ball",
    "Serve receive: Combination mix",
):
    if name not in app:
        raise SystemExit(f"Missing built-in training preset: {name}")
for removed_preset in ("Serve + third ball", "Two forehands then backhand", "Match-play mix"):
    if f'defaultDrill("{removed_preset}")' in app:
        raise SystemExit(f"Removed built-in drill was recreated: {removed_preset}")
if '>Restore defaults</button>' in html:
    raise SystemExit("Built-in drills must not rely on a destructive Restore defaults action")
for token in (">Skills</button>", ">Drills</button>", "My drills", "Copy to My drills", "New folder"):
    if token not in html:
        raise SystemExit(f"Missing separated-library UI: {token}")
if 'name: "Serve / receive"' not in app:
    raise SystemExit("Missing built-in Serve / receive folder")
for token in ("makeBuiltInCatalog", "sanitizeLibrary", "builtIn = true", "stableIds.has(node.referencedDrillId)"):
    if token not in app:
        raise SystemExit(f"Missing separated-library model: {token}")
for token in ('const DEFAULT_LIBRARY_VERSION = 10;', 'DEFAULT_VARIATION_PROFILES', 'DEFAULT_SERVE_PRESETS',
              'variationProfile: "shortNeutral"', 'variationProfile: "short"', 'variationProfile: "rally"',
              'variationProfile: "deep"', 'variationProfile: "spin"',
              'variationProfile: "fast"', 'variationProfile: "serveShort"', 'variationProfile: "serveFast"',
              'function variedPresetShot', 'function presetServe',
              'shot.variation = variationForPreset(DEFAULT_SHOT_PRESETS[key]);'):
    if token not in app:
        raise SystemExit(f"Built-in library variation integration missing: {token}")
if app.count('variationProfile:') != 26:
    raise SystemExit("Every built-in shot and serve preset must select exactly one variation profile")
for token in ('labels: ["Variable topspin"], varied: true',
              'randomLabel: "Variable short underspin"',
              'const shotFactory = varied ? variedPresetShot : presetShot;'):
    if token not in app:
        raise SystemExit(f"Selective built-in variation behavior missing: {token}")

# Responsive structure.
for token in ("body.details-open .editor-screen .canvas-shell",
              ".drill-library-card", ".flow-terminal", ".add-node-choice-grid", ".feature-dialog"):
    if token not in css:
        raise SystemExit(f"Missing responsive UI structure: {token}")
for token in ('desktop-primary-nav', 'desktopBuiltInLayoutMap', 'mobileGraphLayoutEnabled',
              'routeEdge(', 'roundedOrthogonalPath(', 'nodeDrag'):
    if token in html or token in app:
        raise SystemExit(f"Desktop-only editor implementation must not return: {token}")
if '.app-topbar,.app-layout { width:min(100%,430px); margin-inline:auto; }' not in css:
    raise SystemExit("The single product layout must remain phone-width on wide displays")
if 'viewport-fit=cover' not in html or 'env(safe-area-inset-top)' not in css:
    raise SystemExit("The app shell must reserve browser/installed-app display safe areas")
for fixture in ("library", "run", "run-ball", "editor-graph", "add-node", "add-random", "add-repeat",
                "add-subdrill", "shot-intuitive", "shot-manual", "serve-intuitive",
                "pose-calibration", "robot", "calibration", "shot-calibration"):
    if fixture not in app or fixture not in visual_harness or fixture not in visual_script:
        raise SystemExit(f"Mobile visual fixture is not registered everywhere: {fixture}")
    artifact = root / "artifacts" / "visual-fixtures" / f"{fixture}-390x844.png"
    if not artifact.is_file():
        raise SystemExit(f"Missing independently saved mobile fixture: {artifact.name}")
if "mobile-primary-nav" in html or "mobile-primary-nav" in css:
    raise SystemExit("Obsolete persistent mobile navigation remains")
for token in ('navigateApp("library"', 'navigateApp("run"', 'navigateApp("editor"', 'navigateApp("robot"', 'navigateApp("developer"',
              'openAddNodeMenu', 'openAddNodeConfig', 'openDrillDetails'):
    if token not in app:
        raise SystemExit(f"Missing app navigation/create flow: {token}")
for token in ('id="developerMenuBtn"', 'id="developerScreen"', 'id="developerModeInput"',
              'id="developerAnalyzeShotBtn"', 'id="developerDatasetBtn"', 'id="shotAnalysisDialog"',
              'id="shotAnalysisPlayBtn"', 'id="shotAnalysisVideo"', 'id="shotAnalysisOverlay"',
              'id="shotAnalysisSwitchCameraBtn"', 'id="shotCameraDistanceInput"',
              'id="shotCameraHeightInput"', 'id="shotCameraPitchInput"',
              'id="shotAnalysisCameraSide"',
              'id="shotAnalysisAutoCalibrateBtn"', 'id="shotCalibrationProgress"',
              'id="shotCalibrationResult"', 'id="shotAnalysisShowProjectionInput"',
              'id="shotDatasetStartBtn"', 'id="shotDatasetRepetitions"', 'id="shotDatasetInterval"',
              'id="shotDatasetDownloadBtn"',
              'id="shotSingleCaptureBtn"', 'id="shotSinglePreset"', 'id="shotTrackingExposure"',
              'id="developerRetainLogsInput"', 'id="developerRetainVideoInput"', 'id="developerRetainImagesInput"'):
    if token not in html:
        raise SystemExit(f"Missing developer shot-analysis UI: {token}")
if '<details class="shot-analysis-diagnostics">' not in html or '<span role="heading" aria-level="3">Capture session</span>' not in html:
    raise SystemExit("Capture-session diagnostics must use compact progressive disclosure")
for token in ('DEVELOPER_SETTINGS_STORAGE_KEY', 'function renderDeveloperSettings()',
              'function analysisShotSnapshot(', 'async function startShotAnalysisCamera(deviceId = "")',
              'async function switchShotAnalysisCamera()', 'async function openShotAnalysis({ focusDataset = false } = {})',
              'function persistShotAnalysisSession(', 'function buildDatasetProtocolDrill(',
              'function cleanupTransientDatasetDrill()', 'function startShotDatasetCapture()', 'balancedDatasetSchedule',
              'async function autoCalibrateShotAnalysis()', 'CameraPrototypeRefinement.refine',
              'function fittedCalibrationLandmarks(',
              'robot.addEventListener("ball", noteRobotShot)'):
    if token not in app:
        raise SystemExit(f"Missing developer shot-analysis runtime integration: {token}")
for token in ('recordedFrameRecords', 'camera records', 'image diagnostics', 'stills'):
    if token not in app:
        raise SystemExit(f"Capture-session counters must describe stored evidence: {token}")
for token in ('developerSettings.retainLogs = true;', 'developerSettings.retainVideo = true;',
              'developerSettings.retainImages = true;', 'developerSettings.captureAudio = true;'):
    if token not in app:
        raise SystemExit(f"Development mode must enable all debugging capture options: {token}")
for token in ('.global-developer-button', '.developer-page-grid', '.shot-analysis-dialog',
              '.shot-analysis-camera-stage', '.shot-camera-position-controls',
              '.shot-analysis-dataset', '.developer-settings-card', '.shot-calibration-progress',
              '.shot-calibration-result', '.shot-calibration-overlay-toggle'):
    if token not in css:
        raise SystemExit(f"Missing developer shot-analysis responsive styling: {token}")
android_main = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'MainActivity.java').read_text()
android_bridge = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativeAppBridge.java').read_text()
android_ble = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativeBluetoothManager.java').read_text()
android_capture = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativeCaptureMetadataManager.java').read_text()
android_camera = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativeCameraManager.java').read_text()
android_pcm = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativePcmRecorder.java').read_text()
android_camera_preview = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativeCameraPreview.java').read_text()
android_camera_overlay = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativeCameraOverlayView.java').read_text()
android_export = (root / 'android' / 'app' / 'src' / 'main' / 'java' / 'studio' / 'tabletennis' / 'robot' / 'NativeExportManager.java').read_text()
android_manifest = (root / 'android' / 'app' / 'src' / 'main' / 'AndroidManifest.xml').read_text()
for token in ('setOnApplyWindowInsetsListener', 'WindowInsets.Type.systemBars()',
              'WindowInsets.Type.displayCutout()', 'view.setPadding(left, top, right, bottom)',
              'protected void onPause()', 'nativeCamera.onHostPause()'):
    if token not in android_main:
        raise SystemExit(f"Android system-bar safe-area handling missing: {token}")
for token in ('UPDATE_MANIFEST_URL', 'checkForAppUpdate()', 'BuildConfig.VERSION_CODE',
              'expectedSha256.equals(actualSha256)', 'openPackageInstaller(verified)',
              'FileProvider.getUriForFile'):
    if token not in android_main:
        raise SystemExit(f"Android startup update flow missing: {token}")
if 'info.put("nativeArtifactExport", true)' not in android_bridge:
    raise SystemExit("Android app info must advertise native artifact export")
for token in ('enterShotAnalysisLandscape', 'exitShotAnalysisLandscape'):
    if token not in android_main and token not in android_bridge:
        raise SystemExit(f"Android landscape camera orientation missing: {token}")
for token in ('supportsNativeBluetooth', 'bluetoothConnect', 'bluetoothWrite', 'bluetoothDisconnect'):
    if token not in android_bridge:
        raise SystemExit(f"Android native BLE bridge missing: {token}")
for token in ('getCameraMetadata', 'getSensorCatalog', 'startMotionCapture', 'drainMotionSamples', 'stopMotionCapture'):
    if token not in android_bridge:
        raise SystemExit(f"Android capture metadata bridge missing: {token}")
for token in ('startNativeCamera', 'stopNativeCamera', 'startNativeRecording', 'stopNativeRecording',
              'captureNativeStill', 'setNativeCalibrationProfile', 'setNativeTrackingProfile', 'configureNativeCameraSweep', 'drainNativeFrameMetadata', 'getNativeCameraState', 'setNativeCameraViewport',
              'setNativeCameraOverlay', 'exportTextFile', 'exportNativeMedia', 'exportDatasetZip',
              'getNativeCaptureStorage', 'clearNativeCaptureMedia', 'deleteNativeCaptureMedia', 'FLAG_KEEP_SCREEN_ON'):
    if token not in android_bridge:
        raise SystemExit(f"Android native Camera2 bridge missing: {token}")
for token in ('Intent.ACTION_CREATE_DOCUMENT', 'ZipOutputStream', 'Deflater.NO_COMPRESSION',
              'Preparing dataset ZIP', 'manifest.json', 'camera.mediaFile', 'Finish the current save first.'):
    if token not in android_export:
        raise SystemExit(f"Android native artifact export missing: {token}")
for token in ('CameraDevice.TEMPLATE_RECORD', 'MediaRecorder.VideoSource.SURFACE', 'SENSOR_EXPOSURE_TIME',
              'SENSOR_SENSITIVITY', 'SENSOR_ROLLING_SHUTTER_SKEW', 'COLOR_CORRECTION_GAINS',
              'CONTROL_VIDEO_STABILIZATION_MODE_OFF', 'LENS_OPTICAL_STABILIZATION_MODE_OFF',
              'ImageReader.newInstance', 'TEMPLATE_STILL_CAPTURE', 'camera2-full-resolution-jpeg',
              'CONTROL_AE_LOCK', 'CONTROL_AWB_LOCK', 'SCALER_ROTATE_AND_CROP_NONE',
              'DISTORTION_CORRECTION_MODE_FAST', 'configurationSignature',
              'videoStabilizationMode', 'opticalStabilizationMode', 'distortionCorrectionMode',
              'rotateAndCrop', 'zoomRatio', 'activePhysicalCameraId',
              'SurfaceHolder.Callback', 'PixelCopy.request', 'pendingPreviewRequestId',
              'void onHostPause()', 'camera-suspended', 'cameraRequested = false',
              'captureAudio = captureAudioRequested && hasMicrophonePermission()',
              'if (recordingFile != null) recordingFile.delete();', 'developer-captures',
              'ConcurrentHashMap', 'captureStorageJson()', 'clearStoredMedia()'):
    if token not in android_camera:
        raise SystemExit(f"Android native Camera2 capture missing: {token}")
for token in ('AudioRecord', 'ENCODING_PCM_16BIT', 'TIMEBASE_MONOTONIC', 'patchWaveHeader', 'startElapsedRealtimeNs'):
    if token not in android_pcm:
        raise SystemExit(f"Android raw PCM capture missing: {token}")
if android_main.index('appRoot.addView(webView') > android_main.index('appRoot.addView(nativeCameraPreview'):
    raise SystemExit("Native camera preview must be layered above the Android WebView")
for token in ('class NativeCameraPreview', 'surfaceView.setZOrderMediaOverlay(true)', 'setClickable(false)',
              'void showAt(', 'void fitSurface(', 'void hideAndClear()'):
    if token not in android_camera_preview:
        raise SystemExit(f"Android foreground camera layer missing: {token}")
for token in ('class NativeCameraOverlayView', 'setDataUrl(String dataUrl)', 'setClickable(false)',
              'canvas.drawBitmap'):
    if token not in android_camera_overlay:
        raise SystemExit(f"Android native camera guide overlay missing: {token}")
for token in ('function setNativeCameraUiActive(active)',
              'els.shotAnalysisDialog?.classList.toggle("native-camera-active", active)',
              'function startNativeCameraViewportSync()', 'nativeCameraViewportSignature',
              'function syncNativeCameraOverlay()', 'toDataURL("image/png")',
              'NativeApp?.exportTextFile', 'NativeApp?.exportNativeMedia', 'NativeApp?.exportDatasetZip',
              'function acceptNativeRecording(detail, reason = "recording-stop")',
              'getNativeCameraState', 'shotDatasetFinalizeAction',
              'shotAnalysisCameraStartPromise', 'shotAnalysisRecordingTransitionPromise',
              'getNativeCaptureStorage', 'expectedCaptureBytes', 'shotAnalysisVideoAvailable()',
              'discardUnretainedNativeMedia()',
              'runCameraSweepCase:automationRunCameraSweepCase',
              'shotDatasetRequestedFinishReason = "user-stop"',
              'reason === "playback-finished" && shotDatasetDelivered >= manifest.sampleCount',
              'DeveloperShotAnalysis.cameraHorizontalFovDeg',
              'onCancel:options.purpose === "balanced-dataset"',
              'playback-did-not-start'):
    if token not in app:
        raise SystemExit(f"Native camera transparency lifecycle missing: {token}")
for token in ('preview.showAt(pixelLeft, pixelTop, pixelWidth, pixelHeight, resized)',
              'pixelLeft == viewportLeft && pixelTop == viewportTop'):
    if token not in android_camera:
        raise SystemExit(f"Android camera viewport synchronization missing: {token}")
for token in ('LENS_INTRINSIC_CALIBRATION', 'SENSOR_INFO_EXPOSURE_TIME_RANGE', 'Sensor.TYPE_ACCELEROMETER',
              'Sensor.TYPE_GYROSCOPE', 'Sensor.TYPE_ROTATION_VECTOR', 'event.timestamp', 'poseReference'):
    if token not in android_capture:
        raise SystemExit(f"Android camera/sensor metadata capture missing: {token}")
for token in ('BluetoothLeScanner', 'connectGatt', 'setCharacteristicNotification', 'writeCharacteristic', 'PERMISSION_REQUEST', 'if (devices.size() == 1)'):
    if token not in android_ble:
        raise SystemExit(f"Android native BLE transport missing: {token}")
for token in ('android.permission.BLUETOOTH_SCAN', 'android.permission.BLUETOOTH_CONNECT', 'android.hardware.bluetooth_le'):
    if token not in android_manifest:
        raise SystemExit(f"Android native BLE manifest declaration missing: {token}")
for token in ('this.nativeSupported', 'connectNative(headless)', 'onNativeBluetoothEvent(payload)', 'transport: this.nativeSupported ? "native-android" : "web-bluetooth"'):
    if token not in ble:
        raise SystemExit(f"JavaScript native BLE transport selection missing: {token}")
for token in ('shotAnalysisProjectedTable', 'PROJECTED TABLE · NET + CENTRE LINE',
              'FITTED TABLE · EDGES + NET STRING',
              'enterShotAnalysisLandscape', 'exitShotAnalysisLandscape'):
    if token not in app:
        raise SystemExit(f"Shot-analysis landscape projection flow missing: {token}")
extrinsic = (root / 'camera-extrinsic-calibration.js').read_text()
for token in ('function modelGeometry(', 'async function fitCalibration(', 'function motionStability(',
              'async function refineCalibration(', 'netStringThicknessM', 'function trimmedMean(', 'colourModel'):
    if token not in extrinsic:
        raise SystemExit(f"Camera extrinsic auto-calibration engine missing: {token}")
if 'navigateApp("library", { push: false })' not in app:
    raise SystemExit("App must start on the drill library")
if 'function graphLayoutMap(' not in app or 'const GRAPH_CENTER_X = SURFACE_WIDTH / 2;' not in app:
    raise SystemExit("The editor must retain its single vertical graph layout")
for token in ('VISUAL_FIXTURE_NAMES', 'showVisualFixture', 'prepareVisualFixtureScroll',
              'visualScrollPage', '__TTRS_VISUAL_FIXTURE_READY', 'visualFixtureNames'):
    if token not in app:
        raise SystemExit(f"Missing deterministic mobile visual fixture support: {token}")
for token in ('SEAM_COLOR', 'stitch_pages', 'NAVIGATION_EDGES', 'NAVIGATION_GROUPS',
              'navigation_map', '--map-only', 'navigation-map-', 'data-visual-scroll-pages'):
    if token not in visual_script:
        raise SystemExit(f"Missing stitched navigation fixture support: {token}")
for token in ('description: ""', 'tags: []', 'robotPose: { x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table" }'):
    if token not in app:
        raise SystemExit(f"Missing drill metadata model: {token}")
if 'set the step, then add it' not in app.lower():
    raise SystemExit("Add-node flow must configure before creating")
if 'renderSyntheticEndpoints' not in app or 'START' not in app or 'END' not in app:
    raise SystemExit("Editor must always render synthetic Start and End nodes")
for token in ('measureRenderedNodeHeights', 'nodeHeightCache', 'GRAPH_CENTER_X', 'horizontalGap = 48'):
    if token not in app:
        raise SystemExit(f"Missing collision-free content-sized graph layout: {token}")
for token in ('.spin-ball-icon', '.spin-direction-symbol', '.shot-metrics { display:flex; gap:5px; flex-wrap:nowrap'):
    if token not in css:
        raise SystemExit(f"Missing compact speed/spin node presentation: {token}")
if '...builtInCatalog.drills.map(drill => drill.id)' not in app:
    raise SystemExit("Saved My drills must preserve sub-drill references to Built-in presets")

print("UI structure self-test: PASS")
